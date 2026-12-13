"""CLIENT-01 / D-18: список клиентов на курсоре, без единого счётчика «из N».

Два независимых свойства проверяются здесь, и оба легко потерять:

1. **Пагинация курсорная, а не по смещению.** `LIMIT n+1` вместо `COUNT(*)`;
   `next_cursor` вместо номера страницы. Смещение на трёхлетней истории — это
   и полный проход по индексу, и «сдвинувшаяся страница» при вставке.
2. **Ни `total`, ни `total_count` нигде.** Формулировка «показано 12 из 40»
   раскрывает объём невидимого, и D-18 запрещает её на всех поверхностях. Тест
   утверждает отсутствие поля в модели, а не только в конкретном ответе.

Проход через все страницы утверждает **каждую запись ровно один раз** — иначе
предикат keyset'а с ошибкой в границе (`<` против `<=`) даёт то дубли, то
пропуски, и на шести элементах это не видно.
"""

from __future__ import annotations

import ast
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from corecrm.adapters.db.uow import Database
from corecrm.app.queries.clients import (
    DEFAULT_LIMIT,
    ClientPage,
    InvalidCursor,
    list_clients,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Столько клиентов заводится тенанту. Число нечётное и не кратно размеру
#: страницы намеренно: последняя страница обязана быть неполной.
CLIENT_COUNT = 17


@dataclass(frozen=True, slots=True)
class Seeded:
    actor: Actor
    peer: Actor
    other_tenant_actor: Actor
    ordered_ids: list[ClientId]
    peer_client_ids: set[ClientId]
    silent_id: ClientId


def _with_credentials(url: str, user: str, password: str) -> str:
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"


@pytest.fixture
def app_role_url(migrated_db: str) -> str:
    """DSN роли приложения. Функциональная область — см. `test_client_card.py`."""
    password = f"list{uuid.uuid4().hex[:16]}"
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


def _actor(tenant: TenantId | None = None) -> Actor:
    return Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()) if tenant is None else tenant,
        capabilities=frozenset({"client:read"}),
    )


