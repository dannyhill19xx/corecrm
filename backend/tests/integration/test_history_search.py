"""ASK-08: обычный поиск по переписке и заметкам — без воркера, без модели.

Поиск обязан работать, когда ASK недоступен (D-55): он не зависит ни от
готовности индекса движка, ни от модели, ни от воркера. Поэтому все узлы здесь
ходят через HTTP настоящего приложения и через настоящий Postgres — ровно тот
путь, который останется рабочим, когда всё остальное выключено.

**Данные кладёт ВЛАДЕЛЕЦ, а спрашивает прикладная роль.** Строку в чужую
видимость прикладная роль записать не может по построению (``WITH CHECK`` той же
политики, которую узлы и проверяют), поэтому корпус собирается владельцем.

**Два узла ходят в базу напрямую** — тот, что проверяет план запроса, и тот, что
меряет время на корпусе порядка профиля ``large``. Через HTTP ни план, ни
``Buffers`` не наблюдаемы, а утверждение «поиск индексный» без плана — это
утверждение о скорости, а не о механизме.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.queries.history_search import (
    CANDIDATE_LIMIT,
    HISTORY_SEARCH_SQL,
    MATCH_FUNCTION,
)
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Слово, которого нет ни в одном письме корпуса. Нужно, чтобы «ничего не
#: найдено» было получено ЧЕСТНО, а не подстроено пустым запросом.
NOWHERE = "мангустин"


@dataclass(frozen=True, slots=True)
class Card:
    """Карточка с письмами, заметками, лентой и фрагментами."""

    client_id: uuid.UUID
    legal_name: str
    #: Идентификатор письма про приёмку — тот, чей фрагмент обязан находиться.
    letter_id: uuid.UUID
    span_id: uuid.UUID


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, domain: Contour) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ: на владельце-суперпользователе политик нет."""
    password = f"fts{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


def _as(conn: psycopg.Connection[TupleRow], contour: Contour, actor: Person) -> None:
    """Те же четыре ``set_config``, что ставит ``adapters/db/uow.py``."""
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.visibility_scope', %s, true)",
        (str(contour.tenant_id), str(actor.user_id), "human", "user"),
    )


def _letter(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    *,
    subject: str,
    body: str,
    days_ago: int,
) -> uuid.UUID:
    """Письмо и его запись ленты. Без записи ленты письмо неадресуемо ссылкой."""
    source_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=days_ago)
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (source_id, contour.tenant_id, client_id, occurred_at, subject, body),
    )
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s, %s)",
        (uuid.uuid4(), contour.tenant_id, client_id, occurred_at, source_id, subject, body),
    )
    return source_id


def _note(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    author: Person,
    *,
    body: str,
    days_ago: int,
) -> uuid.UUID:
    source_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=days_ago)
    conn.execute(
        "insert into public.note"
        " (id, tenant_id, client_id, author_user_id, body, record_class, occurred_at)"
        " values (%s, %s, %s, %s, %s, 'observed', %s)",
        (source_id, contour.tenant_id, client_id, author.user_id, body, occurred_at),
    )
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body)"
        " values (%s, %s, %s, %s, 'note', %s, 'human', %s, 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            client_id,
            occurred_at,
            source_id,
            author.user_id,
            "Заметка",
            body,
        ),
    )
    return source_id


def _span(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    ord_: int,
    quote: str,
) -> uuid.UUID:
    """Фрагмент АКТИВНОЙ версии нарезки — той, по которой ищет ссылка."""
    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'email', %s, %s, %s, %s, 'observed', 0, %s, %s, %s)",
        (
            span_id,
            contour.tenant_id,
            source_id,
            ord_,
            ACTIVE_CHUNKER_VERSION,
            client_id,
            len(quote),
            quote,
            quote,
        ),
    )
    return span_id


