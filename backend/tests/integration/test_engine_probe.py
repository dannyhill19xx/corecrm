"""OPS-06: строка движка вкладки «Здоровье» — НАБЛЮДЕНИЕ, а не настройка (план ``11-25``).

Пробел 1 верификации фазы 11 (2026-11-08): ``corecrm-llm-1`` и ``corecrm-worker-1`` в
``Exited``, а вкладка печатала бы «Движок · Модель отвечает», потому что строка движка
читала ``ask_available()`` — «задан ли ``CORECRM_WORKER_URL``». Здесь утверждается
обратное: строка движка — это ответ воркера, полученный за ``ENGINE_PROBE_SECONDS``.

**Двойник воркера — настоящий сокет** (stdlib ``http.server`` на 127.0.0.1, поток-демон):
мок ``httpx`` проверял бы, что клиент вызван, а не то, что проба переживает медленный,
кривой и старый ответ. ``llm`` и ``worker`` для этих узлов не поднимаются.

Узлы и их буквы — по плану: P1 (узел из списка ``missing`` дословно), P2 (матрица ответов),
P3 (срок), P7 (второй дом пути сверен с первым), P8 (одна проба на двадцать), P9 (кривой
адрес). P4 и P5 живут рядом с остальными узлами ручки — в ``test_health_api.py``.
"""

from __future__ import annotations

import ast
import asyncio
import http.server
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Final

import pytest
from httpx import AsyncClient

from corecrm.adapters import worker_client
from corecrm.settings import get_settings
from tests.boundary.test_worker_path_parity import REPO, WORKER_SURFACE, declared, divergence
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
contour = test_auth.contour
client = test_auth.client
domain = test_bus.domain
owner = test_bus.owner

pytestmark = [pytest.mark.db]

#: Адрес воркера, по которому никто не слушает: ``.invalid`` не разрешается никогда
#: (RFC 2606). Значение — дословно из списка ``missing`` отчёта верификации.
NOBODY_LISTENS: Final = "http://worker.invalid:9"

#: Адрес, на котором ``httpx`` 0.28.1 поднимает ``httpx.InvalidURL`` — класс,
#: наследующий ``Exception`` НАПРЯМУЮ, а не ``httpx.HTTPError`` (подобрано и записано
#: планом ``11-25``: на ``:99999`` и на пробеле в имени ``httpx`` даёт ``HTTPError``).
CROOKED_ADDRESS: Final = "http://worker:notaport"

#: Тела ``GET /internal/health`` воркера (план ``11-25``, задача 1).
ALIVE: Final[dict[str, str]] = {"status": "ok", "model": "available"}
MODEL_DEAD: Final[dict[str, str]] = {"status": "ok", "model": "unavailable"}

#: Сколько висит медленный двойник. Втрое больше срока API: ответ, дождавшийся его,
#: отличается от ответа по сроку не на погрешность.
SLOW_SECONDS: Final = 3.0

#: Одновременных опросов в узле единой пробы — форма ``test_login_gate.py``.
BURST: Final = 20

HEALTH_TAB: Final = "/api/settings/health"


@dataclass
class WorkerDouble:
    """Двойник внутренней поверхности воркера: ответ на ``GET`` настраивается узлом."""

    url: str = ""
    status: int = 200
    body: bytes = b""
    delay: float = 0.0
    paths: list[str] = field(default_factory=list)
    release: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def answer(self, status: int, body: object, *, delay: float = 0.0) -> None:
        """Следующие ответы: код, тело (словарь — JSON, байты — как есть) и задержка."""
        self.status = status
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.delay = delay

    @property
    def hits(self) -> int:
        with self.lock:
            return len(self.paths)


@pytest.fixture
def worker_double(monkeypatch: pytest.MonkeyPatch) -> Iterator[WorkerDouble]:
    """Двойник на 127.0.0.1:0; в ``finally`` — отпустить висящих, закрыть сокет, забыть пробу.

    Задача пробы модульная (одна на процесс), поэтому узел, оставивший её висеть,
    иначе отвечал бы за следующего.
    """
    state = WorkerDouble()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            with state.lock:
                state.paths.append(self.path)
            if state.delay:
                state.release.wait(state.delay)
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, *_: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    state.answer(200, ALIVE)
    try:
        yield state
    finally:
        state.release.set()
        server.shutdown()
        server.server_close()
        get_settings.cache_clear()
        worker_client.reset_engine_probe()


@pytest.fixture
def forget_the_probe() -> Iterator[None]:
    """Узлы без двойника — тоже без задачи пробы, оставленной следующему."""
    try:
        yield
    finally:
        get_settings.cache_clear()
        worker_client.reset_engine_probe()


