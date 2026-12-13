"""Нарезка письма на спаны и её несущий инвариант (D-01, D-02, D-03).

**Главное утверждение модуля — одно, и оно property-тест:** чистое тело есть
побайтовый ПРЕФИКС сырого. Из него следует всё остальное, ради чего чанкер
написан именно так: ``char_from``/``char_to`` валидны и в чистом теле, и в сыром,
поэтому вторая копия текста не хранится, ``CLIENT-03`` показывает исходник
целиком, а подсветка по координатам попадает точно. Стоит инварианту перестать
выполняться — и координаты начинают указывать в текст, которого пользователю не
показывают, оставаясь при этом «правильными» по всем остальным проверкам.

Остальные узлы проверяют РЕЗ, а не форму: каждый из пяти видов шума отрезается
на своём входе, и каждый вход выписан отдельно, потому что «режет цитирование»
и «режет подпись» ломаются по разным причинам.

Якорей манифеста здесь нет намеренно: они матчатся на профиле сида, а не на
чистой функции, и их владелец — ``tests/seed/test_active_spans.py``.
"""

from __future__ import annotations

import inspect
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from corecrm.app.chunking import (
    ACTIVE_CHUNKER_VERSION,
    MAX_WORDS_PER_SPAN,
    chunk_record,
    clean_body,
)
from corecrm.domain.spans import span_id
from corecrm.seed.profiles import CHUNKER_VERSION as SEED_CHUNKER_VERSION

CHUNKING_SOURCE = Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "chunking.py"

SOURCE_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
WHEN = datetime(2025, 3, 12, 14, 23, tzinfo=UTC)

#: Полезная часть письма: два абзаца, которые обязаны пережить любую очистку.
KEPT = "Добрый день! Подтверждаем срок поставки.\n\nЖдём подтверждения с вашей стороны."


def _cut(tail: str) -> str:
    """Сырое тело: та же полезная часть плюс хвост, который обязан отрезаться."""
    return f"{KEPT}\n\n{tail}"


# ---------------------------------------------------------------------------
# Несущий инвариант
# ---------------------------------------------------------------------------


@given(raw=st.text(max_size=400))
@settings(max_examples=200, deadline=None)
def test_the_clean_body_is_always_a_prefix_of_the_raw_one(raw: str) -> None:
    """``raw.startswith(clean_body(raw))`` — свойство, а не защитная проверка.

    Именно из него следует, что координаты фрагмента валидны в обоих телах и
    что второй копии текста не существует. Реализация, склеивающая строки в
    другом порядке (или нормализующая пробелы «заодно»), даёт правильный на вид
    текст и неправильные координаты — то есть ссылку, ведущую не туда, при всех
    зелёных проверках содержания.
    """
    assert raw.startswith(clean_body(raw))


@given(raw=st.text(max_size=400))
@settings(max_examples=200, deadline=None)
def test_the_clean_body_never_ends_with_blank_space(raw: str) -> None:
    """Хвостовые пробелы срезаются — и это единственная вольность очистки."""
    cleaned = clean_body(raw)
    assert cleaned == cleaned.rstrip()


# ---------------------------------------------------------------------------
# Пять видов шума: каждый на своём входе
# ---------------------------------------------------------------------------


def test_a_bare_quote_block_without_an_intro_line_is_cut() -> None:
    """Голый блок ``> …`` без вводной строки — ровно то, что кладёт сид.

    Библиотечная очистка тредов на этом входе возвращает письмо целиком: без
    вводной строки ей не за что зацепиться. Поэтому правило выписано своим.
    """
    raw = _cut("> Ранее мы обсуждали объём работ.\n> Стоимость осталась прежней.")
    assert clean_body(raw) == KEPT


def test_the_russian_outlook_separator_is_cut() -> None:
    """``-----Исходное сообщение-----`` режется наравне с английским вариантом."""
    raw = _cut("-----Исходное сообщение-----\nОт: Иван\nТема: Сроки")
    assert clean_body(raw) == KEPT

    spaced = _cut("----- Original Message -----\nFrom: Ivan")
    assert clean_body(spaced) == KEPT


def test_a_signature_and_its_disclaimer_are_cut() -> None:
    """Подпись ``--`` уносит с собой и дисклеймер, стоящий под ней.

    Вход выписан ровно той формы, какую порождает генератор сида: разделитель
    подписи, обращение, должность, телефон и юридическая приписка.
    """
    raw = _cut(
        "--\nС уважением,\nИван Петров\nруководитель проекта\nотдел развития\n"
        "тел. +7 495 000-00-00\n"
        "Данное сообщение и любые вложения к нему предназначены исключительно "
        "для адресата и могут содержать конфиденциальные сведения."
    )
    assert clean_body(raw) == KEPT


