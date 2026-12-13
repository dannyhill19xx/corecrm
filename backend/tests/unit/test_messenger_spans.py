"""Рост сессии: две ловушки, и вторая из них МОЛЧИТ.

Файл существует потому, что обе ошибки роста дают зелёный продукт и красный
ответ ASK — то есть ровно тот класс дефекта, ради которого фаза пишется.

**Ловушка 5 — коллизия ``span_id``.** :func:`corecrm.app.chunking.chunk_record`
не умеет смещений: ``ord`` считается от нуля, а
:func:`corecrm.domain.spans.span_id` заморожен и считается ИЗ ``ord``. Наивная
дописка второй реплики выдаёт второму фрагменту ключ первого. Дальше одно из
двух: первичный ключ падает (громко) либо вставка с ``on conflict do nothing``
молча теряет фрагмент, а с ним ссылку ASK. Поэтому утверждение узла — на
РАЗЛИЧНОСТЬ множества ключей, а не на «фрагменты появились»: при коллизии
второй затирает первый, множество вырождается, и узел «появились» остался бы
зелёным (случай №3 каталога сводки).

**Ловушка 6 — ``clean_body`` режет ПРЕФИКС.** Он возвращает начало сырого
текста, оборванное на первой строке-маркере (прощание, подпись, цитата). Для
письма это верно. Для СКЛЕЕННОГО тела сессии разрушительно: первое же «Всего
доброго» выбрасывает из индекса все последующие реплики, не подняв ни одного
исключения. Симптом на языке жалобы: **«ASK не знает того, что человек видит в
карточке»**.

ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается ФОРМА роста: какие ключи, какие координаты, какие таблицы задеты и
какие НЕ задеты. Модель БД здесь своя (:class:`SessionUoW`), и она честно
изображает ровно три ограничения — уникальный ``(tenant_id, channel,
external_key)`` провенанса, первичный ключ ``content_span`` и конкатенацию тела
сессии.

НЕ доказывается ничего про настоящий PostgreSQL. В частности:

* **отказ append-only-триггера ``public.history_event``** на попытке правки
  ``title`` — это предмет ``tests/integration/test_messenger_ingest.py``
  (``test_the_feed_row_of_a_growing_session_stays_byte_identical``). Здесь узел
  утверждает более раннее и более сильное по форме: ветка роста к строке ленты
  **не обращается вовсе**, то есть третьего ослабления триггера не
  потребовалось;
* исполнимость SQL: fake примет любую строку, в том числе ту, на которой
  настоящий сервер упадёт.

Граница объявлена не прозой: её читает узел
:func:`test_the_module_declares_the_boundary_of_its_own_proof` — объявление,
оставшееся докстрокой, выпадает молча вместе с первым рефакторингом (урок
``07-03``).
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

import pytest

from corecrm.app import chunking
from corecrm.app.messenger import ingest
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.messenger.session import MAX_REPLIES_PER_SESSION
from corecrm.domain import spans as spans_module

TENANT = UUID(int=0x7E)
CONTACT = UUID(int=0xC0)
CLIENT = UUID(int=0xC1)

CHANNEL = "telegram"
CHAT = "-100200"
SENDER = "77712"

SENT_AT = datetime(2026, 9, 8, 14, 32, tzinfo=UTC)

#: Первая реплика: ДВА абзаца, ни одной строки-маркера. Два абзаца обязательны —
#: на однабзацной реплике «четыре различных ключа» выродились бы в два, и узел
#: ловушки 5 доказывал бы более слабое утверждение.
FIRST_TEXT = "Добрый день! Подтверждаем срок поставки.\n\nСмета придёт до пятницы."

#: Вторая реплика: тоже два абзаца. Вместе с первой даёт ord 0,1,2,3.
SECOND_TEXT = "Счёт выставим на ООО «Ветропарк».\n\nОплату ждём до конца месяца."

#: Первая реплика, ЗАКАНЧИВАЮЩАЯСЯ строкой-маркером. «Всего доброго» — один из
#: девяти маркеров ``clean_body`` и якорится началом строки, поэтому на
#: склеенном теле сессии он обрежет ВСЁ, что придёт после.
FAREWELL_TEXT = "Добрый день! Подтверждаем срок поставки.\n\nВсего доброго"

#: Вторая реплика, несущая ФАКТ. Если её нет в индексе, ASK ответит «не знаю» на
#: вопрос, ответ на который человек видит в карточке.
FACT_TEXT = "Смета придёт в пятницу, сумма 480 тысяч рублей."

#: Реплика, от которой после очистки не остаётся ничего: одна строка-маркер.
#: Ноль фрагментов — это не ошибка, а то же правило, по которому у такого письма
#: нет спанов. Провенанс и тело сессии её сохраняют.
EMPTY_AFTER_CLEAN_TEXT = "С уважением, Марина"

RAW: dict[str, Any] = {"update_id": 41, "message": {"message_id": 41, "text": "…"}}


def _parsed(**overrides: Any) -> ParsedMessage:
    fields: dict[str, Any] = {
        "external_key": f"{CHAT}:41",
        "chat_key": CHAT,
        "sender_key": SENDER,
        "sender_display": "Марина Соколова",
        "text": FIRST_TEXT,
        "occurred_at": SENT_AT,
        "direction": "in",
        "truncated": False,
    }
    fields.update(overrides)
    return ParsedMessage(**fields)


class SpanKeyCollision(AssertionError):
    """Второй фрагмент пришёл с ключом первого — ловушка 5 в чистом виде.

    Отдельный класс, а не голый ``assert``: коллизия обязана быть отличима от
    любого другого падения узла. На настоящей БД это нарушение первичного ключа
    ``content_span``; здесь — то же самое и с тем же смыслом.
    """


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


@dataclass
class SessionUoW:
    """Маленькая модель БД, а не просто журнал вызовов.

    Журнал доказал бы, что смещение ПЕРЕДАНО. Он не доказал бы, что смещение
    ВЕРНОЕ: координаты проверяются срезом настоящего тела сессии, а тело растёт
    ровно тем ``update … set body = body || %s``, который выдаёт цепочка.

    Изображаются три ограничения настоящей схемы, и все три несущие:

    * уникальный ``(tenant_id, channel, external_key)`` провенанса —
      ``on conflict do nothing`` не возвращает строку;
    * первичный ключ ``public.content_span`` — повтор ключа роняет
      :class:`SpanKeyCollision`, а не проходит молча;
    * конкатенация ``public.interaction.body``.
    """

    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    provenance: list[dict[str, Any]] = field(default_factory=list)
    spans: list[dict[str, Any]] = field(default_factory=list)
    seen_keys: set[tuple[str, str]] = field(default_factory=set)
    identity: tuple[UUID, UUID] | None = (CONTACT, CLIENT)

    #: Открытая сессия чата. Пусто, пока цепочка не открыла её САМА: узлы
    #: проходят оба шага настоящим кодом, а не подставляют состояние руками —
    #: подставленное доказывало бы модель узла, а не цепочку (случай №4).
    interaction_id: UUID | None = None
    body: str = ""
    last_reply_at: datetime | None = None

    #: Сколько реплик у сессии сейчас — то, что считает подзапрос
    #: ``_OPEN_SESSION_SQL``. Подменяется узлом предела намеренно.
    replies_override: int | None = None

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        args = tuple(params or ())
        self.calls.append((flat, args))

        if flat.startswith("select i.contact_id"):
            found = self.identity
            return _Cursor(None if found is None else (str(found[0]), str(found[1])))

        if flat.startswith("select m.interaction_id"):
            if self.interaction_id is None or self.last_reply_at is None:
                return _Cursor(None)
            replies = (
                self.replies_override
                if self.replies_override is not None
                else len([row for row in self.provenance if row["interaction_id"]])
            )
            return _Cursor((str(self.interaction_id), self.last_reply_at, replies))

        if "insert into app.messenger_message" in flat:
            key = (str(args[2]), str(args[3]))
            if key in self.seen_keys:
                return _Cursor(None)
            self.seen_keys.add(key)
            self.provenance.append(
                {
                    "id": UUID(str(args[0])),
                    "interaction_id": None,
                    "body_text": args[8],
                    "body_offset": int(args[9]),
                }
            )
            return _Cursor((args[0],))

        if "insert into public.interaction" in flat:
            self.interaction_id = UUID(str(args[0]))
            self.body = str(args[7])
            self.last_reply_at = args[6]
            return _Cursor((args[0],))

        if flat.startswith("select client_id, length(body)"):
            return _Cursor((str(CLIENT), len(self.body)))

        if flat.startswith("select coalesce(max(ord)"):
            mine = [
                row["ord"]
                for row in self.spans
                if row["source_id"] == str(args[0]) and row["version"] == str(args[1])
            ]
            return _Cursor((max(mine) + 1 if mine else 0,))

        if "insert into public.content_span" in flat:
            key_id = UUID(str(args[0]))
            if any(row["id"] == key_id for row in self.spans):
                raise SpanKeyCollision(f"ключ фрагмента повторился: {key_id}")
            self.spans.append(
                {
                    "id": key_id,
                    "source_id": str(args[3]),
                    "ord": int(args[4]),
                    "version": str(args[5]),
                    "char_from": int(args[7]),
                    "char_to": int(args[8]),
                    "quote": str(args[9]),
                    "text": str(args[10]),
                }
            )
            return _Cursor(None)

        if "update public.interaction set body" in flat:
            self.body += str(args[0])
            return _Cursor(None)

        if "update app.messenger_message set interaction_id" in flat:
            for row in self.provenance:
                if row["id"] == UUID(str(args[1])):
                    row["interaction_id"] = UUID(str(args[0]))
            return _Cursor(None)

        return _Cursor(None)

    def matching(self, *needles: str) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (query, args)
            for query, args in self.calls
            if all(needle in query for needle in needles)
        ]


async def _record(uow: SessionUoW, parsed: ParsedMessage) -> Any:
    return await ingest.record_message(
        uow, tenant_id=TENANT, channel=CHANNEL, parsed=parsed, raw=RAW
    )


async def _session_of_two(uow: SessionUoW, first: str, second: str) -> tuple[Any, Any]:
    """Открыть сессию первой репликой и вырастить её второй — настоящим кодом.

    Состояние между шагами НЕ подставляется: вторая реплика находит открытую
    сессию тем же запросом, каким её найдёт продукт.
    """
    opened = await _record(uow, _parsed(text=first))
    grown = await _record(
        uow,
        _parsed(
            external_key=f"{CHAT}:42",
            text=second,
            occurred_at=SENT_AT + timedelta(hours=2),
        ),
    )
    return opened, grown


# ---------------------------------------------------------------------------
# Ловушка 5: коллизия ключа фрагмента
# ---------------------------------------------------------------------------


async def test_two_replies_of_one_session_give_four_distinct_span_ids() -> None:
    """Две реплики по два абзаца ⇒ ЧЕТЫРЕ РАЗЛИЧНЫХ ключа и ord 0,1,2,3.

    Утверждение на различность множества — единственная форма, которая ловит
    обе половины ловушки 5. «Фрагменты появились» зелено и при коллизии (второй
    затирает первый), и при потере (``on conflict do nothing``); «фрагментов
    стало больше» — тоже.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)

    keys = [row["id"] for row in uow.spans]
    assert len(keys) == 4, [row["ord"] for row in uow.spans]
    assert len(set(keys)) == 4, "ключи фрагментов повторились — ловушка 5"
    assert [row["ord"] for row in uow.spans] == [0, 1, 2, 3]


