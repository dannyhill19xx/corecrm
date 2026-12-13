"""Внутренняя поверхность воркера: живость и счётчики — и ничего больше.

Поверхность существует ради одного: узел бэкенда обязан уметь СПРОСИТЬ, сколько
раз воркер обращался к модели. Поэтому здесь проверяется не «ручка отвечает», а
два свойства, из-за которых она вообще может быть опасной:

* в ответе только ЧИСЛА — ни фрагмента переписки, ни имени, ни адреса
  (``T-02-12-06``);
* живость означает «счётчик токенов построен», а не «процесс отвечает на сокет»
  (Pitfall 12).
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import http.server
import inspect
import socket
import threading
import time
import wave
from collections.abc import Iterator, Mapping, Sequence
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
from fastapi.testclient import TestClient

import corecrm_worker
import corecrm_worker.http
from corecrm_worker.admission import ASK, STT, Admission, SlotLedger
from corecrm_worker.config import get_settings
from corecrm_worker.embed_cache import CacheCounters
from corecrm_worker.generate import retrieve_for_answer
from corecrm_worker.http import (
    BACKGROUND_PATH,
    BUILD_PATH,
    COUNTERS_PATH,
    HEALTH_PATH,
    LEDGER_PATH,
    PREFILL_PATH,
    RETRIEVE_PATH,
    STREAM_PATH,
    STT_PATH,
    AskRequest,
    BuildRequest,
    PrefillRequest,
    RetrieveRequest,
    build_app,
    prefill_numbers,
)
from corecrm_worker.numbers import MAX_ANSWER_TOKENS
from corecrm_worker.parse import relative_path
from corecrm_worker.stores import RetrievalCounters
from corecrm_worker.stt import (
    STT_MODEL_NAME,
    Recogniser,
    RecordingBytesMissing,
    RecordingUnreadable,
    WeightsNotInContour,
)


@pytest.fixture
def counters() -> CacheCounters:
    return CacheCounters()


def _client(*, ready: bool, counters: CacheCounters) -> TestClient:
    return TestClient(build_app(is_ready=lambda: ready, counters=counters))


def test_health_is_ok_only_when_the_token_counter_is_built(counters: CacheCounters) -> None:
    """200 и 503, а не 200 с полем внутри.

    Healthcheck контура читает КОД возврата. «Жив, но единица бюджета не
    определена» обязано отличаться кодом: иначе контур считает воркер готовым
    ровно тогда, когда он молча переехал в другую единицу измерения.

    Поле ``model`` (план ``11-25``) в теле есть при ОБОИХ кодах; проба модели
    подменена швом ``llm_probe``, чтобы узел не ходил в сеть.
    """
    with TestClient(
        build_app(is_ready=lambda: True, counters=counters, llm_probe=lambda: False)
    ) as ok:
        response = ok.get(HEALTH_PATH)
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "model": "unavailable"}

    with TestClient(
        build_app(is_ready=lambda: False, counters=counters, llm_probe=lambda: False)
    ) as starting:
        response = starting.get(HEALTH_PATH)
        assert response.status_code == 503
        assert response.json() == {"status": "starting", "model": "unavailable"}


def test_liveness_is_asked_every_time_and_not_captured_at_start(
    counters: CacheCounters,
) -> None:
    """Живость — ССЫЛКА, а не значение.

    Снимок «жив» на момент старта означал бы «жив навсегда», включая случай,
    когда отметку готовности сняли, — то есть поверхность отвечала бы за
    прошлое.
    """
    state = {"ready": False}
    with TestClient(build_app(is_ready=lambda: state["ready"], counters=counters)) as client:
        assert client.get(HEALTH_PATH).status_code == 503
        state["ready"] = True
        assert client.get(HEALTH_PATH).status_code == 200


# ---------------------------------------------------------------------------
# Живость модели: поле ``model`` у ``/internal/health`` (план 11-25)
# ---------------------------------------------------------------------------

#: Адрес модели, по которому никто не ответит: ``.invalid`` не разрешается никогда
#: (RFC 2606). Узлы со швом ``llm_probe`` по нему не ходят — он нужен затем, чтобы
#: НАСТРОЙКА была задана, а наблюдение говорило своё. Ровно этот разрыв снял
#: верификатор фазы 11 на живом контуре: адрес задан, модель мертва, экран «отвечает».
CONFIGURED_LLM_URL: Final = "http://llm.invalid:9"

#: Сколько висит медленная проба. Вшестеро больше срока ответа воркера: ответ,
#: дождавшийся её, отличается от ответа по сроку не на погрешность, а в разы.
SLOW_PROBE_SECONDS: Final = 3.0

#: Сколько одновременных опросов делят одну пробу — форма узла бэкенда
#: ``test_login_gate.py::test_a_hanging_proxy_lookup_is_bounded_and_asked_once_for_all``.
PROBE_BURST: Final = 20


@pytest.fixture
def configured_llm(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Адрес модели ЗАДАН — то есть объявленная настройка говорит «есть».

    Без него проба срывом «ответ из настройки, а не из пробы» дала бы
    ``unavailable`` и на сорванном коде: пустой адрес и мёртвая модель совпали бы.
    """
    monkeypatch.setenv("CORECRM_LLM_URL", CONFIGURED_LLM_URL)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@dataclass
class _LlamaDouble:
    """Двойник ``llama-server``: ``/health`` отвечает заданным кодом, обращения считаются."""

    url: str = ""
    status: int = 200
    paths: list[str] | None = None


