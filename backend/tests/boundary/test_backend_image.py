"""``CR-D01`` (ревью фазы 12, область D): образ слоя заказчика доезжает до контура ОДНОЙ настройкой.

До правки у поставки не было пути, по которому образ слоя попадал бы в контур. Каждый
сервис бэкенда был пришит к ``corecrm-backend:local`` секцией ``build:``, а ``bin/corecrm
up`` собирал ``migrate`` и звал ``up --build``, то есть пересобирал скелет и
перетегивал ``corecrm-backend:local``. Приёмка ``12-20`` завела слой единственным
способом, который работал: перетегом руками. Следующий ``up`` молча снимал его, и
контур оставался без инструментов слоя и без канонизатора, не сказав ни слова.

**Правило поставки после правки:**

1. ``CORECRM_BACKEND_IMAGE`` в ``.env`` выбирает образ, на котором идёт КАЖДЫЙ процесс
   бэкенда (все сервисы, зовущие ``corecrm``). Умолчание — ``corecrm-backend:local``,
   то есть прежнее поведение.
2. Сборку ``deploy/Dockerfile.backend`` объявляет ровно один сервис — ``skeleton``, под
   профилем ``build``. Его тег — литерал ``corecrm-backend:local``. Compose тегирует
   результат ``build:`` значением ``image:`` сервиса, поэтому у сервисов процессов
   секции ``build:`` нет вовсе: настроенный образ слоя только упоминается и никогда не
   собирается.
3. ``pull_policy: never`` у процессов: опечатка в имени образа слоя — отказ ``up``, а
   не скачивание одноимённого образа из публичного реестра в контур с секретами базы.
4. Обёртка собирает только ``skeleton`` и не перетегивает ничего. Слой, перетегнутый
   руками под ``corecrm-backend:local`` (форма ``12-20``), ``up`` и ``dev`` отвергают
   до сборки по метке образа слоя, иначе сборка скелета снова его перезаписала бы.

Узлы ``docker compose config`` нужны затем, что интерполяцию, якоря YAML и профили
понимает только сам compose. Без docker CLI они пропускаются с названной причиной;
текстовые узлы рядом держат то же правило без Docker. Узлы обёртки исполняют её копию
во временном каталоге установки с подменённым ``docker`` и ничего не запускают.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

import pytest

from tests.boundary.test_background_passes_run import delivery
from tests.boundary.test_delivery_contract import (
    COMPOSE,
    ENV_EXAMPLE,
    REPO_ROOT,
    declared_services,
    service_block,
    without_comments,
)
from tests.boundary.test_tessdata_source import stages

#: Настройка поставки — одна, в ``.env``.
SETTING: Final = "CORECRM_BACKEND_IMAGE"

#: Тег скелета: его производит единственная сборка бэкенда, и он же — умолчание настройки.
SKELETON_TAG: Final = "corecrm-backend:local"

#: Сервис, единственный объявляющий сборку ``deploy/Dockerfile.backend``.
SKELETON_SERVICE: Final = "skeleton"

#: Профиль, под которым он стоит: ``up`` без профиля его не поднимает.
BUILD_PROFILE: Final = "build"

BACKEND_DOCKERFILE: Final = "deploy/Dockerfile.backend"

#: Имя образа слоя в узлах. Нейтральное: имени заказчика в скелете быть не может.
LAYER_PROBE: Final = "layer-probe:1"

#: Метка образа слоя (``customer-layer-template/Dockerfile``): по ней обёртка узнаёт слой,
#: перетегнутый под тег скелета.
LAYER_LABEL: Final = "org.corecrm.customer-layer"

DEV_OVERLAY: Final = REPO_ROOT / "compose.dev.yaml"
WRAPPER: Final = REPO_ROOT / "bin" / "corecrm"
RUNBOOK: Final = REPO_ROOT / "docs" / "RUNBOOK.md"
TEMPLATE_README: Final = REPO_ROOT / "customer-layer-template" / "README.md"
LLAMA_DOCKERFILE: Final = REPO_ROOT / "deploy" / "Dockerfile.llama"

#: Раздел RUNBOOK о слое в контуре и раздел обновления.
LAYER_SECTION: Final = "## Слой заказчика в контуре"
UPGRADE_SECTION: Final = "## Обновление версии и откат"
UPGRADE_PROCEDURE: Final = "### Процедура обновления"
LAYER_PROCEDURE: Final = "### Процедура"

#: Прежняя команда сборки скелета. После правки у ``migrate`` нет ``build:``, и эта
#: команда не собирает НИЧЕГО и молчит: документ, который её называет, ведёт в пустоту.
RETIRED_BUILD: Final = "docker compose build migrate"

TIMEOUT_SECONDS: Final = 120


# ---------------------------------------------------------------------------
# Перепись: процессы бэкенда — все сервисы, зовущие corecrm, кроме сборочной цели
# ---------------------------------------------------------------------------


def backend_processes() -> list[str]:
    """Сервисы, исполняющие продукт: зовут ``corecrm``. Сборочная цель скелета — не процесс."""
    found = sorted(
        name
        for name, command in delivery().items()
        if command is not None and name != SKELETON_SERVICE
    )
    assert {"migrate", "api", "agent", "ingest", "relay", "sweep"} <= set(found), (
        f"перепись процессов бэкенда не видит известных имён: {found}"
    )
    return found


def _block(text: str, service: str) -> list[str]:
    return [line.strip() for line in without_comments(service_block(text, service))]


def test_only_the_skeleton_service_builds_the_backend_dockerfile() -> None:
    """Сборку ``deploy/Dockerfile.backend`` объявляет один сервис: под профилем, с литералом."""
    text = COMPOSE.read_text("utf-8")
    builders = [
        name
        for name in declared_services(text)
        if any(BACKEND_DOCKERFILE in line for line in _block(text, name))
    ]
    assert builders == [SKELETON_SERVICE], (
        f"сборку {BACKEND_DOCKERFILE} объявляют {builders}, а не ровно [{SKELETON_SERVICE!r}]: "
        "compose тегирует результат build: значением image: сервиса, и сервис процесса со "
        "сборкой пересобрал бы скелет поверх образа слоя"
    )
    block = _block(text, SKELETON_SERVICE)
    assert f"image: {SKELETON_TAG}" in block, block
    assert f'profiles: ["{BUILD_PROFILE}"]' in block, (
        f"сборочная цель без профиля {BUILD_PROFILE!r}: `up` поднимал бы её как процесс"
    )


def test_no_backend_process_declares_a_build_and_each_refuses_to_pull() -> None:
    """У процесса бэкенда нет ``build:``, ``image:`` — настройка, образ из реестра не тянется."""
    text = COMPOSE.read_text("utf-8")
    wrong: list[str] = []
    for service in backend_processes():
        block = _block(text, service)
        if any(line.startswith("build:") for line in block):
            wrong.append(f"{service}: секция build:")
        images = [line for line in block if line.startswith("image:")]
        if images != ["image: *backend-image"]:
            wrong.append(f"{service}: {images} вместо image: *backend-image")
        if "pull_policy: never" not in block:
            wrong.append(f"{service}: нет pull_policy: never")
    assert not wrong, "процессы бэкенда не на настройке поставки:\n  " + "\n  ".join(wrong)
    anchor = [
        line for line in without_comments(text.splitlines()) if line.startswith("x-backend-image:")
    ]
    assert anchor == [f'x-backend-image: &backend-image "${{{SETTING}:-{SKELETON_TAG}}}"'], (
        f"якорь образа процессов не тот: {anchor}"
    )


def test_the_env_example_names_the_setting_and_its_default() -> None:
    """Дом настройки — ``.env.example``: имя, пустое значение и умолчание словом рядом."""
    text = ENV_EXAMPLE.read_text("utf-8")
    assert f"\n{SETTING}=\n" in text, f"в .env.example нет строки `{SETTING}=`"
    before = text.split(f"\n{SETTING}=\n", maxsplit=1)[0].rsplit("\n\n", maxsplit=1)[-1]
    assert SKELETON_TAG in before, "комментарий настройки не называет умолчание"


# ---------------------------------------------------------------------------
# Разрешённая конфигурация — самим compose
# ---------------------------------------------------------------------------


def _docker() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI не найден в PATH — состояние машины, не дефект поставки")
    return docker


def resolved(files: Iterable[Path], image: str | None, env_file: Path) -> dict[str, Any]:
    """``docker compose config`` со ВСЕМИ профилями, под настройкой ``image`` либо без неё.

    Окружение очищено от ``COMPOSE_*`` и самой настройки, ``.env`` разработчика
    подменён пустым файлом: ответ зависит только от поставки и от ``image``.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("COMPOSE_") and key != SETTING
    }
    if image is not None:
        env[SETTING] = image
    argv = [_docker(), "compose", "--project-directory", str(REPO_ROOT)]
    argv += ["--env-file", str(env_file)]
    for path in files:
        argv += ["-f", str(path)]
    argv += ["--profile", "*", "config", "--format", "json"]
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )
    assert result.returncode == 0, f"docker compose config: {result.stderr[-2000:]}"
    config: dict[str, Any] = json.loads(result.stdout)
    return config