def test_a_standalone_disclaimer_without_a_signature_is_cut() -> None:
    """Дисклеймер без разделителя подписи — отдельный вход, отдельное правило."""
    raw = _cut(
        "Данное сообщение и любые вложения к нему предназначены исключительно "
        "для адресата и могут содержать конфиденциальные сведения."
    )
    assert clean_body(raw) == KEPT


def test_a_sign_off_line_without_the_dash_separator_is_cut() -> None:
    """``С уважением,`` без ``--`` над ним: разделитель ставят не все клиенты."""
    raw = _cut("С уважением, Иван Петров\nруководитель проекта")
    assert clean_body(raw) == KEPT


def test_a_gmail_style_attribution_line_with_its_quote_is_cut() -> None:
    """Вводная строка цитирования плюс сам тред."""
    raw = _cut(
        "12 марта 2025 г., 14:23 Иван <i@x.ru> написал(а):\n> Ранее мы обсуждали объём работ."
    )
    assert clean_body(raw) == KEPT


def test_an_outlook_header_block_is_cut() -> None:
    """Горизонтальная линейка Outlook и блок заголовков под ней."""
    raw = _cut("________________________________\nОт: Иван\nОтправлено: 12 марта")
    assert clean_body(raw) == KEPT


def test_a_forwarded_message_marker_is_cut() -> None:
    """``---------- Пересылаемое сообщение ----------``."""
    raw = _cut("---------- Пересылаемое сообщение ----------\nОт: Иван")
    assert clean_body(raw) == KEPT


def test_a_body_without_noise_survives_byte_for_byte() -> None:
    """Обратная половина: очистка, режущая всё, была бы зелёной на всех входах."""
    assert clean_body(KEPT) == KEPT


# ---------------------------------------------------------------------------
# Нарезка: потолок слов, координаты, augmentation
# ---------------------------------------------------------------------------


def test_a_paragraph_longer_than_the_ceiling_becomes_several_spans() -> None:
    """Абзац длиннее потолка режется на спаны со своими ``ord`` (Pitfall 4).

    Движок молча роняет ``quote`` в ``None``, если документ породил больше
    одного окна, — то есть человеку показалась бы augmented-строка вместо
    цитаты. Потолок стоит на стороне чанкера именно поэтому.
    """
    long_paragraph = " ".join(f"слово{index}" for index in range(MAX_WORDS_PER_SPAN * 2 + 5))
    spans = chunk_record(source_id=SOURCE_ID, raw_body=long_paragraph, occurred_at=WHEN)

    assert len(spans) == 3, [span.ord for span in spans]
    assert [span.ord for span in spans] == [0, 1, 2]
    for span in spans:
        assert len(span.quote.split()) <= MAX_WORDS_PER_SPAN, len(span.quote.split())
    # Ни одного потерянного слова: куски покрывают абзац целиком и по порядку.
    assert " ".join(span.quote for span in spans) == long_paragraph


def test_each_paragraph_of_the_clean_body_becomes_its_own_span() -> None:
    raw = _cut("> цитата треда")
    spans = chunk_record(source_id=SOURCE_ID, raw_body=raw, occurred_at=WHEN)

    assert [span.ord for span in spans] == [0, 1]
    assert spans[0].quote == "Добрый день! Подтверждаем срок поставки."
    assert spans[1].quote == "Ждём подтверждения с вашей стороны."


def test_bounds_cut_the_raw_body_back_to_the_quote() -> None:
    """Координаты работают по СЫРОМУ телу — прямое следствие инварианта префикса."""
    raw = _cut("--\nС уважением,\nИван")
    for span in chunk_record(source_id=SOURCE_ID, raw_body=raw, occurred_at=WHEN):
        assert raw[span.char_from : span.char_to] == span.quote


def test_a_span_carries_the_paragraph_verbatim_and_an_augmented_text() -> None:
    """``quote`` — абзац дословно, ``text`` — augmentation плюс тот же абзац (D-03).

    Дата человеческая, а не ISO: BM25 с русской стеммизацией матчит слова, и
    якорь «что обещали год назад» — это ровно матч по дате словами.
    """
    spans = chunk_record(
        source_id=SOURCE_ID,
        raw_body=KEPT,
        occurred_at=WHEN,
        subject="Сроки поставки",
        sender="Иван Петров",
        direction="in",
    )
    first = spans[0]

    assert first.quote == "Добрый день! Подтверждаем срок поставки."
    assert first.text.endswith(first.quote)
    assert first.text.startswith("Сроки поставки · 12 марта 2025 года · Иван Петров · входящее")
    assert "\n" not in first.text, "перенос в augmentation ломает подстрочный матч эталона"


