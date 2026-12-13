"""Критерий 17 § Phase 12, половина 2: прогон не может убрать контур, которого не клал.

**Откуда (``D-11-49``).** Узлы, кладущие сид, клали его мастер-сидом по умолчанию, то
есть под идентификатором демонстрационного контура базы разработки
(``id_for("tenant", "demo", master=DEFAULT_MASTER_SEED)``). Уборка сида гасит
аудит-триггеры, поэтому прогон медленных модулей с ``TEST_DATABASE_URL`` на базе
разработки 2026-11-08 снял ``demo`` целиком и не оставил ни строки в
``audit.change_log``. План ``12-02`` перевёл узлы на тестовую идентичность
(``tests/seed_identity_support.py``); этот модуль держит, чтобы вернуть прежнее было
нельзя незаметно.

**Сторож (узлы G0–G6).** Сессионная ``autouse``-фикстура корневого ``conftest.py``
оборачивает АТРИБУТЫ ``corecrm.seed.loader.load`` и ``loader.wipe_tenant``, а общая
уборка ``wipe_seed_tenant`` отказывает сама, первой строкой. Отказ — до первого
запроса к базе: адрес в узлах — пустышка, которая не резолвится, и отличие «отказ
сторожа» от «ошибка соединения» видно по ТИПУ исключения.

Чего сторож не видит и почему это не дыра: модуль, импортировавший ``load`` ИМЕНЕМ
(``from corecrm.seed.loader import load``) на загрузке, связал оригинал при сборе, и
подмена атрибута его не достаёт. Это держит не сторож, а перепись (задача 2 плана
``12-03``): вызов атрибутом либо запись-исключение с доводом.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest

from corecrm.cli import main
from corecrm.seed import loader
from corecrm.seed.generator import Dataset
from tests.conftest import BACKEND_ROOT
from tests.seed.test_seed_cli import small_dataset
from tests.seed_identity_support import (
    _LAID_BY_THIS_RUN,
    DEMO_TENANT_ID,
    NEIGHBOUR_DEMO_TENANT_ID,
    TEST_TENANT_ID,
    DemoTargeted,
    lay_own_contour,
    mark_laid_by_this_run,
    refuse_demo_target,
    small_test_dataset,
    unmark_laid_by_this_run,
    wipe_seed_tenant,
)

#: Адрес-пустышка: хост ``invalid`` не резолвится (RFC 6761). Обращение к базе по
#: нему падает ``psycopg.OperationalError`` — то есть узел, у которого сторож снят,
#: краснеет ошибкой соединения, а не отказом, и разница видна типом.
INVALID_DSN: Final = "postgresql://invalid/x"

ROOT_CONFTEST: Final = BACKEND_ROOT / "tests" / "conftest.py"

#: Имя сессионной фикстуры сторожа. Одно место: узел формы ищет её по имени.
GUARD_FIXTURE: Final = "_seed_demo_guard"


def _silent(_line: str) -> None:
    return None


# ---------------------------------------------------------------------------
# Задача 1: сторож
# ---------------------------------------------------------------------------


def _decorator_keywords(node: ast.FunctionDef) -> dict[str, object]:
    """Ключи ``@pytest.fixture(...)`` функции: литералы по имени ключа."""
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "pytest.fixture":
            return {
                keyword.arg: keyword.value.value
                for keyword in decorator.keywords
                if keyword.arg is not None and isinstance(keyword.value, ast.Constant)
            }
    return {}


def test_the_guard_is_a_session_autouse_fixture_of_the_root_conftest() -> None:
    """G0: сторож — сессионная ``autouse``-фикстура корневого ``conftest.py``, и она стоит.

    Два утверждения, и ни одно не следует из другого. Форма в тексте — что сторож
    включается в КАЖДОМ прогоне, а не там, где его попросили: модульная фикстура
    стерегла бы модуль, функциональная — узел. Состояние процесса — что в этом
    прогоне атрибуты загрузчика действительно обёрнуты (``functools.wraps`` кладёт
    ``__wrapped__``): фикстура с верной сигнатурой и пустым телом прошла бы первое
    утверждение.
    """
    tree = ast.parse(ROOT_CONFTEST.read_text("utf-8"), filename=str(ROOT_CONFTEST))
    found = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == GUARD_FIXTURE
    ]
    assert len(found) == 1, (
        f"в {ROOT_CONFTEST.name} ровно одна фикстура {GUARD_FIXTURE} ожидалась, найдено "
        f"{len(found)}: без неё любой путь прогона может нацелиться на демо (D-11-49)"
    )
    keywords = _decorator_keywords(found[0])
    assert keywords.get("scope") == "session" and keywords.get("autouse") is True, (
        f"{GUARD_FIXTURE} объявлена с {keywords}: сторож обязан быть scope='session' и "
        "autouse=True — иначе он стережёт место, а не прогон"
    )
    unwrapped = [
        name
        for name in ("load", "wipe_tenant")
        if not hasattr(getattr(loader, name), "__wrapped__")
    ]
    assert not unwrapped, f"в этом прогоне не обёрнуты атрибуты загрузчика: {unwrapped}"


def test_loading_the_default_dataset_is_refused_before_the_database() -> None:
    """G1: ``loader.load`` набора по умолчанию (тенант = демо) отказывает до базы."""
    dataset = small_dataset()
    assert dataset.tenant.id == DEMO_TENANT_ID, (
        "набор по умолчанию перестал быть демо — узлу нечего проверять"
    )
    with pytest.raises(DemoTargeted) as refused:
        loader.load(dataset, database_url=INVALID_DSN, announce=_silent)
    said = str(refused.value)
    assert "loader.load" in said and str(DEMO_TENANT_ID) in said, said


def test_wiping_the_demo_contour_through_the_loader_is_refused() -> None:
    """G2: ``loader.wipe_tenant`` с идентификатором демо отказывает до базы."""
    with pytest.raises(DemoTargeted) as refused:
        loader.wipe_tenant(INVALID_DSN, tenant_id=DEMO_TENANT_ID)
    said = str(refused.value)
    assert "loader.wipe_tenant" in said and str(DEMO_TENANT_ID) in said, said


def test_the_shared_wipe_refuses_the_neighbour_of_the_demo() -> None:
    """G3: общая уборка ``wipe_seed_tenant`` отказывает на соседе демо по умолчанию.

    Отказ живёт ВНУТРИ функции, а не в обёртке атрибута: тринадцать модулей держат
    её импортом по имени (псевдоним ``_wipe_seed_tenant``) с загрузки модуля, и
    подмена атрибута их бы не достала (передача плана ``12-02``).
    """
    with pytest.raises(DemoTargeted) as refused:
        wipe_seed_tenant(INVALID_DSN, NEIGHBOUR_DEMO_TENANT_ID)
    said = str(refused.value)
    assert "wipe_seed_tenant" in said and str(NEIGHBOUR_DEMO_TENANT_ID) in said, said


def test_the_seed_command_without_a_test_master_seed_is_refused() -> None:
    """G4: ``corecrm seed`` без ``--master-seed`` — отказ сторожа, а не загрузка.

    Путь CLI идёт через атрибут модуля: ``cli._cmd_seed`` зовёт ``loader.load(...)``
    во время вызова, поэтому обёртка атрибута достаёт и команду, и любой узел,
    зовущий ``main([... "seed" ...])``. Манифест команда пишет ПОСЛЕ загрузки — отказ
    не оставляет и файла.
    """
    with pytest.raises(DemoTargeted) as refused:
        main(["--database-url", INVALID_DSN, "seed", "--profile", "small"])
    said = str(refused.value)
    assert "loader.load" in said and str(DEMO_TENANT_ID) in said, said


def test_the_test_identity_passes_the_guard_and_reaches_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G5: тестовая идентичность проходит сторож насквозь — обёртка зовёт ОРИГИНАЛ.

    Сторож обязан оборачивать, а не заменять: узлы сида продолжают класть набор.
    Оригинал подменяется записывающей заглушкой через ``__wrapped__`` обёртки (обёртка
    читает его во время вызова), поэтому узел обходится без базы.
    """
    laid: list[uuid.UUID] = []

    def record_load(dataset: Dataset, **_kwargs: Any) -> str:
        laid.append(dataset.tenant.id)
        return "положено"

    wiped: list[object] = []

    def record_wipe(_url: str, *, tenant_id: object, **_kwargs: Any) -> int:
        wiped.append(tenant_id)
        return 7

    monkeypatch.setattr(loader.load, "__wrapped__", record_load)
    monkeypatch.setattr(loader.wipe_tenant, "__wrapped__", record_wipe)

    dataset = small_test_dataset()
    assert loader.load(dataset, database_url=INVALID_DSN) == "положено"
    assert loader.wipe_tenant(INVALID_DSN, tenant_id=TEST_TENANT_ID) == 7
    assert laid == [dataset.tenant.id] and wiped == [TEST_TENANT_ID], (laid, wiped)


