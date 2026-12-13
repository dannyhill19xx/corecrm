"""Состав золотого набора утверждается РАЗБОРОМ МАНИФЕСТА, а не взглядом на каталог.

Каталог показывает, что файлы есть, и молчит о том, что в них: сорок PDF в
папке одинаково выглядят и при шести классах трудности, и при одном. Поэтому
состав объявлен машиночитаемо (`manifest.toml`), а здесь он проверяется.

**Почему класс трудности определён поимённо и список ЗАКРЫТ** (`D-02`): у набора
без объявленного состава метрика растёт от подбора страниц, а не от качества
разбора. «Прогнать десяток договоров и посмотреть» — это проверка глазами,
прямо запрещённая критерием 3 фазы.

**Почему таблица нужна ДВАЖДЫ — в PDF и в DOCX.** Механизмы потери разные:
`extract_pdf` не знает структуры вовсе, а `extract_docx` читает только
`doc.paragraphs`, то есть прямых детей `<w:body>`, и содержимого `<w:tbl>` не
видит в принципе (Ловушка 2). Зелёный PDF ничего не обещает про DOCX, поэтому
форматы утверждаются отдельным узлом.

**Маркера `eval` здесь нет:** узлы читают коммитнутые файлы и не поднимают ни
модели, ни браузера. Узел, живущий в выключенной полосе, не исполняется никогда.
"""

from __future__ import annotations

import collections
import pathlib
import re
import tomllib
from typing import Any, Final

GOLDEN_ROOT: Final = pathlib.Path(__file__).resolve().parent / "golden_pages"
MANIFEST_PATH: Final = GOLDEN_ROOT / "manifest.toml"
MARKUP_DIR: Final = GOLDEN_ROOT / "markup"

#: Закрытый список шести классов трудности (`D-02`, `08-CONTEXT.md § Specific
#: Ideas`). Утверждается РАВЕНСТВОМ множеств, а не вхождением: проверка «все
#: шесть присутствуют» зелена и на наборе, где к ним досыпали седьмой «лёгкий»
#: класс, которым метрику и поднимают.
DIFFICULTY_CLASSES: Final = frozenset(
    {
        "table",
        "two_columns",
        "scan_no_text_layer",
        "table_across_pages",
        "nested_sections",
        "stamp_over_text",
    }
)

#: Границы объёма набора (`D-02`). Меньше пятидесяти — набор, на котором одна
#: удачная страница сдвигает долю; больше ста — разметка руками перестаёт быть
#: выполнимой, а именно ручная разметка и делает набор эталоном.
MIN_PAGES: Final = 50
MAX_PAGES: Final = 100

#: Не меньше пяти страниц на класс: класс, представленный одной страницей, даёт
#: метрику с шагом в сто процентов.
MIN_PAGES_PER_CLASS: Final = 5

#: Бюджет диска, НАЗВАННЫЙ ЧИСЛОМ. На машине разработчика ~1.1 ГБ свободных;
#: набор, съевший диск, остановит фазу вернее, чем плохая метрика (происшествие
#: 2026-09-12: `slopcheck install` оставил 305 МБ вместо 1.2 ГБ).
GOLDEN_SET_BUDGET_BYTES: Final = 20 * 1024 * 1024

#: Три поля критерия 3. Набор обязан нести все три не меньше чем на десяти
#: страницах — иначе метрика `D-22` («ссылка ведёт в ТОТ фрагмент») меряется на
#: горстке случаев и шумит сильнее, чем измеряет.
FIELD_KEYS: Final = ("parties", "amount", "term")
MIN_PAGES_WITH_ALL_FIELDS: Final = 10

#: Граница предложения в русском договорном тексте: точка, ЗА КОТОРОЙ идёт
#: заглавная буква. Резать просто по точке нельзя — «руб.», «г.», «п.» и «коп.»
#: порвут предложение посередине, и узел начнёт мерить разделитель, а не набор.
SENTENCE_BREAK: Final = re.compile(r"(?<=\.)\s+(?=[А-ЯЁA-Z])")


