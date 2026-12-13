"""Документный вход нарезчика: договор не обрывается на «С уважением».

**Нарезчик ОДИН, и это проверяет чужой узел** (``test_chunker_version_agreement``,
``D-11`` фазы 2). Здесь предмет другой: у одного нарезчика появился ВТОРОЙ вход,
и различие между входами ровно одно — почтовая очистка.

ПОЧЕМУ ОЧИСТКА ДОКУМЕНТУ ВРАЖДЕБНА
-----------------------------------

``clean_body`` возвращает ПРЕФИКС сырого тела, оборванный на первой строке-
маркере шума. Для письма это верно: «С уважением» и ``--`` там начинают
подпись, и всё после них — не письмо. Для договора оба маркера суть НОРМА
ЖАНРА: «С уважением» стоит перед подписями сторон в середине документа, а
``--`` служит разделителем. Пропусти страницу договора через ``chunk_record`` —
и всё, что стоит после этой строки, исчезнет из индекса: без исключения, без
пустого результата, без единого признака.

**Узел утверждает ОБЕ половины.** Что документный вход спаны после маркера
даёт, и что ``chunk_record`` на том же входе их теряет. Первой половины мало:
она зелена и у входа, который просто не видит маркеров, — то есть доказывала
бы не то.

ПОТОЛОК ОКНА (Ловушка 5)
------------------------

Самый длинный спан документного корпуса плюс его префикс обязаны уложиться в
``MAX_DOC_WORDS = 512`` воркера. Превышение не теряет один документ — оно роняет
сборку индекса ВСЕГО клиента ``ValueError``'ом, то есть ASK перестаёт отвечать
по переписке из-за одного договора.

Корпус берётся из ЗОЛОТОГО НАБОРА, а не собирается здесь: набор, придуманный
узлом, меряет составителя.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.chunking import (
    ACTIVE_CHUNKER_VERSION,
    MAX_DOCUMENT_PREFIX_WORDS,
    MAX_WORDS_PER_SPAN,
    chunk_document_page,
    chunk_record,
)
from corecrm.domain.spans import span_id

#: Потолок окна эмбеддера, объявленный воркером
#: (``corecrm_worker.stores.MAX_DOC_WORDS = CHUNK_TOKENS - OVERLAP``). Читается
#: ТЕКСТОМ из чужого дерева — два пакета не ставятся в одно окружение
#: (``D-16``), — и читается ПО ФОРМУЛЕ, а не по литералу: числа там нет вовсе.
WORKER_STORES: Final = (
    Path(__file__).resolve().parents[3] / "worker" / "src" / "corecrm_worker" / "stores.py"
)

SOURCE: Final = uuid.UUID("d0c00000-0000-4000-8000-000000000001")

#: Страница договора, где «С уважением» стоит в СЕРЕДИНЕ — перед подписями
#: сторон, как в любом договоре. После неё стоят реквизиты, то есть ровно то,
#: ради чего договор и загружают.
CONTRACT_PAGE: Final = """4.3. Приёмка выполненных работ производится в течение
десяти рабочих дней с момента получения уведомления.

С уважением, стороны подтверждают достигнутые договорённости.

5. РЕКВИЗИТЫ СТОРОН

ИНН 7736207543, КПП 773601001, расчётный счёт 40702810400000001234.

