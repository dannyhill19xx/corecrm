"""ACCESS-02: видимость — это ответственный плюс дерево подчинения (D-17).

Четыре утверждения, и ни одно не выводится из остальных:

1. **Менеджер видит своих, руководитель — своих и подчинённых.** Строка ACCESS-02
   карты валидации.
2. **Администратор не имеет обхода.** Он видит всё потому, что он корень дерева,
   а не потому, что у него роль. Второй администратор, не поставленный в дерево,
   не видит ничего — и это правильное поведение, а не дефект.
3. **Предикат живёт НИЖЕ уровня кода.** Запрос, забывший фильтр, обязан вернуть
   ноль строк: модель, которая держится на дисциплине авторов запросов, ломается
   на первом же новом запросе.
4. **План остаётся индексным на большом профиле.** Замыкание материализовано
   ровно затем, чтобы рекурсия не исполнялась на строку (§ Anti-Patterns).

Тесты идут через настоящий PostgreSQL и роль ``corecrm_app``: половина
проверяемых свойств живёт в политиках, и на владельце-суперпользователе они не
действуют вовсе.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.authz import Forbidden
from corecrm.app.bus import CommandBus, CommandRejected, SubjectNotFound
from corecrm.app.commands.access_grant import GrantRecordAccess
from corecrm.app.commands.access_revoke import RevokeRecordAccess
from corecrm.app.commands.user_set_manager import CYCLE_REJECTED, SetUserManager
from corecrm.app.queries.clients import list_clients
from corecrm.app.queries.facets import responsible_facet
from corecrm.app.queries.search import lookup_clients, search_clients
from corecrm.app.queries.team import (
    active_grants,
    manager_change_impact,
    team_tree,
    visible_record_count,
)
from corecrm.domain.access import is_visible
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Столько клиентов заводится «профилю объёма» для проверки плана запроса.
#: 200 недостаточно: таблица в шесть страниц читается последовательно дешевле,
#: чем по индексу, и Seq Scan на ней — правильный выбор планировщика, а не дефект
#: предиката. Измерено при исполнении плана 01-09, результат в SUMMARY.
LARGE_PROFILE = 20_000


@dataclass(frozen=True, slots=True)
class Tree:
    """Контур с деревом подчинения: корень → руководитель → два менеджера.

    ``outsider`` — второй администратор, НЕ поставленный в дерево. Он нужен не
    для симметрии: именно он отличает «видимость от дерева» от «видимости от
    роли», и без него обе модели дают одинаковый результат на всех остальных
    проверках.
    """

    tenant: TenantId
    root: Actor
    head: Actor
    left: Actor
    right: Actor
    outsider: Actor
    of: dict[UserId, set[ClientId]]

    @property
    def everyone(self) -> tuple[Actor, ...]:
        return (self.root, self.head, self.left, self.right, self.outsider)


def _with_credentials(url: str, user: str, password: str) -> str:
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"


@pytest.fixture
def app_role_url(migrated_db: str) -> str:
    """DSN роли приложения: политики на владельце-суперпользователе не действуют."""
    password = f"vis{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return _with_credentials(migrated_db, APP_ROLE, password)


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=2)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им тест СМОТРИТ на замыкание, а не правит его."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _actor(tenant: TenantId) -> Actor:
    return Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=tenant,
        capabilities=frozenset({"client:read"}),
    )


@pytest.fixture
async def tree(database: Database) -> AsyncIterator[Tree]:
    """Дерево из четырёх человек плюс администратор вне дерева.

    Клиенты заводятся от имени корня: он видит всё поддерево, поэтому проходит
    ``WITH CHECK`` политики видимости. Это же и первое доказательство того, что
    политика двусторонняя — записать запись «мимо себя» нельзя.
    """
    tenant = TenantId(uuid.uuid4())
    root, head, left, right, outsider = (_actor(tenant) for _ in range(5))
    names = {
        root.id: "Корень Дерева",
        head.id: "Руководитель Отдела",
        left.id: "Менеджер Левый",
        right.id: "Менеджер Правый",
        outsider.id: "Администратор Вне Дерева",
    }
    of: dict[UserId, set[ClientId]] = {actor.id: set() for actor in (root, head, left, right)}
    of[outsider.id] = set()

    base = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
    async with database.unit_of_work(root) as connection:
        await connection.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(tenant), f"t-{tenant.hex[:12]}", "Тенант видимости"),
        )
        # Порядок обязателен: композитный ключ на manager_id требует, чтобы
        # руководитель уже существовал.
        for actor, manager in (
            (root, None),
            (head, root),
            (left, head),
            (right, head),
            (outsider, None),
        ):
            await connection.execute(
                "insert into app.app_user (id, tenant_id, email, display_name, manager_id)"
                " values (%s, %s, %s, %s, %s)",
                (
                    str(actor.id),
                    str(tenant),
                    f"u-{actor.id.hex[:12]}@example.test",
                    names[actor.id],
                    None if manager is None else str(manager.id),
                ),
            )

        # По одному клиенту корню и руководителю, два левому, один правому.
        # У администратора вне дерева клиентов НЕТ: он обязан видеть ноль, и это
        # не должно объясняться тем, что «его записи просто не завели».
        plan: tuple[tuple[Actor, str, str], ...] = (
            (root, "ООО «Корневой Клиент»", "7707083893"),
            (head, "ООО «Клиент Руководителя»", "4587812803"),
            (left, "ООО «Левый Первый»", None),
            (left, "ООО «Левый Второй»", None),
            (right, "ООО «Правый Единственный»", None),
        )
        for index, (responsible, legal_name, inn) in enumerate(plan):
            client_id = ClientId(uuid.uuid4())
            await connection.execute(
                "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
                " responsible_user_id, last_activity_at) values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    str(client_id),
                    str(tenant),
                    legal_name,
                    legal_name.split("«")[1].rstrip("»"),
                    inn,
                    str(responsible.id),
                    base - timedelta(days=index),
                ),
            )
            of[responsible.id].add(client_id)

    yield Tree(tenant, root, head, left, right, outsider, of)


async def visible_ids(database: Database, actor: Actor) -> set[ClientId]:
    """Идентификаторы клиентов, которые актор действительно видит в списке."""
    async with database.unit_of_work(actor) as connection:
        page = await list_clients(connection, limit=100)
    return {ClientId(item.id) for item in page.items}


# ---------------------------------------------------------------------------
# ACCESS-02 — дерево подчинения
# ---------------------------------------------------------------------------


async def test_subtree_visibility(database: Database, tree: Tree) -> None:
    """Строка ACCESS-02: руководитель видит своих и подчинённых, менеджер — только своих."""
    left_only = tree.of[tree.left.id]
    right_only = tree.of[tree.right.id]
    head_subtree = tree.of[tree.head.id] | left_only | right_only
    everything = head_subtree | tree.of[tree.root.id]

    assert await visible_ids(database, tree.left) == left_only, (
        "менеджер видит записи, за которые не отвечает"
    )
    assert await visible_ids(database, tree.right) == right_only

    assert await visible_ids(database, tree.head) == head_subtree, (
        "руководитель видит не всё своё поддерево"
    )
    assert await visible_ids(database, tree.root) == everything, "корень дерева видит не всё"

    # Соседи по дереву друг друга не видят: «руководитель» — это направление
    # вверх, а не общая ветка.
    assert not (await visible_ids(database, tree.left) & right_only)


async def test_admin_outside_the_tree_sees_nothing(database: Database, tree: Tree) -> None:
    """У администратора нет обхода видимости — он видит по дереву, как все.

    Тест несущий именно для роли: если бы видимость давала роль, то заведение
    второго администратора молча открывало бы весь контур. Здесь администратор
    вне дерева видит ноль записей при пяти существующих.
    """
    assert await visible_ids(database, tree.outsider) == set()

    # И не по причине «ничего не завели»: корень в том же контуре видит пять.
    assert len(await visible_ids(database, tree.root)) == 5


async def test_the_domain_mirror_agrees_with_the_database(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """``domain.access.is_visible`` предсказывает ровно то, что делает политика.

    Зеркало не заменяет политику и не может её заменить. Оно существует затем,
    чтобы утверждение «видимость работает» опиралось на модель, а не только на
    наблюдение: тест, сверяющий выдачу саму с собой, зелёный и при выключенном
    предикате.
    """
    responsible_of = {
        ClientId(row[0]): UserId(row[1])
        for row in owner.execute(
            "select id, responsible_user_id from public.client where tenant_id = %s",
            (str(tree.tenant),),
        )
    }
    assert len(responsible_of) == 5

    for actor in tree.everyone:
        subtree = {
            UserId(row[0])
            for row in owner.execute(
                "select descendant_id from app.user_subtree"
                " where tenant_id = %s and ancestor_id = %s",
                (str(tree.tenant), str(actor.id)),
            )
        }
        assert actor.id in subtree, "пара (x, x, 0) обязана быть в замыкании"

        predicted = {
            client_id
            for client_id, responsible in responsible_of.items()
            if is_visible(actor, responsible, subtree, grants=())
        }
        assert predicted == await visible_ids(database, actor), (
            f"модель и политика разошлись для {actor.id}"
        )


# ---------------------------------------------------------------------------
# Предикат ниже уровня кода
# ---------------------------------------------------------------------------


async def test_a_query_that_forgets_the_filter_still_returns_nothing(
    database: Database, tree: Tree
) -> None:
    """Запрос без единого условия видимости обязан вернуть только видимое.

    Это и есть смысл RESTRICTIVE-политики: модель, живущая в коде запросов,
    корректна ровно до первого нового запроса, который про неё не знает. Здесь
    запрос написан максимально «наивно» — ни фильтра по ответственному, ни
    ``app.can_see``, ни даже условия по тенанту.
    """
    for actor, expected in (
        (tree.left, len(tree.of[tree.left.id])),
        (tree.head, 4),
        (tree.root, 5),
        (tree.outsider, 0),
    ):
        async with database.unit_of_work(actor) as connection:
            cursor = await connection.execute("select count(*) from public.client")
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] == expected, (
            f"наивный запрос вернул {row[0]} строк вместо {expected} для {actor.id}: "
            "предикат видимости живёт в коде, а не в базе"
        )


async def test_the_child_tables_inherit_the_visibility_of_their_client(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """Лицо, заметка и запись ленты видны ровно тогда, когда виден их клиент.

    Без этого модель протекала бы через ленту: строка ``history_event`` хранит
    заголовок и тело правки, то есть знает о записи больше, чем сама запись.
    """
    left_client = next(iter(tree.of[tree.left.id]))
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (uuid.uuid4(), str(tree.tenant), str(left_client), "Иванов Иван", "директор"),
    )
    owner.execute(
        "insert into public.note (id, tenant_id, client_id, author_user_id, body, record_class)"
        " values (%s, %s, %s, %s, %s, 'observed')",
        (uuid.uuid4(), str(tree.tenant), str(left_client), str(tree.left.id), "Заметка"),
    )
    owner.execute(
        "insert into public.history_event (id, tenant_id, client_id, occurred_at, source_kind,"
        " actor_kind, record_class, title) values (%s, %s, %s, now(), 'note', 'human',"
        " 'observed', %s)",
        (uuid.uuid4(), str(tree.tenant), str(left_client), "Заголовок ленты"),
    )

    seen = ((tree.left, 1), (tree.head, 1), (tree.right, 0), (tree.outsider, 0))
    for table in ("public.contact", "public.note", "public.history_event"):
        for actor, expected in seen:
            async with database.unit_of_work(actor) as connection:
                cursor = await connection.execute(f"select count(*) from {table}")
                row = await cursor.fetchone()
            assert row is not None
            assert row[0] == expected, f"{table}: {actor.id} видит {row[0]} вместо {expected}"


# ---------------------------------------------------------------------------
# Временный доступ (ACCESS-03 закрывает план 01-12; здесь проверяется предикат)
# ---------------------------------------------------------------------------


async def test_a_temporary_grant_widens_visibility_and_expires_by_itself(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """Третья ветка ``app.can_see``: выдача действует, истекает и отзывается.

    Непроверенная ветка предиката безопасности — это ветка, о поломке которой
    узнают по последствиям. Команды выдачи и отзыва приезжают планом 01-12;
    здесь проверяется сам предикат, поэтому строка пишется владельцем.

    Истечение проверяется **без единого фонового джоба**: срок стоит в предикате
    (допущение A9). Джоб, который не запустился, оставляет доступ действующим, и
    обнаруживается это по факту.
    """
    hidden = next(iter(tree.of[tree.right.id]))
    assert hidden not in await visible_ids(database, tree.left)

    grant_id = uuid.uuid4()
    owner.execute(
        "insert into app.record_grant (id, tenant_id, subject_kind, subject_id,"
        " grantee_user_id, granted_by, reason, valid_to)"
        " values (%s, %s, 'client', %s, %s, %s, %s, now() + interval '1 hour')",
        (
            grant_id,
            str(tree.tenant),
            str(hidden),
            str(tree.left.id),
            str(tree.head.id),
            "Передача клиента на время отпуска",
        ),
    )
    assert hidden in await visible_ids(database, tree.left), "выданный доступ не подействовал"

    # Истечение: срок в прошлом, ни одного джоба.
    owner.execute(
        "update app.record_grant set valid_from = now() - interval '2 hours',"
        " valid_to = now() - interval '1 minute' where id = %s",
        (grant_id,),
    )
    assert hidden not in await visible_ids(database, tree.left), "истёкший доступ всё ещё действует"

    # Отзыв действует немедленно и на действующем сроке.
    owner.execute(
        "update app.record_grant set valid_from = now() - interval '1 hour',"
        " valid_to = now() + interval '1 hour', revoked_at = null where id = %s",
        (grant_id,),
    )
    assert hidden in await visible_ids(database, tree.left)
    owner.execute("update app.record_grant set revoked_at = now() where id = %s", (grant_id,))
    assert hidden not in await visible_ids(database, tree.left), "отзыв не подействовал сразу"


# ---------------------------------------------------------------------------
# Фасет «Ответственный» — Pitfall 7
# ---------------------------------------------------------------------------


async def test_the_responsible_facet_holds_only_the_subtree(database: Database, tree: Tree) -> None:
    """Фасет = поддерево спрашивающего ∩ владельцы ВИДИМЫХ записей.

    Полный список сотрудников в выпадающем фильтре — оракул: он раскрывает, что
    у коллеги есть клиенты, даже если ни один из них не виден (Pitfall 7).
    """
    async with database.unit_of_work(tree.head) as connection:
        options = await responsible_facet(connection)
    assert {option.user_id for option in options} == {
        uuid.UUID(str(tree.head.id)),
        uuid.UUID(str(tree.left.id)),
        uuid.UUID(str(tree.right.id)),
    }
    assert uuid.UUID(str(tree.root.id)) not in {option.user_id for option in options}, (
        "фасет раскрыл человека НАД спрашивающим"
    )
    assert uuid.UUID(str(tree.outsider.id)) not in {option.user_id for option in options}


async def test_the_facet_of_a_lone_manager_is_empty(database: Database, tree: Tree) -> None:
    """Один человек в фасете — это не фильтр, а подпись «вы».

    Функция возвращает пустой список, и UI не рендерит фасет вовсе. Пустой
    выпадающий список был бы хуже отсутствия: он сообщает, что фильтр существует.
    """
    async with database.unit_of_work(tree.left) as connection:
        options = await responsible_facet(connection)
    assert options == []

    async with database.unit_of_work(tree.outsider) as connection:
        assert await responsible_facet(connection) == []


# ---------------------------------------------------------------------------
# Поиск и пикер ссылок
# ---------------------------------------------------------------------------


async def test_search_is_bounded_by_visibility(database: Database, tree: Tree) -> None:
    """Поиск ищет в границах видимости и не подтверждает существование чужого."""
    async with database.unit_of_work(tree.right) as connection:
        mine = await search_clients(connection, query="Правый")
        foreign = await search_clients(connection, query="Левый")
        by_inn = await search_clients(connection, query="7707083893")

    assert len(mine.items) == 1
    assert foreign.items == [], "поиск нашёл клиента, которого спрашивающий не видит"
    assert by_inn.items == [], "поиск по ИНН подтвердил существование невидимой записи"

    async with database.unit_of_work(tree.head) as connection:
        assert len((await search_clients(connection, query="Левый")).items) == 2


async def test_the_reference_lookup_is_bounded_by_visibility(
    database: Database, tree: Tree
) -> None:
    """Источник пикера ссылок ограничен теми же границами (UI-SPEC § Экран 3, D-18 правило 7)."""
    async with database.unit_of_work(tree.right) as connection:
        assert (await lookup_clients(connection, query="Левый")).items == []
        assert len((await lookup_clients(connection, query="Правый")).items) == 1


# ---------------------------------------------------------------------------
# План запроса
# ---------------------------------------------------------------------------


@pytest.fixture
async def large_profile(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> AsyncIterator[Tree]:
    """Профиль объёма: столько клиентов, чтобы последовательное чтение перестало быть дешёвым.

    Загрузка идёт владельцем с погашённым триггером аудита — тот же приём, что
    Pitfall 4 предписывает загрузчику сида: служебная операция выключает триггер
    на время своей работы, а не ослабляет его.
    """
    owner.execute("alter table public.client disable trigger zz_audit")
    try:
        owner.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name,"
            " responsible_user_id, last_activity_at)"
            " select gen_random_uuid(), %s::uuid, 'ООО «Объём ' || i || '»', 'О' || i,"
            "        case when i %% 2 = 0 then %s::uuid else %s::uuid end,"
            "        now() - (i || ' minutes')::interval"
            "   from generate_series(1, %s) as g(i)",
            (str(tree.tenant), str(tree.left.id), str(tree.right.id), LARGE_PROFILE),
        )
    finally:
        owner.execute("alter table public.client enable trigger zz_audit")
    owner.execute("analyze public.client")
    owner.execute("analyze app.user_subtree")
    yield tree


async def test_the_list_plan_stays_indexed_on_the_large_profile(
    database: Database, large_profile: Tree
) -> None:
    """``T-01-09-08``. Замыкание материализовано, поэтому план остаётся индексным.

    Проверяется ОТСУТСТВИЕ ``Seq Scan`` по ``public.client`` и присутствие
    именно того индекса, под который написан порядок сортировки списка. Без
    материализации замыкания предикат содержал бы рекурсивный CTE, который
    исполняется на строку, и никакой индекс бы не помог.
    """
    async with database.unit_of_work(large_profile.head) as connection:
        cursor = await connection.execute(
            "explain (analyze)"
            " select c.id from public.client c"
            "  where c.archived_at is null"
            "  order by c.last_activity_at desc nulls last, c.id desc"
            "  limit 31"
        )
        plan = "\n".join(str(row[0]) for row in await cursor.fetchall())

    assert "Seq Scan on client" not in plan, (
        f"предикат видимости уронил план в полный проход:\n{plan}"
    )
    assert "client_tenant_activity_idx" in plan, (
        f"порядок списка перестал опираться на свой индекс:\n{plan}"
    )


# ---------------------------------------------------------------------------
# ACCESS-03 — временный доступ через команды (план 01-12)
#
# Выше проверена сама ветка предиката: строку писал владелец. Ниже — продуктовый
# путь целиком: команда, право, журнал действий, аудит и лента. Разница
# существенная, и она уже стоила проекту одного дефекта: предикат, работающий на
# строке, вставленной суперпользователем, ничего не говорит о том, что
# прикладная роль вообще может эту строку вставить.
# ---------------------------------------------------------------------------

#: Столько живёт выдача в тесте самоистечения и столько ждём сверх срока.
#:
#: Истечение проверяется НАСТОЯЩИМ течением времени, а не правкой ``valid_to`` в
#: прошлое. Правка строки доказала бы, что предикат читает колонку; вопрос
#: требования ACCESS-03 другой — «истекает ли доступ САМ, без чьего-либо
#: участия». Ответ на него даёт только пауза, в течение которой никто ничего не
#: делает: ни джоб, ни тест, ни приложение.
GRANT_HORIZON_SECONDS = 2
GRANT_WAIT_SECONDS = 3.0

#: Столько ждём возврата управления из перестроения дерева. Цикл в ``manager_id``
#: без клаузы ``CYCLE`` даёт бесконечную рекурсию, то есть обычный UPDATE
#: ЗАВИСАЕТ (план 01-09). Утверждение теста — сам факт возврата в этот срок.
CYCLE_TIMEOUT_SECONDS = 20.0


def with_capabilities(actor: Actor, *capabilities: str) -> Actor:
    """Тот же человек с дополнительными правами.

    Именно тот же: ``id`` и ``tenant`` сохраняются, потому что от них зависит
    ``app.actor_id`` в транзакции, то есть вся видимость. Меняется только
    посчитанное множество прав — ровно так же, как его считает ``api/deps.py``
    для настоящей сессии.
    """
    return dataclasses.replace(actor, capabilities=actor.capabilities | frozenset(capabilities))


def grantor(actor: Actor) -> Actor:
    return with_capabilities(actor, "access_grant:create", "access_grant:revoke")


async def db_now(database: Database, actor: Actor) -> datetime:
    """Время ГЛАЗАМИ БАЗЫ.

    Срок выдачи считается от него, а не от часов процесса: предикат сравнивает
    ``now()`` базы, и расхождение часов хоста и контейнера превратило бы тест
    самоистечения в мигающий.
    """
    async with database.unit_of_work(actor) as connection:
        cursor = await connection.execute("select now()")
        row = await cursor.fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


async def grant_access(
    database: Database,
    granted_by: Actor,
    *,
    subject: ClientId,
    grantee: Actor,
    valid_to: datetime,
    reason: str = "Показать клиента коллеге на время отпуска ответственного",
) -> None:
    await CommandBus(database).execute(
        GrantRecordAccess(
            subject_id=subject,
            grantee_user_id=grantee.id,
            valid_to=valid_to,
            reason=reason,
        ),
        grantor(granted_by),
        idempotency_key=f"grant-{uuid.uuid4()}",
    )


async def grant_rows(
    owner: psycopg.Connection[TupleRow], tenant: TenantId
) -> list[tuple[object, ...]]:
    return list(
        owner.execute(
            "select id, subject_id, grantee_user_id, reason, valid_to, revoked_at"
            "  from app.record_grant where tenant_id = %s order by created_at",
            (str(tenant),),
        )
    )


async def test_grant_expires_by_itself(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка ACCESS-03: выданный доступ истекает САМ, без единого фонового джоба.

    Ключевое утверждение — последнее: после того как запись перестала быть
    видимой, строка выдачи **не изменилась**. Ни ``revoked_at``, ни ``valid_to``
    никто не трогал; изменилось только время. Это и отличает «истекает по
    предикату» от «истекает, потому что кто-то прибрался»: джоб, который не
    запустился, оставляет доступ действующим, и обнаруживается это по факту.
    """
    hidden = next(iter(tree.of[tree.right.id]))
    assert hidden not in await visible_ids(database, tree.left)

    started = await db_now(database, tree.head)
    await grant_access(
        database,
        tree.head,
        subject=hidden,
        grantee=tree.left,
        valid_to=started + timedelta(seconds=GRANT_HORIZON_SECONDS),
    )
    assert hidden in await visible_ids(database, tree.left), "выданный доступ не подействовал"

    before = await grant_rows(owner, tree.tenant)
    await asyncio.sleep(GRANT_WAIT_SECONDS)

    assert hidden not in await visible_ids(database, tree.left), (
        "истёкший доступ всё ещё действует: срок не участвует в предикате"
    )
    assert await grant_rows(owner, tree.tenant) == before, (
        "строку выдачи кто-то изменил — значит доступ истёк не сам"
    )