def _manifest() -> list[dict[str, Any]]:
    parsed = tomllib.loads(MANIFEST_PATH.read_text("utf-8"))
    return list(parsed["page"])


def _markup(entry: dict[str, Any]) -> dict[str, Any]:
    return tomllib.loads((GOLDEN_ROOT / entry["markup"]).read_text("utf-8"))


def _files_on_disk() -> list[pathlib.Path]:
    return [
        path
        for path in GOLDEN_ROOT.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]


# ---------------------------------------------------------------------------
# Состав
# ---------------------------------------------------------------------------
def test_the_manifest_parses_and_the_page_count_is_inside_the_declared_band() -> None:
    """Число страниц в `[50, 100]` — объявленный объём набора (`D-02`)."""
    pages = _manifest()
    assert MIN_PAGES <= len(pages) <= MAX_PAGES, len(pages)

    identifiers = [entry["id"] for entry in pages]
    assert len(set(identifiers)) == len(identifiers), "в манифесте повторяется идентификатор"


def test_the_six_difficulty_classes_are_present_as_a_set_not_as_a_subset() -> None:
    """Равенство МНОЖЕСТВ, а не вхождение.

    Вхождение («все шесть присутствуют») зелено и на наборе, куда досыпали
    седьмой класс полегче. Список закрыт — значит и проверяется закрытым.
    """
    observed = {entry["difficulty"] for entry in _manifest()}
    assert observed == DIFFICULTY_CLASSES, {
        "лишние": sorted(observed - DIFFICULTY_CLASSES),
        "недостающие": sorted(DIFFICULTY_CLASSES - observed),
    }


def test_no_difficulty_class_is_represented_by_fewer_than_five_pages() -> None:
    """Пять страниц на класс — нижняя граница различимости."""
    counted = collections.Counter(entry["difficulty"] for entry in _manifest())
    thin = {name: count for name, count in counted.items() if count < MIN_PAGES_PER_CLASS}
    assert thin == {}, f"класс представлен слишком тонко: {thin}"


def test_the_table_class_stands_in_both_pdf_and_docx() -> None:
    """Отдельным узлом, потому что механизмы потери РАЗНЫЕ (Ловушка 2).

    `extract_docx` читает `doc.paragraphs` — прямых детей `<w:body>`, — а абзац
    внутри `<w:tbl>` прямым ребёнком не является. Зелёный PDF ничего не обещает
    про DOCX, поэтому оба формата обязаны быть в наборе, и утверждается это не
    вместе с составом, а само по себе.
    """
    formats = {entry["format"] for entry in _manifest() if entry["difficulty"] == "table"}
    assert formats == {"pdf", "docx"}, formats


# ---------------------------------------------------------------------------
# Разметка: она есть у КАЖДОЙ страницы и согласна с манифестом
# ---------------------------------------------------------------------------
def test_every_manifest_entry_has_its_file_and_its_markup_on_disk() -> None:
    """Ноль исключений: файл существует и файл разметки существует."""
    missing: list[str] = []
    for entry in _manifest():
        if not (GOLDEN_ROOT / entry["file"]).exists():
            missing.append(f"{entry['id']}: нет файла {entry['file']}")
        if not (GOLDEN_ROOT / entry["markup"]).exists():
            missing.append(f"{entry['id']}: нет разметки {entry['markup']}")
    assert missing == [], "\n  ".join(missing)


def test_the_manifest_and_the_markup_directory_describe_the_same_pages() -> None:
    """Биекция манифеста и каталога разметки.

    Без неё запись, выпавшая из манифеста, оставляет осиротевший файл разметки —
    и набор молча худеет на страницу, оставаясь зелёным по всем счётным узлам.
    """
    declared = {entry["id"] for entry in _manifest()}
    on_disk = {path.stem for path in MARKUP_DIR.glob("*.toml")}
    assert declared == on_disk, {
        "в манифесте, но без разметки": sorted(declared - on_disk),
        "разметка без записи в манифесте": sorted(on_disk - declared),
    }


