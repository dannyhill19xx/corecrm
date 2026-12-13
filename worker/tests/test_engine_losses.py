"""Две МОЛЧАЛИВЫЕ потери движкового разбора — числом, и порог страницы в символах.

Узлы здесь **постоянные**, а не одноразовые. Они утверждают свойства ДВИЖКА, и
это решение: если движок перестанет ронять страницы молча, мы узнаем об этом
красным узлом, а не случайно — через полгода, на чужом отчёте о том, что
сорокастраничный скан приехал трёхстраничным документом.

**Ловушка 1 — страница без текстового слоя ИСЧЕЗАЕТ, а не отмечается.**
``extract_pdf`` зовёт ``page.extract_text()`` и выбрасывает страницу целиком под
``if txt:``. Скан из сорока страниц с текстом на трёх отдаст три страницы, и
вызывающий не отличит это от трёхстраничного документа: исключения нет, список
непуст, номера страниц правильные.

**Ловушка 2 — DOCX теряет ВСЁ содержимое таблиц.** ``extract_docx`` читает
``doc.paragraphs``, то есть прямых детей ``<w:body>``. Абзац внутри ``<w:tbl>``
таким ребёнком не является. Плюс докстрока самого ``python-docx``: абзацы под
``<w:ins>``/``<w:del>`` в этот список не попадают тоже — то есть договор,
отредактированный в режиме правки, теряет правки, а это ровно та форма, в
которой договоры ходят между сторонами.

**Ловушка 3 — у DOCX «страницы» ненастоящие, и пометка никуда не едет.**
``_pseudo_pages`` режет текст по три тысячи символов и ставит ``approx: True``.
Поля ``approx`` в CRM нет нигде — ни в ``content_span``, ни в ``SpanQuote``, ни в
контракте экранов. Значит псевдостраница DOCX доедет до экрана как настоящая, и
план `08-04` обязан знать это ДО того, как это случится.

**Порог страницы — в символах, и его называет гистограмма, а не круглое число.**
Бинарный признак «ноль символов» есть бесплатно, но страница с колонтитулом и
печатью может дать сорок символов и не быть распознанной (Open Question 3).
Поэтому порог выводится из распределения набора и записывается машиночитаемо —
план `08-05` читает его как условие включения ветки OCR.
"""

from __future__ import annotations

import pytest


def _support():
    """Прибор импортируется лениво — тем же доводом, что в ``test_parse_quality``."""
    from tests import sdoc_support

    return sdoc_support


@pytest.fixture(scope="module", autouse=True)
def _record_the_losses() -> None:
    """Числа потерь и порог страницы уезжают в машиночитаемую запись.

    Слиянием, а не перезаписью: разделы ``pair`` и ``chunking`` пишет
    ``test_parse_quality.py``, и прогон ЭТОГО модуля не имеет права их стереть.
    """
    sdoc = _support()
    losses = sdoc.page_loss()
    histogram = sdoc.chars_histogram()
    sdoc.write_measurement(
        {
            "pages_dropped": sum(row["dropped"] for row in losses),
            "files_with_dropped_pages": sum(1 for row in losses if row["dropped"]),
            "files_total": len(losses),
            "page_without_text_chars_max": sdoc.page_without_text_chars_max(),
            "docx_table_cells_reaching_the_output": sdoc.docx_table_cells_reaching_the_output(),
            "histogram": {
                "with_text_layer": histogram["with_text_layer"],
                "without_text_layer": histogram["without_text_layer"],
            },
        }
    )


