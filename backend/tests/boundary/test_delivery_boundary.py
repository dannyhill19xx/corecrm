"""Критерий 1 фазы 12 (PLAT-06), статическая половина: слой заказчика — зависимость, а не форк.

Решение владельца A1/A2 (`12-CONTEXT.md`): скелет приезжает заказчику колесом
``corecrm``, слой заказчика — СВОЙ пакет, который пиннит серию ``corecrm==0.N.*``
и собирается против колеса (find-links). Образец слоя — каталог
``customer-layer-template/`` в этом репозитории, вне ``backend/src``.

Граница держится в обе стороны, и у каждой стороны свой способ сломаться молча:

* **в слое нет скелета** (B1) — копия ``corecrm`` или движка внутри слоя есть форк
  де-факто: она перестаёт обновляться вместе с колесом, и «поправили у себя» уже
  не отличить от «поправлено в скелете». Ровно урок `test_engine_vendoring.py`,
  перенесённый на следующую границу;
* **в скелете нет слоя** (B2) — пакет слоя внутри ``backend/src`` или зависимость
  скелета на него сделали бы образец частью поставки ВСЕМ заказчикам, а пакет-образец
  в dev-группе сдвинул бы ``openapi.json`` всему дереву (`12-RESEARCH.md`,
  Anti-Patterns);
* **пин = серия** (B3) — слой, пиннящий чужую серию, ставится на колесо, которое
  его не обещало; пин диапазоном (``>=0.1``) принимает «свежую версию, приехавшую
  сама» — отказ, который обнаружился бы у заказчика, а не на обновлении;
* **слой пуст** (B4) — образец не объявляет ни одной группы точек входа: группа без
  точек и есть «пустой слой». Объявленная группа в образце уехала бы в каждый слой,
  скопированный с него.

Отсутствие шаблона — красный, а не пропуск: обход несуществующего каталога
возвращает пустой список, и «копий скелета нет» стало бы зеленым по построению.

Медленная половина критерия — `tests/integration/test_layer_template_build.py`:
колесо собирается, шаблон ставится против него в чистое venv, и скелет
исполняется из ``site-packages``.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

import corecrm
from tests.boundary.test_engine_vendoring import ENGINE_PACKAGES, PRUNED_DIRS

REPO: Final = Path(__file__).resolve().parents[3]

#: Образец слоя заказчика (A2): пятое дерево сканера вокабуляра (`test_vocabulary.py`).
TEMPLATE: Final = REPO / "customer-layer-template"
TEMPLATE_MANIFEST: Final = TEMPLATE / "pyproject.toml"

#: Дистрибутив и пакет скелета — то, что слой получает КОЛЕСОМ.
SKELETON_DISTRIBUTION: Final = "corecrm"
SKELETON_PACKAGE: Final = "corecrm"

#: Каталоги-пакеты, копия которых внутри слоя — форк: скелет и движок.
FORBIDDEN_IN_LAYER: Final = (SKELETON_PACKAGE, *ENGINE_PACKAGES)

#: Родовые имена образца. Заморожены узлом идентичности ниже: переименование
#: шаблона обязано пройти через эти константы, иначе B2 искал бы старое имя.
LAYER_DISTRIBUTION: Final = "customer-layer"
LAYER_PACKAGE: Final = "customer_layer"

#: Где слой НЕ может жить: исходники скелета целиком (не только ``corecrm`` —
#: пакет рядом с ним уехал бы в то же колесо при расширении ``packages``).
SKELETON_SOURCES: Final = REPO / "backend" / "src"

#: Манифесты скелета. Оба — та же пара, что у `test_engine_vendoring.MANIFESTS`:
#: зависимость воркера на слой была бы той же дырой с другой стороны.
SKELETON_MANIFESTS: Final = (
    REPO / "backend" / "pyproject.toml",
    REPO / "worker" / "pyproject.toml",
)

#: Имя требования PEP 508 — до первого символа, который в имени невозможен.
_REQUIREMENT_NAME: Final = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")

#: Пин серии: ровно ``==<major>.<minor>.*`` и ничего больше (ни экстр, ни маркеров).
_SERIES_PIN: Final = re.compile(r"==\s*(\d+)\.(\d+)\.\*")


def _normalized(name: str) -> str:
    """Имя дистрибутива по PEP 503: ``Customer_Layer`` и ``customer-layer`` — одно имя."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(requirement: str) -> str:
    match = _REQUIREMENT_NAME.match(requirement)
    return _normalized(match.group(1)) if match else ""


