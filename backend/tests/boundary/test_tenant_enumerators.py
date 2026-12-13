"""Перепись читателей реестра контуров: надгробие видно каждому (критерий 10, план ``12.1-09``).

С ревизии ``0047`` строка ``app.tenant`` удалённого контура остаётся надгробием
(``deleted_at``). Читатель, не знающий о нём, увидел бы удалённый контур живым: напоминание
о задачах, окно дайджеста, имя контура на экране, строка журнала отказов, перечень каналов.
Поэтому КАЖДЫЙ строковый литерал ``backend/src``, читающий реестр (``from``/``join
app.tenant``), несёт предикат ``deleted_at is null`` — либо стоит в :data:`EXCEPTIONS` с
письменным доводом. Удаление строки реестра (``delete from app.tenant`` уборки сида
владельцем) — запись, а не чтение, и в перепись не входит.

Узел быстрый и без базы: читает исходники через ``ast``. Докстроки не в счёт — это текст,
а не запрос. Канарейка (:func:`test_the_census_catches_a_planted_reader`) сажает литерал без
предиката во временный модуль: перепись, ничего не смотрящая, была бы зелёной всегда.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

from tests.conftest import BACKEND_ROOT

#: Корень переписи.
SOURCE_ROOT: Final = BACKEND_ROOT / "src" / "corecrm"

#: Чтение реестра: ``from``/``join`` таблицы ``app.tenant`` (не ``app.tenant_config``).
READS_REGISTRY: Final = re.compile(r"\b(?:from|join)\s+app\.tenant\b(?!_)", re.IGNORECASE)

#: Удаление строки реестра — запись, а не чтение.
DELETES_REGISTRY: Final = re.compile(r"\bdelete\s+from\s+app\.tenant\b(?!_)", re.IGNORECASE)

#: Предикат надгробия.
TOMBSTONE_PREDICATE: Final = re.compile(r"\bdeleted_at\s+is\s+null\b", re.IGNORECASE)

#: Читатели, которым предикат НЕ нужен, — ``(путь от src/corecrm, владелец литерала)`` → довод.
#: Владелец — имя, которому литерал присвоен, иначе функция, в которой он стоит.
EXCEPTIONS: Final[dict[tuple[str, str], str]] = {
    ("app/tenants/onboarding.py", "_CONTOUR_SQL"): (
        "онбординг читает надгробие, чтобы ОТКАЗАТЬ (CONTOUR_DELETED): без чтения проход "
        "засчитал бы строку реестра частью «контур» и стал бы достраивать роли удалённого"
    ),
    ("app/tenants/configure.py", "_CONTOUR_SQL"): (
        "tenant configure читает надгробие, чтобы отказать строкой CONTOUR_DELETED, а не "
        "«контура нет»: машинное имя занято навсегда, и человек должен это прочитать"
    ),
    ("app/commands/tenant_create.py", "_EXISTS_SQL"): (
        "команда отвечает CONTOUR_TAKEN и надгробию: слаг удалённого контура занят навсегда, "
        "предикат открыл бы вторую вставку того же id"
    ),
    ("app/commands/pipeline_create.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS, не перечисление; у удалённого контура нет "
        "ни учёток, ни сессий — операция удаления снимает их той же транзакцией"
    ),
    ("app/commands/agent_account_create.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод pipeline.create"
    ),
    # План 12.2-03: пять писателей состава этапов задач идут по очереди на строке своего контура.
    ("app/commands/task_stage_init.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод pipeline.create; транзакцию удалённого "
        "контура и так отвергает app.assert_contour_alive (0054) до первого оператора"
    ),
    ("app/commands/task_stage_create.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод task_stage_init"
    ),
    ("app/commands/task_stage_rename.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод task_stage_init"
    ),
    ("app/commands/task_stage_reorder.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод task_stage_init"
    ),
    ("app/commands/task_stage_archive.py", "_LOCK_CONTOUR_SQL"): (
        "блокировка СВОЕЙ строки реестра под RLS — довод task_stage_init"
    ),
    ("app/tenants/deletion.py", "_CONTOUR_SQL"): (
        "tenant delete читает надгробие, чтобы повтор на удалённом контуре не трогал базу и "
        "доделал байты (план 12.1-10); предикат отдал бы «контура нет», и байты остались бы"
    ),
    ("cli.py", "_CHANNEL_TENANT_BY_ID_SQL"): (
        "channel set/list читают надгробие, чтобы отказать строкой, а не «контура нет»"
    ),
    ("cli.py", "_CHANNEL_TENANT_BY_SLUG_SQL"): "та же причина по слагу",
}

#: Перечислители реестра, которые перепись ОБЯЗАНА найти с предикатом — непустота прибора.
ENUMERATORS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("cli.py", "_OVERDUE_SQL"),
        ("cli.py", "_CHANNEL_LIST_SQL"),
        ("app/commands/digest_send.py", "_WINDOW_SQL"),
        ("app/queries/agent_runs.py", "_IDENTITY_SQL"),
        ("app/queries/tasks.py", "_BOUNDS"),
        ("app/failures.py", "_INSERT_SQL"),
    }
)


def _owner_of(stack: list[ast.AST]) -> str:
    """Имя, которому присвоен литерал, иначе функция, в которой он стоит, иначе модуль."""
    for node in reversed(stack):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    return target.id
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            return node.target.id
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return node.name
    return "<module>"


def _text_of(node: ast.AST) -> str | None:
    """Текст строкового литерала; у f-строки подстановки — ``{}``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else "{}"
            for part in node.values
        )
    return None