# ---------------------------------------------------------------------------
# Ловушка 1
# ---------------------------------------------------------------------------
def test_a_page_without_a_text_layer_disappears_instead_of_being_reported() -> None:
    """Страниц в файле больше, чем в выдаче, и разница названа ЧИСЛОМ."""
    sdoc = _support()
    losses = {row["file"]: row for row in sdoc.page_loss()}
    dropped = {name: row for name, row in losses.items() if row["dropped"]}
    assert dropped, (
        "ни одна страница набора не потерялась — либо движок починили, либо в наборе "
        "не осталось класса без текстового слоя. И то и другое требует переписать "
        "числа, на которых стоит решение D-06."
    )
    report = "\n  ".join(
        f"{name}: в файле {row['pages_in_file']}, в выдаче {row['pages_in_output']}, "
        f"потеряно {row['dropped']}"
        for name, row in sorted(losses.items())
        if row["dropped"]
    )
    # Теряют РОВНО файлы объявленных классов без текстового слоя, и ни один
    # другой. Утверждение «у потерявших потеря больше нуля» было бы тавтологией
    # — список `dropped` собран по этому же признаку, и покраснеть такой узел не
    # может ни на чём.
    expected = {
        entry["file"]
        for entry in sdoc.manifest_entries()
        if entry["difficulty"] in sdoc.CLASSES_WITHOUT_A_TEXT_LAYER
    }
    assert set(dropped) == expected, (
        "потери разошлись с классами набора.\n"
        f"  потеряли: {sorted(dropped)}\n"
        f"  ожидались: {sorted(expected)}\n"
        f"  числа потерь:\n  {report}"
    )
    # Класс, ради которого набор собран: у страниц без текстового слоя выдача
    # пуста ЦЕЛИКОМ, а не частично.
    for name, row in sorted(dropped.items()):
        assert row["pages_in_output"] == 0, (
            f"{name}: выдача не пуста ({row['pages_in_output']} страниц) — значит потеря "
            f"ЧАСТИЧНАЯ, и порог 'страница без текстового слоя' надо выводить заново"
        )


def test_the_disappearance_raises_nothing_and_is_not_visible_in_the_output() -> None:
    """Потеря МОЛЧАЛИВАЯ: ни исключения, ни признака в выдаче.

    Это и есть предмет узла. «Разбор потерял страницы» — полбеды; беда в том,
    что вызывающему нечем об этом узнать: ключа с числом страниц файла в выдаче
    нет, а номера уцелевших страниц правильные и выглядят как полный документ.
    """
    sdoc = _support()
    keys: set[str] = set()
    for row in sdoc.page_loss():
        # Сам вызов уже состоялся внутри page_loss без исключения; если бы
        # движок бросал, сюда бы не дошли.
        for page in sdoc.extracted(row["file"]):
            keys |= set(page)
    assert keys == {"page", "text", "approx"}, (
        f"форма выдачи движка изменилась: {sorted(keys)}. Если появился ключ с числом "
        "страниц файла — Ловушка 1 закрыта движком, и отчёт разбора (D-05) можно "
        "считать по нему, а не сверкой с PdfReader"
    )


# ---------------------------------------------------------------------------
# Ловушка 2
# ---------------------------------------------------------------------------
def test_the_text_of_a_docx_table_never_reaches_the_output() -> None:
    """НИ ОДНО значение сетки DOCX не доезжает до выдачи ``extract``.

    Утверждение на ВСЕ значения, а не на одно: одно значение может случайно
    совпасть с текстом абзаца вне таблицы. Замер это подтверждает буквально —
    у наших файлов в выдаче находятся «1», «2», «3»: это номера пунктов
    договора, а не ячейки. Поэтому сверяются ячейки, ОТСУТСТВУЮЩИЕ в тексте
    внетабличных блоков разметки; иначе узел был бы зелен от совпадения цифр.
    """
    sdoc = _support()
    checked = 0
    for entry in sdoc.manifest_entries():
        if entry["format"] != "docx":
            continue
        unique = sdoc.docx_cells_unique_to_the_grid(entry)
        assert unique, (
            f"{entry['id']}: у сетки нет ни одного значения, отсутствующего вне таблицы — "
            "утверждать нечего, узел был бы холостым"
        )
        output = sdoc.page_text(entry)
        present = [cell for cell in unique if cell in output]
        assert not present, (
            f"{entry['id']}: значения таблицы ДОШЛИ до выдачи ({len(present)} из "
            f"{len(unique)}): {present[:3]}. Ловушка 2 закрыта — судьбу DOCX (D-13) "
            "надо пересматривать по новому числу"
        )
        checked += 1
    assert checked, "в наборе нет ни одного DOCX — утверждать про Ловушку 2 не на чем"