@pytest.fixture
def llama_double() -> Iterator[_LlamaDouble]:
    """Настоящий сокет на 127.0.0.1, поток-демон, закрытие в ``finally``.

    Тело — как у ``llama-server``: 200 ``{"status":"ok"}``, при загрузке 503 с
    ``"Loading model"`` (``compose.yaml``, комментарий у healthcheck ``llm``).
    """
    state = _LlamaDouble(paths=[])
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            with lock:
                assert state.paths is not None
                state.paths.append(self.path)
            body = (
                b'{"status":"ok"}'
                if state.status == 200
                else b'{"error":{"code":503,"message":"Loading model"}}'
            )
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _closed_port_url() -> str:
    """Адрес порта, который только что был свободен и никем не слушается."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def test_the_health_body_says_the_model_answers_when_the_probe_says_so(
    counters: CacheCounters, configured_llm: None
) -> None:
    """W1. Проба ответила — тело говорит ``available``, код — по-прежнему готовность."""
    app = build_app(is_ready=lambda: True, counters=counters, llm_probe=lambda: True)
    with TestClient(app) as client:
        response = client.get(HEALTH_PATH)
    assert (response.status_code, response.json()) == (
        200,
        {"status": "ok", "model": "available"},
    )


def test_a_dead_model_is_unavailable_while_the_counter_stays_ready(
    counters: CacheCounters, configured_llm: None
) -> None:
    """W2. Адрес модели ЗАДАН, а она не отвечает — ``unavailable`` при коде 200.

    Это замер верификатора 2026-11-08 в миниатюре: настройка «есть», наблюдение
    «нет». Код остаётся 200 — готовность счётчика токенов от модели не зависит, и
    healthcheck контура, читающий отметку, это знает.
    """
    app = build_app(is_ready=lambda: True, counters=counters, llm_probe=lambda: False)
    with TestClient(app) as client:
        response = client.get(HEALTH_PATH)
    assert (response.status_code, response.json()) == (
        200,
        {"status": "ok", "model": "unavailable"},
    )


@pytest.mark.parametrize(("answered", "expected"), [(True, "available"), (False, "unavailable")])
def test_the_model_field_is_present_while_the_counter_is_still_starting(
    counters: CacheCounters, configured_llm: None, answered: bool, expected: str
) -> None:
    """W3. 503 «starting» тоже несёт ``model`` — ключа «иногда нет» не бывает."""
    app = build_app(is_ready=lambda: False, counters=counters, llm_probe=lambda: answered)
    with TestClient(app) as client:
        response = client.get(HEALTH_PATH)
    assert (response.status_code, response.json()) == (
        503,
        {"status": "starting", "model": expected},
    )


def test_a_hanging_model_probe_is_cut_at_its_deadline(
    counters: CacheCounters, configured_llm: None
) -> None:
    """W4. Проба висит 3 с — ответ приходит в срок, ``unavailable``, без исключения.

    Срок ограничивает ОТВЕТ, а не поток: поток пробы доживает своё, и узел
    отпускает его в ``finally``, чтобы закрытие клиента не ждало 3 с.
    """
    hold = threading.Event()

    def slow() -> bool:
        hold.wait(SLOW_PROBE_SECONDS)
        return True

    app = build_app(is_ready=lambda: True, counters=counters, llm_probe=slow)
    deadline = corecrm_worker.http.LLM_PROBE_SECONDS + 0.5
    with TestClient(app) as client:
        try:
            started = time.monotonic()
            response = client.get(HEALTH_PATH)
            elapsed = time.monotonic() - started
        finally:
            hold.set()

    print(f"W4: ответ ручки живости за {elapsed:.3f} с при сроке {deadline:.1f} с")
    assert (response.status_code, response.json()) == (
        200,
        {"status": "ok", "model": "unavailable"},
    )
    assert elapsed < deadline, (
        f"ответ ручки живости ждал висящую пробу модели {elapsed:.3f} с при сроке "
        f"{deadline:.1f} с: срока у пробы нет"
    )


def test_the_model_probe_asks_llama_health_and_says_yes_only_on_200(
    llama_double: _LlamaDouble,
) -> None:
    """W5. ``llm_answers`` против настоящего сокета — исходы одним сравнением.

    Пустой адрес — ``False`` БЕЗ обращения: отсутствие настройки объявляется, а не
    пробуется на ``localhost``.
    """
    answers = corecrm_worker.http.llm_answers
    outcomes: dict[str, object] = {}
    llama_double.status = 200
    outcomes["200"] = answers(llama_double.url + "/")
    llama_double.status = 503
    outcomes["503 Loading model"] = answers(llama_double.url)
    outcomes["закрытый порт"] = answers(_closed_port_url())
    before = list(llama_double.paths or [])
    outcomes["пустой адрес"] = answers("   ")
    outcomes["обращений на пустой адрес"] = len(llama_double.paths or []) - len(before)
    outcomes["пути"] = before

    assert outcomes == {
        "200": True,
        "503 Loading model": False,
        "закрытый порт": False,
        "пустой адрес": False,
        "обращений на пустой адрес": 0,
        "пути": ["/health", "/health"],
    }


def test_simultaneous_health_requests_share_one_model_probe(
    counters: CacheCounters, configured_llm: None
) -> None:
    """W6. Двадцать одновременных опросов — ОДНА проба, и каждый ответ в срок.

    Срок ограничивает ответ, а не поток (довод ``WR-302``, ``api/auth.py`` бэкенда):
    без единой пробы каждый опрос, пришедший во время висящей, ставил бы ещё один
    поток в общий исполнитель. Вызовы считаются ПОСЛЕ ``asyncio.run`` — он
    дожидается исполнителя, поэтому стоявшие в очереди тоже сосчитаны.
    """
    hold = threading.Event()
    calls: list[float] = []
    lock = threading.Lock()

    def slow() -> bool:
        with lock:
            calls.append(time.monotonic())
        hold.wait(SLOW_PROBE_SECONDS)
        return True

    app = build_app(is_ready=lambda: True, counters=counters, llm_probe=slow)
    deadline = corecrm_worker.http.LLM_PROBE_SECONDS + 0.5

    async def scenario() -> list[tuple[int, str, float]]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:

            async def one() -> tuple[int, str, float]:
                started = time.monotonic()
                response = await client.get(HEALTH_PATH)
                return (
                    response.status_code,
                    str(response.json()["model"]),
                    time.monotonic() - started,
                )

            try:
                return await asyncio.gather(*(one() for _ in range(PROBE_BURST)))
            finally:
                hold.set()

    answers = asyncio.run(scenario())
    slowest = max(elapsed for _, _, elapsed in answers)

    print(
        f"W6: {PROBE_BURST} опросов, самый долгий {slowest:.3f} с при сроке "
        f"{deadline:.1f} с, вызовов пробы {len(calls)}"
    )
    assert [(code, model) for code, model, _ in answers] == [(200, "unavailable")] * PROBE_BURST
    assert slowest < deadline, f"самый долгий из {PROBE_BURST} опросов ждал {slowest:.3f} с"
    assert len(calls) == 1, (
        f"{PROBE_BURST} одновременных опросов вызвали пробу модели {len(calls)} раз: "
        "единой пробы нет, и каждый опрос держит свой поток"
    )


def test_the_counters_are_numbers_and_only_numbers(counters: CacheCounters) -> None:
    """``T-02-12-06``. Наружу уезжают счётчики процесса, а не содержимое корпуса.

    Проверяется ТИП каждого значения, а не список известных ключей: узел,
    перечисляющий ключи, зеленеет и тогда, когда рядом появился ключ с текстом.
    """
    counters.texts_embedded = 7
    counters.cache_hits = 300

    with _client(ready=True, counters=counters) as client:
        payload: dict[str, Any] = client.get(COUNTERS_PATH).json()

    assert payload, "представление пусто — проверять было бы нечего"
    for name, value in payload.items():
        assert isinstance(value, int), f"{name} отдаётся типом {type(value).__name__}"
        assert isinstance(name, str)
    assert payload["texts_embedded"] == 7
    assert payload["cache_hits"] == 300


def test_the_counters_view_shows_the_live_object(counters: CacheCounters) -> None:
    """Представление читает счётчики в момент запроса, а не копию со старта.

    Без этого узел бэкенда «вторая сборка не звала модель» спрашивал бы у
    поверхности число, снятое до первой сборки, — и был бы зелёным всегда.
    """
    with _client(ready=True, counters=counters) as client:
        assert client.get(COUNTERS_PATH).json()["texts_embedded"] == 0
        counters.texts_embedded += 5
        assert client.get(COUNTERS_PATH).json()["texts_embedded"] == 5


def test_every_path_lives_under_internal(counters: CacheCounters) -> None:
    """Имя пути говорит то же, что и закрытый порт.

    Ручка, названная ``/health``, однажды окажется проксированной наружу «за
    компанию» с чем-нибудь полезным; ``/internal/...`` этого не переживёт молча.

    Перечень непуст ЯВНЫМ ассертом: узел, проверяющий свойство каждого элемента
    списка, зеленеет и на пустом списке — то есть после удаления последней ручки
    он говорил бы «все пути под /internal/», не посмотрев ни на один.
    """
    paths = (HEALTH_PATH, COUNTERS_PATH, BUILD_PATH, RETRIEVE_PATH)
    assert paths, "перечень путей пуст — проверять было бы нечего"
    for path in paths:
        assert path.startswith("/internal/"), path


def test_the_two_counter_snapshots_do_not_share_a_single_name() -> None:
    """Снимки счётчиков сливаются в один словарь — значит имена обязаны не пересекаться.

    Совпавшее имя не даёт ни ошибки, ни предупреждения: второй снимок молча
    затирает первый, и наружу уезжает число, отвечающее не на тот вопрос. Так
    едва не случилось с ``store_builds``: у кэша это «сколько раз готовились
    вектора», у store'ов было бы «сколько раз собирался индекс». Переименовано
    в ``index_builds``, и правило закреплено здесь, а не в памяти.
    """
    shared = set(CacheCounters().snapshot()) & set(RetrievalCounters().snapshot())
    assert shared == set(), f"счётчики с одинаковыми именами затрут друг друга: {shared}"


def test_the_surface_does_not_publish_its_schema(counters: CacheCounters) -> None:
    """OpenAPI выключен: описание внутренностей — тоже сведения о внутренностях."""
    with _client(ready=True, counters=counters) as client:
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/docs").status_code == 404


def test_an_unknown_path_is_a_plain_404_without_hints(counters: CacheCounters) -> None:
    """Ответ на несуществующий путь не перечисляет существующие."""
    with _client(ready=True, counters=counters) as client:
        response = client.get("/internal/whatever")
    assert response.status_code == 404
    assert COUNTERS_PATH not in response.text
    assert HEALTH_PATH not in response.text


# ---------------------------------------------------------------------------
# Подделка соединения: кэш эмбеддингов из двух запросов
# ---------------------------------------------------------------------------


class _RecordingConn:
    """Соединение-подделка: ведёт себя как кэш из двух запросов."""

    def __init__(self) -> None:
        self.table: dict[tuple[str, str, bytes], list[float]] = {}
        self.tenant: str | None = None
        self._last: list[Any] = []

    def __enter__(self) -> _RecordingConn:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: str, params: Any = None, /) -> _RecordingConn:
        normalized = " ".join(query.split())
        if normalized.startswith("select set_config"):
            self.tenant = str(params[0])
        elif normalized.startswith("select text_sha256"):
            tenant, version, digests = params
            self._last = [
                [digest, self.table[(str(tenant), version, digest)]]
                for digest in digests
                if (str(tenant), version, digest) in self.table
            ]
            return self
        elif normalized.startswith("insert into app.embed_cache"):
            tenant, version, _dim, payload = params
            for row in payload.obj:
                self.table[(str(tenant), version, bytes.fromhex(row["digest"]))] = list(row["vec"])
        self._last = []
        return self

    def fetchall(self) -> list[Any]:
        return self._last


def test_the_cache_warming_handle_is_gone_from_the_surface(counters: CacheCounters) -> None:
    """``WR-09``. Входа, принимающего чужой текст в кэш названного тенанта, нет.

    Ручка прогрева (план 02-12) принимала ``tenant_id`` и ПРОИЗВОЛЬНЫЙ список
    текстов и писала посчитанные вектора в ``app.embed_cache`` названного
    тенанта. Её собственная докстрока ставила условие снятия прямым текстом —
    «когда у воркера появится читатель корпуса (план 02-13), эту ручку надо
    будет сузить, а не оставить „на всякий случай“». Читатель приехал.

    Строка кэша при этом неизменяема (``on conflict do nothing``, ``UPDATE``
    роли не выдан): первый записавший фиксирует вектор для этого ``sha256``
    навсегда — включая записавшего неправильный.

    **Узел утверждает ОТСУТСТВИЕ, а не молчит о нём.** Удалённая ручка, о
    которой не осталось ни одного утверждения, возвращается следующим планом
    как «полезная служебная»; здесь у её возвращения есть красное.

    Путь набран ЛИТЕРАЛОМ намеренно: константы больше нет, и импортировать
    отсюда нечего — ровно это и проверяется.
    """
    with _client(ready=True, counters=counters) as client:
        response = client.post(
            "/internal/embed-cache/warm",
            json={"tenant_id": "11111111-1111-4111-8111-111111111111", "texts": ["А", "Б"]},
        )

    assert response.status_code == 404, (response.status_code, response.text[:200])
    # 404 как у любого неизвестного пути: удаление ручки не должно превращать
    # ответ в перечень оставшихся (``T-02-25-04``).
    for known in (HEALTH_PATH, COUNTERS_PATH, BUILD_PATH, RETRIEVE_PATH):
        assert known not in response.text, known

    assert not hasattr(corecrm_worker.http, "WarmRequest"), (
        "модель запроса пережила свою ручку: второй вход с произвольным текстом остался"
    )
    assert not hasattr(corecrm_worker.http, "WARM_PATH")
    assert "WarmRequest" not in corecrm_worker.http.__all__
    assert "WARM_PATH" not in corecrm_worker.http.__all__


# ---------------------------------------------------------------------------
# Store клиента: служебные ручки плана 02-13
# ---------------------------------------------------------------------------


def test_building_a_store_without_a_dsn_is_a_loud_503(counters: CacheCounters) -> None:
    """Незаданный DSN — состояние КОНФИГУРАЦИИ, названное вслух.

    Пустой store на этот случай был бы худшим из ответов: «модель не нашла» и
    «базы нет» выглядели бы одинаково.
    """
    with _client(ready=True, counters=counters) as client:
        for path, body in (
            (BUILD_PATH, {"tenant_id": "t-1", "client_id": "c-1"}),
            (RETRIEVE_PATH, {"tenant_id": "t-1", "client_id": "c-1", "question": "Когда?"}),
        ):
            response = client.post(path, json=body)
            assert response.status_code == 503, (path, response.status_code)
            assert response.json()["status"] == "no-database"


def test_the_store_handles_take_a_client_and_not_a_list_of_texts(
    counters: CacheCounters,
) -> None:
    """Ручка сборки сужена до ``client_id`` — долг, адресованный этому плану.

    Прогрев кэша (план 02-12) принимал СПИСОК ТЕКСТОВ снаружи, и его докстрока
    прямо требовала сузить это, когда появится читатель корпуса. Он появился:
    подать сюда чужой текст больше нельзя, потому что текста в запросе нет.
    """
    with _client(ready=True, counters=counters) as client:
        response = client.post(
            BUILD_PATH,
            json={"tenant_id": "t-1", "client_id": "c-1", "texts": ["чужое"]},
        )
    # Лишнее поле не принимается моделью запроса: корпус берётся из БД, и
    # второго источника у него нет.
    assert response.status_code == 503, response.status_code
    # `chain_ids` — ЦЕПОЧКА ОБЪЕДИНЕНИЙ карточки (`D-10-25`, исход 1), а не
    # второй источник текста: это по-прежнему идентификаторы, и корпус по ним
    # читается из БД. Поле объявлено ЗДЕСЬ равенством, чтобы следующее поле
    # запроса встретило этот узел, а не пустое место.
    assert set(BuildRequest.model_fields) == {"tenant_id", "client_id", "chain_ids", "rebuild"}
    assert set(RetrieveRequest.model_fields) == {
        "tenant_id",
        "client_id",
        "chain_ids",
        "rebuild",
        "question",
        "top_k",
    }
    assert BuildRequest(tenant_id="t-1", client_id="c-1").scope == ["c-1"], (
        "запрос без названной цепочки обязан читаться как одна карточка: "
        "фоновая пересборка и пересборка по событию цепочки не знают"
    )
    assert BuildRequest(tenant_id="t-1", client_id="c-1", chain_ids=["c-1", "c-2"]).scope == [
        "c-1",
        "c-2",
    ]


# ---------------------------------------------------------------------------
# Очередь к модели и prefill: служебные ручки плана 02-14
# ---------------------------------------------------------------------------


def test_the_new_handles_also_live_under_internal() -> None:
    """Ручки этого плана — на той же закрытой поверхности, что и прежние."""
    for path in (BACKGROUND_PATH, LEDGER_PATH, PREFILL_PATH):
        assert path.startswith("/internal/"), path


def test_the_queue_handles_without_a_dsn_are_a_loud_503(counters: CacheCounters) -> None:
    """Фон и prefill без базы — громкий отказ, а не пустой успех."""
    with _client(ready=True, counters=counters) as client:
        background = client.post(BACKGROUND_PATH, json={"tenant_id": "t-1", "client_ids": ["c-1"]})
        prefill = client.post(
            PREFILL_PATH,
            json={
                "tenant_id": "t-1",
                "client_id": "c-1",
                "question": "Когда?",
                "system": "промпт",
                "lead": "лид:",
            },
        )

    assert background.status_code == 503, background.status_code
    assert prefill.status_code == 503, prefill.status_code
    assert background.json()["status"] == "no-database"


def test_prefill_without_a_token_counter_refuses_instead_of_counting_words(
    counters: CacheCounters,
) -> None:
    """Нет точного счётчика — отказ, а не счёт словами.

    Прямое исполнение ``D-14``: словный счёт на русском недосчитывает в 1.7–3.2
    раза, то есть «посчитать пока словами» означало бы вернуть число, которое
    выглядит как токены и втрое меньше их. Гейт TTFT после такого ответа был бы
    зелёным ровно тогда, когда бюджет сломан.
    """
    conn = _RecordingConn()
    app = build_app(
        is_ready=lambda: True,
        open_connection=lambda: conn,
        counters=counters,
        token_count_fn=None,
    )
    with TestClient(app) as client:
        response = client.post(
            PREFILL_PATH,
            json={
                "tenant_id": "11111111-1111-4111-8111-111111111111",
                "client_id": "22222222-2222-4222-8222-222222222222",
                "question": "Когда закрываем приёмку?",
                "system": "промпт",
                "lead": "лид:",
            },
        )

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "no-token-counter"
    assert "реальных токенах" in body["detail"]


def test_the_ledger_view_shows_the_semaphore_it_actually_serves(
    counters: CacheCounters,
) -> None:
    """Журнал спрашивается У СЕМАФОРА, а не подбирается рядом.

    Поверхность, показывающая журнал одного семафора и обслуживающая другой,
    отвечала бы про чужую очередь — и выглядело бы это как работающее
    наблюдение.
    """
    ledger = SlotLedger()
    admission = Admission(ledger=ledger)
    app = build_app(is_ready=lambda: True, counters=counters, admission=admission)

    ledger.record("ask", granted_at=1.0, released_at=1.5, yields=0)

    with TestClient(app) as client:
        payload = client.get(LEDGER_PATH).json()

    assert [grant["cls"] for grant in payload["grants"]] == ["ask"]
    assert payload["busy_with"] is None


def test_the_ledger_view_carries_numbers_and_class_names_only(
    counters: CacheCounters,
) -> None:
    """Наружу уезжают числа и имя класса — ни вопроса, ни клиента, ни фрагмента.

    Тот же контракт, что у счётчиков (``T-02-12-06``). Проверяется ТИП каждого
    значения, а не список известных ключей: узел, перечисляющий ключи, зеленеет
    и тогда, когда рядом появился ключ с текстом.
    """
    ledger = SlotLedger()
    admission = Admission(ledger=ledger)
    ledger.record("index.build", granted_at=2.0, released_at=9.0, yields=3)
    app = build_app(is_ready=lambda: True, counters=counters, admission=admission)

    with TestClient(app) as client:
        payload = client.get(LEDGER_PATH).json()

    grant = payload["grants"][0]
    assert set(grant) == {"seq", "cls", "granted_ms", "held_ms", "yields"}
    assert grant["cls"] in {"ask", "index.build"}
    assert all(isinstance(grant[name], int) for name in ("seq", "granted_ms", "held_ms", "yields"))
    assert grant["held_ms"] == 7000


# ---------------------------------------------------------------------------
# Поток ответа: ручка плана 02-15
# ---------------------------------------------------------------------------


#: Минимальное тело запроса к потоку. Собрано функцией, а не константой: узлы
#: правят по одному полю, и общий изменяемый словарь протёк бы между ними.
def _sql_literals_of(module: Any) -> list[str]:
    """Строковые литералы модуля БЕЗ докстрок.

    Докстрока — это объяснение, а не обращение к таблице. Гейт, который их не
    различает, краснеет на тексте, написанном затем, чтобы его объяснить, — и
    чинят такой гейт удалением. Разделяет их ``ast``, а не эвристика по кавычкам:
    докстрока в дереве это первый ``Expr`` тела модуля, класса или функции, и
    ничем другим она не бывает.
    """
    tree = ast.parse(inspect.getsource(module))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _ask_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "tenant_id": "11111111-1111-4111-8111-111111111111",
        "client_id": "22222222-2222-4222-8222-222222222222",
        "question": "Когда закрываем приёмку?",
        "system": "промпт",
        "lead": "лид:",
    }
    body.update(overrides)
    return body


def test_the_stream_handle_lives_under_internal_like_all_the_others() -> None:
    """Единственная ручка поверхности, отдающая ТЕКСТ, — и она там же, где числа.

    Расширение контракта названо, а не спрятано: до этого плана поверхность
    отдавала только числа и идентификаторы. Границей по-прежнему служит
    недостижимость — секции ``ports`` у сервиса ``worker`` в ``compose.yaml``
    нет; префикс ``/internal/`` делает это видимым в самом пути.
    """
    assert STREAM_PATH.startswith("/internal/"), STREAM_PATH


def test_the_stream_without_a_dsn_is_a_loud_503(counters: CacheCounters) -> None:
    """Нет базы — названная причина, а не пустой поток.

    Пустой поток, закончившийся ``done``, означал бы «ответа в архиве нет» —
    то есть отказ по существу вместо отказа по конфигурации. Это ровно та
    подмена, которую ``ASK-05`` делает наблюдаемой: доля ложных отказов
    перестала бы что-либо значить.
    """
    with _client(ready=True, counters=counters) as client:
        response = client.post(STREAM_PATH, json=_ask_body())

    assert response.status_code == 503, response.status_code
    assert response.json()["status"] == "no-database"


def test_the_stream_without_a_token_counter_refuses_instead_of_counting_words(
    counters: CacheCounters,
) -> None:
    """``D-14``, ``D-40``. Доля бюджета под историю — в РЕАЛЬНЫХ токенах.

    Та же форма и та же причина, что у ручки prefill: словный счёт на русском
    недосчитывает в 1.7–3.2 раза, то есть доля, посчитанная словами, впустила бы
    втрое больше истории и во столько же раз урезала место под факты — молча.
    """
    app = build_app(
        is_ready=lambda: True,
        counters=counters,
        open_connection=lambda: nullcontext(object()),
        token_count_fn=None,
    )
    with TestClient(app) as client:
        response = client.post(STREAM_PATH, json=_ask_body())

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "no-token-counter"
    assert "реальных токенах" in body["detail"]


def test_an_absent_model_is_a_declared_state_and_not_a_five_hundred(
    counters: CacheCounters, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-55``. ``llama-server`` не задан ⇒ 503 с ИМЕНЕМ состояния.

    Пятисотка здесь означала бы «воркер сломался», и бэкенд не смог бы отличить
    её от настоящей поломки — то есть панель показала бы «что-то пошло не так»
    там, где система обязана честно сказать «ответы по истории сейчас
    недоступны, остальная CRM работает». Фаза 1 работала без модели; терять её
    из-за LLM было бы регрессом.
    """
    monkeypatch.setenv("CORECRM_LLM_URL", "")
    get_settings.cache_clear()

    app = build_app(
        is_ready=lambda: True,
        counters=counters,
        open_connection=lambda: nullcontext(object()),
        token_count_fn=lambda text: len(text.split()),
    )
    try:
        with TestClient(app) as client:
            response = client.post(STREAM_PATH, json=_ask_body())
    finally:
        get_settings.cache_clear()

    assert response.status_code == 503, response.status_code
    body = response.json()
    assert body["status"] == "no-model", body
    # Причина названа, а адрес — нет: имя переменной окружения это конфигурация
    # контура, а не его топология. Ни хоста, ни порта в ответе быть не должно.
    assert "http://" not in response.text and "8081" not in response.text


