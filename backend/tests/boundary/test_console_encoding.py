"""Критерий 8 фазы 12 (`D-10-24`): прогон не краснеет от КОДИРОВКИ КОНСОЛИ.

Узел, который падает от того, КУДА он печатает, а не от того, что он меряет,
перестаёт быть прибором. Наблюдено дважды и в ОБЕ стороны:

* консоль cp1251 — `test_deal_board_cost.py` печатал `×` (U+00D7) мимо перехвата
  pytest, полный прогон дал `UnicodeEncodeError: 'charmap' codec can't encode`,
  а изолированно тот же узел был зелен;
* `PYTHONUTF8=1` — два узла воркера читали вывод дочернего процесса в текстовом
  режиме без `encoding=`, то есть кодировкой локали. Под UTF-8 они ломались на
  байтах cp1251, под cp1251 сломались бы на байте `0x98`: в cp1251 он не
  определён, а в UTF-8 это второй байт буквы «И». Хрупкость двусторонняя.

**Перехват pytest вектором НЕ является**, и гейт на него не смотрит. Поток узла
пишется в `EncodedFile(encoding="utf-8", errors="replace")`
(`_pytest/capture.py:492-496`), а вывод на терминал при `UnicodeEncodeError`
экранируется в ASCII (`_pytest/_io/terminalwriter.py:169`). Ломает прогон только
то, что идёт МИМО перехвата. Векторов два, плюс третий, найденный базовой линией
этого же плана, — и у каждого свой узел.

1. **Печать мимо перехвата** (`console_bypass_offenders`). Внутри
   `with capsys.disabled():` / `capfd.disabled():` — любой `print(` и любой
   `*.write(`; везде — `print(..., file=sys.__stdout__|sys.__stderr__)`,
   `sys.__stdout__.write(`, `sys.__stderr__.write(`, `os.write(1|2, …)`. У такого
   вызова строковые константы и постоянные части f-строк обязаны быть ASCII.
   Смотрятся только аргументы вызова вывода, поэтому докстроки и строки, не
   попавшие в вывод, в счёт не идут по построению, а комментариев в дереве
   разбора нет вовсе.
2. **Текстовый подпроцесс без кодировки** (`text_mode_offenders`). Вызов
   `subprocess.run|check_output|check_call|call|Popen` — атрибутом модуля
   (в том числе под псевдонимом) или именем, импортированным из него, — с
   ключом `text` либо `universal_newlines` и без ключа `encoding`. Значение
   ключа красно ЛЮБОЕ, кроме литерала `False`: `text=flag` открывает текстовый
   режим так же, как `text=True`, и решается во время исполнения, то есть
   гейт, смотрящий только на литерал `True`, пропустил бы его молча.
   `encoding=None` — то же, что отсутствие ключа (кодировка локали).
3. **Кодировка оператора, унаследованная ребёнком** (`inherited_encoding_offenders`).
   `env.setdefault("PYTHONIOENCODING", …)` оставляет значение ОПЕРАТОРА: под
   `PYTHONIOENCODING=cp1251` ребёнок-Python пишет cp1251, а родитель читает его
   `encoding="utf-8"`. Замер базовой линии плана `12-01`: три узла
   `test_preflight.py` краснели ТОЛЬКО под cp1251 — то есть форма, на которую
   ссылалось лечение двух первых векторов, сама была третьим. То же у словаря,
   где ключ `"PYTHONIOENCODING"` стоит ДО распаковки `**os.environ`: распаковка
   его перекрывает. Ключ задаётся присваиванием или после распаковки.

Лечение называет текст отказа: `encoding="utf-8", errors="replace"`, а
ребёнку-Python — `PYTHONIOENCODING=utf-8` в `env` ПРИСВАИВАНИЕМ (форма
`tests/integration/test_preflight.py::_preflight`); печать мимо перехвата —
только ASCII. Это правка ЧТЕНИЯ в тестах, не поведения продукта.

Разбор идёт интерпретатором проекта: системный Python 3.10 синтаксис 3.12+ не
читает, и замер исследования оборвался на нём (`12-RESEARCH.md`, Pattern 10).
Дерево воркера читается от корня репозитория — форма `test_engine_vendoring.py`.

Чего гейт НЕ видит и не обещает: текст, пришедший в вывод через переменную
(`msg = "…"; print(msg)`), и ключи, переданные распаковкой `**opts`. Второй
половиной критерия остаётся прогон полосы под `PYTHONIOENCODING=cp1251` и под
`PYTHONUTF8=1` с одним и тем же числом красных — это шаг верификации плана, а не
узел (`12-VALIDATION.md`).
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator
from functools import cache
from pathlib import Path
from typing import Final, NamedTuple

import pytest

REPO = Path(__file__).resolve().parents[3]

BACKEND_TESTS: Final = REPO / "backend" / "tests"
WORKER_TESTS: Final = REPO / "worker" / "tests"

#: Оба дерева тестов репозитория. Третьего Python-дерева тестов нет: у
#: фронтенда свой раннер, и его вывод в консоль Python не идёт.
SCANNED_TREES: Final = (BACKEND_TESTS, WORKER_TESTS)

#: Фикстуры pytest, у которых `.disabled()` снимает перехват.
CAPTURE_FIXTURES: Final = frozenset({"capsys", "capfd", "capsysbinary", "capfdbinary"})

#: Исходные потоки процесса: `sys.__stdout__` перехват pytest не подменяет.
RAW_STREAMS: Final = frozenset({"__stdout__", "__stderr__"})

#: Дескрипторы, которые `os.write` пишет прямо в консоль.
RAW_DESCRIPTORS: Final = frozenset({1, 2})

#: Функции `subprocess`, принимающие `text=` / `universal_newlines=`.
SUBPROCESS_CALLS: Final = frozenset({"run", "check_output", "check_call", "call", "Popen"})

#: Ключи, открывающие текстовый режим.
TEXT_MODE_KEYWORDS: Final = frozenset({"text", "universal_newlines"})

#: Переменная, которой ребёнку-Python называют кодировку его потоков.
CHILD_IO_ENCODING: Final = "PYTHONIOENCODING"

CURE: Final = (
    'лечение: encoding="utf-8", errors="replace", ребёнку-Python '
    'env["PYTHONIOENCODING"] = "utf-8" (присваиванием, не setdefault); '
    "печать мимо перехвата — только ASCII (D-10-24)"
)


# ---------------------------------------------------------------------------
# Общий обход
# ---------------------------------------------------------------------------
def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _address(path: Path, root: Path, lineno: int) -> str:
    return f"{path.relative_to(root).as_posix()}:{lineno}"


def _ordered(addresses: Iterable[str]) -> list[str]:
    """Адреса `файл:строка` по файлу, затем по номеру строки ЧИСЛОМ."""

    def key(address: str) -> tuple[str, int]:
        where, _, line = address.rpartition(":")
        return where, int(line)

    return sorted(set(addresses), key=key)


def _parse(path: Path, root: Path) -> ast.Module:
    try:
        return ast.parse(path.read_text("utf-8"), filename=str(path))
    except SyntaxError as exc:  # pragma: no cover - непарсящийся файл в дереве
        where = _address(path, root, exc.lineno or 0)
        raise AssertionError(f"{where} не разбирается как Python: {exc}") from exc


# ---------------------------------------------------------------------------
# Предикат А: печать мимо перехвата pytest
# ---------------------------------------------------------------------------
def _disables_capture(item: ast.withitem) -> bool:
    expr = item.context_expr
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "disabled"
        and isinstance(expr.func.value, ast.Name)
        and expr.func.value.id in CAPTURE_FIXTURES
    )


def _is_raw_stream(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr in RAW_STREAMS
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _is_output_call(call: ast.Call) -> bool:
    """`print(` или `*.write(` — то, что внутри снятого перехвата идёт в консоль."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    return isinstance(func, ast.Attribute) and func.attr == "write"


