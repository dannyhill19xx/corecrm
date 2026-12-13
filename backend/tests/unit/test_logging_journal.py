"""Журнал процесса: один дом обработчика драйвера (критерий 23 § Phase 12.1, ``D-12-25``).

План ``12.1-01``, задача 1. До него записи stdlib-логгеров ``psycopg`` и ``psycopg.pool``
шли строкой журнала только у ``tenant configure`` (``cli._DriverToJournal`` плана
``12-15``), а у всех остальных процессов — в ``logging.lastResort``, то есть голым
английским текстом на экран: «error connecting in 'pool-1': …», «couldn't stop task …».
Лечение — обработчик ставит ``configure_logging()``, которую зовёт любой процесс, взявший
логгер ``get_logger(...)``.

**Узлы — свежим интерпретатором** (``python -c``): настройка журнала — состояние процесса
(``_configured``, кэш логгеров ``structlog``), и узел в процессе тестов видел бы настройку,
сделанную другим модулем раньше. Окружение ребёнка — ``clean_env`` (``PYTHONIOENCODING``
присваивается, ``D-12-01``); каталог — временный, ``.env`` дерева ребёнку не виден.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Final

from tests.unit.test_consumer_layer_start import clean_env, run_clean

BACKEND: Final = Path(__file__).resolve().parents[2]
SRC: Final = BACKEND / "src" / "corecrm"

#: Предупреждение пула ровно той формы, что печатал ``psycopg_pool`` в узле A6 плана ``12-15``.
POOL_WARNING: Final = "error connecting in 'pool-1': connection refused"

#: Процесс, который только взял логгер (так делает любой модуль: ``log = get_logger(...)``),
#: и затем получил предупреждение пула. Никакой глагол обработчик сам не ставит.
_ONLY_A_LOGGER: Final = f"""
import logging
from corecrm.logging import get_logger
log = get_logger("probe")
logging.getLogger("psycopg.pool").warning({POOL_WARNING!r})
"""


def _journal(stderr: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        if line.startswith("{"):
            events.append(json.loads(line))
    return events


def test_a_process_that_only_took_a_logger_writes_the_pool_warning_as_a_journal_line(
    tmp_path: Path,
) -> None:
    """Предупреждение пула — строкой журнала ``driver.log``, а не голым текстом на экран."""
    result = run_clean(tmp_path, _ONLY_A_LOGGER, clean_env(""))
    print("stdout:", result.stdout, "stderr:", result.stderr, sep="\n")
    assert result.returncode == 0, result.stderr[-3000:]
    bare = [
        line
        for line in result.stderr.splitlines()
        if line and not line.startswith("{") and "error connecting" in line
    ]
    assert bare == [], f"текст пула вышел мимо журнала: {bare}"
    driver = [event for event in _journal(result.stderr) if event.get("event") == "driver.log"]
    assert len(driver) == 1, result.stderr[-3000:]
    assert driver[0]["logger"] == "psycopg.pool", driver
    assert driver[0]["level"] == "warning", driver
    assert driver[0]["message"] == POOL_WARNING, driver


def test_the_journal_line_keeps_the_level_of_the_driver_record(tmp_path: Path) -> None:
    """Запись уровня ERROR — строка уровня «error», а не «warning» каждого прежнего вызова."""
    code = (
        "import logging\n"
        "from corecrm.logging import get_logger\n"
        "get_logger('probe')\n"
        "logging.getLogger('psycopg').error('server closed the connection unexpectedly')\n"
    )
    result = run_clean(tmp_path, code, clean_env(""))
    assert result.returncode == 0, result.stderr[-3000:]
    driver = [event for event in _journal(result.stderr) if event.get("event") == "driver.log"]
    assert [event["level"] for event in driver] == ["error"], result.stderr[-3000:]


def test_repeated_configuration_installs_the_driver_handler_once(tmp_path: Path) -> None:
    """Повторный ``configure_logging()`` второго обработчика не добавляет; ``propagate`` снят."""
    code = (
        "import logging\n"
        "from corecrm import logging as journal\n"
        "journal.configure_logging()\n"
        "journal.configure_logging()\n"
        "journal.get_logger('probe')\n"
        "driver = logging.getLogger('psycopg')\n"
        "print(len(driver.handlers), driver.propagate)\n"
    )
    result = run_clean(tmp_path, code, clean_env(""))
    assert result.returncode == 0, result.stderr[-3000:]
    assert result.stdout.split() == ["1", "False"], result.stdout


#: Определение класса обработчика драйвера (с подчёркиванием или без).
_HANDLER_CLASS: Final = re.compile(r"^class _?DriverToJournal\b", re.MULTILINE)


def test_the_driver_handler_has_one_home_and_it_is_the_logging_module() -> None:
    """Перепись: класс обработчика определён ровно в ``corecrm/logging.py`` и нигде больше."""
    homes = sorted(
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if _HANDLER_CLASS.search(path.read_text(encoding="utf-8"))
    )
    assert homes == ["logging.py"], f"дом обработчика драйвера: {homes}"


# ---------------------------------------------------------------------------
# Задача 2 (``D-12-24``): журнал одноразового запуска — в файл
# ---------------------------------------------------------------------------

#: Ребёнок с ПОДМЕНЁННЫМ парсером: пять исходов глагола без базы. ``main()`` — настоящий.
_FAKE_VERBS: Final = """
import argparse, logging, sys, warnings
from corecrm import cli
from corecrm.logging import get_logger