def test_the_request_carries_the_history_and_never_reads_it_itself() -> None:
    """``D-39``, ``D-44``. Историю присылает бэкенд — воркер её не читает.

    Утверждение о ФОРМЕ запроса, и оно несущее. Воркер ходит в БД под
    ``visibility_scope='tenant'`` (единственный, кому это законно) и увидел бы
    там диалоги ВСЕХ сотрудников тенанта. Прочитай он историю сам — и политика
    по автору (ревизия ``0012``) обходилась бы через сервис с более широкой
    видимостью, причём молча.

    Проверяется и обратная половина: поля есть и они принимают то, что бэкенд
    шлёт, — иначе узел утверждал бы отсутствие канала, которого просто не
    сделали.
    """
    request = AskRequest.model_validate(
        _ask_body(history=["В — Какой срок? О — Тридцатое апреля."], history_lead="РАНЕЕ:")
    )
    assert request.history == ["В — Какой срок? О — Тридцатое апреля."]
    assert request.history_lead == "РАНЕЕ:"
    assert request.max_tokens == MAX_ANSWER_TOKENS

    # У первого вопроса истории нет, и это законное состояние, а не ошибка.
    assert AskRequest.model_validate(_ask_body()).history == []

    # Сканируются ЛИТЕРАЛЫ КОДА, а не текст файла. Докстроки и комментарии
    # называют таблицы диалога по именам — они объясняют, почему воркер их не
    # читает, — и гейт, красный на собственном объяснении, сначала сужают, а
    # потом выключают (`Pitfall 5`; ровно на этом уже споткнулся план 01-07).
    named = _sql_literals_of(corecrm_worker.http)
    leaked = sorted(text for text in named if "ask_session" in text or "ask_turn" in text)
    assert not leaked, (
        f"поверхность воркера обращается к таблицам диалога: {leaked}. Политика по "
        "автору (D-44) обходилась бы через сервис, у которого видимость на весь тенант"
    )


