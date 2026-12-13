"""Мессенджерная сессия в ленте клиента: контрагент, три поля, превью.

**Ловушка 7 фазы 7 дословно.** Контрагент строки ленты берётся выражением, у
которого до этого плана была ровно одна деградация — почтовый провенанс
``app.mail_message``. Мессенджерное взаимодействие проходит этот подзапрос с
``NULL`` и рисуется **без контрагента. Тихо.** Это не падение и не исключение:
это дырка в карточке, которую находят глазами и не находят узлом.

**Звено 2 цепочки критерия 2 МОЛЧИТ, и потому здесь два узла на один факт.**
Страница ленты и запрос ОДНОЙ записи — два разных SQL. Узел, написанный только
на страницу, зелен на реализации, которая правит один запрос из двух, а человек
видит дырку ровно в раскрытой карточке. Поэтому каждое утверждение этого файла
про поле строки предъявляется ОБЕИМ поверхностям отдельно.

**Обстановка строится продуктовой цепочкой** (:func:`corecrm.app.messenger.ingest.record_message`),
а не вставками в фикстуре. Довод тот же, что у ``test_history_feed.py`` с его
сидом: узел на самодельных строках зелен и на дереве, где цепочка записи
разошлась с тем, что читает лента. Здесь это особенно дорого — предмет узла есть
СОЕДИНЕНИЕ двух половин, написанных разными планами.

**Почтовая половина в этом же файле, и она не «на всякий случай».** Правка
выражения контрагента — это правка ОБЩЕГО выражения: третья ветка `coalesce`
стоит после почтовой и не имеет права её сдвинуть. Односторонняя проба
(«мессенджер нарисовался») регрессию почты не видит, потому что почта в ней не
участвует.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from corecrm.adapters.db.uow import Database
from corecrm.app.messenger import ingest
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_auth, test_bus, test_rls

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
database = test_rls.database

pytestmark = [pytest.mark.slow, pytest.mark.db]

CHANNEL = "telegram"
CHAT = "-100731"
SENDER_KEY = "77713"
SENDER_NAME = "Марина Соколова"
OPENED_AT = datetime(2026, 9, 8, 14, 32, tzinfo=UTC)

#: Первая реплика КОНЧАЕТСЯ прощанием, вторая несёт факт. Это и есть обстановка
#: молчащего дефекта превью: механизм «первая непустая строка тела сессии через
#: ``clean_body``» показал бы «Спасибо!» либо не показал ничего, а разговор шёл
#: ещё сутки (P7-03).
FIRST_REPLY = "Договор получили.\n\nСпасибо!"
SECOND_REPLY = "Скан подписанного пришлём до пятницы, счёт оплатим в понедельник."

#: Адрес письма, у которого лица нет. Живёт рядом с почтовым узлом: половина
#: «почта не тронута» проверяет ИМЕННО деградацию на адрес — ту ветку, которую
#: третья ветка `coalesce` могла бы сдвинуть.
LETTER_FROM = "zakupki@vetropark.test"


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им кладутся данные и им же смотрят в базу."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@dataclass(frozen=True, slots=True)
class Session:
    """Сессия мессенджера, записанная продуктовой цепочкой."""

    client_id: uuid.UUID
    contact_id: uuid.UUID
    interaction_id: uuid.UUID
    event_id: uuid.UUID
    replies: tuple[str, ...]


def _parsed(text: str, key: str, moment: datetime, chat: str) -> ParsedMessage:
    return ParsedMessage(
        external_key=key,
        chat_key=chat,
        sender_key=SENDER_KEY,
        sender_display=SENDER_NAME,
        text=text,
        occurred_at=moment,
        direction="in",
        truncated=False,
    )


async def _record_session(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    replies: tuple[str, ...],
    chat: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Записать сессию продуктовой цепочкой и вернуть её взаимодействие и запись ленты.

    Помощник, а не копия цикла в каждой фикстуре: две обстановки этого файла
    различаются ТЕКСТОМ реплик, и второй цикл разошёлся бы с первым молча —
    ровно тот класс, который фаза 7 уже поймала на двух списках одного факта.
    """
    actor = Actor(
        kind="human",
        id=UserId(domain.admin.user_id),
        tenant=TenantId(domain.tenant_id),
        capabilities=frozenset(),
    )
    interaction_id: uuid.UUID | None = None
    for index, text in enumerate(replies):
        async with database.unit_of_work(actor) as conn:
            recorded = await ingest.record_message(
                conn,
                tenant_id=domain.tenant_id,
                channel=CHANNEL,
                parsed=_parsed(text, f"{chat}:{index}", OPENED_AT + timedelta(minutes=index), chat),
                raw={"update_id": index},
            )
        assert recorded is not None, "цепочка записи не приняла реплику — обстановки нет"
        assert recorded.interaction_id is not None
        interaction_id = recorded.interaction_id
    assert interaction_id is not None

    row = owner.execute(
        "select id from public.history_event where source_id = %s", (interaction_id,)
    ).fetchone()
    assert row is not None, "цепочка записи не завела строки ленты — обстановки нет"
    return interaction_id, uuid.UUID(str(row[0]))


