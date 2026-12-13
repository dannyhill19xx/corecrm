"""OPS-06: журнал отказов контура — тенантный дом отказа, который сегодня виден только в логе.

План ``11-09``. Три дефекта эксплуатации живого прогона фазы 6 (``ROADMAP.md``
§ Phase 11) имеют один корень: отказ виден ТОЛЬКО в логе контейнера. Числа брать
у брокера нельзя (P11-05): durable-консюмер один на весь стрим, и его
``num_pending`` растёт от работы ЛЮБОГО заказчика. Значит отказ обязан доезжать
до ТЕНАНТНОЙ строки, и класть её обязан тот, кто отказал.

Три предмета, и ни один не выводится из другого.

1. **Схема** (ревизия ``0044``): таблица ``app.contour_error`` с RLS, форма кода
   ``CHECK``-ом, два индекса, гранты ``select, insert, delete``, право
   ``contour:read`` в обоих домах, откат по четырём каталогам.
2. **Дверь** ``app/failures.py::record_failure``: компонент из реестра, код по
   форме, причина без сырого исключения, окно подрезается на записи.
3. **Писатели**: шина и три консюмера; мёртвый потребитель доезжает до строки.

**Под какой ролью идут узлы.** Утверждения о том, что ВИДИТ контур, читаются
ПРИКЛАДНОЙ ролью под тенантом сессии. Владелец тестового кластера —
суперпользователь с ``rolbypassrls`` (``D-10-36``): те же утверждения его
соединением были бы зелены при снятой политике. Владелец только СЧИТАЕТ строки по
всему кластеру — «у соседа ноль» под RLS не проверить — и убирает за узлами.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Final, LiteralString

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters import agent_consumer, doc_consumer, nats_relay, stt_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.document_worker import DocumentParseFailed
from corecrm.adapters.stt_worker import SttTranscribeFailed
from corecrm.app import bus, failures
from corecrm.app.agent.loop import AgentDeps
from corecrm.app.bus import CommandBus, CommandRejected, ShadowRejected
from corecrm.app.commands.client_add_note import AddClientNote
from corecrm.app.failures import (
    CODE_PATTERN,
    COMPONENT_KEYS,
    FAILURES,
    MAIL_UNAVAILABLE,
    RAW_EXCEPTION_NEEDLES,
    REASON_MAX_CHARS,
    RETENTION,
    AgentAccountMissing,
    record_failure,
)
from corecrm.app.health import HEALTH_COMPONENTS
from corecrm.app.ports import MailUnavailable
from corecrm.app.queries.agent_metrics import DIGEST_PERIOD_DAYS
from corecrm.app.queries.health import ERRORS_WINDOW_DAYS
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from tests.integration import (
    test_agent_run,
    test_agent_shadow,
    test_agent_trigger,
    test_auth,
    test_bus,
    test_digest,
)
from tests.integration.test_call_pipeline import FakeMsg
from tests.integration.test_migrations import _rollback_states
from tests.task_stage_support import forget_task_stages

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user

pytestmark = [pytest.mark.db]

#: Роль приложения — та же, что у всех ревизий.
APP_ROLE: Final = "corecrm_app"

#: Таблица журнала. Имя читают все три предмета модуля.
JOURNAL: Final = "app.contour_error"

#: Ревизия ПЕРЕД журналом — имя целиком: ``"0043"`` alembic не узнал бы.
BEFORE_JOURNAL: Final = "0043_contour_commands"

#: Сама ревизия журнала.
JOURNAL_REVISION: Final = "0044_contour_journal"

#: Право чтения журнала. Литералом: узел читает базу, а не декларацию.
READ_CAPABILITY: Final = "contour:read"

#: Код, который база ОБЯЗАНА отвергнуть: текст исключения с двоеточием,
#: пробелами, цифрами кода SMTP и кавычками — ровно то, что попало бы в код,
#: собранный из текста драйвера.
FREE_TEXT_CODE: Final = "Ошибка: SMTP 550 «нет ящика»"

#: Код, который база ОБЯЗАНА принять: машинная форма ``^[a-z0-9_.]+$``.
MACHINE_CODE: Final = "smtp_unreachable"

#: Колонки журнала: имя → (тип, ``NOT NULL``). Строка СЫРАЯ — одно событие отказа,
#: счётчика нет (довод в шапке ревизии).
COLUMNS: Final[dict[str, tuple[str, bool]]] = {
    "id": ("bigint", True),
    "tenant_id": ("uuid", True),
    "component": ("text", True),
    "code": ("text", True),
    "reason": ("text", True),
    "occurred_at": ("timestamp with time zone", True),
}


# ---------------------------------------------------------------------------
# Общие приборы
# ---------------------------------------------------------------------------


def _new_tenant(conn: psycopg.Connection[TupleRow], label: str) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"j-{tenant_id.hex[:12]}", f"Контур журнала {label}"),
    )
    return tenant_id


def _drop_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Убрать контур: сначала строки журнала, иначе внешний ключ не даст снять тенант."""
    conn.execute("delete from app.contour_error where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.role where tenant_id = %s", (tenant_id,))
    # Узел отката поднимает базу через 0055, а она засевает этапы задач и этому контуру.
    forget_task_stages(conn, tenant_id)
    conn.execute("delete from app.tenant where id = %s", (tenant_id,))


@pytest.fixture
def pair(migrated_db: str) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два контура: ``A`` — тот, чьей сессией смотрят; ``B`` — сосед."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        first = _new_tenant(conn, "A")
        second = _new_tenant(conn, "B")
    yield first, second
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _drop_tenant(conn, first)
        _drop_tenant(conn, second)


@contextmanager
def as_tenant(url: str, tenant_id: uuid.UUID) -> Iterator[psycopg.Connection[TupleRow]]:
    """Транзакция ПРИКЛАДНОЙ роли с тенантом сессии — той же формы, что ``uow.py``.

    Контекст ставится ``set_config(..., true)``: он живёт ровно эту транзакцию.
    Транзакция коммитится на выходе, откатывается на исключении.
    """
    with psycopg.connect(url) as conn:
        with conn.transaction():
            conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            yield conn