def _writes_past_capture(call: ast.Call) -> bool:
    """Вывод мимо перехвата в ЛЮБОМ месте файла, без `with … .disabled()`."""
    func = call.func
    if isinstance(func, ast.Name) and func.id == "print":
        return any(kw.arg == "file" and _is_raw_stream(kw.value) for kw in call.keywords)
    if not (isinstance(func, ast.Attribute) and func.attr == "write"):
        return False
    if _is_raw_stream(func.value):
        return True
    if isinstance(func.value, ast.Name) and func.value.id == "os" and call.args:
        first = call.args[0]
        return (
            isinstance(first, ast.Constant)
            and type(first.value) is int
            and first.value in RAW_DESCRIPTORS
        )
    return False


def _carries_non_ascii_text(call: ast.Call) -> bool:
    """Строковые константы вызова, включая постоянные части f-строк, — не ASCII."""
    return any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and not node.value.isascii()
        for node in ast.walk(call)
    )


def _bypass_lines(tree: ast.Module) -> Iterator[int]:
    """Строки вызовов вывода мимо перехвата pytest, несущих не-ASCII текст."""
    inside_disabled: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.With | ast.AsyncWith):
            continue
        if not any(_disables_capture(item) for item in node.items):
            continue
        for statement in node.body:
            for inner in ast.walk(statement):
                if isinstance(inner, ast.Call) and _is_output_call(inner):
                    inside_disabled.add(id(inner))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if id(node) not in inside_disabled and not _writes_past_capture(node):
            continue
        if _carries_non_ascii_text(node):
            yield node.lineno


