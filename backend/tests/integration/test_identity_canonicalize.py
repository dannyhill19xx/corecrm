"""Точка ``identity.canonicalize``: ключ сравнения, выбор реализации, писатели (план ``12-12``).

Критерий 3 § Phase 12, решение B3 владельца: умолчание точки — сегодняшнее точное
сравнение «как записано» (``D-09-12``), поведение скелета не меняется ни на байт.
UI-SPEC § 0.1: каноническая форма — ключ сравнения, на экран она не выходит;
идентичность печатается так, как её записали.

**Что держит модуль.**

* **Хранилище ключа (ревизия ``0046``).** Колонка ``public.identity.match_key``
  засеяна значением, ``not null``, уникальна в ``(tenant_id, kind, match_key)``;
  сырой ``insert`` без ключа получает ключ, равный значению (триггер умолчания);
  прикладной роли — колоночный ``update (match_key)`` и ничего сверх; откат снимает
  колонку, индекс, триггер, функцию и грант и возвращает схему ``0045``.
* **Выбор реализации по тенанту.** ``canonicalizer_for(uow)`` читает имя реализации
  из ``app.tenant_config`` под RLS транзакции и ищет его в реестре слоя ТОЛЬКО через
  ``layer_registry()`` — единственный вход читателей, который сам загружает слой
  (``12-11``). Нет строки — ``exact``; имя без реализации — ``exact`` и одна строка
  журнала ``identity.canonicalizer_missing`` (явная заглушка, ``CLAUDE.md``
  Integrations).
* **Столкновение под ключом — отказ базы**, и только внутри тенанта: тот же ключ у
  соседа законен (T-12-12-01).
* **Шесть мест поиска (план ``12-13``, C1–C3).** Почта, звонок, мессенджер и строка
  импорта узнают клиента по ключу реализации контура (C1), сосед без реализации с
  той же парой написаний — нет (C2), адресат ``email.send`` и говорящий звонка
  находятся по ключу (C3). Каждый поиск — ПРОДУКТОВОЙ функцией канала, без ручного
  ``select`` по ключу: предмет — что канал ищет, а не что лежит в таблице.
* **Ключ отправителя реплики (критерий 20 § Phase 12.1, ``D-12-21``, ревизия ``0051``).**
  Реплика мессенджера хранит ``sender_match_key`` — ключ, который приём вычислил той же
  реализацией контура, что ключи идентичностей; ``tenant.set_layer`` пересчитывает его в
  той же транзакции; карточка клиента выводит каналы соединением по ключу (K1–K3), а
  контур без реализации видит на карточке прежние строки.

**Реестры слоя наполняются ТОЛЬКО формой снимка**
(``tests.unit.test_layer_loader.layer_snapshot``): оба словаря команд, компенсации,
реестры слоя и память точек переживают узел неизменными, модули образца
выгружаются, ``reset_layer_registry()`` — на входе и на выходе (замечание проверки
планов фазы 12, п. 1: ``layer_registry()`` запоминает снимок, и читатель, позванный
раньше в том же процессе, заморозил бы пустой реестр).

**Только testcontainers.** Узлы ревизии опускают базу до ``0045`` и поднимают
обратно; на базе разработки это сняло бы ключи всех идентичностей всех контуров.
``finally: upgrade(head)`` стоит ДО первого утверждения: узел, упавший посередине
цепочки, оставил бы недомигрированную базу всем следующим узлам сессии.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import psycopg
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app import layer
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands.email_send import SendEmail
from corecrm.app.commands.triage_attach import ADDRESS_TAKEN, TriageAttach
from corecrm.app.defaults import capabilities_of
from corecrm.app.mail.ingest import process_one
from corecrm.app.messenger.ingest import record_message
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.queries.channels import client_channels
from corecrm.app.telephony.ingest import record_call_event
from corecrm.app.telephony.recording import speakers_of
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.seed import loader
from tests.boundary.test_layer_registry_readers import direct_reads, entry_calls
from tests.conftest import APP_ROLE
from tests.integration import (
    test_agent_shadow,
    test_agent_trigger,
    test_auth,
    test_bus,
    test_email_draft,
    test_import_commands,
)
from tests.integration.test_migrations import _rollback_states
from tests.seed_identity_support import TEST_TENANT_ID, small_test_dataset, wipe_seed_tenant
from tests.unit.test_layer_loader import layer_snapshot

Contour = test_auth.Contour
contour = test_auth.contour
neighbour = test_auth.neighbour
domain = test_bus.domain
owner = test_bus.owner
app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
mailbox_id = test_agent_trigger.mailbox_id
store_root = test_import_commands.store_root

pytestmark = [pytest.mark.slow, pytest.mark.db]

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]

#: Ревизия ключа и её предшественница — полными идентификаторами.
KEY_REVISION: Final = "0046_identity_match_key"
BEFORE_KEY: Final = "0045_tenant_config"

#: Объекты ревизии — литералами: узел читает БАЗУ, а не константы ревизии.
KEY_COLUMN: Final = "match_key"
KEY_INDEX: Final = "identity_match_key_key"
KEY_INDEX_DEF: Final = (
    "CREATE UNIQUE INDEX identity_match_key_key ON public.identity"
    " USING btree (tenant_id, kind, match_key)"
)
DEFAULT_FUNCTION: Final = "identity_match_key_default"
DEFAULT_TRIGGER: Final = "identity_match_key_default"

#: Уникальность значения ``0003`` — откат ключа её не трогает.
VALUE_INDEX: Final = "identity_tenant_kind_value_uq"

#: Табличные гранты прикладной роли на ``public.identity`` с ``0003``.
TABLE_GRANTS: Final = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})

#: Модуль выбора реализации и его файл.
KEYS_MODULE: Final = "corecrm.app.identity_keys"
KEYS_FILE: Final = BACKEND_ROOT / "src" / "corecrm" / "app" / "identity_keys.py"

#: Образец реализации точки — точкой входа, построенной руками (``dist=None`` законен).
SAMPLE: Final = "sample.phone_ru"
SAMPLE_POINT: Final = EntryPoint(
    name=SAMPLE,
    value="tests.fixtures.sample_layer.canonicalize:phone_ru",
    group=layer.CANONICALIZE_GROUP,
)

#: Имя реализации, которой в установке нет.
GONE: Final = "sample.gone"

#: Событие журнала пропавшей реализации.
MISSING_EVENT: Final = "identity.canonicalizer_missing"


def _keys() -> ModuleType:
    """Модуль выбора реализации — импортом во время узла, а не при сборе.

    Импорт при сборе уронил бы ВЕСЬ модуль ошибкой сборки до ревизии, и узлы
    ревизии не показали бы своего собственного красного.
    """
    return importlib.import_module(KEYS_MODULE)


# ---------------------------------------------------------------------------
# Каталог
# ---------------------------------------------------------------------------


def _table_grants(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    return frozenset(
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = 'public' and table_name = 'identity' and grantee = %s",
            (APP_ROLE,),
        )
    )


def _column_grants(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Колоночные гранты роли на ``public.identity`` — из ``pg_attribute.attacl``.

    Не из ``information_schema.column_privileges``: то представление разворачивает
    табличный ``update`` (он у роли есть с ``0003``) в строку на каждую колонку, и
    объявленный колоночный грант был бы неотличим от тени табличного (приём
    ``test_upgrade_procedure._column_rights``).
    """
    return frozenset(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select acl.privilege_type, a.attname
              from pg_attribute as a
              cross join lateral aclexplode(a.attacl) as acl
              join pg_roles as r on r.oid = acl.grantee
             where a.attrelid = 'public.identity'::regclass and r.rolname = %s
               and a.attnum > 0 and not a.attisdropped
            """,
            (APP_ROLE,),
        )
    )


def _catalogue(conn: psycopg.Connection[TupleRow]) -> dict[str, object]:
    """Всё, что ревизия ключа кладёт в каталог, и то, чего она касаться не вправе."""
    column = conn.execute(
        "select data_type, is_nullable from information_schema.columns"
        " where table_schema = 'public' and table_name = 'identity' and column_name = %s",
        (KEY_COLUMN,),
    ).fetchone()
    indexes = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'public' and tablename = 'identity'"
        )
    }
    triggers = sorted(
        str(row[0])
        for row in conn.execute(
            "select tgname from pg_trigger"
            " where tgrelid = 'public.identity'::regclass and not tgisinternal"
        )
    )
    functions = sorted(
        str(row[0])
        for row in conn.execute(
            "select p.proname from pg_proc as p join pg_namespace as n on n.oid = p.pronamespace"
            " where n.nspname = 'public' and p.proname = %s",
            (DEFAULT_FUNCTION,),
        )
    )
    return {
        "column": None if column is None else (str(column[0]), str(column[1])),
        "key_index": indexes.get(KEY_INDEX),
        "value_index": VALUE_INDEX in indexes,
        "triggers": triggers,
        "functions": functions,
        "table_grants": _table_grants(conn),
        "column_grants": _column_grants(conn),
    }


def _contact(conn: psycopg.Connection[TupleRow], laid: Contour) -> uuid.UUID:
    """Карточка и лицо контура — мимо шины, владельцем: предмет узлов — идентичность."""
    client_id = test_bus.seed_client(conn, laid)
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, laid.tenant_id, client_id, "Пётр Закупкин"),
    )
    return contact_id


def _declare(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, name: str | None) -> None:
    """Объявить контуру реализацию точки — строкой конфигурации, владельцем.

    Команда, ставящая реализацию, — план ``12-14``; здесь предмет — ЧТЕНИЕ имени.
    """
    conn.execute(
        "insert into app.tenant_config (tenant_id, identity_canonicalize) values (%s, %s)"
        " on conflict (tenant_id)"
        " do update set identity_canonicalize = excluded.identity_canonicalize",
        (tenant_id, name),
    )


def _actor(laid: Contour) -> Actor:
    return Actor(
        kind="human",
        id=UserId(laid.admin.user_id),
        tenant=TenantId(laid.tenant_id),
        capabilities=frozenset(),
    )


async def _lookup(database: Database, laid: Contour) -> Callable[[str, str], str]:
    """Реализация, которую ``canonicalizer_for`` выбирает контуру в ЕГО транзакции."""
    keys = _keys()
    async with database.unit_of_work(_actor(laid)) as uow:
        found: Callable[[str, str], str] = await keys.canonicalizer_for(uow)
    return found


@contextmanager
def _with_the_sample() -> Iterator[None]:
    """Образец реализации в реестре процесса — формой снимка, с выгрузкой на выходе."""
    with layer_snapshot():
        layer.load_layer([SAMPLE_POINT])
        yield


class _LogSpy:
    """Строки журнала модуля выбора — подменой ЛОГГЕРА МОДУЛЯ.

    Прецедент ``test_contour_journal._LogSpy``: ``structlog`` настроен с
    ``cache_logger_on_first_use``, и ``capture_logs`` не перехватил бы логгер,
    связанный при импорте модуля.
    """

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.lines.append({"event": event, **fields})

    debug = info = warning = error = exception = _record


# ---------------------------------------------------------------------------
# I1: засев, not null, уникальный индекс, умолчание сырой вставки
# ---------------------------------------------------------------------------


def test_the_migration_seeds_match_key_from_value_and_keys_it_uniquely(
    migrated_db: str, domain: Contour
) -> None:
    """I1. Строки, лежавшие ДО ревизии, получают ключ, равный значению, — и ни одна иначе.

    Значения нарочно разные по написанию: «Ivan.Petrov@Example.TEST» и номер со
    скобками. Засев — ``exact``: ключ равен значению БАЙТ-В-БАЙТ, а не нормализован —
    иначе контур без реализации получил бы канонизацию, которой у него нет (B3).
    """
    cfg = _alembic_config(migrated_db)
    planted: dict[uuid.UUID, str] = {}
    try:
        command.downgrade(cfg, BEFORE_KEY)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            contact_id = _contact(conn, domain)
            for kind, value in (
                ("email", "Ivan.Petrov@Example.TEST"),
                ("phone", "+7 (999) 123-45-67"),
                ("account", "@Ivan_Petrov"),
            ):
                identity_id = uuid.uuid4()
                conn.execute(
                    "insert into public.identity (id, tenant_id, contact_id, kind, value)"
                    " values (%s, %s, %s, %s, %s)",
                    (identity_id, domain.tenant_id, contact_id, kind, value),
                )
                planted[identity_id] = value
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        keys = {
            uuid.UUID(str(row[0])): str(row[1])
            for row in conn.execute(
                "select id, match_key from public.identity where id = any(%s)", (list(planted),)
            )
        }
        drift = conn.execute(
            "select count(*) from public.identity where match_key is distinct from value"
        ).fetchone()
        catalogue = _catalogue(conn)

    # Голова — не ревизия ключа (с 0047 после неё есть ревизии, план 12.1-09): засев
    # принадлежит KEY_REVISION, если она лежит на пути подъёма от BEFORE_KEY к голове.
    assert schema_revision(migrated_db) == schema_head()
    path = {
        revision.revision
        for revision in ScriptDirectory.from_config(cfg).iterate_revisions("head", BEFORE_KEY)
    }
    assert KEY_REVISION in path, f"ревизии ключа нет на пути {BEFORE_KEY} → head: {sorted(path)}"
    assert keys == planted, f"засев не равен значению байт-в-байт: {keys} против {planted}"
    assert drift is not None and drift[0] == 0, (
        f"после засева у {drift} строк кластера ключ не равен значению"
    )
    assert catalogue["column"] == ("text", "NO"), (
        f"колонка ключа не text not null: {catalogue['column']}"
    )
    assert catalogue["key_index"] == KEY_INDEX_DEF, (
        f"уникальность ключа не в (tenant_id, kind, match_key): {catalogue['key_index']}"
    )


def test_the_migration_default_gives_a_raw_insert_its_value_as_the_key(
    migrated_db: str, domain: Contour
) -> None:
    """I1b. Сырой ``insert`` без ключа получает ключ, равный значению; поданный ключ — свой.

    Умолчание — для вставок мимо продукта (двадцать сырых вставок в семнадцати
    тестовых модулях, ручная правка оператора): у них реализации нет, то есть
    ``exact``. Поданный ключ триггер не трогает — иначе канонизирующий писатель
    получал бы точный ключ молча (T-12-12-03).
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        contact_id = _contact(conn, domain)
        raw, named = uuid.uuid4(), uuid.uuid4()
        conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'phone', %s)",
            (raw, domain.tenant_id, contact_id, "8 999 123 45 67"),
        )
        conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
            " values (%s, %s, %s, 'phone', %s, %s)",
            (named, domain.tenant_id, contact_id, "+7 999 765-43-21", "79997654321"),
        )
        rows = {
            uuid.UUID(str(row[0])): str(row[1])
            for row in conn.execute(
                "select id, match_key from public.identity where id = any(%s)", ([raw, named],)
            )
        }

    assert rows == {raw: "8 999 123 45 67", named: "79997654321"}, rows


