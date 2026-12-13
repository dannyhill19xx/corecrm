"""Цепочка записи реплики против настоящего Postgres: строки, а не форма.

Разделение с ``tests/unit/test_messenger_contract.py`` несущее и объявлено там
же: узел без БД доказывает ФОРМУ цепочки (состав и порядок шагов), но принимает
любой SQL — в том числе тот, на котором настоящий сервер падает. Здесь
проверяется исполнимость и результат.

Что ловится, по одному симптому на узел:

* **Предикат частичного индекса выпал из ``on conflict``.** Симптом — падение
  вставки сессии на живой базе при зелёном узле формы (Pitfall 5 фазы 3), и
  fake-UoW этого не увидит никогда.
* **Повтор апдейта записал вторую историю.** Считается ЧИСЛОМ строк в четырёх
  таблицах, а не наличием: «дубля нет» зелено и там, где первая запись
  потерялась.
* **Неопознанный собеседник завёл клиента.** ``CLIENT-11``: автопривязки по
  имени или username нет.
* **Фрагмент уехал с чужим видом источника.** Он не падает и не находится
  соединением выдачи — реплика есть в базе, есть в ленте, и её нет в ответе.
* **Очередь разбора приняла реплику.** Сегодня она её принять НЕ МОЖЕТ, и это
  объявлено, а не забыто: узел читает каталог и покраснеет в день, когда
  колонка появится (см. :func:`test_the_triage_queue_still_accepts_only_mail`).
* **Вторая реплика получила ключ фрагмента первой** (ловушка 5). На настоящем
  первичном ключе это либо падение, либо — с ``on conflict do nothing`` — молча
  потерянный фрагмент; узел считает РАЗЛИЧНЫЕ ключи, а не их число.
* **Реплика после строки-маркера исчезла из индекса** (ловушка 6). ``clean_body``
  возвращает ПРЕФИКС, и на склеенном теле сессии первое же «Всего доброго»
  выбрасывает всё последующее. Симптом на языке жалобы: «ASK не знает того, что
  человек видит в карточке».
* **Координата цитаты съехала.** Проверяется срезом настоящего
  ``public.interaction.body`` по ``char_from``/``char_to``, а не наличием строк:
  съехавшая ссылка подсвечивает чужой текст и молчит.

Транзакция узла — та же, что у цепочки, и это не удобство: ``record_message``
не коммитит, потому что коммит — право вызывающего, и ровно этим не существует
половинных состояний.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from corecrm.adapters.db.uow import Database
from corecrm.app.messenger import ingest
from corecrm.app.messenger.channels import CHANNELS
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.messenger.session import SESSION_WINDOW, session_external_id
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_rls

pytestmark = [pytest.mark.slow, pytest.mark.db]

app_role_url = test_rls.app_role_url
database = test_rls.database

CHANNEL = "telegram"
CHAT = "-100200"
SENDER_KEY = "77712"
SENDER_NAME = "Марина Соколова"
SENT_AT = datetime(2026, 9, 8, 14, 32, tzinfo=UTC)

#: Реплика из двух абзацев: узел про фрагменты обязан получить их ДВА, иначе
#: «спаны появились» зелено и на реализации, которая кладёт один пустой.
BODY = "Добрый день! Подтверждаем срок поставки.\n\nСмета придёт до пятницы."

RAW: dict[str, Any] = {
    "update_id": 41,
    "message": {"message_id": 41, "chat": {"id": -100200}, "text": BODY},
}


def _parsed(**overrides: Any) -> ParsedMessage:
    fields: dict[str, Any] = {
        "external_key": f"{CHAT}:41",
        "chat_key": CHAT,
        "sender_key": SENDER_KEY,
        "sender_display": SENDER_NAME,
        "text": BODY,
        "occurred_at": SENT_AT,
        "direction": "in",
        "truncated": False,
    }
    fields.update(overrides)
    return ParsedMessage(**fields)


class Domain:
    """Тенант с клиентом, лицом и привязкой чата к этому лицу."""

    def __init__(self, actor: Actor, client_id: uuid.UUID, contact_id: uuid.UUID) -> None:
        self.actor = actor
        self.tenant_id = uuid.UUID(str(actor.tenant))
        self.client_id = client_id
        self.contact_id = contact_id


@pytest.fixture
async def domain(database: Database, migrated_db: str) -> AsyncIterator[Domain]:
    """Свежий тенант. Заводится и убирается РОЛЬЮ ПРИЛОЖЕНИЯ — тем же путём, что продукт.

    Уборка безусловна и идёт в ``finally``: узел ``07-01`` заплатил десятью
    минутами против восьми секунд за уборку, оставшуюся за открытой
    транзакцией. Порядок удаления обратный порядку внешних ключей.
    """
    actor = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset(),
    )
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    async with database.unit_of_work(actor) as conn:
        await conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(actor.tenant), f"m-{actor.tenant.hex[:12]}", "Тенант канала"),
        )
        await conn.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (str(actor.id), str(actor.tenant), f"u-{actor.id.hex[:12]}@example.test", "Менеджер"),
        )
        await conn.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
            " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
            (
                str(client_id),
                str(actor.tenant),
                "ООО «Ветропарк»",
                "Ветропарк",
                f"{uuid.uuid4().int % 10**10:010d}",
                str(actor.id),
            ),
        )
        await conn.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, %s)",
            (str(contact_id), str(actor.tenant), str(client_id), SENDER_NAME),
        )
        await conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'account', %s)",
            (str(uuid.uuid4()), str(actor.tenant), str(contact_id), SENDER_KEY),
        )
    try:
        yield Domain(actor, client_id, contact_id)
    finally:
        # Уборка идёт ВЛАДЕЛЬЦЕМ, а не ролью приложения, и это не срезание угла:
        # `public.history_event` append-only, удаление отказывает и владельцу
        # тоже, поэтому триггер гасится на время уборки — а «disable trigger»
        # прикладной роли не разрешён по построению (она намеренно не владелец).
        # Тот же приём и тот же довод, что у `policy_tenant` фазы 6.
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute("alter table public.history_event disable trigger user")
            try:
                for statement in (
                    "delete from app.outbox where tenant_id = %s",
                    "delete from public.content_span where tenant_id = %s",
                    "delete from public.history_event where tenant_id = %s",
                    "delete from app.messenger_message where tenant_id = %s",
                    "delete from public.interaction where tenant_id = %s",
                    "delete from public.identity where tenant_id = %s",
                    "delete from public.contact where tenant_id = %s",
                    "delete from public.client where tenant_id = %s",
                    "delete from app.app_user where tenant_id = %s",
                    "delete from app.tenant where id = %s",
                ):
                    admin.execute(statement, (str(actor.tenant),))
            finally:
                admin.execute("alter table public.history_event enable trigger user")


async def _count(conn: Any, table: str, tenant_id: uuid.UUID) -> int:
    cursor = await conn.execute(
        f"select count(*) from {table} where tenant_id = %s",
        (str(tenant_id),),
    )
    row = await cursor.fetchone()
    return int(row[0])


CHAIN_TABLES = (
    "app.messenger_message",
    "public.interaction",
    "public.history_event",
    "app.outbox",
)


# ---------------------------------------------------------------------------
# цепочка целиком
# ---------------------------------------------------------------------------


async def test_the_whole_chain_lands_in_one_transaction(database: Database, domain: Domain) -> None:
    """Первая реплика: строки во всех пяти таблицах, и вставка сессии исполнима.

    Исполнимость — половина предмета этого файла: ``on conflict`` с предикатом
    частичного индекса на fake-UoW проходит любой, а на настоящем сервере без
    ``where external_id is not null`` PostgreSQL не находит арбитра и падает.
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        assert recorded is not None
        assert recorded.classification == "history"
        assert recorded.session == ingest.SESSION_OPENED
        interaction_id = recorded.interaction_id
        assert interaction_id is not None

        for table in CHAIN_TABLES:
            assert await _count(conn, table, domain.tenant_id) == 1, table

        cursor = await conn.execute(
            "select channel, direction, external_id, subject, body, client_id, contact_id"
            "  from public.interaction where id = %s",
            (str(interaction_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        channel, direction, external_id, subject, body, client_id, contact_id = row
        assert channel == CHANNEL
        assert direction == "in"
        assert external_id == session_external_id(CHANNEL, CHAT, SENT_AT)
        assert subject is None, "у сессии темы нет — иначе `subject ?? title` источника ASK лжёт"
        assert body == BODY
        assert uuid.UUID(str(client_id)) == domain.client_id
        assert uuid.UUID(str(contact_id)) == domain.contact_id

        cursor = await conn.execute(
            "select interaction_id, body_offset, classification, channel"
            "  from app.messenger_message where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        provenance = await cursor.fetchone()
        assert provenance is not None
        assert uuid.UUID(str(provenance[0])) == interaction_id, "провенанс не связан с сессией"
        assert provenance[1] == 0, (
            "координата первой реплики в теле сессии — ноль, а не «пока ноль»"
        )
        assert provenance[2] == "history"
        assert provenance[3] == CHANNEL


async def test_the_feed_row_names_the_channel_and_the_person(
    database: Database, domain: Domain
) -> None:
    """Заголовок сессии называет канал и собеседника (P7-04) и заморожен.

    Он же сегмент «где» у источника ответа ASK: темы у сессии нет, поэтому в
    списке источников встанет ровно он. Проверяется ЗНАЧЕНИЕ в базе, а не
    возврат функции: между ними лежит вся вставка.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        cursor = await conn.execute(
            "select title, source_kind, actor_kind, record_class, occurred_at, group_id"
            "  from public.history_event where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        title, source_kind, actor_kind, record_class, occurred_at, group_id = row
        assert title == f"Переписка в {CHANNELS[CHANNEL].label} с {SENDER_NAME}"
        assert CHANNELS[CHANNEL].label in title and SENDER_NAME in title
        assert source_kind == "interaction"
        assert actor_kind == "system"
        assert record_class == "observed"
        assert occurred_at == SENT_AT, "момент строки ленты — момент ОТКРЫТИЯ сессии"
        assert group_id is None, "тредов у чата нет"


async def test_the_outbox_event_is_the_one_the_mail_chain_already_publishes(
    database: Database, domain: Domain
) -> None:
    """То же ``interaction.created``: новых consumer-имён фаза не заводит."""
    from corecrm.app.mail.ingest import INTERACTION_CREATED

    async with database.unit_of_work(domain.actor) as conn:
        recorded = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        assert recorded is not None
        cursor = await conn.execute(
            "select subject, payload from app.outbox where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        assert row[0] == INTERACTION_CREATED
        assert row[1]["client_id"] == str(domain.client_id)
        assert row[1]["interaction_id"] == str(recorded.interaction_id)


# ---------------------------------------------------------------------------
# спаны: вход индекса ASK
# ---------------------------------------------------------------------------


async def test_the_span_carries_the_channel_and_not_the_table_name(
    database: Database, domain: Domain
) -> None:
    """``source_kind`` фрагмента — КАНАЛ из реестра, а не ``email`` и не имя таблицы.

    Фрагмент с чужим видом источника не падает: он просто не находится
    соединением на выдаче ASK. Симптом читается как «ASK не знает того, что
    человек видит в карточке» — то есть как дефект поиска, а не записи.
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        assert recorded is not None
        cursor = await conn.execute(
            "select source_kind, source_id, ord, subject_id, record_class, char_from, char_to"
            "  from public.content_span where tenant_id = %s order by ord",
            (str(domain.tenant_id),),
        )
        spans = await cursor.fetchall()
        assert len(spans) == 2, "два абзаца реплики обязаны дать два фрагмента"
        assert {row[0] for row in spans} == {CHANNELS[CHANNEL].key}
        assert "email" not in {row[0] for row in spans}
        assert [row[2] for row in spans] == [0, 1]
        for row in spans:
            assert uuid.UUID(str(row[1])) == recorded.interaction_id
            assert uuid.UUID(str(row[3])) == domain.client_id
            assert row[4] == "observed"
        # Координаты первой реплики отсчитываются от тела сессии, потому что
        # тело сессии в момент открытия РАВНО её тексту. Со второй реплики оба
        # смещения обязаны сдвигаться — предмет плана 07-09.
        assert spans[0][5] == 0
        assert BODY[spans[1][5] : spans[1][6]].startswith("Смета")


async def test_a_span_key_repeats_the_frozen_formula(database: Database, domain: Domain) -> None:
    """Ключ фрагмента — та же замороженная ``span_id``, что у почты и у сида.

    Нарезка ОДНА на дерево (D-11), и своя вставка её не раздваивает: узел
    сверяет ключ с формулой, а не с самим собой.
    """
    from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
    from corecrm.domain.spans import span_id

    async with database.unit_of_work(domain.actor) as conn:
        recorded = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        assert recorded is not None and recorded.interaction_id is not None
        cursor = await conn.execute(
            "select id from public.content_span where tenant_id = %s order by ord",
            (str(domain.tenant_id),),
        )
        rows = await cursor.fetchall()
        assert [uuid.UUID(str(row[0])) for row in rows] == [
            span_id(recorded.interaction_id, ord_, ACTIVE_CHUNKER_VERSION) for ord_ in (0, 1)
        ]


# ---------------------------------------------------------------------------
# идемпотентность ОГРАНИЧЕНИЕМ
# ---------------------------------------------------------------------------


async def test_a_repeated_update_writes_nothing_and_returns_none(
    database: Database, domain: Domain
) -> None:
    """Перевыдача апдейта: ``None`` ОГРАНИЧЕНИЕМ, и число строк не меняется.

    Обстановка выбрана так, чтобы сработал именно уникальный индекс
    ``(tenant_id, channel, external_key)``, а не какая-нибудь проверка по
    дороге: реплика неопознанного собеседника сессии не открывает, значит
    поиск открытой сессии её не перехватывает и повтор доходит до вставки.
    Обстановку пришлось назвать явно — иначе узел доказывал бы ранний выход
    ветки роста, а не ограничение (случай №4 каталога).

    Считается ЧИСЛОМ, а не наличием: «второй строки нет» зелено и там, где
    потерялась первая.
    """
    stranger = _parsed(sender_key="999999", sender_display="Незнакомец")
    async with database.unit_of_work(domain.actor) as conn:
        first = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=stranger, raw=RAW
        )
        assert first is not None
        before = await _count(conn, "app.messenger_message", domain.tenant_id)
        assert before == 1

        second = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=stranger, raw=RAW
        )
        assert second is None, "повтор вернул отчёт вместо None — ранний выход снят"
        assert await _count(conn, "app.messenger_message", domain.tenant_id) == before


async def test_a_repeat_of_a_history_reply_past_the_window_also_hits_the_constraint(
    database: Database, domain: Domain
) -> None:
    """Вторая достижимая обстановка ограничения — и она про ОПОЗНАННУЮ реплику.

    Сессия закрылась по окну, поэтому перевыдача той же реплики мимо ветки
    роста доходит до вставки и упирается в уникальный индекс. Узел существует
    потому, что предыдущий доказывает ограничение на НЕопознанном собеседнике,
    а ветка истории идёт другой дорогой — общего у них только сам индекс.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        # Реплика приходит с тем же external_key, но «сейчас» уже за окном:
        # так выглядит ресинк канала после долгого простоя.
        stale_repeat = _parsed(occurred_at=SENT_AT + SESSION_WINDOW + timedelta(minutes=1))
        again = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=stale_repeat, raw=RAW
        )
        assert again is None
        assert await _count(conn, "app.messenger_message", domain.tenant_id) == 1
        assert await _count(conn, "public.interaction", domain.tenant_id) == 1


async def test_a_repeat_inside_an_open_session_is_held_by_the_constraint_now(
    database: Database, domain: Domain
) -> None:
    """Третья обстановка повтора, и с планом ``07-09`` её держит ОГРАНИЧЕНИЕ.

    До ветки роста повтор внутри окна перехватывался ПРОВЕРКОЙ: цепочка уходила
    в пустой шов раньше вставки провенанса, и это было безопасно ровно потому,
    что дублировать было нечего. Ветка начала писать — и гарантию взяло на себя
    то же ограничение ``(tenant_id, channel, external_key)``, что держит две
    другие обстановки повтора (D11).

    Узел переписан вместе с веткой, а не «поправлен»: прежний утверждал
    ``messenger_message_id is None``, то есть ровно то, что ветка роста больше
    делать не имеет права. Различие между «повтор невозможен по ограничению» и
    «повтор некуда записать» видно только названным.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        counts = {table: await _count(conn, table, domain.tenant_id) for table in CHAIN_TABLES}
        spans = await _count(conn, "public.content_span", domain.tenant_id)
        cursor = await conn.execute(
            "select body from public.interaction where tenant_id = %s", (str(domain.tenant_id),)
        )
        row = await cursor.fetchone()
        body_before = str(row[0])

        again = await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        assert again is None, "повтор реплики внутри окна вернул отчёт вместо None"
        assert {
            table: await _count(conn, table, domain.tenant_id) for table in CHAIN_TABLES
        } == counts
        assert await _count(conn, "public.content_span", domain.tenant_id) == spans
        cursor = await conn.execute(
            "select body from public.interaction where tenant_id = %s", (str(domain.tenant_id),)
        )
        row = await cursor.fetchone()
        assert str(row[0]) == body_before, "тело сессии выросло на повторе той же реплики"


async def test_a_reply_in_the_window_does_not_open_a_second_session(
    database: Database, domain: Domain
) -> None:
    """Вторая реплика в окне: сессия одна, строка ленты одна.

    Единица ленты — ОДНА сессия, которая растёт. Здесь утверждается только то,
    что второй сессии не появляется; что именно вырастает — предмет раздела
    «рост сессии» ниже.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        grown = await ingest.record_message(
            conn,
            tenant_id=domain.tenant_id,
            channel=CHANNEL,
            parsed=_parsed(
                external_key=f"{CHAT}:42",
                occurred_at=SENT_AT + timedelta(hours=2),
                text="И ещё: счёт можно на ту же организацию?",
            ),
            raw=RAW,
        )
        assert grown is not None
        assert grown.session == ingest.SESSION_CONTINUES
        assert await _count(conn, "public.interaction", domain.tenant_id) == 1
        assert await _count(conn, "public.history_event", domain.tenant_id) == 1


async def test_a_reply_outside_the_window_opens_the_next_session(
    database: Database, domain: Domain
) -> None:
    """Реплика за окном — новый разговор: вторая половина правила несущая.

    Без неё реализация «никогда не открывать вторую сессию» была бы зелёной, а
    весь чат за год склеился бы в одну бессрочную строку.
    """
    later = SENT_AT + SESSION_WINDOW + timedelta(minutes=1)
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        second = await ingest.record_message(
            conn,
            tenant_id=domain.tenant_id,
            channel=CHANNEL,
            parsed=_parsed(external_key=f"{CHAT}:99", occurred_at=later, text="Продолжим?"),
            raw=RAW,
        )
        assert second is not None
        assert second.session == ingest.SESSION_OPENED
        assert await _count(conn, "public.interaction", domain.tenant_id) == 2
        assert await _count(conn, "public.history_event", domain.tenant_id) == 2


# ---------------------------------------------------------------------------
# неопознанный собеседник
# ---------------------------------------------------------------------------


async def test_an_unknown_sender_leaves_a_provenance_row_and_no_client(
    database: Database, domain: Domain
) -> None:
    """Чужой чат: провенанс с ``triage``, ни сессии, ни ленты, ни клиента.

    ``CLIENT-11``: автопривязки по имени или username нет — «over-merge дороже
    under-merge». Спаны тоже не пишутся: фрагмент без клиента невидим корпусу,
    то есть мусор в бессрочной таблице.
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await ingest.record_message(
            conn,
            tenant_id=domain.tenant_id,
            channel=CHANNEL,
            parsed=_parsed(sender_key="999999", sender_display="Незнакомец"),
            raw=RAW,
        )
        assert recorded is not None
        assert recorded.classification == "triage"
        assert recorded.interaction_id is None
        assert await _count(conn, "app.messenger_message", domain.tenant_id) == 1
        for table in ("public.interaction", "public.history_event", "app.outbox"):
            assert await _count(conn, table, domain.tenant_id) == 0, table
        assert await _count(conn, "public.content_span", domain.tenant_id) == 0


async def test_the_triage_queue_still_accepts_only_mail(database: Database, domain: Domain) -> None:
    """Отсутствие пути разбора для канала ОБЪЯВЛЕНО и покраснеет в день починки.

    План предписывал неопознанной реплике уезжать в ``app.triage_item``. Она
    туда не уезжает и не может: ``mail_message_id`` объявлен ``not null`` с
    внешним ключом на ``app.mail_message`` (ревизия ``0013``), а запрос очереди
    соединяется с почтовой таблицей. Развилка возвращена координатору —
    третью ревизию исполнитель не заводит.

    Ключ без производителя — находка, а не деталь: узел читает КАТАЛОГ, а не
    докстроку, и покраснеет ровно в тот день, когда колонка канала появится.
    Тогда его надо снять вместе с веткой, а не «поправить».
    """
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select column_name, is_nullable from information_schema.columns"
            " where table_schema = 'app' and table_name = 'triage_item'"
        )
        columns = {str(name): str(nullable) for name, nullable in await cursor.fetchall()}
    assert columns.get("mail_message_id") == "NO", (
        "app.triage_item.mail_message_id перестала быть обязательной — очередь разбора, "
        "возможно, научилась принимать реплику. Снимите ветку «только провенанс» в "
        "app/messenger/ingest.py вместе с этим узлом"
    )
    assert not [name for name in columns if "messenger" in name], (
        "у app.triage_item появилась колонка канала: путь разбора для мессенджера построен, "
        "и объявленное отсутствие в докстроке app/messenger/ingest.py стало неправдой"
    )


# ---------------------------------------------------------------------------
# рост сессии: обе ловушки против настоящей базы
# ---------------------------------------------------------------------------

#: Первая реплика с прощанием ПОСЛЕДНЕЙ строкой. На склеенном теле сессии
#: ``clean_body`` обрежет всё, что придёт после неё, — молча.
FAREWELL = "Добрый день! Подтверждаем срок поставки.\n\nВсего доброго"

#: Вторая реплика, несущая ФАКТ: если её нет в ``content_span``, ASK не знает
#: того, что человек видит в карточке.
FACT = "Смета придёт в пятницу, сумма 480 тысяч рублей."

#: Вторая реплика из двух абзацев — нужна там, где считаются четыре фрагмента.
SECOND_BODY = "Счёт выставим на ООО «Ветропарк».\n\nОплату ждём до конца месяца."


async def _grow(conn: Any, domain: Domain, text: str, *, key: str = "42", hours: int = 2) -> Any:
    """Дописать реплику в открытую сессию тем же путём, каким это сделает продукт."""
    return await ingest.record_message(
        conn,
        tenant_id=domain.tenant_id,
        channel=CHANNEL,
        parsed=_parsed(
            external_key=f"{CHAT}:{key}",
            text=text,
            occurred_at=SENT_AT + timedelta(hours=hours),
        ),
        raw=RAW,
    )


async def _spans(conn: Any, tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(
        "select id, ord, char_from, char_to, quote from public.content_span"
        " where tenant_id = %s order by ord",
        (str(tenant_id),),
    )
    return list(await cursor.fetchall())


async def _session_body(conn: Any, tenant_id: uuid.UUID) -> str:
    cursor = await conn.execute(
        "select body from public.interaction where tenant_id = %s", (str(tenant_id),)
    )
    row = await cursor.fetchone()
    assert row is not None
    return str(row[0])


async def test_two_replies_of_a_session_leave_four_distinct_spans(
    database: Database, domain: Domain
) -> None:
    """Ловушка 5 против настоящего первичного ключа: четыре РАЗЛИЧНЫХ фрагмента.

    Утверждение на различность множества, а не на «фрагментов стало больше»:
    при коллизии ``span_id`` вставка с ``on conflict do nothing`` потеряла бы
    фрагмент молча, а счётчик «больше нуля» остался бы зелёным.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        grown = await _grow(conn, domain, SECOND_BODY)
        assert grown is not None
        assert grown.session == ingest.SESSION_CONTINUES

        rows = await _spans(conn, domain.tenant_id)
        assert len(rows) == 4, [row[1] for row in rows]
        assert len({str(row[0]) for row in rows}) == 4, "ключи фрагментов совпали"
        assert [int(row[1]) for row in rows] == [0, 1, 2, 3]


async def test_a_reply_after_a_farewell_line_reaches_the_index(
    database: Database, domain: Domain
) -> None:
    """Ловушка 6: факт из ВТОРОЙ реплики лежит в ``content_span``.

    Реализация «чанкуем склеенное тело» обрезала бы сессию по строке «Всего
    доброго» и потеряла бы этот фрагмент без единого исключения. Симптом, по
    которому это опознают через полгода: «ASK не знает того, что человек видит
    в карточке».
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn,
            tenant_id=domain.tenant_id,
            channel=CHANNEL,
            parsed=_parsed(text=FAREWELL),
            raw=RAW,
        )
        await _grow(conn, domain, FACT)

        quotes = [str(row[4]) for row in await _spans(conn, domain.tenant_id)]
        assert any(FACT in quote for quote in quotes), (
            f"реплика после строки-маркера потеряна из индекса; в базе сейчас {quotes}"
        )
        assert not any("Всего доброго" in quote for quote in quotes)


async def test_the_session_body_sliced_by_span_coordinates_equals_the_quote(
    database: Database, domain: Domain
) -> None:
    """Координаты цитаты не съехали: срез ТЕЛА СЕССИИ равен цитате у всех фрагментов.

    Узел требует наличия фрагментов ВТОРОЙ реплики: без них утверждение
    выполнялось бы пусто — у первой реплики координаты совпадают с телом по
    построению, и несмещённый ``char_*`` остался бы незамеченным.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        await _grow(conn, domain, SECOND_BODY)

        body = await _session_body(conn, domain.tenant_id)
        rows = await _spans(conn, domain.tenant_id)
        grown = [row for row in rows if "Счёт выставим" in str(row[4])]
        assert grown, "фрагментов второй реплики нет — координаты проверять не на чем"
        for row in rows:
            assert body[int(row[2]) : int(row[3])] == str(row[4]), row


async def test_the_reply_offset_column_points_at_the_reply_in_the_session_body(
    database: Database, domain: Domain
) -> None:
    """``body_offset`` находит реплику КООРДИНАТОЙ (CHAN-13, P7-07).

    Колонка объявлена ревизией ``0026`` и там же объяснена: искать реплику по
    тексту нельзя — в диалоге «Да» и «Хорошо» повторяются десятками. Смещение
    обязано учитывать разделитель реплик, иначе координата уедет ровно на его
    длину, а подсветка покажет хвост предыдущей реплики.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        await _grow(conn, domain, SECOND_BODY)

        body = await _session_body(conn, domain.tenant_id)
        cursor = await conn.execute(
            "select body_text, body_offset from app.messenger_message"
            " where tenant_id = %s order by occurred_at",
            (str(domain.tenant_id),),
        )
        rows = await cursor.fetchall()
        assert len(rows) == 2
        for text, offset in rows:
            assert body[int(offset) : int(offset) + len(str(text))] == str(text)
        assert int(rows[0][1]) == ingest.FIRST_REPLY_OFFSET == 0
        assert int(rows[1][1]) == len(BODY) + len(ingest.REPLY_SEPARATOR)
        assert body == f"{BODY}{ingest.REPLY_SEPARATOR}{SECOND_BODY}"


async def test_the_feed_row_of_a_growing_session_stays_byte_identical(
    database: Database, domain: Domain
) -> None:
    """Строка ленты не изменилась НИ В ОДНОЙ колонке — сравнением снимка целиком.

    Третьего ослабления append-only-триггера не потребовалось, и это измерено,
    а не объявлено. Снимок берётся ``select *``: дефект «обновим ``body``, чтобы
    превью было свежее» краснеет здесь, а не проходит под видом улучшения.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        cursor = await conn.execute(
            "select * from public.history_event where tenant_id = %s", (str(domain.tenant_id),)
        )
        before = list(await cursor.fetchall())
        assert len(before) == 1

        await _grow(conn, domain, SECOND_BODY)

        cursor = await conn.execute(
            "select * from public.history_event where tenant_id = %s", (str(domain.tenant_id),)
        )
        assert list(await cursor.fetchall()) == before, "рост сессии тронул строку ленты"


async def test_the_append_only_trigger_still_refuses_a_title_update(
    database: Database, domain: Domain
) -> None:
    """Вторая половина: триггер по-прежнему ОТКАЗЫВАЕТ на правке ``title``.

    Без неё узел «строка не изменилась» был бы зелен и на дереве, где
    append-only-триггер сняли ради удобства роста: снимок совпал бы просто
    потому, что никто не пробовал. Проба ставится ПРОДУКТОВОЙ ролью — той
    самой, которой пишет цепочка.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )

    async with database.unit_of_work(domain.actor) as probe:
        # Строка обязана быть ВИДНА этой роли, иначе update задел бы ноль строк
        # и отсутствие исключения ничего не значило бы (случай №4 каталога).
        assert await _count(probe, "public.history_event", domain.tenant_id) == 1
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            await probe.execute(
                "update public.history_event set title = %s where tenant_id = %s",
                ("Переписка (свежая)", str(domain.tenant_id)),
            )


