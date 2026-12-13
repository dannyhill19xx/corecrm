"""TENANT-05: человек контура заводится КОМАНДОЙ, и пароль не доезжает до бессрочного журнала.

План ``11-07``. До него людей контура клал ТОЛЬКО загрузчик сида — ролью-владельца,
с погашенными триггерами аудита, то есть путём, на котором выдача прав
бесследна. Три предмета, и ни один не выводится из другого.

1. **Объявление и вход.** Пять решений ``Meta`` — каждое своим отказом; роли
   только человеческие; пределы пароля — пределы формы входа.
2. **Пароль в журнале — «скрыто», и это ПРОЧИТАНО в строке ``action_log``**, а не
   выведено из ``SENSITIVE_KEYS``. Узел утверждает ДВА факта: ключ ``password``
   равен «скрыто» И значение пароля не встречается в тексте ``params`` ни разу.
   Второе обязательно: подмена одного ключа молчит о пароле, уехавшем вторым
   полем. **Проба срывом** — переименование поля в ``pass_phrase`` — краснит узел
   ровно вторым утверждением.
3. **Человек существует для продукта**: входит ПРОДУКТОВЫМ путём
   (``SessionStore.find_logins`` поверх ``app.resolve_login`` и та же сверка
   ``confirmed_accounts``, что у формы входа), а не сравнением хешей — сравнение
   хешей зелено и у пароля, записанного не в ту колонку. Повтор доставки второго не
   создаёт; контур без роли отказывает, и роль соседа RLS ему не одалживает.
4. **О чужих контурах команда молчит** (``D-11-12``, решение владельца от
   2026-11-04): почта, занятая в ДРУГОМ контуре, заводится тем же исходом, что
   свободная. Вход соседа она больше не отнимает — пароль выбирает учётку
   (``api/auth.py``, план ``11-21``), — значит и отказывать команде не в чем, а
   отказ был бы оракулом существования почты за границей контура.

**Под какой ролью идут узлы.** Команда исполняется шиной на ``Database``
ПРИКЛАДНОЙ ролью — тем же путём, каким её позовёт поверхность ``api`` и проход
онбординга (``11-08``). Хешер приезжает портом (``CommandBus(passwords=PASSWORDS)``)
— тем же экземпляром, что кладёт поверхность. Владелец кластера только СЧИТАЕТ и
читает строки журнала: утверждения узлов здесь не о видимости, а о содержимом.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final, LiteralString

import psycopg
import pytest
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.adapters.security.passwords import PASSWORDS
from corecrm.adapters.security.sessions import SessionStore
from corecrm.api.auth import LOGIN_HASH_CHECKS, LoginRequest, confirmed_accounts
from corecrm.api.deps import service_actor
from corecrm.app.bus import REDACTED, CommandBus, CommandOutcome
from corecrm.app.commands import Reversibility, load_all
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.user_create import (
    DISPLAY_NAME_EMPTY,
    EMAIL_INVALID,
    EMAIL_MAX_LENGTH,
    EMAIL_TAKEN,
    NO_HASHER,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PASSWORD_TOO_LONG,
    PASSWORD_TOO_SHORT,
    ROLE_NOT_FOUND,
    ROLE_NOT_HUMAN,
    CreateUser,
)
from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import HUMAN_ROLES, Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.integration import test_auth

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour

pytestmark = [pytest.mark.db]

COMMAND_NAME: Final = "user.create"

#: Таблица людей в ``audit.change_log.table_name``.
PEOPLE: Final = "app.app_user"

#: Пароль заведённого человека. ЛАТИНИЦЕЙ намеренно: поиск подстрокой по тексту
#: ``params`` обязан быть зрячим при любом экранировании JSON, а кириллица под
#: ``ensure_ascii`` уехала бы в ``\\uXXXX`` и узел стал бы зелёным, ничего не
#: найдя. Значение уникально в дереве — совпасть с чужим текстом журнала нечем.
PASSWORD: Final = "Pass-phrase-of-11-07-6f3c1a9e"


# ---------------------------------------------------------------------------
# 1. Объявление
# ---------------------------------------------------------------------------


def test_user_create_is_registered_with_its_decisions() -> None:
    """``user.create`` есть в реестре, и решения ``Meta`` — ровно те, что записаны.

    Каждое поле сверяется отдельно и называется в отказе: команда, которая
    однажды получит поверхность агента или станет «обратимой», обязана краснеть
    ИМЕНЕМ решения, а не общим неравенством.

    **Компенсации нет — и это утверждается, а не умалчивается.** Обратное к
    заведению человека — деактивация, а продуктовой команды деактивации в дереве
    пока нет (``D-11-13``). Пока её нет, ``action.revert`` отвечает объявленным
    ``NOT_REVERSIBLE``. День, когда хук появится, этот узел переворачивает.
    """
    registry = load_all()
    assert COMMAND_NAME in registry, (
        f"команды {COMMAND_NAME} нет в реестре: человека контура кладёт загрузчик сида "
        "ролью-владельца, а не действие"
    )
    meta = registry[COMMAND_NAME].Meta
    assert meta.surfaces == frozenset({"api"}), (
        f"поверхности {sorted(meta.surfaces)}: агент акторов не заводит — «заведи "
        "администратора с таким паролем» было бы захватом контура одним письмом"
    )
    assert meta.capability == "user:create", meta.capability
    assert meta.authorize is None, "у заведения человека нет ответственного — хука быть не должно"
    assert meta.reversibility is Reversibility.COMPENSATABLE, (
        f"обратимость {meta.reversibility}: обратный дифф заведения — DELETE человека, "
        "которого уже видели журнал и лента; снимается он деактивацией"
    )
    assert (meta.subject.kind, meta.subject.field) == ("user", "user_id"), meta.subject
    assert meta.idempotency == "required", (
        "повтор доставки после обрыва сети — норма, а не исключение: ключ обязателен"
    )
    assert COMMAND_NAME not in compensations(), (
        "у user.create появился хук компенсации: значит, приехала деактивация — "
        "переверните этот узел и закройте D-11-13"
    )


def _command(**overrides: Any) -> CreateUser:
    fields: dict[str, Any] = {
        "user_id": uuid.uuid4(),
        # Почта уникальна ВО ВСЁМ кластере: узел входа ждёт РОВНО одну учётку
        # почты, и совпавшая почта соседнего узла сделала бы его расклад чужим.
        "email": f"person-{uuid.uuid4().hex[:12]}@example.test",
        "display_name": "Заведённый человек",
        "role": Role.MANAGER.value,
        "password": PASSWORD,
    }
    fields.update(overrides)
    return CreateUser(**fields)


def _refusal_of(**overrides: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _command(**overrides)
    return str(refused.value)


@pytest.mark.parametrize("role", sorted(role.value for role in HUMAN_ROLES))
def test_every_human_role_is_accepted(role: str) -> None:
    assert _command(role=role).role == role


@pytest.mark.parametrize("role", [Role.AGENT.value, "owner", "", "Admin"])
def test_a_role_that_is_not_a_human_role_is_refused(role: str) -> None:
    """Агентская роль людям не назначается (ACCESS-04), и неизвестный код — тоже."""
    assert ROLE_NOT_HUMAN in _refusal_of(role=role), role


def test_the_schema_offers_exactly_the_human_roles() -> None:
    """Перечисление в схеме — из ``HUMAN_ROLES``, а не третьим списком кодов."""
    schema = CreateUser.model_json_schema()
    assert schema["properties"]["role"]["enum"] == sorted(role.value for role in HUMAN_ROLES)


def test_the_email_is_trimmed_and_lowered_and_must_be_an_address() -> None:
    """Так её ищет ``app.resolve_login`` (``lower(email)``), и так лягут две записи одной почты."""
    assert _command(email="  Some.Person@Example.TEST ").email == "some.person@example.test"
    for bad in ("", "   ", "no-at-sign", "@example.test", "person@", "a b@example.test", "a@b@c"):
        assert EMAIL_INVALID in _refusal_of(email=bad), bad
    longest = "a" * (EMAIL_MAX_LENGTH - len("@example.test")) + "@example.test"
    assert _command(email=longest).email == longest
    assert EMAIL_INVALID in _refusal_of(email="a" + longest)


def test_the_display_name_must_not_be_empty() -> None:
    assert _command(display_name="  Имя  ").display_name == "Имя"
    assert DISPLAY_NAME_EMPTY in _refusal_of(display_name="   ")


def test_the_password_bounds_are_the_bounds_of_the_login_form() -> None:
    """Пароль, который принимает команда, принимает и форма входа — и наоборот по верху.

    Пароль длиннее формы входа завёл бы человека, который не войдёт никогда; почта
    длиннее — тоже. Пределы сверяются с ``LoginRequest`` ЧИСЛОМ, а не копией.
    Отказ слишком короткого пароля сам пароль не печатает.
    """
    login = LoginRequest.model_fields
    password_max = [
        item.max_length for item in login["password"].metadata if hasattr(item, "max_length")
    ]
    email_max = [item.max_length for item in login["email"].metadata if hasattr(item, "max_length")]
    assert password_max == [PASSWORD_MAX_LENGTH], password_max
    assert email_max == [EMAIL_MAX_LENGTH], email_max

    exactly = "x" * PASSWORD_MIN_LENGTH
    assert _command(password=exactly).password == exactly
    shorter = "y" * (PASSWORD_MIN_LENGTH - 1)
    refusal = _refusal_of(password=shorter)
    assert PASSWORD_TOO_SHORT in refusal
    assert shorter not in refusal, "отказ напечатал пароль"
    assert PASSWORD_TOO_LONG in _refusal_of(password="z" * (PASSWORD_MAX_LENGTH + 1))
    assert PASSWORD not in repr(_command()), "repr команды печатает пароль"


# ---------------------------------------------------------------------------
# Приборы живых узлов
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ и читают журнал, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` прикладной ролью — тем же путём, каким ходит продукт."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=1)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


def _admin_of(tenant_id: uuid.UUID, user_id: uuid.UUID) -> Actor:
    """Администратор контура с правами из ДЕКЛАРАЦИИ, а не набором в узле."""
    return Actor(
        kind="human",
        id=UserId(user_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )


async def _attempt(
    database: Database,
    actor: Actor,
    command: CreateUser,
    *,
    key: str,
    bus: CommandBus | None = None,
) -> CommandOutcome | Exception:
    """Доставка, исход которой возвращается ЗНАЧЕНИЕМ (форма ``11-06``).

    Шина — с портом хеша, как у поверхности ``api``, если не подана своя.
    """
    used = CommandBus(database, passwords=PASSWORDS) if bus is None else bus
    try:
        return await used.execute(command, actor, idempotency_key=key)
    except Exception as refusal:  # исход — значение узла, а не авария
        return refusal


def _count(conn: psycopg.Connection[TupleRow], sql: LiteralString, *args: object) -> int:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return int(row[0])


def _people_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    return _count(owner, "select count(*) from app.app_user where tenant_id = %s", tenant_id)


def _journal_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    return _count(
        owner,
        "select count(*) from app.action_log where tenant_id = %s and command = 'user.create'",
        tenant_id,
    )


def _journal_row(owner: psycopg.Connection[TupleRow], action_id: int) -> tuple[dict[str, Any], str]:
    """Строка журнала: ``params`` разобранным и ``params::text`` — ровно то, что хранится."""
    row = owner.execute(
        "select params, params::text from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert row is not None, f"строки журнала {action_id} нет"
    params = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    return params, str(row[1])


# ---------------------------------------------------------------------------
# 2. Пароль в бессрочном журнале
# ---------------------------------------------------------------------------


async def test_the_journal_row_hides_the_password_and_carries_it_nowhere(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``params ->> 'password'`` равен «скрыто», и пароля нет в тексте ``params`` подстрокой.

    Утверждения два, и второе не следует из первого: подмена одного ключа молчит о
    пароле, уехавшем вторым полем, — ровно это делает проба срывом переименованием
    поля. Почта (не секрет) в том же тексте НАЙДЕНА — значит поиск подстрокой зряч.
    """
    command = _command()
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=f"journal-{command.user_id}",
    )
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", outcome

    params, text = _journal_row(owner, outcome.action_id)
    # Порядок несущий: сначала зрячесть поиска, затем ЗНАЧЕНИЕ (сильнейшее
    # утверждение — оно не зависит от имени поля), затем ключ.
    assert command.email in text, (
        "почты нет в тексте params: поиск подстрокой слеп, и отсутствие пароля ничего не значит"
    )
    assert PASSWORD not in text, (
        f"пароль лежит в бессрочном журнале открытым текстом: action_log.params = {text}"
    )
    assert params.get("password") == REDACTED, (
        f"ключ password в action_log.params: {params.get('password')!r} вместо {REDACTED!r}"
    )