@pytest.fixture
async def seeded(database: Database, migrated_db: str) -> AsyncIterator[Seeded]:
    """Тенант с двумя ответственными и сосед, которого не должно быть видно.

    ``peer`` подчинён ``owner`` (``manager_id``), и это не декорация фикстуры.
    С ревизии `0005` видимость — «ответственный плюс дерево подчинения» (D-17), и
    список, в котором половина записей принадлежит ПОСТОРОННЕМУ человеку, был бы
    для ``owner`` наполовину пуст: тесты пагинации проверяли бы границу страницы
    на данных, которых нет. Посылка «руководитель видит своих и подчинённых»
    здесь записана явно; сама модель видимости проверяется в
    ``tests/integration/test_visibility.py``.
    """
    owner = _actor()
    peer = _actor(owner.tenant)
    stranger = _actor()

    base = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
    ordered: list[tuple[datetime | None, ClientId]] = []
    peer_ids: set[ClientId] = set()

    async with database.unit_of_work(owner) as connection:
        await connection.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(owner.tenant), f"t-{owner.tenant.hex[:12]}", "Тенант списка"),
        )
        # Порядок вставки обязателен: композитный внешний ключ на `manager_id`
        # (ревизия 0005) требует, чтобы руководитель уже существовал.
        for actor, name, manager in (
            (owner, "Анна Ковалёва", None),
            (peer, "Пётр Ильин", owner),
        ):
            await connection.execute(
                "insert into app.app_user (id, tenant_id, email, display_name, manager_id)"
                " values (%s, %s, %s, %s, %s)",
                (
                    str(actor.id),
                    str(actor.tenant),
                    f"u-{actor.id.hex[:12]}@example.test",
                    name,
                    None if manager is None else str(manager.id),
                ),
            )

        for index in range(CLIENT_COUNT):
            client_id = ClientId(uuid.uuid4())
            responsible = owner if index % 2 == 0 else peer
            if responsible is peer:
                peer_ids.add(client_id)
            # Последний клиент — без активности: `last_activity_at` nullable, и
            # keyset обязан пережить NULL, а не сортировать его первым.
            activity: datetime | None = (
                None if index == CLIENT_COUNT - 1 else base - timedelta(days=index)
            )
            await connection.execute(
                "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
                " responsible_user_id, last_activity_at) values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    str(client_id),
                    str(owner.tenant),
                    f"Общество с ограниченной ответственностью «Клиент номер {index:02d}»",
                    f"Клиент {index:02d}",
                    None,
                    str(responsible.id),
                    activity,
                ),
            )
            ordered.append((activity, client_id))

        # Отдельный клиент с говорящим названием и ИНН — для проверки поиска.
        silent_id = ClientId(uuid.uuid4())
        await connection.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
            " responsible_user_id, last_activity_at) values (%s, %s, %s, %s, %s, %s, %s)",
            (
                str(silent_id),
                str(owner.tenant),
                "Акционерное общество «Мостовое бюро»",
                "Мостовое бюро",
                "4587812803",
                str(owner.id),
                base + timedelta(days=1),
            ),
        )
        ordered.append((base + timedelta(days=1), silent_id))

    async with database.unit_of_work(stranger) as connection:
        await connection.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(stranger.tenant), f"t-{stranger.tenant.hex[:12]}", "Соседний контур"),
        )
        await connection.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (
                str(stranger.id),
                str(stranger.tenant),
                f"u-{stranger.id.hex[:12]}@example.test",
                "Чужой человек",
            ),
        )
        await connection.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name,"
            " responsible_user_id, last_activity_at) values (%s, %s, %s, %s, %s, now())",
            (
                str(uuid.uuid4()),
                str(stranger.tenant),
                "ООО «Клиент соседнего контура»",
                "Сосед",
                str(stranger.id),
            ),
        )

    # Ожидаемый порядок: last_activity_at desc nulls last, затем id desc.
    with_activity = sorted(
        ((when, cid) for when, cid in ordered if when is not None),
        key=lambda row: (row[0], row[1].bytes),
        reverse=True,
    )
    without_activity = sorted(
        ((when, cid) for when, cid in ordered if when is None),
        key=lambda row: row[1].bytes,
        reverse=True,
    )
    expected = [cid for _, cid in with_activity] + [cid for _, cid in without_activity]

    try:
        yield Seeded(
            actor=owner,
            peer=peer,
            other_tenant_actor=stranger,
            ordered_ids=expected,
            peer_client_ids=peer_ids,
            silent_id=silent_id,
        )
    finally:
        for actor in (owner, stranger):
            async with database.unit_of_work(actor) as connection:
                await connection.execute("delete from public.client")
                await connection.execute("delete from app.app_user")
            with psycopg.connect(migrated_db, autocommit=True) as registry:
                # Строку реестра снимает ВЛАДЕЛЕЦ: с ревизии 0047 у роли приложения нет
                # `delete` на app.tenant (надгробие и снятие контура — операция владельца).
                registry.execute("delete from app.tenant where id = %s", (str(actor.tenant),))


async def _walk(database: Database, actor: Actor, *, limit: int) -> list[ClientId]:
    """Пройти список до конца, собирая идентификаторы в порядке выдачи."""
    collected: list[ClientId] = []
    cursor: str | None = None
    for _ in range(50):  # страховка от бесконечного цикла, а не ожидаемое число страниц
        page = await _page(database, actor, cursor=cursor, limit=limit)
        collected.extend(item.id for item in page.items)
        if page.next_cursor is None:
            return collected
        cursor = page.next_cursor
    raise AssertionError("пагинация не завершилась — next_cursor не иссякает")


async def _page(
    database: Database, actor: Actor, *, cursor: str | None = None, limit: int = DEFAULT_LIMIT
) -> ClientPage:
    async with database.unit_of_work(actor) as connection:
        return await list_clients(connection, cursor=cursor, limit=limit)


# ---------------------------------------------------------------------------


async def test_the_page_carries_items_and_a_cursor_and_never_a_total(
    database: Database, seeded: Seeded
) -> None:
    """D-18, правило 1: ответ несёт `items` и `next_cursor`, и ничего похожего на «из N»."""
    page = await _page(database, seeded.actor, limit=5)

    assert len(page.items) == 5
    assert page.next_cursor is not None

    fields = set(ClientPage.model_fields)
    assert fields == {"items", "next_cursor"}, f"в странице появилось лишнее поле: {fields}"
    dumped = page.model_dump()
    assert "total" not in dumped and "total_count" not in dumped


async def test_a_row_shows_the_name_the_inn_the_responsible_and_the_last_activity(
    database: Database, seeded: Seeded
) -> None:
    """UI-SPEC § Экран 2: юрлицо, короткое имя, ИНН, ответственный, последняя активность."""
    page = await _page(database, seeded.actor, limit=1)
    row = page.items[0]

    assert row.id == seeded.silent_id
    assert row.legal_name == "Акционерное общество «Мостовое бюро»"
    assert row.short_name == "Мостовое бюро"
    assert row.inn == "4587812803"
    assert row.responsible_name == "Анна Ковалёва"
    assert row.last_activity_at is not None