# ---------------------------------------------------------------------------
# Числа prefill: ПОВЕДЕНИЕ чистой функции, а не выражение в теле ручки
# ---------------------------------------------------------------------------
#
# Узел ниже — единственный в файле, который проверяет ПОВЕДЕНИЕ участка ручки
# prefill, и разница с секцией структурных узлов ниже принципиальна: там читают
# ИСХОДНИК, потому что ручка целиком требует живого корпуса из Postgres, а здесь
# логика вынесена в чистую функцию уровня модуля и прогоняется на подсаженном
# входе без контура вовсе.


def test_the_prefill_numbers_are_zero_on_a_refusal_and_untouched_otherwise() -> None:
    """Отказ ⇒ нули; ответ ⇒ те же числа. Набор ключей один на обе ветви.

    **Что чинилось (``W18-W05``).** ``prefill_tokens`` зовётся ВСЕГДА, и на
    отказе получал пустой контекст при живых ``system``, ``lead`` и
    ``question`` — то есть ручка отдавала ненулевые ``total``/``system_turn``/
    ``question`` для промпта, который никогда не собирается: на отказном вопросе
    модель не зовётся вовсе (``ASK-05``, ``D-48``). Число, выданное за замер
    того, чего не было, — это тот же класс дефекта, что и порядок блоков
    упаковки, которая не собиралась (``WR-02``).

    **Почему узел поведенческий, а не структурный.** Решение о числах, написанное
    внутри тела ручки, нельзя прогнать на подсаженном входе, и его правильность
    подтверждалась бы только тем, что «на контуре всё зелено» — ровно то, чем
    канарейка порядка была до плана ``02-19``. Поэтому обнуление живёт в
    :func:`~corecrm_worker.http.prefill_numbers`, и здесь оно вызывается.

    **Утверждение 2 несущее.** Единственный числовой потребитель
    (``backend/tests/integration/test_ttft_budget.py``) читает ключи ПО ИМЕНИ и
    держит ``counted["blocks"] >= 1``; исчезновение ключа дало бы там
    ``KeyError`` вместо честного нуля, то есть починку, которая ломает
    наблюдателя. Равенство наборов утверждается, а не помнится автором.

    **Утверждение 3 снимает вакуумность.** Функция, обнуляющая ВСЕГДА, прошла бы
    первые два утверждения; на отвечаемом вопросе числа не меняются вовсе, и это
    несущее свойство замеров TTFT (``02-14``/``02-18``/``02-37``).
    """
    counted = {"system_turn": 5, "question": 2, "total": 7}

    refused = prefill_numbers(refused=True, counted=counted)
    assert set(refused.values()) == {0}, (
        f"на отказе ручка отдала {refused}: в prefill не уехало ни одного токена, "
        "модель не звалась вовсе (D-48) — ненулевое число здесь выдаёт за замер "
        "промпт, который никогда не собирался"
    )

    spoken = prefill_numbers(refused=False, counted=counted)
    assert set(refused) == set(spoken), (
        f"наборы ключей разошлись: отказ {sorted(refused)} против ответа "
        f"{sorted(spoken)}. test_ttft_budget читает ключи по имени и упал бы "
        "KeyError вместо честного нуля — то есть починка сломала бы наблюдателя"
    )

    assert spoken == counted, (
        f"на ОТВЕЧАЕМОМ вопросе числа изменились: {spoken} против {counted}. "
        "Замеры TTFT (02-14/02-18/02-37) стоят на том, что не изменились; функция, "
        "обнуляющая всегда, прошла бы оба утверждения выше"
    )

    # Возвращается НОВЫЙ словарь: мутация входа сдвинула бы и ответ ручки, и
    # замер — от порядка вызовов, а не от вопроса.
    assert counted == {"system_turn": 5, "question": 2, "total": 7}, f"вход мутирован: {counted}"
    assert refused is not counted and spoken is not counted


# ---------------------------------------------------------------------------
# Одна последовательность на весь путь (CR-01, план 02-19)
# ---------------------------------------------------------------------------
#
# Узлы этой секции читают ИСХОДНИК поверхности, а не ходят по ней запросом, и
# форма выбрана предметом, а не удобством: ручки ``prefill`` и ``ask/stream``
# требуют живого корпуса из Postgres (``_assemble`` читает ``content_span``,
# ``app.index_state`` и ``app.embed_cache``), а поддельное соединение,
# отвечающее на все шесть запросов сборки, было бы второй реализацией БД —
# то есть узел проверял бы подделку. Живой прогон ручек — предмет узлов контура
# (``backend/tests/integration/test_ttft_budget.py``, ``test_ask_stream.py``).
#
# Здесь проверяется то, что от контура не зависит и что чинил этот план:
# ОТКУДА поверхность берёт адреса ссылок и бюджет упаковки.