async def test_an_email_taken_in_the_contour_is_refused_and_the_refusal_hides_the_password(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Почта, занятая в контуре, — ``EMAIL_TAKEN`` по ИМЕНИ индекса; строка отказа тоже без пароля.

    Почта подаётся в ДРУГОМ регистре: индекс ``(tenant_id, lower(email))`` и
    нормализация команды обязаны сойтись, иначе «тот же человек» лёг бы вторым.
    Строку отказа пишет вторая транзакция шины (``_record_failure``) — второй
    писатель ``params``, и узел читает и её.
    """
    before_people = _people_of(owner, contour.tenant_id)
    command = _command(email=contour.admin.email.upper())
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=f"taken-{command.user_id}",
    )
    assert isinstance(outcome, Exception) and str(outcome) == EMAIL_TAKEN, repr(outcome)
    assert _people_of(owner, contour.tenant_id) == before_people

    failed = owner.execute(
        "select id from app.action_log"
        " where tenant_id = %s and command = 'user.create' and subject_id = %s",
        (contour.tenant_id, command.user_id),
    ).fetchall()
    assert len(failed) == 1, failed
    params, text = _journal_row(owner, int(failed[0][0]))
    assert params.get("password") == REDACTED and PASSWORD not in text, text


async def test_the_audit_image_belongs_to_its_action_and_hides_the_hash(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Образ вставки человека — один, его ``action_id`` РАВЕН действию, а хеш скрыт.

    Равенство, а не «не пусто»: образ, привязанный к чужому действию, тоже не пуст.
    Хеш пароля — секретная колонка триггера ``0004``: журнал бессрочен, и хеш в нём
    был бы разложенной надолго поверхностью перебора.
    """
    command = _command()
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=f"audit-{command.user_id}",
    )
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", outcome

    stored = owner.execute(
        "select password_hash from app.app_user where id = %s", (command.user_id,)
    ).fetchone()
    assert stored is not None and stored[0], "человек заведён без хеша пароля"
    images = [
        tuple(row)
        for row in owner.execute(
            "select op, action_id, after ->> 'password_hash', after::text"
            "  from audit.change_log where table_name = %s and row_id = %s",
            (PEOPLE, command.user_id),
        ).fetchall()
    ]
    assert [image[:3] for image in images] == [("I", outcome.action_id, REDACTED)], images
    assert str(stored[0]) not in images[0][3], "хеш пароля лежит в образе аудита"
    assert PASSWORD not in images[0][3]