Общая сумма договора составляет 1 250 000 (один миллион двести пятьдесят
тысяч) рублей, включая НДС 20 %."""


def worker_window_ceiling() -> int:
    """``MAX_DOC_WORDS`` воркера, вычисленный из ЕГО объявлений.

    Числа ``512`` в исходнике воркера нет: там ``CHUNK_TOKENS - OVERLAP``.
    Узел, сверяющий литерал, покраснел бы от переписывания формулы и промолчал
    бы о смене значения — то есть проверял бы написание.
    """
    source = WORKER_STORES.read_text("utf-8")
    numbers: dict[str, int] = {}
    for line in source.splitlines():
        for name in ("CHUNK_TOKENS", "OVERLAP"):
            prefix = f"{name}: Final = "
            if line.startswith(prefix):
                numbers[name] = int(line[len(prefix) :].strip())
    assert set(numbers) == {"CHUNK_TOKENS", "OVERLAP"}, (
        f"воркер перестал объявлять размер окна литералами: найдено {sorted(numbers)}"
    )
    return numbers["CHUNK_TOKENS"] - numbers["OVERLAP"]


def golden_pages() -> list[tuple[str, int, str]]:
    """Страницы золотого набора, разобранные движковым путём.

    ``(имя файла, номер страницы, текст)``. Импорт движка ленивый и через
    ПАКЕТ ВОРКЕРА невозможен — в окружении бэкенда его нет, — поэтому берётся
    РАЗМЕТКА набора: её текст и есть то, что обязан отдать исправный разбор.
    """
    import tomllib

    root = Path(__file__).resolve().parents[1] / "eval" / "golden_pages"
    manifest = tomllib.loads((root / "manifest.toml").read_text("utf-8"))
    pages: list[tuple[str, int, str]] = []
    for entry in manifest["page"]:
        markup = tomllib.loads((root / entry["markup"]).read_text("utf-8"))
        text = str(markup.get("text", ""))
        if text.strip():
            pages.append((Path(entry["file"]).name, int(entry["page"]), text))
    return pages


# ---------------------------------------------------------------------------
# Ловушка 6: договор не обрывается на «С уважением»
# ---------------------------------------------------------------------------


def test_the_document_input_keeps_what_stands_after_a_sign_off_and_chunk_record_does_not() -> None:
    """Обе половины разом: документный вход держит, почтовый теряет.

    Числа обеих половин уезжают в SUMMARY: «спанов больше нуля» — половина
    утверждения, вторая половина — «на том же входе почтовый вход даёт ноль».
    """
    marker = "5. РЕКВИЗИТЫ СТОРОН"
    assert marker in CONTRACT_PAGE, "фикстура потеряла собственный предмет"

    document = chunk_document_page(
        source_id=SOURCE, page=1, text=CONTRACT_PAGE, filename="договор-поставки.pdf"
    )
    after_document = [span for span in document if span.char_from > CONTRACT_PAGE.index(marker)]
    assert after_document, (
        "документный вход потерял всё, что стоит после «С уважением»: реквизиты "
        "и сумма договора в индекс не попали"
    )

    postal = chunk_record(
        source_id=SOURCE,
        raw_body=CONTRACT_PAGE,
        occurred_at=__import__("datetime").datetime(2026, 4, 30, tzinfo=__import__("datetime").UTC),
    )
    after_postal = [span for span in postal if span.char_from > CONTRACT_PAGE.index(marker)]
    assert after_postal == [], (
        f"почтовый вход внезапно СОХРАНИЛ хвост страницы ({len(after_postal)} спанов) — "
        f"значит узел доказывает не то: очистка либо перестала резать, либо "
        f"маркер перестал быть маркером"
    )

    # Сумма договора — то, ради чего документ и загружают (AGENT-22).
    assert any("1 250 000" in span.quote for span in document)
    assert not any("1 250 000" in span.quote for span in postal)


def test_the_document_input_keeps_the_span_invariant() -> None:
    """``raw[char_from:char_to] == quote`` — инвариант, на котором стоит ссылка.

    Он под property-тестом у почтового входа; документный вход обязан его не
    тронуть, иначе подсветка цитаты попадёт мимо при всех зелёных проверках
    содержания.
    """
    for page_text in (CONTRACT_PAGE, *(text for _f, _p, text in golden_pages()[:10])):
        for span in chunk_document_page(
            source_id=SOURCE, page=3, text=page_text, filename="контракт.pdf"
        ):
            assert page_text[span.char_from : span.char_to] == span.quote


def test_the_document_input_numbers_spans_from_zero_and_derives_their_keys() -> None:
    """Ключ спана считается ТОЙ ЖЕ замороженной функцией, что у письма.

    Второй способ считать ``span_id`` означал бы, что ссылка на цитату
    документа разрешается не так, как ссылка на цитату письма, — и разошлись
    бы они на первой переиндексации.
    """
    spans = chunk_document_page(
        source_id=SOURCE, page=7, text=CONTRACT_PAGE, filename="договор.pdf"
    )
    assert [span.ord for span in spans] == list(range(len(spans)))
    assert all(span.chunker_version == ACTIVE_CHUNKER_VERSION for span in spans)
    assert [span.id for span in spans] == [
        span_id(SOURCE, index, ACTIVE_CHUNKER_VERSION) for index in range(len(spans))
    ]


def test_an_empty_page_gives_no_spans_at_all() -> None:
    """«Текста нет» и «текст пуст» — разные факты, и второй в индексе не нужен.

    Спан без содержания занимает место в top-k и вытесняет из окна фрагмент, у
    которого содержание есть.
    """
    assert chunk_document_page(source_id=SOURCE, page=1, text="", filename="пусто.pdf") == ()
    assert chunk_document_page(source_id=SOURCE, page=1, text="   \n\n  ", filename="п.pdf") == ()


# ---------------------------------------------------------------------------
# Ловушка 5: потолок окна эмбеддера
# ---------------------------------------------------------------------------


def test_the_longest_document_span_plus_its_prefix_fits_the_window_of_the_worker() -> None:
    """Самый длинный спан корпуса против ``MAX_DOC_WORDS``, запас — ЧИСЛОМ.

    Превышение не теряет один документ: движок роняет ``quote`` в ``None`` у
    ОБОИХ окон, а сборка store клиента отказывает ``ValueError``'ом — то есть
    ASK перестаёт отвечать по ПЕРЕПИСКЕ из-за одного договора.
    """
    ceiling = worker_window_ceiling()
    pages = golden_pages()
    assert pages, "золотой набор не дал ни одной страницы с текстом"

    longest = 0
    where = ""
    for name, page, text in pages:
        for span in chunk_document_page(source_id=SOURCE, page=page, text=text, filename=name):
            words = len(span.text.split())
            if words > longest:
                longest, where = words, f"{name} стр. {page}"

    assert longest > 0, "корпус не дал ни одного спана"
    assert longest < ceiling, (
        f"самый длинный спан документного корпуса — {longest} слов ({where}) при "
        f"потолке окна {ceiling}: уменьшать надо документную augmentation, а НЕ "
        f"потолок воркера — он есть размер окна эмбеддера"
    )
    print(f"\nсамый длинный спан документного корпуса: {longest} слов, запас {ceiling - longest}")


def test_the_ceiling_holds_for_a_span_at_its_own_limit_too() -> None:
    """Худший случай ПОСТРОЕН, а не выбран из набора.

    Золотой набор синтетический и страницы в нём короткие: узел, меряющий
    только его, зелен и у входа, который потолок не соблюдает вовсе. Здесь
    подаётся страница, заведомо порождающая спан ПОЛНОЙ длины, и длинное имя
    файла — то есть оба слагаемых на своих максимумах.
    """
    ceiling = worker_window_ceiling()
    page = " ".join(f"пункт{index}" for index in range(MAX_WORDS_PER_SPAN * 2 + 7))
    name = ("договор-" * 40) + ".pdf"

    spans = chunk_document_page(source_id=SOURCE, page=999, text=page, filename=name)
    assert spans, "страница на два окна не дала ни одного спана"
    worst = max(len(span.text.split()) for span in spans)
    assert worst <= MAX_WORDS_PER_SPAN + MAX_DOCUMENT_PREFIX_WORDS, (
        f"префикс не урезан: {worst} слов при потолке "
        f"{MAX_WORDS_PER_SPAN} + {MAX_DOCUMENT_PREFIX_WORDS}"
    )
    assert worst < ceiling, f"худший случай {worst} слов против окна {ceiling}"


def test_the_prefix_budget_is_the_difference_and_not_a_taste() -> None:
    """Бюджет префикса объявлен числом и проверяется арифметикой.

    ``MAX_WORDS_PER_SPAN + MAX_DOCUMENT_PREFIX_WORDS`` обязаны уложиться в окно
    воркера с запасом: равенство означало бы, что любая правка любого из трёх
    чисел роняет сборку индекса клиента.
    """
    ceiling = worker_window_ceiling()
    assert MAX_WORDS_PER_SPAN + MAX_DOCUMENT_PREFIX_WORDS < ceiling
    assert MAX_DOCUMENT_PREFIX_WORDS > 0


# ---------------------------------------------------------------------------
# Префикс: чем документный отличается от почтового
# ---------------------------------------------------------------------------


def test_the_prefix_carries_the_file_name_and_the_page_number() -> None:
    """Оба слагаемых различающие, и оба нужны.

    Имя файла различает ДОКУМЕНТЫ одного клиента (внутри store клиента их
    много), номер страницы — страницы одного документа. Без имени BM25 не
    отличил бы страницу договора от страницы КП; без номера — не подсказал бы
    человеку, куда смотреть.
    """
    spans = chunk_document_page(
        source_id=SOURCE, page=12, text=CONTRACT_PAGE, filename="договор-поставки.pdf"
    )
    assert spans
    assert all("договор-поставки.pdf" in span.text for span in spans)
    assert all("12" in span.text.split(span.quote.split()[0])[0] for span in spans)
    # Цитата префикса НЕ несёт: человеку показывается его собственный документ.
    assert all("договор-поставки.pdf" not in span.quote for span in spans)


@pytest.mark.parametrize("page", [1, 40, 1999])
def test_the_page_number_reaches_the_prefix_for_any_page(page: int) -> None:
    spans = chunk_document_page(
        source_id=SOURCE, page=page, text="Срок поставки — тридцать дней.", filename="кп.pdf"
    )
    assert spans and str(page) in spans[0].text
