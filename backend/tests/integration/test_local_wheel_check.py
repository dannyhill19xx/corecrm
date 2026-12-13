"""Критерий 21 § Phase 12.1 (`D-12-09`) на сборке: колесо того же имени, другие байты — отказ.

Узел формы (``tests/boundary/test_local_wheels.py``) читает Dockerfile'ы. Этот узел собирает:

(а) ``deploy/Dockerfile.worker --target wheels`` на временной копии контекста с честным
    каталогом ``deploy/wheels/`` — код 0, сверка печатает своё «OK»;
(а-подмена) тот же контекст, у колеса движка изменён один байт (имя то же, ``.sha256`` тот же) —
    сборка падает, в выводе — имя колеса;
(а′) канарейка: Dockerfile без строки сверки, то же подменённое колесо — стадия собирается.
    Без неё (а-подмена) зелена и тогда, когда падает что-то другое, а не сверка;
(б) ``customer-layer-template/Dockerfile`` над ``dist/`` с подменённым колесом слоя — сборка
    падает на сверке, называя файл, и до ``pip install`` дело не доходит. База —
    ``python:3.13-slim``: сверка стоит раньше всего, что требует venv скелета;
(б′) тот же ``Dockerfile`` над честным ``dist/`` поверх образа скелета ``corecrm-backend:local`` —
    код 0: образ слоя ставит колёса ``dist/`` с ``--no-index`` поверх базы, как прежде. Нет
    образа скелета — пропуск строкой причины (тег не собирается и не двигается узлом).

Каждая сборка — ``--no-cache`` (шаг ``RUN`` исполняется заново, а не берётся из кэша прежнего
прогона). Образы проб (``corecrm-probe-wheels:*``) удаляются в ``finally``; теги ``:local``
узел не трогает. После модуля — ``docker builder prune -af`` (правило машины, не узла).
Нет Docker — пропуск строкой причины.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_local_wheels import (
    DEPLOY_WHEELS,
    REPO,
    TEMPLATE_DOCKERFILE,
    TEMPLATE_VERIFY_SCRIPT,
    VERIFY_SCRIPT,
    WORKER_DOCKERFILE,
)
from tests.integration.test_local_name_never_from_index import SERIES, make_wheel

pytestmark = pytest.mark.slow

PROBE_REPOSITORY: Final = "corecrm-probe-wheels"
STAGE: Final = "wheels"
DOCKERIGNORE: Final = REPO / ".dockerignore"
ENGINE_WHEEL: Final = "ramcrusher_engine-0.2.0-py3-none-any.whl"
LAYER_WHEEL: Final = "customer_layer-0.0.0-py3-none-any.whl"

#: Строка сверки в Dockerfile воркера — снимается канарейкой (а′).
CHECK_LINE: Final = "RUN sh /usr/local/bin/corecrm-verify-wheels /app/deploy/wheels"

#: Базы образа слоя: (б) — без venv скелета, (б′) — образ скелета поставки.
PLAIN_BASE: Final = "python:3.13-slim"
SKELETON_BASE: Final = "corecrm-backend:local"

#: Шаг установки слоя — его строки в выводе (б) быть не должно.
INSTALL_MARK: Final = "pip --python /app/backend/.venv/bin/python install"

BUILD_TIMEOUT_SECONDS: Final = 600
RUN_TIMEOUT_SECONDS: Final = 120


def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    # Аргументы собираются из констант модуля и путей дерева/tmp, а не из внешнего ввода.
    return subprocess.run(
        argv,
        cwd=REPO,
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


def _flip_one_byte(path: Path) -> None:
    payload = bytearray(path.read_bytes())
    payload[len(payload) // 2] ^= 0xFF
    path.write_bytes(bytes(payload))


def worker_context(root: Path, *, tamper: bool, dockerfile: str | None = None) -> Path:
    """Копия контекста стадии ``wheels``: Dockerfile, ``.dockerignore``, сверка, колёса поставки."""
    deploy = root / "deploy"
    shutil.copytree(DEPLOY_WHEELS, deploy / "wheels")
    shutil.copyfile(VERIFY_SCRIPT, deploy / VERIFY_SCRIPT.name)
    shutil.copyfile(DOCKERIGNORE, root / DOCKERIGNORE.name)
    text = WORKER_DOCKERFILE.read_text("utf-8") if dockerfile is None else dockerfile
    (deploy / WORKER_DOCKERFILE.name).write_text(text, encoding="utf-8", newline="\n")
    if tamper:
        _flip_one_byte(deploy / "wheels" / ENGINE_WHEEL)
    return root


def layer_context(root: Path, *, tamper: bool) -> Path:
    """Каталог слоя: Dockerfile и сверка шаблона, ``dist/`` с колесом слоя и его суммой."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TEMPLATE_DOCKERFILE, root / "Dockerfile")
    shutil.copyfile(TEMPLATE_VERIFY_SCRIPT, root / TEMPLATE_VERIFY_SCRIPT.name)
    wheel = make_wheel(
        root / "dist",
        "customer-layer",
        "0.0.0",
        "layer",
        requires=(f"corecrm=={SERIES}.*",),
    )
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    (root / "dist" / f"{wheel.name}.sha256").write_text(f"{digest}  {wheel.name}\n", newline="\n")
    if tamper:
        _flip_one_byte(wheel)
    return root


