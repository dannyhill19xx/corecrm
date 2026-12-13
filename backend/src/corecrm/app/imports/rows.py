"""Что именно продукт читает из файла: закрытый перечень колонок и их правила.

МОДУЛЬ ЧИСТЫЙ. Ни SQL, ни ``UnitOfWork``, ни ``openpyxl``, ни ``pydantic``:
разметка колонок — арифметика над уже разобранной таблицей, и проверять её на
живом PostgreSQL значило бы платить контейнером за то, что проверяется списком
словарей (дословный довод ``app/custom_fields.py:13-16``).

ПЕРЕЧЕНЬ ЗАКРЫТ, И ЗАГОЛОВКИ СОВПАДАЮТ С ВЫГРУЗКОЙ ТАМ, ГДЕ ПРЕДМЕТ ТОТ ЖЕ
---------------------------------------------------------------------------

«Клиент» и «Юрлицо» — те же слова, что пишет выгрузка списка клиентов
(:data:`~corecrm.app.queries.clients.CLIENT_EXPORT_HEADER`), и это не
совпадение: круг «выгрузил → поправил → залил» (решение 8 владельца) обязан
замыкаться на ЗАГОЛОВКАХ так же, как он замыкается на кодировке. Расхождение в
слове означало бы, что продукт не принимает собственный файл, и обнаружилось бы
это у заказчика.

**Чужие колонки ИГНОРИРУЮТСЯ, а не отвергаются.** Выгрузка пишет «ИНН»,
«Ответственный» и «Последняя активность», которых импорт не читает; файл
заказчика несёт что угодно ещё. Отвергать файл за лишнюю колонку значило бы
сделать собственную выгрузку незаливаемой.

**«ИНН» НЕ ЧИТАЕТСЯ, и это объявленная заглушка, а не пропуск.** У закрытого
перечня причин (:class:`~corecrm.app.imports.parse.Reason`, план ``10-08``) нет
причины «контрольная сумма не сошлась», а расширять перечень внутри плана,
который его ПОТРЕБЛЯЕТ, значит менять правило и его потребителя одной правкой.
Преемник назван в ``deferred-items.md`` (``D-10-17``).

ЛИЦО БЕЗ ИМЕНИ В ПРОДУКТЕ НЕ СУЩЕСТВУЕТ — И ОТСЮДА ПРАВИЛО ЗАПАСНОГО ИМЕНИ
---------------------------------------------------------------------------

``public.contact.full_name`` объявлена ``not null`` (ревизия ``0003``), а
identity висит на ЛИЦЕ, не на карточке. Значит строка файла с почтой, но без
названного человека, обязана получить лицо — иначе identity записать некуда, и
эта же строка не совпадёт с карточкой при следующей заливке. Запасное имя —
название из колонки «Клиент»: оно честнее пустого и честнее выдуманного, и
человек в карточке увидит ровно то, что было в файле.

ОБЯЗАТЕЛЬНАЯ КОЛОНКА РОВНО ОДНА
-------------------------------

Без названия строка не становится карточкой ничем; всё остальное — почта,
телефон, логин, лицо, юрлицо — законно пусто (D-06: пустая должность —
законное состояние). Отсутствие колонки «Клиент» — отказ уровня ФАЙЛА, а не
строки: сообщать про каждую из 50 000 строк, что у неё нет названия, значит не
сообщать ничего.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from corecrm.app.imports.match import RowIdentities
from corecrm.app.imports.parse import Kind, Reason, Row, RowProblem, Table, normalise

__all__ = [
    "COLUMNS",
    "MISSING_COLUMN",
    "Column",
    "MissingColumn",
    "PlannedRow",
    "ReadPlan",
    "plan_rows",
]


@dataclass(frozen=True, slots=True)
class Column:
    """Колонка файла: машинный ключ, слово заголовка и правило нормализации."""

    key: str
    label: str
    kind: Kind
    required: bool = False


#: Закрытый перечень. Порядок — порядок в файле выгрузки и в заголовке примера
#: ``10-UI-SPEC``; читатель сопоставляет колонки ПО СЛОВУ, а не по месту.
COLUMNS: Final[tuple[Column, ...]] = (
    Column("name", "Клиент", Kind.TEXT, required=True),
    Column("legal_name", "Юрлицо", Kind.TEXT),
    Column("email", "Почта", Kind.TEXT),
    # Телефон — ИДЕНТИФИКАТОР, а не текст, и это несущее различие: Excel на
    # стороне заказчика сохраняет «+7 495…» числом и теряет ведущий ноль, а
    # длинный номер пишет научной записью. Оба случая обязаны стать ПРИЧИНОЙ
    # отказа строки, а не тихо приехать испорченным значением (``Ловушка 4``).
    Column("phone", "Телефон", Kind.IDENTIFIER),
    Column("account", "Логин", Kind.TEXT),
    Column("contact_name", "Контактное лицо", Kind.TEXT),
)

#: Отказ уровня ФАЙЛА: обязательной колонки нет. Слово одно и с сервера.
MISSING_COLUMN: Final = "В файле нет колонки «{label}»: без неё строка не станет карточкой"


class MissingColumn(ValueError):
    """Обязательной колонки нет — отказ уровня файла, а не строки."""

    def __init__(self, label: str) -> None:
        super().__init__(MISSING_COLUMN.format(label=label))
        self.label = label


@dataclass(frozen=True, slots=True)
class PlannedRow:
    """Строка файла, приведённая к полям продукта. Намерение, ещё не запись.

    ``contact_name`` уже разрешён: пустое имя человека заменено названием
    карточки (довод — в заголовке модуля). Пустые идентичности остаются
    ``None``: «нет почты» и «почта пустой строкой» — одно и то же, и различать
    их дальше по пути было бы вторым правилом.
    """

    row: int
    name: str
    legal_name: str
    contact_name: str
    email: str | None
    phone: str | None
    account: str | None

    def identities(self) -> RowIdentities:
        """Идентичности строки в том виде, в каком их ищет сопоставление."""
        return RowIdentities(row=self.row, email=self.email, phone=self.phone, account=self.account)


@dataclass(frozen=True, slots=True)
class ReadPlan:
    """Что файл говорит: применимые строки, отказы и вход сопоставления.

    ``row_count`` — число строк ФАЙЛА без заголовка, и держится оно здесь, а не
    считается потребителем: сумма трёх чисел сводки сверяется именно с ним.
    """

    row_count: int
    rows: tuple[PlannedRow, ...]
    problems: tuple[RowProblem, ...]

    def identities(self) -> tuple[RowIdentities, ...]:
        return tuple(row.identities() for row in self.rows)


def _index_of(header: Sequence[str]) -> dict[str, int]:
    """Колонка → её место, ПО СЛОВУ и без учёта регистра и краевых пробелов.

    Первое вхождение побеждает: файл с двумя колонками «Почта» читается по
    левой, а не отвергается. Отвергать значило бы уронить заливку из-за
    дубля, который человек видит и может поправить, — но узнал бы он об этом
    только из отказа без номера строки.
    """
    seen: dict[str, int] = {}
    for position, cell in enumerate(header):
        word = cell.strip().casefold()
        if word and word not in seen:
            seen[word] = position
    return {
        column.key: seen[column.label.casefold()]
        for column in COLUMNS
        if column.label.casefold() in seen
    }


def _cell(row: Row, places: dict[str, int], key: str) -> object:
    place = places.get(key)
    if place is None or place >= len(row.values):
        return None
    return row.values[place]


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def plan_rows(table: Table) -> ReadPlan:
    """Таблица файла → применимые строки и отказы. Одна причина на строку.

    **Первая причина побеждает**, и это не лень: строка с пустым названием и
    испорченным телефоном не загрузится по любой из двух, а отчёт с двумя
    строками про одну строку файла человек читает как две проблемы.

    Отсутствие обязательной колонки поднимает :class:`MissingColumn` — отказ
    уровня ФАЙЛА: 50 000 одинаковых строк отчёта не сообщают ничего.
    """
    places = _index_of(table.header)
    for column in COLUMNS:
        if column.required and column.key not in places:
            raise MissingColumn(column.label)

    rows: list[PlannedRow] = []
    problems: list[RowProblem] = []
    for row in table.rows:
        values: dict[str, str | None] = {}
        reason: Reason | None = None
        for column in COLUMNS:
            normalised = normalise(
                _cell(row, places, column.key), column.kind, required=column.required
            )
            if isinstance(normalised, Reason):
                reason = normalised
                break
            values[column.key] = None if normalised is None else str(normalised)
        if reason is not None:
            problems.append(RowProblem(row.number, reason))
            continue
        name = values["name"]
        assert name is not None  # required: пустое имя уже стало причиной выше
        rows.append(
            PlannedRow(
                row=row.number,
                name=name,
                legal_name=values.get("legal_name") or name,
                contact_name=values.get("contact_name") or name,
                email=_text(values.get("email")),
                phone=_text(values.get("phone")),
                account=_text(values.get("account")),
            )
        )
    return ReadPlan(row_count=len(table.rows), rows=tuple(rows), problems=tuple(problems))
