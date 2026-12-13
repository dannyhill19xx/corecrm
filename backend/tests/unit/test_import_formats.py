"""Форматы импорта: опознание XLSX по ЦЕНТРАЛЬНОМУ КАТАЛОГУ, а не по первому куску.

**Дефект существующего кода предъявляется здесь, а не описывается.** ``sniff()``
документов (``app/documents/formats.py``) опознаёт OOXML по ``PK\\x03\\x04`` плюс
подстроке имени внутри архива и ищет её в ПЕРВОМ куске потока —
``CHUNK_BYTES = 1 МиБ`` (``api/documents.py``). Замер ``10-RESEARCH § 1.4,
Ловушка 2``: в XLSX на 50 000 строк ``xl/workbook.xml`` лежит на смещении
**6 584 727** — за пределами куска. Причина не случайна: writer'ы кладут данные
листов первыми, а книгу — в хвост, значит смещение растёт вместе с файлом
ВСЕГДА, и порог проходится примерно на 8 000 строк. Симптом — «маленький файл
принимается, большой отвергается как неподдерживаемый», и отказ выглядит
исправным.

Узел собирает такой файл КОНСТРУКЦИЕЙ (лист первым, книга последней, лист
длиннее куска), а не файлом на 50 000 строк: замер — довод, узел обязан быть
быстрым и детерминированным (``ZIP_STORED``: смещение маркера считается, а не
получается). **И утверждает измеренное смещение ``> 1 << 20`` ВНУТРИ себя:**
узел, у которого маркер случайно оказался ближе, зелен по построению и об этом
не скажет.

Второй замер держится УЗЛОМ, а не памятью исполнителя: ``read_only=True`` даёт
16,55 МиБ против 245,43 МиБ обычного режима на 50 000 строк (``10-RESEARCH
§ 1.3``). Узел ДВОЙНОЙ, и обе половины обязательны: (а) разбор исходника
читателя утверждает, что вызов несёт ``read_only=True`` и ``data_only=False``;
(б) ``tracemalloc`` на сгенерированном файле в 5 000 строк — пик не выше
объявленного потолка. Одна половина без второй бесполезна: (а) зелена у
реализации, которая флаг передаёт и всё равно читает всё, (б) зелена на
маленьком файле у любой реализации — поэтому потолок (б) поставлен МЕЖДУ двумя
измеренными режимами, а не «с запасом».

Третье — слой. ``openpyxl`` живёт ровно в ``adapters/xlsx_reader.py`` и запрещён
контракту ``import-linter`` для ``app`` и ``domain`` (форма соседей: почта
``03-05``, телефония ``09-07``). Узел читает список запретов из ``pyproject`` и
переписывает импорты дерева синтаксически (``ast``), а не грепом: докстроки
называют пакет по имени, и греп краснел бы на верном дереве.
"""

from __future__ import annotations

import ast
import io
import tomllib
import tracemalloc
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.api.documents import CHUNK_BYTES
from corecrm.app.documents.formats import _ZIP_SIGNATURE
from corecrm.app.imports.formats import (
    ACCEPTED,
    CSV_CODECS,
    CSV_MIME,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    MAX_UNPACKED_BYTES,
    WORKBOOK_MARKER,
    XLSX_MIME,
    Formula,
    UnpackedTooLarge,
    accepted_mimes,
    recognise,
    unpacked_bytes,
)

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
PYPROJECT: Final[Path] = BACKEND_ROOT / "pyproject.toml"
SOURCE_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"
READER_SOURCE: Final[Path] = SOURCE_ROOT / "adapters" / "xlsx_reader.py"

#: Единственный модуль дерева, которому разрешён ``openpyxl``.
READER_MODULE: Final = "corecrm.adapters.xlsx_reader"

