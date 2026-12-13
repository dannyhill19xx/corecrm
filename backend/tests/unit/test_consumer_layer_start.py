"""``D-12-18`` (план ``12-13``): сломанный слой роняет СТАРТ потребителя канала, а не его сообщение.

Контракт ``12-11``: процесс со сломанным слоем не стартует (отказ
``LayerContractError`` липкий, его поднимает ``load_all()``). Шина грузит слой только
в ``handler_for``, а потребители каналов шину не трогают вовсе. С плана ``12-13``
каждый из них зовёт :func:`~corecrm.app.identity_keys.canonicalizer_for` — то есть
грузит слой сам, через ``layer_registry()``, — но на ПЕРВОМ ПОИСКЕ идентичности.
Сломанный слой всплыл бы там: внутри обработки сообщения, в локализации отказа
``11-24`` (строка журнала контура и пауза), и так на каждом сообщении, пока процесс
жив. Лечение — один вызов ``layer_registry()`` на старте каждого такого потребителя.

**Шесть потребителей, а не четыре из записи находки.** Перепись по месту поиска:

* ``ingest`` — ``mail.ingest.process_one`` (почта и Sent-скан);
* ``tgingest`` — ``messenger.ingest.record_message`` (входящие);
* ``tgsend`` — ``record_message`` зеркала отправленного (``cli._tgsend_record``);
* ``ari`` — ``telephony.ingest.record_call_event``;
* ``importparse`` — ``imports.match.match_rows``;
* ``transcribe`` — ``telephony.recording.speakers_of`` (``adapters/stt_consumer``).

Запись ``D-12-18`` называла четыре; её же лечение — «каждый потребитель, который
зовёт ``canonicalizer_for``», и двое пропущенных зовут его тем же путём. Шестое
место поиска (адресат ``email.send``) живёт в процессе API, который грузит реестр
команд — и слой — при сборке роутера.

**Седьмой — ``agent`` (WR-D02 ревью фазы 12).** Перепись по ``canonicalizer_for`` его
пропустила: агент доходит до слоя через ``layer_tools()`` (права хода) и ``handler_for``
шины, и тоже только на первом триггере, где сломанный слой стал бы отказом
``unexpected``, строкой журнала контура и перевыдачей триггера по кругу. Перепись —
по процессам, доходящим до ЛЮБОГО читателя ``layer_registry()``; ``docparse``,
``relay`` и ``sweep`` до них не доходят.

**Прибор — настоящий ``.dist-info`` во временном каталоге** (``12-11``): дистрибутив
образца со сломанной реализацией точки (вызвать её нельзя, форма L14). Ребёнок —
``corecrm <потребитель>`` без базы: без отказа слоя он дошёл бы до своей
конфигурации и вышел ``EX_CONFIG`` (78). Окружение ребёнка очищено от
``VIRTUAL_ENV``, чужого ``PYTHONPATH`` и всех ``CORECRM_*``: ни один ребёнок не
доходит до базы разработки. ``PYTHONIOENCODING`` ПРИСВАИВАЕТСЯ (``D-12-01``).

**Контроль** — рабочий образец на том же месте: старт не отказывает и доходит до
своей конфигурации (78), строки ``LayerContractError`` нет.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

from tests.unit.test_layer_loader import (
    CANONICALIZE,
    REFUSAL,
    Layer,
    install,
    refusal_of,
    sample_files,
)

#: Процессы, доходящие до читателей реестров слоя (перепись — в докстроке модуля),
#: и аргументы старта: ``--once`` там, где он есть.
CONSUMERS: Final[dict[str, tuple[str, ...]]] = {
    "ingest": ("ingest", "--once"),
    "tgingest": ("tgingest", "--once"),
    "tgsend": ("tgsend", "--once"),
    "ari": ("ari",),
    "importparse": ("importparse", "--once"),
    "transcribe": ("transcribe",),
    "agent": ("agent",),
}

#: Отказ конфигурации процесса (``cli._EX_CONFIG``) — литералом: узел читает
#: поведение процесса, а не константу модуля.
EX_CONFIG: Final = 78

TIMEOUT_SECONDS: Final = 120

#: Образец, реализацию точки которого вызвать нельзя (форма L14 ``12-11``).
BROKEN: Final = Layer(
    files={
        "sample_layer/__init__.py": "",
        "sample_layer/canonicalize.py": 'PHONE_RU = "не функция"\n',
    },
    points={CANONICALIZE: {"sample.phone_ru": "sample_layer.canonicalize:PHONE_RU"}},
)


def clean_env(path: str, **extra: str) -> dict[str, str]:
    """Окружение ребёнка: без ``VIRTUAL_ENV``, чужого ``PYTHONPATH`` и всех ``CORECRM_*``.

    ``PYTHONPATH`` — ровно ``path`` (каталог с установленным слоем или пусто);
    ``PYTHONIOENCODING`` присваивается (``D-12-01``); ``extra`` — то, что ребёнку
    нужно сверх этого (DSN прикладной роли в узле процесса приёма).
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"VIRTUAL_ENV", "PYTHONPATH", "TEST_DATABASE_URL"}
        and not key.startswith("CORECRM_")
    }
    env["PYTHONIOENCODING"] = "utf-8"
    if path:
        env["PYTHONPATH"] = path
    env.update(extra)
    return env


def run_clean(cwd: Path, code: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Ребёнок-интерпретатор проекта ``python -c code`` в каталоге ``cwd``.

    Каталог — временный: ``.env`` дерева разработки ребёнку не виден.
    """
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )


def _start(consumer: str) -> str:
    """Код ребёнка: ``corecrm <потребитель>`` так, как его зовёт точка входа пакета."""
    argv = list(CONSUMERS[consumer])
    return f"import sys\nfrom corecrm.cli import main\nsys.exit(main({argv!r}))\n"


@pytest.mark.parametrize("consumer", sorted(CONSUMERS))
def test_a_broken_layer_refuses_the_start_of_a_channel_consumer(
    consumer: str, tmp_path: Path
) -> None:
    """Сломанный слой — отказ старта строкой ``LayerContractError``, а не код 78.

    Без вызова на старте ребёнок дошёл бы до своей конфигурации и вышел ``EX_CONFIG``:
    слой он тронул бы только на первом поиске, которого без базы не случится.
    """
    install(tmp_path, BROKEN)
    result = run_clean(tmp_path, _start(consumer), clean_env(str(tmp_path)))

    refusal = refusal_of(result)
    assert "sample.phone_ru" in refusal and "IdentityCanonicalizer" in refusal, refusal


@pytest.mark.parametrize("consumer", sorted(CONSUMERS))
def test_a_working_layer_lets_a_channel_consumer_reach_its_own_configuration(
    consumer: str, tmp_path: Path
) -> None:
    """Контроль: рабочий образец на том же месте — старт идёт дальше, до конфигурации (78)."""
    install(tmp_path, Layer(files=sample_files()))
    result = run_clean(tmp_path, _start(consumer), clean_env(str(tmp_path)))

    assert result.returncode == EX_CONFIG, (
        f"{consumer}: код {result.returncode}, ожидался отказ конфигурации {EX_CONFIG}\n"
        f"stderr:\n{result.stderr[-2000:]}"
    )
    assert REFUSAL not in result.stderr, result.stderr[-2000:]