# ---------------------------------------------------------------------------
# I2: колоночный update ключа — и ничего сверх
# ---------------------------------------------------------------------------


def test_the_migration_grants_the_app_role_update_of_match_key_and_nothing_more(
    migrated_db: str,
) -> None:
    """I2. Права роли на ``public.identity`` до и после ревизии различаются ровно грантом ключа.

    Табличные ``select, insert, update, delete`` у роли есть с ``0003`` — ревизия их
    не трогает. Колоночный ``update (match_key)`` — объявление писателя пересчёта
    ключей (``12-14``): правка, сузившая когда-нибудь табличный ``update`` до
    колоночных (форма ``0026``/``0041``), встретит его, а не молча отнимет у
    пересчёта право.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_KEY)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            before = (_table_grants(conn), _column_grants(conn))
    finally:
        command.upgrade(cfg, "head")
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        after = (_table_grants(conn), _column_grants(conn))
        may_update = conn.execute(
            "select has_column_privilege(%s, 'public.identity', 'match_key', 'UPDATE')",
            (APP_ROLE,),
        ).fetchone()

    assert schema_revision(migrated_db) == schema_head()
    assert before[0] == after[0] == TABLE_GRANTS, f"табличные гранты сдвинулись: {before} {after}"
    assert after[1] - before[1] == {"UPDATE on match_key"}, (
        f"ревизия выдала колоночно {sorted(after[1] - before[1])}, а объявлен один update ключа"
    )
    assert before[1] <= after[1], f"ревизия сняла колоночный грант: {sorted(before[1] - after[1])}"
    assert may_update is not None and may_update[0] is True


# ---------------------------------------------------------------------------
# I5: откат снимает всё своё и только своё
# ---------------------------------------------------------------------------


def test_the_migration_rollback_removes_index_trigger_function_column_and_grant(
    migrated_db: str,
) -> None:
    """I5. ``downgrade`` до ``0045`` снимает колонку, индекс, триггер, функцию и грант.

    Свидетель первым: на ``head`` все пять объектов ЕСТЬ — иначе «после отката их
    нет» было бы зелёным на ревизии, которая их и не клала. Чужое переживает откат:
    табличные гранты ``0003`` и уникальность значения.
    """
    cfg = _alembic_config(migrated_db)
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        at_head = _catalogue(conn)
    try:
        command.downgrade(cfg, BEFORE_KEY)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            rolled = _catalogue(conn)
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert at_head["column"] == ("text", "NO"), f"свидетель: на head нет ключа: {at_head}"
    assert at_head["key_index"] == KEY_INDEX_DEF, f"свидетель: на head нет индекса: {at_head}"
    assert at_head["triggers"] == [DEFAULT_TRIGGER], f"свидетель: триггеры на head: {at_head}"
    assert at_head["functions"] == [DEFAULT_FUNCTION], f"свидетель: функция на head: {at_head}"
    assert "UPDATE on match_key" in at_head["column_grants"], f"свидетель: грант: {at_head}"

    assert rolled["column"] is None, f"откат оставил колонку: {rolled}"
    assert rolled["key_index"] is None, f"откат оставил индекс: {rolled}"
    assert rolled["triggers"] == [], f"откат оставил триггер: {rolled}"
    assert rolled["functions"] == [], f"откат оставил функцию: {rolled}"
    assert rolled["column_grants"] == frozenset(), f"откат оставил грант: {rolled}"
    assert rolled["table_grants"] == at_head["table_grants"] == TABLE_GRANTS, (
        f"откат тронул табличные гранты 0003: {rolled['table_grants']}"
    )
    assert rolled["value_index"] and at_head["value_index"], "откат снял уникальность значения 0003"


def test_the_migration_rollback_returns_the_schema_of_0045(migrated_db: str) -> None:
    """I5b. Откат ``0046`` возвращает схему к ``0045`` — слепком против эталона в ОТДЕЛЬНОЙ базе."""
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_KEY)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head != reference, "слепок head равен эталону 0045 — узел сравнивал бы одинаковое"
    assert rolled_back == reference, "downgrade 0046 оставил схему не в состоянии 0045"
    assert restored == at_head, "повторный upgrade не вернул состояние head"


# ---------------------------------------------------------------------------
# Столкновение под ключом: отказ внутри тенанта, свобода у соседа (T-12-12-01)
# ---------------------------------------------------------------------------


def test_the_migration_key_refuses_a_collision_inside_a_tenant_and_not_across(
    migrated_db: str, app_role_url: str, domain: Contour, neighbour: Contour
) -> None:
    """Два написания одного ключа в контуре — отказ базы; тот же ключ у соседа — законен.

    Под ролью приложения и в транзакции тенанта — так пишет продукт. Отказ —
    нарушение ИМЕННО ``identity_match_key_key``: уникальность значения тут
    молчит, значения разные. У соседа тот же ключ ложится: канонизатор склеивает
    личности только внутри своего контура, межтенантного склеивания нет по
    построению индекса, а не по соглашению писателя.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        mine, theirs = _contact(conn, domain), _contact(conn, neighbour)

    def _insert(tenant_id: uuid.UUID, contact_id: uuid.UUID, value: str) -> None:
        with psycopg.connect(app_role_url) as conn, conn.transaction():
            conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            conn.execute(
                "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
                " values (%s, %s, %s, 'phone', %s, '79991234567')",
                (uuid.uuid4(), tenant_id, contact_id, value),
            )

    try:
        _insert(domain.tenant_id, mine, "+7 999 123-45-67")
        with pytest.raises(psycopg.errors.UniqueViolation) as refusal:
            _insert(domain.tenant_id, mine, "8 999 123 45 67")
        _insert(neighbour.tenant_id, theirs, "8 (999) 123-45-67")
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            test_bus.wipe_domain(conn, neighbour.tenant_id)

    assert refusal.value.diag.constraint_name == KEY_INDEX, refusal.value.diag.constraint_name


# ---------------------------------------------------------------------------
# I3: выбор реализации по тенанту
# ---------------------------------------------------------------------------


async def test_canonicalizer_for_a_tenant_without_a_config_row_is_exact(
    database: Database, domain: Contour
) -> None:
    """I3a. Нет строки конфигурации — ``exact``: значение как записано (B3, ``D-09-12``)."""
    keys = _keys()
    with _with_the_sample():
        found = await _lookup(database, domain)

    assert found is keys.exact, found
    assert found("phone", "8 999 123 45 67") == "8 999 123 45 67"
    assert found("email", "Ivan@Example.TEST") == "Ivan@Example.TEST"


async def test_canonicalizer_for_a_tenant_naming_the_sample_is_the_sample(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    neighbour: Contour,
) -> None:
    """I3b. Контур, назвавший образец, получает образец; сосед без строки — ``exact``.

    Слой установлен на ВСЮ установку, но включается по тенанту (A4): реализация,
    объявленная одним контуром, соседу не достаётся. Строку конфигурации выбирает
    RLS транзакции, а не предикат в запросе.
    """
    keys = _keys()
    _declare(owner, domain.tenant_id, SAMPLE)
    with _with_the_sample():
        mine = await _lookup(database, domain)
        theirs = await _lookup(database, neighbour)

    assert mine is not keys.exact, "контур назвал образец, а получил exact"
    assert mine.__module__ == "tests.fixtures.sample_layer.canonicalize", mine
    assert mine("phone", "8 999 123 45 67") == "79991234567"
    assert mine("phone", "+7 (999) 123-45-67") == "79991234567"
    assert theirs is keys.exact, f"сосед получил реализацию чужого контура: {theirs}"


