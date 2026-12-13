"""Falsifiable-узлы ревизии ``0035``: воронка, стадия и ФОРМА их дома.

Предмет узлов — **форма схемы и её границы**, а не продажный процесс: ни одной
команды и ни одного экрана здесь нет. Маркера ``slow`` у узлов формы тоже нет —
они обязаны краснеть в момент правки миграции, а не через полчаса (то же
решение и тот же довод, что у ``test_telephony_schema.py`` ревизии ``0031``).

Что именно ловится, по одному симптому на узел:

* **У стадии завели ``metadata jsonb``.** Это решение владельца 10, и запрет
  стоит на ЗАМЕРЕ, а не на вкусе: ``test_design_no_score.py`` читает ИМЕНА
  колонок DDL и ИМЕНА свойств OpenAPI, но не содержимое ``jsonb``, — значит
  ``{"probability": 0.7}`` внутри мешка прошёл бы оба узла ЗЕЛЁНЫМИ. А у
  HubSpot, которого роадмап назвал референсом, ``metadata.probability`` для
  сделок ОБЯЗАТЕЛЕН: копирование формы внесло бы ровно то поле, которое продукт
  запретил трижды. Узел считает колонки ``jsonb`` и требует ноль — и отдельно
  доказывает, что считать он умеет.
* **``delete`` выдан прикладной роли.** Убирание стадии — архивация (P10-16), и
  отсутствие права делает это свойством КОНСТРУКЦИИ, а не дисциплины: команду
  физического удаления просто некому исполнить. Дословная копия решения ``0006``.
* **``update`` выдан строкой, а не колонками.** Строчный дал бы команде
  перестановки право переписать ``pipeline_id`` — то есть перенести стадию в
  другую воронку, поменяв состав ОБЕИХ, и это не правка поля.
* **Политика потеряла ``WITH CHECK``.** Проверяется ПОДМЕНОЙ на
  ``with check (true)``, а не удалением: замер плана ``06-04`` показал, что при
  ОТСУТСТВУЮЩЕМ ``WITH CHECK`` Postgres для политики ``for all`` переиспользует
  ``USING`` как проверку вставки — то есть узел, «доказывающий» нужность
  ``WITH CHECK`` простым его удалением, ХОЛОСТ.
* **Уникальность позиции перестала быть отложенной.** Обмен двух соседних
  стадий одним ``UPDATE`` проходит через состояние, где позиции совпадают;
  подробности и замер — в ``test_pipeline_order.py``, здесь утверждается только
  объявление в каталоге.
* **Уникальность стала глобальной.** ``tenant_id`` первой колонкой во всех
  индексах: ошибки целостности RLS не подавляет, и глобальный ``unique`` был бы
  каналом утечки факта существования чужой записи.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Final

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.app.defaults import capabilities_of
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.access import Role
from tests.conftest import APP_ROLE, set_role_password
from tests.task_stage_support import forget_task_stages

pytestmark = [pytest.mark.db]

#: Таблицы ревизии ``0035`` — в порядке, в котором их можно чистить (обратном
#: порядку внешних ключей).
PIPELINE_TABLES: Final[tuple[str, ...]] = ("app.stage", "app.pipeline")

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER: Final = "zz_audit"

#: Ревизия, стоящая ПЕРЕД ``0035``. Узел отката откатывается ровно до неё:
#: предмет проверки — обратная операция ИМЕННО этой ревизии, а не всей цепочки.
BEFORE_PIPELINE: Final = "0034_retention_deletes_the_cache"

#: Колонки, которые прикладная роль имеет право править. Объявлены ЗДЕСЬ и в
#: ревизии; расхождение двух домов и есть то, что ловит узел равенства.
#:
#: ``pipeline_id`` в список НЕ входит намеренно: перенести стадию в другую
#: воронку значило бы поменять состав ОБЕИХ, и это не правка поля.
STAGE_UPDATABLE: Final[frozenset[str]] = frozenset(
    {"name", "position", "archived_at", "updated_at"}
)

PIPELINE_UPDATABLE: Final[frozenset[str]] = frozenset(
    {"name", "position", "archived_at", "updated_at"}
)

#: Имя отложенного констрейнта. Его будут читать команды (конфликт по ИМЕНИ
#: констрейнта — приём ``custom_field_create.py:186-189``), поэтому имя
#: объявлено, а не набрано строкой в месте перехвата.
POSITION_CONSTRAINT: Final = "stage_tenant_pipeline_position_uq"

#: Набор колонок отложенной уникальности — В ТОМ ВИДЕ, КАК ЕГО ПЕЧАТАЕТ КАТАЛОГ.
#:
#: ``position`` — ключевое слово SQL (``col_name_keyword``), и
#: ``pg_get_constraintdef`` берёт его в кавычки. Замер показал это на первом же
#: прогоне: ревизия объявляет ``(tenant_id, pipeline_id, position)``, каталог
#: отвечает ``UNIQUE (tenant_id, pipeline_id, "position") DEFERRABLE``. Это и
#: есть причина читать КАТАЛОГ, а не текст ревизии: две записи одного и того же
#: различаются, и та, что в базе, — единственная действующая.
POSITION_COLUMNS: Final = '(tenant_id, pipeline_id, "position")'

#: Индексы per-tenant уникальности: имя → кусок определения, обязанный
#: присутствовать ДОСЛОВНО. Форма записи — ``POLICY_INDEXES`` ревизии ``0017``:
#: индекс без ведущего ``tenant_id`` — это другой индекс.
TENANT_LEADING_INDEXES: Final[dict[str, str]] = {
    "pipeline_tenant_id_uq": "(tenant_id, id)",
    "stage_tenant_id_uq": "(tenant_id, id)",
    "stage_tenant_id_pipeline_uq": "(tenant_id, id, pipeline_id)",
    "stage_live_name_uq": "(tenant_id, pipeline_id, lower(name))",
}

#: Три права, которые заводит этот план. Объявлены множеством, потому что их
#: читают ДВА узла — декларация и контур, — и второй список разошёлся бы с
#: первым молча.
STAGE_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {"stage:create", "stage:reorder", "stage:archive"}
)

#: Права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0035``, потому что узел
#: backfill поднимает контур до ``head``, а не до ``0035``: ревизия ``0036``
#: выдаёт ``deal:create`` и ``deal:update`` (план ``10-06``) и ``deal:move_stage``
#: (план ``10-10``) трём ролям людей, а агенту — РОВНО ``deal:move_stage``.
#: Названы здесь поимённо, чтобы узел по-прежнему пинал МНОЖЕСТВО, а не «стало
#: больше»: следующая ревизия с правами покраснит его именем права, и это его
#: назначение. Свой узел у этих прав —
#: ``test_deal_schema.py::test_the_revision_backfills_the_deal_rights_of_existing_contours``;
#: этот их не проверяет, а лишь учитывает.
HUMAN_DEAL_CAPABILITIES_OF_0036: Final[frozenset[str]] = frozenset(
    {"deal:create", "deal:update", "deal:move_stage"}
)
AGENT_DEAL_CAPABILITIES_OF_0036: Final[frozenset[str]] = frozenset({"deal:move_stage"})

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0036``: ревизия ``0037``
#: (план ``10-15``) выдаёт ``client:import`` ``admin`` и ``head`` — и ТОЛЬКО им.
#: Свой узел — ``test_import_batch_schema.py::
#: test_the_revision_backfills_the_import_right_of_existing_contours``; этот
#: лишь учитывает.
IMPORT_CAPABILITIES_OF_0037: Final[frozenset[str]] = frozenset({"client:import"})

#: Права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0037``, — по тому же
#: правилу и с тем же назначением: равенство остаётся равенством, и право,
#: появившееся молча, роняет узел ИМЕНЕМ.
#:
#: * ``client:merge`` — ревизия ``0039`` (план ``10-17``): объединение меняет
#:   ГРАФ контура, поэтому ``admin`` и ``head``, но не ``manager``;
#: * ``client:dismiss_duplicate`` — ревизия ``0040`` (план ``10-18``): отклонить
#:   пару кандидатов — суждение о ДВУХ карточках, а не о составе контура, и оно
#:   выдано ВСЕМ трём ролям людей, то есть шире ``client:merge`` намеренно.
#:
#: Свои узлы у обоих прав — ``test_client_merge.py`` и
#: ``test_duplicate_dismissal.py``; этот их лишь учитывает.
MERGE_CAPABILITIES_OF_0039: Final[frozenset[str]] = frozenset({"client:merge"})
DISMISS_CAPABILITIES_OF_0040: Final[frozenset[str]] = frozenset({"client:dismiss_duplicate"})

#: Три права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0035`` ТОЛЬКО ``admin``:
#: ревизия ``0043`` (план ``11-06``) — три шага онбординга контура. Свой узел —
#: ``test_tenant_create_command.py``; этот лишь учитывает, чтобы по-прежнему
#: пинать МНОЖЕСТВО. Строка приехала ТЕМ ЖЕ коммитом, что ревизия.
CONTOUR_CAPABILITIES_OF_0043: Final[frozenset[str]] = frozenset(
    {"tenant:create", "user:create", "pipeline:create"}
)

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0043`` ТОЛЬКО ``admin``:
#: ревизия ``0044`` (план ``11-09``) — ``contour:read``, состояние контура. Свой
#: узел — ``test_contour_journal.py``; этот лишь учитывает. Строка приехала ТЕМ ЖЕ
#: коммитом, что ревизия.
CONTOUR_READ_OF_0044: Final[frozenset[str]] = frozenset({"contour:read"})

#: Три права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0044`` ТОЛЬКО ``admin``:
#: ревизия ``0045`` (план ``12-07``, ``CONFIG_CAPABILITIES``) — ``tenant:theme``,
#: ``tenant:legal_class``, ``tenant:layer``, конфигурация контура. Свои узлы —
#: ``test_tenant_config_schema.py``, ``test_tenant_theme.py``, ``test_legal_class.py``;
#: этот лишь учитывает. Строки не было в коммите ревизии: узел медленный, и
#: красным он найден полной полосой плана ``12-19``.
CONFIG_CAPABILITIES_OF_0045: Final[frozenset[str]] = frozenset(
    {"tenant:theme", "tenant:legal_class", "tenant:layer"}
)

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0045`` ТОЛЬКО ``admin``: ревизия ``0048``
#: (план ``12.1-12``) — ``tenant:telephony``, настройка телефонии контура. Свои узлы —
#: ``test_tenant_set_telephony.py``; этот лишь учитывает. Строка приехала ТЕМ ЖЕ коммитом,
#: что ревизия: узел медленный, и полоса плана ``12-19`` уже однажды нашла его красным.
TELEPHONY_CAPABILITY_OF_0048: Final[frozenset[str]] = frozenset({"tenant:telephony"})

#: ``task:move`` — ревизия ``0055`` (план ``12.2-01``), трём ролям людей И агенту: перенос задачи
#: по этапам доски. ``task_stage:*`` — та же ревизия, ТОЛЬКО ``admin``: настройка этапов. Свои
#: узлы — ``test_upgrade_procedure.py`` и план ``12.2-02``; этот лишь учитывает.
TASK_MOVE_OF_0055: Final[frozenset[str]] = frozenset({"task:move"})
TASK_STAGE_CAPABILITIES_OF_0055: Final[frozenset[str]] = frozenset(
    {"task_stage:create", "task_stage:rename", "task_stage:reorder", "task_stage:archive"}
)

#: Коды ролей контура. Перечислены поимённо, а не «все, кроме agent»: последнее
#: молча приняло бы права у роли, которую заведут потом.
ROLE_CODES: Final[tuple[str, ...]] = ("admin", "head", "manager", "agent")

#: Таблица, у которой ``jsonb`` ЕСТЬ законно. Нужна не для сравнения, а для
#: доказательства, что читатель ``jsonb`` вообще различает: узел «ноль колонок
#: jsonb», выполненный слепым читателем, зелен на любой схеме.
JSONB_WITNESS: Final[tuple[str, str]] = ("app", "custom_field_def")


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_telephony_schema.app_conn``.

    Владельцем эти узлы доказывались бы вакуумно: суперпользователя
    ``FORCE ROW LEVEL SECURITY`` не останавливает, и «RLS держит» была бы
    зелёной со снятой политикой. Не autocommit: узлам нужен
    ``set_config(..., true)``, живущий ровно до конца транзакции.
    """
    password = f"pipe{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def two_tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта. Убирает за собой всё, что узлы в них положили."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"p-{tenant_id.hex[:12]}", "Узел воронки"),
        )
    yield pair
    for table in PIPELINE_TABLES:
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _rls_flags(conn: psycopg.Connection[TupleRow], qualified: str) -> tuple[bool, bool]:
    """``(relrowsecurity, relforcerowsecurity)`` по каталогу."""
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select c.relrowsecurity, c.relforcerowsecurity"
        "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = %s and c.relname = %s",
        (schema, table),
    ).fetchone()
    assert row is not None, f"ревизия 0035 не создала {qualified}"
    return (bool(row[0]), bool(row[1]))