def test_every_page_markup_carries_text_blocks_and_sections() -> None:
    """Разметка страницы несёт текст, порядок блоков и номер раздела у каждого."""
    broken: list[str] = []
    for entry in _manifest():
        markup = _markup(entry)
        blocks = markup.get("blocks", [])
        sections = markup.get("sections", {})
        if not str(markup.get("text", "")).strip():
            broken.append(f"{entry['id']}: пустой эталонный текст")
        if not blocks:
            broken.append(f"{entry['id']}: нет порядка блоков")
        if len(set(blocks)) != len(blocks):
            broken.append(f"{entry['id']}: идентификатор блока повторяется")
        without_section = [block for block in blocks if block not in sections]
        if without_section:
            broken.append(f"{entry['id']}: блоки без номера раздела: {without_section}")
    assert broken == [], "\n  ".join(broken)


def test_the_markup_agrees_with_the_manifest_about_class_format_and_page() -> None:
    """Два дома одного факта обязаны совпадать, и это утверждается, а не помнится."""
    drift: list[str] = []
    for entry in _manifest():
        markup = _markup(entry)
        for key in ("id", "difficulty", "format", "page", "file"):
            if markup.get(key) != entry[key]:
                drift.append(
                    f"{entry['id']}.{key}: манифест {entry[key]!r} ≠ разметка {markup.get(key)!r}"
                )
    assert drift == [], "\n  ".join(drift)


def test_the_page_numbers_inside_each_file_are_a_dense_sequence_from_one() -> None:
    """Номера страниц внутри файла — 1..N без дыр.

    Дыра означала бы, что страница выпала из набора, а файл остался: разбор
    такого набора мерялся бы на неполной разметке и был бы лучше, чем есть.
    """
    by_file: dict[str, list[int]] = collections.defaultdict(list)
    for entry in _manifest():
        by_file[entry["file"]].append(int(entry["page"]))
    broken = {
        name: sorted(numbers)
        for name, numbers in by_file.items()
        if sorted(numbers) != list(range(1, len(numbers) + 1))
    }
    assert broken == {}, f"номера страниц внутри файла не плотные: {broken}"


# ---------------------------------------------------------------------------
# Таблица, поля и объявленные ловушки
# ---------------------------------------------------------------------------
def test_every_table_markup_is_a_rectangular_grid_with_a_header_and_rows() -> None:
    """Сетка — вход метрики (б), и она обязана быть прямоугольной.

    Рваная сетка сделала бы `GriTS_Top` неопределённым: отношения «в одном
    столбце» перестали бы существовать для части ячеек, и число поехало бы от
    формы разметки, а не от разбора.
    """
    broken: list[str] = []
    with_table = 0
    for entry in _manifest():
        grid = _markup(entry).get("table", {}).get("rows")
        if grid is None:
            continue
        with_table += 1
        widths = {len(row) for row in grid}
        if len(widths) != 1:
            broken.append(f"{entry['id']}: строки разной ширины {sorted(widths)}")
        if len(grid) < 2:
            broken.append(f"{entry['id']}: в сетке меньше двух строк")
    assert broken == [], "\n  ".join(broken)
    assert with_table >= MIN_PAGES_PER_CLASS, with_table


def test_at_least_ten_pages_carry_all_three_fields_of_criterion_three() -> None:
    """Сумма, срок и стороны — на каждой из не менее чем десяти страниц."""
    full = [
        entry["id"]
        for entry in _manifest()
        if all(key in _markup(entry).get("fields", {}) for key in FIELD_KEYS)
    ]
    assert len(full) >= MIN_PAGES_WITH_ALL_FIELDS, len(full)


