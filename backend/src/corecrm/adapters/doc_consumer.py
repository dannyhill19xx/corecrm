"""Третий durable-консюмер: загруженный документ разбирается и ложится в индекс.

**Ни одного нового транспорта.** Шина публикует ``document.attach`` в
``app.outbox``, релей (план ``03-11``) уносит строку в
``corecrm.{tenant}.events.document.attach``. Этот модуль — ТРЕТИЙ читатель того
же стрима рядом с ``indexer`` (воркер) и ``agent``: своё durable-имя, своя
позиция чтения на сервере, свой фильтр. Форма списана с
``adapters/agent_consumer.py`` целиком, включая приём «``StreamConfig`` здесь не
объявляется: имя стрима приезжает импортом из релея» — третье объявление стало
бы третьим местом расхождения.

ПОЧЕМУ КОНСЮМЕР В ``adapters``, А ЗАПИСЬ — В ``app``
----------------------------------------------------

``nats`` запрещён слоям ``app``/``domain`` контрактом слоёв, и это не
формальность: запись, умеющая читать очередь, не прогонялась бы в полосе без
брокера. Консюмер собирает повод, зовёт разбор у воркера и передаёт СТРАНИЦЫ в
``app.documents.intake.record_parsed_pages``; про то, откуда взялся повод, та не
спрашивает.

ПОЧЕМУ СТРАНИЦЫ ЕДУТ ЧЕРЕЗ HTTP, А НЕ РАЗБИРАЮТСЯ ЗДЕСЬ
--------------------------------------------------------

Движок импортирует ровно один процесс продукта (``D-16``), нарезчик живёт ровно
в одном другом (``app/chunking.py``, ``D-11``). Значит шов между ними
обязателен, и он не изобретается: воркер отдаёт страницы своей внутренней
поверхностью — ровно так же, как уже отдаёт решения агента.

**С ЭТОГО ПЛАНА КАЖДЫЙ РАЗОБРАННЫЙ ДОКУМЕНТ БУДИТ АГЕНТА**
-----------------------------------------------------------

``agent_consumer.FILTER_SUBJECT`` равен ``corecrm.*.events.interaction.created``
— тому же subject, который публикует разбор ниже. Значит с волны 4 у агента
появляется новый вид повода, и извлечения полей из документа у него ещё нет
(оно приезжает планом ``08-10``). Это названо ЗДЕСЬ, а не обнаружено через две
волны: ход на документе обязан завершаться объявленным исходом, не оставлять
незакрытых строк ``app.agent_run`` и не писать полей. Утверждает это узел
``tests/integration/test_document_parse.py``.

**Публиковать при ЗАГРУЗКЕ было нельзя, и это не деталь порядка.**
``worker/indexer.py`` строит корпус клиента из ``public.content_span``.
Опубликуй ``interaction.created`` в момент загрузки — и индекс собрался бы по
корпусу БЕЗ страниц документа, а настоящий не собрался бы никогда: второго
события не будет. Молча.

**НЕИСПОЛНИМОЕ СОБЫТИЕ ПИШЕТ СТРОКУ ЖУРНАЛА КОНТУРА** (план ``11-09``, OPS-06)
-----------------------------------------------------------------------------

Отказ, вылетевший из разбора наружу (повторяемый отказ воркера —
``document-not-stored`` на неправильно смонтированном томе, — отказ базы), до
этого плана оставлял след ТОЛЬКО в строке лога ``documents.consumer.loop.retry``.
Теперь он ложится строкой ``app.contour_error`` тенанта документа с компонентом
:data:`DURABLE_NAME` (ключ реестра здоровья ``docparse``) и кодом из ТИПА отказа:
отказ воркера — :data:`~corecrm.app.failures.WORKER_REFUSED`, остальное —
:func:`~corecrm.app.failures.classify`. Терминальные отказы (``TERMINAL_REFUSALS``)
строки журнала НЕ дают: это свойство ФАЙЛА, документ получает ``failed`` и
говорит об этом своей карточкой.

**Граница «ничего, кроме записи» сдвинута решением владельца ``D-11-17`` (план
``11-23``).** До него сообщение не подтверждалось ни при каком отказе и приходило
снова через :data:`ACK_WAIT_SECONDS`, каждая перевыдача — новая строка. Теперь
отказ с ПОСТОЯННЫМ кодом (:func:`~corecrm.app.failures.is_permanent` —
``event.subject_missing``: запись, на которую ссылается событие, исчезла и не
появится) после ЛЕГШЕЙ строки журнала завершается (``term()``), и строка — его
последний след. Лечимый отказ (``worker.refused``: том, воркер — лечится
обстановкой) перевыдаётся как прежде. Постоянный отказ, чья строка НЕ легла
(тенанта нет — граница ``11-09``; запись отказала), тоже перевыдаётся: завершить
его значило бы стереть событие без следа. Предела перевыдач и парковки
по-прежнему нет — владелец отверг их прямо. Довод порядка «строка, затем
``term()``» — в докстроке ``agent_consumer.agent_pass``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, LiteralString

import nats
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import ConsumerConfig

from corecrm.adapters.document_worker import DocumentParseFailed, DocumentWorkerClient
from corecrm.adapters.nats_relay import (
    RECONNECT_BACKOFF_SECONDS,
    STREAM_NAME,
    ensure_stream,
)
from corecrm.app import failures
from corecrm.app.commands.document_attach import AttachDocument
from corecrm.app.documents.intake import (
    ParseRecorded,
    document_id,
    mark_parse_failed,
    record_parsed_pages,
)
from corecrm.app.documents.report import ParsedPageFacts, parse_report, parse_state_of
from corecrm.app.failures import TenantSession
from corecrm.app.mail.ingest import INTERACTION_CREATED, PAYLOAD_ACTOR_KIND, PAYLOAD_DEPTH
from corecrm.app.outbox import publish
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import TenantId
from corecrm.logging import get_logger

__all__ = [
    "ACK_WAIT_SECONDS",
    "DURABLE_NAME",
    "FETCH_BATCH",
    "FETCH_TIMEOUT_SECONDS",
    "FILTER_SUBJECT",
    "TERMINAL_REFUSALS",
    "DepsFn",
    "DocOutcome",
    "DocTrigger",
    "ParseDeps",
    "docparse_pass",
    "ensure_consumer",
    "failure_of",
    "parse_one",
    "run_doc_consumer",
    "subscribe",
]

log = get_logger("corecrm.documents.consumer")

# ---------------------------------------------------------------------------
# Настройки консюмера. StreamConfig НЕ объявляется здесь: имя стрима и его
# subjects приезжают импортом из релея (``nats_relay``) — третье объявление
# было бы третьим местом расхождения, а паритет с воркером держит узел на ДВУХ
# файлах (``test_outbox_relay.py::test_stream_config_parity_with_worker``).
# ---------------------------------------------------------------------------

#: Имя durable-консюмера. Третий рядом с ``indexer`` и ``agent``, а не вместо
#: них: одно сообщение получают все трое, каждый со своей позицией чтения.
DURABLE_NAME: Final = "docparse"

#: Что вычитывает разбор. Имя команды, а не доменного события: строку
#: ``app.outbox`` пишет ШИНА, и subject'ом она ставит имя команды
#: (``bus.py``: ``subject=meta.name``). Имя берётся у самой команды, а не
#: повторяется литералом: переименование команды увело бы subject, и фильтр
#: перестал бы ловить — молча, потому что пустая очередь неотличима от
#: отсутствия документов.
FILTER_SUBJECT: Final = f"corecrm.*.events.{AttachDocument.Meta.name}"

#: Сколько сервер ждёт подтверждения, прежде чем выдать сообщение снова, секунды.
#:
#: **Арифметика и следствие.** Клиент разбора ждёт ответа воркера
#: :data:`~corecrm.adapters.document_worker.PARSE_TIMEOUT_SECONDS` = 660 с (600 —
#: чужая работа впереди в очереди к модели, 60 — своя); сверх этого идёт
#: транзакция записи страниц и спанов. 780 = 660 + 120 запаса, и форма та же,
#: что у консюмера агента (420 = 300 + 120). Умолчание JetStream — **30 с** —
#: здесь непригодно ПО ПОСТРОЕНИЮ: переотправка пришла бы посреди живого
#: разбора, копия упёрлась бы в заявку ``parse_state`` и подтвердила бы
#: сообщение за оригинал, а краш оригинала после этого потерял бы документ в
#: состоянии ``parsing`` навсегда.
ACK_WAIT_SECONDS: Final = 780.0

#: Сколько сообщений забирает один pull. **Единица, и это не осторожность.**
#: Разбор длится десятки секунд; сообщения, взятые в тот же батч, ждали бы
#: своей очереди неподтверждёнными, и на третьем :data:`ACK_WAIT_SECONDS`
#: перестал бы их покрывать.
FETCH_BATCH: Final = 1

#: Сколько ждать сообщений, прежде чем спросить сервер заново, секунды.
FETCH_TIMEOUT_SECONDS: Final = 30

#: Отказы разбора, после которых ПОВТОРЯТЬ НЕЧЕГО: файл не изменится.
#:
#: Они записывают документу состояние ``failed`` и подтверждают сообщение.
#: Оставить их неподтверждёнными значило бы молоть один битый PDF вечно вместо
#: работы — ровно то, от чего защищает ``term()`` у ядовитого payload'а.
TERMINAL_REFUSALS: Final = frozenset({"format-unsupported", "document-broken", "document-too-long"})

#: Отказы, после которых повторять НАДО, и они НЕ перечислены — это дополнение
#: множества выше. Так объявлено намеренно: новый отказ воркера по умолчанию
#: становится повторяемым, то есть документ ждёт починки, а не объявляется
#: битым. Ошибиться в эту сторону дешевле: «не разобрался, повторим» чинится
#: администратором, «объявлен битым» — нет.
#:
#: Самый частый из них — ``document-not-stored``: так выглядит том хранилища,
#: смонтированный НЕ обоим процессам. Пометь его ``failed`` — и на
#: неправильно собранном контуре каждый документ навсегда стал бы битым.

#: Параметры команды загрузки из журнала действий. Отсюда разбор узнаёт, КАКОЙ
#: документ ему разбирать: событие шины несёт ``action_id`` и субъекта команды
#: (карточку клиента), а хэша содержимого в нём нет — payload у шины один на все
#: команды и расширению под одну не подлежит.
#:
#: ``command`` в предикате обязателен: ``action_id`` из чужого события указал бы
#: на строку другой команды, и разбор пошёл бы по её параметрам.
_ACTION_PARAMS_SQL: Final[LiteralString] = (
    "select params from app.action_log where id = %s and command = %s"
)


class DocOutcome(StrEnum):
    """Чем кончился ВЫЗОВ разбора. Ни один исход не молчит.

    ``RECORDED`` и ``FAILED`` пишут состояние документа; ``ALREADY_PARSED`` не
    пишет ничего и ходом не является — это свойство ДОСТАВКИ, ровно как
    ``ALREADY_RAN`` у агента. ``INCOMPLETE`` — событие, из которого документ не
    собирается: разбирать нечего, и сообщение подтверждается.
    """

    RECORDED = "recorded"
    FAILED = "failed"
    ALREADY_PARSED = "already_parsed"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class DocTrigger:
    """Повод для разбора: тенант, действие загрузки и карточка."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID
    action_id: int


