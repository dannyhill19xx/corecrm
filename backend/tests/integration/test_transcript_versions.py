"""Блокирующая задача А: выданная ссылка переживает перепрогон. УЗЛОВ ДВА.

**Почему два, а не один.** Свойств здесь ДВА, и они независимы:

1. **Прежний адрес резолвится в ПРЕЖНИЙ текст.** Держит это отсутствие
   ``grant update`` на append-only ``public.content_span`` плюс то, что
   провенанс (``_SPAN_SQL``) по версии нарезки НЕ фильтрует. Перепрогон кладёт
   новые спаны РЯДОМ, со сдвигом ``ord``, и старые остаются нетронутыми.
2. **ASK после перепрогона цитирует НОВЫЙ текст.** Держит это соединение
   корпусного запроса с ТЕКУЩЕЙ версией расшифровки по диапазону
   ``ord_from``/``ord_to``.

**Форма отказа известна заранее и предъявляется пробой:** снять соединение в
корпусе — узел первый остаётся ЗЕЛЁНЫМ, краснеет только второй. Один узел на
оба свойства доказывал бы половину и молчал бы о второй; ровно так фаза 8
потеряла ``D-17``.

ПОЧЕМУ УЗЕЛ ВТОРОЙ ИСПОЛНЯЕТ SQL ВОРКЕРА, А НЕ СВОЙ
----------------------------------------------------

Корпус — вход grounding-индекса ASK, и живёт он в ``worker/src/corecrm_worker/
corpus.py``. Колесо воркера в окружение бэкенда не ставится (``D-16``), значит
импортировать запрос нельзя. Написать здесь его копию было бы ХУЖЕ, чем не
писать узла вовсе: копия зеленела бы при снятом соединении в продукте — то есть
проба срывом прошла бы мимо, и узел доказывал бы работу собственной копии.

Поэтому текст запроса ЧИТАЕТСЯ ИЗ ИСХОДНИКА воркера разбором — тот же приём и
тот же довод, что у ``tests/unit/test_chunker_version_agreement.py`` и
``tests/boundary/test_transcript_has_no_reliability_mark.py``. Подстановки
f-строки резолвятся константами ТОГО ЖЕ модуля, и отдельный узел проверяет, что
прочитанное не выродилось в пустоту.

ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается ПОВЕДЕНИЕ на настоящем PostgreSQL под настоящей RLS: политики,
гранты, исполнимость соединения. **Не** доказывается ответ живой модели: ASK
здесь представлен своим КОРПУСОМ — множеством фрагментов, из которых он только и
может цитировать. Пройти по всей цепочке до текста ответа значило бы поставить
узел блокирующей задачи в зависимость от поднятого воркера и от разброса
генерации; корпус же отвечает на тот же вопрос точно и детерминированно.

Форма мест фильтрации (их четыре, три соединены, одно освобождено проверяемым
предикатом) — предмет ``tests/boundary/test_current_transcript_join.py``.
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.queries.history_feed import history_window
from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    record_transcript,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from tests.integration import test_rls

pytestmark = [pytest.mark.slow, pytest.mark.db]

app_role_url = test_rls.app_role_url
database = test_rls.database

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
WORKER_CORPUS: Final[Path] = REPO_ROOT / "worker" / "src" / "corecrm_worker" / "corpus.py"

#: Текст ПЕРВОЙ расшифровки. Слово-маркер («тридцатого») не встречается ни во
#: второй, ни в письме: по нему узел отличает тексты, а не по длине строки.
FIRST_TEXT: Final = "Приёмку по договору закрываем тридцатого апреля."

#: Текст ПЕРЕПРОГОНА. Тот же разговор, распознанный заново.
SECOND_TEXT: Final = "Приёмку по договору перенесли на пятнадцатое мая."

#: Письмо того же клиента — источник БЕЗ звука. Нужно затем, чтобы соединение с
#: версией расшифровки не вырезало из индекса половину продукта.
EMAIL_BODY: Final = "Акт по договору подряда вышлем в тот же день."

MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a83",
    quantization="fp32",
    package_version="onnx-asr-0.12.0",
)

COUNTERPART: Final = "+74999999101"
CALL_KEY: Final = "1773572651.4417"


# ---------------------------------------------------------------------------
# Чтение запроса воркера ТЕКСТОМ
# ---------------------------------------------------------------------------
def _module_constants(tree: ast.AST) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in ast.iter_child_nodes(tree):
        target: ast.expr | None = None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        value = getattr(node, "value", None)
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant):
            if isinstance(value.value, str):
                found[target.id] = value.value
    return found


def worker_sql(name: str) -> str:
    """Текст запроса воркера по имени константы. Разбором, а не срезом строки.

    Срез по кавычкам сломался бы о первую же правку отступов и сломался бы
    МОЛЧА — отдав кусок запроса, который сервер отвергнет по синтаксису, то есть
    покрасив узел не на его предмете.
    """
    assert WORKER_CORPUS.is_file(), f"исходника корпуса нет: {WORKER_CORPUS}"
    tree = ast.parse(WORKER_CORPUS.read_text("utf-8"), filename=WORKER_CORPUS.name)
    constants = _module_constants(tree)
    for node in ast.walk(tree):
        target = None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id != name:
            continue
        value = getattr(node, "value", None)
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        if isinstance(value, ast.JoinedStr):
            return "".join(
                str(piece.value) if isinstance(piece, ast.Constant) else constants[piece.value.id]  # type: ignore[union-attr]
                for piece in value.values
            )
    raise AssertionError(f"в {WORKER_CORPUS.name} нет объявления {name}")


# ---------------------------------------------------------------------------
# Контур
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Contour:
    """Тенант с клиентом, звонком и письмом того же клиента."""

    tenant_id: uuid.UUID
    actor: Actor
    client_id: uuid.UUID
    call_row_id: uuid.UUID
    call_interaction_id: uuid.UUID
    mail_interaction_id: uuid.UUID


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение ВЛАДЕЛЬЦА: им узел строит контур и убирает его."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def contour(owner: psycopg.Connection[TupleRow]) -> Iterator[Contour]:
    """Звонок со строкой ленты плюс письмо с фрагментом — оба у одного клиента.

    Письмо здесь не для полноты: без него узел «источники без звука не выпали»
    был бы вакуумным — он утверждал бы отсутствие потери в корпусе, в котором
    терять нечего.
    """
    tenant_id, user_id, role_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    call_row_id, call_interaction_id = uuid.uuid4(), uuid.uuid4()
    mail_interaction_id = uuid.uuid4()
    started = datetime(2026, 9, 18, 9, 30, tzinfo=UTC)

    actor = Actor(
        kind="human",
        id=UserId(user_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )
    try:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"tv-{tenant_id.hex[:12]}", "Тенант перепрогона"),
        )
        owner.execute(
            "insert into app.role (id, tenant_id, code, display_name)"
            " values (%s, %s, 'admin', 'Администратор')",
            (role_id, tenant_id),
        )
        owner.execute(
            "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
            " values (%s, %s, %s, 'Ответственный', %s)",
            (user_id, tenant_id, f"tv-{user_id.hex[:10]}@example.test", role_id),
        )
        owner.execute(
            "insert into public.client"
            " (id, tenant_id, legal_name, short_name, responsible_user_id)"
            " values (%s, %s, 'ООО «Перепрогон»', 'Перепрогон', %s)",
            (client_id, tenant_id, user_id),
        )
        owner.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, 'Марина Соколова')",
            (contact_id, tenant_id, client_id),
        )
        owner.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'phone', %s)",
            (uuid.uuid4(), tenant_id, contact_id, COUNTERPART),
        )
        owner.execute(
            "insert into public.interaction"
            " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
            "  subject, body, external_id, record_class)"
            " values (%s, %s, %s, %s, 'call', 'in', %s, null, '', %s, 'observed')",
            (call_interaction_id, tenant_id, client_id, contact_id, started, CALL_KEY),
        )
        owner.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
            "  record_class, title)"
            " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s)",
            (
                uuid.uuid4(),
                tenant_id,
                client_id,
                started,
                call_interaction_id,
                f"Звонок с {COUNTERPART}",
            ),
        )
        owner.execute(
            "insert into app.call"
            " (id, tenant_id, client_id, interaction_id, call_id, direction, counterpart,"
            "  started_at, transcript_state)"
            " values (%s, %s, %s, %s, %s, 'in', %s, %s, 'queued')",
            (
                call_row_id,
                tenant_id,
                client_id,
                call_interaction_id,
                CALL_KEY,
                COUNTERPART,
                started,
            ),
        )
        # Письмо того же клиента — источник БЕЗ звука, со своим фрагментом.
        owner.execute(
            "insert into public.interaction"
            " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
            "  subject, body, record_class)"
            " values (%s, %s, %s, %s, 'email', 'in', %s, 'Сроки приёмки', %s, 'observed')",
            (
                mail_interaction_id,
                tenant_id,
                client_id,
                contact_id,
                started,
                EMAIL_BODY,
            ),
        )
        owner.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
            "  record_class, title)"
            " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', 'Сроки приёмки')",
            (uuid.uuid4(), tenant_id, client_id, started, mail_interaction_id),
        )
        owner.execute(
            "insert into public.content_span"
            " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
            "  record_class, char_from, char_to, quote, text)"
            " values (%s, %s, 'email', %s, 0, %s, %s, 'observed', 0, %s, %s, %s)",
            (
                uuid.uuid4(),
                tenant_id,
                mail_interaction_id,
                ACTIVE_CHUNKER_VERSION,
                client_id,
                len(EMAIL_BODY),
                EMAIL_BODY,
                EMAIL_BODY,
            ),
        )
        yield Contour(
            tenant_id=tenant_id,
            actor=actor,
            client_id=client_id,
            call_row_id=call_row_id,
            call_interaction_id=call_interaction_id,
            mail_interaction_id=mail_interaction_id,
        )
    finally:
        owner.execute("alter table public.history_event disable trigger user")
        try:
            for statement in (
                "delete from app.call_reply where tenant_id = %s",
                "delete from app.call_transcript where tenant_id = %s",
                "delete from app.call where tenant_id = %s",
                "delete from public.content_span where tenant_id = %s",
                "delete from public.history_event where tenant_id = %s",
                "delete from public.interaction where tenant_id = %s",
                "delete from public.identity where tenant_id = %s",
                "delete from public.contact where tenant_id = %s",
                "delete from public.client where tenant_id = %s",
                "delete from app.app_user where tenant_id = %s",
                "delete from app.role where tenant_id = %s",
                "delete from app.tenant where id = %s",
            ):
                owner.execute(statement, (tenant_id,))
        finally:
            owner.execute("alter table public.history_event enable trigger user")


def _track(text: str) -> RecognisedTrack:
    """Одна дорожка с одной репликой — ровно то, что нужно для сверки ТЕКСТА."""
    words = text.split()
    return RecognisedTrack(
        side="client",
        author="Марина Соколова",
        model=MODEL,
        replies=(
            RecognisedReply(
                side="client",
                ts_from=12.5,
                ts_to=19.0,
                text=text,
                tokens=tuple(
                    RecognisedToken(text=word, at=12.5 + index * 0.4)
                    for index, word in enumerate(words)
                ),
            ),
        ),
    )


async def _transcribe(database: Database, contour: Contour, text: str) -> Any:
    async with database.unit_of_work(contour.actor) as uow:
        return await record_transcript(
            uow,
            tenant_id=contour.tenant_id,
            call_uuid=contour.call_row_id,
            tracks=(_track(text),),
            transcript_state="done",
        )


def _spans_of_the_call(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[uuid.UUID, int, str]]:
    rows = owner.execute(
        "select id, ord, quote from public.content_span"
        " where tenant_id = %s and source_id = %s order by ord",
        (contour.tenant_id, contour.call_interaction_id),
    ).fetchall()
    return [(uuid.UUID(str(row[0])), int(row[1]), str(row[2])) for row in rows]


def corpus_quotes(app_role_url: str, contour: Contour) -> list[str]:
    """Цитаты корпуса клиента — ЗАПРОСОМ ВОРКЕРА, исполненным ролью приложения.

    Контекст ставится ровно так же, как его ставит сам воркер: тенант и режим
    видимости ``tenant``, оба ``set_config(..., true)``, то есть транзакционно.
    Соединение НЕ в autocommit — иначе контекст исчез бы до запроса, корпус
    оказался бы пуст, и узел покраснел бы не на своём предмете.

    **Скоуп едет СПИСКОМ, а не одним идентификатором** (``D-10-25`` исход 1):
    продуктовый предикат — ``s.subject_id = any(%s::uuid[])``, и одиночная
    строка на этом месте отвергается базой (``malformed array literal``).
    Объединений обстановка этого файла не делает, поэтому звено здесь одно — но
    ЗВЕНО СПИСКА: форму параметра задаёт запрос, а не длина цепочки.
    """
    sql = worker_sql("_SPANS")
    assert "content_span" in sql, sql
    with psycopg.connect(app_role_url) as conn:
        conn.execute("select set_config('app.tenant_id', %s, true)", (str(contour.tenant_id),))
        conn.execute("select set_config('app.visibility_scope', 'tenant', true)")
        rows = conn.execute(
            sql, (str(contour.tenant_id), [str(contour.client_id)], ACTIVE_CHUNKER_VERSION)
        ).fetchall()
        conn.rollback()
    return [str(row[2]) for row in rows]


# ---------------------------------------------------------------------------
# 0. Канарейка чтения: узел читает НАСТОЯЩИЙ запрос воркера
# ---------------------------------------------------------------------------
def test_the_worker_query_is_read_whole_and_not_as_a_shred() -> None:
    """Прочитанный запрос узнаваем: таблица, фильтр версии и соединение.

    Без этого утверждения узел второй был бы зелен на пустой строке: пустой
    запрос вернул бы ноль строк, и «старого текста в корпусе нет» оказалось бы
    правдой по причине, не имеющей отношения к предмету. Случай №4 каталога
    проб.
    """
    sql = worker_sql("_SPANS")
    assert "public.content_span" in sql
    assert "chunker_version = %s" in sql
    assert "'observed'" in sql, "подстановка f-строки не резолвилась — прочитан не запрос"

    document = worker_sql("_DOCUMENT_SPANS")
    assert "'document'" in document, "подстановка вида источника не резолвилась"


# ---------------------------------------------------------------------------
# 1. УЗЕЛ ПЕРВЫЙ: прежний адрес ведёт в ПРЕЖНИЙ текст
# ---------------------------------------------------------------------------
async def test_a_link_issued_before_the_rerun_still_resolves_to_the_old_text(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Выдать спан → перепрогнать → разрешить ПРЕЖНИЙ адрес → сверить ТЕКСТ.

    Сверяется именно ТЕКСТ цитаты, а не факт «ссылка разрешилась»: адрес,
    отдающий НОВЫЙ текст, тоже разрешается — и выглядит исправным. Человек
    получил бы цитату, которой в момент выдачи ссылки не существовало.

    **Проба срывом:** положить новую версию ПОВЕРХ прежней (тем же ``ord``, той
    же версией нарезки) — узел обязан покраснеть. Исход пробы записан в SUMMARY
    плана ``09-08``.
    """
    first = await _transcribe(database, contour, FIRST_TEXT)
    assert first.spans_written == 1, first
    issued = _spans_of_the_call(owner, contour)
    assert [quote for _id, _ord, quote in issued] == [FIRST_TEXT]
    issued_id = issued[0][0]

    second = await _transcribe(database, contour, SECOND_TEXT)
    assert second.redone is True
    assert second.ord_from == 1, f"перепрогон лёг ПОВЕРХ прежнего: ord_from={second.ord_from}"

    async with database.unit_of_work(contour.actor) as uow:
        page = await history_window(uow, ClientId(contour.client_id), span_id=issued_id)

    assert page.span is not None, (
        "прежний адрес не разрешился вовсе — перепрогон расстрелял выданную ссылку"
    )
    assert page.span.quote == FIRST_TEXT, (
        f"прежний адрес отдал {page.span.quote!r} вместо {FIRST_TEXT!r}: цитата, на "
        f"которую уже сослались, изменилась задним числом"
    )