def _policy(conn: psycopg.Connection[TupleRow], qualified: str) -> tuple[str | None, str | None]:
    """``(qual, with_check)`` политики ``tenant_isolation``."""
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select qual, with_check from pg_policies"
        " where schemaname = %s and tablename = %s and policyname = 'tenant_isolation'",
        (schema, table),
    ).fetchone()
    assert row is not None, f"у {qualified} нет политики tenant_isolation"
    return (row[0], row[1])


def _table_grants(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    """Табличные привилегии прикладной роли."""
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = %s and table_name = %s and grantee = %s",
            (schema, table, APP_ROLE),
        )
    }


def _updatable_columns(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    """Колонки, на которые прикладной роли выдан ``UPDATE``.

    Читается ``column_privileges``, а не ``role_table_grants``: замер на
    ``app.document_field`` показал, что КОЛОНОЧНЫЙ грант в списке табличных
    привилегий не появляется вовсе — то есть узел, читающий только его, не
    отличит «update не выдан» от «выдан четырём колонкам».
    """
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = %s and table_name = %s and grantee = %s"
            "   and privilege_type = 'UPDATE'",
            (schema, table, APP_ROLE),
        )
    }


def _jsonb_columns(conn: psycopg.Connection[TupleRow], schema: str, table: str) -> set[str]:
    """Колонки типа ``jsonb`` — по каталогу, а не по тексту ревизии."""
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = %s and table_name = %s and data_type = 'jsonb'",
            (schema, table),
        )
    }