async def test_walking_the_pages_yields_every_client_exactly_once(
    database: Database, seeded: Seeded
) -> None:
    """Keyset без дублей и без пропусков, включая запись без активности.

    Проверяется полный проход, а не одна страница: ошибка в границе предиката
    (`<` против `<=`) даёт либо повтор пограничной записи, либо её потерю, и на
    первой странице обе выглядят одинаково правильно.
    """
    walked = await _walk(database, seeded.actor, limit=5)

    assert walked == seeded.ordered_ids
    assert len(walked) == len(set(walked)), "keyset выдал запись дважды"


async def test_the_last_page_has_no_next_cursor(database: Database, seeded: Seeded) -> None:
    """`LIMIT n+1`: «есть ещё» определяется лишней строкой, а не подсчётом остатка."""
    page = await _page(database, seeded.actor, limit=100)

    assert page.next_cursor is None
    assert len(page.items) == len(seeded.ordered_ids)


async def test_a_page_size_that_divides_the_set_evenly_still_terminates(
    database: Database, seeded: Seeded
) -> None:
    """Ровное деление — классический источник лишней пустой страницы.

    При `LIMIT n+1` последняя полная страница обязана вернуть `next_cursor`
    ровно тогда, когда за ней действительно что-то есть.
    """
    total = len(seeded.ordered_ids)
    walked = await _walk(database, seeded.actor, limit=total)
    assert walked == seeded.ordered_ids


async def test_the_responsible_filter_narrows_the_list(database: Database, seeded: Seeded) -> None:
    """Фильтр по ответственному отдаёт только его записи."""
    async with database.unit_of_work(seeded.actor) as connection:
        page = await list_clients(connection, responsible_user_id=seeded.peer.id, limit=100)

    returned = {item.id for item in page.items}
    assert returned == seeded.peer_client_ids
    assert all(item.responsible_name == "Пётр Ильин" for item in page.items)


async def test_search_matches_the_name_and_the_inn(database: Database, seeded: Seeded) -> None:
    """Поиск идёт по юрлицу, короткому имени и ИНН — тому, что видно в строке."""
    async with database.unit_of_work(seeded.actor) as connection:
        by_name = await list_clients(connection, query="мостовое", limit=100)
        by_inn = await list_clients(connection, query="4587812803", limit=100)
        by_nothing = await list_clients(connection, query="этого точно нет", limit=100)

    assert [item.id for item in by_name.items] == [seeded.silent_id]
    assert [item.id for item in by_inn.items] == [seeded.silent_id]
    assert by_nothing.items == []
    assert by_nothing.next_cursor is None


async def test_the_neighbouring_tenant_is_not_in_the_list(
    database: Database, seeded: Seeded
) -> None:
    """T-01-07-06: политика `tenant_isolation` действует и на список."""
    walked = await _walk(database, seeded.actor, limit=7)
    async with database.unit_of_work(seeded.other_tenant_actor) as connection:
        theirs = await list_clients(connection, limit=100)

    assert len(theirs.items) == 1
    assert not {item.id for item in theirs.items} & set(walked)


@pytest.mark.parametrize(
    "broken",
    ["", "не-курсор", "YWJj", "MjAyNi0wOC0wMXwx", "fA==", "*" * 12],
)
async def test_a_malformed_cursor_is_rejected_rather_than_ignored(
    database: Database, seeded: Seeded, broken: str
) -> None:
    """T-01-07-03: курсор непрозрачен, разбирается и **валидируется** на входе.

    Молча проигнорированный курсор вернул бы первую страницу — то есть
    бесконечную ленту, которая никогда не заканчивается. Инъекции здесь нет по
    построению (запрос параметризован), но разобранный «как получится» курсор —
    это дефект поведения.
    """
    async with database.unit_of_work(seeded.actor) as connection:
        with pytest.raises(InvalidCursor):
            await list_clients(connection, cursor=broken, limit=5)


async def test_a_cursor_from_this_list_survives_a_round_trip(
    database: Database, seeded: Seeded
) -> None:
    """Курсор, выданный списком, принимается тем же списком.

    Утверждение выглядит тавтологией ровно до первой смены формата: тест ловит
    момент, когда кодирование и разбор разъезжаются.
    """
    first = await _page(database, seeded.actor, limit=3)
    assert first.next_cursor is not None
    second = await _page(database, seeded.actor, cursor=first.next_cursor, limit=3)

    assert {item.id for item in second.items}.isdisjoint({item.id for item in first.items})
    assert [item.id for item in first.items + second.items] == seeded.ordered_ids[:6]


