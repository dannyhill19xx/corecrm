"""Глагол ``bin/corecrm weights check|verify`` и сервис ``weights`` (критерий 7 § Phase 12.1).

План ``12.1-20``. Одно имя на обе проверки весов во всех местах — ``weights``: ``corecrm weights
check|verify`` в образе, ``bin/corecrm weights check|verify`` в обёртке, строка ``up`` «не подняты:
… — нет весов (bin/corecrm weights check)» и RUNBOOK (раздел «Веса поставки»).

* **Сервис ``weights``** — одноразовый, под профилем ``tools`` (``up`` его не поднимает), образ
  процессов бэкенда (там манифест — ``/etc/corecrm/hardware-profile.toml``), каталог весов
  смонтирован ТЕМ ЖЕ способом, что у ``llm`` и ``worker``: ``${CORECRM_MODELS_DIR:-./models}``
  подставляет compose, ``.env`` читается сам. Прежняя проверка обёртки смотрела в
  ``$ROOT_DIR/models`` мимо ``.env`` — это лечение ``D-12-37`` в обёртке. Зависимостей нет: проверке
  весов не нужны ни база, ни сеть.
* **Глагол обёртки** идёт ``dc run --rm`` сервисом ``weights`` с журналом одноразового глагола
  (форма ``12.1-01``); иной подглагол — отказ строкой и код 2, до docker.

Узлы глагола исполняют настоящую обёртку с подменённым ``docker`` (форма
``test_one_shot_journal_wrapper``); узлы сервиса читают ``compose.yaml`` текстом.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_background_passes_run import argv_of
from tests.boundary.test_delivery_contract import COMPOSE, service_block, without_comments
from tests.boundary.test_one_shot_journal_wrapper import (
    MOUNT,
    _host,
    _install,
    _msys_of_runs,
    _pairs,
    _runs,
    _verb_run,
    run_wrapper,
)

#: Каталог весов в контейнере — тот же, куда его монтируют ``llm`` и ``worker``.
MODELS_MOUNT: Final = "/models"

#: Строка монтажа весов: одна и та же у ``llm``, ``worker`` и ``weights``.
MODELS_VOLUME: Final = '- "${CORECRM_MODELS_DIR:-./models}:/models:ro"'


def _block(service: str) -> list[str]:
    text = COMPOSE.read_text("utf-8")
    return [line.strip() for line in without_comments(service_block(text, service))]


@pytest.mark.parametrize("sub", ["check", "verify"])
def test_both_subverbs_run_in_the_weights_service_with_the_run_journal(
    tmp_path: Path, sub: str
) -> None:
    """``bin/corecrm weights <подглагол>`` → ``dc run --rm … weights corecrm weights <подглагол>
    --models-dir /models``: монтаж журнала и обе его переменные, пути без перезаписи Git Bash."""
    root = _install(tmp_path)
    result, calls = run_wrapper(tmp_path, root, ["weights", sub])
    assert result.returncode == 0, result.stderr[-2000:]
    run = _verb_run(calls, f"weights {sub}")
    start = run.index("corecrm")
    assert run[start - 1] == "weights", f"глагол идёт не сервисом weights: {run}"
    assert run[start:] == ["corecrm", "weights", sub, "--models-dir", MODELS_MOUNT], run
    host = _host(root / "journal")
    assert f"{host}:{MOUNT}" in _pairs(run, "-v"), run
    assert f"CORECRM_RUN_JOURNAL_DIR={MOUNT}" in _pairs(run, "-e"), run
    assert f"CORECRM_RUN_JOURNAL_SHOWN={host}" in _pairs(run, "-e"), run
    assert _msys_of_runs(calls) == {"msys=1"}, "Git Bash переписал бы /models в путь своего дерева"


@pytest.mark.parametrize(
    "argv",
    [["weights"], ["weights", "fetch"], ["weights", "check", "--models-dir", "/elsewhere"]],
    ids=["no-subverb", "unknown", "extra-argument"],
)
def test_anything_but_check_or_verify_is_refused_with_code_2_before_docker(
    tmp_path: Path, argv: list[str]
) -> None:
    """Иной подглагол или лишний аргумент — строка с обоими именами и код 2; ``dc run`` не зовётся.
    Каталог весов задаёт compose, и второго способа его назвать у обёртки нет."""
    root = _install(tmp_path)
    result, calls = run_wrapper(tmp_path, root, argv)
    assert result.returncode == 2, (result.returncode, result.stderr)
    assert "check" in result.stderr and "verify" in result.stderr, result.stderr
    assert not _runs(calls), _runs(calls)


def test_the_help_of_the_wrapper_names_the_verb(tmp_path: Path) -> None:
    """Справка — шапка файла обёртки: глагол назван там вместе с обоими подглаголами."""
    root = _install(tmp_path)
    result, _calls = run_wrapper(tmp_path, root, ["help"])
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if "bin/corecrm weights" in line]
    assert len(lines) == 1 and "check" in lines[0] and "verify" in lines[0], result.stdout


def test_the_weights_service_is_a_tools_one_shot_with_the_weights_mounted_like_llm_and_worker() -> (
    None
):
    """``weights``: профиль ``tools``, образ процессов бэкенда, без зависимостей и сети, каталог
    весов на чтение той же строкой, что у ``llm`` и ``worker``, команда — ``weights check``."""
    block = _block("weights")
    assert block, "сервиса weights в compose.yaml нет"
    assert 'profiles: ["tools"]' in block, block
    assert "image: *backend-image" in block and "pull_policy: never" in block, block
    assert 'restart: "no"' in block and "network_mode: none" in block, block
    assert not any(line.startswith(("depends_on:", "secrets:", "build:")) for line in block), block
    text = COMPOSE.read_text("utf-8")
    assert argv_of(service_block(text, "weights"), "command") == [
        "corecrm",
        "weights",
        "check",
        "--models-dir",
        MODELS_MOUNT,
    ]
    for service in ("llm", "worker", "weights"):
        assert MODELS_VOLUME in _block(service), f"{service}: каталог весов смонтирован иначе"


def test_the_wrapper_no_longer_guesses_the_weights_directory() -> None:
    """Прежняя проверка смотрела в ``$ROOT_DIR/models`` мимо ``.env`` (``D-12-37``): обёртка больше
    не называет каталог весов сама — его подставляет compose в сервисе ``weights``."""
    wrapper = (Path(COMPOSE).parent / "bin" / "corecrm").read_text("utf-8")
    code = "\n".join(without_comments(wrapper.splitlines()))
    assert "warn_if_no_weights" not in code
    assert "MODELS_DIR=" not in code and "$ROOT_DIR/models" not in code


#: Раздел RUNBOOK, который называет шаг весов установки и строку `up`.
RUNBOOK: Final = Path(COMPOSE).parent / "docs" / "RUNBOOK.md"
WEIGHTS_SECTION: Final = "## Веса поставки"


def _runbook_weights() -> str:
    text = RUNBOOK.read_text("utf-8")
    parts = text.split(f"\n{WEIGHTS_SECTION}\n")
    assert len(parts) == 2, f"раздела «{WEIGHTS_SECTION[3:]}» в RUNBOOK не один: {len(parts) - 1}"
    return parts[1].split("\n## ", 1)[0]


def test_the_runbook_names_the_same_two_calls_and_the_same_line_of_up() -> None:
    """Одно имя глагола во всех местах: RUNBOOK называет ``bin/corecrm weights verify`` шагом
    установки (код 0), ``bin/corecrm weights check`` — «чего не хватает», и строку ``up`` — тем
    хвостом, который печатает обёртка."""
    section = _runbook_weights()
    for call in ("bin/corecrm weights verify", "bin/corecrm weights check"):
        assert call in section, f"раздел не называет {call}"
    wrapper = (Path(COMPOSE).parent / "bin" / "corecrm").read_text("utf-8")
    shown = [line for line in wrapper.splitlines() if 'info "не подняты: ' in line]
    assert len(shown) == 1, shown
    head, tail = shown[0].split('info "', 1)[1].rstrip('"').split("$skipped")
    assert head in section and tail in section, (head, tail)
    assert "[weights." in section and "deploy/hardware-profile.toml" in section
