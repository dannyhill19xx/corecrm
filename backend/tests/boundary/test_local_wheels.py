"""Критерий 21 § Phase 12.1 (`D-12-09`, решение владельца (б)), статическая половина.

Локальное колесо НАШЕГО имени — скелет ``corecrm`` в ``wheels/`` шаблона слоя, слой и его
зависимости в ``dist/``, движок ``ramcrusher-engine`` в ``deploy/wheels/`` — узнаётся по
СОДЕРЖИМОМУ, а не по имени, и никогда не разрешается из публичного индекса. Объём —
решение владельца «после проверки планов» (2026-11-28): «никогда» относится к нашим
именам; сторонние зависимости по-прежнему ставятся из индекса по хэшам лока.

Что держит этот модуль (живые половины — ``tests/integration/test_local_name_never_from_index.py``
и ``slow`` ``tests/integration/test_local_wheel_check.py``):

* **рядом с колесом — его сумма.** Каждый ``.whl`` в ``deploy/wheels/`` несёт соседний
  ``<колесо>.sha256`` в форме ``sha256sum`` (``<64 hex>  <имя>``), сумма равна вычисленной
  и равна хэшу движка в ``worker/uv.lock``. Таблица в ``deploy/wheels/README.md`` и строка
  ``docs/BOM.md`` хэша больше не повторяют: копия, которую никто не сверяет, расходится молча;
* **одна сверка, две копии.** ``deploy/verify-wheels.sh`` едет в образ воркера, его копия
  ``customer-layer-template/verify-wheels.sh`` — с шаблоном слоя к заказчику; копии равны
  байт в байт, и поведение сценария (отказ строкой, называющей файл) проверяется здесь же;
* **шаблон: явный плоский индекс.** ``corecrm`` разрешается только из ``wheels/``
  (``[[tool.uv.index]] … explicit = true`` + ``[tool.uv.sources] corecrm = { index = "local" }``);
  ``find-links`` пускал публичный индекс на равных — замер плана: ``uv lock`` выбрал
  ``corecrm`` 0.4.99 с поддельного индекса вместо локального 0.4.0. ``no-index = true`` не
  ставится: сторонние зависимости идут с индекса;
* **воркер: источник-путь.** ``ramcrusher-engine = { path = "../deploy/wheels/<колесо>" }``
  кладёт sha256 колеса В ЛОК, и ``uv sync --frozen`` отвергает подменённое колесо того же
  имени «hash mismatch». Цена — версия в имени файла второй строкой манифеста; uv её с пином
  НЕ сверяет (замер плана: источник-путь на колесо 0.3.0 при пине ``==0.2.*`` залочен с кодом 0),
  поэтому сверяет этот модуль;
* **сверка до установки.** Образ воркера получает каталог колёс только из стадии, которая его
  сверила (``COPY --from=``), до ``uv sync``; образ слоя сверяет ``dist/`` до ``pip install``;
* **сборщик колеса скелета закреплён** (``IN-D06``): ``uv build`` в образе бэкенда идёт с
  ``--build-constraints build-constraints.txt --require-hashes``; в файле — точная версия и
  sha256 каждого пакета среды сборки, ``hatchling`` — в серии ``[build-system]``.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

import pytest

from tests.boundary.test_tessdata_source import Stage, stages

REPO: Final = Path(__file__).resolve().parents[3]

#: Каталог колеса движка поставки и сценарий сверки — копия, едущая в образ воркера.
DEPLOY_WHEELS: Final = REPO / "deploy" / "wheels"
VERIFY_SCRIPT: Final = REPO / "deploy" / "verify-wheels.sh"

#: Шаблон слоя: копия сценария, манифест, Dockerfile.
TEMPLATE: Final = REPO / "customer-layer-template"
TEMPLATE_VERIFY_SCRIPT: Final = TEMPLATE / "verify-wheels.sh"
TEMPLATE_MANIFEST: Final = TEMPLATE / "pyproject.toml"
TEMPLATE_DOCKERFILE: Final = TEMPLATE / "Dockerfile"

#: Воркер: манифест, лок, Dockerfile.
WORKER_MANIFEST: Final = REPO / "worker" / "pyproject.toml"
WORKER_LOCK: Final = REPO / "worker" / "uv.lock"
WORKER_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.worker"

#: Бэкенд: Dockerfile и ограничения сборки колеса скелета (``IN-D06``).
BACKEND_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.backend"
BACKEND_MANIFEST: Final = REPO / "backend" / "pyproject.toml"
BUILD_CONSTRAINTS: Final = REPO / "backend" / "build-constraints.txt"

#: Документы, которые раньше несли литерал хэша колеса движка.
DOCUMENTS_WITHOUT_HASH: Final = (DEPLOY_WHEELS / "README.md", REPO / "docs" / "BOM.md")

ENGINE: Final = "ramcrusher-engine"
SKELETON: Final = "corecrm"

#: Объявление плоского индекса шаблона — значение к значению.
LOCAL_INDEX: Final[dict[str, Any]] = {
    "name": "local",
    "url": "wheels",
    "format": "flat",
    "explicit": True,
}

#: Источник-путь движка — относительно ``worker/``; раскладка образа повторяет репозиторий.
ENGINE_PATH_PREFIX: Final = "../deploy/wheels/"

#: Каталог колёс в образе воркера и в образе слоя.
WORKER_WHEELS_IN_IMAGE: Final = "/app/deploy/wheels"
LAYER_WHEELS_IN_IMAGE: Final = "/tmp/layer"

#: Строка файла суммы: ``sha256sum`` в текстовом (``  имя``) или двоичном (`` *имя``) режиме —
#: Git Bash на Windows пишет второй, ``sha256sum -c`` принимает оба.
_SUM_LINE: Final = re.compile(r"([0-9a-f]{64}) [ *](\S+)")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")

#: Версия в имени колеса: ``<имя>-<версия>-<тег>…``.
_WHEEL_VERSION: Final = re.compile(r"^[A-Za-z0-9_.]+-([0-9][^-]*)-")

#: Пин серии: ровно ``==<major>.<minor>.*``.
_SERIES_PIN: Final = re.compile(r"==\s*(\d+)\.(\d+)\.\*")

SCRIPT_TIMEOUT_SECONDS: Final = 60


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Сумма рядом с колесом
# ---------------------------------------------------------------------------


def recorded_sum(sum_file: Path) -> str | None:
    """Хэш из ``<колесо>.sha256``; ``None`` — файл не в форме ``sha256sum`` для своего колеса."""
    text = sum_file.read_text("utf-8").replace("\r\n", "\n")
    lines = text.splitlines()
    if len(lines) != 1:
        return None
    match = _SUM_LINE.fullmatch(lines[0])
    if match is None or match.group(2) != sum_file.name.removesuffix(".sha256"):
        return None
    return match.group(1)


def sum_file_problems(directory: Path) -> list[str]:
    """У каждого колеса — сумма в форме ``sha256sum``, равная вычисленной; сумм без колёс нет."""
    if not directory.is_dir():
        return [f"каталога колёс нет: {directory}"]
    problems: list[str] = []
    for wheel in sorted(directory.glob("*.whl")):
        sum_file = wheel.with_name(wheel.name + ".sha256")
        if not sum_file.is_file():
            problems.append(f"у колеса нет суммы: {wheel.name} (ожидался {sum_file.name})")
            continue
        recorded = recorded_sum(sum_file)
        if recorded is None:
            problems.append(
                f"{sum_file.name}: не в форме «<64 hex>  {wheel.name}» — одна строка sha256sum"
            )
        elif recorded != sha256_of(wheel):
            problems.append(
                f"{wheel.name}: sha256 {sha256_of(wheel)} != записанной {recorded} — колесо того "
                "же имени с другими байтами"
            )
    for sum_file in sorted(directory.glob("*.whl.sha256")):
        if not sum_file.with_name(sum_file.name.removesuffix(".sha256")).is_file():
            problems.append(f"сумма без колеса: {sum_file.name}")
    return problems


def hash_copies(documents: Iterable[Path], hashes: Iterable[str]) -> list[str]:
    """Документы, повторяющие литерал хэша колеса: копия, которую никто не сверяет."""
    wanted = set(hashes)
    return [
        f"{path.as_posix()}: {found[:12]}…"
        for path in documents
        for found in sorted(set(_HEX64.findall(path.read_text("utf-8"))) & wanted)
    ]


# ---------------------------------------------------------------------------
# Манифесты: шаблон — плоский индекс, воркер — источник-путь
# ---------------------------------------------------------------------------


def _uv(manifest: dict[str, Any]) -> dict[str, Any]:
    tool: dict[str, Any] = manifest.get("tool", {})
    uv: dict[str, Any] = tool.get("uv", {})
    return uv


def template_manifest_problems(text: str) -> list[str]:
    """``corecrm`` — только из явного плоского индекса ``wheels/``; сторонние — с индекса."""
    manifest = tomllib.loads(text)
    uv = _uv(manifest)
    problems: list[str] = []
    if "find-links" in uv or "find-links" in text:
        problems.append(
            "шаблон объявляет find-links: каталог колёс на равных с публичным индексом — "
            "uv lock выбрал corecrm большей версии с индекса (замер 12.1-04, D-12-09)"
        )
    if uv.get("no-index") is True or "no-index = true" in text:
        problems.append(
            "шаблон объявляет no-index = true: сторонние зависимости обязаны идти с индекса "
            "по хэшам лока (решение владельца 2026-11-28)"
        )
    indexes = [index for index in uv.get("index", []) if index.get("name") == LOCAL_INDEX["name"]]
    if indexes != [LOCAL_INDEX]:
        problems.append(
            f"[[tool.uv.index]] «{LOCAL_INDEX['name']}»: {indexes}, ожидалось ровно "
            f"{LOCAL_INDEX} — плоский каталог wheels/, явный (explicit: только для "
            "названных в sources)"
        )
    sources = {_normalized(name): value for name, value in uv.get("sources", {}).items()}
    if sources.get(SKELETON) != {"index": LOCAL_INDEX["name"]}:
        problems.append(
            f"[tool.uv.sources] {SKELETON} = {sources.get(SKELETON)}, ожидалось "
            f'{{ index = "{LOCAL_INDEX["name"]}" }} — иначе явный индекс не применяется ни к кому'
        )
    if set(sources) - {SKELETON}:
        problems.append(
            f"[tool.uv.sources] шаблона называет не только {SKELETON}: {sorted(set(sources))}"
        )
    return problems


def _requirement(manifest: dict[str, Any], name: str) -> list[str]:
    return [
        item
        for item in manifest.get("project", {}).get("dependencies", [])
        if _normalized(re.split(r"[\s=<>!~\[;]", item, maxsplit=1)[0]) == name
    ]


def lock_package(lock_text: str, name: str) -> list[dict[str, Any]]:
    lock = tomllib.loads(lock_text)
    return [
        package
        for package in lock.get("package", [])
        if _normalized(str(package.get("name", ""))) == name
    ]


def worker_manifest_problems(text: str, lock_text: str, wheels: Path) -> list[str]:
    """Движок — источником-путём на колесо в ``wheels``; версия файла в серии пина; хэш в локе."""
    manifest = tomllib.loads(text)
    uv = _uv(manifest)
    problems: list[str] = []
    if "find-links" in uv or "find-links" in text:
        problems.append(
            "воркер объявляет find-links: каталог колёс на равных с публичным индексом, а лок "
            "хранит колесо без хэша (D-12-09)"
        )
    sources = {_normalized(name): value for name, value in uv.get("sources", {}).items()}
    source = sources.get(ENGINE)
    keys = set(source) if isinstance(source, dict) else set()
    path = source.get("path") if isinstance(source, dict) else None
    if not isinstance(path, str) or keys != {"path"}:
        problems.append(
            f"[tool.uv.sources] {ENGINE} = {source}, ожидалось {{ path = "
            f'"{ENGINE_PATH_PREFIX}<колесо>" }} — хэш колеса живёт в локе только у источника-пути'
        )
        return problems
    if not path.startswith(ENGINE_PATH_PREFIX) or "/" in path.removeprefix(ENGINE_PATH_PREFIX):
        problems.append(
            f"источник-путь {path!r} не в {ENGINE_PATH_PREFIX}: раскладка образа другая"
        )
    wheel = wheels / path.rsplit("/", maxsplit=1)[-1]
    if not wheel.is_file():
        problems.append(f"источник-путь {path!r}: колеса {wheel.name} в {wheels.name}/ нет")

    pins = _requirement(manifest, ENGINE)
    series = [_SERIES_PIN.search(pin) for pin in pins]
    version = _WHEEL_VERSION.match(wheel.name)
    if len(pins) != 1 or series[0] is None:
        problems.append(f"пин {ENGINE} в [project] dependencies: {pins}, ожидался один ==0.N.*")
    elif version is None:
        problems.append(f"версия в имени колеса {wheel.name!r} не читается")
    else:
        pinned = (series[0].group(1), series[0].group(2))
        if tuple(version.group(1).split(".")[:2]) != pinned:
            problems.append(
                f"источник-путь {wheel.name}: версия {version.group(1)} вне серии пина "
                f"=={'.'.join(pinned)}.* — uv её с пином не сверяет (замер 12.1-04: 0.3.0 при "
                "==0.2.* залочено с кодом 0)"
            )

    locked = lock_package(lock_text, ENGINE)
    if len(locked) != 1:
        problems.append(f"записей {ENGINE} в worker/uv.lock {len(locked)}, ожидалась одна")
        return problems
    entry = locked[0]
    if entry.get("source") != {"path": path}:
        problems.append(
            f"worker/uv.lock: {ENGINE} source = {entry.get('source')}, ожидалось "
            f"{{ path = {path!r} }} — лок не перелочен после смены источника"
        )
    hashes = [item.get("hash", "") for item in entry.get("wheels", [])]
    if len(hashes) != 1 or not str(hashes[0]).startswith("sha256:"):
        problems.append(f"worker/uv.lock: у {ENGINE} хэшей колеса {hashes}, ожидался один sha256")
    elif wheel.is_file() and hashes[0] != f"sha256:{sha256_of(wheel)}":
        problems.append(
            f"worker/uv.lock: {ENGINE} {hashes[0]} != sha256 файла {wheel.name} "
            f"{sha256_of(wheel)} — uv sync --frozen откажет «hash mismatch»"
        )
    return problems


# ---------------------------------------------------------------------------
# Dockerfile: сверка до установки
# ---------------------------------------------------------------------------


def _copies_from_context(stage: Stage, source: str) -> list[str]:
    return [
        line
        for line in stage.instructions
        if line.startswith("COPY ") and "--from=" not in line and source in line.split()[1:-1]
    ]


def worker_dockerfile_problems(text: str) -> list[str]:
    """Каталог колёс сверяет своя стадия; сборочная берёт его только оттуда и до ``uv sync``."""
    found = stages(text)
    problems: list[str] = []
    takers = [
        stage
        for stage in found
        if _copies_from_context(stage, "deploy/wheels/")
        or _copies_from_context(stage, "deploy/wheels")
    ]
    if len(takers) != 1:
        return [
            f"каталог deploy/wheels из контекста копируют стадии {[s.name for s in takers]}, "
            "ожидалась одна — стадия сверки"
        ]
    (checker,) = takers
    script_copy = _copies_from_context(checker, "deploy/verify-wheels.sh")
    if len(script_copy) != 1:
        problems.append(f"стадия {checker.name} не копирует deploy/verify-wheels.sh")
        return problems
    script = script_copy[0].split()[-1]
    runs = [
        index
        for index, line in enumerate(checker.instructions)
        if line == f"RUN sh {script} {WORKER_WHEELS_IN_IMAGE}"
    ]
    wheels_at = checker.instructions.index(
        (
            _copies_from_context(checker, "deploy/wheels/")
            or _copies_from_context(checker, "deploy/wheels")
        )[0]
    )
    if len(runs) != 1:
        problems.append(
            f"стадия {checker.name} копирует колёса, но не зовёт "
            f"«{script} {WORKER_WHEELS_IN_IMAGE}»"
        )
    elif runs[0] < wheels_at:
        problems.append(f"стадия {checker.name}: сверка стоит ДО копирования колёс")

    syncers = [stage for stage in found if any("uv sync" in line for line in stage.instructions)]
    for stage in syncers:
        taken = [
            index
            for index, line in enumerate(stage.instructions)
            if line.startswith(f"COPY --from={checker.name} ") and WORKER_WHEELS_IN_IMAGE in line
        ]
        first_sync = next(i for i, line in enumerate(stage.instructions) if "uv sync" in line)
        if stage is checker:
            problems.append(
                f"стадия {stage.name} и сверяет, и ставит — сверка обязана быть стадией"
            )
        elif not taken:
            problems.append(
                f"стадия {stage.name} зовёт uv sync, но не берёт {WORKER_WHEELS_IN_IMAGE} из "
                f"стадии {checker.name} (COPY --from={checker.name})"
            )
        elif taken[0] > first_sync:
            problems.append(f"стадия {stage.name}: колёса приходят ПОСЛЕ uv sync")
    if not syncers:
        problems.append("ни одна стадия не зовёт uv sync")
    return problems


def layer_dockerfile_wheel_problems(text: str) -> list[str]:
    """Образ слоя: ``dist/`` целиком (с суммами), сверка ``/tmp/layer`` до ``pip install``."""
    (stage,) = stages(text)
    lines = list(stage.instructions)
    problems: list[str] = []
    dist = [line for line in lines if line.startswith("COPY ") and "dist/" in line]
    if dist != [f"COPY dist/ {LAYER_WHEELS_IN_IMAGE}/"]:
        problems.append(
            f"копирование dist/: {dist}, ожидалось «COPY dist/ {LAYER_WHEELS_IN_IMAGE}/» — "
            "колёса едут вместе со своими .sha256"
        )
    script_copy = [
        line for line in lines if line.startswith("COPY ") and "verify-wheels.sh" in line
    ]
    if len(script_copy) != 1:
        problems.append("образ слоя не копирует verify-wheels.sh шаблона")
        return problems
    script = script_copy[0].split()[-1]
    checks = [
        index
        for index, line in enumerate(lines)
        if line == f"RUN sh {script} {LAYER_WHEELS_IN_IMAGE}"
    ]
    installs = [
        index for index, line in enumerate(lines) if line.startswith("RUN ") and " install " in line
    ]
    if len(checks) != 1:
        problems.append(f"нет «RUN sh {script} {LAYER_WHEELS_IN_IMAGE}»: dist/ ставится без сверки")
    elif len(installs) != 1 or checks[0] > installs[0]:
        problems.append("сверка dist/ стоит не ДО установки колёс слоя")
    return problems


# ---------------------------------------------------------------------------
# Сборщик колеса скелета (IN-D06)
# ---------------------------------------------------------------------------

_CONSTRAINT: Final = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")

#: Флаги ``uv build`` в стадии build образа бэкенда.
BUILD_FLAGS: Final = ("--build-constraints build-constraints.txt", "--require-hashes")


def build_constraint_problems(constraints: str, backend_manifest: str) -> list[str]:
    """Каждая строка — точная версия с хэшем; ``[build-system] requires`` покрыт в своей серии."""
    pinned: dict[str, str] = {}
    problems: list[str] = []
    joined = re.sub(r"\\\n", " ", constraints.replace("\r\n", "\n"))
    for line in joined.splitlines():
        body = line.split("#", maxsplit=1)[0].strip() if line.lstrip().startswith("#") else line
        body = body.strip()
        if not body:
            continue
        match = _CONSTRAINT.match(body)
        if match is None:
            problems.append(f"строка ограничений не в форме «имя==версия --hash=…»: {body[:80]}")
            continue
        pinned[_normalized(match.group(1))] = match.group(2)
        if "--hash=sha256:" not in body:
            problems.append(
                f"{match.group(1)}=={match.group(2)} без --hash: версия без содержимого"
            )
    requires = tomllib.loads(backend_manifest).get("build-system", {}).get("requires", [])
    if not requires:
        problems.append("в backend/pyproject.toml нет [build-system] requires")
    for requirement in requires:
        name = _normalized(re.split(r"[\s=<>!~\[;]", requirement, maxsplit=1)[0])
        series = _SERIES_PIN.search(requirement)
        version = pinned.get(name)
        if version is None:
            problems.append(f"[build-system] требует {requirement}, в ограничениях его нет")
        elif series and tuple(version.split(".")[:2]) != (series.group(1), series.group(2)):
            problems.append(f"{name}=={version} вне серии [build-system] {requirement}")
    return problems


def backend_build_problems(dockerfile: str) -> list[str]:
    """``uv build`` колеса скелета — с ограничениями сборки и проверкой их хэшей."""
    found = {stage.name: stage for stage in stages(dockerfile)}
    build = found.get("build")
    if build is None:
        return ["в deploy/Dockerfile.backend нет стадии build"]
    runs = [line for line in build.instructions if line.startswith("RUN ") and "uv build" in line]
    if len(runs) != 1:
        return [f"инструкций RUN с uv build {len(runs)}, ожидалась одна"]
    problems = [
        f"uv build без «{flag}»: сборщик и его зависимости плавают (IN-D06)"
        for flag in BUILD_FLAGS
        if flag not in runs[0]
    ]
    copies = [
        line
        for line in build.instructions
        if line.startswith("COPY ") and "backend/build-constraints.txt" in line.split()[1:-1]
    ]
    if len(copies) != 1:
        problems.append("стадия build не копирует backend/build-constraints.txt")
    elif build.instructions.index(copies[0]) > build.instructions.index(runs[0]):
        problems.append("ограничения сборки копируются ПОСЛЕ uv build")
    return problems


# ---------------------------------------------------------------------------
# Узлы дерева
# ---------------------------------------------------------------------------


def test_each_delivery_wheel_carries_its_sum_and_the_lock_agrees() -> None:
    """У колеса движка — ``.sha256`` рядом; сумма = вычисленной = хэшу в ``worker/uv.lock``."""
    wheels = sorted(DEPLOY_WHEELS.glob("*.whl"))
    assert wheels, f"в {DEPLOY_WHEELS.relative_to(REPO).as_posix()} нет колёс — гейт пуст"
    assert sum_file_problems(DEPLOY_WHEELS) == [], sum_file_problems(DEPLOY_WHEELS)
    locked = {
        str(item.get("hash"))
        for package in lock_package(WORKER_LOCK.read_text("utf-8"), ENGINE)
        for item in package.get("wheels", [])
    }
    engine = [wheel for wheel in wheels if wheel.name.startswith("ramcrusher_engine-")]
    assert len(engine) == 1, [wheel.name for wheel in wheels]
    assert locked == {f"sha256:{sha256_of(engine[0])}"}, (
        f"хэш {ENGINE} в worker/uv.lock {sorted(locked)} != sha256 колеса "
        f"{sha256_of(engine[0])}: лок без хэша узнаёт колесо по имени (D-12-09)"
    )


def test_the_documents_do_not_repeat_the_wheel_hash() -> None:
    """README поставки и BOM называют файл суммы, а не литерал: копия расходится молча."""
    hashes = [sha256_of(wheel) for wheel in DEPLOY_WHEELS.glob("*.whl")]
    assert hash_copies(DOCUMENTS_WITHOUT_HASH, hashes) == [], hash_copies(
        DOCUMENTS_WITHOUT_HASH, hashes
    )


def test_the_check_ships_byte_equal_with_the_template() -> None:
    """Сверка поставки и копия шаблона — один файл байтами."""
    assert VERIFY_SCRIPT.is_file(), f"нет {VERIFY_SCRIPT.relative_to(REPO).as_posix()}"
    assert TEMPLATE_VERIFY_SCRIPT.is_file(), (
        f"нет {TEMPLATE_VERIFY_SCRIPT.relative_to(REPO).as_posix()}"
    )
    assert VERIFY_SCRIPT.read_bytes() == TEMPLATE_VERIFY_SCRIPT.read_bytes(), (
        "deploy/verify-wheels.sh и customer-layer-template/verify-wheels.sh разошлись: у "
        "заказчика сверка была бы другой, чем в поставке"
    )
    assert b"\r" not in VERIFY_SCRIPT.read_bytes(), "CR в сценарии: `sh\\r` в образе не исполнится"


def test_the_template_takes_the_skeleton_only_from_its_flat_index() -> None:
    problems = template_manifest_problems(TEMPLATE_MANIFEST.read_text("utf-8"))
    assert problems == [], "манифест шаблона:\n  " + "\n  ".join(problems)


def test_the_worker_takes_the_engine_by_a_path_source_with_its_hash_in_the_lock() -> None:
    problems = worker_manifest_problems(
        WORKER_MANIFEST.read_text("utf-8"), WORKER_LOCK.read_text("utf-8"), DEPLOY_WHEELS
    )
    assert problems == [], "движок воркера:\n  " + "\n  ".join(problems)


def test_the_worker_image_checks_the_wheels_before_uv_sync() -> None:
    problems = worker_dockerfile_problems(WORKER_DOCKERFILE.read_text("utf-8"))
    assert problems == [], "deploy/Dockerfile.worker:\n  " + "\n  ".join(problems)


def test_the_layer_image_checks_dist_before_pip_install() -> None:
    problems = layer_dockerfile_wheel_problems(TEMPLATE_DOCKERFILE.read_text("utf-8"))
    assert problems == [], "customer-layer-template/Dockerfile:\n  " + "\n  ".join(problems)


def test_the_skeleton_wheel_is_built_by_a_pinned_and_hashed_builder() -> None:
    """``IN-D06``: ограничения сборки с хэшами, и ``uv build`` образа их требует."""
    problems = build_constraint_problems(
        BUILD_CONSTRAINTS.read_text("utf-8"), BACKEND_MANIFEST.read_text("utf-8")
    ) + backend_build_problems(BACKEND_DOCKERFILE.read_text("utf-8"))
    assert problems == [], "сборщик колеса скелета:\n  " + "\n  ".join(problems)


# ---------------------------------------------------------------------------
# Поведение сценария сверки (тот же файл, что едет в оба образа)
# ---------------------------------------------------------------------------


def verify(*directories: Path, script: Path = VERIFY_SCRIPT) -> subprocess.CompletedProcess[str]:
    """``sh verify-wheels.sh <каталог>…`` — как его зовут образы и README шаблона."""
    if shutil.which("sh") is None:
        pytest.fail("sh не найден в PATH: сверку нечем исполнить — красный, а не пропуск")
    return subprocess.run(
        ["sh", str(script), *(str(directory) for directory in directories)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=SCRIPT_TIMEOUT_SECONDS,
        check=False,
    )


def _wheel(directory: Path, name: str, payload: bytes, *, sum_line: str | None = "") -> Path:
    """Файл колеса и (если ``sum_line`` не ``None``) его сумма; ``""`` — честная сумма."""
    directory.mkdir(parents=True, exist_ok=True)
    wheel = directory / name
    wheel.write_bytes(payload)
    if sum_line is not None:
        line = sum_line or f"{hashlib.sha256(payload).hexdigest()}  {name}\n"
        (directory / f"{name}.sha256").write_bytes(line.encode("ascii"))
    return wheel


def test_the_check_passes_honest_wheels_in_both_sum_forms_and_an_empty_directory(
    tmp_path: Path,
) -> None:
    """Честные колёса (текстовая и двоичная форма суммы) — код 0; пустой каталог — код 0."""
    first = _wheel(tmp_path / "dist", "customer_layer-0.0.0-py3-none-any.whl", b"layer")
    digest = hashlib.sha256(b"dep").hexdigest()
    _wheel(
        tmp_path / "dist",
        "dep-1.0-py3-none-any.whl",
        b"dep",
        sum_line=f"{digest} *dep-1.0-py3-none-any.whl\r\n",
    )
    (tmp_path / "empty").mkdir()
    result = verify(first.parent, tmp_path / "empty")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing-sum", "customer_layer-0.0.0-py3-none-any.whl"),
        ("other-bytes", "customer_layer-0.0.0-py3-none-any.whl"),
        ("orphan-sum", "gone-1.0-py3-none-any.whl.sha256"),
        ("foreign-name", "customer_layer-0.0.0-py3-none-any.whl.sha256"),
    ],
)
def test_each_refusal_names_the_file(tmp_path: Path, case: str, expected: str) -> None:
    """Нет суммы, другие байты, сумма без колеса, сумма о другом имени — код ≠ 0 и имя файла."""
    dist = tmp_path / "dist"
    name = "customer_layer-0.0.0-py3-none-any.whl"
    if case == "missing-sum":
        _wheel(dist, name, b"layer", sum_line=None)
    elif case == "other-bytes":
        _wheel(dist, name, b"layer", sum_line=f"{hashlib.sha256(b'other').hexdigest()}  {name}\n")
    elif case == "orphan-sum":
        _wheel(dist, name, b"layer")
        (dist / "gone-1.0-py3-none-any.whl.sha256").write_text(
            f"{'0' * 64}  gone-1.0-py3-none-any.whl\n"
        )
    else:
        _wheel(
            dist, name, b"layer", sum_line=f"{hashlib.sha256(b'layer').hexdigest()}  dist/{name}\n"
        )
    result = verify(dist)
    output = result.stdout + result.stderr
    assert result.returncode != 0, f"{case}: сверка прошла\n{output}"
    assert expected in output, f"{case}: отказ не называет {expected}\n{output}"


def test_a_missing_directory_is_refused(tmp_path: Path) -> None:
    result = verify(tmp_path / "nowhere")
    assert result.returncode != 0 and "nowhere" in result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Канарейки: каждое правило краснеет на прежней форме и на поломке по одному условию
# ---------------------------------------------------------------------------

#: Манифест шаблона до плана: каталог find-links.
_OLD_TEMPLATE_TAIL: Final = '[tool.uv]\nfind-links = ["wheels"]\n'


def test_the_template_rule_names_find_links_no_index_and_a_missing_source() -> None:
    head = '[project]\nname = "customer-layer"\ndependencies = ["corecrm==0.4.*"]\n'
    (old_a, old_b, old_c) = template_manifest_problems(head + _OLD_TEMPLATE_TAIL)
    assert "find-links" in old_a and "[[tool.uv.index]]" in old_b and "sources" in old_c
    good = (
        head + '[[tool.uv.index]]\nname = "local"\nurl = "wheels"\nformat = "flat"\n'
        'explicit = true\n\n[tool.uv.sources]\ncorecrm = { index = "local" }\n'
    )
    assert template_manifest_problems(good) == []
    (implicit,) = template_manifest_problems(good.replace("explicit = true", "explicit = false"))
    assert "[[tool.uv.index]]" in implicit
    (closed,) = template_manifest_problems(
        good.replace("[tool.uv.sources]", "[tool.uv]\nno-index = true\n\n[tool.uv.sources]")
    )
    assert "no-index" in closed


def test_the_worker_rule_names_find_links_a_foreign_series_and_a_stale_lock(tmp_path: Path) -> None:
    wheels = tmp_path / "wheels"
    good_wheel = _wheel(wheels, "ramcrusher_engine-0.2.0-py3-none-any.whl", b"engine")
    _wheel(wheels, "ramcrusher_engine-0.3.0-py3-none-any.whl", b"engine-0.3")
    digest = hashlib.sha256(b"engine").hexdigest()
    head = '[project]\nname = "w"\ndependencies = ["ramcrusher-engine==0.2.*"]\n'
    source = '[tool.uv.sources]\nramcrusher-engine = { path = "../deploy/wheels/%s" }\n'
    lock = (
        '[[package]]\nname = "ramcrusher-engine"\nversion = "0.2.0"\n'
        'source = { path = "../deploy/wheels/%s" }\n'
        'wheels = [{ filename = "%s", hash = "sha256:%s" }]\n'
    )
    good_lock = lock % (good_wheel.name, good_wheel.name, digest)
    assert worker_manifest_problems(head + source % good_wheel.name, good_lock, wheels) == []

    old = head + '[tool.uv]\nfind-links = ["../deploy/wheels"]\n'
    old_lock = (
        '[[package]]\nname = "ramcrusher-engine"\nversion = "0.2.0"\n'
        'source = { registry = "../deploy/wheels" }\n'
        'wheels = [{ path = "ramcrusher_engine-0.2.0-py3-none-any.whl" }]\n'
    )
    found = worker_manifest_problems(old, old_lock, wheels)
    assert any("find-links" in line for line in found) and any(
        "[tool.uv.sources]" in line for line in found
    ), found

    (series,) = worker_manifest_problems(
        head + source % "ramcrusher_engine-0.3.0-py3-none-any.whl",
        lock.replace("0.2.0", "0.3.0")
        % (
            "ramcrusher_engine-0.3.0-py3-none-any.whl",
            "ramcrusher_engine-0.3.0-py3-none-any.whl",
            hashlib.sha256(b"engine-0.3").hexdigest(),
        ),
        wheels,
    )
    assert "вне серии" in series, series

    stale = worker_manifest_problems(head + source % good_wheel.name, old_lock, wheels)
    assert any("не перелочен" in line for line in stale), stale
    other = worker_manifest_problems(
        head + source % good_wheel.name, lock % (good_wheel.name, good_wheel.name, "0" * 64), wheels
    )
    assert any("hash mismatch" in line for line in other), other


#: Сборочная стадия воркера до плана: колёса прямо из контекста.
_OLD_WORKER: Final = """FROM python:3.13-slim AS build
WORKDIR /app/worker
COPY deploy/wheels /app/deploy/wheels
COPY worker/pyproject.toml worker/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
FROM python:3.13-slim AS runtime
COPY --from=build /app/worker/.venv /app/worker/.venv
"""

_NEW_WORKER: Final = """FROM python:3.13-slim AS wheels
COPY deploy/verify-wheels.sh /usr/local/bin/corecrm-verify-wheels
COPY deploy/wheels/ /app/deploy/wheels/
RUN sh /usr/local/bin/corecrm-verify-wheels /app/deploy/wheels
FROM python:3.13-slim AS build
WORKDIR /app/worker
COPY --from=wheels /app/deploy/wheels /app/deploy/wheels
COPY worker/pyproject.toml worker/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
FROM python:3.13-slim AS runtime
COPY --from=build /app/worker/.venv /app/worker/.venv
"""


def test_the_worker_image_rule_names_each_breakage() -> None:
    assert worker_dockerfile_problems(_NEW_WORKER) == []
    (old,) = worker_dockerfile_problems(_OLD_WORKER)
    assert "verify-wheels.sh" in old, old
    unchecked = _NEW_WORKER.replace(
        "RUN sh /usr/local/bin/corecrm-verify-wheels /app/deploy/wheels\n", ""
    )
    (no_run,) = worker_dockerfile_problems(unchecked)
    assert "не зовёт" in no_run, no_run
    bypass = _NEW_WORKER.replace(
        "COPY --from=wheels /app/deploy/wheels /app/deploy/wheels",
        "COPY deploy/wheels /app/deploy/wheels",
    )
    (both,) = worker_dockerfile_problems(bypass)
    assert "ожидалась одна" in both, both
    late = _NEW_WORKER.replace(
        "COPY --from=wheels /app/deploy/wheels /app/deploy/wheels\n", ""
    ).replace(
        "RUN uv sync --frozen --no-dev --no-install-project\n",
        "RUN uv sync --frozen --no-dev --no-install-project\n"
        "COPY --from=wheels /app/deploy/wheels /app/deploy/wheels\n",
    )
    (after,) = worker_dockerfile_problems(late)
    assert "ПОСЛЕ uv sync" in after, after


_OLD_LAYER: Final = """ARG BASE
FROM ${BASE}
USER root
COPY dist/*.whl /tmp/layer/
RUN pip --python /app/backend/.venv/bin/python install --no-index --find-links /tmp/layer \\
        /tmp/layer/*.whl && pip --python /app/backend/.venv/bin/python check
USER 10001
"""


def test_the_layer_image_rule_names_the_old_form_and_a_late_check() -> None:
    found = layer_dockerfile_wheel_problems(_OLD_LAYER)
    assert any("COPY dist/" in line for line in found) and any(
        "verify-wheels" in line for line in found
    ), found
    new = _OLD_LAYER.replace(
        "COPY dist/*.whl /tmp/layer/\n",
        "COPY verify-wheels.sh /tmp/verify-wheels.sh\nCOPY dist/ /tmp/layer/\n"
        "RUN sh /tmp/verify-wheels.sh /tmp/layer\n",
    )
    assert layer_dockerfile_wheel_problems(new) == []
    late = new.replace("RUN sh /tmp/verify-wheels.sh /tmp/layer\n", "").replace(
        "USER 10001\n", "RUN sh /tmp/verify-wheels.sh /tmp/layer\nUSER 10001\n"
    )
    (after,) = layer_dockerfile_wheel_problems(late)
    assert "не ДО установки" in after, after


def test_the_hash_copy_rule_finds_a_literal(tmp_path: Path) -> None:
    document = tmp_path / "README.md"
    document.write_text(f"| колесо | `{'a' * 64}` |\n", encoding="utf-8")
    assert hash_copies([document], ["a" * 64]) != []
    assert hash_copies([document], ["b" * 64]) == []


def test_the_sum_rule_names_each_breakage(tmp_path: Path) -> None:
    good = tmp_path / "good"
    _wheel(good, "x-1.0-py3-none-any.whl", b"x")
    assert sum_file_problems(good) == []
    bad = tmp_path / "bad"
    _wheel(bad, "a-1.0-py3-none-any.whl", b"a", sum_line=None)
    _wheel(bad, "b-1.0-py3-none-any.whl", b"b", sum_line=f"{'0' * 64}  b-1.0-py3-none-any.whl\n")
    _wheel(
        bad,
        "c-1.0-py3-none-any.whl",
        b"c",
        sum_line=f"{hashlib.sha256(b'c').hexdigest()}  other.whl\n",
    )
    (bad / "d-1.0-py3-none-any.whl.sha256").write_text(f"{'0' * 64}  d-1.0-py3-none-any.whl\n")
    found = sum_file_problems(bad)
    assert len(found) == 4, found
    for name in ("a-1.0", "b-1.0", "c-1.0", "d-1.0"):
        assert any(name in line for line in found), (name, found)


_MANIFEST_133: Final = '[build-system]\nrequires = ["hatchling==1.33.*"]\n'
_HASH: Final = "--hash=sha256:" + "a" * 64


def test_the_build_constraint_rule_names_a_missing_hash_a_foreign_series_and_a_gap() -> None:
    good = f"# шапка\nhatchling==1.33.0 \\\n    {_HASH}\npluggy==1.7.0 \\\n    {_HASH}\n"
    assert build_constraint_problems(good, _MANIFEST_133) == []
    (no_hash,) = build_constraint_problems(
        good.replace(f"pluggy==1.7.0 \\\n    {_HASH}", "pluggy==1.7.0"), _MANIFEST_133
    )
    assert "без --hash" in no_hash, no_hash
    (series,) = build_constraint_problems(
        good.replace("hatchling==1.33.0", "hatchling==1.34.0"), _MANIFEST_133
    )
    assert "вне серии" in series, series
    (gap,) = build_constraint_problems(f"pluggy==1.7.0 {_HASH}\n", _MANIFEST_133)
    assert "в ограничениях его нет" in gap, gap
    (ranged,) = build_constraint_problems(
        good.replace("pluggy==1.7.0", "pluggy>=1.7"), _MANIFEST_133
    )
    assert "не в форме" in ranged, ranged


#: Стадия build до плана: ``uv build`` без ограничений.
_OLD_BACKEND: Final = """FROM python:3.13-slim AS build
COPY backend/README.md backend/alembic.ini ./
RUN uv build --wheel --out-dir /tmp/dist && uv pip install --no-deps /tmp/dist/corecrm-*.whl
FROM python:3.13-slim AS runtime
"""


def test_the_backend_build_rule_names_the_old_form_and_a_late_copy() -> None:
    old = backend_build_problems(_OLD_BACKEND)
    assert len(old) == 3, old
    assert all(any(flag in line for line in old) for flag in BUILD_FLAGS), old
    new = _OLD_BACKEND.replace(
        "backend/alembic.ini ./", "backend/alembic.ini backend/build-constraints.txt ./"
    ).replace("uv build --wheel", "uv build --wheel " + " ".join(BUILD_FLAGS))
    assert backend_build_problems(new) == []
    late = new.replace(" backend/build-constraints.txt ./", " ./").replace(
        "FROM python:3.13-slim AS runtime",
        "COPY backend/build-constraints.txt ./\nFROM python:3.13-slim AS runtime",
    )
    (after,) = backend_build_problems(late)
    assert "ПОСЛЕ uv build" in after, after