QUERIES_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "queries"


def _non_docstring_literals(path: Path) -> Iterator[tuple[int, str]]:
    """Недокстринговые строковые литералы файла — то же, что делает сканер вокабуляра.

    Ограничение обязательно, и его цена уже оплачена дважды в этом проекте:
    правило, красное на объяснении самого себя, сначала сужают, а потом
    выключают (Pitfall 5). Докстрока, объясняющая, почему `COUNT(*)` запрещён,
    содержит `COUNT(*)`; отгружается же не пояснение, а SQL в литерале.
    """
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            docstrings.add(id(body[0].value))

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            yield node.lineno, node.value


#: Любой агрегат-счётчик, а не только `count(*)`.
#:
#: Правило расширено планом `01-12`. Прежняя форма ловила ровно `count(*)`, то
#: есть обходилась переименованием в `count(c.id)` — и обход был бы незаметен ни
#: в диффе, ни в ревью. Гейт, который снимается сменой одного символа, защищает
#: не свойство, а написание.
_COUNT_PATTERN = re.compile(r"\bcount\s*\(", re.IGNORECASE)

#: Файлы, которым агрегат разрешён, вместе с письменной причиной.
#:
#: Белый список, а не отсутствие правила: запрет D-18 (правило 1) направлен
#: против счётчика, раскрывающего объём НЕВИДИМОГО («показано 12 из 40»).
#: Счётчик, который считает ровно то, что спрашивающий и так видит, этому
#: правилу не противоречит — но исключение обязано быть названо, чтобы
#: следующий агрегат приезжал решением, а не по инерции.
COUNT_ALLOWED: dict[str, str] = {
    "history_feed.py": (
        "РОВНО ОДИН агрегат: число реплик диалоговой сессии (FeedItem.message_count, "
        "P7-01, «24 сообщения»). Это НЕ «показано 50 из 1 248»: счётчик коррелирован "
        "по interaction_id той строки, которая уже прошла RESTRICTIVE-политику "
        "видимости, то есть считает реплики ОДНОЙ видимой записи и физически не может "
        "назвать объём чего-либо невидимого; второго числа для сравнения в ответе нет. "
        "Прямой прецедент — caused_count в agent_feed.py: свойство самой строки, а не "
        "размер усечённого списка. Индекс (tenant_id, interaction_id) заведён под него "
        "ревизией 0026 дословно. "
        "ЦЕНА ИСКЛЮЧЕНИЯ НАЗВАНА, И ОНА КОМПЕНСИРОВАНА: причина у history_scale.py "
        "прямо говорила, что модуль шкалы вынесен ОТДЕЛЬНО ради ширины своего "
        "исключения — «в history_feed.py живёт запрос страницы, где тот же счётчик и "
        "был бы запрещённым „показано 50 из 1 248“». Пофайловое исключение эту защиту "
        "снимает, поэтому она восстановлена уже, узлом "
        "test_the_feed_page_query_carries_no_counter_of_its_own: он требует, чтобы "
        "агрегат в этом файле был ровно один и был коррелирован по строке. Счётчик "
        "страницы краснеет вторым литералом. Разбор — в докстроке _ITEM_COLUMNS"
    ),
    "history_scale.py": (
        "Пара охвата «1 248 событий с марта 2023» (ASK-05, D-19, D-48) и плотность "
        "по месяцам для скраббера (D-65). Агрегат читает public.history_event под "
        "RESTRICTIVE-политикой спрашивающего, поэтому считает ровно видимое: второго "
        "числа для сравнения в ответе нет, и «показано N из M» не образуется. Модуль "
        "отдельный ИМЕННО ради ширины этого исключения — в history_feed.py живёт "
        "запрос страницы, где тот же счётчик и был бы запрещённым «показано 50 из "
        "1 248». Разбор — в докстроке app/queries/history_scale.py"
    ),
    "team.py": (
        "«Видит записей: {N}» на Экране 7. Агрегат читает public.client под "
        "RESTRICTIVE-политикой спрашивающего, поэтому физически не может назвать "
        "число, которого спрашивающий сам не видит: верхняя граница ответа — его "
        "собственная видимость, а не роль. Разбор — в докстроке app/queries/team.py"
    ),
    "triage.py": (
        "Счётчик очереди разбора (UI-SPEC A-11) и размер цепочки в детали письма. "
        "Оба агрегата считают предклиентские письма тенанта: модели видимости по "
        "клиентам они не принадлежат ПО ПОСТРОЕНИЮ (A-16 — экран доступен всем "
        "ролям), второго числа для сравнения в ответе нет, и «показано N из M» не "
        "образуется. Разбор — в докстроке app/queries/triage.py"
    ),
    "agent_runs.py": (
        "Сводка ходов за сутки — четыре числа секции «Последние ходы» Экрана 17 "
        "(«Ходов 128 · Предложений 34 · Нужен человек 2 · Без предложения 92»). Это "
        "НЕ счётчик усечённого списка: сводка и список строятся из ОДНОГО фрагмента "
        "FROM и ОДНОГО WHERE, поэтому «Ходов» — не «показано 20 из 128», а полное "
        "число ходов за сутки; двадцать строк ниже — последние из них, и второго "
        "числа для сравнения с ними в ответе нет. Скоуп даёт join public.client под "
        "RESTRICTIVE-политикой видимости, то есть агрегат физически не считает ход "
        "по карточке, которой спрашивающий не видит, — это утверждает узел "
        "test_a_turn_on_an_invisible_client_is_absent_from_the_list_and_the_count "
        "(integration/test_agent_api.py) на ДВУХ пользователях с разной видимостью "
        "сразу. Разбор — в докстроке app/queries/agent_runs.py"
    ),
    "agent_metrics.py": (
        "ВОСЕМЬ агрегатов секции «Как справляется» Экрана 17 — пять пар «числитель, "
        "знаменатель» и общие для них знаменатели. Это НЕ «показано N из M»: "
        "знаменатель здесь и есть предмет требования AGENT-15 («доля откатов» без «из "
        "280» — шум, выдающий себя за сигнал, P6-19), а списка, усечённого рядом с ним, "
        "в ответе нет вовсе — секция не показывает ни одной строки, только числа. Все "
        "восемь считаются под скоупом спрашивающего (join public.client под "
        "RESTRICTIVE-политикой видимости) в ОБЕИХ половинах доли, то есть физически не "
        "считают ни действие, ни ход по карточке, которой он не видит; агрегат, "
        "скоупнувший только числитель, отвечал бы «0 из 280» и сообщал бы объём контура "
        "другой строкой. Это утверждает узел "
        "test_the_aggregate_over_an_invisible_card_is_counted_in_neither_half "
        "(integration/test_agent_metrics.py) на ДВУХ пользователях с разной видимостью "
        "сразу. Разбор — в докстроке app/queries/agent_metrics.py"
    ),
    "agent_feed.py": (
        "ДВА агрегата очереди «Что происходит», и ни один не является «показано N из "
        "M». Первый — caused_count в СТРОКЕ: сколько действий ПОРОЖДЕНО этим (P6-07), "
        "то есть свойство самой строки, а не размер усечённого списка; приезжает он "
        "со строкой ровно затем, чтобы обычный путь не платил отдельным запросом. "
        "Второй — actions_count в ЗАГОЛОВКЕ ХОДА: «{N действий}» описывает ход "
        "целиком, а не окно прокрутки, и второго числа для сравнения с ним в ответе "
        "нет. Оба считаются под скоупом спрашивающего (join public.client под "
        "RESTRICTIVE-политикой видимости), то есть физически не считают действие по "
        "карточке, которой он не видит, — это утверждает узел "
        "test_an_action_over_an_invisible_card_does_not_reach_the_queue "
        "(integration/test_agent_feed_queue.py) на ДВУХ пользователях с разной "
        "видимостью сразу. Разбор — в докстроке app/queries/agent_feed.py"
    ),
    "pipeline.py": (
        "ДВА агрегата доски Экрана 36 (план 10-05), и ни один не является «показано "
        "N из M». Первый — deal_count в СТРОКЕ стадии: сколько сделок стоит в этой "
        "колонке, то есть свойство самой строки (прецедент — caused_count в "
        "agent_feed.py), а списка, усечённого рядом с ним, в ответе нет вовсе — "
        "стадии отдаются целиком. Считается под скоупом спрашивающего: внутреннее "
        "join public.client под RESTRICTIVE-политикой видимости внутри скобок, то "
        "есть физически не считает сделку по карточке, которой он не видит; счёт "
        "идёт по d.id, а не по c.id, чтобы проба срывом на left join не была слепа. "
        "Это утверждает узел test_the_deal_count_counts_only_what_the_asker_sees "
        "(integration/test_pipeline_query.py) на ДВУХ пользователях с разной "
        "видимостью сразу: 3 против 8. Второй — count(живых) в pipeline_version: "
        "половина версии состава воронки, по которой открытая доска замечает, что "
        "состав сменился (P10-15); человеку не показывается, ни с чем не сверяется "
        "(узел test_the_version_is_not_compared_anywhere_in_the_reading) и считает "
        "СТАДИИ, у которых модели видимости нет по построению — воронка у тенанта "
        "одна и видна всем ролям. Разбор — в докстроках _STAGES_SQL и _PIPELINE_SQL "
        "app/queries/pipeline.py"
    ),
    "task_stages.py": (
        "ДВА агрегата вкладки «Этапы задач» Экрана 43 (план 12.2-03), и ни один не является "
        "«показано N из M». Первый — task_count в СТРОКЕ этапа: сколько ОТКРЫТЫХ задач стоит "
        "на этом этапе, свойство самой строки (форма deal_count у pipeline.py), а списка, "
        "усечённого рядом с ним, в ответе нет — этапы отдаются целиком. Считается под "
        "скоупом спрашивающего: внутреннее join public.client под RESTRICTIVE-политикой "
        "видимости внутри скобок (у app.task собственной политики видимости нет — только "
        "тенант, 0022), счёт по t.id, чтобы проба срывом на left join не была слепа. Это "
        "утверждает узел test_the_task_count_counts_only_open_tasks_the_asker_sees "
        "(integration/test_task_stages_query.py) на ДВУХ пользователях сразу: 3 против 8. "
        "Второй — count(живых) в composition_version: половина версии состава, общей "
        "функцией с воронкой; человеку не показывается, ни с чем не сверяется и считает "
        "ЭТАПЫ, у которых модели видимости нет по построению. Разбор — в докстроках "
        "_STAGES_SQL и _VERSION_SQL app/queries/task_stages.py"
    ),
    "deals.py": (
        "ТРИ агрегата доски Экрана 34 (план 10-09), и ни один не является «показано N "
        "из M». Первый — deal_count в шапке колонки: сколько сделок стоит на стадии "
        "(P10-05), свойство колонки, и рядом с ним НЕТ числа отрисованного — окно "
        "карточек отдаёт «есть ли ещё» булевым has_more от ЛИШНЕЙ строки (LIMIT "
        "window + 1), числа остатка в ответе нет ни в одном поле (узел "
        "test_the_response_models_carry_no_number_of_the_remainder по составу схемы). "
        "Второй — without_amount: сколько сделок стадии без суммы (P10-08) — мера "
        "наблюдённого, без которой сумма по одиннадцати из четырнадцати выглядит как "
        "сумма по четырнадцати. Оба считаются из ОДНОГО CTE visible с ОДНИМ join "
        "public.client под RESTRICTIVE-политикой видимости, из которого берётся и окно "
        "карточек, и суммы, то есть физически не считают сделку по карточке, которой "
        "спрашивающий не видит; счёт по d.id, чтобы проба срывом на left join не была "
        "слепа. Это утверждают ТРИ узла с разными сообщениями на ДВУХ пользователях с "
        "разной видимостью сразу — test_the_count_counts_only_what_the_asker_sees, "
        "test_the_sum_sums_only_what_the_asker_sees, "
        "test_the_window_shows_only_what_the_asker_sees (integration/test_deal_board.py): "
        "3 против 8. Третий — count(живых) в версии состава: та же половина "
        "pipeline_version, что у pipeline.py, считает СТАДИИ, у которых модели видимости "
        "нет по построению. Разбор — в докстроке модуля и у _BOARD_SQL "
        "app/queries/deals.py"
    ),
    "reports.py": (
        "ТРИ агрегата строки среза «Воронка» Экрана 40 (план 10-13), и ни один не "
        "является «показано N из M». Первый — deal_count строки стадии: сколько "
        "сделок периода стоит на этой стадии (P10-05), свойство самой строки, а "
        "списка, усечённого рядом с ним, в ответе нет вовсе — срез не показывает ни "
        "одной карточки, только числа. Второй и третий — ОБЕ половины доли тишины "
        "(happened и among): знаменатель здесь и есть предмет требования REPORT-01 "
        "(«3 из 14» без «из 14» — шум, выдающий себя за сигнал, P6-19), а доля, "
        "скоупнувшая только числитель, отвечала бы «0 из 280» и сообщала бы объём "
        "контура другой строкой. Все три считаются из ОДНОГО CTE visible с ОДНИМ "
        "join public.client под RESTRICTIVE-политикой видимости, то есть физически "
        "не считают сделку по карточке, которой спрашивающий не видит; счёт по "
        "d.id, а не по c.id, чтобы проба срывом на left join не была слепа (замер "
        "10-05). Это утверждают ЧЕТЫРЕ узла с разными сообщениями на ДВУХ "
        "пользователях с разной видимостью сразу — "
        "test_the_count_counts_only_what_the_asker_sees, "
        "test_the_sum_sums_only_what_the_asker_sees, "
        "test_the_numerator_of_the_silence_counts_only_what_the_asker_sees, "
        "test_the_denominator_of_the_silence_counts_only_what_the_asker_sees "
        "(integration/test_report_funnel.py): 3 против 8. Разбор — в докстроке "
        "модуля и у _FUNNEL_SQL app/queries/reports.py. "
        "ПЛЮС ДВА агрегата среза «Активность» (план 10-14), и они тоже не «показано N "
        "из M»: строка верхнего уровня называет, сколько записей ЭТОГО ВИДА случилось "
        "за период, строка нижнего — сколько их было по ЭТОМУ КАНАЛУ, и второго числа "
        "для сравнения с ними в ответе нет — срез не показывает ни одной записи, "
        "только числа. Обе считаются из ОДНОГО CTE visible, и скоуп у них ДВОЙНОЙ: "
        "собственная RESTRICTIVE-политика видимости на public.history_event (ревизия "
        "0005) плюс join public.client тем же приёмом, что у «Воронки». Следствие "
        "названо замером в докстроке _ACTIVITY_SCOPE: проба срывом на соединении "
        "здесь числами НЕ краснеет, потому что этажом ниже стоит политика, — и "
        "красит её рубеж формы test_no_slice_is_scoped_by_an_outer_join. Свойство "
        "«считает только видимое» утверждает узел "
        "test_the_rows_count_only_what_the_asker_sees "
        "(integration/test_report_activity.py) на ДВУХ пользователях сразу: 1 против 6. "
        "ПЛЮС ЧЕТЫРЕ агрегата строки среза «Нагрузка» (план 10-14) — клиенты, сделки, "
        "открытые задачи и просроченные среди них. Это НЕ «показано N из M»: числа суть "
        "содержание строки человека, а второго числа для сравнения с ними в ответе нет "
        "ни одного — состояние 4 Экрана 40 прямо требует, чтобы спрашивающий, видящий "
        "только себя, получил ОДНУ строку и ни слова о том, сколько строк он не видит. "
        "Скоуп у среза ДВОЙНОЙ и половины независимы: людей отбирает поддерево "
        "app.user_subtree, числа — join public.client под RESTRICTIVE-политикой, и у "
        "app.deal с app.task собственной политики видимости НЕТ, то есть соединение "
        "здесь единственный рубеж. Утекать из четырёх способно ровно одно число — "
        "tasks, потому что группируется оно по исполнителю ИЗ ЗАДАЧИ, и ключ группы "
        "есть даже без карточки; на нём и стоит узел "
        "test_the_numbers_count_only_cards_the_asker_sees "
        "(integration/test_report_load.py): 2 против 3. Вторую половину утверждает "
        "test_the_asker_who_sees_only_himself_gets_one_row"
    ),
    "health.py": (
        "Состояние контура (OPS-06, план 11-10, Экран 41 «Настройки → Здоровье»): "
        "«ожидают N» у очередей, «N записей за сутки» у каналов, число повторов у "
        "группы отказов. Это НЕ «показано N из M»: вкладка не показывает ни одного "
        "списка с итогом, каждое число — величина работы СВОЕГО контура, и второго "
        "числа для сравнения с ним в ответе нет. Скоуп — RLS сессии спрашивающего "
        "(tenant_isolation на каждой читаемой таблице, роль приложения не владелец, "
        "право contour:read), предиката по тенанту в тексте модуля нет намеренно — "
        "это стережёт test_the_read_model_carries_no_tenant_predicate_of_its_own. "
        "Свойство «работа соседа не двигает ни одного числа» утверждает "
        "test_no_number_of_the_view_moves_when_the_neighbour_works на ПОЛНОМ "
        "сериализованном ответе двух сессий, а его проба срывом "
        "test_the_comparison_reddens_when_a_queue_number_comes_from_the_contour "
        "краснеет на числе, взятом по всему кластеру "
        "(все три — integration/test_contour_health.py)"
    ),
}


