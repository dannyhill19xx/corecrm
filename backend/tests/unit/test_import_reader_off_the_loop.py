"""Чтение файла импорта НЕ держит событийный цикл (``CR-04``).

Обработчик ``import.apply`` исполняется внутри ``async def`` ручки FastAPI —
то есть в событийном цикле ПРОЦЕССА API, — и до правки звал синхронный
``ctx.imports.read``. Замер фазы: **13,2 с на 50 000 строк**
(``10-RESEARCH § 1.3``). Тот же замер вынес разбор ПРЕДПРОСМОТРА в отдельный
процесс ``importparse`` (решение 11 владельца: «13 секунд в запросе — это
таймаут у прокси»), а здесь тот же файл читался тем же кодом второй раз — уже
в HTTP-процессе. Цена выше, чем «медленный запрос»: пока цикл занят, процесс не
обслуживает НИКОГО — ни другие тенанты, ни SSE-поток ленты, ни ``/api/ask``.

ПОЧЕМУ УЗЕЛ МЕРИТ ЦИКЛ, А НЕ ЧИТАЕТ СИГНАТУРУ
-----------------------------------------------

Утверждение «порт стал ``async``» проверяется чтением ``async def`` и зелено у
реализации, которая объявлена асинхронной и внутри честно блокирует цикл — то
есть у ровно того дефекта, который чинится. Поэтому узел ЗАПУСКАЕТ чтение и
считает, сколько раз цикл успел провернуться, пока оно шло. Разница
наблюдаемая и не пороговая: у синхронного чтения счёт равен нулю ПО
ПОСТРОЕНИЮ — цикл не может провернуться, потому что он и есть то, что занято.

Файл при этом не нужен: подменяется :func:`~corecrm.adapters.import_reader.
read_table` — единственный дом чтения, — и предметом узла остаётся ОБЁРТКА, а
не разбор CSV. Разбор проверяется своими узлами и на настоящих байтах.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Final

import pytest

from corecrm.adapters import import_reader
from corecrm.app.imports.formats import CSV_MIME
from corecrm.app.imports.parse import Table

#: Сколько СЕКУНД синхронной работы изображает подменённое чтение. Настоящие
#: 13,2 с в узел не ставятся — измеряется форма, а не длительность; 0,3 с
#: заведомо больше шага сердцебиения на два порядка.
BLOCKING_SECONDS: Final = 0.3

#: Шаг сердцебиения. Меньше блокировки в 30 раз: при живом цикле тиков будет
#: заведомо больше одного, при мёртвом — ноль.
HEARTBEAT_SECONDS: Final = 0.01

#: Нижняя граница тиков. Не «больше нуля»: единственный тик мог бы случиться
#: ДО начала чтения и доказывал бы только то, что задача запустилась.
MIN_TICKS: Final = 5


def test_the_port_declares_the_read_asynchronous() -> None:
    """Предпосылка соседнего узла: обязательство объявлено ТИПОМ, а не в адаптере.

    Без неё узел ниже зелен и у порта, который остался синхронным: реализация
    вправе быть асинхронной и без объявления, и тогда следующий читатель
    напишет вторую — синхронную — и контракт не покраснеет.
    """
    assert asyncio.iscoroutinefunction(import_reader.FileImportRowReader.read), (
        "FileImportRowReader.read не корутина: обязательство «чтение не держит "
        "цикл» выражено комментарием, а не типом"
    )


async def test_the_read_lets_the_event_loop_run_while_the_file_is_being_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пока читается файл, цикл ПРОВОРАЧИВАЕТСЯ — счёт тиков, а не сигнатура.

    Проба срывом: вернуть адаптеру прямой вызов (``return read_table(...)``
    вместо ``await asyncio.to_thread(...)``) — узел краснеет НУЛЁМ тиков, то
    есть предъявляет ровно симптом ``CR-04``: за 0,3 с работы цикл не сделал
    ничего.
    """

    def blocking_read(tenant_id: uuid.UUID, content_hash: str, mime: str) -> Table:
        time.sleep(BLOCKING_SECONDS)
        return Table(("Клиент",), ())

    monkeypatch.setattr(import_reader, "read_table", blocking_read)

    ticks = 0
    reading = asyncio.create_task(
        import_reader.IMPORT_ROWS.read(uuid.UUID(int=1), "a" * 64, CSV_MIME)
    )
    while not reading.done():
        await asyncio.sleep(HEARTBEAT_SECONDS)
        ticks += 1
    table = await reading

    assert table.header == ("Клиент",), "обёртка не вернула то, что отдал читатель"
    assert ticks >= MIN_TICKS, (
        f"за {BLOCKING_SECONDS} с чтения событийный цикл провернулся {ticks} раз "
        f"(нужно не меньше {MIN_TICKS}): чтение держит цикл процесса API, и на "
        f"замеренных 13,2 с не отвечает ни один запрос ни одного тенанта"
    )