async def test_the_span_keys_of_a_grown_session_repeat_the_frozen_formula() -> None:
    """Ключ каждого фрагмента — та же замороженная формула от СМЕЩЁННОГО ord.

    Узел сверяет ключи с :func:`corecrm.domain.spans.span_id`, а не сам с
    собой: смещение обязано жить у вызывающего, а формула — остаться нетронутой.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)
    assert uow.interaction_id is not None
    assert [row["id"] for row in uow.spans] == [
        spans_module.span_id(uow.interaction_id, ord_, chunking.ACTIVE_CHUNKER_VERSION)
        for ord_ in (0, 1, 2, 3)
    ]


# ---------------------------------------------------------------------------
# Ловушка 6: реплика после строки-маркера
# ---------------------------------------------------------------------------


async def test_a_reply_after_a_farewell_line_stays_in_the_index() -> None:
    """Первая реплика кончилась «Всего доброго», вторая несёт ФАКТ — факт в индексе.

    На реализации «чанкуем склеенное тело» ``clean_body`` обрежет сессию по
    этой строке, и фрагмент со сметой не появится вовсе. Исключения при этом не
    возникает: индекс просто не знает того, что человек видит в карточке.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FAREWELL_TEXT, FACT_TEXT)

    quotes = [row["quote"] for row in uow.spans]
    assert any(FACT_TEXT in quote for quote in quotes), (
        "реплика после строки-маркера потеряна из индекса — чанкуется склеенное "
        f"тело, а не реплика; в индексе сейчас {quotes}"
    )
    # Вторая половина: маркер и то, что стоит ЗА ним ВНУТРИ реплики, по-прежнему
    # отрезаны. Правило clean_body внутри реплики осмысленно, и «починка»
    # ловушки 6 отключением очистки была бы другим дефектом.
    assert not any("Всего доброго" in quote for quote in quotes)


