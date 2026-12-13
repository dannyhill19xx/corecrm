"""Проход разбора: исход машинной работы над уже принятым намерением.

ПОЧЕМУ ЗДЕСЬ ПРЯМАЯ ЗАПИСЬ, А НЕ КОМАНДА ЧЕРЕЗ ШИНУ — ЧЕТЫРЕ ДОВОДА
--------------------------------------------------------------------

Строка ``app.import_batch`` доменная, и путь записи в неё объявлен так:
**КОМАНДА, когда меняется НАМЕРЕНИЕ человека, и ПРОЦЕСС, когда меняется исход
машинной работы над уже принятым намерением.** Писателей ровно четыре
(``import.preview``, ``import.apply``, этот модуль, ``sweep.py``), и узел
``test_import_commands.py`` сверяет их множество разбором дерева.

План ``10-16`` предписывал писать результат разбора КОМАНДОЙ. Решение изменено
ИСПОЛНИТЕЛЕМ, и четыре довода записаны здесь, а не в комментарии к коммиту:

1. **``app.action_log.params`` хранится БЕССРОЧНО** — довод, которым тот же
   план запрещает base64 в поле команды (``api/documents.py:22-30``). Мешок
   ``matched`` несёт почты, телефоны и названия карточек; команда положила бы
   копию контактных данных заказчика в вечный журнал рядом с доменной, и
   ``redact`` этого не снимет: он заменяет ЗНАЧЕНИЯ чувствительных КЛЮЧЕЙ, а
   ``identity_value`` таким ключом не является.
2. **Прецедент ТОЙ ЖЕ таблицы, построенный планом ``10-15``**: сметание
   (``app/imports/sweep.py``) пишет ``DELETE`` прямо, и довод записан там
   дословно — «сметание не действие актора… след удаления остаётся в
   ``audit.change_log`` триггером ``zz_audit`` с ``action_id IS NULL`` — меткой
   „вне действия“, а не пропуском (``0004``)». Разбор — та же природа: машина
   прочитала файл, который человек уже загрузил своим действием.
3. **У процесса нет актора с правом.** Команде нужен ``client:import``, а
   системный актор процесса прав не несёт (``cli._ingest_actor``:
   ``capabilities=frozenset()``). Выдать право литералом в процессе значило бы
   завести ВТОРОЙ дом модели прав рядом с ``app.role_capability`` — тот самый,
   которого гейт полноты прав не видит.
4. **Откат.** Команда была бы откатываемым действием системного актора: кнопка
   «Откатить разбор» у машинной работы, которую всё равно повторит следующий
   проход.

**Аудит от этого не становится неполным, и это проверяемо:** триггер
``zz_audit`` стоит на ``app.import_batch`` с ревизии ``0037`` и снимает
before/after-образ КАЖДОЙ правки, включая обе ``jsonb``-колонки. Теряется одно —
строка ``action_log``, то есть утверждение «это сделал такой-то актор». У
машинного прохода такого актора нет.

ЧТО ЭТОТ МОДУЛЬ ДЕЛАЕТ
-----------------------

Берёт неразобранные строки тенанта, приводит таблицу к строкам продукта
(``app/imports/rows.py``), сопоставляет их с карточками (``app/imports/
match.py``), считает три числа (``app/imports/parse.py``) и записывает исход:
``ready`` с мешками либо ``failed`` с причиной СЛОВОМ.

**Файл он не читает.** Чтение — адаптер (``adapters/import_reader.py``:
``openpyxl`` живёт там и запрещён этому слою контрактом ``import-linter``), и
таблица приезжает сюда аргументом. Отказы чтения приходят объявленными типами
(:class:`~corecrm.app.imports.formats.UnpackedTooLarge`,
:class:`~corecrm.app.imports.parse.UndecodableFile`) — слой ``app`` ловит их, не
импортируя адаптер.

ПОТОЛОК СТРОК ДЕРЖИТ РАЗБОР, А НЕ ПРИЁМ
----------------------------------------

:data:`~corecrm.app.imports.formats.MAX_IMPORT_ROWS` — 50 000, точка замера
13,2 с. Проверяется ЗДЕСЬ, потому что число строк известно только после
чтения: 20 МиБ принятого (потолок стейджинга) вмещают и больше. Отказ —
уровня файла, со своим словом.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, LiteralString

from corecrm.app.imports.formats import MAX_IMPORT_ROWS
from corecrm.app.imports.match import match_problems, match_rows, matched_rows
from corecrm.app.imports.parse import Row, RowProblem, Table, summarise
from corecrm.app.imports.rows import ReadPlan, plan_rows
from corecrm.app.ports import UnitOfWork

__all__ = [
    "FAILED",
    "PARSING",
    "READY",
    "TOO_MANY_ROWS",
    "UNREADABLE_FILE",
    "Analysis",
    "PendingBatch",
    "analyse",
    "pending_batches",
    "record_failed",
    "record_ready",
]

#: Состояния из ``CHECK`` ревизии ``0037``. Те же слова, один дом на код.
PARSING: Final = "parsing"
READY: Final = "ready"
FAILED: Final = "failed"

#: Отказы уровня ФАЙЛА — закрытый перечень, слова на сервере (P10-18). Причина
#: уезжает в ``parse_error`` и печатается экраном как есть.
TOO_MANY_ROWS: Final = (
    f"В файле больше {MAX_IMPORT_ROWS} строк: разделите его на части и загрузите по очереди"
)
UNREADABLE_FILE: Final = "Файл не удалось прочитать: он повреждён или не является таблицей"

#: Неразобранные строки тенанта. Тенанта в предикате нет — его ставит RLS;
#: второй рубеж изоляции рядом с настоящим разошёлся бы с ним молча.
#:
#: ``order by created_at`` — детерминированный порядок: два прохода не должны
#: расходиться в том, чей файл разбирается первым.
_PENDING_SQL: Final[LiteralString] = (
    "select id, file_name, file_format, content_hash"
    "  from app.import_batch where state = %s order by created_at, id"
)

#: Исход разбора одной строкой. ``updated_at`` ставится явно: умолчания на
#: правку у колонки нет, а «когда этот предпросмотр трогали последний раз» —
#: то, по чему процесс узнаёт застрявшую работу.
#:
#: ``state = 'ready'`` и мешки уезжают ОДНИМ оператором: два дали бы строку,
#: у которой состояние готово, а совпадений ещё нет, — и экран показал бы
#: пустую секцию как законное «совпадений нет» (состояние 6 Экрана 37).
_READY_SQL: Final[LiteralString] = (
    "update app.import_batch"
    "   set state = %s, parse_error = null, row_count = %s,"
    "       will_create = %s, will_match = %s, will_skip = %s,"
    "       matched = %s::jsonb, errors = %s::jsonb, updated_at = now()"
    " where id = %s and state = %s"
)

_FAILED_SQL: Final[LiteralString] = (
    "update app.import_batch"
    "   set state = %s, parse_error = %s, updated_at = now()"
    " where id = %s and state = %s"
)

#: Названия карточек, с которыми совпали строки. Спрашиваются ОДНИМ запросом по
#: множеству адресов: по запросу на совпадение это до 50 000 походов в базу на
#: один предпросмотр (та же находка, что у ``match._IDENTITY_SQL``).
_CLIENT_NAMES_SQL: Final[LiteralString] = (
    "select id, short_name from public.client where id = any(%s)"
)


@dataclass(frozen=True, slots=True)
class PendingBatch:
    """Предпросмотр, который ждёт разбора: адрес файла и его вид."""

    id: uuid.UUID
    file_name: str
    file_format: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class Analysis:
    """Исход разбора: три числа и два мешка.

    Ключи мешков — ``row``, ``client_id``, ``client_name``, ``identity_kind``,
    ``identity_value``, ``reason``, и ни один не содержит ни одного из восьми
    имён оценки (``CONFIDENCE_SIGNALS``). Утверждение проверяется узлом
    ``test_import_commands.py``, который СПРАШИВАЕТ имена у гейта баллов:
    внутрь ``jsonb`` тот гейт не смотрит, и это единственное место фазы, где
    имя балла проехало бы мимо него (решение 10 владельца).

    **``client_name`` лежит в мешке, а не берётся соединением**, и довод — в
    докстроке ``app/queries/imports.py``: предпросмотр есть СНИМОК того, что
    нашло сопоставление, а соединение ответило бы на другой вопрос — что видит
    читатель сейчас. Состав мешка этим расширен относительно комментария
    ревизии ``0037`` осознанно и записан здесь.
    """

    row_count: int
    will_create: int
    will_match: int
    will_skip: int
    matched: tuple[dict[str, Any], ...]
    errors: tuple[dict[str, Any], ...]


async def pending_batches(uow: UnitOfWork) -> tuple[PendingBatch, ...]:
    """Предпросмотры тенанта в состоянии ``parsing`` — в порядке появления."""
    cursor = await uow.execute(_PENDING_SQL, (PARSING,))
    return tuple(
        PendingBatch(
            id=uuid.UUID(str(row[0])),
            file_name=str(row[1]),
            file_format=str(row[2]),
            content_hash=str(row[3]),
        )
        for row in await cursor.fetchall()
    )


async def _client_names(uow: UnitOfWork, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    cursor = await uow.execute(_CLIENT_NAMES_SQL, ([str(item) for item in ids],))
    return {uuid.UUID(str(row[0])): str(row[1]) for row in await cursor.fetchall()}


async def analyse(uow: UnitOfWork, table: Table) -> Analysis:
    """Разобрать таблицу, сопоставить строки с карточками, сосчитать три числа.

    Сопоставление идёт ТОЙ ЖЕ транзакцией, что и всё остальное в проходе, — а
    транзакцию открывает процесс (``cli._ingest_uow``, видимость ВЕСЬ тенант).
    Решение записано здесь, потому что ``app/imports/match.py`` прямо просило
    этот план его записать: «Видимость — ВЫЗЫВАЮЩЕГО… какой транзакцией ходить
    команде предпросмотра — решение плана ``10-16``, и оно обязано быть
    записано».

    **Выбран весь тенант, а не поддерево загрузившего.** Довод — тот же, что у
    самой операции: массовая заливка меняет СОСТАВ КОНТУРА, а не одну карточку
    (право выдано только ``admin`` и ``head``, ревизия ``0037``). Совпадение,
    невидимое загрузившему, — всё равно совпадение: пропустив его, импорт
    завёл бы ВТОРУЮ карточку той же компании, то есть сделал бы ровно то, ради
    запрета чего построен дедуп. Цена названа: строка файла может совпасть с
    карточкой, которой загрузивший не видит, и тогда предпросмотр покажет её
    имя. Это осознанный размен — иначе тихая дубликация вместо видимой строки.
    """
    plan: ReadPlan = plan_rows(table)
    results = await match_rows(uow, plan.identities())
    matched = matched_rows(results)
    problems: tuple[RowProblem, ...] = plan.problems + match_problems(results)

    # `summarise` считает по СТРОКАМ ФАЙЛА, и отказанные строки в их числе:
    # сумма трёх чисел равна числу строк ФАЙЛА, а не числу применимых. Набор
    # собирается из двух половин — применимых и отказанных, — потому что две
    # половины и есть разбиение: строка, потерянная обеими, не сосчитается ни
    # разу, и это немедленно уронит `CHECK` ревизии `0037`, а не спрячется.
    numbers = sorted({row.row for row in plan.rows} | {problem.row for problem in problems})
    summary = summarise(
        tuple(Row(number=number, values=()) for number in numbers), problems, matched
    )

    names = await _client_names(
        uow, [result.client_id for result in results if result.client_id is not None]
    )
    return Analysis(
        row_count=plan.row_count,
        will_create=summary.will_create,
        will_match=summary.will_match,
        will_skip=summary.will_skip,
        matched=tuple(
            {
                "row": result.row,
                "client_id": str(result.client_id),
                "client_name": names.get(result.client_id, ""),
                "identity_kind": result.identity_kind,
                "identity_value": result.identity_value,
            }
            for result in results
            if result.client_id is not None
        ),
        errors=tuple({"row": problem.row, "reason": str(problem.reason)} for problem in problems),
    )


async def record_ready(uow: UnitOfWork, batch_id: uuid.UUID, analysis: Analysis) -> None:
    """Записать исход разбора. Предикат ``state = 'parsing'`` — второй рубеж.

    Без него проход, начавшийся дважды, затёр бы уже применённый предпросмотр
    свежими числами — то есть переписал бы доказательство того, что импорт был.
    """
    await uow.execute(
        _READY_SQL,
        (
            READY,
            analysis.row_count,
            analysis.will_create,
            analysis.will_match,
            analysis.will_skip,
            json.dumps(list(analysis.matched), ensure_ascii=False),
            json.dumps(list(analysis.errors), ensure_ascii=False),
            str(batch_id),
            PARSING,
        ),
    )


async def record_failed(uow: UnitOfWork, batch_id: uuid.UUID, reason: str) -> None:
    """Перевести строку в ``failed`` с причиной СЛОВОМ — экран её печатает."""
    await uow.execute(_FAILED_SQL, (FAILED, reason, str(batch_id), PARSING))
