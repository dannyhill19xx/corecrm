"""Разбор файла импорта: ``utf-8-sig``, один запасной путь, формула со СВОЕЙ причиной.

Модуль ``app/imports/parse.py`` чистый — ``csv``, ``decimal``, ``datetime`` из
stdlib, ни ``openpyxl``, ни ``psycopg``, ни ``pydantic``, — и проверяется здесь
списками, а не файлами и не контейнером. Что именно ловится, по одному симптому
на узел:

* **BOM склеился с первым заголовком.** Тот же ``EF BB BF``, который продукт
  пишет выгрузкой (решение 8 владельца), приезжает обратно кругом «выгрузил →
  поправил → залил», и наивный ``utf-8`` даёт заголовок ``'\\ufeffИмя'`` —
  импорт не сопоставит колонку и объявит обязательное поле отсутствующим НА
  ФАЙЛЕ, КОТОРЫЙ САМ ЖЕ И ВЫДАЛ. Узел подаёт байты С BOM: на файле без BOM он
  зелен у любого кодека, то есть на файле, которого в круге не бывает.
* **Файл Excel русской локали не читается.** ``cp1251`` — единственный запасной
  путь (решение открытого вопроса 4), и он обязан РАБОТАТЬ, а не быть объявлен.
* **Неизвестная кодировка подменена символами молча.** Отказ приходит СЛОВОМ.
* **Формула без кэша легла в «пустое обязательное поле».** Причина СВОЯ, и она
  подсказывает другое действие (``10-RESEARCH § 1.4, Ловушка 1``).
* **Ведущий ноль ИНН потерян молча.** ``"007707083893"`` остаётся текстом;
  ``7707083893`` числом становится текстом без потери; число короче
  объявленной длины — ПРИЧИНА, а не тихое исправление.
* **Сводка короче файла.** ``will_create + will_match + will_skip`` равно числу
  строк — свойство, а не пример, и проверяется ``hypothesis``.
* **Разделитель угадан по вкусу.** Выгрузка пишет ``;``, сторонний файл несёт
  ``,``; оба разбираются, ничья — ``;``, и это записано.
* **Модуль пошёл в инфраструктуру.** Канарейка читает импорты синтаксически,
  и у неё есть проба обеими половинами.
"""

from __future__ import annotations

import ast
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from corecrm.app.imports.formats import Formula
from corecrm.app.imports.parse import (
    DELIMITERS,
    REASON_LABELS,
    ImportSummary,
    Kind,
    Reason,
    Row,
    RowProblem,
    UndecodableFile,
    csv_records,
    decode_csv,
    detect_delimiter,
    normalise,
    numbered,
    summarise,
    table,
)

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
PARSE_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "imports" / "parse.py"

#: Чего в чистом модуле быть не может. Имена ПОЛНЫЕ и сверяются префиксом.
FORBIDDEN_IMPORTS: Final[tuple[str, ...]] = (
    "openpyxl",
    "psycopg",
    "pydantic",
    "fastapi",
    "corecrm.adapters",
    "corecrm.api",
)

#: Длины ИНН: 10 у юрлица, 12 у физлица. Здесь — параметр узла, а не второй дом
#: правила: домен (``ru_identifiers``) знает контрольные суммы, разбор — только
#: то, что число короче любой допустимой длины потеряло ноль.
INN_LENGTHS: Final = frozenset({10, 12})

_SAMPLE: Final = "Имя;ИНН\nООО «Ромашка»;7707083893\n"


# --------------------------------------------------------------------------
# Кодировка
# --------------------------------------------------------------------------


def test_the_bom_we_write_on_export_does_not_glue_to_the_first_header() -> None:
    """Круг «выгрузил → залил»: байты С BOM дают заголовок без ``\\ufeff``."""
    raw = _SAMPLE.encode("utf-8-sig")
    assert raw[:3] == b"\xef\xbb\xbf", "образец без BOM проверял бы файл, которого в круге нет"

    parsed = table(csv_records(decode_csv(raw)))
    assert parsed.header[0] == "Имя", f"первый заголовок: {parsed.header[0]!r}"
    assert "\ufeff" not in parsed.header[0]


def test_a_file_saved_by_russian_excel_in_cp1251_is_read() -> None:
    raw = _SAMPLE.encode("cp1251")
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")
    parsed = table(csv_records(decode_csv(raw)))
    assert parsed.header == ("Имя", "ИНН")
    assert parsed.rows[0].values == ("ООО «Ромашка»", "7707083893")


def test_an_unknown_encoding_is_refused_by_word_not_replaced_silently() -> None:
    """0x98 — единственный неопределённый байт cp1251; в UTF-8 он невалиден."""
    with pytest.raises(UndecodableFile) as caught:
        decode_csv(b"\xd0\x98\xd0\xbc\xd1\x8f;\x98\x98\n")
    assert caught.value.label
    assert not any("a" <= char.lower() <= "z" for char in caught.value.label), caught.value.label