#: Потолок пика ``tracemalloc`` для 5 000 строк потоковым читателем. Два замера
#: на этой машине: ``10-RESEARCH § 1.3`` — ``read_only=True`` **9,69 МиБ**,
#: ``read_only=False`` **32,81 МиБ**; пересъёмка планом ``10-08`` потоковым
#: потреблением без ``list()`` — **1,21 МиБ** против **24,55 МиБ**. Потолок
#: стоит МЕЖДУ большим из потоковых и меньшим из обычных, а не «с запасом от
#: меньшего»: половина (б) обязана краснеть на обычном режиме, иначе она ничего
#: не держит.
READ_ONLY_PEAK_CEILING: Final = 16 * 1024 * 1024

#: Размер листа синтетического файла: кусок приёмника плюс запас. Лист лежит
#: ПЕРВЫМ, книга — ПОСЛЕ него, ровно как у всякого writer'а; значит маркер
#: обязан оказаться за границей куска.
_SHEET_BYTES: Final = CHUNK_BYTES + 4096

_ROWS: Final = 5_000
_COLUMNS: Final = (
    "Имя",
    "ИНН",
    "Почта",
    "Телефон",
    "Город",
    "Сайт",
    "Комментарий",
    "Менеджер",
    "Сумма",
    "Стадия",
    "Дата",
    "Метка",
)