@dataclass(frozen=True, slots=True)
class ParseDeps:
    """Всё, чем разбор располагает. Собирает их процесс (``cli.py``).

    ``session`` — транзакция тенанта. Функция, а не готовая транзакция: разбор
    открывает ДВЕ — короткую на чтение параметров и рабочую на запись, — потому
    что между ними стоит обращение к воркеру длиной до одиннадцати минут.
    Держать транзакцию открытой всё это время значило бы держать соединение и
    строчную блокировку ради ожидания сети.
    """

    session: Callable[[uuid.UUID], AbstractAsyncContextManager[UnitOfWork]]
    parser: DocumentWorkerClient


#: Сборка зависимостей разбора по тенанту. Живёт в процессе (``cli.py``), а не
#: здесь: консюмер знает про очередь, а не про то, из чего собран контур.
DepsFn = Callable[[uuid.UUID], Awaitable[ParseDeps]]


async def ensure_consumer(
    js: JetStreamContext,
    *,
    durable: str = DURABLE_NAME,
    ack_wait: float = ACK_WAIT_SECONDS,
) -> None:
    """Идемпотентно объявить durable-консюмера С НУЖНЫМ ``ack_wait``.

    Отдельным шагом, а не аргументом ``pull_subscribe``, и по той же причине,
    что у агента: ``nats-py`` 2.15 создаёт консюмера только если его ещё нет, и
    на существующем durable переданный ``config`` игнорируется МОЛЧА. Консюмер,
    однажды созданный с умолчанием 30 с, так и остался бы на 30 с, а константа
    выше стала бы комментарием.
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
    """Стрим, консюмер с нужным ``ack_wait``, привязка к нему."""
    await ensure_stream(js)
    await ensure_consumer(js)
    return await js.pull_subscribe_bind(DURABLE_NAME, stream=STREAM_NAME)


def _trigger(msg: Msg, payload: Mapping[str, Any]) -> DocTrigger | None:
    """Повод из сообщения. ``None`` — событие разбором не оборачивается.

    ``tenant_id`` берётся из subject-сегмента [1] (``corecrm.{tenant}.events.…``
    — форма релея), остальное из payload шины. ``subject_id`` у этой команды
    есть КАРТОЧКА (``Subject("client", "client_id")``), и это не оговорка: у
    команды один субъект, и им объявлен клиент.
    """
    try:
        tenant_id = uuid.UUID(msg.subject.split(".")[1])
        client_id = uuid.UUID(str(payload["subject_id"]))
        action_id = int(payload["action_id"])
    except (KeyError, ValueError, IndexError, TypeError):
        return None
    return DocTrigger(tenant_id=tenant_id, client_id=client_id, action_id=action_id)


async def _content_hash_of(uow: UnitOfWork, trigger: DocTrigger) -> str | None:
    """``content_hash`` загруженного файла — из параметров ДЕЙСТВИЯ.

    Журнал действий и есть то место, где параметры команды сохранены целиком
    (``app.action_log.params``, ревизия ``0004``), а ``content_hash`` среди
    чувствительных ключей не значится и редактированию не подлежит: это адрес
    байтов, а не секрет.
    """
    cursor = await uow.execute(_ACTION_PARAMS_SQL, (trigger.action_id, AttachDocument.Meta.name))
    row = await cursor.fetchone()
    if row is None:
        return None
    params = row[0]
    if isinstance(params, str):  # драйвер отдал jsonb строкой
        params = json.loads(params)
    if not isinstance(params, Mapping):
        return None
    value = params.get("content_hash")
    return str(value) if isinstance(value, str) else None


def _say(trigger: DocTrigger, recorded: ParseRecorded, report: Mapping[str, Any]) -> None:
    """ТРЕТИЙ дом отчёта — строка лога эксплуатации (``D-05``).

    Пишется на КАЖДОМ разборе, включая чистый, и это не многословие: лог,
    молчащий на исправном документе, не даёт базы для сравнения в тот день,
    когда документ вдруг перестал разбираться. Именно поэтому строка одна и та
    же по составу — меняются только числа.

    Величин пять, и они названы ПОИМЁННО: документ, страниц всего, страниц без
    текста, число распознанных, версия конвейера — плюс итоговое состояние.
    Строка структурная (``structlog``), а не собранная f-строкой: сравнивать
    два разбора глазами по прозе невозможно.
    """
    log.info(
        "documents.parse.done",
        document_id=str(recorded.document_id),
        client_id=str(recorded.client_id),
        tenant_id=str(trigger.tenant_id),
        pages_total=int(report["pages_total"]),
        pages_without_text=int(report["pages_without_text"]),
        pages_with_text=int(report["pages_with_text"]),
        pages_ocr=int(report["pages_ocr"]),
        pipeline_version=str(report["pipeline_version"]),
        parse_state=recorded.parse_state,
    )


async def parse_one(trigger: DocTrigger, deps: ParseDeps) -> DocOutcome:
    """Разбор одного документа целиком: параметры → воркер → запись → событие.

    Транзакций ДВЕ, и граница между ними — обращение к воркеру. Первая читает
    параметры действия и состояние документа; вторая пишет страницы, спаны,
    отчёт, состояние и событие. Держать одну на всё значило бы держать
    соединение и строчную блокировку одиннадцать минут, пока идёт разбор.

    **Порядок внутри ВТОРОЙ транзакции несущий:** заявка (она же ключ
    идемпотентности) → страницы → спаны → событие ``interaction.created``.
    Событие последним потому, что его читает индексатор воркера и строит корпус
    из ``public.content_span``: опубликуй раньше спанов — и корпус соберётся
    пустым, а настоящий не соберётся никогда, потому что второго события не
    будет.
    """
    async with deps.session(trigger.tenant_id) as uow:
        content_hash = await _content_hash_of(uow, trigger)
    if content_hash is None:
        log.info(
            "documents.parse.incomplete",
            action_id=trigger.action_id,
            tenant_id=str(trigger.tenant_id),
        )
        return DocOutcome.INCOMPLETE

    target = document_id(trigger.tenant_id, content_hash)

    try:
        parsed = await deps.parser.parse(tenant_id=trigger.tenant_id, content_hash=content_hash)
    except DocumentParseFailed as refused:
        if refused.status not in TERMINAL_REFUSALS:
            # Повторять НАДО: документ ждёт починки контура, а не объявления
            # битым. Сообщение остаётся неподтверждённым, сервер перевыдаст.
            log.warning(
                "documents.parse.retry",
                document_id=str(target),
                tenant_id=str(trigger.tenant_id),
                status=refused.status,
            )
            raise
        async with deps.session(trigger.tenant_id) as uow:
            marked = await mark_parse_failed(uow, document_id=target, refusal=refused.status)
        log.warning(
            "documents.parse.failed",
            document_id=str(target),
            tenant_id=str(trigger.tenant_id),
            status=refused.status,
            marked=marked,
        )
        return DocOutcome.FAILED if marked else DocOutcome.ALREADY_PARSED

    report = parse_report(
        pages_total=parsed.report.pages_total,
        pages=tuple(ParsedPageFacts(page=page.page, chars=len(page.text)) for page in parsed.pages),
        tables_found=parsed.report.tables_found,
        pipeline_version=parsed.report.pipeline_version,
        approximate_pages=parsed.report.approximate_pages,
        pages_ocr=parsed.report.pages_ocr,
    )
    state = parse_state_of(report)

    async with deps.session(trigger.tenant_id) as uow:
        recorded = await record_parsed_pages(
            uow,
            tenant_id=trigger.tenant_id,
            document_id=target,
            pages=tuple((page.page, page.text) for page in parsed.pages),
            report=report,
            parse_state=state,
        )
        if recorded is None:
            log.info(
                "documents.parse.already",
                document_id=str(target),
                tenant_id=str(trigger.tenant_id),
            )
            return DocOutcome.ALREADY_PARSED

        # ПОСЛЕ спанов и в ТОЙ ЖЕ транзакции. Форма payload — та же, что у
        # почты и мессенджера: консюмер индексации читает `client_id`, консюмер
        # агента — происхождение и глубину. `actor_kind='system'` потому, что
        # разбор есть работа КОНТУРА: файл принёс человек, но событие породил
        # процесс, и каскада агента отсюда не начинается.
        await publish(
            uow,
            tenant=TenantId(trigger.tenant_id),
            subject=INTERACTION_CREATED,
            payload={
                "interaction_id": str(recorded.interaction_id),
                "client_id": str(recorded.client_id),
                "action_id": trigger.action_id,
                PAYLOAD_ACTOR_KIND: "system",
                PAYLOAD_DEPTH: 0,
            },
        )

    _say(trigger, recorded, report)
    return DocOutcome.RECORDED


def failure_of(failed: BaseException) -> failures.Failure:
    """Код отказа разбора ПО ТИПУ: отказ воркера — свой код, остальное — общий разбор.

    Тип адаптера (:class:`DocumentParseFailed`) слою ``app`` недоступен по
    контракту слоёв, поэтому его сводит к коду ЗДЕСЬ, кодом из того же перечня
    :data:`~corecrm.app.failures.FAILURES`, — второго перечня не заводится.
    """
    if isinstance(failed, DocumentParseFailed):
        return failures.WORKER_REFUSED
    return failures.classify(failed)


async def docparse_pass(
    psub: JetStreamContext.PullSubscription,
    *,
    deps_for: DepsFn,
    journal: TenantSession,
    batch: int = FETCH_BATCH,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> int:
    """Один проход: pull → разбор → ``ack``. Возвращает число разобранных.

    Вынесен из вечного цикла намеренно — по образцу ``relay_pass`` и
    ``agent_pass``: узлы зовут его напрямую и смотрят состояние между
    проходами, без гонок и sleep'ов.

    ``ack`` — ПОСЛЕДНИМ, и это половина шва. JetStream перевыдаёт только
    НЕподтверждённое; подтвердить до записи значило бы превратить at-least-once
    в at-most-once, и краш между ``ack`` и коммитом терял бы документ навсегда в
    состоянии ``parsing``.
    """
    try:
        msgs = await psub.fetch(batch, timeout=timeout)
    except TimeoutError:
        # nats.errors.TimeoutError наследует TimeoutError: событий нет — это
        # нормальное состояние фонового разбора, а не отказ.
        return 0

    parsed = 0
    for msg in msgs:
        try:
            payload = json.loads(msg.data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Нечитаемый payload — яд: без term() сервер перевыдавал бы его
            # вечно, и разбор молол бы одно сообщение вместо работы.
            log.warning("documents.parse.poison", subject=msg.subject, error=repr(exc))
            await msg.term()
            continue

        trigger = _trigger(msg, payload) if isinstance(payload, dict) else None
        if trigger is None:
            log.info("documents.parse.unreadable", subject=msg.subject)
            await msg.ack()
            continue

        try:
            deps = await deps_for(trigger.tenant_id)
            outcome = await parse_one(trigger, deps)
        except Exception as failed:
            # Строка журнала контура — первой. Затем постоянный код при легшей
            # строке завершает событие (`term()`), а всё остальное — тот же
            # `raise`: сообщение не подтверждается, перевыдача придёт (граница —
            # в докстроке модуля).
            failure = failure_of(failed)
            recorded = await failures.journal_failure(
                journal, trigger.tenant_id, component=DURABLE_NAME, failure=failure
            )
            if failures.is_permanent(failure) and recorded:
                await msg.term()
                log.warning(
                    "documents.parse.terminated",
                    code=failure.code,
                    tenant_id=str(trigger.tenant_id),
                    action_id=trigger.action_id,
                    error=type(failed).__name__,
                )
                continue
            raise
        # ACK ПОСЛЕ РАЗБОРА. Исключение наружу НЕ гасится: сообщение остаётся
        # неподтверждённым, сервер перевыдаст его после ACK_WAIT_SECONDS, а
        # дефект будет видно. Свернуть его в «не разобралось, ack» значило бы
        # тихо терять документы.
        await msg.ack()
        if outcome is DocOutcome.RECORDED:
            parsed += 1
    return parsed


async def run_doc_consumer(*, nats_url: str, deps_for: DepsFn, journal: TenantSession) -> None:
    """Вечный цикл разбора: подключение → стрим и консюмер → проход.

    Ошибка соединения (NATS перезапустился, БД моргнула) — не смерть процесса:
    клиент закрывается, пауза :data:`RECONNECT_BACKOFF_SECONDS`, подключение
    заново; durable-консюмер переживает разрыв на сервере, и чтение продолжается
    с места остановки. Останавливает цикл только отмена (``CancelledError``
    проходит насквозь — её ждёт SIGTERM-обвязка cli).

    Сверки между проходами здесь НЕТ, в отличие от агента, и это не пропуск:
    незакрытый ход агента подобрать некому, а документ, оставшийся в
    ``parsing``, подберёт перевыдача НЕподтверждённого сообщения — она и есть
    watchdog этого процесса.
    """
    while True:
        try:
            nc = await nats.connect(nats_url)
        except Exception as exc:  # любой отказ подключения = retry, не смерть
            log.warning("documents.consumer.connect.retry", target="nats", error=repr(exc))
            await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
            continue
        try:
            psub = await subscribe(nc.jetstream())
            while True:
                await docparse_pass(psub, deps_for=deps_for, journal=journal)
        except Exception as exc:  # разрыв любого рода = reconnect
            log.warning("documents.consumer.loop.retry", error=repr(exc))
        finally:
            # Закрыть клиент и при штатном reconnect'е, и при отмене задачи:
            # CancelledError — BaseException и веткой выше не ловится.
            try:
                await nc.close()
            except Exception:  # закрытие уже мёртвого клиента ничего не должно
                pass
        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
