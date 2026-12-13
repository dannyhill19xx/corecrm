"""Поставка агента: канал к воркеру, процесс `corecrm agent`, контур.

Три предмета, и все три — про то, чем агент СТАНОВИТСЯ в поставке, а не про то,
как он рассуждает.

* **Канал** (`adapters/agent_worker.py`). Один ход — до трёх обращений к модели
  по 8.3–67.1 с каждое (замер SC1 фазы 4) плюс ожидание слота, который может
  быть отдан вопросу человека. Пятисекундное умолчание ``httpx`` превратило бы
  физику CPU-профиля в «все ходы эскалируют по времени» — причина, не имеющая
  никакого отношения к бюджету хода (``Pitfall 8``). Поэтому узел утверждает
  ЧИСЛО, а не «таймаут задан».
* **Процесс** (`corecrm agent`). Силуэт релея (план 03-11): подкоманда без
  адреса — это ``EX_CONFIG=78`` и внятный stderr, а не баннер. У процесса
  агента адресов ТРИ, и без любого из них работы нет вовсе.
* **Контур** (`compose.yaml`). Сервис `agent` рядом с `relay`; `-c 8192`, в
  который агентский промпт помещается; `--cache-ram` явным числом вместо
  восьмигигабайтного умолчания чужого кеша.

**Почему узлы канала не просят ни БД, ни NATS.** Их предмет — транспорт: что
клиент делает с 503, с закрытым портом и с молчащей сетью. Двойник поднимается
``asyncio.start_server`` на свободном порту — тем же приёмом, которым план 02-15
доказал разницу «соединение не состоялось» против «соединение оборвалось».
Мока здесь мало: отличие «порт закрыт» от «сервер ответил 503» существует
только на уровне сокета.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.agent.budget import TIME_SECONDS
from corecrm.app.bus import CommandRejected
from corecrm.app.ports import (
    DecisionPort,
    DecisionRequest,
    DecisionUnavailable,
    RetrievalPort,
)
from tests.integration import test_agent_policy, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

# Фикстуры контура — импортом, а не копией: узел про порт почты обязан ходить в
# ту же БД и той же ролью, что остальная полоса фазы. Все узлы, которым БД не
# нужна, остаются без неё — предмет этого файла по-прежнему поставка, а не домен.
app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user

# backend/tests/integration/test_agent_process.py -> корень репозитория
REPO_ROOT: Final = Path(__file__).resolve().parents[3]
SOURCE_ROOT: Final = REPO_ROOT / "backend" / "src" / "corecrm"
COMPOSE_FILE: Final = REPO_ROOT / "compose.yaml"

#: Минимум, ниже которого таймаут клиента становится дефектом.
#:
#: Столько же объявляет сам движок в ``make_agent_fn`` (``CLAUDE.md`` § 1), и
#: клиент не имеет права быть строже канала, который он вызывает.
ENGINE_TIMEOUT_SECONDS: Final = 600.0

#: Тенант и клиент узлов канала. Настоящих строк в БД за ними нет и не нужно:
#: предмет узлов — транспорт, а не видимость.
_UUID_A: Final = uuid.UUID("11111111-1111-4111-8111-111111111111")
_UUID_B: Final = uuid.UUID("22222222-2222-4222-8222-222222222222")


# ---------------------------------------------------------------------------
# Двойник воркера на настоящем сокете
# ---------------------------------------------------------------------------

Reply = Callable[[asyncio.StreamWriter], None]


def _json_reply(status: int, payload: dict[str, Any]) -> Reply:
    """Ответ с телом JSON — ровно та форма, которой отвечает воркер."""

    def write(writer: asyncio.StreamWriter) -> None:
        body = json.dumps(payload).encode("utf-8")
        writer.write(
            f"HTTP/1.1 {status} X\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n".encode("latin-1")
            + body
        )

    return write


class FakeWorker:
    """Двойник внутренней поверхности воркера: адрес и журнал тел запросов."""

    __slots__ = ("bodies", "paths", "url")

    def __init__(self) -> None:
        self.url = ""
        self.bodies: list[dict[str, Any]] = []
        self.paths: list[str] = []


@asynccontextmanager
async def fake_worker(reply: Reply) -> AsyncIterator[FakeWorker]:
    """Поднять двойника на свободном порту и погасить его на выходе."""
    worker = FakeWorker()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            worker.paths.append(head.decode("latin-1").split(" ")[1])
            length = 0
            for line in head.decode("latin-1").split("\r\n"):
                name, _, value = line.partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            raw = await reader.readexactly(length) if length else b"{}"
            with suppress(ValueError):
                worker.bodies.append(json.loads(raw))
            reply(writer)
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    worker.url = f"http://127.0.0.1:{int(server.sockets[0].getsockname()[1])}"
    try:
        yield worker
    finally:
        server.close()
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 5.0)


@asynccontextmanager
async def dead_address() -> AsyncIterator[str]:
    """Адрес, на котором ничего не слушает: порт занят и тут же освобождён."""
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{int(server.sockets[0].getsockname()[1])}"
    server.close()
    with suppress(TimeoutError):
        await asyncio.wait_for(server.wait_closed(), 5.0)
    yield url


@pytest.fixture
def worker_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Поставить ``CORECRM_WORKER_URL`` тем же путём, каким его ставит поставка."""
    from corecrm.settings import get_settings

    def use(url: str) -> None:
        monkeypatch.setenv("CORECRM_WORKER_URL", url)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def _card() -> tuple[tuple[str, str], ...]:
    """Карточка конверта: набор синтетический, но ПОЛНЫЙ по ключам.

    Узлы этого файла проверяют форму запроса к воркеру, а не содержание
    карточки, поэтому значения здесь безразличны. Неполный набор ключей —
    безразличен уже НЕ был бы: конверт перестал бы быть конвертом продуктового
    хода, и узел мерил бы форму, которой в бою не бывает.
    """
    from corecrm.app.commands.client_update_fields import CORE_FIELDS

    return tuple((name, f"значение-{name}") for name in CORE_FIELDS)