log = get_logger("probe")


def _ok(args):
    log.info("probe.ok")
    cli._say("probe: готово")
    return 0


def _refused(args):
    logging.getLogger("psycopg.pool").warning("error connecting in 'pool-1': connection refused")
    logging.getLogger("some.library").warning("library speaks English")
    warnings.warn("deprecated in English")
    cli._say_err("probe: отказ")
    return 78


def _boom(args):
    raise RuntimeError("boom in English")


def _down(args):
    import psycopg
    raise psycopg.OperationalError("connection failed: Connection refused")


def _stop(args):
    raise SystemExit("probe: строка отказа SystemExit")


def _parser():
    parser = argparse.ArgumentParser(prog="corecrm")
    sub = parser.add_subparsers(dest="command", required=True)
    probe = sub.add_parser("probe")
    inner = probe.add_subparsers(dest="probe_command", required=True)
    for name, func in (
        ("ok", _ok), ("refused", _refused), ("boom", _boom), ("down", _down), ("stop", _stop)
    ):
        inner.add_parser(name).set_defaults(func=func)
    return parser


cli.build_parser = _parser
sys.exit(cli.main(ARGV))
"""

SHOWN: Final = "/srv/corecrm/journal"

#: Имя файла журнала запуска: UTC-метка, глагол через дефис, 8 hex.
RUN_FILE: Final = re.compile(r"\d{8}T\d{6}Z-(?P<verb>[a-z][a-z-]*)-[0-9a-f]{8}\.jsonl")


def _run_probe(
    tmp_path: Path, verb: str, *, journal: Path | None, shown: str | None = SHOWN
) -> subprocess.CompletedProcess[str]:
    extra: dict[str, str] = {}
    if journal is not None:
        extra["CORECRM_RUN_JOURNAL_DIR"] = str(journal)
    if shown is not None:
        extra["CORECRM_RUN_JOURNAL_SHOWN"] = shown
    code = _FAKE_VERBS.replace("ARGV", repr(["probe", verb]))
    return run_clean(tmp_path, code, clean_env("", **extra))


def _screen(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in (result.stdout + result.stderr).splitlines() if line]


def _file_events(journal: Path) -> tuple[Path, list[dict[str, Any]]]:
    files = sorted(journal.glob("*.jsonl"))
    assert len(files) == 1, files
    lines = files[0].read_text(encoding="utf-8").splitlines()
    return files[0], [json.loads(line) for line in lines if line]


def test_a_successful_run_keeps_its_journal_in_a_file_and_says_no_details(tmp_path: Path) -> None:
    """Код 0: на экране только строка глагола; журнал — файл ``<UTC>-probe-ok-<hex>.jsonl``."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "ok", journal=journal)
    assert result.returncode == 0, result.stderr[-3000:]
    assert _screen(result) == ["probe: готово"], _screen(result)
    path, events = _file_events(journal)
    named = RUN_FILE.fullmatch(path.name)
    assert named is not None and named["verb"] == "probe-ok", path.name
    assert "probe.ok" in [event.get("event") for event in events], events