# ---------------------------------------------------------------------------
# Предикат Б: подпроцесс в текстовом режиме без encoding=
# ---------------------------------------------------------------------------
def _subprocess_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Имена модуля `subprocess` (с псевдонимами) и функций, импортированных из него."""
    modules = {"subprocess"}
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name for alias in node.names if alias.name == "subprocess"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            functions.update(
                alias.asname or alias.name for alias in node.names if alias.name in SUBPROCESS_CALLS
            )
    return modules, functions


def _is_subprocess_call(call: ast.Call, modules: set[str], functions: set[str]) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        return (
            func.attr in SUBPROCESS_CALLS
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
        )
    return isinstance(func, ast.Name) and func.id in functions


def _is_literal(node: ast.expr, value: object) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


def _opens_text_mode(call: ast.Call) -> bool:
    return any(
        kw.arg in TEXT_MODE_KEYWORDS and not _is_literal(kw.value, False) for kw in call.keywords
    )


def _names_an_encoding(call: ast.Call) -> bool:
    return any(kw.arg == "encoding" and not _is_literal(kw.value, None) for kw in call.keywords)


def _text_mode_lines(tree: ast.Module) -> Iterator[tuple[int, bool]]:
    """Каждый текстовый вызов `subprocess`: строка и «названа ли кодировка»."""
    modules, functions = _subprocess_names(tree)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and _is_subprocess_call(node, modules, functions)
            and _opens_text_mode(node)
        ):
            yield node.lineno, _names_an_encoding(node)


# ---------------------------------------------------------------------------
# Предикат В: кодировка оператора доезжает до ребёнка, которого читают как UTF-8
# ---------------------------------------------------------------------------
def _names_child_io_encoding(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == CHILD_IO_ENCODING


def _inherited_encoding_lines(tree: ast.Module) -> Iterator[int]:
    """`*.setdefault("PYTHONIOENCODING", …)` и словарь, где распаковка идёт ПОСЛЕ ключа."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setdefault"
            and node.args
            and _names_child_io_encoding(node.args[0])
        ):
            yield node.lineno
        elif isinstance(node, ast.Dict):
            named = [i for i, key in enumerate(node.keys) if _names_child_io_encoding(key)]
            spreads = [i for i, key in enumerate(node.keys) if key is None]
            if named and spreads and max(spreads) > max(named):
                yield node.lineno


# ---------------------------------------------------------------------------
# Перепись дерева: один разбор на дерево за процесс
# ---------------------------------------------------------------------------
class Census(NamedTuple):
    """Находки всех предикатов по одному дереву, адресами `файл:строка`."""

    bypass: tuple[str, ...]
    text_mode: tuple[str, ...]
    encoded: tuple[str, ...]
    inherited: tuple[str, ...]


@cache
def census(root: Path) -> Census:
    """Разобрать дерево ОДИН раз и применить к нему все предикаты.

    Кэшируются только адреса, а не деревья разбора: десять мегабайт исходников
    тестов дали бы сотни мегабайт узлов, живущих до конца быстрой полосы. Узлы
    гейта читают один разбор — без кэша полоса платила бы за него на каждом.
    """
    bypass: list[str] = []
    text_mode: list[str] = []
    encoded: list[str] = []
    inherited: list[str] = []
    for path in _python_files(root):
        tree = _parse(path, root)
        bypass.extend(_address(path, root, line) for line in _bypass_lines(tree))
        for line, has_encoding in _text_mode_lines(tree):
            (encoded if has_encoding else text_mode).append(_address(path, root, line))
        inherited.extend(_address(path, root, line) for line in _inherited_encoding_lines(tree))
    return Census(
        tuple(_ordered(bypass)),
        tuple(_ordered(text_mode)),
        tuple(_ordered(encoded)),
        tuple(_ordered(inherited)),
    )


