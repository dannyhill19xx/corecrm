"""Чтение предпросмотра импорта: ВСЁ, включая срок, и НИЧЕГО не пряча.

ПРОСРОЧЕННОЕ НЕ ФИЛЬТРУЕТСЯ — ЭТО СОСТОЯНИЕ ЭКРАНА, А НЕ МУСОР
---------------------------------------------------------------

``10-UI-SPEC``, состояние 8 Экрана 37: «Предпросмотр устарел» + «Загрузите файл
заново». Экран, который ГОВОРИТ это, и экран, который просто пуст, — разные
продукты, и различает их ровно одна строка: запрос, добавивший
``expires_at > now()`` в предикат, делает состояние 8 недостижимым, а
поверхность при этом выглядит исправной. Поэтому :func:`preview` отдаёт строку
как есть и вместе с её сроком; решение «устарело» принимает тот, кто рисует.

Сметание просроченного — отдельная работа с отдельным домом
(``app/imports/sweep.py``, процесс ``corecrm sweep``), и между истечением срока
и проходом сметания строка существует и читается. Это не гонка, а объявленное
окно: срок — правило домена, а не видимость.

ПОДПИСИ ПРИЕЗЖАЮТ С СЕРВЕРА, А НЕ СОБИРАЮТСЯ ВО ФРОНТЕНДЕ
-----------------------------------------------------------

Два словаря, и оба чужие: причина отказа строки —
:data:`~corecrm.app.imports.parse.REASON_LABELS` (P10-18), причина совпадения —
:func:`~corecrm.app.imports.match.identity_label` (P10-19). В ``jsonb`` лежат
КЛЮЧИ (``reason``, ``identity_kind``), слово собирается здесь. Словарь во
фронтенде был бы вторым источником правды о том, что именно отвергнул разбор.

Вид файла (``CSV``/``XLSX``) — тоже слово с сервера: в колонке лежит MIME,
который вернуло опознание по содержимому, а на экран уезжает ``label`` из
:data:`~corecrm.app.imports.formats.ACCEPTED`. Машинное значение внутри,
человеческое снаружи — один каталог на оба.

ПОЧЕМУ ИМЯ КАРТОЧКИ ЛЕЖИТ В МЕШКЕ, А НЕ БЕРЁТСЯ СОЕДИНЕНИЕМ
------------------------------------------------------------

``matched`` — СНИМОК того, что нашло сопоставление, и живёт он 24 часа. Взять
имя соединением с ``public.client`` значило бы ответить на ДРУГОЙ вопрос: что
видит ЧИТАТЕЛЬ сейчас, а не что нашёл СОПОСТАВИТЕЛЬ тогда. Разница наблюдаема:
сопоставление идёт транзакцией тенанта (``cli._ingest_uow``, решение плана
``10-16``, записано в ``app/imports/match.py``), а чтение — видимостью
человека.

ЧТО МЕШОК ГОВОРИТ О КАРТОЧКЕ, КОТОРОЙ ЧИТАТЕЛЬ НЕ ВИДИТ (``CR-03``)
--------------------------------------------------------------------

**Сопоставитель обязан видеть весь тенант, ОТВЕТ — не обязан, и до этой правки
между ними не стояло ничего.** Мешок ``matched`` складывался транзакцией
процесса с видимостью на ВЕСЬ тенант и отдавался наружу как есть — вместе с
``client_id`` и ``client_name``. Право ``client:import`` выдано ролям ``admin``
**и** ``head`` (ревизия ``0037``), а ``head`` видит своё поддерево. Значит
``head`` одного подразделения, загрузив CSV из одной колонки «Почта» с
перебором адресов, получал подтверждение существования карточки ЧУЖОГО
подразделения, её имя и свой же адрес обратно — рабочий оракул, доступный
законным правом, живущий 24 часа и перечитываемый сколько угодно раз.

Это прямо противоречит ``D-18`` (правило 4: «нет» и «не видно» неразличимы),
соблюдённому в этой же фазе везде — ``client_merge``, ``deal_move_stage``,
``import_apply``, ``duplicates``.

**Решение: сопоставлять по тенанту, ОТВЕЧАТЬ по видимости.** Докстрока
``analyse`` называла размен «тихая дубликация против видимой строки» и не
рассматривала третий исход — он и выбран. При чтении адреса мешка сверяются с
видимостью ЧИТАТЕЛЯ (:data:`_VISIBLE_MATCHES_SQL`, ``public.client`` под её
собственными политиками), и строка невидимой карточки едет БЕЗ идентификатора и
БЕЗ имени, с нейтральной подписью, которую печатает экран.

**Число ``will_match`` при этом остаётся ВЕРНЫМ, и это несущее свойство.**
Оно отвечает на вопрос «сколько строк файла НЕ заведёт новую карточку», и ответ
на него не зависит от того, кто спрашивает: скрыв совпадение из счёта, продукт
обещал бы завести карточки, которых не заведёт. Скрывается ИМЯ И АДРЕС, а не
факт совпадения.

**Пустое имя на экране неотличимо от дефекта — поэтому его и нет.** Поля
приезжают ``null`` (а не пустой строкой), и экран печатает объявленную подпись
«совпало с карточкой вне вашей видимости»: различие между «имени нет» и «имя
пустое» выражено ТИПОМ, а не соглашением.
"""

