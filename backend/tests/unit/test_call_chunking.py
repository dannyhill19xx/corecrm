"""Звонковый вход нарезчика: реплика не обрывается на «с уважением».

**Нарезчик ОДИН, и это проверяет чужой узел** (``test_chunker_version_agreement``,
``D-11`` фазы 2). Здесь предмет другой: у одного нарезчика появился ТРЕТИЙ вход,
и отличие его от второго ровно одно — предмет, которому почтовая очистка
враждебна, у звонка другой.

ПОЧЕМУ ОЧИСТКА РЕПЛИКЕ ВРАЖДЕБНА
--------------------------------

``clean_body`` возвращает ПРЕФИКС сырого тела, оборванный на первой
строке-маркере шума. Для письма это верно. Для живой речи «с уважением» —
не начало подписи, а слова внутри фразы: «мы к вам с уважением, но сроки
сорваны». Расшифровка — один абзац без переводов строк, поэтому маркер,
якорящийся началом строки, совпадает с началом ВСЕЙ реплики: пропусти её через
``chunk_record`` — и спанов не останется ВОВСЕ, без исключения и без признака.

Фаза 8 предъявляла ту же ловушку на странице договора (Ловушка 6 плана
``08-04``), и цена у неё здесь выше: у документа терялся хвост страницы, у
звонка теряется весь разговор.

ЧТО ЭТОТ ФАЙЛ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается ФОРМА нарезки одной реплики: сигнатура, ключи, координаты,
префикс и поведение на потолке слов. **Не** доказывается ничего про запись:
смещения (``ord_base``/``char_base``), склейка двух дорожек и временной адрес
куска живут у ПИСАТЕЛЯ (``app/telephony/transcript.py``) и проверяются
``tests/unit/test_transcript_invariants.py``. Разделение дословно то же, что у
документа, и по тому же доводу: узел, проверяющий нарезчик вместе с писателем,
зеленел бы от любого из них.
"""

from __future__ import annotations

import inspect
import uuid
from typing import Final

import pytest

from corecrm.app.chunking import (
    ACTIVE_CHUNKER_VERSION,
    MAX_WORDS_PER_SPAN,
    chunk_call_reply,
    chunk_document_page,
    chunk_record,
)
from corecrm.domain.spans import span_id

SOURCE: Final = uuid.UUID("ca110000-0000-4000-8000-000000000001")

#: Реплика, в СЕРЕДИНЕ которой стоит прощание. Слова живые: в разговоре «с
#: уважением» — это оборот, а не разделитель подписи, и стоять он может где
#: угодно, включая самое начало.
POLITE_REPLY: Final = (
    "С уважением к вашим срокам, но приёмку двадцатого мы не закроем: "
    "акт подпишем только после повторного замера."
)

#: Слово, которое обязано пережить нарезку. Стоит ПОСЛЕ маркера, поэтому
#: почтовый вход его теряет.
WORD_AFTER_THE_MARKER: Final = "замера"


def _long_reply(words: int) -> str:
    """Монолог заданной длины. Слова РАЗНЫЕ — иначе склейку не с чем сверить."""
    return " ".join(f"слово{index:04d}" for index in range(words))


# ---------------------------------------------------------------------------
# 1. Сигнатура: смещений вход не принимает
# ---------------------------------------------------------------------------
def test_the_third_input_takes_no_offset_arguments() -> None:
    """Список параметров РАВЕН объявленному — и смещений в нём нет.

    Именно эту редакцию однажды уже ловили: первая версия
    ``chunk_document_page`` несла ``ord_base`` аргументом, и узел
    ``test_messenger_spans.py::test_the_reply_offset_lives_only_in_the_writers``
    покрасил её. Смещение, переехавшее в нарезчик, трогает замороженную
    окрестность ``span_id`` ради удобства единственного вызывающего.

    Утверждается РАВЕНСТВО списка, а не отсутствие двух имён: «нет ``ord_base``»
    зелено и у входа, который назвал то же смещение ``base`` или ``offset``.
    """
    parameters = inspect.signature(chunk_call_reply).parameters
    assert list(parameters) == ["source_id", "text", "side", "speaker"], list(parameters)
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY for parameter in parameters.values()
    ), "аргументы вызываются по имени: позиционный вызов путает side со speaker молча"