#: Тело письма про приёмку. Слово стоит в ДВУХ формах — «приёмка» и «приёмке», —
#: и ни одна из них не совпадает с той, которой спрашивают («приёмку»): без
#: стеммизации не нашлось бы ничего.
ACCEPTANCE_BODY = (
    "Добрый день!\n"
    "\n"
    "Приёмка этапа 2 назначена на следующую неделю.\n"
    "По приёмке готовы сдвинуть срок на две недели, если подпишем допсоглашение.\n"
)

#: Тело со знаками, которые ломают `to_tsquery`, если склеить их в текст запроса.
TRICKY_BODY = "Обсудили пункт 4.2 «поставка» и скидку -15% на монтаж & пусконаладку.\n"


def _card(
    conn: psycopg.Connection[TupleRow], contour: Contour, responsible: Person, mark: str
) -> Card:
    """Карточка с тремя источниками: письмо про приёмку, письмо со знаками, заметка."""
    client_id = uuid.uuid4()
    legal_name = f"ООО «{mark}»"
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, legal_name, mark, responsible.user_id),
    )

    letter_id = _letter(
        conn,
        contour,
        client_id,
        subject=f"Сроки приёмки этапа 2 — {mark}",
        body=ACCEPTANCE_BODY,
        days_ago=30,
    )
    # Два фрагмента у одного письма: узел ссылки обязан выбрать ТОТ, в котором
    # совпадение, а не первый попавшийся.
    _span(conn, contour, client_id, letter_id, ord_=0, quote="Добрый день!")
    span_id = _span(
        conn,
        contour,
        client_id,
        letter_id,
        ord_=1,
        quote="Приёмка этапа 2 назначена на следующую неделю.",
    )

    _letter(
        conn,
        contour,
        client_id,
        subject=f"Пусконаладка — {mark}",
        body=TRICKY_BODY,
        days_ago=20,
    )
    _note(
        conn,
        contour,
        client_id,
        responsible,
        body=f"Созвонились: подрядчик {mark} подтвердил монтаж оборудования.",
        days_ago=10,
    )
    return Card(client_id=client_id, legal_name=legal_name, letter_id=letter_id, span_id=span_id)