async def test_canonicalizer_for_a_name_without_an_implementation_is_exact_with_one_log_line(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I3c. Имя, которого нет в установленном слое, — ``exact`` и ОДНА строка журнала.

    Пропавшая реализация (слой сняли, имя в конфигурации осталось) не роняет приём
    каналов (T-12-12-04): поиск идёт точным сравнением — промах уходит в разбор, на
    безопасную сторону. И не молчит: строка ``identity.canonicalizer_missing``
    называет контур и имя (``CLAUDE.md`` Integrations — тихих заглушек нет).
    """
    keys = _keys()
    spy = _LogSpy()
    monkeypatch.setattr(keys, "log", spy)
    _declare(owner, domain.tenant_id, GONE)
    with _with_the_sample():
        found = await _lookup(database, domain)

    assert found is keys.exact, found
    missing = [line for line in spy.lines if line["event"] == MISSING_EVENT]
    assert len(missing) == 1, spy.lines
    assert missing[0]["name"] == GONE, missing[0]
    assert missing[0]["tenant_id"] == str(domain.tenant_id), missing[0]
    assert missing[0]["installed"] == [SAMPLE], missing[0]


# ---------------------------------------------------------------------------
# I4: реализации — только через layer_registry()
# ---------------------------------------------------------------------------


async def test_canonicalizer_for_reads_implementations_only_through_layer_registry(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I4. Каждый поиск обращается к ``layer_registry()``; имени ``CANONICALIZERS`` в модуле нет.

    Загрузчик слоя ленив: ``corecrm ingest`` и прочие потребители каналов шину могут
    не трогать вовсе, и прямое чтение словаря дало бы в рантайме ``exact`` со
    строкой ``canonicalizer_missing`` у контура, чья реализация установлена (блокер 3
    ревизии 1 плана). Вход ``layer_registry()`` грузит слой сам — один раз на
    процесс (``12-11``). Узел подменяет вход записывающей обёрткой и утверждает
    обращение на КАЖДЫЙ из трёх поисков (нет строки, образец, пропавшее имя).
    Свежий подпроцесс без шины — план ``12-13``.
    """
    keys = _keys()
    calls: list[str] = []
    real = layer.layer_registry

    def recording() -> layer.LayerRegistry:
        calls.append("layer_registry")
        return real()

    monkeypatch.setattr(keys, "layer_registry", recording)
    monkeypatch.setattr(keys, "log", _LogSpy())
    with _with_the_sample():
        none = await _lookup(database, domain)
        _declare(owner, domain.tenant_id, SAMPLE)
        sample = await _lookup(database, domain)
        _declare(owner, domain.tenant_id, GONE)
        gone = await _lookup(database, domain)

    assert (none is keys.exact, sample is keys.exact, gone is keys.exact) == (True, False, True)
    assert calls == ["layer_registry"] * 3, f"поиски мимо единственного входа: {calls}"

    assert KEYS_FILE.is_file(), f"модуля выбора реализации нет: {KEYS_FILE}"
    assert direct_reads([KEYS_FILE], home=None) == [], "модуль читает реестр слоя напрямую"
    assert entry_calls([KEYS_FILE], home=None), "модуль не зовёт layer_registry()"


# ---------------------------------------------------------------------------
# Задача 2: три писателя ставят ключ явно — W2, W3, W4
# ---------------------------------------------------------------------------

#: Написание адреса, лежащее в контуре ДО письма: другой регистр того же адреса.
#: Писатели скелета пишут почту нижним регистром, так что такая строка — наследие
#: (сид, ручная правка, данные до нормализации), которое пересчёт ключей контура
#: (``12-14``) канонизирует, а значение оставляет как записано.
RECORDED_ADDRESS: Final = "Zakupki@SeverStandard.Example"

#: Два написания одного номера в одном файле импорта.
SPELLINGS: Final = ("+7 999 123-45-67", "8 999 123 45 67")
SAMPLE_KEY: Final = "79991234567"


def _human(laid: Contour) -> Actor:
    """Человек контура с правами администратора — ``triage:resolve`` из ``DEFAULT_ROLES``."""
    return Actor(
        kind="human",
        id=UserId(laid.admin.user_id),
        tenant=TenantId(laid.tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )


@contextmanager
def _without_the_default(conn: psycopg.Connection[TupleRow]) -> Iterator[None]:
    """Погасить триггер умолчания на время записи — писатель обязан назвать ключ САМ.

    Без триггера вставка, не назвавшая ``match_key``, падает ``not null``: это
    рантайм-половина переписи W1 — «ни один продуктовый писатель не полагается на
    умолчание», проверенная исполнением, а не только текстом литерала.
    """
    conn.execute(f"alter table public.identity disable trigger {DEFAULT_TRIGGER}")
    try:
        yield
    finally:
        conn.execute(f"alter table public.identity enable trigger {DEFAULT_TRIGGER}")


@contextmanager
def _without_the_sender_default(conn: psycopg.Connection[TupleRow]) -> Iterator[None]:
    """То же для ключа отправителя реплики (ревизия ``0051``): приём обязан назвать ключ сам.

    Без триггера реплика с отправителем, не назвавшая ``sender_match_key``, падает на
    ограничении «ключ ровно при отправителе» — рантайм-проверка писателя реплик.
    """
    conn.execute(
        "alter table app.messenger_message"
        " disable trigger messenger_message_sender_match_key_default"
    )
    try:
        yield
    finally:
        conn.execute(
            "alter table app.messenger_message"
            " enable trigger messenger_message_sender_match_key_default"
        )


def _identities(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, kind: str
) -> list[tuple[str, str]]:
    """``(value, match_key)`` идентичностей вида ``kind`` контура — по значению."""
    return [
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            "select value, match_key from public.identity"
            " where tenant_id = %s and kind = %s order by value",
            (tenant_id, kind),
        )
    ]


def _recorded(
    conn: psycopg.Connection[TupleRow], laid: Contour, match_key: str
) -> tuple[uuid.UUID, uuid.UUID]:
    """Карточка, лицо и записанное у лица написание адреса: ``(client_id, contact_id)``."""
    client_id = test_bus.seed_client(conn, laid)
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, laid.tenant_id, client_id, "Пётр Закупкин"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
        " values (%s, %s, %s, %s, %s, %s)",
        (uuid.uuid4(), laid.tenant_id, contact_id, "email", RECORDED_ADDRESS, match_key),
    )
    return client_id, contact_id


async def _attach(
    database: Database,
    laid: Contour,
    mail_id: uuid.UUID,
    client_id: uuid.UUID,
    contact_id: uuid.UUID,
) -> Any:
    """``triage.attach`` ПРОДУКТОВЫМ путём — через шину."""
    return await CommandBus(database).execute(
        TriageAttach(
            mail_message_id=mail_id,
            client_id=client_id,  # type: ignore[arg-type]
            contact_id=contact_id,  # type: ignore[arg-type]
        ),
        _human(laid),
        idempotency_key=f"attach-{uuid.uuid4()}",
    )


def _two_spellings() -> bytes:
    """Файл импорта: две новые карточки с одним номером в двух написаниях."""
    rows = [
        f"ООО «Альфа»;;;{SPELLINGS[0]};;Анна Смирнова",
        f"ООО «Бета»;;;{SPELLINGS[1]};;Борис Котов",
    ]
    text = "﻿" + "\r\n".join([test_import_commands.HEADER, *rows]) + "\r\n"
    return text.encode("utf-8")


async def test_writer_triage_attach_under_the_sample_inserts_nothing_for_a_second_spelling(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    mailbox_id: uuid.UUID,
) -> None:
    """W2. Второе написание адреса, уже записанного у лица, — ничего не вставлено, отказ прежний.

    Письмо с «zakupki@severstandard.example» легло в разбор, когда адреса ни у кого
    не было; ПОТОМ у лица записали «Zakupki@SeverStandard.Example» (ключ образца —
    нижний регистр) и контур назвал образец; человек привязывает письмо к тому же
    лицу. Вставка конфликтует по ``(tenant_id, kind, match_key)`` и ничего не кладёт;
    исход команды — тот же отказ ``ADDRESS_TAKEN``, что при повторе точного значения
    сегодня. С прежней целью ``on conflict (tenant_id, kind, value)`` эта вставка
    уронила бы команду нарушением ``identity_match_key_key`` с текстом драйвера.

    Порядок обстановки несущий с плана ``12-13``: канал почты теперь сравнивает ключ, и
    письмо, пришедшее ПОСЛЕ записи адреса, узнаётся каналом и в разбор не попадает.

    Пример плана «+7 …» против «8 …» к триажу неприложим: ``triage.attach`` пишет
    только вид ``email`` (адрес письма) — номера склеивает импорт (W3).
    """
    mail_id = await test_agent_trigger._land_in_triage(database, domain, mailbox_id)
    client_id, contact_id = _recorded(owner, domain, RECORDED_ADDRESS.lower())
    _declare(owner, domain.tenant_id, SAMPLE)

    with _with_the_sample(), pytest.raises(CommandRejected) as refusal:
        await _attach(database, domain, mail_id, client_id, contact_id)

    assert ADDRESS_TAKEN in str(refusal.value), refusal.value
    assert _identities(owner, domain.tenant_id, "email") == [
        (RECORDED_ADDRESS, RECORDED_ADDRESS.lower())
    ]
    row = owner.execute(
        "select classification from app.mail_message where id = %s", (mail_id,)
    ).fetchone()
    assert row is not None and row[0] == "triage", f"отказ оставил письмо не в разборе: {row}"