def test_the_frozen_key_formula_is_the_one_the_third_input_uses() -> None:
    """``span_id`` считается ТОЙ ЖЕ функцией от ``(source_id, ord, version)``.

    Ожидание считается вызовом :func:`span_id`, а не написано литералом:
    литерал совпадал бы сам с собой и пережил бы смену namespace.
    """
    spans = chunk_call_reply(source_id=SOURCE, text=POLITE_REPLY, side="client", speaker=None)
    assert spans, "реплика не дала ни одного фрагмента — сверять нечего"
    for span in spans:
        assert span.id == span_id(SOURCE, span.ord, ACTIVE_CHUNKER_VERSION)
        assert span.chunker_version == ACTIVE_CHUNKER_VERSION


# ---------------------------------------------------------------------------
# 2. Очистка почты реплике враждебна — ОБЕ половины
# ---------------------------------------------------------------------------
def test_a_polite_phrase_in_the_middle_of_speech_does_not_end_the_reply() -> None:
    """Реплика с «с уважением» доезжает до конца — до последнего слова."""
    spans = chunk_call_reply(source_id=SOURCE, text=POLITE_REPLY, side="client", speaker=None)
    glued = " ".join(span.quote for span in spans)
    assert WORD_AFTER_THE_MARKER in glued, (
        f"текст оборвался на маркере почтовой очистки: {glued!r}. Это не потеря "
        f"хвоста — расшифровка идёт одним абзацем, и маркер в начале строки "
        f"съедает ВЕСЬ разговор"
    )


def test_the_mail_input_loses_the_same_reply_entirely() -> None:
    """Вторая половина: ``chunk_record`` на том же тексте теряет его ЦЕЛИКОМ.

    Без неё первый узел зелен и у входа, который маркеров просто не видит, —
    то есть доказывал бы не то. Здесь предъявляется цена: почтовый вход отдаёт
    ПУСТОЙ кортеж, потому что прощание стоит в первой же строке.
    """
    from datetime import UTC, datetime

    lost = chunk_record(
        source_id=SOURCE, raw_body=POLITE_REPLY, occurred_at=datetime(2026, 9, 20, tzinfo=UTC)
    )
    assert lost == (), (
        f"почтовый вход вернул {len(lost)} фрагментов — значит очистка реплике "
        f"безразлична, и отдельный вход не нужен"
    )


# ---------------------------------------------------------------------------
# 3. Потолок слов: несколько спанов, склейка без потерь
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("words", "pieces"),
    [(MAX_WORDS_PER_SPAN, 1), (MAX_WORDS_PER_SPAN + 1, 2), (MAX_WORDS_PER_SPAN * 2 + 3, 3)],
)
def test_a_monologue_longer_than_the_ceiling_becomes_several_spans(words: int, pieces: int) -> None:
    """Число кусков — ЧИСЛО, а не «больше одного».

    «Кусков стало много» зелено и у нарезчика, который режет по одному слову.
    Потолок — ``MAX_WORDS_PER_SPAN``, и деление обязано быть именно по нему.
    """
    spans = chunk_call_reply(
        source_id=SOURCE, text=_long_reply(words), side="internal", speaker="Пётр Одинцов"
    )
    assert len(spans) == pieces, [span.quote.split()[:1] for span in spans]


def test_the_pieces_of_a_long_monologue_glue_back_without_a_single_word_lost() -> None:
    """Склейка цитат СЛОВО В СЛОВО равна исходной реплике.

    Утверждается равенство ТЕКСТА, а не числа слов: перестановка кусков даёт
    то же число и другой разговор.
    """
    text = _long_reply(MAX_WORDS_PER_SPAN * 2 + 17)
    spans = chunk_call_reply(source_id=SOURCE, text=text, side="client", speaker="Марина Соколова")
    assert " ".join(span.quote for span in spans) == text