# ---------------------------------------------------------------------------
# Ловушка 3
# ---------------------------------------------------------------------------
def test_a_docx_page_number_is_approximate_and_a_pdf_page_number_is_not() -> None:
    """Признак ``approx`` существует в движке — и он есть ровно у DOCX.

    Признак существует и никуда не едет в CRM: ни в ``content_span``, ни в
    ``SpanQuote``, ни в контракте экранов. План `08-04` обязан знать это до
    того, как псевдостраница доедет до экрана как настоящая.
    """
    sdoc = _support()
    seen: dict[str, set[bool]] = {}
    for entry in sdoc.manifest_entries():
        for page in sdoc.extracted(entry["file"]):
            seen.setdefault(entry["format"], set()).add(bool(page["approx"]))
    assert seen.get("docx") == {True}, (
        f"у страниц DOCX approx={seen.get('docx')}, ожидалось {{True}}"
    )
    assert seen.get("pdf") == {False}, (
        f"у страниц PDF approx={seen.get('pdf')}, ожидалось {{False}}"
    )


# ---------------------------------------------------------------------------
# Порог страницы в символах
# ---------------------------------------------------------------------------
def test_the_threshold_for_a_page_without_a_text_layer_lies_in_the_gap() -> None:
    """Порог взят ИЗ ЗАЗОРА между распределениями, а не назначен круглым числом."""
    sdoc = _support()
    histogram = sdoc.chars_histogram()
    without = histogram["without_text_layer"]
    with_layer = histogram["with_text_layer"]
    threshold = sdoc.page_without_text_chars_max()
    assert max(without) < threshold < min(with_layer), (
        f"порог {threshold} не лежит в зазоре: страницы без слоя дают до {max(without)}, "
        f"страницы со слоем — от {min(with_layer)}"
    )


def test_the_threshold_misclassifies_no_page_of_the_set() -> None:
    """Порог, приложенный к набору, не ошибается НИ НА ОДНОЙ странице.

    Утверждение сильнее предыдущего: зазор говорит, что число в него влезло, а
    это — что классификация по нему совпадает с разметкой поимённо.
    """
    sdoc = _support()
    threshold = sdoc.page_without_text_chars_max()
    wrong: list[str] = []
    for entry in sdoc.manifest_entries():
        has_layer = entry["difficulty"] not in sdoc.CLASSES_WITHOUT_A_TEXT_LAYER
        says_layer = len(sdoc.page_text(entry)) > threshold
        if has_layer != says_layer:
            wrong.append(
                f"{entry['id']}: символов {len(sdoc.page_text(entry))}, класс {entry['difficulty']}"
            )
    assert not wrong, "порог ошибается на страницах:\n  " + "\n  ".join(wrong)


def test_the_set_declares_the_blind_spot_the_threshold_is_chosen_against() -> None:
    """Набор БИМОДАЛЕН, и это его объявленная слепая зона.

    Open Question 3 называет обстановку, ради которой порог вообще нужен:
    страница с колонтитулом и печатью даёт сорок символов и распознанной не
    является. В нашем наборе такой страницы НЕТ — распределение состоит из нуля
    и из сотен. Значит набор доказывает только то, что порог лежит в зазоре, а
    ВЫБОР числа внутри зазора есть объявленный запас, а не замер. Узел краснеет
    в день, когда в набор придёт страница из зазора, — и тогда порог придётся
    выводить заново, а не унаследовать.
    """
    sdoc = _support()
    histogram = sdoc.chars_histogram()
    inside = [
        value
        for value in histogram["with_text_layer"] + histogram["without_text_layer"]
        if 0 < value < min(histogram["with_text_layer"])
    ]
    assert not inside, (
        f"в наборе появились страницы внутри зазора: {sorted(inside)}. Порог больше не "
        "следует из бимодальности и обязан быть выведен заново"
    )


# ---------------------------------------------------------------------------
# Машиночитаемая запись
# ---------------------------------------------------------------------------
def test_the_measurement_file_carries_the_keys_the_later_plans_read() -> None:
    """`08-05` читает три ключа, и все три обязаны быть в записи."""
    import tomllib

    sdoc = _support()
    written = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))
    for key in ("pages_dropped", "page_without_text_chars_max", "branch"):
        assert key in written, f"в записи замера нет ключа {key}, который читает план 08-05"
    assert written["pages_dropped"] == sum(row["dropped"] for row in sdoc.page_loss())
    assert written["page_without_text_chars_max"] == sdoc.page_without_text_chars_max()