async def test_writer_import_apply_under_the_sample_keeps_one_identity_for_two_spellings(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    store_root: Path,
) -> None:
    """W3. Два написания одного номера в файле — одна идентичность, без исключения уникальности.

    Строки файла — две новые карточки; ключ образца у обоих номеров один. Вторая
    вставка конфликтует по ``(tenant_id, kind, match_key)`` и не кладёт ничего: вторая
    карточка остаётся без номера — та же названная цена, что у дубля внутри файла
    сегодня (``import_apply.py``, ``D-10-20``). С прежней целью конфликта заливка
    упала бы целиком на второй строке.
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    with _with_the_sample():
        batch_id = await test_import_commands.parsed(
            database, owner, domain.tenant_id, _two_spellings()
        )
        outcome = await test_import_commands.apply(database, owner, domain.tenant_id, batch_id)

    assert outcome.outcome == "ok", outcome
    assert _identities(owner, domain.tenant_id, "phone") == [(SPELLINGS[0], SAMPLE_KEY)]
    created = owner.execute(
        "select count(*) from public.client where tenant_id = %s and short_name = any(%s)",
        (domain.tenant_id, ["ООО «Альфа»", "ООО «Бета»"]),
    ).fetchone()
    assert created is not None and created[0] == 2, f"карточек создано {created}"


async def test_writer_defaults_triage_attach_writes_the_value_as_the_key(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    mailbox_id: uuid.UUID,
) -> None:
    """W4 (триаж). Без реализации записанный ключ равен значению — поведение скелета прежнее.

    Тот же сценарий, что W2, у контура без реализации: написание «как записано»
    другое — привязка проходит, у лица ДВЕ почты, у каждой ключ равен значению
    байт-в-байт (B3). Триггер умолчания погашен: писатель называет ключ сам.
    """
    client_id, contact_id = _recorded(owner, domain, RECORDED_ADDRESS)
    mail_id = await test_agent_trigger._land_in_triage(database, domain, mailbox_id)

    with _with_the_sample(), _without_the_default(owner):
        outcome = await _attach(database, domain, mail_id, client_id, contact_id)

    assert outcome.outcome == "ok", outcome
    assert _identities(owner, domain.tenant_id, "email") == [
        (RECORDED_ADDRESS, RECORDED_ADDRESS),
        (RECORDED_ADDRESS.lower(), RECORDED_ADDRESS.lower()),
    ]


async def test_writer_defaults_import_apply_writes_the_value_as_the_key(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    store_root: Path,
) -> None:
    """W4 (импорт). Без реализации два написания — две идентичности, ключ каждой — её значение."""
    with _with_the_sample():
        batch_id = await test_import_commands.parsed(
            database, owner, domain.tenant_id, _two_spellings()
        )
        with _without_the_default(owner):
            outcome = await test_import_commands.apply(database, owner, domain.tenant_id, batch_id)

    assert outcome.outcome == "ok", outcome
    assert _identities(owner, domain.tenant_id, "phone") == sorted(
        (spelling, spelling) for spelling in SPELLINGS
    )


def test_writer_defaults_the_seed_writes_the_value_as_the_key(
    migrated_db: str, owner: psycopg.Connection[TupleRow], store_root: Path
) -> None:
    """W4 (сид). Сид кладёт контур без реализации: ключ каждой идентичности — её значение.

    Тестовая идентичность сида (``TEST_TENANT_ID``, критерий 17): контур демо этот
    узел не трогает. Загрузчик — атрибутом модуля (сторож сессии оборачивает его).

    Ключ отправителя реплики (ревизия ``0051``, критерий 20 § Phase 12.1) — то же самое:
    сид кладёт реплики продуктовой цепочкой (``record_message``) сессией без тенанта, то
    есть ``exact``, и ключ каждой реплики равен отправителю. Триггер умолчания погашен:
    цепочка обязана назвать ключ сама (ограничение «ключ ровно при отправителе»).
    """
    dataset = small_test_dataset()
    assert dataset.tenant.id == TEST_TENANT_ID
    present = owner.execute("select 1 from app.tenant where id = %s", (TEST_TENANT_ID,)).fetchone()
    assert present is None, "тестовый контур сида уже лежит в базе — клал его не этот узел"
    try:
        with _without_the_default(owner), _without_the_sender_default(owner):
            loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
        rows = owner.execute(
            "select count(*), count(*) filter (where match_key is distinct from value)"
            "  from public.identity where tenant_id = %s",
            (TEST_TENANT_ID,),
        ).fetchone()
        replies = owner.execute(
            f"select count(*), count(*) filter (where {SENDER_COLUMN} is distinct from sender_key)"
            "  from app.messenger_message where tenant_id = %s",
            (TEST_TENANT_ID,),
        ).fetchone()
    finally:
        wipe_seed_tenant(migrated_db, TEST_TENANT_ID)

    assert rows is not None and rows[0] == len(dataset.identities) > 0, rows
    assert rows[1] == 0, f"у {rows[1]} идентичностей сида ключ не равен значению"
    assert replies is not None and replies[0] > 0, f"сид не положил ни одной реплики: {replies}"
    assert replies[1] == 0, f"у {replies[1]} реплик сида ключ не равен отправителю"


# ---------------------------------------------------------------------------
# План 12-13, задача 1: шесть мест поиска на ключе — C1, C2, C3
# ---------------------------------------------------------------------------

#: Что записано у лица — «как записали» (печать — ``value``). Почта — наследие
#: другого регистра (форма ``RECORDED_ADDRESS`` выше): писатели скелета кладут
#: нижний регистр, и только такое написание различает точное сравнение и ключ
#: образца на канале почты (разбор письма уже приводит адрес к нижнему регистру).
RECORDED: Final[dict[str, str]] = {
    "phone": "8 999 123 45 67",
    "account": "ivan_petrov",
    "email": RECORDED_ADDRESS,
}

#: Что приходит по каналу — другое написание того же.
INCOMING_PHONE: Final = "+7 (999) 123-45-67"
INCOMING_ACCOUNT: Final = "@Ivan_Petrov"
INCOMING_ADDRESS: Final = RECORDED_ADDRESS

#: Лицо карточки — его имя называет говорящего звонка (C3).
CONTACT_NAME: Final = "Пётр Закупкин"

#: Событие начала звонка с диска — номер второй стороны подменяется.
ARI_START: Final = BACKEND_ROOT / "tests" / "fixtures" / "ari_events" / "stasis_start_leg_a.json"

#: Канал мессенджера из реестра каналов (``app/messenger/channels.py``).
MESSENGER: Final = "telegram"

#: Метка порядка байтов в начале файла импорта — та же, что у выгрузки Excel.
BOM: Final = "﻿"

Key = Callable[[str, str], str]


def _card(
    conn: psycopg.Connection[TupleRow], laid: Contour, key: Key
) -> tuple[uuid.UUID, uuid.UUID]:
    """Карточка, лицо и три идентичности с ключом, который поставил бы писатель контура.

    Ключ называется ЯВНО (``key`` — реализация контура или ``exact``): сырой ``insert``
    без ключа получил бы ``match_key = value`` от триггера умолчания, и узел контура с
    реализацией проверял бы не то.
    """
    client_id = test_bus.seed_client(conn, laid)
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, laid.tenant_id, client_id, CONTACT_NAME),
    )
    for kind, value in RECORDED.items():
        conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
            " values (%s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), laid.tenant_id, contact_id, kind, value, key(kind, value)),
        )
    return client_id, contact_id


def _sample_key() -> Key:
    """Реализация образца из реестра процесса — внутри блока ``_with_the_sample()``."""
    return layer.layer_registry().canonicalizers[SAMPLE]


def _interaction_client(
    conn: psycopg.Connection[TupleRow], interaction_id: uuid.UUID | None
) -> uuid.UUID | None:
    """Клиент взаимодействия, которое завёл канал; ``None`` — канал истории не завёл."""
    if interaction_id is None:
        return None
    row = conn.execute(
        "select client_id from public.interaction where id = %s", (interaction_id,)
    ).fetchone()
    return None if row is None or row[0] is None else uuid.UUID(str(row[0]))


def _mailbox(conn: psycopg.Connection[TupleRow], laid: Contour) -> uuid.UUID:
    """Ящик контура под внешний ключ письма. Координаты фиктивные: по ним никто не ходит."""
    box_id = uuid.uuid4()
    conn.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        "  smtp_port, address, username, password_file, folders)"
        " values (%s, %s, 'imap.invalid', 143, 'unencrypted', 'smtp.invalid',"
        "         1025, %s, %s, %s, %s)",
        (
            box_id,
            laid.tenant_id,
            "sales@corecrm.test",
            f"box-{box_id.hex[:8]}",
            "/nonexistent/mailbox-password",
            ["INBOX"],
        ),
    )
    return box_id


def _letter_from(address: str) -> bytes:
    """Входящее письмо с адреса ``address`` — то, что разбирает ``process_one``."""
    message = EmailMessage()
    message["Message-ID"] = f"<c1-{uuid.uuid4().hex[:12]}@example.test>"
    message["From"] = address
    message["To"] = "sales@corecrm.test"
    message["Subject"] = "Сроки поставки"
    message["Date"] = format_datetime(datetime.now(UTC) - timedelta(minutes=5))
    message.set_content("Подтверждаем сроки поставки.")
    return bytes(message)


def _call_from(number: str) -> dict[str, Any]:
    """Событие начала звонка с диска, номер второй стороны — ``number``."""
    event: dict[str, Any] = json.loads(ARI_START.read_text("utf-8"))
    event["channel"]["caller"]["number"] = number
    return event


def _message_from(sender_key: str) -> ParsedMessage:
    """Входящая реплика мессенджера от ключа ``sender_key`` (вид идентичности ``account``)."""
    return ParsedMessage(
        external_key="-100300:1",
        chat_key="-100300",
        sender_key=sender_key,
        sender_display="Иван Петров",
        text="Добрый день! Подтверждаем сроки поставки.",
        occurred_at=datetime.now(UTC) - timedelta(minutes=5),
        direction="in",
        truncated=False,
    )


def _import_row(phone: str) -> bytes:
    """Файл импорта: одна строка с номером ``phone``."""
    lines = [test_import_commands.HEADER, f"ООО «Гамма»;;;{phone};;Иван Петров"]
    return (BOM + "\r\n".join(lines) + "\r\n").encode("utf-8")


Lookup = Callable[[Database, psycopg.Connection[TupleRow], Contour], Awaitable[uuid.UUID | None]]


async def _by_mail(
    database: Database, owner: psycopg.Connection[TupleRow], laid: Contour
) -> uuid.UUID | None:
    """Почта: ``process_one`` — функция, которой письмо разбирает ``corecrm ingest``."""
    box_id = _mailbox(owner, laid)
    async with database.unit_of_work(_actor(laid)) as uow:
        recorded = await process_one(
            uow,
            tenant_id=laid.tenant_id,
            mailbox_id=box_id,
            folder="INBOX",
            uid=1213,
            raw=_letter_from(INCOMING_ADDRESS),
            internal_date=datetime.now(UTC) - timedelta(minutes=4),
            direction="in",
            rules=[],
            new_group_id=uuid.uuid4(),
        )
    assert recorded is not None, "письмо не записано вовсе"
    return _interaction_client(owner, recorded.interaction_id)


async def _by_call(
    database: Database, owner: psycopg.Connection[TupleRow], laid: Contour
) -> uuid.UUID | None:
    """Телефония: ``record_call_event`` — функция моста ``corecrm ari``."""
    async with database.unit_of_work(_actor(laid)) as uow:
        recorded = await record_call_event(
            uow, tenant_id=laid.tenant_id, event=_call_from(INCOMING_PHONE)
        )
    assert recorded is not None, "событие начала звонка строки не завело"
    return recorded.client_id


async def _by_message(
    database: Database, owner: psycopg.Connection[TupleRow], laid: Contour
) -> uuid.UUID | None:
    """Мессенджер: ``record_message`` — функция ``corecrm tgingest``; вид — ``account``."""
    async with database.unit_of_work(_actor(laid)) as uow:
        recorded = await record_message(
            uow,
            tenant_id=laid.tenant_id,
            channel=MESSENGER,
            parsed=_message_from(INCOMING_ACCOUNT),
            raw={"update_id": 1, "message": {"message_id": 1, "chat": {"id": -100300}}},
        )
    assert recorded is not None, "реплика не записана вовсе"
    return _interaction_client(owner, recorded.interaction_id)


async def _by_import(
    database: Database, owner: psycopg.Connection[TupleRow], laid: Contour
) -> uuid.UUID | None:
    """Импорт: проход ``corecrm importparse`` (``match_rows``) — совпадение в предпросмотре.

    Печать совпадения — написание ФАЙЛА, а не ключ (UI-SPEC § 0.1, T-12-13-02).
    """
    batch_id = await test_import_commands.parsed(
        database, owner, laid.tenant_id, _import_row(INCOMING_PHONE)
    )
    matched = test_import_commands.saved(owner, batch_id)["matched"]
    if not matched:
        return None
    assert matched[0]["identity_value"] == INCOMING_PHONE, matched
    return uuid.UUID(str(matched[0]["client_id"]))


CHANNEL_LOOKUPS: Final[dict[str, Lookup]] = {
    "mail": _by_mail,
    "call": _by_call,
    "messenger": _by_message,
    "import": _by_import,
}


@pytest.mark.parametrize("channel", sorted(CHANNEL_LOOKUPS))
async def test_c1_a_channel_under_the_sample_recognises_the_other_spelling(
    channel: str,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    store_root: Path,
) -> None:
    """C1. Контур назвал образец: другое написание того же узнаёт клиента.

    Звонок и строка импорта — «+7 (999) 123-45-67» против записанного «8 999 123 45 67»
    (ключ ``79991234567``); мессенджер ищет вид ``account`` — «@Ivan_Petrov» против
    «ivan_petrov»; письмо — с адреса, записанного у лица другим регистром. До ``12-13``
    каждый канал сравнивал ``value`` и уводил всё это в разбор.
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    with _with_the_sample():
        client_id, _contact = _card(owner, domain, _sample_key())
        found = await CHANNEL_LOOKUPS[channel](database, owner, domain)

    assert found == client_id, f"канал {channel} не узнал клиента по ключу образца: {found}"