def test_the_coordinates_of_every_piece_point_at_its_own_text() -> None:
    """``text[char_from:char_to] == quote`` — для каждого куска.

    Это тот же инвариант, которым живут письмо и страница документа: цитата
    ищется КООРДИНАТОЙ, а не поиском по тексту. В разговоре «Да» и «Хорошо»
    повторяются десятками, и подсветка по совпадению подсветила бы первое.
    """
    text = _long_reply(MAX_WORDS_PER_SPAN + 40)
    for span in chunk_call_reply(source_id=SOURCE, text=text, side="client", speaker=None):
        assert text[span.char_from : span.char_to] == span.quote


# ---------------------------------------------------------------------------
# 4. Префикс: сторона едет СЛОВОМ, а не ключом
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("side", "word"), [("client", "клиент"), ("internal", "сотрудник")])
def test_the_side_reaches_the_index_as_a_russian_word(side: str, word: str) -> None:
    """В индекс едет слово, а не ключ ``client``/``internal``.

    Довод дословно тот же, которым ``_DIRECTION_WORDS`` переводит направление
    письма: augmentation читает BM25 с русской стеммизацией, а не человек.
    Английский ключ для стеммера — шум, и две стороны разговора без перевода
    неразличимы.
    """
    spans = chunk_call_reply(source_id=SOURCE, text=POLITE_REPLY, side=side, speaker=None)
    assert spans
    assert word in spans[0].text
    assert side not in spans[0].text, (
        f"ключ {side!r} доехал до индекса значением: стеммер прочитает его шумом"
    )


def test_the_speaker_reaches_the_index_and_the_quote_stays_clean() -> None:
    """Имя говорящего есть в ``text`` и его НЕТ в ``quote``.

    Разделение полей несущее: человеку показывается реплика ДОСЛОВНО, ищется
    augmented-текст. Склей их — и человек прочитал бы заголовочную часть
    вместо того, что сказал собеседник.
    """
    spans = chunk_call_reply(
        source_id=SOURCE, text=POLITE_REPLY, side="client", speaker="Марина Соколова"
    )
    assert spans
    assert "Марина Соколова" in spans[0].text
    assert "Марина Соколова" not in spans[0].quote


def test_an_unknown_side_degenerates_to_nothing_instead_of_leaking_its_key() -> None:
    """Сторона вне словаря даёт ПУСТУЮ часть префикса, а не ключ в индексе.

    Словарь сторон закрыт CHECK'ом ревизии ``0031``, и вторым домом он здесь не
    становится: перевод — это словарь ИНДЕКСА, и неизвестный ключ в нём
    вырождается, как вырождается неизвестное направление у письма.
    """
    spans = chunk_call_reply(source_id=SOURCE, text=POLITE_REPLY, side="unknown", speaker=None)
    assert spans
    assert "unknown" not in spans[0].text


# ---------------------------------------------------------------------------
# 5. Границы
# ---------------------------------------------------------------------------
def test_an_empty_reply_gives_no_span_at_all() -> None:
    """Пустая реплика — пустой кортеж, а не один пустой спан.

    Спан без содержания занимает место в top-k и не несёт ничего.
    """
    assert chunk_call_reply(source_id=SOURCE, text="   ", side="client", speaker=None) == ()


def test_the_three_inputs_of_one_chunker_live_in_one_module() -> None:
    """Три входа — ОДИН модуль и один ``ACTIVE_CHUNKER_VERSION``.

    Утверждение структурное: второй нарезчик физически не появился. Согласие
    версии с воркером стережёт ``test_chunker_version_agreement.py``, здесь —
    только то, что входов три и живут они вместе.
    """
    assert {
        chunk_record.__module__,
        chunk_document_page.__module__,
        chunk_call_reply.__module__,
    } == {"corecrm.app.chunking"}
