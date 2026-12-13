"""Кандидаты-дубли и отклонение пары (``CLIENT-07``, ``DATA-04``).

Файл держит ТРИ предмета, разделённых заголовками, а не файлами, потому что они
делят одну ревизию, одну таблицу и один запрос: отклонение пары (``-k dismiss``),
очередь кандидатов (``-k candidates``) и поверхность чтения (``-k api``).

ЧТО ИМЕННО ЛОВЯТ УЗЛЫ ФОРМЫ, ПО ОДНОМУ СИМПТОМУ НА УЗЕЛ
--------------------------------------------------------

* **Пара не нормализована.** «A и B» и «B и A» — две разные строки, и
  отклонённая пара вернулась бы в очередь при следующем проходе с другим
  порядком сторон. Нормализация живёт в SQL (``least``/``greatest``), а
  ``CHECK`` делает ненормализованную строку невыразимой ЛЮБЫМ писателем.
* **Уникальность объявлена не на той паре.** Без частичного предиката
  ``where revoked_at is null`` снятое отклонение навсегда заняло бы слот пары:
  отклонить её второй раз было бы нечем.
* **``delete`` выдали заодно.** Снятие отклонения — это ОТКАТ команды, а не
  удаление строки. Узел стоит НА ОТРИЦАНИЕ: план, которому понадобится удалять
  отклонения, обязан встретить требование, а не пустое место.
* **Право выдали одной половиной.** Правка ``DEFAULT_ROLES`` без ревизии
  оставляет без права заведённые контуры, ревизия без декларации — свежие, и НИ
  ОДИН интеграционный узел этого не видит: они строят актора руками (Pitfall 8).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from alembic import command
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.api.app import create_app
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.commands import load_all
from corecrm.app.commands.base import COMMAND_REGISTRY, Reversibility
from corecrm.app.commands.client_merge import SAME_CARD
from corecrm.app.commands.client_not_duplicate import (
    ALREADY_DISMISSED,
    DISMISSAL_TABLE,
    ClientNotDuplicate,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.queries import duplicates as queries
from corecrm.app.queries.duplicates import (
    CROSS_IDENTITY_REASON,
    NAME_REASON,
    REASON_LABELS,
    DuplicateCandidate,
    DuplicateSide,
    MatchReason,
    duplicate_candidates,
)
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.access import Role, capability
from tests.boundary.test_design_no_score import _forbidden_names
from tests.conftest import APP_ROLE
from tests.integration import test_agent_shadow, test_auth, test_bus
from tests.integration import test_import_commands as import_helpers

pytestmark = [pytest.mark.db]

#: Таблица отклонений — предмет узлов формы.
DISMISSAL: Final = "app.duplicate_dismissal"

#: Имена констрейнтов и индекса — здесь и в ревизии. Расхождение двух домов и
#: есть то, что ловят узлы ниже.
PAIR_CK: Final = "duplicate_dismissal_pair_ck"
PAIR_UQ: Final = "duplicate_dismissal_pair_uq"
LEFT_FK: Final = "duplicate_dismissal_left_same_tenant_fk"
RIGHT_FK: Final = "duplicate_dismissal_right_same_tenant_fk"

#: Ревизия, стоящая ПЕРЕД ``0040``. Узел отката откатывается ровно до неё.
BEFORE_DISMISSAL: Final = "0039_client_merge"

#: Право отклонения. ШИРЕ, чем ``client:merge``: отметить пару неверной вправе
#: тот, кто её видит (состояние 5 Экрана 38).
DISMISS_CAPABILITY: Final = "client:dismiss_duplicate"

#: Роли, получающие право, — ВСЕ три роли людей.
DISMISS_ROLES: Final[tuple[Role, ...]] = (Role.ADMIN, Role.HEAD, Role.MANAGER)

#: Колонки таблицы: обе стороны, автор, действие, отметка снятия и момент.
DISMISSAL_COLUMNS: Final[tuple[str, ...]] = (
    "id",
    "tenant_id",
    "left_id",
    "right_id",
    "dismissed_by",
    "action_id",
    "revoked_at",
    "created_at",
)

#: Таблицы, которые узлы этого файла заполняют, — в порядке чистки.
CLEANUP_TABLES: Final[tuple[str, ...]] = (
    DISMISSAL,
    "public.identity",
    "public.contact",
    "public.client",
    "app.app_user",
)


Contour = test_auth.Contour
ORIGIN = test_bus.ORIGIN
client = test_auth.client
contour = test_auth.contour
app_role_url = test_auth.app_role_url
domain = test_bus.domain
login = test_auth.login
owner = test_bus.owner
seed_client = test_bus.seed_client
send = test_bus.send
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
store_root = import_helpers.store_root


@pytest.fixture
def tenant_id(owner: psycopg.Connection[TupleRow]) -> Iterator[uuid.UUID]:
    """Свежий тенант. Убирает за собой всё, что узлы в нём положили."""
    ident = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (ident, f"d-{ident.hex[:12]}", "Узел кандидатов"),
    )
    yield ident
    for table in CLEANUP_TABLES:
        owner.execute(f"delete from {table} where tenant_id = %s", (ident,))
    owner.execute("delete from app.tenant where id = %s", (ident,))


def client_of(
    conn: psycopg.Connection[TupleRow], tenant: uuid.UUID, *, name: str = "Ветропарк"
) -> uuid.UUID:
    """Карточка клиента вместе с ответственным, которого требует ключ."""
    user_id, client_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant, f"u-{user_id.hex[:12]}@example.test", "Менеджер"),
    )
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant, f"ООО «{name}»", name, user_id),
    )
    return client_id


def _columns(conn: psycopg.Connection[TupleRow], qualified: str) -> dict[str, str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select column_name, data_type from information_schema.columns"
            " where table_schema = %s and table_name = %s",
            (schema, table),
        )
    }


def _constraints(conn: psycopg.Connection[TupleRow], qualified: str) -> dict[str, str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select con.conname, pg_get_constraintdef(con.oid)"
            "  from pg_constraint as con"
            "  join pg_class as c on c.oid = con.conrelid"
            "  join pg_namespace as n on n.oid = c.relnamespace"
            " where n.nspname = %s and c.relname = %s",
            (schema, table),
        )
    }


def _indexes(conn: psycopg.Connection[TupleRow], qualified: str) -> dict[str, str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes where schemaname = %s and tablename = %s",
            (schema, table),
        )
    }


def _table_grants(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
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


def _policies(conn: psycopg.Connection[TupleRow], qualified: str) -> dict[str, tuple[Any, Any]]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0]): (row[1], row[2])
        for row in conn.execute(
            "select policyname, qual, with_check from pg_policies"
            " where schemaname = %s and tablename = %s",
            (schema, table),
        )
    }


def _triggers(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select t.tgname from pg_trigger as t"
            "  join pg_class as c on c.oid = t.tgrelid"
            "  join pg_namespace as n on n.oid = c.relnamespace"
            " where not t.tgisinternal and n.nspname = %s and c.relname = %s",
            (schema, table),
        )
    }


def dismissals_of(
    conn: psycopg.Connection[TupleRow], tenant: uuid.UUID
) -> list[tuple[uuid.UUID, uuid.UUID, Any]]:
    """Строки отклонений тенанта: пара и отметка снятия."""
    return [
        (uuid.UUID(str(row[0])), uuid.UUID(str(row[1])), row[2])
        for row in conn.execute(
            f"select left_id, right_id, revoked_at from {DISMISSAL}"
            " where tenant_id = %s order by created_at",
            (tenant,),
        )
    ]


async def dismiss(
    http: AsyncClient, left_id: uuid.UUID, right_id: uuid.UUID, *, key: str | None = None
) -> Any:
    """Отклонить пару через единственный путь записи — шину команд."""
    return await send(
        http,
        "client.not_duplicate",
        {"left_id": str(left_id), "right_id": str(right_id)},
        key=key or f"dismiss-{uuid.uuid4()}",
    )


def seed_sibling(
    conn: psycopg.Connection[TupleRow], contour: Contour, *, name: str = "Ветропарк Инжиниринг"
) -> uuid.UUID:
    """Вторая карточка контура — МИМО шины, ответственный ТОТ ЖЕ.

    Ответственный — ``contour.admin``, а не свежая учётка, и это не косметика:
    политика видимости (ревизия ``0005``) ОГРАНИЧИТЕЛЬНАЯ, и карточка чужого
    ответственного невидима админу без ``record_grant`` — узел краснел бы
    ВИДИМОСТЬЮ, а не предметом (замер плана ``10-17``, ``seed_absorbable``).

    ``inn`` пустой: ``client_tenant_inn_uq`` уникален per-tenant.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, contour.admin.user_id),
    )
    return client_id


