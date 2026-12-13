"""Ветка разбора, исполненная планом ``08-05``: таблицы `pdfplumber` и OCR.

**Почему модуль отдельный от ``test_parse_surface.py``.** Тот меряет ПОВЕРХНОСТЬ
разбора — отказы, потолок, форму ответа ручки — и целиком исполним без единого
системного бинаря. Здесь же половина узлов требует Tesseract на машине, и без
него ПРОПУСКАЕТСЯ с названной причиной. Смешать их в один модуль значило бы
сделать непрогон половины неотличимым от прогона: полоса печатала бы одно число
и на машине с бинарём, и на машине без него.

**Пропуск здесь называет, чего не хватает и как это поставить.** Это не
вежливость: узел, пропускающийся молча, есть зелёный узел, ничего не
проверивший, — ровно тот дефект, который однажды уже спрятал вторую половину
критерия 1 фазы. Механизм промотирования пропуска в падение
(``CORECRM_EVAL_REQUIRE_LIVE``) живёт в дереве БЭКЕНДА и на воркер не
распространяется — граница объявлена здесь, а не обнаружена потом.

**Числа, на которых стоит ветка, измерены планом ``08-05`` (2026-09-13) на
целевой машине и на золотом наборе:**

* растр 16 страниц без текстового слоя — 1.73 с (0.11 с/страница);
* распознавание ``--psm 6`` — 2.36 с/страница, ``--psm 3`` — 2.05 с/страница;
* ``text_coverage`` класса ``stamp_over_text``: **0.9803** при ``--psm 6``
  против **0.9702** при ``--psm 3`` (минимум по страницам 0.9752 против 0.9625);
  класс ``scan_no_text_layer`` — 1.0000 у обоих.

Отсюда режим сегментации выбран ЧИСЛОМ: 0.31 с/страница доплачено там, где
задача трудная, и не доплачено ничего там, где она лёгкая.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Final

import pytest

from corecrm_worker.parse import (
    OCR_DPI,
    OCR_LANGUAGE,
    OCR_PAGE_SEGMENTATION_MODE,
    PAGE_WITHOUT_TEXT_CHARS_MAX,
    PIPELINE_BRANCH,
    ocr_available,
    page_has_text,
    parse_document,
    pipeline_version,
)

REPO: Final = Path(__file__).resolve().parents[2]
GOLDEN_SET_DIR: Final = REPO / "backend" / "tests" / "eval" / "golden_pages"
FILES: Final = GOLDEN_SET_DIR / "files"

#: Замер ``08-02`` — ЕДИНСТВЕННЫЙ дом ветки и порога страницы. Узлы ниже сверяют
#: с ним константы продукта: число, объявленное в продукте и не сверенное с
#: замером, есть вкус, а не измерение.
MEASUREMENT: Final = REPO / "backend" / "tests" / "eval" / "parse_measurement.toml"

#: Скан без текстового слоя: две страницы в файле, НОЛЬ в выдаче движка.
SCAN_FILE: Final = "contract-scan-01.pdf"

#: Печать поверх текста: тот же механизм потери, класс трудности другой.
STAMP_FILE: Final = "contract-stamp-01.pdf"

#: Договор с текстовым слоем и с сеткой таблицы.
TABLE_FILE: Final = "contract-table-01.pdf"

#: Договор с текстовым слоем и БЕЗ таблицы — вторая половина узла про ветку.
TEXT_FILE: Final = "contract-nested-01.pdf"

#: Причина пропуска узлов, которым нужен системный бинарь. Строка
#: ДЕТЕРМИНИРОВАННАЯ и объявлена один раз: пропуск, чья причина собирается по
#: месту, нельзя ни сверить точным равенством, ни найти в журнале прогона.
TESSERACT_ABSENT: Final = (
    "tesseract не найден: ветку OCR исполнить нечем. Поставить бинарь "
    "(Windows — сборка UB-Mannheim, Debian — пакет tesseract-ocr) и набор "
    "данных rus.traineddata из tessdata_best; в образе воркера это делает "
    "deploy/Dockerfile.worker"
)


def _measured() -> dict[str, object]:
    return tomllib.loads(MEASUREMENT.read_text("utf-8"))


def _needs_tesseract() -> None:
    if not ocr_available():
        pytest.skip(TESSERACT_ABSENT)


# ---------------------------------------------------------------------------
# 1. Ветка видна В ДЕРЕВЕ, а не только в прозе
# ---------------------------------------------------------------------------
def test_the_branch_the_pipeline_executes_is_the_one_the_measurement_named() -> None:
    """Имя ветки в конвейере совпадает с ключом ``branch`` замера.

    Это и есть требование «выбор виден в дереве, а не только в прозе». Ветка,
    названная в SUMMARY и не названная в коде, проверяема только чтением; здесь
    она проверяема прогоном, и правка одного из двух домов красит узел.

    Имя уезжает в ``pipeline_version``, то есть в колонку документа: спаны,
    положенные разными ветками, различимы ПОСЛЕ факта, а не только до него
    (``D-17``).
    """
    branch = _measured()["branch"]
    assert PIPELINE_BRANCH == branch, (
        f"конвейер исполняет ветку {PIPELINE_BRANCH!r}, а замер назвал {branch!r}: "
        "ветка выбирается числом, и число живёт в parse_measurement.toml"
    )
    assert pipeline_version().startswith(f"{PIPELINE_BRANCH}-"), (
        "имя ветки не доезжает до версии конвейера — спаны двух веток "
        "неразличимы в колонке документа"
    )


def test_the_page_threshold_of_the_worker_is_the_measured_one() -> None:
    """Порог включения OCR — ЧИСЛО ЗАМЕРА, а не круглое число в коде.

    Порог живёт в трёх домах, и это вынужденно: замер (машиночитаемый),
    ``corecrm.app.documents.report`` (бэкенд) и здесь (воркер) — пакеты не
    импортируют друг друга по построению (``D-16``). Единственный способ не дать
    трём домам разъехаться — сверять оба кода с ОДНИМ замером; бэкенд делает то
    же своим узлом.
    """
    measured = _measured()["page_without_text_chars_max"]
    assert PAGE_WITHOUT_TEXT_CHARS_MAX == measured, (
        f"порог воркера {PAGE_WITHOUT_TEXT_CHARS_MAX} разошёлся с замером {measured}"
    )
    assert page_has_text(PAGE_WITHOUT_TEXT_CHARS_MAX + 1)
    assert not page_has_text(PAGE_WITHOUT_TEXT_CHARS_MAX)
    assert not page_has_text(0)


def test_the_recognition_settings_are_the_measured_ones_and_not_defaults() -> None:
    """DPI, язык и режим сегментации объявлены числами, а не умолчаниями.

    ``--psm 6`` выбран замером: на классе ``stamp_over_text`` он даёт
    ``text_coverage`` 0.9803 против 0.9702 у дефолтного режима. Дефолт дешевле
    на 0.31 с/страница и хуже там, где задача трудная, — то есть выбор между
    ними есть решение с ценой, а не умолчание.

    ``rus`` из tessdata_best, а не из пакета дистрибутива: набор данных задаёт
    точность на кириллице, и «поставить tesseract» без указания набора означает
    другую точность.
    """
    assert OCR_DPI >= 300, "растр ниже 300 DPI — Ловушка 11 исследования"
    assert OCR_LANGUAGE == "rus"
    assert OCR_PAGE_SEGMENTATION_MODE == 6


# ---------------------------------------------------------------------------
# 2. Признак СТРАНИЦЫ, а не тип файла — обе половины
# ---------------------------------------------------------------------------
def test_a_page_with_a_text_layer_is_not_sent_to_recognition() -> None:
    """Страница с текстом в OCR НЕ идёт — и это половина утверждения о ветке.

    Без этой половины ветка «включается по признаку страницы» неотличима от
    ветки «распознаём всё»: вторая тоже дала бы зелёные метрики, заплатив
    минутами за каждую страницу договора. Утверждается числом отчёта, а не
    отсутствием исключения.
    """
    parsed = parse_document(FILES / TEXT_FILE)
    assert parsed.report.pages_ocr == 0, (
        f"страницы с текстовым слоем ушли в распознавание: {parsed.report.pages_ocr}"
    )
    assert all(not page.ocr for page in parsed.pages)
    assert all(page_has_text(len(page.text)) for page in parsed.pages)


def test_a_page_without_a_text_layer_is_sent_to_recognition_and_comes_back_with_text() -> None:
    """Страница без текста ИДЁТ в OCR и возвращается с текстом.

    До этого плана тот же файл давал НОЛЬ страниц в выдаче: движковый
    ``extract`` выбрасывает страницу без текстового слоя целиком (Ловушка 1
    замера ``08-02`` — 16 страниц на 8 файлах из 30 при нуле исключений).
    """
    _needs_tesseract()
    parsed = parse_document(FILES / SCAN_FILE)
    assert parsed.report.pages_total > 0
    assert len(parsed.pages) == parsed.report.pages_total, (
        "страница без текстового слоя по-прежнему исчезает из выдачи"
    )
    assert parsed.report.pages_ocr == parsed.report.pages_total
    assert parsed.report.pages_without_text == 0
    for page in parsed.pages:
        assert page.ocr, f"страница {page.page} не помечена распознанной"
        assert page_has_text(len(page.text)), f"страница {page.page} вернулась пустой"


def test_a_stamped_page_is_recognised_too_and_the_report_says_how_many() -> None:
    """Печать поверх текста — второй класс без слоя, и он тоже доезжает.

    Классы объявлены замером (`ocr_classes`), а не догадкой этого узла: файл
    взят из того же набора, и его две страницы обязаны распознаться обе.
    """
    _needs_tesseract()
    parsed = parse_document(FILES / STAMP_FILE)
    assert parsed.report.pages_ocr == parsed.report.pages_total == len(parsed.pages)
    assert all(page.ocr for page in parsed.pages)


def test_the_raster_of_a_recognised_page_is_not_below_three_hundred_dpi() -> None:
    """Размер картинки — ЧИСЛОМ против размера страницы в пунктах.

    ``pypdfium2`` рендерит по МАСШТАБУ, а не по DPI (Ловушка 11): масштаб
    считается от размера страницы в пунктах, и «картинка получилась» ничего не
    говорит о разрешении. Узел считает фактический DPI обратно из пикселей и
    пунктов — то есть проверяет то, что получилось, а не то, что просили.
    """
    import pypdfium2

    from corecrm_worker.parse import render_for_recognition

    document = pypdfium2.PdfDocument(str(FILES / SCAN_FILE))
    try:
        page = document[0]
        width_pt, height_pt = page.get_size()
        image = render_for_recognition(page)
    finally:
        document.close()
    horizontal = image.size[0] / width_pt * 72
    vertical = image.size[1] / height_pt * 72
    assert horizontal >= OCR_DPI - 1, (
        f"по горизонтали {horizontal:.1f} DPI при заказанных {OCR_DPI}"
    )
    assert vertical >= OCR_DPI - 1, f"по вертикали {vertical:.1f} DPI при заказанных {OCR_DPI}"


# ---------------------------------------------------------------------------
# 3. Таблицы: сетка есть, а текст страницы не смешан
# ---------------------------------------------------------------------------
def test_the_table_grid_reaches_the_output_and_the_report_counts_it() -> None:
    """Ячейки появились: `pdfplumber` отдаёт сетку, отчёт считает таблицы.

    До этого плана ``tables_found`` был КОНСТАНТОЙ-нулём с адресом замера:
    ``table_integrity_top = table_integrity_con = 0.0000`` на всех трёх классах
    с сеткой, потому что движковый ``extract`` отдаёт строку без единого
    пробельного провала — ячеек нет ВООБЩЕ.
    """
    parsed = parse_document(FILES / TABLE_FILE)
    assert parsed.report.tables_found > 0, "сетки таблицы в выдаче по-прежнему нет"
    with_grid = [page for page in parsed.pages if page.tables]
    assert with_grid, "ни одна страница не несёт сетку"
    for page in with_grid:
        for grid in page.tables:
            assert grid, f"страница {page.page}: пустая сетка"
            widths = {len(row) for row in grid}
            assert len(widths) == 1, (
                f"страница {page.page}: строки сетки разной ширины {sorted(widths)} — "
                "это не таблица, а список строк"
            )


def test_the_page_text_is_not_spliced_with_the_text_of_the_table() -> None:
    """Текст страницы остаётся ДВИЖКОВЫМ — два источника не смешиваются.

    Инвариант ``Span`` требует ``raw[char_from:char_to] == quote`` и держится
    property-тестом. Вклеить сетку `pdfplumber` в текст страницы значило бы
    сдвинуть координаты каждой цитаты НИЖЕ места вставки — подсветка поехала бы
    молча, а узел подсветки остался бы зелёным на своих собственных данных.

    Утверждается РАВЕНСТВОМ с движковой выдачей, а не отсутствием разделителя:
    отсутствие символа проверяет написание, равенство — источник.
    """
    from corecrm_worker.engine_contract import extract_pages

    produced = {
        int(item["page"]): str(item["text"]) for item in extract_pages(str(FILES / TABLE_FILE))
    }
    parsed = parse_document(FILES / TABLE_FILE)
    for page in parsed.pages:
        if page.ocr:
            continue
        assert page.text == produced[page.page], (
            f"страница {page.page}: текст разошёлся с движковой выдачей — "
            "значит в него что-то вклеено, и координаты цитат съехали"
        )


def test_a_document_without_a_grid_reports_no_tables() -> None:
    """Ноль таблиц там, где таблицы нет, — и это ноль ИЗМЕРЕННЫЙ.

    Обратная половина предыдущего узла: ветка, отдающая сетку на каждой
    странице, «нашла» бы таблицу в двухколоночном договоре и подняла бы
    ``tables_found`` ничего не измерив.
    """
    parsed = parse_document(FILES / TEXT_FILE)
    assert parsed.report.tables_found == 0
    assert all(page.tables == () for page in parsed.pages)