# ---------------------------------------------------------------------------
# Координаты цитаты
# ---------------------------------------------------------------------------


async def test_the_coordinates_of_a_grown_reply_point_at_its_own_text() -> None:
    """Срез тела сессии по координатам фрагмента равен его цитате — у ВСЕХ.

    Без этого узла смещение ``ord`` выглядело бы достаточным: ключи различны,
    фрагменты на месте, а подсветка цитаты второй реплики показывает текст
    первой. Ссылка, ведущая не туда, врёт про происхождение факта, и молча.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)

    # Сначала — что проверять ЕСТЬ. Узел «срез равен цитате» выполняется
    # ПУСТО, пока фрагментов второй реплики нет вовсе: у первой координаты
    # совпадают с телом по построению, и на пустой ветке роста узел был бы
    # зелен, ничего не доказывая.
    grown = [row for row in uow.spans if "Счёт выставим" in row["quote"]]
    assert grown, "фрагментов ВТОРОЙ реплики нет — проверять координаты не на чем"

    for row in uow.spans:
        assert uow.body[row["char_from"] : row["char_to"]] == row["quote"], row


async def test_the_reply_offset_finds_the_reply_by_coordinate() -> None:
    """``body_offset`` провенанса — начало реплики в теле сессии (CHAN-13, P7-07).

    Хранится, а не ищется по тексту: в диалоге «Да» и «Хорошо» повторяются
    десятками, и подсветка по совпадению подсветила бы первое из них.
    Разделитель реплик обязан входить в смещение — иначе координата уедет ровно
    на его длину.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)

    offsets = [row["body_offset"] for row in uow.provenance]
    assert offsets[0] == ingest.FIRST_REPLY_OFFSET == 0
    assert offsets[1] == len(FIRST_TEXT) + len(ingest.REPLY_SEPARATOR)
    assert uow.body[offsets[1] : offsets[1] + len(SECOND_TEXT)] == SECOND_TEXT
    assert uow.body == f"{FIRST_TEXT}{ingest.REPLY_SEPARATOR}{SECOND_TEXT}"