def _runs_corecrm(service: Mapping[str, Any]) -> bool:
    command = service.get("command") or []
    return bool(command) and command[0] == "corecrm"


def build_targets(config: Mapping[str, Any]) -> dict[str, str]:
    """Сервис со сборкой → тег, которым compose пометит результат (``image:`` сервиса)."""
    return {
        name: str(service.get("image"))
        for name, service in config["services"].items()
        if "build" in service
    }


@pytest.mark.parametrize("overlay", [False, True], ids=["delivery", "dev"])
def test_the_setting_moves_every_backend_process_and_no_build_target(
    overlay: bool, tmp_path: Path
) -> None:
    """Под настройкой — каждый процесс бэкенда на образе слоя; без неё — на теге скелета.

    И в обоих случаях единственная сборка бэкенда тегирует ``corecrm-backend:local``:
    ни одна цель сборки не производит настроенный тег.
    """
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    files = [COMPOSE, DEV_OVERLAY] if overlay else [COMPOSE]
    for image, expected in ((LAYER_PROBE, LAYER_PROBE), (None, SKELETON_TAG)):
        config = resolved(files, image, empty)
        services = config["services"]
        processes = sorted(
            name
            for name, service in services.items()
            if _runs_corecrm(service) and name != SKELETON_SERVICE
        )
        assert processes == backend_processes(), (processes, backend_processes())
        off = {name: services[name].get("image") for name in processes}
        off = {name: shown for name, shown in off.items() if shown != expected}
        assert not off, f"настройка {image!r}: процессы не на {expected}: {off}"
        never = sorted(name for name in processes if services[name].get("pull_policy") != "never")
        assert not never, f"процессы без pull_policy: never: {never}"

        targets = build_targets(config)
        assert LAYER_PROBE not in targets.values(), (
            f"цель сборки производит настроенный тег {LAYER_PROBE}: {targets}"
        )
        backend = {
            name: tag
            for name, tag in targets.items()
            if str(services[name]["build"].get("dockerfile", "")).endswith(BACKEND_DOCKERFILE)
        }
        assert backend == {SKELETON_SERVICE: SKELETON_TAG}, backend
        assert services[SKELETON_SERVICE].get("profiles") == [BUILD_PROFILE]


# ---------------------------------------------------------------------------
# Обёртка: `up` и `dev` со слоем в настройке
# ---------------------------------------------------------------------------

#: Подменённый ``docker``: каждый вызов — строкой в журнал (аргументы через U+001F).
#:
#: * ``compose … config`` — канонический YAML, у ``migrate`` образ из настройки ОКРУЖЕНИЯ с
#:   умолчанием якоря (``.env`` подделка не читает; это делает настоящий compose в узле
#:   паритета — переменная ``FAKE_REAL_DOCKER`` пересылает ему ``config``); том ``documents``
#:   с именем проекта — его спрашивает перенос раскладки, который ``up`` зовёт сам (``D-12.1-17``);
#: * ``image inspect`` тега скелета — метка из ``FAKE_SKELETON_LABEL`` (переменной нет —
#:   образа нет); любого другого образа — есть, только если задана ``FAKE_LAYER_PRESENT``;
#: * ``run`` — версия колеса ``corecrm`` из ``FAKE_LAYER_VERSION``; переменной нет — ответ
#:   python без колеса (замер 12.1-06 на ``corecrm-backend:local``: код 1,
#:   ``PackageNotFoundError``);
#: * ``compose config --services`` — сервисы поставки без профилей (``FAKE_COMPOSE_SERVICES``);
#: * ``compose run … weights corecrm weights …`` — ответ проверки весов из
#:   ``FAKE_WEIGHTS_REPORT``; переменной нет — «все веса на месте» (план ``12.1-20``).
FAKE_DOCKER: Final = """#!/bin/sh
{ for argument in "$@"; do printf '%s\\037' "$argument"; done; printf '\\n'; } >>"$FAKE_DOCKER_LOG"
if [ "$1" = compose ]; then
    case " $* " in
    *" config --services "*)
        [ -z "${FAKE_REAL_DOCKER-}" ] || exec "$FAKE_REAL_DOCKER" "$@"
        printf '%s\\n' $FAKE_COMPOSE_SERVICES
        ;;
    *" run "*" weights corecrm weights "*)
        printf '%s\\n' "${FAKE_WEIGHTS_REPORT-skip:}"
        ;;
    *" config "*)
        [ -z "${FAKE_REAL_DOCKER-}" ] || exec "$FAKE_REAL_DOCKER" "$@"
        printf 'name: corecrm\\nservices:\\n  db:\\n    image: postgres:18.4-alpine\\n'
        printf '  migrate:\\n    image: %s\\nvolumes:\\n  documents:\\n' "${@SETTING@:-@SKELETON@}"
        printf '    name: corecrm_documents\\n'
        ;;
    esac
    exit 0
fi
if [ "$1" = image ] && [ "$2" = inspect ]; then
    for image; do :; done
    if [ "$image" = "@SKELETON@" ]; then
        [ -n "${FAKE_SKELETON_LABEL+x}" ] || exit 1
        printf '%s\\n' "$FAKE_SKELETON_LABEL"
        exit 0
    fi
    [ -n "${FAKE_LAYER_PRESENT+x}" ] || {
        echo "Error response from daemon: No such image: $image" >&2
        exit 1
    }
    echo "sha256:0"
    exit 0
fi
if [ "$1" = run ]; then
    [ -n "${FAKE_LAYER_VERSION+x}" ] || {
        echo "importlib.metadata.PackageNotFoundError: corecrm" >&2
        exit 1
    }
    printf '%s\\n' "$FAKE_LAYER_VERSION"
fi
exit 0
""".replace("@SKELETON@", SKELETON_TAG).replace("@SETTING@", SETTING)