def owner_count(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Строк журнала у контура — счёт ВЛАДЕЛЬЦА, мимо RLS."""
    row = conn.execute(
        "select count(*) from app.contour_error where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def owner_count_of(conn: psycopg.Connection[TupleRow], *tenant_ids: uuid.UUID) -> int:
    """Строк журнала у контуров УЗЛА — счёт ВЛАДЕЛЬЦА, мимо RLS, по их адресам.

    Не по всему кластеру (WR-71 ревью фазы 11): живые ``agent``, ``ingest`` и релей
    контура разработки и фикстуры второго процесса pytest пишут
    ``app.contour_error`` своим тенантам, и счёт кластера краснел бы при исправной
    двери. Для узлов «контура нет» этот счёт НЕ годится (WR-206): строку «туда, куда
    ложиться некуда» база отвергает сама — внешним ключом ``contour_error.tenant_id``
    (``0044``), — и счёт по такому адресу равен нулю по построению. Они ищут строку
    своего отказа по всему кластеру — меткой причины либо отметкой с кодом.
    """
    row = conn.execute(
        "select count(*) from app.contour_error where tenant_id = any(%s)", (list(tenant_ids),)
    ).fetchone()
    assert row is not None
    return int(row[0])


def _owner_insert(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, code: str = MACHINE_CODE
) -> int:
    row = conn.execute(
        "insert into app.contour_error (tenant_id, component, code, reason)"
        " values (%s, 'agent', %s, 'Причина для узла') returning id",
        (tenant_id, code),
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Задача 1: схема — таблица, политика, форма кода, гранты
# ---------------------------------------------------------------------------


def test_the_journal_schema_exists_and_is_closed_by_a_policy(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Таблица ``app.contour_error`` есть и закрыта политикой — читается каталогом.

    **Красное предъявлено ПЕРВЫМ**: до ревизии ``0044`` узел падает на первой же
    строке («таблицы нет»). Каждое следующее утверждение называет СВОЁ свойство:
    форма RLS, ``using`` и ``with check`` по GUC тенанта, колонки, форма кода,
    два индекса, ровно три гранта, отсутствие триггера аудита.
    """
    rel = db.execute(
        "select c.relrowsecurity, c.relforcerowsecurity"
        "  from pg_class as c join pg_namespace as n on n.oid = c.relnamespace"
        " where n.nspname = 'app' and c.relname = 'contour_error' and c.relkind = 'r'"
    ).fetchone()
    assert rel is not None, f"таблицы {JOURNAL} нет: отказу контура негде лечь, кроме лога"
    assert rel[0] is True, f"{JOURNAL}: RLS не включена"
    assert rel[1] is True, f"{JOURNAL}: нет FORCE — владелец обходит политику"

    policies = db.execute(
        "select p.polname, p.polcmd, p.polpermissive,"
        "       array(select rolname from pg_roles where oid = any(p.polroles) order by 1),"
        "       pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid)"
        "  from pg_policy as p where p.polrelid = %s::regclass",
        (JOURNAL,),
    ).fetchall()
    assert len(policies) == 1, f"{JOURNAL}: политик {len(policies)}, ожидалась одна"
    name, cmd, permissive, roles, qual, check = policies[0]
    assert name == "tenant_isolation"
    assert cmd == "*", f"политика не for all: {cmd!r}"
    assert permissive is True
    assert list(roles) == [APP_ROLE], f"политика выдана не прикладной роли: {roles}"
    for label, expression in (("using", qual), ("with check", check)):
        assert expression is not None, f"у политики нет {label}"
        assert "app.tenant_id" in str(expression) and "tenant_id" in str(expression), (
            f"{label} политики не по GUC тенанта: {expression}"
        )

    columns = {
        str(row[0]): (str(row[1]), row[2] == "NO")
        for row in db.execute(
            "select column_name, data_type, is_nullable from information_schema.columns"
            " where table_schema = 'app' and table_name = 'contour_error'"
        ).fetchall()
    }
    assert columns == COLUMNS, f"колонки журнала: {columns}"

    identity = db.execute(
        "select is_identity from information_schema.columns"
        " where table_schema = 'app' and table_name = 'contour_error' and column_name = 'id'"
    ).fetchone()
    assert identity is not None and identity[0] == "YES", "id журнала не identity"

    checks = [
        str(row[0])
        for row in db.execute(
            "select pg_get_constraintdef(oid) from pg_constraint"
            " where conrelid = %s::regclass and contype = 'c'",
            (JOURNAL,),
        ).fetchall()
    ]
    assert any("^[a-z0-9_.]+$" in definition and "code" in definition for definition in checks), (
        f"формы кода CHECK-ом нет: {checks}"
    )

    indexes = {
        str(row[0]): str(row[1])
        for row in db.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'app' and tablename = 'contour_error'"
        ).fetchall()
    }
    assert any("(tenant_id, occurred_at DESC)" in d for d in indexes.values()), (
        f"нет индекса окна экрана (tenant_id, occurred_at desc): {indexes}"
    )
    assert any("(tenant_id, component, code)" in d for d in indexes.values()), (
        f"нет индекса группировки (tenant_id, component, code): {indexes}"
    )

    grants = {
        str(row[0])
        for row in db.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = 'app' and table_name = 'contour_error' and grantee = %s",
            (APP_ROLE,),
        ).fetchall()
    }
    assert grants == {"SELECT", "INSERT", "DELETE"}, (
        f"гранты прикладной роли на журнал: {sorted(grants)}. update не выдаётся — "
        f"наблюдение не правится; delete — под подрезку окна на записи"
    )

    triggers = db.execute(
        "select tgname from pg_trigger where tgrelid = %s::regclass and not tgisinternal",
        (JOURNAL,),
    ).fetchall()
    assert triggers == [], f"на журнале наблюдений висят триггеры: {triggers}"