def test_the_reply_separator_is_not_a_noise_marker() -> None:
    """Разделитель реплик не имеет права быть строкой-маркером ``clean_body``.

    Иначе ловушка 6 вернулась бы с чёрного хода: любой будущий читатель,
    очистивший ТЕЛО СЕССИИ целиком (показ исходника, превью, поиск), обрезал бы
    его по первому же разделителю. Декоративная линейка — именно такой случай:
    ``--`` это sig-dashes, ``_____`` — линейка Outlook.

    Вторая половина узла: разделитель обязан РАЗДЕЛЯТЬ абзацы, иначе последний
    абзац одной реплики склеился бы с первым абзацем следующей в один фрагмент.
    Сужение признака проверяется обеими половинами — всегда.
    """
    for line in ingest.REPLY_SEPARATOR.split("\n"):
        assert not any(marker.match(line) for marker in chunking._NOISE_MARKERS), line

    glued = chunking.chunk_record(
        source_id=uuid4(),
        raw_body=f"первый абзац{ingest.REPLY_SEPARATOR}второй абзац",
        occurred_at=SENT_AT,
    )
    assert len(glued) == 2, "разделитель не разделяет абзацы"


# ---------------------------------------------------------------------------
# Лента не тронута
# ---------------------------------------------------------------------------