async def test_the_rerun_leaves_both_versions_side_by_side_in_the_table(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Спанов после перепрогона ДВА, и признак текущей ровно у одной версии.

    Числа, а не «строки остались»: перепрогон, удаливший прежние спаны, дал бы
    один спан и зелёный узел на любом утверждении о существовании.
    """
    await _transcribe(database, contour, FIRST_TEXT)
    await _transcribe(database, contour, SECOND_TEXT)

    spans = _spans_of_the_call(owner, contour)
    assert [(ord_, quote) for _id, ord_, quote in spans] == [
        (0, FIRST_TEXT),
        (1, SECOND_TEXT),
    ], spans

    versions = owner.execute(
        "select is_current, redone, ord_from, ord_to from app.call_transcript"
        " where tenant_id = %s order by made_at",
        (contour.tenant_id,),
    ).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in versions] == [
        (False, False, 0, 0),
        (True, True, 1, 1),
    ], versions


# ---------------------------------------------------------------------------
# 2. УЗЕЛ ВТОРОЙ: корпус ASK держит только ТЕКУЩУЮ версию
# ---------------------------------------------------------------------------
async def test_after_the_rerun_the_corpus_carries_the_new_text_and_not_the_old(
    database: Database, app_role_url: str, contour: Contour
) -> None:
    """Корпус, из которого ASK только и может цитировать, знает НОВЫЙ текст.

    **Этот узел не дублирует первый, и проба это доказывает:** сними соединение
    с версией расшифровки в ``worker/corpus.py`` — узел первый остаётся
    ЗЕЛЁНЫМ (провенанс по версии не фильтрует вовсе), краснеет только этот.
    Исход пробы записан в SUMMARY плана ``09-08``.

    Утверждаются ОБЕ половины. Наличие нового текста без отсутствия старого
    зелено и на корпусе, где лежат обе расшифровки разом, — то есть ровно на том
    дефекте, ради которого соединение и написано.
    """
    await _transcribe(database, contour, FIRST_TEXT)
    quotes = corpus_quotes(app_role_url, contour)
    assert FIRST_TEXT in quotes, quotes

    await _transcribe(database, contour, SECOND_TEXT)
    quotes = corpus_quotes(app_role_url, contour)
    assert SECOND_TEXT in quotes, f"новой расшифровки в корпусе нет: {quotes}"
    assert FIRST_TEXT not in quotes, (
        f"в корпусе лежат ОБЕ расшифровки: {quotes}. ASK ответит по старому и новому "
        f"тексту разом, и ответ будет выглядеть исправным"
    )


async def test_a_source_without_sound_never_falls_out_of_the_corpus(
    database: Database, app_role_url: str, contour: Contour
) -> None:
    """Письмо остаётся в корпусе и ДО перепрогона, и ПОСЛЕ него.

    У письма строки версии расшифровки нет вовсе, соединение отдаёт ``null`` —
    и такой спан обязан пройти. Без этого узла фаза 9 молча вырезала бы из
    индекса половину продукта: отказ выглядел бы как «ASK не знает переписки»,
    то есть как поломка совсем в другом месте.
    """
    assert EMAIL_BODY in corpus_quotes(app_role_url, contour)

    await _transcribe(database, contour, FIRST_TEXT)
    await _transcribe(database, contour, SECOND_TEXT)

    quotes = corpus_quotes(app_role_url, contour)
    assert EMAIL_BODY in quotes, (
        f"фрагмент письма выпал из корпуса после соединения с версией расшифровки: {quotes}"
    )
    assert len(quotes) == 2, f"в корпусе {len(quotes)} фрагментов вместо двух: {quotes}"


# ---------------------------------------------------------------------------
# 3. Право, которым держится узел первый
# ---------------------------------------------------------------------------
def test_the_application_role_still_cannot_update_a_single_span(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``grant update`` на ``public.content_span`` не появился — и не появится.

    Это и есть рубеж, на котором держится узел первый: пометить прежний спан
    устаревшим роль приложения физически не может, и перепрогону остаётся
    единственный путь — положить новую версию РЯДОМ.

    Узел-двойник живёт в ``tests/integration/test_telephony_schema.py`` (план
    ``09-06``) и утверждает то же про ревизию. Здесь утверждение стоит рядом со
    свойством, которое из него следует: разнесённые, они читаются как два
    разных факта, и первый снимут, не заметив второго.
    """
    rows = owner.execute(
        "select privilege_type from information_schema.column_privileges"
        " where table_schema = 'public' and table_name = 'content_span'"
        "   and grantee = 'corecrm_app' and privilege_type = 'UPDATE'"
    ).fetchall()
    assert rows == [], f"роль приложения получила update на append-only фрагмент: {rows}"