def _triggers(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    """Непользовательские триггеры таблицы."""
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select t.tgname from pg_trigger t"
            "  join pg_class c on c.oid = t.tgrelid"
            "  join pg_namespace n on n.oid = c.relnamespace"
            " where not t.tgisinternal and n.nspname = %s and c.relname = %s",
            (schema, table),
        )
    }


def _stage_insert(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    *,
    name: str,
    position: int,
) -> uuid.UUID:
    stage_id = uuid.uuid4()
    conn.execute(
        "insert into app.stage (id, tenant_id, pipeline_id, name, position)"
        " values (%s, %s, %s, %s, %s)",
        (stage_id, tenant_id, pipeline_id, name, position),
    )
    return stage_id


def _pipeline_insert(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, name: str = "Продажи"
) -> uuid.UUID:
    pipeline_id = uuid.uuid4()
    conn.execute(
        "insert into app.pipeline (id, tenant_id, name) values (%s, %s, %s)",
        (pipeline_id, tenant_id, name),
    )
    return pipeline_id


# ---------------------------------------------------------------------------
# Форма: RLS, FORCE, политика обеими половинами
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("qualified", PIPELINE_TABLES)
def test_both_tables_carry_rls_and_force(
    owner: psycopg.Connection[TupleRow], qualified: str
) -> None:
    """RLS включена и принудительна у ОБЕИХ таблиц.

    ``FORCE`` отдельным утверждением: без него политики не действуют на
    владельца таблицы, и вся форма RLS проекта (политики выданы только
    ``corecrm_app``, владельца пропускает ``SUPERUSER``) перестаёт держаться.
    """
    enabled, forced = _rls_flags(owner, qualified)
    assert enabled is True, f"RLS на {qualified} не включена"
    assert forced is True, f"на {qualified} нет FORCE — владелец обходит политику"