async def test_the_growth_branch_does_not_touch_the_feed_row() -> None:
    """Рост сессии не обращается к ``public.history_event`` ВООБЩЕ.

    Третьего ослабления append-only-триггера не потребовалось, и это
    доказывается, а не декларируется: превью ленты берётся из обновляемого
    ``public.interaction``, а строка ленты остаётся такой, какой её записало
    открытие сессии.

    Узел утверждает более сильное, чем «запрещённые колонки не менялись»:
    обращения нет ни одного. Дефект «обновим body строки ленты, чтобы превью
    было свежее» краснеет здесь, а не проходит под видом улучшения.

    ГРАНИЦА: отказ самого триггера на попытке правки ``title`` — предмет
    ``tests/integration/test_messenger_ingest.py``; fake отказать не может по
    построению.
    """
    uow = SessionUoW()
    await _record(uow, _parsed(text=FIRST_TEXT))
    boundary = len(uow.calls)
    await _record(
        uow,
        _parsed(
            external_key=f"{CHAT}:42",
            text=SECOND_TEXT,
            occurred_at=SENT_AT + timedelta(hours=2),
        ),
    )

    grown_calls = [query for query, _ in uow.calls[boundary:]]
    assert grown_calls, "ветка роста не сделала ни одного запроса"
    for query in grown_calls:
        assert "history_event" not in query, query
        assert "insert into public.interaction" not in query, query
        assert "app.outbox" not in query, query


async def test_the_growth_branch_reports_which_branch_it_took() -> None:
    """Отчёт ветки роста: та же сессия, ``continues``, и строка провенанса ЕСТЬ.

    До этого плана ветка возвращала ``messenger_message_id=None`` — она ничего
    не писала. Теперь пишет, и отчёт обязан это назвать: «ничего не записано»
    одинаково выглядит у ветки роста и у сломанной цепочки.
    """
    uow = SessionUoW()
    opened, grown = await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)
    assert opened is not None and grown is not None
    assert grown.session == ingest.SESSION_CONTINUES
    assert grown.interaction_id == opened.interaction_id
    assert grown.classification == ingest.CLASSIFICATION_HISTORY
    assert grown.messenger_message_id is not None
    assert grown.messenger_message_id != opened.messenger_message_id


# ---------------------------------------------------------------------------
# Повтор внутри открытого окна — теперь ОГРАНИЧЕНИЕМ (D11)
# ---------------------------------------------------------------------------


