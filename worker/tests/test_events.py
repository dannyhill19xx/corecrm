"""Подписка индексации против НАСТОЯЩЕГО JetStream (план 03-08).

Здесь не мокается nats-py: предмет узлов — поведение durable pull consumer'а
на сервере (фильтр subject'ом, ack после пересборки, дедуп батча), и мок
отвечал бы про наш же код, а не про контракт с NATS. Сервер приезжает
testcontainers'ом — та же двухрежимная форма, что у фикстуры ``nats_js``
бэкенда (``backend/tests/integration/conftest.py``): внешний контур через
``CORECRM_TEST_NATS`` ИЛИ контейнер на прогон.

Пересборка подсаживается на уровне инжектируемой функции: сигнатура
``consume_events`` принимает ``rebuild``-callable (настоящий строит
``build_app`` из пути ``background_build``), и ровно этим швом узлы
доказывают, с чем и сколько раз консюмер зовёт пересборку, не поднимая
Postgres и эмбеддер.

Durable-имя у каждого узла СВОЁ (продуктовое ``indexer`` — умолчание
``consume_events``, здесь оно не оспаривается): стрим и сервер — session-scope
и общие, а позиция чтения durable-консюмера — состояние на сервере, и общий
durable сцепил бы узлы друг с другом порядком исполнения. Семантику фильтра
имя не меняет — фильтрует ``FILTER_SUBJECT``, и узлы импортируют его из
продукта, а не переписывают строкой.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import uuid
from collections.abc import Iterator
from contextlib import suppress
from typing import Any

import nats
import pytest
from nats.js import JetStreamContext
from nats.js.api import StreamConfig

from corecrm_worker.events import (
    DUPLICATE_WINDOW_SECONDS,
    FILTER_SUBJECT,
    STREAM_NAME,
    STREAM_SUBJECTS,
    consume_events,
)

pytestmark = pytest.mark.slow

# ---------------------------------------------------------------------------
# Фикстура: NATS с JetStream — внешний контур ИЛИ testcontainers.
# Форма — зеркало backend/tests/integration/conftest.py::nats_js: env-адрес
# первым, контейнер вторым, отсутствие обоих — пропуск с точной причиной.
# ---------------------------------------------------------------------------

#: Внешний NATS задаётся полным URL вида ``nats://host:port`` — то же имя
#: переменной, что у бэкенда: два имени для одного адреса разошлись бы молча.
NATS_URL_ENV = "CORECRM_TEST_NATS"

#: Тот же образ, что в compose.yaml и в фикстуре бэкенда.
NATS_IMAGE = "nats:2.14-alpine"

#: Клиентский порт NATS-сервера (дефолт апстрима).
NATS_CLIENT_PORT = 4222

#: Верхняя граница ожидания готовности контейнера, секунды (холодный Docker
#: Desktop распаковывает слои десятки секунд; сам nats стартует за доли).
CONTAINER_READY_TIMEOUT = 60.0

#: Сколько ждать вызова пересборки/ack'ов, секунды. Больше одного fetch-цикла
#: не нужно: события публикуются ДО старта консюмера и приходят первым pull'ом.
SCENARIO_TIMEOUT = 30.0


def _absent_reason() -> str:
    """Причина пропуска «NATS поднять нечем» — та же форма, что у бэкенда."""
    return (
        f"NATS не поднят: {NATS_URL_ENV} не задан, а testcontainers недоступен "
        f"(dev-группа не установлена или демон Docker не запущен). Поднять контур: "
        f"bin/corecrm dev, затем задать {NATS_URL_ENV} как nats://host:port внутри "
        f"сети контура — либо запустить Docker, дающий testcontainers"
    )


def _wait_for_banner(host: str, port: int, expect: bytes) -> None:
    """Дождаться приветствия протокола: NATS шлёт ``INFO {...}`` первым.

    Одного «порт открылся» мало — testcontainers публикует порт до того, как
    процесс внутри начал слушать (тот же довод, что у фикстур бэкенда).
    """
    deadline = time.monotonic() + CONTAINER_READY_TIMEOUT
    last_error = "порт не открылся ни разу"
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2.0) as sock:
                sock.settimeout(2.0)
                banner = sock.recv(256)
        except OSError as exc:
            last_error = str(exc)
        else:
            if expect in banner:
                return
            last_error = f"неожиданный баннер: {banner!r}"
        time.sleep(0.2)
    raise TimeoutError(
        f"{host}:{port} не ответил {expect!r} за {CONTAINER_READY_TIMEOUT} с: {last_error}"
    )


@pytest.fixture(scope="session")
def nats_js() -> Iterator[str]:
    """URL NATS-сервера с включённым JetStream. Отдаёт URL, а не клиент."""
    address = os.environ.get(NATS_URL_ENV, "").strip()
    if address:
        yield address
        return

    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:  # pragma: no cover - dev-зависимость обязана быть
        pytest.skip(_absent_reason())

    container = DockerContainer(NATS_IMAGE).with_command("-js").with_exposed_ports(NATS_CLIENT_PORT)
    try:
        container.start()
    except Exception:
        # Демон Docker не запущен либо образ недоступен: «поднять нечем».
        pytest.skip(_absent_reason())
    try:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(NATS_CLIENT_PORT))
        _wait_for_banner(host, port, b"INFO")
        yield f"nats://{host}:{port}"
    finally:
        container.stop()


# ---------------------------------------------------------------------------
# Помощники сценариев. Каждый узел — sync-функция с asyncio.run: у воркера нет
# pytest-asyncio, и заводить плагин ради трёх узлов значило бы платить
# зависимостью за то, что stdlib делает одной строкой.
# ---------------------------------------------------------------------------


async def _open(url: str) -> tuple[Any, JetStreamContext]:
    """Клиент + JetStream + стрим ТЕМИ ЖЕ константами, что у консюмера.

    Стрим объявляется здесь до публикации (publish без стрима — no responders),
    и повторное ``add_stream`` внутри ``consume_events`` тем самым проходит
    путь «стрим уже есть» — идемпотентность объявления не остаётся абзацем.

    Стрим ПРОЧИЩАЕТСЯ на входе сценария: сервер session-scope и общий, а
    свежий durable читает с НАЧАЛА стрима (deliver_policy=all — правильное
    умолчание продукта: индексация обязана догнать всё, что легло до её
    первого старта). Без purge узел получал бы события предыдущих узлов —
    воспроизведено первым прогоном: 3 пересборки вместо 2.
    """
    nc = await nats.connect(url)
    js = nc.jetstream()
    await js.add_stream(
        StreamConfig(
            name=STREAM_NAME,
            subjects=[STREAM_SUBJECTS],
            duplicate_window=DUPLICATE_WINDOW_SECONDS,
        )
    )
    await js.purge_stream(STREAM_NAME)
    return nc, js


def _event_payload(client_id: str | None) -> bytes:
    """Payload формы ``app/mail/ingest.py``: interaction_id, client_id, action_id."""
    return json.dumps(
        {"interaction_id": str(uuid.uuid4()), "client_id": client_id, "action_id": None}
    ).encode()


async def _wait_consumer_settled(js: JetStreamContext, durable: str) -> Any:
    """Дождаться, что durable-консюмер РАССЧИТАЛСЯ: ни pending, ни ack pending.

    ``num_ack_pending == 0`` — та половина, которая делает узел falsifiable:
    доставленное, но не подтверждённое сообщение повторный fetch НЕ отдал бы до
    истечения ack_wait, то есть «fetch пуст» в одиночку зеленел бы и без ack.
    """
    deadline = time.monotonic() + SCENARIO_TIMEOUT
    info = await js.consumer_info(STREAM_NAME, durable)
    while time.monotonic() < deadline:
        info = await js.consumer_info(STREAM_NAME, durable)
        if not info.num_ack_pending and not info.num_pending:
            return info
        await asyncio.sleep(0.2)
    pytest.fail(
        f"консюмер {durable} не рассчитался за {SCENARIO_TIMEOUT} с: "
        f"num_pending={info.num_pending}, num_ack_pending={info.num_ack_pending}"
    )


async def _run_until(task_coro: Any, done: asyncio.Event) -> asyncio.Task[None]:
    """Запустить консюмер задачей и дождаться сигнала сценария."""
    task: asyncio.Task[None] = asyncio.create_task(task_coro)
    await asyncio.wait_for(done.wait(), timeout=SCENARIO_TIMEOUT)
    return task


async def _stop(task: asyncio.Task[None]) -> None:
    """Отмена с ожиданием — тот же путь, что shutdown lifespan'а."""
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


