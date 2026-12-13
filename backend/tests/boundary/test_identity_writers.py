"""W1: продуктовый писатель идентичности ставит ``match_key`` ЯВНО (план ``12-12``, T-12-12-03).

**Зачем.** Ревизия ``0046`` дала ``public.identity`` триггер умолчания
``match_key := value`` — для вставок мимо продукта (двадцать сырых вставок в
семнадцати тестовых модулях, ручная правка оператора). У продуктового писателя
умолчание — ловушка: контур, которому объявлена реализация
``identity.canonicalize``, получил бы от писателя, забывшего ключ, ТОЧНЫЙ ключ
молча — склейка двух написаний одного номера не случилась бы, и никто бы этого не
увидел. Поэтому умолчание остаётся, а продукт на него не опирается: каждый строковый
литерал ``backend/src``, вставляющий идентичность, перечисляет ``match_key`` в списке
колонок, и каждый литерал ``update public.identity``, присваивающий ``value``,
присваивает в том же операторе и ``match_key`` (иначе ключ устаревает: триггера на
``update`` нет намеренно — довод ревизии ``0046``).

**Что смотрит гейт.** Разбор синтаксиса каждого ``.py`` под ``backend/src/corecrm``:
строковые константы (неявная склейка соседних литералов — одна константа, так
пишутся все запросы проекта) без докстрок, пробелы свёрнуты, регистр снят.

**Чего гейт не видит и не обещает:** запрос, собранный во время исполнения
(``sql.SQL`` с идентификатором таблицы, ``+``, ``.format``), ``copy`` и вставку через
представление. Продуктовых писателей такого рода нет; узел «перепись дотянулась»
держит ИМЕНАМИ, что все три настоящих писателя гейтом найдены.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]
SRC: Final = BACKEND_ROOT / "src" / "corecrm"

#: Три писателя идентичности продукта — ИМЕНАМИ (``12-RESEARCH.md`` Pattern 5, п. 4):
#: два решения человека (триаж, применение импорта) и загрузчик сида.
WRITERS: Final = frozenset(
    {
        "app/commands/triage_attach.py",
        "app/commands/import_apply.py",
        "seed/loader.py",
    }
)

#: Сколько литералов ``update public.identity``, правящих ``value``, в продукте сегодня.
#: Ноль — замер плана (``grep -rn "update public.identity" backend/src``). Число стоит
#: литералом, чтобы первый такой писатель встретил узел и решение, а не прошёл молча.
VALUE_UPDATES: Final = 0

_INSERT: Final = re.compile(r"\binsert\s+into\s+public\.identity\b(?P<tail>.*)", re.DOTALL)
_COLUMNS: Final = re.compile(r"^\s*\((?P<columns>[^)]*)\)")
_UPDATE: Final = re.compile(r"\bupdate\s+public\.identity\b(?P<tail>.*)", re.DOTALL)
_SET: Final = re.compile(r"\bset\b(?P<assignments>.*?)(?:\bwhere\b|\bfrom\b|\breturning\b|$)")
_ASSIGNS_VALUE: Final = re.compile(r"(?:^|,)\s*value\s*=")
_ASSIGNS_KEY: Final = re.compile(r"(?:^|,)\s*match_key\s*=")

#: Как чинить: тест, который говорит «нельзя», но не говорит «как надо», чинят удалением.
CURE: Final = (
    "назовите match_key явно: ключ = canonicalize(kind, value) реализации контура "
    "(corecrm.app.identity_keys.canonicalizer_for(uow), один вызов на команду; сид — exact). "
    "Умолчание триггера 0046 — для вставок мимо продукта, а не для писателей"
)


def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _docstrings(tree: ast.Module) -> set[int]:
    """Идентификаторы узлов-докстрок: первая константа-строка тела модуля, класса, функции."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def _literals(path: Path) -> Iterator[tuple[int, str]]:
    """Строковые константы файла без докстрок — свёрнутые пробелы, снятый регистр."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.lineno, " ".join(node.value.split()).lower()


def _address(path: Path, line: int, root: Path) -> str:
    return f"{path.relative_to(root).as_posix()}:{line}"


def inserts(files: Iterable[Path], root: Path) -> dict[str, bool]:
    """Литералы вставки в ``public.identity``: адрес → назван ли ``match_key`` в колонках.

    Вставка без списка колонок (``values`` сразу, ``select``) — тоже «не назван»:
    порядок колонок таблицы не есть объявление ключа.
    """
    found: dict[str, bool] = {}
    for path in files:
        for line, text in _literals(path):
            for match in _INSERT.finditer(text):
                columns = _COLUMNS.match(match.group("tail"))
                named = columns is not None and "match_key" in {
                    column.strip() for column in columns.group("columns").split(",")
                }
                found[_address(path, line, root)] = named
    return found


def value_updates(files: Iterable[Path], root: Path) -> dict[str, bool]:
    """Литералы ``update public.identity``, присваивающие ``value``: адрес → правится ли ключ."""
    found: dict[str, bool] = {}
    for path in files:
        for line, text in _literals(path):
            for match in _UPDATE.finditer(text):
                assignments = _SET.search(match.group("tail"))
                if assignments is None:
                    continue
                body = assignments.group("assignments")
                if _ASSIGNS_VALUE.search(body):
                    found[_address(path, line, root)] = bool(_ASSIGNS_KEY.search(body))
    return found


def test_every_product_insert_of_an_identity_names_match_key() -> None:
    """W1. Ни один литерал продукта не вставляет идентичность без ``match_key``."""
    found = inserts(_python_files(SRC), SRC)
    offenders = sorted(address for address, named in found.items() if not named)
    assert offenders == [], f"идентичность вставляется без ключа: {offenders}. {CURE}"


def test_every_product_update_of_an_identity_value_also_sets_match_key() -> None:
    """W1. Ни один литерал продукта не правит ``value`` без ``match_key`` в том же операторе."""
    found = value_updates(_python_files(SRC), SRC)
    offenders = sorted(address for address, keyed in found.items() if not keyed)
    assert offenders == [], f"значение правится без ключа: {offenders}. {CURE}"


def test_the_census_reached_the_three_writers_and_counted_the_value_updates() -> None:
    """Перепись дотянулась: писатели-вставки — три ИМЕНАМИ, правок ``value`` — объявленное число.

    Гейт, не нашедший ни одной вставки, был бы зелёным вакуумно — например, если
    запросы переедут в константы другой формы. Четвёртый писатель встретит этот
    узел и решение (``WRITERS``), а не только узел «ключ назван».
    """
    found = inserts(_python_files(SRC), SRC)
    writers = {address.rpartition(":")[0] for address in found}
    assert writers == WRITERS, (
        f"писатели идентичности в продукте: {sorted(writers)}; объявлены: {sorted(WRITERS)}"
    )
    assert len(found) == len(WRITERS), f"у писателя больше одной вставки: {sorted(found)}"
    updates = value_updates(_python_files(SRC), SRC)
    assert len(updates) == VALUE_UPDATES, (
        f"правок value в продукте {len(updates)} ({sorted(updates)}), объявлено {VALUE_UPDATES}"
    )


def test_the_writer_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: вставка без ключа и правка ``value`` без ключа — два адреса; чистое — ноль."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        '"""Докстрока: insert into public.identity (id, value) — проза, не запрос."""\n'
        "INSERT_SQL = (\n"
        '    "insert into public.identity (id, tenant_id, contact_id, kind, value)"\n'
        '    " values (%s, %s, %s, %s, %s)"\n'
        ")\n"
        'UPDATE_SQL = "update public.identity set value = %s where id = %s"\n',
        encoding="utf-8",
    )
    clean = tmp_path / "clean.py"
    clean.write_text(
        "INSERT_SQL = (\n"
        '    "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"\n'
        '    " values (%s, %s, %s, %s, %s, %s)"\n'
        ")\n"
        'UPDATE_SQL = "update public.identity set value = %s, match_key = %s where id = %s"\n'
        'RECOMPUTE_SQL = "update public.identity set match_key = %s where id = %s"\n',
        encoding="utf-8",
    )

    files = [planted, clean]
    missing_key = sorted(a for a, named in inserts(files, tmp_path).items() if not named)
    stale_key = sorted(a for a, keyed in value_updates(files, tmp_path).items() if not keyed)
    assert missing_key + stale_key == ["planted.py:3", "planted.py:6"], (missing_key, stale_key)
    assert inserts(files, tmp_path) == {"planted.py:3": False, "clean.py:2": True}
    assert value_updates(files, tmp_path) == {"planted.py:6": False, "clean.py:5": True}


# ---------------------------------------------------------------------------
# WR-B01: писатель идентичности — под общим замком ключей контура
# ---------------------------------------------------------------------------

#: Писатели, работающие под ролью приложения в транзакции шины, — замок у них обязателен.
#: Загрузчик сида пишет ролью-владельцем без тенанта в GUC и кладёт ``exact`` (``D-12-20``):
#: пересчёт ``tenant.set_layer`` с сидом одновременно не идёт, и замок ему нечего охранять.
LOCKED_WRITERS: Final = WRITERS - {"seed/loader.py"}

#: Вход писателя — общий замок плюс реализация контура (``identity_keys``).
WRITE_ENTRY: Final = "canonicalizer_for_write"

#: Вход читателя — без замка; писателю он не годится.
READ_ENTRY: Final = "canonicalizer_for"


def entries(path: Path) -> set[str]:
    """Имена входов ``identity_keys``, которые модуль ЗОВЁТ (вызов по имени)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {WRITE_ENTRY, READ_ENTRY}
    }


def test_every_identity_writer_takes_the_shared_keys_lock() -> None:
    """WR-B01. Писатель зовёт ``canonicalizer_for_write`` и не зовёт читательский вход.

    Писатель, прочитавший реализацию без замка, вставил бы строку с ключом прежней
    реализации после чтения идентичностей пересчётом — смешанные ключи под одной
    конфигурацией (узел E7 ``test_identity_canonicalize.py`` — гонка вживую).
    """
    assert LOCKED_WRITERS, "писателей под замком нет — узел ничего не проверяет"
    seen = {writer: entries(SRC / writer) for writer in sorted(LOCKED_WRITERS)}
    offenders = {writer: sorted(names) for writer, names in seen.items() if names != {WRITE_ENTRY}}
    assert offenders == {}, (
        f"писатель идентичности без общего замка ключей: {offenders}. Зовите "
        f"corecrm.app.identity_keys.{WRITE_ENTRY}(uow) до первой записи в public.identity"
    )