def _http_tree() -> ast.Module:
    return ast.parse(inspect.getsource(corecrm_worker.http))


def _prefill_payload() -> dict[str, str]:
    """Словарь ответа ручки prefill: ключ → выражение-значение, как в коде."""
    for node in ast.walk(_http_tree()):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            keys = [key.value for key in node.value.keys if isinstance(key, ast.Constant)]
            if "blocks" in keys:
                return {
                    key.value: ast.unparse(value)
                    for key, value in zip(node.value.keys, node.value.values, strict=True)
                    if isinstance(key, ast.Constant)
                }
    raise AssertionError("в поверхности не нашлось ответа с числом блоков — узел ослеп")


def test_prefill_returns_the_order_of_the_blocks_and_not_only_their_number() -> None:
    """``refs`` уезжают рядом с ``blocks`` и читают ОДНУ карту (кандидат Д).

    Прежняя канарейка эвала сверяла ЧИСЛО блоков ручки с длиной списка
    источников — и оставалась зелёной при любой перестановке (замер: порядок
    совпал на 2 якорях из 12). Порядок обязан быть наблюдаемым СНАРУЖИ, иначе
    узел, который его утверждает, остаётся утверждением без наблюдения.

    Проверяется происхождение обоих ключей: они читают один и тот же
    ``prepared``. Ключ ``refs``, собранный из другой выборки, — это ровно тот
    дефект, который план 02-19 чинил, и он выглядел бы в ответе так же исправно.

    **Было → стало (``WR-02``, план 02-32).** Прежние ожидания читались
    ``numbered.blocks`` и ``list(numbered.refs)`` — то есть карту прямой упаковки
    МИМО вета отказа. Ручка перешла на общую подготовку
    (``retrieve_for_answer``), и оба ключа теперь читают ``prepared``: ``refs``
    берётся свойством :attr:`~corecrm_worker.generate.AnswerContext.refs`,
    которое на отказе пусто ПО ПОСТРОЕНИЮ, а ``blocks`` на отказе ноль. Смысл
    утверждения не изменился ни на слово: оба ключа обязаны читать ОДНУ карту.
    Третий ключ ``refused`` ДОБАВЛЕН, а не заменил прежние, — аддитивность здесь
    и проверяется.
    """
    payload = _prefill_payload()

    assert payload["blocks"] == "0 if prepared.numbered is None else prepared.numbered.blocks"
    assert payload["refs"] == "list(prepared.refs)", (
        f"порядок блоков собирается выражением {payload.get('refs')!r}, а не картой "
        "промпта: список ref_id из второго обращения к store — это второй ответ на "
        "вопрос «куда ведёт [2]»"
    )
    assert payload["refused"] == "prepared.refused", (
        f"отказ отдаётся выражением {payload.get('refused')!r}: без отдельного "
        "признака «вето сработало» и «корпус пуст» на этой ручке неразличимы"
    )


def test_the_prefill_handle_takes_the_same_dialogue_window_as_the_stream() -> None:
    """Окно диалога объявлено на ``PrefillRequest``, а не на подклассе.

    Без окна ручка отвечала бы числом МЕНЬШЕ настоящего prefill, а весь её смысл
    в том, что число настоящее (``D-14``, ``D-23``). Поля стоят на том классе,
    который их объявляет, вместе с обоснованием (``D-39``/``D-41``/``D-44``/
    ``PLAT-05``) — иначе появилась бы четвёртая докстрока, расходящаяся с кодом,
    тем же диффом, который чинит первые три.

    ``AskRequest`` своих копий полей не держит: своё у него одно — потолок
    ответа (``D-54``).
    """
    assert {"history", "history_lead"} <= set(PrefillRequest.model_fields)
    assert set(AskRequest.model_fields) - set(PrefillRequest.model_fields) == {"max_tokens"}

    request = PrefillRequest.model_validate(
        _ask_body(history=["В — Когда?"], history_lead="РАНЕЕ:")
    )
    assert request.history == ["В — Когда?"]
    assert request.history_lead == "РАНЕЕ:"
    # Пустое окно — законное состояние первого вопроса, а не ошибка.
    assert PrefillRequest.model_validate(_ask_body()).history == []


def test_both_paths_pack_under_one_budget_expression() -> None:
    """Бюджет рюкзака — ОДНО выражение на обе ручки, и оно живёт в ``generate``.

    Пока их было два (вычитание доли истории на пути ответа против умолчания на
    ручке prefill), при непустом окне диалога ручка отдавала бы порядок блоков
    ДРУГОЙ упаковки. Узел утверждает свойство «по построению»: ни одно место
    поверхности не считает бюджет само.
    """
    budgets = sorted(
        {
            ast.unparse(keyword.value)
            for node in ast.walk(_http_tree())
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "budget_tokens"
        }
    )

    assert budgets == ["context_budget(fitted.tokens)"], (
        f"бюджет упаковки считается выражениями {budgets}: два выражения — это две "
        "упаковки, и сверять их порядок между собой было бы нечестно"
    )


#: Имя вызова, который упаковывает контекст. Держится константой, потому что его
#: ищут ДВА места (сторож пакета и проба срывом на придуманных источниках), а два
#: литерала разошлись бы молча — и разойдись они, сторож остался бы зелёным.
PACKING_CALL: Final = "pack_for_question"

#: ЕДИНСТВЕННЫЙ модуль пакета, где прямой вызов :data:`PACKING_CALL` законен: он
#: и есть внутренность ``retrieve_for_answer``, то есть той функции, которая вето
#: и накладывает. Исключение объявлено ИМЕНЕМ, а не литералом внутри условия:
#: молчаливое исключение выглядит на прогоне ровно так же, как его отсутствие.
PACKING_IS_INTERNAL_TO: Final = "generate.py"

#: Чем пакету позволено задавать вето отказа. Два выражения, и второе не
#: послабление: ``dense_floor`` — это ПРОБРОС собственного аргумента
#: ``retrieve_for_answer`` внутрь ``retrieve_fragments``, а аргумент объявлен БЕЗ
#: умолчания (утверждается ниже в том же узле), поэтому пронести через него
#: значение молча нельзя. Любой третий вариант — включая литерал порога по месту —
#: роняет сторожа в ЛЮБОМ модуле пакета, ``generate.py`` в том числе: из обхода
#: порогов не исключён никто.
VETO_FLOOR_EXPRESSIONS: Final = ["DENSE_ABSTAIN_FLOOR", "dense_floor"]


def _package_sources() -> dict[str, str]:
    """Исходники ВСЕХ модулей пакета: имя файла → текст.

    Файлы читаются ИЗ ДЕРЕВА маской ``*.py``, а не через ``inspect.getsource``
    каждого импортированного модуля: часть модулей может быть не импортирована в
    момент прогона, и обход оказался бы неполным ровно там, где появился новый
    модуль, — то есть в единственном интересном случае. Перечень имён внутри
    теста был бы тем же дефектом в другой форме: он разошёлся бы с деревом молча.
    """
    package_dir = Path(corecrm_worker.__file__).parent
    return {
        path.name: path.read_text(encoding="utf-8") for path in sorted(package_dir.glob("*.py"))
    }


def veto_floors(sources: Mapping[str, str]) -> list[str]:
    """Какими выражениями пакет задаёт ``dense_floor``. Без дублей, отсортировано."""
    return sorted(
        {
            ast.unparse(keyword.value)
            for text in sources.values()
            for node in ast.walk(ast.parse(text))
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "dense_floor"
        }
    )


def unvetoed_packing(sources: Mapping[str, str]) -> list[str]:
    """Где в пакете контекст упаковывается МИМО вета отказа. Пусто — нигде.

    **Функция, а не выражение внутри ``assert``, и это форма, а не вкус.**
    Логику, написанную внутри утверждения, нельзя прогнать на подсаженном
    дефекте, а сторож, чьё сравнение никогда не прогоняли, ровно тем и оказался:
    он сужал поиск до ``isinstance(node.func, ast.Name)`` и вызова
    ``generate.pack_for_question(...)`` не видел ВОВСЕ (``W18-W09``).

    Сверяется ОКОНЧАНИЕ ``ast.unparse(node.func)``, а не вид узла: ``ast.Name`` и
    ``ast.Attribute`` — две записи одного вызова, и различать их сторожу нечем.
    Точка перед именем в проверке окончания стоит намеренно: без неё в улов попал
    бы любой ``…unpack_for_question``, то есть сторож начал бы краснеть на чужом
    имени.

    Строка отказа называет МОДУЛЬ и номер строки: человек, получивший красное на
    пакете из десятка файлов, обязан знать, где смотреть, а не искать заново.
    """
    found: list[str] = []
    for module, text in sorted(sources.items()):
        if module == PACKING_IS_INTERNAL_TO:
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            rendered = ast.unparse(node.func)
            if rendered == PACKING_CALL or rendered.endswith(f".{PACKING_CALL}"):
                found.append(
                    f"в модуле {module}, строка {node.lineno}, остался вызов мимо вета ({rendered})"
                )
    return found