def console_bypass_offenders(root: Path) -> list[str]:
    """Предикат А: вывод мимо перехвата pytest с не-ASCII текстом, `файл:строка`."""
    return list(census(root).bypass)


def text_mode_offenders(root: Path) -> list[str]:
    """Предикат Б: текстовые подпроцессы без `encoding=`, `файл:строка`."""
    return list(census(root).text_mode)


def encoded_text_mode_calls(root: Path) -> list[str]:
    """Текстовые подпроцессы С `encoding=` — свидетели того, что сканер дотянулся."""
    return list(census(root).encoded)


def inherited_encoding_offenders(root: Path) -> list[str]:
    """Предикат В: `PYTHONIOENCODING` ребёнка, которую может перекрыть оператор."""
    return list(census(root).inherited)


# ---------------------------------------------------------------------------
# Гейт по двум деревьям
# ---------------------------------------------------------------------------
def _across_trees(predicate: Callable[[Path], list[str]]) -> list[str]:
    found: list[str] = []
    for tree in SCANNED_TREES:
        assert tree.is_dir(), f"сканируемое дерево не существует: {tree}"
        prefix = tree.relative_to(REPO).as_posix()
        found.extend(f"{prefix}/{address}" for address in predicate(tree))
    return found


def test_no_test_prints_non_ascii_past_the_pytest_capture() -> None:
    """Печать мимо перехвата — только ASCII: консоль заказчика может быть любой."""
    offenders = _across_trees(console_bypass_offenders)
    assert offenders == [], (
        "печать не-ASCII мимо перехвата pytest — прогон зависит от кодировки консоли:\n  "
        + "\n  ".join(offenders)
        + f"\n{CURE}"
    )


def test_no_test_subprocess_opens_text_mode_without_an_encoding() -> None:
    """Текстовый подпроцесс читает вывод названной кодировкой, а не кодировкой локали."""
    offenders = _across_trees(text_mode_offenders)
    assert offenders == [], (
        "подпроцесс в текстовом режиме без encoding= — вывод читается кодировкой локали:\n  "
        + "\n  ".join(offenders)
        + f"\n{CURE}"
    )


def test_no_test_lets_the_operator_encoding_reach_a_child_it_reads_as_utf8() -> None:
    """Кодировку потоков ребёнку-Python называет ТЕСТ, а не консоль оператора."""
    offenders = _across_trees(inherited_encoding_offenders)
    assert offenders == [], (
        "PYTHONIOENCODING ребёнка перекрывается значением оператора — родитель читает "
        "вывод не той кодировкой:\n  " + "\n  ".join(offenders) + f"\n{CURE}"
    )


@pytest.mark.parametrize(
    ("tree", "witness"),
    [
        (BACKEND_TESTS, "integration/test_preflight.py:"),
        (WORKER_TESTS, "test_stt_measure.py:"),
    ],
    ids=["backend", "worker"],
)
def test_the_census_reached_the_tree_and_sees_a_correct_call(tree: Path, witness: str) -> None:
    """Перепись дотянулась: дерево есть, файлы разобраны, правильный вызов виден.

    Отсутствие дерева — красный, а не пропуск: сканер, направленный в никуда,
    зелен по той же причине, что и выключенный. Свидетель — известный вызов с
    `encoding=`: если сканер его не видит, он не видит и нарушителей, и зелень
    гейта вакуумна.
    """
    assert tree.is_dir(), f"сканируемое дерево не существует: {tree}"
    assert _python_files(tree), f"в дереве {tree} не найдено ни одного .py"
    encoded = encoded_text_mode_calls(tree)
    assert any(address.startswith(witness) for address in encoded), (
        f"сканер не увидел ни одного правильного вызова в {witness} — гейт вакуумен; "
        f"увидено: {encoded}"
    )


