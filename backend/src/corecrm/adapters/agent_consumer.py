"""Второй durable-консюмер: появление взаимодействия запускает ход агента.

**Зачем модуль существует.** Критерий 1 фазы 5 («агент работает в фоне»)
замыкается только если ход начинает СОБЫТИЕ, а не человек. Релей (план 03-11)
кладёт события ``app.outbox`` в JetStream, консюмер индексации (03-08) их уже
вычитывает; этот модуль — ВТОРОЙ читатель того же стрима: своё durable-имя,
своя позиция чтения, то же событие. Индексация и агент получают одно сообщение
каждый — это свойство JetStream (разные консюмеры одного стрима), а не наша
раздача.

**Почему консюмер в ``adapters``, а петля про NATS не знает.** ``nats`` запрещён
слоям ``app``/``domain`` контрактом слоёв (import-linter), и это не формальность:
ход, умеющий читать очередь, нельзя было бы прогнать в полосе без брокера.
Консюмер собирает :class:`~corecrm.app.agent.loop.Trigger` и зовёт
:func:`~corecrm.app.agent.loop.run_agent_turn`; про то, откуда взялся повод,
петля не спрашивает.

**Предел, а не запрет (AGENT-11).** Роадмап называет ПРЕДЕЛ глубины, а не
запрет «агент не триггерит агента»: агент, привязавший письмо, законно порождает
взаимодействие, разбор которого — уже полезная работа. Запрет отменил бы её
целиком; предел режет каскад и оставляет один уровень. Счётчик едет в payload
события (``EventOrigin`` издателя), отсечка стоит на ВХОДЕ консюмера — до
открытия любой транзакции: событие, хода не порождающее, не должно стоить ни
соединения, ни строки.

**``ack`` — последним, и это половина шва (Pitfall 6).** JetStream перевыдаёт
только НЕподтверждённое. Подтвердить до конца хода значит превратить
at-least-once в at-most-once: краш между ``ack`` и коммитом теряет триггер
навсегда. Порядок здесь дословно тот же, что у консюмера индексации.

**Вторая половина того же шва — :data:`ACK_WAIT_SECONDS`, и без неё первая
неверна.** Умолчание JetStream — 30 с при бюджете хода 300 с: переотправка
приходила бы ПОСРЕДИ живого хода, копия упиралась бы в дедуп шага 0
(``ALREADY_RAN``/``RESUMED``) и подтверждала бы сообщение, пока оригинал ещё
исполняется. Дальше краш оригинала терял бы ход насовсем — подтверждать уже
нечего. Утверждение «потери хода не бывает» держится на ОБЕИХ половинах.

**Неисполнимое событие пишет строку журнала контура (план ``11-09``, OPS-06).**
Живой прогон фазы 6 замерил МЁРТВОГО ПОТРЕБИТЕЛЯ: после пересева базы 12
сообщений в работе, по 12 перевыдач, ход не создавался вовсе
(``ForeignKeyViolation: agent_run_client_same_tenant_fk`` либо «в тенанте … нет
учётки с ролью agent»), а интерфейс показывал агента живым. Причина была ТОЛЬКО в
строке лога ``agent.consumer.loop.retry``. Теперь отказ, вылетевший из сборки
зависимостей или из хода, ложится строкой ``app.contour_error`` тенанта события
(:func:`~corecrm.app.failures.journal_failure`, компонент — :data:`DURABLE_NAME`,
он же ключ реестра здоровья), с кодом из ТИПА отказа, и только затем поднимается
дальше — ровно как раньше.

**Граница «ничего, кроме записи» сдвинута решением владельца ``D-11-17`` (план
``11-23``).** До него писатель не менял ничего: сообщение не подтверждалось и
приходило снова каждые :data:`ACK_WAIT_SECONDS`, и каждая перевыдача была новой
строкой журнала. Теперь различаются три исхода ветки отказа:

* **постоянный код, строка легла** — событие ЗАВЕРШАЕТСЯ (``term()``): отказ,
  исполниться которому нельзя никогда (``event.subject_missing`` — клиента нет и не
  появится), повтором не лечится. Строка журнала — последний след события, и
  лежит она ДО завершения;
* **лечимый код** (в том числе ``agent.account_missing``: он проходит, когда учётка
  появится, ``D-11-14``) — как прежде: строка, ``raise``, перевыдача;
* **постоянный код, строка НЕ легла** (тенанта нет — граница ``11-09``; запись
  отказала) — тоже как прежде, ``raise`` и перевыдача: завершить событие без
  следа значило бы стереть его. Цена названа: событие про снесённый контур
  перевыдаётся с одной строкой лога каждый раз, как и до плана, — это объявленная
  граница ``11-09``, а не новый дефект.

Какие коды постоянны, решает :func:`~corecrm.app.failures.is_permanent`, а не этот
модуль. Предела перевыдач, парковки и отдельного subject'а по-прежнему нет —
владелец отверг их прямо («больше механики, чем нужно v1»).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import nats
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import ConsumerConfig

from corecrm.adapters.nats_relay import (
    RECONNECT_BACKOFF_SECONDS,
    STREAM_NAME,
    ensure_stream,
)
from corecrm.app import failures
from corecrm.app.agent.budget import BudgetExhausted, RunBudget
from corecrm.app.agent.loop import AgentDeps, Outcome, Trigger, run_agent_turn
from corecrm.app.failures import TenantSession
from corecrm.app.mail.ingest import (
    INTERACTION_CREATED,
    PAYLOAD_ACTOR_KIND,
    PAYLOAD_DEPTH,
)
from corecrm.logging import get_logger

__all__ = [
    "ACK_WAIT_SECONDS",
    "DURABLE_NAME",
    "FETCH_BATCH",
    "FETCH_TIMEOUT_SECONDS",
    "FILTER_SUBJECT",
    "DepsFn",
    "ReconcileFn",
    "agent_pass",
    "depth_of",
    "ensure_consumer",
    "run_agent_consumer",
    "subscribe",
]

log = get_logger("corecrm.agent.consumer")

# ---------------------------------------------------------------------------
# Настройки консюмера. StreamConfig НЕ объявляется здесь: имя стрима и его
# subjects приезжают импортом из релея (``nats_relay``) — третье объявление
# было бы третьим местом расхождения, а паритет с воркером держит узел на ДВУХ
# файлах (``test_outbox_relay.py::test_stream_config_parity_with_worker``).
# ---------------------------------------------------------------------------

#: Имя durable-консюмера. Рядом с ``indexer``, а не вместо него: одно событие
#: получают оба, каждый со своей позицией чтения на сервере.
DURABLE_NAME: Final = "agent"

#: Что вычитывает агент. Ровно один вид события — фильтрует сервер, поэтому
#: дофазовые subject'ы (имена команд, накопленные с фазы 1) в очередь этого
#: консюмера не попадают вовсе.
FILTER_SUBJECT: Final = f"corecrm.*.events.{INTERACTION_CREATED}"

#: Сколько сервер ждёт подтверждения, прежде чем выдать сообщение снова, секунды.
#:
#: **Арифметика и следствие.** Бюджет времени ОДНОГО хода —
#: :data:`~corecrm.app.agent.budget.TIME_SECONDS` = 300 с; сверх него ход платит
#: за ожидание слота модели (слот один на контур и может быть отдан вопросу
#: человека) и за коммит исхода. 420 = 300 + 120 запаса. Умолчание JetStream —
#: **30 с** — для этого консюмера непригодно ПО ПОСТРОЕНИЮ: переотправка пришла
#: бы посреди живого хода, копия упёрлась бы в дедуп шага 0 и подтвердила бы
#: сообщение за оригинал, а краш оригинала после этого потерял бы ход навсегда
#: (T-05-09-06). Соотношение с бюджетом держит узел, импортирующий ОБЕ величины:
#: вырастет бюджет — покраснеет он, а не прод.
ACK_WAIT_SECONDS: Final = 420.0

#: Сколько сообщений забирает один pull. **Единица, и это не осторожность.**
#: Ход длится минуты; сообщения, взятые в тот же батч, ждали бы своей очереди
#: неподтверждёнными — второе ждало бы 300 с, третье 600 с, и на третьем
#: :data:`ACK_WAIT_SECONDS` перестал бы их покрывать. Батч у индексации законен
#: по обратной причине: её работа короткая и дедупится по клиенту.
#:
#: **ПЕРЕСЧИТАНО планом ``08-10``: единица остаётся единицей, и тем более.**
#: Ход по документу той же длины, что ход по письму (арифметика — у
#: :data:`ACK_WAIT_SECONDS`), значит батч в два сообщения дал бы второму
#: ожидание в два хода, а третьему — в три. Довод не ослаб, а усилился: теперь
#: длинных ходов стало ДВА вида вместо одного.
FETCH_BATCH: Final = 1

#: Сколько ждать сообщений, прежде чем спросить сервер заново, секунды.
FETCH_TIMEOUT_SECONDS: Final = 30

#: Сборка зависимостей хода по тенанту: учётка агента, шина, порты. Живёт в
#: процессе агента (план 05-13), а не здесь: консюмер знает про очередь, а не
#: про то, из чего собран контур. Асинхронна, потому что учётку агента тенанта
#: приходится читать из БД.
DepsFn = Callable[[uuid.UUID], Awaitable[AgentDeps]]

#: Watchdog незакрытых ходов — :func:`~corecrm.app.agent.loop.reconcile_stale_runs`
#: в замыкании со своей транзакцией. Зовётся МЕЖДУ проходами: отдельного
#: процесса под сверку не заводится, иначе поставка получила бы четвёртый
#: сервис ради одного SELECT.
ReconcileFn = Callable[[], Awaitable[None]]


async def ensure_consumer(
    js: JetStreamContext,
    *,
    durable: str = DURABLE_NAME,
    ack_wait: float = ACK_WAIT_SECONDS,
) -> None:
    """Идемпотентно объявить durable-консюмера С НУЖНЫМ ``ack_wait``.

    **Почему отдельным шагом, а не аргументом ``pull_subscribe``.** ``nats-py``
    2.15 создаёт консюмера только если его ещё НЕТ (``client.py``:
    ``should_create = False`` при успешном ``consumer_info``) — на уже
    существующем durable переданный ``config`` игнорируется молча. Консюмер,
    однажды созданный с умолчанием 30 с, так и остался бы на 30 с, а константа
    в этом модуле стала бы комментарием. ``CONSUMER.DURABLE.CREATE`` же
    применяет конфигурацию и к существующему консюмеру.

    ``durable``/``ack_wait`` — параметры, потому что полоса обязана уметь
    поднять зонд с коротким ожиданием: ждать продуктовые 420 с в тесте нельзя,
    а механизм перевыдачи проверять надо.
    """
    await js.add_consumer(
        STREAM_NAME,
        config=ConsumerConfig(
            durable_name=durable,
            filter_subject=FILTER_SUBJECT,
            ack_wait=ack_wait,
        ),
    )


async def subscribe(js: JetStreamContext) -> JetStreamContext.PullSubscription:
    """Стрим, консюмер с нужным ``ack_wait``, привязка к нему.

    Три шага именно в этом порядке: стрим идемпотентно объявляет и релей (кто
    первым поднялся, тот и создал), консюмер — этот модуль, привязка ничего не
    создаёт вовсе (``pull_subscribe_bind``) и потому не может втихую вернуть
    консюмера с чужой конфигурацией.
    """
    await ensure_stream(js)
    await ensure_consumer(js)
    return await js.pull_subscribe_bind(DURABLE_NAME, stream=STREAM_NAME)


def depth_of(payload: Mapping[str, Any]) -> int | None:
    """Глубина хода, который запустит это событие. ``None`` — хода не будет.

    Таблица правил входа (05-RESEARCH § Pattern 3):

    =========================  ==========================================
    ``actor_kind`` в payload   что делает консюмер
    =========================  ==========================================
    отсутствует / ``system``   ``depth := 0``, ход стартует
    ``human``                  ``depth := 0``, ход стартует
    ``agent``                  ``depth := payload.depth + 1``; предел
                               проверяет ``RunBudget.claim_depth``
    =========================  ==========================================

    **Само число предела здесь НЕ объявлено, и это несущая часть.** Бюджет 5
    (``budget.MAX_DEPTH``) объявлен планом 05-07 с докстрокой «зовёт КОНСЮМЕР,
    а не петля»: второе объявление того же предела в этом модуле было бы вторым
    местом, где его можно изменить наполовину. Экземпляр бюджета одноразовый —
    остальные пять счётчиков принадлежат ходу, которого ещё нет, и заводить его
    ради проверки, которая может хода не дать, было бы преждевременно.

    Умолчания читает КОНСЮМЕР, а не издатель: событие, уже лежащее в очереди с
    фазы 3, переписать нельзя — «нормализация» на входе издателя была бы
    работой над несуществующим объектом.
    """
    if str(payload.get(PAYLOAD_ACTOR_KIND, "system")) != "agent":
        # Человек и контур каскада не образуют: их событие всегда корень.
        return 0
    try:
        parent = int(payload.get(PAYLOAD_DEPTH, 0))
    except (TypeError, ValueError):
        # Глубина, которую нельзя прочитать, — не «ноль по умолчанию»: событие
        # заявило себя агентским, и потерять счётчик значит потерять предел.
        return None
    depth = parent + 1
    try:
        RunBudget().claim_depth(depth)
    except BudgetExhausted:
        return None
    return depth


def _action_id(payload: Mapping[str, Any]) -> int | None:
    """Действие, породившее событие, — ЧЕТВЁРТЫЙ ключ payload (``AGENT-06``).

    Читается ОТДЕЛЬНО от обязательных полей, и это несущая часть, а не стиль.
    Внутри общего ``try`` :func:`_trigger` неудачное ``int(...)`` вернуло бы
    ``None`` для всего повода — то есть кривой провенанс превратился бы в
    ПОТЕРЮ триггера, и одно лишнее поле в сообщении из чужого процесса стало бы
    отказом обслуживать ход (``T-06-01-03``).

    Три вида «нет» дают один ответ ``None`` и все три законны: ключа нет вовсе
    (payload не наш), значение ``null`` (письмо принёс контур, а не действие),
    значение нечитаемо (сообщение испорчено). Провенанс адресует и ничего не
    разрешает — ход по любому из трёх обязан пройти.
    """
    raw = payload.get("action_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        log.info("agent.trigger.action_id_unreadable", value=repr(raw))
        return None


def _trigger(msg: Msg, payload: Mapping[str, Any], depth: int) -> Trigger | None:
    """Повод для хода из сообщения. ``None`` — событие ходом не оборачивается.

    ``tenant_id`` берётся из subject-сегмента [1] (``corecrm.{tenant_id}.events.…``
    — форма релея), остальное из payload. ``trigger_event_id`` совпадает с
    ``interaction_id``: у этого вида события ключ дедупа — само взаимодействие
    (докстрока :class:`~corecrm.app.agent.loop.Trigger`).

    Ключей у события пять, и читаются они РАЗНОЙ строгостью. ``client_id`` и
    ``interaction_id`` обязательны: без карточки и без взаимодействия разбирать
    нечего, и их отсутствие — законный отказ от хода. ``action_id`` необязателен
    (см. :func:`_action_id`), ``actor_kind`` и ``depth`` прочитаны раньше —
    отсечкой глубины.
    """
    try:
        tenant_id = uuid.UUID(msg.subject.split(".")[1])
        client_id = uuid.UUID(str(payload["client_id"]))
        interaction_id = uuid.UUID(str(payload["interaction_id"]))
    except (KeyError, ValueError, IndexError):
        return None
    return Trigger(
        tenant_id=tenant_id,
        client_id=client_id,
        interaction_id=interaction_id,
        trigger_event_id=interaction_id,
        depth=depth,
        trigger_action_id=_action_id(payload),
    )


async def agent_pass(
    psub: JetStreamContext.PullSubscription,
    *,
    deps_for: DepsFn,
    journal: TenantSession,
    batch: int = FETCH_BATCH,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> int:
    """Один проход: pull → отсечка → ход → ``ack``. Возвращает число ходов.

    Вынесен из вечного цикла намеренно — по образцу ``relay_pass``: узлы зовут
    его напрямую и смотрят состояние между проходами, без гонок и sleep'ов.

    Исключение из хода НАРУЖУ не гасится: сообщение остаётся неподтверждённым,
    сервер перевыдаст его после :data:`ACK_WAIT_SECONDS`, а дефект будет видно.
    Свернуть его в «ход не удался, ack» значило бы тихо терять триггеры.

    **Постоянный код — исключение из этого правила, и ``raise`` в его ветке НЕТ**
    (решение владельца ``D-11-17``, план ``11-23``). Прежний довод («исключение
    наружу не гасится, сообщение остаётся неподтверждённым, дефект будет видно»)
    держался на ПЕРЕВЫДАЧЕ. У завершённого события перевыдачи нет: его след —
    строка журнала контура и строка лога ``agent.trigger.terminated``, а ``raise``
    стоил бы только переподключения цикла на каждое мёртвое событие. Поэтому
    ветка завершает событие (``term()``) и идёт к следующему. Условие — ДВА:
    код постоянный И строка журнала легла. Без легшей строки следа у события нет
    вовсе, и такое событие поднимается и перевыдаётся, как до плана.

    **Порядок внутри ветки несущий: сначала строка журнала, потом ``term()``.**
    Обратный порядок при обрыве между ними терял бы последний след события;
    прямой при обрыве даёт одну лишнюю перевыдачу и вторую строку — at-least-once,
    как везде в контуре. ``ack`` в ветке отказа не зовётся ни при каком исходе.

    ``journal`` — транзакция тенанта для строки журнала контура; без неё отказ
    снова был бы виден только в логе. Параметр ОБЯЗАТЕЛЕН: умолчание «без
    журнала» было бы тихой заглушкой, и цикл, забывший его передать, проходил бы
    ``mypy`` (урок ``D-09-28``). Для лечимого кода запись — ДОБАВКА к логу и к
    ``raise``, а не их замена.
    """
    try:
        msgs = await psub.fetch(batch, timeout=timeout)
    except TimeoutError:
        # nats.errors.TimeoutError наследует TimeoutError: событий нет — это
        # нормальное состояние фонового агента, а не отказ.
        return 0

    ran = 0
    for msg in msgs:
        try:
            payload = json.loads(msg.data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Нечитаемый payload — яд: без term() сервер перевыдавал бы его
            # вечно, и агент молол бы одно сообщение вместо работы.
            log.warning("agent.trigger.poison", subject=msg.subject, error=repr(exc))
            await msg.term()
            continue

        # Отсечка глубины — ПЕРВОЕ действие над прочитанным событием, до сборки
        # зависимостей и до любой транзакции (T-05-09-01).
        depth = depth_of(payload) if isinstance(payload, dict) else None
        if depth is None:
            log.info(
                "agent.trigger.too_deep",
                subject=msg.subject,
                depth=payload.get(PAYLOAD_DEPTH) if isinstance(payload, dict) else None,
            )
            await msg.ack()
            continue

        trigger = _trigger(msg, payload, depth)
        if trigger is None:
            # Событие без карточки или без взаимодействия: разбирать нечего —
            # скип с ack, как у консюмера индексации.
            log.info("agent.trigger.incomplete", subject=msg.subject)
            await msg.ack()
            continue

        try:
            deps = await deps_for(trigger.tenant_id)
            outcome = await run_agent_turn(trigger, deps)
        except Exception as failed:
            # Событие НЕИСПОЛНИМО: учётки агента нет, клиента нет (внешний ключ
            # шага 0), база отказала. Сначала строка журнала контура, потом
            # решение: постоянный код и легшая строка — `term()` и следующее
            # событие; иначе тот же `raise`, что был, и перевыдача придёт.
            # `CancelledError` сюда не попадает (BaseException) — штатная
            # остановка процесса отказом контура не является.
            failure = failures.classify(failed)
            recorded = await failures.journal_failure(
                journal, trigger.tenant_id, component=DURABLE_NAME, failure=failure
            )
            if failures.is_permanent(failure) and recorded:
                await msg.term()
                log.warning(
                    "agent.trigger.terminated",
                    code=failure.code,
                    tenant_id=str(trigger.tenant_id),
                    trigger_event_id=str(trigger.trigger_event_id),
                    error=type(failed).__name__,
                )
                continue
            raise
        # ACK ПОСЛЕ ХОДА. Строка ниже — вторая половина Pitfall 6; первая —
        # ACK_WAIT_SECONDS, без которого копия подтвердила бы сообщение раньше.
        await msg.ack()
        ran += 1
        log.info(
            "agent.trigger.done",
            trigger_event_id=str(trigger.trigger_event_id),
            depth=depth,
            outcome=outcome.value if isinstance(outcome, Outcome) else str(outcome),
        )
    return ran


async def run_agent_consumer(
    *,
    nats_url: str,
    deps_for: DepsFn,
    reconcile: ReconcileFn,
    journal: TenantSession,
) -> None:
    """Вечный цикл агента: подключение → стрим и консюмер → проход → сверка.

    Ошибка соединения (NATS перезапустился, БД моргнула) — не смерть процесса:
    клиент закрывается, пауза :data:`RECONNECT_BACKOFF_SECONDS`, подключение
    заново; durable-консюмер переживает разрыв на сервере, и чтение продолжается
    с места остановки. Останавливает цикл только отмена (``CancelledError``
    проходит насквозь — её ждёт SIGTERM-обвязка cli).

    :func:`~corecrm.app.agent.loop.reconcile_stale_runs` зовётся МЕЖДУ проходами
    (аргументом ``reconcile``): незакрытый ход получает исход сверкой со строкой
    ленты, и отдельного процесса под watchdog не заводится.
    """
    while True:
        try:
            nc = await nats.connect(nats_url)
        except Exception as exc:  # любой отказ подключения = retry, не смерть
            log.warning("agent.consumer.connect.retry", target="nats", error=repr(exc))
            await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
            continue
        try:
            psub = await subscribe(nc.jetstream())
            while True:
                await agent_pass(psub, deps_for=deps_for, journal=journal)
                await reconcile()
        except Exception as exc:  # разрыв любого рода = reconnect
            log.warning("agent.consumer.loop.retry", error=repr(exc))
        finally:
            # Закрыть клиент и при штатном reconnect'е, и при отмене задачи:
            # CancelledError — BaseException и веткой выше не ловится.
            try:
                await nc.close()
            except Exception:  # закрытие уже мёртвого клиента ничего не должно
                pass
        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