def package_directories(root: Path, names: Iterable[str]) -> list[str]:
    """Каталоги с именем из ``names`` внутри ``root``, несущие Python-код.

    Форма обхода — `test_engine_vendoring.vendored_engine_directories` (те же
    ``PRUNED_DIRS``: установленное в ``.venv`` колесо законно). Каталог считается
    копией пакета не только с ``__init__.py``: копия БЕЗ него — namespace-пакет, и
    Python импортирует её так же охотно. Вынесено функцией ради канарейки.
    """
    wanted = frozenset(names)
    offenders: list[str] = []
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in PRUNED_DIRS]
        for directory in dirnames:
            if directory not in wanted:
                continue
            candidate = Path(dirpath) / directory
            if any(candidate.glob("*.py")):
                offenders.append(candidate.relative_to(root).as_posix())
    return sorted(offenders)


def declared_requirements(manifest: dict[str, Any]) -> list[str]:
    """Строки требований манифеста из ВСЕХ секций.

    ``[project] dependencies``, ``[project.optional-dependencies]`` и
    ``[dependency-groups]`` — объявление, спрятанное в экстру или группу, остается
    объявлением (довод `test_engine_vendoring._declared_engine_requirements`).
    Таблицы ``{include-group = …}`` строками не являются и пропускаются.
    """
    project = manifest.get("project", {})
    declared: list[str] = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        declared += [item for item in extra if isinstance(item, str)]
    for group in manifest.get("dependency-groups", {}).values():
        declared += [item for item in group if isinstance(item, str)]
    return declared


def layer_pin_problems(manifest_text: str, version: str) -> list[str]:
    """B3: что не так с пином скелета в манифесте слоя. Пустой список — пин верен.

    Три отказа, и каждый назван своим словом, потому что лечатся они по-разному:
    «объявлено N раз» (ноль — гейт вакуумен, два — у числа два дома), «форма»
    (диапазон вместо серии) и «серия» (пин чужой минорной серии).
    """
    manifest = tomllib.loads(manifest_text)
    pins = [
        item
        for item in declared_requirements(manifest)
        if _requirement_name(item) == SKELETON_DISTRIBUTION
    ]
    if len(pins) != 1:
        return [
            f"зависимость {SKELETON_DISTRIBUTION} объявлена {len(pins)} раз(а), ожидается 1: {pins}"
        ]

    pin = pins[0]
    match = _REQUIREMENT_NAME.match(pin)
    assert match is not None  # имя уже совпало выше
    spec = _SERIES_PIN.fullmatch(pin[match.end() :].strip())
    if spec is None:
        return [f"форма пина {pin!r}: ожидается {SKELETON_DISTRIBUTION}==<major>.<minor>.*"]

    series = re.match(r"(\d+)\.(\d+)", version)
    assert series is not None, f"версия скелета не начинается с <major>.<minor>: {version!r}"
    if spec.groups() != series.groups():
        return [
            f"серия пина {pin!r} не равна серии скелета {version!r}: "
            f"ожидается {SKELETON_DISTRIBUTION}=={series.group(1)}.{series.group(2)}.*"
        ]
    return []


def entry_point_groups(manifest_text: str) -> list[str]:
    """B4: группы точек входа, объявленные манифестом слоя. Пустой список — слой пуст.

    ``[project.scripts]`` и ``[project.gui-scripts]`` — тоже группы
    (``console_scripts``/``gui_scripts`` в метаданных колеса), а ``entry-points`` в
    ``dynamic`` — объявление, отложенное до сборки.
    """
    project = tomllib.loads(manifest_text).get("project", {})
    groups = sorted(project.get("entry-points", {}))
    if project.get("scripts"):
        groups.append("console_scripts")
    if project.get("gui-scripts"):
        groups.append("gui_scripts")
    if "entry-points" in project.get("dynamic", []):
        groups.append("dynamic: entry-points")
    return groups