@pytest.mark.parametrize("qualified", PIPELINE_TABLES)
def test_both_tables_carry_a_policy_with_using_and_with_check(
    owner: psycopg.Connection[TupleRow], qualified: str
) -> None:
    """Политика несёт ОБЕ половины предиката.

    Это утверждение о КАТАЛОГЕ, и оно нужное, но недостаточное: половину
    ``WITH CHECK`` доказывает узел подменой ниже, потому что при её отсутствии
    Postgres переиспользует ``USING`` и поведение не меняется.
    """
    using, with_check = _policy(owner, qualified)
    assert using is not None, f"политика {qualified} без USING"
    assert with_check is not None, f"политика {qualified} без WITH CHECK: USING не покрывает INSERT"
    assert "app.tenant_id" in str(using), f"предикат {qualified} не про tenant-GUC: {using}"


@pytest.mark.parametrize("qualified", PIPELINE_TABLES)
def test_both_tables_carry_the_audit_trigger(
    owner: psycopg.Connection[TupleRow], qualified: str
) -> None:
    """Без ``zz_audit`` generic-откат не нашёл бы ни одного образа.

    Команда, объявленная обратимой над таблицей без триггера, откатывается
    НИЧЕМ — и выглядит при этом исправной.
    """
    assert AUDIT_TRIGGER in _triggers(owner, qualified), (
        f"на {qualified} нет триггера аудита: обратимость команд стала бы обещанием"
    )


