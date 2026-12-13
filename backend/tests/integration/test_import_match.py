"""Сопоставление строк файла с карточками — ТОТ ЖЕ дедуп, что у каналов.

РЕШЕНИЕ 4 ВЛАДЕЛЬЦА ИСПОЛНЯЕТСЯ ДОСЛОВНО
-----------------------------------------

«Тот же дедуп, что и каналы» (``10-CONTEXT``, решение 4; ``DATA-04``). Канальный
дедуп фазы 3 построен на идентичностях: почта (``app/mail/ingest.py``), номер
(``app/telephony/ingest.py``), ключ отправителя (``app/messenger/ingest.py``) —
три запроса ОДНОЙ формы к ``public.identity`` с разным ``kind``. Импорт
спрашивает ту же таблицу той же формой, меняя только ``kind``; второго дедупа
не заводится, и узел ниже читает форму запроса разбором, а не верит докстроке.

ЧЕГО ЗДЕСЬ НЕТ — И УЗЛЫ НА ОТРИЦАНИЕ
-------------------------------------

* **Автопривязки по имени нет** — решение фазы 3 «over-merge дороже
  under-merge» действует и здесь. Узел на пару карточек с ОДИНАКОВЫМ названием
  и разными идентичностями: строка с неизвестной почтой не совпадает ни с одной.
  Без него нечёткое сопоставление добавляется молча и выглядит как улучшение.
* **Нечёткого сопоставления по названию компании нет ВОВСЕ** (``<deferred>``
  ``10-CONTEXT``, P10-19): «порог требует золотого набора и замера». Отказ —
  решение с условием возврата, а не пропуск; вход сопоставления не имеет поля
  для названия по построению (узел на состав полей).
* **Числа похожести нет нигде**: совпадение ТОЧНОЕ, причина приезжает СЛОВОМ с
  сервера из закрытого словаря видов идентичности (P10-19).

КОНФЛИКТ — ОБЪЯВЛЕННАЯ ПРИЧИНА, А НЕ ВЫБОР ПЕРВОЙ
--------------------------------------------------

Строка, совпавшая по ДВУМ идентичностям с РАЗНЫМИ карточками, — это конфликт:
почта ведёт к одной компании, телефон к другой. Выбрать первую значило бы
слить две компании молча. Такая строка получает причину отказа из закрытого
перечня ``Reason`` (``app/imports/parse.py``) и считается в ``will_skip``.

НОРМАЛИЗАЦИЯ — НАХОДКА, ЗАПИСАННАЯ ЧИСЛОМ
------------------------------------------

Почту каналы приводят к нижнему регистру в ТРЁХ местах, и общего дома у
правила нет (``mail/parse.py:214`` при разборе, ``triage_attach.py:212`` при
записи, ``email_send.py:282`` при отправке). Телефон в продукте НЕ
нормализуется вовсе (``D-09-12``, ``seed/generator.py::phone_number``:
«``_IDENTITY_SQL`` сравнивает номер ТОЧНОЙ строкой»). Импорт повторяет оба
решения и объявляет их: почта — нижний регистр, номер — как записан. Узел на
границу: номер с пробелами НЕ совпадает, и это утверждение, а не дефект.
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import fields
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.defaults import capabilities_of
from corecrm.app.imports.match import (
    IDENTITY_KINDS,
    IDENTITY_LABELS,
    MatchResult,
    RowIdentities,
    identity_label,
    match_problems,
    match_rows,
    matched_rows,
)
from corecrm.app.imports.parse import REASON_LABELS, Reason, Row, summarise
from corecrm.domain.access import Role, capability
from tests.integration import test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database

SRC_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"
MATCH_SOURCE: Final[Path] = SRC_ROOT / "app" / "imports" / "match.py"
TRIAGE_SOURCE: Final[Path] = SRC_ROOT / "app" / "commands" / "triage_attach.py"
BOUNDARY_GATE: Final[Path] = Path(__file__).resolve().parent / "test_index_corpus.py"

#: Право импорта и роли, которым оно выдано. Массовая заливка меняет состав
#: контура, а не одну карточку — поэтому ``manager`` и ``agent`` его не получают.
IMPORT_CAPABILITY: Final = "client:import"
GRANTED_ROLES: Final[tuple[Role, ...]] = (Role.ADMIN, Role.HEAD)
DENIED_ROLES: Final[tuple[Role, ...]] = (Role.MANAGER, Role.AGENT)

#: Куски формы ``_IDENTITY_SQL`` каналов, обязанные присутствовать ДОСЛОВНО.
QUERY_FORM: Final[tuple[str, ...]] = (
    "from public.identity as i",
    "join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id",
    "i.kind = %s",
    "c.client_id is not null",
)

#: Пакеты каналов, из которых сопоставление НЕ импортирует: слой один, предмет
#: разный, и зависимость модуля импорта от канала мессенджера не имела бы смысла.
CHANNEL_PACKAGES: Final[tuple[str, ...]] = (
    "corecrm.app.messenger",
    "corecrm.app.mail",
    "corecrm.app.telephony",
)

EMAIL_A: Final = "info@vetropark.ru"
PHONE_A: Final = "+74950000000"
EMAIL_B: Final = "sales@vetropark.ru"
PHONE_B: Final = "+74951111111"
SAME_NAME: Final = "ООО «Ветропарк»"


class Contour:
    """Тенант с двумя ОДНОИМЁННЫМИ карточками и разными идентичностями."""

    def __init__(self, tenant_id: uuid.UUID, client_a: uuid.UUID, client_b: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.client_a = client_a
        self.client_b = client_b


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def contour(owner: psycopg.Connection[TupleRow]) -> AsyncIterator[Contour]:
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"m-{tenant_id.hex[:12]}", "Узел сопоставления"),
    )
    owner.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Менеджер"),
    )
    clients: list[uuid.UUID] = []
    for email, phone in ((EMAIL_A, PHONE_A), (EMAIL_B, PHONE_B)):
        client_id, contact_id = uuid.uuid4(), uuid.uuid4()
        owner.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
            " values (%s, %s, %s, %s, %s)",
            (client_id, tenant_id, SAME_NAME, "Ветропарк", user_id),
        )
        owner.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, %s)",
            (contact_id, tenant_id, client_id, "Марина Соколова"),
        )
        for kind, value in (("email", email), ("phone", phone)):
            owner.execute(
                "insert into public.identity (id, tenant_id, contact_id, kind, value)"
                " values (%s, %s, %s, %s, %s)",
                (uuid.uuid4(), tenant_id, contact_id, kind, value),
            )
        clients.append(client_id)
    try:
        yield Contour(tenant_id, clients[0], clients[1])
    finally:
        for statement in (
            "delete from public.identity where tenant_id = %s",
            "delete from public.contact where tenant_id = %s",
            "delete from public.client where tenant_id = %s",
            "delete from app.app_user where tenant_id = %s",
            "delete from app.tenant where id = %s",
        ):
            owner.execute(statement, (tenant_id,))


async def _match(
    database: Database, contour: Contour, *rows: RowIdentities
) -> tuple[MatchResult, ...]:
    async with cli._ingest_uow(database, contour.tenant_id) as uow:
        return await match_rows(uow, rows)


# ---------------------------------------------------------------------------
# Совпадение — точное, по идентичности, той же таблицей
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_a_row_with_the_email_of_an_existing_client_matches_it(
    database: Database, contour: Contour
) -> None:
    (found,) = await _match(database, contour, RowIdentities(row=2, email=EMAIL_A))
    assert found.client_id == contour.client_a, found
    assert (found.identity_kind, found.identity_value) == ("email", EMAIL_A), found
    assert found.reason is None, found
    assert found.label == f"{IDENTITY_LABELS['email']}: {EMAIL_A}", found.label


@pytest.mark.db
async def test_a_row_with_an_unknown_email_matches_nobody(
    database: Database, contour: Contour
) -> None:
    (found,) = await _match(database, contour, RowIdentities(row=2, email="nobody@example.test"))
    assert found.client_id is None and found.identity_kind is None, found
    assert found.reason is None, "неизвестная почта — это «создастся», а не отказ"
    assert found.label is None


@pytest.mark.db
async def test_a_row_with_the_phone_of_an_existing_client_matches_the_same_way(
    database: Database, contour: Contour
) -> None:
    (found,) = await _match(database, contour, RowIdentities(row=3, phone=PHONE_B))
    assert found.client_id == contour.client_b, found
    assert (found.identity_kind, found.identity_value) == ("phone", PHONE_B), found


@pytest.mark.db
async def test_two_identities_of_one_client_match_by_the_first_kind_in_order(
    database: Database, contour: Contour
) -> None:
    """Почта и телефон ОДНОЙ карточки — совпадение, причина — первый вид по порядку."""
    (found,) = await _match(database, contour, RowIdentities(row=4, email=EMAIL_A, phone=PHONE_A))
    assert found.client_id == contour.client_a, found
    assert found.identity_kind == IDENTITY_KINDS[0] == "email", found


@pytest.mark.db
async def test_two_identities_leading_to_different_clients_are_a_declared_conflict(
    database: Database, contour: Contour
) -> None:
    """Почта одной компании и телефон другой — КОНФЛИКТ, а не выбор первой."""
    (found,) = await _match(database, contour, RowIdentities(row=5, email=EMAIL_A, phone=PHONE_B))
    assert found.client_id is None, (
        f"конфликт разрешён выбором карточки {found.client_id}: две компании слиты молча"
    )
    assert found.reason is Reason.CONFLICTING_IDENTITIES, found
    assert found.identity_kind is None and found.identity_value is None, found
    label = REASON_LABELS[Reason.CONFLICTING_IDENTITIES]
    assert "почт" in label.lower() and "телефон" in label.lower(), label


@pytest.mark.db
async def test_the_same_company_name_does_not_match(database: Database, contour: Contour) -> None:
    """Две ОДНОИМЁННЫЕ карточки, строка с чужой почтой — не совпадает ни с одной.

    Узел на отрицание: без него нечёткое сопоставление по названию добавляется
    молча и выглядит как улучшение. Входу сопоставления НЕЧЕМ передать название
    — и это второе утверждение того же узла.
    """
    names = {field.name for field in fields(RowIdentities)}
    assert names == {"row", *IDENTITY_KINDS}, (
        f"у входа сопоставления появилось поле сверх идентичностей: {sorted(names)}. "
        f"Название компании — не идентичность, и сопоставлять по нему нельзя"
    )
    both_named = {row[0] for row in await _named_clients(database, contour)}
    assert both_named == {contour.client_a, contour.client_b}, "обстановка узла не та: имена разные"

    (found,) = await _match(database, contour, RowIdentities(row=6, email="new@vetropark.ru"))
    assert found.client_id is None and found.reason is None, found


async def _named_clients(database: Database, contour: Contour) -> list[tuple[uuid.UUID]]:
    async with cli._ingest_uow(database, contour.tenant_id) as uow:
        cursor = await uow.execute(
            "select id from public.client where legal_name = %s", (SAME_NAME,)
        )
        return [(uuid.UUID(str(row[0])),) for row in await cursor.fetchall()]


# ---------------------------------------------------------------------------
# Нормализация — те же решения, что у каналов, и граница названа
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_the_email_is_compared_in_lower_case_like_the_channels_do(
    database: Database, contour: Contour
) -> None:
    (found,) = await _match(database, contour, RowIdentities(row=7, email="  INFO@Vetropark.RU "))
    assert found.client_id == contour.client_a, found
    assert found.identity_value == EMAIL_A, "значение совпадения — нормализованное, как в identity"


@pytest.mark.db
async def test_the_phone_is_compared_as_written_because_the_product_has_no_normalisation(
    database: Database, contour: Contour
) -> None:
    """``D-09-12``: нормализации номеров в продукте нет вовсе — импорт её не заводит.

    Номер с пробелами и дефисами НЕ совпадает с ``+74950000000``, и это
    объявленная граница, а не дефект: заведи импорт свою нормализацию — она
    стала бы вторым правилом рядом с точным сравнением телефонии.
    """
    (found,) = await _match(database, contour, RowIdentities(row=8, phone="+7 495 000-00-00"))
    assert found.client_id is None, (
        "импорт нормализует номер, а телефония сравнивает точной строкой: два правила"
    )


# ---------------------------------------------------------------------------
# Сводка: третьим держателем инварианта
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_the_summary_adds_up_with_matches_and_conflicts(
    database: Database, contour: Contour
) -> None:
    results = await _match(
        database,
        contour,
        RowIdentities(row=2, email=EMAIL_A),
        RowIdentities(row=3, email="new@example.test"),
        RowIdentities(row=4, email=EMAIL_A, phone=PHONE_B),
    )
    rows = [Row(number=n, values=()) for n in (2, 3, 4)]
    summary = summarise(rows, match_problems(results), matched_rows(results))
    assert (summary.will_create, summary.will_match, summary.will_skip) == (1, 1, 1), summary
    assert summary.will_create + summary.will_match + summary.will_skip == len(rows)


# ---------------------------------------------------------------------------
# Форма: тот же запрос, без импорта из каналов, закрытый словарь на сервере
# ---------------------------------------------------------------------------


def _string_literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text("utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_the_query_repeats_the_form_of_the_channel_identity_query() -> None:
    """Запрос повторяет форму ``_IDENTITY_SQL`` каналов, меняя только ``kind``.

    Разбором литералов, а не поиском по тексту: докстрока модуля ЦИТИРУЕТ форму,
    и поиск по тексту был бы зелен на цитате.
    """
    literals = "".join(_string_literals(MATCH_SOURCE))
    module = ast.parse(MATCH_SOURCE.read_text("utf-8"))
    docstring = ast.get_docstring(module) or ""
    body = literals.replace(docstring, "")
    missing = [piece for piece in QUERY_FORM if piece not in body]
    assert not missing, f"запрос сопоставления отошёл от формы _IDENTITY_SQL каналов: {missing}"


def test_the_match_module_imports_nothing_from_the_channels() -> None:
    """Форма копируется, а не импортируется: зависимость импорта от канала бессмысленна."""
    tree = ast.parse(MATCH_SOURCE.read_text("utf-8"))
    imported = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    offenders = [name for name in imported if any(name.startswith(pkg) for pkg in CHANNEL_PACKAGES)]
    assert offenders == [], f"сопоставление импортирует из канала: {offenders}"


def test_the_dictionary_of_identity_kinds_is_closed_and_lives_on_the_server() -> None:
    """Виды идентичности и их слова — ОДИН словарь на сервере (P10-19)."""
    assert set(IDENTITY_LABELS) == set(IDENTITY_KINDS) == {"email", "phone", "account"}
    for kind in IDENTITY_KINDS:
        label = identity_label(kind, "x")
        assert label.startswith(IDENTITY_LABELS[kind]) and label.endswith(": x"), label
        assert not any("a" <= char.lower() <= "z" for char in IDENTITY_LABELS[kind]), label
    with pytest.raises(KeyError):
        identity_label("similarity", "0.7")


# ---------------------------------------------------------------------------
# Граница записи identity — расширена ПИСЬМЕННО
# ---------------------------------------------------------------------------


def test_the_identity_write_boundary_names_the_import_writer() -> None:
    """Объявление в ``triage_attach.py`` и гейт знают о писателе плана ``10-16``.

    Гейт, обойдённый молча, перестаёт быть границей. Обе половины: докстрока
    владельца границы называет импорт и план, гейт разрешает путь по имени.
    """
    declaration = ast.get_docstring(ast.parse(TRIAGE_SOURCE.read_text("utf-8"))) or ""
    assert "10-16" in declaration and "import" in declaration.lower(), (
        "докстрока triage_attach.py не называет второго писателя identity (импорт, план 10-16)"
    )
    gate = BOUNDARY_GATE.read_text("utf-8")
    assert '"app/commands/import_"' in gate, (
        "гейт test_identity_boundary_is_declared не знает о писателе импорта: "
        "граница будет обойдена молча в день, когда import.apply напишет identity"
    )


# ---------------------------------------------------------------------------
# Право client:import — первая половина (декларация)
# ---------------------------------------------------------------------------


def test_the_import_right_is_declared_for_admin_and_head_and_not_for_manager_or_agent() -> None:
    """Массовая заливка меняет состав контура, а не одну карточку."""
    right = capability(IMPORT_CAPABILITY)
    for role in GRANTED_ROLES:
        assert right in capabilities_of(role), f"{role} не получил {IMPORT_CAPABILITY}"
    for role in DENIED_ROLES:
        assert right not in capabilities_of(role), f"{role} получил {IMPORT_CAPABILITY}"