def test_a_note_without_subject_or_sender_gets_a_date_only_augmentation() -> None:
    """Пустые части augmentation не превращаются в пустые разделители."""
    spans = chunk_record(source_id=SOURCE_ID, raw_body=KEPT, occurred_at=WHEN)

    assert spans[0].text == f"12 марта 2025 года · {spans[0].quote}"
    assert "··" not in spans[0].text


def test_the_augmentation_never_names_the_client() -> None:
    """Название клиента не добавляется — и проверяется это ПОДПИСЬЮ функции.

    Внутри store одного клиента его имя есть в каждом чанке, то есть различающей
    силы у него ноль; плюс риск `PLAT-05`, если этот текст однажды утечёт в
    промпт-префикс. Проверять отсутствие подстроки было бы вакуумно: строку не
    передали — она и не появилась. Здесь утверждается, что передать её НЕКУДА.
    """
    assert set(inspect.signature(chunk_record).parameters) == {
        "source_id",
        "raw_body",
        "occurred_at",
        "subject",
        "sender",
        "direction",
    }


def test_an_empty_body_produces_no_spans() -> None:
    """Пустое и пробельное тело — ноль спанов, а не один пустой."""
    assert chunk_record(source_id=SOURCE_ID, raw_body="", occurred_at=WHEN) == ()
    assert chunk_record(source_id=SOURCE_ID, raw_body="   \n\n  ", occurred_at=WHEN) == ()
    assert chunk_record(source_id=SOURCE_ID, raw_body="> только цитата", occurred_at=WHEN) == ()


# ---------------------------------------------------------------------------
# Ключ фрагмента и версия нарезки
# ---------------------------------------------------------------------------


def test_the_span_id_comes_only_from_the_frozen_function() -> None:
    """``id`` считается ровно ``domain.spans.span_id`` и ничем иным (ASK-04)."""
    spans = chunk_record(source_id=SOURCE_ID, raw_body=KEPT, occurred_at=WHEN)
    for span in spans:
        assert span.id == span_id(SOURCE_ID, span.ord, ACTIVE_CHUNKER_VERSION)
        assert span.chunker_version == ACTIVE_CHUNKER_VERSION


def test_the_active_version_differs_from_the_seed_one() -> None:
    """D-11 / Pitfall 14: совпадение версий собрало бы store по шуму сида.

    Сид режет КАЖДЫЙ абзац сырого тела — включая подпись и цитируемый тред — и
    помечает результат своей версией. Индексатор читает строго активную версию,
    и равенство двух строк означало бы, что он читает обе.
    """
    assert ACTIVE_CHUNKER_VERSION != SEED_CHUNKER_VERSION


def test_the_module_never_names_the_seed_version() -> None:
    """Версия сида не упоминается в чанкере даже комментарием.

    Упомянутая строка однажды становится значением: ``grep`` по ней — самый
    дешёвый способ убедиться, что второго объявления не завелось.
    """
    source = CHUNKING_SOURCE.read_text("utf-8")
    assert SEED_CHUNKER_VERSION not in source


def test_the_ceiling_is_declared_with_a_margin_under_the_measured_window() -> None:
    """Потолок объявлен ЧИСЛОМ с запасом, а не назначен наугад.

    Замер движка: при шаге окна в 480 слов документ на 481 слово порождает два
    окна и ``quote`` обнуляется у обоих. Augmentation едет в тот же текст,
    поэтому потолок обязан оставлять запас под неё, а не упираться в границу.
    """
    assert 0 < MAX_WORDS_PER_SPAN <= 440


def test_the_chunker_imports_no_infrastructure_and_no_seed() -> None:
    """Контракты 2 и 4 import-linter — утверждением, а не только линтером.

    ``corecrm.api`` → ``corecrm.app.chunking`` → ``corecrm.seed`` был бы
    транзитивным путём из процесса, слушающего сеть, в загрузчик сида, который
    гасит триггеры аудита (``T-01-10-02``).
    """
    source = CHUNKING_SOURCE.read_text("utf-8")
    imports = re.findall(r"^(?:from|import)\s+([\w.]+)", source, re.MULTILINE)
    for module in imports:
        assert not module.startswith("corecrm.seed"), module
        assert module.split(".")[0] not in {"psycopg", "fastapi", "httpx", "llama_cpp"}, module