def _tail(result: subprocess.CompletedProcess[str], lines: int = 14) -> str:
    return "\n".join((result.stdout + result.stderr).strip().splitlines()[-lines:])


@pytest.fixture(scope="module")
def built() -> Iterator[list[str]]:
    """Теги проб модуля; в ``finally`` удаляются все, включая теги упавших сборок."""
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    tags: list[str] = []
    try:
        yield tags
    finally:
        for tag in dict.fromkeys(tags):
            _run(["docker", "image", "rm", "--force", tag], timeout=RUN_TIMEOUT_SECONDS)


def _build(
    context: Path, tag: str, *options: str, dockerfile: Path, built: list[str]
) -> subprocess.CompletedProcess[str]:
    built.append(tag)
    return _run(
        [
            "docker",
            "build",
            "--progress=plain",
            "--no-cache",
            *options,
            "-f",
            str(dockerfile),
            "-t",
            tag,
            str(context),
        ],
        timeout=BUILD_TIMEOUT_SECONDS,
    )


def _worker_build(context: Path, tag: str, built: list[str]) -> subprocess.CompletedProcess[str]:
    return _build(
        context,
        tag,
        "--target",
        STAGE,
        dockerfile=context / "deploy" / WORKER_DOCKERFILE.name,
        built=built,
    )


def test_the_worker_wheels_stage_passes_the_delivered_wheel(
    built: list[str], tmp_path: Path
) -> None:
    """(а) Честный каталог колёс — стадия собирается, сверка печатает «OK»."""
    context = worker_context(tmp_path, tamper=False)
    result = _worker_build(context, f"{PROBE_REPOSITORY}:12.1-04-worker", built)
    assert result.returncode == 0, f"честное колесо: код {result.returncode}\n{_tail(result)}"
    assert "verify-wheels: OK" in result.stdout + result.stderr, _tail(result)


def test_a_same_name_engine_wheel_with_other_bytes_fails_the_worker_build(
    built: list[str], tmp_path: Path
) -> None:
    """(а-подмена) Один байт колеса движка изменён — сборка падает и называет колесо."""
    context = worker_context(tmp_path, tamper=True)
    result = _worker_build(context, f"{PROBE_REPOSITORY}:12.1-04-worker-tampered", built)
    output = result.stdout + result.stderr
    assert result.returncode != 0 and ENGINE_WHEEL in output, (
        f"подменённое колесо движка: код {result.returncode}, имя в выводе — "
        f"{ENGINE_WHEEL in output}. Сверка не роняет сборку (T-12.1-04-01).\n{_tail(result)}"
    )


def test_without_the_check_the_tampered_wheel_passes_the_stage(
    built: list[str], tmp_path: Path
) -> None:
    """(а′) Канарейка: без строки сверки то же подменённое колесо стадию проходит."""
    text = WORKER_DOCKERFILE.read_text("utf-8")
    assert text.count(CHECK_LINE) == 1, f"строки «{CHECK_LINE}» в Dockerfile воркера нет"
    context = worker_context(tmp_path, tamper=True, dockerfile=text.replace(CHECK_LINE, ""))
    result = _worker_build(context, f"{PROBE_REPOSITORY}:12.1-04-worker-unchecked", built)
    assert result.returncode == 0, (
        "без сверки стадия всё равно падает — (а-подмена) доказывала бы не сверку.\n"
        f"{_tail(result)}"
    )


def test_a_tampered_layer_wheel_fails_the_layer_build_at_the_check(
    built: list[str], tmp_path: Path
) -> None:
    """(б) ``dist/`` с подменённым колесом слоя — отказ сверки с именем файла, до установки."""
    context = layer_context(tmp_path / "layer", tamper=True)
    result = _build(
        context,
        f"{PROBE_REPOSITORY}:12.1-04-layer-tampered",
        "--build-arg",
        f"BASE={PLAIN_BASE}",
        dockerfile=context / "Dockerfile",
        built=built,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0 and LAYER_WHEEL in output, (
        f"подменённое колесо слоя: код {result.returncode}, имя в выводе — {LAYER_WHEEL in output}"
        f"\n{_tail(result)}"
    )
    assert INSTALL_MARK not in output.split("verify-wheels", maxsplit=1)[-1], (
        f"сборка дошла до установки слоя — отказ не на сверке\n{_tail(result)}"
    )


def test_an_honest_layer_dist_installs_over_the_skeleton_image(
    built: list[str], tmp_path: Path
) -> None:
    """(б′) Честный ``dist/`` поверх образа скелета — код 0, установка ``--no-index`` как прежде."""
    present = _run(["docker", "image", "inspect", SKELETON_BASE], timeout=RUN_TIMEOUT_SECONDS)
    if present.returncode != 0:
        pytest.skip(f"образа {SKELETON_BASE} нет — база слоя не собирается этим узлом")
    context = layer_context(tmp_path / "layer", tamper=False)
    result = _build(
        context,
        f"{PROBE_REPOSITORY}:12.1-04-layer",
        "--build-arg",
        f"BASE={SKELETON_BASE}",
        dockerfile=context / "Dockerfile",
        built=built,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"честный dist/: код {result.returncode}\n{_tail(result)}"
    assert "verify-wheels: OK" in output and "No broken requirements found." in output, _tail(
        result
    )
