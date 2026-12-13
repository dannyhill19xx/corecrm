"""``ASK-09``/``OPS-08``: вопрос получает слот раньше фоновой переиндексации.

**Узел бэкендовый, а очередь — внутри воркера, и канал наблюдения объявлен, а не
подразумевается.** ``corecrm_worker`` рядом с бэкендом не ставится (``D-16``:
колесо движка пиннит ``fastapi==0.115.*`` и ``httpx==0.27.*`` против ``0.141.*``
и ``0.28.*`` бэкенда), поэтому ни импортом, ни моком занятость слота отсюда не
видна. Из ассерта по БД она не выводится тоже: «индекс собран» и «слот был занят
фоном, когда пришёл вопрос» — разные утверждения, и второе из первого не следует.

Канал — внутренняя поверхность воркера: ручка фоновой пересборки
(``/internal/index/background``), журнал выдач слота
(``/internal/admission/ledger``) и обычный retrieve, который берёт слот классом
``ask``. Фон при этом НАСТОЯЩИЙ: он собирает те же store'ы тем же кодом.
Подделанная задержка мерила бы ``asyncio.sleep``, а не приоритет.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg
import pytest

from corecrm.seed import anchors as anchors_module
from corecrm.seed import loader
from corecrm.seed.generator import Dataset, generated_block
from tests.conftest import WORKER_URL_ENV, resolve_service, service_absent_reason
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import small_test_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

HEALTH_PATH = "/internal/health"
RETRIEVE_PATH = "/internal/store/retrieve"
BACKGROUND_PATH = "/internal/index/background"
LEDGER_PATH = "/internal/admission/ledger"

#: Сколько клиентов отдать фону. Батч здесь — КЛИЕНТ, поэтому число клиентов
#: это число границ, на которых фон может отдать слот. Четыре: меньше трёх не
#: даёт середины, а больше — только удлиняет прогон.
BACKGROUND_CLIENTS = 4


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


@pytest.fixture
def clients(seeded: Seeded) -> list[uuid.UUID]:
    with psycopg.connect(seeded.dsn, autocommit=True) as conn:
        rows = conn.execute(
            "select id from public.client where tenant_id = %s order by id limit %s",
            (seeded.dataset.tenant.id, BACKGROUND_CLIENTS),
        ).fetchall()
    found = [uuid.UUID(str(row[0])) for row in rows]
    assert len(found) == BACKGROUND_CLIENTS, found
    return found


def _ledger(worker: httpx.Client) -> list[dict[str, Any]]:
    response = worker.get(LEDGER_PATH)
    assert response.status_code == 200, (response.status_code, response.text[:300])
    grants: list[dict[str, Any]] = response.json()["grants"]
    return grants


def test_ask_preempts_background(
    worker: httpx.Client, seeded: Seeded, clients: list[uuid.UUID]
) -> None:
    """Вопрос обслуживается ПОСРЕДИ фоновой пересборки, а не после неё.

    Форма проверки выбрана так, чтобы «приоритет работает» нельзя было спутать
    с «фон просто быстро закончился»:

    * фон получает ЧЕТЫРЁХ клиентов, то есть заведомо длинную работу;
    * вопрос уходит вторым потоком, пока фон ещё идёт;
    * утверждение снимается ЖУРНАЛОМ слота, а не временем ответа — журнал
      называет и порядок выдач, и число отдач.

    Ключевое число ответа фона — ``yields``. Оно и есть отдача слота на границе
    батча: ноль означал бы, что фон додержал слот до конца, а вопрос ждал.
    """
    tenant = str(seeded.dataset.tenant.id)
    outcome: dict[str, Any] = {}

    def _background() -> None:
        response = worker.post(
            BACKGROUND_PATH,
            json={"tenant_id": tenant, "client_ids": [str(item) for item in clients]},
        )
        outcome["background"] = (response.status_code, response.json())

    def _ask() -> None:
        # Фон обязан успеть взять слот и войти в первый батч. Пауза здесь — про
        # порядок ПРИХОДА, а не про длительность работы: вопрос, пришедший
        # раньше фона, проверял бы совсем другое утверждение.
        time.sleep(0.5)
        started = time.perf_counter()
        response = worker.post(
            RETRIEVE_PATH,
            json={
                "tenant_id": tenant,
                "client_id": str(clients[-1]),
                "question": "Когда закрываем приёмку по договору?",
                "top_k": 5,
            },
        )
        outcome["ask"] = (response.status_code, time.perf_counter() - started)

    threads = [threading.Thread(target=_background), threading.Thread(target=_ask)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=900)

    assert outcome["background"][0] == 200, outcome["background"]
    assert outcome["ask"][0] == 200, outcome["ask"]

    yields = outcome["background"][1]["yields"]
    assert yields >= 1, (
        "фон не отдал слот ни разу — либо вопрос не успел встать в очередь, "
        "либо проверка на границе батча снята: тогда вопрос ждал бы всю "
        f"переиндексацию ({outcome['background'][1]})"
    )

    grants = _ledger(worker)
    classes = [grant["cls"] for grant in grants]
    assert "ask" in classes, classes

    ask_at = len(classes) - 1 - classes[::-1].index("ask")
    assert "index.build" in classes[:ask_at], (
        f"вопрос обслужен раньше первого батча фона — проверялся не тот порядок: {classes}"
    )
    assert "index.build" in classes[ask_at + 1 :], (
        f"вопрос обслужен после того, как фон закончил: приоритета нет — {classes}"
    )


def test_the_preemption_gate_actually_catches(
    worker: httpx.Client, seeded: Seeded, clients: list[uuid.UUID]
) -> None:
    """Канарейка: без ждущего вопроса фон слот НЕ отдаёт.

    Без неё ``yields >= 1`` было бы зелёным и у семафора, который отдаёт слот на
    каждой границе безусловно, — то есть «приоритет наблюдаем» стало бы
    неотличимо от «фон всегда уступает». Обе стороны проверки на границе батча
    обязаны быть предъявлены, иначе предъявлена ни одна.
    """
    tenant = str(seeded.dataset.tenant.id)

    response = worker.post(
        BACKGROUND_PATH,
        json={"tenant_id": tenant, "client_ids": [str(item) for item in clients]},
    )

    assert response.status_code == 200, response.text[:300]
    payload = response.json()
    assert payload["rebuilt"] == BACKGROUND_CLIENTS
    assert payload["yields"] == 0, (
        "фон отдал слот, хотя его никто не ждал: проверка на границе батча "
        f"перестала читать очередь и отдаёт слот безусловно — {payload}"
    )