@pytest.mark.parametrize("channel", sorted(CHANNEL_LOOKUPS))
async def test_c2_a_neighbour_without_the_sample_does_not_recognise_the_other_spelling(
    channel: str,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    neighbour: Contour,
    store_root: Path,
) -> None:
    """C2. Реализацию назвал контур, а не установка: сосед с той же парой написаний — разбор.

    Образец в процессе есть и объявлен ``domain``; у соседа строки конфигурации нет, его
    лицо записано писателем без реализации (ключ равен значению). Тот же канал с тем же
    входящим написанием клиента соседа не узнаёт (T-12-13-01).
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    try:
        with _with_the_sample():
            _card(owner, neighbour, _keys().exact)
            found = await CHANNEL_LOOKUPS[channel](database, owner, neighbour)
    finally:
        test_bus.wipe_domain(owner, neighbour.tenant_id)

    assert found is None, f"канал {channel} узнал клиента соседа без реализации: {found}"


async def test_c3_email_send_finds_the_recipient_by_the_key_under_the_sample(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
) -> None:
    """C3 (адресат). ``email.send`` находит лицо адресата по ключу образца.

    У лица записано «Zakupki@SeverStandard.Example», ключ образца — нижний регистр;
    команда приводит адрес к нижнему регистру и ищет его ключ. Найденное лицо уезжает в
    исходящее взаимодействие (``contact_id``). Порт почты — двойник: предмет — поиск
    адресата, а не транспорт.
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    test_email_draft._configure_mailbox(owner, domain)
    with _with_the_sample():
        client_id, contact_id = _card(owner, domain, _sample_key())
        outcome = await CommandBus(database, mail=test_email_draft.RecordingMail()).execute(
            SendEmail(
                client_id=ClientId(client_id),
                to_addr=INCOMING_ADDRESS,
                subject="Сроки поставки",
                body="Подтверждаем сроки поставки.",
            ),
            _human(domain),
            idempotency_key=f"email-{uuid.uuid4()}",
        )

    assert outcome.outcome == "ok", outcome
    rows = owner.execute(
        "select contact_id from public.interaction where tenant_id = %s and direction = 'out'",
        (domain.tenant_id,),
    ).fetchall()
    assert [row[0] for row in rows] == [contact_id], f"лицо адресата не найдено по ключу: {rows}"


async def test_c3_call_speakers_find_the_contact_by_the_key_under_the_sample(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
) -> None:
    """C3 (говорящие). Имя клиентской стороны звонка — имя лица, найденного по ключу.

    Разговор пришёл с «+7 (999) 123-45-67», у лица записан «8 999 123 45 67». Собеседник
    канонизируется в Python и ищется параметром; печать стороны без совпадения — сам
    номер, как записан у звонка.
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    with _with_the_sample():
        _card(owner, domain, _sample_key())
        async with database.unit_of_work(_actor(domain)) as uow:
            recorded = await record_call_event(
                uow, tenant_id=domain.tenant_id, event=_call_from(INCOMING_PHONE)
            )
            assert recorded is not None
            speakers = await speakers_of(uow, call_uuid=recorded.call_row_id)

    assert speakers is not None, "строки звонка не видно"
    assert speakers.client == CONTACT_NAME, f"говорящий не найден по ключу: {speakers}"


# ---------------------------------------------------------------------------
# План 12-14, задача 1: команда `tenant.set_layer` — E1–E6 и сессия сида (D-12-20)
# ---------------------------------------------------------------------------

#: Модуль команды — импортом во время узла (довод :func:`_keys`): до команды узлы
#: краснеют каждый своим ``ModuleNotFoundError``, а не ошибкой сборки модуля.
SET_LAYER_MODULE: Final = "corecrm.app.commands.tenant_set_layer"
SET_LAYER: Final = "tenant.set_layer"

#: Инструмент образца и его точка — построенная руками (``dist=None`` законен).
SAMPLE_TOOL: Final = "sample.check_limit"
TOOLS_POINT: Final = EntryPoint(
    name="sample", value="tests.fixtures.sample_layer.tools", group=layer.TOOLS_GROUP
)


def _set_layer_module() -> ModuleType:
    return importlib.import_module(SET_LAYER_MODULE)


@contextmanager
def _with_the_layer() -> Iterator[None]:
    """Образец целиком — инструмент и реализация точки — формой снимка (``12-11``)."""
    with layer_snapshot():
        layer.load_layer([TOOLS_POINT, SAMPLE_POINT])
        yield


def _admin_of(laid: Contour) -> Actor:
    """Администратор контура с правом слоя — тем, что выдали ``DEFAULT_ROLES`` и ``0045``."""
    from corecrm.domain.access import capability

    return Actor(
        kind="human",
        id=UserId(laid.admin.user_id),
        tenant=TenantId(laid.tenant_id),
        capabilities=frozenset({capability("tenant:layer")}),
    )


async def _set_layer(database: Database, laid: Contour, **fields: Any) -> Any:
    """Команда ``tenant.set_layer`` своему контуру от имени его администратора, новым ключом."""
    module = _set_layer_module()
    return await CommandBus(database).execute(
        module.SetTenantLayer(contour_id=laid.tenant_id, **fields),
        _admin_of(laid),
        idempotency_key=f"12-14-{uuid.uuid4()}",
    )


def _person_with(
    conn: psycopg.Connection[TupleRow], laid: Contour, kind: str, value: str, name: str
) -> tuple[uuid.UUID, uuid.UUID]:
    """Своя карточка, лицо и одна идентичность с ТОЧНЫМ ключом (``exact``) — как до реализации.

    ИНН не задан: две карточки одного контура с ИНН ``seed_client`` упёрлись бы в
    уникальность ``(tenant_id, inn)``, а предмет узлов — идентичности.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, laid.tenant_id, f"ООО «{name}»", name, laid.admin.user_id),
    )
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, laid.tenant_id, client_id, f"Лицо {name}"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
        " values (%s, %s, %s, %s, %s, %s)",
        (uuid.uuid4(), laid.tenant_id, contact_id, kind, value, value),
    )
    return client_id, contact_id


def _keys_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, str]:
    """Значение → ключ сравнения у всех идентичностей контура."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select value, match_key from public.identity where tenant_id = %s", (tenant_id,)
        )
    }


def _layer_config(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> tuple[Any, ...] | None:
    return conn.execute(
        "select layer_tools, identity_canonicalize from app.tenant_config where tenant_id = %s",
        (tenant_id,),
    ).fetchone()


def _journal_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "select id, outcome from app.action_log where tenant_id = %s and command = %s"
            " order by id",
            (tenant_id, SET_LAYER),
        )
    ]


async def test_e1_set_layer_writes_the_config_row_and_one_journal_row(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E1. Образец загружен: инструмент и реализация — в строку контура, одна строка журнала."""
    with _with_the_layer():
        outcome = await _set_layer(
            database, domain, tools=[SAMPLE_TOOL], identity_canonicalize=SAMPLE
        )

    assert outcome.outcome == "ok", outcome
    assert _layer_config(owner, domain.tenant_id) == ([SAMPLE_TOOL], SAMPLE)
    assert len(_journal_of(owner, domain.tenant_id)) == 1, _journal_of(owner, domain.tenant_id)


