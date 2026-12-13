"""Канал хода агента к воркеру. Второе и последнее место ``httpx`` в продукте.

**Почему второй клиент, а не метод у первого.** ``adapters/worker_client.py``
обслуживает вопрос ЧЕЛОВЕКА: он ждёт начала потока 300 с и рвёт соединение,
когда читатель ушёл, потому что незакрытый поток держит единственный слот
модели. У хода агента другая физика и другой потребитель: одно обращение длится
8.3–67.1 с (замер SC1 фазы 4), ход состоит из трёх обращений, и между ними
слот может быть отдан вопросу человека — то есть ожидание слота входит в время
ответа. Слить оба в один клиент значило бы либо дать вопросу человека таймаут
хода агента, либо дать ходу агента таймаут вопроса. Единственность ``httpx``
при этом не потеряна: список закрыт двумя именами и охраняется узлом
``tests/integration/test_agent_process.py::test_httpx_lives_in_exactly_two_modules_and_the_second_is_the_agent_channel``.

**Форма владения ресурсом — та же, что у клиента ASK**, и по тем же трём
причинам: наружу отдаётся только объект с методами (публичного «дай мне
``httpx``» нет), клиент лежит в приватном ``__``-атрибуте, адрес берётся из
``get_settings()``, а не принимается аргументом. Куда ходит процесс агента —
это топология контура, а не параметр вызова: подменяемый из кода адрес означал
бы, что содержимое переписки можно отправить куда угодно, поправив одну строку.

**Отказ канала НИКОГДА не превращается в штатный исход.** 503 от ручки,
закрытый порт, молчащая сеть, неразбираемое тело — всё это
:class:`~corecrm.app.ports.DecisionUnavailable`, то есть ход эскалирует с
причиной ``model_down``. Свернуть их в «модель посмотрела и решила не
вмешиваться» — самый дорогой дефект фазы: человек увидел бы в ленте штатный
исход там, где модель не отвечала вовсе (``T-04-04-03``). Имени штатного исхода
в этом модуле нет вовсе, и это утверждается узлом по исходнику: канал, который
знает это имя, умеет его сочинить одной правкой.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final
from uuid import UUID

import httpx

from corecrm.app.agent.prompt import TRIGGER_LEAD
from corecrm.app.ports import (
    Decision,
    DecisionRequest,
    DecisionUnavailable,
    ExtractedField,
    Extraction,
    RawExplanation,
    Window,
)
from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = [
    "ACTION_STAGE",
    "AGENT_CHANNEL_NOTICE",
    "DECIDE_PATH",
    "EXPLANATION_STAGE",
    "EXTRACT_PATH",
    "RETRIEVE_PATH",
    "TURN_TIMEOUT_SECONDS",
    "AgentChannelUnavailable",
    "AgentWorkerClient",
    "agent_channel",
    "agent_channel_available",
]

log = get_logger("corecrm.agent.channel")

#: Ручка одного обращения хода (план ``05-02``).
#:
#: Объявлен здесь ВТОРОЙ раз (первый — ``corecrm_worker.http.DECIDE_PATH``), и
#: свести их в одно место нечем: пакеты не импортируют друг друга по построению
#: (``D-16``). Расхождение не тихое — оно даёт 404 на первом же ходе, то есть
#: громкий отказ, а не молча худший ответ. Та же оговорка, что у ``STREAM_PATH``
#: в клиенте ASK.
DECIDE_PATH: Final = "/internal/agent/decide"

#: Ручка окна фактов. Существует с плана ``02-13`` и отдаёт АДРЕСА фрагментов —
#: ни строки корпуса наружу, поэтому ход резолвит цитаты своей транзакцией.
RETRIEVE_PATH: Final = "/internal/store/retrieve"

#: Ручка извлечения ОДНОГО поля из ОДНОГО документа (план ``08-10``).
#:
#: Объявлен здесь ВТОРОЙ раз (первый — ``corecrm_worker.http.EXTRACT_PATH``), и
#: свести их нечем (``D-16``). **Но оговорки здесь НЕ достаточно, в отличие от
#: ``DECIDE_PATH``.** Расхождение того даёт 404 на первом же ходе — громкий
#: отказ. Здесь 404 превращается в :class:`AgentChannelUnavailable`, ход
#: эскалирует с причиной ``model_down``, и человек читает «агенту нечем было
#: думать» — то есть симптом, указывающий на модель, при живой модели и
#: разошедшемся пути. Пару сводит
#: ``tests/boundary/test_worker_path_parity.py`` разбором ОБОИХ деревьев.
EXTRACT_PATH: Final = "/internal/documents/extract"

#: Имена стадий, которые понимает ручка. Литералы, а не enum: их читает чужой
#: пакет по HTTP, и значение здесь важнее типа.
ACTION_STAGE: Final = "action"
EXPLANATION_STAGE: Final = "explanation"

#: Сколько ждать ОТВЕТА воркера на одно обращение хода, секунды.
#:
#: **Число, а не запас «на всякий случай», и меньше него быть не может.**
#: Обращение к модели измерено фазой 4 в 8.3–67.1 с на кейс; сверх этого
#: обращение ждёт слот ``agent.run``, который стоит НИЖЕ вопроса человека и
#: может быть отдан ему целиком; на первом ходе после подъёма сервера сверху
#: ложится холодный prefill. Сам движок объявляет ``timeout=600.0`` в
#: ``make_agent_fn``, и клиент не имеет права быть строже канала, который он
#: вызывает.
#:
#: **Это НЕ бюджет хода** (``Pitfall 8``). Бюджет времени —
#: ``app.agent.budget.TIME_SECONDS`` (300 с), его считает петля монотонными
#: часами ПЕРЕД шагом, и он обязан быть МЕНЬШЕ этого числа. Умолчание ``httpx``
#: (5 с), возвращённое сюда при рефакторинге, сделало бы эскалацию по времени
#: нормой на пустом контуре — причиной, не имеющей никакого отношения к
#: бюджету, и выглядело бы это как исчерпанный бюджет. Соотношение держит узел,
#: импортирующий ОБЕ величины, а не абзац.
TURN_TIMEOUT_SECONDS: Final = 600.0

#: Установление соединения внутри сети контура — дело миллисекунд. Короткий
#: connect отличает «воркера нет» от «воркер думает»: первое обязано отказать
#: сразу, второе — ждать столько, сколько объявлено выше.
_CONNECT_TIMEOUT: Final = 10.0

#: Печатается процессом агента, когда адреса воркера нет. Ни адреса, ни пути:
#: строка уезжает в лог, а лог читают не только те, кому положено знать
#: топологию контура.
AGENT_CHANNEL_NOTICE: Final = (
    "agent channel disabled: the query worker address is not configured; "
    "the agent has nothing to think with"
)


class AgentChannelUnavailable(DecisionUnavailable):
    """Канал хода отказал: воркер не ответил или ответил отказом.

    Наследник порт-уровневого типа, а не свой корень: ловит его ПЕТЛЯ — слой
    ``app``, которому адаптеры недоступны по контракту слоёв. Отдельный класс
    существует ради разбора отказов в логе, а не ради разбора в коде: петля
    ловит объявленный тип и про транспорт по-прежнему не знает.
    """


def agent_channel_available() -> bool:
    """Настроен ли путь к воркеру. Переключателя у этого нет.

    Функция, а не константа: процесс агента спрашивает про СОСТОЯНИЕ, поэтому
    появление второго источника адреса не потребует править места вызова. Та же
    форма, что у ``adapters.outbox.relay_enabled`` и ``worker_client.ask_available``.
    """
    return bool(get_settings().worker_url.strip())


class AgentWorkerClient:
    """Порт извлечения и порт решений одним объектом.

    **Один объект на два порта — решение, а не экономия.** Оба ходят по одному
    HTTP-соединению к одному сервису, и разделение дало бы два клиента, два
    закрытия и два места, где соединение может пережить процесс. Порты при этом
    остаются разными объявлениями: петля принимает ``retrieval`` и ``decision``
    по отдельности и про их совпадение не знает.

    Соответствие портам СТРУКТУРНОЕ: наследования от ``Protocol`` нет намеренно
    — адаптер, знающий имя порта, привязывает ``adapters`` к ``app`` сильнее,
    чем нужно. Совпадение имён и формы параметров держит узел, а не соглашение.
    """

    __slots__ = ("__base_url", "__http")

    def __init__(self) -> None:
        base_url = get_settings().worker_url.strip()
        if not base_url:
            # Явное падение, а не «походим на localhost». Умолчание адресом
            # означало бы, что содержимое переписки уедет туда, куда случайно
            # ответят по этому порту. Отказ конфигурации ловит ПРОЦЕСС, до
            # первого хода: `corecrm agent` без адреса возвращает EX_CONFIG.
            raise AgentChannelUnavailable(
                "CORECRM_WORKER_URL не задан: ходу агента не с чем думать. "
                "Отсутствие настройки объявляется явно, а не подменяется localhost."
            )
        self.__base_url = base_url.rstrip("/")
        self.__http = httpx.AsyncClient(
            timeout=httpx.Timeout(TURN_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT),
        )

    def read_timeout(self) -> float:
        """Сколько живой клиент действительно ждёт ответа, секунды.

        Существует ради узла: константа, которую никто не передал в
        ``httpx.Timeout``, — это комментарий, и она осталась бы зелёной ровно в
        том рефакторинге, ради которого узел стоит.
        """
        return float(self.__http.timeout.read or 0.0)

    async def aclose(self) -> None:
        await self.__http.aclose()

    async def window(
        self,
        *,
        tenant_id: UUID,
        client_id: UUID,
        question: str,
        limit: int,
        chain_ids: Sequence[str] | None = None,
    ) -> Window:
        """Top-k адресов фрагментов по вопросу. Текста здесь нет.

        Ручка отдаёт ``ref_id`` и счёт; текст переписки живёт в
        ``public.content_span`` под RLS, и резолвит его тот, у кого есть база.
        Порядок кортежа — это НУМЕРАЦИЯ окна: ``refs[0]`` есть фрагмент ``[1]``
        промпта, и та же нумерация становится перечислением номеров в грамматике
        стадии обоснования.
        """
        payload = await self._post(
            RETRIEVE_PATH,
            {
                "tenant_id": str(tenant_id),
                "client_id": str(client_id),
                # Скоуп корпуса — цепочка объединений (``D-10-25``, исход 1).
                # Разрешена она ТОЙ ЖЕ транзакцией, что читала триггер, то есть
                # под видимостью актора хода; ключ store в воркере — этот же
                # список. Пусто означает «цепочки нет» и не едет вовсе: поле,
                # которого нет, воркер развернёт в одну карточку сам.
                **({"chain_ids": list(chain_ids)} if chain_ids else {}),
                "question": question,
                "top_k": limit,
            },
        )
        hits = payload.get("hits")
        if not isinstance(hits, list):
            raise AgentChannelUnavailable(
                "ответ индекса без списка hits: окно фактов построить не из чего"
            )
        return Window(refs=tuple(str(hit["ref_id"]) for hit in hits if "ref_id" in hit))

    async def extract(
        self, *, tenant_id: UUID, client_id: UUID, interaction_id: UUID, field_key: str
    ) -> Extraction:
        """Одно поле одного документа: значение с адресом либо причина без него.

        **Байты и текст договора сюда не едут ни в одну сторону.** Наружу
        уезжают четыре идентификатора, обратно — значение поля и адрес
        фрагмента: фрагменты воркер читает из ``public.content_span`` сам, под
        тем же тенант-контекстом, под которым он читает корпус.

        **Ответ не той формы — отказ КАНАЛА, а не «поле не нашлось».** Второе
        было бы самым дорогим дефектом этой фазы дословно так же, как у стадии
        выбора: человек прочитал бы «в договоре этого нет» там, где воркер не
        отвечал вовсе.
        """
        payload = await self._post(
            EXTRACT_PATH,
            {
                "tenant_id": str(tenant_id),
                "client_id": str(client_id),
                "interaction_id": str(interaction_id),
                "field_key": field_key,
            },
        )
        try:
            outcome = str(payload["outcome"])
            value = payload.get("value")
            span_id = payload.get("span_id")
            page = payload.get("page")
            if value is None or span_id is None or page is None:
                # Пара — все три или ни одного. Половина пары, доехавшая сюда,
                # означает разошедшийся контракт, а не отсутствие поля: собрать
                # из неё `ExtractedField` значило бы записать факт со ссылкой,
                # которой воркер не давал.
                if value is not None or span_id is not None or page is not None:
                    raise TypeError("значение и адрес приехали порознь")
                return Extraction(field=None, outcome=outcome)
            return Extraction(
                field=ExtractedField(value=str(value), span_id=UUID(str(span_id)), page=int(page)),
                outcome=outcome,
            )
        except (KeyError, TypeError, ValueError) as broken:
            raise AgentChannelUnavailable(
                f"ответ извлечения не той формы: {type(broken).__name__} {broken}"
            ) from broken

    async def choose(self, request: DecisionRequest) -> Decision:
        """Стадии A и B одним обращением: имя действия и его аргументы."""
        payload = await self._post(DECIDE_PATH, self._decide_body(request, ACTION_STAGE))
        try:
            return Decision(
                name=str(payload["name"]),
                arguments=payload["arguments"],
                model_file=str(payload["model_file"]),
                engine_version=str(payload["engine_version"]),
            )
        except (KeyError, TypeError) as broken:
            raise AgentChannelUnavailable(
                f"ответ стадии выбора не той формы: {type(broken).__name__} {broken}"
            ) from broken

    async def explain(self, request: DecisionRequest) -> RawExplanation:
        """Стадия обоснования: факты со ссылками на НОМЕРА окна, вывод, действие."""
        payload = await self._post(DECIDE_PATH, self._decide_body(request, EXPLANATION_STAGE))
        try:
            facts = payload["facts"]
            if not isinstance(facts, list):
                raise TypeError("facts не список")
            return RawExplanation(
                facts=tuple(dict(fact) for fact in facts),
                inference=str(payload["inference"]),
                proposed_action=str(payload["proposed_action"]),
                model_file=str(payload["model_file"]),
                engine_version=str(payload["engine_version"]),
            )
        except (KeyError, TypeError, ValueError) as broken:
            raise AgentChannelUnavailable(
                f"ответ стадии обоснования не той формы: {type(broken).__name__} {broken}"
            ) from broken

    def _decide_body(self, request: DecisionRequest, stage: str) -> dict[str, Any]:
        """Разбить промпт на стабильный префикс и ход пользователя.

        **Разбивка не косметическая, и оба её следствия несущие.**

        1. *Префикс.* Системный ход одинаков на ВСЕХ обращениях одного хода:
           владелец текста (``app.agent.prompt``) собирает его от неизменного к
           переменному, а сюда уезжает всё до лида триггера. Переупорядоченный
           или дописанный префикс стоит полного prefill заново (~49 с,
           ``CLAUDE.md`` § 1), и ход при этом выглядел бы работающим — просто
           втрое дороже.
        2. *Границы доверия.* Текст входящего письма — единственная часть
           промпта, которую прислал посторонний ПРЯМО СЕЙЧАС (``Pitfall 12``).
           Он едет ходом ПОЛЬЗОВАТЕЛЯ, а не системным: слитый с инструкциями в
           одном ходе, он говорил бы голосом инструкции.

        Границу задаёт :data:`~corecrm.app.agent.prompt.TRIGGER_LEAD` — та же
        константа, которой её ставит рендер. Собственного разделителя здесь нет
        и быть не может: второй способ резать один текст разошёлся бы с первым
        молча.

        Её отсутствие — ДЕФЕКТ, а не состояние канала, поэтому ``ValueError``, а
        не :class:`AgentChannelUnavailable`: свёрнутый в эскалацию, он перестал
        бы быть заметным (``D-02``), и незакрытый ход подберёт watchdog — тем же
        путём, каким подбирает краш процесса.
        """
        head, marker, tail = request.prompt.partition(TRIGGER_LEAD)
        if not marker:
            raise ValueError(
                "промпт хода собран не рендером агента: лид входящего взаимодействия "
                "не найден, и отделить недоверенный текст от инструкций нечем"
            )
        return {
            "stage": stage,
            "system": head.rstrip("\n"),
            "lead": TRIGGER_LEAD,
            "messages": [{"role": "user", "content": tail.lstrip("\n")}],
            # Tool-блок обязателен на КАЖДОМ обращении, включая обоснование:
            # chat-шаблон GGUF рендерит его РАНЬШЕ сообщений, и его отсутствие
            # на третьем обращении меняет префикс с самого начала.
            "tools": [dict(schema) for schema in request.tools],
            "marker_count": request.marker_count,
        }

    async def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Одно обращение к внутренней поверхности воркера.

        Единственное место модуля, где случается сеть, и единственное, где
        отказ превращается в объявленный тип. Тело отказа читается ровно на одно
        поле — машинное имя состояния: ``detail`` воркера называет переменные
        окружения и пути, и им незачем ехать даже в лог этого процесса.
        """
        try:
            response = await self.__http.post(f"{self.__base_url}{path}", json=dict(payload))
        except httpx.HTTPError as broken:
            # Адрес воркера входит в текст любой сетевой ошибки `httpx`; наружу
            # уезжает только имя класса исключения.
            log.warning("agent.channel.unreachable", path=path, error=type(broken).__name__)
            raise AgentChannelUnavailable(f"воркер недоступен: {type(broken).__name__}") from broken

        if response.status_code >= 400:
            status = _status_of(response.text)
            log.warning(
                "agent.channel.refused", path=path, code=response.status_code, status=status
            )
            raise AgentChannelUnavailable(f"воркер ответил {response.status_code}: {status}")

        try:
            body = response.json()
        except ValueError as unreadable:
            raise AgentChannelUnavailable(
                f"воркер ответил телом, которое не разбирается: {type(unreadable).__name__}"
            ) from unreadable
        if not isinstance(body, dict):
            raise AgentChannelUnavailable("воркер ответил не объектом")
        return body


def _status_of(body: str) -> str:
    """Машинное имя состояния из ответа воркера, или ``unknown``.

    Читается ТОЛЬКО поле ``status`` — короткий код вида ``model-call-failed``.
    Поле ``detail`` не берётся намеренно: там текст, который писал воркер, и он
    называет переменные окружения и пути.
    """
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return "unknown"
    status = parsed.get("status") if isinstance(parsed, dict) else None
    return str(status) if isinstance(status, str) else "unknown"


@asynccontextmanager
async def agent_channel() -> AsyncIterator[AgentWorkerClient]:
    """Клиент на время жизни процесса агента, закрываемый выходом из контекста.

    Здесь клиент ОДИН на процесс, в отличие от ASK, где он один на вопрос. Довод
    обратный тому: у ASK параллельных вопросов не бывает по построению (слот
    один), а ход агента идёт непрерывно и делает по три обращения подряд —
    новый клиент на каждое стоил бы установки соединения там, где префикс KV на
    том конце как раз и держится непрерывностью работы.
    """
    client = AgentWorkerClient()
    try:
        yield client
    finally:
        await client.aclose()