def _request() -> DecisionRequest:
    """Вопросный конверт хода. Промпт — настоящий рендер, а не выдуманный текст."""
    from corecrm.app.agent.prompt import render_prompt

    return DecisionRequest(
        prompt=render_prompt(("фрагмент архива",), "тело входящего письма", _card()),
        tools=({"name": "client.add_note", "description": "d", "parameters": {}},),
        marker_count=1,
    )


# ---------------------------------------------------------------------------
# Task 1: канал к воркеру
# ---------------------------------------------------------------------------


def test_the_client_waits_longer_than_the_turn_can_possibly_take() -> None:
    """Таймаут — ЧИСЛО ≥600 с, и оно больше бюджета хода (``Pitfall 8``).

    Узел утверждает не «таймаут задан», а величину: возврат к умолчанию
    ``httpx`` (5 с) сделал бы эскалацию по времени нормой на пустом контуре, и
    выглядело бы это как исчерпанный бюджет, которым оно не является.

    Цепочка величин фазы читается тремя импортами: ``ACK_WAIT_SECONDS`` (420) >
    ``TIME_SECONDS`` (300) — план 05-09; таймаут клиента (600) > ``TIME_SECONDS``
    — здесь. Оба соотношения держат узлы, импортирующие ОБЕ величины.
    """
    from corecrm.adapters.agent_worker import TURN_TIMEOUT_SECONDS

    assert TURN_TIMEOUT_SECONDS >= ENGINE_TIMEOUT_SECONDS, (
        f"клиент строже канала, который он вызывает: {TURN_TIMEOUT_SECONDS} с против "
        f"{ENGINE_TIMEOUT_SECONDS} с у make_agent_fn движка"
    )
    assert TURN_TIMEOUT_SECONDS > TIME_SECONDS, (
        "таймаут транспорта обязан быть БОЛЬШЕ бюджета хода: иначе ход рвётся "
        "раньше, чем успевает исчерпать бюджет, и причина исхода становится ложью"
    )


async def test_the_client_carries_the_number_into_the_live_socket(
    worker_address: Callable[[str], None],
) -> None:
    """Число доезжает до РЕАЛЬНОГО клиента, а не остаётся константой модуля.

    Константа, которую никто не передал в ``httpx.Timeout``, — это комментарий:
    она осталась бы зелёной ровно в том рефакторинге, ради которого узел стоит.
    """
    from corecrm.adapters.agent_worker import TURN_TIMEOUT_SECONDS, AgentWorkerClient

    worker_address("http://127.0.0.1:1")
    client = AgentWorkerClient()
    try:
        assert client.read_timeout() == TURN_TIMEOUT_SECONDS
    finally:
        await client.aclose()


async def test_the_client_turns_a_503_into_an_unavailable_channel(
    worker_address: Callable[[str], None],
) -> None:
    """503 от ручки — ``DecisionUnavailable``, и никогда ``no_action``.

    Свернуть отказ канала в «модель посмотрела и решила не вмешиваться» — самый
    дорогой дефект фазы: ход, у которого модель не отвечала вовсе, выглядел бы в
    ленте штатным исходом (``T-04-04-03``).
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient

    reply = _json_reply(503, {"status": "model-call-failed", "detail": "ConnectError"})
    async with fake_worker(reply) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            with pytest.raises(DecisionUnavailable) as refused:
                await client.choose(_request())
        finally:
            await client.aclose()

    assert "503" in str(refused.value), "причина отказа обязана называть код ответа"


async def test_the_client_turns_a_dead_socket_into_an_unavailable_channel(
    worker_address: Callable[[str], None],
) -> None:
    """Порт закрыт — тот же тип отказа, что у 503, и тоже не ``no_action``."""
    from corecrm.adapters.agent_worker import AgentWorkerClient

    async with dead_address() as url:
        worker_address(url)
        client = AgentWorkerClient()
        try:
            with pytest.raises(DecisionUnavailable):
                await client.choose(_request())
        finally:
            await client.aclose()


async def test_the_client_reports_a_silent_index_the_same_way(
    worker_address: Callable[[str], None],
) -> None:
    """Отказ ИНДЕКСА — тот же ``DecisionUnavailable`` (докстрока ``RetrievalPort``).

    Для хода «индекс не ответил» и «модель не ответила» — один исход
    (``model_down``): оба означают «контур не работает», а не «делать нечего».
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient

    async with fake_worker(_json_reply(503, {"status": "no-database"})) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            with pytest.raises(DecisionUnavailable):
                await client.window(
                    tenant_id=_UUID_A, client_id=_UUID_B, question="что с приёмкой", limit=5
                )
        finally:
            await client.aclose()