def test_both_paths_veto_a_refusal_by_one_expression() -> None:
    """Вето отказа — ОДНО выражение на весь ПАКЕТ, и упаковки мимо него не осталось.

    Структурный близнец соседнего узла про бюджет, и по той же причине: два
    выражения вета — это два вета, и сверять их между собой было бы нечестно.
    Порог живёт в реестре ``numbers.py`` в одном экземпляре
    (``DENSE_ABSTAIN_FLOOR``), а ``retrieve_for_answer`` объявляет ``dense_floor``
    аргументом БЕЗ умолчания — забыть его нельзя, подменить литералом можно, и
    ровно это здесь красное.

    **Обход идёт по ПАКЕТУ, а не по одному файлу (``W18-W09``).** Прежняя
    редакция строила дерево из ``inspect.getsource(corecrm_worker.http)`` и ловила
    только ``ast.Name``. Оба сужения были невидимы: второй обработчик,
    появившийся в любом другом файле поверхности, мог упаковать контекст мимо
    вета ``ASK-05``, а вызов ``generate.pack_for_question(...)`` не попадал в улов
    даже в самом ``http.py``. Заголовок узла при этом обещал, что упаковки мимо
    вета «не осталось» — шире, чем узел проверял.

    **Второе утверждение несущее (``WR-02``).** До плана 02-32 ручка
    ``/internal/ask/prefill`` звала ``pack_for_question`` напрямую, минуя вето: на
    ОТКАЗНОМ вопросе она отдавала порядок блоков упаковки, которая никогда не
    собиралась, а её докстрока при этом объявляла порядок наблюдаемым снаружи.
    ``pack_for_question`` зовётся ТОЛЬКО внутри ``retrieve_for_answer``, поэтому
    прямых её вызовов в пакете, кроме :data:`PACKING_IS_INTERNAL_TO`, быть не
    должно вовсе.

    **Что этот узел НЕ доказывает.** Он структурный: живого отказного вопроса
    через ручку он не гоняет. Живая проба («отказный вопрос → ``refused: true``
    при пустом ``refs``») адресована плану ``02-37`` — контур там уже поднят.
    Секция объявляет это разделение дословно выше: живой прогон ручек — предмет
    узлов контура. Сама логика обхода прогоняется на придуманных источниках в
    ``test_the_unvetoed_packing_sweep_catches_a_call_through_an_attribute``.
    """
    sources = _package_sources()

    assert PACKING_IS_INTERNAL_TO in sources, (
        f"в обходе пакета нет даже {PACKING_IS_INTERNAL_TO} — обход слеп, и такое "
        f"пустое место означает сломанный узел, а не соблюдённое свойство: {sorted(sources)}"
    )

    floors = veto_floors(sources)

    assert floors, (
        "в пакете не нашлось НИ ОДНОГО вызова с dense_floor — обход слеп, и пустое "
        "множество здесь означает сломанный узел, а не соблюдённое свойство"
    )
    assert floors == VETO_FLOOR_EXPRESSIONS, (
        f"вето отказа задаётся выражениями {floors}: лишнее выражение — это второе "
        "вето, и продукт теряет право сказать «не знаю» там, где забыли первое "
        "(ASK-05, D-24)"
    )

    # Проброс ``dense_floor`` законен ровно потому, что пронести через него
    # значение молча нельзя: у аргумента нет умолчания. Утверждается здесь, а не
    # подразумевается разрешающей константой выше.
    default = inspect.signature(retrieve_for_answer).parameters["dense_floor"].default
    assert default is inspect.Parameter.empty, (
        f"у dense_floor появилось умолчание ({default!r}): тогда проброс того же имени "
        "в VETO_FLOOR_EXPRESSIONS перестаёт быть прозрачным, и отказ исчезал бы молча "
        "у того, кто забыл аргумент"
    )

    unvetoed = unvetoed_packing(sources)

    assert unvetoed == [], (
        "в пакете остался вызов упаковки мимо вета:\n  "
        + "\n  ".join(unvetoed)
        + "\nупаковка мимо вета отдаёт наружу порядок блоков промпта, который на "
        "отказном вопросе никогда не собирался"
    )


def test_the_unvetoed_packing_sweep_catches_a_call_through_an_attribute() -> None:
    """**Проба срывом сторожа вета.** Придуманные источники, четыре половины.

    Сторож переписан (``W18-W09``), и «зелено на реальном пакете» его правку не
    доказывает: бесветовой упаковки в дереве нет ни до, ни после, и сломанный
    обход выглядел бы точно так же. Поэтому логика вынесена в
    :func:`unvetoed_packing` и прогоняется здесь на входе, где дефект ПОДСАЖЕН.

    Половина 1 — тот самый случай, которого прежний сторож не видел вовсе: вызов
    через атрибут (``ast.Attribute``). Половина 2 — прежнее свойство не потеряно.
    Половина 3 — именованное исключение работает. Половина 4 — на наборе без
    вызовов улов пуст, и это НЕ означает «обход сломан»: от слепого обхода
    реальный пакет защищён отдельным утверждением соседнего узла.
    """
    through_attribute = unvetoed_packing(
        {"second_surface.py": "import x\nnumbered = generate.pack_for_question(store, q)\n"}
    )
    assert through_attribute, (
        "вызов через атрибут не признан упаковкой мимо вета: ровно это сужение до "
        "ast.Name и было дефектом W18-W09 — сторож не видел его даже в http.py"
    )
    assert "second_surface.py" in through_attribute[0], through_attribute
    assert "строка 2" in through_attribute[0], (
        f"строка отказа не называет номер строки: {through_attribute}. Человек, "
        "получивший красное на пакете из десятка файлов, обязан знать, где смотреть"
    )

    bare_name = unvetoed_packing({"second_surface.py": "numbered = pack_for_question(store, q)\n"})
    assert bare_name, (
        "голый вызов по имени перестал ловиться — прежнее свойство сторожа потеряно "
        "правкой, которая должна была его только расширить"
    )

    legal = unvetoed_packing({PACKING_IS_INTERNAL_TO: "numbered = pack_for_question(store, q)\n"})
    assert legal == [], (
        f"вызов внутри {PACKING_IS_INTERNAL_TO} объявлен нарушением: там он и есть "
        "внутренность retrieve_for_answer, то есть той функции, которая вето накладывает"
    )

    assert unvetoed_packing({"quiet.py": "value = 1\nother = helper(value)\n"}) == [], (
        "сторож краснеет на модуле без единой упаковки — тогда «ловит» неотличимо от "
        "«краснеет на всём подряд»"
    )


def test_the_sources_event_stays_above_the_refusal_branch() -> None:
    """Отказ шлёт ``sources`` с пустым ``refs`` ПЕРЕД ``done{refused: true}``.

    Контракт потока объявлен в ``02-UI-SPEC`` § состояние 6: панель рисует
    границы поиска («искали в переписке и заметках: N событий»), а «ближайшее,
    что нашлось» в этом состоянии не показывает вовсе — показывать нечего, вето
    возвращает пустой список. Событие ``sources`` при этом обязано прийти: без
    него панель не отличит отказ от потока, у которого источники ещё не
    приехали.

    Перенести событие ниже проверки ``numbered is None`` — правка на одну
    строку, которая выглядит уборкой («зачем слать пустое?») и молча ломает
    объявленный контракт. Узел держит порядок в исходнике, потому что порядок
    выдачи событий здесь и есть предмет.
    """
    source = inspect.getsource(corecrm_worker.http)

    sources_at = source.index('"event": "sources"')
    refusal_at = source.index("if numbered is None:")
    done_at = source.index('"event": "done", "refused": True')

    assert sources_at < refusal_at < done_at, (
        "событие sources уехало ниже проверки отказа: при отказе поток пошлёт "
        "done без источников, и панель покажет состояние, которого нет в контракте"
    )


def test_the_surface_has_no_second_list_of_addresses_left() -> None:
    """Ключа ``hits`` в подготовке потока больше нет вовсе.

    Оставить его «на всякий случай» значило бы оставить второй ответ на вопрос
    «куда ведёт ``[2]``» — и через фазу он снова оказался бы адресом ссылки:
    именно так этот дефект и появился. Ручка ``/internal/store/retrieve`` свои
    ``hits`` сохраняет — у неё другой предмет, retrieval-метрики (``D-25``), и
    её порядок наружу как адрес не уезжает.
    """
    source = inspect.getsource(corecrm_worker.http)

    assert 'meta["hits"]' not in source
    assert source.count('"hits"') == 1, (
        "в поверхности больше одного списка hits: единственный законный — ответ "
        "ручки /internal/store/retrieve"
    )


def test_the_answer_ceiling_comes_from_the_registry_and_not_from_the_caller() -> None:
    """``D-54``. Потолок ответа — из реестра, умолчанием запроса.

    Вызывающий вправе снизить его (эвал фазы 02-18 гоняет короткие ответы), но
    не обязан знать число: потолок стоит рядом с бюджетом контекста, а не
    задаётся по месту вызова.
    """
    assert AskRequest.model_validate(_ask_body()).max_tokens == MAX_ANSWER_TOKENS
    assert AskRequest.model_validate(_ask_body(max_tokens=32)).max_tokens == 32


# ---------------------------------------------------------------------------
# Расшифровка записи звонка: слот последнего класса, поток, отдача на сегменте
# (план 09-05, ``CHAN-09``, критерий 4 фазы)
# ---------------------------------------------------------------------------

TENANT: Final = "7e000000-0000-4000-8000-00000000007e"