def test_the_schema_refuses_a_free_text_code_and_accepts_a_machine_one(
    app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Форма кода закрыта БАЗОЙ — обе половины, прикладной ролью.

    Половина отказа без половины приёма зелена у таблицы, куда не пишется ничего;
    половина приёма без отказа зелена у таблицы без ``CHECK``.
    """
    tenant, _ = pair
    with pytest.raises(psycopg.errors.CheckViolation):
        with as_tenant(app_role_url, tenant) as conn:
            conn.execute(
                "insert into app.contour_error (tenant_id, component, code, reason)"
                " values (%s, 'agent', %s, 'Причина')",
                (tenant, FREE_TEXT_CODE),
            )
    with as_tenant(app_role_url, tenant) as conn:
        conn.execute(
            "insert into app.contour_error (tenant_id, component, code, reason)"
            " values (%s, 'agent', %s, 'Причина')",
            (tenant, MACHINE_CODE),
        )
        row = conn.execute("select code from app.contour_error").fetchone()
    assert row is not None and row[0] == MACHINE_CODE


# ---------------------------------------------------------------------------
# Задача 1: изоляция — механизмом, а не предикатом
# ---------------------------------------------------------------------------


def test_the_isolation_hides_a_neighbours_row_from_every_query_of_the_app_role(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Строка тенанта ``B`` не видна сессии ``A`` — ни счётом, ни адресом, ни удалением.

    В тексте запросов предиката по тенанту НЕТ: изоляцию делает RLS, и узел
    проверяет именно её. Удаление тоже идёт без предиката — грант ``delete``
    выдан, и он обязан быть тенантным той же политикой.
    """
    mine, neighbour = pair
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        _owner_insert(owner, mine)
        foreign_id = _owner_insert(owner, neighbour)

    with as_tenant(app_role_url, mine) as conn:
        seen = conn.execute("select tenant_id from app.contour_error").fetchall()
        by_id = conn.execute(
            "select 1 from app.contour_error where id = %s", (foreign_id,)
        ).fetchall()
        by_tenant = conn.execute(
            "select 1 from app.contour_error where tenant_id = %s", (neighbour,)
        ).fetchall()
    assert [row[0] for row in seen] == [mine], (
        f"сессия A видит строки журнала {seen}, а ожидалась ровно своя: лишняя строка — "
        f"сосед читается через границу тенанта, пустота — политика не пускает и хозяина"
    )
    assert by_id == [] and by_tenant == [], "строка соседа нашлась адресом"

    with as_tenant(app_role_url, mine) as conn:
        removed = conn.execute("delete from app.contour_error").rowcount
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert removed == 1, f"удаление без предиката тронуло {removed} строк"
        assert owner_count(owner, mine) == 0
        assert owner_count(owner, neighbour) == 1, "удаление сессии A сняло строку соседа"


def test_the_isolation_refuses_a_row_written_into_a_neighbour(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Вставка строки с тенантом соседа под сессией ``A`` отвергается политикой.

    Это половина ``with check``. Замер ``06-04``: простое удаление ``with check``
    у политики ``for all`` ХОЛОСТО — Postgres переиспользует ``using`` как
    проверку вставки; краснит только подмена на ``with check (true)``.
    """
    mine, neighbour = pair
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with as_tenant(app_role_url, mine) as conn:
            conn.execute(
                "insert into app.contour_error (tenant_id, component, code, reason)"
                " values (%s, 'agent', %s, 'Чужая строка')",
                (neighbour, MACHINE_CODE),
            )
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert owner_count(owner, neighbour) == 0, "строка легла соседу"


# ---------------------------------------------------------------------------
# Задача 1: откат и довыдача права — четыре каталога
# ---------------------------------------------------------------------------


def _catalogue(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, object]:
    """Четыре показания: таблица, политика, гранты, право ``contour:read`` по ролям контура."""
    table = conn.execute(
        "select count(*) from pg_class as c join pg_namespace as n on n.oid = c.relnamespace"
        " where n.nspname = 'app' and c.relname = 'contour_error'"
    ).fetchone()
    policy = conn.execute(
        "select count(*) from pg_policy as p join pg_class as c on c.oid = p.polrelid"
        " where c.relname = 'contour_error'"
    ).fetchone()
    grants = conn.execute(
        "select count(*) from information_schema.role_table_grants"
        " where table_schema = 'app' and table_name = 'contour_error'"
    ).fetchone()
    holders = [
        str(row[0])
        for row in conn.execute(
            "select r.code from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and rc.capability = %s order by 1",
            (tenant_id, READ_CAPABILITY),
        ).fetchall()
    ]
    assert table is not None and policy is not None and grants is not None
    return {
        "table": int(table[0]),
        "policy": int(policy[0]),
        "grants": int(grants[0]),
        "holders": holders,
    }


def _a_contour_with_four_roles(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Контур в состоянии «до ``0044``»: четыре роли, у каждой по маркеру, ``contour:read`` нет.

    Строится РУКАМИ владельцем: сид прочитал бы уже исправленный ``DEFAULT_ROLES``
    и дал бы зелёный узел при ревизии, не делающей ничего.
    """
    tenant_id = _new_tenant(conn, "до 0044")
    for code in ("admin", "head", "manager", "agent"):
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


@pytest.mark.slow
def test_the_rollback_removes_the_table_the_policy_the_grants_and_the_right(
    migrated_db: str,
) -> None:
    """``downgrade`` до ``0043`` снимает всё по ЧЕТЫРЁМ каталогам; ``upgrade`` довыдаёт право.

    Контур заводится при ``0043`` — то есть ДО журнала, — поэтому право ему может
    выдать только ревизия (вторая половина Pitfall 8; первая — ``_ADMIN``, её
    держит гейт полноты). Ровно у ``admin`` и ни у кого больше.

    Все ``assert`` — ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем следующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    tenant_id: uuid.UUID | None = None
    try:
        command.downgrade(cfg, BEFORE_JOURNAL)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            tenant_id = _a_contour_with_four_roles(conn)
            before = _catalogue(conn, tenant_id)
        command.upgrade(cfg, JOURNAL_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            after = _catalogue(conn, tenant_id)
        command.downgrade(cfg, BEFORE_JOURNAL)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            rolled = _catalogue(conn, tenant_id)
    finally:
        command.upgrade(cfg, "head")
        if tenant_id is not None:
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                _drop_tenant(conn, tenant_id)

    assert schema_revision(migrated_db) == schema_head()
    assert before == {"table": 0, "policy": 0, "grants": 0, "holders": []}, (
        f"контур собран не в состоянии «до 0044»: {before}"
    )
    assert after["table"] == 1 and after["policy"] == 1, f"после 0044: {after}"
    assert after["grants"] >= 3, f"после 0044 грантов на журнал: {after['grants']}"
    assert after["holders"] == ["admin"], (
        f"ревизия 0044 довыдала contour:read ролям {after['holders']}: состояние контура — "
        f"сведение АДМИНИСТРАТОРА, и заведённый контур получает право только отсюда"
    )
    assert rolled == before, (
        f"откат 0044 оставил след: {rolled}. Ревизия, чей downgrade оставляет таблицу, "
        f"политику, грант или право, объявляет откат существующим и им не является"
    )


@pytest.mark.slow
def test_the_rollback_returns_the_schema_of_0043(migrated_db: str) -> None:
    """Откат ``0044`` возвращает схему к ``0043`` — слепком против эталона в ОТДЕЛЬНОЙ базе."""
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_JOURNAL)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head != reference, "слепок head равен эталону 0043 — узел сравнивал бы одинаковое"
    assert rolled_back == reference, "downgrade 0044 оставил схему не в состоянии 0043"
    assert restored == at_head, "повторный upgrade не вернул состояние head"


# ---------------------------------------------------------------------------
# Задача 2: одна дверь — компонент из реестра, код по форме, окно на записи
# ---------------------------------------------------------------------------

#: Корень исходников бэкенда — для узла-грепа «одна дверь».
_SRC: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Законная причина узлов двери — русская фраза без единой иглы.
_REASON: Final = "Почтовый сервер не принял письмо: исходящий SMTP недоступен."


def _system(tenant_id: uuid.UUID) -> Actor:
    """Системный актор тенанта — транзакция писателя, права ему не нужны."""
    return Actor(
        kind="system",
        id=UserId(uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://test/contour-journal")),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )


class _CountingUow:
    """Транзакция-счётчик: узел «отвергнуто ДО базы» читает число запросов."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def execute(self, query: LiteralString, params: Any = None, /) -> Any:
        self.queries.append(query)
        raise AssertionError(f"дверь дошла до базы: {query}")


def _owner_backdated(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, age: timedelta
) -> None:
    """Строка журнала, «случившаяся» ``age`` назад, — владельцем, мимо двери."""
    conn.execute(
        "insert into app.contour_error (tenant_id, component, code, reason, occurred_at)"
        " values (%s, 'agent', 'unexpected', 'Старая строка узла', now() - %s)",
        (tenant_id, age),
    )


async def test_the_door_writes_one_row_under_the_session_tenant(
    migrated_db: str, database: Database, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Дверь кладёт ровно одну строку — в тенант СЕССИИ; у соседа ноль."""
    mine, neighbour = pair
    async with database.unit_of_work(_system(mine)) as uow:
        written = await record_failure(
            uow, component="agent", code="mail.unavailable", reason=_REASON
        )
    assert written is True
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = owner.execute(
            "select tenant_id, component, code, reason from app.contour_error"
            " where tenant_id = any(%s)",
            ([mine, neighbour],),
        ).fetchall()
    assert rows == [(mine, "agent", "mail.unavailable", _REASON)], rows


async def test_the_door_refuses_a_component_outside_the_registry(
    migrated_db: str, database: Database, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Ключ вне реестра — ``ValueError`` и НОЛЬ строк, а не тихая запись без подписи."""
    mine, _ = pair
    assert "api" not in COMPONENT_KEYS, "предпосылка узла: ключа api в реестре нет"
    with pytest.raises(ValueError, match="нет в реестре"):
        async with database.unit_of_work(_system(mine)) as uow:
            await record_failure(uow, component="api", code="mail.unavailable", reason=_REASON)
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert owner_count(owner, mine) == 0, "строка с компонентом вне реестра легла в журнал"


def test_the_door_knows_exactly_the_registry() -> None:
    """Множество допустимых компонентов — ключи реестра, ни больше ни меньше."""
    assert COMPONENT_KEYS == {item.key for item in HEALTH_COMPONENTS}


@pytest.mark.parametrize(
    "code",
    [FREE_TEXT_CODE, "Mail.Unavailable", "smtp unreachable", "db-refused", "", "код"],
)
async def test_the_door_refuses_a_code_of_the_wrong_form_before_the_database(code: str) -> None:
    """Код не той формы отвергается ПИТОНОМ, до первого запроса: ``CHECK`` — второй рубеж."""
    uow = _CountingUow()
    with pytest.raises(ValueError, match="не отвечает форме"):
        await record_failure(uow, component="agent", code=code, reason=_REASON)
    assert uow.queries == [], f"дверь дошла до базы с кодом {code!r}"


def test_the_door_and_the_revision_share_one_code_form() -> None:
    """Форма кода в питоне и в ``CHECK`` ревизии — одна строка, а не две похожих."""
    revision = (
        Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0044_contour_journal.py"
    ).read_text(encoding="utf-8")
    found = re.search(r'^CODE_FORM = "(.+)"$', revision, re.MULTILINE)
    assert found is not None, "в ревизии нет константы CODE_FORM"
    assert found.group(1) == CODE_PATTERN.pattern


@pytest.mark.parametrize(
    "reason",
    [
        *(f"Отказ: {needle} в причине" for needle, _ in RAW_EXCEPTION_NEEDLES),
        'Traceback (most recent call last):\n  File "/app/x.py", line 1',
        "Нет связи: postgresql://corecrm_app:secret@db:5432/corecrm",
        "Нет связи: host=db password=secret",
        "Ход упал: ForeignKeyViolation('agent_run_client_same_tenant_fk')",
        "connection refused",
        "   ",
        "",
        "Я" * (REASON_MAX_CHARS + 1),
    ],
)
async def test_the_door_refuses_a_reason_that_is_not_a_ready_russian_phrase(reason: str) -> None:
    """Сырое исключение, пустая, слишком длинная и нерусская причина — отказ ДО базы."""
    uow = _CountingUow()
    with pytest.raises(ValueError, match="причин"):
        await record_failure(uow, component="agent", code="unexpected", reason=reason)
    assert uow.queries == []


def test_every_declared_failure_passes_its_own_door() -> None:
    """Перечень кодов: форма, причина по правилу двери, уникальность — у КАЖДОГО."""
    codes = [item.code for item in FAILURES]
    assert len(codes) == len(set(codes)), f"код повторяется в перечне: {codes}"
    for item in FAILURES:
        assert CODE_PATTERN.fullmatch(item.code), item.code
        failures._check("agent", item.code, item.reason)


def test_the_permanent_codes_are_one_closed_list_and_their_reason_tells_the_truth() -> None:
    """``D-11-17``, решение владельца: постоянный код ровно один, и его причина не обещает повтора.

    Список закрыт ЧИСЛОМ, а не «подмножеством»: внесённый в него лечимый код
    (``agent.account_missing``) терял бы событие, которое пройдёт, когда учётка
    появится (``D-11-14``). Причина постоянного кода едет на экран
    администратора и обязана говорить правду о том, придёт ли событие снова:
    после ``term()`` оно не придёт. Причина лечимого — наоборот, о снятии с
    очереди не говорит.
    """
    permanent = failures.PERMANENT_FAILURES
    assert permanent == frozenset({failures.SUBJECT_MISSING}), (
        f"перечень постоянных кодов {sorted(item.code for item in permanent)}; решение владельца"
        " D-11-17 — ровно event.subject_missing"
    )
    assert permanent <= set(FAILURES), "постоянный код вне перечня FAILURES — второй дом кодов"
    decided = {item.code: failures.is_permanent(item) for item in FAILURES}
    assert decided == {item.code: item in permanent for item in FAILURES}, decided
    for item in FAILURES:
        reason = item.reason.lower()
        if item in permanent:
            assert "снято с очереди" in reason, f"{item.code}: молчит о снятии: {item.reason}"
            assert "снова" not in reason and "ждёт" not in reason, (
                f"{item.code}: причина постоянного кода обещает повтор, которого нет: {item.reason}"
            )
        else:
            assert "снято с очереди" not in reason, (
                f"{item.code}: причина лечимого кода говорит о снятии с очереди: {item.reason}"
            )


def test_the_reason_limit_is_two_lines_of_the_settings_column() -> None:
    """144 = 2 × 72ch: предел причины выведен из колонки вкладки, а не выбран."""
    assert REASON_MAX_CHARS == 2 * 72


async def test_the_door_writes_nothing_for_a_tenant_that_is_gone(
    migrated_db: str, database: Database
) -> None:
    """Тенанта нет — строки нет НИГДЕ, дверь отвечает ``False``: объявленная граница.

    Ищется строка ЭТОГО отказа по всему кластеру — по причине с меткой узла, а не по
    адресу ``gone`` (WR-206 ревью фазы 11): строку контура, которого нет, база не
    примет сама (внешний ключ ``contour_error.tenant_id``, ``0044``), и счёт по такому
    адресу равен нулю по построению. Регресс класса IN-01 — дверь исполнена сессией,
    обходящей RLS, или тело «всем видимым контурам» — кладёт строку в журнал КАЖДОГО
    контура кластера; метка причины находит её там, а чужих строк не считает.
    """
    gone = uuid.uuid4()
    reason = f"{_REASON[:-1]} (узел {gone.hex[:8]})."
    async with database.unit_of_work(_system(gone)) as uow:
        written = await record_failure(uow, component="agent", code="unexpected", reason=reason)
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        landed = owner.execute(
            "select tenant_id from app.contour_error where reason = %s", (reason,)
        ).fetchall()
    assert landed == [], (
        f"строка про снесённый контур легла в журналы {len(landed)} контуров: {landed[:3]}"
    )
    assert written is False


async def test_the_retention_prunes_old_rows_of_the_tenant_and_spares_the_neighbour(
    migrated_db: str, database: Database, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Запись подрезает окно СВОЕГО тенанта; старые строки соседа живут — счёт по обоим."""
    mine, neighbour = pair
    stale = RETENTION + timedelta(days=1)
    fresh = RETENTION - timedelta(days=1)
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        for tenant in (mine, neighbour):
            _owner_backdated(owner, tenant, stale)
            _owner_backdated(owner, tenant, stale)
            _owner_backdated(owner, tenant, fresh)
        before = (owner_count(owner, mine), owner_count(owner, neighbour))

    async with database.unit_of_work(_system(mine)) as uow:
        assert await record_failure(uow, component="agent", code="unexpected", reason=_REASON)

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        after = (owner_count(owner, mine), owner_count(owner, neighbour))
    assert before == (3, 3), before
    assert after == (2, 3), (
        f"строк журнала (свой, сосед) до {before}, после {after}; ожидалось (2, 3): две "
        f"старше окна у своего ушли, свежая и новая остались, у соседа не тронуто ничего"
    )


def test_the_retention_is_longer_than_the_longest_screen_window() -> None:
    """Окно журнала заведомо длиннее окна экрана: иначе группы терялись бы на границе.

    Окно экрана — решение ``11-10``; самое длинное осмысленное — неделя дайджеста.
    ``11-10`` добавил сюда своё окно раздела ошибок ИМПОРТОМ: число, переписанное
    литералом, было бы вторым домом и разошлось бы с экраном молча.
    """
    assert timedelta(days=DIGEST_PERIOD_DAYS) * 4 <= RETENTION
    assert timedelta(days=ERRORS_WINDOW_DAYS) < RETENTION, (
        f"окно раздела ошибок {ERRORS_WINDOW_DAYS} сут. не короче хранения {RETENTION}"
    )


def _src_hits(pattern: str) -> dict[str, int]:
    hits: dict[str, int] = {}
    for path in sorted(_SRC.rglob("*.py")):
        count = len(re.findall(pattern, path.read_text(encoding="utf-8"), re.IGNORECASE))
        if count:
            hits[path.relative_to(_SRC).as_posix()] = count
    return hits


def test_one_door_writes_the_journal() -> None:
    """``insert into app.contour_error`` в ``backend/src`` — РОВНО один раз, в двери.

    Удаление прикладной ролью — тоже один раз (подрезка окна). Второе удаление — словарь
    порядка уборки контура (``app/tenants/deletion.py``, план ``12.1-10``; до него —
    ``seed/loader.py``): его исполняет ВЛАДЕЛЕЦ, уборкой сида или удалением контура, и стоит
    оно в этом счёте отдельно, поимённо.
    """
    inserts = _src_hits(r"insert\s+into\s+app\.contour_error")
    assert inserts == {"app/failures.py": 1}, f"вставки в журнал: {inserts} — второй дом записи"
    deletes = _src_hits(r"delete\s+from\s+app\.contour_error")
    assert deletes == {"app/failures.py": 1, "app/tenants/deletion.py": 1}, (
        f"удаления из журнала: {deletes}. Прикладная роль удаляет ровно подрезкой окна"
    )


# ---------------------------------------------------------------------------
# Задача 3: мёртвый потребитель доезжает до журнала — ВОСПРОИЗВЕДЕНИЕ дефекта 1
# ---------------------------------------------------------------------------


class _LogSpy:
    """Строки лога модуля консюмера — то, что сегодня видно ТОЛЬКО в логе контейнера.

    Подменяется ЛОГГЕР МОДУЛЯ (прецедент ``test_document_parse.capture_logs``):
    ``structlog`` настроен с ``cache_logger_on_first_use``, и ``capture_logs`` не
    перехватил бы логгер, связанный при импорте.
    """

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.lines.append({"event": event, **fields})

    debug = info = warning = error = exception = _record


async def _until(predicate: Any, *, seconds: float) -> bool:
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return False


@pytest.mark.slow
async def test_the_dead_consumer_reaches_the_journal_of_its_tenant(
    nats_js: str,
    migrated_db: str,
    database: Database,
    domain: Contour,
    agent_user: uuid.UUID,
    pair: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Дефект 1 роадмапа ЖИВЫМ: событие про клиента, которого нет, и настоящий цикл агента.

    Сценарий замера фазы 6: базу пересеяли, а в стриме осталось событие
    ``interaction.created`` про клиента, которого в контуре больше нет. Потребитель
    поднят ПРОДУКТОВЫМ циклом ``run_agent_consumer`` на настоящем брокере, ход —
    настоящей петлёй и шиной; двойники ровно два (индекс и модель), и до них ход
    не доходит. Отказ на шаге 0 (внешний ключ ``agent_run``) — постоянный код.

    **С плана ``11-23`` (решение владельца ``D-11-17``) цикл НЕ переподключается.**
    До него отказ уходил наружу, и единственным следом цикла была строка
    ``agent.consumer.loop.retry``; узел ждал её. Теперь проход кладёт строку
    журнала, завершает событие (``term()``) и пишет ``agent.trigger.terminated`` —
    узел ждёт её, а строки переподключения быть не должно вовсе (инверсия, а не
    удаление: прецедент ``10-25``/``11-07``).

    Утверждение — про ПРОДУКТ: у тенанта появилась ровно одна строка журнала
    контура, видимая его администратору, а у соседа — ноль.
    """
    _, neighbour = pair
    spy = _LogSpy()
    monkeypatch.setattr(agent_consumer, "log", spy)
    deps, _ = test_agent_run.deps_for(CommandBus(database), agent_user, [])

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        assert tenant_id == domain.tenant_id
        return deps

    async def reconcile() -> None:
        return None

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        others_before = owner_count_of(owner, neighbour)

    async with test_agent_trigger._jetstream(nats_js) as js:
        await test_agent_trigger._publish_interaction(
            js, domain.tenant_id, interaction_id=uuid.uuid4(), client_id=uuid.uuid4()
        )
        runner = asyncio.create_task(
            agent_consumer.run_agent_consumer(
                nats_url=nats_js,
                deps_for=deps_for,
                reconcile=reconcile,
                journal=cli._contour_journal(database),
            )
        )
        try:
            seen = await _until(
                lambda: any(line["event"] == "agent.trigger.terminated" for line in spy.lines),
                seconds=40,
            )
        finally:
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner

    terminated = [line for line in spy.lines if line["event"] == "agent.trigger.terminated"]
    retry = [line for line in spy.lines if line["event"] == "agent.consumer.loop.retry"]
    assert seen and terminated, f"цикл не завершил мёртвое событие: {spy.lines}"
    assert not retry, (
        f"постоянный отказ всё ещё роняет проход и переподключает цикл: {retry}. Решение"
        " владельца D-11-17 — завершить событие после строки журнала, а не поднимать"
    )
    assert terminated[0]["code"] == "event.subject_missing", terminated
    assert terminated[0]["tenant_id"] == str(domain.tenant_id), terminated
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = owner.execute(
            "select component, code, reason from app.contour_error where tenant_id = %s",
            (domain.tenant_id,),
        ).fetchall()
        others_after = owner_count_of(owner, neighbour)
    assert others_before == others_after == 0, "отказ контура лёг строкой чужому тенанту"
    assert len(rows) == 1, (
        f"строк журнала контура у тенанта: {len(rows)}. В логе процесса при этом: {terminated[0]}"
    )
    assert rows[0][:2] == ("agent", "event.subject_missing"), rows


def _rows_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            "select component, code from app.contour_error where tenant_id = %s order by id",
            (tenant_id,),
        ).fetchall()
    ]


#: Пауза зонда после выдачи — длиннее его ``ack_wait`` (1 с): неподтверждённое и
#: незавершённое сообщение к следующему ``fetch`` сервер уже перевыдал бы.
_PROBE_ACK_WAIT: Final = 1.0
_PROBE_PAUSE: Final = 1.5

#: Сколько ждёт ``fetch`` зонда, когда выдавать нечего. Первая выдача приходит
#: сразу (сообщение уже в стриме); вторая ждёт ровно столько, если перевыдачи нет.
_PROBE_FETCH: Final = 3.0

#: Payload, который все три потребителя читают своим поводом: агент — карточку и
#: взаимодействие, разбор и расшифровка — субъект и действие. Ключи не мешают
#: друг другу, поэтому одна форма годится на любой из трёх проходов.
_PayloadFn = Callable[[], dict[str, object]]


def _any_payload() -> dict[str, object]:
    return {
        "client_id": str(uuid.uuid4()),
        "interaction_id": str(uuid.uuid4()),
        "subject_id": str(uuid.uuid4()),
        "action_id": 1,
    }


def _subject_of(module: Any, tenant_id: uuid.UUID) -> str:
    """Subject события потребителя — из ЕГО фильтра, а не литералом второго дома."""
    return str(module.FILTER_SUBJECT).replace("*", str(tenant_id), 1)


async def _publish(js: Any, module: Any, tenant_id: uuid.UUID) -> None:
    await js.publish(
        _subject_of(module, tenant_id),
        json.dumps(_any_payload()).encode("utf-8"),
        headers={nats_relay.MSG_ID_HEADER: f"probe-{uuid.uuid4()}"},
    )


async def _deliveries(run_pass: Callable[[], Awaitable[int]], *, times: int = 2) -> list[str]:
    """Исход каждой выдачи зонда словами: «вернул N» либо «поднял Тип».

    Исходы СОБИРАЮТСЯ целиком и утверждаются после: упавшая первой выдача не
    прячет вторую, а замер ``D-11-17`` — это ровно вторая выдача (событие пришло
    снова, строка легла снова). Второй проход и есть второй ``fetch``: перевыдачи
    нет — он возвращает ноль по таймауту выборки.
    """
    outcomes: list[str] = []
    for _ in range(times):
        try:
            outcomes.append(f"вернул {await run_pass()}")
        except Exception as raised:  # исход выдачи — наблюдение узла, а не его отказ
            outcomes.append(f"поднял {type(raised).__name__}")
        await asyncio.sleep(_PROBE_PAUSE)
    return outcomes


async def _queue_state(js: Any, durable: str) -> dict[str, int]:
    """Состояние зонда НА СЕРВЕРЕ: счётчик двойника доказал бы вызов, а не очередь."""
    info = await js.consumer_info(nats_relay.STREAM_NAME, durable)
    return {
        "num_redelivered": int(info.num_redelivered),
        "num_ack_pending": int(info.num_ack_pending),
    }


@pytest.mark.slow
async def test_a_permanent_failure_of_the_agent_leaves_one_row_and_no_redelivery(
    nats_js: str,
    migrated_db: str,
    database: Database,
    domain: Contour,
    agent_user: uuid.UUID,
) -> None:
    """``D-11-17``, решение владельца: постоянный код — РОВНО одна строка и НОЛЬ перевыдач.

    **Инверсия узла ``11-09``, а не удаление** (прецедент ``10-25``/``11-07``).
    Прежний узел этого места утверждал «две выдачи — две строки»: неисполнимое
    событие приходило снова каждые ``ACK_WAIT_SECONDS``, и каждая выдача ложилась
    строкой (12 зависших сообщений агента — около 2 470 строк в сутки на контур).
    Решение владельца это отменяет: событие про запись, которой нет и не
    появится, завершается ``term()``, и строка журнала — его последний след.

    Перевыдача мерится НА СЕРВЕРЕ (второй ``fetch`` и ``consumer_info``) зондом с
    коротким ``ack_wait`` (форма ``test_agent_trigger``): ждать продуктовые 420 с
    нельзя, а механизм тот же серверный.
    """
    deps, _ = test_agent_run.deps_for(CommandBus(database), agent_user, [])

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        return deps

    probe = "contour-journal-permanent-probe"
    async with test_agent_trigger._jetstream(nats_js, durable=probe) as js:
        await agent_consumer.ensure_consumer(js, durable=probe, ack_wait=_PROBE_ACK_WAIT)
        psub = await js.pull_subscribe_bind(probe, stream=nats_relay.STREAM_NAME)
        await test_agent_trigger._publish_interaction(
            js, domain.tenant_id, interaction_id=uuid.uuid4(), client_id=uuid.uuid4()
        )
        journal = cli._contour_journal(database)
        outcomes = await _deliveries(
            lambda: agent_consumer.agent_pass(
                psub, deps_for=deps_for, journal=journal, timeout=_PROBE_FETCH
            )
        )
        queue = await _queue_state(js, probe)

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = _rows_of(owner, domain.tenant_id)
    observed = {"выдачи": outcomes, "строки": rows, **queue}
    assert observed == {
        "выдачи": ["вернул 0", "вернул 0"],
        "строки": [("agent", "event.subject_missing")],
        "num_redelivered": 0,
        "num_ack_pending": 0,
    }, (
        f"постоянный отказ агента: {observed}. Решение владельца D-11-17 — одна строка журнала"
        " и ноль перевыдач: событие про запись, которой нет, приходило бы вечно"
    )


@pytest.mark.slow
async def test_a_curable_failure_of_the_agent_is_redelivered_with_a_row_per_delivery(
    nats_js: str, migrated_db: str, database: Database, domain: Contour
) -> None:
    """Лечимый код (``agent.account_missing``) перевыдаётся как прежде — и пишет строку на выдачу.

    Учётку ищет ПРОДУКТОВАЯ функция процесса (``cli._agent_actor_required``) в
    контуре, где её не заводили. Событие обязано дожить до того дня, когда
    учётку заведут (``D-11-14``, решение владельца дословно): завершить его
    значило бы потерять работу контура. Проба (а) — этот код в списке
    постоянных — краснит именно этот узел.
    """

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        await cli._agent_actor_required(database, tenant_id)
        raise AssertionError("учётка агента нашлась в контуре, где её не заводили")

    probe = "contour-journal-curable-probe"
    async with test_agent_trigger._jetstream(nats_js, durable=probe) as js:
        await agent_consumer.ensure_consumer(js, durable=probe, ack_wait=_PROBE_ACK_WAIT)
        psub = await js.pull_subscribe_bind(probe, stream=nats_relay.STREAM_NAME)
        await test_agent_trigger._publish_interaction(
            js, domain.tenant_id, interaction_id=uuid.uuid4(), client_id=uuid.uuid4()
        )
        journal = cli._contour_journal(database)
        outcomes = await _deliveries(
            lambda: agent_consumer.agent_pass(
                psub, deps_for=deps_for, journal=journal, timeout=_PROBE_FETCH
            )
        )
        queue = await _queue_state(js, probe)

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = _rows_of(owner, domain.tenant_id)
    observed = {"выдачи": outcomes, "строки": rows, **queue}
    assert (
        outcomes == ["поднял AgentAccountMissing"] * 2
        and rows == [("agent", "agent.account_missing")] * 2
        and queue["num_ack_pending"] == 1
        and queue["num_redelivered"] >= 1
    ), (
        f"лечимый отказ агента: {observed}. Ждали две выдачи с отказом, две строки и"
        " неподтверждённое сообщение на сервере: событие обязано дождаться учётки (D-11-14)"
    )


#: Писатели разбора и расшифровки: модуль, имя рабочей функции, которую видит
#: КОНСЮМЕР (подмена на этом имени — прецедент ``11-09``), и проход.
_WRITERS: Final[dict[str, tuple[Any, str, Callable[..., Awaitable[int]]]]] = {
    "docparse": (doc_consumer, "parse_one", doc_consumer.docparse_pass),
    "stttranscribe": (stt_consumer, "transcribe_one", stt_consumer.stt_pass),
}


def _curable_refusal_of(component: str) -> Exception:
    """Повторяемый отказ воркера — лечится обстановкой (том, воркер), код ``worker.refused``."""
    if component == "docparse":
        return DocumentParseFailed("document-not-stored", "том хранилища не смонтирован")
    return SttTranscribeFailed("worker-unreachable", "воркер расшифровки не отвечает")


def _subject_gone() -> Exception:
    """Отказ, исполниться которому нельзя НИКОГДА: внешний ключ на запись, которой нет.

    Тот же класс, что даёт драйвер (SQLSTATE ``23503`` — атрибут класса), поэтому
    код выводит продуктовый :func:`~corecrm.app.failures.classify`, а не узел.
    """
    return psycopg.errors.ForeignKeyViolation(
        'insert or update on table "call_transcript" violates foreign key constraint'
    )


def _raising(failure: Exception) -> Callable[..., Awaitable[Any]]:
    async def work(*args: Any, **kwargs: Any) -> Any:
        raise failure

    return work


@pytest.mark.slow
@pytest.mark.parametrize("kind", ["постоянный", "лечимый"])
@pytest.mark.parametrize("component", sorted(_WRITERS))
async def test_a_writer_terminates_a_permanent_failure_and_redelivers_a_curable_one(
    component: str,
    kind: str,
    nats_js: str,
    migrated_db: str,
    database: Database,
    pair: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Разбор и расшифровка на СЕРВЕРЕ: постоянный — строка и ноль перевыдач, лечимый — перевыдача.

    Форма проверки, названная владельцем: узел на КАЖДОМ из трёх потребителей.
    Рабочая функция подменена на имени консюмера, поэтому предмет узла — ветка
    отказа прохода и очередь под ней, а не воркер.
    """
    mine, neighbour = pair
    module, work, run = _WRITERS[component]
    failure = _subject_gone() if kind == "постоянный" else _curable_refusal_of(component)
    monkeypatch.setattr(module, work, _raising(failure))

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        return None

    probe = f"contour-journal-{component}-{'permanent' if kind == 'постоянный' else 'curable'}"
    async with test_agent_trigger._jetstream(nats_js, durable=probe) as js:
        await module.ensure_consumer(js, durable=probe, ack_wait=_PROBE_ACK_WAIT)
        psub = await js.pull_subscribe_bind(probe, stream=nats_relay.STREAM_NAME)
        await _publish(js, module, mine)
        journal = cli._contour_journal(database)
        outcomes = await _deliveries(
            lambda: run(psub, deps_for=deps_for, journal=journal, timeout=_PROBE_FETCH)
        )
        queue = await _queue_state(js, probe)

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = _rows_of(owner, mine)
        assert owner_count(owner, neighbour) == 0
    observed = {"выдачи": outcomes, "строки": rows, **queue}
    if kind == "постоянный":
        assert observed == {
            "выдачи": ["вернул 0", "вернул 0"],
            "строки": [(component, "event.subject_missing")],
            "num_redelivered": 0,
            "num_ack_pending": 0,
        }, f"постоянный отказ {component}: {observed}; ждали одну строку и ноль перевыдач"
        return
    assert (
        outcomes == [f"поднял {type(failure).__name__}"] * 2
        and rows == [(component, "worker.refused")] * 2
        and queue["num_ack_pending"] == 1
        and queue["num_redelivered"] >= 1
    ), f"лечимый отказ {component}: {observed}; ждали перевыдачу и строку на каждую выдачу"


#: Три прохода по имени ключа реестра — для узлов двойника «строка не легла».
_PASSES: Final[dict[str, tuple[Any, Callable[..., Awaitable[int]]]]] = {
    "agent": (agent_consumer, agent_consumer.agent_pass),
    "docparse": (doc_consumer, doc_consumer.docparse_pass),
    "stttranscribe": (stt_consumer, stt_consumer.stt_pass),
}


@pytest.mark.slow
@pytest.mark.parametrize("journal_state", ["тенанта нет в реестре", "журнал не открывается"])
@pytest.mark.parametrize("component", sorted(_PASSES))
async def test_a_permanent_failure_without_its_row_is_raised_and_not_terminated(
    component: str,
    journal_state: str,
    migrated_db: str,
    database: Database,
    pair: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Постоянный код БЕЗ легшей строки — перевыдача, а не завершение (``T-11-23-03``).

    Решение владельца называет строку журнала ПОСЛЕДНИМ следом события.
    Завершить событие, чья строка не легла, значило бы стереть его без следа.
    Два исхода журнала, в которых строки нет: тенанта нет в реестре (граница
    ``11-09`` — событие про снесённый контур) и транзакция журнала не открылась
    (форма ``_no_journal``: база моргнула). В обоих проход ПОДНИМАЕТ отказ, как до
    плана, и сообщение не подтверждено и не завершено. Проба (г) — условие
    ``recorded`` снято — краснит оба.
    """
    module, run = _PASSES[component]
    mine, neighbour = pair
    if journal_state == "тенанта нет в реестре":
        tenant = uuid.uuid4()
        journal: Any = cli._contour_journal(database)
    else:
        tenant = mine
        journal = test_agent_trigger._no_journal
    msg = FakeMsg(
        subject=_subject_of(module, tenant), data=json.dumps(_any_payload()).encode("utf-8")
    )

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        raise _subject_gone()

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        before = owner_count_of(owner, tenant, mine, neighbour)
    raised = "ничего"
    try:
        await run(_OneMessage(msg), deps_for=deps_for, journal=journal)  # type: ignore[arg-type]
    except psycopg.errors.ForeignKeyViolation as failed:
        raised = type(failed).__name__
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        laid = owner_count_of(owner, tenant, mine, neighbour) - before
    # Исход собирается целиком: «не поднял» и «завершил» — разные дефекты одной
    # правки, и упавшее первым не должно прятать второе.
    observed = {"поднял": raised, "term": msg.terms, "ack": msg.acks, "строк легло": laid}
    assert observed == {"поднял": "ForeignKeyViolation", "term": 0, "ack": 0, "строк легло": 0}, (
        f"{component}, {journal_state}: {observed}. Событие без легшей строки обязано подняться"
        " и остаться незавершённым и неподтверждённым — иначе его последний след стёрт"
    )


@pytest.mark.slow
@pytest.mark.parametrize("component", sorted(_WRITERS))
async def test_a_permanent_failure_of_a_writer_is_terminated_after_its_row(
    component: str,
    migrated_db: str,
    database: Database,
    pair: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Двойник писателя: постоянный код — строка своим ключом, ``term`` один раз, ``ack`` ноль."""
    mine, neighbour = pair
    module, work, run = _WRITERS[component]
    monkeypatch.setattr(module, work, _raising(_subject_gone()))
    msg = FakeMsg(
        subject=_subject_of(module, mine), data=json.dumps(_any_payload()).encode("utf-8")
    )

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        return None

    returned = await run(
        _OneMessage(msg),  # type: ignore[arg-type]
        deps_for=deps_for,
        journal=cli._contour_journal(database),
    )
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = _rows_of(owner, mine)
        assert owner_count(owner, neighbour) == 0
    assert (returned, rows, msg.terms, msg.acks) == (
        0,
        [(component, "event.subject_missing")],
        1,
        0,
    ), f"{component}: вернул {returned}, строки {rows}, term {msg.terms}, ack {msg.acks}"


#: Проходы трёх потребителей, чью ветку ``except Exception as failed`` судит узел
#: одного дома. Остальные ветки модулей (ядовитый payload, ``TimeoutError``,
#: нечитаемый повод) узел не судит: их решения не про коды журнала.
_FAILURE_BRANCHES: Final[dict[str, tuple[Any, str]]] = {
    "agent_consumer": (agent_consumer, "agent_pass"),
    "doc_consumer": (doc_consumer, "docparse_pass"),
    "stt_consumer": (stt_consumer, "stt_pass"),
}


def _branches_of(module: Any, function: str) -> list[ast.ExceptHandler]:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    body = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == function
    )
    return [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name)
        and node.type.id == "Exception"
        and node.name == "failed"
    ]


def _calls(node: ast.AST) -> set[str]:
    """Вызовы вида ``x.y(...)`` в поддереве — ``"x.y"`` либо ``".y"`` у сложного ``x``."""
    found: set[str] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
            owner = item.func.value.id if isinstance(item.func.value, ast.Name) else ""
            found.add(f"{owner}.{item.func.attr}")
    return found


def test_the_permanent_decision_has_one_home_and_no_consumer_names_a_code() -> None:
    """Решение «повторять бесполезно» живёт в ``failures.py``; ветки отказа его СПРАШИВАЮТ.

    Перечень постоянных кодов, размазанный по трём потребителям, разошёлся бы
    на первой правке (решение владельца: «одним местом рядом с
    ``failures.py``»). Поэтому ветка ``except Exception as failed`` каждого прохода
    не держит ни литерала кода из :data:`FAILURES`, ни имени ``SUBJECT_MISSING``,
    зовёт ``failures.is_permanent`` и ``term`` и не зовёт ``ack``. Проба (в) —
    сравнение ``failure.code == "event.subject_missing"`` у расшифровки — краснит
    этот узел.
    """
    codes = {item.code for item in FAILURES}
    offenders: dict[str, list[str]] = {}
    for module_name, (module, function) in _FAILURE_BRANCHES.items():
        branches = _branches_of(module, function)
        problems: list[str] = []
        if len(branches) != 1:
            offenders[module_name] = [f"веток except Exception as failed: {len(branches)}"]
            continue
        (branch,) = branches
        literals = {
            item.value
            for item in ast.walk(branch)
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        }
        names = {item.id for item in ast.walk(branch) if isinstance(item, ast.Name)} | {
            item.attr for item in ast.walk(branch) if isinstance(item, ast.Attribute)
        }
        calls = _calls(branch)
        if literals & codes:
            problems.append(f"литерал кода {sorted(literals & codes)}")
        if "SUBJECT_MISSING" in names:
            problems.append("имя SUBJECT_MISSING")
        if "failures.is_permanent" not in calls:
            problems.append("не спрашивает failures.is_permanent")
        if not any(call.endswith(".term") for call in calls):
            problems.append("не зовёт term")
        if any(call.endswith(".ack") for call in calls):
            problems.append("зовёт ack")
        if problems:
            offenders[module_name] = problems
    assert not offenders, (
        f"ветки отказа потребителей решают «повторять бесполезно» сами: {offenders}. Дом решения"
        " один — failures.PERMANENT_FAILURES / failures.is_permanent (D-11-17)"
    )


@pytest.mark.slow
async def test_a_contour_without_the_agent_account_writes_its_own_code(
    nats_js: str, migrated_db: str, database: Database, domain: Contour
) -> None:
    """Второй замеренный вариант дефекта 1: в контуре нет учётки агента.

    Учётку ищет ПРОДУКТОВАЯ функция процесса (``cli._agent_actor_required``), и
    её отказ объявлен типом — поэтому код журнала выводится из типа, а не из
    текста «нет учётки с ролью agent».
    """

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        await cli._agent_actor_required(database, tenant_id)
        raise AssertionError("учётка агента нашлась в контуре, где её не заводили")

    async with test_agent_trigger._jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await test_agent_trigger._publish_interaction(
            js, domain.tenant_id, interaction_id=uuid.uuid4(), client_id=uuid.uuid4()
        )
        with pytest.raises(AgentAccountMissing):
            await agent_consumer.agent_pass(
                psub, deps_for=deps_for, journal=cli._contour_journal(database), timeout=5
            )

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert _rows_of(owner, domain.tenant_id) == [("agent", "agent.account_missing")]


@pytest.mark.slow
async def test_an_event_about_a_contour_that_is_gone_writes_nothing(
    nats_js: str, migrated_db: str, database: Database
) -> None:
    """Событие про снесённый контур — строки нет нигде, отказ поднимается как раньше.

    Объявленная граница двери, снятая на ПОТРЕБИТЕЛЕ: у такой строки нет
    читателя, а положить её «куда-нибудь» значило бы показать её чужому контуру.

    «Нигде» мерится по всему кластеру строками выше отметки с кодом этого отказа, а
    не по адресу ``gone`` (WR-206 ревью фазы 11): туда строку не пустит внешний ключ,
    и такой счёт не краснеет никогда. Регресс класса IN-01 кладёт строку в журнал
    КАЖДОГО контура — отметка её видит. Код ``agent.account_missing`` живой агент
    контура разработки не порождает (у его контуров учётка есть), а остановленный —
    тем более.
    """
    gone = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        mark = owner.execute("select coalesce(max(id), 0) from app.contour_error").fetchone()
    assert mark is not None
    watermark = int(mark[0])

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        await cli._agent_actor_required(database, tenant_id)
        raise AssertionError("учётка агента нашлась у контура, которого нет")

    async with test_agent_trigger._jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await test_agent_trigger._publish_interaction(
            js, gone, interaction_id=uuid.uuid4(), client_id=uuid.uuid4()
        )
        with pytest.raises(AgentAccountMissing):
            await agent_consumer.agent_pass(
                psub, deps_for=deps_for, journal=cli._contour_journal(database), timeout=5
            )
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        landed = owner.execute(
            "select tenant_id from app.contour_error"
            " where id > %s and component = 'agent' and code = %s",
            (watermark, failures.AGENT_ACCOUNT_MISSING.code),
        ).fetchall()
    assert landed == [], (
        f"строка про контур, которого нет, легла в журналы {len(landed)} контуров: {landed[:3]}"
    )


class _OneMessage:
    """Двойник подписки: один ``fetch`` — одно сообщение (форма ``test_call_pipeline``)."""

    def __init__(self, msg: FakeMsg) -> None:
        self.msg = msg

    async def fetch(self, batch: int, timeout: float = 0.0) -> list[FakeMsg]:
        return [self.msg]


@pytest.mark.slow
async def test_the_document_writer_signs_its_own_component_and_confirms_nothing(
    migrated_db: str,
    database: Database,
    pair: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Писатель 3: повторяемый отказ воркера разбора — строка ``docparse``/``worker.refused``.

    Подмена стоит на имени, которое видит КОНСЮМЕР (``doc_consumer.parse_one``):
    предмет узла — ветка прохода, через которую отказ уходит наружу, и то, что
    она кладёт строку СВОИМ ключом реестра и НЕ подтверждает сообщение.
    """
    mine, neighbour = pair

    async def the_worker_refuses(*args: Any, **kwargs: Any) -> Any:
        raise DocumentParseFailed("document-not-stored", "том хранилища не смонтирован")

    monkeypatch.setattr(doc_consumer, "parse_one", the_worker_refuses)
    msg = FakeMsg(
        subject=f"corecrm.{mine}.events.{doc_consumer.AttachDocument.Meta.name}",
        data=json.dumps({"subject_id": str(uuid.uuid4()), "action_id": 1}).encode("utf-8"),
    )

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        return None

    with pytest.raises(DocumentParseFailed):
        await doc_consumer.docparse_pass(
            _OneMessage(msg),  # type: ignore[arg-type]
            deps_for=deps_for,
            journal=cli._contour_journal(database),
        )
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert _rows_of(owner, mine) == [("docparse", "worker.refused")]
        assert owner_count(owner, neighbour) == 0
    assert msg.acks == 0, "неисполнимое событие подтверждено — его тихо потеряли бы"
    assert msg.terms == 0, "лечимый отказ воркера завершён — событие не дождётся починки (D-11-17)"


@pytest.mark.slow
async def test_the_transcription_writer_signs_its_own_component_and_confirms_nothing(
    migrated_db: str,
    database: Database,
    pair: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Писатель 4: повторяемый отказ воркера расшифровки — ``stttranscribe``/``worker.refused``."""
    mine, neighbour = pair

    async def the_worker_refuses(*args: Any, **kwargs: Any) -> Any:
        raise SttTranscribeFailed("worker-unreachable", "воркер расшифровки не отвечает")

    monkeypatch.setattr(stt_consumer, "transcribe_one", the_worker_refuses)
    msg = FakeMsg(
        subject=f"corecrm.{mine}.events.{stt_consumer.AttachCallRecording.Meta.name}",
        data=json.dumps({"subject_id": str(uuid.uuid4()), "action_id": 1}).encode("utf-8"),
    )

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        return None

    with pytest.raises(SttTranscribeFailed):
        await stt_consumer.stt_pass(
            _OneMessage(msg),  # type: ignore[arg-type]
            deps_for=deps_for,
            journal=cli._contour_journal(database),
        )
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert _rows_of(owner, mine) == [("stttranscribe", "worker.refused")]
        assert owner_count(owner, neighbour) == 0
    assert msg.acks == 0, "неисполнимое событие подтверждено — его тихо потеряли бы"
    assert msg.terms == 0, "лечимый отказ воркера завершён — событие не дождётся починки (D-11-17)"


def test_every_writer_signs_with_a_key_of_the_registry() -> None:
    """Пять писателей подписываются ключами реестра — иначе дверь отвергла бы их на бою.

    Пятый — приём почты (план ``11-24``): отказ ящика, удержанный границей ящика,
    ложится строкой ``ingest``.
    """
    writers = {
        "agent_consumer": agent_consumer.DURABLE_NAME,
        "doc_consumer": doc_consumer.DURABLE_NAME,
        "stt_consumer": stt_consumer.DURABLE_NAME,
        **{f"bus[{kind}]": key for kind, key in bus._FAILURE_COMPONENT_OF.items()},
        "cli[ingest]": cli._INGEST_COMPONENT,
    }
    stray = {writer: key for writer, key in writers.items() if key not in COMPONENT_KEYS}
    assert not stray, f"писатели подписываются ключами вне реестра: {stray}"
    assert set(writers.values()) == {"agent", "docparse", "stttranscribe", "ingest"}


def test_the_ingest_writer_names_a_refused_login_and_never_calls_a_mailbox_gone_for_good() -> None:
    """N6 (план ``11-24``) — коды писателя ``ingest``: правда для процесса без очереди.

    Тип адаптера слою ``app`` недоступен, поэтому отказ входа сводит к
    ``mail.login_refused`` сам писатель (прецедент ``doc_consumer.failure_of``).
    ``event.subject_missing`` говорит «снято с очереди и повторяться не будет», а
    ящик повторяется следующим проходом: для писателя ``ingest`` нарушение
    внешнего ключа — ``db.refused``. Остальное отдаёт ``classify``.
    """
    of = cli._ingest_failure_of
    from corecrm.adapters import imap_client

    decided = {
        "MailboxLoginRefused": of(imap_client.MailboxLoginRefused("вход отвергнут")).code,
        "ForeignKeyViolation": of(psycopg.errors.ForeignKeyViolation()).code,
        "RuntimeError": of(RuntimeError("узел 11-24")).code,
    }
    assert decided == {
        "MailboxLoginRefused": failures.MAIL_LOGIN_REFUSED.code,
        "ForeignKeyViolation": failures.DB_REFUSED.code,
        "RuntimeError": failures.UNEXPECTED.code,
    }, decided


class _RefusingMail:
    """Порт почты, который НЕ принимает письмо: недоступный SMTP замера фазы 6."""

    def __init__(self) -> None:
        self.tries = 0

    async def submit(self, message: Any, *, host: str, port: int) -> None:
        self.tries += 1
        raise MailUnavailable("smtp.invalid:25 отверг соединение")

    async def append_sent(self, raw: bytes, **_: Any) -> None:  # pragma: no cover
        raise AssertionError("дайджест не зеркалится в Sent")


@pytest.mark.slow
async def test_a_failed_digest_against_a_dead_smtp_gives_one_row_per_failed_action(
    migrated_db: str,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Писатель 1 — шина. Дефект 2 роадмапа в миниатюре: N отказов дайджеста — N строк.

    Замер фазы 6: ``digest.send`` против недоступного SMTP повторялся без
    ограничения, 21 строка ``outcome='failed'``, причина — только в логе. Здесь
    три прохода того же пути (``cli.send_the_digest``, шина с портом почты, актор
    процесса агента) дают ТРИ строки журнала действий и ТРИ строки журнала
    контура — равенство по построению (одна транзакция), — и ОДНУ группу.
    """
    test_digest.a_mailbox(owner, domain)
    mail = _RefusingMail()
    bus_with_mail = CommandBus(database, mail=mail)
    actor = test_digest.agent_of(domain, agent_user)
    for _ in range(3):
        with pytest.raises(CommandRejected):
            await cli.send_the_digest(database, bus_with_mail, actor)

    failed = [row for row in test_digest.digest_actions(owner, domain.tenant_id)]
    groups = owner.execute(
        "select component, code, reason, count(*) from app.contour_error"
        " where tenant_id = %s group by 1, 2, 3",
        (domain.tenant_id,),
    ).fetchall()
    assert mail.tries == 3, f"порт почты спрошен {mail.tries} раз"
    assert [row[1] for row in failed] == ["failed"] * 3, failed
    assert groups == [("agent", MAIL_UNAVAILABLE.code, MAIL_UNAVAILABLE.reason, 3)], (
        f"три отказа дайджеста дали группы {groups}; ожидалась одна группа из трёх строк "
        f"с кодом из перечня"
    )


@pytest.mark.slow
async def test_a_refusal_by_rule_is_the_contour_working_and_writes_no_row(
    migrated_db: str,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Отказ ПО ПРАВИЛУ (shadow) — строка ``failed`` в журнале действий и НОЛЬ в журнале контура.

    Без этой половины «каждый ``failed`` — ошибка контура» превратил бы режим
    shadow по умолчанию в раздел ошибок, растущий на каждую попытку агента.
    """
    client_id = test_bus.seed_client(owner, domain)
    actor = test_agent_shadow.agent_actor_with_caps(agent_user, domain.tenant_id, "note:create")
    with pytest.raises(ShadowRejected):
        await CommandBus(database).execute(
            AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )
    outcomes = owner.execute(
        "select outcome from app.action_log where tenant_id = %s and command = 'client.add_note'",
        (domain.tenant_id,),
    ).fetchall()
    assert [row[0] for row in outcomes] == ["failed"], outcomes
    assert owner_count(owner, domain.tenant_id) == 0, (
        "отказ shadow лёг в журнал отказов контура: исправный контур в режиме shadow "
        "показывал бы ошибку на каждую попытку агента"
    )
