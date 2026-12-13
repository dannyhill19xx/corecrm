"""Семь строк отказа одноразовых глаголов — без сырого текста исключения (``D-12.1-04``).

План ``12.1-01`` развёл экран оператора и журнал запуска для отказа «база недоступна» (A6). Его
перепись (``_say_err``/``_backup_refused``/``_restore_refused`` с переменной исключения) нашла
ещё семь строк, которые печатали текст библиотеки или ОС на экран: ``seed --agent-activity``,
``channel set`` (файл секрета), ``mailseed append`` и ``mailseed list`` (ящик недоступен),
``backup`` («снятие прервано»), ``restore`` («опись не принята» и «восстановление отвергнуто»).
Лечение — форма ``12.1-01``: строка поставки на экране, причина — полем ``cause`` строки
``*.refused`` журнала запуска, последней строкой экрана — «подробности: <путь>».

Узел — форма A6 (``test_one_shot_verb_screen.py``) на случай, отличный от «база недоступна»:
свежий интерпретатор, окружение без ``CORECRM_*``, каталог журнала, две консоли. Отказ
вызывается настоящей обстановкой, где она дёшева (файла секрета нет, опись не JSON, ящик на
закрытом порту), и подменой ОДНОЙ функции на границе отказа там, где без внешней обстановки его
не вызвать (``prelude`` ребёнка: отказ ФС посреди снимка, обрыв потока посреди заливки,
исключение библиотеки посреди хода сида). Предмет узла — экран и журнал при таком отказе, а не
путь, которым отказ приходит.

Для каждого из семи: код 78; на экране нет ни сырого текста причины, ни строки JSON, ни слов
драйвера; последняя строка — «подробности: <каталог на хосте>/<файл>»; файл журнала один, и его
строка ``*.refused`` несёт причину полем ``cause``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app import backup
from tests.integration.test_one_shot_verb_screen import RUN_FILE
from tests.one_shot_screen_support import (
    CONSOLES,
    DRIVER_WORDS,
    ONE_SHOT_DB_VERBS,
    SHOWN_DIR,
    UNREACHABLE_DSN,
    _snapshot,
    child_cli,
    journal_events,
    journal_files,
    screen_lines,
)

pytestmark = [pytest.mark.slow]

EX_CONFIG: Final = 78

#: Подмена хода сида: база «открылась», ход упал исключением библиотеки.
_SEED_PRELUDE: Final = """
import corecrm.adapters.db.uow as _uow
class _Db:
    async def open(self): pass
    async def close(self): pass
_uow.Database = lambda *a, **k: _Db()
async def _boom(*a, **k):
    raise RuntimeError("Event loop is closed")
cli.seed_agent_activity = _boom
"""

#: Ящик контура сида — на закрытом порту ``localhost``: транспорт откажет по-настоящему.
_MAILBOX_PRELUDE: Final = """
def _open(args, verb):
    return cli._SeedBox(host="localhost", port=1, security="unencrypted",
                        address="seed@mail.invalid", username="seed", password_file="/x",
                        folders=("INBOX",)), "a6-password"
cli._mailseed_open = _open
"""

#: Снимок: соединение «есть», запись таблицы в каталог снимка отказала файловой системой.
_SNAPSHOT_PRELUDE: Final = """
import contextlib, psycopg
class _Conn:
    isolation_level = None
    read_only = False
    def transaction(self):
        return contextlib.nullcontext()
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
psycopg.connect = lambda *a, **k: _Conn()
def _boom(conn, out, subject):
    raise OSError(28, "No space left on device", "/srv/corecrm/out/app.client.copy")
cli._snapshot_database = _boom
"""

#: Заливка: база на голове образа, перелив байтов оборвался посреди потока.
_RESTORE_PRELUDE: Final = """
cli.schema_revision = lambda url: cli.schema_head()
def _boom(source, root, documents):
    raise EOFError("Compressed file ended before the end-of-stream marker was reached")