@dataclass(frozen=True, slots=True)
class _FakeSegmentResult:
    """То, что отдаёт цепочка ``onnx_asr``: смещения токенов ВНУТРИ сегмента."""

    start: float
    end: float
    text: str
    tokens: tuple[str, ...]
    timestamps: tuple[float, ...]


class _FakeChain:
    """Цепочка распознавания, чей счёт СТОИТ процессорного времени.

    ``time.sleep`` здесь не «подделанная задержка», а самая точная модель того,
    чем занят ``onnxruntime.run``: блокирующий вызов, отпускающий GIL и НЕ
    отдающий управление циклу событий. Узел, построенный на ``asyncio.sleep``,
    мерил бы ровно противоположное — работу, которая цикл отпускает сама.
    """

    def __init__(
        self,
        segments: Sequence[_FakeSegmentResult],
        *,
        cost: float = 0.0,
        raises: Exception | None = None,
    ) -> None:
        self._segments = tuple(segments)
        self._cost = cost
        self._raises = raises

        #: Сколько сегментов уже досчитано. Наблюдаемое узлов про вытеснение:
        #: «вопрос получил слот после первого сегмента» и «после последнего» —
        #: разные утверждения, и различить их можно только этим числом.
        self.pulled = 0

    def recognize(self, path: str) -> Iterator[_FakeSegmentResult]:
        if self._raises is not None:
            raise self._raises
        for segment in self._segments:
            if self._cost:
                time.sleep(self._cost)
            self.pulled += 1
            yield segment


def _fake_recogniser(
    segments: Sequence[_FakeSegmentResult],
    *,
    cost: float = 0.0,
    raises: Exception | None = None,
) -> tuple[Recogniser, _FakeChain]:
    chain = _FakeChain(segments, cost=cost, raises=raises)
    return Recogniser(model=chain, session_options=None, models_dir=Path(".")), chain


def _segments(count: int) -> list[_FakeSegmentResult]:
    return [
        _FakeSegmentResult(
            start=float(index) * 5.0,
            end=float(index) * 5.0 + 3.0,
            text=f"реплика {index}",
            tokens=("ре", "пли", "ка"),
            timestamps=(0.0, 0.4, 0.8),
        )
        for index in range(count)
    ]


def _place_recording(root: Path, data: bytes = b"RIFF....WAVEfmt ") -> str:
    """Положить байты по ПРОДУКТОВОМУ адресу и вернуть их хэш.

    Адрес считает :func:`~corecrm_worker.parse.relative_path` — тот же, которым
    адресуется документ: запись звонка лежит в том же хранилище и адресуется
    содержимым (команда ``call.attach_recording`` кладёт её туда же). Фикстура,
    повторившая раскладку своими строками, осталась бы зелёной на разъехавшейся
    раскладке.
    """
    content_hash = hashlib.sha256(data).hexdigest()
    target = root / relative_path(TENANT, content_hash)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return content_hash


def _stt_client(
    root: Path,
    recogniser: Recogniser,
    *,
    admission: Admission | None = None,
) -> TestClient:
    return TestClient(
        build_app(
            is_ready=lambda: True,
            document_root=lambda: root,
            admission=admission,
            recogniser=lambda: recogniser,
        )
    )


def _body(content_hash: str, side: str = "client") -> dict[str, Any]:
    return {"tenant_id": TENANT, "tracks": [{"content_hash": content_hash, "side": side}]}


def test_the_recognition_handle_lives_under_internal_like_all_the_others() -> None:
    """Восьмая ручка поверхности — под тем же префиксом, что семь предыдущих."""
    assert STT_PATH.startswith("/internal/"), STT_PATH


def test_the_surface_hands_back_replies_the_signature_and_the_segment_count(
    tmp_path: Path,
) -> None:
    """Форма ответа: реплики с АБСОЛЮТНЫМИ адресами токенов, подпись, числа.

    ``segments_count`` и ``held_ms`` здесь не украшение: без них узел критерия 4
    не отличит «фон отдал слот» от «фон просто быстро кончился».
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser(_segments(3))

    with _stt_client(root, recogniser) as client:
        response = client.post(STT_PATH, json=_body(content_hash, side="internal"))

    assert response.status_code == 200, response.text[:400]
    payload = response.json()

    assert payload["segments_count"] == 3, payload
    assert payload["yields"] == 0, "отдавать слот было некому — отдача обязана быть нулём"
    assert isinstance(payload["held_ms"], int) and payload["held_ms"] >= 0, payload

    assert len(payload["transcripts"]) == 1, payload
    transcript = payload["transcripts"][0]
    assert transcript["side"] == "internal", "объявленная сторона не доехала до ответа"
    assert transcript["model_version"].startswith(STT_MODEL_NAME), transcript["model_version"]
    assert transcript["model"]["model"] == STT_MODEL_NAME, transcript["model"]

    replies = transcript["replies"]
    assert len(replies) == 3, replies
    second = replies[1]
    assert second["side"] == "internal"
    assert second["ts_from"] == 5.0 and second["ts_to"] == 8.0, second
    # Адрес токена — АБСОЛЮТНЫЙ: начало сегмента плюс смещение внутри него.
    assert [token["at"] for token in second["tokens"]] == [5.0, 5.4, 5.8], second["tokens"]


def test_no_field_of_the_recognition_answer_marks_a_fragment_as_doubtful(
    tmp_path: Path,
) -> None:
    """Пометки достоверности в ответе НЕТ ни под каким именем.

    План 09-05 писался ДО того, как владелец закрыл развилку ``D-09-08``: его
    ``<behavior>`` требует булево ``unreliable`` в ответе. Требование СНЯТО
    2026-09-20 по двум замерам (разделимость 0.5018 / 0.5861 / 0.5495 при
    требовании 0.90), конвейер признака не производит вовсе, а колонки сняты
    ревизией ``0033``. Поле, заведённое и всегда ложное, читалось бы как
    «проверено и надёжно» — то есть утверждало бы ровно то, чего замер не
    доказал.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser(_segments(2))

    with _stt_client(root, recogniser) as client:
        response = client.post(STT_PATH, json=_body(content_hash))

    assert response.status_code == 200, response.text[:400]
    text = response.text.lower()
    for mark in ("unreliable", "reliability", "doubtful", "confidence"):
        assert mark not in text, f"в ответе расшифровки появилась пометка {mark!r}"


def test_a_recording_that_is_not_in_the_store_is_refused_by_its_own_name(
    tmp_path: Path,
) -> None:
    """Байтов нет — отказ НАЗЫВАЕТ себя, а не отдаёт пустую расшифровку.

    Пустой транскрипт здесь запрещён прямо: он неотличим от тишины, а тишина у
    этой модели даёт ровно ноль символов (измерено ``09-03``).
    """
    root = tmp_path / "documents"
    root.mkdir()
    absent = hashlib.sha256(b"never stored").hexdigest()
    recogniser, _ = _fake_recogniser(_segments(1))

    with _stt_client(root, recogniser) as client:
        response = client.post(STT_PATH, json=_body(absent))

    assert response.status_code == 404, response.text[:300]
    assert response.json()["status"] == RecordingBytesMissing.status


def test_a_format_the_reader_cannot_open_is_refused_with_its_format_code(
    tmp_path: Path,
) -> None:
    """``wave.Error`` превращается в НАЗВАННЫЙ отказ с кодом формата.

    Измерено ``09-02``: A-law даёт ``unknown format: 6``, µ-law — ``7``,
    GSM — ``49``. Код едет отдельным полем, а не прозой: число в прозе нельзя ни
    сверить узлом, ни найти в журнале.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser([], raises=wave.Error("unknown format: 6"))

    with _stt_client(root, recogniser) as client:
        response = client.post(STT_PATH, json=_body(content_hash))

    assert response.status_code == 415, response.text[:300]
    payload = response.json()
    assert payload["status"] == RecordingUnreadable.status
    assert payload["format_code"] == 6, payload


def test_absent_weights_are_a_declared_state_and_not_a_five_hundred(
    tmp_path: Path,
) -> None:
    """Весов в контуре нет — 503 с машинным именем, а не пятисотка.

    Веса кладутся в контур ЗАРАНЕЕ и никогда не скачиваются при старте: пакет на
    отсутствующем каталоге создал бы его и утянул 851 МиБ из сети, которая в
    интернет не ходит.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)

    def _no_weights() -> Recogniser:
        raise WeightsNotInContour("каталогов весов нет: /models/gigaam-v3-onnx")

    app = build_app(
        is_ready=lambda: True,
        document_root=lambda: root,
        recogniser=_no_weights,
    )
    with TestClient(app) as client:
        response = client.post(STT_PATH, json=_body(content_hash))

    assert response.status_code == 503, response.text[:300]
    assert response.json()["status"] == WeightsNotInContour.status


def test_the_three_refusals_of_recognition_do_not_share_a_name() -> None:
    """Три причины — три машинных имени и три кода.

    Одно общее имя лечило бы три разных отказа одним способом: веса кладут в
    контур, файл ищут в хранилище, формат перекодируют у источника.
    """
    named = {
        RecordingBytesMissing.status: RecordingBytesMissing.http_status,
        RecordingUnreadable.status: RecordingUnreadable.http_status,
        WeightsNotInContour.status: WeightsNotInContour.http_status,
    }
    assert len(named) == 3, named
    assert len(set(named.values())) == 3, named


