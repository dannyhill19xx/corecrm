"""Структурные логи.

Событие — ключ, а не f-строка. Причина не в эстетике: шаблоны логов входят в
скан вокабуляра заказчика (PLAT-05), а ключ со стабильным именем сканируется,
тогда как склеенная строка — нет.

    log.info("schema.version.read", schema_version=rev)   # да
    log.info(f"схема на ревизии {rev}")                   # нет

**Записи stdlib-логгеров драйвера — тоже строка журнала** (критерий 23 § Phase 12.1,
``D-12-25``). ``structlog`` настраивается здесь, а stdlib ``logging`` — нет: без
обработчика предупреждения ``psycopg``/``psycopg.pool`` уходят в ``logging.lastResort``,
то есть голым английским текстом в stderr. Обработчик ставит :func:`configure_logging`, и
ставит у КАЖДОГО процесса, взявшего логгер, — дом у него один (прежде он жил в
``cli._DriverToJournal`` и подключался только у ``tenant configure``, план ``12-15``).

**Журнал одноразового запуска — файл** (критерий 23, ``D-12-24``). Долгоживущий сервис
пишет журнал в stderr, и его читают ``docker compose logs``. У одноразового глагола обёртки
(``bin/corecrm seed``, ``tenant create``, ``backup``…) stderr — экран оператора: обёртка
зовёт его ``docker compose run``. Поэтому ``cli.main()`` при заданном каталоге журнала
(``CORECRM_RUN_JOURNAL_DIR``, его ставит только обёртка) перенастраивает журнал в файл
:func:`open_run_journal` — по файлу на запуск, ``<UTC>-<глагол>-<8 hex>.jsonl``.
"""

from __future__ import annotations

import logging
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, TextIO

import structlog

__all__ = [
    "DRIVER_EVENT",
    "DRIVER_LOGGER",
    "LIBRARY_EVENT",
    "RUN_JOURNAL_KEEP_DAYS",
    "DriverToJournal",
    "configure_logging",
    "get_logger",
    "libraries_routed",
    "open_run_journal",
]

#: Логгер stdlib драйвера и пула (``psycopg``, ``psycopg.pool``).
DRIVER_LOGGER: Final = "psycopg"

#: Имя события строки журнала, в которую превращается запись драйвера.
DRIVER_EVENT: Final = "driver.log"

#: Имя события строки журнала, в которую превращается запись любой ДРУГОЙ библиотеки (корень
#: stdlib ``logging``, предупреждения Python через ``py.warnings``) — только в файловом журнале.
LIBRARY_EVENT: Final = "library.log"

#: Срок хранения файлов журнала одноразовых запусков, дни. Число — то же, что срок хранения
#: снимков бэкапа, который ``docs/RUNBOOK.md`` объявляет планом ``12.1-10``: журнал запуска
#: несёт адреса и причины отказов тех же операций, и пережить снимок, ради которого его
#: читают, ему незачем. Удаляет старые файлы сам запуск, на старте (``open_run_journal``):
#: отдельного сервиса ротации у установки нет. Один дом числа — здесь.
RUN_JOURNAL_KEEP_DAYS: Final = 30

_configured = False


class DriverToJournal(logging.Handler):
    """Записи stdlib-логгеров — строкой журнала процесса (``structlog``), не на экран.

    Без настройки stdlib ``logging`` печатает предупреждения голым текстом в stderr
    (``logging.lastResort``): «error connecting in 'pool-1': …» и «couldn't stop task …» вышли
    бы на экран оператора рядом со строкой поставки — английский текст драйвера, которого
    P12-28 не пускает на экран никогда (замер узла A6 плана ``12-15``). Ставится на логгер
    драйвера всегда (событие :data:`DRIVER_EVENT`) и на корень — у файлового журнала
    (событие :data:`LIBRARY_EVENT`).

    Значение — через ``echoed()``: строка журнала, идущего в stderr, обязана пережить консоль
    cp1251. Импорт — внутри ``emit``: модуль конфигурации процесса не тянет слой ``app`` при
    импорте (его импортирует каждый модуль, взявший логгер). Логгер ``structlog`` берётся на
    каждую запись, а не один раз: настройка может смениться после первой записи.

    **Уровень строки — уровень записи.** Поле ``level`` строке ставит процессор
    ``add_log_level`` по имени метода, и прежний обработчик (``cli._DriverToJournal``), звавший
    всегда ``.warning(level=…)``, получал «warning» и у записи уровня ERROR: его поле
    перезаписывалось. Метод выбирается по уровню записи; уровень вне пяти имён — «warning».
    """

    def __init__(self, event: str = DRIVER_EVENT) -> None:
        super().__init__()
        self.event = event

    def emit(self, record: logging.LogRecord) -> None:
        from corecrm.app.operator_text import echoed

        logger = structlog.get_logger("corecrm.driver")
        name = record.levelname.lower()
        write = getattr(logger, name if name in _LEVEL_METHODS else "warning")
        write(self.event, logger=record.name, message=echoed(record.getMessage()))


#: Методы ``structlog``, которым соответствует уровень записи stdlib.
_LEVEL_METHODS: Final = frozenset({"debug", "info", "warning", "error", "critical"})