async def test_the_client_reads_the_window_as_addresses_and_nothing_else(
    worker_address: Callable[[str], None],
) -> None:
    """Окно — кортеж ``ref_id`` в порядке ответа: порядок ЕСТЬ нумерация."""
    from corecrm.adapters.agent_worker import AgentWorkerClient

    hits = {"hits": [{"ref_id": "span-1", "score": 2.0}, {"ref_id": "span-2", "score": 1.0}]}
    async with fake_worker(_json_reply(200, hits)) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            window = await client.window(
                tenant_id=_UUID_A, client_id=_UUID_B, question="что с приёмкой", limit=3
            )
        finally:
            await client.aclose()

    assert window.refs == ("span-1", "span-2")
    assert worker.paths == ["/internal/store/retrieve"]
    assert worker.bodies[0]["top_k"] == 3


async def test_the_client_carries_the_versions_of_the_model_that_answered(
    worker_address: Callable[[str], None],
) -> None:
    """``model_file``/``engine_version`` приезжают ВМЕСТЕ с ответом (``AUDIT-03``).

    Не вторым запросом: «какая версия действовала» — свойство ЭТОГО ответа, и
    второй заход мог бы застать уже перезапущенный сервер с другими весами.
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient

    answer = {
        "name": "client.add_note",
        "arguments": {"client_id": str(_UUID_B), "body": "заметка"},
        "model_file": "GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        "engine_version": "0.2.1",
    }
    async with fake_worker(_json_reply(200, answer)) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            decision = await client.choose(_request())
        finally:
            await client.aclose()

    assert decision.name == "client.add_note"
    assert decision.model_file == "GigaChat3.1-10B-A1.8B-q4_K_M.gguf"
    assert decision.engine_version == "0.2.1"
    assert worker.paths == ["/internal/agent/decide"]
    assert worker.bodies[0]["stage"] == "action"


async def test_the_client_puts_the_untrusted_letter_in_a_user_turn(
    worker_address: Callable[[str], None],
) -> None:
    """Системный ход — стабильный ПРЕФИКС, письмо — отдельное сообщение.

    Два следствия одной разбивки, и оба несущие. Первое: блок системного хода
    одинаков на всех обращениях одного хода, поэтому prefill платится один раз
    (``CLAUDE.md`` § 1 — переупорядоченный префикс стоит ~49 с заново). Второе:
    недоверенный текст письма едет ходом ПОЛЬЗОВАТЕЛЯ, а не системным — ровно
    то различие, ради которого у триггера свой лид (``Pitfall 12``).
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient
    from corecrm.app.agent.prompt import AGENT_SYSTEM_PROMPT, TRIGGER_LEAD

    answer = {"name": "no_action", "arguments": None, "model_file": "m", "engine_version": "e"}
    async with fake_worker(_json_reply(200, answer)) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            await client.choose(_request())
        finally:
            await client.aclose()

    body = worker.bodies[0]
    assert body["system"].startswith(AGENT_SYSTEM_PROMPT[:40])
    assert body["lead"] == TRIGGER_LEAD
    assert "тело входящего письма" not in body["system"], (
        "текст письма уехал в системный ход: недоверенный текст обязан ехать "
        "ходом пользователя, иначе письмо говорит голосом инструкции"
    )
    assert body["messages"][-1]["content"].strip() == "тело входящего письма"
    assert body["tools"], "tool-блок обязателен на КАЖДОМ обращении, включая обоснование"


async def test_the_client_asks_the_explanation_with_the_window_size(
    worker_address: Callable[[str], None],
) -> None:
    """Стадия C уезжает вместе с размером окна: номер вне окна непредставим."""
    from corecrm.adapters.agent_worker import AgentWorkerClient

    answer = {
        "facts": [{"ref": 1, "claim": "приёмка закрыта"}],
        "inference": "вывод",
        "proposed_action": "предложение",
        "model_file": "m",
        "engine_version": "e",
    }
    async with fake_worker(_json_reply(200, answer)) as worker:
        worker_address(worker.url)
        client = AgentWorkerClient()
        try:
            raw = await client.explain(_request())
        finally:
            await client.aclose()

    assert raw.facts == ({"ref": 1, "claim": "приёмка закрыта"},)
    assert raw.inference == "вывод"
    assert worker.bodies[0]["stage"] == "explanation"
    assert worker.bodies[0]["marker_count"] == 1