#: Ребёнок-Python спрашивает отказ на идентификаторе демо в СВОЁМ процессе. Печать —
#: ASCII: вывод читается родителем, а не человеком.
_CHILD_ASKS: Final = "\n".join(
    (
        "from tests.seed_identity_support import DEMO_TENANT_ID, DemoTargeted, refuse_demo_target",
        "try:",
        "    refuse_demo_target(DEMO_TENANT_ID, where='child')",
        "except DemoTargeted:",
        "    print('refused')",
        "else:",
        "    print('passed')",
    )
)


def _child_answer() -> str:
    env = dict(os.environ)
    # Присваиванием, а не setdefault (D-12-01): кодировка оператора ребёнку не наследуется.
    env["PYTHONIOENCODING"] = "utf-8"
    done = subprocess.run(
        [sys.executable, "-c", _CHILD_ASKS],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_a_contour_marked_as_laid_by_this_run_passes_only_while_marked() -> None:
    """G6: исключение во время исполнения — явное, проверяемое и живёт только в процессе.

    Полоса эвала кладёт набор мастер-сидом по умолчанию, то есть под идентификатором
    демо (решение владельца 2026-11-08: «названное исключение со сторожем»). Без
    исключения её уборка падала бы ``DemoTargeted``, и эвал стал бы одноразовым на
    базу. Исключение — пометка ``mark_laid_by_this_run``, которую ставит только путь
    ``lay_own_contour`` (это держит перепись задачи 2). Здесь — что пометка
    пропускает, что снятие возвращает отказ и что ребёнок-процесс пометки родителя
    не видит: файла, переменной окружения или строки в базе за ней нет.
    """
    assert DEMO_TENANT_ID not in _LAID_BY_THIS_RUN, "демо помечен до узла — пометка утекла"
    mark_laid_by_this_run(DEMO_TENANT_ID)
    try:
        refuse_demo_target(DEMO_TENANT_ID, where="G6")
        assert _child_answer() == "refused", "пометка родителя дошла до другого процесса"
    finally:
        unmark_laid_by_this_run(DEMO_TENANT_ID)
    with pytest.raises(DemoTargeted):
        refuse_demo_target(DEMO_TENANT_ID, where="G6")
    assert DEMO_TENANT_ID not in _LAID_BY_THIS_RUN


# ---------------------------------------------------------------------------
# Задача 2: перепись модулей, кладущих и убирающих сид
# ---------------------------------------------------------------------------

TESTS_ROOT: Final = BACKEND_ROOT / "tests"

LOADER_MODULE: Final = "corecrm.seed.loader"

#: Функции загрузчика, которые сторож оборачивает АТРИБУТОМ. Импорт любой из них
#: именем связывает оригинал при сборе — мимо обёртки.
GUARDED_LOADER_CALLS: Final = frozenset({"load", "wipe_tenant"})

#: Общая уборка: отказ живёт внутри тела, импорт по имени ей не страшен.
SHARED_WIPES: Final = frozenset({"wipe_seed_tenant", "_wipe_seed_tenant"})

#: Путь исключения эвала: кладёт набор только поверх пустого места и помечает его.
OWN_CONTOUR: Final = "lay_own_contour"

#: Подкоманда CLI, кладущая сид: ``main([... "seed" ...])``.
SEED_SUBCOMMAND: Final = "seed"

#: Признаки тестовой идентичности (``tests/seed_identity_support.py``).
TEST_IDENTITY: Final = frozenset(
    {"small_test_dataset", "TEST_MASTER_SEED", "TEST_TENANT_ID", "TEST_NEIGHBOUR_TENANT_ID"}
)

#: Сборщики набора ИДЕНТИЧНОСТЬЮ ПО УМОЛЧАНИЮ — то есть под идентификатором демо.
DEFAULT_IDENTITY_BUILDERS: Final = frozenset({"small_dataset", "eval_dataset"})

#: Сборщики набора, у которых идентичность задаёт ключ ``master_seed``: без него
#: (или с ``DEFAULT_MASTER_SEED``) это тоже идентичность демо.
SEEDED_BUILDERS: Final = frozenset({"build", "neighbour_dataset"})

#: Имена исключения эвала во время исполнения. Пометку ставит только
#: ``lay_own_contour`` — узел C6 держит, что этих имён нет нигде, кроме трёх домов.
RUN_MARK_NAMES: Final = frozenset(
    {OWN_CONTOUR, "mark_laid_by_this_run", "unmark_laid_by_this_run", "_LAID_BY_THIS_RUN"}
)
RUN_MARK_HOMES: Final = frozenset(
    {"seed_identity_support.py", "eval/conftest.py", "boundary/test_seed_identity.py"}
)

#: Поиск ИДЕНТИФИКАТОРА тенанта по слагу (``D-12-04``): у тестового набора слаг тот же,
#: что у демо, и уборка по найденному так идентификатору на базе с демо снимала демо.
SLUG_LOOKUP: Final = re.compile(
    r"\bselect\s+(?:\w+\.)?id\s+from\s+app\.tenant\b[^;]*\bwhere\b[^;]*\bslug\b",
    re.IGNORECASE | re.DOTALL,
)

#: Уборка тенанта сырым SQL — мимо сторожа вовсе. Признак второй половины C7.
RAW_TENANT_DELETE: Final = re.compile(r"\bdelete\s+from\s+app\.tenant\b", re.IGNORECASE)

LAYS: Final = frozenset({"load", "cli_seed", "own_contour"})
WIPES: Final = frozenset({"wipe_tenant", "shared_wipe"})

#: Модули, кладущие или убирающие сид не тестовой идентичностью, — и почему им можно.
#: Ключ — путь от ``backend/tests``. Довод обязан ссылаться на решение (узел C3).
SEED_IDENTITY_EXCEPTIONS: Final[dict[str, str]] = {
    "eval/conftest.py": (
        "Полоса эвала — названное исключение со сторожем (решение владельца 2026-11-08): "
        "содержимое и пороги эвала привязаны к мастер-сиду по умолчанию (12-RESEARCH.md, "
        "поправка 9), а по документации bin/corecrm-eval эвал ходит в базу разработки. "
        "Исключение исполняется во время прогона, а не только заявлено: фикстура contour "
        "кладёт набор через lay_own_contour — отказ «не клал — не убираю» (D-11-49), если "
        "тенант с идентификатором демо уже в базе, и пометка laid_by_this_run для уборки "
        "своего контура; путь держат узлы E1 и E2. Прогон эвала в фазе 12 не выполнялся "
        "(нужна модель) — при следующем подъёме модели."
    ),
    "boundary/test_seed_identity.py": (
        "Узлы сторожа G1 и G4 нацеливают loader.load и `corecrm seed` без --master-seed на "
        "демо НАМЕРЕННО и по адресу-пустышке: отказ сторожа и есть их предмет (критерий 17, "
        "D-11-49). Узлы E1 и E2 исполняют путь фикстуры эвала lay_own_contour на наборе по "
        "умолчанию — исключение эвала (решение владельца 2026-11-08) проверяется здесь, а "
        "не только заявляется."
    ),
}

#: Модули, до которых перепись обязана дотянуться (``12-RESEARCH.md`` Pattern 11:
#: 17 кладущих сид плюс ``test_auth`` и ``test_tenant_create``, убирающие свои контуры).
CENSUS_MUST_REACH: Final = frozenset(
    {
        "eval/conftest.py",
        "integration/test_admission.py",
        "integration/test_admission_stt.py",
        "integration/test_auth.py",
        "integration/test_backup_restore.py",
        "integration/test_channel_admin.py",
        "integration/test_health_api.py",
        "integration/test_mailseed_cli.py",
        "integration/test_noisy_neighbour.py",
        "integration/test_retrieval_metrics.py",
        "integration/test_seed_deals.py",
        "integration/test_tenant_create.py",
        "integration/test_tenant_isolation_seed.py",
        "integration/test_tenant_provisioning.py",
        "integration/test_ttft_budget.py",
        "seed/test_active_spans.py",
        "seed/test_anchor_manifest.py",
        "seed/test_determinism.py",
        "seed/test_seed_cli.py",
    }
)


@dataclass(frozen=True, slots=True)
class SeedModule:
    """Что перепись увидела в одном модуле."""

    #: Виды признаков: ``load``, ``wipe_tenant``, ``shared_wipe``, ``cli_seed``, ``own_contour``.
    signs: frozenset[str]
    #: ``имя:строка`` — импорт ``load``/``wipe_tenant`` ИМЕНЕМ из загрузчика.
    named_imports: tuple[str, ...]
    #: ``функция:строка что`` — функция кладёт сид и собирает идентичность по умолчанию.
    default_lays: tuple[str, ...]
    #: Модуль называет хоть один признак тестовой идентичности.
    uses_test_identity: bool
    #: Функции, где поиск тенанта по слагу соседствует с уборкой (``D-12-04``).
    slug_cleanups: tuple[str, ...]
    #: ``имя:строка`` — упоминания имён исключения эвала.
    run_mark_refs: tuple[str, ...]

    @property
    def lays(self) -> bool:
        return bool(self.signs & LAYS)


def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _callee(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _strings(nodes: list[ast.expr] | ast.AST) -> list[str]:
    roots = nodes if isinstance(nodes, list) else [nodes]
    return [
        item.value
        for root in roots
        for item in ast.walk(root)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


def _names(nodes: list[ast.expr] | ast.AST) -> set[str]:
    roots = nodes if isinstance(nodes, list) else [nodes]
    found: set[str] = set()
    for root in roots:
        for item in ast.walk(root):
            if isinstance(item, ast.Name):
                found.add(item.id)
            elif isinstance(item, ast.Attribute):
                found.add(item.attr)
    return found


def _functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]


def _loader_bindings(tree: ast.Module) -> tuple[set[str], dict[str, str], list[str]]:
    """Как модуль достаёт загрузчик: имена модуля, имена функций, адреса импорта по имени.

    Разбор по ВСЕМУ модулю, включая импорты внутри функций: импорт по имени внутри
    функции исполняется после подмены и получил бы обёртку, но правило одно и
    простое — «атрибутом», и исключение «а вот здесь лениво» читалось бы как лазейка.
    """
    aliases = {LOADER_MODULE}
    named: dict[str, str] = {}
    addresses: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "corecrm.seed":
            aliases |= {
                alias.asname or alias.name for alias in node.names if alias.name == "loader"
            }
        elif isinstance(node, ast.ImportFrom) and node.module == LOADER_MODULE:
            for alias in node.names:
                if alias.name in GUARDED_LOADER_CALLS:
                    named[alias.asname or alias.name] = alias.name
                    addresses.append(f"{alias.name}:{node.lineno}")
        elif isinstance(node, ast.Import):
            aliases |= {
                alias.asname or alias.name for alias in node.names if alias.name == LOADER_MODULE
            }
    return aliases, named, addresses


def _sign(call: ast.Call, aliases: set[str], named: dict[str, str]) -> str | None:
    """Вид признака у вызова — или ``None``. Вызов загрузчика узнаётся по ПРИВЯЗКЕ имени.

    ``json.load`` и ``reports.load`` — не загрузчик сида: атрибут считается, только если
    слева имя, связанное с ``corecrm.seed.loader``, а голое имя — только если оно
    импортировано оттуда.
    """
    func = call.func
    if isinstance(func, ast.Name) and func.id in named:
        return named[func.id]
    if (
        isinstance(func, ast.Attribute)
        and func.attr in GUARDED_LOADER_CALLS
        and ast.unparse(func.value) in aliases
    ):
        return func.attr
    name = _callee(func)
    if name in SHARED_WIPES:
        return "shared_wipe"
    if name == OWN_CONTOUR:
        return "own_contour"
    if name == "main" and SEED_SUBCOMMAND in _strings(list(call.args)):
        return "cli_seed"
    return None


def _default_identity(call: ast.Call, sign: str | None) -> str | None:
    """Что в вызове делает идентичность демо — или ``None``."""
    name = _callee(call.func)
    if name in DEFAULT_IDENTITY_BUILDERS:
        return f"{name}()"
    if name in SEEDED_BUILDERS:
        seeds = [keyword.value for keyword in call.keywords if keyword.arg == "master_seed"]
        if not seeds:
            return f"{name}() без master_seed"
        if "DEFAULT_MASTER_SEED" in _names(seeds[0]):
            return f"{name}(master_seed=DEFAULT_MASTER_SEED)"
    if sign == "cli_seed" and "TEST_MASTER_SEED" not in _names(list(call.args)):
        return "main([... 'seed' ...]) без --master-seed TEST_MASTER_SEED"
    return None


def _slug_helpers(trees: dict[str, ast.Module]) -> frozenset[str]:
    """Функции дерева, внутри которых тенант ищется по слагу (литерал SQL)."""
    return frozenset(
        function.name
        for tree in trees.values()
        for function in _functions(tree)
        if any(SLUG_LOOKUP.search(text) for text in _strings(function))
    )


def _scan(tree: ast.Module, slug_helpers: frozenset[str]) -> SeedModule:
    aliases, named, named_imports = _loader_bindings(tree)
    signs = {
        sign
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for sign in [_sign(node, aliases, named)]
        if sign
    }
    default_lays: set[str] = set()
    slug_cleanups: set[str] = set()
    for function in _functions(tree):
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        kinds = {call: _sign(call, aliases, named) for call in calls}
        if any(kind in LAYS for kind in kinds.values()):
            for call, kind in kinds.items():
                why = _default_identity(call, kind)
                if why:
                    default_lays.add(f"{function.name}:{call.lineno} {why}")
        texts = _strings(function)
        finds_by_slug = any(SLUG_LOOKUP.search(text) for text in texts) or any(
            _callee(call.func) in slug_helpers for call in calls
        )
        wipes = any(kind in WIPES for kind in kinds.values()) or any(
            RAW_TENANT_DELETE.search(text) for text in texts
        )
        if finds_by_slug and wipes:
            slug_cleanups.add(function.name)
    run_mark_refs = sorted(
        {f"{name}:{node.lineno}" for node in ast.walk(tree) for name in _mark_names(node)}
    )
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    return SeedModule(
        signs=frozenset(signs),
        named_imports=tuple(named_imports),
        default_lays=tuple(sorted(default_lays)),
        uses_test_identity=bool((_names(tree) | imported) & TEST_IDENTITY),
        slug_cleanups=tuple(sorted(slug_cleanups)),
        run_mark_refs=tuple(run_mark_refs),
    )


def _mark_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name) and node.id in RUN_MARK_NAMES:
        return [node.id]
    if isinstance(node, ast.Attribute) and node.attr in RUN_MARK_NAMES:
        return [node.attr]
    if isinstance(node, ast.ImportFrom):
        return [alias.name for alias in node.names if alias.name in RUN_MARK_NAMES]
    return []


@cache
def seed_census(root: Path) -> dict[str, SeedModule]:
    """Перепись дерева ``root``: каждый модуль — по пути от корня."""
    trees = {
        path.relative_to(root).as_posix(): ast.parse(path.read_text("utf-8"), filename=str(path))
        for path in _python_files(root)
    }
    helpers = _slug_helpers(trees)
    return {name: _scan(tree, helpers) for name, tree in trees.items()}


def seed_modules(root: Path) -> dict[str, SeedModule]:
    """Модули, где вызывается хоть один признак — кладут или убирают сид."""
    return {name: module for name, module in seed_census(root).items() if module.signs}


def unsorted_findings(root: Path, exceptions: dict[str, str]) -> list[str]:
    """Находки C1: модуль ни переведён, ни объявлен исключением. Каждая — с адресом."""
    found: list[str] = []
    for name, module in seed_modules(root).items():
        if name in exceptions:
            continue
        found += [
            f"{name}: {item} импортирован ИМЕНЕМ из {LOADER_MODULE} — обёртка сторожа до "
            "него не доходит, зовите атрибутом (from corecrm.seed import loader)"
            for item in module.named_imports
        ]
        found += [f"{name}: кладёт сид идентичностью демо — {item}" for item in module.default_lays]
        if module.lays and not module.uses_test_identity:
            found.append(
                f"{name}: кладёт сид и не называет тестовой идентичности "
                f"({', '.join(sorted(TEST_IDENTITY))})"
            )
    return found


def slug_cleanup_findings(root: Path) -> list[str]:
    return [
        f"{name}::{function}"
        for name, module in seed_census(root).items()
        for function in module.slug_cleanups
    ]


def run_mark_strays(root: Path) -> list[str]:
    return [
        f"{name}: {ref}"
        for name, module in seed_census(root).items()
        if name not in RUN_MARK_HOMES
        for ref in module.run_mark_refs
    ]


def test_c1_every_module_laying_or_wiping_the_seed_is_sorted() -> None:
    """C1: каждый модуль, кладущий или убирающий сид, — переведён либо объявлен исключением.

    «Переведён» значит три вещи сразу: загрузчик зовётся АТРИБУТОМ (иначе обёртка
    сторожа до вызова не доходит — импорт по имени связал оригинал при сборе); ни
    одна функция, кладущая сид, не собирает идентичность демо (``small_dataset()``,
    ``eval_dataset()``, ``build`` без ``master_seed``, ``seed`` без
    ``--master-seed TEST_MASTER_SEED``); модуль, кладущий сид, называет тестовую
    идентичность. Модулю, который только убирает свои контуры (``test_auth``,
    ``test_tenant_create``), хватает первого: его уборку стережёт сторож.
    """
    findings = unsorted_findings(TESTS_ROOT, SEED_IDENTITY_EXCEPTIONS)
    assert not findings, (
        "модули сида не переведены на тестовую идентичность и не объявлены исключением "
        "(SEED_IDENTITY_EXCEPTIONS с доводом):\n  " + "\n  ".join(findings)
    )


def test_c2_the_exceptions_name_no_module_the_tree_no_longer_has() -> None:
    """C2: в словаре исключений нет имени, которого перепись не нашла среди модулей сида.

    Имя без модуля — переименованный или удалённый файл либо модуль, переставший
    класть сид: запись лжёт о нём и прячет следующий файл с тем же именем.
    """
    ghosts = sorted(set(SEED_IDENTITY_EXCEPTIONS) - set(seed_modules(TESTS_ROOT)))
    assert not ghosts, f"исключения называют модули, которых перепись не нашла: {ghosts}"


def test_c3_every_exception_carries_a_reason_that_names_a_decision() -> None:
    """C3: у каждого исключения довод не короче фразы и со ссылкой на решение.

    Словарь без доводов через фазу становится местом, куда сносят неудобное.
    """
    weak = sorted(
        name
        for name, why in SEED_IDENTITY_EXCEPTIONS.items()
        if len(why.split()) < 8 or not re.search(r"решени|D-\d{2}-\d{2}", why)
    )
    assert not weak, f"исключения без довода со ссылкой на решение: {weak}"


def test_c4_the_census_reached_every_known_seed_module_and_every_sign() -> None:
    """C4: перепись дотянулась — ИМЕНАМИ, а не числом, и каждый признак что-то нашёл.

    Без этого узла сужение переписи (до одного каталога, до одного признака) прошло
    бы незамеченным: C1 остался бы зелёным — ему просто нечего было бы находить.
    """
    found = seed_modules(TESTS_ROOT)
    unreached = sorted(CENSUS_MUST_REACH - set(found))
    assert not unreached, f"перепись не нашла модулей сида: {unreached}"
    assert len(found) >= len(CENSUS_MUST_REACH), sorted(found)
    seen = frozenset().union(*(module.signs for module in found.values()))
    blind = sorted((LAYS | WIPES) - seen)
    assert not blind, f"признаки переписи ничего не нашли в дереве — признак ослеп: {blind}"


#: Подсадка канарейки C5: импорт ``load`` ИМЕНЕМ и загрузка набора по умолчанию.
_PLANTED_BY_NAME: Final = "\n".join(
    (
        "from corecrm.seed.loader import load",
        "from tests.seed.test_seed_cli import small_dataset",
        "",
        "",
        "def test_planted(migrated_db):",
        "    load(small_dataset(), database_url=migrated_db)",
        "",
    )
)

#: Подсадка канарейки C7: поиск тенанта по слагу — сам и через помощника — и уборка.
_PLANTED_SLUG: Final = "\n".join(
    (
        "from corecrm.seed import loader",
        "",
        "",
        "def _by_slug(conn, slug):",
        "    return conn.execute('select id from app.tenant where slug = %s', (slug,)).fetchone()",
        "",
        "",
        "def through_a_helper(conn, dsn):",
        "    loader.wipe_tenant(dsn, tenant_id=_by_slug(conn, 'demo')[0])",
        "",
        "",
        "def inline(conn):",
        "    row = conn.execute('SELECT id FROM app.tenant WHERE slug = %s', ('demo',)).fetchone()",
        "    conn.execute('delete from app.tenant where id = %s', (row[0],))",
        "",
    )
)


def _plant(root: Path, name: str, text: str) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_c5_the_census_turns_red_on_a_planted_by_name_load_of_the_default_dataset(
    tmp_path: Path,
) -> None:
    """C5 (канарейка): подсадка с ``from corecrm.seed.loader import load`` краснит C1 адресом.

    Обе причины — и импорт по имени, и идентичность демо — называются раздельно:
    правка одной не должна прятать другую.
    """
    _plant(tmp_path, "planted/test_planted.py", _PLANTED_BY_NAME)
    findings = unsorted_findings(tmp_path, {})
    assert len(findings) == 3 and all(
        item.startswith("planted/test_planted.py: ") for item in findings
    ), findings
    by_name, demo_identity, no_identity = findings
    assert "load:1" in by_name, findings
    assert "test_planted:6 small_dataset()" in demo_identity, findings
    assert "не называет тестовой идентичности" in no_identity, findings


def test_c6_only_the_eval_path_lays_its_own_contour_and_sets_the_mark() -> None:
    """C6: ``lay_own_contour`` и пометка ``laid_by_this_run`` живут только в трёх домах.

    Пометка снимает сторож с идентификатора демо. Звать её мимо ``lay_own_contour``
    значит пропустить отказ «не клал — не убираю»: модуль поддержки (дом), полоса эвала
    (единственный потребитель исключения) и этот гейт (узлы G6, E1, E2) — и всё.
    """
    strays = run_mark_strays(TESTS_ROOT)
    assert not strays, f"имена исключения эвала вне {sorted(RUN_MARK_HOMES)}:\n  " + "\n  ".join(
        strays
    )


def test_c6_canary_a_planted_mark_outside_the_homes_is_named(tmp_path: Path) -> None:
    _plant(
        tmp_path,
        "integration/test_sneaky.py",
        "from tests.seed_identity_support import mark_laid_by_this_run\n"
        "mark_laid_by_this_run(None)\n",
    )
    assert run_mark_strays(tmp_path) == [
        "integration/test_sneaky.py: mark_laid_by_this_run:1",
        "integration/test_sneaky.py: mark_laid_by_this_run:2",
    ]


def test_c7_no_function_wipes_a_tenant_it_found_by_slug() -> None:
    """C7 (``D-12-04``): ни одна функция не находит тенант по СЛАГУ рядом с уборкой.

    Слаг у тестового набора тот же, что у демо (``demo``/``neighbour``). На базе, где демо
    уже лежит, загрузка тестового набора откатывается на ``tenant_slug_key``, а уборка
    «найти по слагу — снять» находит и снимает НАСТОЯЩИЙ демо: проба ``12-02`` P5b —
    демо ``(20, 1) → (0, 0)``. Безопасна такая форма бывала только ПОРЯДКОМ (поиск
    после успешной загрузки) — и это не свойство, которое кто-то стережёт. Уборка — по
    выведенному идентификатору (``TEST_TENANT_ID``, ``dataset.tenant.id``).
    """
    findings = slug_cleanup_findings(TESTS_ROOT)
    assert not findings, (
        "функции ищут тенант по слагу и убирают контур — берите выведенный "
        "идентификатор (TEST_TENANT_ID / dataset.tenant.id):\n  " + "\n  ".join(findings)
    )


def test_c7_canary_a_planted_slug_lookup_feeding_a_wipe_is_named(tmp_path: Path) -> None:
    _plant(tmp_path, "integration/test_slugged.py", _PLANTED_SLUG)
    assert slug_cleanup_findings(tmp_path) == [
        "integration/test_slugged.py::inline",
        "integration/test_slugged.py::through_a_helper",
    ]


# ---------------------------------------------------------------------------
# Задача 2: исключение эвала во время исполнения (testcontainers)
# ---------------------------------------------------------------------------


def _tenant_slug(dsn: str, tenant_id: uuid.UUID) -> str | None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute("select slug from app.tenant where id = %s", (tenant_id,)).fetchone()
    return None if row is None else str(row[0])


@pytest.mark.slow
@pytest.mark.db
def test_e1_the_eval_contour_refuses_a_tenant_it_did_not_lay(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1: тенант с идентификатором набора уже лежит — отказ ДО загрузки, строка жива.

    Ровно случай эвала на базе разработки: набор по умолчанию, тенант с его
    идентификатором уже есть. Строку кладёт узел (слаг свой, случайный) — вставка
    стоит ВНЕ ``try``: на базе, где демо уже лежит, она падает на первичном ключе, и
    уборка узла не исполняется вовсе; удаляет узел только строку со СВОИМ слагом.
    """
    dataset = small_dataset()
    slug = f"e1-{uuid.uuid4().hex[:12]}"
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (dataset.tenant.id, slug, "Контур, который клал не прогон"),
        )
    try:
        loads: list[object] = []
        monkeypatch.setattr(loader, "load", lambda *args, **_kwargs: loads.append(args))
        entered = False
        with pytest.raises(pytest.fail.Exception) as refused:
            with lay_own_contour(dataset, migrated_db):
                entered = True
        assert "не клал — не убираю" in str(refused.value), str(refused.value)
        assert not entered and loads == [], "отказ случился после загрузки"
        assert dataset.tenant.id not in _LAID_BY_THIS_RUN, "пометка осталась после отказа"
        assert _tenant_slug(migrated_db, dataset.tenant.id) == slug, "чужая строка снята"
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            conn.execute(
                "delete from app.tenant where id = %s and slug = %s", (dataset.tenant.id, slug)
            )


@pytest.mark.slow
@pytest.mark.db
def test_e2_the_eval_contour_path_lays_and_wipes_its_own_contour_under_the_demo_id(
    migrated_db: str,
) -> None:
    """E2: путь фикстуры эвала без модели — набор под идентификатором демо, свой, убран.

    Полоса эвала в фазе 12 не гоняется (нужна модель); узел исполняет ПУТЬ её
    фикстуры ``contour``: ``lay_own_contour`` на мастер-сиде по умолчанию кладёт
    тенант демо на свежей базе, внутри блока тенант есть и помечен, после выхода его
    нет и пометка снята. ``DemoTargeted`` не поднят ни разу — иначе блок не начался
    бы или не закончился. На базе, где демо уже лежит, узел краснеет отказом «не клал —
    не убираю» и ничего не трогает: это и есть исключение.
    """
    dataset = small_dataset()
    assert dataset.tenant.id == DEMO_TENANT_ID, "набор эвала перестал быть демо"
    with lay_own_contour(dataset, migrated_db) as report:
        assert DEMO_TENANT_ID in _LAID_BY_THIS_RUN
        assert _tenant_slug(migrated_db, DEMO_TENANT_ID) == dataset.tenant.slug
        assert str(report.tenant_id) == str(DEMO_TENANT_ID), report.tenant_id
    assert _tenant_slug(migrated_db, DEMO_TENANT_ID) is None, "свой контур не убран"
    assert not _LAID_BY_THIS_RUN, f"пометка не снята: {_LAID_BY_THIS_RUN}"