# ---------------------------------------------------------------------------
# 3. Человек существует для продукта
# ---------------------------------------------------------------------------


async def test_the_created_person_logs_in_through_the_product_path(
    database: Database, contour: Contour
) -> None:
    """``find_logins`` находит человека по почте, сверка входа подтверждает пароль.

    Путь — продуктовый: тот же ``SessionStore.find_logins`` поверх ``SECURITY
    DEFINER``-резолвера ``app.resolve_login`` и та же сверка
    :func:`~corecrm.api.auth.confirmed_accounts`, что у формы входа (план
    ``11-21``). Почта подаётся в другом регистре — так её вводит человек.
    """
    command = _command()
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=f"login-{command.user_id}",
    )
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", outcome

    candidates = await SessionStore(database).find_logins(
        service_actor(), command.email.upper(), limit=LOGIN_HASH_CHECKS + 1
    )
    assert [(c.tenant, c.user_id) for c in candidates] == [(contour.tenant_id, command.user_id)], (
        f"заведённого человека форма входа не находит: {candidates}"
    )
    matched = confirmed_accounts(candidates, PASSWORD)
    assert [(c.tenant, c.user_id) for c in matched] == [(contour.tenant_id, command.user_id)], (
        "пароль заведённого не подходит"
    )
    assert confirmed_accounts(candidates, PASSWORD + "-не-тот") == ()