def registry_reads(root: Path) -> dict[tuple[str, str], bool]:
    """``(путь, владелец)`` → несёт ли КАЖДЫЙ литерал этого владельца предикат надгробия."""
    found: dict[tuple[str, str], bool] = {}

    def visit(node: ast.AST, stack: list[ast.AST], path: str) -> None:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # докстрока или строка-выражение — текст, а не запрос
        text = _text_of(node)
        if text is not None:
            if READS_REGISTRY.search(DELETES_REGISTRY.sub("", text)):
                key = (path, _owner_of(stack))
                found[key] = found.get(key, True) and bool(TOMBSTONE_PREDICATE.search(text))
            if isinstance(node, ast.JoinedStr):
                return  # части f-строки уже прочитаны целиком
        for child in ast.iter_child_nodes(node):
            visit(child, [*stack, node], path)

    for file in sorted(root.rglob("*.py")):
        relative = file.relative_to(root).as_posix()
        visit(ast.parse(file.read_text(encoding="utf-8")), [], relative)
    return found


def _bare(found: dict[tuple[str, str], bool]) -> list[str]:
    return [
        f"{path}: {owner}"
        for (path, owner), guarded in sorted(found.items())
        if not guarded and (path, owner) not in EXCEPTIONS
    ]


def test_every_registry_reader_skips_the_tombstone_or_is_declared() -> None:
    """Литерал, читающий реестр, несёт ``deleted_at is null`` либо объявлен с доводом."""
    bare = _bare(registry_reads(SOURCE_ROOT))
    assert not bare, (
        "читатели app.tenant без предиката надгробия и без объявленного довода — удалённый "
        "контур им виден живым:\n  " + "\n  ".join(bare)
    )


def test_the_census_reached_the_enumerators_and_the_exceptions_did_not_rot() -> None:
    """Перечислители найдены С предикатом; каждое исключение ещё существует и без него."""
    found = registry_reads(SOURCE_ROOT)
    unguarded = sorted(key for key in ENUMERATORS if found.get(key) is not True)
    assert not unguarded, f"перечислители не найдены или без предиката надгробия: {unguarded}"
    rotten = sorted(key for key in EXCEPTIONS if key not in found)
    assert not rotten, f"исключения переписи больше не читают реестр — уберите их: {rotten}"
    needless = sorted(key for key in EXCEPTIONS if found.get(key) is True)
    assert not needless, f"исключения уже несут предикат — довод не нужен: {needless}"
    empty = sorted(key for key, reason in EXCEPTIONS.items() if not reason.strip())
    assert not empty, f"исключение без письменного довода: {empty}"


def test_the_census_catches_a_planted_reader(tmp_path: Path) -> None:
    """Канарейка: литерал без предиката красит перепись именем файла; прочее — нет."""
    (tmp_path / "planted.py").write_text(
        '_PLANTED_SQL = "select slug from app.tenant where id = %s"\n'
        '_GUARDED_SQL = "select slug from app.tenant t where t.deleted_at is null"\n'
        '_CONFIG_SQL = "select layer_tools from app.tenant_config"\n'
        "def wipe(conn):\n"
        '    conn.execute("delete from app.tenant where id = %s", (1,))\n'
        'def doc():\n    """select slug from app.tenant — докстрока, не запрос."""\n',
        encoding="utf-8",
    )
    assert _bare(registry_reads(tmp_path)) == ["planted.py: _PLANTED_SQL"]
