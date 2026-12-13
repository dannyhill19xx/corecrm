"""Объединение карточек (``CLIENT-07/08``): форма схемы и поведение команды.

Файл держит ДВА предмета, и они разделены заголовками, а не файлами, потому что
делят одну ревизию и один список рёбер: узлы формы (``-k schema``) и узлы
команды.

ЧТО ИМЕННО ЛОВЯТ УЗЛЫ ФОРМЫ, ПО ОДНОМУ СИМПТОМУ НА УЗЕЛ
--------------------------------------------------------

* **Признак поглощения завели наполовину.** ``merged_into_id`` без
  ``merged_at`` — карточка, про которую известно «объединена», но не известно
  когда; ``CLIENT-08`` требует ОТМЕТКУ ВРЕМЕНИ, а не флаг. ``CHECK`` отвергает
  наполовину заполненное состояние.
* **Карточку объединили саму с собой.** Тогда рёбра переводятся сами в себя,
  карточка помечается поглощённой в саму себя, и её адрес ведёт в неё же с
  подписью «Объединён с …». ``CHECK`` отвергает.
* **``delete`` на ``public.client`` выдали заодно.** ``CLIENT-08`` в схеме, а не
  в диалоге: ни одна строка не удаляется, и права удалить её у приложения нет.
  Узел стоит НА ОТРИЦАНИЕ — следующий план, которому понадобится удалить
  клиента, обязан встретить требование, а не пустое место.
* **Право ``update (client_id)`` выдали не всем рёбрам.** Ревизия, выдавшая
  право четырём таблицам из девяти, даёт команду, падающую на пятой, — и падает
  она В СЕРЕДИНЕ объединения. Узел сверяет с объявленным списком
  ``EDGE_TABLES``, а не с памятью.

ЧУЖИЕ УЗЛЫ, КОТОРЫЕ ЛОМАЕТ ЭТА ЖЕ РЕВИЗИЯ, ЧИНИТ ТОТ ЖЕ КОММИТ
---------------------------------------------------------------

``tests/integration/test_deal_schema.py`` поставил множество обновляемых колонок
``app.deal`` на РАВЕНСТВО и написал вслух, чья ревизия его сломает. Она сломала.
``tests/boundary/test_revert_field_labels.py`` краснеет второй своей функцией,
пока подписи нет, и первой — если подпись положить раньше права. Оба чинятся
тем же коммитом, что грант; вывод обоих красных — в ``10-17-SUMMARY.md``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any, Final

import psycopg
import pytest
from alembic import command
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.clients.merge import EDGE_TABLES, JOURNAL_TABLES, edge_names
from corecrm.app.commands import load_all
from corecrm.app.commands.base import COMMAND_REGISTRY, Reversibility
from corecrm.app.commands.client_merge import (
    ALREADY_MERGED,
    KEEP_IS_MERGED,
    MOVING_COUNTERS,
    SAME_CARD,
    STAYING_COUNTERS,
    MergePreview,
    merge_preview,
)
from corecrm.app.defaults import capabilities_of
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.access import Role, capability
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_agent_shadow, test_auth, test_bus

pytestmark = [pytest.mark.db]

CLIENT: Final = "public.client"

#: Имена констрейнтов и индекса — здесь и в ревизии. Расхождение двух домов и
#: есть то, что ловят узлы ниже.
MERGED_INTO_FK: Final = "client_merged_into_fk"
MERGED_PAIR_CK: Final = "client_merged_pair_ck"
MERGE_NOT_SELF_CK: Final = "client_merge_not_self_ck"
MERGED_INTO_IDX: Final = "client_merged_into_idx"

#: Ревизия, стоящая ПЕРЕД ``0039``. Узел отката откатывается ровно до неё.
BEFORE_MERGE: Final = "0038_import_parsing_door"

#: Таблицы, которым право ``update (client_id)`` выдала ИМЕННО эта ревизия —
#: локальным литералом, а не импортом из неё: узел проверяет, что ревизия
#: выдаёт и снимает ИМЕННО их, и импорт сделал бы его зелёным на любом составе.
#: Остальным трём рёбрам (``public.contact``, ``public.note``, ``app.task``)
#: ``update`` выдан ТАБЛИЧНЫМ их собственными ревизиями, и откат ``0039`` их не
#: касается — поэтому их здесь нет.
RIGHTS_OF_THE_REVISION: Final[tuple[str, ...]] = (
    "app.agent_eval_case",
    "app.call",
    "app.deal",
    "app.document",
    "app.document_field",
    "app.email_draft",
)

#: Две колонки признака поглощения. Пара, а не одна: «объединена» без «когда» —
#: это флаг, а ``CLIENT-08`` требует отметку времени.
MERGE_COLUMNS: Final[tuple[str, ...]] = ("merged_into_id", "merged_at")

#: Таблицы, которые узлы этого файла заполняют, — в порядке чистки (обратном
#: порядку внешних ключей).
CLEANUP_TABLES: Final[tuple[str, ...]] = (
    "app.deal",
    "app.stage",
    "app.pipeline",
    "public.note",
    "public.contact",
    "public.client",
    "app.app_user",
)


Contour = test_auth.Contour
ORIGIN = test_bus.ORIGIN
client = test_auth.client
contour = test_auth.contour
app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
domain = test_bus.domain
login = test_auth.login
owner = test_bus.owner
seed_client = test_bus.seed_client
send = test_bus.send
human_actor_with_caps = test_agent_shadow.human_actor_with_caps


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_deal_schema.app_conn``."""
    password = f"merge{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def tenant_id(owner: psycopg.Connection[TupleRow]) -> Iterator[uuid.UUID]:
    """Свежий тенант. Убирает за собой всё, что узлы в нём положили."""
    ident = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (ident, f"m-{ident.hex[:12]}", "Узел объединения"),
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
    """Констрейнты таблицы: имя → определение как печатает каталог."""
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