def test_event_triggers_rebuild(nats_js: str) -> None:
    """Событие interaction.created доводит клиента до пересборки и ack'а.

    Пересборка вызвана РОВНО с (tenant_id, client_id) из subject/payload;
    сообщение подтверждено (повторный fetch пуст, ack_pending нулевой) —
    подтверждение ушло ПОСЛЕ пересборки, иначе callable не успел бы попасть
    в ``calls`` к моменту расчёта консюмера.
    """
    tenant = str(uuid.uuid4())
    client = str(uuid.uuid4())
    durable = f"indexer-{uuid.uuid4().hex[:8]}"

    async def _scenario() -> None:
        nc, js = await _open(nats_js)
        try:
            await js.publish(f"corecrm.{tenant}.events.interaction.created", _event_payload(client))

            calls: list[tuple[str, str]] = []
            done = asyncio.Event()

            async def _rebuild(tenant_id: str, client_id: str) -> None:
                calls.append((tenant_id, client_id))
                done.set()

            task = await _run_until(
                consume_events(nats_js, durable=durable, rebuild=_rebuild), done
            )
            await _wait_consumer_settled(js, durable)
            await _stop(task)

            assert calls == [(tenant, client)]

            # Повторный fetch пуст: durable на сервере помнит, что отдано и
            # подтверждено, — вторая доставка означала бы потерянный ack.
            psub = await js.pull_subscribe(FILTER_SUBJECT, durable=durable, stream=STREAM_NAME)
            with pytest.raises(TimeoutError):
                await psub.fetch(1, timeout=2)
        finally:
            await nc.close()

    asyncio.run(_scenario())