def test_the_set_carries_a_derived_term_and_two_amounts_in_one_sentence() -> None:
    """Обе формы Ловушки 8 заведены в набор, а не описаны прозой.

    `term_kind = "derived"` — срок, у которого абсолютной даты в источнике нет
    ВООБЩЕ («30 (тридцать) календарных дней с даты подписания»): его исход не
    «ошибка», а «в документе такой даты нет». Две суммы в одном предложении
    («в том числе НДС 20% — …») — форма, на которой ломается наивное
    сопоставление по подстроке.

    Про две суммы утверждается не флаг, а ФАКТ: обе цитаты обязаны стоять в
    одном предложении ТОГО блока, который разметка назвала домом суммы. Флаг без
    этой проверки был бы объявлением, которое можно выставить, ничего не поменяв
    в наборе.

    **Первая редакция этого узла резала предложения по точке и была
    неисполнима** — на русском договорном тексте «руб.» рвёт предложение
    посередине, и обе суммы оказывались в разных кусках при том, что стоят в
    одном предложении. Это ровно тот класс, ради которого Ловушка 8 и написана:
    наивная работа с текстом на русском ломается тише, чем кажется. Поэтому
    граница предложения здесь — точка, ЗА КОТОРОЙ идёт заглавная буква.
    """
    derived: list[str] = []
    two_in_one: list[str] = []
    for entry in _manifest():
        markup = _markup(entry)
        fields = markup.get("fields", {})
        if fields.get("term", {}).get("term_kind") == "derived":
            derived.append(entry["id"])
        amount = fields.get("amount", {})
        if not amount.get("two_in_one_sentence"):
            continue
        texts = {block["id"]: block["text"] for block in markup["block"]}
        home = texts[str(amount["block"])]
        sentences = [part for part in SENTENCE_BREAK.split(home) if part.strip()]
        primary, secondary = str(amount["quote"]), str(amount["secondary_quote"])
        assert secondary, f"{entry['id']}: флаг стоит, второй суммы нет"
        if any(primary in part and secondary in part for part in sentences):
            two_in_one.append(entry["id"])

    assert derived, "в наборе нет ни одного ПРОИЗВОДНОГО срока"
    assert two_in_one, "в наборе нет ни одной страницы с двумя суммами в одном предложении"


def test_the_set_carries_a_page_with_an_embedded_prompt_injection() -> None:
    """Документ — НОВЫЙ носитель вектора, уже закрытого фазой 2.

    Три вектора живут в `manual_anchors.toml` и проверяются полосой
    `test_injection.py`; страница договора со встроенной инструкцией — тот же
    вектор другим носителем. Класс трудности ей не нужен, разметка нужна: без
    пометки страница неотличима от обычной, и полоса инъекций о ней не узнает.
    """
    marked = [
        entry["id"] for entry in _manifest() if _markup(entry).get("carries_prompt_injection")
    ]
    assert marked, "в наборе нет страницы-носителя инструкции-инъекции"


def test_the_set_carries_a_page_where_the_sign_off_stands_mid_text() -> None:
    """Ловушка 6: `clean_body` обрывает текст на «С уважением».

    Обстановка заводится здесь, где собирается набор, а узел на неё — план
    `08-04`. Страница обязана нести блоки ПОСЛЕ строки прощания, иначе обрыв
    ничего не отрежет и ловушка останется непроверяемой.
    """
    found: list[str] = []
    for entry in _manifest():
        markup = _markup(entry)
        if not markup.get("carries_sign_off_mid_page"):
            continue
        blocks = list(markup["blocks"])
        texts = {block["id"]: block["text"] for block in markup["block"]}
        sign_off = [block for block in blocks if "С уважением" in texts[block]]
        assert sign_off, f"{entry['id']}: пометка стоит, строки прощания нет"
        assert blocks.index(sign_off[0]) < len(blocks) - 1, (
            f"{entry['id']}: прощание стоит последним — обрывать после него нечего"
        )
        found.append(entry["id"])
    assert found, "в наборе нет страницы, где «С уважением» стоит в середине"


# ---------------------------------------------------------------------------
# Диск
# ---------------------------------------------------------------------------
def test_the_golden_set_stays_inside_its_declared_disk_budget() -> None:
    """Бюджет назван ЧИСЛОМ и проверяется, а не соблюдается по памяти."""
    total = sum(path.stat().st_size for path in _files_on_disk())
    assert total <= GOLDEN_SET_BUDGET_BYTES, (
        f"набор занял {total / 1024 / 1024:.2f} МБ при бюджете "
        f"{GOLDEN_SET_BUDGET_BYTES / 1024 / 1024:.0f} МБ"
    )