# ---------------------------------------------------------------------------
# Канарейки: без них «чисто» неотличимо от «сканер ничего не смотрит»
# ---------------------------------------------------------------------------
#: Подсадка с пятью случаями плана и одним лишним «не красным»: не-ASCII строка
#: внутри снятого перехвата в вызове, который НЕ выводит (`.strip()`). Сканер,
#: считающий выводом любой вызов внутри блока, на ней краснеет — проверено
#: подменой предиката при написании гейта. Второй элемент — красен ли.
CANARY: Final = (
    ("import subprocess", False),
    ("", False),
    ("", False),
    ("def probe(capsys, cmd, flag):", False),
    ('    """Докстрока со знаком × — её никто не печатает."""', False),
    ("    with capsys.disabled():", False),
    ('        label = "× в переменной, не в выводе".strip()', False),
    ('        print("×")', True),
    ("    subprocess.run(cmd, text=True)", True),
    ("    subprocess.run(cmd, text=flag)", True),
    ('    subprocess.run(cmd, text=True, encoding="utf-8")', False),
    ("    return label", False),
)

#: Каждая ветвь всех трёх предикатов — по случаю с обеих сторон правила.
BRANCHES: Final = (
    ("import os", False),
    ("import subprocess as sp", False),
    ("import sys", False),
    ("from subprocess import Popen", False),
    ("from subprocess import check_output as co", False),
    ("", False),
    ("", False),
    ("async def probe(capfd, cmd):", False),
    ("    with capfd.disabled():", False),
    ('        sys.stdout.write(f"{cmd} → готово")', True),
    ('        sys.stdout.write(f"{cmd} done")', False),
    ('    print("ок", file=sys.__stderr__)', True),
    ('    print("ok", file=sys.__stdout__)', False),
    ('    print("ок")', False),
    ('    sys.__stdout__.write("ок")', True),
    ('    os.write(2, "ок".encode())', True),
    ('    os.write(5, "ок".encode())', False),
    ("    co(cmd, universal_newlines=True)", True),
    ("    Popen(cmd, text=True)", True),
    ("    sp.call(cmd, text=True)", True),
    ("    sp.check_call(cmd, text=False)", False),
    ("    sp.run(cmd, text=True, encoding=None)", True),
    ('    sp.run(cmd, text=True, encoding="utf-8")', False),
    ("    sp.run(cmd)", False),
    ('    env.setdefault("PYTHONIOENCODING", "utf-8")', True),
    ('    env["PYTHONIOENCODING"] = "utf-8"', False),
    ('    sp.run(cmd, env={"PYTHONIOENCODING": "utf-8", **os.environ})', True),
    ('    sp.run(cmd, env={**os.environ, "PYTHONIOENCODING": "utf-8"})', False),
)


def _plant(tmp_path: Path, lines: tuple[tuple[str, bool], ...]) -> list[str]:
    (tmp_path / "probe.py").write_text(
        "\n".join(line for line, _ in lines) + "\n", encoding="utf-8"
    )
    return [f"probe.py:{number}" for number, (_, red) in enumerate(lines, 1) if red]


def _every_predicate(root: Path) -> list[str]:
    return _ordered(
        console_bypass_offenders(root)
        + text_mode_offenders(root)
        + inherited_encoding_offenders(root)
    )


def test_the_console_encoding_scanner_actually_catches(tmp_path: Path) -> None:
    """Канарейка плана: пять случаев, ровно три адреса с номерами строк подсадки.

    Обе стороны каждого правила: `print("×")` внутри снятого перехвата красен, а
    `×` в докстроке и в не выводящем вызове — нет; `text=True` и `text=flag` без кодировки
    красны, а с `encoding="utf-8"` — нет. Сканер, краснеющий на любой кириллице,
    запретил бы собственную докстроку, и его бы выключили.
    """
    expected = _plant(tmp_path, CANARY)
    assert len(expected) == 3
    assert _every_predicate(tmp_path) == expected


def test_every_branch_of_every_predicate_actually_catches(tmp_path: Path) -> None:
    """Каждая ветвь предикатов краснеет на своей подсадке и молчит на парной.

    `capfd` и `async def`, `*.write` внутри снятого перехвата, `file=sys.__stderr__`,
    `sys.__stdout__.write`, `os.write(2, …)` против `os.write(5, …)`; функция,
    импортированная из `subprocess` под псевдонимом и без, модуль под псевдонимом,
    `universal_newlines=`, литерал `False`, `encoding=None`; `setdefault` против
    присваивания и ключ до распаковки `**os.environ` против ключа после неё.
    """
    expected = _plant(tmp_path, BRANCHES)
    assert _every_predicate(tmp_path) == expected