@pytest.fixture
async def session(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database
) -> AsyncIterator[Session]:
    """Клиент с лицом, привязкой чата к нему и сессией из ДВУХ реплик.

    Две, а не одна: счётчик реплик и превью по последней на сессии из одной
    реплики зелены у любой реализации, включая ту, которая берёт первую.
    """
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            domain.tenant_id,
            "ООО «Ветропарк»",
            "Ветропарк",
            f"{uuid.uuid4().int % 10**10:010d}",
            domain.admin.user_id,
        ),
    )
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, SENDER_NAME),
    )
    owner.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'account', %s)",
        (uuid.uuid4(), domain.tenant_id, contact_id, SENDER_KEY),
    )

    replies = (FIRST_REPLY, SECOND_REPLY)
    interaction_id, event_id = await _record_session(database, domain, owner, replies, CHAT)

    yield Session(
        client_id=client_id,
        contact_id=contact_id,
        interaction_id=interaction_id,
        event_id=event_id,
        replies=replies,
    )


@dataclass(frozen=True, slots=True)
class Letter:
    """Письмо БЕЗ лица: контрагент обязан деградировать на адрес провенанса."""

    client_id: uuid.UUID
    event_id: uuid.UUID


@pytest.fixture
def letter(domain: Contour, owner: psycopg.Connection[TupleRow]) -> Letter:
    """Почтовая запись ленты со своим провенансом и без привязки к лицу.

    Существует ради ВТОРОЙ половины пробы срывом: третья ветка `coalesce`
    стоит после почтовой, и «мессенджер нарисовался» ничего не говорит о том,
    что почта продолжает рисоваться как раньше.
    """
    client_id, mailbox_id, interaction_id, event_id = (uuid.uuid4() for _ in range(4))
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            domain.tenant_id,
            "ООО «Северный Стандарт»",
            "Северный Стандарт",
            f"{uuid.uuid4().int % 10**10:010d}",
            domain.admin.user_id,
        ),
    )
    owner.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
        "  subject, body, record_class)"
        " values (%s, %s, %s, null, 'email', 'in', %s, %s, %s, 'observed')",
        (
            interaction_id,
            domain.tenant_id,
            client_id,
            OPENED_AT,
            "Заявка на поставку",
            "Добрый день! Просим выставить счёт.",
        ),
    )
    owner.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host, smtp_port,"
        "  address, username, password_file)"
        " values (%s, %s, 'imap.test', 993, 'ssl', 'smtp.test', 465, %s, %s, '/dev/null')",
        (mailbox_id, domain.tenant_id, f"box-{mailbox_id.hex[:8]}@example.test", "box"),
    )
    owner.execute(
        "insert into app.mail_message"
        " (id, tenant_id, mailbox_id, folder, uid, external_key, from_addr, to_addrs,"
        "  body_text, classification, interaction_id, group_id)"
        " values (%s, %s, %s, 'INBOX', 1, %s, %s, %s, %s, 'history', %s, %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            mailbox_id,
            f"key-{interaction_id.hex[:8]}",
            LETTER_FROM,
            ["box@example.test"],
            "Добрый день! Просим выставить счёт.",
            interaction_id,
            uuid.uuid4(),
        ),
    )
    owner.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id,"
        "  actor_kind, actor_id, record_class, title, body, payload)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', null, 'observed', %s, %s, %s)",
        (
            event_id,
            domain.tenant_id,
            client_id,
            OPENED_AT,
            interaction_id,
            "Заявка на поставку",
            "Добрый день! Просим выставить счёт.",
            Json({}),
        ),
    )
    return Letter(client_id=client_id, event_id=event_id)