def skeleton_dependencies_on_the_layer(manifests: Iterable[Path]) -> list[str]:
    """B2, манифестная половина: где скелет объявляет зависимость на пакет слоя.

    Кроме секций требований смотрится ``[tool.uv.sources]``: путь к шаблону —
    самый вероятный способ его «подключить попробовать».
    """
    offenders: list[str] = []
    for path in manifests:
        manifest = tomllib.loads(path.read_text("utf-8"))
        where = path.relative_to(path.parents[1]).as_posix()
        offenders += [
            f"{where}: {item}"
            for item in declared_requirements(manifest)
            if _requirement_name(item) == LAYER_DISTRIBUTION
        ]
        sources = manifest.get("tool", {}).get("uv", {}).get("sources", {})
        offenders += [
            f"{where}: [tool.uv.sources] {name}"
            for name in sources
            if _normalized(name) == LAYER_DISTRIBUTION
        ]
    return offenders


def _template_manifest_text() -> str:
    assert TEMPLATE.is_dir(), (
        f"шаблона слоя заказчика нет: {TEMPLATE.relative_to(REPO).as_posix()} — "
        "критерий 1 требует образец в репозитории (решение A2)"
    )
    assert TEMPLATE_MANIFEST.is_file(), (
        f"у шаблона нет манифеста: {TEMPLATE_MANIFEST.relative_to(REPO).as_posix()}"
    )
    return TEMPLATE_MANIFEST.read_text("utf-8")


# ---------------------------------------------------------------------------
# Четыре утверждения границы
# ---------------------------------------------------------------------------


def test_the_template_carries_no_skeleton_or_engine_sources() -> None:
    """B1: в шаблоне нет каталогов-пакетов ``corecrm``, ``service``, ``ramcrusher``, ``calc``."""
    assert TEMPLATE.is_dir(), (
        f"шаблона слоя заказчика нет: {TEMPLATE.relative_to(REPO).as_posix()} — "
        "отсутствие дерева красное, а не пропуск: обход пустоты зелен по построению"
    )
    offenders = package_directories(TEMPLATE, FORBIDDEN_IN_LAYER)
    assert offenders == [], (
        "исходники скелета или движка внутри шаблона слоя — форк де-факто; "
        f"слой получает их только колесом: {offenders}"
    )


def test_the_skeleton_carries_no_layer_package_and_does_not_depend_on_it() -> None:
    """B2: в ``backend/src`` нет пакета слоя; манифесты скелета не зависят от слоя."""
    inside = package_directories(SKELETON_SOURCES, (LAYER_PACKAGE,))
    assert inside == [], f"пакет слоя заказчика внутри исходников скелета: {inside}"

    depends = skeleton_dependencies_on_the_layer(SKELETON_MANIFESTS)
    assert depends == [], f"скелет объявляет зависимость на пакет слоя заказчика: {depends}"


def test_the_template_pins_the_skeleton_series_once() -> None:
    """B3: ``corecrm`` объявлен ровно один раз, ``==0.<minor>.*``, серия = ``corecrm.__version__``.

    Версия читается АТРИБУТОМ модуля в момент проверки (`12-04`, один дом версии):
    поднятие ``__version__`` до ``0.2.0`` без поднятия пина краснит этот узел, и
    `12-18` поднимает пин тем же коммитом.
    """
    problems = layer_pin_problems(_template_manifest_text(), corecrm.__version__)
    assert problems == [], "пин скелета в шаблоне слоя:\n  " + "\n  ".join(problems)


def test_the_template_declares_no_entry_points() -> None:
    """B4: в ``[project.entry-points]`` шаблона групп нет — это и есть пустой слой."""
    groups = entry_point_groups(_template_manifest_text())
    assert groups == [], (
        f"шаблон объявляет группы точек входа {groups}: образец обязан быть пустым, "
        "группы объявляет слой заказчика, когда ему есть что дать (README шаблона)"
    )