# ---------------------------------------------------------------------------
# Форма схемы: ревизия 0040
# ---------------------------------------------------------------------------


def test_the_dismissal_table_names_both_sides_and_its_author(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Таблица несёт пару, автора, действие и отметку снятия.

    ``action_id`` — bigint БЕЗ внешнего ключа, форма ``app.triage_item
    .resolved_action_id`` (ревизия ``0013``): журнал переживает запись, которую
    описывает (D-15). Без него компенсация не находит СВОЮ строку: у карточки
    отклонений может быть много, а ``RevertTarget`` называет ровно действие.
    """
    columns = _columns(owner, DISMISSAL)
    missing = [name for name in DISMISSAL_COLUMNS if name not in columns]
    assert not missing, f"ревизия 0040 не завела колонки отклонения: {missing}"
    assert columns["action_id"] == "bigint"
    assert columns["revoked_at"] == "timestamp with time zone"


def test_the_dismissal_binds_both_sides_to_a_card_of_the_same_tenant(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Обе ссылки КОМПОЗИТНЫЕ: отклонить пару с карточкой чужого тенанта невыразимо.

    Ссылка по одному ``left_id`` допустила бы строку, называющую карточку
    другого тенанта, — и RLS её бы не отфильтровала: предикат смотрит на
    ``tenant_id`` СТРОКИ, а не на то, куда она ссылается (довод ревизии
    ``0003`` дословно).
    """
    constraints = _constraints(owner, DISMISSAL)
    for name, column in ((LEFT_FK, "left_id"), (RIGHT_FK, "right_id")):
        definition = constraints.get(name)
        assert definition is not None, f"ссылки {name} нет"
        flat = definition.replace(" ", "")
        assert f"(tenant_id,{column})" in flat, definition
        assert "REFERENCESclient(tenant_id,id)" in flat, (
            f"{name} ведёт не на пару (tenant_id, id) карточки: {definition}"
        )


def test_the_dismissed_pair_cannot_be_stored_unnormalised(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
) -> None:
    """Ненормализованная пара отвергается БАЗОЙ, а не обработчиком.

    Нормализацию делает SQL команды (``least``/``greatest``), но ``CHECK``
    существует затем, чтобы ВТОРОЙ писатель — сид, будущая команда, ручная
    правка — не мог положить «B и A» рядом с «A и B». Две такие строки означают
    пару, вернувшуюся в очередь после отклонения, и заметить это можно было бы
    только сверкой с базой руками.

    **Проба идёт ПОД ВЛАДЕЛЬЦЕМ, и это замер, а не удобство** (дословный довод
    ``test_client_merge.test_schema_refuses_a_half_filled_mark``): под
    прикладной ролью ограничительная политика видимости отсекла бы карточку, у
    которой актор не ответственный, и ``CHECK`` не вычислялся бы вовсе. Предмет
    здесь — ``CHECK``, а он применяется и к владельцу.
    """
    assert PAIR_CK in _constraints(owner, DISMISSAL), f"{PAIR_CK} не заведён"
    first = client_of(owner, tenant_id, name="Ветропарк")
    second = client_of(owner, tenant_id, name="Ветропарк Инжиниринг")
    author = uuid.UUID(
        str(
            owner.execute(
                "select id from app.app_user where tenant_id = %s limit 1", (tenant_id,)
            ).fetchone()[0]  # type: ignore[index]
        )
    )
    low, high = sorted((first, second), key=str)
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            f"insert into {DISMISSAL} (id, tenant_id, left_id, right_id, dismissed_by, action_id)"
            " values (%s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), tenant_id, high, low, author, 1),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            f"insert into {DISMISSAL} (id, tenant_id, left_id, right_id, dismissed_by, action_id)"
            " values (%s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), tenant_id, low, low, author, 1),
        )


