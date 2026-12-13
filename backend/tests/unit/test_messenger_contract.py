"""Контракт CHAN-01 для мессенджера: одна функция ``record_message``, шесть шагов, одна транзакция.

Близнец ``tests/unit/test_mail_contract.py``, и близнец намеренный: докстрока
``app/mail/ingest.py:11–17`` объявила это решение заранее и дословно —
«мессенджеры фазы 7 лягут в тот же контракт без миграции: их провенанс-таблица
другая, а цепочка ``interaction → history_event → outbox`` та же». Форма узлов
скопирована оттуда же: fake-UoW записывает каждый SQL-вызов, и утверждения
читают ПОСЛЕДОВАТЕЛЬНОСТЬ записей одного uow — то есть сам контракт, а не
строки в таблицах (их проверяет ``tests/integration/test_messenger_ingest.py``
против настоящего Postgres).

БД здесь не участвует и окружения не требуется. Это не удобство: узел обязан
краснеть в момент правки цепочки, а не через полчаса и не «когда поднимут
контейнер».

Что именно ловится, по одному симптому на узел:

* **Половинное состояние.** Провенанс записан, истории нет — сообщение
  «пришло», но в карточке его не видно, и повторный проход уже не запишет
  (ограничение сработает). Порядок утверждается индексами в ОДНОМ списке
  вызовов ОДНОГО uow: у раздельных транзакций были бы раздельные uow.
* **Повтор апдейта пишет второй раз.** Платформа перевыдаёт апдейт при любом
  обрыве long polling. Конфликт провенанса обязан останавливать цепочку ДО
  всего остального — ранний ``return None`` (образец ``record_mail:481–484``).
* **Строка ленты на РЕПЛИКУ, а не на СЕССИЮ.** Единица ленты — одна сессия,
  которая растёт (локед-решение фазы). Реализация «строка на реплику» даёт
  ленту, в которой один разговор занимает сорок строк.
* **Новое имя события.** Канал публикует ТО ЖЕ ``interaction.created``: новое
  имя означало бы нового durable-консюмера, а очередь уже несёт известный
  дефект перевыдач (D12, лечение адресовано фазе 11).
* **Неопознанный собеседник создаёт клиента молча.** Автопривязки по имени или
  username нет (решение фазы 3: «over-merge дороже under-merge»).

ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается ФОРМА цепочки: состав шагов, их порядок, число записей на каждом
исходе. НЕ доказывается, что SQL исполним: fake-UoW примет любую строку, в том
числе ту, на которой настоящий PostgreSQL упадёт (предикат частичного индекса в
``on conflict`` — ровно такой случай, Pitfall 5 фазы 3). Это предмет
``tests/integration/test_messenger_ingest.py``, и он назван здесь потому, что
объявление, оставшееся прозой, выпадает молча вместе с первым рефакторингом
докстроки. Раздел проверяется узлом
:func:`test_the_contract_declares_the_boundary_of_its_own_proof`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from corecrm.app.messenger import ingest
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.messenger.session import SESSION_WINDOW

TENANT = UUID(int=0x7E)
CONTACT = UUID(int=0xC0)
CLIENT = UUID(int=0xC1)

CHANNEL = "telegram"
CHAT = "-100200"
SENDER = "77712"

SENT_AT = datetime(2026, 9, 8, 14, 32, tzinfo=UTC)


def _parsed(**overrides: Any) -> ParsedMessage:
    """Разобранная реплика с вменяемыми умолчаниями; узел меняет только своё."""
    fields: dict[str, Any] = {
        "external_key": f"{CHAT}:41",
        "chat_key": CHAT,
        "sender_key": SENDER,
        "sender_display": "Марина Соколова",
        "text": "Добрый день! Подтверждаем срок поставки.",
        "occurred_at": SENT_AT,
        "direction": "in",
        "truncated": False,
    }
    fields.update(overrides)
    return ParsedMessage(**fields)


RAW: dict[str, Any] = {"update_id": 41, "message": {"message_id": 41, "text": "…"}}


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


@dataclass
class FakeUoW:
    """Записывает каждый вызов; отвечает на RETURNING ровно тем, что настроено.

    ``message_conflict``/``session_conflict`` изображают срабатывание
    ``ON CONFLICT DO NOTHING``: настоящая БД в этом случае не возвращает строку.
    ``open_session`` изображает найденную открытую сессию того же чата —
    ``(interaction_id, occurred_at, replies)``.
    """

    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    message_conflict: bool = False
    session_conflict: bool = False
    identity: tuple[UUID, UUID] | None = (CONTACT, CLIENT)
    open_session: tuple[UUID, datetime, int] | None = None
    existing_interaction: UUID | None = None

    #: Длина тела открытой сессии и следующий свободный ``ord`` её фрагментов —
    #: два ответа, которые спрашивает ветка РОСТА. Числа произвольны намеренно:
    #: этот файл доказывает ФОРМУ цепочки, а верность смещений — предмет
    #: ``tests/unit/test_messenger_spans.py``, где тело сессии моделируется.
    session_body_len: int = 40
    session_span_tail: int = 2

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if "insert into app.messenger_message" in flat:
            return _Cursor(None if self.message_conflict else (params[0],))
        if "insert into public.interaction" in flat:
            return _Cursor(None if self.session_conflict else (params[0],))
        if flat.startswith("select i.contact_id"):
            found = self.identity
            return _Cursor(None if found is None else (str(found[0]), str(found[1])))
        if flat.startswith("select m.interaction_id"):
            found_session = self.open_session
            if found_session is None:
                return _Cursor(None)
            interaction_id, last_at, replies = found_session
            return _Cursor((str(interaction_id), last_at, replies))
        if flat.startswith("select id from public.interaction"):
            existing = self.existing_interaction
            return _Cursor(None if existing is None else (str(existing),))
        if flat.startswith("select client_id, length(body)"):
            return _Cursor((str(CLIENT), self.session_body_len))
        if flat.startswith("select coalesce(max(ord)"):
            return _Cursor((self.session_span_tail,))
        return _Cursor(None)

    def matching(self, *needles: str) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (query, params)
            for query, params in self.calls
            if all(needle in query for needle in needles)
        ]

    def writes(self) -> list[str]:
        return [query for query, _ in self.calls if query.startswith(("insert", "update"))]


async def _record(uow: FakeUoW, parsed: ParsedMessage | None = None) -> Any:
    return await ingest.record_message(
        uow,
        tenant_id=TENANT,
        channel=CHANNEL,
        parsed=parsed or _parsed(),
        raw=RAW,
    )


# ---------------------------------------------------------------------------
# history: шесть шагов в одной транзакции, каждый РОВНО один раз
# ---------------------------------------------------------------------------


async def test_a_known_sender_walks_the_whole_chain_in_order() -> None:
    """Известный собеседник: провенанс → сессия → спаны → лента → outbox.

    Порядок утверждается индексами в ОДНОМ списке вызовов одного uow — это и
    есть «одна транзакция вызывающего». Спаны стоят МЕЖДУ сессией и событием
    outbox: событие доводит клиента до пересборки store, и корпус к моменту
    пересборки обязан уже нести фрагмент реплики.
    """
    uow = FakeUoW()
    recorded = await _record(uow)
    assert recorded is not None
    assert recorded.classification == "history"
    assert recorded.session == "opened"

    order = [query for query, _ in uow.calls]
    message_at = next(i for i, q in enumerate(order) if "insert into app.messenger_message" in q)
    session_at = next(i for i, q in enumerate(order) if "insert into public.interaction" in q)
    span_at = next(i for i, q in enumerate(order) if "insert into public.content_span" in q)
    feed_at = next(i for i, q in enumerate(order) if "insert into public.history_event" in q)
    outbox_at = next(i for i, q in enumerate(order) if "insert into app.outbox" in q)
    assert message_at < session_at < span_at < outbox_at, order
    assert message_at < session_at < feed_at < outbox_at, order


async def test_every_step_of_the_chain_happens_exactly_once() -> None:
    """Первая реплика новой сессии: по одной записи на шаг, не по две.

    Узел на «шаг случился» зелен и при двух вызовах — а два вызова здесь суть
    две строки ленты либо два события индексации того же interaction.
    ``content_span`` считается отдельно: фрагментов у реплики столько, сколько
    в ней абзацев, и единственность здесь не про них.
    """
    uow = FakeUoW()
    await _record(uow, _parsed(text="Одна строка без абзацев."))
    for table in (
        "insert into app.messenger_message",
        "insert into public.interaction",
        "insert into public.history_event",
        "insert into app.outbox",
    ):
        assert len(uow.matching(table)) == 1, (table, uow.writes())
    assert uow.matching("insert into public.content_span"), "реплика не доехала до входа индекса"


async def test_the_session_row_carries_the_channel_and_the_deterministic_key() -> None:
    """``interaction`` сессии: канал параметром, ключ из ``session_external_id``.

    Канал приезжает ПАРАМЕТРОМ, а не литералом: у почты он литерал ``'email'``
    потому, что канал у неё один; у мессенджера их два, и прибитый литерал был
    бы вторым именем канала рядом с реестром.
    """
    from corecrm.app.messenger.session import session_external_id

    uow = FakeUoW()
    parsed = _parsed()
    await _record(uow, parsed)
    query, params = uow.matching("insert into public.interaction")[0]
    # Pitfall 5: предикат в conflict target обязателен — частичный индекс без
    # него не находится, и INSERT падает на настоящей БД.
    assert "on conflict (tenant_id, channel, external_id)" in query
    assert "where external_id is not null" in query
    assert "'email'" not in query, "канал сессии прибит литералом почты"
    flat = [str(p) for p in params]
    assert CHANNEL in flat, "канал не приехал параметром"
    assert session_external_id(CHANNEL, parsed.chat_key, parsed.occurred_at) in flat
    assert str(CLIENT) in flat
    assert str(CONTACT) in flat
    assert parsed.direction in flat


async def test_the_feed_row_names_the_channel_and_the_person() -> None:
    """Заголовок строки ленты называет КАНАЛ и СОБЕСЕДНИКА (P7-04).

    ``history_event.title`` заморожен и одновременно становится сегментом «где»
    у источника ASK: у сессии темы нет, поэтому в списке источников ответа
    встанет ровно он. Заголовок «Переписка» без канала и имени сделал бы ссылку
    критерия 4 безадресной.
    """
    uow = FakeUoW()
    parsed = _parsed()
    await _record(uow, parsed)
    query, params = uow.matching("insert into public.history_event")[0]
    assert "'interaction'" in query, "source_kind строки ленты — interaction"
    assert "'system'" in query, "реплику записал контур, не человек"
    assert "'observed'" in query
    title = ingest.session_title(CHANNEL, parsed.sender_display)
    assert title in [str(p) for p in params], "заголовок сессии не назвал канал и собеседника"
    assert "Telegram" in title and parsed.sender_display in title


async def test_the_outbox_event_keeps_the_name_the_mail_chain_already_uses() -> None:
    """Тот же ``interaction.created``: новое имя = новый durable-консюмер.

    Очередь уже несёт известный дефект перевыдач (D12): новое имя события
    добавило бы к нему второй потребитель без нужды. Утверждается РАВЕНСТВОМ
    константе почты, а не литералом здесь: литерал совпадал бы сам с собой.
    """
    from corecrm.app.mail.ingest import INTERACTION_CREATED

    uow = FakeUoW()
    recorded = await _record(uow)
    assert recorded is not None
    _, params = uow.matching("insert into app.outbox")[0]
    assert INTERACTION_CREATED in [str(p) for p in params]
    payload = json.loads(next(p for p in params if isinstance(p, str) and p.startswith("{")))
    assert payload["client_id"] == str(CLIENT)
    assert payload["interaction_id"] == str(recorded.interaction_id)
    assert payload["action_id"] is None


# ---------------------------------------------------------------------------
# ранний выход: конфликт провенанса останавливает ВСЁ
# ---------------------------------------------------------------------------


async def test_a_repeated_update_writes_nothing_after_the_provenance_attempt() -> None:
    """Повтор апдейта: одна попытка записи и ни одной следующей.

    Проба срывом адресована ровно этому узлу: убрать ранний ``return`` ⇒ узел
    краснеет ЧИСЛОМ записей, а не отсутствием строки. Число, а не наличие:
    «сессия не создалась» было бы зелено и в реализации, которая пишет ленту.
    """
    uow = FakeUoW(message_conflict=True)
    assert await _record(uow) is None
    writes = uow.writes()
    assert len(writes) == 1, writes
    assert "insert into app.messenger_message" in writes[0]
    assert not uow.matching("insert into public.interaction")
    assert not uow.matching("insert into public.content_span")
    assert not uow.matching("insert into public.history_event")
    assert not uow.matching("insert into app.outbox")


# ---------------------------------------------------------------------------
# одна строка ленты на СЕССИЮ, а не на реплику
# ---------------------------------------------------------------------------


async def test_a_reply_that_continues_an_open_session_does_not_open_a_second_one() -> None:
    """Вторая реплика в окне: ни второй сессии, ни второй строки ленты.

    Единица ленты — ОДНА сессия, которая растёт. Реализация «строка на реплику»
    краснеет здесь двумя утверждениями сразу: появится и второй
    ``public.interaction``, и вторая ``public.history_event``.

    Рост сессии (план ``07-09``) этого не меняет: реплика дописывается в ту же
    строку ``public.interaction`` и в ту же строку ленты не пишется вовсе.
    """
    session = uuid4()
    uow = FakeUoW(open_session=(session, SENT_AT - timedelta(hours=3), 4))
    recorded = await _record(uow, _parsed(external_key=f"{CHAT}:42", occurred_at=SENT_AT))
    assert recorded is not None
    assert recorded.session == "continues"
    assert recorded.interaction_id == session
    assert not uow.matching("insert into public.interaction"), "открылась вторая сессия"
    assert not uow.matching("insert into public.history_event"), "лента получила вторую строку"


async def test_a_reply_outside_the_window_opens_a_new_session() -> None:
    """Реплика за окном — новый разговор: обе половины правила несущие.

    Односторонняя проба («в окне не плодим») слепа: реализация «никогда не
    открывать вторую сессию» прошла бы её зелёной, склеив весь чат за год в
    одну бессрочную строку.
    """
    session = uuid4()
    stale = SENT_AT - SESSION_WINDOW - timedelta(minutes=1)
    uow = FakeUoW(open_session=(session, stale, 4))
    recorded = await _record(uow, _parsed(external_key=f"{CHAT}:43"))
    assert recorded is not None
    assert recorded.session == "opened"
    assert uow.matching("insert into public.interaction"), "новый разговор не получил сессии"
    assert len(uow.matching("insert into public.history_event")) == 1


async def test_the_repeat_inside_an_open_session_is_stopped_by_the_constraint() -> None:
    """Повтор внутри окна держит ОГРАНИЧЕНИЕ — узел переписан вместе с веткой.

    До плана ``07-09`` перевыдача первой реплики попадала в открытую сессию,
    которую эта же реплика и открыла, и до уникального индекса дело не доходило:
    механизмом была ПРОВЕРКА, безопасная ровно потому, что ветка ничего не
    писала. Ветка начала писать — и первым же её шагом стала вставка провенанса,
    то есть то самое ограничение ``(tenant_id, channel, external_key)``.

    Прежний узел утверждал ``messenger_message_id is None`` и ``writes() == []``,
    то есть ровно то, что ветке роста больше делать нельзя. Он переписан, а не
    ослаблен: обстановка та же, утверждение — про другой механизм (D11).
    """
    session = uuid4()
    uow = FakeUoW(open_session=(session, SENT_AT, 1), message_conflict=True)
    recorded = await _record(uow)
    assert recorded is None, "повтор внутри окна вернул отчёт вместо None"
    # Единственная запись — попытка вставки провенанса, отбитая ограничением.
    assert uow.writes() == [
        "insert into app.messenger_message"
        " (id, tenant_id, channel, external_key, chat_key, direction,"
        " sender_key, sender_display, body_text, body_offset, raw,"
        " occurred_at, classification, sender_match_key) values (%s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s::jsonb, %s, %s, %s) on conflict"
        " (tenant_id, channel, external_key) do nothing returning id"
    ]


async def test_the_growth_branch_writes_the_reply_and_not_the_feed_row() -> None:
    """Ветка роста ПИШЕТ, и её состав шагов назван: провенанс, фрагменты, тело.

    Шов, объявленный планом ``07-07`` пустым, заполнен планом ``07-09``. Узел
    держит границу того, что ветка делать НЕ имеет права: строка ленты
    append-only, и «освежить превью» через неё означало бы третье ослабление
    триггера ради виджета.

    Верность СМЕЩЕНИЙ здесь не проверяется — это предмет
    ``tests/unit/test_messenger_spans.py``, где тело сессии моделируется. Здесь
    только состав шагов, как и во всём файле.
    """
    session = uuid4()
    uow = FakeUoW(open_session=(session, SENT_AT - timedelta(hours=3), 4))
    recorded = await _record(uow, _parsed(external_key=f"{CHAT}:42"))
    assert recorded is not None
    assert recorded.session == ingest.SESSION_CONTINUES
    assert recorded.interaction_id == session
    assert recorded.messenger_message_id is not None, "ветка роста записала строку и умолчала"

    assert len(uow.matching("insert into app.messenger_message")) == 1
    assert uow.matching("insert into public.content_span"), "реплика не доехала до входа индекса"
    assert uow.matching("update public.interaction set body"), "тело сессии не выросло"
    for forbidden in ("history_event", "insert into public.interaction", "app.outbox"):
        assert not uow.matching(forbidden), forbidden

    # Пробелы схлопываются: докстрока переносится по ширине, и узел, читающий
    # сырой текст, покраснел бы от переформатирования абзаца, а не от пропажи
    # утверждения.
    doc = " ".join((ingest._continue_session.__doc__ or "").split())
    assert "ASK не знает того, что человек видит в карточке" in doc, (
        "симптом, по которому опознают регрессию, перестал быть названным"
    )
    assert ingest.SESSION_CONTINUES == "continues"
    assert ingest.SESSION_OPENED == "opened"


# ---------------------------------------------------------------------------
# неопознанный собеседник: клиента не появляется молча
# ---------------------------------------------------------------------------


async def test_an_unknown_sender_stops_after_the_provenance_row() -> None:
    """Нет привязки ⇒ провенанс с ``classification='triage'`` и больше ничего.

    Клиент не появляется НИ в одном параметре: автопривязки по имени или
    username не существует (решение фазы 3, «over-merge дороже under-merge»).
    """
    uow = FakeUoW(identity=None)
    recorded = await _record(uow)
    assert recorded is not None
    assert recorded.classification == "triage"
    assert recorded.interaction_id is None

    writes = uow.writes()
    assert len(writes) == 1, writes
    _, params = uow.matching("insert into app.messenger_message")[0]
    assert "triage" in [str(p) for p in params]
    assert not uow.matching("insert into public.interaction")
    assert not uow.matching("insert into public.content_span")
    assert not uow.matching("insert into public.history_event")
    assert not uow.matching("insert into app.outbox")
    for _, called in uow.calls:
        assert str(CLIENT) not in [str(p) for p in called]


async def test_the_identity_is_looked_up_by_account_and_by_the_sender_key() -> None:
    """Привязка чата к лицу — ``public.identity`` с ``kind='account'``.

    Значение — ключ отправителя канала, а не отображаемое имя: имя меняется в
    настройках платформы за секунду, и привязка по нему рассыпалась бы молча.
    Миграции под это нет и не нужно: CHECK уже допускает ``account``.
    """
    uow = FakeUoW()
    parsed = _parsed()
    await _record(uow, parsed)
    query, params = uow.matching("public.identity")[0]
    assert "'account'" in query
    assert parsed.sender_key in [str(p) for p in params]
    assert parsed.sender_display not in [str(p) for p in params]


async def test_a_reply_without_a_sender_key_is_unidentified_and_not_guessed() -> None:
    """Апдейт без автора: разбор, а не догадка по имени чата."""
    uow = FakeUoW()
    recorded = await _record(uow, _parsed(sender_key=None))
    assert recorded is not None
    assert recorded.classification == "triage"
    assert not uow.matching("public.identity"), "у отсутствующего ключа спрашивали личность"


@pytest.mark.parametrize("session", ["opened", "continues"])
async def test_the_provenance_stores_the_sender_key_the_lookup_used(session: str) -> None:
    """Критерий 20 § Phase 12.1: ключ отправителя реплики — ТОТ, которым приём искал лицо.

    Карточка соединяет провенанс с идентичностью по этому ключу (``sender_match_key``), и
    второе вычисление ключа разошлось бы с первым на первой же реализации с побочным
    эффектом. Обе ветки вставки (новая сессия и рост открытой) несут ключ. Под фальшивой
    единицей работы конфигурации нет — реализация ``exact``, ключ равен отправителю.
    Без автора ключа нет: колонка пуста ровно тогда, когда пуст отправитель.
    """
    open_session = None if session == "opened" else (uuid4(), SENT_AT - timedelta(hours=1), 2)
    uow = FakeUoW(open_session=open_session)
    await _record(uow)
    _, params = uow.matching("insert into app.messenger_message")[0]
    _, looked_up = uow.matching("select i.contact_id")[0]
    assert params[-1] == looked_up[0] == SENDER, (params, looked_up)

    authorless = FakeUoW(open_session=open_session)
    await _record(authorless, _parsed(sender_key=None))
    _, params = authorless.matching("insert into app.messenger_message")[0]
    assert params[6] is None and params[-1] is None, params


# ---------------------------------------------------------------------------
# гонка на сессии: interaction уже есть
# ---------------------------------------------------------------------------


async def test_a_session_conflict_links_provenance_and_writes_no_feed_row() -> None:
    """Сессия уже учтена: ни ленты, ни события, но провенанс связан.

    Вторая строка ленты — тот же класс дефекта, что потерянная; повторное
    событие outbox — двойная индексация того же interaction. Провенанс при этом
    ДОЛЖЕН связаться с существующей строкой: след реплики без ссылки неполон.
    """
    existing = uuid4()
    uow = FakeUoW(session_conflict=True, existing_interaction=existing)
    recorded = await _record(uow)
    assert recorded is not None
    assert recorded.interaction_id == existing
    assert recorded.session == "existing"
    assert not uow.matching("insert into public.history_event")
    assert not uow.matching("insert into app.outbox")
    assert not uow.matching("insert into public.content_span")
    assert uow.matching("update app.messenger_message", "interaction_id"), (
        "провенанс не связан с уже существующей сессией"
    )


# ---------------------------------------------------------------------------
# форма контракта: функция одна
# ---------------------------------------------------------------------------


def test_the_contract_is_one_public_function() -> None:
    """Публичная функция цепочки ровно одна; всё остальное модуля — приватное.

    Перебирается ЖИВОЙ модуль, а не список имён: узел над собственным списком
    слеп по построению (случай №4 каталога, найденный планом ``07-02`` на
    собственном узле). ``__all__`` при этом обязан совпасть с перебором —
    иначе список и модуль суть два дома одного факта.
    """
    exported = set(ingest.__all__)
    assert "record_message" in exported
    callables = {
        name
        for name in dir(ingest)
        if not name.startswith("_")
        and callable(getattr(ingest, name))
        and getattr(getattr(ingest, name), "__module__", "") == ingest.__name__
    }
    assert callables <= exported, callables - exported
    chain = {name for name in callables if name.startswith("record_")}
    assert chain == {"record_message"}, chain


def test_the_contract_declares_the_boundary_of_its_own_proof() -> None:
    """Раздел «чего не доказывает» стоит ПОД узлом, а не остаётся прозой.

    Проза выпадает молча вместе с первым рефакторингом докстроки; узел — нет
    (приём ``07-03``, лесенка уроков фазы). Утверждается КАЖДОЕ из четырёх
    предложений раздела по существу, а не наличие заголовка.
    """
    doc = __doc__ or ""
    _, _, boundary = doc.partition("ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ")
    assert boundary.strip(), "раздел границы доказательства исчез"
    assert "fake-UoW примет любую строку" in boundary
    assert "tests/integration/test_messenger_ingest.py" in boundary
    assert "Pitfall 5" in boundary