def _route_driver_to_journal() -> None:
    """Записи драйвера — в журнал процесса и только туда. Повторный вызов ничего не добавляет."""
    driver = logging.getLogger(DRIVER_LOGGER)
    if not any(isinstance(handler, DriverToJournal) for handler in driver.handlers):
        driver.addHandler(DriverToJournal())
    driver.propagate = False


def _route_root_to_journal(enabled: bool) -> None:
    """Корень stdlib и предупреждения Python — в журнал (по умолчанию у файлового журнала).

    Без обработчика на корне текст любой другой библиотеки уходит в ``logging.lastResort``, то
    есть на экран; а ``warnings.warn`` печатает в stderr мимо ``logging`` вовсе. В файловом
    журнале оба идут строкой :data:`LIBRARY_EVENT` в тот же файл — файл остаётся JSONL.
    Снимается только наш обработчик: чужие (например, ``caplog`` pytest) не трогаются.
    """
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, DriverToJournal)]:
        root.removeHandler(handler)
    if enabled:
        root.addHandler(DriverToJournal(LIBRARY_EVENT))
    logging.captureWarnings(enabled)


def libraries_routed() -> bool:
    """Ведёт ли корень stdlib записи библиотек в журнал процесса (наш обработчик на корне).

    Так спрашивает ``cli._alembic_config`` (``D-12.1-06``): под журналом запуска одноразового
    глагола корень ведёт в файл, и ``fileConfig`` из ``migrations/env.py`` заменил бы его
    обработчик потоком stderr, а логгер драйвера выключил бы (``disable_existing_loggers``) —
    строки alembic ушли бы на экран оператора, а в файл ничего.
    """
    return any(isinstance(handler, DriverToJournal) for handler in logging.getLogger().handlers)


def configure_logging(
    *,
    json_output: bool | None = None,
    level: int = logging.INFO,
    journal: Path | None = None,
    force: bool = False,
    libraries: bool | None = None,
) -> None:
    """Настроить ``structlog`` и обработчики stdlib. Повторный вызов без ``force`` — no-op.

    ``journal`` — файл журнала одноразового запуска: строки ``structlog`` — JSON в него
    (построчно, UTF-8), корень stdlib и ``py.warnings`` — туда же. Без ``journal`` — stderr, как
    прежде: JSON, если stderr не терминал. ``libraries`` — вести ли корень stdlib и
    предупреждения Python в журнал; умолчание — только у файлового журнала (долгоживущие
    сервисы — как прежде). Явное ``True`` без файла — запуск, чей каталог журнала не открылся:
    журнал на экране, но строками журнала, а не голым текстом библиотек.
    ``force`` сбрасывает прежнюю настройку
    (``structlog.reset_defaults()``): ``get_logger`` при импорте модулей уже настроил журнал в
    stderr, и ``cli.main()`` переключает его в файл ДО диспетчера, пока логгеры модулей ещё ни
    разу не писали (``cache_logger_on_first_use`` связывает логгер с потоком при первой
    записи, а не при ``get_logger``).
    """
    global _configured
    if force:
        _configured = False
        structlog.reset_defaults()
    if _configured:
        return

    stream: TextIO
    if journal is not None:
        stream = journal.open("a", buffering=1, encoding="utf-8")
        to_json = True
    else:
        stream = sys.stderr
        to_json = not sys.stderr.isatty() if json_output is None else json_output
    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if to_json
        else structlog.dev.ConsoleRenderer(colors=False)
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=stream),
        cache_logger_on_first_use=True,
    )
    _route_driver_to_journal()
    _route_root_to_journal(journal is not None if libraries is None else libraries)
    _configured = True


def open_run_journal(directory: Path, verb: str, *, now: datetime) -> tuple[Path, int]:
    """Файл журнала одного запуска в ``directory`` и число удалённых по сроку.

    Имя — ``<UTC YYYYmmddTHHMMSSZ>-<глагол через дефис>-<8 hex>.jsonl``: по метке файлы
    упорядочены, по глаголу находятся, а хвост различает два запуска одной секунды. Файл
    создаётся исключительно (``x``): чужой файл с тем же именем не дописывается. Каталог
    создаётся, если его нет. Перед созданием удаляются ``*.jsonl`` старше
    :data:`RUN_JOURNAL_KEEP_DAYS` дней по времени изменения; файл, который удалить не дали,
    остаётся — запуск из-за него не отказывает. ``OSError`` создания — вызывающему: каталог
    не открыть, и решает он.
    """
    directory.mkdir(parents=True, exist_ok=True)
    cutoff = (now - timedelta(days=RUN_JOURNAL_KEEP_DAYS)).timestamp()
    removed = 0
    for old in directory.glob("*.jsonl"):
        try:
            if old.is_file() and old.stat().st_mtime < cutoff:
                old.unlink()
                removed += 1
        except OSError:
            continue
    words = "-".join(verb.split())
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{stamp}-{words}-{secrets.token_hex(4)}.jsonl"
    path.touch(exist_ok=False)
    return path, removed


def get_logger(name: str, **initial_values: Any) -> structlog.stdlib.BoundLogger:
    """Логгер с именем-ключом."""
    configure_logging()
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name, **initial_values)
    return logger
