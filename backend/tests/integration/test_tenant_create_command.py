"""TENANT-05 / TENANT-01: контур рождается КОМАНДОЙ, а права на неё лежат в обоих домах.

План ``11-06``. Три предмета, и ни один не выводится из другого.

1. **Три права в двух домах.** Узел ревизии ``0043`` держит вторую половину —
   довыдачу СУЩЕСТВУЮЩИМ контурам; первую (``DEFAULT_ROLES``) держит гейт полноты
   ``tests/boundary/test_capability_completeness.py``. Ни одна половина не
   покрывает другую: гейт читает декларацию, этот узел — ``app.role_capability``
   поднятой базы. ``tests/integration/test_agent_identity.py`` эту половину НЕ
   держит, и это замер плана: с правами в декларации и без ревизии он зелен
   (8 passed) — его узлы смотрят только на роль агента.
2. **Команда ``tenant.create``**: объявление, отказы объявленными кодами,
   имя не длиннее 32 знаков на ВХОДЕ, дверь провижининга — один раз.
3. **Аудит и идемпотентность на ТОЧНЫХ числах.** Цепочка, зовущая команду один
   раз и дописывающая строки сама, прошла бы проверку «больше нуля»; поэтому
   каждая величина снимается до и после и сравнивается равенством.

**Под какой ролью идут узлы.** Команда исполняется шиной на ``Database`` ПРИКЛАДНОЙ
ролью — тем же путём, каким её позовёт проход онбординга (``11-08``), — и
утверждения о том, что ВИДИТ контур (образ реестра, строка журнала), читаются той
же ролью под тенантом контура. Владелец тестового кластера — суперпользователь с
``rolbypassrls = t`` (``D-10-36``): те же утверждения его соединением были бы
зелены при полностью снятой RLS. Владелец только СЧИТАЕТ строки по всему кластеру
(«второго контура не появилось» под RLS не проверить) и убирает за узлами.
"""

from __future__ import annotations

import ast
import inspect
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final, LiteralString

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app import bus
from corecrm.app.bus import CommandBus, CommandOutcome, CommandRejected
from corecrm.app.commands import FeedFacts, Reversibility, load_all, tenant_create
from corecrm.app.commands.tenant_create import (
    CONTOUR_NAME_MAX,
    CONTOUR_TAKEN,
    FOREIGN_TENANT,
    NAME_EMPTY,
    NAME_TOO_LONG,
    SLUG_INVALID,
    TIMEZONE_UNKNOWN,
    CreateTenant,
    default_role_spec,
    validate_contour_name,
)
from corecrm.app.defaults import DEFAULT_ROLES, capabilities_of
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.boundary.test_vocabulary import PATTERN as BANNED_VOCABULARY
from tests.integration import test_auth
from tests.integration.test_migrations import _rollback_states
from tests.task_stage_support import forget_task_stages

app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.db]

#: Ревизия, стоящая ПЕРЕД ``0043``. Имя целиком: ``"0042"`` alembic не узнал бы.
BEFORE_CONTOUR_COMMANDS: Final = "0042_tenant_provisioning"

#: Сама ревизия. Узел поднимается ДО неё, а не до ``head``: предмет узла —
#: обратная операция именно этой ревизии, и следующая ревизия с правами
#: (``0044``, план ``11-09``) не должна красить его чужим правом.
CONTOUR_COMMANDS: Final = "0043_contour_commands"

#: Три права плана — множеством: их читают узел декларации и узел контура, и
#: второй список разошёлся бы с первым молча.
CONTOUR_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {"tenant:create", "user:create", "pipeline:create"}
)

#: Роли контура, каким его застаёт ревизия. Права — по маркеру на роль: узел
#: сравнивает МНОЖЕСТВА до и после, и пустая роль сделала бы «ничего не
#: добавлено» неотличимым от «роли нет».
ROLE_CODES: Final[tuple[str, ...]] = ("admin", "head", "manager", "agent")


