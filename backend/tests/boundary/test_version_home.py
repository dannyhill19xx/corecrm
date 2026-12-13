"""Критерий 1 фазы 12 и задача Г UI-SPEC: колесо несёт свои миграции, у версии один дом.

**Колесо (D1, D2).** До плана ``12-04`` колесо ``corecrm`` везло 224 файла: 220
модулей ``.py`` из ``src/corecrm`` и четыре файла метаданных. Каталог ревизий и
``alembic.ini`` лежали рядом с
пакетом, а пути к ним вычислялись от исходника (``cli.py``: ``parents[2]``,
``app/documents/report.py``: ``parents[4]``). Из ``site-packages`` оба пути вели в
никуда: колесо, поставленное не в режиме editable, не умело ни ``corecrm migrate``,
ни ``schema_head()``, ни ``/api/system/version``, а импорт отчёта разбора падал на
отсутствующей ревизии ``0028``. Отказ увидел бы заказчик, а не разработчик:
дерево разработки ставится editable, и в нём оба пути верны.

Поэтому узлов два, и они про разное:

* **D1** собирает колесо ТЕМ ЖЕ ``uv build --wheel``, которым его соберёт поставка,
  и читает архив: ``alembic.ini``, окружение Alembic и КАЖДАЯ ревизия дерева лежат
  под ``corecrm/_delivery``, ``__pycache__`` — нет. Сверяется МНОЖЕСТВО имён ревизий,
  а не их число: колесо, потерявшее одну ревизию и прихватившее чужую, по числу
  неотличимо от верного;
* **D2** держит РЕЗОЛВЕР ``corecrm.delivery`` во всех трёх режимах — колесо, дерево,
  ``CORECRM_MIGRATIONS_PATH`` — и то, что читатели пути идут через него, а не
  вычисляют путь сами.

Режим колеса проверяется ПОДСАЖЕННЫМ каталогом (параметр ``package_dir``), а не
установкой: установка в чистое venv — медленный гейт плана ``12-05``
(``tests/integration/test_layer_template_build.py``), здесь — быстрая полоса.

**Версия (V1, V2; задача Г).** До плана у версии было ПЯТЬ домов:
``backend/pyproject.toml``, ``corecrm/__init__.py``, умолчание
``settings.app_version`` (оно побеждало ``__version__`` везде, где не задана
переменная окружения), версия проекта в ``backend/uv.lock`` и ``info.version``
в ``frontend/src/lib/openapi.json``. Последние два — производные: лок с
``dynamic = ["version"]`` версию проекта больше не пишет, ``openapi.json`` держит
``test_openapi_contract``. Первые три — литералы, и гейт критерия 4 поднял бы
один из них, оставив экран «О системе» печатать другой.

* **V1** — перепись литерала: значение ``corecrm.__version__`` встречается в
  ``backend/src`` (литералы Python, без докстрок — механика
  ``test_vocabulary``; прочие файлы — построчно), ``backend/pyproject.toml`` и
  ``.env.example`` ровно один раз — в ``corecrm/__init__.py``. Канарейка
  подсаживает умолчание настройки с тем же литералом и требует второе вхождение.
* **V2** — подмена атрибута ``corecrm.__version__`` ПОСЛЕ сборки приложения
  меняет ответ ``/api/system/version`` и строку ``corecrm version``; подмена до
  сборки — ``info.version`` OpenAPI. Узел держит не стиль, а ловушку:
  ``from corecrm import __version__`` связывает значение при импорте, и подмена
  атрибута модуля такое имя НЕ меняет (``12-PATTERNS.md`` § 2.1). Через путь
  приложения с ``lifespan`` и базой тот же узел и **V3** (переменная
  ``CORECRM_APP_VERSION`` ни на что не влияет) живут в
  ``tests/integration/test_system_version.py``.
"""

from __future__ import annotations

import ast
import importlib
import os
import re
import shutil
import subprocess
import time
import tomllib
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, Final, NamedTuple

import httpx
import pytest

from tests.boundary.test_vocabulary import SKIPPED_DIRS, _python_string_literals

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]
REPO: Final = BACKEND_ROOT.parent