def test_a_content_hash_that_is_not_sixty_four_hex_never_reaches_the_store() -> None:
    """``T-09-05-03``. Форма адреса проверяется ДО всякой файловой операции.

    Путь вычисляется из ``content_hash`` и только из него: принять путь значило
    бы отдать вызывающему чтение произвольного файла контура. Имя файла, как его
    назвала АТС, путём не становится вовсе — в схеме оно метаданное показа
    (``call.attach_recording.filename``).
    """
    recogniser, _ = _fake_recogniser(_segments(1))

    def _tripwire() -> Path:
        raise AssertionError("хранилище тронуто — отказ по форме хэша опоздал")

    app = build_app(
        is_ready=lambda: True,
        document_root=_tripwire,
        recogniser=lambda: recogniser,
    )
    with TestClient(app) as client:
        for bad in ("../../etc/passwd", "zz" * 32, "abc", ""):
            response = client.post(STT_PATH, json=_body(bad))
            assert response.status_code == 422, (bad, response.status_code)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "../x",
        "../../etc",
        TENANT.upper(),
        TENANT.replace("-", ""),
        "{" + TENANT + "}",
        "urn:uuid:" + TENANT,
        TENANT + "/..",
    ],
)
def test_a_tenant_that_is_not_a_canonical_uuid_never_reaches_the_store(bad: str) -> None:
    """``T-12.1-07-01``. Форма тенанта проверяется ДО всякой файловой операции.

    Тенант — первая ступень пути байтов (план ``12.1-07``, ``D-09-20``), и он
    приходит из-за границы процесса строкой. Ответ — существующая форма отказа
    валидации ручки (422), без пути хранилища в тексте; хранилище — ловушка,
    которая падает при обращении.
    """
    recogniser, _ = _fake_recogniser(_segments(1))

    def _tripwire() -> Path:
        raise AssertionError("хранилище тронуто — отказ по форме тенанта опоздал")

    app = build_app(
        is_ready=lambda: True,
        document_root=_tripwire,
        recogniser=lambda: recogniser,
    )
    content_hash = hashlib.sha256(b"RIFF....WAVEfmt ").hexdigest()
    with TestClient(app) as client:
        response = client.post(
            STT_PATH,
            json={"tenant_id": bad, "tracks": [{"content_hash": content_hash, "side": "client"}]},
        )
    assert response.status_code == 422, (bad, response.status_code)
    assert "documents" not in response.text, response.text


def test_a_recording_of_another_tenant_is_not_found_by_this_tenant(tmp_path: Path) -> None:
    """Запись, лежащая под чужим тенантом, этому тенанту не находится — 404.

    Тенанты разделены в самом хранилище (``D-09-20``): воркер, собравший путь без
    тенанта, расшифровал бы запись соседа.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser(_segments(1))
    neighbour = "7f000000-0000-4000-8000-00000000007f"

    with _stt_client(root, recogniser) as client:
        response = client.post(
            STT_PATH,
            json={
                "tenant_id": neighbour,
                "tracks": [{"content_hash": content_hash, "side": "client"}],
            },
        )
    assert response.status_code == 404, response.text
    assert response.json()["status"] == RecordingBytesMissing.status


def test_recognition_takes_the_slot_of_the_last_class(tmp_path: Path) -> None:
    """Расшифровка встаёт в очередь, и очередь ставит её ПОСЛЕДНЕЙ.

    Утверждается СВОЙСТВО (место в кортеже), а не литерал имени: равенство с
    именем класса осталось бы зелёным в день, когда класс переставят.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser(_segments(2))
    ledger = SlotLedger()
    queue = Admission(ledger=ledger)

    with _stt_client(root, recogniser, admission=queue) as client:
        response = client.post(STT_PATH, json=_body(content_hash))

    assert response.status_code == 200, response.text[:300]
    assert [grant["cls"] for grant in ledger.snapshot()] == [STT]
    assert queue.busy_with is None, "слот не отдан после расшифровки"
    assert queue.classes[-1] == STT, (
        f"класс расшифровки перестал быть последним: {queue.classes}. Работа на "
        f"сто секунд, поставленная выше сборки индекса, задержала бы её на всю "
        f"свою длину"
    )


def test_the_question_gets_the_slot_after_the_first_segment_and_not_after_the_last(
    tmp_path: Path,
) -> None:
    """``T-09-05-01``. Вытеснение стоит ОДИН сегмент, а не весь звонок.

    Наблюдаемое — число досчитанных сегментов В МОМЕНТ, когда вопрос получил
    слот. Это и есть задержка вытеснения: файл — это минуты, сегмент — до
    ``STT_VAD_MAX_SPEECH_SECONDS``. Узел, утверждающий только «вопрос получил
    слот», был бы зелен и у расшифровки, отдающей слот на границе ФАЙЛА.

    **Проба срывом первая:** снять ``await slot.yield_if_asked()`` из цикла
    сегментов — узел обязан покраснеть.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, chain = _fake_recogniser(_segments(6), cost=0.05)
    queue = Admission(ledger=SlotLedger())
    at_acquisition: dict[str, int] = {}

    async def scenario() -> None:
        app = build_app(
            is_ready=lambda: True,
            document_root=lambda: root,
            admission=queue,
            recogniser=lambda: recogniser,
        )

        async def ask() -> None:
            # Пауза про ПОРЯДОК ПРИХОДА, а не про длительность: вопрос, пришедший
            # раньше расшифровки, проверял бы совсем другое утверждение.
            await asyncio.sleep(0.01)
            async with queue.slot(ASK):
                at_acquisition["segments"] = chain.pulled

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:
            waiting = asyncio.create_task(ask())
            response = await client.post(STT_PATH, json=_body(content_hash))
            await waiting
        assert response.status_code == 200, response.text[:300]
        assert response.json()["yields"] >= 1, response.json()

    asyncio.run(scenario())

    assert at_acquisition["segments"] == 1, (
        f"вопрос получил слот, когда было досчитано {at_acquisition['segments']} "
        f"сегментов из 6: слот отдаётся не на КАЖДОЙ границе сегмента. Задержка "
        f"вытеснения равна длине сегмента, делённой на RTFx, — и именно поэтому "
        f"потолок сегмента выведен замером, а не оставлен умолчанием пакета"
    )


def test_the_event_loop_stays_free_while_a_segment_is_recognised(tmp_path: Path) -> None:
    """``T-09-05-02``. Счёт уходит В ПОТОК, и цикл событий остаётся живым.

    **Это единственное наблюдаемое, различающее ``to_thread`` и прямой вызов**, и
    узнано это пробой, а не выведено из плана. Утверждение по ЖУРНАЛУ («у выдачи
    ``stt`` вырос ``yields``») на снятие ``to_thread`` НЕ КРАСНЕЕТ: первая строка
    :meth:`SlotHandle.yield_if_asked` — ``await asyncio.sleep(0)``, и она сама по
    себе есть точка планирования. Вопрос успевает встать в очередь и без потока,
    просто ценой одной итерации цикла на сегмент вместо свободного цикла.

    Различает их СВОБОДА ЦИКЛА, и различает на три порядка: с потоком фоновый
    тик успевает тысячи раз за время одного сегмента, без потока — ровно один
    раз на границу. Множитель в утверждении взят стократным намеренно: случайно
    его не достигнуть и при работающем потоке не не достигнуть.

    **Проба срывом вторая, и она важнее первой:** заменить
    ``await asyncio.to_thread(...)`` прямым вызовом — узел обязан покраснеть.
    """
    root = tmp_path / "documents"
    root.mkdir()
    content_hash = _place_recording(root)
    recogniser, _ = _fake_recogniser(_segments(4), cost=0.05)
    ticks = {"count": 0}

    async def scenario() -> None:
        app = build_app(
            is_ready=lambda: True,
            document_root=lambda: root,
            recogniser=lambda: recogniser,
        )

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(0)
                ticks["count"] += 1

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:
            pulse = asyncio.create_task(heartbeat())
            response = await client.post(STT_PATH, json=_body(content_hash))
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
        assert response.status_code == 200, response.text[:300]
        assert response.json()["segments_count"] == 4

    asyncio.run(scenario())

    assert ticks["count"] > 100 * 4, (
        f"цикл событий тикнул {ticks['count']} раз за 4 сегмента — это порядок "
        f"«одна итерация на границу», то есть счёт идёт В ЦИКЛЕ, а не в потоке. "
        f"Без точки планирования внутри сегмента приоритет выглядит работающим на "
        f"любом узле, где фон чего-нибудь ждёт, и не работает у того единственного "
        f"фона, который занимает процессор"
    )


def test_the_recognition_loop_asks_the_queue_at_every_segment_and_counts_in_a_thread() -> None:
    """Обе несущие детали цикла стоят В ИСХОДНИКЕ ручки, и обе легко потерять.

    Узел исходника, а не поведения, и это НЕ дубль двух соседних: те утверждают
    СЛЕДСТВИЯ (вопрос получил слот после первого сегмента; цикл остался живым), а
    здесь утверждается, что следствия получены объявленным способом. Он говорит,
    ЧТО именно чинить, когда покраснеют те двое.
    """
    source = inspect.getsource(corecrm_worker.http)
    at = source.index("async def transcribe(")
    tail = source[at:]
    end = tail.find("\n    @app.")
    body = tail if end < 0 else tail[:end]

    assert "slot.yield_if_asked()" in body, "цикл сегментов перестал спрашивать очередь"
    assert "asyncio.to_thread" in body, "счёт сегмента вернулся в цикл событий"