def _column_comment(conn: psycopg.Connection[TupleRow], qualified: str, column: str) -> str:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select col_description(c.oid, a.attnum)"
        "  from pg_class as c"
        "  join pg_namespace as n on n.oid = c.relnamespace"
        "  join pg_attribute as a on a.attrelid = c.oid"
        " where n.nspname = %s and c.relname = %s and a.attname = %s",
        (schema, table, column),
    ).fetchone()
    assert row is not None, f"колонки {qualified}.{column} нет вовсе"
    return "" if row[0] is None else str(row[0])


# ---------------------------------------------------------------------------
# Форма схемы: ревизия 0039
# ---------------------------------------------------------------------------


def test_schema_has_both_marks_of_absorption(owner: psycopg.Connection[TupleRow]) -> None:
    """Обе колонки признака на месте, и обе ``null``-able.

    ``null``-able обязательно: поглощённых меньшинство, и ``not null`` потребовал
    бы значения у каждой карточки, то есть сделал бы «не объединена»
    невыразимым состоянием.
    """
    columns = _columns(owner, CLIENT)
    missing = [name for name in MERGE_COLUMNS if name not in columns]
    assert not missing, f"ревизия 0039 не завела колонки признака поглощения: {missing}"
    assert columns["merged_into_id"] == "uuid"
    assert columns["merged_at"] == "timestamp with time zone"