def _ooxml(marker: str, sheet_bytes: int) -> bytes:
    """OOXML-контейнер: лист первым, маркер книги — в хвост.

    ``ZIP_STORED`` намеренно: у сжатого листа размер зависит от содержимого,
    у хранимого — равен ``sheet_bytes`` байт в байт, и смещение маркера
    вычислимо, а не «обычно больше».
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"\0" * sheet_bytes)
        archive.writestr(marker, b"<workbook/>")
        archive.writestr("[Content_Types].xml", b"<Types/>")
    return buffer.getvalue()


def _first_chunk_rule(head: bytes) -> str | None:
    """Приём ``sniff()`` документов, применённый к маркеру книги.

    Это НЕ реализация продукта, а воспроизведение существующего правила —
    сигнатура zip плюс подстрока имени в первом куске, — чтобы узел показал,
    что именно оно не видит, а центральный каталог видит.
    """
    if head.startswith(_ZIP_SIGNATURE) and WORKBOOK_MARKER.encode() in head:
        return XLSX_MIME
    return None


def _workbook(path: Path, rows: int) -> Path:
    """Файл на ``rows`` строк тем же генератором, что у замера § 1.3."""
    from openpyxl import Workbook  # тестовый генератор, не продукт: пакет — только здесь

    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    sheet.append(list(_COLUMNS))
    for index in range(rows):
        sheet.append(
            [
                f"ООО «Ромашка-{index}»",
                f"77{index:08d}",
                f"client{index}@example.ru",
                f"+7 (999) {index % 1000:03d}-00-00",
                "Москва",
                "https://example.ru",
                "Долгий комментарий менеджера про клиента и его особенности",
                "Иванова А. П.",
                index * 100,
                "Новая",
                "2026-01-15",
                "импорт",
            ]
        )
    book.save(path)
    return path


# --------------------------------------------------------------------------
# Дефект: маркер книги за границей первого куска
# --------------------------------------------------------------------------


def test_the_workbook_marker_of_a_real_sized_xlsx_lies_past_the_first_chunk(
    tmp_path: Path,
) -> None:
    """Правило «подстрока в первом куске» файл НЕ видит; центральный каталог — видит.

    Смещение утверждается ВНУТРИ узла: узел на файле, где маркер случайно лёг
    в первый мегабайт, зелен по построению и об этом не сказал бы.
    """
    data = _ooxml(WORKBOOK_MARKER, _SHEET_BYTES)
    offset = data.index(WORKBOOK_MARKER.encode())
    assert offset > 1 << 20, f"маркер на смещении {offset} — ВНУТРИ первого куска, узел холост"
    assert offset > CHUNK_BYTES, (offset, CHUNK_BYTES)

    head = data[:CHUNK_BYTES]
    assert _first_chunk_rule(head) is None, (
        f"подстрочный приём нашёл маркер на смещении {offset} — он не должен был"
    )

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert WORKBOOK_MARKER in archive.namelist()

    path = tmp_path / "big.xlsx"
    path.write_bytes(data)
    assert recognise(path) == XLSX_MIME, f"центральный каталог не опознал файл (смещение {offset})"


def test_a_small_xlsx_is_recognised_by_both_rules_which_is_why_the_defect_hid(
    tmp_path: Path,
) -> None:
    """На маленьком файле оба приёма согласны — ровно поэтому дефект не был виден."""
    data = _ooxml(WORKBOOK_MARKER, 4096)
    offset = data.index(WORKBOOK_MARKER.encode())
    assert offset < CHUNK_BYTES, offset
    assert _first_chunk_rule(data[:CHUNK_BYTES]) == XLSX_MIME

    path = tmp_path / "small.xlsx"
    path.write_bytes(data)
    assert recognise(path) == XLSX_MIME


def test_a_container_without_a_workbook_is_not_an_xlsx(tmp_path: Path) -> None:
    """Zip — ещё не XLSX: DOCX того же семейства даёт ``None``."""
    path = tmp_path / "letter.xlsx"
    path.write_bytes(_ooxml("word/document.xml", 4096))
    assert recognise(path) is None


def test_a_zip_signature_alone_does_not_open_a_broken_archive(tmp_path: Path) -> None:
    """Файл с ``PK\\x03\\x04`` в голове и мусором дальше — ``None``, а не исключение."""
    path = tmp_path / "broken.xlsx"
    path.write_bytes(_ZIP_SIGNATURE + b"\0" * 4096)
    assert recognise(path) is None


# --------------------------------------------------------------------------
# CSV: сигнатуры нет, правило — декодируемость
# --------------------------------------------------------------------------


def test_csv_is_recognised_by_decodability_in_either_declared_codec(tmp_path: Path) -> None:
    """У CSV сигнатуры нет: текст в любой из ДВУХ объявленных кодировок — CSV."""
    with_bom = tmp_path / "export.csv"
    with_bom.write_bytes("Имя;ИНН\nООО «Ромашка»;7707083893\n".encode("utf-8-sig"))
    assert recognise(with_bom) == CSV_MIME

    excel_ru = tmp_path / "excel.csv"
    excel_ru.write_bytes("Имя;ИНН\nООО «Ромашка»;7707083893\n".encode("cp1251"))
    assert recognise(excel_ru) == CSV_MIME


def test_binary_and_undecodable_files_are_not_csv(tmp_path: Path) -> None:
    """Нулевой байт — не текст; байт вне обеих кодировок — не текст."""
    binary = tmp_path / "blob.csv"
    binary.write_bytes(b"Name;INN\n\0\0\0\0")
    assert recognise(binary) is None

    # 0x98 — единственный неопределённый байт cp1251; в UTF-8 одиночный
    # продолжающий байт невалиден. Файл не декодируется НИ ОДНОЙ из двух.
    foreign = tmp_path / "foreign.csv"
    foreign.write_bytes(b"Name;INN\n\x98\x98\n")
    assert recognise(foreign) is None


def test_the_fallback_codec_is_exactly_one_and_utf8_sig_goes_first() -> None:
    """Решение открытого вопроса 4: ``utf-8-sig`` первым, ``cp1251`` — единственный запасной."""
    assert CSV_CODECS == ("utf-8-sig", "cp1251"), CSV_CODECS


# --------------------------------------------------------------------------
# Каталог форматов и потолки
# --------------------------------------------------------------------------


def test_accepted_is_exactly_csv_and_xlsx() -> None:
    assert [item.mime for item in ACCEPTED] == [CSV_MIME, XLSX_MIME]
    assert [item.extension for item in ACCEPTED] == [".csv", ".xlsx"]
    assert accepted_mimes() == frozenset({CSV_MIME, XLSX_MIME})
    for item in ACCEPTED:
        assert item.label, item


def test_the_ceilings_are_declared_numbers() -> None:
    """Три потолка объявлены числами, и распакованный — выше принятого."""
    assert MAX_IMPORT_BYTES == 20 * 1024 * 1024
    assert MAX_IMPORT_ROWS == 50_000
    assert MAX_UNPACKED_BYTES > MAX_IMPORT_BYTES


def test_unpacked_bytes_is_the_sum_of_the_central_directory(tmp_path: Path) -> None:
    """Сумма ``file_size`` записей — без распаковки хоть одной из них."""
    path = tmp_path / "sizes.xlsx"
    path.write_bytes(_ooxml(WORKBOOK_MARKER, 4096))
    with zipfile.ZipFile(path) as archive:
        expected = sum(info.file_size for info in archive.infolist())
    assert unpacked_bytes(path) == expected == 4096 + len(b"<workbook/>") + len(b"<Types/>")


# --------------------------------------------------------------------------
# Читатель: двойной узел read_only, формулы, типы, потолок ДО открытия книги
# --------------------------------------------------------------------------


def _load_workbook_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "load_workbook")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "load_workbook")
        )
    ]


def test_the_reader_opens_the_book_read_only_and_keeps_formulas_by_source() -> None:
    """Половина (а): разбор исходника — ``read_only=True`` и ``data_only=False`` в вызове."""
    tree = ast.parse(READER_SOURCE.read_text(encoding="utf-8"))
    calls = _load_workbook_calls(tree)
    assert len(calls) == 1, f"вызовов load_workbook: {len(calls)}, ожидался ровно один"
    keywords = {
        keyword.arg: keyword.value.value
        for keyword in calls[0].keywords
        if isinstance(keyword.value, ast.Constant)
    }
    assert keywords.get("read_only") is True, keywords
    assert keywords.get("data_only") is False, keywords


@pytest.mark.slow
def test_the_reader_peak_on_five_thousand_rows_stays_under_the_ceiling(tmp_path: Path) -> None:
    """Половина (б): ``tracemalloc`` на 5 000 строк — пик ниже потолка между режимами.

    ``slow`` — по замеру, а не по ощущению: чтение 5 000 строк стоит 3,69 с,
    под ``tracemalloc`` — 14,45 с (профилировщик даёт четырёхкратный оверхед,
    ``10-RESEARCH § 1.3`` предупреждал о нём), плюс 2,86 с генерации. В бюджет
    быстрой полосы (19 с на ВЕСЬ бэкенд) один такой узел не помещается. Половина
    (а) остаётся в быстрой полосе: флаг сторожится на каждом прогоне, память —
    на полном.
    """
    from corecrm.adapters.xlsx_reader import read_rows

    path = _workbook(tmp_path / "five_thousand.xlsx", _ROWS)

    tracemalloc.start()
    try:
        count = sum(1 for _ in read_rows(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert count == _ROWS + 1, count
    assert peak < READ_ONLY_PEAK_CEILING, (
        f"пик {peak / (1 << 20):.2f} МиБ ≥ потолка {READ_ONLY_PEAK_CEILING / (1 << 20):.0f} МиБ"
    )


def test_a_formula_cell_arrives_as_a_formula_marker_not_as_empty_and_not_as_text(
    tmp_path: Path,
) -> None:
    """Ловушка 1: книга не от Excel кэша не несёт; формула обязана приехать ФОРМУЛОЙ."""
    from openpyxl import Workbook

    from corecrm.adapters.xlsx_reader import read_rows

    book = Workbook()
    sheet = book.active
    sheet["A1"] = "Имя"
    sheet["B1"] = "Сумма"
    sheet["A2"] = "ООО «Ромашка»"
    sheet["B2"] = "=1+1"
    path = tmp_path / "formula.xlsx"
    book.save(path)

    rows = list(read_rows(path))
    assert rows[0] == ("Имя", "Сумма")
    assert rows[1] == ("ООО «Ромашка»", Formula("=1+1")), rows[1]


def test_the_reader_returns_excel_types_untouched(tmp_path: Path) -> None:
    """Ловушка 4: типы приезжают из Excel — читатель их НЕ нормализует, это дело разбора."""
    from datetime import date, datetime

    from openpyxl import Workbook

    from corecrm.adapters.xlsx_reader import read_rows

    book = Workbook()
    sheet = book.active
    sheet.append(["ИНН как текст", "ИНН как число", "Дата"])
    sheet.append(["007707083893", 7707083893, date(2026, 1, 15)])
    path = tmp_path / "types.xlsx"
    book.save(path)

    _, row = list(read_rows(path))
    assert row == ("007707083893", 7707083893, datetime(2026, 1, 15, 0, 0)), row


def test_the_unpacked_ceiling_is_checked_before_any_book_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zip-бомба под видом XLSX: отказ ДО ``load_workbook``, а не после распаковки."""
    from corecrm.adapters import xlsx_reader

    path = tmp_path / "bomb.xlsx"
    path.write_bytes(_ooxml(WORKBOOK_MARKER, 4096))

    def _must_not_open(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("книга открыта до проверки потолка")

    monkeypatch.setattr(xlsx_reader, "load_workbook", _must_not_open)
    monkeypatch.setattr(xlsx_reader, "MAX_UNPACKED_BYTES", 1000)

    with pytest.raises(UnpackedTooLarge):
        next(iter(xlsx_reader.read_rows(path)))


# --------------------------------------------------------------------------
# Слой: openpyxl — только adapters
# --------------------------------------------------------------------------


def _forbidden_for_app() -> list[str]:
    with PYPROJECT.open("rb") as handle:
        contracts = tomllib.load(handle)["tool"]["importlinter"]["contracts"]
    for contract in contracts:
        if contract.get("type") == "forbidden" and "corecrm.app" in contract.get(
            "source_modules", []
        ):
            return list(contract["forbidden_modules"])
    raise AssertionError("контракт «app не импортирует инфраструктуру» не найден")


def _imports_of(path: Path) -> Iterator[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def _modules_importing(package: str) -> set[str]:
    found: set[str] = set()
    for path in SOURCE_ROOT.rglob("*.py"):
        if any(name == package or name.startswith(f"{package}.") for name in _imports_of(path)):
            relative = path.relative_to(SOURCE_ROOT.parent).with_suffix("")
            found.add(".".join(relative.parts))
    return found


def test_openpyxl_is_forbidden_to_app_by_the_contract() -> None:
    """Строка в ``forbidden_modules`` — предмет этого плана, не следствие чужого."""
    assert "openpyxl" in _forbidden_for_app()


def test_openpyxl_lives_in_exactly_one_module_and_that_module_is_the_reader() -> None:
    """Перепись импортов дерева синтаксически: единственный дом — ``adapters/xlsx_reader.py``."""
    assert _modules_importing("openpyxl") == {READER_MODULE}


def test_the_import_census_actually_sees_a_planted_import(tmp_path: Path) -> None:
    """Канарейка переписи: читатель, слепой к подсадке, объявил бы чистым что угодно."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        '"""Докстрока говорит import openpyxl, и это не импорт."""\n'
        "from openpyxl.reader.excel import load_workbook\n",
        encoding="utf-8",
    )
    names = list(_imports_of(planted))
    assert names == ["openpyxl.reader.excel"], names

    clean = tmp_path / "clean.py"
    clean.write_text('"""import openpyxl — только в докстроке."""\n', encoding="utf-8")
    assert list(_imports_of(clean)) == []