def _point_at(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """Адрес воркера — ОКРУЖЕНИЕМ, тем же путём, что в поставке (докстрока адаптера)."""
    monkeypatch.setenv("CORECRM_WORKER_URL", address)
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# P1: узел из списка `missing` дословно
# ---------------------------------------------------------------------------


async def test_an_address_nobody_listens_on_reads_unavailable_on_the_health_tab(
    client: AsyncClient,
    domain: Contour,
    monkeypatch: pytest.MonkeyPatch,
    forget_the_probe: None,
) -> None:
    """P1. ``CORECRM_WORKER_URL=http://worker.invalid:9`` → движок вкладки ``unavailable``.

    Это замер верификатора 2026-11-08, поставленный узлом: адрес задан, воркера нет.
    Время ответа печатается — проба не имеет права держать вкладку дольше своего срока.
    """
    _point_at(monkeypatch, NOBODY_LISTENS)
    await login(client, domain.admin)

    started = time.monotonic()
    response = await client.get(HEALTH_TAB)
    elapsed = time.monotonic() - started
    print(f"P1: ответ вкладки за {elapsed:.3f} с на {NOBODY_LISTENS}")

    assert response.status_code == 200, response.text
    assert response.json()["engine"]["model"] == "unavailable", (
        f"движок вкладки {response.json()['engine']['model']!r} на адресе, по которому "
        "никто не слушает: строка печатает настройку, а не живость"
    )
    deadline = worker_client.ENGINE_PROBE_SECONDS + 0.5
    assert elapsed < deadline, f"вкладка ждала пробу {elapsed:.3f} с при сроке {deadline:.1f} с"


# ---------------------------------------------------------------------------
# P2, P3: матрица ответов и срок
# ---------------------------------------------------------------------------


async def test_the_probe_says_yes_only_to_a_ready_worker_whose_model_answered(
    worker_double: WorkerDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2. Исходы одним словарём: «да» — только 200 И ``model == "available"``.

    Воркер старого образа (тело без поля) — «нет»: молчание о модели не означает, что
    она отвечает. Пустой адрес — «нет» без единого обращения: двойник поднят, но
    адрес не задан, и проба не ищет воркер там, где его не объявляли.
    """
    from corecrm.adapters.worker_client import engine_answers

    _point_at(monkeypatch, worker_double.url)
    outcomes: dict[str, object] = {}
    cases: dict[str, tuple[int, object]] = {
        "200 модель отвечает": (200, ALIVE),
        "200 модель не отвечает": (200, MODEL_DEAD),
        "503 счётчик не готов": (503, {"status": "starting", "model": "available"}),
        "200 старый образ без поля": (200, {"status": "ok"}),
        "200 не JSON": (200, b"<html>not json</html>"),
    }
    for name, (status, body) in cases.items():
        worker_double.answer(status, body)
        outcomes[name] = await engine_answers()
    asked = worker_double.hits

    _point_at(monkeypatch, "")
    outcomes["пустой адрес"] = await engine_answers()
    outcomes["обращений на пустой адрес"] = worker_double.hits - asked
    outcomes["пути"] = sorted(set(worker_double.paths))

    assert outcomes == {
        "200 модель отвечает": True,
        "200 модель не отвечает": False,
        "503 счётчик не готов": False,
        "200 старый образ без поля": False,
        "200 не JSON": False,
        "пустой адрес": False,
        "обращений на пустой адрес": 0,
        "пути": [worker_client.HEALTH_PATH],
    }


async def test_a_hanging_worker_is_cut_at_the_probe_deadline(
    worker_double: WorkerDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3. Воркер висит 3 с — ``False`` в срок, без исключения."""
    from corecrm.adapters.worker_client import ENGINE_PROBE_SECONDS, engine_answers

    worker_double.answer(200, ALIVE, delay=SLOW_SECONDS)
    _point_at(monkeypatch, worker_double.url)

    started = time.monotonic()
    answered = await engine_answers()
    elapsed = time.monotonic() - started
    print(f"P3: проба на висящем воркере за {elapsed:.3f} с при сроке {ENGINE_PROBE_SECONDS} с")

    assert answered is False
    assert elapsed < ENGINE_PROBE_SECONDS + 0.5, (
        f"проба ждала висящий воркер {elapsed:.3f} с: срока у ответа нет"
    )


# ---------------------------------------------------------------------------
# P7: второй дом пути и поля сверен с первым — по тексту исходника воркера
# ---------------------------------------------------------------------------


def _worker_health_constants() -> tuple[set[str], set[str]]:
    """(строковые ключи тела ручки живости, строки, которые возвращает функция значения поля).

    Цепочка читается разбором, а не поиском подстроки: ручка ``@app.get(HEALTH_PATH)`` →
    словарь ``content`` → значение ключа ``"model"`` → вызываемая функция → её ``return``.
    Подстрока ``"available"`` нашлась бы в любом комментарии модуля.
    """
    tree = ast.parse(WORKER_SURFACE.read_text("utf-8"))
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    handlers = [
        node
        for node in functions.values()
        if any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "get"
            and any(isinstance(arg, ast.Name) and arg.id == "HEALTH_PATH" for arg in decorator.args)
            for decorator in node.decorator_list
        )
    ]
    assert len(handlers) == 1, f"ручек @app.get(HEALTH_PATH) в исходнике воркера: {len(handlers)}"
    keys: set[str] = set()
    returned: set[str] = set()
    for node in ast.walk(handlers[0]):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            keys.add(key.value)
            if key.value != worker_client.ENGINE_FIELD:
                continue
            called = value.value if isinstance(value, ast.Await) else value
            if isinstance(called, ast.Call) and isinstance(called.func, ast.Name):
                for inner in ast.walk(functions[called.func.id]):
                    if isinstance(inner, ast.Return):
                        returned |= {
                            item.value
                            for item in ast.walk(inner)
                            if isinstance(item, ast.Constant) and isinstance(item.value, str)
                        }
    return keys, returned


def test_the_health_path_and_field_are_the_ones_the_worker_declares() -> None:
    """P7. ``HEALTH_PATH``, ``ENGINE_FIELD`` и ``"available"`` адаптера — те, что у воркера.

    **Расхождение здесь ТИХОЕ, и поэтому пара взята под узел** — в отличие от
    ``STREAM_PATH``, где 404 громок на первом же вопросе. Проба, получившая 404 или
    тело без поля, честно скажет «модель не отвечает» — навсегда, и это будет
    читаться как состояние модели, а не как разошедшийся путь. Исходник воркера
    читается ТЕКСТОМ: ``corecrm_worker`` бэкенду не импортируется (``D-16``).
    """
    adapter_path = worker_client.HEALTH_PATH
    worker_src = WORKER_SURFACE.read_text("utf-8")
    adapter_file = REPO / "backend" / "src" / "corecrm" / "adapters" / "worker_client.py"
    adapter_src = adapter_file.read_text("utf-8")

    apart = divergence(worker_src, adapter_src, "HEALTH_PATH")
    assert apart is None, f"HEALTH_PATH разошёлся: воркер {apart[0]!r}, адаптер {apart[1]!r}"
    assert declared(adapter_src, "HEALTH_PATH") == f'"{adapter_path}"', (
        "прочитанное объявление — не то, которым ходит проба"
    )
    keys, returned = _worker_health_constants()
    assert worker_client.ENGINE_FIELD in keys, (
        f"в теле ручки живости воркера нет ключа {worker_client.ENGINE_FIELD!r}: ключи {keys}"
    )
    assert "available" in returned, (
        f"функция поля {worker_client.ENGINE_FIELD!r} у воркера не возвращает 'available': "
        f"{returned}"
    )


# ---------------------------------------------------------------------------
# P8: одна проба на двадцать опросов
# ---------------------------------------------------------------------------


async def test_simultaneous_probes_share_one_request_to_the_worker(
    worker_double: WorkerDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P8. Двадцать одновременных ``engine_answers()`` — ОДНО обращение к воркеру.

    Форма — ``test_login_gate.py::test_a_hanging_proxy_lookup_is_bounded_and_asked_once_for_all``
    (``WR-302``): срок ограничивает ответ, а не задачу, и без единой задачи каждый
    опрос каждой открытой вкладки ставил бы свою — и свой поток разрешения имени.
    """
    from corecrm.adapters.worker_client import ENGINE_PROBE_SECONDS, engine_answers

    worker_double.answer(200, ALIVE, delay=SLOW_SECONDS)
    _point_at(monkeypatch, worker_double.url)

    started = time.monotonic()
    answers = await asyncio.gather(*(engine_answers() for _ in range(BURST)))
    elapsed = time.monotonic() - started
    print(
        f"P8: {BURST} проб за {elapsed:.3f} с при сроке {ENGINE_PROBE_SECONDS} с, "
        f"обращений к воркеру {worker_double.hits}"
    )

    assert answers == [False] * BURST, answers
    assert elapsed < ENGINE_PROBE_SECONDS + 0.5, f"{BURST} проб ждали {elapsed:.3f} с"
    assert worker_double.hits == 1, (
        f"{BURST} одновременных проб обратились к воркеру {worker_double.hits} раз: "
        "единой задачи пробы нет"
    )


# ---------------------------------------------------------------------------
# P9: кривой адрес — «unavailable», а не пятисотка
# ---------------------------------------------------------------------------


async def test_a_crooked_worker_address_reads_unavailable_and_not_a_server_error(
    client: AsyncClient,
    domain: Contour,
    monkeypatch: pytest.MonkeyPatch,
    forget_the_probe: None,
) -> None:
    """P9. ``CORECRM_WORKER_URL=http://worker:notaport`` — ``False`` без исключения, вкладка 200.

    ``httpx.InvalidURL`` (0.28.1) наследует ``Exception`` напрямую, а не
    ``httpx.HTTPError``: проба, ловящая только ``HTTPError``, пропустила бы его, и
    опечатка в настройке стала бы пятисоткой вкладки вместо честного «не отвечает».
    """
    from corecrm.adapters.worker_client import engine_answers

    _point_at(monkeypatch, CROOKED_ADDRESS)
    assert await engine_answers() is False

    await login(client, domain.admin)
    response = await client.get(HEALTH_TAB)
    assert response.status_code == 200, response.text
    assert response.json()["engine"]["model"] == "unavailable"