#: Дом версии дерева (``[tool.hatch.version]`` в ``backend/pyproject.toml``, `D-12-07`).
VERSION_HOME: Final = REPO_ROOT / "backend" / "src" / "corecrm" / "__init__.py"


def tree_version() -> str:
    """Версия скелета, который соберёт ``bin/corecrm up`` из этого дерева."""
    found = re.findall(r'^__version__ = "([^"]+)"$', VERSION_HOME.read_text("utf-8"), re.M)
    assert len(found) == 1, f"строк __version__ в {VERSION_HOME.name}: {found}"
    return str(found[0])


#: Версия дерева и её серия — числами, прочитанными из дома версии.
TREE_VERSION: Final = tree_version()
_MAJOR, _MINOR = (int(part) for part in TREE_VERSION.split(".")[:2])
TREE_SERIES: Final = f"{_MAJOR}.{_MINOR}"

#: Слой на ЧУЖОЙ серии — выведен из версии дерева, а не литералом: подъёмы ``0.5.0`` …
#: ``0.7.0`` фазы 12.1 сдвигают серию дерева, и литерал ``0.3`` сломал бы узел первым же.
#: «Старше» — пропущена пересборка слоя при обновлении; «новее» — пропущен возврат прежнего
#: образа слоя при откате.
FOREIGN_LAYER: Final = {
    "older": f"{_MAJOR}.{_MINOR - 1}.7" if _MINOR else f"{_MAJOR - 1}.{_MINOR}.7",
    "newer": f"{_MAJOR}.{_MINOR + 1}.0",
}

#: Слой на серии дерева: та же версия и другая заплатка — обе проходят.
SAME_SERIES_LAYER: Final = {"exact": TREE_VERSION, "patch": f"{TREE_SERIES}.99"}

#: Глобальные ключи compose со значением: при разборе вызова пропускаются вместе с ним.
_COMPOSE_VALUED: Final = frozenset(
    {"-f", "--file", "-p", "--project-name", "--profile", "--env-file"}
)