def test_the_template_is_the_generic_layer_the_gate_looks_for() -> None:
    """Идентичность образца заморожена: имена, по которым B2 ищет слой в скелете.

    Без этого узла переименование шаблона (``customer-layer`` → другое) оставило бы
    B2 искать старое имя — зелено по построению.
    """
    manifest = tomllib.loads(_template_manifest_text())
    name = manifest.get("project", {}).get("name", "")
    assert _normalized(name) == LAYER_DISTRIBUTION, name

    targets = manifest.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {})
    declared = targets.get("wheel", {}).get("packages", [])
    assert declared == [f"src/{LAYER_PACKAGE}"], declared
    assert (TEMPLATE / "src" / LAYER_PACKAGE / "__init__.py").is_file(), (
        f"пакет слоя объявлен, но не существует: src/{LAYER_PACKAGE}/__init__.py"
    )


# ---------------------------------------------------------------------------
# Канарейки: каждый гейт выше обязан краснеть на подсаженном нарушении
# ---------------------------------------------------------------------------


def test_the_delivery_boundary_scanner_actually_catches(tmp_path: Path) -> None:
    """Канарейка B1/B2: обход на подсаженных копиях обязан покраснеть с адресом.

    Без нее «копий нет» неотличимо от «обход ничего не смотрит» (та же причина,
    что у `test_engine_vendoring.test_vendoring_gate_actually_catches`).
    """
    template = tmp_path / "customer-layer-template"
    template.mkdir()
    assert package_directories(template, FORBIDDEN_IN_LAYER) == [], "пустое дерево не грязно"

    copied = template / "src" / "corecrm"
    copied.mkdir(parents=True)
    (copied / "__init__.py").write_text("# копия скелета\n", encoding="utf-8")
    assert package_directories(template, FORBIDDEN_IN_LAYER) == ["src/corecrm"]

    # Копия без __init__.py — namespace-пакет, импортируемый так же охотно.
    namespace = template / "vendor" / "ramcrusher"
    namespace.mkdir(parents=True)
    (namespace / "retriever.py").write_text("# копия движка\n", encoding="utf-8")
    assert package_directories(template, FORBIDDEN_IN_LAYER) == ["src/corecrm", "vendor/ramcrusher"]

    # Установленное колесо в окружении слоя — законно: так скелет и приезжает.
    installed = template / ".venv" / "Lib" / "site-packages" / "corecrm"
    installed.mkdir(parents=True)
    (installed / "__init__.py").write_text("", encoding="utf-8")
    assert package_directories(template, FORBIDDEN_IN_LAYER) == ["src/corecrm", "vendor/ramcrusher"]

    # Обратная сторона (B2): пакет слоя внутри исходников скелета.
    skeleton = tmp_path / "backend" / "src"
    planted = skeleton / "corecrm" / LAYER_PACKAGE
    planted.mkdir(parents=True)
    (planted / "__init__.py").write_text("", encoding="utf-8")
    assert package_directories(skeleton, (LAYER_PACKAGE,)) == [f"corecrm/{LAYER_PACKAGE}"]


def test_the_pin_gate_catches_a_range_a_foreign_series_and_a_second_home() -> None:
    """Канарейка B3: каждый из трех отказов называется своим словом."""

    def manifest(*dependencies: str, group: str = "") -> str:
        listed = ", ".join(f'"{item}"' for item in dependencies)
        text = f'[project]\nname = "customer-layer"\ndependencies = [{listed}]\n'
        if group:
            text += f'[dependency-groups]\ndev = ["{group}"]\n'
        return text

    assert layer_pin_problems(manifest("corecrm==0.1.*"), "0.1.0") == []

    (form,) = layer_pin_problems(manifest("corecrm>=0.1"), "0.1.0")
    assert form.startswith("форма пина"), form

    (series,) = layer_pin_problems(manifest("corecrm==0.9.*"), "0.1.0")
    assert series.startswith("серия пина"), series
    assert "corecrm==0.1.*" in series, series

    (none,) = layer_pin_problems(manifest("fastapi==0.141.*"), "0.1.0")
    assert "объявлена 0 раз" in none, none

    (twice,) = layer_pin_problems(manifest("corecrm==0.1.*", group="CoreCRM==0.1.*"), "0.1.0")
    assert "объявлена 2 раз" in twice, twice

    # Соседний дистрибутив с тем же префиксом — не скелет.
    (worker,) = layer_pin_problems(manifest("corecrm-worker==0.1.*"), "0.1.0")
    assert "объявлена 0 раз" in worker, worker

    # Экстра или маркер делают строку не-пином серии: форма, а не серия.
    (extra,) = layer_pin_problems(manifest("corecrm[seed]==0.1.*"), "0.1.0")
    assert extra.startswith("форма пина"), extra