async def test_the_client_refuses_to_exist_without_an_address(
    worker_address: Callable[[str], None],
) -> None:
    """Адреса нет — клиента нет. Умолчания ``localhost`` не существует.

    Умолчание адресом означало бы, что содержимое переписки уедет туда, куда
    случайно ответят по этому порту. Отказ конфигурации ловит процесс (Task 2),
    а не первый ход.
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient, agent_channel_available

    worker_address("   ")
    assert agent_channel_available() is False
    with pytest.raises(DecisionUnavailable):
        AgentWorkerClient()


def test_the_client_never_manufactures_no_action() -> None:
    """``no_action`` в исходнике канала не пишется вовсе.

    Утверждение о КОДЕ, а не о прогоне: узел, проверяющий «на 503 вернулось не
    ``no_action``», зелен и на канале, который умеет его сочинить в другой
    ветке. Единственный путь, которым это имя может появиться, — настоящий
    выбор стадии A, приехавший телом ответа.
    """
    source = (SOURCE_ROOT / "adapters" / "agent_worker.py").read_text("utf-8")
    body = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert '"no_action"' not in body and "'no_action'" not in body, (
        "канал к модели знает имя штатного исхода: свернуть в него поломку "
        "стало бы одной правкой (T-04-04-03)"
    )


def test_the_client_satisfies_both_ports_without_inheriting_them() -> None:
    """Структурное соответствие ``RetrievalPort`` и ``DecisionPort``.

    Наследования нет намеренно: порт объявлен ``Protocol``, и адаптер, который
    ЗНАЕТ имя порта, привязывает слой ``adapters`` к слою ``app`` сильнее, чем
    нужно. Проверяется совпадение имён и формы параметров — то, из-за чего
    расхождение было бы тихим.
    """
    from corecrm.adapters.agent_worker import AgentWorkerClient

    for port in (RetrievalPort, DecisionPort):
        for name, declared in vars(port).items():
            if name.startswith("_") or not callable(declared):
                continue
            actual = getattr(AgentWorkerClient, name, None)
            assert actual is not None, f"канал не отвечает на {port.__name__}.{name}"
            assert [(p.name, p.kind) for p in inspect.signature(declared).parameters.values()] == [
                (p.name, p.kind) for p in inspect.signature(actual).parameters.values()
            ], f"форма {name} разошлась с портом {port.__name__}"


def test_httpx_lives_in_exactly_six_modules_and_the_sixth_is_the_pbx_recording() -> None:
    """Право уйти в сеть из процесса, держащего переписку, — у ШЕСТИ модулей.

    Второй появился планом 05-13 и имеет свою причину: у канала агента другой
    таймаут (600 с против 300 у ASK), другой класс отказа и другой потребитель.
    Слить их в один клиент значило бы дать вопросу человека таймаут хода агента.

    Третий появился планом 07-02 — канал Telegram Bot API: чужая платформа,
    свой контракт ответа и свой словарь отказов. Он приехал сюда КРАСНЫМ
    ЭТИМ УЗЛОМ, а не был дописан заранее, — то есть закрытость списка себя
    оправдала.

    Четвёртый появился планом 08-04 — канал разбора документа, и приехал он
    тем же путём: красным этим узлом. Причина у него того же рода, что у
    второго, и она арифметическая. Разбор стоит в очереди к модели НИЖЕ и
    вопроса человека, и хода агента, то есть его ожидание складывается из чужой
    работы ЦЕЛИКОМ: клиент ждёт 660 с против 600 у хода и 300 у ASK. Слить его
    с каналом агента значило бы оборвать первый же документ, вставший за живым
    ходом, — по причине, не имеющей к документу никакого отношения.

    Пятый появился планом 09-09 — канал расшифровки звонка, и приехал он тем же
    путём: КРАСНЫМ, причём одновременно в ОБОИХ закрытых списках (второй —
    ``test_ask_stream.py``), и обе правки сделаны ОДНИМ коммитом. Раздельно они
    дали бы промежуток, в котором одна из двух поверхностей красная, и соблазн
    «починить» её снятием проверки.

    Причина у пятого своя и тоже арифметическая, но порядок другой: у разбора
    потолок собственной работы ~36 с, у расшифровки — МИНУТЫ (103.9 с слота на
    эталонный 14-минутный звонок, замер 09-03), а класс очереди ``stt`` стоит
    ПОСЛЕДНИМ по рангу, то есть ждёт чужую работу целиком, включая разбор.
    Клиент ждёт 2320 с против 660 у разбора. Слить их значило бы оборвать первый
    же длинный звонок по чужому потолку.

    Шестой появился планом 12.1-14 — канал байтов записи разговора с АТС, и
    приехал он тем же путём: КРАСНЫМ одновременно в обоих закрытых списках,
    правки — одним коммитом. Причина у шестого протокольная: команды АТС идут
    кадром того же сокета событий, а двоичное тело так не отдаётся — настоящий
    Asterisk 22.9.0 ответил сокетом ``406 Not Acceptable. Use HTTP GET`` (спайк
    ``12.1-11``). Поэтому ``adapters/ari_http.py`` — HTTP GET на тех же адресе и
    учётке, со своим словарём ответов: 404 там значит «запись ещё не перенесена»,
    а не отказ. Слить его с каналами к воркеру значило бы дать байтам чужой АТС
    чужой адрес и чужую учётку.

    Список остаётся закрытым: СЕДЬМОЕ вхождение обязано краснеть.
    """
    importing = sorted(
        str(path.relative_to(SOURCE_ROOT)).replace("\\", "/")
        for path in SOURCE_ROOT.rglob("*.py")
        if re.search(r"^\s*(import|from)\s+httpx\b", path.read_text("utf-8"), re.MULTILINE)
    )
    assert importing == [
        "adapters/agent_worker.py",
        "adapters/ari_http.py",
        "adapters/document_worker.py",
        "adapters/stt_worker.py",
        "adapters/telegram_client.py",
        "adapters/worker_client.py",
    ], f"httpx импортируется не только шестью объявленными клиентами: {importing}"


# ---------------------------------------------------------------------------
# Task 2: подкоманда `corecrm agent`
# ---------------------------------------------------------------------------


@pytest.fixture
def contour_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Окружение процесса агента: три адреса, каждый снимается по отдельности.

    Правится ОКРУЖЕНИЕ, а не объект настроек: ровно тем же путём конфигурацию
    получает поставка, и узел, подменивший поле, проверял бы другой механизм.
    """
    from corecrm.settings import get_settings

    def use(**overrides: str) -> None:
        defaults = {
            "CORECRM_NATS_URL": "nats://nats:4222",
            "CORECRM_DATABASE_URL": "postgresql://corecrm_app@db:5432/corecrm",
            "CORECRM_WORKER_URL": "http://worker:8090",
        }
        for name, value in {**defaults, **overrides}.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


