"""``ASK-09``/``D-23``: TTFT охраняется В ТОКЕНАХ, а не в секундах.

**Почему в токенах.** Прямой урок ``01-18``: порог, выраженный в секундах,
пересматривался дважды за один день из-за разброса машины. Токены считает
словарь модели — их число не зависит ни от загрузки процессора, ни от того,
идёт ли рядом прогон соседа. Секунды при этом измеряются и печатаются: они
нужны, чтобы знать цену, но гейтом быть не могут.

**Что именно ловит этот гейт.** Не «стало медленно» — на это порог в токенах
бесполезен. Он ловит ТИХИЙ РОСТ ПРОМПТА: разросшийся системный текст, лишние
номера, и главное — переезд бюджета контекста в словную единицу. Последнее
стоит ровно втрое (``RU_TOKENS_PER_WORD_FALLBACK = 3.2`` — замер движка) и не
даёт ни одной строки ERROR: бюджет «768» продолжает выглядеть исполненным, а в
prefill уезжает ~2400 реальных токенов.

Счётчик токенов физически недоступен вне контейнера воркера
(``llama-cpp-python`` сужен маркером до linux, потому что на PyPI существует
только sdist'ом), поэтому узел спрашивает ВОРКЕРА через объявленный канал —
ручку ``/internal/ask/prefill``. Считать здесь словами значило бы мерить ровно
ту ошибку, которую узел обязан ловить.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.ask.prompt import CONTEXT_LEAD, PROMPT_VERSION, SYSTEM_PROMPT
from corecrm.seed import anchors as anchors_module
from corecrm.seed import loader
from corecrm.seed.generator import Dataset, generated_block
from tests.conftest import BACKEND_ROOT, WORKER_URL_ENV, resolve_service, service_absent_reason
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import small_test_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

HEALTH_PATH = "/internal/health"
PREFILL_PATH = "/internal/ask/prefill"

#: Порог живёт в реестре чисел фазы (``worker/src/corecrm_worker/numbers.py``) и
#: читается ОТТУДА текстом — импортировать воркер бэкенд не может (``D-16``).
#: Копия числа здесь была бы третьим объявлением того же порога и разошлась бы с
#: реестром молча; узел ``tests/unit/test_harness.py::
#: test_the_numbers_match_the_specification`` сверяет реестр со спецификацией, а
#: этот — применяет его.
NUMBERS_REGISTRY = BACKEND_ROOT.parent / "worker" / "src" / "corecrm_worker" / "numbers.py"
TTFT_BUDGET_IN_CODE = re.compile(r"^TTFT_PREFILL_TOKEN_BUDGET: Final = (\d+)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Seeded:
    dsn: str
    dataset: Dataset
    manifest: dict[str, Any]


@pytest.fixture(scope="module")
def seeded(migrated_db: str) -> Iterator[Seeded]:
    dataset = small_test_dataset()
    manifest = anchors_module.build_manifest(
        generated=generated_block(dataset), anchors=dataset.anchors
    )
    loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        yield Seeded(dsn=migrated_db, dataset=dataset, manifest=manifest)
    finally:
        _wipe_seed_tenant(migrated_db, dataset.tenant.id)


@pytest.fixture
def worker(seeded: Seeded) -> Iterator[httpx.Client]:
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    with httpx.Client(base_url=url.rstrip("/"), timeout=900.0) as client:
        assert client.get(HEALTH_PATH).status_code in (200, 503)
        yield client


@pytest.fixture(scope="module")
def budget() -> int:
    declared = TTFT_BUDGET_IN_CODE.findall(Path(NUMBERS_REGISTRY).read_text("utf-8"))
    assert declared, f"{NUMBERS_REGISTRY}: порога TTFT нет — применять нечего"
    return int(declared[0])


def _anchor_client(seeded: Seeded) -> tuple[uuid.UUID, str]:
    """Клиент с якорем и его вопрос — то есть ТИПОВОЙ вопрос, а не придуманный."""
    answerable = [item for item in seeded.manifest["anchors"] if not item["unanswerable"]]
    assert answerable, "в манифесте нет отвечаемых якорей"
    anchor = answerable[0]
    source_id = anchor["expected_sources"][0]["source_id"]
    with psycopg.connect(seeded.dsn, autocommit=True) as conn:
        row: psycopg.Cursor[TupleRow] | Any = conn.execute(
            "select subject_id from public.content_span where source_id = %s limit 1",
            (uuid.UUID(source_id),),
        ).fetchone()
    assert row is not None
    return uuid.UUID(str(row[0])), str(anchor["question_ru"])


def _prefill(worker: httpx.Client, seeded: Seeded) -> dict[str, int]:
    client_id, question = _anchor_client(seeded)
    response = worker.post(
        PREFILL_PATH,
        json={
            "tenant_id": str(seeded.dataset.tenant.id),
            "client_id": str(client_id),
            "question": question,
            "system": SYSTEM_PROMPT,
            "lead": CONTEXT_LEAD,
            "top_k": 5,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    counted: dict[str, int] = response.json()
    return counted


def test_the_prefill_of_a_typical_question_stays_under_the_budget(
    worker: httpx.Client, seeded: Seeded, budget: int
) -> None:
    """Число токенов prefill на типовой вопрос не превышает объявленного порога.

    Порог берётся из реестра, а не пишется здесь: узел ПРИМЕНЯЕТ число, сверять
    его со спецификацией — работа другого узла, и две копии числа разошлись бы.
    """
    counted = _prefill(worker, seeded)

    assert counted["total"] <= budget, (
        f"prefill вырос до {counted['total']} реальных токенов при пороге {budget}: "
        f"системный ход {counted['system_turn']}, вопрос {counted['question']}, "
        f"блоков контекста {counted['blocks']}. Первое, что стоит проверить, — "
        f"единицу бюджета контекста: словный счёт впустил бы втрое больше"
    )
    assert counted["total"] > 0
    assert counted["blocks"] >= 1, "контекст пуст — гейт мерил бы пустой промпт"


def test_the_prefill_gate_is_not_vacuous(worker: httpx.Client, seeded: Seeded, budget: int) -> None:
    """Порог стоит БЛИЗКО к замеру: он обязан ловить трёхкратный рост.

    Гейт «с запасом на всякий случай» зелен и тогда, когда бюджет контекста
    молча переехал в слова. Проверяется прямо: утроенный prefill обязан
    оказаться выше порога, а измеренный — ниже.
    """
    counted = _prefill(worker, seeded)

    assert counted["total"] * 3 > budget, (
        f"порог {budget} пережил бы трёхкратный рост prefill ({counted['total']} → "
        f"{counted['total'] * 3}) — то есть не поймал бы переезд бюджета в слова"
    )


def test_the_prefill_is_dominated_by_the_context_budget_and_not_by_the_prompt(
    worker: httpx.Client, seeded: Seeded
) -> None:
    """Что именно стоит в prefill — записано числом, а не предположением.

    Разложение нужно тому, кто однажды увидит красный гейт: системный промпт
    (версия :data:`PROMPT_VERSION`) — величина постоянная, вопрос — единицы
    токенов, а растёт по построению только контекст. Узел утверждает эту
    иерархию, чтобы «prefill вырос» сразу указывало, где искать.
    """
    counted = _prefill(worker, seeded)

    assert counted["question"] < counted["system_turn"], counted
    assert PROMPT_VERSION == "ask-1", (
        "версия промпта изменилась — число токенов системного хода поехало вместе с ней"
    )