async def test_an_email_taken_in_another_contour_is_laid_exactly_like_a_free_one(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    neighbour: Contour,
) -> None:
    """``user.create`` о чужих контурах ничего не сообщает (``D-11-12``, решение владельца).

    Две доставки одним администратором A: почта, занятая в контуре B, и почта,
    не занятая нигде. Исходы — одной формы (``ok``, ``replayed=False``, ни одного
    поля сверх ``CommandOutcome``), строки журнала — с одним набором ключей, и ни
    в одной нет ни идентификатора контура B, ни его администратора, ни его
    имени. Отказ «почта занята где-то ещё» был бы оракулом существования почты за
    границей контура — исходы 1 и 3 находки, отвергнутые владельцем.
    """
    actor = _admin_of(contour.tenant_id, contour.admin.user_id)
    deliveries = {
        "почта занята в другом контуре": _command(email=neighbour.admin.email),
        "почта свободна": _command(),
    }

    outcomes: dict[str, CommandOutcome] = {}
    for name, command in deliveries.items():
        outcome = await _attempt(database, actor, command, key=f"silent-{command.user_id}")
        assert isinstance(outcome, CommandOutcome), f"{name}: {outcome!r}"
        outcomes[name] = outcome

    shapes = {name: outcome.model_dump(exclude={"action_id"}) for name, outcome in outcomes.items()}
    assert shapes == {name: {"outcome": "ok", "replayed": False} for name in deliveries}, shapes

    rows = {name: _journal_row(owner, outcome.action_id) for name, outcome in outcomes.items()}
    keys = {name: sorted(params) for name, (params, _) in rows.items()}
    assert len(set(map(tuple, keys.values()))) == 1, f"строки журнала разной формы: {keys}"
    leaks = (str(neighbour.tenant_id), str(neighbour.admin.user_id), test_auth.NEIGHBOUR_NAME)
    for name, (_, text) in rows.items():
        for leak in leaks:
            assert leak not in text, f"{name}: action_log.params называет контур B ({leak}): {text}"