def test_the_with_check_half_is_proven_by_substitution(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """``WITH CHECK`` доказывается ПОДМЕНОЙ на ``with check (true)``.

    **Замер плана ``06-04``:** при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` у политики
    ``for all`` Postgres переиспользует ``USING`` как проверку вставки. Значит
    узел, который просто удаляет ``WITH CHECK``, не краснеет ничем — а зелёный
    узел, чей предмет не может сломаться, гейтом не является.

    Три половины, и все три обязательны: отказ на чужом тенанте при исправной
    политике, ПРОХОД того же запроса при подменённой (иначе первое утверждение
    доказывало бы что угодно) и возврат отказа после восстановления.

    ``finally`` несущий: узел, упавший при подменённой политике, оставил бы
    контур с открытой на запись границей тенанта всем последующим узлам сессии.
    """
    tenant_a, tenant_b = two_tenants
    pipeline_b = _pipeline_insert(owner, tenant_b)

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _stage_insert(app_conn, tenant_b, pipeline_b, name="Чужая", position=1)
    app_conn.rollback()

    substituted = False
    try:
        owner.execute("drop policy tenant_isolation on app.stage")
        owner.execute(
            f"create policy tenant_isolation on app.stage as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (true)"
        )
        substituted = True

        _set_tenant(app_conn, tenant_a)
        planted = _stage_insert(app_conn, tenant_b, pipeline_b, name="Чужая", position=1)
        app_conn.commit()
        assert planted is not None, "подмена не дала записать в чужой тенант — проба слепа"
    finally:
        app_conn.rollback()
        if substituted:
            owner.execute("drop policy tenant_isolation on app.stage")
        owner.execute(
            f"create policy tenant_isolation on app.stage as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        owner.execute("delete from app.stage where tenant_id = %s", (tenant_b,))

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _stage_insert(app_conn, tenant_b, pipeline_b, name="Чужая", position=1)
    app_conn.rollback()


def test_a_stage_of_another_tenant_is_invisible_to_the_app_role(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Первая половина рубежа (``USING``): под GUC тенанта A строк тенанта B нет.

    Пробу кладёт владелец (RLS его не держит), поэтому отдельно утверждается,
    что она В БАЗЕ ЕСТЬ: без этого узел был бы зелёным на пустой таблице.
    """
    tenant_a, tenant_b = two_tenants
    pipeline_b = _pipeline_insert(owner, tenant_b)
    _stage_insert(owner, tenant_b, pipeline_b, name="Переговоры", position=1)

    planted = owner.execute(
        "select count(*) from app.stage where tenant_id = %s", (tenant_b,)
    ).fetchone()
    assert planted is not None and int(planted[0]) == 1, "проба не легла — узел был бы вакуумным"

    _set_tenant(app_conn, tenant_a)
    try:
        visible = app_conn.execute("select count(*) from app.stage").fetchone()
        assert visible is not None
        assert int(visible[0]) == 0, "стадии тенанта B видны под GUC тенанта A"
    finally:
        app_conn.rollback()


# ---------------------------------------------------------------------------
# Права: чего прикладной роли НЕ выдано
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("qualified", PIPELINE_TABLES)
def test_the_app_role_has_no_delete(owner: psycopg.Connection[TupleRow], qualified: str) -> None:
    """``delete`` не выдан ни одной из двух таблиц — убирание есть архивация.

    Дословная копия решения ``0006``: «архивация — единственный способ убрать
    поле с поверхностей. Отсутствие права делает утверждение „определение
    переживает откат“ свойством конструкции, а не дисциплины».

    Утверждается и ПОЛОЖИТЕЛЬНАЯ сторона: ``select``/``insert`` выданы. Узел,
    знающий только про отсутствие ``delete``, зелен на таблице, у которой не
    выдано ВООБЩЕ ничего, — то есть на сломанном контуре.
    """
    grants = _table_grants(owner, qualified)
    assert "DELETE" not in grants, (
        f"прикладной роли выдан delete на {qualified}: физическое удаление стадии "
        f"осиротило бы before-образы аудита"
    )
    assert {"SELECT", "INSERT"} <= grants, (
        f"на {qualified} не выданы select/insert: {sorted(grants)}"
    )


def test_the_updatable_columns_of_the_stage_are_exactly_the_declared_ones(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``update`` сужен колонками, и множество сверяется РАВЕНСТВОМ.

    Вхождение было бы зелено и на строчном гранте, который раздаёт право на все
    восемь колонок — включая ``pipeline_id``. Перенести стадию в чужую воронку
    значило бы поменять состав ОБЕИХ, и это не правка поля.
    """
    got = _updatable_columns(owner, "app.stage")
    assert got == set(STAGE_UPDATABLE), (
        f"право update на app.stage разошлось с объявленным: {sorted(got)} против "
        f"{sorted(STAGE_UPDATABLE)}"
    )
    assert "pipeline_id" not in got, "перенос стадии в другую воронку не является правкой поля"
    assert "tenant_id" not in got, (
        "перенос строки в чужой тенант правкой поля не является тем более"
    )


def test_the_updatable_columns_of_the_pipeline_are_exactly_the_declared_ones(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """То же для воронки: колоночный грант, а не строчный."""
    got = _updatable_columns(owner, "app.pipeline")
    assert got == set(PIPELINE_UPDATABLE), (
        f"право update на app.pipeline разошлось с объявленным: {sorted(got)} против "
        f"{sorted(PIPELINE_UPDATABLE)}"
    )


# ---------------------------------------------------------------------------
# Решение 10 владельца: мешка нет
# ---------------------------------------------------------------------------


def test_the_stage_carries_no_jsonb_column(owner: psycopg.Connection[TupleRow]) -> None:
    """У ``app.stage`` НОЛЬ колонок ``jsonb`` — решение 10 владельца.

    Довод — дыра в действующем гейте, найденная замером:
    ``test_design_no_score.py`` читает ИМЕНА колонок DDL и ИМЕНА свойств
    OpenAPI, но не содержимое ``jsonb``. Значит ``metadata jsonb``, в которой
    через полгода окажется ``{"probability": 0.7}``, прошла бы оба его узла
    зелёными, и число вероятности доехало бы до экрана через поверхность,
    которую гейт считает чистой.

    Считается КАТАЛОГ, а не текст ревизии: ревизию можно переписать, не тронув
    базу; каталог врать не умеет.
    """
    assert _jsonb_columns(owner, "app", "stage") == set(), (
        "у стадии появилась колонка jsonb: свободный мешок выключает половину "
        "запрета баллов — гейт test_design_no_score.py его содержимого не читает"
    )
    assert _jsonb_columns(owner, "app", "pipeline") == set(), (
        "у воронки появилась колонка jsonb: тот же довод, тот же гейт"
    )


def test_the_jsonb_reader_is_not_blind(owner: psycopg.Connection[TupleRow]) -> None:
    """Канарейка читателя: там, где ``jsonb`` ЕСТЬ, он обязан найтись.

    Без неё «ноль колонок jsonb» зелено и у читателя, который промахнулся мимо
    имени таблицы или мимо написания типа: пустое множество не пересекается ни
    с чем. Свидетель — ``app.custom_field_def`` ревизии ``0006``, у которого
    ``options jsonb not null`` и ``default_value jsonb`` законны.
    """
    schema, table = JSONB_WITNESS
    witness = _jsonb_columns(owner, schema, table)
    assert witness, (
        f"читатель не нашёл ни одной колонки jsonb у {schema}.{table}, где они есть: "
        f"утверждение «у стадии их ноль» было бы вакуумным"
    )
    columns = owner.execute(
        "select count(*) from information_schema.columns"
        " where table_schema = 'app' and table_name = 'stage'"
    ).fetchone()
    assert columns is not None and int(columns[0]) > 0, (
        "у app.stage ноль колонок вообще: читатель смотрит не туда"
    )


# ---------------------------------------------------------------------------
# Порядок: объявление отложенности и per-tenant уникальности
# ---------------------------------------------------------------------------


def test_the_position_constraint_is_deferrable_but_immediate_by_default(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``deferrable initially immediate``, и ВТОРАЯ половина — решение.

    ``initially deferred`` отложил бы проверку у ВСЕХ писателей, включая тех,
    кому она нужна сразу: нарушение всплывало бы на ``COMMIT``, далеко от
    оператора, который его сделал. Откладывает проверку только тот, кто попросил
    явным ``set constraints … deferred`` внутри своей транзакции.

    Что именно означают обе половины на поведении — замерено в
    ``test_pipeline_order.py``; здесь читается объявление.
    """
    row = owner.execute(
        "select condeferrable, condeferred, contype from pg_constraint where conname = %s",
        (POSITION_CONSTRAINT,),
    ).fetchone()
    assert row is not None, (
        f"констрейнта {POSITION_CONSTRAINT} нет: уникальным ИНДЕКСОМ отложенность "
        f"невыразима — откладывать можно только констрейнт"
    )
    assert bool(row[0]) is True, "уникальность позиции не отложенная — обмен соседних сломается"
    assert bool(row[1]) is False, (
        "уникальность позиции initially deferred: проверка отложена у ВСЕХ писателей, "
        "и нарушение всплывёт на COMMIT далеко от своего оператора"
    )
    assert str(row[2]) == "u", f"{POSITION_CONSTRAINT} не уникальность, а {row[2]!r}"


def test_the_position_constraint_leads_with_the_tenant(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Уникальность позиции — per-tenant И per-pipeline, ``tenant_id`` первым."""
    row = owner.execute(
        "select pg_get_constraintdef(oid) from pg_constraint where conname = %s",
        (POSITION_CONSTRAINT,),
    ).fetchone()
    assert row is not None
    definition = str(row[0])
    assert POSITION_COLUMNS in definition, (
        f"уникальность позиции объявлена не тем набором колонок: {definition}"
    )
    assert "DEFERRABLE" in definition.upper(), definition


@pytest.mark.parametrize("name", sorted(TENANT_LEADING_INDEXES))
def test_the_uniqueness_is_per_tenant(owner: psycopg.Connection[TupleRow], name: str) -> None:
    """Все уникальности ведут ``tenant_id``.

    Глобальная уникальность была бы каналом утечки факта существования чужой
    записи: ошибки целостности RLS не подавляет (``STACK.md §6``), и «такое имя
    занято» сообщило бы соседу, что у кого-то оно есть.
    """
    row = owner.execute(
        "select indexdef from pg_indexes where schemaname = 'app' and indexname = %s",
        (name,),
    ).fetchone()
    assert row is not None, f"ревизия 0035 не создала индекс {name}"
    definition = str(row[0])
    assert TENANT_LEADING_INDEXES[name] in definition, (
        f"индекс {name} потерял «{TENANT_LEADING_INDEXES[name]}»: {definition}"
    )
    assert "UNIQUE" in definition.upper(), f"{name} перестал быть уникальным: {definition}"


def test_the_live_name_is_unique_among_the_living_only(
    app_conn: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Два живых одинаковых имени — отказ; архивированное имя освобождается.

    **Уникальность имени среди живых — решение с доводом, а не аккуратность.**
    ``10-UI-SPEC § Экран 36`` требует доступных имён кнопок «Поднять стадию
    „{Переговоры}“»: три одинаково названные стадии дают три неразличимые
    кнопки, а меню «Перенести на стадию» — три неразличимых пункта. HubSpot
    одинаковые ``label`` разрешает и разводит их алфавитом — то есть не решает
    эту задачу вовсе.

    Обе половины обязательны: без второй узел был бы зелён и у схемы, где имя
    занято НАВСЕГДА, и убранная стадия не дала бы завести новую со своим именем.
    """
    tenant_a, _ = two_tenants
    _set_tenant(app_conn, tenant_a)
    try:
        pipeline_id = _pipeline_insert(app_conn, tenant_a)
        _stage_insert(app_conn, tenant_a, pipeline_id, name="Переговоры", position=1)
        with pytest.raises(psycopg.errors.UniqueViolation):
            _stage_insert(app_conn, tenant_a, pipeline_id, name="переГоворы", position=2)
    finally:
        app_conn.rollback()

    _set_tenant(app_conn, tenant_a)
    try:
        pipeline_id = _pipeline_insert(app_conn, tenant_a)
        archived = _stage_insert(app_conn, tenant_a, pipeline_id, name="Переговоры", position=1)
        app_conn.execute("update app.stage set archived_at = now() where id = %s", (archived,))
        _stage_insert(app_conn, tenant_a, pipeline_id, name="Переговоры", position=2)
        alive = app_conn.execute(
            "select count(*) from app.stage where archived_at is null"
        ).fetchone()
        assert alive is not None and int(alive[0]) == 1, (
            "архивированная стадия не освободила имя — «убрать и завести заново» "
            "перестало быть возможным"
        )
    finally:
        app_conn.rollback()


def test_a_stage_cannot_point_at_a_pipeline_of_another_tenant(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Композитный внешний ключ: воронка стадии — воронка ТОГО ЖЕ тенанта.

    Ключ композитный, а не по одному ``pipeline_id``: последний допустил бы
    строку, у которой ``tenant_id`` свой, а воронка чужая, — и RLS такую строку
    ПОКАЗАЛА БЫ, потому что предикат смотрит на ``tenant_id``.

    Проба идёт ВЛАДЕЛЬЦЕМ намеренно: под прикладной ролью эту строку не
    пропустила бы политика, и узел мерил бы RLS вместо ключа.
    """
    tenant_a, tenant_b = two_tenants
    pipeline_b = _pipeline_insert(owner, tenant_b)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _stage_insert(owner, tenant_a, pipeline_b, name="Чужая воронка", position=1)


# ---------------------------------------------------------------------------
# Откат: ревизия, оставляющая объект, откатом не является
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_the_revision_rolls_back_to_the_state_of_0034(migrated_db: str) -> None:
    """Контур, откатанный до ``0034``, — контур, где воронки не существует.

    Проверяется ЗАПРОСОМ к каталогу, а не отсутствием исключения на
    ``downgrade``: ревизия, чей ``downgrade`` оставляет таблицу, политику или
    право, объявляет откат существующим и им не является.

    Все утверждения стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_PIPELINE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled_tables = {
                f"{row[0]}.{row[1]}"
                for row in connection.execute(
                    "select n.nspname, c.relname from pg_class c"
                    "  join pg_namespace n on n.oid = c.relnamespace"
                    " where c.relkind = 'r' and n.nspname = 'app'"
                    "   and c.relname in ('pipeline', 'stage')"
                )
            }
            rolled_grants = {
                f"{row[0]}.{row[1]}"
                for row in connection.execute(
                    "select table_schema, table_name from information_schema.role_table_grants"
                    " where grantee = %s and table_name in ('pipeline', 'stage')",
                    (APP_ROLE,),
                )
            }
            rolled_constraint = connection.execute(
                "select count(*) from pg_constraint where conname = %s", (POSITION_CONSTRAINT,)
            ).fetchone()
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_tables == set(), f"откат 0035 оставил таблицы: {sorted(rolled_tables)}"
    assert rolled_grants == set(), f"откат 0035 оставил права: {sorted(rolled_grants)}"
    assert rolled_constraint is not None and int(rolled_constraint[0]) == 0, (
        "откат 0035 оставил констрейнт уникальности позиции"
    )

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = {
            f"{row[0]}.{row[1]}"
            for row in connection.execute(
                "select n.nspname, c.relname from pg_class c"
                "  join pg_namespace n on n.oid = c.relnamespace"
                " where c.relkind = 'r' and n.nspname = 'app'"
                "   and c.relname in ('pipeline', 'stage')"
            )
        }
    assert restored == {"app.pipeline", "app.stage"}, (
        f"повторный upgrade не вернул обе таблицы: {sorted(restored)}"
    )


# ---------------------------------------------------------------------------
# Права трёх команд: ВТОРАЯ половина — та, что доезжает до заведённых контуров
# ---------------------------------------------------------------------------


def _capabilities_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, code: str
) -> set[str]:
    """Права роли ``code`` у тенанта — прочитанные из ``app.role_capability``."""
    return {
        str(row[0])
        for row in conn.execute(
            "select rc.capability"
            "  from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = %s",
            (tenant_id, code),
        )
    }


def _a_contour_before_the_pipeline(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0034``: четыре роли и ни одного ``stage:*``.

    Именно такой контур и есть предмет backfill'а: новые тенанты берут права из
    ``DEFAULT_ROLES``, а существующим их не выдал бы никто. Роли и права
    вставляются РУКАМИ, а не сидом: сид читает ``DEFAULT_ROLES``, то есть уже
    исправленный код, — и узел проверял бы код вместо миграции (форма
    ``test_migrations._a_contour_without_the_phase6_rights``).
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур до воронки"),
    )
    for code, display, marker in (
        ("admin", "Админ", "custom_field:create"),
        ("head", "Руководитель", "user:read"),
        ("manager", "Менеджер", "client:read"),
        ("agent", "Автономный агент", "agent_run:record"),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        conn.execute(
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (tenant_id, role_id, marker),
        )
    return tenant_id


@pytest.mark.slow
def test_the_revision_backfills_the_stage_rights_of_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0035`` довыдаёт три права УЖЕ ЗАВЕДЁННЫМ тенантам — и снимает откатом.

    **Права — ДАННЫЕ и КОД одновременно (Pitfall 8), и половины проверяются
    порознь.** ``app/defaults.py`` отвечает за НОВЫХ тенантов (онбординг и сид
    читают ``DEFAULT_ROLES``) и за актора ПРОЦЕССА, который строит набор из
    кода; эта ревизия — за тех, кто уже заведён: сид у них отработал, роли
    созданы, и декларация до них не доедет никогда.

    Узел на декларации живёт в ``tests/boundary/test_capability_completeness.py``
    и ЭТОТ его не дублирует: там читается код, здесь — ``app.role_capability``
    поднятой базы.

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.

    **Цепочка идёт до ``head``, и с ревизии ``0036`` (планы ``10-06``, ``10-10``)
    ``head`` выдаёт больше, чем ``0035``.** Ожидание продвинуто, а не ослаблено:
    права ``deal:*`` перечислены поимённо в
    :data:`HUMAN_DEAL_CAPABILITIES_OF_0036` и
    :data:`AGENT_DEAL_CAPABILITIES_OF_0036`, права ``client:*`` — в
    :data:`IMPORT_CAPABILITIES_OF_0037`, :data:`MERGE_CAPABILITIES_OF_0039` и
    :data:`DISMISS_CAPABILITIES_OF_0040`, права онбординга контура — в
    :data:`CONTOUR_CAPABILITIES_OF_0043` и :data:`CONTOUR_READ_OF_0044`, права
    конфигурации контура — в :data:`CONFIG_CAPABILITIES_OF_0045`, и лишнее
    право по-прежнему роняет узел
    ИМЕНЕМ. Откат до ``BEFORE_PIPELINE`` снимает всё разом — это и проверяется
    ``rolled``.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_PIPELINE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_before_the_pipeline(connection)
            before = {code: _capabilities_of(connection, tenant_id, code) for code in ROLE_CODES}
        command.upgrade(cfg, "head")
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {code: _capabilities_of(connection, tenant_id, code) for code in ROLE_CODES}
        command.downgrade(cfg, BEFORE_PIPELINE)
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
    assert not (STAGE_CAPABILITIES & before["admin"]), (
        f"контур собран не в состоянии «до 0035»: {sorted(before['admin'])}"
    )
    assert after["admin"] == (
        before["admin"]
        | STAGE_CAPABILITIES
        | HUMAN_DEAL_CAPABILITIES_OF_0036
        | IMPORT_CAPABILITIES_OF_0037
        | MERGE_CAPABILITIES_OF_0039
        | DISMISS_CAPABILITIES_OF_0040
        | CONTOUR_CAPABILITIES_OF_0043
        | CONTOUR_READ_OF_0044
        | CONFIG_CAPABILITIES_OF_0045
        | TELEPHONY_CAPABILITY_OF_0048
        | TASK_MOVE_OF_0055
        | TASK_STAGE_CAPABILITIES_OF_0055
    ), f"ревизия 0035 (плюс 0036-0055 до head) не довыдала админу: {sorted(after['admin'])}"
    assert after["head"] == (
        before["head"]
        | HUMAN_DEAL_CAPABILITIES_OF_0036
        | IMPORT_CAPABILITIES_OF_0037
        | MERGE_CAPABILITIES_OF_0039
        | DISMISS_CAPABILITIES_OF_0040
        | TASK_MOVE_OF_0055
    ), (
        f"ревизия 0035 выдала head лишнее: {sorted(after['head'] - before['head'])}. "
        f"Три права стадий — админские; сверх них до head приезжают deal:* ревизии 0036 "
        f"(планы 10-06, 10-10), client:import ревизии 0037 (план 10-15), client:merge "
        f"ревизии 0039 (план 10-17) и client:dismiss_duplicate ревизии 0040 (план 10-18)"
    )
    assert after["manager"] == (
        before["manager"]
        | HUMAN_DEAL_CAPABILITIES_OF_0036
        | DISMISS_CAPABILITIES_OF_0040
        | TASK_MOVE_OF_0055
    ), (
        f"ревизия 0035 выдала manager лишнее: {sorted(after['manager'] - before['manager'])}. "
        f"Три права стадий — админские; сверх них до head приезжают deal:* ревизии 0036 "
        f"(планы 10-06, 10-10) и client:dismiss_duplicate ревизии 0040 (план 10-18) — "
        f"а client:import и client:merge менеджеру не положены"
    )
    assert after["agent"] == (
        before["agent"] | AGENT_DEAL_CAPABILITIES_OF_0036 | TASK_MOVE_OF_0055
    ), (
        f"ревизия 0035 выдала агенту лишнее: {sorted(after['agent'] - before['agent'])}. "
        f"Агент не заводит себе инструменты; сверх этого до head приезжает ровно "
        f"deal:move_stage ревизии 0036 (план 10-10)"
    )
    assert rolled["admin"] == before["admin"], (
        f"откат 0035 не снял права стадий: {sorted(rolled['admin'] - before['admin'])}. "
        f"Ревизия, чей downgrade оставляет право, объявляет откат существующим и им не является"
    )


def test_the_agent_carries_none_of_the_three_by_declaration() -> None:
    """Ни одно из трёх прав не выдано агенту — и это НЕ осторожность.

    Довод дословный (``custom_field_create.py:8-12``): «агент не заводит себе
    инструменты… в фазе 5 это же ограничение не даст промпт-инжекшну „заведи
    поле и запиши туда“ стать путём обхода валидации». Стадия — та же
    поверхность: агент, умеющий завести стадию, умеет обойти любую проверку
    состава воронки.

    Узел читает ДЕКЛАРАЦИЮ и идёт без базы. Вторую половину — что права не
    доехали до агента и через ревизию — утверждает backfill-узел выше.
    """
    for role in (Role.AGENT, Role.HEAD, Role.MANAGER):
        granted = {str(item) for item in capabilities_of(role)}
        assert not (STAGE_CAPABILITIES & granted), (
            f"роль {role} получила права стадий: {sorted(STAGE_CAPABILITIES & granted)}"
        )
    admin = {str(item) for item in capabilities_of(Role.ADMIN)}
    assert STAGE_CAPABILITIES <= admin, (
        f"админ не получил права стадий: {sorted(STAGE_CAPABILITIES - admin)}"
    )
