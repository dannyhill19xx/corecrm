"""L19: реестры слоя заказчика читаются только через ``layer_registry()`` (план 12-11, T-12-11-07).

**Почему один вход, а не два словаря на модуле.** Загрузчик слоя ленив: реестр
наполняет ``load_all()``, а шина зовёт его только в ``handler_for`` — ПОСЛЕ
валидации команды. Читатели реестров слоя — блок инструментов, генератор фикстуры
воркера, ``corecrm version``, валидатор ``tenant.set_layer`` и права агента
(``12-14``), канонизатор каналов (``12-12``), ``tenant configure`` (``12-15``) —
живут в процессах, где до них ничто не зовёт ``load_all()``: ``_agent_serve``
строит ``deps_for`` и гонит сверку раньше первого хода, ``corecrm ingest`` шину не
трогает вовсе. Прочитав ``LAYER_ORIGIN`` напрямую, такой процесс увидел бы ПУСТОЙ
словарь и решил бы, что слоя нет: команда слоя ушла бы в блок как команда скелета,
канонизатор не нашёлся бы. Поэтому ``LAYER_ORIGIN`` и ``CANONICALIZERS`` —
внутренние имена ``app/layer.py``, а читатель получает их только из
``layer_registry()``, который сам загружает слой один раз на процесс.

**Что смотрит гейт.** Разбор синтаксиса КАЖДОГО ``.py`` под ``backend/src/corecrm`` и
``backend/scripts``: имя (``ast.Name``), атрибут (``ast.Attribute``), импорт
(``from … import LAYER_ORIGIN``) и строковая константа, РАВНАЯ имени
(``getattr(layer, "LAYER_ORIGIN")``). Докстроки, упоминающие имя в прозе, равны ему
не бывают и в счёт не идут; комментариев в дереве разбора нет вовсе.

**Чего гейт не видит и не обещает:** имя, собранное во время исполнения
(``getattr(layer, "LAYER_" + "ORIGIN")``), и дерево тестов — узлы со снимком
реестров обязаны трогать сами словари (``tests/unit/test_layer_loader.py``).
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]
SRC: Final = BACKEND_ROOT / "src" / "corecrm"
SCRIPTS: Final = BACKEND_ROOT / "scripts"

#: Оба дерева читателей: продукт и генераторы золотых файлов.
SCANNED_ROOTS: Final = (SRC, SCRIPTS)

#: Единственный модуль, которому эти имена принадлежат.
LAYER_MODULE: Final = SRC / "app" / "layer.py"

#: Внутренние реестры слоя.
INTERNAL_NAMES: Final = frozenset({"LAYER_ORIGIN", "CANONICALIZERS"})

#: Единственный вход читателей.
ENTRY: Final = "layer_registry"

#: Как чинить: тест, который говорит «нельзя», но не говорит «как надо», чинят удалением.
CURE: Final = (
    "читайте реестры слоя через corecrm.app.layer.layer_registry() (поля origin, "
    "canonicalizers, labels, identity): он загружает слой сам, один раз на процесс, а "
    "прямое чтение словаря в процессе, не тронувшем шину, видит пустоту"
)


def _python_files(roots: Iterable[Path]) -> list[Path]:
    return sorted(
        path for root in roots for path in root.rglob("*.py") if "__pycache__" not in path.parts
    )


def _address(path: Path, line: int) -> str:
    try:
        shown = path.relative_to(BACKEND_ROOT)
    except ValueError:
        shown = Path(path.name)
    return f"{shown.as_posix()}:{line}"


def _mentions(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """Места, где код ОБРАЩАЕТСЯ к внутреннему имени, — четыре формы обращения."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in INTERNAL_NAMES:
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute) and node.attr in INTERNAL_NAMES:
            yield node.lineno, node.attr
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in INTERNAL_NAMES:
                    yield node.lineno, alias.name
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in INTERNAL_NAMES
        ):
            yield node.lineno, node.value


def direct_reads(files: Iterable[Path], *, home: Path | None = LAYER_MODULE) -> list[str]:
    """Адреса обращений к внутренним реестрам слоя вне их модуля."""
    found: list[str] = []
    for path in files:
        if home is not None and path.resolve() == home.resolve():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found.extend(f"{_address(path, line)} {name}" for line, name in _mentions(tree))
    return found


def entry_calls(files: Iterable[Path], *, home: Path | None = LAYER_MODULE) -> list[str]:
    """Адреса вызовов ``layer_registry()`` вне модуля слоя."""
    found: list[str] = []
    for path in files:
        if home is not None and path.resolve() == home.resolve():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", None)
            if name == ENTRY:
                found.append(_address(path, node.lineno))
    return found


def test_the_layer_registries_are_read_only_inside_the_layer_module() -> None:
    """L19. ``LAYER_ORIGIN`` и ``CANONICALIZERS`` вне ``app/layer.py`` не встречаются.

    Первая половина узла — свидетель: в своём модуле имена ЕСТЬ. Гейт, не нашедший
    имён нигде, зелен вакуумно — например, когда модуль переименовали.
    """
    assert LAYER_MODULE.is_file(), f"модуля слоя нет: {LAYER_MODULE}"
    home = ast.parse(LAYER_MODULE.read_text(encoding="utf-8"))
    assert {name for _, name in _mentions(home)} == INTERNAL_NAMES, (
        "свидетель: модуль слоя обязан держать оба реестра"
    )

    offenders = direct_reads(_python_files(SCANNED_ROOTS))
    assert offenders == [], f"реестры слоя читаются мимо единственного входа: {offenders}. {CURE}"


def test_the_census_reached_a_reader_through_the_single_entry() -> None:
    """Перепись дотянулась: вызовы ``layer_registry()`` вне модуля слоя есть в обоих деревьях.

    Гейт, не видящий ни одного читателя, не отличил бы «все читают через вход» от
    «обход не дошёл до читателей». Читатели этого плана — блок инструментов
    (``app/tool_registry.py``), ``corecrm version`` (``cli.py`` через
    ``layer_identity``) и генератор фикстуры воркера (``scripts/export_tool_schemas.py``).
    """
    calls = entry_calls(_python_files(SCANNED_ROOTS))
    assert any(call.startswith("src/corecrm/app/tool_registry.py:") for call in calls), calls
    assert any(call.startswith("scripts/export_tool_schemas.py:") for call in calls), calls


def test_the_reader_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: каждая форма обращения краснит гейт адресом; чтение через вход — нет."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        "from corecrm.app.layer import LAYER_ORIGIN\n"
        "from corecrm.app import layer\n"
        "names = layer.CANONICALIZERS\n"
        'same = getattr(layer, "LAYER_ORIGIN")\n',
        encoding="utf-8",
    )
    clean = tmp_path / "clean.py"
    clean.write_text(
        '"""Читает LAYER_ORIGIN только словами докстроки."""\n'
        "from corecrm.app.layer import layer_registry\n"
        "origin = layer_registry().origin\n",
        encoding="utf-8",
    )

    assert direct_reads([planted, clean], home=None) == [
        "planted.py:1 LAYER_ORIGIN",
        "planted.py:3 CANONICALIZERS",
        "planted.py:4 LAYER_ORIGIN",
    ]
    assert entry_calls([planted, clean], home=None) == ["clean.py:3"]