def test_schema_ties_the_mark_to_a_card_of_the_same_tenant(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Ссылка КОМПОЗИТНАЯ: поглотить карточку чужого тенанта невыразимо.

    Ссылка по одному ``merged_into_id`` допустила бы строку, объединённую с
    карточкой другого тенанта, — и RLS её бы не отфильтровала: предикат смотрит
    на ``tenant_id`` строки, а не на то, куда она ссылается (довод ревизии
    ``0003`` дословно).
    """
    definition = _constraints(owner, CLIENT).get(MERGED_INTO_FK)
    assert definition is not None, f"ссылки {MERGED_INTO_FK} нет"
    flat = definition.replace(" ", "")
    assert "(tenant_id,merged_into_id)" in flat, definition
    assert "REFERENCESclient(tenant_id,id)" in flat, (
        f"ссылка ведёт не на пару (tenant_id, id) карточки: {definition}. По одному "
        f"merged_into_id карточку можно объединить с чужим тенантом, и RLS такую "
        f"строку не отфильтрует — предикат смотрит на tenant_id СТРОКИ"
    )


def test_schema_refuses_a_half_filled_mark(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
) -> None:
    """Наполовину заполненный признак отвергается базой, а не обработчиком.

    «Объединена, но неизвестно когда» — это ``CLIENT-08`` без отметки времени,
    то есть требование, выполненное наполовину и выглядящее выполненным.

    **Проба идёт ПОД ВЛАДЕЛЬЦЕМ, и это замер, а не удобство.** Первая редакция
    узла правила строку под прикладной ролью — и узел покраснел на ВЕРНОЙ
    схеме: ограничительная политика видимости (``0005``) отсекает карточку, у
    которой актор не ответственный и нет ``record_grant``, поэтому ``UPDATE``
    не находит ни одной строки, ``CHECK`` не вычисляется вовсе и
    ``pytest.raises`` падает с «DID NOT RAISE». Это ровно тот класс пробы,
    которая краснеет НЕ СВОИМ предметом. Предмет здесь — ``CHECK``, а
    ``CHECK`` применяется и к владельцу; видимость держат свои узлы
    (``test_db_guards.py``).
    """
    assert MERGED_PAIR_CK in _constraints(owner, CLIENT), f"{MERGED_PAIR_CK} не заведён"
    keep = client_of(owner, tenant_id, name="Ветропарк")
    absorb = client_of(owner, tenant_id, name="Ветропарк Инжиниринг")
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute("update public.client set merged_into_id = %s where id = %s", (keep, absorb))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute("update public.client set merged_at = now() where id = %s", (absorb,))


def test_schema_refuses_a_card_merged_into_itself(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
) -> None:
    """Карточка, объединённая сама с собой, невыразима.

    Иначе её адрес ведёт в неё же с подписью «Объединён с …», а рёбра
    переводятся сами в себя и отчитываются ненулевым числом перенесённого.

    Под владельцем — по тому же доводу, что у узла выше.
    """
    assert MERGE_NOT_SELF_CK in _constraints(owner, CLIENT), f"{MERGE_NOT_SELF_CK} не заведён"
    absorb = client_of(owner, tenant_id, name="Ветропарк")
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "update public.client set merged_into_id = %s, merged_at = now() where id = %s",
            (absorb, absorb),
        )


def test_schema_indexes_the_absorbed_minority_and_only_it(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Индекс ЧАСТИЧНЫЙ: поглощённых меньшинство, полный платил бы за всех."""
    definition = _indexes(owner, CLIENT).get(MERGED_INTO_IDX)
    assert definition is not None, f"индекса {MERGED_INTO_IDX} нет"
    assert "WHERE (merged_into_id IS NOT NULL)" in definition, (
        f"индекс не частичный: {definition}. Полный индекс по колонке, заполненной "
        f"у меньшинства строк, платит размером за каждую карточку контура"
    )


def test_schema_says_the_absorbed_card_stays_reachable_forever(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Комментарии колонок называют обещание, а не тип.

    ``P10-22``: выданная ссылка на поглощённую карточку обязана вести не в
    «Такой записи нет», а в карточку, которая объясняет, что произошло.
    Обещание живёт в комментарии колонки потому, что читать его будет тот, кто
    придёт удалять строку, а не тот, кто читает UI-SPEC.
    """
    into = _column_comment(owner, CLIENT, "merged_into_id")
    at = _column_comment(owner, CLIENT, "merged_at")
    assert "НАВСЕГДА" in into, f"комментарий merged_into_id не даёт обещания адреса: {into!r}"
    assert "client.merge" in into, f"комментарий не называет писателя: {into!r}"
    assert at.strip(), "у merged_at нет комментария вовсе"
    assert "CLIENT-08" in at, f"комментарий merged_at не называет требование: {at!r}"


def test_the_revision_widened_no_table_right_on_the_client(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Табличные права карточки сверяются РАВЕНСТВОМ: ревизия 0039 их не трогала.

    **Узел написан ПОСЛЕ замера и не тем, чем задумывался.** Первая его редакция
    утверждала «``delete`` на ``public.client`` не выдан» — так требовал план,
    и это ложь о дереве: право стоит с ревизии ``0003``
    (``grant select, insert, update, delete``), а владелец у него назван —
    уборка контура сидом (``seed/loader.py``, ``_WIPE_ORDER``). Узел, красный на
    ВЕРНОМ дереве, чинят снятием, и вместе с ним снимается предмет.

    Предмет здесь другой и он falsifiable: ревизия про объединение НЕ РАСШИРЯЕТ
    и НЕ СУЖАЕТ табличных прав карточки. Сужение (``revoke delete``) было бы
    отдельным решением с отдельной ценой — сид перестал бы убирать контур, если
    однажды поедет под прикладной ролью; спрятать такое решение в диффе про
    объединение нельзя.

    Что объединение не удаляет ни строки, доказывает УЗЕЛ СЧЁТА до и после
    (``test_the_merge_deletes_not_a_single_row``), а не отсутствие права:
    право есть, и именно поэтому тот узел не холост.
    """
    grants = _table_grants(owner, CLIENT)
    assert grants == {"SELECT", "INSERT", "UPDATE", "DELETE"}, (
        f"табличные права на public.client разошлись с тем, что выдала ревизия 0003: "
        f"{sorted(grants)}. Ревизия 0039 их не трогает по обе стороны — и расширение, "
        f"и сужение здесь обязаны быть отдельным решением, а не побочным эффектом"
    )


def test_schema_grants_the_move_right_to_every_declared_edge(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``update`` на колонку-ссылку выдан КАЖДОМУ ребру объявленного списка.

    Сверяется с ``EDGE_TABLES``, а не с памятью: ревизия, выдавшая право четырём
    таблицам из девяти, даёт команду, падающую на пятой, — и падает она в
    середине объединения, когда часть рёбер уже переехала.
    """
    naked = sorted(
        edge.qualified
        for edge in EDGE_TABLES
        if edge.column not in _updatable_columns(owner, edge.qualified)
    )
    assert not naked, (
        f"рёбра без права update на колонку-ссылку: {naked}. Обход EDGE_TABLES "
        f"упадёт на первой такой таблице, оставив объединение наполовину сделанным"
    )


@pytest.mark.slow
def test_the_downgrade_leaves_neither_the_columns_nor_the_rights(migrated_db: str) -> None:
    """Откат ревизии ``0039`` снимает и колонки, и все шесть колоночных прав.

    Ревизия, чей ``downgrade`` оставляет право или колонку, объявляет откат
    существующим и им не является: контур, откатанный до ``0038``, обязан стать
    контуром, в котором объединения карточек не существует ВОВСЕ.

    Маркер ``slow`` — как у узла отката ``test_deal_schema``: узел гоняет
    миграции туда и обратно, и его место в медленной полосе.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_MERGE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            columns = set(_columns(connection, CLIENT))
            constraints = set(_constraints(connection, CLIENT))
            indexes = set(_indexes(connection, CLIENT))
            still_granted = sorted(
                table
                for table in RIGHTS_OF_THE_REVISION
                if "client_id" in _updatable_columns(connection, table)
            )
    finally:
        command.upgrade(cfg, "head")

    assert not (set(MERGE_COLUMNS) & columns), (
        f"откат оставил колонки признака поглощения: {sorted(set(MERGE_COLUMNS) & columns)}"
    )
    left = {MERGED_INTO_FK, MERGED_PAIR_CK, MERGE_NOT_SELF_CK} & constraints
    assert not left, f"откат оставил констрейнты: {sorted(left)}"
    assert MERGED_INTO_IDX not in indexes, "откат оставил частичный индекс"
    assert not still_granted, (
        f"откат оставил право update (client_id): {still_granted}. Право без своей "
        f"команды через фазу становится правом «на всякий случай»"
    )
    assert schema_revision(migrated_db) == schema_head()


# ---------------------------------------------------------------------------
# Команда `client.merge`: одна транзакция, сухой прогон, проверенная обратимость
# ---------------------------------------------------------------------------


def seed_absorbable(
    conn: psycopg.Connection[TupleRow], contour: Contour, *, name: str = "Ветропарк Инжиниринг"
) -> uuid.UUID:
    """Вторая карточка контура — МИМО шины, ответственный ТОТ ЖЕ.

    Ответственный — ``contour.admin``, а не свежая учётка, и это не косметика:
    политика видимости (ревизия ``0005``) ОГРАНИЧИТЕЛЬНАЯ, и карточка чужого
    ответственного невидима админу без ``record_grant``. Первая редакция узлов
    сеяла её через ``test_deal_schema.client_of`` (свой пользователь на карточку)
    и получала ``404`` на объединении — то есть краснела ВИДИМОСТЬЮ, а не
    предметом.

    ``inn`` пустой: ``client_tenant_inn_uq`` уникален per-tenant, и вторая
    карточка с тем же ИНН, что у ``test_bus.seed_client``, упёрлась бы в индекс.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, contour.admin.user_id),
    )
    return client_id


def seed_contact(
    conn: psycopg.Connection[TupleRow], contour: Contour, client_id: uuid.UUID
) -> uuid.UUID:
    """Лицо карточки вместе с идентичностью — МИМО шины."""
    contact_id, identity_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (contact_id, contour.tenant_id, client_id, "Пётр Ветров", "Закупки"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'email', %s)",
        (identity_id, contour.tenant_id, contact_id, f"p-{identity_id.hex[:10]}@example.test"),
    )
    return contact_id


def seed_note(
    conn: psycopg.Connection[TupleRow], contour: Contour, client_id: uuid.UUID
) -> uuid.UUID:
    """Заметка карточки — МИМО шины."""
    note_id = uuid.uuid4()
    conn.execute(
        "insert into public.note"
        " (id, tenant_id, client_id, author_user_id, body, occurred_at, record_class)"
        " values (%s, %s, %s, %s, %s, now(), 'observed')",
        (note_id, contour.tenant_id, client_id, contour.admin.user_id, "Договорились о встрече"),
    )
    return note_id


def edge_counts(conn: psycopg.Connection[TupleRow], client_id: uuid.UUID) -> dict[str, int]:
    """Счёт рёбер карточки по КАЖДОЙ таблице объявленного списка."""
    counts: dict[str, int] = {}
    for edge in EDGE_TABLES:
        row = conn.execute(edge.count_sql, (client_id,)).fetchone()
        counts[edge.qualified] = 0 if row is None else int(row[0])
    return counts


def table_totals(conn: psycopg.Connection[TupleRow], contour: Contour) -> dict[str, int]:
    """Общий счёт строк КАЖДОЙ таблицы-ребра у тенанта — предмет узла CLIENT-08."""
    totals: dict[str, int] = {}
    for edge in EDGE_TABLES:
        row = conn.execute(
            f"select count(*) from {edge.qualified} where tenant_id = %s",
            (contour.tenant_id,),
        ).fetchone()
        totals[edge.qualified] = 0 if row is None else int(row[0])
    return totals


def feed_payload_of(
    conn: psycopg.Connection[TupleRow], contour: Contour, action_id: int
) -> dict[str, Any]:
    """``payload`` строки ленты, написанной шиной по фактам команды."""
    row = conn.execute(
        "select payload from public.history_event"
        " where tenant_id = %s and action_id = %s order by created_at desc limit 1",
        (contour.tenant_id, action_id),
    ).fetchone()
    assert row is not None, "шина не написала строку ленты об объединении"
    return dict(row[0])


async def merge(
    http: AsyncClient, keep_id: uuid.UUID, absorb_id: uuid.UUID, *, key: str | None = None
) -> Any:
    """Объединение через единственный путь записи. Ключ идемпотентности обязателен."""
    return await send(
        http,
        "client.merge",
        {"keep_id": str(keep_id), "absorb_id": str(absorb_id)},
        key=key or f"merge-{uuid.uuid4()}",
    )


@pytest.mark.slow
async def test_the_merge_moves_every_edge_of_the_absorbed_card(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Каждое ребро поглощённой карточки указывает на сохранённую — по КАЖДОЙ таблице.

    Счёт снимается по всем девяти таблицам списка, а не по одной: «переехало» на
    ``public.contact`` не говорит НИЧЕГО про ``app.deal``.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    seed_contact(owner, domain, absorb)
    seed_note(owner, domain, absorb)
    before_absorb = edge_counts(owner, absorb)
    assert sum(before_absorb.values()) > 0, "узел без рёбер на поглощаемой карточке холост"
    before_keep = edge_counts(owner, keep)

    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    after_absorb = edge_counts(owner, absorb)
    left_behind = {name: n for name, n in after_absorb.items() if n}
    assert not left_behind, f"на поглощённой карточке остались рёбра: {left_behind}"
    after_keep = edge_counts(owner, keep)
    for name, count in before_absorb.items():
        assert after_keep[name] == before_keep[name] + count, (
            f"{name}: ребро не доехало до сохранённой карточки"
        )


@pytest.mark.slow
async def test_the_merge_deletes_not_a_single_row(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``CLIENT-08`` в УЗЛЕ, а не в диалоге: счёт строк до и после равен.

    Сравнивается счёт КАЖДОЙ таблицы-ребра у тенанта, а не сумма: убыль в одной
    и прибыль в другой дали бы ту же сумму и прошли бы молча.

    **Узел не холост именно потому, что право ``delete`` у прикладной роли
    ЕСТЬ** (ревизия ``0003`` — см. ``test_the_revision_widened_no_table_right``):
    обработчик, написанный через ``delete`` + ``insert``, физически прошёл бы — и
    покраснел бы здесь.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    seed_contact(owner, domain, absorb)
    seed_note(owner, domain, absorb)
    before = table_totals(owner, domain)

    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    after = table_totals(owner, domain)
    drifted = sorted(
        (name, before[name], after[name]) for name in before if before[name] != after[name]
    )
    assert not drifted, (
        f"объединение изменило ЧИСЛО строк (таблица, было, стало): {drifted}. "
        f"CLIENT-08: ни одна строка не удаляется"
    )


@pytest.mark.slow
async def test_the_absorbed_card_keeps_its_address_and_says_what_happened(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``P10-22``: адрес поглощённой карточки резолвится, а не отвечает 404.

    Экран приезжает планом ``10-24``; здесь проверяется сервер — строка на месте
    и несёт признак с отметкой времени.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    row = owner.execute(
        "select merged_into_id, merged_at from public.client where id = %s", (absorb,)
    ).fetchone()
    assert row is not None, "строка поглощённой карточки исчезла — это удаление, а не объединение"
    assert row[0] == absorb_target(keep), f"признак указывает не на сохранённую карточку: {row[0]}"
    assert row[1] is not None, "отметки времени объединения нет — CLIENT-08 выполнен наполовину"

    seen = await client.get(f"/api/clients/{absorb}", headers={"Origin": ORIGIN})
    assert seen.status_code == 200, (
        f"адрес поглощённой карточки перестал резолвиться ({seen.status_code}). "
        f"Выданная ссылка обязана вести в карточку, которая объясняет, что произошло"
    )


def absorb_target(value: uuid.UUID) -> uuid.UUID:
    """Тождество — чтобы сравнение читалось как утверждение, а не как совпадение."""
    return value


@pytest.mark.slow
async def test_the_revert_returns_every_edge_table_by_table(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат возвращает рёбра КАЖДОЙ таблицы и снимает признак поглощения.

    Проверяется по КАЖДОЙ таблице списка, а не по одной, и это тот же довод, что
    у узла перевода: «откатилось» на ``public.contact`` ничего не говорит про
    ``app.deal``.

    Путь отката — существующий ``action.revert`` через шину, а не обратная
    команда: «две правки складываются в ноль» зелено и у команды, пишущей мимо
    аудита, а предмет узла — обратный дифф из ``audit.change_log``.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    seed_contact(owner, domain, absorb)
    seed_note(owner, domain, absorb)
    before = edge_counts(owner, absorb)

    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    undone = await send(
        client,
        "action.revert",
        {"action_id": done.json()["action_id"], "subject_id": str(keep)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert undone.status_code == 200, undone.text

    assert edge_counts(owner, absorb) == before, (
        "откат вернул не все рёбра: обратный дифф обязан вернуть КАЖДОЕ, "
        "и у каждой таблицы списка для этого есть zz_audit"
    )
    row = owner.execute(
        "select merged_into_id, merged_at from public.client where id = %s", (absorb,)
    ).fetchone()
    assert row == (None, None), f"откат не снял признак поглощения: {row}"


@pytest.mark.slow
async def test_the_dry_run_counts_what_the_command_moves(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Сухой прогон и команда ходят по ОДНОМУ списку — числа обязаны совпасть.

    Два обхода разошлись бы в диалоге: человек увидел бы «1 сделка», а переехало
    бы две. Узел сравнивает ``moves`` предпросмотра с ``moved`` строки ленты —
    то есть предсказание с НАБЛЮДЕНИЕМ, а не одну копию списка с другой.

    Маршрута у предпросмотра в этом плане нет — его кладёт ``10-18``
    (``GET /api/duplicates/preview``); здесь функция зовётся напрямую под тем же
    актором и той же RLS, что у поверхности.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    seed_contact(owner, domain, absorb)
    seed_note(owner, domain, absorb)

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:merge")
    async with database.unit_of_work(actor) as uow:
        predicted = await merge_preview(uow, keep_id=keep, absorb_id=absorb)

    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    observed = feed_payload_of(owner, domain, int(done.json()["action_id"]))
    assert observed["moved"] == predicted.moves, (
        f"сухой прогон и команда разошлись: обещано {predicted.moves}, "
        f"перенесено {observed['moved']}"
    )
    assert predicted.contacts == predicted.moves["public.contact"]
    assert predicted.deals == predicted.moves["app.deal"]
    assert predicted.events == predicted.keeps["public.history_event"], (
        "счётчик записей истории взят не из остающегося — лента переехать не может"
    )


def test_the_dry_run_schema_says_nothing_about_deletion() -> None:
    """Узел НА ОТРИЦАНИЕ: поля про удаление нет ни в каком виде.

    Поле, которого нет, не появится на экране; поле, которое есть, появится в
    первый же день.
    """
    guilty = sorted(
        name
        for name in MergePreview.model_fields
        if any(word in name.lower() for word in ("delete", "remove", "удал", "drop", "wipe"))
    )
    assert not guilty, (
        f"в схеме сухого прогона есть поля про удаление: {guilty}. Диалог обязан "
        f"говорить «ни одна строка не удаляется» — и не иметь, чем сказать обратное"
    )


def test_the_dry_run_tells_what_moves_apart_from_what_stays() -> None:
    """Ответ различает ПЕРЕЕДЕТ и ОСТАНЕТСЯ — иначе экран напечатает ложь.

    Замер плана ``10-17``: три таблицы, ссылающиеся на карточку, — ЖУРНАЛЫ, и
    ``public.history_event`` отказывает в смене ``client_id`` физически
    (``restrict_violation``). Значит счётчик «записей истории» диалога Экрана 39
    описывает то, что ОСТАНЕТСЯ на поглощённой карточке, а не то, что переедет,
    и различить это обязан КОНТРАКТ, а не подпись на экране.

    Узел покраснеет в день, когда ``events`` начнут переезжать: тогда счётчик
    обязан переехать из ``keeps`` в ``moves``, и вместе с ним — слово на экране.
    """
    assert {"moves", "keeps"} <= set(MergePreview.model_fields), (
        "ответ не различает переезжающее и остающееся: экран не сможет сказать правду"
    )
    assert set(edge_names()) == set(MOVING_COUNTERS), (
        "счётчики переезда разошлись с EDGE_TABLES — два обхода вместо одного"
    )
    assert STAYING_COUNTERS == ("public.history_event",), (
        f"источник счётчика записей истории изменился: {STAYING_COUNTERS}. Лента "
        f"переехать не может (замер restrict_violation), и её число обязано "
        f"приезжать из keeps, а не из moves"
    )
    assert set(STAYING_COUNTERS) <= set(JOURNAL_TABLES), (
        "остающееся объявлено не журналом: два дома одного решения"
    )


def test_the_merge_has_no_agent_surface() -> None:
    """Карточки объединяет ЧЕЛОВЕК: агентской поверхности у команды нет вовсе.

    Ни одно требование фазы не просит агента объединять карточки, а довод
    ``custom_field_create.py:8-12`` применим дословно: агент, умеющий слить две
    карточки, сливает карточку клиента с чужой по одному промпт-инжекшну.
    """
    load_all()
    declared = COMMAND_REGISTRY["client.merge"]
    assert declared.Meta.surfaces == frozenset({"api"}), (
        f"у client.merge появилась поверхность агента: {sorted(declared.Meta.surfaces)}"
    )
    assert declared.Meta.idempotency == "required"
    assert declared.Meta.subject.kind == "client"
    assert declared.Meta.reversibility is Reversibility.REVERSIBLE


@pytest.mark.slow
async def test_the_merge_refuses_a_chain_of_merges(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Цепочка объединений — объявленный отказ, а не молчаливое наслоение.

    Поглощённая карточка второй раз не поглощается (``ALREADY_MERGED``), и уже
    поглощённая не может быть сохраняемой стороной (``KEEP_IS_MERGED``): иначе
    «Объединён с …» вело бы в карточку, которая сама объединена, и адрес
    разрешался бы цепочкой неизвестной длины.
    """
    first = seed_client(owner, domain)
    second = seed_absorbable(owner, domain, name="Второй")
    third = seed_absorbable(owner, domain, name="Третий")
    await login(client, domain.admin)
    assert (await merge(client, first, second)).status_code == 200

    again = await merge(client, third, second)
    assert again.status_code == 400, again.text
    assert ALREADY_MERGED in again.text

    onward = await merge(client, second, third)
    assert onward.status_code == 400, onward.text
    assert KEEP_IS_MERGED in onward.text


@pytest.mark.slow
async def test_the_merge_refuses_a_card_merged_with_itself(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Одна карточка направлением не бывает — отказ приходит ДО первой записи."""
    only = seed_client(owner, domain)
    await login(client, domain.admin)
    refused = await merge(client, only, only)
    assert refused.status_code == 400, refused.text
    assert SAME_CARD in refused.text


@pytest.mark.slow
async def test_the_capability_arrives_by_both_halves(
    domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Право выдано ДЕКЛАРАЦИЕЙ и ревизией — половины проверяются порознь.

    Правка одной без другой оставляет дыру ровно с одной стороны и НЕ краснеет
    на узлах, строящих актора руками (Pitfall 8 фазы 6).
    """
    merge_capability = capability("client:merge")
    for role in (Role.ADMIN, Role.HEAD):
        assert merge_capability in capabilities_of(role), (
            f"декларация: роль {role} не получает client:merge — свежий контур ответит Forbidden"
        )
    assert merge_capability not in capabilities_of(Role.MANAGER), (
        "менеджер получил client:merge: объединение меняет ГРАФ контура, а не одну "
        "карточку — тот же класс, что client:import"
    )
    assert merge_capability not in capabilities_of(Role.AGENT), (
        "агент получил client:merge, а поверхности agent у команды нет вовсе — "
        "декоративное право хуже отсутствующего"
    )
    granted = {
        str(row[0])
        for row in owner.execute(
            "select rc.capability from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = any(%s)",
            (domain.tenant_id, ["admin", "head"]),
        )
    }
    assert "client:merge" in granted, (
        "контур: права client:merge нет в app.role_capability — вторая половина "
        "(ревизия 0039) до заведённых тенантов не доехала"
    )


# ---------------------------------------------------------------------------
# ЧТО ВИДИТ ЧЕЛОВЕК ПОСЛЕ ОБЪЕДИНЕНИЯ: пара узлов, и порознь каждый холост
# ---------------------------------------------------------------------------
#
# Узлы ниже заведены планом ``10-24`` и стоят ПАРОЙ намеренно (``T-10-24-01``).
# Порознь каждый зелен у противоположного неправильного решения, и оба решения
# выглядят разумными:
#
# * «адрес резолвится» без «в списке нет» — один клиент виден дважды, и
#   объединение не сделало ровно того, ради чего его нажали;
# * «в списке нет» без «карточка называет объединение» — выданная ссылка ведёт
#   в карточку, неотличимую от обычной, то есть ``P10-22`` исполнен буквой
#   (адрес жив) и нарушен смыслом (карточка молчит о том, что произошло).
#
# Третий узел файла (``…_keeps_its_address_and_says_what_happened``) проверяет
# ПЕРВУЮ половину обещания своего имени — строка на месте и признак стоит в
# базе. ВТОРУЮ половину («says what happened») он не проверял: ответ
# ``GET /api/clients/{id}`` читался только статусом. Её закрывает узел ниже.


@pytest.mark.slow
async def test_the_absorbed_card_is_gone_from_the_client_list(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Поглощённая карточка уходит из списка; сохранённая остаётся.

    Обе половины обязательны. Без первой один клиент виден дважды — то есть
    объединение не сделало того, ради чего его нажали. Без второй узел зелен у
    списка, который после объединения не показывает НИ ОДНУ из двух карточек.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    page = await client.get("/api/clients", params={"limit": 100}, headers={"Origin": ORIGIN})
    assert page.status_code == 200, page.text
    listed = {str(item["id"]) for item in page.json()["items"]}
    assert str(absorb) not in listed, (
        "поглощённая карточка осталась в списке клиентов: один клиент виден дважды, "
        "и объединение не сделало того, ради чего его нажали"
    )
    assert str(keep) in listed, (
        "сохранённая карточка исчезла из списка вместе с поглощённой — "
        "это уже не объединение, а потеря обеих"
    )


@pytest.mark.slow
async def test_the_absorbed_card_names_what_it_was_merged_into(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Карточка поглощённой ГОВОРИТ, с кем объединена и когда.

    ``P10-22`` дословно: «выданная ссылка обязана вести не в „Такой записи
    нет“, а в карточку, которая ОБЪЯСНЯЕТ, что произошло». Объяснить нечем,
    пока ответ карточки о признаке поглощения молчит: имя сохранённой карточки
    и отметка времени лежат в базе, но наружу не выходят ни одним полем.

    Имя берётся тем же правилом, что у списка и у стороны пары-кандидата:
    короткое, а при пустом — юридическое. Человек узнаёт компанию по тому
    имени, которым её зовёт.
    """
    keep = seed_client(owner, domain)
    absorb = seed_absorbable(owner, domain)
    await login(client, domain.admin)
    done = await merge(client, keep, absorb)
    assert done.status_code == 200, done.text

    seen = await client.get(f"/api/clients/{absorb}", headers={"Origin": ORIGIN})
    assert seen.status_code == 200, seen.text
    card = seen.json()
    mark = card.get("merged_into")
    assert mark is not None, (
        "карточка поглощённой молчит об объединении: ответ не несёт признака вовсе, "
        "и экран не может сказать человеку, что произошло с адресом, по которому он пришёл"
    )
    assert mark["id"] == str(keep), f"признак указывает не на сохранённую карточку: {mark}"
    assert mark["name"], "имени сохранённой карточки нет — пометке нечего назвать"
    assert mark["merged_at"], "отметки времени нет — CLIENT-08 требует её, а не флаг"

    kept = await client.get(f"/api/clients/{keep}", headers={"Origin": ORIGIN})
    assert kept.status_code == 200, kept.text
    assert "merged_into" not in kept.json(), (
        "сохранённая карточка несёт ключ признака поглощения: ключ, приехавший со "
        "значением null, означал бы «объединена, сказать нечего»"
    )