def test_the_skeleton_manifest_gate_catches_a_dependency_on_the_layer(tmp_path: Path) -> None:
    """Канарейка B2, манифестная половина: группа, экстра и источник uv."""
    manifest = tmp_path / "backend" / "pyproject.toml"
    manifest.parent.mkdir()
    manifest.write_text(
        '[project]\nname = "corecrm"\ndependencies = ["fastapi==0.141.*"]\n'
        '[project.optional-dependencies]\nsample = ["Customer.Layer==0.0.0"]\n'
        '[dependency-groups]\ndev = ["customer_layer"]\n'
        '[tool.uv.sources]\ncustomer-layer = { path = "../customer-layer-template" }\n',
        encoding="utf-8",
    )
    assert skeleton_dependencies_on_the_layer([manifest]) == [
        "backend/pyproject.toml: Customer.Layer==0.0.0",
        "backend/pyproject.toml: customer_layer",
        "backend/pyproject.toml: [tool.uv.sources] customer-layer",
    ]


def test_the_entry_point_gate_catches_a_declared_group() -> None:
    """Канарейка B4: группа точек входа, скрипт и отложенное объявление."""
    assert entry_point_groups('[project]\nname = "customer-layer"\n') == []
    assert entry_point_groups(
        '[project]\nname = "customer-layer"\n'
        '[project.entry-points."core_crm.tools"]\nsample = "customer_layer.tools:SAMPLE"\n'
    ) == ["core_crm.tools"]
    assert entry_point_groups(
        '[project]\nname = "customer-layer"\ndynamic = ["entry-points"]\n'
        '[project.scripts]\nlayer = "customer_layer:main"\n'
    ) == ["console_scripts", "dynamic: entry-points"]


# ---------------------------------------------------------------------------
# B5 (WR-D01 ревью фазы 12): образ слоя собирается только на названной базе и только
# с удовлетворёнными зависимостями
# ---------------------------------------------------------------------------

#: ``Dockerfile`` образца слоя и его README.
TEMPLATE_DOCKERFILE: Final = TEMPLATE / "Dockerfile"
TEMPLATE_README: Final = TEMPLATE / "README.md"

#: Интерпретатор venv базы — тот, в чей ``site-packages`` ставится слой.
BASE_PYTHON: Final = "/app/backend/.venv/bin/python"