async def _feed_row(http: AsyncClient, seeded: Session) -> dict[str, Any]:
    """Строка ленты сессии со СТРАНИЦЫ — звено 1 цепочки критерия 2."""
    response = await http.get(f"/api/clients/{seeded.client_id}/history", params={"limit": 100})
    assert response.status_code == 200, response.text
    items = [item for item in response.json()["items"] if item["source_kind"] == "interaction"]
    assert len(items) == 1, f"ожидалась ровно одна строка сессии, пришло {len(items)}"
    row: dict[str, Any] = items[0]
    return row


async def _record(http: AsyncClient, client_id: uuid.UUID, event_id: uuid.UUID) -> dict[str, Any]:
    """ОДНА запись — звено 2 цепочки критерия 2. Оно МОЛЧИТ, поэтому узел отдельный."""
    response = await http.get(f"/api/clients/{client_id}/history/{event_id}")
    assert response.status_code == 200, response.text
    row: dict[str, Any] = response.json()
    return row


# ---------------------------------------------------------------------------
# Ловушка 7: контрагент — из ЛИЦА, в ОБОИХ запросах
# ---------------------------------------------------------------------------


async def test_the_messenger_row_of_the_page_names_its_counterpart(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Звено 1: контрагент сессии на СТРАНИЦЕ ленты — имя лица, а не пустота.

    Дефект, который этот узел закрывает, не поднимает исключения: почтовый
    подзапрос отдаёт ``NULL``, строка рисуется без первого сегмента и без
    монограммы, и найти это можно только глазами.
    """
    await login(client, domain.admin)
    row = await _feed_row(client, session)
    assert row["sender"] == SENDER_NAME, (
        f"мессенджерная строка ленты пришла без контрагента — ровно ловушка 7: {row['sender']!r}"
    )


async def test_the_single_messenger_record_names_its_counterpart(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Звено 2, МОЛЧАЩЕЕ: одиночная запись — второй SQL, и он забывается первым.

    Узел существует отдельно от узла страницы намеренно: правка одного запроса
    из двух оставляет страницу зелёной, а дырку — ровно в раскрытой карточке,
    то есть там, где человек читает переписку.
    """
    await login(client, domain.admin)
    row = await _record(client, session.client_id, session.event_id)
    assert row["sender"] == SENDER_NAME, (
        f"запрос ОДНОЙ записи пришёл без контрагента — звено 2 цепочки пропущено: {row['sender']!r}"
    )


async def test_the_counterpart_degrades_to_the_channel_provenance_when_the_person_is_nameless(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    session: Session,
) -> None:
    """Деградация мессенджера — ``sender_display`` провенанса КАНАЛА, не почты.

    **Обстановка синтетическая, и это объявлено.** Сессия заводится только после
    того, как ключ отправителя нашёл лицо, поэтому «сессия без лица» на живой
    цепочке недостижима (случай №1 каталога холостых проб). Пустое имя лица —
    единственная ЗАКОННАЯ обстановка, в которой видно, какая именно ветка
    деградации сработала: без неё узел не отличает «взяли лицо» от «взяли
    провенанс».
    """
    owner.execute("update public.contact set full_name = '' where id = %s", (session.contact_id,))
    await login(client, domain.admin)

    page_row = await _feed_row(client, session)
    record_row = await _record(client, session.client_id, session.event_id)
    for surface, row in (("страница", page_row), ("одна запись", record_row)):
        assert row["sender"] == SENDER_NAME, (
            f"{surface}: контрагент не деградировал на провенанс КАНАЛА — "
            "мессенджерная ветка `coalesce` отсутствует или стоит после почтовой: "
            f"{row['sender']!r}"
        )


async def test_a_letter_without_a_person_still_degrades_to_its_address(
    client: AsyncClient, domain: Contour, letter: Letter
) -> None:
    """Вторая половина: почта рисуется КАК РАНЬШЕ — адресом провенанса.

    Третья ветка `coalesce` стоит ПОСЛЕ почтовой, и «мессенджер нарисовался»
    ничего не говорит о том, что почтовая ветка осталась достижимой. Узел зелен
    до правки и обязан остаться зелёным после.
    """
    await login(client, domain.admin)
    response = await client.get(f"/api/clients/{letter.client_id}/history", params={"limit": 100})
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 1, f"ожидалась одна почтовая строка, пришло {len(items)}"
    assert items[0]["sender"] == LETTER_FROM, (
        f"почтовая деградация на адрес сломана правкой выражения: {items[0]['sender']!r}"
    )

    record = await _record(client, letter.client_id, letter.event_id)
    assert record["sender"] == LETTER_FROM, (
        f"почтовая деградация сломана в запросе ОДНОЙ записи: {record['sender']!r}"
    )


# ---------------------------------------------------------------------------
# Звенья 1–3: канал, счётчик реплик и пометка контура доезжают до ответа
# ---------------------------------------------------------------------------


async def test_the_session_row_carries_channel_count_and_perimeter(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Три поля строки сессии: ключ канала, число реплик, пометка контура.

    Счётчик — ровно то, по чему интерфейс узнаёт «это диалог» и НЕ рисует
    направление (`P7-01`). Он же обязан быть числом реплик, а не числом строк
    ленты: сессия одна, реплик две.
    """
    await login(client, domain.admin)
    row = await _feed_row(client, session)

    assert row["channel"] == CHANNEL, f"канал не доехал до строки ленты: {row['channel']!r}"
    assert row["message_count"] == len(session.replies), (
        f"счётчик реплик неверен: {row['message_count']!r} при {len(session.replies)} репликах"
    )
    assert row["out_of_perimeter"] is False, (
        "Telegram помечен как выходящий за контур — пометка взята не из реестра"
    )


async def test_the_session_row_carries_the_address_of_the_conversation_itself(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Строка ленты несёт ОБА идентификатора, и они РАЗНЫЕ (`D47`).

    ``id`` адресует строку ленты (``public.history_event``): по нему грузится
    исходник и по нему приходит ссылка ASK. ``source_id`` адресует саму
    переписку (``public.interaction``): его ждут команда ``telegram.send`` и
    ``GET /api/interactions/{id}/outbound``.

    **Утверждается НЕРАВЕНСТВО, а не только равенство.** Узел, проверяющий одно
    равенство, зелен и у контракта, в котором ``source_id`` просто продублировал
    ``id``, — то есть у ровно того дефекта, который приёмка и нашла: поверхность
    ответа слала идентификатор события, команда отвечала ``400
    REPLY_TARGET_MISSING``, очередь на чужой адрес отвечала ``200`` и пустым
    списком, и **менеджер не мог ответить из CRM** (разрыв приёмки № 1,
    критерий успеха № 1 фазы).
    """
    await login(client, domain.admin)
    row = await _feed_row(client, session)

    assert row["source_id"] == str(session.interaction_id), (
        f"адрес переписки не доехал до строки ленты: {row['source_id']!r} "
        f"при взаимодействии {session.interaction_id}"
    )
    assert row["id"] == str(session.event_id)
    assert row["source_id"] != row["id"], (
        "два идентификатора одной записи совпали — различие, ради которого поле и заведено, исчезло"
    )


async def test_a_letter_row_has_no_reply_counter_at_all(
    client: AsyncClient, domain: Contour, letter: Letter
) -> None:
    """У письма счётчик — ``null``, и это НЕ ноль.

    «У письма нет реплик» и «у письма ноль реплик» — разные факты: по первому
    интерфейс не рисует пятого сегмента вовсе, по второму нарисовал бы
    «0 сообщений». Ноль здесь был бы придуманным сервером значением.
    """
    await login(client, domain.admin)
    response = await client.get(f"/api/clients/{letter.client_id}/history", params={"limit": 100})
    assert response.status_code == 200, response.text
    row = response.json()["items"][0]

    assert row["channel"] == "email", f"канал письма не доехал: {row['channel']!r}"
    assert row["message_count"] is None, (
        f"у письма счётчик реплик обязан быть null, а не {row['message_count']!r}"
    )
    assert row["out_of_perimeter"] is False


async def test_the_perimeter_flag_comes_from_the_registry(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], session: Session
) -> None:
    """Пометка контура — свойство КАНАЛА из реестра, а не список имён в ленте.

    **Обстановка синтетическая, и это объявлено.** У WhatsApp заглушка
    врождённая (входящие требуют публичного вебхука), поэтому живой сессии этого
    канала в контуре не бывает и быть не может — единственная достижимая проба
    значения ``True`` строится подменой канала уже записанной сессии (случай №1
    каталога холостых проб `07-03`). Без неё узел доказывал бы ровно одну
    половину: что ``False`` приходит у канала, у которого он и так ``False``.
    """
    owner.execute(
        "update public.interaction set channel = 'whatsapp' where id = %s",
        (session.interaction_id,),
    )
    await login(client, domain.admin)
    row = await _feed_row(client, session)

    assert row["channel"] == "whatsapp"
    assert row["out_of_perimeter"] is True, (
        "канал реестра с out_of_perimeter=True приехал без пометки — "
        "значение вычисляется не из реестра"
    )


# ---------------------------------------------------------------------------
# Раскрытая сессия: реплики со своей координатой
# ---------------------------------------------------------------------------


async def test_the_expanded_session_returns_its_replies_oldest_first(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Реплики раскрытой сессии: автор, вид актора, момент, текст и координата.

    Порядок — СТАРЫЕ СВЕРХУ: внутри разговора время идёт вперёд, тогда как лента
    снаружи остаётся обратной (`07-UI-SPEC` § Раскрытая сессия).
    """
    await login(client, domain.admin)
    record = await _record(client, session.client_id, session.event_id)

    replies = record["replies"]
    assert [reply["text"] for reply in replies] == list(session.replies), (
        "реплики раскрытой сессии пришли не те или не в том порядке: "
        f"{[reply['text'] for reply in replies]}"
    )
    assert all(reply["author"] == SENDER_NAME for reply in replies), (
        f"автор реплики не назван именем лица: {[reply['author'] for reply in replies]}"
    )
    assert {reply["actor_kind"] for reply in replies} == {"system"}, (
        "у входящей реплики актора CRM нет — вид обязан быть тем же, что у строки "
        f"письма, приехавшего каналом: {[reply['actor_kind'] for reply in replies]}"
    )


async def test_each_reply_carries_the_coordinate_that_finds_it_in_the_body(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """``char_from`` РЕЖЕТ склеенное тело сессии обратно в реплику.

    Проверяется срезом настоящего тела, а не наличием числа: съехавшая на два
    символа координата не падает — она подсвечивает чужой текст и молчит
    (`P7-07`). Поиск по тексту запрещён тем же правилом: «Спасибо!» в этом
    диалоге встречается в первой реплике, а факт лежит во второй.
    """
    await login(client, domain.admin)
    record = await _record(client, session.client_id, session.event_id)

    body = record["raw_body"]
    assert body, "тела сессии нет — резать нечего"
    for reply in record["replies"]:
        start = reply["char_from"]
        assert body[start : start + len(reply["text"])] == reply["text"], (
            f"координата {start} не находит своей реплики в теле сессии"
        )

    offsets = [reply["char_from"] for reply in record["replies"]]
    assert offsets[0] == 0, "координата первой реплики — ноль, а не «пока ноль»"
    assert offsets[1] == len(session.replies[0]) + len(ingest.REPLY_SEPARATOR), (
        f"координата второй реплики не учла разделителя реплик: {offsets}"
    )


async def test_a_letter_has_no_replies(
    client: AsyncClient, domain: Contour, letter: Letter
) -> None:
    """У письма реплик нет, и это пустой список, а не отсутствующий ключ.

    Ключ, отсутствующий в ответе, — это ``undefined`` в браузере, то есть ровно
    молчащее звено: интерфейс не отличил бы «реплик нет» от «сервер их не
    прислал».
    """
    await login(client, domain.admin)
    record = await _record(client, letter.client_id, letter.event_id)
    assert record["replies"] == []


# ---------------------------------------------------------------------------
# Превью — ПОСЛЕДНЯЯ реплика (`P7-03`): молчащий дефект, экранная половина
# ---------------------------------------------------------------------------

#: Второй чат того же собеседника. Нужен ради обстановки, в которой прежний
#: механизм не «показывает не то», а НЕ ПОКАЗЫВАЕТ НИЧЕГО.
FAREWELL_CHAT = "-100732"

#: Сессия, ОТКРЫТАЯ прощанием. `clean_body` якорит «Всего доброго» началом
#: строки и обрывает на нём чистое тело — то есть у склеенного тела сессии
#: чистого префикса нет вовсе, и превью прежним механизмом исчезает МОЛЧА.
FAREWELL_FIRST = "Всего доброго!"
FAREWELL_SECOND = "Да, и ещё: отгрузку перенесли на 14 апреля."


@pytest.fixture
async def farewell(
    session: Session,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> Session:
    """Вторая сессия того же собеседника, открытая прощанием.

    Строится на лице и привязке, заведённых фикстурой ``session``: второй
    собеседник не нужен, а нужен второй ТЕКСТ.
    """
    interaction_id, event_id = await _record_session(
        database, domain, owner, (FAREWELL_FIRST, FAREWELL_SECOND), FAREWELL_CHAT
    )
    return Session(
        client_id=session.client_id,
        contact_id=session.contact_id,
        interaction_id=interaction_id,
        event_id=event_id,
        replies=(FAREWELL_FIRST, FAREWELL_SECOND),
    )


async def _row_of(http: AsyncClient, seeded: Session) -> dict[str, Any]:
    """Строка ленты ИМЕННО этой сессии: у клиента их может быть несколько."""
    response = await http.get(f"/api/clients/{seeded.client_id}/history", params={"limit": 100})
    assert response.status_code == 200, response.text
    rows = [item for item in response.json()["items"] if item["id"] == str(seeded.event_id)]
    assert len(rows) == 1, f"строки сессии {seeded.event_id} нет в ленте"
    row: dict[str, Any] = rows[0]
    return row


async def test_the_session_preview_is_the_last_reply_and_not_the_first(
    client: AsyncClient, domain: Contour, session: Session
) -> None:
    """Превью строки сессии — ПОСЛЕДНЯЯ реплика (`P7-03`).

    Диалог узнаётся по тому, чем он кончился; первая реплика суточной переписки
    — археология. Прежний механизм («первая непустая строка тела сессии через
    ``clean_body``») показал бы начало ВЧЕРАШНЕЙ реплики, и симптом читался бы
    так: «в ленте видно прощание, а разговор шёл ещё сутки».
    """
    await login(client, domain.admin)
    row = await _row_of(client, session)

    assert row["body"] == SECOND_REPLY, f"превью взято не из последней реплики: {row['body']!r}"
    assert row["body"] != FIRST_REPLY.split("\n")[0], (
        "превью показывает первую реплику — прежний механизм не заменён"
    )


async def test_the_preview_does_not_vanish_when_the_session_opens_with_a_farewell(
    client: AsyncClient, domain: Contour, farewell: Session
) -> None:
    """Тот же дефект в самой опасной форме: превью ИСЧЕЗАЕТ, а не врёт.

    ``clean_body`` написан против почтового хвоста и обрывает тело на первой же
    строке-прощании. На склеенном теле сессии это означает пустое чистое тело —
    то есть строка ленты теряет превью целиком, без единого исключения. Ровно
    поэтому исключение из `D-63` объявлено, а не «как-нибудь»: дефект молчит.
    """
    await login(client, domain.admin)
    row = await _row_of(client, farewell)

    assert row["body"] == FAREWELL_SECOND, (
        f"превью сессии, открытой прощанием, потеряно или взято не оттуда: {row['body']!r}"
    )


async def test_the_preview_is_absent_when_the_last_reply_carries_no_text(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    session: Session,
) -> None:
    """Стикер последней репликой ⇒ ``body = null``, а не прочерк и не подмена.

    **Обстановка синтетическая, и это объявлено.** Разбор апдейта пустой текст
    отвергает (`07-05`: «нечего учитывать»), поэтому реплика без текста
    записывается сюда напрямую — единственный способ построить состояние 3
    Экрана 23. Утверждение при этом продуктовое: пустое превью не имеет права
    молча выродиться в первую реплику.
    """
    owner.execute(
        "insert into app.messenger_message"
        " (id, tenant_id, channel, external_key, chat_key, direction, sender_key,"
        "  sender_display, body_text, body_offset, raw, occurred_at, classification,"
        "  interaction_id)"
        " values (%s, %s, %s, %s, %s, 'in', %s, %s, '', %s, '{}'::jsonb, %s, 'history', %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            CHANNEL,
            f"{CHAT}:sticker",
            CHAT,
            SENDER_KEY,
            SENDER_NAME,
            0,
            OPENED_AT + timedelta(minutes=9),
            session.interaction_id,
        ),
    )
    await login(client, domain.admin)
    row = await _row_of(client, session)

    assert row["body"] is None, (
        f"превью пустой последней реплики подменено чужим текстом: {row['body']!r}"
    )


async def test_a_letter_preview_is_still_cut_by_clean_body(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], letter: Letter
) -> None:
    """Почта считает превью ПРЕЖНИМ механизмом: исключение из `D-63` не расползлось.

    Письмо, чья первая непустая строка является маркером шума, чистого тела не
    имеет вовсе — и превью у него ``null``. Если бы исключение из `D-63`
    применилось ко всем записям, здесь стояла бы строка подписи, то есть человек
    видел бы в ленте шум вместо пустоты.
    """
    owner.execute(
        "update public.interaction set body = %s where id ="
        " (select source_id from public.history_event where id = %s)",
        ("С уважением,\nПётр Ильин", letter.event_id),
    )
    await login(client, domain.admin)
    response = await client.get(f"/api/clients/{letter.client_id}/history", params={"limit": 100})
    assert response.status_code == 200, response.text
    row = response.json()["items"][0]

    assert row["body"] is None, (
        f"почтовое превью перестало проходить через clean_body: {row['body']!r}"
    )
