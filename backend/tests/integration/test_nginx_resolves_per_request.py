"""D-11-45 (критерий 12 § Phase 12.1) на настоящем nginx: имя ``api`` разрешается на запрос.

Узел формы (``tests/boundary/test_delivery_resolver.py``) читает ``deploy/nginx.conf``
разборщиком. Этот узел спрашивает сам nginx — той версии, на которой собран образ ``web``
(``deploy/Dockerfile.frontend``), — в контейнере, где имени ``api`` нет вовсе
(``--network none``: ни DNS Docker, ни DNS хоста; ответ не зависит от домена поиска машины).

ДОКАЗАТЕЛЬСТВО — РАЗНИЦА ДВУХ ЗАПУСКОВ
--------------------------------------

* ``nginx -t`` с конфигурацией дерева — код 0. Имя в ``proxy_pass`` через переменную при
  старте не разрешается: nginx спросит ``resolver`` при запросе.
* ``nginx -t`` с её копией, где те же четыре ``proxy_pass`` записаны литералом
  ``http://api:8000``, — отказ ``host not found in upstream``. Литерал nginx разрешает при
  старте, и именно так прежний ``web`` держал адрес ``api`` до перезапуска (замер ``11-20``).

Обе конфигурации отличаются только ``proxy_pass``, поэтому зелёный первый запуск при красном
втором — прямое свидетельство «имя разрешается на запрос, а не при старте». Живая проба
критерия (пересоздать ``api`` со сменой адреса и без рестарта ``web`` получить 204 на вход) —
план ``12.1-31`` в окне, где контур поднят.

ОБРАЗ
-----

Базовый образ и путь конфигурации читаются из ``Dockerfile.frontend`` (стадия, которая
копирует ``deploy/nginx.conf``), а не литералом. Узел сеть не трогает и образ не тянет: если
базы нет локально, берётся образ ``web`` поставки (``compose.yaml``, собран этим же
Dockerfile), когда его nginx — той же версии, что тег базы. Нет ни того, ни другого или нет
Docker — пропуск строкой причины.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_delivery_body_limit import NGINX_CONF
from tests.boundary.test_delivery_contract import service_block
from tests.boundary.test_delivery_resolver import API_ADDRESS, UPSTREAM_VARIABLE
from tests.conftest import BACKEND_ROOT

pytestmark = pytest.mark.slow

REPO_ROOT: Final = BACKEND_ROOT.parent
DOCKERFILE: Final = REPO_ROOT / "deploy" / "Dockerfile.frontend"
COMPOSE: Final = REPO_ROOT / "compose.yaml"

#: Путь файла ворот в инструкции ``COPY`` — относительно контекста сборки (корень репозитория).
CONF_IN_CONTEXT: Final = NGINX_CONF.relative_to(REPO_ROOT).as_posix()

#: Сервис ворот в ``compose.yaml``.
WEB_SERVICE: Final = "web"

INSPECT_TIMEOUT_SECONDS: Final = 60
RUN_TIMEOUT_SECONDS: Final = 120

#: Строка ``nginx -t`` об успехе и об имени, которого нет (``ngx_parse_url`` → ``getaddrinfo``).
TEST_PASSED: Final = "test is successful"
HOST_NOT_FOUND: Final = "host not found in upstream"

_LITERAL_PROXY: Final = re.compile(rf"(proxy_pass\s+){re.escape(UPSTREAM_VARIABLE)}")
_NGINX_TAG: Final = re.compile(r"nginx:(\d+\.\d+)(?:[.-]|$)")


def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    # Аргументы собираются из констант модуля и путей дерева, а не из внешнего ввода.
    return subprocess.run(
        argv,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def gate_stage(dockerfile: str) -> tuple[str, str]:
    """``(базовый образ, путь в образе)`` стадии, которая копирует файл ворот."""
    base: str | None = None
    found: list[tuple[str, str]] = []
    for line in dockerfile.splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        instruction = words[0].upper()
        arguments = [word for word in words[1:] if not word.startswith("--")]
        if instruction == "FROM":
            base = arguments[0]
        elif instruction == "COPY" and CONF_IN_CONTEXT in arguments[:-1]:
            assert base is not None, f"COPY {CONF_IN_CONTEXT} до первой FROM"
            found.append((base, arguments[-1]))
    assert len(found) == 1, (
        f"{DOCKERFILE.name}: файл ворот {CONF_IN_CONTEXT} копируется {len(found)} раз, ожидался "
        f"один — узлу не из чего взять образ"
    )
    return found[0]


def _web_image() -> str:
    """Образ ``web`` из ``compose.yaml``; сервис обязан собираться ``Dockerfile.frontend``.

    ``compose.yaml`` читается текстом, блок сервиса — по отступу (``service_block`` гейта
    поставки): PyYAML не объявлен зависимостью, и узел на нём не стоит.
    """
    block = "\n".join(service_block(COMPOSE.read_text("utf-8"), WEB_SERVICE))
    built_by = re.findall(r"^\s+dockerfile:\s*(\S+)\s*$", block, re.MULTILINE)
    images = re.findall(r"^\s+image:\s*(\S+)\s*$", block, re.MULTILINE)
    assert built_by == [DOCKERFILE.relative_to(REPO_ROOT).as_posix()], (
        f"сервис {WEB_SERVICE} собирается {built_by}, а не {DOCKERFILE.name}"
    )
    assert len(images) == 1, f"у сервиса {WEB_SERVICE} образов {images}, ожидался один"
    return images[0]


def _image_env(image: str) -> dict[str, str] | None:
    """Окружение образа; ``None`` — образа нет локально."""
    inspect = _run(
        ["docker", "image", "inspect", "--format", "{{json .Config.Env}}", image],
        timeout=INSPECT_TIMEOUT_SECONDS,
    )
    if inspect.returncode != 0:
        return None
    pairs: list[str] = json.loads(inspect.stdout) or []
    return dict(pair.split("=", 1) for pair in pairs if "=" in pair)


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker не найден в PATH — nginx запускать негде (состояние машины)"
    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"демон Docker не отвечает: {exc}"
    if info.returncode != 0:
        return (
            "демон Docker не запущен — это состояние машины, а не дефект ворот. "
            f"Ответ docker info: {info.stderr.strip() or info.stdout.strip()}"
        )
    return None


@pytest.fixture(scope="module")
def gate_image() -> tuple[str, str]:
    """``(образ с nginx поставки, путь конфигурации в нём)``; без Docker или образа — пропуск."""
    base, target = gate_stage(DOCKERFILE.read_text("utf-8"))
    tag = _NGINX_TAG.match(base)
    assert tag is not None, f"{DOCKERFILE.name}: база ворот {base!r} — не тег nginx с версией"
    version = tag.group(1)

    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)

    refused: list[str] = []
    for image in (base, _web_image()):
        env = _image_env(image)
        if env is None:
            refused.append(f"{image} — нет локально")
            continue
        found = env.get("NGINX_VERSION", "")
        if not found.startswith(f"{version}."):
            refused.append(f"{image} — nginx {found or '?'}, а ворота собираются на {base}")
            continue
        return image, target
    pytest.skip(
        f"нет образа с nginx {version}: {'; '.join(refused)}. Узел сеть не трогает — "
        f"`docker pull {base}` или `docker compose build {WEB_SERVICE}`"
    )


def _nginx_test(image: str, target: str, conf: Path) -> subprocess.CompletedProcess[str]:
    """``nginx -t`` с ``conf`` вместо конфигурации образа, в контейнере без сети."""
    return _run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{conf.resolve()}:{target}:ro",
            image,
            "nginx",
            "-t",
        ],
        timeout=RUN_TIMEOUT_SECONDS,
    )


def _tail(result: subprocess.CompletedProcess[str]) -> str:
    lines = (result.stdout + result.stderr).strip().splitlines()
    return "\n".join(lines[-6:])


def test_the_gate_starts_where_the_name_api_does_not_resolve(
    gate_image: tuple[str, str],
) -> None:
    """N1. Конфигурация дерева проходит ``nginx -t`` без имени ``api``: при старте его не ищут."""
    image, target = gate_image
    result = _nginx_test(image, target, NGINX_CONF)
    assert result.returncode == 0 and TEST_PASSED in result.stdout + result.stderr, (
        f"nginx -t ({image}, без сети) отказал конфигурации deploy/nginx.conf с кодом "
        f"{result.returncode}: ворота разрешают имя при старте — после пересоздания api "
        f"web держал бы прежний адрес (D-11-45).\n{_tail(result)}"
    )


def test_the_literal_proxy_pass_is_refused_at_start(
    gate_image: tuple[str, str], tmp_path: Path
) -> None:
    """N2. Канарейка: те же байты с литералом в ``proxy_pass`` — nginx отказывает при старте.

    Без неё N1 зелен и у nginx, который не разрешает имён вовсе: тогда разница «переменная
    против литерала» не была бы ничем доказана.
    """
    image, target = gate_image
    static, replaced = _LITERAL_PROXY.subn(rf"\g<1>{API_ADDRESS}", NGINX_CONF.read_text("utf-8"))
    assert replaced == 4, f"канарейка вернула литерал в {replaced} proxy_pass, ожидалось 4"
    canary = tmp_path / "default.conf"
    canary.write_bytes(static.encode("utf-8"))

    result = _nginx_test(image, target, canary)
    assert result.returncode != 0 and HOST_NOT_FOUND in result.stdout + result.stderr, (
        f"nginx -t ({image}, без сети) с литералом {API_ADDRESS} в proxy_pass: код "
        f"{result.returncode} без «{HOST_NOT_FOUND}» — контейнер узла разрешает имя api, и N1 "
        f"ничего не доказывает.\n{_tail(result)}"
    )


def test_the_stage_reader_finds_the_gate_copy() -> None:
    """Канарейка чтения Dockerfile: стадия ворот — та, что копирует файл, а не первая FROM."""
    text = (
        "FROM node:24-alpine AS build\nCOPY frontend/ ./\n"
        f"# COPY {CONF_IN_CONTEXT} /nowhere\n"
        "FROM --platform=linux/amd64 nginx:1.29-alpine AS runtime\n"
        f"COPY {CONF_IN_CONTEXT} /etc/nginx/conf.d/default.conf\n"
        "COPY --from=build /app/frontend/dist /usr/share/nginx/html\n"
    )
    assert gate_stage(text) == ("nginx:1.29-alpine", "/etc/nginx/conf.d/default.conf")
    assert gate_stage(DOCKERFILE.read_text("utf-8"))[1] == "/etc/nginx/conf.d/default.conf"
    with pytest.raises(AssertionError):
        gate_stage("FROM nginx:1.29-alpine\n")