# ---------------------------------------------------------------------------
# Задача 1: вторая половина трёх прав — ревизия 0043
# ---------------------------------------------------------------------------


def _a_contour_before_the_revision(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Контур в состоянии «до ``0043``»: четыре роли, ни одного из трёх прав.

    Строится РУКАМИ владельцем: позвать сид значило бы прочитать уже исправленный
    ``DEFAULT_ROLES`` и получить зелёный узел при ревизии, не делающей ничего.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"c-{tenant_id.hex[:12]}", "Контур до ревизии 0043"),
    )
    for code in ROLE_CODES:
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, f"Роль {code}"),
        )
        conn.execute(
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (tenant_id, role_id, "client:read"),
        )
    return tenant_id


def _capabilities_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, code: str
) -> set[str]:
    """Права роли ``code`` В КОНТУРЕ — прочитанные из ``app.role_capability``."""
    return {
        str(row[0])
        for row in conn.execute(
            "select rc.capability"
            "  from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = %s",
            (tenant_id, code),
        ).fetchall()
    }


@pytest.mark.slow
def test_the_revision_backfills_the_three_rights_of_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0043`` довыдаёт три права админу УЖЕ ЗАВЕДЁННОГО контура — и снимает откатом.

    **Права — ДАННЫЕ и КОД одновременно (Pitfall 8).** ``DEFAULT_ROLES`` отвечает за
    новых; эта ревизия — за тех, у кого сид отработал и роли созданы. Узел на
    декларации живёт в гейте полноты и ЭТОТ его не дублирует.

    Проверяется ЗАПРОСОМ к ``app.role_capability`` и множествами по всем четырём
    ролям: лишнее право у руководителя, менеджера или агента роняет узел ИМЕНЕМ, а
    откат, оставивший право, — тоже.

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_CONTOUR_COMMANDS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_before_the_revision(connection)
            before = {code: _capabilities_of(connection, tenant_id, code) for code in ROLE_CODES}
        command.upgrade(cfg, CONTOUR_COMMANDS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {code: _capabilities_of(connection, tenant_id, code) for code in ROLE_CODES}
        command.downgrade(cfg, BEFORE_CONTOUR_COMMANDS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled = {code: _capabilities_of(connection, tenant_id, code) for code in ROLE_CODES}
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert not (CONTOUR_CAPABILITIES & before["admin"]), (
        f"контур собран не в состоянии «до 0043»: {sorted(before['admin'])}"
    )
    assert after["admin"] == before["admin"] | CONTOUR_CAPABILITIES, (
        f"ревизия 0043 не довыдала админу заведённого контура: "
        f"{sorted(CONTOUR_CAPABILITIES - after['admin'])} нет, лишнее "
        f"{sorted(after['admin'] - before['admin'] - CONTOUR_CAPABILITIES)}. Свежий контур "
        f"получит права из DEFAULT_ROLES, а этот — только отсюда"
    )
    for code in ("head", "manager", "agent"):
        assert after[code] == before[code], (
            f"ревизия 0043 выдала роли {code} лишнее: {sorted(after[code] - before[code])}. "
            f"Три права заведения контура — админские"
        )
    assert rolled == before, (
        f"откат 0043 не вернул права контура: админ {sorted(rolled['admin'] - before['admin'])}. "
        f"Ревизия, чей downgrade оставляет право, объявляет откат существующим и им не является"
    )


#: Признак тела ``audit.log_change`` с решением ``D-11-09`` — ветка реестра.
#: Узел отката ищет его в определении из каталога, а не в тексте ревизии.
REGISTRY_BRANCH: Final = "tg_table_name = 'tenant'"


def _log_change_of(state: list[tuple[str, str]]) -> str:
    bodies = [body for name, body in state if name == "audit.log_change"]
    assert len(bodies) == 1, f"audit.log_change в слепке функций: {len(bodies)}"
    return bodies[0]


@pytest.mark.slow
def test_the_revision_rolls_back_to_the_state_of_0042(migrated_db: str) -> None:
    """Откат ``0043`` возвращает базу к ``0042`` — вместе с ТЕЛОМ ``audit.log_change``.

    Права откат снимает (узел backfill выше), а тело триггера — проверяется здесь:
    откат, вернувший права, но оставивший переписанное тело, был бы откатом
    наполовину. Эталон ``0042`` поднимается ЗАНОВО в отдельной базе
    (``test_migrations._rollback_states``, довод — у
    ``test_the_provenance_revision_rolls_back_to_the_state_of_0015``).

    Узел не вакуумен: ветка реестра ЕСТЬ в теле на ``head`` и ОТСУТСТВУЕТ в эталоне
    ``0042`` — без этой предпосылки равенство «отката» с эталоном ничего не значило
    бы у ревизии, тело не менявшей.
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_CONTOUR_COMMANDS
    )

    assert schema_revision(migrated_db) == schema_head()
    assert REGISTRY_BRANCH in _log_change_of(at_head[1]), (
        "на head тело audit.log_change не несёт ветки реестра: решение D-11-09 не применено"
    )
    assert REGISTRY_BRANCH not in _log_change_of(reference[1]), (
        "эталон 0042 уже несёт ветку реестра — узел сравнивал бы одинаковое"
    )
    assert rolled_back[0] == reference[0], "downgrade 0043 оставил схему не в состоянии 0042"
    assert _log_change_of(rolled_back[1]) == _log_change_of(reference[1]), (
        "downgrade 0043 не вернул тело audit.log_change ревизии 0004 буквально"
    )
    assert rolled_back[1] == reference[1], (
        f"downgrade 0043 разошёлся с 0042 по телам функций: "
        f"{sorted({name for name, _ in set(rolled_back[1]) ^ set(reference[1])})}"
    )
    assert restored == at_head, "повторный upgrade не вернул состояние head"


# ---------------------------------------------------------------------------
# Задача 2: команда tenant.create — объявление
# ---------------------------------------------------------------------------

#: Имя команды в реестре. Узлы объявления читают реестр по ИМЕНИ: переименование
#: обязано краснеть здесь, а не выключать узлы молча.
COMMAND_NAME: Final = "tenant.create"


def test_tenant_create_is_registered_with_its_five_decisions() -> None:
    """``tenant.create`` есть в реестре, и пять решений ``Meta`` — ровно те, что записаны.

    Каждое поле сверяется отдельно и называется в отказе: команда, которая
    однажды получит поверхность агента или станет «обратимой», обязана краснеть
    ИМЕНЕМ решения, а не общим неравенством.
    """
    registry = load_all()
    assert COMMAND_NAME in registry, (
        f"команды {COMMAND_NAME} нет в реестре: контур рождается вставкой, а не действием"
    )
    meta = registry[COMMAND_NAME].Meta
    assert meta.surfaces == frozenset({"api"}), (
        f"поверхности {sorted(meta.surfaces)}: агент контуров не заводит"
    )
    assert meta.capability == "tenant:create", meta.capability
    assert meta.authorize is None, "у заведения контура нет ответственного — хука быть не должно"
    assert meta.reversibility is Reversibility.IRREVERSIBLE, (
        f"обратимость {meta.reversibility}: обратное к заведению контура — его снос со всем, "
        "что в нём сделано, и кнопка «Откатить» на такой команде падала бы или срабатывала"
    )
    assert (meta.subject.kind, meta.subject.field) == ("tenant", "contour_id"), meta.subject
    assert meta.idempotency == "required", (
        "повтор доставки после обрыва сети — норма, а не исключение: ключ обязателен"
    )


#: Часовой пояс, который база знает. Тот же, что умолчание колонки ``0001``.
KNOWN_TIMEZONE: Final = "Europe/Moscow"

#: Число ролей, которое кладёт дверь, и число их прав — из ДЕКЛАРАЦИИ, а не
#: литералом: узел обязан следовать за ``DEFAULT_ROLES``, а не за сегодняшним 4/101.
EXPECTED_ROLES: Final = len(DEFAULT_ROLES)
EXPECTED_RIGHTS: Final = sum(len(item.capabilities) for item in DEFAULT_ROLES.values())


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ по всему кластеру и убирают, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` прикладной ролью — тем же путём, каким ходит продукт и проход ``11-08``."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=1)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@pytest.fixture
def contours(owner: psycopg.Connection[TupleRow]) -> Iterator[list[uuid.UUID]]:
    """Контуры, рождённые узлом. Убираются владельцем в порядке ссылок.

    Строки ``app.action_log`` и ``audit.change_log`` НЕ убираются и не могут:
    журналы бессрочны (D-15), и узлы опираются на свои идентификаторы, а не на
    «пусто до прогона».
    """
    created: list[uuid.UUID] = []
    yield created
    for contour_id in created:
        for table in ("app.outbox", "app.role_capability", "app.role"):
            owner.execute(f"delete from {table} where tenant_id = %s", (contour_id,))
        # D-12.2-01, хвост плана 12.2-05: этапы задач держат строку реестра внешним ключом.
        # Контур онбординга получает их шестой частью; контур одной команды `tenant.create`
        # этих узлов — нет, и помощник тогда молчит. Строка стоит здесь, чтобы уборка не
        # зависела от того, каким путём узел завёл контур.
        forget_task_stages(owner, contour_id)
        owner.execute("delete from app.tenant where id = %s", (contour_id,))


def _founder(contour_id: uuid.UUID) -> Actor:
    """Актор, чей тенант сессии — рождаемый контур (форма прохода ``11-08``).

    ``kind="system"``: «человеком» того, кого ещё нет, звать нельзя. Права — из
    ``capabilities_of(Role.ADMIN)``, то есть из декларации, а не набором в узле.
    """
    return Actor(
        kind="system",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(contour_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )


def _command(contour_id: uuid.UUID, **overrides: Any) -> CreateTenant:
    fields: dict[str, Any] = {
        "contour_id": contour_id,
        "slug": f"k-{contour_id.hex[:12]}",
        "display_name": "Контур проверки",
        "timezone": KNOWN_TIMEZONE,
    }
    fields.update(overrides)
    return CreateTenant(**fields)


async def _attempt(
    database: Database, actor: Actor, command: CreateTenant, *, key: str
) -> CommandOutcome | Exception:
    """Доставка, исход которой возвращается ЗНАЧЕНИЕМ (форма ``11-04``).

    Снятый рубеж краснит узел числом положенного и текстом настоящего отказа, а
    не словами ``DID NOT RAISE``.
    """
    try:
        return await CommandBus(database).execute(command, actor, idempotency_key=key)
    except Exception as refusal:  # исход — значение узла, а не авария
        return refusal


def _count(conn: psycopg.Connection[TupleRow], sql: LiteralString, *args: object) -> int:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return int(row[0])


def _registry_rows(owner: psycopg.Connection[TupleRow], *contour_ids: uuid.UUID) -> int:
    """Строк реестра по АДРЕСАМ узла: идентификаторы его контуров и их слаги (``_command``).

    Владельцем — второй контур под RLS не увидеть. Но не по всему кластеру
    (WR-71 ревью фазы 11): число строк ``app.tenant`` кластера сдвигает любой
    соседний писатель (второй процесс pytest, живой контур разработки), и узел
    краснел бы при исправной команде. Слаг в счёте затем, чтобы строка, легшая
    под другим идентификатором с машинным именем узла, тоже была видна.
    """
    return _count(
        owner,
        "select count(*) from app.tenant where id = any(%s) or slug = any(%s)",
        list(contour_ids),
        [f"k-{contour_id.hex[:12]}" for contour_id in contour_ids],
    )


def _roles_of(owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> int:
    return _count(owner, "select count(*) from app.role where tenant_id = %s", contour_id)


def _rights_of(owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> int:
    return _count(
        owner, "select count(*) from app.role_capability where tenant_id = %s", contour_id
    )


def _journal_of(owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> int:
    return _count(
        owner,
        "select count(*) from app.action_log where tenant_id = %s and command = 'tenant.create'",
        contour_id,
    )


def test_a_name_of_33_signs_is_refused_by_the_command_and_32_is_accepted() -> None:
    """P11-14: имя длиннее 32 знаков ОТВЕРГАЕТСЯ командой, а не обрезается экраном.

    Обе границы, а не одна: узел, проверяющий только отказ, зелен и у правила,
    отвергающего всё. Края обрезаются ДО счёта — предел меряется по тому, что ляжет
    в базу, — и пустое после обрезки отвергается своим текстом.
    """
    contour_id = uuid.uuid4()
    exactly = "Я" * CONTOUR_NAME_MAX
    assert _command(contour_id, display_name=exactly).display_name == exactly
    assert _command(contour_id, display_name=f"  {exactly}  ").display_name == exactly

    with pytest.raises(ValidationError) as too_long:
        _command(contour_id, display_name="Я" * (CONTOUR_NAME_MAX + 1))
    assert NAME_TOO_LONG in str(too_long.value), str(too_long.value)
    assert too_long.value.errors()[0]["loc"] == ("display_name",)

    with pytest.raises(ValidationError) as empty:
        _command(contour_id, display_name="   ")
    assert NAME_EMPTY in str(empty.value), str(empty.value)

    # Та же чистая функция, которую позовёт проход `11-08` до отправки команды.
    assert validate_contour_name(f" {exactly} ") == exactly
    with pytest.raises(ValueError, match="длиннее"):
        validate_contour_name("Я" * (CONTOUR_NAME_MAX + 1))


@pytest.mark.parametrize("slug", ["", "  ", "Demo", "demo_1", "demo-", "-demo", "де-мо", "a b"])
def test_a_malformed_slug_is_refused_by_the_command(slug: str) -> None:
    """Машинное имя — строчная латиница и цифры, слова через дефис; иное — отказ."""
    with pytest.raises(ValidationError) as refused:
        _command(uuid.uuid4(), slug=slug)
    assert SLUG_INVALID in str(refused.value), str(refused.value)


def test_no_declared_text_of_the_module_is_customer_vocabulary() -> None:
    """PLAT-05 на КОНСТАНТАХ модуля и на составе ролей, а не только на дереве.

    Тот же шаблон, что у сканера (``test_vocabulary.PATTERN``), и та же форма, что
    у ``test_pipeline_init.py``. Предпосылка непустоты: сканер, не нашедший ни
    одной строки, был бы зелен на чём угодно.
    """
    declared = [
        value
        for name, value in vars(tenant_create).items()
        if name.isupper() and isinstance(value, str)
    ]
    spec = json.loads(default_role_spec())
    declared += [str(item["display_name"]) for item in spec] + [str(item["code"]) for item in spec]
    assert len(declared) >= 8, f"сканер констант почти ничего не нашёл: {declared}"
    offenders = [text for text in declared if BANNED_VOCABULARY.search(text)]
    assert offenders == [], offenders


async def test_a_foreign_contour_is_refused_by_the_declared_code_before_the_insert(
    database: Database, owner: psycopg.Connection[TupleRow], contours: list[uuid.UUID]
) -> None:
    """Контур, отличный от тенанта сессии, отвергается ОБЪЯВЛЕННЫМ кодом, ноль строк.

    Сессия принадлежит контуру A, команда просит контур B. Рубежа два: отказ
    команды ДО вставки и ``with check`` политики реестра. Этот узел держит первый
    — по ТЕКСТУ отказа; сняв его, узел покраснеет текстом политики (проба 3).
    """
    session_contour, foreign = uuid.uuid4(), uuid.uuid4()
    contours.extend([session_contour, foreign])
    registry = _registry_rows(owner, session_contour, foreign)

    refusal = await _attempt(
        database, _founder(session_contour), _command(foreign), key=f"foreign-{foreign}"
    )

    assert _registry_rows(owner, session_contour, foreign) == registry == 0, (
        "отказ оставил строку реестра"
    )
    assert _roles_of(owner, foreign) == 0 and _roles_of(owner, session_contour) == 0
    assert isinstance(refusal, CommandRejected) and str(refusal) == FOREIGN_TENANT, (
        f"чужой контур отвергнут не объявленным кодом: {type(refusal).__name__}: {refusal}"
    )


async def test_an_unknown_timezone_is_refused_before_the_insert(
    database: Database, owner: psycopg.Connection[TupleRow], contours: list[uuid.UUID]
) -> None:
    """Пояс, которого не знает база, — отказ ДО строки реестра, а не контур, ломающий дайджест."""
    contour_id = uuid.uuid4()
    contours.append(contour_id)
    registry = _registry_rows(owner, contour_id)

    refusal = await _attempt(
        database,
        _founder(contour_id),
        _command(contour_id, timezone="Europe/Atlantis"),
        key=f"tz-{contour_id}",
    )

    assert isinstance(refusal, CommandRejected) and str(refusal) == TIMEZONE_UNKNOWN, refusal
    assert _registry_rows(owner, contour_id) == registry == 0
    assert _roles_of(owner, contour_id) == 0


async def test_the_door_is_called_once_and_its_count_lands_in_the_payload(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Дверь провижининга зовётся РОВНО один раз, и число ролей попадает в ``payload``.

    Строки ленты у команды нет (субъект — контур, а не клиент), поэтому ``payload``
    до базы не доезжает: узел читает возврат обработчика обёрткой поверх
    настоящего, на настоящей шине. «Один раз» держат ДВА утверждения: вызов
    двери в теле обработчика ровно один (AST), а второй вызов в той же транзакции
    отказал бы ``TP002`` и уронил бы всю команду.
    """
    contour_id = uuid.uuid4()
    contours.append(contour_id)
    returned: list[FeedFacts] = []
    original = bus.handler_for("tenant.create")

    async def recording(command: Any, ctx: Any) -> FeedFacts:
        facts = await original(command, ctx)
        assert facts is not None
        returned.append(facts)
        return facts

    monkeypatch.setitem(bus._HANDLERS, "tenant.create", recording)

    outcome = await _attempt(
        database, _founder(contour_id), _command(contour_id), key=f"door-{contour_id}"
    )

    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", outcome
    assert [facts.payload for facts in returned] == [
        {"contour_id": str(contour_id), "roles": EXPECTED_ROLES}
    ]
    assert _roles_of(owner, contour_id) == EXPECTED_ROLES
    assert _rights_of(owner, contour_id) == EXPECTED_RIGHTS

    handler = ast.parse(inspect.getsource(tenant_create.create_tenant))
    door_uses = [
        node for node in ast.walk(handler) if isinstance(node, ast.Name) and node.id == "_DOOR_SQL"
    ]
    assert len(door_uses) == 1, f"дверь в теле обработчика зовётся {len(door_uses)} раз(а)"


async def test_a_living_contour_cannot_create_itself_and_learns_nothing_about_slugs(
    database: Database, owner: psycopg.Connection[TupleRow], contours: list[uuid.UUID]
) -> None:
    """Живой контур, просящий «завести себя», получает ``CONTOUR_TAKEN`` — при любом слаге.

    Уникальность ``slug`` глобальна по природе реестра, и ответ, зависящий от
    того, занят ли слаг ЧУЖИМ контуром, был бы оракулом чужого реестра. Отказ стоит
    ДО вставки, поэтому ответ на свободный и на занятый слаг побайтово один.
    """
    living, neighbour = uuid.uuid4(), uuid.uuid4()
    contours.extend([living, neighbour])
    for contour_id in (living, neighbour):
        born = await _attempt(
            database, _founder(contour_id), _command(contour_id), key=f"born-{contour_id}"
        )
        assert isinstance(born, CommandOutcome), born
    neighbour_slug = f"k-{neighbour.hex[:12]}"
    journal = _journal_of(owner, living)

    answers = [
        await _attempt(
            database,
            _founder(living),
            _command(living, slug=slug),
            key=f"again-{living}-{slug}",
        )
        for slug in (f"free-{uuid.uuid4().hex[:8]}", neighbour_slug)
    ]

    texts = [f"{type(answer).__name__}: {answer}" for answer in answers]
    assert texts == [f"CommandRejected: {CONTOUR_TAKEN}"] * 2, texts
    assert _roles_of(owner, living) == EXPECTED_ROLES
    assert _journal_of(owner, living) - journal == 2, "каждая попытка — строка журнала failed"


# ---------------------------------------------------------------------------
# Задача 3: аудит и идемпотентность — на ТОЧНЫХ числах
# ---------------------------------------------------------------------------

#: Реестр полным именем: ``audit.change_log.table_name`` несёт имя СО СХЕМОЙ
#: (замер ``10-26``), и узел, спрашивающий ``'tenant'``, ответил бы «образов
#: ноль» там, где их сколько угодно.
REGISTRY: Final = "app.tenant"


def _as_the_contour(
    app_role_url: str, contour_id: uuid.UUID, sql: LiteralString, *args: object
) -> list[tuple[Any, ...]]:
    """Прочитать под ПРИКЛАДНОЙ ролью в тенант-контексте контура — тем, что видит продукт."""
    with psycopg.connect(app_role_url) as app:
        app.execute("select set_config('app.tenant_id', %s, true)", (str(contour_id),))
        rows = [tuple(row) for row in app.execute(sql, args).fetchall()]
        app.rollback()
    return rows


async def test_one_delivery_lays_one_registry_image_owned_by_exactly_its_action(
    app_role_url: str, database: Database, contours: list[uuid.UUID]
) -> None:
    """Строка контура в аудите — ОДИН образ, и его ``action_id`` РАВЕН строке журнала команды.

    Равенство, а не «не пусто»: образ, привязанный к чужому действию, тоже «не пуст».
    Число образов — ровно один: триггер, сработавший дважды, или вставка, которую
    кто-то повторил мимо команды, дали бы два.

    **Читает прикладная роль контура, и это решение ``D-11-09``.** С ревизии ``0043``
    образ строки реестра несёт тенант самого контура (его ``id``), поэтому след
    заведения контура виден контуру целиком — вместе с образами его ролей, — а не
    одному владельцу кластера.
    """
    contour_id = uuid.uuid4()
    contours.append(contour_id)

    outcome = await _attempt(
        database, _founder(contour_id), _command(contour_id), key=f"audit-{contour_id}"
    )
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", outcome

    journal = _as_the_contour(
        app_role_url,
        contour_id,
        "select id from app.action_log where command = 'tenant.create' and subject_id = %s",
        contour_id,
    )
    images = _as_the_contour(
        app_role_url,
        contour_id,
        "select op, action_id from audit.change_log where table_name = %s and row_id = %s",
        REGISTRY,
        contour_id,
    )
    assert journal == [(outcome.action_id,)], (
        f"строк журнала команды под контуром: {journal}, ожидалась одна — {outcome.action_id}"
    )
    assert images == [("I", outcome.action_id)], (
        f"образы строки реестра под прикладной ролью контура: {images}. Ожидался ровно один "
        f"образ вставки, привязанный к действию {outcome.action_id}: пустой action_id — "
        f"событие, которого никто не совершал; ноль образов — след, которого контур не видит"
    )


async def test_a_second_delivery_with_the_same_key_lays_nothing_and_answers_with_the_first(
    database: Database, owner: psycopg.Connection[TupleRow], contours: list[uuid.UUID]
) -> None:
    """Повтор доставки с ТЕМ ЖЕ ключом: ноль строк в трёх местах и исход первой доставки.

    Три величины снимаются ТОЧНЫМИ числами до, после первой и после второй
    доставки: строки реестра по адресам узла (WR-71), роли контура, строки журнала
    команды. Цепочка, зовущая команду один раз и дописывающая строки сама,
    прошла бы проверку «больше нуля» — довод ``test_pipeline_init.py`` дословно.

    Ответ второй доставки — исход первой (``replayed = True``, тот же
    ``action_id``), а НЕ отказ ``CONTOUR_TAKEN``: обрыв сети после фиксации — норма,
    и вызывающий обязан отличать «уже сделано» от «нельзя».
    """
    contour_id = uuid.uuid4()
    contours.append(contour_id)
    key = f"tenant-create:k-{contour_id.hex[:12]}"
    actor = _founder(contour_id)
    before = (
        _registry_rows(owner, contour_id),
        _roles_of(owner, contour_id),
        _journal_of(owner, contour_id),
    )

    first = await _attempt(database, actor, _command(contour_id), key=key)
    after_first = (
        _registry_rows(owner, contour_id),
        _roles_of(owner, contour_id),
        _journal_of(owner, contour_id),
    )
    second = await _attempt(database, actor, _command(contour_id), key=key)
    after_second = (
        _registry_rows(owner, contour_id),
        _roles_of(owner, contour_id),
        _journal_of(owner, contour_id),
    )

    assert isinstance(first, CommandOutcome) and not first.replayed, first
    assert after_first == (before[0] + 1, EXPECTED_ROLES, before[2] + 1), (
        f"первая доставка: (реестр, роли, журнал) {before} -> {after_first}"
    )
    assert isinstance(second, CommandOutcome), (
        f"повтор с тем же ключом ответил отказом, а не исходом первой доставки: "
        f"{type(second).__name__}: {second}"
    )
    assert (second.action_id, second.outcome, second.replayed) == (first.action_id, "ok", True)
    assert after_second == after_first, (
        f"повтор с тем же ключом положил строки: (реестр, роли, журнал) "
        f"{after_first} -> {after_second}"
    )


async def test_the_door_does_not_work_a_second_time(
    database: Database, owner: psycopg.Connection[TupleRow], contours: list[uuid.UUID]
) -> None:
    """Вторая доставка не добавила ни одной строки ``app.role_capability`` — точным числом.

    После первой доставки прав ровно столько, сколько объявляет ``DEFAULT_ROLES``;
    после второй — столько же. Узел стоит отдельно от узла идемпотентности:
    тот считает роли, этот — права, и дверь, повторно доложившая права в
    существующие роли, первый узел прошла бы.
    """
    contour_id = uuid.uuid4()
    contours.append(contour_id)
    key = f"tenant-create:k-{contour_id.hex[:12]}"
    actor = _founder(contour_id)

    await _attempt(database, actor, _command(contour_id), key=key)
    rights_after_first = _rights_of(owner, contour_id)
    await _attempt(database, actor, _command(contour_id), key=key)
    rights_after_second = _rights_of(owner, contour_id)

    assert rights_after_first == EXPECTED_RIGHTS, (
        f"первая доставка положила {rights_after_first} прав, декларация — {EXPECTED_RIGHTS}"
    )
    assert rights_after_second == rights_after_first, (
        f"дверь сработала второй раз: прав {rights_after_first} -> {rights_after_second}"
    )