async def test_e2_switching_on_the_sample_recomputes_the_keys_and_a_call_finds_the_first(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E2. Два клиента с номерами в разных написаниях — ключи пересчитаны, звонок узнаёт первого.

    До команды ключи точные (``= value``); реализация, включённая контуру, обязана
    пересчитать их в той же транзакции, что запись имени (``D-12-19``): иначе шесть мест
    поиска сравнивали бы ключ образца с точным ключом и не узнали бы никого.
    """
    first, _ = _person_with(owner, domain, "phone", "8 999 123 45 67", "Альфа")
    _person_with(owner, domain, "phone", "+7 (999) 555-00-00", "Бета")
    with _with_the_layer():
        await _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
        async with database.unit_of_work(_actor(domain)) as uow:
            recorded = await record_call_event(
                uow, tenant_id=domain.tenant_id, event=_call_from("+7 999 123-45-67")
            )

    assert _keys_of(owner, domain.tenant_id) == {
        "8 999 123 45 67": "79991234567",
        "+7 (999) 555-00-00": "79995550000",
    }
    assert recorded is not None, "событие начала звонка строки не завело"
    assert recorded.client_id == first, f"звонок не узнал первого клиента: {recorded.client_id}"


async def test_e3_a_collision_under_the_new_key_refuses_and_applies_nothing(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E3. Один номер в двух написаниях у РАЗНЫХ клиентов — отказ с числом, ничего не применено.

    Склеить разных людей реализация не вправе (T-12-14-02): счёт — до записи, в Python,
    и отказ называет число столкновений и выход. Уникальный индекс ключа — второй рубеж,
    а не путь отказа: исключение драйвера человеку ничего не объясняет.

    Журнал: строка ``failed`` — след ПОПЫТКИ, который шина оставляет любому отказу
    (``bus._record_failure``, узел K5 темы); строки ``ok`` нет, то есть применено ничего.
    """
    _person_with(owner, domain, "phone", "8 999 123 45 67", "Альфа")
    _person_with(owner, domain, "phone", "+7 999 123 45 67", "Бета")
    keys_before = _keys_of(owner, domain.tenant_id)
    with _with_the_layer(), pytest.raises(CommandRejected) as refusal:
        await _set_layer(database, domain, tools=[SAMPLE_TOOL], identity_canonicalize=SAMPLE)

    line = str(refusal.value)
    line.encode("cp1251")
    assert line == (
        "layer.identity_canonicalize: реализация «sample.phone_ru» склеила бы идентичности "
        "разных записей — столкновений: 1; ничего не применено, разберите дубли во вкладке "
        "«Дубли» или оставьте прежнюю реализацию"
    ), line
    assert _keys_of(owner, domain.tenant_id) == keys_before
    assert _layer_config(owner, domain.tenant_id) is None
    assert [outcome for _, outcome in _journal_of(owner, domain.tenant_id)] == ["failed"]


async def test_e4_unknown_names_and_a_missing_layer_are_refused_before_the_bus(
    owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E4. Строки UI-SPEC § Copywriting «Слой заказчика» дословно; ни одной строки в базе.

    Проверка — ДО шины (валидатор команды против ``layer_registry()``): отказ проверки
    тела не оставляет ни строки конфигурации, ни строки журнала.
    """
    from pydantic import ValidationError

    module = _set_layer_module()

    def refused(**fields: Any) -> list[str]:
        with pytest.raises(ValidationError) as caught:
            module.SetTenantLayer(contour_id=domain.tenant_id, **fields)
        lines = [str(item["msg"]).removeprefix("Value error, ") for item in caught.value.errors()]
        for text in lines:
            text.encode("cp1251")
        return lines

    with _with_the_layer():
        assert refused(tools=["sample.nope"]) == [
            "layer.tools: «sample.nope» — такого инструмента установленный слой заказчика не даёт"
        ]
        assert refused(identity_canonicalize="sample.nope") == [
            "layer.identity_canonicalize: «sample.nope» — такой реализации точки "
            "identity.canonicalize установленный слой не даёт"
        ]
    with layer_snapshot():
        assert refused(tools=[SAMPLE_TOOL]) == [
            "layer: слой заказчика не установлен — включать нечего"
        ]

    assert _layer_config(owner, domain.tenant_id) is None
    assert _journal_of(owner, domain.tenant_id) == []


async def test_e5_switching_the_implementation_off_recomputes_the_keys_back_to_exact(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E5. ``identity_canonicalize = None`` после образца — ключи снова равны значениям."""
    _person_with(owner, domain, "phone", "8 999 123 45 67", "Альфа")
    _person_with(owner, domain, "phone", "+7 (999) 555-00-00", "Бета")
    with _with_the_layer():
        await _set_layer(database, domain, tools=[SAMPLE_TOOL], identity_canonicalize=SAMPLE)
        assert _keys_of(owner, domain.tenant_id)["8 999 123 45 67"] == "79991234567"
        await _set_layer(database, domain, tools=[], identity_canonicalize=None)

    assert _keys_of(owner, domain.tenant_id) == {
        "8 999 123 45 67": "8 999 123 45 67",
        "+7 (999) 555-00-00": "+7 (999) 555-00-00",
    }
    assert _layer_config(owner, domain.tenant_id) == ([], None)


async def test_e6_a_repeat_with_the_same_implementation_recomputes_keys_a_rollback_left_exact(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E6 (``D-12-19``). Повтор команды с той же реализацией ПЕРЕСЧИТЫВАЕТ, а не отвечает «уже так».

    Обстановка — состояние после отката ``0046`` и повторного ``upgrade``: имя реализации в
    конфигурации осталось, ключи засеяны значением. Повтор команды — путь восстановления,
    который называет раздел ``RUNBOOK.md`` «Обновление версии и откат».
    """
    _person_with(owner, domain, "phone", "8 999 123 45 67", "Альфа")
    _declare(owner, domain.tenant_id, SAMPLE)
    assert _keys_of(owner, domain.tenant_id) == {"8 999 123 45 67": "8 999 123 45 67"}
    with _with_the_layer():
        await _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)

    assert _keys_of(owner, domain.tenant_id) == {"8 999 123 45 67": "79991234567"}


# ---------------------------------------------------------------------------
# E7, E8 (WR-B01): пересчёт ключей и писатели идентичности — по очереди на контур
# ---------------------------------------------------------------------------

#: Предел ожидания состояния гонки. Порядок держат замки базы, а не время: узел ждёт
#: УСЛОВИЯ (ожидающий процесс в ``pg_stat_activity``), и предел нужен только тому, чтобы
#: сорванный порядок упал строкой, а не повис.
RACE_DEADLINE_SECONDS: Final = 60.0


def _waiting(conn: psycopg.Connection[TupleRow]) -> int:
    """Сколько сеансов базы ждут тяжёлого замка (строки, транзакции, advisory)."""
    row = conn.execute(
        "select count(*) from pg_stat_activity"
        " where datname = current_database() and wait_event_type = 'Lock'"
    ).fetchone()
    assert row is not None
    return int(row[0])


async def _until(condition: Callable[[], bool], what: str) -> None:
    """Дождаться условия, не времени: опрос с уступкой циклу событий."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + RACE_DEADLINE_SECONDS
    while not condition():
        assert loop.time() < deadline, f"не дождались: {what}"
        await asyncio.sleep(0.02)


def _consistent(conn: psycopg.Connection[TupleRow], laid: Contour) -> dict[str, tuple[str, str]]:
    """Идентичности, чей ключ НЕ равен ключу реализации, которую называет конфигурация.

    Пусто — состояние согласовано: шесть мест поиска находят каждую запись по ключу
    реализации контура. Значение → (записанный ключ, ключ реализации).
    """
    config = _layer_config(conn, laid.tenant_id)
    name = None if config is None else config[1]
    canonicalize: Key = (
        _keys().exact if name is None else layer.layer_registry().canonicalizers[str(name)]
    )
    return {
        value: (key, canonicalize("phone", value))
        for value, key in _keys_of(conn, laid.tenant_id).items()
        if key != canonicalize("phone", value)
    }


async def test_e7_set_layer_waits_for_an_identity_writer_and_recomputes_its_rows(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    migrated_db: str,
    store_root: Path,
) -> None:
    """E7 (WR-B01). Писатель прочитал реализацию до ``tenant.set_layer``, записал после.

    Порядок держат замки, а не паузы. Соединение ``hold`` держит незакоммиченную строку под
    тем ключом, который запишет ``import.apply``: писатель уже прочитал реализацию контура
    (``exact``) и стоит на уникальном индексе. Пока он стоит, идёт ``tenant.set_layer``
    (образец); затем ``hold`` откатывается, и писатель кладёт строку.

    Без общего замка ключей команда пересчитала бы идентичности, не видя строк писателя, и
    закоммитила имя образца: строка импорта осталась бы с точным ключом под конфигурацией
    образца — канал её не узнал бы. С замком команда ждёт писателя и пересчитывает и его.
    """
    with _with_the_layer():
        batch_id = await test_import_commands.parsed(
            database, owner, domain.tenant_id, _import_row(SPELLINGS[0])
        )
        blocker = _contact(owner, domain)
        hold = psycopg.connect(migrated_db)
        try:
            hold.execute(
                "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
                " values (%s, %s, %s, 'phone', 'держатель ключа', %s)",
                (uuid.uuid4(), domain.tenant_id, blocker, SPELLINGS[0]),
            )
            writer = asyncio.create_task(
                test_import_commands.apply(database, owner, domain.tenant_id, batch_id)
            )
            await _until(lambda: _waiting(owner) == 1, "писатель встал на уникальном индексе")
            setter = asyncio.create_task(
                _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
            )
            await _until(
                lambda: setter.done() or _waiting(owner) == 2,
                "команда либо закончилась, либо встала за писателем",
            )
            hold.rollback()
            written = await asyncio.wait_for(writer, RACE_DEADLINE_SECONDS)
            switched = await asyncio.wait_for(setter, RACE_DEADLINE_SECONDS)
        finally:
            hold.rollback()
            hold.close()

        assert (written.outcome, switched.outcome) == ("ok", "ok"), (written, switched)
        assert _layer_config(owner, domain.tenant_id) == ([], SAMPLE)
        assert _consistent(owner, domain) == {}, (
            "ключи разошлись с реализацией контура: значение → (записан, ждали)"
        )
    assert _keys_of(owner, domain.tenant_id) == {SPELLINGS[0]: SAMPLE_KEY}


async def test_e8_two_set_layer_runs_end_with_the_keys_of_the_config_that_won(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    migrated_db: str,
) -> None:
    """E8 (WR-B01). Два ``tenant.set_layer`` подряд: конфигурация и ключи — одного победителя.

    ``hold`` держит строку конфигурации контура. Первая команда (образец) пересчитывает
    ключи и встаёт на строке конфигурации; вторая (``exact``) стартует, пока первая не
    закоммитила. Без замка ключей вторая считала бы ключи по снимку ДО первой
    (``changed = []``) и записала бы конфигурацию ПОСЛЕ неё: конфигурация ``exact``, ключи —
    образца. С замком вторая ждёт первую и пересчитывает её ключи обратно.
    """
    _person_with(owner, domain, "phone", "8 999 123 45 67", "Альфа")
    _declare(owner, domain.tenant_id, None)
    with _with_the_layer():
        hold = psycopg.connect(migrated_db)
        try:
            hold.execute(
                "select 1 from app.tenant_config where tenant_id = %s for update",
                (domain.tenant_id,),
            )
            first = asyncio.create_task(
                _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
            )
            await _until(lambda: _waiting(owner) == 1, "первая встала на строке конфигурации")
            second = asyncio.create_task(
                _set_layer(database, domain, tools=[], identity_canonicalize=None)
            )
            await _until(lambda: second.done() or _waiting(owner) == 2, "вторая встала за первой")
            hold.commit()
            results = [
                await asyncio.wait_for(task, RACE_DEADLINE_SECONDS) for task in (first, second)
            ]
        finally:
            hold.rollback()
            hold.close()

        assert [result.outcome for result in results] == ["ok", "ok"], results
        assert _layer_config(owner, domain.tenant_id) == ([], None)
        assert _consistent(owner, domain) == {}, (
            "ключи разошлись с реализацией контура: значение → (записан, ждали)"
        )


# ---------------------------------------------------------------------------
# E9, E10 (WR-B02): пустой ключ реализации — «ключа нет», а не ключ
# ---------------------------------------------------------------------------

#: Номер без цифр в файле импорта и номер скрытого абонента у Asterisk.
JUNK_PHONES: Final = ("нет", "не указан")
HIDDEN_CALLER: Final = "anonymous"


async def test_e9_a_hidden_caller_is_not_bound_to_a_client_whose_phone_has_no_digits(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E9 (WR-B02). Под образцом звонок со скрытого номера не попадает в историю клиента.

    Образец для значения без цифр отдаёт пустую строку. Пустая строка, принятая за КЛЮЧ,
    совпала бы со всеми такими значениями: телефон «нет» из файла импорта и «anonymous»
    скрытого абонента — один ключ ``""``, и звонок, запись и расшифровка легли бы в историю
    чужого клиента (over-merge дороже under-merge). «Ключа нет» — поиска нет, звонок в разбор.
    """
    _person_with(owner, domain, "phone", JUNK_PHONES[0], "Альфа")
    with _with_the_layer():
        outcome = await _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
        async with database.unit_of_work(_actor(domain)) as uow:
            recorded = await record_call_event(
                uow, tenant_id=domain.tenant_id, event=_call_from(HIDDEN_CALLER)
            )

    assert outcome.outcome == "ok", outcome
    assert recorded is not None, "событие начала звонка строки не завело"
    assert recorded.client_id is None, "звонок со скрытого номера привязан к клиенту с «нет»"
    assert _keys_of(owner, domain.tenant_id) == {JUNK_PHONES[0]: JUNK_PHONES[0]}


async def test_e10_two_identities_without_a_key_are_not_a_collision(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """E10 (WR-B02). Два мусорных телефона у разных клиентов — образец включается.

    Ложное «столкновение» отправило бы администратора во вкладку «Дубли», где этих двух
    нет (дубли сравнивают ``value``). Ключа у них нет — их ключи остаются значениями.
    """
    for value, name in zip(JUNK_PHONES, ("Альфа", "Бета"), strict=True):
        _person_with(owner, domain, "phone", value, name)
    with _with_the_layer():
        outcome = await _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)

    assert outcome.outcome == "ok", outcome
    assert _layer_config(owner, domain.tenant_id) == ([], SAMPLE)
    assert _keys_of(owner, domain.tenant_id) == {value: value for value in JUNK_PHONES}


async def test_the_seed_session_reads_no_foreign_implementation(
    owner: psycopg.Connection[TupleRow], domain: Contour, neighbour: Contour
) -> None:
    """``D-12-20``. Сессия сида (владелец без ``app.tenant_id``) получает ``exact``, не чужое.

    Сид кладёт каналы продуктовыми цепочками через ``loader._SeedUnitOfWork`` — соединение
    владельца (``BYPASSRLS``) без тенанта в GUC. Чтение конфигурации без предиката взяло бы
    там строку ЛЮБОГО контура: сосед назвал образец — сид искал бы его правилом (а писатель
    сида кладёт ``exact``), другой контур назвал пропавшую реализацию — сид писал бы строки
    «реализации нет» с ЧУЖИМ тенантом. Какую строку из двух возьмёт ``fetchone()`` без
    предиката — случай, поэтому названы ОБЕ, и каждая красит узел своим утверждением.
    """
    _declare(owner, neighbour.tenant_id, SAMPLE)
    _declare(owner, domain.tenant_id, GONE)
    spy = _LogSpy()
    keys = _keys()
    original = keys.log
    keys.log = spy
    try:
        with _with_the_sample():
            found = await keys.canonicalizer_for(loader._SeedUnitOfWork(owner))
    finally:
        keys.log = original

    assert found is keys.exact, f"сессия сида получила чужую реализацию: {found!r}"
    assert spy.lines == [], f"сессия сида писала строки о чужом контуре: {spy.lines}"


# ---------------------------------------------------------------------------
# Ключ отправителя реплики: критерий 20 § Phase 12.1 (``D-12-21``), ревизия ``0051``
# ---------------------------------------------------------------------------
#
# Карточка клиента выводит каналы мессенджера соединением идентичности с провенансом
# (``queries/channels.py::_CLIENT_CHANNEL_KEYS_SQL``). До ревизии соединение шло по
# ЗНАЧЕНИЮ (``m.sender_key = idn.value``), и у контура с реализацией реплика «@Ivan_Petrov»,
# узнанная приёмом по ключу ``ivan_petrov``, строки канала на карточке не давала. Ключ
# отправителя канонизирует функция Python, поэтому в SQL его не вычислить — он хранится у
# реплики (``sender_match_key``), вычисляется приёмом и пересчитывается ``tenant.set_layer``.

#: Ревизия ключа отправителя и её предшественница — полными идентификаторами.
SENDER_REVISION: Final = "0051_messenger_sender_match_key"
BEFORE_SENDER: Final = "0050_transcription_claim_moment"

#: Объекты ревизии — литералами: узел читает БАЗУ, а не константы ревизии.
SENDER_COLUMN: Final = "sender_match_key"
SENDER_INDEX: Final = "messenger_message_sender_match_key_ix"
SENDER_INDEX_DEF: Final = (
    "CREATE INDEX messenger_message_sender_match_key_ix ON app.messenger_message"
    " USING btree (tenant_id, sender_match_key)"
)
SENDER_CHECK: Final = "messenger_message_sender_match_key_ck"
SENDER_DEFAULT_FUNCTION: Final = "messenger_message_sender_match_key_default"
SENDER_DEFAULT_TRIGGER: Final = "messenger_message_sender_match_key_default"

#: Табличные гранты прикладной роли на провенанс с ``0026``: ``delete`` не выдан.
MESSAGE_TABLE_GRANTS: Final = frozenset({"SELECT", "INSERT", "UPDATE"})


def _message_rights(conn: psycopg.Connection[TupleRow]) -> tuple[frozenset[str], frozenset[str]]:
    """Табличные и колоночные гранты роли на провенанс (приём :func:`_column_grants`)."""
    table = frozenset(
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = 'app' and table_name = 'messenger_message' and grantee = %s",
            (APP_ROLE,),
        )
    )
    columns = frozenset(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select acl.privilege_type, a.attname
              from pg_attribute as a
              cross join lateral aclexplode(a.attacl) as acl
              join pg_roles as r on r.oid = acl.grantee
             where a.attrelid = 'app.messenger_message'::regclass and r.rolname = %s
               and a.attnum > 0 and not a.attisdropped
            """,
            (APP_ROLE,),
        )
    )
    return table, columns


def _sender_catalogue(conn: psycopg.Connection[TupleRow]) -> dict[str, object]:
    """Всё, что ревизия ключа отправителя кладёт в каталог, и чужое, чего касаться не вправе."""
    column = conn.execute(
        "select data_type, is_nullable from information_schema.columns"
        " where table_schema = 'app' and table_name = 'messenger_message' and column_name = %s",
        (SENDER_COLUMN,),
    ).fetchone()
    indexes = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'app' and tablename = 'messenger_message'"
        )
    }
    checks = {
        str(row[0])
        for row in conn.execute(
            "select conname from pg_constraint"
            " where conrelid = 'app.messenger_message'::regclass and contype = 'c'"
        )
    }
    triggers = frozenset(
        str(row[0])
        for row in conn.execute(
            "select tgname from pg_trigger"
            " where tgrelid = 'app.messenger_message'::regclass and not tgisinternal"
        )
    )
    functions = sorted(
        str(row[0])
        for row in conn.execute(
            "select p.proname from pg_proc as p join pg_namespace as n on n.oid = p.pronamespace"
            " where n.nspname = 'app' and p.proname = %s",
            (SENDER_DEFAULT_FUNCTION,),
        )
    )
    table_grants, column_grants = _message_rights(conn)
    return {
        "column": None if column is None else (str(column[0]), str(column[1])),
        "index": indexes.get(SENDER_INDEX),
        "indexes": frozenset(indexes),
        "check": SENDER_CHECK in checks,
        "checks": frozenset(checks),
        "triggers": triggers,
        "functions": functions,
        "table_grants": table_grants,
        "column_grants": column_grants,
    }