async def test_a_second_delivery_with_the_same_key_creates_no_second_person(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Повтор с ТЕМ ЖЕ ключом: ноль новых людей, ноль новых строк журнала, исход первой доставки."""
    actor = _admin_of(contour.tenant_id, contour.admin.user_id)
    command = _command()
    key = f"replay-{command.user_id}"
    people, journal = _people_of(owner, contour.tenant_id), _journal_of(owner, contour.tenant_id)

    first = await _attempt(database, actor, command, key=key)
    assert isinstance(first, CommandOutcome) and not first.replayed, first
    assert (_people_of(owner, contour.tenant_id), _journal_of(owner, contour.tenant_id)) == (
        people + 1,
        journal + 1,
    )

    second = await _attempt(database, actor, command, key=key)
    assert isinstance(second, CommandOutcome), repr(second)
    assert second.replayed and second.action_id == first.action_id, second
    assert (_people_of(owner, contour.tenant_id), _journal_of(owner, contour.tenant_id)) == (
        people + 1,
        journal + 1,
    )


@pytest.fixture
def bare_contour(owner: psycopg.Connection[TupleRow]) -> Iterator[uuid.UUID]:
    """Контур БЕЗ ролей — до провижининга. Убирается владельцем."""
    tenant_id = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур без ролей"),
    )
    yield tenant_id
    owner.execute("delete from app.app_user where tenant_id = %s", (tenant_id,))
    owner.execute("delete from app.tenant where id = %s", (tenant_id,))


async def test_a_contour_without_the_role_refuses_and_the_neighbours_role_is_not_lent(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    bare_contour: uuid.UUID,
) -> None:
    """Актор контура без ролей: ``ROLE_NOT_FOUND``, хотя у соседа роль ``manager`` есть.

    Роль ищется по КОДУ, и коды у контуров одни и те же — значит единственное, что
    не даёт найти чужую, это RLS. Снятая политика вернула бы роль соседа, и отказ
    пришёл бы не объявленным кодом, а составным внешним ключом
    ``app_user_role_same_tenant_fk`` — то есть не про то.
    """
    neighbour_has_it = _count(
        owner,
        "select count(*) from app.role where tenant_id = %s and code = %s",
        contour.tenant_id,
        Role.MANAGER.value,
    )
    assert neighbour_has_it == 1, "у соседнего контура нет роли manager — узел мерил бы пустоту"
    before_neighbour = _people_of(owner, contour.tenant_id)

    command = _command(role=Role.MANAGER.value)
    outcome = await _attempt(
        database,
        _admin_of(bare_contour, uuid.uuid4()),
        command,
        key=f"bare-{command.user_id}",
    )
    assert isinstance(outcome, Exception) and str(outcome) == ROLE_NOT_FOUND, repr(outcome)
    assert _people_of(owner, bare_contour) == 0
    assert _people_of(owner, contour.tenant_id) == before_neighbour


async def test_a_bus_without_the_hasher_refuses_loudly_and_lays_nothing(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Поверхность, забывшая порт хеша, — дефект СБОРКИ: громкий отказ, ноль людей.

    Тихих исходов два, и оба хуже: человек без пароля (не войдёт, и никто не
    узнает почему) и пароль открытым текстом в колонке хеша.
    """
    before = _people_of(owner, contour.tenant_id)
    command = _command()
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=f"no-hasher-{command.user_id}",
        bus=CommandBus(database),
    )
    assert isinstance(outcome, RuntimeError) and str(outcome) == NO_HASHER, repr(outcome)
    assert _people_of(owner, contour.tenant_id) == before