# --------------------------------------------------------------------------
# Разделитель и форма записей
# --------------------------------------------------------------------------


def test_both_delimiters_are_accepted_and_the_tie_goes_to_our_own_export() -> None:
    assert DELIMITERS == (";", ",")
    assert detect_delimiter("Имя;ИНН;Почта") == ";"
    assert detect_delimiter("Имя,ИНН,Почта") == ","
    assert detect_delimiter("Имя") == ";", "ничья (ни одного разделителя) — наш собственный `;`"
    assert detect_delimiter("Имя;Город, область") == ";", "запятая внутри значения не побеждает"

    semicolon = table(csv_records("Имя;ИНН\nООО «Ромашка»;7707083893\n"))
    comma = table(csv_records("Имя,ИНН\nООО «Ромашка»,7707083893\n"))
    assert semicolon == comma


def test_quotes_newlines_and_delimiters_inside_values_survive_and_rows_keep_file_lines() -> None:
    """``csv.reader`` из stdlib, номер строки — ФИЗИЧЕСКАЯ строка файла, где запись НАЧАЛАСЬ."""
    text = (
        "Имя;Комментарий\n"
        '"ООО «Ромашка»";"первая строка\nвторая; с точкой с запятой"\n'
        "ИП Иванов;коротко\n"
    )
    parsed = table(csv_records(text))
    assert parsed.header == ("Имя", "Комментарий")
    first, second = parsed.rows
    assert first == Row(2, ("ООО «Ромашка»", "первая строка\nвторая; с точкой с запятой"))
    assert second == Row(4, ("ИП Иванов", "коротко")), "запись после двухстрочной начинается с 4-й"


def test_xlsx_rows_are_numbered_from_one_with_the_header_as_row_one() -> None:
    parsed = table(numbered([("Имя", "ИНН"), ("ООО «Ромашка»", 7707083893)]))
    assert parsed.header == ("Имя", "ИНН")
    assert parsed.rows == (Row(2, ("ООО «Ромашка»", 7707083893)),)


def test_header_cells_are_stringified_and_stripped_but_values_are_untouched() -> None:
    parsed = table(numbered([(" Имя ", 42, None), ("  ООО ", 7)]))
    assert parsed.header == ("Имя", "42", "")
    assert parsed.rows[0].values == ("  ООО ", 7)


# --------------------------------------------------------------------------
# Причины — закрытый перечень со словами на сервере
# --------------------------------------------------------------------------


def test_every_reason_has_a_russian_label_and_the_formula_reason_is_its_own() -> None:
    assert set(REASON_LABELS) == set(Reason), "причина без слова — строка отчёта без причины"
    labels = list(REASON_LABELS.values())
    assert len(set(labels)) == len(labels), "две причины с одним словом неразличимы для человека"
    for label in labels:
        assert not any("a" <= char.lower() <= "z" for char in label), label
    assert Reason.FORMULA_WITHOUT_VALUE is not Reason.EMPTY_REQUIRED
    assert REASON_LABELS[Reason.FORMULA_WITHOUT_VALUE] != REASON_LABELS[Reason.EMPTY_REQUIRED]
    assert (
        RowProblem(2, Reason.FORMULA_WITHOUT_VALUE).label
        == REASON_LABELS[Reason.FORMULA_WITHOUT_VALUE]
    )


def test_a_formula_without_a_cached_value_gets_its_own_reason_not_empty_required() -> None:
    """Ловушка 1: формула — не «пусто», и подсказывает человеку другое действие."""
    assert normalise(Formula("=A2&B2"), Kind.TEXT, required=True) is Reason.FORMULA_WITHOUT_VALUE
    assert normalise(Formula("=1+1"), Kind.AMOUNT) is Reason.FORMULA_WITHOUT_VALUE
    assert normalise(None, Kind.TEXT, required=True) is Reason.EMPTY_REQUIRED
    assert normalise("   ", Kind.TEXT, required=True) is Reason.EMPTY_REQUIRED
    assert normalise("", Kind.TEXT) is None
    assert normalise(None, Kind.AMOUNT) is None


# --------------------------------------------------------------------------
# Нормализация типов — общий слой над обоими форматами
# --------------------------------------------------------------------------