def _plant_message(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    sender_key: str | None,
    external_key: str,
    key: str | None = None,
) -> uuid.UUID:
    """Сырая реплика МИМО продукта, владельцем (ручная правка, тестовая вставка).

    ``key`` не задан — колонка ключа в списке вставки не названа вовсе: так пишет каждый
    сырой ``insert`` до ревизии, и именно его ловит умолчание триггера.
    """
    message_id = uuid.uuid4()
    columns = (
        "id, tenant_id, channel, external_key, chat_key, direction, sender_key,"
        " body_text, body_offset, raw, occurred_at, classification"
    )
    values = "%s, %s, %s, %s, %s, 'in', %s, 'Добрый день', 0, '{}'::jsonb, now(), 'triage'"
    params: list[Any] = [
        message_id,
        tenant_id,
        MESSENGER,
        external_key,
        external_key.split(":")[0],
        sender_key,
    ]
    if key is not None:
        columns += f", {SENDER_COLUMN}"
        values += ", %s"
        params.append(key)
    conn.execute(f"insert into app.messenger_message ({columns}) values ({values})", params)
    return message_id


def _sender_keys(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, str]:
    """Отправитель «как пришёл» → хранимый ключ — у всех реплик контура с отправителем."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            f"select sender_key, {SENDER_COLUMN} from app.messenger_message"
            " where tenant_id = %s and sender_key is not null",
            (tenant_id,),
        )
    }


def _reply_from(sender_key: str, chat_key: str) -> ParsedMessage:
    """Первая реплика чата ``chat_key`` от ``sender_key`` (ключ реплики — по чату)."""
    return ParsedMessage(
        external_key=f"{chat_key}:1",
        chat_key=chat_key,
        sender_key=sender_key,
        sender_display="Иван Петров",
        text="Добрый день! Подтверждаем сроки поставки.",
        occurred_at=datetime.now(UTC) - timedelta(minutes=5),
        direction="in",
        truncated=False,
    )


async def _receive(database: Database, laid: Contour, parsed: ParsedMessage) -> None:
    """Приём реплики ПРОДУКТОВОЙ функцией ``corecrm tgingest`` — ``record_message``."""
    async with database.unit_of_work(_actor(laid)) as uow:
        recorded = await record_message(
            uow,
            tenant_id=laid.tenant_id,
            channel=MESSENGER,
            parsed=parsed,
            raw={"update_id": 1, "message": {"message_id": 1, "chat": {"id": parsed.chat_key}}},
        )
    assert recorded is not None, "реплика не записана вовсе"


async def _card_channels(database: Database, laid: Contour, client_id: uuid.UUID) -> list[str]:
    """Строки каналов карточки — ПРОДУКТОВЫМ запросом карточки (``client_channels``).

    Без ручного ``select`` по ключу: предмет — что карточка показывает, а не что лежит в
    таблице провенанса.
    """
    async with database.unit_of_work(_actor(laid)) as uow:
        rows = await client_channels(uow, client_id=ClientId(client_id))
    return [row.channel for row in rows]


# ---------------------------------------------------------------------------
# S1–S5: ревизия 0051 — засев, ключ ровно при отправителе, индекс, умолчание, грант, откат
# ---------------------------------------------------------------------------


def test_s1_the_migration_seeds_the_sender_key_from_the_sender_and_indexes_it(
    migrated_db: str, domain: Contour
) -> None:
    """S1. Реплики, лежавшие ДО ревизии, получают ключ, равный отправителю, — байт-в-байт.

    Засев — ``exact``: реализации ни у одного контура сегодня нет, а контур с реализацией
    пересчитает ключи командой (``tenant.set_layer``, узел K2). Реплика без автора
    (у части апдейтов платформы его нет — ``ingest._identity``) остаётся без ключа: колонка
    nullable, и ключ есть ровно тогда, когда есть отправитель (узел S1b).
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_SENDER)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            spelled = _plant_message(
                conn, domain.tenant_id, sender_key=INCOMING_ACCOUNT, external_key="-100310:1"
            )
            authorless = _plant_message(
                conn, domain.tenant_id, sender_key=None, external_key="-100310:2"
            )
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        keys = {
            uuid.UUID(str(row[0])): row[1]
            for row in conn.execute(
                f"select id, {SENDER_COLUMN} from app.messenger_message where id = any(%s)",
                ([spelled, authorless],),
            )
        }
        drift = conn.execute(
            f"select count(*) from app.messenger_message"
            f" where {SENDER_COLUMN} is distinct from sender_key"
        ).fetchone()
        catalogue = _sender_catalogue(conn)

    assert schema_revision(migrated_db) == schema_head()
    path = {
        revision.revision
        for revision in ScriptDirectory.from_config(cfg).iterate_revisions("head", BEFORE_SENDER)
    }
    assert SENDER_REVISION in path, f"ревизии ключа нет на пути к голове: {sorted(path)}"
    assert keys == {spelled: INCOMING_ACCOUNT, authorless: None}, (
        f"засев не равен отправителю байт-в-байт: {keys}"
    )
    assert drift is not None and drift[0] == 0, (
        f"после засева у {drift} реплик кластера ключ не равен отправителю"
    )
    assert catalogue["column"] == ("text", "YES"), f"колонка ключа: {catalogue['column']}"
    assert catalogue["index"] == SENDER_INDEX_DEF, (
        f"индекс соединения карточки не (tenant_id, sender_match_key): {catalogue['index']}"
    )
    assert catalogue["check"], f"ограничения «ключ ровно при отправителе» нет: {catalogue}"