@pytest.fixture
def own(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка МЕНЕДЖЕРА — видна и ему, и администратору над ним."""
    return _card(owner, domain, domain.manager, "Ветропарк")


@pytest.fixture
def foreign(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка АДМИНИСТРАТОРА — невидимая менеджеру (дерево подчинения)."""
    return _card(owner, domain, domain.admin, "Сосновый Бор")


async def _search(http: AsyncClient, query: str, **params: Any) -> dict[str, Any]:
    response = await http.get("/api/search", params={"q": query, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _history(page: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = page["history"]["items"]
    return items


# ---------------------------------------------------------------------------
# Русская стеммизация: другая форма слова и слово без ё
# ---------------------------------------------------------------------------


async def test_a_query_finds_another_form_of_the_same_word(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """«приёмку» находит письмо, где написано «Приёмка» и «приёмке».

    Ни одна из форм в теле не совпадает с формой запроса — то есть подстрочный
    поиск не нашёл бы ничего, и стеммизация здесь не украшение, а условие того,
    что поиск вообще отвечает на вопрос человека.
    """
    await login(client, domain.manager)
    found = _history(await _search(client, "приёмку"))

    assert found, "запрос «приёмку» не нашёл письмо про приёмку"
    assert {row["client_id"] for row in found} == {str(own.client_id)}
    assert any(str(own.letter_id) == row["source_id"] for row in found), found


async def test_a_query_without_yo_finds_the_same_letters(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """«приемку» без ё находит то же, что «приёмку»: стеммер нормализует ё→е.

    Своего нормализатора у нас нет и не должно быть: он был бы вторым местом,
    где живёт правило русского языка, и разошёлся бы со словарём Postgres.
    """
    await login(client, domain.manager)
    with_yo = _history(await _search(client, "приёмку"))
    without_yo = _history(await _search(client, "приемку"))

    assert without_yo, "запрос без ё не нашёл ничего"
    assert [row["source_id"] for row in without_yo] == [row["source_id"] for row in with_yo]


# ---------------------------------------------------------------------------
# T-02-09-01: пользовательский ввод — параметр, а не текст запроса
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "монтаж & пусконаладка",
        '"поставка" -скидка',
        "поставка | монтаж",
        "!:*&|()",
        "монтаж'; drop table public.interaction; --",
    ],
)
async def test_punctuation_in_the_query_never_breaks_the_search(
    client: AsyncClient, domain: Contour, own: Card, query: str
) -> None:
    """Ввод со знаками разбирает ``websearch_to_tsquery``, а не наша склейка.

    ``to_tsquery`` на любом из этих входов отвечает синтаксической ошибкой, то
    есть 500 на каждое второе нажатие. Плюс склейка пользовательского текста в
    SQL — это ``T-02-09-01``; порт объявляет ``LiteralString`` именно затем,
    чтобы такая склейка была ошибкой типизации, а не потенциальной инъекцией.
    """
    await login(client, domain.manager)
    page = await _search(client, query)
    assert isinstance(page["history"]["items"], list)

    # Таблица на месте: узел проверяет не только код ответа.
    still_there = _history(await _search(client, "приёмку"))
    assert still_there, "после запроса со знаками поиск перестал находить письма"


# ---------------------------------------------------------------------------
# D-71: состав строки выдачи
# ---------------------------------------------------------------------------


async def test_a_row_carries_the_client_the_date_the_subject_and_a_snippet(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """Строка выдачи: клиент · дата · тема · вырезка с подсвеченным совпадением.

    Скор не приходит вовсе — ни числом, ни признаком: обычный поиск честно
    показывает, ПОЧЕМУ строка нашлась (вырезкой), а скор retrieval решено не
    показывать (D-56), и второго правила для второго поиска не заводится.
    """
    await login(client, domain.manager)
    found = _history(await _search(client, "приёмку"))
    assert found

    row = next(item for item in found if item["source_id"] == str(own.letter_id))
    assert row["client_id"] == str(own.client_id)
    assert row["client_name"] == own.legal_name
    assert datetime.fromisoformat(row["occurred_at"]) < datetime.now(UTC)
    assert row["title"] == "Сроки приёмки этапа 2 — Ветропарк"
    assert "<<" in row["snippet"] and ">>" in row["snippet"], row["snippet"]
    assert "score" not in row and "rank" not in row, row


async def test_a_note_is_found_by_its_text_too(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """Заметка — такой же источник, как письмо: второго поиска для неё нет."""
    await login(client, domain.manager)
    found = _history(await _search(client, "оборудование"))

    assert found, "заметка не нашлась по слову из своего текста"
    assert any("<<" in row["snippet"] for row in found), found


# ---------------------------------------------------------------------------
# D-69: строка ведёт в источник тем же deep-link, что ссылка из ответа
# ---------------------------------------------------------------------------


async def test_a_row_leads_into_the_source_by_the_same_deep_link(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """``span_id`` строки открывает ленту окном вокруг цели — как ссылка из ответа.

    И это тот самый фрагмент, в котором совпадение, а не первый попавшийся: у
    письма два фрагмента, и первый («Добрый день!») слова «приёмка» не
    содержит.
    """
    await login(client, domain.manager)
    row = next(
        item
        for item in _history(await _search(client, "приёмку"))
        if item["source_id"] == str(own.letter_id)
    )

    assert row["span_id"] == str(own.span_id), row
    resolved = await client.get(
        f"/api/clients/{own.client_id}/history", params={"span": row["span_id"]}
    )
    assert resolved.status_code == 200, resolved.text
    page = resolved.json()
    assert page["target_index"] is not None, "ссылка из выдачи не открыла окно вокруг цели"
    assert page["span"]["id"] == row["span_id"]
    assert page["items"][page["target_index"]]["id"] == row["event_id"]


async def test_a_source_without_a_matching_span_still_leads_to_its_event(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """Фрагмента нет — строка ведёт по ``?event=``, а не исчезает из выдачи.

    Второе письмо и заметка фрагментов не имеют вовсе (их нарежет индексатор
    фазы 2), но найтись обязаны уже сейчас: ASK-08 не зависит от готовности
    индекса.
    """
    await login(client, domain.manager)
    found = _history(await _search(client, "пусконаладку"))
    assert found

    row = found[0]
    assert row["span_id"] is None, row
    opened = await client.get(
        f"/api/clients/{row['client_id']}/history", params={"event": row["event_id"]}
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["target_index"] is not None


# ---------------------------------------------------------------------------
# D-70 / D-18: границу держит политика, пустая выдача одна на все причины
# ---------------------------------------------------------------------------


async def test_an_invisible_client_gives_nothing_and_it_looks_like_nothing_found(
    client: AsyncClient, domain: Contour, foreign: Card
) -> None:
    """Выдача, опустошённая правами, побайтово совпадает с честно пустой.

    Сравниваются сериализованные ТЕЛА, а не разобранные объекты: различие в
    одном ключе — уже наблюдаемое различие, то есть оракул существования
    (D-18, правило 3).
    """
    await login(client, domain.manager)
    hidden = await client.get("/api/search", params={"q": "приёмку"})
    honestly_empty = await client.get("/api/search", params={"q": NOWHERE})

    assert hidden.status_code == honestly_empty.status_code == 200
    assert hidden.text == honestly_empty.text, (hidden.text, honestly_empty.text)


async def test_the_same_query_is_not_empty_for_the_actor_who_sees_the_client(
    client: AsyncClient, domain: Contour, foreign: Card
) -> None:
    """Обратная половина: у администратора тот же запрос НЕ пуст.

    Без неё предыдущий узел был бы зелёным на корпусе, в котором слова просто
    нет, — то есть проверял бы пустоту, а не границу видимости.
    """
    await login(client, domain.admin)
    found = _history(await _search(client, "приёмку"))
    assert found, "администратор не видит переписку своей же карточки"
    assert {row["client_id"] for row in found} == {str(foreign.client_id)}


async def test_a_query_shorter_than_the_minimum_is_not_executed(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """Одна буква совпадает почти со всем — это выгрузка, а не ответ.

    Форма ответа при этом та же самая: короткий запрос не заводит своего
    состояния «слишком коротко», иначе оно стало бы третьим видом пустоты.
    """
    await login(client, domain.manager)
    short = await client.get("/api/search", params={"q": "п"})
    empty = await client.get("/api/search", params={"q": NOWHERE})

    assert short.status_code == 200, short.text
    assert short.text == empty.text


# ---------------------------------------------------------------------------
# «Показать ещё»: потолок группы поднимается курсором
# ---------------------------------------------------------------------------


async def test_show_more_continues_the_group_by_cursor(
    client: AsyncClient, domain: Contour, own: Card
) -> None:
    """Курсор продолжает выдачу, а не начинает её заново.

    Счётчика при этом нет ни одного: «есть ли ещё» определяется наличием
    курсора, а не числом «показано N из M» (D-18, правило 1).
    """
    await login(client, domain.manager)
    first = await _search(client, "монтаж", history_limit=1)
    assert len(_history(first)) == 1
    cursor = first["history"]["next_cursor"]
    assert cursor, "курсор продолжения пуст при непустом остатке"

    second = await _search(client, "монтаж", history_limit=1, history_cursor=cursor)
    assert len(_history(second)) == 1
    assert _history(second)[0]["source_id"] != _history(first)[0]["source_id"]

    assert "total" not in first["history"] and "count" not in first["history"]


# ---------------------------------------------------------------------------
# D-79: план обязан быть индексным, и это охраняется
# ---------------------------------------------------------------------------


def _explain(
    conn: psycopg.Connection[TupleRow], contour: Contour, actor: Person, query: str
) -> str:
    """План запроса поиска под ролью приложения, со всеми политиками."""
    _as(conn, contour, actor)
    rows = conn.execute(
        "explain (analyze, buffers) " + HISTORY_SEARCH_SQL,
        {
            "query": query,
            "candidates": CANDIDATE_LIMIT,
            "limit": 3,
            "cursor_rank": None,
            "cursor_id": None,
            "chunker_version": ACTIVE_CHUNKER_VERSION,
        },
    ).fetchall()
    conn.rollback()
    return "\n".join(str(row[0]) for row in rows)


#: Корпус порядка профиля ``large``. Число не круглое ради красоты: замер
#: ресёрча снят на 40 003 строках, и сравнивать время имеет смысл на том же
#: порядке.
BULK_SIZE = 40_000


@pytest.fixture
def bulk(owner: psycopg.Connection[TupleRow], domain: Contour) -> uuid.UUID:
    """Сорок тысяч писем одной карточки — контур, на котором предикат СЕЛЕКТИВЕН.

    Без него оба узла ниже проверяли бы не то, что называют: на трёх письмах
    планировщик честно выбирает ``Seq Scan`` (читать три строки дешевле, чем
    открывать индекс), и «план индексный» краснело бы по размеру таблицы, а не
    по снятой пометке. Тот же урок, что записал план ``02-07``: вывод EXPLAIN,
    снятого на неселективном контуре, не значит ничего.

    Строки кладутся ОДНИМ запросом на стороне БД: сорок тысяч round-trip'ов
    драйвера стоили бы дороже самого замера.
    """
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, domain.tenant_id, "ООО «Массив»", "Массив", domain.manager.user_id),
    )
    owner.execute(
        """
        insert into public.interaction
          (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,
           record_class)
        select gen_random_uuid(), %s, %s, 'email', 'in',
               now() - (g || ' minutes')::interval,
               'Письмо номер ' || g,
               case when g %% 100 = 0
                    then 'Приёмка этапа ' || g || ' назначена на следующую неделю'
                    else 'Обсуждали поставку узла ' || g || ' и график монтажа' end,
               'observed'
          from generate_series(1, %s) g
        """,
        (domain.tenant_id, client_id, BULK_SIZE),
    )
    owner.execute(
        """
        insert into public.history_event
          (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,
           record_class, title, body)
        select gen_random_uuid(), i.tenant_id, i.client_id, i.occurred_at, 'interaction',
               i.id, 'system', 'observed', i.subject, i.body
          from public.interaction i
         where i.client_id = %s
        """,
        (client_id,),
    )
    owner.execute("analyze public.interaction")
    owner.execute("analyze public.history_event")
    return client_id


def test_the_plan_is_index_backed(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    bulk: uuid.UUID,
) -> None:
    """GIN берётся планировщиком — и берётся только благодаря пометке ``LEAKPROOF``.

    Узел проверяет ровно то, ради чего D-79 принято: без пометки планировщик
    обязан выполнить security-qual раньше пользовательского условия и не имеет
    права опустить не-leakproof оператор в индексное условие, поэтому индекс не
    берётся ВООБЩЕ. Проба срывом стоит здесь же: утверждение «план индексный»
    без неё не отличает работающую пометку от таблицы, которая просто мала.
    """
    plan = _explain(app_conn, domain, domain.manager, "приёмку")
    assert "interaction_fts_gin" in plan, plan
    assert "Bitmap Index Scan on interaction_fts_gin" in plan, plan

    try:
        owner.execute(f"alter function {MATCH_FUNCTION} not leakproof")
        without = _explain(app_conn, domain, domain.manager, "приёмку")
    finally:
        owner.execute(f"alter function {MATCH_FUNCTION} leakproof")

    assert "interaction_fts_gin" not in without, (
        "со снятой пометкой план остался индексным — узел не смотрит на то, что называет:\n"
        + without
    )
    assert "Seq Scan on interaction" in without, without

    restored = _explain(app_conn, domain, domain.manager, "приёмку")
    assert "Bitmap Index Scan on interaction_fts_gin" in restored, restored


def _timings(conn: psycopg.Connection[TupleRow], query: str, *, runs: int = 3) -> list[float]:
    """Время ответа поиска в миллисекундах. Первый прогон — прогрев, он не в счёт."""
    parameters = {
        "query": query,
        "candidates": CANDIDATE_LIMIT,
        "limit": 3,
        "cursor_rank": None,
        "cursor_id": None,
        "chunker_version": ACTIVE_CHUNKER_VERSION,
    }
    conn.execute(HISTORY_SEARCH_SQL, parameters).fetchall()
    samples: list[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        conn.execute(HISTORY_SEARCH_SQL, parameters).fetchall()
        samples.append((time.perf_counter() - started) * 1000)
    conn.rollback()
    return samples


def test_the_search_answers_in_milliseconds_on_a_corpus_of_the_large_order(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    bulk: uuid.UUID,
) -> None:
    """Время ответа на корпусе порядка профиля ``large``, узкий и широкий запрос.

    Порядок величины проверяется, а не точное число: замер зависит от машины, а
    утверждение здесь про механизм — «поиск не превращается в чтение таблицы».
    Без пометки ``LEAKPROOF`` тот же запрос на том же корпусе стоил 666–803 мс
    (замер ресёрча), то есть отличается на два порядка.

    **Широкий запрос меряется отдельно и намеренно.** Слово, стоящее почти в
    каждом письме, — это ``T-02-09-05``. Пока кандидаты отсекались с
    ``order by occurred_at desc``, такой запрос стоил **7 296–9 379 мс**: GIN
    отдаёт все совпадения, ``order by`` обязывает их прочитать, и
    RESTRICTIVE-политика вычисляет ``app.can_see`` на каждом. Отсечение без
    ``order by`` останавливает чтение на :data:`CANDIDATE_LIMIT`-й строке, и
    цена перестаёт зависеть от числа совпадений: замер после правки —
    38–41 мс против 31–33 мс у узкого.

    Потолок широкого запроса объявлен ВЧЕТВЕРО выше замера, а не «с запасом на
    порядок»: цена широкого запроса теперь не зависит от корпуса, и её возврат
    к сотням миллисекунд означал бы возврат к прежней форме отсечения — то
    есть ровно то, что этот узел обязан ловить.
    """
    total = owner.execute(
        "select count(*) from public.interaction where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert total is not None and total[0] >= BULK_SIZE, total

    _as(app_conn, domain, domain.manager)
    narrow = _timings(app_conn, "приёмку")
    _as(app_conn, domain, domain.manager)
    wide = _timings(app_conn, "монтажа")

    print(
        f"\n[ASK-08] корпус {total[0]} строк"
        f"\n  узкий запрос («приёмку», ~1 % корпуса):  "
        + ", ".join(f"{value:.1f} мс" for value in narrow)
        + "\n  широкий запрос («монтажа», ~99 % корпуса): "
        + ", ".join(f"{value:.1f} мс" for value in wide)
    )
    assert max(narrow) < 200, narrow
    assert max(wide) < 200, wide


# ---------------------------------------------------------------------------
# Границы формы запроса, проверяемые по исходнику
# ---------------------------------------------------------------------------


def test_the_query_never_builds_a_tsquery_by_hand() -> None:
    """Только ``websearch_to_tsquery``: `to_tsquery` со склейкой — инъекция и 500.

    Проверка по тексту запроса намеренно: ошибка наблюдаема только в исходнике и
    на пользовательском вводе, которого в узлах поведения может не оказаться.
    """
    assert "websearch_to_tsquery" in HISTORY_SEARCH_SQL
    assert HISTORY_SEARCH_SQL.count("to_tsquery(") == HISTORY_SEARCH_SQL.count(
        "websearch_to_tsquery("
    ), "в запросе есть to_tsquery помимо websearch_to_tsquery"


def test_the_query_does_not_repeat_the_visibility_predicate() -> None:
    """Второго предиката видимости нет (D-70).

    Повтор ``app.can_see`` измеренно дороже в 2.4–4.8 раза и плана не меняет:
    SQL-функция с подзапросами не встраивается (``hasSubLinks``). Граница —
    RESTRICTIVE-политика БД, и второе место, где написан тот же предикат, это
    второе место, где он может разойтись с первым.
    """
    assert "can_see" not in HISTORY_SEARCH_SQL
