"""D-11-50 (критерий 18 § Phase 12.1) на сборке: стадия ``tessdata`` без хопа ``github.com``.

Узел формы (``tests/boundary/test_tessdata_source.py``) читает ``deploy/Dockerfile.worker``.
Этот узел собирает ОДНУ стадию — ``--target tessdata`` — и спрашивает собранный образ, какой
файл в нём лежит. Остальные стадии воркера (компиляция ``llama-cpp-python``) не собираются.

ПЯТЬ СБОРОК
-----------

(а) ``--add-host github.com:127.0.0.1`` — перенаправляющий хоп недоступен, как 2026-11-08
    (``D-11-50``), а файл всё равно приезжает с адреса содержимого: код 0, sha256 файла в
    образе — пин.
(а′) Канарейка (а): тот же запрет хопа, но адрес по умолчанию подменён прежним
    ``github.com/…/raw/…`` — сборка обязана упасть. Без неё (а) зелена и при ``--add-host``,
    который ничего не перекрывает.
(б) Локальный файл оператора и ``--network=none``: код 0, тот же sha256. Файл — копия,
    вынутая из образа (а), и кладётся во временную копию контекста, а не в дерево.
(в) Неверный пин (64 нуля) — сборка падает, в выводе ``FAILED``.
(г) Подменённый файл оператора (один байт) при верном пине — сборка падает, ``FAILED``:
    файл из каталога сверяется тем же пином, что скачанный (T-12.1-03-01).

КОНТЕКСТ
--------

Каждая сборка идёт на временной копии контекста: ``deploy/Dockerfile.worker``,
``.dockerignore`` дерева и каталог ``deploy/tessdata/`` дерева БЕЗ ``*.traineddata``
(файл оператора кладёт сам узел — в (б)–(г)). Стадия читает из контекста только этот
каталог, поэтому всё дерево не копируется. Так (а) доказывает именно загрузку, даже
если оператор держит свой файл в дереве.

ЧЕГО ``--network=none`` НЕ ЗАКРЫВАЕТ
------------------------------------

Ключ отнимает сеть у инструкций ``RUN``. Метаданные базового образа (``FROM``) спрашивает
демон, а не стадия, — это сеть сборщика, а не стадии. Утверждение (б) — «стадия получает
файл без сети», а не «поставка собирается без сети вовсе» (критерий 18 это прямо
оставляет профилю поставки, соседство с критерием 7).

Каждая сборка — ``--no-cache``: шаг ``RUN`` исполняется заново, а не берётся из кэша
прежнего прогона, иначе (б) мог бы «пройти без сети», не исполнив ничего. Образы проб
(``corecrm-probe-tessdata:*``) удаляются в ``finally``; теги ``:local`` узел не трогает.
После модуля — ``docker builder prune -af`` (правило машины, не узла).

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

from tests.boundary.test_tessdata_source import (
    DOCKERFILE,
    DOCKERIGNORE,
    LOCAL_DIR,
    PINNED_SHA256,
    REPO_ROOT,
    STAGE,
    TARGET,
)

pytestmark = pytest.mark.slow

#: Репозиторий проб; теги — по сборке. ``:local`` этим модулем не создаётся и не удаляется.
PROBE_REPOSITORY: Final = "corecrm-probe-tessdata"
NETWORK_TAG: Final = f"{PROBE_REPOSITORY}:12.1-03"
LOCAL_TAG: Final = f"{PROBE_REPOSITORY}:12.1-03-local"

#: Размер файла тега 4.1.0 — измерен планом ``08-05``; отличает tessdata_best от tessdata_fast.
PINNED_SIZE: Final = 15_301_764

#: Прежний адрес — перенаправление, чей 504 уронил сборку 2026-11-08.
OLD_URL: Final = "https://github.com/tesseract-ocr/tessdata_best/raw/4.1.0/rus.traineddata"

#: Хоп недоступен: имя ведёт на петлю, где порт 443 никто не слушает.
BLOCK_GITHUB: Final = ("--add-host", "github.com:127.0.0.1")
NO_NETWORK: Final = ("--network=none",)

WRONG_PIN: Final = "0" * 64

#: ``sha256sum -c`` о несовпадении; ``URLError`` — отказ загрузки ``urllib``.
CHECK_FAILED: Final = "FAILED"
DOWNLOAD_REFUSED: Final = "URLError"

BUILD_TIMEOUT_SECONDS: Final = 600
RUN_TIMEOUT_SECONDS: Final = 120

_CONTEXT_FILES: Final = ("README.md", ".gitkeep")


def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    # Аргументы собираются из констант модуля и путей дерева/tmp, а не из внешнего ввода.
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


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker не найден в PATH — стадию tessdata собирать нечем (состояние машины)"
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


def build_context(root: Path, operator_file: bytes | None) -> Path:
    """Временный контекст: Dockerfile, ``.dockerignore`` и каталог оператора дерева.

    ``operator_file`` — байты ``rus.traineddata`` оператора; ``None`` — каталог без файла,
    стадия пойдёт в сеть.
    """
    deploy = root / "deploy"
    local = deploy / LOCAL_DIR.name
    local.mkdir(parents=True)
    shutil.copyfile(DOCKERFILE, deploy / DOCKERFILE.name)
    shutil.copyfile(DOCKERIGNORE, root / DOCKERIGNORE.name)
    for name in _CONTEXT_FILES:
        shutil.copyfile(LOCAL_DIR / name, local / name)
    if operator_file is not None:
        (local / "rus.traineddata").write_bytes(operator_file)
    return root


def _build(
    context: Path, tag: str, *options: str, built: list[str]
) -> subprocess.CompletedProcess[str]:
    """``docker build --target tessdata`` на контексте; тег записывается к уборке ДО сборки."""
    built.append(tag)
    return _run(
        [
            "docker",
            "build",
            "--progress=plain",
            "--no-cache",
            "--target",
            STAGE,
            *options,
            "-f",
            str(context / "deploy" / DOCKERFILE.name),
            "-t",
            tag,
            str(context),
        ],
        timeout=BUILD_TIMEOUT_SECONDS,
    )


def _tail(result: subprocess.CompletedProcess[str], lines: int = 12) -> str:
    return "\n".join((result.stdout + result.stderr).strip().splitlines()[-lines:])


def _sha256_in_image(tag: str) -> str:
    """``sha256sum`` файла набора внутри образа — команда плана, без сети."""
    show = _run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sha256sum", tag, TARGET],
        timeout=RUN_TIMEOUT_SECONDS,
    )
    assert show.returncode == 0, f"sha256sum в {tag}: {show.stderr.strip()}"
    return show.stdout.split()[0]


def _file_from_image(tag: str) -> bytes:
    """Байты файла набора из образа: двоичный поток ``cat``, контейнер ``--rm``."""
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "cat", tag, TARGET],
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=RUN_TIMEOUT_SECONDS,
        check=False,
    )
    assert out.returncode == 0, f"cat {TARGET} в {tag}: {out.stderr[-400:]!r}"
    return out.stdout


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


@pytest.fixture(scope="module")
def downloaded(
    built: list[str], tmp_path_factory: pytest.TempPathFactory
) -> tuple[subprocess.CompletedProcess[str], bytes]:
    """Сборка (а): хоп ``github.com`` недоступен; итог и байты файла из образа."""
    context = build_context(tmp_path_factory.mktemp("tessdata-network"), None)
    result = _build(context, NETWORK_TAG, *BLOCK_GITHUB, built=built)
    assert result.returncode == 0, (
        f"сборка стадии {STAGE} при недоступном github.com — код {result.returncode}: "
        f"файл не приехал с адреса содержимого (D-11-50).\n{_tail(result)}"
    )
    return result, _file_from_image(NETWORK_TAG)


def test_the_stage_builds_while_github_is_unreachable(
    downloaded: tuple[subprocess.CompletedProcess[str], bytes],
) -> None:
    """(а) Без хопа ``github.com`` стадия собирается, и в образе — файл с пином."""
    _, payload = downloaded
    assert _sha256_in_image(NETWORK_TAG) == PINNED_SHA256
    assert hashlib.sha256(payload).hexdigest() == PINNED_SHA256
    assert len(payload) == PINNED_SIZE, f"размер {len(payload)}, ожидался {PINNED_SIZE}"


def test_the_old_address_fails_under_the_same_block(built: list[str], tmp_path: Path) -> None:
    """(а′) Канарейка: прежний адрес при том же ``--add-host`` — отказ загрузки.

    Без неё (а) зелена и тогда, когда ``--add-host`` до шага ``RUN`` не доходит, то есть
    «хоп недоступен» ничем не доказано.
    """
    context = build_context(tmp_path, None)
    result = _build(
        context,
        f"{PROBE_REPOSITORY}:12.1-03-old-url",
        *BLOCK_GITHUB,
        "--build-arg",
        f"TESSDATA_RUS_URL={OLD_URL}",
        built=built,
    )
    assert result.returncode != 0 and DOWNLOAD_REFUSED in result.stdout + result.stderr, (
        f"прежний адрес {OLD_URL} при github.com → 127.0.0.1: код {result.returncode} без "
        f"«{DOWNLOAD_REFUSED}» — запрет хопа не действует, и (а) ничего не доказывает.\n"
        f"{_tail(result)}"
    )


def test_the_operator_file_builds_without_network(
    downloaded: tuple[subprocess.CompletedProcess[str], bytes], built: list[str], tmp_path: Path
) -> None:
    """(б) Файл оператора в контексте — стадия собирается без сети, тот же sha256."""
    _, payload = downloaded
    context = build_context(tmp_path, payload)
    result = _build(context, LOCAL_TAG, *NO_NETWORK, built=built)
    assert result.returncode == 0, (
        f"сборка стадии {STAGE} с файлом оператора и --network=none — код "
        f"{result.returncode}: стадия ходит в сеть, хотя файл лежит в контексте.\n{_tail(result)}"
    )
    assert _sha256_in_image(LOCAL_TAG) == PINNED_SHA256


def test_a_wrong_pin_fails_the_build_loudly(
    downloaded: tuple[subprocess.CompletedProcess[str], bytes], built: list[str], tmp_path: Path
) -> None:
    """(в) Пин из 64 нулей — сборка падает строкой ``FAILED``."""
    _, payload = downloaded
    context = build_context(tmp_path, payload)
    result = _build(
        context,
        f"{PROBE_REPOSITORY}:12.1-03-wrong-pin",
        *NO_NETWORK,
        "--build-arg",
        f"TESSDATA_RUS_SHA256={WRONG_PIN}",
        built=built,
    )
    assert result.returncode != 0 and CHECK_FAILED in result.stdout + result.stderr, (
        f"неверный пин: код {result.returncode}, «{CHECK_FAILED}» в выводе — "
        f"{CHECK_FAILED in result.stdout + result.stderr}. Сверка не роняет сборку.\n"
        f"{_tail(result)}"
    )


def test_a_tampered_operator_file_fails_the_build(
    downloaded: tuple[subprocess.CompletedProcess[str], bytes], built: list[str], tmp_path: Path
) -> None:
    """(г) Файл оператора с одним изменённым байтом при верном пине — ``FAILED``."""
    _, payload = downloaded
    tampered = bytearray(payload)
    tampered[len(tampered) // 2] ^= 0xFF
    context = build_context(tmp_path, bytes(tampered))
    result = _build(context, f"{PROBE_REPOSITORY}:12.1-03-tampered", *NO_NETWORK, built=built)
    assert result.returncode != 0 and CHECK_FAILED in result.stdout + result.stderr, (
        f"подменённый файл оператора: код {result.returncode} — файл из каталога прошёл "
        f"мимо сверки sha256 (T-12.1-03-01).\n{_tail(result)}"
    )


def test_the_context_copy_carries_no_operator_file_from_the_tree(tmp_path: Path) -> None:
    """Канарейка контекста: копия без файла оператора не несёт его, даже если он есть в дереве."""
    context = build_context(tmp_path, None)
    names = sorted(path.name for path in (context / "deploy" / LOCAL_DIR.name).iterdir())
    assert names == sorted(_CONTEXT_FILES), names
    with_file = build_context(tmp_path / "with", b"x")
    assert (with_file / "deploy" / LOCAL_DIR.name / "rus.traineddata").read_bytes() == b"x"