def _count_star_offenders(root: Path) -> list[str]:
    return [
        f"{path.name}:{line}"
        for path in sorted(root.rglob("*.py"))
        if path.name not in COUNT_ALLOWED
        for line, literal in _non_docstring_literals(path)
        if _COUNT_PATTERN.search(literal)
    ]


def test_the_queries_module_contains_no_count_star() -> None:
    """Анти-паттерн `COUNT(*)` в списках, проверенный по исходнику.

    Проверка текстовая намеренно: агрегат не ломает ни один тест поведения — он
    ломает свойство «счётчик считает только видимое», а оно наблюдаемо только в
    исходнике и в ответе.
    """
    assert _count_star_offenders(QUERIES_PACKAGE) == [], (
        f"счётчик в списке: {_count_star_offenders(QUERIES_PACKAGE)}. "
        "«Показано 12 из 40» запрещено везде (D-18, правило 1)"
    )


def test_every_count_exemption_names_a_file_that_exists() -> None:
    """Запись в белом списке обязана указывать на существующий файл.

    Иначе список гниёт: файл переименовали, исключение осталось, и следующий
    `team.py` получил бы разрешение, которого ему никто не давал. Та же
    дисциплина, что у `NOT_AUDITED` в `test_db_guards.py`.
    """
    missing = [name for name in COUNT_ALLOWED if not (QUERIES_PACKAGE / name).exists()]
    assert missing == [], f"исключение указывает на несуществующий файл: {missing}"
    for name, reason in COUNT_ALLOWED.items():
        assert len(reason) > 40, f"у исключения {name} нет письменной причины"