async def test_revoke_is_immediate(database: Database, tree: Tree) -> None:
    """Строка ACCESS-03: отзыв действует на следующем же запросе.

    Никакой паузы между отзывом и проверкой нет намеренно: «немедленно» — это
    утверждение о следующем запросе, а не о минуте.
    """
    hidden = next(iter(tree.of[tree.right.id]))
    started = await db_now(database, tree.head)
    await grant_access(
        database,
        tree.head,
        subject=hidden,
        grantee=tree.left,
        valid_to=started + timedelta(hours=1),
    )
    assert hidden in await visible_ids(database, tree.left)

    async with database.unit_of_work(tree.head) as connection:
        cursor = await connection.execute(
            "select id from app.record_grant where subject_id = %s", (str(hidden),)
        )
        row = await cursor.fetchone()
    assert row is not None

    await CommandBus(database).execute(
        RevokeRecordAccess(grant_id=row[0], subject_id=hidden), grantor(tree.head)
    )

    assert hidden not in await visible_ids(database, tree.left), "отзыв не подействовал сразу"


async def test_cannot_grant_access_to_an_invisible_record(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """``T-01-12-01``: выдача не становится способом узнать о существовании записи.

    Оба отказа сравниваются **целиком** — тип исключения и текст, — а не «оба
    упали». Разный текст вернул бы оракул тем же путём, которым его выгнали:
    подставляя идентификаторы, можно было бы перечислить контур, не увидев ни
    одной записи.
    """
    foreign = next(iter(tree.of[tree.right.id]))
    nowhere = ClientId(uuid.uuid4())
    valid_to = await db_now(database, tree.left) + timedelta(hours=1)

    denials: list[tuple[type[BaseException], str]] = []
    for subject in (foreign, nowhere):
        with pytest.raises(SubjectNotFound) as denial:
            await grant_access(
                database, tree.left, subject=subject, grantee=tree.right, valid_to=valid_to
            )
        denials.append((type(denial.value), str(denial.value)))

    assert denials[0] == denials[1], f"чужая запись и несуществующая отвечают по-разному: {denials}"
    assert await grant_rows(owner, tree.tenant) == [], "неудавшаяся выдача оставила строку"


async def test_a_grant_without_a_reason_is_rejected_before_it_reaches_the_database(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Зачем» обязательно, и отказ приходит из модели команды, а не из БД.

    Модель — та же самая, которой FastAPI валидирует тело запроса
    (``api/commands.py`` подставляет её в аннотацию обработчика), поэтому эти же
    случаи дают на поверхности 422. Проверка формы стоит здесь потому, что
    ``NOT NULL`` в колонке ловит только отсутствие значения: «ок» прошло бы.
    """
    subject = next(iter(tree.of[tree.head.id]))
    valid_to = await db_now(database, tree.head) + timedelta(hours=1)
    common = {"subject_id": subject, "grantee_user_id": tree.left.id, "valid_to": valid_to}

    for reason in ("", "   ", "ок", "аудит"):
        with pytest.raises(ValidationError):
            GrantRecordAccess(reason=reason, **common)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        GrantRecordAccess(**common)  # type: ignore[arg-type]

    assert await grant_rows(owner, tree.tenant) == []


async def test_a_grant_that_has_already_expired_is_not_a_grant(
    database: Database, tree: Tree
) -> None:
    """Срок в прошлом отвергается моделью, а не CHECK-ограничением.

    Без этой проверки ``valid_to < valid_from`` уронил бы ограничение
    ``record_grant_period_check``, то есть человек получил бы 500 там, где ошибка
    целиком в его вводе.
    """
    subject = next(iter(tree.of[tree.head.id]))
    past = await db_now(database, tree.head) - timedelta(minutes=1)
    with pytest.raises(ValidationError):
        GrantRecordAccess(
            subject_id=subject,
            grantee_user_id=tree.left.id,
            valid_to=past,
            reason="Разбор старого обращения по просьбе руководителя",
        )


async def test_the_grant_and_its_reason_land_in_the_audit_trail(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """``T-01-12-04``: выдача без следа невозможна.

    Три независимых утверждения: строка ``app.action_log`` с именем команды,
    строка ``audit.change_log`` по ``app.record_grant`` со **связанным**
    ``action_id`` и «зачем» внутри параметров действия. Первое даёт «кто и
    когда», второе — «что именно изменилось», третье — «почему».
    """
    subject = next(iter(tree.of[tree.right.id]))
    reason = "Передача клиента на время отпуска ответственного"
    await grant_access(
        database,
        tree.head,
        subject=subject,
        grantee=tree.left,
        valid_to=await db_now(database, tree.head) + timedelta(hours=1),
        reason=reason,
    )

    action = owner.execute(
        "select id, command, subject_kind, subject_id, params, outcome"
        "  from app.action_log where tenant_id = %s and command = 'access.grant'",
        (str(tree.tenant),),
    ).fetchone()
    assert action is not None, "выдача не попала в журнал действий"
    assert action[2] == "client" and str(action[3]) == str(subject)
    assert action[4]["reason"] == reason, "«зачем» не доехало до журнала"
    assert action[5] == "ok"

    changes = owner.execute(
        "select action_id, op from audit.change_log where tenant_id = %s and table_name = %s",
        (str(tree.tenant), "app.record_grant"),
    ).fetchall()
    assert len(changes) == 1, f"триггер zz_audit не сработал на выдаче: {changes}"
    assert changes[0][0] == action[0], "правка не связана с действием, которое её сделало"
    # `op` — один символ (`char(1) check (op in ('I','U','D'))`, ревизия 0004).
    assert changes[0][1] == "I"

    feed = owner.execute(
        "select tool, client_id from public.history_event"
        " where tenant_id = %s and tool = 'access.grant'",
        (str(tree.tenant),),
    ).fetchall()
    assert len(feed) == 1, "выдача не появилась в ленте записи"
    assert str(feed[0][1]) == str(subject)


async def test_granting_requires_the_capability_and_leaves_nothing_behind(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """Право проверяется ДО транзакции: отказ не оставляет ни строки, ни журнала."""
    subject = next(iter(tree.of[tree.head.id]))
    valid_to = await db_now(database, tree.head) + timedelta(hours=1)

    with pytest.raises(Forbidden):
        await CommandBus(database).execute(
            GrantRecordAccess(
                subject_id=subject,
                grantee_user_id=tree.right.id,
                valid_to=valid_to,
                reason="Нужен доступ для разбора обращения",
            ),
            tree.left,
            idempotency_key=f"grant-{uuid.uuid4()}",
        )

    assert await grant_rows(owner, tree.tenant) == []
    journal = owner.execute(
        "select count(*) from app.action_log where tenant_id = %s", (str(tree.tenant),)
    ).fetchone()
    assert journal is not None and journal[0] == 0, (
        "отказ по правам попал в журнал действий — значит проверка стоит после begin_action"
    )


# ---------------------------------------------------------------------------
# Дерево подчинения: смена руководителя, цикл и предупреждение до сохранения
# ---------------------------------------------------------------------------


async def test_setting_a_manager_rejects_a_cycle_instead_of_hanging(
    database: Database, tree: Tree, owner: psycopg.Connection[TupleRow]
) -> None:
    """Кольцо в дереве отвергается командой, а не «переживается» перестроением.

    Клауза ``CYCLE`` (план 01-09) снимает ЗАВИСАНИЕ, но не проблему: цикл
    остаётся в данных, а замыкание молча становится неполным — А видит Б, Б
    видит А, и ни один из них не видит остальных своих подчинённых. Поэтому
    отказ обязан прийти **до** UPDATE.

    Утверждений два, и оба несущие: (1) управление возвращается в срок — то есть
    зависания нет; (2) дерево не изменилось — то есть отказ настоящий, а не
    «упало после того, как записало».
    """
    before = owner.execute(
        "select id, manager_id from app.app_user where tenant_id = %s order by id",
        (str(tree.tenant),),
    ).fetchall()

    async def reparent() -> None:
        await CommandBus(database).execute(
            SetUserManager(user_id=tree.head.id, manager_id=tree.left.id),
            with_capabilities(tree.root, "user:update"),
        )

    with pytest.raises(CommandRejected) as rejection:
        await asyncio.wait_for(reparent(), timeout=CYCLE_TIMEOUT_SECONDS)
    assert CYCLE_REJECTED in str(rejection.value)

    assert (
        owner.execute(
            "select id, manager_id from app.app_user where tenant_id = %s order by id",
            (str(tree.tenant),),
        ).fetchall()
        == before
    ), "отвергнутая смена руководителя всё-таки изменила дерево"


async def test_a_person_cannot_become_their_own_manager(database: Database, tree: Tree) -> None:
    """Петля длиной один — тот же цикл. Пара ``(x, x, 0)`` в замыкании его и ловит."""
    with pytest.raises(CommandRejected):
        await CommandBus(database).execute(
            SetUserManager(user_id=tree.left.id, manager_id=tree.left.id),
            with_capabilities(tree.root, "user:update"),
        )


async def test_moving_a_person_moves_what_their_former_manager_sees(
    database: Database, tree: Tree
) -> None:
    """Смена руководителя переносит видимость — и переносит её у РУКОВОДИТЕЛЯ.

    Утверждение, которое легко записать наоборот: у самого переставляемого
    человека видимость не меняется вовсе. ``user_subtree`` связывает предка с
    потомком, а смена ``manager_id`` меняет предков, а не потомков — то есть
    видит по-другому тот, кто был руководителем, а не тот, кого переставили.
    """
    moved = tree.of[tree.right.id]
    assert moved <= await visible_ids(database, tree.head)
    seen_by_the_moved_person = await visible_ids(database, tree.right)

    await CommandBus(database).execute(
        SetUserManager(user_id=tree.right.id, manager_id=tree.root.id),
        with_capabilities(tree.root, "user:update"),
    )

    assert not (moved & await visible_ids(database, tree.head)), (
        "прежний руководитель всё ещё видит записи переставленного человека"
    )
    assert moved <= await visible_ids(database, tree.root), "корень дерева потерял записи"
    assert await visible_ids(database, tree.right) == seen_by_the_moved_person, (
        "переставленный человек стал видеть иначе — а его собственное поддерево не менялось"
    )


async def test_the_cost_of_a_manager_change_is_known_before_saving(
    database: Database, tree: Tree
) -> None:
    """Инлайновое предупреждение считается ДО правки и называет того, кто теряет.

    Формулировка § Экрана 7 («{Имя} перестанет видеть {N} записей») применима
    только к прежнему руководителю: у переставляемого человека видимость не
    меняется. Разбор — в докстроке ``app/queries/team.py``.
    """
    async with database.unit_of_work(with_capabilities(tree.root, "user:update")) as connection:
        impact = await manager_change_impact(
            connection, user_id=tree.right.id, new_manager_id=tree.root.id
        )
    assert impact is not None
    assert impact.user_id == uuid.UUID(str(tree.head.id)), "предупреждение назвало не того человека"
    assert impact.records == len(tree.of[tree.right.id])

    # Перестановка внутрь собственного поддерева ничего не отнимает: прежний
    # руководитель продолжает видеть человека через нового.
    async with database.unit_of_work(with_capabilities(tree.root, "user:update")) as connection:
        inside = await manager_change_impact(
            connection, user_id=tree.right.id, new_manager_id=tree.left.id
        )
    assert inside is None


# ---------------------------------------------------------------------------
# Экран 7: дерево, счётчик и сводка выдач — в границах видимости спрашивающего
# ---------------------------------------------------------------------------


async def test_the_team_tree_is_bounded_by_the_visibility_of_the_asker(
    database: Database, tree: Tree
) -> None:
    """``T-01-12-05``: дерево не раскрывает штат за пределами поддерева.

    Полный список сотрудников на экране «Команда» — та же утечка, что полный
    список в фасете «Ответственный» (Pitfall 7), только крупнее: он раскрывает
    оргструктуру целиком любому, у кого есть ``user:read``, — а это и
    руководитель, не только админ.
    """
    async with database.unit_of_work(tree.head) as connection:
        seen = await team_tree(connection)
    assert {node.user_id for node in seen} == {
        uuid.UUID(str(actor.id)) for actor in (tree.head, tree.left, tree.right)
    }
    assert uuid.UUID(str(tree.root.id)) not in {node.user_id for node in seen}, (
        "дерево раскрыло человека НАД спрашивающим"
    )

    # Глубина отсчитывается от спрашивающего: она же задаёт отступ 24px на
    # уровень (§ Экран 7), и считать её в браузере значило бы считать её дважды.
    depth_of = {node.user_id: node.depth for node in seen}
    assert depth_of[uuid.UUID(str(tree.head.id))] == 0
    assert depth_of[uuid.UUID(str(tree.left.id))] == 1

    async with database.unit_of_work(tree.outsider) as connection:
        alone = await team_tree(connection)
    assert {node.user_id for node in alone} == {uuid.UUID(str(tree.outsider.id))}, (
        "администратор вне дерева увидел людей, чьих записей он не видит"
    )


async def test_visible_record_count_never_exceeds_what_the_asker_sees(
    database: Database, tree: Tree
) -> None:
    """``T-01-12-06``: «Видит записей: N» считается в границах спрашивающего.

    Счётчик читает ``public.client`` под политикой спрашивающего, поэтому он не
    может назвать число, которого спрашивающий сам не видит. Это свойство
    конструкции, а не правило «строка отдаётся только админу»: роль видимости не
    даёт вовсе (D-17), и опираться на неё здесь означало бы вернуть ту самую
    модель, от которой ушли.
    """
    async with database.unit_of_work(tree.root) as connection:
        assert await visible_record_count(connection, tree.head.id) == 4
        assert await visible_record_count(connection, tree.left.id) == 2

    # Тот же вопрос от менеджера: он видит две записи и не может узнать про
    # четыре. Ответ ограничен сверху его собственной видимостью.
    async with database.unit_of_work(tree.left) as connection:
        assert await visible_record_count(connection, tree.head.id) == 2

    async with database.unit_of_work(tree.outsider) as connection:
        assert await visible_record_count(connection, tree.root.id) == 0


async def test_active_grants_show_only_grants_on_visible_records(
    database: Database, tree: Tree
) -> None:
    """Сводка выдач ограничена записями, которые спрашивающий и так видит.

    Иначе сводка сама становится оракулом: строка «кому · к какой записи»
    называет запись.
    """
    subject = next(iter(tree.of[tree.right.id]))
    await grant_access(
        database,
        tree.head,
        subject=subject,
        grantee=tree.left,
        valid_to=await db_now(database, tree.head) + timedelta(days=3),
    )

    async with database.unit_of_work(grantor(tree.head)) as connection:
        mine = await active_grants(connection)
    assert [grant.subject_id for grant in mine] == [uuid.UUID(str(subject))]
    assert mine[0].grantee_name == "Менеджер Левый"
    assert mine[0].subject_name

    async with database.unit_of_work(grantor(tree.outsider)) as connection:
        assert await active_grants(connection) == []