def test_a_refusal_ends_with_the_details_line_and_every_library_text_is_in_the_file(
    tmp_path: Path,
) -> None:
    """Код ≠ 0: последняя строка «подробности: <показанный путь>»; драйвер, библиотеки и
    предупреждения Python — строками JSON в файле, на экране их нет."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "refused", journal=journal)
    path, events = _file_events(journal)
    assert result.returncode == 78, result.stderr[-3000:]
    assert _screen(result) == ["probe: отказ", f"подробности: {SHOWN}/{path.name}"], _screen(result)
    names = [event.get("event") for event in events]
    assert "driver.log" in names, names
    library = [event for event in events if event.get("event") == "library.log"]
    assert {event.get("logger") for event in library} >= {"some.library", "py.warnings"}, library


def test_an_unexpected_failure_is_one_delivery_line_and_the_traceback_lives_in_the_file(
    tmp_path: Path,
) -> None:
    """Исключение глагола: строка «команда прервана», код 1; трейсбэк — полем строки журнала."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "boom", journal=journal)
    path, events = _file_events(journal)
    assert result.returncode == 1, result.stderr[-3000:]
    assert _screen(result) == [
        "probe boom: команда прервана — причина в журнале запуска",
        f"подробности: {SHOWN}/{path.name}",
    ], _screen(result)
    failed = [event for event in events if event.get("event") == "run.failed"]
    assert len(failed) == 1, events
    assert failed[0]["cause"] == "RuntimeError: boom in English", failed
    assert "Traceback" in str(failed[0].get("exception")), failed


def test_an_unreachable_database_is_a_delivery_line_and_ex_config(tmp_path: Path) -> None:
    """``psycopg.OperationalError`` из глагола: «база недоступна», код 78, причина — в файле."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "down", journal=journal)
    path, events = _file_events(journal)
    assert result.returncode == 78, result.stderr[-3000:]
    assert _screen(result) == [
        "probe down: база недоступна — команда не выполнена",
        f"подробности: {SHOWN}/{path.name}",
    ], _screen(result)
    assert any("Connection refused" in str(event.get("cause")) for event in events), events


def test_a_system_exit_with_a_line_keeps_the_line_and_adds_the_details(tmp_path: Path) -> None:
    """``SystemExit("…")`` глагола — его строка на экране, код 1 и «подробности» последней."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "stop", journal=journal)
    path, _events = _file_events(journal)
    assert result.returncode == 1, result.stderr[-3000:]
    assert _screen(result) == [
        "probe: строка отказа SystemExit",
        f"подробности: {SHOWN}/{path.name}",
    ], _screen(result)


def test_without_the_shown_path_the_details_name_the_path_in_the_container(
    tmp_path: Path,
) -> None:
    """Без ``CORECRM_RUN_JOURNAL_SHOWN`` строка называет файл там, где его пишет процесс."""
    journal = tmp_path / "journal"
    result = _run_probe(tmp_path, "refused", journal=journal, shown=None)
    path, _events = _file_events(journal)
    assert _screen(result)[-1] == f"подробности: {path}", _screen(result)