from __future__ import annotations

import uuid
from typing import Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict, Field

from corecrm.app.imports.formats import ACCEPTED
from corecrm.app.imports.match import identity_label
from corecrm.app.imports.parse import REASON_LABELS, Reason
from corecrm.app.ports import UnitOfWork

__all__ = [
    "ImportErrorRow",
    "ImportFile",
    "ImportMatchRow",
    "PreviewView",
    "format_label",
    "preview",
]

#: Вид файла словом — по MIME, который вернуло опознание. Неизвестный MIME
#: печатается как есть: выдуманное слово соврало бы, а пустое исчезло бы.
_LABELS: Final[dict[str, str]] = {item.mime: item.label for item in ACCEPTED}


def format_label(mime: str) -> str:
    """``application/vnd…sheet`` → ``XLSX``. Один каталог на ручку и на экран."""
    return _LABELS.get(mime, mime)


class ImportFile(BaseModel):
    """Файл, из которого собран предпросмотр. Печатает существующий ``formatBytes``."""

    model_config = ConfigDict(frozen=True)

    name: str
    size_bytes: int
    format: str = Field(description="Вид файла словом: CSV либо XLSX")


class ImportMatchRow(BaseModel):
    """Совпадение одной строки файла с карточкой — и ПО ЧЕМУ (``DATA-04``).

    Числа похожести здесь нет и быть не может: совпадение ТОЧНОЕ (решение 4
    владельца), а ``identity_label`` — готовое слово из закрытого словаря видов
    идентичности.

    **``client_id`` и ``client_name`` НЕОБЯЗАТЕЛЬНЫ, и оба пусты вместе**
    (``CR-03``, разбор в докстроке модуля): совпадение с карточкой вне видимости
    читателя остаётся СТРОКОЙ — иначе число ``will_match`` разошлось бы с
    длиной списка, — но адреса и имени не несёт. ``None``, а не пустая строка:
    «имени нет» и «имя пустое» обязаны различаться типом.

    ``identity_label`` печатается ВСЕГДА, и это не недосмотр: значение
    идентичности приехало из ФАЙЛА, который читатель сам и загрузил
    (``MatchResult.identity_value`` — нормализованное значение строки файла,
    а не колонка базы). Скрывать от человека его собственную строку значило бы
    прятать не чужое.
    """

    model_config = ConfigDict(frozen=True)

    row: int = Field(description="Номер строки ФАЙЛА, а не отчёта (P10-18)")
    client_id: uuid.UUID | None = Field(
        default=None, description="Пусто — карточка вне видимости читателя (CR-03)"
    )
    client_name: str | None = Field(
        default=None, description="Пусто вместе с client_id, и только вместе с ним"
    )
    identity_label: str


class ImportErrorRow(BaseModel):
    """Отказ одной строки: номер строки ФАЙЛА и готовая русская причина."""

    model_config = ConfigDict(frozen=True)

    row: int
    reason: str