def run_wrapper(
    tmp_path: Path,
    verb: str,
    *argv: str,
    label: str | None = None,
    setting: str | None = LAYER_PROBE,
    layer_version: str | None = TREE_VERSION,
    layer_present: bool = True,
    dotenv: str | None = None,
    real_compose: bool = False,
    weights_report: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Копия обёртки в чужом каталоге установки, ``docker`` подменён, настройка — образ слоя.

    В установку кладётся дом версии дерева (обёртка читает из него серию скелета).
    ``setting=None`` — настройки в окружении нет; ``dotenv`` — содержимое ``.env`` установки
    как есть (байты строк, включая CR); ``real_compose`` — ``compose.yaml`` и оверлей
    разработки в установку, ``config`` отвечает настоящий compose; ``weights_report`` — вывод
    ``corecrm weights check`` в одноразовом ``weights`` (нет — «все веса на месте»).
    """
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    shutil.copyfile(WRAPPER, root / "bin" / "corecrm")
    home = root / VERSION_HOME.relative_to(REPO_ROOT)
    home.parent.mkdir(parents=True)
    shutil.copyfile(VERSION_HOME, home)
    if dotenv is not None:
        (root / ".env").write_text(dotenv, encoding="utf-8", newline="")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "docker").write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COMPOSE_", "FAKE_")) and key != SETTING
    }
    env["PATH"] = f"{fake}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DOCKER_LOG"] = str(log)
    if setting is not None:
        env[SETTING] = setting
    env["PYTHONIOENCODING"] = "utf-8"
    if label is not None:
        env["FAKE_SKELETON_LABEL"] = label
    if layer_present:
        env["FAKE_LAYER_PRESENT"] = "1"
    if layer_version is not None:
        env["FAKE_LAYER_VERSION"] = layer_version
    env["FAKE_COMPOSE_SERVICES"] = " ".join(default_services())
    if weights_report is not None:
        env["FAKE_WEIGHTS_REPORT"] = weights_report
    if real_compose:
        for path in (COMPOSE, DEV_OVERLAY):
            shutil.copyfile(path, root / path.name)
        env["FAKE_REAL_DOCKER"] = Path(_docker()).as_posix()
    result = subprocess.run(
        ["sh", str(root / "bin" / "corecrm"), verb, *argv],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    calls = [
        line.split("\x1f")[:-1]
        for line in (log.read_text("utf-8").splitlines() if log.exists() else [])
    ]
    return result, calls


def default_services() -> list[str]:
    """Сервисы ``compose.yaml`` без профилей — то, что ``docker compose config --services``."""
    text = COMPOSE.read_text("utf-8")
    return [
        name
        for name in declared_services(text)
        if not any(line.strip().startswith("profiles:") for line in _block(text, name))
    ]


def _compose_call(call: list[str]) -> tuple[list[str], str, list[str]] | None:
    """``docker compose …`` → (файлы, подкоманда, её аргументы) либо ``None``."""
    if call[:1] != ["compose"]:
        return None
    files: list[str] = []
    rest = call[1:]
    while rest and rest[0].startswith("-"):
        if rest[0] in _COMPOSE_VALUED and len(rest) > 1:
            if rest[0] in {"-f", "--file"}:
                files.append(rest[1])
            rest = rest[2:]
        else:
            rest = rest[1:]
    if not rest:
        return None
    return files, rest[0], rest[1:]


def _closure(services: Mapping[str, Any], named: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    pending = list(named)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        pending.extend((services[name].get("depends_on") or {}).keys())
    return seen


def effects(
    calls: list[list[str]], tmp_path: Path
) -> tuple[set[str], dict[str, str], list[list[str]]]:
    """Что сделали вызовы обёртки: теги, которые могли собраться; образы поднятых процессов;
    прямые ``docker build``/``docker tag``.

    Сервисы вызова читаются из той конфигурации, которую видел бы compose этого вызова
    (файлы ``-f``), под той же настройкой. ``build`` без сервисов — все активные со
    сборкой; ``up``/``run`` без ``--no-build`` — зависимости названных тоже: compose
    собирает недостающий образ любого поднимаемого сервиса со сборкой.
    """
    empty = tmp_path / "effects.env"
    empty.write_text("", encoding="utf-8")
    produced: set[str] = set()
    started: dict[str, str] = {}
    direct = [
        call
        for call in calls
        if call[:1] in (["build"], ["tag"]) or call[:2] in (["image", "tag"], ["buildx", "build"])
    ]
    for call in calls:
        parsed = _compose_call(call)
        if parsed is None:
            continue
        files, sub, args = parsed
        if sub not in {"build", "up", "run", "create"}:
            continue
        paths = [REPO_ROOT / name for name in files] or [COMPOSE]
        services = resolved(paths, LAYER_PROBE, empty)["services"]
        positional: list[str] = []
        skip = False
        for arg in args:
            if skip:
                skip = False
            elif arg in {"-v", "-e", "--entrypoint", "--user", "-u", "-w"}:
                skip = True
            elif not arg.startswith("-"):
                positional.append(arg)
        if sub == "run":
            positional = positional[:1]
        active = [name for name, service in services.items() if not service.get("profiles")]
        named = [name for name in positional if name in services] or active
        if sub == "build":
            produced |= {
                str(services[name]["image"]) for name in named if "build" in services[name]
            }
            continue
        raised = _closure(services, named)
        if "--no-build" not in args:
            produced |= {
                str(services[name]["image"]) for name in raised if "build" in services[name]
            }
        started |= {
            name: str(services[name]["image"])
            for name in raised
            if _runs_corecrm(services[name]) and name != SKELETON_SERVICE
        }
    return produced, started, direct


@pytest.mark.parametrize(("verb", "argv"), [("up", ("--no-follow",)), ("dev", ())])
def test_the_wrapper_starts_the_layer_and_can_build_only_the_skeleton_tag(
    verb: str, argv: tuple[str, ...], tmp_path: Path
) -> None:
    """``bin/corecrm up``/``dev`` со слоем в настройке: процессы — на слое, собран только скелет."""
    _docker()
    result, calls = run_wrapper(tmp_path, verb, *argv, label="<no value>")
    assert result.returncode == 0, (result.stdout, result.stderr)
    produced, started, direct = effects(calls, tmp_path)
    assert not direct, f"обёртка собирает или тегирует образ мимо compose: {direct}"
    assert SKELETON_TAG in produced, f"обёртка не собрала скелет: {calls}"
    assert LAYER_PROBE not in produced, (
        f"вызовы обёртки могут собрать тег слоя {LAYER_PROBE}: {sorted(produced)}\n{calls}"
    )
    assert started and set(started.values()) == {LAYER_PROBE}, (
        f"процессы бэкенда подняты не на образе слоя: {started}"
    )


def test_the_wrapper_refuses_to_build_over_a_layer_that_sits_under_the_skeleton_tag(
    tmp_path: Path,
) -> None:
    """Слой, перетегнутый под ``corecrm-backend:local``, — отказ ДО сборки, а не его перезапись."""
    result, calls = run_wrapper(tmp_path, "up", "--no-follow", label="true")
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert SETTING in result.stderr and SKELETON_TAG in result.stderr, result.stderr
    inspected = [call for call in calls if call[:2] == ["image", "inspect"]]
    assert inspected and LAYER_LABEL in " ".join(inspected[0]), calls
    assert inspected[0][-1] == SKELETON_TAG, f"обёртка смотрит не тег скелета: {inspected[0]}"
    built = [
        call for call in calls if (parsed := _compose_call(call)) and parsed[1] in {"build", "up"}
    ]
    assert not built, f"обёртка дошла до сборки или подъёма: {built}"


def test_the_wrapper_builds_when_there_is_no_skeleton_image_yet(tmp_path: Path) -> None:
    """Свежая машина: образа скелета нет вовсе — проверка метки молчит, сборка идёт."""
    result, calls = run_wrapper(tmp_path, "up", "--no-follow")
    assert result.returncode == 0, (result.stdout, result.stderr)
    builds = [parsed for call in calls if (parsed := _compose_call(call)) and parsed[1] == "build"]
    assert [(sub, args) for _, sub, args in builds] == [("build", [SKELETON_SERVICE])], builds


#: Монтаж тома байтов в одноразовый ``migrate`` переноса раскладки — проектный том, на запись.
DOCUMENTS_ON_WRITE: Final = "corecrm_documents:/var/lib/corecrm/documents"


def up_steps(calls: list[list[str]]) -> list[str]:
    """Шаги ``bin/corecrm up`` по вызовам compose: сборка, миграция, перенос, подъём.

    Отдача каталога журнала (``--entrypoint sh``) шагом не считается: это подготовка вызова.
    Проверка весов (``corecrm weights check``, план ``12.1-20``) — шаг ``weights``. Любой другой
    ``run`` назван как есть — лишний одноразовый контейнер виден в списке.
    """
    steps: list[str] = []
    for call in calls:
        parsed = _compose_call(call)
        if parsed is None:
            continue
        _files, sub, args = parsed
        if sub == "run" and "--entrypoint" in args:
            continue
        verb = args[args.index("corecrm") + 1 :] if "corecrm" in args else []
        if sub == "run" and args[-3:] == ["corecrm", "storage", "relayout"]:
            steps.append("relayout")
        elif sub == "run" and verb[:2] == ["weights", "check"]:
            steps.append("weights")
        elif sub == "run" and (args[-1:] == ["migrate"] or args[-2:] == ["corecrm", "migrate"]):
            steps.append("migrate")
        elif sub == "run":
            steps.append("run " + " ".join(args))
        elif sub in {"build", "up"}:
            steps.append(sub)
    return steps


@pytest.mark.parametrize("setting", [LAYER_PROBE, None], ids=["layer", "skeleton"])
def test_up_relayouts_the_volume_once_after_the_migration_and_before_the_services(
    tmp_path: Path, setting: str | None
) -> None:
    """``D-12.1-17`` (решение владельца 2026-11-28 «переносить сам»): ``bin/corecrm up`` сам
    переносит раскладку тома байтов — ровно один раз, после миграции и до подъёма сервисов.

    Без этого оператор, пропустивший шаг процедуры, получал контур, где ``up`` проходит, а
    каждый читатель байтов отвечает «байт нет». Перенос идёт после ``migrate``: он читает
    ссылки по схеме выпуска (дорожки звонков — ``0049``), и до подъёма: потребители и ``api``
    не должны застать том в старой раскладке. Глагол — тот же, что ``bin/corecrm storage
    relayout``: одноразовый ``migrate``, проектный том на запись, журнал запуска.
    """
    result, calls = run_wrapper(tmp_path, "up", "--no-follow", setting=setting)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert up_steps(calls) == ["build", "migrate", "relayout", "weights", "up"], (
        f"порядок шагов up: {up_steps(calls)} — перенос раскладки обязан стоять ровно один раз "
        "между миграцией и подъёмом сервисов (D-12.1-17), проверка весов — перед подъёмом "
        "(12.1-20)"
    )
    relayout = [
        parsed[2]
        for call in calls
        if (parsed := _compose_call(call))
        and parsed[1] == "run"
        and parsed[2][-3:] == ["corecrm", "storage", "relayout"]
    ]
    run = relayout[0]
    mounts = [run[i + 1] for i, value in enumerate(run[:-1]) if value == "-v"]
    assert DOCUMENTS_ON_WRITE in mounts, f"перенос без проектного тома на запись: {mounts}"
    assert run[run.index("corecrm") - 1] == "migrate", f"перенос не в сервисе migrate: {run}"
    assert any(value.startswith("CORECRM_RUN_JOURNAL_DIR=") for value in run), (
        f"перенос из up идёт без журнала запуска: {run}"
    )


# ---------------------------------------------------------------------------
# Критерий 7 § Phase 12.1 (`D-09-27`, план 12.1-20): `up` без весов
# ---------------------------------------------------------------------------

#: Сервисы, которые без GGUF не поднимаются: грузящие его (``llm``, ``worker``) и все, кто
#: поднимается только после них — замыкание манифеста весов.
WITHOUT_GGUF: Final = ("llm", "worker", "agent", "docparse", "transcribe")

#: Ответ ``corecrm weights check`` на машине без GGUF — строки образа как есть.
NO_GGUF_REPORT: Final = "\n".join(
    [
        "нет GigaChat3.1-10B-A1.8B-q4_K_M.gguf — нужен сервисам llm, worker",
        "weights check: не хватает файлов весов — 1 из 12",
        "weights check: без весов не поднимутся llm, worker, agent, docparse, transcribe",
        "skip: " + " ".join(WITHOUT_GGUF),
    ]
)

#: Ответ на машине, где все веса на месте.
ALL_WEIGHTS_REPORT: Final = "weights check: все файлы весов на месте — 12\nskip:"

#: Итоговая строка ``up``, когда часть сервисов не поднята.
NOT_RAISED: Final = "не подняты: {services} — нет весов (bin/corecrm weights check)"


def raised_services(calls: list[list[str]]) -> list[str]:
    """Сервисы, которые ``up -d`` назвал поимённо (единственный вызов ``up``)."""
    ups = [parsed[2] for call in calls if (parsed := _compose_call(call)) and parsed[1] == "up"]
    assert len(ups) == 1, f"вызовов up: {len(ups)}"
    return [arg for arg in ups[0] if not arg.startswith("-")]


@pytest.mark.parametrize("setting", [LAYER_PROBE, None], ids=["layer", "skeleton"])
def test_up_without_weights_raises_the_contour_but_not_the_services_that_need_them(
    tmp_path: Path, setting: str | None
) -> None:
    """Нет GGUF: ``llm``, ``worker``, ``agent``, ``docparse``, ``transcribe`` не поднимаются (иначе
    — перезапуск по кругу и мерцающий узел подъёма, ``D-09-27``), а ``api``, ``web``, ``db`` и
    остальные — поднимаются. Оператор видит строку образа на файл и итог «не подняты», а
    машиночитаемую строку ``skip:`` — нет. И compose, получив список, не поднял бы пропущенных
    сам: замыкание ``depends_on`` поднятых их не содержит."""
    _docker()
    result, calls = run_wrapper(
        tmp_path, "up", "--no-follow", setting=setting, weights_report=NO_GGUF_REPORT
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    raised = raised_services(calls)
    assert sorted(raised) == sorted(set(default_services()) - set(WITHOUT_GGUF)), raised
    assert {"api", "web", "db"} <= set(raised), raised
    empty = tmp_path / "closure.env"
    empty.write_text("", encoding="utf-8")
    dragged = _closure(resolved([COMPOSE], LAYER_PROBE, empty)["services"], raised)
    assert not dragged & set(WITHOUT_GGUF), f"compose поднял бы и пропущенных: {dragged}"
    shown = result.stdout.splitlines()
    assert "нет GigaChat3.1-10B-A1.8B-q4_K_M.gguf — нужен сервисам llm, worker" in shown, shown
    assert f"corecrm: {NOT_RAISED.format(services=', '.join(WITHOUT_GGUF))}" in shown, shown
    assert not any(line.startswith("skip:") for line in shown), shown


def test_up_with_every_weight_in_place_raises_every_service(tmp_path: Path) -> None:
    """Все веса на месте — поднимаются все сервисы без профилей, строки «не подняты» нет."""
    result, calls = run_wrapper(tmp_path, "up", "--no-follow", weights_report=ALL_WEIGHTS_REPORT)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert sorted(raised_services(calls)) == sorted(default_services())
    assert "не подняты" not in result.stdout, result.stdout


def test_up_stops_before_raising_anything_when_the_check_names_no_skip_line(
    tmp_path: Path,
) -> None:
    """Ответ проверки без строки ``skip:`` — образ не тот или проверка оборвалась: ``up``
    останавливается до подъёма, а не поднимает «всё, раз пропускать некого»."""
    result, calls = run_wrapper(
        tmp_path, "up", "--no-follow", weights_report="weights check: что-то не то"
    )
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "weights check" in result.stderr, result.stderr
    assert "up" not in up_steps(calls), up_steps(calls)


# ---------------------------------------------------------------------------
# Критерий 25 § Phase 12.1 (`D-12-42`): слой — на серии скелета этого дерева
# ---------------------------------------------------------------------------


def version_queries(calls: list[list[str]]) -> list[list[str]]:
    """``docker run … --entrypoint python <образ> …`` — вопрос образу о версии колеса скелета."""
    return [
        call
        for call in calls
        if call[:1] == ["run"]
        and "--entrypoint" in call
        and call[call.index("--entrypoint") + 1 : call.index("--entrypoint") + 2] == ["python"]
    ]


def asked_image(query: list[str]) -> str:
    """Образ вопроса: первое слово после ``--entrypoint python``."""
    return query[query.index("--entrypoint") + 2]


def query_form_problems(query: list[str], image: str) -> list[str]:
    """Вопрос задан образу из настройки, одноразовым контейнером, без сети и без скачивания.

    ``--pull never`` — тот же довод, что ``pull_policy: never`` у процессов: опечатка в имени
    слоя не должна приносить в контур одноимённый образ из публичного реестра. Аргументы —
    ASCII: кириллица в аргументе docker на Windows доезжает перекодированной.
    """
    problems: list[str] = []
    if "--rm" not in query:
        problems.append("без --rm")
    for flag, value in (("--pull", "never"), ("--network", "none")):
        at = query.index(flag) if flag in query else -1
        if at < 0 or query[at + 1 : at + 2] != [value]:
            problems.append(f"нет {flag} {value}")
    if asked_image(query) != image:
        problems.append(f"спрошен {asked_image(query)}, а не {image}")
    if not all(argument.isascii() for argument in query):
        problems.append("аргумент не ASCII")
    return problems


def raised_or_built(calls: list[list[str]]) -> list[list[str]]:
    """Вызовы ``docker compose build``/``up`` — то, до чего отказ доходить не должен."""
    return [
        call for call in calls if (parsed := _compose_call(call)) and parsed[1] in {"build", "up"}
    ]


#: Где строка отказа называет лечение: подраздел раздела обновления и номер шага.
_HEALING_STEP: Final = re.compile(r"«(Процедура (?:обновления|отката))», шаг (\d+)")

#: Какой шаг лечит какую чужую серию и чем: обновление — пересборкой слоя на новом скелете,
#: откат — возвратом прежнего образа слоя в настройку.
_HEALING: Final = {
    "older": ("Процедура обновления", "пересобирается на новом скелете"),
    "newer": ("Процедура отката", "прежний образ слоя"),
}


def upgrade_step(subsection: str, number: int) -> str:
    """Текст шага ``**N. …`` подраздела раздела «Обновление версии и откат»."""
    section = _section(RUNBOOK.read_text("utf-8"), UPGRADE_SECTION)
    heading = f"### {subsection}"
    assert section.count(heading) == 1, f"подраздела «{subsection}» в RUNBOOK не один"
    body = section.split(heading, maxsplit=1)[1].split("\n### ", maxsplit=1)[0]
    found = re.search(rf"^\*\*{number}\. .*?(?=^\*\*{number + 1}\. |\Z)", body, re.M | re.S)
    assert found, f"в «{subsection}» нет шага {number}"
    return found.group(0)


@pytest.mark.parametrize(
    ("verb", "argv", "direction"),
    [
        ("up", ("--no-follow",), "older"),
        ("up", ("--no-follow",), "newer"),
        ("dev", (), "older"),
    ],
    ids=["up-older", "up-newer", "dev-older"],
)
def test_up_and_dev_refuse_a_layer_on_another_skeleton_series_before_any_build(
    verb: str, argv: tuple[str, ...], direction: str, tmp_path: Path
) -> None:
    """Слой, собранный на другой серии ``major.minor`` скелета, — отказ ДО сборки и подъёма.

    Строка называет образ, обе версии с сериями и пропущенный шаг RUNBOOK; номер шага
    сверяется с самим RUNBOOK — шаг существует и лечит именно это. Серии выведены из версии
    дерева (:data:`FOREIGN_LAYER`), а не литералами.
    """
    layer = FOREIGN_LAYER[direction]
    result, calls = run_wrapper(tmp_path, verb, *argv, layer_version=layer)
    assert result.returncode != 0, (result.stdout, result.stderr)
    shown = result.stderr
    layer_series = ".".join(layer.split(".")[:2])
    expected = (
        LAYER_PROBE,
        layer,
        TREE_VERSION,
        f"серия {layer_series}",
        f"серия {TREE_SERIES}",
        "docs/RUNBOOK.md",
        "«Обновление версии и откат»",
    )
    missing = [part for part in expected if part not in shown]
    assert not missing, f"строка отказа не называет {missing}:\n{shown}"
    assert not raised_or_built(calls), f"отказ после сборки или подъёма: {calls}"
    queries = version_queries(calls)
    assert len(queries) == 1, f"вопросов образу о версии {len(queries)}, а не один: {calls}"
    assert not query_form_problems(queries[0], LAYER_PROBE), query_form_problems(
        queries[0], LAYER_PROBE
    )
    named = _HEALING_STEP.findall(shown)
    subsection, healing = _HEALING[direction]
    assert [name for name, _ in named] == [subsection], (named, shown)
    step = upgrade_step(subsection, int(named[0][1]))
    assert SETTING in step and healing in step, (
        f"шаг {named[0][1]} «{subsection}», названный отказом, не про слой:\n{step}"
    )


@pytest.mark.parametrize(
    ("verb", "argv", "kind"),
    [("up", ("--no-follow",), "exact"), ("dev", (), "patch")],
    ids=["up-exact", "dev-patch"],
)
def test_a_layer_on_the_tree_series_goes_on_to_the_build(
    verb: str, argv: tuple[str, ...], kind: str, tmp_path: Path
) -> None:
    """Слой той же серии проходит (заплатка не в счёт), и сверка при этом СОСТОЯЛАСЬ — до сборки."""
    result, calls = run_wrapper(tmp_path, verb, *argv, layer_version=SAME_SERIES_LAYER[kind])
    assert result.returncode == 0, (result.stdout, result.stderr)
    queries = version_queries(calls)
    assert len(queries) == 1, f"слой той же серии не сверен: {calls}"
    assert not query_form_problems(queries[0], LAYER_PROBE), queries[0]
    builds = [
        index
        for index, call in enumerate(calls)
        if (parsed := _compose_call(call)) and parsed[1] == "build"
    ]
    assert len(builds) == 1 and calls[builds[0]][-1] == SKELETON_SERVICE, calls
    assert calls.index(queries[0]) < builds[0], f"сверка после сборки: {calls}"


@pytest.mark.parametrize(
    ("verb", "argv", "setting"),
    [("up", ("--no-follow",), None), ("dev", (), SKELETON_TAG)],
    ids=["up-unset", "dev-skeleton-tag"],
)
def test_without_a_layer_the_wrapper_asks_no_image_for_its_version(
    verb: str, argv: tuple[str, ...], setting: str | None, tmp_path: Path
) -> None:
    """Без слоя сверка молчит: образ скелета эта же команда пересоберёт из дерева.

    Версия в подделке — чужой серии: сверка, спросившая бы прежнюю сборку скелета, отказала
    бы обычному обновлению без слоя.
    """
    result, calls = run_wrapper(
        tmp_path, verb, *argv, setting=setting, layer_version=FOREIGN_LAYER["older"]
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not version_queries(calls), f"без слоя образ спрошен о версии: {calls}"
    inspected = {call[-1] for call in calls if call[:2] == ["image", "inspect"]}
    assert inspected <= {SKELETON_TAG}, inspected


def test_a_missing_layer_image_is_refused_with_its_own_line_before_any_build(
    tmp_path: Path,
) -> None:
    """Образа слоя нет — своя строка, и ``docker run`` не зовётся вовсе (он скачал бы образ)."""
    result, calls = run_wrapper(tmp_path, "up", "--no-follow", layer_present=False)
    assert result.returncode != 0, (result.stdout, result.stderr)
    shown = result.stderr
    assert f"образа слоя {LAYER_PROBE} нет" in shown, shown
    assert "«Слой заказчика в контуре»" in shown, shown
    assert "колеса corecrm" not in shown, shown
    assert not version_queries(calls), f"образа нет, а вопрос о версии задан: {calls}"
    assert not raised_or_built(calls), f"отказ после сборки или подъёма: {calls}"


def test_a_layer_image_without_the_corecrm_wheel_is_refused_with_its_own_line(
    tmp_path: Path,
) -> None:
    """Образ есть, колеса ``corecrm`` в нём нет — своя строка; трассировки python на экране нет."""
    result, calls = run_wrapper(tmp_path, "dev", layer_version=None)
    assert result.returncode != 0, (result.stdout, result.stderr)
    shown = result.stderr
    assert f"в образе слоя {LAYER_PROBE} нет колеса corecrm" in shown, shown
    assert "не по шаблону слоя" in shown, shown
    assert f"образа слоя {LAYER_PROBE} нет" not in shown, shown
    assert "PackageNotFoundError" not in shown and "Traceback" not in shown, shown
    assert len(version_queries(calls)) == 1, calls
    assert not raised_or_built(calls), f"отказ после сборки или подъёма: {calls}"


#: Формы строки настройки в ``.env`` и образ, который из неё поднимет compose (``None`` —
#: умолчание, скелет). Замер 12.1-06, Compose v5.5.0: compose понимает все. Построчное чтение
#: файла обёрткой (форма ``env_file_value``) — только первые четыре: ``export``, отступ и
#: комментарий после значения оно читает иначе, и два из трёх расхождений молча снимали бы
#: сверку. Поэтому образ спрашивается у compose.
DOTENV_FORMS: Final = {
    "plain": (f"{SETTING}={LAYER_PROBE}\n", LAYER_PROBE),
    "double-quoted": (f'{SETTING}="{LAYER_PROBE}"\n', LAYER_PROBE),
    "crlf": (f"{SETTING}={LAYER_PROBE}\r\n", LAYER_PROBE),
    "last-wins": (f"{SETTING}=other-layer:1\n{SETTING}={LAYER_PROBE}\n", LAYER_PROBE),
    "export": (f"export {SETTING}={LAYER_PROBE}\n", LAYER_PROBE),
    "indented": (f"  {SETTING}={LAYER_PROBE}\n", LAYER_PROBE),
    "comment": (f"{SETTING}={LAYER_PROBE} # layer\n", LAYER_PROBE),
    "empty": (f"{SETTING}=\n", None),
}


def test_the_image_the_wrapper_checks_is_the_image_compose_starts(tmp_path: Path) -> None:
    """Настройка только в ``.env`` (так её пишет RUNBOOK): сверяется ровно тот образ, который
    поднимет настоящий compose, в каждой форме строки. И пустая переменная окружения
    перекрывает ``.env`` — у compose и у сверки одинаково."""
    _docker()
    cases: dict[str, tuple[str, str | None, str | None]] = {
        name: (text, None, image) for name, (text, image) in DOTENV_FORMS.items()
    }
    cases["shell-empty-over-dotenv"] = (f"{SETTING}={LAYER_PROBE}\n", "", None)
    wrong: dict[str, object] = {}
    for name, (text, setting, image) in cases.items():
        run_dir = tmp_path / name
        run_dir.mkdir()
        result, calls = run_wrapper(
            run_dir,
            "up",
            "--no-follow",
            setting=setting,
            dotenv=text,
            layer_version=FOREIGN_LAYER["older"],
            real_compose=True,
        )
        asked = [asked_image(query) for query in version_queries(calls)]
        refused = result.returncode != 0
        if asked != ([image] if image else []) or refused != (image is not None):
            wrong[name] = (asked, result.returncode, result.stderr[-600:])
    assert not wrong, f"сверка спросила не тот образ, что поднимет compose: {wrong}"


# ---------------------------------------------------------------------------
# Документы: путь заказчика целиком
# ---------------------------------------------------------------------------


def _section(text: str, heading: str) -> str:
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == heading]
    assert len(starts) == 1, f"раздела «{heading[3:]}» в RUNBOOK не один: {len(starts)}"
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


#: Шаги пути заказчика — в порядке, в котором их делают.
FLOW: Final = (
    "docker compose build skeleton",
    "--build-arg BASE=",
    SETTING,
    "bin/corecrm up",
)


def _in_order(text: str, steps: Iterable[str]) -> list[int]:
    return [text.find(step) for step in steps]


def test_the_runbook_and_the_template_describe_the_whole_flow_in_order() -> None:
    """Скелет → слой ``FROM`` него с явным ``BASE`` → настройка → ``bin/corecrm up``; проверка
    ``corecrm version``. Оба документа — в одном порядке."""
    section = _section(RUNBOOK.read_text("utf-8"), LAYER_SECTION)
    assert section.count(LAYER_PROCEDURE) == 1, f"подраздела «{LAYER_PROCEDURE[4:]}» нет"
    procedure = section.split(LAYER_PROCEDURE, maxsplit=1)[1]
    readme = TEMPLATE_README.read_text("utf-8")
    for name, text in (("RUNBOOK", procedure), ("README шаблона", readme)):
        positions = _in_order(text, FLOW)
        shown = dict(zip(FLOW, positions, strict=True))
        assert all(position >= 0 for position in positions), (name, shown)
        assert positions == sorted(positions), (name, shown)
        assert "corecrm version" in text, f"{name}: проверка слоя в образе не названа"


def test_the_upgrade_rebuilds_the_layer_on_the_new_skeleton_before_any_step_runs_its_image() -> (
    None
):
    """Обновление: слой пересобирается на новом скелете ДО шага, который первым идёт образом
    процессов (``docker compose run --rm migrate``), и тем более до ``bin/corecrm up``."""
    section = _section(RUNBOOK.read_text("utf-8"), UPGRADE_SECTION)
    assert section.count(UPGRADE_PROCEDURE) == 1, f"подраздела «{UPGRADE_PROCEDURE[4:]}» нет"
    procedure = section.split(UPGRADE_PROCEDURE, maxsplit=1)[1].split("\n### ", maxsplit=1)[0]
    build = procedure.find("docker compose build skeleton")
    layer = procedure.find(SETTING)
    decision = procedure.find("alembic history -r current:head")
    up = procedure.find("bin/corecrm up")
    assert min(build, layer, decision, up) >= 0, (build, layer, decision, up)
    assert build < layer < decision < up, (
        "слой обязан быть пересобран на новом скелете и назван настройкой до точки решения "
        f"и до подъёма: build={build} layer={layer} decision={decision} up={up}"
    )


def test_no_document_or_script_names_the_retired_build_of_migrate() -> None:
    """``docker compose build migrate`` после правки не собирает ничего — и нигде не названа."""
    named = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in (RUNBOOK, TEMPLATE_README, LLAMA_DOCKERFILE, WRAPPER, COMPOSE)
        if RETIRED_BUILD in path.read_text("utf-8")
    ]
    assert not named, f"{RETIRED_BUILD!r} всё ещё названа: {named}"


# ---------------------------------------------------------------------------
# Критерий 22 § Phase 12.1 (`D-12-11`, `IN-D03`): код образа — за root
# ---------------------------------------------------------------------------

#: Пользователь рантайма образа — он же последний ``USER`` runtime-стадии.
IMAGE_USER: Final = "corecrm"

#: Образ воркера и его пользователь рантайма (`D-12.1-11`, план ``12.1-21``: критерий 22
#: распространён на образ воркера поправкой координатора).
WORKER_DOCKERFILE: Final = "deploy/Dockerfile.worker"
WORKER_IMAGE_USER: Final = "corecrm-worker"

#: ``chown`` чего-либо под ``/app`` в ``RUN``: путь — отдельным словом.
_CHOWN_APP: Final = re.compile(r"\bchown\b[^&|;]*\s/app(?:/\S*)?(?=\s|$)")

#: Снятие права записи группы и прочих: ``chmod … go-w …`` (``/app`` — в том же ``RUN``).
_NO_GROUP_WRITE: Final = re.compile(r"\bchmod\b[^&|;]*\bgo-w\b")


def runtime_code_ownership_problems(dockerfile: str, *, image_user: str = IMAGE_USER) -> list[str]:
    """Чем runtime-стадия отдаёт код пользователю рантайма (пусто — ничем).

    * ни один ``RUN`` не зовёт ``chown`` по ``/app`` — до правки ``chown -R corecrm:corecrm
      /app`` отдавал процессу ``site-packages`` вместе с колесом скелета (`D-12-11`);
    * ни один ``COPY``/``ADD`` не кладёт под ``/app`` с ``--chown=`` — та же передача другим словом;
    * права ``go-w`` под ``/app`` выставлены явно: uv создаёт ``.venv/.lock`` с режимом ``0777``;
    * последний ``USER`` — ``image_user`` (:data:`IMAGE_USER` бэкенда либо
      :data:`WORKER_IMAGE_USER`): процесс по-прежнему не root.

    Владельцы в СОБРАННОМ образе (каталоги пути импорта, `IN-D03`) смотрит ``slow``-узел
    ``tests/integration/test_image_code_ownership.py``; этот — его дешёвый страж в быстрой полосе.
    """
    runtime = [stage for stage in stages(dockerfile) if stage.name == "runtime"]
    if len(runtime) != 1:
        return [f"runtime-стадий {len(runtime)}, а не одна — читать нечего"]
    problems: list[str] = []
    users: list[str] = []
    chmods = False
    for instruction in runtime[0].instructions:
        word, _, rest = instruction.partition(" ")
        word = word.upper()
        if word == "RUN" and _CHOWN_APP.search(rest):
            problems.append(f"runtime отдаёт /app пользователю chown: `{instruction}`")
        if word == "RUN" and _NO_GROUP_WRITE.search(rest) and re.search(r"\s/app\b", rest):
            chmods = True
        if word in {"COPY", "ADD"}:
            words = rest.split()
            if (
                words
                and any(w.startswith("--chown=") for w in words)
                and words[-1].startswith("/app")
            ):
                problems.append(f"runtime кладёт код под /app с --chown: `{instruction}`")
        if word == "USER":
            users.append(rest.strip())
    if not chmods:
        problems.append("runtime не снимает право записи группы и прочих под /app (chmod … go-w)")
    if not users or users[-1] != image_user:
        problems.append(f"последний USER runtime — {users[-1:] or 'нет'}, а не {image_user}")
    return problems


def test_the_runtime_stage_gives_no_code_to_the_runtime_user() -> None:
    """``deploy/Dockerfile.backend``: код под ``/app`` за root, процесс — ``USER corecrm``."""
    problems = runtime_code_ownership_problems((REPO_ROOT / BACKEND_DOCKERFILE).read_text("utf-8"))
    assert problems == [], (
        "runtime-стадия отдаёт код пользователю рантайма (D-12-11, критерий 22 § Phase 12.1):"
        "\n  - " + "\n  - ".join(problems)
    )


def test_the_worker_runtime_stage_gives_no_code_to_the_runtime_user() -> None:
    """``deploy/Dockerfile.worker``: то же правило, что у бэкенда (`D-12.1-11`).

    До плана ``12.1-21`` runtime воркера делал ``chown -R corecrm-worker:corecrm-worker /app``:
    замер ``12.1-05`` в образе ``corecrm-worker:local`` — 4579 записей под ``/app`` не за ``0:0``,
    4576 на запись uid 10002, ``.pth`` в ``site-packages`` создаётся, а ``src/`` редактируемой
    установки и рабочий каталог стоят на пути импорта. Процесс воркера мог переписать движок
    (``ramcrusher``, ``llama_cpp``) и собственный код. Собранный образ меряет ``manual``-узел
    ``tests/integration/test_image_code_ownership.py`` в окне ``12.1-30`` (полная сборка воркера).
    """
    problems = runtime_code_ownership_problems(
        (REPO_ROOT / WORKER_DOCKERFILE).read_text("utf-8"), image_user=WORKER_IMAGE_USER
    )
    assert problems == [], (
        "runtime-стадия воркера отдаёт код пользователю рантайма (D-12.1-11, критерий 22):"
        "\n  - " + "\n  - ".join(problems)
    )


#: Прежняя форма runtime (до плана 12.1-05), сокращённая до значимых строк.
_CHOWN_FORM: Final = """\
FROM python:3.13-slim AS build
RUN uv build --wheel
FROM python:3.13-slim AS runtime
WORKDIR /app/backend
COPY --from=build /app/backend/.venv /app/backend/.venv
RUN chmod 0755 /usr/local/bin/corecrm-entrypoint \\
 && useradd --system --create-home --uid 10001 --shell /usr/sbin/nologin corecrm \\
 && chown -R corecrm:corecrm /app
USER corecrm
"""

#: Форма после плана: ``chown`` нет, ``go-w`` явно.
_ROOT_FORM: Final = _CHOWN_FORM.replace(
    "chown -R corecrm:corecrm /app",
    "find /app ! -type l -perm /022 -exec chmod a+rX,go-w {} +",
)


def test_the_runtime_ownership_rule_names_chown_copy_chown_and_a_missing_user() -> None:
    """Канарейка: прежняя форма и каждая порча — свой отказ; форма после плана — ни одного."""
    assert runtime_code_ownership_problems(_ROOT_FORM) == []
    old = runtime_code_ownership_problems(_CHOWN_FORM)
    assert any("chown" in line for line in old) and any("go-w" in line for line in old), old
    copied = _ROOT_FORM.replace("COPY --from=build", "COPY --chown=corecrm:corecrm --from=build")
    assert any("--chown" in line for line in runtime_code_ownership_problems(copied))
    narrow = _ROOT_FORM.replace(
        "USER corecrm", "RUN chown corecrm /app/backend/.venv/lib\nUSER corecrm"
    )
    assert any("chown" in line for line in runtime_code_ownership_problems(narrow))
    rooted = _ROOT_FORM.replace("USER corecrm", "USER root")
    assert any("USER" in line for line in runtime_code_ownership_problems(rooted))
    assert runtime_code_ownership_problems("FROM python:3.13-slim\nRUN true\n") != []
