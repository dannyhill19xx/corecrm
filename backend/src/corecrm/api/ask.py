"""``POST /api/ask`` — поток ответа по истории клиента (``ASK-01``, ``D-51``).

**Право проверяется на уровне КЛИЕНТА и ДО retrieval (``ACCESS-05``, ``D-07``).**
Это не порядок ради порядка: воркер читает корпус с видимостью на ВЕСЬ ТЕНАНТ —
он единственный, кому это законно (``D-19``), — и увидел бы фрагменты клиента,
которого спрашивающий не видит. Значит отсечь обязан API, и отсечь ДО вызова.
Отсекает ``store.corpus_state``, и он специально не спрашивает «существует ли
клиент»: RESTRICTIVE-политики на ``public.content_span`` и
``public.history_event`` фильтруют строки до ``where``, поэтому невидимый клиент
и несуществующий идентификатор выполняют один и тот же SQL и дают один и тот же
поток — побайтово, по построению.

**Отказных состояний корпуса ДВА, и они говорят о разном (``WR-04``).**
«Записей нет» — утверждение об АРХИВЕ, «фрагментов активной версии нет» — об
ИНДЕКСЕ. До плана ``02-27`` второе сообщалось первым, то есть сервер утверждал
про архив то, чего не проверял: после бампа ``ACTIVE_CHUNKER_VERSION`` и до
прогона писателя (``D-05`` кладёт новые спаны РЯДОМ со старыми) ASK выключался
целиком, а человеку сообщалось, что его переписки не существует.

**Недоступность модели — СОСТОЯНИЕ, а не исключение (``D-55``).** Воркера нет ⇒
CRM работает целиком, а ASK честно недоступен: поток открывается, приезжает
событие ``error`` с машинной причиной, и панель показывает объявленное
состояние. Пятисотка тут была бы регрессом: фаза 1 работала без модели.

**Отмена доходит до модели (``D-49``).** Цепочка целиком: браузер закрывает
соединение → ``EventSourceResponse`` закрывает генератор ответа → выход из
``worker_stream`` рвёт HTTP к воркеру → воркер видит уход читателя и закрывает
генератор движка ТЕМ ЖЕ потоком, который его крутил → ``httpx.stream`` внутри
движка выходит из ``with`` → соединение к ``llama-server`` закрыто → сервер
видит ``is_connection_closed``, ставит ``should_stop`` и постит
``SERVER_TASK_TYPE_CANCEL`` на живой ``id_task``. Порви её в любом звене — и
единственный слот (``-np 1``) останется занят до ``max_tokens``.

**Запись ответа — вне отмены потока (``D-11-38``, план ``11-24``).** Отмена из
абзаца выше доходит и до записи ответа: ``await`` в ``finally`` генератора её
получал, и ответ хода, дошедшего до ``done``, терялся, когда браузер закрывал
поток сразу за терминатором (замер ``11-15``: сохранено 3 из 18). Поэтому запись —
отдельная задача в реестре модуля, а останов API дожидается её до закрытия пула в
пределах окна Docker либо бросает со строкой лога, называющей ход. Довод — в
докстроке ``_relay``.

**Историю в промпт кладёт сервер (``D-39``).** Запрос принимает вопрос и клиента
— и ничего больше. Прими он «прошлые ходы» с фронта, и получился бы канал
подмены промпта, невидимый в аудите: диалог команд не порождает, и в
``action_log`` от него нет ни строки.

**Вопрос и ответ в ``history_event`` НЕ попадают (``D-45``).** Диалог живёт
отдельно от сквозной ленты клиента: запись в общую ленту сделала бы личный
черновик общим и разошлась бы с ``D-44``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints
from sse_starlette.sse import EventSourceResponse

from corecrm.adapters.worker_client import (
    ANSWER_INTERRUPTED,
    WorkerUnavailable,
    ask_available,
    worker_stream,
)
from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.ask import store
from corecrm.app.ask.events import (
    AskErrorReason,
    AskEvent,
    DoneEvent,
    ErrorEvent,
    StageEvent,
    TokenEvent,
    error_event,
    sources_of,
)
from corecrm.app.ask.prompt import CONTEXT_LEAD, SYSTEM_PROMPT
from corecrm.app.ask.session import HISTORY_LEAD
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.clients.chain import merge_chain
from corecrm.domain.access import capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from corecrm.logging import get_logger

__all__ = [
    "ANSWER_WRITE_CANCEL_SECONDS",
    "ANSWER_WRITE_DRAIN_SECONDS",
    "ASK_QUESTION_MAX_LENGTH",
    "AskQuestion",
    "AskStream",
    "drain_answer_writes",
    "router",
    "worker_payload",
]

log = get_logger("corecrm.api.ask")

router = APIRouter(tags=["ask"])

#: Право на вопрос — то же, что на чтение карточки.
#:
#: Отдельного ``ask:read`` нет намеренно, и это та же аргументация, что у ленты:
#: вопрос о клиенте — это карточка, прочитанная другим способом, и роли, которая
#: видит запись, но не имеет права спросить о ней, в модели прав не существует.
READ_CLIENTS = capability("client:read")

#: Сколько ждать, пока браузер заберёт очередное событие.
#:
#: Не про генерацию: генерация идёт на той стороне и своего таймаута не имеет.
#: Это про читателя, который перестал читать, не закрыв соединение, — например
#: вкладку, усыплённую системой. Без него такой читатель держал бы поток к
#: воркеру, а значит и слот модели, до бесконечности.
SEND_TIMEOUT: Final = 30.0

#: Потолок длины вопроса. **Одно число на два дерева.**
#:
#: Потолок — не про модель, а про поверхность: вопрос на сто тысяч знаков это не
#: вопрос, а способ занять единственный слот. Про модель он быть и не может —
#: окно у неё своё, и его считает воркер.
#:
#: Число взято то, которое человек уже видит счётчиком в поле
#: (``frontend/src/lib/copy.ts``: ``ASK_QUESTION_MAX_LENGTH``), и это меньшее из
#: трёх, что объявлялись до плана ``02-22`` (сервер — 2000, браузер — 500,
#: докстрока потока — 500). Направление выбора несимметрично: расширять потолок
#: молча нельзя — поверхность начала бы принимать то, о чём человеку не сказали;
#: сужать до уже объявленного безопасно, потому что интерфейс это число и так
#: показывает.
#:
#: Литерал в присваивании, а не выражение: согласие с браузером сверяет узел
#: ``tests/unit/test_ask_question_limit.py``, читающий ОБА файла текстом (свести
#: их импортом нечем — деревья разные). Вычисляемое значение сделало бы сверку
#: невозможной, ровно как у ``ACTIVE_CHUNKER_VERSION``.
ASK_QUESTION_MAX_LENGTH: Final = 500

#: Сколько останов API ждёт незавершённые записи ответа, секунд (``D-11-38``).
#:
#: Вместе с :data:`ANSWER_WRITE_CANCEL_SECONDS` — 6 с, и это меньше 10 с, которые
#: Docker даёт контейнеру между SIGTERM и SIGKILL: у ``compose.yaml`` нет
#: ``stop_grace_period``. Запись — одна строка ``UPDATE``, на живой базе это
#: миллисекунды; пять секунд ждёт только запись, повисшая на мёртвой базе, и её
#: останов бросает со строкой лога, а не держит до SIGKILL.
ANSWER_WRITE_DRAIN_SECONDS: Final = 5.0

#: Сколько ждать ОТМЕНЫ брошенной записи, секунд: запись, повисшая в откате, не
#: обязана пережить окно Docker. Довод суммы — у :data:`ANSWER_WRITE_DRAIN_SECONDS`.
ANSWER_WRITE_CANCEL_SECONDS: Final = 1.0

#: Незавершённые записи ответа — СИЛЬНЫЕ ссылки. Цикл событий держит задачи
#: слабо (``asyncio/tasks.py:946``), и задача без владельца могла бы исчезнуть
#: посреди записи. Колбэк завершения снимает задачу отсюда.
_ANSWER_WRITES: Final[set[asyncio.Task[None]]] = set()

#: Префикс имени задачи записи; хвост — номер хода. По нему строка лога о брошенной
#: записи называет ход, который потерял ответ.
_ANSWER_TASK_PREFIX: Final = "ask.answer:"

#: Отказное состояние корпуса → причина события. Отображение, а не два ``if``.
#:
#: Форма выбрана затем, чтобы связь была ПОЛНОЙ и проверяемой глазом: состояние
#: ``ready`` в словаре отсутствует, и это единственный способ дойти до воркера.
#: Появись четвёртое состояние корпуса без своей строки здесь — ``.get`` вернёт
#: ``None``, и вопрос молча уедет модели по пустому контексту; поэтому у
#: словаря объявлен тип, и ``mypy`` краснеет на ключе, которого нет в
#: :data:`~corecrm.app.ask.store.CorpusState`.
_CORPUS_REFUSAL: Final[dict[store.CorpusState, AskErrorReason]] = {
    "empty": "empty-history",
    "not-indexed": "not-indexed",
}


class AskQuestion(BaseModel):
    """Что спрашивают и о ком. Истории здесь нет и быть не может (``D-39``)."""

    model_config = ConfigDict(frozen=True)

    client_id: uuid.UUID

    #: ``strip_whitespace`` обязателен, и это не гигиена, а согласование с
    #: таблицей: ограничение ``app.ask_turn`` проверяет ``btrim(question)``, и
    #: между ним и ``min_length=1`` без обрезки помещается ровно ``"   "`` —
    #: pydantic пропускает, ``CheckViolation`` летит из ``store._APPEND``, и
    #: ловить её некому (``WR-05``). Обрезка приводит валидацию поверхности к
    #: ограничению таблицы, а не наоборот: 500 на пользовательском вводе проект
    #: себе не позволяет — 400 и 403 в остальных обработчиках выписаны поимённо.
    #:
    #: **Форма именно ``StringConstraints``, а не ``Field(strip_whitespace=True)``.**
    #: Второе pydantic 2.13 принимает, предупреждает про «extra keyword argument»
    #: — и НЕ ОБРЕЗАЕТ: аргумент уезжает в ``json_schema_extra``. То есть правка,
    #: выглядящая как починка, оставила бы 500 на месте, а узел ниже —
    #: единственное, что отличает одно от другого.
    question: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=ASK_QUESTION_MAX_LENGTH),
    ]

    #: «+ Новый диалог» (``D-42``): стереть прежнюю сессию вместе с историей.
    #:
    #: Поле запроса, а не отдельный эндпоинт: стирание и следующий вопрос — одно
    #: действие человека, и разделив их, мы получили бы состояние «диалог стёрт,
    #: вопрос не задан», в котором панель пуста, а причина неизвестна.
    fresh: bool = False


class AskStream(EventSourceResponse):
    """``EventSourceResponse`` с ОБЪЯВЛЕННЫМ типом содержимого.

    Нужен ровно ради OpenAPI. Базовый класс задаёт ``media_type`` в
    ``__init__``, а не атрибутом класса, поэтому FastAPI, собирая документ,
    видит ``None`` и подставляет ``application/json`` — то есть контракт обещал
    бы браузеру JSON там, где приезжает ``text/event-stream``. Один атрибут
    делает документ честным, и от него же зависит, что ``openapi-typescript``
    положит схему событий в ``components``.
    """

    media_type = "text/event-stream"


def _authorize(profile: Session, command: str) -> None:
    """Одна форма отказа на обработчик. Тот же приём, что в ``api/search.py``."""
    try:
        require_capability(profile.actor, READ_CLIENTS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


def _sse(event: AskEvent) -> dict[str, str]:
    """Одно событие контракта — в одну рамку SSE.

    Тип события едет ВНУТРИ JSON (поле ``event`` — дискриминатор
    :data:`~corecrm.app.ask.events.AskEvent`), а не в SSE-поле ``event:``.
    Продублируй его рамкой — и у типа появилось бы два источника, которые
    рано или поздно разойдутся; браузер здесь читает поток голым ``fetch`` +
    ``ReadableStream`` (канон ``STACK.md §7``) и разбирает JSON сам.
    """
    return {"data": event.model_dump_json()}


#: Что именно приезжает в теле ответа. Строка нужна потому, что схему тела
#: OpenAPI для не-JSON поверхности объявить нечем: FastAPI ставит туда
#: ``{"type": "string"}`` и подменяет ссылку на модель, если её задать руками
#: (проверено — получается гибрид ``$ref`` + ``type``). Схемы самих событий в
#: ``components`` при этом ЕСТЬ (их регистрирует ``response_model``), и
#: ``api-types.d.ts`` их получает; здесь называется связь между рамкой и схемой.
_STREAM_DESCRIPTION: Final = (
    "text/event-stream. В поле `data` каждой рамки лежит один объект AskEvent: "
    "StageEvent | TokenEvent | SourcesEvent | DoneEvent | ErrorEvent, "
    "различаемые полем `event`. Поток заканчивается DoneEvent или ErrorEvent; "
    "поток без них считается оборванным (D-50), автореконнекта нет."
)


@router.post(
    "/api/ask",
    response_model=AskEvent,
    response_class=AskStream,
    responses={200: {"description": _STREAM_DESCRIPTION}},
    summary="Поток ответа по истории клиента",
)
async def ask(profile: Session, question: AskQuestion) -> AskStream:
    """Ответ по истории клиента потоком типизированных событий.

    ``response_model`` объявлен объединением событий, хотя обработчик возвращает
    поток: FastAPI пропускает валидацию, когда обработчик отдал ``Response``, а
    документ при этом получает схему. Без неё ``api-types.d.ts`` событий бы не
    увидел, и фронтенд завёл бы четвёртый источник правды о контракте.
    """
    _authorize(profile, command="ask.question")

    client_id = ClientId(question.client_id)
    database = get_database()

    # Транзакция ПЕРВАЯ: право, окно диалога и запись вопроса. Держать её
    # открытой на время генерации значило бы занять соединение пула на десятки
    # секунд, ничего с базой всё это время не делая.
    async with database.unit_of_work(profile.actor) as connection:
        if question.fresh:
            await store.reset_dialogue(connection, client_id)
        chain = list(await merge_chain(connection, client_id))
        refusal = _CORPUS_REFUSAL.get(await store.corpus_state(connection, client_id))
        if refusal is not None:
            # Модель не зовётся ни в одном из двух отказных состояний — слот не
            # тратится на заведомо пустой контекст, и ход в историю не пишется:
            # диалога про невидимого клиента не бывает.
            #
            # `empty` по-прежнему означает три случая разом, и они обязаны быть
            # неразличимы: клиента нет, клиента не видно, у клиента пусто
            # (`D-18`, `D-48`). `not-indexed` к ним НЕ присоединяется: чтобы его
            # получить, надо видеть записи клиента, а невидимый их не даёт.
            return AskStream(_declared(error_event(refusal)))

        session_id, dialogue = await store.open_dialogue(connection, client_id)
        turn_id, turn_ord = await store.append_question(
            connection, session_id=session_id, question=question.question
        )
        history = list(dialogue.history_lines())

    if not ask_available():
        # `D-55`: воркер не настроен. Это СОСТОЯНИЕ, и оно объявлено; остальная
        # CRM продолжает работать. Вопрос при этом уже лежит в истории — человек
        # вернётся и увидит, что спрашивал.
        return AskStream(_declared(error_event("model-unavailable")))

    payload = worker_payload(
        profile.actor, client_id, chain=chain, question=question.question, history=history
    )

    return AskStream(
        _relay(payload, actor=profile.actor, turn_id=turn_id, turn_ord=turn_ord),
        send_timeout=SEND_TIMEOUT,
    )


def worker_payload(
    actor: Actor,
    client_id: ClientId,
    *,
    chain: Sequence[str],
    question: str,
    history: Sequence[str],
) -> dict[str, object]:
    """Тело запроса к воркеру. Один дом на двух читателей: панель вопроса и поверхность MCP."""
    return {
        "tenant_id": str(actor.tenant),
        "client_id": str(client_id),
        # Цепочка объединений — СКОУП КОРПУСА (``D-10-25``, исход 1). Разрешена
        # она ПОД ВИДИМОСТЬЮ СПРАШИВАЮЩЕГО и здесь же, потому что здесь стоит
        # рубеж ``ACCESS-05``: воркер читает базу с видимостью на весь тенант и,
        # разрешив цепочку сам, собрал бы один store на всех — включая тех, кто
        # поглощённую сторону видеть не должен. Ключ store в воркере — этот же
        # список, поэтому два спрашивающих с разной видимостью не делят индекс.
        "chain_ids": list(chain),
        "question": question,
        "system": SYSTEM_PROMPT,
        "lead": CONTEXT_LEAD,
        "history": list(history),
        "history_lead": HISTORY_LEAD,
    }


async def _declared(failure: ErrorEvent) -> AsyncIterator[dict[str, str]]:
    """Объявленное состояние одним коротким потоком.

    Поток, а не HTTP-код: панель уже открыла соединение и читает события. Отдай
    сюда 503 — и ей пришлось бы обрабатывать два разных способа узнать одно и
    то же, а «модель недоступна» и «ответ пришёл» стали бы разными ветками кода
    вместо разных событий.

    **Стадия ``history`` приходит и здесь, и на обычном пути, и это существенно
    для ``ACCESS-05``.** Поток невидимого клиента обязан совпадать с потоком
    несуществующего идентификатора ПОБАЙТОВО; он совпадает по построению — оба
    случая идут сюда же, — но сравнивать байты имеет смысл, только если событий
    больше одного.
    """
    yield _sse(StageEvent(stage="history"))
    yield _sse(failure)


async def _relay(
    payload: dict[str, object],
    *,
    actor: Actor,
    turn_id: uuid.UUID,
    turn_ord: int,
) -> AsyncIterator[dict[str, str]]:
    """Переложить NDJSON воркера в SSE браузера и дописать ответ в историю.

    **Разбор здесь ровно один, и он не «на всякий случай».** Воркер отдаёт
    строки JSON; контракт браузера (``AskEvent``) собирается здесь, потому что
    здесь его владелец. Второй разборщик в воркере разошёлся бы с этим — и
    разошёлся бы на краевом случае, то есть на обрыве.

    **Ответ дописывается в СВОЕЙ транзакции, только после ``done`` — и ВНЕ отмены
    потока (план ``11-24``, ``D-11-38``).** Оборванный поток оставляет ход с пустым
    ответом, и это состояние (``D-50``), а не потеря: в окно следующего вопроса
    такой ход не берётся. Ответ, дошедший до ``done``, записывается, даже если
    браузер закрыл поток сразу за терминатором.

    *Механизм отмены.* После ``done`` браузер закрывает поток, и ``sse-starlette``
    3.4.8 отменяет область задач, как только кончился любой из её участников
    (``cancel_on_finish``, ``sse_starlette/sse.py:479-499``; слушатель разрыва —
    ``:378-393``). Генератор ответа исполняется в задаче ``_stream_response``, и
    anyio 4.14.2 доставляет отмену повторно на КАЖДОМ ``await`` внутри отменённой
    области (``anyio/_backends/_asyncio.py:581``, ``_deliver_cancellation``).
    ``await`` записи в ``finally`` её и получал: замер ``11-15`` — ответ сохранён у
    3 ходов из 18. Поэтому ``finally`` только ставит задачу записи
    (:func:`_schedule_answer_write`) — синхронно, без ``await``.

    *Что было бы при останове без ожидания.* uvicorn 0.52.1 при
    ``timeout_graceful_shutdown=None`` (наш ``uvicorn.Config`` в ``cli._cmd_serve``)
    ЖДЁТ задачи запросов, а не отменяет их (``uvicorn/server.py:286-298``), и затем
    исполняет остановку lifespan (``:301-302``). ``psycopg_pool`` 3.3.1 ``close()``
    не закрывает занятое соединение до его возврата в пул
    (``psycopg_pool/pool_async.py:492-531``, докстрока). Запись, которую никто не
    ждёт, переживает lifespan: либо коммитится уже после закрытия пула, либо
    отменяется вместе с остатком задач, когда ``asyncio.run`` закрывает цикл
    (``asyncio/runners.py:197``, ``_cancel_all_tasks``). Поэтому lifespan
    дожидается записей ДО закрытия пула (:func:`drain_answer_writes`), не дольше
    :data:`ANSWER_WRITE_DRAIN_SECONDS`, и затем ещё не дольше
    :data:`ANSWER_WRITE_CANCEL_SECONDS` ждёт отмены несделанного: 6 с внутри 10 с
    Docker до SIGKILL. Брошенная запись пишется в лог с номером хода.

    *Путь ``force_exit``* (повторный сигнал): остановка lifespan пропускается
    (``uvicorn/server.py:301``), ожидания нет, и единственный след — строка
    ``ask.answer.persist_cancelled`` от колбэка завершения, когда ``asyncio.run``
    отменяет задачу.

    *Почему не ``asyncio.shield``.* Довод — сам чинимый случай: внешний ``await``
    отменён. Сверено с установленным CPython 3.13 (``asyncio/tasks.py``). Если
    внутренняя задача кончилась раньше, чем отработал колбэк отменённой внешней,
    шилд помечает её исключение прочитанным и выбрасывает (``:958-962``). Иначе
    колбэк внешней снимает колбэк внутренней (``:975-977``), и отказ записи всплывёт
    разве что безымянной строкой «Task exception was never retrieved» при сборке
    мусора — без номера хода и в непредсказуемый момент. Сильной ссылки на
    внутреннюю задачу шилд не держит (``:946``, «Save a reference…»), и её отмена при
    закрытии цикла проходит без следа. Задача в реестре модуля держит сильную
    ссылку, а колбэк завершения пишет в лог и отказ, и отмену.

    *Почему не экранированная область anyio и не ``BackgroundTask``.* Обе удержали
    бы запись при разрыве (``BackgroundTask`` исполняется после области задач,
    ``sse_starlette/sse.py:501-502``). Но обе держат её внутри задачи запроса и без
    предела: запись, повисшая на мёртвой базе, держала бы весь мягкий останов до
    SIGKILL и не записала бы о потере ничего. ``BackgroundTask`` вдобавок требовал
    бы общего изменяемого состояния между генератором и колбэком.

    *Названная гонка.* Следующий вопрос, заданный раньше коммита одной строки
    ``UPDATE``, увидит окно без последнего хода. Это редкий вид прежнего
    состояния, а не неверное окно.
    """
    chunks: list[str] = []
    finished = False
    try:
        async with worker_stream(payload) as lines:
            async for line in lines:
                event = _decode(line)
                if event is None:
                    continue
                if isinstance(event, TokenEvent):
                    chunks.append(event.text)
                if isinstance(event, DoneEvent):
                    finished = True
                    yield _sse(DoneEvent(turn_ord=turn_ord, refused=event.refused))
                    continue
                yield _sse(event)
    except WorkerUnavailable as absent:
        # Причина логируется, а НАРУЖУ уезжает код из закрытого словаря: текст
        # `httpx` содержит адрес сервиса всегда (`T-02-15-06`).
        log.warning("ask.worker.unavailable", reason=str(absent))
        yield _sse(error_event("model-unavailable"))
        return
    except ANSWER_INTERRUPTED as broken:
        # `D-50`: связь с воркером порвалась ПОСЛЕ первого байта ответа.
        #
        # **События наружу НЕ уезжает, и это не забывчивость.** Правило исхода
        # живёт в одном месте на обе стороны (`app.ask.events.read_stream`):
        # `truncated` — это конец БЕЗ терминатора и БЕЗ объявленной ошибки.
        # Молчание потока и есть тот исход, который панель показывает состоянием
        # 9: сохранённый кусок ответа и кнопка «Спросить заново». Скажи мы здесь
        # `model-unavailable` — человеку сообщалось бы утверждение о СЕРВИСЕ,
        # которого никто не проверял: модель отвечала секунду назад. Скажи
        # `internal` — состояние на экране было бы верным, но событие ошибки
        # означало бы, что сервер знает, что сломалось, а он не знает.
        #
        # Имя класса исключения — в лог: адрес воркера входит в текст любой
        # сетевой ошибки `httpx` (`T-02-15-06`), поэтому `str(broken)` не берётся.
        log.warning("ask.answer.interrupted", reason=type(broken).__name__)
        return
    except Exception:
        # Одна строка наружу и подробности в лог сервера. Ветка широкая
        # намеренно: отказ ПО ЭТУ СТОРОНУ провода — это наша поломка (разбор
        # события, запись хода), и человек обязан узнать о ней событием, а не
        # оборванным потоком. Отказы САМОГО провода до неё не доходят — их
        # разбирают две ветки выше, и разбирают по-разному.
        log.exception("ask.relay.failed")
        yield _sse(error_event("internal"))
        return
    finally:
        if finished and chunks:
            _schedule_answer_write(actor, turn_id=turn_id, answer="".join(chunks))


async def _persist(actor: Actor, *, turn_id: uuid.UUID, answer: str) -> None:
    """Транзакция ВТОРАЯ: дописать ответ в уже лежащий ход."""
    database = get_database()
    async with database.unit_of_work(actor) as connection:
        await store.complete_turn(connection, turn_id=turn_id, answer=answer)


def _schedule_answer_write(actor: Actor, *, turn_id: uuid.UUID, answer: str) -> None:
    """Поставить запись ответа задачей вне отмены потока — синхронно, без ``await``.

    Синхронность несущая: зовётся из ``finally`` генератора, куда уже доставлена
    отмена, и любой ``await`` здесь получил бы её снова (довод — в ``_relay``).
    Задача ложится в :data:`_ANSWER_WRITES` (сильная ссылка), имя несёт номер хода.
    """
    task = asyncio.get_running_loop().create_task(
        _persist(actor, turn_id=turn_id, answer=answer),
        name=f"{_ANSWER_TASK_PREFIX}{turn_id}",
    )
    _ANSWER_WRITES.add(task)
    task.add_done_callback(_answer_write_finished)


def _turn_of(task: asyncio.Task[None]) -> str:
    """Номер хода задачи записи — хвост её имени."""
    return task.get_name().removeprefix(_ANSWER_TASK_PREFIX)


def _answer_write_finished(task: asyncio.Task[None]) -> None:
    """Колбэк завершения: снять задачу из реестра и записать в лог отказ или отмену.

    Отмена — след пути ``force_exit`` и брошенной записи: без этой строки ответ
    пропал бы молча. Отказ пишется ИМЕНЕМ класса: в тексте отказа базы бывает DSN.
    """
    _ANSWER_WRITES.discard(task)
    if task.cancelled():
        log.warning("ask.answer.persist_cancelled", turn_id=_turn_of(task))
        return
    failure = task.exception()
    if failure is not None:
        log.error("ask.answer.persist_failed", turn_id=_turn_of(task), error=type(failure).__name__)


async def drain_answer_writes() -> None:
    """Дождаться незавершённых записей ответа — lifespan зовёт это ДО закрытия пула.

    Ждёт задачи реестра не дольше :data:`ANSWER_WRITE_DRAIN_SECONDS`; не успевшие
    отменяет, пишет ``ask.answer.abandoned`` с номером хода каждой и ждёт их отмены
    не дольше :data:`ANSWER_WRITE_CANCEL_SECONDS`: запись, повисшая в откате, не
    переживает окна Docker. Оба срока читаются В МОМЕНТ ВЫЗОВА, а не умолчанием
    аргумента: иначе подмена срока ничего не меняла бы. Берутся задачи только
    текущего цикла событий: задача чужого, уже закрытого цикла ждать не может.
    """
    loop = asyncio.get_running_loop()
    pending = {task for task in _ANSWER_WRITES if task.get_loop() is loop and not task.done()}
    if not pending:
        return
    _, late = await asyncio.wait(pending, timeout=ANSWER_WRITE_DRAIN_SECONDS)
    if not late:
        return
    for task in late:
        log.error("ask.answer.abandoned", turn_id=_turn_of(task))
        task.cancel()
    await asyncio.wait(late, timeout=ANSWER_WRITE_CANCEL_SECONDS)


def _decode(line: str) -> AskEvent | None:
    """Одна строка NDJSON воркера — в событие контракта.

    Неразобранная строка ПРОПУСКАЕТСЯ, а не роняет поток: пустые строки — это
    рамка NDJSON, а не сообщение. Незнакомый тип события тоже пропускается —
    воркер и API обновляются по одному, и событие из будущей версии не должно
    обрывать ответ на текущей.
    """
    text = line.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        log.warning("ask.relay.unparsed")
        return None
    if not isinstance(parsed, dict):
        return None

    kind = parsed.get("event")
    if kind == "stage":
        stage = parsed.get("stage")
        return StageEvent(stage=stage) if stage in ("history", "retrieval", "generation") else None
    if kind == "token":
        return TokenEvent(text=str(parsed.get("text", "")))
    if kind == "sources":
        refs = parsed.get("refs")
        return sources_of([str(ref) for ref in refs]) if isinstance(refs, list) else None
    if kind == "done":
        # `turn_ord` берётся не отсюда: номер хода знает сервер, а не воркер, и
        # воркер про диалог не знает вовсе (`D-39`).
        return DoneEvent(turn_ord=0, refused=bool(parsed.get("refused", False)))
    return None
