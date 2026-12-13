"""Критерий 22 § Phase 12.1 (`D-12-11`, `IN-D03`): рантайм не владеет кодом, который исполняет.

Решение владельца 2026-11-09: образ бэкенда оставляет ``site-packages`` за ``root`` и только на
чтение; пользователь рантайма (uid образа, ``useradd --uid`` в ``deploy/Dockerfile.backend``)
пишет лишь в ``HOME``, ``/tmp`` и точки монтирования томов. До правки runtime-стадия делала
``chown -R corecrm:corecrm /app``, и процесс ``api`` мог переписать колесо, которое пиннит слой
заказчика: исполняемый код расходился с артефактом поставки без следа (`D-12-11`).

Свойство проверяется у ФАЙЛОВ и у КАТАЛОГОВ (`IN-D03` ревью фазы 12): переименование внутри
записываемого родителя права на запись в сам переносимый каталог не требует, поэтому
``site-packages`` за uid 10001 при ``root``-файлах слоя всё равно отдавал процессу подмену
``customer_layer/`` и его ``entry_points.txt``. Узел смотрит каждый каталог пути импорта
(``sys.path``, пустой элемент — рабочий каталог) И каждого его предка и пробует подмену двумя
путями: СОЗДАТЬ ``.pth`` в ``site-packages`` (исполняется при каждом старте python — подменяет
любой пакет, не трогая его файлов) и переименовать каталоги пакетов. Замер плана ``12.1-05``:
переименование каталога из нижнего слоя образа overlayfs отвечает ``EXDEV`` даже root'у, и ``mv``
тогда копирует и удаляет — поэтому буквальный ``mv customer_layer x`` из `IN-D03` зависит от
драйвера хранилища, а создание ``.pth`` — нет.

Узел ``slow``: собирает ``deploy/Dockerfile.backend --target runtime`` своим тегом
(:data:`GATE_TAG`) и смотрит изнутри образа одноразовым контейнером ``--entrypoint sh`` с
однострочным ASCII-сценарием (:data:`SCENARIO`; форма ``give_to_image_user`` из ``bin/corecrm``:
кириллица в аргументе docker на Windows доезжает перекодированной). Вывод — пары
``ключ=значение``, разбор и правило — в Python (:func:`ownership_problems`).

Пробы срывом — в самом модуле, над образом гейта:

* ``chown -R`` пользователю образа обратно → узел красен (владельцы, запись, переименование);
* ``chown`` одного каталога ``site-packages`` при ``root``-файлах (форма `IN-D03`) → узел красен
  строкой каталога и переименованием, хотя каждый файл по-прежнему не на запись.

Образ слоя по шаблону (``customer-layer-template/Dockerfile`` над образом гейта, колесо слоя —
самодельное) обязан унаследовать то же свойство: ``customer_layer/`` и каталог над ним за ``root``.

Все образы модуля — свои теги, ``finally`` удаляет их; теги ``:local`` узел не трогает
(`D-12-35`). После модуля — ``docker builder prune -af`` (правило машины, не узла). Нет Docker —
пропуск строкой причины.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_local_wheels import TEMPLATE_DOCKERFILE, TEMPLATE_VERIFY_SCRIPT
from tests.integration.test_local_name_never_from_index import SERIES, make_wheel

pytestmark = pytest.mark.slow

# backend/tests/integration/test_image_code_ownership.py -> корень репозитория
REPO: Final = Path(__file__).resolve().parents[3]
BACKEND_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.backend"
WORKER_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.worker"

#: Образ воркера, который меряет ``manual``-узел (`D-12.1-11`, план ``12.1-21``): по умолчанию
#: тот, что поднимает compose; окно ``12.1-30`` пересобирает его из дерева и зовёт узел.
WORKER_IMAGE: Final = "corecrm-worker:local"
WORKER_IMAGE_ENV: Final = "CORECRM_OWNERSHIP_WORKER_IMAGE"

#: Образ гейта и образы проб — свой репозиторий, не ``:local``.
REPOSITORY: Final = "corecrm-gate-ownership"
GATE_TAG: Final = f"{REPOSITORY}:12.1-05"

#: Пользователь образа — число из строки ``useradd`` Dockerfile, а не память о нём.
IMAGE_UID: Final = re.compile(r"useradd\b[^\n]*--uid\s+(\d+)")

#: Колесо слоя пробы: пакет ``customer_layer`` под пином серии скелета.
LAYER_WHEEL_NAME: Final = "customer-layer"
LAYER_PACKAGE: Final = "customer_layer"

#: Файл, который сценарий пробует СОЗДАТЬ в ``site-packages``. ``.pth`` там исполняется при
#: каждом старте интерпретатора (строка ``import …``) и может поставить свой каталог впереди
#: ``site-packages`` — то есть подменить любой пакет, в том числе ``customer_layer``, не трогая
#: ни одного его файла. Это путь `IN-D03`, не зависящий от драйвера хранилища: переименование
#: каталога из нижнего слоя образа overlayfs отвергает ``EXDEV`` (замер плана ``12.1-05``), и
#: ``mv`` тогда копирует и удаляет — удалить файлы root он не может.
PTH_PROBE: Final = "zz-ownership-gate-probe.pth"

BUILD_TIMEOUT_SECONDS: Final = 1200
RUN_TIMEOUT_SECONDS: Final = 180

#: Python сценария: ``site-packages`` venv образа.
_SITE_PY: Final = 'import sysconfig; print(sysconfig.get_paths()["purelib"])'

#: Python сценария: каждый каталог пути импорта (пустой элемент — рабочий каталог) и все его
#: предки до ``/`` — переименование любого из них подменяет всё, что под ним.
_DIRS_PY: Final = (
    "import os, sys, pathlib; "
    "here = [pathlib.Path(os.path.abspath(q or os.curdir)) for q in sys.path]; "
    "print(*sorted({str(a) for p in here for a in (p, *p.parents)}))"
)


def _stat(variable: str) -> str:
    """``<uid>:<gid>:<режим> <w|r>`` пути из переменной сценария — от лица пользователя образа."""
    return f'$(stat -c %u:%g:%a "${variable}") $(test -w "${variable}" && echo w || echo r)'


def scenario(packages: str, probe: str, renames: str) -> str:
    """Сценарий — ОДНА строка ASCII; исполняется пользователем образа (``USER`` Dockerfile).

    ``packages`` — пути (слова ``sh``) каталогов кода, чьи владельцы печатаются; ``probe`` —
    файл кода, который не должен быть на запись; ``renames`` — каталоги, которые сценарий
    пробует переименовать. Переименования — последними: до них всё измерено на нетронутом
    образе.
    """
    return "; ".join(
        (
            "set -u",
            f"SP=$(python -c '{_SITE_PY}')",
            'echo "uid=$(id -u)"',
            'echo "user=$(id -un)"',
            'echo "home=$HOME"',
            'echo "cwd=$(pwd)"',
            'echo "sp=$SP"',
            f"for p in $(python -c '{_DIRS_PY}'); do if [ -e \"$p\" ]; "
            f'then echo "dir=$p {_stat("p")}"; else echo "dir=$p absent"; fi; done',
            f'for d in {packages}; do if [ -e "$d" ]; then echo "pkg=$d {_stat("d")}"; fi; done',
            'echo "foreign=$(find /app ! -user 0 -o ! -group 0 | wc -l)"',
            'echo "writable=$(find /app -writable | wc -l)"',
            'echo "loose=$(find /app ! -type l -perm /022 | wc -l)"',
            f'for t in {probe} "$SP" "$HOME" /tmp "$(pwd)"; '
            'do echo "w=$t $(test -w "$t" && echo yes || echo no)"; done',
            f'if touch "$SP/{PTH_PROBE}" 2>/dev/null; then echo "create=yes"; '
            'else echo "create=no"; fi',
            f'for d in {renames}; do if [ -e "$d" ]; then '
            'if mv "$d" "$d.moved" 2>/dev/null; then echo "rename=$d yes"; '
            'else echo "rename=$d no"; fi; fi; done',
        )
    )


#: Сценарий образа бэкенда (и образа слоя над ним).
SCENARIO: Final = scenario(
    packages=f'"$SP"/corecrm* "$SP"/{LAYER_PACKAGE}*',
    probe='"$SP/corecrm/__init__.py"',
    renames=f'"$SP/corecrm" "$SP/{LAYER_PACKAGE}"',
)

#: Код образа воркера: движок и llama.cpp в ``site-packages``, собственный пакет — в ``src/``
#: редактируемой установки (элемент пути импорта, ``_editable_impl_corecrm_worker.pth``).
WORKER_SOURCE: Final = "/app/worker/src/corecrm_worker"

#: Сценарий образа воркера (`D-12.1-11`).
WORKER_SCENARIO: Final = scenario(
    packages=f'"$SP"/ramcrusher* "$SP"/llama_cpp* {WORKER_SOURCE}*',
    probe=f"{WORKER_SOURCE}/__init__.py",
    renames=f'"$SP/ramcrusher" "$SP/llama_cpp" {WORKER_SOURCE}',
)


@dataclass(frozen=True)
class Code:
    """Чем код образа узнаётся в отчёте: обязательные пакеты, файл-проба, переименования.

    Пути — шаблоны с ``{site}`` (``site-packages`` образа).
    """

    required: tuple[str, ...]
    probe: str
    renamed: tuple[str, ...]


BACKEND_CODE: Final = Code(("corecrm",), "{site}/corecrm/__init__.py", ("{site}/corecrm",))
WORKER_CODE: Final = Code(
    ("ramcrusher", "llama_cpp", "corecrm_worker"),
    f"{WORKER_SOURCE}/__init__.py",
    ("{site}/ramcrusher", "{site}/llama_cpp", WORKER_SOURCE),
)


@dataclass(frozen=True)
class Entry:
    """Путь, его ``uid:gid:режим`` и запись от лица пользователя образа (``None`` — пути нет)."""

    path: str
    owner: str | None
    writable: bool


@dataclass
class Report:
    """Разобранный вывод :data:`SCENARIO`."""

    values: dict[str, str] = field(default_factory=dict)
    dirs: list[Entry] = field(default_factory=list)
    packages: list[Entry] = field(default_factory=list)
    write: dict[str, bool] = field(default_factory=dict)
    renamed: dict[str, bool] = field(default_factory=dict)


def _entry(value: str) -> Entry:
    path, _, rest = value.partition(" ")
    if rest == "absent":
        return Entry(path, None, writable=False)
    owner, _, mode = rest.partition(" ")
    return Entry(path, owner, writable=mode == "w")


def parse_report(text: str) -> Report:
    """Строки ``ключ=значение``; посторонние строки (предупреждения оболочки) пропускаются."""
    report = Report()
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep:
            continue
        if key == "dir":
            report.dirs.append(_entry(value))
        elif key == "pkg":
            report.packages.append(_entry(value))
        elif key in {"w", "rename"}:
            path, _, answer = value.rpartition(" ")
            (report.write if key == "w" else report.renamed)[path] = answer == "yes"
        else:
            report.values[key] = value
    return report


def image_uid(dockerfile: Path = BACKEND_DOCKERFILE) -> str:
    found = IMAGE_UID.search(dockerfile.read_text("utf-8"))
    assert found is not None, f"{dockerfile.name} не заводит пользователя useradd --uid"
    return found.group(1)


def ownership_problems(
    report: Report, *, uid: str, layer: bool = False, code: Code = BACKEND_CODE
) -> list[str]:
    """Чем образ отступает от «код за root, процесс пишет только в HOME и /tmp» (пусто — ничем).

    ``layer`` — образ слоя: тогда ``customer_layer/`` обязан быть в ``site-packages`` (иначе
    измерен не тот образ) и подчиняется тому же правилу. ``code`` — чем узнаётся код образа
    (:data:`BACKEND_CODE` либо :data:`WORKER_CODE`).
    """
    values = report.values
    problems: list[str] = []
    if values.get("uid") != uid or uid == "0":
        return [f"сценарий исполнен uid {values.get('uid')!r}, а не пользователем образа {uid}"]
    site = values.get("sp", "")
    if not site.startswith("/app/"):
        return [f"site-packages {site!r} не под /app — сценарий измерил не venv образа"]
    if not any(entry.path == site for entry in report.dirs):
        return [f"site-packages {site} не на пути импорта — сценарий измерил не тот python"]
    for key in ("foreign", "writable", "loose"):
        if values.get(key) != "0":
            what = {
                "foreign": "под /app не за 0:0",
                "writable": f"под /app доступно на запись uid {uid}",
                "loose": "под /app с правом записи группы или прочих",
            }[key]
            problems.append(f"{what}: {values.get(key)!r} (ожидалось 0)")
    for entry in report.dirs + report.packages:
        if entry.owner is None:
            continue
        if not entry.owner.startswith("0:0:") or entry.writable:
            problems.append(
                f"{entry.path}: {entry.owner}, {'на запись' if entry.writable else 'на чтение'}"
                " — каталог пути импорта (или его предок) не за root или доступен процессу:"
                " переименование внутри него подменяет код (IN-D03)"
            )
    names = {Path(entry.path).name for entry in report.packages}
    problems += [
        f"среди пакетов образа нет {name}: {sorted(names)}"
        for name in code.required
        if name not in names
    ]
    if layer and LAYER_PACKAGE not in names:
        problems.append(f"в site-packages образа слоя нет {LAYER_PACKAGE}: {sorted(names)}")
    expected = {
        code.probe.format(site=site): False,
        site: False,
        values.get("cwd", "?"): False,
        values.get("home", "?"): True,
        "/tmp": True,
    }
    for path, wanted in expected.items():
        got = report.write.get(path)
        if got is not wanted:
            problems.append(
                f"test -w {path}: {'да' if got else 'нет' if got is False else 'не измерено'},"
                f" ожидалось {'да' if wanted else 'нет'}"
            )
    created = values.get("create")
    if created != "no":
        problems.append(
            f"uid {uid} создаёт файлы в {site} (create={created!r}): .pth там исполняется при"
            " каждом старте python и подменяет любой пакет (IN-D03)"
        )
    for path, moved in sorted(report.renamed.items()):
        if moved:
            problems.append(f"uid {uid} переименовал {path} — подмена пакета каталогом (IN-D03)")
    wanted_renames = {path.format(site=site) for path in code.renamed} | (
        {f"{site}/{LAYER_PACKAGE}"} if layer else set()
    )
    missing = wanted_renames - set(report.renamed)
    if missing:
        problems.append(f"проба переименования не исполнена для {sorted(missing)}")
    return problems


# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------


def _run(argv: list[str], *, timeout: int, cwd: Path = REPO) -> subprocess.CompletedProcess[str]:
    # Аргументы — константы модуля, пути дерева и tmp, а не внешний ввод.
    return subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker не найден в PATH — собирать нечем (состояние машины)"
    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"демон Docker не отвечает: {exc}"
    if info.returncode != 0:
        return (
            "демон Docker не запущен — это состояние машины, а не дефект сборки. "
            f"Ответ docker info: {info.stderr.strip() or info.stdout.strip()}"
        )
    return None


def _tail(result: subprocess.CompletedProcess[str], lines: int = 20) -> str:
    return "\n".join((result.stdout + result.stderr).strip().splitlines()[-lines:])


@pytest.fixture(scope="module")
def built() -> Iterator[list[str]]:
    """Теги модуля; в ``finally`` удаляются все, включая теги упавших сборок."""
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    tags: list[str] = []
    try:
        yield tags
    finally:
        for tag in reversed(list(dict.fromkeys(tags))):
            _run(["docker", "image", "rm", "--force", tag], timeout=RUN_TIMEOUT_SECONDS)


def _build(
    context: Path, tag: str, built: list[str], *options: str, dockerfile: Path
) -> subprocess.CompletedProcess[str]:
    built.append(tag)
    return _run(
        [
            "docker",
            "build",
            "--progress=plain",
            *options,
            "-f",
            str(dockerfile),
            "-t",
            tag,
            str(context),
        ],
        timeout=BUILD_TIMEOUT_SECONDS,
    )


@pytest.fixture(scope="module")
def gate(built: list[str]) -> str:
    """Образ бэкенда, собранный из дерева ``--target runtime`` под тегом гейта."""
    result = _build(REPO, GATE_TAG, built, "--target", "runtime", dockerfile=BACKEND_DOCKERFILE)
    assert result.returncode == 0, f"сборка runtime: код {result.returncode}\n{_tail(result)}"
    return GATE_TAG


def measure(image: str, script: str = SCENARIO) -> tuple[Report, str]:
    """Сценарий в одноразовом контейнере образа — от лица его пользователя."""
    result = _run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c", script],
        timeout=RUN_TIMEOUT_SECONDS,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"сценарий в {image}: код {result.returncode}\n{output}"
    return parse_report(result.stdout), output


def _probe(tag: str, built: list[str], tmp_path: Path, *instructions: str) -> str:
    """Образ пробы ``FROM`` гейта: ``USER root``, инструкции, обратно к пользователю образа."""
    context = tmp_path / tag.rsplit(":", maxsplit=1)[-1]
    context.mkdir()
    lines = [f"FROM {GATE_TAG}", "USER root", *instructions, f"USER {image_uid()}"]
    (context / "Dockerfile").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    result = _build(context, tag, built, dockerfile=context / "Dockerfile")
    assert result.returncode == 0, f"сборка пробы {tag}: код {result.returncode}\n{_tail(result)}"
    return tag


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


def test_the_runtime_user_owns_no_code_in_the_backend_image(gate: str) -> None:
    """Под ``/app`` всё за ``0:0`` и не на запись; каталоги пути импорта и предки — тоже;
    ``HOME`` и ``/tmp`` — на запись; переименовать ``corecrm`` нельзя."""
    report, output = measure(gate)
    problems = ownership_problems(report, uid=image_uid())
    assert problems == [], (
        "пользователь рантайма владеет кодом, который исполняет (D-12-11, критерий 22):\n  - "
        + "\n  - ".join(problems)
        + f"\n--- вывод сценария ---\n{output}"
    )


def test_the_image_starts_its_default_command_with_code_it_cannot_write(gate: str) -> None:
    """Старт умолчания образа (``corecrm version`` через entrypoint) не пишет под ``/app``."""
    result = _run(["docker", "run", "--rm", gate], timeout=RUN_TIMEOUT_SECONDS)
    assert result.returncode == 0, f"corecrm version: код {result.returncode}\n{_tail(result)}"
    # Строка версии — запись журнала (``"event": "version"``), и журнал идёт в stderr.
    assert '"app_version"' in result.stdout + result.stderr, _tail(result)


def _layer_context(root: Path) -> Path:
    """Каталог слоя по шаблону: ``Dockerfile`` и сверка, ``dist/`` с колесом слоя и суммой."""
    root.mkdir(parents=True)
    shutil.copyfile(TEMPLATE_DOCKERFILE, root / "Dockerfile")
    shutil.copyfile(TEMPLATE_VERIFY_SCRIPT, root / TEMPLATE_VERIFY_SCRIPT.name)
    wheel = make_wheel(
        root / "dist", LAYER_WHEEL_NAME, "0.0.0", "layer", requires=(f"corecrm=={SERIES}.*",)
    )
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    (root / "dist" / f"{wheel.name}.sha256").write_text(
        f"{digest}  {wheel.name}\n", encoding="utf-8", newline="\n"
    )
    return root


def test_a_layer_image_built_by_the_template_keeps_the_property(
    gate: str, built: list[str], tmp_path: Path
) -> None:
    """Образ слоя ``FROM`` гейта по шаблону: ``customer_layer/`` и ``site-packages`` — за root."""
    context = _layer_context(tmp_path / "layer")
    tag = f"{REPOSITORY}:12.1-05-layer"
    result = _build(
        context, tag, built, "--build-arg", f"BASE={gate}", dockerfile=context / "Dockerfile"
    )
    assert result.returncode == 0, f"образ слоя: код {result.returncode}\n{_tail(result)}"
    report, output = measure(tag)
    problems = ownership_problems(report, uid=image_uid(), layer=True)
    assert problems == [], (
        "образ слоя не наследует «код за root»:\n  - "
        + "\n  - ".join(problems)
        + f"\n--- вывод сценария ---\n{output}"
    )


def test_probe_chown_back_to_the_image_user_turns_the_gate_red(
    gate: str, built: list[str], tmp_path: Path
) -> None:
    """Проба: ``chown -R`` пользователю образа обратно — узел красен владельцами, записью и
    переименованием."""
    probe = _probe(
        f"{REPOSITORY}:12.1-05-probe-chown",
        built,
        tmp_path,
        f"RUN chown -R {image_uid()} /app",
    )
    report, output = measure(probe)
    problems = ownership_problems(report, uid=image_uid())
    joined = "\n".join(problems)
    assert "не за 0:0" in joined and "на запись uid" in joined, f"{problems}\n{output}"
    assert "переименовал" in joined, f"проба chown -R не дала переименования:\n{joined}"


def test_probe_a_writable_site_packages_directory_alone_turns_the_gate_red(
    gate: str, built: list[str], tmp_path: Path
) -> None:
    """Проба `IN-D03`: файлы за root, но каталог ``site-packages`` — пользователю образа.

    Узел, проверяющий только файлы, был бы зелен: ``corecrm/__init__.py`` по-прежнему не на
    запись. Красят его строка каталога и созданный в ``site-packages`` ``.pth``. Переименование
    ``corecrm/`` здесь не утверждается: каталог из нижнего слоя overlayfs отвечает ``EXDEV``, а
    файлы root ``mv`` удалить не может — исход зависит от драйвера, ``.pth`` — нет.
    """
    report, _ = measure(gate)
    site = report.values["sp"]
    probe = _probe(
        f"{REPOSITORY}:12.1-05-probe-dir", built, tmp_path, f"RUN chown {image_uid()} {site}"
    )
    report, output = measure(probe)
    problems = ownership_problems(report, uid=image_uid())
    assert report.write.get(f"{site}/corecrm/__init__.py") is False, output
    assert report.values.get("foreign") == "1", f"проба тронула не один каталог:\n{output}"
    assert any(problem.startswith(f"{site}: ") for problem in problems), problems
    assert report.values.get("create") == "yes", f"проба не создала .pth:\n{output}"


# ---------------------------------------------------------------------------
# Образ воркера (`D-12.1-11`) — ``manual``: собранный образ меряет окно 12.1-30
# ---------------------------------------------------------------------------


@pytest.mark.manual
def test_the_runtime_user_owns_no_code_in_the_worker_image() -> None:
    """Образ воркера: код за root и не на запись uid 10002 — движок (``ramcrusher``),
    ``llama_cpp``, ``src/`` редактируемой установки, каталоги пути импорта и их предки; ``.pth``
    в ``site-packages`` не создаётся; ``HOME`` и ``/tmp`` — на запись.

    Критерий 22 распространён на образ воркера поправкой координатора (`D-12.1-11`). ``manual``:
    образ воркера собирается ПОЛНОЙ сборкой (компиляция llama.cpp) — вне автономных полос, в
    окне ``12.1-30``. Узел ничего не собирает: он меряет образ, который поднимает compose
    (:data:`WORKER_IMAGE`), либо образ, названный переменной :data:`WORKER_IMAGE_ENV`. Красный
    первым — на ``corecrm-worker:local`` ``761fe1f7add3`` (дерево ``0a2cf8dd``, до плана).
    """
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    image = os.environ.get(WORKER_IMAGE_ENV, WORKER_IMAGE)
    found = _run(
        ["docker", "image", "inspect", "-f", "{{.Id}}", image], timeout=RUN_TIMEOUT_SECONDS
    )
    assert found.returncode == 0, (
        f"образа воркера {image} нет — собрать: docker compose build worker\n{_tail(found)}"
    )
    report, output = measure(image, WORKER_SCENARIO)
    problems = ownership_problems(report, uid=image_uid(WORKER_DOCKERFILE), code=WORKER_CODE)
    assert problems == [], (
        f"пользователь рантайма воркера владеет кодом, который исполняет (D-12.1-11), образ "
        f"{image} {found.stdout.strip()[:19]}:\n  - "
        + "\n  - ".join(problems)
        + f"\n--- вывод сценария ---\n{output}"
    )


# ---------------------------------------------------------------------------
# Канарейка разбора — без Docker
# ---------------------------------------------------------------------------

_CLEAN_WORKER_REPORT: Final = """\
uid=10002
user=corecrm-worker
home=/home/corecrm-worker
cwd=/app/worker
sp=/app/worker/.venv/lib/python3.13/site-packages
dir=/ 0:0:755 r
dir=/app 0:0:755 r
dir=/app/worker 0:0:755 r
dir=/app/worker/.venv/lib/python3.13/site-packages 0:0:755 r
dir=/app/worker/src 0:0:755 r
pkg=/app/worker/.venv/lib/python3.13/site-packages/ramcrusher 0:0:755 r
pkg=/app/worker/.venv/lib/python3.13/site-packages/llama_cpp 0:0:755 r
pkg=/app/worker/src/corecrm_worker 0:0:755 r
foreign=0
writable=0
loose=0
w=/app/worker/src/corecrm_worker/__init__.py no
w=/app/worker/.venv/lib/python3.13/site-packages no
w=/home/corecrm-worker yes
w=/tmp yes
w=/app/worker no
create=no
rename=/app/worker/.venv/lib/python3.13/site-packages/ramcrusher no
rename=/app/worker/.venv/lib/python3.13/site-packages/llama_cpp no
rename=/app/worker/src/corecrm_worker no
"""


def test_the_worker_rule_reads_a_clean_report_and_names_each_breach() -> None:
    """Канарейка правила воркера: чистый отчёт — ни одного отказа; каждая порча — свой."""
    assert (
        ownership_problems(parse_report(_CLEAN_WORKER_REPORT), uid="10002", code=WORKER_CODE) == []
    )
    breaches = {
        "dir=/app/worker/src 0:0:755 r": "dir=/app/worker/src 10002:999:755 w",
        "w=/app/worker/src/corecrm_worker/__init__.py no": (
            "w=/app/worker/src/corecrm_worker/__init__.py yes"
        ),
        "pkg=/app/worker/src/corecrm_worker 0:0:755 r\n": "",
        "rename=/app/worker/src/corecrm_worker no": "rename=/app/worker/src/corecrm_worker yes",
        "rename=/app/worker/src/corecrm_worker no\n": "",
        "foreign=0": "foreign=4579",
        "create=no": "create=yes",
    }
    for clean, broken in breaches.items():
        assert clean in _CLEAN_WORKER_REPORT, clean
        problems = ownership_problems(
            parse_report(_CLEAN_WORKER_REPORT.replace(clean, broken)), uid="10002", code=WORKER_CODE
        )
        assert problems, f"порча «{clean}» → «{broken}» не дала отказа"
    backend_rule = ownership_problems(parse_report(_CLEAN_WORKER_REPORT), uid="10002")
    assert any("corecrm" in problem for problem in backend_rule), backend_rule


_CLEAN_REPORT: Final = """\
uid=10001
user=corecrm
home=/home/corecrm
cwd=/app/backend
sp=/app/backend/.venv/lib/python3.13/site-packages
dir=/ 0:0:755 r
dir=/app 0:0:755 r
dir=/app/backend 0:0:755 r
dir=/app/backend/.venv/lib/python3.13/site-packages 0:0:755 r
dir=/usr/local/lib/python313.zip absent
pkg=/app/backend/.venv/lib/python3.13/site-packages/corecrm 0:0:755 r
foreign=0
writable=0
loose=0
w=/app/backend/.venv/lib/python3.13/site-packages/corecrm/__init__.py no
w=/app/backend/.venv/lib/python3.13/site-packages no
w=/home/corecrm yes
w=/tmp yes
w=/app/backend no
create=no
rename=/app/backend/.venv/lib/python3.13/site-packages/corecrm no
"""


def test_the_rule_reads_a_clean_report_and_names_each_breach() -> None:
    """Чистый отчёт — ни одного отказа; каждая порча — свой отказ. Без неё зелёный узел мог бы
    значить «разбор ничего не нашёл»."""
    assert ownership_problems(parse_report(_CLEAN_REPORT), uid="10001") == []
    site = "/app/backend/.venv/lib/python3.13/site-packages"
    breaches = {
        "uid=10001": "uid=0",
        f"dir={site} 0:0:755 r": f"dir={site} 10001:10001:755 w",
        "writable=0": "writable=7",
        "w=/home/corecrm yes": "w=/home/corecrm no",
        "w=/app/backend no": "w=/app/backend yes",
        f"rename={site}/corecrm no": f"rename={site}/corecrm yes",
        f"pkg={site}/corecrm 0:0:755 r\n": "",
        "create=no": "create=yes",
        "create=no\n": "",
    }
    for clean, broken in breaches.items():
        assert clean in _CLEAN_REPORT, clean
        problems = ownership_problems(
            parse_report(_CLEAN_REPORT.replace(clean, broken)), uid="10001"
        )
        assert problems, f"порча «{clean}» → «{broken}» не дала отказа"
    layer = ownership_problems(parse_report(_CLEAN_REPORT), uid="10001", layer=True)
    assert any(LAYER_PACKAGE in problem for problem in layer), layer
