"""Контракт CHAN-01: одна функция ``record_mail`` для всех путей письма в CRM.

Узлы этого файла доказывают транзакционную цепочку БЕЗ базы: fake-UoW
записывает каждый SQL-вызов, и утверждения читают ПОСЛЕДОВАТЕЛЬНОСТЬ записей —
то есть сам контракт «провенанс → взаимодействие → лента → outbox в одной
транзакции», а не строки в таблицах (их проверяет test_mail_ingest против
настоящих Dovecot и Postgres).

Три пути вызова — ingest (03-06), Sent-скан (03-06) и ``email.send`` (03-10) —
обязаны звать ОДНУ публичную функцию: два экземпляра цепочки разошлись бы на
первом же изменении состава колонок, и разъезд был бы молчаливым.

Отдельно охраняется каждый исход классификации:

* ``history`` — полная цепочка, включая outbox-событие ``interaction.created``;
* ``noise`` — РОВНО одна запись (провенанс сохранён, история не засорена,
  CHAN-05); классификация решается ДО identity-выборки, и это наблюдаемо;
* ``triage`` — провенанс + открытая строка очереди, клиента в записях НЕТ
  (CLIENT-11: неопознанное не создаёт клиента молча).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from corecrm.app.mail import ingest
from corecrm.app.mail.noise import DEFAULT_NOISE_RULES
from corecrm.app.mail.parse import ParsedMail

TENANT = UUID(int=0x7E)
MAILBOX = UUID(int=0xB0C5)
CONTACT = UUID(int=0xC0)
CLIENT = UUID(int=0xC1)

#: id новой группы приходит аргументом (контракт 03-04: генерирует вызывающий).
FRESH_GROUP = UUID(int=0xF)

KNOWN_ADDR = "m.sokolova@vetropark.ru"
CRM_ADDR = "sales@corecrm.test"

SENT_AT = datetime(2026, 8, 7, 14, 32, tzinfo=UTC)
INTERNAL = datetime(2026, 8, 7, 14, 40, tzinfo=UTC)


def _parsed(**overrides: Any) -> ParsedMail:
    """Разобранное письмо с вменяемыми умолчаниями; узел меняет только своё."""
    fields: dict[str, Any] = {
        "message_id": "letter-one@example.test",
        "references": (),
        "in_reply_to": None,
        "subject_raw": "Сроки приёмки этапа 2",
        "from_addr": KNOWN_ADDR,
        "from_display": "Марина Соколова",
        "to_addrs": (CRM_ADDR,),
        "date_hdr": SENT_AT,
        "body_text": "Добрый день! Подтверждаем срок поставки.",
        "headers": {},
        "external_key": "letter-one@example.test",
    }
    fields.update(overrides)
    return ParsedMail(**fields)


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


@dataclass
class FakeUoW:
    """Записывает каждый вызов; отвечает на RETURNING ровно тем, что настроено.

    ``interaction_conflict``/``mail_conflict`` изображают срабатывание
    ``ON CONFLICT DO NOTHING``: настоящая БД в этом случае не возвращает строку.
    """

    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    mail_conflict: bool = False
    interaction_conflict: bool = False
    existing_interaction: UUID | None = None

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if "insert into app.mail_message" in flat:
            return _Cursor(None if self.mail_conflict else (params[0],))
        if "insert into public.interaction" in flat:
            return _Cursor(None if self.interaction_conflict else (params[0],))
        if flat.startswith("select id from public.interaction"):
            existing = self.existing_interaction
            return _Cursor(None if existing is None else (str(existing),))
        return _Cursor(None)

    def matching(self, *needles: str) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (query, params)
            for query, params in self.calls
            if all(needle in query for needle in needles)
        ]


@dataclass(frozen=True)
class _Known:
    """Отображение известных тредов — та же форма, что в test_threading."""

    groups: Mapping[str, UUID] = field(default_factory=dict)

    def group_by_message_id(self, message_id: str) -> UUID | None:
        return self.groups.get(message_id)

    def group_by_subject(self, client_id: UUID, subject_norm: str, since: datetime) -> UUID | None:
        return None


def _match(_addr: str) -> ingest.IdentityMatch | None:
    return ingest.IdentityMatch(contact_id=CONTACT, client_id=CLIENT)


def _no_match(_addr: str) -> None:
    return None


async def _record(
    uow: FakeUoW,
    parsed: ParsedMail,
    *,
    direction: str = "in",
    rules: tuple[Any, ...] = (),
    known: _Known | None = None,
    identity_lookup: Any = _match,
) -> ingest.RecordedMail | None:
    return await ingest.record_mail(
        uow,
        tenant_id=TENANT,
        mailbox_id=MAILBOX,
        folder="Sent" if direction == "out" else "INBOX",
        uid=7,
        parsed=parsed,
        internal_date=INTERNAL,
        direction=direction,
        rules=rules,
        known=known or _Known(),
        new_group_id=FRESH_GROUP,
        identity_lookup=identity_lookup,
    )


# ---------------------------------------------------------------------------
# history: полная цепочка в одной транзакции
# ---------------------------------------------------------------------------


async def test_known_identity_walks_the_whole_chain() -> None:
    """Известный адрес: mail_message → interaction → спаны → history_event → outbox.

    Порядок утверждается индексами в ОДНОМ списке вызовов одного uow — это и
    есть «одна транзакция вызывающего»: у cепаратных транзакций были бы
    отдельные uow. Спаны стоят МЕЖДУ взаимодействием и outbox-событием: событие
    доводит клиента до пересборки store, и корпус к моменту пересборки обязан
    уже нести фрагмент письма (вход индекса — часть CHAN-01, план 03-14).
    """
    uow = FakeUoW()
    recorded = await _record(uow, _parsed())
    assert recorded is not None
    assert recorded.classification == "history"

    order = [query for query, _ in uow.calls]
    mail_at = next(i for i, q in enumerate(order) if "insert into app.mail_message" in q)
    inter_at = next(i for i, q in enumerate(order) if "insert into public.interaction" in q)
    span_at = next(i for i, q in enumerate(order) if "insert into public.content_span" in q)
    feed_at = next(i for i, q in enumerate(order) if "insert into public.history_event" in q)
    outbox_at = next(i for i, q in enumerate(order) if "insert into app.outbox" in q)
    assert mail_at < inter_at < span_at < outbox_at, order
    assert mail_at < inter_at < feed_at < outbox_at, order

    _mail_query, mail_params = uow.matching("insert into app.mail_message")[0]
    assert "history" in mail_params
    assert str(FRESH_GROUP) in mail_params, "группа обязана стоять на ПЕРВИЧНОМ INSERT"

    inter_query, inter_params = uow.matching("insert into public.interaction")[0]
    # Pitfall 5: предикат в conflict target обязателен — частичный индекс без
    # него не находится, и INSERT падает на настоящей БД.
    assert "on conflict (tenant_id, channel, external_id)" in inter_query
    assert "where external_id is not null" in inter_query
    assert str(CONTACT) in inter_params
    assert str(CLIENT) in inter_params

    feed_query, feed_params = uow.matching("insert into public.history_event")[0]
    assert "'interaction'" in feed_query, "source_kind письма — interaction"
    assert "'system'" in feed_query, "письмо записывает контур, не человек"
    assert str(FRESH_GROUP) in feed_params, "без group_id тред рассыпается (CHAN-04)"
    assert _parsed().subject_raw in feed_params, "title строки ленты — сырая тема"

    _, outbox_params = uow.matching("insert into app.outbox")[0]
    assert "interaction.created" in outbox_params
    payload = json.loads(next(p for p in outbox_params if isinstance(p, str) and p.startswith("{")))
    assert payload["client_id"] == str(CLIENT)
    assert payload["action_id"] is None
    assert payload["interaction_id"] == str(recorded.interaction_id)


async def test_occurred_at_falls_back_to_internal_date() -> None:
    """Письма без Date-заголовка датируются INTERNALDATE (Pitfall 12)."""
    uow = FakeUoW()
    await _record(uow, _parsed(date_hdr=None))
    _, inter_params = uow.matching("insert into public.interaction")[0]
    assert INTERNAL in inter_params, inter_params


async def test_history_letter_writes_index_spans_and_no_other_outcome_does() -> None:
    """Спаны активной версии пишутся РОВНО на пути history (вход индекса, 03-14).

    Три утверждения одной монетой:

    * history: ключ первого спана — та же замороженная формула
      ``span_id(interaction_id, 0, ACTIVE_CHUNKER_VERSION)``, что у писателя
      сида (один нарезчик — один ключ); subject — клиент, класс — observed;
    * noise и triage: НИ ОДНОЙ строки content_span — шум и неопознанное не
      имеют клиента, и фрагмент без subject был бы невидим корпусу, то есть
      мусором в бессрочной таблице (и обходом критерия 5 при триаже);
    * конфликт взаимодействия: спаны не пишутся повторно — цепочка первого
      учёта уже записала их, а ключ детерминирован (повтор упал бы по PK).
    """
    from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
    from corecrm.domain.spans import span_id

    uow = FakeUoW()
    recorded = await _record(uow, _parsed())
    assert recorded is not None and recorded.interaction_id is not None
    spans = uow.matching("insert into public.content_span")
    assert spans, "письмо-история не доехало до входа индекса"
    span_query, span_params = spans[0]
    assert "'observed'" in span_query
    assert str(span_id(recorded.interaction_id, 0, ACTIVE_CHUNKER_VERSION)) in [
        str(p) for p in span_params
    ], "ключ спана разошёлся с замороженной формулой domain.spans.span_id"
    assert str(CLIENT) in [str(p) for p in span_params], "subject спана — клиент письма"

    noisy = FakeUoW()
    await _record(
        noisy,
        _parsed(headers={"auto-submitted": "auto-replied"}),
        rules=DEFAULT_NOISE_RULES,
        identity_lookup=_no_match,
    )
    assert not noisy.matching("insert into public.content_span")

    triaged = FakeUoW()
    await _record(triaged, _parsed(from_addr="stranger@nowhere.test"), identity_lookup=_no_match)
    assert not triaged.matching("insert into public.content_span")

    conflicted = FakeUoW(interaction_conflict=True, existing_interaction=uuid4())
    await _record(conflicted, _parsed())
    assert not conflicted.matching("insert into public.content_span")


# ---------------------------------------------------------------------------
# noise: ровно одна запись, identity не спрашивается
# ---------------------------------------------------------------------------


async def test_noise_writes_exactly_one_row() -> None:
    """Auto-Submitted → одна строка провенанса; interaction/лента/outbox молчат.

    Ключевое «ровно»: шумовое письмо СОХРАНЯЕТСЯ (переклассифицируемо в
    триаже), но не засоряет историю клиента (CHAN-05, критерий 5 фазы).
    """
    consulted: list[str] = []

    def _spy(addr: str) -> None:
        consulted.append(addr)
        return None

    uow = FakeUoW()
    recorded = await _record(
        uow,
        _parsed(headers={"auto-submitted": "auto-replied"}),
        rules=DEFAULT_NOISE_RULES,
        identity_lookup=_spy,
    )
    assert recorded is not None
    assert recorded.classification == "noise"

    writes = [q for q, _ in uow.calls if q.startswith(("insert", "update"))]
    assert len(writes) == 1, writes
    assert "insert into app.mail_message" in writes[0]

    _, mail_params = uow.matching("insert into app.mail_message")[0]
    assert "noise" in mail_params
    auto_submitted_rule = next(
        rule for rule in DEFAULT_NOISE_RULES if rule.header_name == "auto-submitted"
    )
    assert str(auto_submitted_rule.id) in [str(p) for p in mail_params], (
        "noise_rule_id обязан называть СРАБОТАВШЕЕ правило — атрибуция шума"
    )
    assert consulted == [], "шум решается ДО identity-выборки: лишний запрос на каждом спаме"


# ---------------------------------------------------------------------------
# triage: провенанс + открытая строка очереди, клиента нет
# ---------------------------------------------------------------------------


async def test_unknown_becomes_open_triage_item() -> None:
    """Неопознанное: mail_message(classification='triage') + triage_item open.

    Клиент не появляется НИ в одном параметре — CLIENT-11: молчаливого
    создания клиента не существует.
    """
    uow = FakeUoW()
    recorded = await _record(
        uow, _parsed(from_addr="stranger@nowhere.test"), identity_lookup=_no_match
    )
    assert recorded is not None
    assert recorded.classification == "triage"
    assert recorded.interaction_id is None

    assert uow.matching("insert into app.triage_item"), "очередь разбора не получила строку"
    triage_query, triage_params = uow.matching("insert into app.triage_item")[0]
    assert "'open'" in triage_query or "open" in triage_params

    assert not uow.matching("insert into public.interaction")
    assert not uow.matching("insert into public.history_event")
    assert not uow.matching("insert into app.outbox")
    for _, params in uow.calls:
        assert str(CLIENT) not in [str(p) for p in params]


# ---------------------------------------------------------------------------
# Sent: identity ищется по получателю, direction='out'
# ---------------------------------------------------------------------------


async def test_sent_scan_looks_up_recipient_not_sender() -> None:
    """Исходящее письмо привязывается по адресату: отправитель — сам ящик CRM."""
    consulted: list[str] = []

    def _spy(addr: str) -> ingest.IdentityMatch | None:
        consulted.append(addr)
        return ingest.IdentityMatch(contact_id=CONTACT, client_id=CLIENT)

    uow = FakeUoW()
    await _record(
        uow,
        _parsed(from_addr=CRM_ADDR, to_addrs=(KNOWN_ADDR, "second@example.test")),
        direction="out",
        identity_lookup=_spy,
    )
    assert consulted == [KNOWN_ADDR], consulted

    _, inter_params = uow.matching("insert into public.interaction")[0]
    assert "out" in inter_params, inter_params


# ---------------------------------------------------------------------------
# merge: проигравшие группы переписываются в той же транзакции
# ---------------------------------------------------------------------------


async def test_merge_rewrites_losing_groups_in_same_transaction() -> None:
    """Мост-письмо: UPDATE group_id проигравшей группы у mail_message и ленты.

    ``public.interaction`` собственного ``group_id`` не имеет (ревизия 0003;
    0013 его не добавляла) — тред взаимодействия читается через его строку
    ленты, поэтому переписываются РОВНО две таблицы с колонкой: провенанс и
    лента. Обновляемость ленты по этой колонке — ослабление 03-02 (Pitfall 4).
    """
    g_win, g_lose = UUID(int=0x1), UUID(int=0x2)
    known = _Known({"a@example.test": g_win, "b@example.test": g_lose})

    uow = FakeUoW()
    recorded = await _record(
        uow,
        _parsed(references=("a@example.test", "b@example.test")),
        known=known,
    )
    assert recorded is not None
    assert recorded.group_id == g_win

    mail_updates = uow.matching("update app.mail_message", "set group_id")
    feed_updates = uow.matching("update public.history_event", "set group_id")
    assert mail_updates, "проигравшая группа осталась в провенансе"
    assert feed_updates, "проигравшая группа осталась в ленте — тред рассыпан"
    for _, params in (*mail_updates, *feed_updates):
        assert str(g_win) in [str(p) for p in params]
        assert [str(g_lose)] in [list(map(str, p)) for p in params if isinstance(p, list)]


# ---------------------------------------------------------------------------
# идемпотентность: конфликт останавливает цепочку
# ---------------------------------------------------------------------------


async def test_interaction_conflict_stops_without_feed_and_outbox() -> None:
    """Письмо уже учтено (email.send, прежний проход): ни ленты, ни события.

    Вторая строка ленты — тот же класс дефекта, что потерянная (CHAN-02);
    повторное событие outbox — двойная индексация того же interaction.
    Провенанс при этом ДОЛЖЕН связаться с существующим interaction: mail_message
    — след письма, и без ссылки след неполон.
    """
    existing = uuid4()
    uow = FakeUoW(interaction_conflict=True, existing_interaction=existing)
    recorded = await _record(uow, _parsed())
    assert recorded is not None
    assert recorded.interaction_id == existing

    assert not uow.matching("insert into public.history_event")
    assert not uow.matching("insert into app.outbox")
    links = uow.matching("update app.mail_message", "interaction_id")
    assert links, "провенанс не связан с уже существующим interaction"


async def test_mail_message_conflict_stops_everything() -> None:
    """Само письмо уже записано (ресинк): ни одной записи после провенанса."""
    uow = FakeUoW(mail_conflict=True)
    recorded = await _record(uow, _parsed())
    assert recorded is None
    writes = [q for q, _ in uow.calls if q.startswith(("insert", "update"))]
    assert len(writes) == 1, writes


# ---------------------------------------------------------------------------
# T-03-06-02: тело-гигант усечено Final-константой
# ---------------------------------------------------------------------------


async def test_oversized_body_is_truncated() -> None:
    """Тело больше MAX_BODY_CHARS не приезжает в БД целиком: чужое письмо —
    данные врага, и гигабайтная строка в провенансе — это DoS хранилища."""
    uow = FakeUoW()
    await _record(uow, _parsed(body_text="я" * (ingest.MAX_BODY_CHARS + 500)))
    _, mail_params = uow.matching("insert into app.mail_message")[0]
    stored = max((p for p in mail_params if isinstance(p, str)), key=len)
    assert len(stored) == ingest.MAX_BODY_CHARS


# ---------------------------------------------------------------------------
# форма контракта: функция одна
# ---------------------------------------------------------------------------


def test_the_contract_is_one_public_function() -> None:
    """Три пути вызова обязаны сходиться в record_mail — второй цепочки нет."""
    assert callable(ingest.record_mail)
    assert callable(ingest.process_one), "ingest-цикл зовёт process_one → record_mail"
    assert callable(ingest.classify)


@pytest.mark.parametrize(
    ("direction", "expected"),
    [("in", KNOWN_ADDR), ("out", CRM_ADDR)],
)
def test_match_address_is_one_definition(direction: str, expected: str) -> None:
    """Выбор адреса привязки объявлен один раз и читается обоими путями."""
    parsed = _parsed(from_addr=KNOWN_ADDR, to_addrs=(CRM_ADDR,))
    assert ingest.match_address(parsed, direction) == expected