def test_without_the_journal_directory_the_process_writes_its_journal_to_stderr_as_before(
    tmp_path: Path,
) -> None:
    """Долгоживущий сервис (переменной нет): журнал — JSON в stderr, строки «подробности» нет."""
    result = _run_probe(tmp_path, "refused", journal=None, shown=None)
    assert result.returncode == 78, result.stderr[-3000:]
    events = _journal(result.stderr)
    assert "driver.log" in [event.get("event") for event in events], result.stderr[-3000:]
    assert not any(line.startswith("подробности") for line in _screen(result)), _screen(result)
    assert list(tmp_path.glob("**/*.jsonl")) == []


def test_files_older_than_the_keep_period_are_removed_at_start(tmp_path: Path) -> None:
    """Срок хранения: ``*.jsonl`` старше 30 дней удаляется стартом запуска, моложе — остаётся."""
    from corecrm.logging import RUN_JOURNAL_KEEP_DAYS

    assert RUN_JOURNAL_KEEP_DAYS == 30
    journal = tmp_path / "journal"
    journal.mkdir()
    day = 24 * 3600
    now = time.time()
    old = journal / "20261001T000000Z-seed-00000000.jsonl"
    fresh = journal / "20261030T000000Z-seed-11111111.jsonl"
    other = journal / "notes.txt"
    for path, age in ((old, 31 * day), (fresh, 29 * day), (other, 90 * day)):
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (now - age, now - age))
    result = _run_probe(tmp_path, "ok", journal=journal)
    assert result.returncode == 0, result.stderr[-3000:]
    left = sorted(path.name for path in journal.iterdir())
    assert old.name not in left, left
    assert {fresh.name, other.name} <= set(left), left
    assert len([name for name in left if RUN_FILE.fullmatch(name)]) == 2, left


def test_an_unwritable_journal_directory_is_said_and_the_journal_goes_to_the_screen(
    tmp_path: Path,
) -> None:
    """Каталог журнала не открыть (на его месте файл): строка об этом, журнал — в stderr, глагол
    исполняется; строки «подробности» нет — пути нет. Текст библиотек и предупреждения Python
    и тогда идут строками журнала, а не голым текстом."""
    blocked = tmp_path / "journal"
    blocked.write_text("не каталог\n", encoding="utf-8")
    result = _run_probe(tmp_path, "refused", journal=blocked)
    assert result.returncode == 78, result.stderr[-3000:]
    shown = [line for line in _screen(result) if not line.startswith("{")]
    assert shown == [
        f"журнал запуска не открыт: каталог {SHOWN} недоступен на запись — журнал идёт на экран",
        "probe: отказ",
    ], shown
    names = [event.get("event") for event in _journal(result.stderr)]
    assert {"run.journal.unwritable", "driver.log", "library.log"} <= set(names), names


def test_force_switches_the_journal_between_a_file_and_stderr(tmp_path: Path) -> None:
    """``configure_logging(journal=…, force=True)`` — события и корень stdlib в файл; повторная
    настройка с ``force=True`` без файла — снова stderr, корень — к умолчанию."""
    path = tmp_path / "run.jsonl"
    code = (
        "import logging\n"
        "from pathlib import Path\n"
        "from corecrm.logging import configure_logging, get_logger\n"
        "get_logger('early')\n"
        f"configure_logging(journal=Path({str(path)!r}), force=True)\n"
        "get_logger('a').info('to.file')\n"
        "logging.getLogger('lib').warning('library text')\n"
        "configure_logging(force=True)\n"
        "get_logger('b').info('to.stderr')\n"
        "print(len(logging.getLogger().handlers), len(logging.getLogger('psycopg').handlers))\n"
    )
    result = run_clean(tmp_path, code, clean_env(""))
    assert result.returncode == 0, result.stderr[-3000:]
    in_file = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in in_file] == ["to.file", "library.log"], in_file
    assert [event.get("event") for event in _journal(result.stderr)] == ["to.stderr"]
    assert result.stdout.split() == ["0", "1"], result.stdout