def test_s1b_a_raw_insert_gets_its_sender_as_the_key_and_a_key_without_a_sender_is_refused(
    migrated_db: str, domain: Contour
) -> None:
    """S1b (T-12.1-17-02). Вставка мимо продукта без ключа получает ключ, равный отправителю.

    Поданный ключ триггер не трогает (канонизирующий писатель не получит точный ключ
    молча). Ключ без отправителя — отказ ограничения: ключ есть РОВНО тогда, когда есть
    отправитель, — это ``not null`` колонки, у которой отправитель законно бывает пуст.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        raw = _plant_message(
            conn, domain.tenant_id, sender_key=INCOMING_ACCOUNT, external_key="-100311:1"
        )
        named = _plant_message(
            conn,
            domain.tenant_id,
            sender_key=INCOMING_ACCOUNT,
            external_key="-100311:2",
            key="ivan_petrov",
        )
        authorless = _plant_message(
            conn, domain.tenant_id, sender_key=None, external_key="-100311:3"
        )
        with pytest.raises(psycopg.errors.CheckViolation) as refusal:
            _plant_message(
                conn, domain.tenant_id, sender_key=None, external_key="-100311:4", key="ivan_petrov"
            )
        rows = {
            uuid.UUID(str(row[0])): row[1]
            for row in conn.execute(
                f"select id, {SENDER_COLUMN} from app.messenger_message where id = any(%s)",
                ([raw, named, authorless],),
            )
        }

    assert rows == {raw: INCOMING_ACCOUNT, named: "ivan_petrov", authorless: None}, rows
    assert refusal.value.diag.constraint_name == SENDER_CHECK, refusal.value.diag.constraint_name


def test_s2_the_migration_grants_the_app_role_update_of_the_sender_key_and_nothing_more(
    migrated_db: str,
) -> None:
    """S2. Права роли на провенанс до и после ревизии различаются ровно грантом ключа.

    Табличные ``select, insert, update`` (``0026``) ревизия не трогает; ``delete`` не выдан и
    не выдаётся. Колоночный ``update (sender_match_key)`` — объявление писателя пересчёта
    (``tenant.set_layer``), форма ``0046``.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_SENDER)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            before = _message_rights(conn)
    finally:
        command.upgrade(cfg, "head")
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        after = _message_rights(conn)

    assert schema_revision(migrated_db) == schema_head()
    assert before[0] == after[0] == MESSAGE_TABLE_GRANTS, f"табличные сдвинулись: {before} {after}"
    assert after[1] - before[1] == {f"UPDATE on {SENDER_COLUMN}"}, (
        f"ревизия выдала колоночно {sorted(after[1] - before[1])}, а объявлен один update ключа"
    )
    assert before[1] <= after[1], f"ревизия сняла колоночный грант: {sorted(before[1] - after[1])}"


def test_s5_the_migration_rollback_removes_its_own_objects_and_only_them(migrated_db: str) -> None:
    """S5. ``downgrade`` до ``0050`` снимает колонку, индекс, ограничение, триггер, функцию, грант.

    Свидетель первым: на ``head`` все объекты ЕСТЬ. Чужое переживает откат: табличные гранты
    ``0026``, прочие индексы, ограничения и триггеры провенанса.
    """
    cfg = _alembic_config(migrated_db)
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        at_head = _sender_catalogue(conn)
    try:
        command.downgrade(cfg, BEFORE_SENDER)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            rolled = _sender_catalogue(conn)
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert at_head["column"] == ("text", "YES"), f"свидетель: на head нет ключа: {at_head}"
    assert at_head["index"] == SENDER_INDEX_DEF, f"свидетель: индекс: {at_head}"
    assert at_head["check"], f"свидетель: ограничение: {at_head}"
    assert SENDER_DEFAULT_TRIGGER in at_head["triggers"], f"свидетель: триггер: {at_head}"
    assert at_head["functions"] == [SENDER_DEFAULT_FUNCTION], f"свидетель: функция: {at_head}"
    assert f"UPDATE on {SENDER_COLUMN}" in at_head["column_grants"], f"свидетель: {at_head}"

    assert rolled["column"] is None, f"откат оставил колонку: {rolled}"
    assert rolled["index"] is None, f"откат оставил индекс: {rolled}"
    assert not rolled["check"], f"откат оставил ограничение: {rolled}"
    assert rolled["triggers"] == at_head["triggers"] - {SENDER_DEFAULT_TRIGGER}, rolled
    assert rolled["functions"] == [], f"откат оставил функцию: {rolled}"
    assert rolled["column_grants"] == at_head["column_grants"] - {f"UPDATE on {SENDER_COLUMN}"}
    assert rolled["table_grants"] == at_head["table_grants"] == MESSAGE_TABLE_GRANTS, rolled
    assert rolled["indexes"] == at_head["indexes"] - {SENDER_INDEX}, rolled
    assert rolled["checks"] == at_head["checks"] - {SENDER_CHECK}, rolled


def test_s5b_the_migration_rollback_returns_the_schema_of_0050(migrated_db: str) -> None:
    """S5b. Откат ``0051`` возвращает схему к ``0050`` — слепком против эталона в ОТДЕЛЬНОЙ базе."""
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_SENDER)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head != reference, "слепок head равен эталону 0050 — узел сравнивал бы одинаковое"
    assert rolled_back == reference, "downgrade 0051 оставил схему не в состоянии 0050"
    assert restored == at_head, "повторный upgrade не вернул состояние head"


# ---------------------------------------------------------------------------
# K1–K3: карточка узнаёт канал по ключу; ключ пересчитывается вместе с идентичностями
# ---------------------------------------------------------------------------


async def test_k1_a_reply_recognised_by_the_key_gives_the_card_its_channel_row(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """K1 (C1-форма, ``D-12-21``). Контур с образцом: реплика «@Ivan_Petrov» даёт строку канала.

    Через продукт, без ручного SQL: лицо записано писателем контура (ключ ``ivan_petrov``),
    реплика принята ``record_message``, строки карточки — запросом карточки. Приём узнаёт
    клиента по ключу (свидетель — сессия клиента), и карточка обязана узнать канал тем же
    ключом. Соединение по значению («@Ivan_Petrov» ≠ «ivan_petrov») строки не дало бы.
    """
    _declare(owner, domain.tenant_id, SAMPLE)
    with _with_the_sample():
        client_id, _contact = _card(owner, domain, _sample_key())
        found = await _by_message(database, owner, domain)
        channels = await _card_channels(database, domain, client_id)

    assert found == client_id, f"свидетель: приём не узнал клиента по ключу образца: {found}"
    assert channels == [MESSENGER], (
        f"карточка не узнала канал реплики, узнанной приёмом по ключу: {channels}"
    )
    assert _sender_keys(owner, domain.tenant_id) == {INCOMING_ACCOUNT: "ivan_petrov"}


async def test_k1b_without_an_implementation_the_card_keeps_the_rows_of_the_exact_spelling(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """K1b. Контур без реализации: набор строк карточки прежний — точное написание, и только оно.

    Образец в процессе есть, но контуру не объявлен. Реплика «@Ivan_Petrov» уходит в разбор
    и строки канала не даёт; реплика «ivan_petrov» (как записано у лица) — даёт. Ровно так
    карточка вела себя до ревизии, при соединении по значению.
    """
    client_id, _contact = _card(owner, domain, _keys().exact)
    with _with_the_sample():
        await _receive(database, domain, _reply_from(INCOMING_ACCOUNT, "-100320"))
        spelled = await _card_channels(database, domain, client_id)
        await _receive(database, domain, _reply_from(RECORDED["account"], "-100321"))
        exact = await _card_channels(database, domain, client_id)

    assert spelled == [], f"контур без реализации узнал другое написание на карточке: {spelled}"
    assert exact == [MESSENGER], f"контур без реализации потерял строку точного написания: {exact}"
    assert _sender_keys(owner, domain.tenant_id) == {
        INCOMING_ACCOUNT: INCOMING_ACCOUNT,
        RECORDED["account"]: RECORDED["account"],
    }


async def test_k2_switching_the_sample_on_after_the_reply_recomputes_its_key_and_off_again(
    database: Database, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """K2. Реализация включена ПОСЛЕ реплики: ``tenant.set_layer`` пересчитывает и её ключ.

    Строка канала появляется без новой реплики — пересчёт идёт в той же транзакции, что
    запись имени реализации и ключи идентичностей. Выключение возвращает ключ к значению, и
    строка уходит: контур без реализации видит прежнюю карточку (K1b).
    """
    client_id, _contact = _card(owner, domain, _keys().exact)
    with _with_the_layer():
        await _receive(database, domain, _reply_from(INCOMING_ACCOUNT, "-100330"))
        before = await _card_channels(database, domain, client_id)
        switched_on = await _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
        keys_on = _sender_keys(owner, domain.tenant_id)
        on = await _card_channels(database, domain, client_id)
        switched_off = await _set_layer(database, domain, tools=[], identity_canonicalize=None)
        keys_off = _sender_keys(owner, domain.tenant_id)
        off = await _card_channels(database, domain, client_id)

    assert (switched_on.outcome, switched_off.outcome) == ("ok", "ok"), (switched_on, switched_off)
    assert before == [], f"до включения образца карточка узнала другое написание: {before}"
    assert keys_on == {INCOMING_ACCOUNT: "ivan_petrov"}, f"пересчёт не тронул реплику: {keys_on}"
    assert on == [MESSENGER], f"после включения образца строки канала нет: {on}"
    assert keys_off == {INCOMING_ACCOUNT: INCOMING_ACCOUNT}, f"выключение не вернуло: {keys_off}"
    assert off == [], f"после выключения образца строка канала осталась: {off}"


async def test_k3_set_layer_waits_for_a_reply_writer_and_recomputes_its_key(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    migrated_db: str,
) -> None:
    """K3 (T-12.1-17-03, форма E7). Приём прочитал реализацию до ``tenant.set_layer``, писал после.

    Порядок держат замки, а не паузы. ``hold`` держит незакоммиченную реплику с тем же
    ``(tenant_id, channel, external_key)``, что у принимаемой: приём уже прочитал реализацию
    контура (``exact``) и стоит на уникальном индексе провенанса. Пока он стоит, идёт
    ``tenant.set_layer`` (образец); затем ``hold`` откатывается, и приём кладёт реплику.

    Без общего замка ключей у приёма команда пересчитала бы реплики, не видя его строки, и
    закоммитила имя образца: реплика осталась бы с точным ключом под конфигурацией образца —
    и карточка её канала не узнала бы. С замком команда ждёт приём и пересчитывает и его.
    """
    client_id, _contact = _card(owner, domain, _keys().exact)
    with _with_the_layer():
        hold = psycopg.connect(migrated_db)
        try:
            hold.execute(
                "insert into app.messenger_message"
                " (id, tenant_id, channel, external_key, chat_key, direction, sender_key,"
                "  body_text, body_offset, raw, occurred_at, classification)"
                " values (%s, %s, %s, %s, %s, 'in', 'держатель ключа', 'Держатель', 0,"
                "  '{}'::jsonb, now(), 'triage')",
                (uuid.uuid4(), domain.tenant_id, MESSENGER, "-100300:1", "-100300"),
            )
            writer = asyncio.create_task(_by_message(database, owner, domain))
            await _until(lambda: _waiting(owner) == 1, "приём встал на уникальном индексе")
            setter = asyncio.create_task(
                _set_layer(database, domain, tools=[], identity_canonicalize=SAMPLE)
            )
            await _until(
                lambda: setter.done() or _waiting(owner) == 2,
                "команда либо закончилась, либо встала за приёмом",
            )
            hold.rollback()
            await asyncio.wait_for(writer, RACE_DEADLINE_SECONDS)
            switched = await asyncio.wait_for(setter, RACE_DEADLINE_SECONDS)
        finally:
            hold.rollback()
            hold.close()
        channels = await _card_channels(database, domain, client_id)

    assert switched.outcome == "ok", switched
    assert _layer_config(owner, domain.tenant_id) == ([], SAMPLE)
    assert _sender_keys(owner, domain.tenant_id) == {INCOMING_ACCOUNT: "ivan_petrov"}, (
        "ключ реплики разошёлся с реализацией контура: приём записал ключ прежней реализации"
    )
    assert channels == [MESSENGER], f"карточка не узнала канал реплики после пересчёта: {channels}"
