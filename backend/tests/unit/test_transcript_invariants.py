"""Писатель транскрипта: лента по времени, координаты в склейке и адрес куска.

**Что этот файл доказывает.** ФОРМУ записи: во что превращаются две дорожки
распознавания — какие строки, в каком порядке, с какими координатами и какими
таймкодами. Модель базы здесь своя (:class:`_RecordingUoW`), и она изображает
ровно то, что нужно писателю: строку звонка, отсутствие прежних версий и хвост
нумерации фрагментов.

**Чего НЕ доказывает.** Ничего про настоящий PostgreSQL: подделка примет любой
SQL, включая тот, на котором сервер падает, и ничего не знает ни про политики,
ни про гранты, ни про CHECK'и. Поведение перепрогона на живой базе — предмет
``tests/integration/test_transcript_versions.py``, и разделение то же самое, что
у мессенджера (``test_messenger_spans.py`` против ``test_messenger_ingest.py``).

ЧЕТЫРЕ ЛОВУШКИ, РАДИ КОТОРЫХ ФАЙЛ И НАПИСАН
-------------------------------------------

1. **Перебивание переупорядочено или склеено.** Две реплики с пересекающимися
   сегментами — это наблюдение, а любое их слияние было бы ДОГАДКОЙ о
   разговоре. Узел утверждает порядок числами и утверждает, что реплик осталось
   столько же, сколько было.
2. **Координаты реплики указывают не туда.** ``raw[char_from:char_to]`` обязан
   быть равен тексту реплики побайтово, иначе подсветка цитаты подсветит чужую
   реплику — а искать по тексту запрещено (``P9-20``): «Да» и «Хорошо»
   повторяются в разговоре десятками.
3. **Ловушка потолка слов (Ловушка 11 исследования).** Монолог длиннее
   ``MAX_WORDS_PER_SPAN`` даёт несколько спанов, и наивная запись присвоит всем
   кускам таймкод РЕПЛИКИ. Ссылка на второй кусок приведёт к началу монолога —
   за минуту до цитаты, и на экране это исправная подпись.
4. **Пустое ``done``.** ``transcript_state == 'done'`` обещает, что текст есть.
   Раскрытие без реплик под ним читается как «они молчали 14 минут», и гейт
   состояния раскрытия эту дыру НЕ ловит: кнопка при ``done`` есть по
   построению, и открывается пустота.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from corecrm.app.chunking import MAX_WORDS_PER_SPAN
from corecrm.app.telephony.transcript import (
    REPLY_SEPARATOR,
    CallNotFound,
    EmptyTranscriptIsNotDone,
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    TracksDisagreeOnModel,
    place_replies,
    record_transcript,
)

TENANT: Final = uuid.UUID("7e000000-0000-4000-8000-000000000001")
CALL: Final = uuid.UUID("ca110000-0000-4000-8000-000000000002")
CLIENT: Final = uuid.UUID("c1000000-0000-4000-8000-000000000003")
INTERACTION: Final = uuid.UUID("11000000-0000-4000-8000-000000000004")

MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a83",
    quantization="fp32",
    package_version="onnx-asr-0.12.0",
)

SPAN_TABLE: Final = "insert into public.content_span"
REPLY_TABLE: Final = "insert into app.call_reply"
VERSION_TABLE: Final = "insert into app.call_transcript"


def _reply(*, side: str, ts_from: float, ts_to: float, text: str) -> RecognisedReply:
    """Реплика с токенами, РАВНОМЕРНО разложенными по её сегменту.

    Токены собираются из слов самого текста — иначе выравнивание проверяло бы
    выдуманное соответствие, а не то, которым живёт конвейер.
    """
    words = text.split()
    step = (ts_to - ts_from) / max(len(words), 1)
    return RecognisedReply(
        side=side,
        ts_from=ts_from,
        ts_to=ts_to,
        text=text,
        tokens=tuple(
            RecognisedToken(text=word, at=ts_from + step * index)
            for index, word in enumerate(words)
        ),
    )


def _track(
    *, side: str, author: str | None, replies: tuple[RecognisedReply, ...]
) -> RecognisedTrack:
    return RecognisedTrack(side=side, author=author, model=MODEL, replies=replies)


def _long_reply(*, side: str, ts_from: float, ts_to: float, words: int) -> RecognisedReply:
    return _reply(
        side=side,
        ts_from=ts_from,
        ts_to=ts_to,
        text=" ".join(f"слово{index:04d}" for index in range(words)),
    )


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


class _RecordingUoW:
    """Подделка транзакции: пишет вызовы, отвечает заготовленным.

    Три ответа и ровно три: строка звонка (или её отсутствие), наличие прежней
    версии и хвост нумерации фрагментов. Всё остальное — записи, и именно они
    предмет узлов.
    """

    def __init__(
        self,
        *,
        client_id: uuid.UUID | None = CLIENT,
        interaction_id: uuid.UUID | None = INTERACTION,
        call_exists: bool = True,
        previous_version: bool = False,
        ord_tail: int = 0,
    ) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.__client_id = client_id
        self.__interaction_id = interaction_id
        self.__call_exists = call_exists
        self.__previous_version = previous_version
        self.__ord_tail = ord_tail

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if flat.startswith("update app.call set transcript_state"):
            if not self.__call_exists:
                return _Cursor(None)
            return _Cursor(
                (
                    None if self.__client_id is None else str(self.__client_id),
                    None if self.__interaction_id is None else str(self.__interaction_id),
                )
            )
        if "from app.call_transcript" in flat:
            return _Cursor((1,) if self.__previous_version else None)
        if "coalesce(max(ord)" in flat:
            return _Cursor((self.__ord_tail,))
        return _Cursor(None)

    def inserts(self, table: str) -> list[tuple[Any, ...]]:
        return [params for query, params in self.calls if table in query]

    def insert_sql(self, table: str) -> str:
        found = [query for query, _ in self.calls if table in query]
        assert found, f"вставки в {table} не случилось вовсе"
        return found[0]


def _column(sql: str, name: str) -> int:
    """Номер параметра колонки ``name`` в кортеже значений вставки.

    Читается ПО ИМЕНИ, а не по номеру запятой: порядок колонок — деталь
    вставки, и узел, считающий четвёртую запятую, сломался бы от перестановки,
    ничего не сказав о предмете. Форма взята у
    ``tests/boundary/test_span_source_kind.py::placeholder_index``.
    """
    head = sql.split("(", 1)[1].split(")", 1)[0]
    names = [column.strip() for column in head.split(",")]
    values = sql.split("values", 1)[1].strip()
    items = [item.strip() for item in values[1 : values.rindex(")")].split(",")]
    assert len(names) == len(items), (names, items)
    where = names.index(name)
    assert items[where] == "%s", f"колонка {name!r} — литерал {items[where]!r}"
    return sum(1 for item in items[:where] if item == "%s")


async def _record(uow: _RecordingUoW, **kwargs: Any) -> Any:
    defaults: dict[str, Any] = {
        "tenant_id": TENANT,
        "call_uuid": CALL,
        "transcript_state": "done",
    }
    defaults.update(kwargs)
    return await record_transcript(uow, **defaults)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Слияние двух дорожек: лента по времени, перебивание СОХРАНЕНО
# ---------------------------------------------------------------------------
def test_two_tracks_become_one_ribbon_ordered_by_time() -> None:
    """Порядок — по возрастанию ``ts_from``, и он утверждается числами.

    Реплики приходят ДВУМЯ дорожками, каждая упорядочена внутри себя. Лента
    одна, и «старые сверху»: внутри разговора время идёт вперёд, как внутри
    переписки и внутри документа.
    """
    client = _track(
        side="client",
        author="Марина Соколова",
        replies=(
            _reply(side="client", ts_from=0.40, ts_to=3.10, text="Добрый день!"),
            _reply(side="client", ts_from=9.80, ts_to=14.20, text="Приёмку двадцатого не закроем."),
        ),
    )
    internal = _track(
        side="internal",
        author="Пётр Одинцов",
        replies=(_reply(side="internal", ts_from=3.50, ts_to=9.10, text="Здравствуйте, слушаю."),),
    )

    raw, placed = place_replies((client, internal))
    assert [round(reply.ts_from, 2) for reply in placed] == [0.40, 3.50, 9.80]
    assert [reply.side for reply in placed] == ["client", "internal", "client"]
    assert raw.count(REPLY_SEPARATOR) == 2


def test_an_interruption_stays_an_interruption() -> None:
    """Пересекающиеся сегменты НЕ склеиваются и НЕ переставляются.

    Продукт не знает, кто кого перебил, и не собирается знать: две реплики с
    близкими таймкодами — это наблюдение, а любое их слияние было бы догадкой
    о разговоре. Узел утверждает ЧИСЛО реплик (склейка уменьшила бы его) и
    порядок (перестановка изменила бы его).
    """
    client = _track(
        side="client",
        author="Марина Соколова",
        replies=(_reply(side="client", ts_from=12.00, ts_to=19.40, text="Мы уже отгрузили, и"),),
    )
    internal = _track(
        side="internal",
        author="Пётр Одинцов",
        replies=(_reply(side="internal", ts_from=17.90, ts_to=21.00, text="Простите, перебью."),),
    )

    _raw, placed = place_replies((client, internal))
    assert len(placed) == 2, "перекрытие схлопнуто в одну реплику — это догадка о разговоре"
    assert [round(reply.ts_from, 2) for reply in placed] == [12.00, 17.90]
    assert placed[0].ts_to > placed[1].ts_from, (
        "проба построена без перекрытия — она ничего не ловит"
    )


def test_the_separator_is_a_paragraph_break_and_not_a_single_newline() -> None:
    """Разделитель реплик — ПУСТАЯ строка, как ``PAGE_SEPARATOR`` документа.

    Нарезчик режет по пустой строке. Разделитель в один перевод склеил бы
    конец одной реплики с началом следующей в ОДИН фрагмент при любой будущей
    нарезке склейки целиком — и цитата стала бы состоять из слов двух человек.
    """
    assert REPLY_SEPARATOR == "\n\n"


# ---------------------------------------------------------------------------
# 2. Склейка — ПРОСТРАНСТВО КООРДИНАТ
# ---------------------------------------------------------------------------
@given(
    texts=st.lists(
        st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=60),
        min_size=1,
        max_size=8,
    )
)
@settings(max_examples=200, deadline=None)
def test_every_reply_is_found_in_the_glue_by_its_own_coordinates(texts: list[str]) -> None:
    """``raw[char_from:char_to] == text`` — property-узел на двухстах примерах.

    Тот же инвариант, которым живут письмо, сообщение и страница документа.
    Здесь он несущий вдвойне: подсветка цитаты Экрана 32 ставится КООРДИНАТОЙ,
    и поиск по тексту запрещён — в разговоре одинаковых реплик десятки.
    """
    track = _track(
        side="client",
        author=None,
        replies=tuple(
            _reply(side="client", ts_from=float(index), ts_to=float(index) + 0.5, text=text)
            for index, text in enumerate(texts)
        ),
    )
    raw, placed = place_replies((track,))
    for reply in placed:
        assert raw[reply.char_from : reply.char_to] == reply.text


def test_the_coordinates_of_the_second_reply_are_shifted_by_the_separator() -> None:
    """Смещение второй реплики равно длине первой ПЛЮС разделитель.

    Число, а не «больше нуля»: смещение, забывшее разделитель, даёт координаты,
    съехавшие ровно на два символа, — и подсветка попадает в конец предыдущей
    реплики, что на экране выглядит почти правильно.
    """
    track = _track(
        side="client",
        author=None,
        replies=(
            _reply(side="client", ts_from=0.0, ts_to=1.0, text="Добрый день!"),
            _reply(side="client", ts_from=2.0, ts_to=3.0, text="Слушаю вас."),
        ),
    )
    _raw, placed = place_replies((track,))
    assert placed[0].char_from == 0
    assert placed[1].char_from == len("Добрый день!") + len(REPLY_SEPARATOR)


# ---------------------------------------------------------------------------
# 3. Ловушка потолка слов: у второго куска СВОЙ таймкод
# ---------------------------------------------------------------------------
async def test_the_second_piece_of_a_long_monologue_carries_its_own_timecode() -> None:
    """``ts_from`` второго спана СТРОГО больше первого и равен адресу его токена.

    **Проба срывом:** присвоить всем кускам таймкод реплики — узел красный,
    потому что утверждается строгое неравенство, а не «таймкод есть».

    Второе утверждение не выводится из первого: строгое неравенство держится и
    у писателя, который раскладывает куски равномерно по сегменту, ничего не
    зная о токенах. Равенство адресу ПЕРВОГО ТОКЕНА куска — это и есть точность,
    ради которой токенные таймстемпы вообще доносятся до бэкенда.
    """
    monologue = _long_reply(side="client", ts_from=60.0, ts_to=150.0, words=MAX_WORDS_PER_SPAN + 40)
    uow = _RecordingUoW()
    await _record(uow, tracks=(_track(side="client", author="Марина", replies=(monologue,)),))

    sql = uow.insert_sql(SPAN_TABLE)
    at_from = _column(sql, "ts_from")
    written = uow.inserts(SPAN_TABLE)
    assert len(written) == 2, f"монолог дал {len(written)} спанов вместо двух"

    first, second = float(written[0][at_from]), float(written[1][at_from])
    assert second > first, (
        f"второй кусок адресован {second:.3f} с при первом {first:.3f} с — ссылка на "
        f"цитату приведёт к началу монолога, за минуту до неё"
    )

    # Первый токен второго куска — тот, что стоит на его первом слове.
    boundary_word = monologue.text.split()[MAX_WORDS_PER_SPAN]
    expected = next(token.at for token in monologue.tokens if token.text == boundary_word)
    assert second == pytest.approx(expected)


async def test_the_only_piece_of_a_short_reply_is_addressed_by_the_reply_itself() -> None:
    """У реплики, уместившейся в один кусок, адрес — её собственный ``ts_from``.

    Вторая половина правила, и без неё первая читалась бы как «адрес всегда
    берётся у токена»: у реплики без единого токена (распознаватель их потерял)
    адрес всё равно обязан быть, и им остаётся начало сегмента.
    """
    uow = _RecordingUoW()
    reply = RecognisedReply(
        side="client", ts_from=724.082, ts_to=731.5, text="Договор подписан вчера.", tokens=()
    )
    await _record(uow, tracks=(_track(side="client", author=None, replies=(reply,)),))

    sql = uow.insert_sql(SPAN_TABLE)
    written = uow.inserts(SPAN_TABLE)
    assert len(written) == 1
    assert float(written[0][_column(sql, "ts_from")]) == pytest.approx(724.082)
    assert float(written[0][_column(sql, "ts_to")]) == pytest.approx(731.5)


# ---------------------------------------------------------------------------
# 4. Инвариант `done`
# ---------------------------------------------------------------------------
async def test_a_done_transcript_without_a_single_reply_is_refused() -> None:
    """``done`` с нулём реплик невозможен — отказом, а не соглашением.

    ``done`` утверждает, что текст ЕСТЬ. Запись без распознанной речи обязана
    приходить в ``failed`` («речь не распознана»): пустое раскрытие под ``done``
    читается как «они молчали 14 минут», а гейт состояния раскрытия эту дыру не
    ловит — кнопка при ``done`` есть по построению.
    """
    uow = _RecordingUoW()
    with pytest.raises(EmptyTranscriptIsNotDone):
        await _record(uow, tracks=(_track(side="client", author=None, replies=()),))
    assert uow.inserts(VERSION_TABLE) == [], "версия записана несмотря на отказ"


async def test_silence_is_recorded_as_failed_and_keeps_its_version_row() -> None:
    """Вторая половина: та же пустота в ``failed`` записывается и НЕ отказывает.

    Без неё узел выше доказывал бы «пустую расшифровку писать нельзя», а надо
    — «пустую расшифровку нельзя называть ``done``». Строка версии у неё есть:
    попытка распознавания была, и она обязана быть видна.
    """
    uow = _RecordingUoW()
    recorded = await _record(
        uow, tracks=(_track(side="client", author=None, replies=()),), transcript_state="failed"
    )
    assert recorded.replies_written == 0
    assert recorded.spans_written == 0
    assert len(uow.inserts(VERSION_TABLE)) == 1


# ---------------------------------------------------------------------------
# 5. Адрес фрагмента: вид источника и источник
# ---------------------------------------------------------------------------
async def test_the_span_is_addressed_by_the_interaction_of_the_call() -> None:
    """``source_kind='call'``, ``source_id`` — взаимодействие, а не строка звонка.

    Урок ``D-08-08``: фрагмент, записанный с чужим адресом, НЕ падает — он
    просто не резолвится по ``?span=``, и симптом читается как «страница не
    найдена», то есть как поломка совсем в другом месте продукта.
    """
    uow = _RecordingUoW()
    await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author="Марина",
                replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
            ),
        ),
    )
    sql = uow.insert_sql(SPAN_TABLE)
    assert "'call'" in sql, f"вид источника не прибит литералом: {sql}"
    written = uow.inserts(SPAN_TABLE)[0]
    assert uuid.UUID(str(written[_column(sql, "source_id")])) == INTERACTION
    assert uuid.UUID(str(written[_column(sql, "subject_id")])) == CLIENT


async def test_a_call_from_an_unknown_number_gets_replies_and_no_spans() -> None:
    """Звонок без карточки: реплики есть, фрагментов НЕТ, и отказа тоже нет.

    У такого звонка ``interaction_id`` и ``client_id`` пусты (``CLIENT-11``):
    строка истории клиента не заводится, клиент молча не создаётся. Значит
    адресовать фрагмент нечем и приписать его некому — но расшифровка обязана
    существовать, иначе переклассификация звонка потом нашла бы пустоту.
    """
    uow = _RecordingUoW(client_id=None, interaction_id=None)
    recorded = await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author=None,
                replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
            ),
        ),
    )
    assert recorded.replies_written == 1
    assert recorded.spans_written == 0
    assert uow.inserts(SPAN_TABLE) == []
    assert recorded.ord_from is None and recorded.ord_to is None


# ---------------------------------------------------------------------------
# 6. Версия: диапазон, число сторон, признак перепрогона
# ---------------------------------------------------------------------------
async def test_the_version_row_carries_the_range_of_spans_it_wrote() -> None:
    """``ord_from``/``ord_to`` — диапазон ЭТОЙ версии, со сдвигом от хвоста.

    Диапазон и есть тот единственный признак, которым корпусный запрос отличит
    спаны текущей версии от прежних, не получая ``grant update`` на append-only
    ``content_span``. Хвост берётся у базы (``coalesce(max(ord), -1) + 1``), и
    узел проверяет именно сдвиг: версия, записавшая ``0..1`` поверх прежних,
    сделала бы диапазоны пересекающимися, и обе версии попали бы в индекс.
    """
    uow = _RecordingUoW(ord_tail=7)
    recorded = await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author=None,
                replies=(
                    _reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),
                    _reply(side="client", ts_from=3.0, ts_to=4.0, text="Слушаю вас."),
                ),
            ),
        ),
    )
    assert (recorded.ord_from, recorded.ord_to) == (7, 8)

    sql = uow.insert_sql(VERSION_TABLE)
    version = uow.inserts(VERSION_TABLE)[0]
    assert version[_column(sql, "ord_from")] == 7
    assert version[_column(sql, "ord_to")] == 8
    assert version[_column(sql, "sides")] == 1


async def test_the_second_run_marks_itself_redone_and_takes_the_current_flag() -> None:
    """Перепрогон: ``redone`` истинно, и признак текущей снимается с прежней.

    Оба утверждения нужны порознь. Без первого человек не узнает, что
    расшифровка не первая (``P9-16``). Без второго ОБЕ версии остались бы
    текущими — и корпус взял бы текст двух расшифровок разом, отвечая по
    старому и новому сразу, причём ответ выглядел бы исправным.
    """
    uow = _RecordingUoW(previous_version=True)
    recorded = await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author=None,
                replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
            ),
        ),
    )
    assert recorded.redone is True

    superseded = [
        query
        for query, _ in uow.calls
        if query.startswith("update app.call_transcript set is_current")
    ]
    assert superseded, "признак текущей у прежней версии не снят"


async def test_two_tracks_are_counted_as_two_sides() -> None:
    """``sides`` — число ЗАПИСАННЫХ дорожек, а не число сторон в словаре."""
    uow = _RecordingUoW()
    recorded = await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author="Марина",
                replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
            ),
            _track(
                side="internal",
                author="Пётр",
                replies=(_reply(side="internal", ts_from=2.5, ts_to=3.0, text="Слушаю."),),
            ),
        ),
    )
    assert recorded.sides == 2


# ---------------------------------------------------------------------------
# 7. Громкие отказы
# ---------------------------------------------------------------------------
async def test_tracks_recognised_by_different_models_refuse_loudly() -> None:
    """Две дорожки одной подписи — иначе подпись была бы ложью.

    Строка версии несёт ОДНУ подпись на четыре колонки. Дорожки, распознанные
    разными ревизиями весов, дали бы строку, утверждающую про половину реплик
    неправду, — и неправда эта поехала бы на экран 32 как «чем сделано».
    """
    other = RecognisedModel(
        model=MODEL.model,
        model_revision="0000deadbeef",
        quantization=MODEL.quantization,
        package_version=MODEL.package_version,
    )
    uow = _RecordingUoW()
    with pytest.raises(TracksDisagreeOnModel):
        await _record(
            uow,
            tracks=(
                _track(
                    side="client",
                    author=None,
                    replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
                ),
                RecognisedTrack(
                    side="internal",
                    author=None,
                    model=other,
                    replies=(_reply(side="internal", ts_from=2.5, ts_to=3.0, text="Слушаю."),),
                ),
            ),
        )


async def test_a_transcript_of_a_call_that_is_not_there_refuses_loudly() -> None:
    """Строки звонка нет — отказ, а не версия, висящая в воздухе.

    Заявка (``update … returning``) и есть проверка существования: отдельный
    ``select`` перед ней был бы гонкой, которую проходят обе доставки.
    """
    uow = _RecordingUoW(call_exists=False)
    with pytest.raises(CallNotFound):
        await _record(
            uow,
            tracks=(
                _track(
                    side="client",
                    author=None,
                    replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
                ),
            ),
        )
    assert uow.inserts(VERSION_TABLE) == []


async def test_the_state_claim_runs_before_any_write() -> None:
    """Порядок: заявка состояния ПЕРВОЙ, записи после — и это предмет узла.

    Поставь заявку последней — и реплики со спанами были бы уже записаны к
    моменту, когда выяснится, что писать их не следовало. Форма и довод —
    ``documents/intake.py::_CLAIM_PARSE_SQL`` дословно.
    """
    uow = _RecordingUoW()
    await _record(
        uow,
        tracks=(
            _track(
                side="client",
                author=None,
                replies=(_reply(side="client", ts_from=1.0, ts_to=2.0, text="Добрый день!"),),
            ),
        ),
    )
    assert uow.calls[0][0].startswith("update app.call set transcript_state"), uow.calls[0][0]


async def test_the_reply_row_carries_its_side_author_and_coordinates() -> None:
    """Строка реплики несёт сторону, имя, оба таймкода и обе координаты.

    Перечень утверждается целиком: колонка, забытая писателем, не падает — она
    приезжает умолчанием, и раскрытие показывает реплику без имени говорящего
    или с нулевым смещением, то есть с подсветкой в начале расшифровки.
    """
    uow = _RecordingUoW()
    await _record(
        uow,
        tracks=(
            _track(
                side="internal",
                author="Пётр Одинцов",
                replies=(_reply(side="internal", ts_from=4.25, ts_to=9.5, text="Слушаю вас."),),
            ),
        ),
    )
    sql = uow.insert_sql(REPLY_TABLE)
    row = uow.inserts(REPLY_TABLE)[0]
    assert row[_column(sql, "side")] == "internal"
    assert row[_column(sql, "author")] == "Пётр Одинцов"
    assert float(row[_column(sql, "ts_from")]) == pytest.approx(4.25)
    assert float(row[_column(sql, "ts_to")]) == pytest.approx(9.5)
    assert row[_column(sql, "char_from")] == 0
    assert row[_column(sql, "char_to")] == len("Слушаю вас.")