class PreviewView(BaseModel):
    """Предпросмотр целиком — с состоянием и со СРОКОМ.

    ``expires_at`` отдаётся всегда, в том числе у просроченной строки: истечение
    — объявленное состояние экрана (состояние 8 Экрана 37), а не фильтр.
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    state: str = Field(description="parsing | ready | failed | applied")
    parse_error: str | None
    file: ImportFile
    row_count: int
    will_create: int
    will_match: int
    will_skip: int
    matched: list[ImportMatchRow]
    errors: list[ImportErrorRow]
    expires_at: Any
    applied_at: Any


#: Строка предпросмотра целиком. Тенанта в предикате нет — его ставит RLS;
#: второй рубеж изоляции рядом с настоящим разошёлся бы с ним молча.
_PREVIEW_SQL: Final[LiteralString] = (
    "select id, state, parse_error, file_name, file_size_bytes, file_format,"
    "       row_count, will_create, will_match, will_skip, matched, errors,"
    "       expires_at, applied_at"
    "  from app.import_batch where id = %s"
)


#: Какие из карточек мешка ВИДНЫ читателю. ``public.client`` читается под её
#: собственными политиками: RESTRICTIVE-политика видимости ревизии ``0005``
#: отсекает чужое поддерево ДО ``where``, то есть «нет» и «не видно» здесь
#: неразличимы по построению, а не по дисциплине автора запроса (``D-18``).
#:
#: Тенанта в предикате нет — его ставит политика изоляции ревизии ``0001``.
#:
#: Один запрос на весь мешок, а не по строке: мешок содержит до
#: ``MAX_IMPORT_ROWS`` совпадений, и запрос на каждое превратил бы чтение
#: предпросмотра в 50 000 круговых обращений.
_VISIBLE_MATCHES_SQL: Final[LiteralString] = (
    "select id from public.client where id = any(%s::uuid[])"
)


async def _visible_of(uow: UnitOfWork, raw_matched: list[Any]) -> frozenset[str]:
    """Адреса карточек мешка, которые читатель ВИДИТ. Пустой мешок — пустой ответ."""
    wanted = sorted({str(item["client_id"]) for item in raw_matched})
    if not wanted:
        return frozenset()
    cursor = await uow.execute(_VISIBLE_MATCHES_SQL, (wanted,))
    return frozenset(str(row[0]) for row in await cursor.fetchall())


def _match_row(item: Any, visible: frozenset[str]) -> ImportMatchRow:
    """Строка совпадения. Карточка вне видимости читателя едет БЕЗ адреса и имени."""
    client_id = str(item["client_id"])
    known = client_id in visible
    return ImportMatchRow(
        row=int(item["row"]),
        client_id=uuid.UUID(client_id) if known else None,
        client_name=str(item["client_name"]) if known else None,
        identity_label=identity_label(str(item["identity_kind"]), str(item["identity_value"])),
    )


def _error_row(item: Any) -> ImportErrorRow:
    """Причина — СЛОВОМ. Ключ, которого нет в перечне, печатается как есть.

    Тихая подстановка родового текста спрятала бы расхождение мешка с
    перечнем, а перечень закрыт именно затем, чтобы такое расхождение было
    видно.
    """
    key = str(item["reason"])
    try:
        label = REASON_LABELS[Reason(key)]
    except ValueError:
        label = key
    return ImportErrorRow(row=int(item["row"]), reason=label)


async def preview(uow: UnitOfWork, import_id: uuid.UUID) -> PreviewView | None:
    """Предпросмотр по адресу. ``None`` — строки нет либо она чужого тенанта.

    Различать эти два исхода поверхности незачем и нельзя: RLS отфильтровывает
    чужую строку до того, как её увидит ``where`` (D-18, правило 4).
    """
    cursor = await uow.execute(_PREVIEW_SQL, (str(import_id),))
    row = await cursor.fetchone()
    if row is None:
        return None
    raw_matched = list(row[10] or [])
    visible = await _visible_of(uow, raw_matched)
    return PreviewView(
        id=uuid.UUID(str(row[0])),
        state=str(row[1]),
        parse_error=None if row[2] is None else str(row[2]),
        file=ImportFile(name=str(row[3]), size_bytes=int(row[4]), format=format_label(str(row[5]))),
        row_count=int(row[6]),
        will_create=int(row[7]),
        will_match=int(row[8]),
        will_skip=int(row[9]),
        matched=[_match_row(item, visible) for item in raw_matched],
        errors=[_error_row(item) for item in row[11] or []],
        expires_at=row[12],
        applied_at=row[13],
    )