def test_batch_dedupes_clients(nats_js: str) -> None:
    """Пять событий двух клиентов → ДВЕ пересборки: батч дедупится по паре.

    Шквал событий одного клиента (ресинк ящика) — ровно T-03-08-02: пересборка
    на КАЖДОЕ событие молола бы одно и то же, дедуп пары схлопывает батч.
    """
    tenant = str(uuid.uuid4())
    client_a = str(uuid.uuid4())
    client_b = str(uuid.uuid4())
    durable = f"indexer-{uuid.uuid4().hex[:8]}"

    async def _scenario() -> None:
        nc, js = await _open(nats_js)
        try:
            subject = f"corecrm.{tenant}.events.interaction.created"
            # Все пять — ДО старта консюмера (publish дожидается PubAck):
            # первый pull забирает их одним батчем, и дедуп наблюдаем.
            for client_id in (client_a, client_a, client_a, client_b, client_b):
                await js.publish(subject, _event_payload(client_id))

            calls: list[tuple[str, str]] = []
            done = asyncio.Event()

            async def _rebuild(tenant_id: str, client_id: str) -> None:
                calls.append((tenant_id, client_id))
                if {(tenant, client_a), (tenant, client_b)} <= set(calls):
                    done.set()

            task = await _run_until(
                consume_events(nats_js, durable=durable, rebuild=_rebuild), done
            )
            await _wait_consumer_settled(js, durable)
            await _stop(task)

            assert len(calls) == 2, calls
            assert set(calls) == {(tenant, client_a), (tenant, client_b)}
        finally:
            await nc.close()

    asyncio.run(_scenario())


def test_foreign_subject_ignored(nats_js: str) -> None:
    """Дофазовое событие (client.add_note) консюмер НЕ читает — filter_subject.

    Pitfall 10: outbox копится с фазы 1 с subject'ами-именами команд, релей
    публикует всё честно, ничего не переписывается задним числом. Фильтрует
    СЕРВЕР: чужое событие не только не доводит до пересборки — оно не попадает
    в очередь консюмера вовсе (``num_pending == 0`` после расчёта), хотя в
    стриме лежит (PubAck с номером — доказательство персистентности, иначе
    узел зеленел бы от несостоявшейся публикации).

    Payload дофазового события нарочно несёт client_id: не читай консюмер
    фильтром, пересборка была бы вызвана — и ``calls`` это показал бы.
    """
    tenant = str(uuid.uuid4())
    sentinel_client = str(uuid.uuid4())
    foreign_client = str(uuid.uuid4())
    durable = f"indexer-{uuid.uuid4().hex[:8]}"

    async def _scenario() -> None:
        nc, js = await _open(nats_js)
        try:
            foreign_ack = await js.publish(
                f"corecrm.{tenant}.events.client.add_note", _event_payload(foreign_client)
            )
            assert foreign_ack.seq, "дофазовое событие обязано лечь в стрим"
            await js.publish(
                f"corecrm.{tenant}.events.interaction.created",
                _event_payload(sentinel_client),
            )

            calls: list[tuple[str, str]] = []
            done = asyncio.Event()

            async def _rebuild(tenant_id: str, client_id: str) -> None:
                calls.append((tenant_id, client_id))
                done.set()

            task = await _run_until(
                consume_events(nats_js, durable=durable, rebuild=_rebuild), done
            )
            info = await _wait_consumer_settled(js, durable)
            await _stop(task)

            # Пересборка — только по часовому: дофазовая пара в calls означала
            # бы, что фильтр не отработал и консюмер прочитал чужой subject.
            assert calls == [(tenant, sentinel_client)]
            # Очередь indexer дофазовое НЕ держит: pending нулевой, хотя
            # add_note лежит в том же стриме под тем же tenant-префиксом.
            assert not info.num_pending
            assert not info.num_ack_pending
        finally:
            await nc.close()

    asyncio.run(_scenario())