#: Где файлы поставки лежат ВНУТРИ колеса. Имя с подчёркиванием: это не
#: подпакет (``__init__.py`` там нет и не нужно), а каталог данных пакета.
PACKAGED: Final = "corecrm/_delivery"

#: Каталог ревизий дерева разработки — то, с чем сверяется колесо.
TREE_VERSIONS: Final = BACKEND_ROOT / "migrations" / "versions"

#: Предел одной сборки колеса. Замер исследования — 2,3 с; запас на холодный кэш
#: ``uv`` и на соседний прогон, деливший процессор.
BUILD_TIMEOUT_S: Final = 120

#: Исходники продукта: здесь путь к файлам поставки вычисляет ровно один модуль.
PRODUCT_SOURCE: Final = BACKEND_ROOT / "src" / "corecrm"

#: Единственный модуль продукта, которому позволено искать миграции от ``__file__``.
RESOLVER_MODULE: Final = PRODUCT_SOURCE / "delivery.py"


def _delivery() -> ModuleType:
    """Резолвер — импортом во время узла: его отсутствие краснит узел, а не сбор."""
    return importlib.import_module("corecrm.delivery")


def _uv() -> str:
    """Исполняемый ``uv``. Отсутствие — красный с текстом, а не пропуск.

    Пропуск сделал бы узел зелёным ровно на той машине, где колесо собрать нечем,
    то есть там, где проверять важнее всего.
    """
    found = os.environ.get("UV") or shutil.which("uv")
    assert found, (
        "uv не найден ни в переменной UV, ни в PATH: колесо собрать нечем, "
        "а узел без сборки ничего не проверяет"
    )
    return found


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Колесо ``corecrm``, собранное во временный каталог (в дерево ``dist/`` не пишет)."""
    out = tmp_path_factory.mktemp("wheel")
    env = dict(os.environ)
    # Сборщик колеса — ребёнок-Python; кодировка задаётся ПРИСВАИВАНИЕМ (D-12-01).
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.monotonic()
    result = subprocess.run(
        [_uv(), "build", "--wheel", "--out-dir", str(out)],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=BUILD_TIMEOUT_S,
        check=False,
        env=env,
    )
    elapsed = time.monotonic() - started
    assert result.returncode == 0, (
        f"uv build --wheel завершился кодом {result.returncode} за {elapsed:.1f} с:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    built = sorted(out.glob("*.whl"))
    assert len(built) == 1, f"ожидалось ровно одно колесо, собрано: {[p.name for p in built]}"
    print(f"uv build --wheel: {elapsed:.1f} s, {built[0].name}")
    return built[0]


def _names(archive: Path) -> list[str]:
    with zipfile.ZipFile(archive) as zf:
        return zf.namelist()


# ---------------------------------------------------------------------------
# D1 — колесо несёт файлы поставки
# ---------------------------------------------------------------------------


def test_the_wheel_carries_alembic_and_every_revision(wheel: Path) -> None:
    """D1. ``alembic.ini``, окружение Alembic и каждая ревизия дерева — в колесе."""
    names = set(_names(wheel))
    required = {
        f"{PACKAGED}/alembic.ini",
        f"{PACKAGED}/migrations/env.py",
        f"{PACKAGED}/migrations/script.py.mako",
    }
    missing = sorted(required - names)
    assert not missing, f"в колесе {wheel.name} нет файлов поставки: {missing}"

    prefix = f"{PACKAGED}/migrations/versions/"
    packaged = {
        name.removeprefix(prefix)
        for name in names
        if name.startswith(prefix) and name.endswith(".py") and "/" not in name[len(prefix) :]
    }
    tree = {path.name for path in TREE_VERSIONS.glob("*.py")}
    assert tree, f"в {TREE_VERSIONS} не найдено ни одной ревизии — сверять колесо не с чем"
    assert packaged == tree, (
        f"ревизии колеса и дерева разошлись: только в дереве {sorted(tree - packaged)}, "
        f"только в колесе {sorted(packaged - tree)}"
    )


def test_the_wheel_carries_no_bytecode(wheel: Path) -> None:
    """D1. Ни ``__pycache__``, ни ``.pyc``: байткод — артефакт машины сборки, не поставки."""
    stray = [name for name in _names(wheel) if "__pycache__" in name or name.endswith(".pyc")]
    assert not stray, f"в колесе {wheel.name} байткод: {stray[:10]}"


def test_the_packaged_alembic_ini_is_the_tree_one(wheel: Path) -> None:
    """D1. ``alembic.ini`` колеса — побайтно тот, что в дереве, а не его пересказ."""
    with zipfile.ZipFile(wheel) as zf:
        packaged = zf.read(f"{PACKAGED}/alembic.ini")
    assert packaged == (BACKEND_ROOT / "alembic.ini").read_bytes()


# ---------------------------------------------------------------------------
# D2 — резолвер в трёх режимах и его читатели
# ---------------------------------------------------------------------------


def test_the_resolver_finds_the_development_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """D2. Дерево разработки (и editable-установка): корень — ``backend/``."""
    monkeypatch.delenv("CORECRM_MIGRATIONS_PATH", raising=False)
    delivery = _delivery()
    assert delivery.delivery_root() == BACKEND_ROOT
    assert delivery.migrations_dir() == BACKEND_ROOT / "migrations"
    assert delivery.alembic_ini() == BACKEND_ROOT / "alembic.ini"


def test_the_resolver_obeys_the_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """D2. ``CORECRM_MIGRATIONS_PATH`` называет каталог ревизий; корень — его родитель."""
    revisions = tmp_path / "x" / "migrations"
    revisions.mkdir(parents=True)
    # Поставка без alembic.ini — отказ (IN-D01, tests/unit/test_delivery_resolver.py).
    (tmp_path / "x" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    monkeypatch.setenv("CORECRM_MIGRATIONS_PATH", str(revisions))
    delivery = _delivery()
    assert delivery.delivery_root() == tmp_path / "x"
    assert delivery.migrations_dir() == revisions
    assert delivery.alembic_ini() == tmp_path / "x" / "alembic.ini"


def test_the_resolver_prefers_the_packaged_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D2. Колесо: ``<пакет>/_delivery`` с каталогом ``migrations`` побеждает дерево."""
    monkeypatch.delenv("CORECRM_MIGRATIONS_PATH", raising=False)
    package = tmp_path / "site-packages" / "corecrm"
    (package / "_delivery" / "migrations").mkdir(parents=True)
    (package / "_delivery" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    delivery = _delivery()
    assert delivery.delivery_root(package) == package / "_delivery"
    assert delivery.migrations_dir(package) == package / "_delivery" / "migrations"
    assert delivery.alembic_ini(package) == package / "_delivery" / "alembic.ini"


def test_the_resolver_refuses_loudly_when_nothing_is_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D2. Ни колеса, ни дерева — отказ с обоими адресами, а не путь в никуда.

    Путь в никуда отказал бы позже и чужими словами: Alembic — «Path doesn't
    exist», отчёт разбора — «не найдена ревизия 0028». Оба текста не говорят, что
    сломана УСТАНОВКА.
    """
    monkeypatch.delenv("CORECRM_MIGRATIONS_PATH", raising=False)
    package = tmp_path / "lib" / "site-packages" / "corecrm"
    package.mkdir(parents=True)
    delivery = _delivery()
    with pytest.raises(delivery.DeliveryFilesMissing) as refused:
        delivery.delivery_root(package)
    text = str(refused.value)
    assert str(package / "_delivery") in text, text
    assert str(package.parents[1]) in text, text


def test_the_override_pointing_nowhere_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D2. Переменная, указывающая в пустоту, — тот же громкий отказ, с её именем."""
    monkeypatch.setenv("CORECRM_MIGRATIONS_PATH", str(tmp_path / "absent"))
    delivery = _delivery()
    with pytest.raises(delivery.DeliveryFilesMissing, match="CORECRM_MIGRATIONS_PATH"):
        delivery.migrations_dir()


def test_the_cli_readers_go_through_the_resolver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D2. ``migrations_path``, ``_alembic_config`` и ``schema_head`` читают резолвер.

    Подсаживается каталог, в котором ОДНА ревизия — первая. Читатель, вычисливший
    путь сам, нашёл бы голову дерева, и узел покраснел бы на ней.
    """
    root = tmp_path / "delivery"
    revisions = root / "migrations"
    (revisions / "versions").mkdir(parents=True)
    shutil.copy2(BACKEND_ROOT / "migrations" / "env.py", revisions / "env.py")
    shutil.copy2(BACKEND_ROOT / "migrations" / "script.py.mako", revisions / "script.py.mako")
    first = sorted(TREE_VERSIONS.glob("0001_*.py"))
    assert len(first) == 1, f"первая ревизия дерева не найдена однозначно: {first}"
    shutil.copy2(first[0], revisions / "versions" / first[0].name)
    shutil.copy2(BACKEND_ROOT / "alembic.ini", root / "alembic.ini")
    monkeypatch.setenv("CORECRM_MIGRATIONS_PATH", str(revisions))

    from corecrm import cli

    assert cli.migrations_path() == revisions
    assert cli.schema_head() == first[0].stem
    cfg = cli._alembic_config("postgresql://nobody@127.0.0.1:1/none")
    assert cfg.config_file_name == str(root / "alembic.ini")
    assert cfg.get_main_option("script_location") == str(revisions)


def _climbs_to_delivery_files(path: Path) -> bool:
    """Модуль ищет файлы поставки от своего исходника: ``__file__`` и их имя рядом."""
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    uses_file = any(isinstance(node, ast.Name) and node.id == "__file__" for node in ast.walk(tree))
    names_delivery = any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in {"migrations", "alembic.ini"}
        for node in ast.walk(tree)
    )
    return uses_file and names_delivery


def delivery_path_offenders(root: Path, resolver: Path) -> list[str]:
    """Модули дерева, кроме резолвера, вычисляющие путь к миграциям сами."""
    return [
        str(path.relative_to(root))
        for path in sorted(root.rglob("*.py"))
        if "__pycache__" not in path.parts and path != resolver and _climbs_to_delivery_files(path)
    ]


def test_only_the_resolver_computes_the_path_to_the_delivery_files() -> None:
    """D2. Второй читатель, вычисливший путь от ``__file__``, сломал бы колесо молча.

    Именно так сломаны были ``cli.py`` и ``report.py`` до плана: в дереве оба пути
    верны, и никакой узел дерева разработки отказа не видел.
    """
    assert RESOLVER_MODULE.is_file(), f"резолвера {RESOLVER_MODULE} нет"
    offenders = delivery_path_offenders(PRODUCT_SOURCE, RESOLVER_MODULE)
    assert not offenders, (
        "путь к migrations/alembic.ini вычисляется мимо corecrm.delivery: " + ", ".join(offenders)
    )


def test_the_delivery_path_census_actually_catches(tmp_path: Path) -> None:
    """Канарейка переписи: подсаженный читатель ``parents[4] / "migrations"`` найден."""
    (tmp_path / "report.py").write_text(
        "from pathlib import Path\n"
        'REVISION = Path(__file__).resolve().parents[4] / "migrations" / "versions"\n',
        encoding="utf-8",
    )
    (tmp_path / "delivery.py").write_text(
        'from pathlib import Path\nROOT = Path(__file__).parent / "migrations"\n',
        encoding="utf-8",
    )
    assert delivery_path_offenders(tmp_path, tmp_path / "delivery.py") == ["report.py"]


# ---------------------------------------------------------------------------
# V1 — перепись литерала версии
# ---------------------------------------------------------------------------

#: Единственный дом версии. Колесо берёт её отсюда (``[tool.hatch.version]``),
#: рантайм — атрибутом во время вызова.
VERSION_HOME: Final = BACKEND_ROOT / "src" / "corecrm" / "__init__.py"

#: Объём переписи: места, где второй литерал стал бы ВТОРЫМ ДОМОМ версии
#: ``corecrm`` — исходники пакета, манифест его колеса и образец окружения
#: (там жила ``CORECRM_APP_VERSION``, перекрывавшая версию колеса на экране).
VERSION_SCOPE: Final[tuple[Path, ...]] = (
    BACKEND_ROOT / "src",
    BACKEND_ROOT / "pyproject.toml",
    REPO / ".env.example",
)

#: Файлы, которые несут строку версии и в счёт НЕ идут. Каждое — с доводом;
#: исключение без довода — это просто дыра в переписи. Ключ — путь от корня
#: репозитория. Исключение ВНУТРИ объёма вычитается из счёта (золотой файл
#: поверхности — производное, план 12-18); вне объёма — оно объявляет, почему объём
#: кончается там, где кончается (без трёх файлов вне объёма перепись «по всему
#: дереву» покраснела бы на верном дереве).
VERSION_LITERAL_EXCEPTIONS: Final[dict[str, str]] = {
    "worker/pyproject.toml": (
        "другой дистрибутив — corecrm-worker; его версия описывает колесо воркера, "
        "а не скелет, и поднимается своим решением"
    ),
    "frontend/package.json": (
        "приватный пакет фронтенда (private: true): в реестр не публикуется, экран "
        "«О системе» печатает версию из ответа сервера, а не из манифеста сборки"
    ),
    "frontend/src/lib/openapi.json": (
        "info.version — ПРОИЗВОДНОЕ от corecrm.__version__ (create_app(version=...)); "
        "его равенство живой схеме держит test_openapi_contract, перегенерация — REGENERATE"
    ),
    "backend/src/corecrm/public_surface.json": (
        "золотой файл публичной поверхности (план 12-18): corecrm_version и ключи history — "
        "ПРОИЗВОДНЫЕ, их пишет генератор scripts/export_public_surface.py из "
        "corecrm.__version__, а равенство дому сверяет test_public_surface (PS3); второго "
        "дома не возникает, а без исключения перепись покраснела бы на верном дереве"
    ),
}


class Hit(NamedTuple):
    """Вхождение литерала версии: файл, строка, фрагмент."""

    path: Path
    line: int
    text: str


def _version_pattern(version: str) -> re.Pattern[str]:
    """Литерал версии целиком: ``10.1.0`` и ``0.1.0.1`` — не он, ``0.1.0-test`` — он."""
    return re.compile(rf"(?<![0-9.]){re.escape(version)}(?![0-9]|\.[0-9])")


def _files(scope: Iterable[Path]) -> Iterator[Path]:
    for root in scope:
        assert root.exists(), f"объём переписи версии не существует: {root}"
        if root.is_file():
            yield root
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and not SKIPPED_DIRS & set(path.parts):
                yield path


def version_literal_census(
    scope: Iterable[Path], version: str, *, excepted: Iterable[Path] = ()
) -> list[Hit]:
    """Все вхождения литерала ``version`` в объёме, кроме объявленных исключений.

    Python — недокстринговые литералы (докстрока, называющая версию, рантайму
    невидима), прочие файлы — построчно, включая комментарии: комментарий в
    манифесте колеса с номером версии — такой же второй источник для того, кто
    будет её поднимать.
    """
    pattern = _version_pattern(version)
    skipped = {path.resolve() for path in excepted}
    hits: list[Hit] = []
    for path in _files(scope):
        if path.resolve() in skipped:
            continue
        lines: Iterable[tuple[int, str]]
        if path.suffix == ".py":
            lines = _python_string_literals(path)
        else:
            lines = enumerate(path.read_bytes().decode("utf-8", errors="replace").splitlines(), 1)
        hits.extend(Hit(path, n, value[:80]) for n, value in lines if pattern.search(value))
    return hits


def _excepted() -> list[Path]:
    return [REPO / name for name in VERSION_LITERAL_EXCEPTIONS]


def _show(hits: Iterable[Hit]) -> str:
    return "\n  ".join(f"{hit.path}:{hit.line}: {hit.text!r}" for hit in hits)


def test_the_version_literal_has_exactly_one_home() -> None:
    """V1. Значение ``corecrm.__version__`` написано ровно в одном месте — в доме."""
    import corecrm

    hits = version_literal_census(VERSION_SCOPE, corecrm.__version__, excepted=_excepted())
    assert [hit.path for hit in hits] == [VERSION_HOME], (
        f"литерал версии {corecrm.__version__!r} встречается {len(hits)} раз(а), "
        f"а дом у него один — {VERSION_HOME}:\n  {_show(hits)}"
    )


def test_every_version_exception_names_a_real_file_and_a_reason() -> None:
    """V1. Исключение о несуществующем файле — довод ни о чём; без довода — дыра."""
    stale = [name for name in VERSION_LITERAL_EXCEPTIONS if not (REPO / name).is_file()]
    assert not stale, f"исключения переписи версии называют несуществующие файлы: {stale}"
    silent = [name for name, why in VERSION_LITERAL_EXCEPTIONS.items() if not why.strip()]
    assert not silent, f"исключения переписи версии без довода: {silent}"
    assert VERSION_HOME.relative_to(REPO).as_posix() not in VERSION_LITERAL_EXCEPTIONS, (
        "дом версии объявлен исключением — перепись перестала бы его видеть"
    )


def test_the_version_census_actually_catches(tmp_path: Path) -> None:
    """Канарейка V1: умолчание настройки с тем же литералом — второе вхождение.

    Ровно та форма, что жила в ``settings.py`` до плана, плюс строка образца
    окружения. Докстрока с номером версии и чужой номер в счёт не идут.
    """
    import corecrm

    version = corecrm.__version__
    package = tmp_path / "src" / "corecrm"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        f'"""Пакет. Версия {version} — в докстроке не считается."""\n__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (package / "settings.py").write_text(
        f'class Settings:\n    app_version: str = "{version}"\n    other: str = "1{version}"\n',
        encoding="utf-8",
    )
    env_example = tmp_path / ".env.example"
    env_example.write_text(f"CORECRM_APP_VERSION={version}\n", encoding="utf-8")

    hits = version_literal_census((tmp_path / "src", env_example), version)
    assert sorted((hit.path.name, hit.line) for hit in hits) == [
        (".env.example", 1),
        ("__init__.py", 2),
        ("settings.py", 2),
    ], hits


def test_the_wheel_takes_its_version_from_the_home(wheel: Path) -> None:
    """V1. Колесо читает версию из дома: ``dynamic`` + ``[tool.hatch.version]``.

    Статическая ``version`` в ``[project]`` была бы вторым домом, который
    поднимают отдельно; ``dynamic`` вдобавок убирает версию проекта из
    ``uv.lock`` — поднятие версии больше не трогает лок.
    """
    import corecrm

    manifest = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text("utf-8"))
    assert "version" not in manifest["project"], "в [project] осталась статическая version"
    assert "version" in manifest["project"].get("dynamic", []), "version не объявлена dynamic"
    declared = manifest["tool"]["hatch"]["version"]["path"]
    assert (BACKEND_ROOT / declared).resolve() == VERSION_HOME.resolve(), declared

    assert wheel.name == f"corecrm-{corecrm.__version__}-py3-none-any.whl", wheel.name
    with zipfile.ZipFile(wheel) as zf:
        [metadata] = [name for name in zf.namelist() if name.endswith(".dist-info/METADATA")]
        lines = zf.read(metadata).decode("utf-8").splitlines()
    assert f"Version: {corecrm.__version__}" in lines, [x for x in lines if "Version" in x]


def _uv_cache_key_files() -> set[str]:
    manifest = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text("utf-8"))
    keys = manifest.get("tool", {}).get("uv", {}).get("cache-keys", [])
    return {entry["file"] for entry in keys if isinstance(entry, dict) and "file" in entry}


def test_uv_rebuilds_the_editable_install_when_the_version_home_changes() -> None:
    """``D-12-07``. Ключ кеша ``uv`` для editable-установки включает ДОМ версии.

    Замер ``12-04``: после подъёма ``__version__`` метаданные ``backend/.venv`` остались
    прежними (``importlib.metadata.version`` 0.1.0 при доме 0.1.1) — ``uv`` пересобирает
    editable-установку, когда меняется ключ кеша, а ключ по умолчанию — только
    ``pyproject.toml``; файл версии (``[tool.hatch.version] path``) в него не входит.
    Объявление ``[tool.uv] cache-keys`` с обоими файлами делает пересборку частью
    ``uv run``/``uv sync`` при каждом поднятии — метаданные разработки идут за домом, как у
    колеса. Замена ключа на прежнее умолчание вернула бы расхождение молча до следующего
    поднятия, поэтому объявление держит этот узел, а не только живая сверка ниже.
    """
    manifest = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text("utf-8"))
    home = manifest["tool"]["hatch"]["version"]["path"]
    missing = {"pyproject.toml", home} - _uv_cache_key_files()
    assert not missing, (
        f"[tool.uv] cache-keys в backend/pyproject.toml не называет {sorted(missing)}: после "
        "поднятия версии editable-установка в backend/.venv сохранит прежние метаданные (D-12-07)"
    )


def test_the_installed_metadata_follows_the_version_home() -> None:
    """``D-12-07``. Метаданные установленного ``corecrm`` — версия дома, и в ``.venv`` разработки.

    Колесо и образ (``12-06``) берут версию из дома при каждой сборке; здесь держится
    дерево разработки, где пакет стоит editable. Красный узел значит «установка отстала от
    дома»: ``uv sync`` (или ``uv run``) пересоберёт её по ключу кеша выше.
    """
    import importlib.metadata

    import corecrm

    installed = importlib.metadata.version("corecrm")
    assert installed == corecrm.__version__, (
        f"метаданные установленного corecrm — {installed}, дом версии — {corecrm.__version__}: "
        "editable-установка не пересобрана после поднятия — uv sync (D-12-07)"
    )


# ---------------------------------------------------------------------------
# V2 — версия читается атрибутом во время вызова
# ---------------------------------------------------------------------------

#: Подменная версия: такой нет ни в одном доме, совпасть случайно ей не с чем.
SUBSTITUTE: Final = "9.9.9-test"


@pytest.fixture
def fresh_settings() -> Iterator[None]:
    """Настройки процесса без кеша на входе и выходе: узлы меняют окружение."""
    from corecrm.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_the_version_answer_reads_the_home_at_call_time(
    monkeypatch: pytest.MonkeyPatch, fresh_settings: None
) -> None:
    """V2. Подмена ``corecrm.__version__`` ПОСЛЕ сборки приложения меняет ответ ручки.

    Без базы: ручка версии обязана отвечать и тогда (докстрока ``api/system.py``).
    """
    import corecrm
    from corecrm.api.app import create_app

    monkeypatch.delenv("CORECRM_DATABASE_URL", raising=False)
    app = create_app()
    monkeypatch.setattr(corecrm, "__version__", SUBSTITUTE)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://corecrm.test") as client:
        response = await client.get("/api/system/version")
    assert response.status_code == 200, response.text
    assert response.json()["app_version"] == SUBSTITUTE


def test_the_openapi_version_is_read_from_the_home_when_the_app_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V2. ``info.version`` — производное: берётся из дома в момент ``create_app()``."""
    import corecrm
    from corecrm.api.app import create_app

    monkeypatch.setattr(corecrm, "__version__", SUBSTITUTE)
    assert create_app().openapi()["info"]["version"] == SUBSTITUTE


class _Recorder:
    """Двойник логгера ``cli``: ``structlog`` здесь с ``cache_logger_on_first_use``."""

    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.records.append((event, fields))

    debug = info = warning = error = _record


def test_corecrm_version_prints_the_home_at_call_time(
    monkeypatch: pytest.MonkeyPatch, fresh_settings: None
) -> None:
    """V2. ``corecrm version`` печатает ту же строку, что и ручка, — из дома.

    База не нужна: без DSN команда объявляет ``schema_version: null``.
    """
    import corecrm
    from corecrm import cli

    recorder = _Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    monkeypatch.delenv("CORECRM_DATABASE_URL", raising=False)
    monkeypatch.setattr(corecrm, "__version__", SUBSTITUTE)

    assert cli.main(["version"]) == 0
    printed = [fields for event, fields in recorder.records if event == "version"]
    assert len(printed) == 1, recorder.records
    assert printed[0]["app_version"] == SUBSTITUTE, printed[0]