def test_the_dismissal_is_unique_per_pair_only_while_it_stands(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Уникальность пары ЧАСТИЧНАЯ: снятое отклонение слот не держит.

    Полный уникальный индекс навсегда занял бы пару первой же строкой: отклонить
    её второй раз после отката было бы нечем, и «Это разные» перестало бы быть
    командой, которую можно повторить.
    """
    definition = _indexes(owner, DISMISSAL).get(PAIR_UQ)
    assert definition is not None, f"индекса {PAIR_UQ} нет"
    flat = definition.replace(" ", "")
    assert "UNIQUE" in definition, definition
    assert "(tenant_id,left_id,right_id)" in flat, definition
    assert "WHERE(revoked_atISNULL)" in flat, (
        f"индекс не частичный: {definition}. Снятое отклонение держало бы слот "
        f"пары вечно, и повторное «Это разные» упало бы констрейнтом"
    )


def test_the_dismissal_is_isolated_and_audited(owner: psycopg.Connection[TupleRow]) -> None:
    """RLS, ``FORCE``, политика с ОБЕИМИ половинами и триггер аудита.

    Порядок внутри ревизии фиксирован (таблица → индексы → enable → force →
    политика → гранты → триггер), и проверяется здесь РЕЗУЛЬТАТ, а не текст.
    """
    row = owner.execute(
        "select c.relrowsecurity, c.relforcerowsecurity from pg_class as c"
        "  join pg_namespace as n on n.oid = c.relnamespace"
        " where n.nspname = 'app' and c.relname = 'duplicate_dismissal'"
    ).fetchone()
    assert row is not None, f"таблицы {DISMISSAL} нет вовсе"
    assert row[0] is True, "row level security не включён"
    assert row[1] is True, "FORCE row level security не включён"

    policies = _policies(owner, DISMISSAL)
    assert "tenant_isolation" in policies, f"политики изоляции нет: {sorted(policies)}"
    using, with_check = policies["tenant_isolation"]
    assert using is not None and with_check is not None, (
        "политика без WITH CHECK: INSERT чужого тенанта прошёл бы проверку USING "
        "по переиспользованию, а подмена на with check (true) не покраснела бы"
    )
    assert AUDIT_TRIGGER in _triggers(owner, DISMISSAL), (
        f"триггера {AUDIT_TRIGGER} нет: без before-образа компенсация «снять "
        f"отклонение» не откатывается обратным диффом, и «откатить откат» не "
        f"существует как операция"
    )


AUDIT_TRIGGER: Final = "zz_audit"


def test_the_dismissal_grants_no_delete_and_exactly_one_updatable_column(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``select, insert`` — и ни одного ``delete``; ``update`` ровно на ``revoked_at``.

    **Узел НА ОТРИЦАНИЕ.** Снятие отклонения — это ОТКАТ команды, а не удаление
    строки: строка отклонения остаётся навсегда, потому что «эти две карточки
    разные» — решение человека, и его история так же бессрочна, как история
    любого другого действия. План, которому понадобится удалять отклонения,
    обязан встретить требование, а не пустое место.

    ``update`` сужен КОЛОНКОЙ (приём ``0030``/``0031``/``0035``): писатель у неё
    ровно один — компенсация ``client.not_duplicate``, и право, выданное
    таблично, читалось бы как разрешение переписать пару.

    **Табличных прав ДВА, а не три, и это ЗАМЕР, а не описка.** Первая редакция
    узла ждала ``UPDATE`` и среди табличных — и покраснела на ВЕРНОЙ схеме:
    ``information_schema.role_table_grants`` колоночный грант не показывает
    вовсе (тот же факт, которым ``action_revert._COLUMN_PRIVILEGE_SQL``
    объясняет, почему ``has_table_privilege(…, 'update')`` отвечает ``false``).
    Значит узел на РАВЕНСТВЕ двух множеств сильнее, чем казалось: он краснеет и
    на выданном ``delete``, и на расширении колоночного гранта до табличного.
    """
    grants = _table_grants(owner, DISMISSAL)
    assert grants == {"SELECT", "INSERT"}, (
        f"табличные права на {DISMISSAL} разошлись с объявленными: {sorted(grants)}. "
        f"delete не выдан намеренно — снятие отклонения есть ОТКАТ команды; "
        f"табличного update нет по той же причине — колоночный грант в этом "
        f"каталоге не виден, и его появление здесь означает расширение права"
    )
    assert _updatable_columns(owner, DISMISSAL) == {"revoked_at"}, (
        f"право update шире одной колонки: {sorted(_updatable_columns(owner, DISMISSAL))}. "
        f"Колоночный грант — единственная форма, при которой «снять отклонение» "
        f"не означает «переписать пару»"
    )


@pytest.mark.slow
def test_the_downgrade_leaves_no_dismissal_behind(migrated_db: str) -> None:
    """Откат ревизии ``0040`` снимает и таблицу, и право у всех трёх ролей.

    Ревизия, чей ``downgrade`` оставляет право или таблицу, объявляет откат
    существующим и им не является: контур, откатанный до ``0039``, обязан стать
    контуром, в котором отклонения пары не существует ВОВСЕ.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_DISMISSAL)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "select table_name from information_schema.tables"
                    " where table_schema = 'app' and table_name = 'duplicate_dismissal'"
                )
            }
            still_granted = {
                str(row[0])
                for row in connection.execute(
                    "select distinct capability from app.role_capability where capability = %s",
                    (DISMISS_CAPABILITY,),
                )
            }
    finally:
        command.upgrade(cfg, "head")

    assert not tables, "откат оставил таблицу отклонений"
    assert not still_granted, (
        f"откат оставил право {DISMISS_CAPABILITY}. Право без своей команды через "
        f"фазу становится правом «на всякий случай»"
    )
    assert schema_revision(migrated_db) == schema_head()


# ---------------------------------------------------------------------------
# Команда `client.not_duplicate`
# ---------------------------------------------------------------------------


def test_the_dismissal_is_a_command_and_not_a_flag() -> None:
    """«Это разные» объявлено КОМАНДОЙ: аудит, откат, ключ идемпотентности.

    Отдельной механики «скрыть» не заводится (``P10-20``, ``AUDIT-09``): пометка,
    не ставшая записью, не аудируется и не откатывается, а очередь, которая
    никогда не пустеет, очередью не является.

    Поверхности агента нет вовсе, и довод сильнее декоративности: агент,
    умеющий объявить две карточки разными, тихо гасит очередь, которую человек
    больше не увидит, — а «отклонено» выглядит как «дублей нет».
    """
    load_all()
    declared = COMMAND_REGISTRY["client.not_duplicate"]
    assert declared.Meta.surfaces == frozenset({"api"}), (
        f"у client.not_duplicate появилась поверхность агента: {sorted(declared.Meta.surfaces)}"
    )
    assert declared.Meta.capability == DISMISS_CAPABILITY
    assert declared.Meta.idempotency == "required"
    assert declared.Meta.subject.kind == "client"
    assert declared.Meta.subject.field == "left_id"
    assert declared.Meta.reversibility is Reversibility.COMPENSATABLE
    assert ClientNotDuplicate.Meta.name == "client.not_duplicate"
    assert DISMISSAL_TABLE == DISMISSAL


def test_the_dismissal_capability_arrives_by_both_halves(
    domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Право выдано ДЕКЛАРАЦИЕЙ и ревизией — половины проверяются порознь.

    **И оно ШИРЕ, чем ``client:merge``.** Состояние 5 Экрана 38 говорит прямо:
    «„Объединить“ отсутствует, „Это разные“ остаётся: отметить пару неверной
    вправе тот, кто её видит». Объединение меняет ГРАФ контура и потому
    админское; отклонение не меняет НИЧЕГО в домене клиента — оно снимает пару
    с очереди, и цена ошибки измеряется одной строкой, которую видно в журнале
    и можно откатить.

    Правка одной половины без другой оставляет дыру ровно с одной стороны и НЕ
    краснеет на узлах, строящих актора руками (Pitfall 8 фазы 6).
    """
    dismiss_capability = capability(DISMISS_CAPABILITY)
    for role in DISMISS_ROLES:
        assert dismiss_capability in capabilities_of(role), (
            f"декларация: роль {role} не получает {DISMISS_CAPABILITY} — свежий "
            f"контур ответит Forbidden"
        )
    assert dismiss_capability not in capabilities_of(Role.AGENT), (
        "агент получил право отклонять пары, а поверхности agent у команды нет "
        "вовсе — декоративное право хуже отсутствующего"
    )
    assert capability("client:merge") not in capabilities_of(Role.MANAGER), (
        "узел холост: если менеджер получил и client:merge, различие прав «шире» "
        "и «уже» перестало существовать"
    )
    granted = {
        str(row[0])
        for row in owner.execute(
            "select rc.capability from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = any(%s)",
            (domain.tenant_id, ["admin", "head", "manager"]),
        )
    }
    assert DISMISS_CAPABILITY in granted, (
        f"контур: права {DISMISS_CAPABILITY} нет в app.role_capability — вторая "
        f"половина (ревизия 0040) до заведённых тенантов не доехала"
    )


@pytest.mark.slow
async def test_the_dismissal_writes_one_row_and_one_feed_row(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Отклонение — ЗАПИСЬ: одна строка пары и одна строка ленты карточки.

    Строка ленты обязательна: без неё «Это разные» не имело бы кнопки
    «Откатить», то есть не отличалось бы от невидимого флага.
    """
    left = seed_client(owner, domain)
    right = seed_sibling(owner, domain)

    await login(client, domain.admin)
    done = await dismiss(client, left, right)
    assert done.status_code == 200, done.text

    rows = dismissals_of(owner, domain.tenant_id)
    assert len(rows) == 1, f"отклонение записало не одну строку: {rows}"
    stored_left, stored_right, revoked = rows[0]
    assert (stored_left, stored_right) == tuple(sorted((left, right), key=str)), (
        f"пара записана НЕ нормализованной: {stored_left} / {stored_right}"
    )
    assert revoked is None, "свежее отклонение приехало уже снятым"

    feed = owner.execute(
        "select payload from public.history_event"
        " where tenant_id = %s and action_id = %s and client_id = %s",
        (domain.tenant_id, int(done.json()["action_id"]), left),
    ).fetchall()
    assert len(feed) == 1, (
        f"строк ленты у отклонения {len(feed)}, а не одна: без строки у «Это "
        f"разные» нет кнопки «Откатить»"
    )
    assert str(right) in str(dict(feed[0][0])), (
        "вторая сторона пары не названа в payload — откат и разбор читали бы "
        "строку, которая не говорит, ЧТО отклонено"
    )


@pytest.mark.slow
async def test_the_second_dismissal_of_the_same_pair_is_refused(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Повтор даёт объявленный код, а не вторую строку (гонка двух вкладок)."""
    left = seed_client(owner, domain)
    right = seed_sibling(owner, domain)

    await login(client, domain.admin)
    assert (await dismiss(client, left, right)).status_code == 200

    again = await dismiss(client, left, right)
    assert again.status_code == 400, again.text
    assert ALREADY_DISMISSED in again.text
    assert len(dismissals_of(owner, domain.tenant_id)) == 1


@pytest.mark.slow
async def test_the_dismissal_of_the_reversed_pair_is_refused_too(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«B и A» после «A и B» — та же пара: нормализация проверяется ПОВЕДЕНИЕМ.

    Узел зовёт команду ВТОРОЙ раз с переставленными сторонами, а не сравнивает
    строки в базе: предмет — поведение команды, и сравнение строк было бы
    зелёным у обработчика, который нормализует в Python и разойдётся со вторым
    писателем.
    """
    left = seed_client(owner, domain)
    right = seed_sibling(owner, domain)

    await login(client, domain.admin)
    assert (await dismiss(client, left, right)).status_code == 200

    reversed_pair = await dismiss(client, right, left)
    assert reversed_pair.status_code == 400, reversed_pair.text
    assert ALREADY_DISMISSED in reversed_pair.text, (
        "порядок сторон завёл ВТОРУЮ строку той же пары: без нормализации "
        "отклонённая пара возвращается в очередь следующим проходом"
    )
    assert len(dismissals_of(owner, domain.tenant_id)) == 1


@pytest.mark.slow
async def test_the_dismissal_refuses_a_card_paired_with_itself(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Одна карточка парой не бывает — отказ приходит ДО первой записи.

    Текст отказа ТОТ ЖЕ, что у объединения (``SAME_CARD``): предмет один и тот
    же — «выберите две разные карточки», — и второй текст про то же состояние
    был бы вторым словарём.
    """
    only = seed_client(owner, domain)
    await login(client, domain.admin)
    refused = await dismiss(client, only, only)
    assert refused.status_code == 400, refused.text
    assert SAME_CARD in refused.text
    assert dismissals_of(owner, domain.tenant_id) == []


@pytest.mark.slow
async def test_the_revert_of_the_dismissal_lets_the_pair_be_dismissed_again(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат снимает отклонение — и пара снова доступна решению.

    Путь отката — существующий ``action.revert`` через шину, а не обратная
    команда: «две правки складываются в ноль» зелено и у команды, пишущей мимо
    аудита, а предмет узла — объявленная компенсация.

    Проверяются ОБЕ половины: отметка снятия проставлена И повторное отклонение
    той же пары проходит. Первая без второй зелена у частичного индекса,
    объявленного полным, — и пара оказалась бы заблокированной навсегда.
    """
    left = seed_client(owner, domain)
    right = seed_sibling(owner, domain)

    await login(client, domain.admin)
    done = await dismiss(client, left, right)
    assert done.status_code == 200, done.text

    undone = await send(
        client,
        "action.revert",
        {"action_id": done.json()["action_id"], "subject_id": str(left)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert undone.status_code == 200, undone.text

    rows = dismissals_of(owner, domain.tenant_id)
    assert len(rows) == 1 and rows[0][2] is not None, (
        f"откат не снял отклонение: {rows}. Компенсация объявлена, но строка "
        f"осталась действующей — пара не вернулась в очередь"
    )

    again = await dismiss(client, left, right)
    assert again.status_code == 200, again.text
    assert len(dismissals_of(owner, domain.tenant_id)) == 2


# ---------------------------------------------------------------------------
# Очередь кандидатов: ДВА точных признака, причина словом, без числа похожести
# ---------------------------------------------------------------------------
#
# ПРАВИЛО СМЕНИЛОСЬ ПО РЕШЕНИЮ ВЛАДЕЛЬЦА, И СМЕНА ЗАПИСАНА, А НЕ СДЕЛАНА МОЛЧА.
#
# План требовал «точное совпадение ИДЕНТИЧНОСТЕЙ» и узел НА ОТРИЦАНИЕ, который
# запрещал находить пару по одинаковому названию. Замер (``D-10-28``) показал,
# что предмета у первого правила не существует: уникальный индекс
# ``identity_tenant_kind_value_uq`` (ревизия ``0003``) запрещает двум карточкам
# тенанта делить одну идентичность, и на сидовом контуре в 40 252 карточки
# кандидатов по нему НОЛЬ. Владелец выбрал исход 2 и снял оба требования
# письменно; узел-отрицание заменён узлом НА НАХОЖДЕНИЕ, и рядом с ним стоит
# его половина — «похожие, но не равные названия парой не становятся».


def seed_identity(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    *,
    kind: str,
    value: str,
    full_name: str = "Пётр Ветров",
) -> uuid.UUID:
    """Лицо карточки с ОДНОЙ идентичностью — форма, которую оставляет канал."""
    contact_id, identity_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (contact_id, contour.tenant_id, client_id, full_name, "Закупки"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, %s, %s)",
        (identity_id, contour.tenant_id, contact_id, kind, value),
    )
    return contact_id


def seed_named(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    legal: str,
    short: str | None = None,
    responsible: uuid.UUID | None = None,
) -> uuid.UUID:
    """Карточка с ЗАДАННЫМИ обоими именами — МИМО шины.

    Оба имени задаются отдельно намеренно: ключ совпадения — НАЗВАНИЕ, а не
    поле, в котором оно лежит, и узлы обязаны уметь положить одно и то же слово
    в разные поля двух карточек.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (
            client_id,
            contour.tenant_id,
            legal,
            short if short is not None else legal,
            responsible or contour.admin.user_id,
        ),
    )
    return client_id


async def queue_for(
    db: Any, contour: Contour, person: Any, *, limit: int | None = None
) -> list[DuplicateCandidate]:
    """Очередь кандидатов глазами КОНКРЕТНОГО человека — под его RLS.

    Право читающему даётся из ``DEFAULT_ROLES``, а не литералом: набор,
    выписанный рядом с узлом, был бы вторым домом модели прав.
    """
    actor = human_actor_with_caps(person.user_id, contour.tenant_id, "client:read")
    async with db.unit_of_work(actor) as uow:
        if limit is None:
            return await duplicate_candidates(uow)
        return await duplicate_candidates(uow, limit=limit)


def pairs_of(found: list[DuplicateCandidate]) -> set[frozenset[uuid.UUID]]:
    """Пары как МНОЖЕСТВА сторон: порядок в ответе не является направлением."""
    return {frozenset({item.left.id, item.right.id}) for item in found}


def twin_file(name: str, *, address: str) -> bytes:
    """Файл, который производит дубль ``D-10-20``: ДВЕ строки с одним адресом.

    Обе строки получают исход «создастся» (сопоставление сравнивает файл с
    БАЗОЙ и о повторах внутри файла не знает), а на применении уникальный
    индекс пропускает только первую идентичность: вторая карточка заводится БЕЗ
    неё. Это и есть измеренный продукт импорта — пара с одинаковым названием и
    БЕЗ общей идентичности.
    """
    body = [
        import_helpers.HEADER,
        f"{name};;{address};;;Пётр Иванов",
        f"{name};;{address};;;Пётр Иванов",
    ]
    return ("﻿" + "\r\n".join(body) + "\r\n").encode("utf-8")


def cross_kind_file(*, value: str) -> bytes:
    """Файл, который производит пару по ОДНОМУ значению у РАЗНЫХ видов.

    Индекс ``identity_tenant_kind_value_uq`` уникален по ТРОЙКЕ
    ``(tenant_id, kind, value)``, поэтому один и тот же номер, попавший в
    колонку «Телефон» одной строки и в колонку «Логин» другой, ложится ДВУМЯ
    законными строками — и достижимость этого признака доказана продуктовым
    путём, а не рассуждением.
    """
    body = [
        import_helpers.HEADER,
        f"ООО «Первая»;;;{value};;Пётр Иванов",
        f"ООО «Вторая»;;;;{value};Марина Соколова",
    ]
    return ("﻿" + "\r\n".join(body) + "\r\n").encode("utf-8")


async def cards_from_file(
    db: Any,
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    payload: bytes,
) -> list[uuid.UUID]:
    """Карточки, заведённые ПРОДУКТОВЫМ путём импорта: разбор плюс применение."""
    batch_id = await import_helpers.parsed(db, conn, contour.tenant_id, payload)
    done = await import_helpers.apply(db, conn, contour.tenant_id, batch_id)
    assert done is not None, "применение импорта не вернуло исхода"
    return [
        uuid.UUID(str(row[0]))
        for row in conn.execute(
            "select id from public.client where tenant_id = %s order by created_at, id",
            (contour.tenant_id,),
        )
    ]


@pytest.mark.slow
async def test_the_candidates_pair_the_twin_cards_the_import_produces(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
    store_root: Any,
) -> None:
    """Пара, которую делает ИМПОРТ, найдена — и найдена по названию.

    Контур строится ПРОДУКТОВЫМ путём: файл с двумя строками одного адреса
    проходит разбор и применение, и на выходе получается ровно то, что измерено
    ``D-10-20``, — две карточки с одинаковым названием, из которых идентичность
    досталась одной. Сеять такую пару руками значило бы проверять свою же
    догадку о том, что производит импорт.

    **Это узел НА НАХОЖДЕНИЕ там, где план требовал узел на отрицание.** Смена
    сделана решением владельца (исход 2 ``D-10-28``) и записана здесь, а не
    только в SUMMARY: следующий читатель обязан встретить отмену, а не пустое
    место.
    """
    address = f"twin-{uuid.uuid4().hex[:8]}@vetropark.test"
    payload = twin_file("ООО «Ветропарк»", address=address)
    made = await cards_from_file(database, owner, domain, payload)
    assert len(made) == 2, f"импорт завёл не две карточки: {made}"

    with_identity = [
        uuid.UUID(str(row[0]))
        for row in owner.execute(
            "select c.client_id from public.identity as i"
            "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
            " where i.tenant_id = %s and i.value = %s",
            (domain.tenant_id, address),
        )
    ]
    assert len(with_identity) == 1, (
        f"измерение D-10-20 не воспроизвелось: адрес достался {len(with_identity)} карточкам. "
        f"Узел ниже проверял бы контур, которого продукт не делает"
    )

    found = await queue_for(database, domain, domain.admin)
    assert pairs_of(found) == {frozenset(made)}, found
    assert [reason.kind for reason in found[0].reasons] == [NAME_REASON]
    assert found[0].reasons[0].label == f"{REASON_LABELS[NAME_REASON]}: ооо «ветропарк»", (
        f"подпись причины собрана не закрытым словарём сервера: {found[0].reasons[0].label!r}"
    )


@pytest.mark.slow
async def test_the_candidates_keep_two_merely_similar_names_apart(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Вторая половина правила: ПОХОЖИЕ названия парой не становятся.

    «ООО «Ветропарк»» и «ООО «Ветропарк Инжиниринг»» — разные строки, и правило
    есть РАВЕНСТВО, а не похожесть. Узел существует затем, чтобы нечёткое
    сопоставление (trigram, расстояние), отвергнутое владельцем, не воскресло
    под видом улучшения: оно прошло бы этот узел красным.

    **Узел не холост**: в том же контуре лежит НАСТОЯЩАЯ пара по равенству, и
    очередь обязана вернуть ровно её. Проверка «очередь пуста» была бы зелена и
    у запроса, который не находит ничего.
    """
    seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    seed_named(owner, domain, legal="ООО «Ветропарк Инжиниринг»", short="Ветропарк Инжиниринг")

    equal_left = seed_named(owner, domain, legal="ООО «Василёк»", short="Василёк")
    equal_right = seed_named(owner, domain, legal="ООО «Василёк»", short="Василёк-2")

    found = await queue_for(database, domain, domain.admin)
    assert pairs_of(found) == {frozenset({equal_left, equal_right})}, (
        f"очередь спарила ПОХОЖИЕ названия: {pairs_of(found)}. Правило — равенство "
        f"строк; порог и золотой набор, которых требует нечёткое сопоставление, "
        f"владельцем отвергнуты, и воскреснуть они обязаны решением, а не правкой"
    )


@pytest.mark.slow
async def test_the_candidates_ignore_case_and_doubled_spaces_of_a_name(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Нормализация — РОВНО регистр и схлопывание пробелов, и ничего сверх.

    Кавычки и организационно-правовая форма НЕ трогаются: сняв «ООО», продукт
    спарил бы «ООО «Ромашка»» с «ЗАО «Ромашка»» — два РАЗНЫХ юрлица с одним
    названием, и это уже не дубль, а ошибка с ценой в объединённые карточки.
    Вторая половина узла это и утверждает.
    """
    left = seed_named(owner, domain, legal="ООО  «Ромашка»", short="Ромашка")
    right = seed_named(owner, domain, legal="ооо «ромашка»", short="Ромашка-2")
    alien = seed_named(owner, domain, legal="ЗАО «Ромашка»", short="Ромашка-3")

    found = await queue_for(database, domain, domain.admin)
    assert frozenset({left, right}) in pairs_of(found), (
        "регистр и двойной пробел развели одно и то же название по разным парам"
    )
    assert frozenset({left, alien}) not in pairs_of(found), (
        "организационно-правовая форма снята нормализацией: ООО и ЗАО с одним "
        "названием — РАЗНЫЕ юрлица, и объединять их продукт предлагать не вправе"
    )


@pytest.mark.slow
async def test_the_candidates_pair_one_value_entered_under_two_kinds(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
    store_root: Any,
) -> None:
    """Второй признак: одно значение у РАЗНЫХ видов идентичности.

    Достижимость признака доказана ПРОДУКТОВЫМ путём, а не рассуждением: файл
    импорта несёт колонки «Телефон» и «Логин» отдельно, а уникальный индекс
    ``0003`` уникален по ТРОЙКЕ ``(tenant_id, kind, value)`` — значит один и тот
    же номер ложится двумя законными строками. Именно это отличает второй
    признак от первоначального правила плана, у которого предмета не было вовсе.

    Названия у карточек РАЗНЫЕ намеренно: иначе пара нашлась бы первым признаком
    и узел был бы зелен ни о чём.
    """
    value = f"+7495{uuid.uuid4().int % 10_000_000:07d}"
    made = await cards_from_file(database, owner, domain, cross_kind_file(value=value))
    assert len(made) == 2, f"импорт завёл не две карточки: {made}"

    kinds = sorted(
        str(row[0])
        for row in owner.execute(
            "select kind from public.identity where tenant_id = %s and value = %s",
            (domain.tenant_id, value),
        )
    )
    assert kinds == ["account", "phone"], (
        f"одно значение НЕ легло двумя видами: {kinds}. Признак недостижим, и узел "
        f"ниже проверял бы контур, которого продукт не делает"
    )

    found = await queue_for(database, domain, domain.admin)
    assert pairs_of(found) == {frozenset(made)}, found
    assert [reason.kind for reason in found[0].reasons] == [CROSS_IDENTITY_REASON]
    assert found[0].reasons[0].value == value


@pytest.mark.slow
async def test_the_candidates_list_every_reason_of_a_pair(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Две причины у пары — СПИСОК, а не первая попавшаяся.

    Состояние 4 Экрана 38 перечисляет причины через ` · ` в ОДНОЙ строке, то
    есть ответ обязан нести их все. Запрос, отдающий одну, сделал бы вторую
    невидимой — и человек решал бы, зная половину.
    """
    value = f"+7499{uuid.uuid4().int % 10_000_000:07d}"
    left = seed_named(owner, domain, legal="ООО «Белая Скала»", short="Белая Скала")
    right = seed_named(owner, domain, legal="ООО «Белая Скала»", short="Белая Скала 2")
    seed_identity(owner, domain, left, kind="phone", value=value)
    seed_identity(owner, domain, right, kind="account", value=value, full_name="Марина Соколова")

    found = await queue_for(database, domain, domain.admin)
    assert len(found) == 1, f"одна пара с двумя причинами приехала как {len(found)}"
    assert {reason.kind for reason in found[0].reasons} == {NAME_REASON, CROSS_IDENTITY_REASON}, (
        f"перечислены не все причины совпадения: {found[0].reasons}"
    )


@pytest.mark.slow
async def test_the_candidates_drop_a_dismissed_pair(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Отклонённая пара исчезает — фильтром В ЗАПРОСЕ, а не во фронтенде.

    Отклонение идёт ПРОДУКТОВЫМ путём (шина команд), а не вставкой строки:
    предмет — «очередь пустеет после решения человека», и вставка мимо шины
    была бы зелена у фильтра, читающего другую таблицу.
    """
    left = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    right = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк 2")
    assert pairs_of(await queue_for(database, domain, domain.admin)) == {frozenset({left, right})}

    await login(client, domain.admin)
    assert (await dismiss(client, left, right)).status_code == 200

    assert await queue_for(database, domain, domain.admin) == [], (
        "отклонённая пара осталась в очереди: очередь, которая не пустеет, "
        "очередью не является (AUDIT-09)"
    )


@pytest.mark.slow
async def test_the_candidates_drop_a_pair_whose_side_was_absorbed(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Поглощённая сторона уносит пару из очереди — иначе копятся мёртвые строки.

    Состояние 3 Экрана 38 («Одна из карточек уже объединена другим человеком»)
    иначе стало бы вечным: строка висела бы, нажатие давало бы «Такой записи
    нет», и очередь перестала бы быть очередью.
    """
    keep = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    absorb = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк 2")
    assert pairs_of(await queue_for(database, domain, domain.admin)) == {frozenset({keep, absorb})}

    await login(client, domain.admin)
    merged = await send(
        client,
        "client.merge",
        {"keep_id": str(keep), "absorb_id": str(absorb)},
        key=f"merge-{uuid.uuid4()}",
    )
    assert merged.status_code == 200, merged.text

    assert await queue_for(database, domain, domain.admin) == [], (
        "пара с поглощённой стороной осталась в очереди — очередь копит мёртвые "
        "строки, и состояние 3 Экрана 38 становится вечным"
    )


@pytest.mark.slow
async def test_the_candidates_hide_a_pair_whose_other_side_is_invisible(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Пара, у которой видна ОДНА сторона, в очередь не попадает (D-18).

    Строка, называющая юрлицо, которого спрашивающий не видит, есть оракул его
    существования. Узел сравнивает ДВУХ спрашивающих на одном контуре: админ
    видит пару, менеджер — ни одной, и различие даёт RLS, а не предикат в
    тексте запроса.
    """
    mine = seed_named(
        owner,
        domain,
        legal="ООО «Ветропарк»",
        short="Мой Ветропарк",
        responsible=domain.manager.user_id,
    )
    theirs = seed_named(
        owner,
        domain,
        legal="ООО «Ветропарк»",
        short="Чужой Ветропарк",
        responsible=domain.admin.user_id,
    )

    assert pairs_of(await queue_for(database, domain, domain.admin)) == {frozenset({mine, theirs})}
    assert await queue_for(database, domain, domain.manager) == [], (
        "менеджеру показана пара, вторая сторона которой ему не видна, — это "
        "оракул существования чужого юрлица (D-18)"
    )


def test_the_candidates_carry_no_number_of_likeness() -> None:
    """Числа похожести НЕТ ВОВСЕ — ни в модели, ни в тексте запроса.

    **Имена берутся у существующего гейта баллов**, а не выписываются здесь
    вторым списком: список, набранный в двух домах, расходится молча, и запрет
    становится наполовину выключенным (дословный приём
    ``tests/boundary/test_design_no_score.py``).

    Вторая половина узла — ТЕКСТ запроса: поля с именем ``score`` может и не
    быть, а ``word_similarity`` внутри ``order by`` уже означает ранжирование по
    похожести, которое доедет до экрана ПОРЯДКОМ строк. Правило кандидата —
    равенство строк, и никакая мера близости в этом файле законной не бывает.
    """
    forbidden = _forbidden_names()
    assert forbidden, "гейт баллов не отдал ни одного имени — узел зелен ни о чём"

    guilty = sorted(
        f"{model.__name__}.{field}"
        for model in (DuplicateCandidate, DuplicateSide, MatchReason)
        for field in model.model_fields
        if any(bad in field.lower() for bad in forbidden)
    )
    assert not guilty, (
        f"в схеме кандидата есть поле-оценка: {guilty}. Правило — равенство строк, "
        f"и число похожести не «скрыто», а не производится"
    )

    source = Path(str(queries.__file__)).read_text(encoding="utf-8")
    body = source.split('"""', 2)[2] if source.count('"""') >= 2 else source
    ranking = sorted(
        token
        for token in ("word_similarity", "similarity(", "<->", "levenshtein", "soundex")
        if token in body
    )
    assert not ranking, (
        f"запрос очереди ранжирует по похожести: {ranking}. Ранжирование доедет "
        f"до экрана ПОРЯДКОМ строк — без единого поля с запрещённым именем"
    )


def test_the_candidates_queue_declares_the_condition_of_its_return() -> None:
    """Условие возврата переключателя «показать отклонённые» — в ДОКСТРОКЕ.

    ``P10-20`` требует записать его в запросе, а не в SUMMARY: SUMMARY читают
    один раз, докстроку — каждый, кто придёт заводить переключатель. Узел
    существует потому, что проза выпадает молча вместе с первым рефакторингом
    (приём ``07-03``).

    Здесь же проверяется вторая запись того же рода — ОТМЕНА буквы ``P10-19``:
    правило кандидата сменилось решением владельца, и следующий читатель обязан
    встретить довод в модуле, а не догадываться по коду.
    """
    doc = queries.__doc__ or ""
    for word in ("AUDIT-09", "пустеет", "переключател", "замер", "D-10-28", "P10-19"):
        assert word in doc, (
            f"в докстроке запроса нет «{word}»: либо условие возврата переключателя "
            f"«показать отклонённые» не записано, либо отмена прежнего правила "
            f"сделана молча — и следующий заведёт своё догадкой"
        )


@pytest.mark.slow
async def test_the_candidates_order_the_younger_pair_first(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Порядок ОБЪЯВЛЕН: свежая пара сверху, по младшей карточке.

    Порядок, о котором не сказано, читается как рейтинг — а рейтинга здесь нет
    и быть не может: правило есть равенство, и «более похожая» пара не
    существует как понятие.
    """
    old_left = seed_named(owner, domain, legal="ООО «Старый»", short="Старый")
    old_right = seed_named(owner, domain, legal="ООО «Старый»", short="Старый 2")
    owner.execute(
        "update public.client set created_at = now() - interval '30 days' where id = any(%s)",
        ([old_left, old_right],),
    )
    new_left = seed_named(owner, domain, legal="ООО «Новый»", short="Новый")
    new_right = seed_named(owner, domain, legal="ООО «Новый»", short="Новый 2")

    found = await queue_for(database, domain, domain.admin)
    assert len(found) == 2, f"обе пары обязаны быть в очереди: {pairs_of(found)}"
    assert frozenset({found[0].left.id, found[0].right.id}) == frozenset({new_left, new_right}), (
        "свежая пара не первая: объявленный порядок разошёлся с реализацией"
    )


@pytest.mark.slow
async def test_the_candidates_see_import_made_cards_beside_hand_made_ones(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
    store_root: Any,
) -> None:
    """Вторая половина ``DATA-04``: очередь видит карточки импорта наравне.

    Контур СМЕШАННЫЙ: одна сторона пары заведена применением импорта, вторая —
    карточка контура. Пара, собравшаяся из двух источников, доказывает, что
    очередь не сегрегирует по происхождению; узел на двух импортных карточках
    этого бы не сказал — обе прошли бы один и тот же путь.

    Это то следствие решения 4 владельца, ради которого тост состояния 9 Экрана
    37 зовёт «Показать кандидатов-дублей» сразу после применения импорта.
    """
    name = "ООО «Смешанный»"
    existing = seed_named(owner, domain, legal=name, short="Смешанный")

    address = f"mixed-{uuid.uuid4().hex[:8]}@vetropark.test"
    body = [import_helpers.HEADER, f"{name};;{address};;;Пётр Иванов"]
    payload = ("﻿" + "\r\n".join(body) + "\r\n").encode("utf-8")
    made = await cards_from_file(database, owner, domain, payload)
    imported = [item for item in made if item != existing]
    assert len(imported) == 1, f"импорт завёл не одну карточку: {made}"

    found = await queue_for(database, domain, domain.admin)
    assert pairs_of(found) == {frozenset({existing, imported[0]})}, (
        f"очередь не спарила карточку импорта с карточкой контура: {pairs_of(found)}"
    )


# ---------------------------------------------------------------------------
# Поверхность чтения: очередь и сухой прогон объединения
# ---------------------------------------------------------------------------


def seed_history(
    conn: psycopg.Connection[TupleRow], contour: Contour, client_id: uuid.UUID, *, rows: int
) -> None:
    """Записи ленты карточки — МИМО шины, ради НЕСИММЕТРИЧНОГО контура.

    Лента append-only, но вставку триггер не запрещает: он стережёт правку и
    удаление. Уборка тенанта гасит его сама (``test_bus.wipe_domain``).
    """
    for index in range(rows):
        conn.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, actor_kind,"
            "  record_class, title)"
            " values (%s, %s, %s, now(), 'action', 'human', 'observed', %s)",
            (uuid.uuid4(), contour.tenant_id, client_id, f"Запись {index}"),
        )


def test_the_api_router_carries_only_read_methods() -> None:
    """Узел НА ОТРИЦАНИЕ: у кандидатов нет ни одного пишущего метода.

    Команд здесь нет и не будет: они получают свои адреса из реестра
    (``api/commands.py``, ``build_router``), и второй путь записи рядом с
    очередью был бы вторым местом, где решается, что попадает в журнал.

    **Читается ДОКУМЕНТ OpenAPI, а не ``app.routes``, и это замер, а не вкус.**
    Первая редакция узла обходила ``app.routes`` и фильтровала по
    ``isinstance(route, APIRoute)`` — и вернула ПУСТО на верном дереве: в этой
    версии FastAPI подключённые роутеры лежат в ``app.routes`` обёртками
    ``_IncludedRouter`` без ``path``, а настоящие маршруты вложены в них. Узел,
    красный (и одинаково зелёный) на пустом множестве, проверяет не продукт, а
    свой читатель. Документ — та же поверхность, которую видит браузер, и
    внутренняя форма реестра маршрутов её не меняет.
    """
    paths = dict(create_app().openapi())["paths"]
    ours = {
        path: sorted(methods)
        for path, methods in paths.items()
        if path.startswith("/api/duplicates")
    }
    assert sorted(ours) == ["/api/duplicates", "/api/duplicates/preview"], ours
    writing = sorted(
        f"{method} {path}"
        for path, methods in ours.items()
        for method in methods
        if method.lower() not in {"get", "head", "options"}
    )
    assert not writing, (
        f"в поверхности кандидатов появился пишущий метод: {writing}. Решения о "
        f"парах — команды client.merge и client.not_duplicate через шину"
    )


@pytest.mark.slow
async def test_the_api_answers_the_queue_to_the_one_who_sees_the_cards(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``200`` с правом; в ответе — пара, причина словом и ничего сверх.

    Ответ проверяется ПОИМЁННО на отсутствие двух вещей: числа похожести и поля
    про удаление. Оба молчат одинаково — они просто не появляются на экране, —
    и поймать их можно только утверждением об отсутствии.
    """
    left = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    right = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк 2")

    await login(client, domain.admin)
    answer = await client.get("/api/duplicates")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert len(body) == 1, body
    assert {body[0]["left"]["id"], body[0]["right"]["id"]} == {str(left), str(right)}
    assert body[0]["reasons"][0]["label"].startswith(REASON_LABELS[NAME_REASON])

    forbidden = _forbidden_names()
    names = import_helpers.keys_of(body)
    guilty = sorted(name for name in names if any(bad in name.lower() for bad in forbidden))
    assert not guilty, f"в ответе очереди есть имя-оценка: {guilty}"
    deleting = sorted(
        name
        for name in names
        if any(word in name.lower() for word in ("delete", "remove", "удал", "drop", "wipe"))
    )
    assert not deleting, f"в ответе очереди есть поле про удаление: {deleting}"


@pytest.mark.slow
async def test_the_api_refuses_the_queue_without_the_right(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой, а не пустой список.

    Пустой список означал бы «дублей нет», то есть отвечал бы на другой вопрос.
    """
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)
    answer = await client.get("/api/duplicates")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


@pytest.mark.slow
async def test_the_api_dry_run_belongs_to_the_one_who_may_press_merge(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сухой прогон требует ``client:merge``, а очередь — нет, и это решение.

    Состояние 5 Экрана 38 дословно: «„Объединить“ отсутствует, „Это разные“
    остаётся». Сухой прогон есть СОДЕРЖИМОЕ диалога Экрана 39, и он существует
    ровно для того, кто может нажать «Объединить»; выдать его всем значило бы
    печатать числа решения, которое человек принять не вправе.

    Узел проверяет ОБЕ половины на ОДНОМ человеке: менеджер получает очередь и
    не получает сухого прогона. Проверка одной половины была бы зелена и у
    роутера, требующего одно право на оба маршрута.
    """
    keep = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    absorb = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк 2")

    await login(client, domain.manager)
    assert (await client.get("/api/duplicates")).status_code == 200

    refused = await client.get(
        "/api/duplicates/preview", params={"keep": str(keep), "absorb": str(absorb)}
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == FORBIDDEN_DETAIL

    await login(client, domain.admin)
    allowed = await client.get(
        "/api/duplicates/preview", params={"keep": str(keep), "absorb": str(absorb)}
    )
    assert allowed.status_code == 200, allowed.text


@pytest.mark.slow
async def test_the_api_dry_run_is_asymmetric_and_swapping_changes_the_numbers(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Поменять местами» ДЕЙСТВИТЕЛЬНО меняет числа — на несимметричном контуре.

    Контур построен несимметричным намеренно: у одной карточки сорок записей
    ленты, у другой три. На симметричном контуре узел был бы зелен по
    совпадению и об этом не сказал бы — а «Поменять местами», ничего не
    меняющее, невидимо: экран выглядит исправным.

    Числа приезжают сухим прогоном, а не считаются во фронтенде (форма
    ``revert/preview`` фазы 6): пересчёт в браузере был бы вторым местом, где
    решается, что перенесётся.
    """
    big = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Большой")
    small = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Малый")
    seed_history(owner, domain, big, rows=40)
    seed_history(owner, domain, small, rows=3)

    await login(client, domain.admin)
    one = await client.get(
        "/api/duplicates/preview", params={"keep": str(big), "absorb": str(small)}
    )
    other = await client.get(
        "/api/duplicates/preview", params={"keep": str(small), "absorb": str(big)}
    )
    assert one.status_code == 200 and other.status_code == 200, (one.text, other.text)
    assert one.json()["events"] == 3, one.json()
    assert other.json()["events"] == 40, other.json()
    assert one.json() != other.json(), (
        "сухой прогон симметричен: кнопка «Поменять местами» ничего не меняет, "
        "и заметить это на экране нельзя"
    )


@pytest.mark.slow
async def test_the_api_dry_run_refuses_a_pair_of_one_card(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Одна карточка направлением не бывает — ``400`` существующим текстом.

    Отдельного текста для «пара устарела» роутер НЕ заводит: состояние 3 Экрана
    38 использует существующее «Такой записи нет», и второй словарь отказов ради
    одного состояния был бы вторым домом языка продукта.
    """
    only = seed_named(owner, domain, legal="ООО «Ветропарк»", short="Ветропарк")
    await login(client, domain.admin)
    refused = await client.get(
        "/api/duplicates/preview", params={"keep": str(only), "absorb": str(only)}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == SAME_CARD


@pytest.mark.slow
async def test_the_api_dry_run_answers_404_for_a_card_that_is_not_visible(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Невидимая карточка — ``404`` той же формы, что «нет записи» (D-18).

    «Нет» и «не видно» наружу не различаются и различаться не должны: иначе
    сухой прогон становится оракулом существования чужого юрлица — достаточно
    подставлять идентификаторы и смотреть, где ответ сменился.
    """
    mine = seed_named(
        owner, domain, legal="ООО «Мой»", short="Мой", responsible=domain.manager.user_id
    )
    theirs = seed_named(
        owner, domain, legal="ООО «Чужой»", short="Чужой", responsible=domain.admin.user_id
    )
    # Право менеджеру ВЫДАЁТСЯ намеренно: узел про ВИДИМОСТЬ, и без права он
    # покраснел бы 403 — то есть своим предметом бы не был.
    owner.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        " select r.tenant_id, r.id, 'client:merge' from app.role as r"
        " where r.tenant_id = %s and r.code = 'manager' on conflict do nothing",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)
    answer = await client.get(
        "/api/duplicates/preview", params={"keep": str(mine), "absorb": str(theirs)}
    )
    assert answer.status_code == 404, answer.text
    assert answer.json()["detail"] == NOT_FOUND_DETAIL