cli._restore_documents = _boom
"""


def _broken_inventory(root: Path) -> Path:
    """Снимок, чья опись — не JSON: ``Inventory.from_json`` отказывает текстом ``json``."""
    directory = _snapshot(root)
    (directory / backup.INVENTORY_NAME).write_text("{не json", encoding="utf-8")
    return directory


@dataclass(frozen=True)
class Case:
    """Одна строка отказа: глагол, его аргументы, подмена и сырой текст причины."""

    verb: str
    argv: Callable[[Path], list[str]]
    raw: str
    refused_event: str
    prelude: str | None = None


CASES: Final[dict[str, Case]] = {
    "seed --agent-activity": Case(
        verb="seed",
        argv=lambda _root: [
            "--database-url",
            UNREACHABLE_DSN,
            "seed",
            "--agent-activity",
            "--tenant",
            str(uuid.UUID(int=1)),
        ],
        raw="Event loop is closed",
        refused_event="seed.agent_activity.refused",
        prelude=_SEED_PRELUDE,
    ),
    "channel set": Case(
        verb="channel set",
        argv=lambda root: [
            "--database-url",
            UNREACHABLE_DSN,
            "channel",
            "set",
            "--tenant",
            "nobody",
            "--channel",
            "telegram",
            "--token-file",
            str(root / "absent.token"),
            "--enable",
        ],
        raw="FileNotFoundError",
        refused_event="channel.set.refused",
    ),
    "mailseed append": Case(
        verb="mailseed append",
        argv=lambda root: ONE_SHOT_DB_VERBS["mailseed append"](root, UNREACHABLE_DSN),
        raw="ConnectionRefusedError",
        refused_event="mailseed.refused",
        prelude=_MAILBOX_PRELUDE,
    ),
    "mailseed list": Case(
        verb="mailseed list",
        argv=lambda root: ONE_SHOT_DB_VERBS["mailseed list"](root, UNREACHABLE_DSN),
        raw="ConnectionRefusedError",
        refused_event="mailseed.refused",
        prelude=_MAILBOX_PRELUDE,
    ),
    "backup snapshot": Case(
        verb="backup",
        argv=lambda root: ONE_SHOT_DB_VERBS["backup"](root, UNREACHABLE_DSN),
        raw="No space left on device",
        refused_event="backup.refused",
        prelude=_SNAPSHOT_PRELUDE,
    ),
    "restore inventory": Case(
        verb="restore",
        argv=lambda root: [
            "--database-url",
            UNREACHABLE_DSN,
            "restore",
            "--from",
            str(_broken_inventory(root)),
        ],
        raw="Expecting",
        refused_event="restore.refused",
    ),
    "restore failed": Case(
        verb="restore",
        argv=lambda root: ONE_SHOT_DB_VERBS["restore"](root, UNREACHABLE_DSN),
        raw="end-of-stream marker",
        refused_event="restore.refused",
        prelude=_RESTORE_PRELUDE,
    ),
}


def _cause(events: list[dict[str, Any]], name: str) -> str:
    found = [str(event.get("cause", "")) for event in events if event.get("event") == name]
    assert found, f"строки {name} в журнале нет: {[event.get('event') for event in events]}"
    return " | ".join(found)


@pytest.mark.parametrize("encoding", CONSOLES)
@pytest.mark.parametrize("case", sorted(CASES))
def test_a_refusal_line_shows_no_raw_exception_and_the_journal_keeps_the_cause(
    tmp_path: Path, case: str, encoding: str
) -> None:
    spec = CASES[case]
    journal = tmp_path / "journal"
    result = child_cli(
        spec.argv(tmp_path), journal_dir=journal, encoding=encoding, prelude=spec.prelude
    )
    shown = screen_lines(result)
    print(f"[{encoding}] {case}: code {result.returncode}", *shown, sep="\n")

    assert result.returncode == EX_CONFIG, (result.returncode, shown, result.stderr[-600:])
    assert not any(line.startswith("{") for line in shown), f"журнал на экране: {shown}"
    assert not any(spec.raw in line for line in shown), f"сырой текст причины на экране: {shown}"
    for word in (*DRIVER_WORDS, "Error", "Errno"):
        assert not any(word in line for line in shown), (word, shown)

    files = journal_files(journal)
    assert len(files) == 1, f"файлов журнала {len(files)}: {files}"
    named = RUN_FILE.fullmatch(files[0].name)
    assert named is not None and named["verb"] == spec.verb.replace(" ", "-"), files[0].name
    assert shown[-1] == f"подробности: {SHOWN_DIR}/{files[0].name}", shown

    cause = _cause(journal_events(journal), spec.refused_event)
    assert spec.raw in cause, f"причины «{spec.raw}» в строке {spec.refused_event} нет: {cause}"
