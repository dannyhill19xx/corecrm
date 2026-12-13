"""Экран одноразового глагола обёртки — только строки поставки (критерий 23 § Phase 12.1).

План ``12.1-01``, задача 2 (``D-12-24``). Узел A6 плана ``12-15`` — неверный DSN, строки
поставки на экране, причина в журнале — раздан КАЖДОМУ глаголу, который ``bin/corecrm``
исполняет через ``dc run --rm … corecrm <глагол>`` и который ходит в базу, под двумя консолями.

* **A6** (:func:`test_a6_…`, таблица × консоль): код 78; ни одна строка экрана не начинается
  с ``{`` и не несёт слов драйвера (:data:`DRIVER_WORDS`); последняя строка —
  «подробности: <каталог на хосте>/<файл>»; файл журнала один, его имя
  ``<UTC>-<глагол через дефис>-<8 hex>.jsonl``, и текст драйвера лежит в нём.
* **Перепись** (:func:`test_the_one_shot_verbs_of_the_wrapper_are_exactly_the_table`):
  глаголы обёртки равны ключам :data:`ONE_SHOT_DB_VERBS` плюс объявленным исключениям;
  подглаголы раскрываются парсером ``corecrm`` — новый подглагол (``tenant delete``) краснит
  узел, пока у него нет строки. Канарейка подсаженной строки держит, что перепись не слепа.

A6 — подпроцессы без базы (≈ 4 с на ребёнка, у глаголов с пулом ≈ 15 с), поэтому
``slow``; перепись — чтение текста и парсера, быстрая полоса.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Final

import pytest

from corecrm import cli
from tests.boundary.test_delivery_contract import without_comments
from tests.one_shot_screen_support import (
    CONSOLES,
    DRIVER_WORDS,
    NO_DATABASE_VERBS,
    ONE_SHOT_DB_VERBS,
    SHOWN_DIR,
    UNREACHABLE_DSN,
    child_cli,
    journal_events,
    journal_files,
    screen_lines,
)

REPO: Final = Path(__file__).resolve().parents[3]
WRAPPER: Final = REPO / "bin" / "corecrm"

#: Отказ конфигурации процесса (``cli._EX_CONFIG``) — литералом: узел читает поведение.
EX_CONFIG: Final = 78

#: Имя файла журнала запуска: UTC-метка, глагол через дефис, 8 hex.
RUN_FILE: Final = re.compile(
    r"(?P<at>\d{8}T\d{6}Z)-(?P<verb>[a-z][a-z-]*)-(?P<tail>[0-9a-f]{8})\.jsonl"
)

#: События журнала, в которых лежит причина отказа: строка драйвера, отказ глагола, сбой запуска.
_CAUSE_EVENTS: Final = ("driver.log", "run.failed")


def _carries_the_cause(event: dict[str, object]) -> bool:
    name = str(event.get("event"))
    if name not in _CAUSE_EVENTS and not name.endswith(".refused"):
        return False
    return "connect" in json.dumps(event, ensure_ascii=False).lower()


@pytest.mark.slow
@pytest.mark.parametrize("encoding", CONSOLES)
@pytest.mark.parametrize("verb", sorted(ONE_SHOT_DB_VERBS))
def test_a6_the_screen_of_a_one_shot_verb_carries_only_delivery_lines(
    tmp_path: Path, verb: str, encoding: str
) -> None:
    """A6. База недоступна: строки поставки и «подробности: <путь>», драйвер — только в файле."""
    journal = tmp_path / "journal"
    argv = ONE_SHOT_DB_VERBS[verb](tmp_path, UNREACHABLE_DSN)
    result = child_cli(argv, journal_dir=journal, encoding=encoding)
    shown = screen_lines(result)
    print(f"[{encoding}] {verb}: code {result.returncode}", *shown, sep="\n")

    assert result.returncode == EX_CONFIG, (result.returncode, shown)
    assert len(shown) >= 2, shown
    assert not any(line.startswith("{") for line in shown), f"журнал на экране: {shown}"
    for word in DRIVER_WORDS:
        assert not any(word in line for line in shown), (word, shown)

    files = journal_files(journal)
    assert len(files) == 1, f"файлов журнала {len(files)}: {files}"
    named = RUN_FILE.fullmatch(files[0].name)
    assert named is not None, files[0].name
    assert named["verb"] == verb.replace(" ", "-"), files[0].name
    assert shown[-1] == f"подробности: {SHOWN_DIR}/{files[0].name}", shown

    events = journal_events(journal)
    assert any(_carries_the_cause(event) for event in events), (
        f"причины отказа в журнале нет: {[event.get('event') for event in events]}"
    )


# ---------------------------------------------------------------------------
# Перепись глаголов обёртки
# ---------------------------------------------------------------------------

#: ``corecrm <глагол> [<подглагол>]`` — слово после пробела и перед пробелом/концом строки.
#: ``id -u corecrm)`` и ``chown corecrm:corecrm`` в сценарии отдачи каталога сюда не попадают.
_INVOCATION: Final = re.compile(r"(?:^|\s)corecrm ([a-z][a-z-]*)(?: ([a-z][a-z-]*))?(?=\s|$)")


def _subverbs(verb: str) -> list[str]:
    """Подглаголы ``corecrm <глагол>`` по парсеру — пусто, если их нет."""
    top = next(
        action
        for action in cli.build_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    parser = top.choices.get(verb)
    if parser is None:
        return []
    nested = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    return sorted(nested[0].choices) if nested else []


def wrapper_verbs(text: str) -> set[str]:
    """Глаголы, которые обёртка исполняет ``dc run --rm … corecrm …``, с раскрытыми подглаголами.

    Продолжения строк (``\\`` в конце) склеиваются, комментарии снимаются. Подглагол, названный
    в строке буквально (``corecrm tenant configure``), берётся как есть; без него — ВСЕ
    подглаголы парсера: ``"$@"`` передаёт любой.
    """
    joined = text.replace("\\\n", " ")
    found: set[str] = set()
    for line in without_comments(joined.splitlines()):
        if "dc run --rm" not in line:
            continue
        for verb, sub in _INVOCATION.findall(line):
            if sub:
                found.add(f"{verb} {sub}")
            elif subverbs := _subverbs(verb):
                found.update(f"{verb} {name}" for name in subverbs)
            else:
                found.add(verb)
    return found


def test_the_one_shot_verbs_of_the_wrapper_are_exactly_the_table() -> None:
    """Глаголы обёртки = строки A6 + объявленные исключения; расхождение называет глагол."""
    found = wrapper_verbs(WRAPPER.read_text(encoding="utf-8"))
    declared = set(ONE_SHOT_DB_VERBS) | set(NO_DATABASE_VERBS)
    assert found - declared == set(), (
        f"обёртка исполняет глаголы без строки A6: {sorted(found - declared)} — внесите их в "
        "tests/one_shot_screen_support.py (ONE_SHOT_DB_VERBS или NO_DATABASE_VERBS с доводом)"
    )
    assert declared - found == set(), (
        f"строки A6 у глаголов, которых обёртка не исполняет: {sorted(declared - found)}"
    )
    assert not set(ONE_SHOT_DB_VERBS) & set(NO_DATABASE_VERBS), "глагол в двух списках"
    assert all(reason.strip() for reason in NO_DATABASE_VERBS.values()), "исключение без довода"


def test_the_census_of_the_wrapper_sees_a_planted_verb() -> None:
    """Канарейка: подсаженный ``dc run`` нового глагола и продолжение строки — перепись их видит."""
    text = WRAPPER.read_text(encoding="utf-8")
    before = wrapper_verbs(text)
    # Подсаженный глагол — НЕ из обёртки: `storage relayout` с плана 12.1-08 в ней уже есть, и
    # канарейка на нём перестала бы видеть разность.
    planted = (
        text
        + '\ncmd_planted() {\n    dc run --rm -v "$x:/y" \\\n'
        + '        migrate corecrm planted-canary check "$@"\n}\n'
        + '# dc run --rm migrate corecrm commented-out "$@"\n'
    )
    assert wrapper_verbs(planted) - before == {"planted-canary check"}
    assert {"tenant create", "tenant configure", "backup", "restore"} <= before, before