async def test_a_repeat_inside_an_open_session_is_stopped_by_the_constraint() -> None:
    """Перевыдача апдейта внутри окна: ``None``, и ни одной новой записи.

    Пока ветка роста не писала ничего, повтор внутри окна перехватывался
    ПРОВЕРКОЙ (ранний выход), и это было безопасно ровно потому, что
    дублировать было нечего. Ветка начала писать — гарантию обязано взять на
    себя ограничение ``(tenant_id, channel, external_key)``. Различие,
    оставшееся ненаписанным, выглядит как выполненное требование (D11).
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, SECOND_TEXT)
    before_spans = len(uow.spans)
    before_body = uow.body
    before_rows = len(uow.provenance)

    again = await _record(
        uow,
        _parsed(
            external_key=f"{CHAT}:42",
            text=SECOND_TEXT,
            occurred_at=SENT_AT + timedelta(hours=2, minutes=1),
        ),
    )
    assert again is None, "повтор реплики вернул отчёт вместо None"
    assert len(uow.spans) == before_spans
    assert len(uow.provenance) == before_rows
    assert uow.body == before_body, "тело сессии выросло на повторе реплики"


# ---------------------------------------------------------------------------
# Пустая после очистки реплика и предел числа реплик
# ---------------------------------------------------------------------------


async def test_a_reply_that_cleans_to_nothing_keeps_its_provenance_and_no_spans() -> None:
    """Одна строка-маркер: ноль фрагментов, но реплика видна человеку.

    Это не ошибка и не потеря: то же правило, по которому у такого ПИСЬМА нет
    спанов. Различие объявляется, а не обнаруживается — человек эту реплику в
    карточке видит, индекс её не знает.
    """
    uow = SessionUoW()
    await _session_of_two(uow, FIRST_TEXT, EMPTY_AFTER_CLEAN_TEXT)

    assert len(uow.spans) == 2, "пустая после очистки реплика родила фрагмент"
    assert uow.body.endswith(EMPTY_AFTER_CLEAN_TEXT), "реплика пропала из тела сессии"
    assert len(uow.provenance) == 2, "провенанс пустой реплики не записан"


async def test_the_reply_limit_closes_the_session_and_opens_the_next() -> None:
    """Предел реплик закрывает сессию и открывает следующую — не отказ и не потеря.

    Предел живёт ОДНИМ домом (:data:`MAX_REPLIES_PER_SESSION`), и ветка роста
    его не перехватывает: правило решает
    :func:`~corecrm.app.messenger.session.continues_session` ДО неё.
    """
    uow = SessionUoW()
    await _record(uow, _parsed(text=FIRST_TEXT))
    uow.replies_override = MAX_REPLIES_PER_SESSION

    over = await _record(
        uow,
        _parsed(
            external_key=f"{CHAT}:43",
            text=SECOND_TEXT,
            occurred_at=SENT_AT + timedelta(hours=1),
        ),
    )
    assert over is not None
    assert over.session == ingest.SESSION_OPENED
    assert len(uow.matching("insert into public.interaction")) == 2
    assert len(uow.matching("insert into public.history_event")) == 2


# ---------------------------------------------------------------------------
# Замороженная окрестность span_id
# ---------------------------------------------------------------------------


def test_the_frozen_chunker_takes_no_offset_arguments() -> None:
    """У ``chunk_record`` нет и не появилось ``ord_offset``/``char_offset``.

    Исследование называло два законных пути. Путь (б) — научить смещениям сам
    чанкер — трогает ЗАМОРОЖЕННУЮ окрестность ``span_id`` и потому отвергнут:
    смещение живёт у ЕДИНСТВЕННОГО вызывающего.

    Узел перебирает ЖИВУЮ подпись, а не список объявленных имён (урок
    ``07-02``): аргумент с любым другим именем покраснеет тоже.

    ГРАНИЦА: это не проверка «файл не менялся». Пустой ``git diff --stat`` по
    ``app/chunking.py`` и ``domain/spans.py`` за этот план приведён числом в
    ``07-09-SUMMARY.md``; здесь заморожена ПОВЕРХНОСТЬ, которой пользуется рост.
    """
    signature = inspect.signature(chunking.chunk_record)
    assert list(signature.parameters) == [
        "source_id",
        "raw_body",
        "occurred_at",
        "subject",
        "sender",
        "direction",
    ], "подпись чанкера изменилась — смещение переехало в замороженную окрестность"
    assert list(inspect.signature(spans_module.span_id).parameters) == [
        "source_id",
        "ord_",
        "chunker_version",
    ]
    assert [f.name for f in dataclasses.fields(chunking.Span)] == [
        "id",
        "ord",
        "char_from",
        "char_to",
        "quote",
        "text",
        "chunker_version",
    ]


#: Корни разбора: ПРОДУКТ и вся полоса. Смещение, переехавшее в тестовую
#: фикстуру, — это вторая реализация ровно там, где она опаснее всего: фикстура,
#: считающая координаты своими руками, останется зелёной и на неверном продукте.
_OFFSET_ROOTS: Final = (
    pathlib.Path(__file__).resolve().parents[2] / "src" / "corecrm",
    pathlib.Path(__file__).resolve().parents[2] / "tests",
)

#: Дома смещения координат фрагмента во всём дереве. **Их ТРИ, и второй с
#: третьим приехали КРАСНЫМИ через этот узел** (планы ``08-04`` и ``09-08``).
#:
#: Первый — приём мессенджера: реплика N+1 дописывается к телу сессии.
#: Второй — приём документа: страница N+1 дописывается к склеенному телу.
#: Третий — писатель транскрипта: реплика N+1 дописывается к склейке
#: расшифровки. Работа та же по существу (дозапись в источник, у которого уже
#: есть фрагменты), и величины те же две — ``ord_base`` бережёт ``span_id`` от
#: коллизии, ``char_base`` бережёт координаты цитаты от съезда.
#:
#: **У третьего дома ``ord_base`` несёт ВТОРУЮ работу, которой нет у соседей.**
#: Перепрогон расшифровки кладёт новую версию РЯДОМ с прежней: её спаны
#: начинаются за хвостом прежних, диапазоны двух версий не пересекаются, и
#: ранее выданная ссылка продолжает резолвиться в прежний текст. То есть
#: смещение здесь — не только защита ключа, но и механизм блокирующей задачи А.
#:
#: **Свести их в одно место нечем, и попытка была сделана.** Первая редакция
#: ``chunk_document_page`` несла ``ord_base`` аргументом — то есть смещение
#: переехало бы В НАРЕЗЧИК. Узел покрасил её, и покрасил ПРАВИЛЬНО: довод
#: записан у ``messenger/ingest.py::_write_spans`` дословно — «научить смещениям
#: ``chunk_record`` значило бы тронуть замороженную окрестность ``span_id`` ради
#: удобства единственного вызывающего». Смещение осталось у писателей, и
#: писателей теперь двое.
#:
#: **Предмет узла от этого НЕ изменился.** Он адресован ЭВАЛУ: фикстура
#: оценочного набора обязана звать продуктовую цепочку, а не воспроизводить
#: смещение своими руками. Список закрыт по-прежнему: ЧЕТВЁРТЫЙ дом обязан
#: краснеть, и появиться он может только у четвёртого писателя фрагментов.
_OFFSET_HOMES: Final = (
    "src/corecrm/app/messenger/ingest.py",
    "src/corecrm/app/documents/intake.py",
    "src/corecrm/app/telephony/transcript.py",
)

#: Имена, которыми смещение названо у себя дома. Половина признака, и сама по
#: себе она слепа: переименованная переменная прошла бы мимо.
_OFFSET_NAMES: Final = frozenset({"ord_base", "char_base", "body_len_before"})

#: Поля фрагмента, которые смещение и сдвигает. Вторая половина признака, и она
#: СТРУКТУРНАЯ: ``что-нибудь + span.ord`` ловится независимо от того, как автор
#: назвал слагаемое. Урок ``07-02``: узел, читающий свой список имён, слеп.
_OFFSET_FIELDS: Final = frozenset({"ord", "char_from", "char_to"})


def offset_sites(tree: ast.AST) -> list[str]:
    """Места, где к координате фрагмента что-то ПРИБАВЛЯЕТСЯ.

    Признак двойной, и обе половины нужны. Имя ловит смещение, записанное так,
    как оно записано дома; поле ``span.ord`` — смещение, переписанное другими
    словами. Ни одна половина по отдельности не закрывает вторую.
    """
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Add):
            continue
        for side in (node.left, node.right):
            if isinstance(side, ast.Name) and side.id in _OFFSET_NAMES:
                found.append(f"{side.id} + ... (строка {node.lineno})")
            if isinstance(side, ast.Attribute) and side.attr in _OFFSET_FIELDS:
                found.append(f"... + .{side.attr} (строка {node.lineno})")
    return found


def _python_files() -> Iterator[pathlib.Path]:
    for root in _OFFSET_ROOTS:
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            yield path


def test_the_reply_offset_lives_only_in_the_writers_that_declare_it() -> None:
    """Смещение живёт у ПИСАТЕЛЕЙ фрагментов — и больше нигде.

    Узел заведён планом ``07-12`` и адресован не продукту, а его ЭВАЛУ.
    Фикстура оценочного набора обязана звать ``record_message``, а не
    воспроизводить его: повторив смещение своими руками, она осталась бы
    зелёной, даже окажись смещение в приёме неверным, — то есть эвал перестал бы
    проверять ровно ту ловушку, ради которой написана фаза.

    **Переобъявлено планом ``08-04``: один дом → ДВА, и второй приехал КРАСНЫМ
    через этот узел.** Приём документа дописывает страницу N+1 к склеенному телу
    ровно так же, как приём канала дописывает реплику N+1 к телу сессии, теми же
    двумя величинами. Важнее другое: узел покрасил ПЕРВУЮ редакцию
    ``chunk_document_page``, которая несла ``ord_base`` аргументом, — то есть не
    пустил смещение в НАРЕЗЧИК. Это и есть его работа, и она сделана.

    Утверждения теперь два, и второе не выводится из первого: смещения нет вне
    объявленных домов, И каждый объявленный дом его содержит. Дом без смещения —
    объявление, которое ничего не охраняет.

    Форма — разбор дерева, тот же приём, которым ``07-09`` заморозил
    окрестность ``span_id``. Проба срывом: вернуть смещение в фикстуру ⇒ узел
    краснеет именем её файла.
    """
    homes = {}
    for path in _python_files():
        sites = offset_sites(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        if sites:
            homes[path.as_posix()] = sites
    outsiders = {
        path: sites
        for path, sites in homes.items()
        if not any(path.endswith(home) for home in _OFFSET_HOMES)
    }
    assert not outsiders, (
        "смещение координат фрагмента появилось вне объявленных домов: "
        + "; ".join(f"{path}: {sites}" for path, sites in sorted(outsiders.items()))
        + f". Дома — {', '.join(_OFFSET_HOMES)}; третий добавляется ПИСЬМЕННО, "
        + "с причиной, и только у писателя фрагментов, а не у нарезчика"
    )
    seen = {home for home in _OFFSET_HOMES if any(path.endswith(home) for path in homes)}
    assert seen == set(_OFFSET_HOMES), (
        f"объявленный дом смещения перестал его содержать: {sorted(set(_OFFSET_HOMES) - seen)}. "
        f"Дом без смещения — это объявление, которое ничего не охраняет"
    )
    assert homes, (
        "разбор не нашёл смещения НИГДЕ, включая его собственный дом: значит "
        "признак перестал что-либо ловить, и узел зелен по слепоте"
    )


#: Канарейка разбора: те же две половины признака, поданные как КОД и как
#: КОММЕНТАРИЙ. Без неё узел выше зелен ровно до тех пор, пока разбор вообще
#: что-нибудь видит, и покраснел бы впервые через несколько планов (урок
#: ``07-03``: прибор, зелёный на пустом множестве, обязан нести канарейку обеих
#: половин в том же файле).
_CANARY_CODE: Final = "def f(base, span):\n    return base + span.ord\n"
_CANARY_COMMENT: Final = "def f(base, span):\n    # base + span.ord\n    return 0\n"
_CANARY_NAME: Final = "def f(ord_base, x):\n    return ord_base + x\n"
_CANARY_INNOCENT: Final = "def f(a, b):\n    return a + b\n"


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        (_CANARY_CODE, True),
        (_CANARY_NAME, True),
        (_CANARY_COMMENT, False),
        (_CANARY_INNOCENT, False),
    ],
)
def test_the_offset_parser_is_not_blind(source: str, caught: bool) -> None:
    """Обе половины признака: запрещённое ловится, законное проходит.

    Односторонняя проба этого не видит — находка ``06-16``. Комментарий и
    невинное сложение обязаны пройти: разбор, краснеющий на них, сузят до
    неузнаваемости при первом же ложном срабатывании.
    """
    assert bool(offset_sites(ast.parse(source))) is caught


def test_the_module_declares_the_boundary_of_its_own_proof() -> None:
    """Раздел «что доказывается» — под узлом, а не в прозе.

    Объявление, оставшееся докстрокой, выпадает молча вместе с первым
    рефакторингом. Проба срывом: вычеркнуть фразу про append-only-триггер —
    узел краснеет (урок ``07-03``).
    """
    doc = __doc__ or ""
    assert "ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ" in doc
    assert "tests/integration/test_messenger_ingest.py" in doc
    assert "append-only" in doc
    assert "не обращается вовсе" in doc


@pytest.mark.parametrize("marker", ["Всего доброго", "С уважением", "--", ">"])
def test_the_farewell_markers_used_by_the_traps_are_real_ones(marker: str) -> None:
    """Канарейка: маркеры, на которых стоят узлы, действительно режут ``clean_body``.

    Без неё узел ловушки 6 мог бы стоять на строке, которую очистка маркером не
    считает, — и был бы зелен по построению, ничего не доказывая (случай №3
    каталога). Проба стоит на ЖИВОЙ функции, а не на списке шаблонов.
    """
    assert chunking.clean_body(f"начало\n\n{marker}\n\nхвост") == "начало"