def test_identifiers_keep_leading_zeros_and_a_lost_zero_is_a_reason() -> None:
    """Ловушка 4: текст остаётся текстом, число становится текстом без потери, недобор — причина."""
    assert normalise("007707083893", Kind.IDENTIFIER, lengths=INN_LENGTHS) == "007707083893"
    assert normalise(7707083893, Kind.IDENTIFIER, lengths=INN_LENGTHS) == "7707083893"
    assert normalise(7707083893.0, Kind.IDENTIFIER, lengths=INN_LENGTHS) == "7707083893"
    assert normalise(" 7707083893 ", Kind.IDENTIFIER, lengths=INN_LENGTHS) == "7707083893"
    assert normalise(770708389, Kind.IDENTIFIER, lengths=INN_LENGTHS) is Reason.LEADING_ZERO_LOST
    assert normalise(7707083893, Kind.IDENTIFIER) == "7707083893", "без длин недобор не проверяется"
    # Порча видна ТОЛЬКО в форме, которую Excel пишет в CSV («7,70708E+09» —
    # текст), либо в дробной части: целый float неотличим от целого числа.
    assert normalise("7,70708E+09", Kind.IDENTIFIER, lengths=INN_LENGTHS) is Reason.NUMBER_MANGLED
    assert normalise(7707083893.5, Kind.IDENTIFIER) is Reason.NUMBER_MANGLED


def test_dates_come_from_excel_as_midnight_datetimes_and_from_csv_as_text() -> None:
    assert normalise(datetime(2026, 1, 15, 0, 0), Kind.DATE) == date(2026, 1, 15)
    assert normalise(datetime(2026, 1, 15, 9, 30), Kind.DATE) == datetime(2026, 1, 15, 9, 30)
    assert normalise(date(2026, 1, 15), Kind.DATE) == date(2026, 1, 15)
    assert normalise("2026-01-15", Kind.DATE) == date(2026, 1, 15)
    assert normalise("15.01.2026", Kind.DATE) == date(2026, 1, 15)
    assert normalise("вчера", Kind.DATE) is Reason.NOT_A_DATE


def test_amounts_become_decimal_in_either_notation() -> None:
    assert normalise(450000, Kind.AMOUNT) == Decimal("450000")
    assert normalise(4500.5, Kind.AMOUNT) == Decimal("4500.5")
    assert normalise("450 000,50", Kind.AMOUNT) == Decimal("450000.50")
    assert normalise("450000.50", Kind.AMOUNT) == Decimal("450000.50")
    assert normalise("450 000,50", Kind.AMOUNT) == Decimal("450000.50")
    assert normalise("много", Kind.AMOUNT) is Reason.NOT_A_NUMBER


def test_text_is_stripped_and_non_text_is_rendered_as_text() -> None:
    assert normalise("  ООО «Ромашка»  ", Kind.TEXT) == "ООО «Ромашка»"
    assert normalise(42, Kind.TEXT) == "42"


# --------------------------------------------------------------------------
# Инвариант сводки — свойство
# --------------------------------------------------------------------------


@given(
    count=st.integers(min_value=0, max_value=60),
    problem_rows=st.sets(st.integers(min_value=-5, max_value=70)),
    matched=st.sets(st.integers(min_value=-5, max_value=70)),
)
@settings(max_examples=200)
def test_the_three_numbers_of_the_summary_always_add_up_to_the_row_count(
    count: int, problem_rows: set[int], matched: set[int]
) -> None:
    """Классификатор, теряющий строку, прячет её: на экране файл выглядит короче."""
    rows = [Row(number, ("x",)) for number in range(2, 2 + count)]
    problems = [RowProblem(number, Reason.EMPTY_REQUIRED) for number in problem_rows]
    summary = summarise(rows, problems, matched)
    assert isinstance(summary, ImportSummary)
    assert summary.will_create + summary.will_match + summary.will_skip == len(rows)
    assert min(summary.will_create, summary.will_match, summary.will_skip) >= 0


def test_a_problem_beats_a_match_and_a_match_beats_creation() -> None:
    rows = [Row(2, ("a",)), Row(3, ("b",)), Row(4, ("c",))]
    summary = summarise(rows, [RowProblem(3, Reason.EMPTY_REQUIRED)], matched={3, 4})
    assert summary == ImportSummary(will_create=1, will_match=1, will_skip=1)


# --------------------------------------------------------------------------
# Канарейка чистоты
# --------------------------------------------------------------------------


def _imports_of(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _forbidden_in(path: Path) -> list[str]:
    return [
        name
        for name in _imports_of(path)
        if any(name == root or name.startswith(f"{root}.") for root in FORBIDDEN_IMPORTS)
    ]


def test_the_parse_module_is_pure() -> None:
    assert _forbidden_in(PARSE_SOURCE) == []


def test_the_purity_canary_catches_a_planted_import_and_ignores_a_docstring(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text("from openpyxl import load_workbook\nimport corecrm.adapters.db\n", "utf-8")
    assert _forbidden_in(planted) == ["openpyxl", "corecrm.adapters.db"]

    prose = tmp_path / "prose.py"
    prose.write_text('"""Здесь нет import openpyxl — только слова."""\nimport csv\n', "utf-8")
    assert _forbidden_in(prose) == []
