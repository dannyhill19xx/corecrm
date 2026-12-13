"""Подписка индексации: durable pull consumer событий ``interaction.created``.

**Зачем модуль существует.** Критерий 1 фазы 3 («письмо за минуты доезжает до
индекса, и ASK отвечает по нему») замыкается только если новое взаимодействие
доводит клиента до пересборки store БЕЗ ручного пинка. Релей (план 03-11)
кладёт события outbox в JetStream; этот модуль — вторая половина исполнения
долга «NATS приезжает вместе с каналами»: он их вычитывает и пересобирает
store затронутых клиентов.

**Пересборка — переиспользованием кода ``http.py``, не копией.** Настоящий
``rebuild``-callable строит ``build_app`` из ТОГО ЖЕ пути, которым идёт
``POST /internal/index/background`` (``background_build``): слот
``INDEX_BUILD`` очереди допуска, ``asyncio.to_thread`` на клиента,
``slot.yield_if_asked()`` на границе батча, внутри — ``_assemble`` с
``BuildRequest(rebuild=True)``. Здесь реализации пересборки нет вовсе — и это
конструктивная гарантия «не копия»: ``rebuild`` приходит аргументом, объявлен
он один раз, в ``build_app`` (тот же паттерн одного владельца, что у
``is_ready``). Строить умолчание здесь было бы вторым объявлением того же
пути: настоящая пересборка живёт в замыканиях ``build_app`` (соединение с БД,
очередь допуска, LRU store'ов), и модуль-одиночка их законно не видит.

**Дофазовый outbox не мешает по построению (Pitfall 10).** События копятся в
``app.outbox`` с фазы 1 с subject'ами вида ``client.add_note`` — имена команд,
не ``interaction.created``. Релей публикует ВСЁ честно (ничего не
переписывается задним числом — решение W6 ревизии), а этот консюмер подписан
с ``filter_subject`` ровно на ``interaction.created``: чужие subject'ы он не
получает и даже не держит в очереди — фильтрует сервер, а не наш цикл.

**At-least-once.** ``ack`` каждого сообщения уходит ПОСЛЕ пересборки его пары
``(tenant_id, client_id)``: краш между пересборкой и ack'ом даёт повторную
доставку, а повторная пересборка безвредна — ``rebuild=True`` идемпотентен по
построению (индекс — расходуемое производное от Postgres, ENGINE-05).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Final

import nats
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import StreamConfig

__all__ = [
    "DUPLICATE_WINDOW_SECONDS",
    "DURABLE_NAME",
    "FETCH_BATCH",
    "FETCH_TIMEOUT_SECONDS",
    "FILTER_SUBJECT",
    "RECONNECT_BACKOFF_SECONDS",
    "STREAM_NAME",
    "STREAM_SUBJECTS",
    "RebuildFn",
    "consume_events",
]

# ---------------------------------------------------------------------------
# StreamConfig — ЛИТЕРАЛЫ модуля, а не импорт. Тот же StreamConfig объявляет
# релей (backend, план 03-11): импортировать друг друга эти два дерева не могут
# (D-16 — corecrm и corecrm_worker не ставятся в одно окружение), поэтому
# паритет констант держит именованный узел
# ``backend/tests/integration/test_outbox_relay.py::test_stream_config_parity_with_worker``
# — source-level сравнение констант ОБОИХ файлов (механизм записан в 03-11
# Task 3, W6 ревизии). Переименование или смена значения здесь обязаны красить
# тот узел, а не расходиться молча.
# ---------------------------------------------------------------------------

#: Имя стрима всех доменных событий контура.
STREAM_NAME: Final = "CORECRM"

#: Подписки стрима: per-tenant prefix — исполнение STACK.md §2
#: (``corecrm.{tenant_id}.events.{aggregate}.{event}``).
STREAM_SUBJECTS: Final = "corecrm.*.events.>"

#: Окно дедупликации JetStream, секунды. Задано ЯВНО, а не серверным дефолтом:
#: релей публикует с ``Nats-Msg-Id: outbox-{id}``, и ширина окна — часть
#: контракта at-least-once, а не деталь сервера (03-RESEARCH § Pattern 6).
DUPLICATE_WINDOW_SECONDS: Final = 120

#: Что вычитывает индексация. Ровно ОДИН вид события — фильтрует сервер
#: (см. докстроку модуля про Pitfall 10).
FILTER_SUBJECT: Final = "corecrm.*.events.interaction.created"

#: Имя durable-консюмера: позиция чтения переживает переподключение и
#: перезапуск процесса — на сервере, а не в памяти воркера.
DURABLE_NAME: Final = "indexer"

#: Сколько сообщений забирается за один pull. 20 — чтобы шквал событий одного
#: клиента (ресинк ящика) схлопывался в одну пересборку дедупом пар батча.
FETCH_BATCH: Final = 20

#: Сколько ждать сообщений, прежде чем спросить сервер заново, секунды.
FETCH_TIMEOUT_SECONDS: Final = 30

#: Пауза перед переподключением после потери соединения, секунды.
RECONNECT_BACKOFF_SECONDS: Final = 5.0

#: Пересборка store одного клиента: ``(tenant_id, client_id) -> None``.
#: Настоящая реализация — замыкание ``build_app`` поверх пути
#: ``background_build`` (см. докстроку модуля); узлы подсаживают свою.
RebuildFn = Callable[[str, str], Awaitable[None]]


async def consume_events(
    nats_url: str,
    *,
    stream: str = STREAM_NAME,
    durable: str = DURABLE_NAME,
    rebuild: RebuildFn,
) -> None:
    """Вечный цикл подписки: подключение → стрим → pull → пересборка → ack.

    Ошибка соединения (NATS перезапустился, сеть моргнула) — не смерть задачи:
    цикл закрывает клиент, ждёт :data:`RECONNECT_BACKOFF_SECONDS` и
    подключается заново; durable-консюмер переживает разрыв на сервере, и
    чтение продолжается с места остановки. Останавливает задачу только отмена
    (``asyncio.CancelledError`` проходит насквозь — её ждёт lifespan).
    """
    while True:
        try:
            nc = await nats.connect(nats_url)
        except Exception as exc:  # любой отказ подключения = retry, не смерть задачи
            _log_retry("подключение к NATS не удалось", exc)
            await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
            continue
        try:
            js = nc.jetstream()
            # Стрим объявляется идемпотентно: тот же StreamConfig создаёт релей
            # (03-11), и кто первый поднялся — тот и создал. Расхождение конфигов
            # здесь упало бы ошибкой JetStream — и это желаемое поведение:
            # паритет констант держит узел, названный у литералов выше.
            await js.add_stream(
                StreamConfig(
                    name=stream,
                    subjects=[STREAM_SUBJECTS],
                    duplicate_window=DUPLICATE_WINDOW_SECONDS,
                )
            )
            psub = await js.pull_subscribe(FILTER_SUBJECT, durable=durable, stream=stream)
            await _consume_forever(psub, rebuild=rebuild)
        except Exception as exc:  # разрыв любого рода = reconnect
            _log_retry("подписка на события оборвалась", exc)
        finally:
            # Закрыть клиент и при штатном reconnect'е, и при отмене задачи:
            # CancelledError — BaseException и веткой выше не ловится.
            try:
                await nc.close()
            except Exception:  # закрытие уже мёртвого клиента ничего не должно
                pass
        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)


async def _consume_forever(psub: JetStreamContext.PullSubscription, *, rebuild: RebuildFn) -> None:
    """Pull-цикл: таймаут пустого ящика — не событие, а продолжение."""
    while True:
        try:
            msgs = await psub.fetch(FETCH_BATCH, timeout=FETCH_TIMEOUT_SECONDS)
        except TimeoutError:
            # nats.errors.TimeoutError наследует TimeoutError: событий нет —
            # спросить снова. Пустой ящик — нормальное состояние, не отказ.
            continue
        await _process_batch(msgs, rebuild=rebuild)


async def _process_batch(msgs: list[Msg], *, rebuild: RebuildFn) -> None:
    """Батч → уникальные пары (tenant_id, client_id) → пересборка → ack.

    Пять событий двух клиентов дают ДВЕ пересборки: батч дедупится по паре,
    а не проходится по одному. ``tenant_id`` берётся из subject-сегмента [1]
    (``corecrm.{tenant_id}.events.…`` — форма релея), ``client_id`` — из
    payload события (форма ``app/mail/ingest.py``: interaction_id, client_id,
    action_id).

    Ack КАЖДОГО сообщения уходит ПОСЛЕ пересборки его пары: упавшая пересборка
    оставляет сообщения пары неподтверждёнными, сервер передоставит их после
    ack_wait — at-least-once, повтор безвреден (rebuild=True идемпотентен).
    """
    by_pair: dict[tuple[str, str], list[Msg]] = {}
    for msg in msgs:
        tenant_id = msg.subject.split(".")[1]
        try:
            payload = json.loads(msg.data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Нечитаемый payload — яд: без term() сервер передоставлял бы его
            # вечно, и консюмер молол бы одно и то же сообщение. term()
            # останавливает передоставку; отказ объявлен логом, не проглочен.
            _log_retry(f"событие {msg.subject} с нечитаемым payload — term", exc)
            await msg.term()
            continue
        client_id = payload.get("client_id") if isinstance(payload, dict) else None
        if not client_id:
            # Интеракция без клиента: пересобирать нечей store — скип с ack.
            await msg.ack()
            continue
        by_pair.setdefault((tenant_id, str(client_id)), []).append(msg)
    for (tenant_id, client_id), pair_msgs in by_pair.items():
        await rebuild(tenant_id, client_id)
        for msg in pair_msgs:
            await msg.ack()


def _log_retry(what: str, exc: BaseException) -> None:
    """Строка о retry — в stdout процесса, как остальные баннеры воркера."""
    print(
        f"worker: events: {what} ({exc!r}) — повтор через {RECONNECT_BACKOFF_SECONDS} с",
        flush=True,
    )