def _instructions(dockerfile: str) -> list[str]:
    """Инструкции ``Dockerfile`` — без комментариев, продолжения строк склеены."""
    joined = re.sub(r"\\\n", " ", dockerfile)
    return [
        " ".join(line.split())
        for line in joined.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def layer_dockerfile_problems(dockerfile: str) -> list[str]:
    """Что не так со сборкой образа слоя. Пусто — база названа явно, зависимости сверены.

    * ``ARG BASE`` без умолчания: ``docker build`` без ``--build-arg BASE=…`` отказывает
      («base name should not be blank»), а не берёт то, что сегодня лежит под
      ``corecrm-backend:local`` (другая версия скелета — другая поверхность);
    * колесо слоя ставится с зависимостями, но только из локальных колёс
      (``--no-index --find-links``): пин ``corecrm==0.N.*`` сверяется с колесом скелета
      в базе, а сторонняя зависимость слоя берётся из ``dist/`` или роняет сборку;
    * тем же ``RUN`` — ``pip check`` по venv базы: несовместимое окружение не
      превращается в образ, который отказывает на старте каждого процесса.
    """
    lines = _instructions(dockerfile)
    problems: list[str] = []
    base = [line for line in lines if re.fullmatch(r"ARG BASE(=.*)?", line)]
    if base != ["ARG BASE"]:
        problems.append(
            f"ARG BASE с умолчанием или не один раз: {base} — база образа слоя называется явно"
        )
    installs = [line for line in lines if line.startswith("RUN ") and " install " in line]
    if len(installs) != 1:
        problems.append(f"инструкций RUN с установкой колеса слоя {len(installs)}, ожидалась одна")
        return problems
    install = installs[0]
    if "--no-deps" in install:
        problems.append(
            "колесо слоя ставится --no-deps: пин серии и сторонние зависимости не сверены"
        )
    for needed in ("--no-index", "--find-links"):
        if needed not in install:
            problems.append(f"установка без {needed}: зависимости слоя — только из локальных колёс")
    check = f"pip --python {BASE_PYTHON} check"
    if check not in install:
        problems.append(f"в том же RUN нет «{check}»: несовместимое окружение собралось бы в образ")
    elif install.index(check) < install.index(" install "):
        problems.append("pip check стоит до установки слоя — он проверял бы окружение без слоя")
    return problems


def test_the_layer_image_names_its_base_and_checks_its_dependencies() -> None:
    """B5: база образа слоя без умолчания; зависимости — из локальных колёс и ``pip check``."""
    problems = layer_dockerfile_problems(TEMPLATE_DOCKERFILE.read_text("utf-8"))
    assert problems == [], "сборка образа слоя:\n  " + "\n  ".join(problems)


def test_the_template_readme_checks_the_layer_image_through_the_loader() -> None:
    """Проверка образа в README — ``corecrm version``: он грузит слой загрузчиком и печатает
    ``layer``; ``python -c "import …"`` не видит ни чужой серии, ни точки, упавшей при загрузке."""
    readme = TEMPLATE_README.read_text("utf-8")
    assert 'python -c "import corecrm, customer_layer' not in readme, (
        "README проверяет образ импортом пакета, а не загрузчиком слоя"
    )
    assert "docker run --rm <слой>:<версия слоя> corecrm version" in readme
    assert "--build-arg BASE=" in readme and "pip check" in readme


#: Установка до правки WR-D01 — канарейка B5 обязана её отвергнуть по всем трём пунктам.
_UNCHECKED_DOCKERFILE: Final = """ARG BASE=corecrm-backend:local
FROM ${BASE}
USER root
COPY dist/*.whl /tmp/layer/
RUN pip --python /app/backend/.venv/bin/python install \\
        --no-deps --no-cache-dir --disable-pip-version-check /tmp/layer/*.whl \\
 && rm -rf /tmp/layer
USER 10001
"""


def test_the_layer_dockerfile_gate_catches_a_default_base_no_deps_and_no_check() -> None:
    """Канарейка B5: прежняя форма — пять отказов; исправленная — ни одного."""
    problems = layer_dockerfile_problems(_UNCHECKED_DOCKERFILE)
    assert len(problems) == 5, problems
    assert any(line.startswith("ARG BASE с умолчанием") for line in problems), problems
    assert any("--no-deps" in line for line in problems), problems
    assert any("pip check" in line or "check" in line for line in problems), problems

    fixed = (
        _UNCHECKED_DOCKERFILE.replace("ARG BASE=corecrm-backend:local", "ARG BASE")
        .replace(
            "--no-deps --no-cache-dir",
            "--no-index --find-links /tmp/layer --no-cache-dir",
        )
        .replace(
            " && rm -rf /tmp/layer",
            " && pip --python /app/backend/.venv/bin/python check \\\n && rm -rf /tmp/layer",
        )
    )
    assert layer_dockerfile_problems(fixed) == [], layer_dockerfile_problems(fixed)
    reordered = fixed.replace(
        "RUN pip --python /app/backend/.venv/bin/python install",
        "RUN pip --python /app/backend/.venv/bin/python check && pip --python "
        "/app/backend/.venv/bin/python install",
    ).replace(" && pip --python /app/backend/.venv/bin/python check \\\n", " \\\n")
    (before,) = layer_dockerfile_problems(reordered)
    assert "до установки" in before, before