async def test_the_growth_of_a_session_publishes_no_indexing_event(
    database: Database, domain: Domain
) -> None:
    """ОБЪЯВЛЕННОЕ отсутствие: рост сессии не публикует ``interaction.created``.

    Фрагменты реплики лежат в ``content_span`` в той же транзакции, но события,
    доводящего клиента до пересборки store, ветка роста НЕ публикует: состав
    шагов роста назван планом ``07-09`` поимённо, и outbox в него не входит.
    Цена названа, а не спрятана — до следующего события этого клиента ASK новой
    реплики не увидит, хотя человек видит её в карточке.

    Довод против «просто опубликовать»: ``interaction.created`` вычитывает не
    только индексатор, но и durable-консюмер АГЕНТА
    (``adapters/agent_consumer.py``: ``filter_subject`` ровно на это имя), то
    есть каждая реплика открытой сессии заводила бы новый ход агента. Это
    решение уровня фазы, а не задачи; развилка возвращена координатору (D16).

    Узел покраснеет в день, когда публикацию добавят, — и тогда его снимают
    вместе с этой докстрокой, а не «поправляют».
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        published = await _count(conn, "app.outbox", domain.tenant_id)
        assert published == 1, "открытие сессии перестало публиковать событие"

        await _grow(conn, domain, SECOND_BODY)
        assert await _count(conn, "app.outbox", domain.tenant_id) == published, (
            "рост сессии начал публиковать событие — снимите этот узел вместе с "
            "объявлением в докстроке app/messenger/ingest.py"
        )


async def test_a_reply_that_cleans_to_nothing_keeps_its_provenance_and_body(
    database: Database, domain: Domain
) -> None:
    """Реплика из одной строки-маркера: ноль фрагментов, но человек её видит.

    Это то же правило, по которому у такого ПИСЬМА нет спанов, и различие
    объявляется, а не обнаруживается: тело сессии и провенанс реплику хранят,
    индекс её не знает.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await ingest.record_message(
            conn, tenant_id=domain.tenant_id, channel=CHANNEL, parsed=_parsed(), raw=RAW
        )
        spans_before = await _count(conn, "public.content_span", domain.tenant_id)

        grown = await _grow(conn, domain, "С уважением, Марина")
        assert grown is not None and grown.messenger_message_id is not None

        assert await _count(conn, "public.content_span", domain.tenant_id) == spans_before
        assert await _count(conn, "app.messenger_message", domain.tenant_id) == 2
        assert (await _session_body(conn, domain.tenant_id)).endswith("С уважением, Марина")