def test_the_count_star_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: подсаженный агрегат обязан уронить гейт.

    Без неё «чисто» неотличимо от «сканер смотрит не туда» — а сканер здесь
    смотрит в узкое место (недокстринговые литералы), и сузить его ещё на шаг
    было бы совсем незаметно.

    Вторая проба — переименованный агрегат: ровно тот обход, ради которого
    правило расширено с `count(*)` на любой `count(`.
    """
    probe = tmp_path / "probe.py"
    probe.write_text(
        '"""Докстрока, в которой упомянут count(*) и это законно."""\n'
        'SQL = "select count(*) from public.client"\n'
        'RENAMED = "select count(c.id) from public.client c"\n',
        encoding="utf-8",
    )
    assert _count_star_offenders(tmp_path) == ["probe.py:2", "probe.py:3"]


def _counting_literals(name: str) -> list[str]:
    """Недокстринговые литералы модуля, в которых есть агрегат-счётчик."""
    return [
        literal
        for _, literal in _non_docstring_literals(QUERIES_PACKAGE / name)
        if _COUNT_PATTERN.search(literal)
    ]


def test_the_feed_page_query_carries_no_counter_of_its_own() -> None:
    """Исключение `history_feed.py` узкое: агрегат ОДИН и он про строку, а не про страницу.

    **Восстановление защиты, снятой пофайловым исключением.** Причина у
    `history_scale.py` говорит прямо: модуль шкалы вынесен отдельно ИМЕННО ради
    ширины своего исключения, потому что в `history_feed.py` живёт запрос
    страницы, где тот же счётчик стал бы запрещённым «показано 50 из 1 248».
    Запись `history_feed.py` в белом списке эту защиту сняла бы целиком — здесь
    она возвращается на шаг ниже, к отдельному агрегату.

    Утверждается два свойства, и оба несущие: агрегат РОВНО ОДИН (счётчик
    страницы приехал бы вторым литералом) и он коррелирован по строке
    (`g.interaction_id = i.id`), то есть считает реплики одной уже видимой
    записи. Агрегат по `public.history_event` этих условий не выполнит ни при
    каком написании.
    """
    counting = _counting_literals("history_feed.py")
    assert len(counting) == 1, (
        f"в history_feed.py {len(counting)} агрегатов вместо одного: исключение "
        "выдано под ОДИН счётчик реплик строки, а не под счётчик страницы (D-18, правило 1)"
    )
    assert "from app.messenger_message g" in counting[0], (
        "единственный разрешённый агрегат обязан считать реплики сессии"
    )
    assert "g.interaction_id = i.id" in counting[0], (
        "агрегат не коррелирован по строке — он считает не свойство записи, а объём выборки"
    )
