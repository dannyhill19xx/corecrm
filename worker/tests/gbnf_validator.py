"""Хелпер CI-конвейера GBNF: docker-образ валидатора как кеш (тестовое дерево).

Модуль НЕ продуктовый код: он живёт в ``worker/tests/`` и обслуживает ровно
один сьют — ``test_gbnf_pipeline.py``. Три решения, действующие здесь:

1. **Кеш валидатора = docker-ОБРАЗ** ``corecrm-gbnf-validator:<sha8>``, где
   sha8 — первые 8 символов ``ARG LLAMA_CPP_COMMIT``, ПРОЧИТАННОГО из
   ``deploy/Dockerfile.llama`` (единственный источник версии, D-11/Pattern 4).
   Бинарь линуксовый и на Windows-хосте исполним только через ``docker run``,
   поэтому образ-как-кеш честнее файла в var/tools/: смена ревизии контура
   меняет тег, и устаревший кеш промахивается by construction.

2. **Оракул валидатора — stdout, НЕ exit code**: бинарь возвращает 0 и на
   НЕвалидном входе (RESEARCH § Pitfall 3). Поэтому :func:`validate` отдаёт
   склейку stdout+stderr и НИКОГДА не проверяет код возврата — решает
   вызывающий узел по точным строкам («Failed to initialize llama_grammar»
   печатается в stderr, отсюда склейка).

3. **Retry РОВНО один раз на EOF-класс buildkit** («failed to receive
   status» / «rpc error») — известная стена демона этой машины (deferred
   фазы 3). Второй подряд EOF — уже не случайность: сборка падает громко.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

#: Корень репозитория: worker/tests/gbnf_validator.py → два уровня вверх.
REPO = Path(__file__).resolve().parents[2]

#: Единственный источник версии валидатора — тот же файл, из которого
#: собирается llama-server контура (сверка тег↔sha живёт в нём же).
DOCKERFILE = REPO / "deploy" / "Dockerfile.llama"

IMAGE_NAME = "corecrm-gbnf-validator"

#: Сигнатуры EOF-класса buildkit в stderr — ловим ИМЕННО этот класс, а не
#: любой отказ сборки: ошибка компиляции ретраем не лечится.
_EOF_MARKERS = ("failed to receive status", "rpc error")

#: Сборка компилирует llama.cpp из исходников — это долго и это нормально.
_BUILD_TIMEOUT_S = 5400.0


def read_pinned_sha8() -> str:
    """Первые 8 символов ревизии из строки ``ARG LLAMA_CPP_COMMIT=``.

    Значение нигде не хардкодится: второго объявления ревизии не существует —
    хелпер читает ТО ЖЕ объявление, из которого собирается сервер контура.
    """
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("ARG LLAMA_CPP_COMMIT="):
            return line.split("=", 1)[1].strip()[:8]
    raise RuntimeError(
        f"строка 'ARG LLAMA_CPP_COMMIT=' не найдена в {DOCKERFILE} — "
        "единственный источник версии валидатора исчез (D-11)"
    )


def image_tag() -> str:
    """Тег образа-кеша: имя + sha8 припиненной ревизии."""
    return f"{IMAGE_NAME}:{read_pinned_sha8()}"


def _docker(
    *args: str, timeout: float, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    # Кодировка названа, а `errors="replace"` обязателен (D-10-24): валидатор режет
    # образец побайтно и печатает обрывок многобайтной буквы. Под `PYTHONUTF8=1`
    # чтение кодировкой локали падало `UnicodeDecodeError` (байт 0xd0) в потоке
    # чтения, `stdout` приходил `None`, и два узла стадии C краснели ТОЛЬКО в этой
    # консоли. Правка ЧТЕНИЯ в тесте, не поведения продукта; оракул — ASCII-маркеры.
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=cwd,
    )


def _is_eof_class(stderr: str) -> bool:
    return any(marker in stderr for marker in _EOF_MARKERS)


def _build(tag: str) -> subprocess.CompletedProcess[str]:
    """Build-шаг D-11: сборка стадии validator из ТОГО ЖЕ Dockerfile, что сервер."""
    return _docker(
        "build",
        "--target",
        "validator",
        "-t",
        tag,
        "-f",
        str(DOCKERFILE),
        ".",
        timeout=_BUILD_TIMEOUT_S,
        cwd=REPO,
    )


def ensure_image() -> str | None:
    """Тег готового образа валидатора; ``None`` — только «демон недоступен».

    Семантика исходов честная: нет демона → ``None`` (узлы делают named skip);
    демон жив, образа нет → сборка ЗДЕСЬ (промах кеша — build-шаг, retry ровно
    один раз на EOF-класс); сборка упала при живом демоне → ГРОМКИЙ
    ``RuntimeError``, а не skip — это дефект, зелёным по памяти он не станет.
    """
    try:
        probe = _docker("info", "--format", "{{.ServerVersion}}", timeout=10.0)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0:
        return None

    tag = image_tag()
    if _docker("image", "inspect", tag, timeout=60.0).returncode == 0:
        return tag

    build = _build(tag)
    if build.returncode != 0 and _is_eof_class(build.stderr):
        # Известная стена buildkit (deferred фазы 3): ровно один повтор.
        build = _build(tag)
    if build.returncode != 0:
        raise RuntimeError(
            "docker build валидатора упал при живом демоне — это дефект, не skip:\n"
            + build.stderr[-2000:]
        )
    return tag


def validate(grammar: str, sample: str) -> str:
    """stdout+stderr прогона ``test-gbnf-validator`` над грамматикой и образцом.

    Exit code НАМЕРЕННО не проверяется и не возвращается: бинарь отвечает 0 и
    на невалидном входе — оракул только текст. Файлы пишутся ``write_bytes``:
    образец обязан доехать байт-в-байт (хвостовой ``\\n`` или CRLF сделали бы
    валидный вход невалидным), путь тома нормализуется ``as_posix`` — docker
    CLI на Windows-хосте принимает ``E:/...``-форму.
    """
    tag = image_tag()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "grammar.gbnf").write_bytes(grammar.encode("utf-8"))
        (tmp_path / "sample.txt").write_bytes(sample.encode("utf-8"))
        run = _docker(
            "run",
            "--rm",
            "-v",
            f"{tmp_path.as_posix()}:/g:ro",
            tag,
            "/g/grammar.gbnf",
            "/g/sample.txt",
            timeout=120.0,
        )
    return run.stdout + run.stderr