async def test_the_agent_without_a_broker_address_is_a_config_failure(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Нет ``CORECRM_NATS_URL`` → 78 (EX_CONFIG), и stderr называет переменную.

    Отказ КОНФИГУРАЦИИ, а не баннер: у ``api`` без релея есть остальная работа,
    у процесса агента без брокера работы нет вовсе — ход запускает событие.
    """
    from corecrm.cli import _EX_CONFIG, _agent_serve

    contour_env(CORECRM_NATS_URL="")
    assert await _agent_serve() == _EX_CONFIG
    assert "CORECRM_NATS_URL" in capsys.readouterr().err


async def test_the_agent_without_a_database_is_a_config_failure(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Нет DSN → 78: ход пишет строку хода и предложение, писать некуда."""
    from corecrm.cli import _EX_CONFIG, _agent_serve

    contour_env(CORECRM_DATABASE_URL="")
    assert await _agent_serve() == _EX_CONFIG
    assert "CORECRM_DATABASE_URL" in capsys.readouterr().err


async def test_the_agent_without_a_worker_is_a_config_failure(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Нет адреса воркера → 78: думать нечем, и это не «ASK недоступен».

    Отличие от ``api`` названо здесь потому, что оно неочевидно: у ``api``
    отсутствие воркера объявляется баннером и CRM работает целиком, а процесс
    агента без канала к модели не может исполнить ни одного хода.
    """
    from corecrm.cli import _EX_CONFIG, _agent_serve

    contour_env(CORECRM_WORKER_URL="")
    assert await _agent_serve() == _EX_CONFIG
    assert "CORECRM_WORKER_URL" in capsys.readouterr().err


async def test_the_three_config_failures_do_not_say_the_same_thing(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Три отказа — три РАЗНЫХ текста: код 78 не говорит, чего не хватает."""
    from corecrm.cli import _agent_serve

    said: list[str] = []
    for missing in ("CORECRM_NATS_URL", "CORECRM_DATABASE_URL", "CORECRM_WORKER_URL"):
        contour_env(**{missing: ""})
        await _agent_serve()
        said.append(capsys.readouterr().err)
    assert len(set(said)) == 3, f"отказы неразличимы: {said}"


def test_the_shadow_banner_names_both_states_of_trust(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Владелец текста один, состояния два, и они не совпадают.

    Строку собирает тот же модуль, что отвечает на вопрос «включён ли режим»
    (форма ``relay_enabled``/``relay_banner``): собранная по месту, она через
    фазу разошлась бы с состоянием, которое описывает.
    """
    from corecrm.settings import agent_shadow_banner, get_settings

    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "1")
    get_settings.cache_clear()
    closed = agent_shadow_banner()

    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    open_mode = agent_shadow_banner()
    get_settings.cache_clear()

    assert closed != open_mode
    assert "shadow" in closed.lower() and "shadow" in open_mode.lower()


def test_the_start_banner_prints_the_mode_of_trust(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Баннер называет режим доверия, адрес брокера, консюмера и воркера.

    Режим — особенно: процесс, который в поставке заказчика молча работает в
    другом режиме доверия, чем думает администратор, — самая дорогая из
    возможных ошибок этой фазы.
    """
    from corecrm.adapters.agent_consumer import DURABLE_NAME
    from corecrm.cli import _agent_banner
    from corecrm.settings import agent_shadow_banner

    contour_env()
    _agent_banner(nats_url="nats://nats:4222", worker_url="http://worker:8090")
    printed = capsys.readouterr().out

    assert agent_shadow_banner() in printed, "баннер не называет режим доверия"
    assert "nats://nats:4222" in printed
    assert DURABLE_NAME in printed
    assert "http://worker:8090" in printed


async def test_sigterm_stops_the_agent_and_says_who_picks_up_the_open_turn(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SIGTERM останавливает цикл; незакрытый ход адресуется watchdog'у.

    Прощальная строка обязана называть, ЧТО станет с ходом, который шёл в этот
    момент: «остановлено» без этого читается как «потеряно», а ход на самом деле
    либо возобновится переотправкой JetStream (сообщение не подтверждено), либо
    получит исход сверкой со строкой ленты.
    """
    from corecrm.cli import _agent_wait

    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.sleep(3600)

    stop = asyncio.Event()
    runner = asyncio.create_task(forever())
    await started.wait()
    stop.set()

    assert await _agent_wait(runner, stop) == 0
    assert runner.done()
    assert "watchdog" in capsys.readouterr().out.lower()


async def test_a_dead_loop_is_not_swallowed_by_the_stopper() -> None:
    """Исключение, пережившее reconnect-обвязку, поднимается наружу.

    Вечный цикл штатно не возвращается: возврат из него — дефект, и свернуть его
    в код 0 значило бы получить процесс, который «работает» и не работает.
    """
    from corecrm.cli import _agent_wait

    async def broken() -> None:
        raise RuntimeError("reconnect-обвязка не удержала")

    with pytest.raises(RuntimeError):
        await _agent_wait(asyncio.create_task(broken()), asyncio.Event())


def test_the_watchdog_runs_between_passes_and_not_in_its_own_process() -> None:
    """Сверку зовёт процесс агента, а не четвёртый сервис поставки.

    Утверждение о КОДЕ: отдельный процесс под один SELECT пришлось бы отдельно
    поставлять, отдельно объяснять и отдельно чинить. Имя функции читается здесь
    же — оно выбрано глаголом «сверить» и обязано таким остаться.
    """
    source = (SOURCE_ROOT / "cli.py").read_text("utf-8")
    assert "reconcile_stale_runs" in source, (
        "процесс агента не зовёт watchdog: незакрытый ход остался бы незакрытым"
    )
    assert "close_stale_runs" not in source, (
        "watchdog переименован в закрывающий — он СВЕРЯЕТ исход со строкой ленты"
    )


def test_the_parser_and_the_docstring_agree_that_the_agent_is_a_subcommand() -> None:
    """``corecrm agent`` есть в разборе и в перечне подкоманд модуля.

    Докстрока — первое, что читает человек, открывший точку входа; подкоманда,
    которой в ней нет, не существует для него так же надёжно, как если бы её не
    было в разборе.

    **Утверждение переписано планом ``07-18``, и дословный прежний текст —
    ``git show 3e36116:backend/tests/integration/test_agent_process.py``.** Оно
    сверяло подстроку ``relay | agent | serve``, то есть ПОРЯДОК СОСЕДЕЙ, и
    покраснело от появления двенадцатой подкоманды между ``relay`` и ``agent``
    — при том что сам агент из докстроки никуда не делся. Хуже другое: узел,
    сверяющий одно соседство, ничего не говорит о подкоманде, которую в
    докстроку забыли вписать, — то есть не делает ровно то, ради чего написан.
    Теперь сверяется МНОЖЕСТВО: каждая подкоманда разбора обязана быть названа в
    докстроке, и забытая краснеет здесь по имени. Это тот же приём, которым фаза
    чинит механизм забывания, а не случай (урок ``07-10``).
    """
    import argparse

    import corecrm.cli as cli_module
    from corecrm.cli import _cmd_agent, build_parser

    parser = build_parser()
    parsed = parser.parse_args(["agent"])
    assert parsed.func is _cmd_agent
    assert cli_module.__doc__ is not None
    assert "agent" in cli_module.__doc__

    root = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    missing = sorted(name for name in root.choices if name not in cli_module.__doc__)
    assert not missing, (
        f"подкоманды {missing} есть в разборе и не названы в докстроке модуля: "
        f"для человека, открывшего точку входа, их не существует"
    )


# ---------------------------------------------------------------------------
# Task 3: контур — сервис `agent`, `-c 8192`, явный `--cache-ram`
# ---------------------------------------------------------------------------
#
# Узлы ниже читают ФАЙЛ, а не поднимают контур, и это их место в быстрой полосе:
# сервис, потерявший адрес, обязан краснеть ДО того, как кто-нибудь запустит
# медленный прогон. Единственный узел, которому нужен docker, отмечен `slow` и
# даёт названный skip, если демона нет: отсутствие Docker — состояние машины, а
# не дефект поставки.


def _compose_text() -> str:
    return COMPOSE_FILE.read_text("utf-8")


def _service_block(name: str) -> str:
    """Тело одного сервиса из compose.yaml — до следующего сервиса.

    Читается текстом, а не парсером: pyyaml в зависимостях бэкенда нет, а
    предмет узлов — в том числе КОММЕНТАРИИ рядом со значениями, которых ни один
    парсер не отдаст. Комментарий, объясняющий число, здесь такая же часть
    поставки, как само число.
    """
    lines = _compose_text().splitlines()
    start = next(index for index, line in enumerate(lines) if line == f"  {name}:")
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if re.fullmatch(r"  [a-z][a-z0-9_-]*:", lines[index])
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


def test_the_contour_carries_the_agent_as_a_service_with_all_three_addresses() -> None:
    """Сервис `agent` есть, зовёт подкоманду и знает все три адреса.

    Процесс поставки, а не функция, которую кто-то зовёт (``AGENT-07``): агент
    приезжает заказчику тем же способом, что релей, и останавливается тем же.
    """
    block = _service_block("agent")
    assert 'command: ["corecrm", "agent"]' in block
    assert "CORECRM_NATS_URL" in block
    assert "CORECRM_WORKER_URL" in block
    assert "CORECRM_DATABASE_URL" in block
    assert "restart: unless-stopped" in block


def test_the_agent_publishes_no_ports_and_waits_for_what_it_needs() -> None:
    """Портов не публикует; ждёт db, миграции, брокера и СТАРТ воркера.

    `worker: service_started`, а не healthy, — решение с ценой: агент,
    обратившийся к ещё не готовой ручке, эскалирует ОДИН ход причиной
    `model_down`; ожидание healthy стоило бы неподнимающегося сервиса, потому
    что за воркером стоит `llm` со `start_period: 300s`.
    """
    block = _service_block("agent")
    assert "ports:" not in block, (
        "сервис агента публикует порт: слушать ему нечего, а в его памяти "
        "содержимое переписки клиента"
    )
    for dependency in ("db:", "migrate:", "nats:", "worker:"):
        assert dependency in block, f"agent не ждёт {dependency}"
    assert "condition: service_started" in block


def test_the_mode_of_trust_is_not_a_line_in_the_compose_file() -> None:
    """`CORECRM_AGENT_SHADOW` в compose нет; в `.env.example` есть с доводом.

    T-05-13-03. Объявленная в compose строка стала бы местом, где режим доверия
    снимается правкой одного символа без единого довода рядом; умолчание в коде
    fail-closed, и снятие обязано быть решением фазы 6, а не развёртывания.
    """
    declared = "\n".join(
        line for line in _compose_text().splitlines() if not line.lstrip().startswith("#")
    )
    assert "CORECRM_AGENT_SHADOW" not in declared, (
        "режим доверия объявлен в compose: снять его стало бы правкой одной строки"
    )
    assert "CORECRM_AGENT_SHADOW" in _compose_text(), (
        "в compose не написано, почему переменной нет: следующий читатель добавит её "
        "как «забытую», и умолчание fail-closed перестанет быть решением"
    )
    env_example = (REPO_ROOT / ".env.example").read_text("utf-8")
    assert "CORECRM_AGENT_SHADOW=" in env_example
    assert "ФАЗЫ 6" in env_example.upper(), (
        "образец окружения не называет снятие режима решением фазы 6"
    )


def test_the_model_server_gives_the_agent_a_context_it_fits_into() -> None:
    """`-c 8192`, и прежнего числа рядом не осталось.

    Вход фазы из фазы 4, а не улучшение: агентский промпт измерен в 1980
    токенов, окно фактов идёт сверху, и в 2048 ход не помещается физически.
    Прежний комментарий называл 2048 «ctx-ask из PROJECT.md» — оставить его
    рядом с 8192 значило бы оставить в поставке противоречие.
    """
    block = _service_block("llm")
    assert '"-c", "8192"' in block
    assert '"2048"' not in block, "старое число контекста осталось в команде сервера"
    assert "ctx-ask из PROJECT.md" not in block, (
        "комментарий про 2048 дописан, а не заменён — в файле осталось противоречие"
    )


def test_the_prompt_cache_is_a_number_with_its_arithmetic_written_down() -> None:
    """`--cache-ram` задан ЯВНО, и рядом записана арифметика числа.

    Умолчание llama.cpp — 8192 MiB (`common/common.h:626`) на машине, где
    свободно ≈6.4 ГиБ; до этого плана контур флаг не задавал вовсе. Узел требует
    не только число, но и его вывод: число без арифметики через фазу
    «оптимизируют» вслепую, а проверяется оно ЗАМЕРОМ (спайк S3, план 05-15).
    """
    block = _service_block("llm")
    assert '"--cache-ram"' in block, "серверный кеш промптов оставлен на умолчании 8192 MiB"
    value = re.search(r'"--cache-ram",\s*"(\d+)"', block)
    assert value is not None, "--cache-ram задан не числом"
    assert 0 < int(value.group(1)) <= 2048, (
        f"--cache-ram {value.group(1)} MiB не помещается в бюджет памяти машины"
    )
    for evidence in ("464", "58 KiB", "S3"):
        assert evidence in block, f"арифметика числа не записана: нет «{evidence}»"


def test_the_watchdog_is_not_an_eleventh_service() -> None:
    """Сверки незакрытых ходов отдельным сервисом в поставке нет.

    Она живёт между проходами процесса агента: отдельный сервис под один SELECT
    пришлось бы отдельно поставлять, отдельно объяснять и отдельно чинить.
    """
    services = re.findall(r"^  ([a-z][a-z0-9_-]*):$", _compose_text(), re.MULTILINE)
    assert "agent" in services
    assert not {"watchdog", "reconciler", "agent-watchdog"} & set(services)


@pytest.mark.slow
def test_docker_compose_still_renders_the_contour() -> None:
    """`docker compose config` валиден и знает про сервис `agent`.

    Проверка ФАЙЛА выше не заметила бы отступа, сломавшего разбор: текст,
    который читает regex, и документ, который читает docker, — разные вещи.
    Демон при этом не нужен: `config` только рендерит.
    """
    if shutil.which("docker") is None:
        pytest.skip("docker CLI не установлен — состояние машины, а не дефект поставки")
    rendered = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--services"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=REPO_ROOT,
        timeout=120,
    )
    if rendered.returncode != 0 and "daemon" in (rendered.stderr or "").lower():
        pytest.skip(f"docker недоступен: {rendered.stderr.strip()[:200]}")
    assert rendered.returncode == 0, rendered.stderr
    assert "agent" in rendered.stdout.split()


# ---------------------------------------------------------------------------
# План 06-07: порт почты в процессе агента — сознательное снятие рубежа
# ---------------------------------------------------------------------------


def test_the_start_banner_names_the_second_boundary_too(
    contour_env: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    """Баннер называет ОБА рубежа: режим доверия и то, чем держится почта.

    До плана ``06-07`` рубежей, о которых стоило говорить, был один: режим
    доверия — переключатель ПРОЦЕССА. Второй появился тем же планом и он другого
    рода: агента от отправки письма клиенту удерживает СТРОКА В БАЗЕ, которую
    администратор меняет без деплоя и без рестарта. Рубеж, который держат только
    данные, невидим в поставке, если о нём не сказать вслух.

    **Узел утверждает СОДЕРЖАНИЕ, а не наличие строки:** в баннере обязано
    прозвучать имя команды и порог, которым она закрыта. Строка «политика
    применяется» была бы зелена и у контура, где ``email.send`` разрешена.
    """
    from corecrm.app.policy import DEFAULT_POLICY_RULES, NARROWEST, SEND_COMMAND
    from corecrm.cli import _agent_banner
    from corecrm.settings import agent_shadow_banner

    contour_env()
    _agent_banner(nats_url="nats://nats:4222", worker_url="http://worker:8090")
    printed = capsys.readouterr().out

    assert agent_shadow_banner() in printed, "баннер не называет режим доверия"
    assert SEND_COMMAND in printed, (
        "баннер молчит про исходящую почту: порт в процессе есть, а рубеж, который "
        "его заменил, живёт только в базе — администратор о нём не узнает"
    )
    assert DEFAULT_POLICY_RULES[SEND_COMMAND] == NARROWEST
    assert NARROWEST in printed, (
        "баннер называет команду, но не называет порог: 'email.send упомянута' и "
        "'email.send запрещена' — разные утверждения"
    )


def test_the_banner_says_it_out_loud_when_the_denial_is_gone(
    contour_env: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Канарейка баннера: снимут ``deny`` — поставка сообщит об этом САМА.

    Строка выводится ИЗ набора правил, а не пересказывает его, и это несущее
    свойство: баннер, набранный литералом, пережил бы снятие ``deny`` молча и
    продолжал бы утверждать рубеж, которого больше нет. Здесь проверено, что он
    так не может.

    Подменяется ``DEFAULT_POLICY_RULES`` — тот самый объект, который читает
    онбординг; узел, подменивший саму функцию баннера, доказывал бы
    работоспособность подмены.
    """
    from corecrm.app import policy
    from corecrm.cli import _agent_banner

    permissive = {
        name: mode
        for name, mode in policy.DEFAULT_POLICY_RULES.items()
        if name != policy.SEND_COMMAND
    }
    monkeypatch.setattr(policy, "DEFAULT_POLICY_RULES", permissive)

    contour_env()
    _agent_banner(nats_url="nats://nats:4222", worker_url="http://worker:8090")
    printed = capsys.readouterr().out

    assert "send mail to clients on its own" in printed, (
        f"запрета больше нет, а баннер этого не сказал: {printed!r}. Баннер — документ "
        f"поставки; молчащий о снятом рубеже, он хуже отсутствующего"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_process_bus_carries_the_mail_port_and_the_policy_still_stops_it(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Порт в шине процесса ЕСТЬ, и рубеж всё равно один — политический.

    **Две половины, и ни одна не выводится из другой.**

    1. *Порт есть.* Проверяется ФУНКЦИОНАЛЬНО и по РАЗЛИЧИЮ отказов: шина
       процесса, собранная :func:`corecrm.cli._agent_bus`, доводит ``email.send``
       до SMTP-диалога и отказывает ТРАНСПОРТОМ (``SMTP_REFUSED``), а не сборкой
       (``RuntimeError``: «поверхность обязана передать MailGateway»). Наружу при
       этом не уходит ничего: адрес сервера — ``127.0.0.1`` на закрытом порту,
       то есть отказ соединения на петле, без единого пакета в сеть.
    2. *И всё же агент не отправляет.* Тот же процесс, тот же порт, дефолтная
       политика — ``PolicyDenied``. Рубеж один, и он политический.

    Первая половина без второй читалась бы как «агенту выдали почту»; вторая без
    первой — как «рубеж держит отсутствие порта», то есть как случайность,
    которую план и заменял на названное правило.
    """
    from corecrm.app.commands.email_send import SMTP_REFUSED, SendEmail
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.policy import DEFAULT_POLICY_DEFAULT_MODE, DEFAULT_POLICY_RULES, PolicyDenied
    from corecrm.cli import _agent_bus
    from corecrm.domain.access import Role
    from corecrm.domain.ids import ClientId
    from corecrm.settings import get_settings

    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = test_bus.seed_client(owner, domain)
    owner.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, %s, %s, %s, %s, %s, true)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            "127.0.0.1",
            143,
            # Порт 1 на петле: соединение отвергается ядром мгновенно и наружу не
            # уходит ничего. Контур несёт dovecot для приёма — но узлу нужен
            # ОТКАЗ транспорта, а не доставка, и получать его от живого сервера
            # значило бы зависеть от его настроения.
            "127.0.0.1",
            1,
            "crm@example.test",
            "crm",
            "/nonexistent/mailbox-password",
            ["INBOX", "Sent"],
        ),
    )
    agent = test_agent_shadow.agent_actor_with_caps(
        agent_user, domain.tenant_id, *(str(item) for item in capabilities_of(Role.AGENT))
    )
    letter = SendEmail(
        client_id=ClientId(client_id),
        to_addr="buyer@example.test",
        subject="Дайджест за неделю",
        body="Проверка порта, а не письмо клиенту.",
    )

    # (1) Политика РАЗРЕШАЕТ — значит доходим до порта и видим отказ транспорта.
    #
    # Ревизия кладётся владельцем, а не командой: предмет узла — ПОРТ, и путь,
    # которым к нему добираются, здесь не проверяется (его проверяет
    # `test_email_draft.py` продуктовой командой). Соединение `owner` работает с
    # autocommit, значит строка видна пулу шины сразу.
    test_agent_policy.add_revision(
        owner, domain.tenant_id, revision=1, paused=False, default_mode="auto"
    )
    with pytest.raises(CommandRejected) as refused:
        await _agent_bus(database).execute(letter, agent, idempotency_key=f"send-{uuid.uuid4()}")
    assert str(refused.value) == SMTP_REFUSED, (
        f"отказ звучит как {refused.value!r}. Если это про MailGateway — порт в шину "
        f"процесса не попал, и рубеж держит СЛУЧАЙНОСТЬ, а не политика"
    )

    # (2) Политика ПО УМОЛЧАНИЮ — до порта дело не доходит вовсе.
    test_agent_policy.add_revision(
        owner,
        domain.tenant_id,
        revision=2,
        paused=False,
        rules=json.dumps(dict(DEFAULT_POLICY_RULES), ensure_ascii=False),
        default_mode=DEFAULT_POLICY_DEFAULT_MODE,
    )
    with pytest.raises(PolicyDenied):
        await _agent_bus(database).execute(letter, agent, idempotency_key=f"send-{uuid.uuid4()}")
