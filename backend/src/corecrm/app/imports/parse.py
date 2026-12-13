"""Разбор файла импорта — ЧИСТЫЙ слой над ОБОИМИ форматами.

Вход — байты CSV либо уже прочитанные строки XLSX (``adapters/xlsx_reader.py``),
выход — заголовок, нумерованные строки, нормализованные значения и причины
отказа. ``csv``, ``decimal``, ``datetime`` из stdlib; ни ``openpyxl``, ни
``psycopg``, ни ``pydantic`` — канарейка ``tests/unit/test_import_parse.py``
читает импорты синтаксически. Разделение с читателем несущее: разбор ничего не
знает о том, из какого файла приехала строка, читатель ничего не знает о том,
что с ней будет.

КОДИРОВКА: ``utf-8-sig`` ПЕРВЫМ, И ЭТО ЗАМЕР
--------------------------------------------

Тот же BOM ``EF BB BF``, который продукт пишет выгрузкой (решение 8 владельца),
приезжает обратно кругом «выгрузил → поправил → залил». Замер
``10-RESEARCH § 3.5``::

    raw.decode("utf-8")      →  первый заголовок = '\\ufeffИмя'   # склеен с BOM
    raw.decode("utf-8-sig")  →  первый заголовок = 'Имя'         # верно

Наивный ``utf-8`` не сопоставит колонку и объявит обязательное поле
отсутствующим НА ФАЙЛЕ, КОТОРЫЙ ПРОДУКТ САМ ЖЕ И ВЫДАЛ, — и отказ при этом
выглядит исправно. Снятие BOM делается КОДЕКОМ, а не проверкой
``startswith("\\ufeff")``: ручная проверка живёт до первого чтения кусками, где
BOM оказывается разрезан границей куска.

ОДИН ЗАПАСНОЙ ПУТЬ, И ОН ОБЪЯВЛЕН (открытый вопрос 4 — решён)
--------------------------------------------------------------

Порядок проб — :data:`~corecrm.app.imports.formats.CSV_CODECS`, и живёт он в
каталоге форматов, потому что «в каких кодировках принимается CSV» — свойство
формата; этот модуль его ПРИМЕНЯЕТ. Записей ровно две: после провала UTF-8
пробуется **``cp1251``** — кодировка, в которой Excel русской локали сохраняет
«CSV (разделители — запятые)» по умолчанию. Второго запасного пути нет,
автоопределения нет (оно требует зависимости, которой в дереве нет), и при
провале обоих — :class:`UndecodableFile` СО СЛОВОМ, а не тихая подмена
символов. Цена решения: файл в ``koi8-r`` или ``cp866`` отвергается — Excel
таких не пишет, а «принимаем что угодно» означало бы «покажем что попало».

РАЗДЕЛИТЕЛЬ: ОБА, ПО ПОДСЧЁТУ В ПЕРВОЙ СТРОКЕ, НИЧЬЯ — НАШ
----------------------------------------------------------

Выгрузка пишет ``;`` (``10-RESEARCH``, A3: системный разделитель русской
локали), сторонний файл может нести ``,``. :func:`detect_delimiter` считает
оба в СТРОКЕ ЗАГОЛОВКА и берёт тот, которого больше; ничья (в том числе
0 : 0 — файл с одной колонкой) отдаёт ``;``, то есть наш собственный формат.
Не ``csv.Sniffer``: он гадает по образцу и меняет решение от файла к файлу;
подсчёт в заголовке детерминирован и объясним. Запятая внутри значения
заголовка («Город, область») ``;`` не перевесит — их одна против нескольких.

ЗАПИСИ — ``csv.reader`` ИЗ stdlib, НОМЕР — ФИЗИЧЕСКАЯ СТРОКА ФАЙЛА
------------------------------------------------------------------

Своего разбора нет и не будет: кавычка внутри значения, перевод строки внутри
значения и разделитель внутри значения — три случая, каждый молчит, и ``split``
порвёт комментарий с переводом строки, то есть ровно то поле, которое заказчик
заполняет длиннее всех. Номер строки — ФИЗИЧЕСКАЯ строка файла, на которой
запись НАЧАЛАСЬ (P10-18: человек пойдёт править файл, а не отчёт), и для
записи, занявшей две строки, следующая нумеруется через одну. Для XLSX номер —
индекс строки листа; заголовок в обоих случаях — строка 1.

НОРМАЛИЗАЦИЯ ТИПОВ — ОБЩИЙ СЛОЙ, А НЕ ВЕТКА ЧИТАТЕЛЯ
----------------------------------------------------

Типы приезжают из Excel, а не из текста (``Ловушка 4``): ``date`` читается как
``datetime`` с нулевым временем, ``7707083893`` — как ``int``,
``"007707083893"`` — как ``str``. CSV этой проблемы не имеет (там всё текст) и
имеет свою: Excel при сохранении пишет ``7,70708E+09``. Правила одни на оба
формата (:func:`normalise`), иначе одно поле получило бы два правила:

* ``datetime`` с нулевым временем ⇒ ``date``; с ненулевым — остаётся моментом;
* идентификатор (ИНН, телефон) из ``int`` ⇒ строка без потери; число КОРОЧЕ
  любой объявленной длины ⇒ :attr:`Reason.LEADING_ZERO_LOST` — ноль потерян
  Excel'ем на стороне заказчика, и это ПРИЧИНА, а не тихое исправление;
  научная запись текстом или дробная часть ⇒ :attr:`Reason.NUMBER_MANGLED`;
* сумма ⇒ ``Decimal`` в любой из двух записей («450 000,50» и «450000.50»);
* формула (:class:`~corecrm.app.imports.formats.Formula`) ⇒
  :attr:`Reason.FORMULA_WITHOUT_VALUE` — при ЛЮБОМ виде поля.

ПРИЧИНЫ — ЗАКРЫТЫЙ ПЕРЕЧЕНЬ, СЛОВА НА СЕРВЕРЕ
--------------------------------------------

:class:`Reason` закрыт, :data:`REASON_LABELS` покрывает его целиком, и строка
отчёта приезжает на экран готовым словом (P10-18): словарь причин во фронтенде
был бы вторым источником правды о том, что именно отвергнул разбор. Причина
«формула без сохранённого значения» стоит ОТДЕЛЬНО от «пустого обязательного
поля», потому что подсказывает человеку другое действие (``Ловушка 1``): не
«заполните», а «замените формулу значением».

ИНВАРИАНТ СВОДКИ — СВОЙСТВО РАЗБОРА
-----------------------------------

:func:`summarise`: ``will_create + will_match + will_skip`` равно числу строк
файла для ЛЮБОГО набора строк, проблем и совпадений. Проблема побеждает
совпадение, совпадение — создание; строка с проблемой на неизвестном номере
ничего не считает. Классификатор, теряющий строку, прячет её, и на экране это
выглядит как более короткий файл — поэтому это property-узел, а не пример.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import Enum, StrEnum
from typing import Final

from corecrm.app.imports.formats import CSV_CODECS, Formula

__all__ = [
    "DELIMITERS",
    "REASON_LABELS",
    "UNDECODABLE_LABEL",
    "ImportSummary",
    "Kind",
    "Normalised",
    "Reason",
    "Row",
    "RowProblem",
    "Table",
    "UndecodableFile",
    "csv_records",
    "decode_csv",
    "detect_delimiter",
    "normalise",
    "numbered",
    "summarise",
    "table",
]

#: Разделители, В ПОРЯДКЕ ПРЕДПОЧТЕНИЯ ПРИ НИЧЬЕЙ: первый — тот, что пишет
#: наша выгрузка.
DELIMITERS: Final[tuple[str, ...]] = (";", ",")

#: Слово отказа на уровне ФАЙЛА. Без латиницы — как всякая строка интерфейса.
UNDECODABLE_LABEL: Final = (
    "Кодировка файла не распознана: сохраните файл в Юникоде и загрузите снова"
)

#: Научная запись, которой Excel портит длинные числа при сохранении в CSV:
#: «7,70708E+09» / «7.70708E+09». Запятая — десятичный знак русской локали.
_SCIENTIFIC: Final = re.compile(r"\A[+-]?\d+(?:[.,]\d+)?[eE][+-]?\d+\Z")

#: Пробелы, которыми набирают тысячи: обычный, неразрывный, узкий неразрывный.
_THOUSANDS_SPACES: Final = str.maketrans("", "", " \u00a0\u202f")

#: Форма даты, которую пишет Excel русской локали.
_RU_DATE: Final = "%d.%m.%Y"


class Reason(StrEnum):
    """Причины отказа строки — закрытый перечень. Слова — в :data:`REASON_LABELS`."""

    FORMULA_WITHOUT_VALUE = "formula_without_value"
    EMPTY_REQUIRED = "empty_required"
    LEADING_ZERO_LOST = "leading_zero_lost"
    NUMBER_MANGLED = "number_mangled"
    NOT_A_NUMBER = "not_a_number"
    NOT_A_DATE = "not_a_date"
    #: Конфликт сопоставления (план ``10-15``, ``app/imports/match.py``): почта
    #: строки ведёт к одной карточке, телефон — к другой. Причина ОТКАЗА, а не
    #: выбор первой: две компании не сливаются молча. Живёт в ТОМ ЖЕ перечне,
    #: что отказы разбора, потому что для сводки и для экрана это одно —
    #: строка, которая не загрузится, с причиной словом.
    CONFLICTING_IDENTITIES = "conflicting_identities"


#: Слова причин — ОДИН дом, на сервере (P10-18). Каждое подсказывает действие.
REASON_LABELS: Final[Mapping[Reason, str]] = {
    Reason.FORMULA_WITHOUT_VALUE: "Формула без сохранённого значения: замените формулу значением",
    Reason.EMPTY_REQUIRED: "Пустое обязательное поле",
    Reason.LEADING_ZERO_LOST: "Потерян ведущий ноль: ячейка сохранена числом, а не текстом",
    Reason.NUMBER_MANGLED: "Число испорчено при сохранении: научная запись или дробная часть",
    Reason.NOT_A_NUMBER: "Сумма не является числом",
    Reason.NOT_A_DATE: "Дата не распознана: нужен вид ДД.ММ.ГГГГ или ГГГГ-ММ-ДД",
    Reason.CONFLICTING_IDENTITIES: (
        "Почта и телефон ведут к разным карточкам: уточните, какая из них верна"
    ),
}


class Kind(Enum):
    """Вид поля для нормализации. Четыре, и каждый — своё правило."""

    TEXT = "text"
    IDENTIFIER = "identifier"
    AMOUNT = "amount"
    DATE = "date"


#: Что отдаёт :func:`normalise`: значение, причина либо «пусто».
type Normalised = str | Decimal | date | datetime | Reason | None


class UndecodableFile(ValueError):
    """Файл не декодируется ни одной из объявленных кодировок."""

    label: Final = UNDECODABLE_LABEL

    def __init__(self) -> None:
        super().__init__(UNDECODABLE_LABEL)


@dataclass(frozen=True, slots=True)
class Row:
    """Строка файла: НОМЕР СТРОКИ ФАЙЛА и значения как приехали."""

    number: int
    values: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class RowProblem:
    """Отказ строки: номер строки ФАЙЛА и причина из закрытого перечня."""

    row: int
    reason: Reason

    @property
    def label(self) -> str:
        return REASON_LABELS[self.reason]


@dataclass(frozen=True, slots=True)
class Table:
    """Заголовок и строки — то, что видит сопоставление."""

    header: tuple[str, ...]
    rows: tuple[Row, ...]


@dataclass(frozen=True, slots=True)
class ImportSummary:
    """Три числа сводки предпросмотра. Сумма равна числу строк файла — всегда."""

    will_create: int
    will_match: int
    will_skip: int


def decode_csv(raw: bytes) -> str:
    """Текст файла: кодеки в порядке :data:`CSV_CODECS`, провал обоих — словом."""
    for codec in CSV_CODECS:
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    raise UndecodableFile()


def detect_delimiter(header_line: str) -> str:
    """Разделитель по подсчёту в строке заголовка; ничья — первый из :data:`DELIMITERS`."""
    best = DELIMITERS[0]
    best_count = header_line.count(best)
    for candidate in DELIMITERS[1:]:
        count = header_line.count(candidate)
        if count > best_count:
            best, best_count = candidate, count
    return best


def csv_records(text: str) -> Iterator[tuple[int, tuple[str, ...]]]:
    """Записи CSV с номером ФИЗИЧЕСКОЙ строки файла, где запись началась.

    Пустые физические строки (запись без единого поля) пропускаются: это не
    строка таблицы. Строка из одних пустых полей («;;») — строка, и она дойдёт
    до классификатора своими причинами.
    """
    first_line, _, _ = text.partition("\n")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=detect_delimiter(first_line))
    consumed = reader.line_num
    for record in reader:
        started_at = consumed + 1
        consumed = reader.line_num
        if not record:
            continue
        yield started_at, tuple(record)


def numbered(rows: Iterable[Sequence[object]]) -> Iterator[tuple[int, tuple[object, ...]]]:
    """Строки XLSX с номером строки листа: заголовок — 1, первая запись — 2."""
    for number, row in enumerate(rows, start=1):
        yield number, tuple(row)


def _header_cell(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def table(records: Iterable[tuple[int, Sequence[object]]]) -> Table:
    """Первая запись — заголовок (строки, обрезанные), остальные — :class:`Row` как есть."""
    iterator = iter(records)
    try:
        _, header = next(iterator)
    except StopIteration:
        return Table((), ())
    rows = tuple(Row(number, tuple(values)) for number, values in iterator)
    return Table(tuple(_header_cell(cell) for cell in header), rows)


def _is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _identifier(value: object, lengths: frozenset[int]) -> Normalised:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        return Reason.NUMBER_MANGLED if _SCIENTIFIC.match(text) else text
    if isinstance(value, float):
        if not value.is_integer():
            return Reason.NUMBER_MANGLED
        value = int(value)
    if isinstance(value, int):
        digits = str(value)
        if lengths and len(digits) < min(lengths):
            return Reason.LEADING_ZERO_LOST
        return digits
    return str(value)


def _amount(value: object) -> Normalised:
    if isinstance(value, bool):
        return Reason.NOT_A_NUMBER
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        cleaned = value.translate(_THOUSANDS_SPACES).replace(",", ".")
        try:
            return Decimal(cleaned)
        except InvalidOperation:
            return Reason.NOT_A_NUMBER
    return Reason.NOT_A_NUMBER


def _date(value: object) -> Normalised:
    if isinstance(value, datetime):
        return value.date() if value.time() == time.min else value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
        try:
            return datetime.strptime(text, _RU_DATE).date()
        except ValueError:
            return Reason.NOT_A_DATE
    return Reason.NOT_A_DATE


def normalise(
    value: object,
    kind: Kind,
    *,
    required: bool = False,
    lengths: frozenset[int] = frozenset(),
) -> Normalised:
    """Значение поля по правилам вида — либо причина, либо ``None`` для пустого.

    ``lengths`` — допустимые длины идентификатора (ИНН: 10 и 12); без них
    недобор не проверяется, потому что проверять его не с чем.
    """
    if isinstance(value, Formula):
        return Reason.FORMULA_WITHOUT_VALUE
    if _is_empty(value):
        return Reason.EMPTY_REQUIRED if required else None
    if kind is Kind.IDENTIFIER:
        return _identifier(value, lengths)
    if kind is Kind.AMOUNT:
        return _amount(value)
    if kind is Kind.DATE:
        return _date(value)
    return value.strip() if isinstance(value, str) else str(value)


def summarise(
    rows: Sequence[Row], problems: Iterable[RowProblem], matched: Collection[int]
) -> ImportSummary:
    """Три числа сводки. Проблема побеждает совпадение, совпадение — создание."""
    problem_rows = {problem.row for problem in problems}
    will_skip = sum(1 for row in rows if row.number in problem_rows)
    will_match = sum(1 for row in rows if row.number not in problem_rows and row.number in matched)
    return ImportSummary(
        will_create=len(rows) - will_skip - will_match,
        will_match=will_match,
        will_skip=will_skip,
    )
