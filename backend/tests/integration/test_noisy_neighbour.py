"""Критерий 3 фазы 11: массовая индексация у одного заказчика не роняет время ответа у другого.

**Мерим СТЕННЫЕ ЧАСЫ, и это решение владельца, принятое вопреки уроку фазы 2.**
``test_ttft_budget.py`` охраняет TTFT в ТОКЕНАХ и объясняет, почему не в
секундах: порог в секундах пересматривался дважды за день из-за разброса машины.
Этот модуль спрашивает о другом. «Не роняет время ответа У ДРУГОГО» — это
переживание человека, а человек переживает секунды. Поэтому решение 8
(``11-CONTEXT.md``) выбрало секунды осознанно. Довод стоит рядом с числом затем,
чтобы следующий читатель не «починил» прибор обратно в токены: токены соседа от
чужой индексации не меняются вовсе, и узел в токенах был бы зелен при любой
очереди.

**Но не абсолютом, а ОТНОШЕНИЕМ к холостой полосе того же тенанта.** Три прогона
одной операции на этом боксе дали 129, 142 и 241 с (замер решения 8). Абсолютный
порог краснел бы от погоды. Отношение к собственной холостой полосе может
покраснеть от соседа.

**Прибор ОДИН на обе полосы** (:func:`measure_ttft`). Две методики дали бы
отношение двух разных величин, и оно перестало бы значить что-либо. Прибор ходит
продуктовым путём вопроса: ручка ``/internal/ask/stream`` воркера, тот же
запрос, что собирает ``corecrm.api.ask``. Каждый вызов прибора начинается с
одного ОТБРАСЫВАЕМОГО прогона, потому что первый вопрос к клиенту строит его
store, а это работа индекса, а не очереди. Между вопросами стоит пауза
:data:`PAUSE_SECONDS`, потому что человек не задаёт двенадцать вопросов в
секунду. Замер ниже показывает, что пауза меняет и хвост холостой полосы.

**Где останавливается секундомер, и почему не на первом токене.** Литеральный
TTFT кончается первым куском ответа (:data:`FIRST_TOKEN`). Полосы меряются до
вызова модели (:data:`MODEL_CALL`, событие ``stage: generation``), и причин две.

* Всё, на что сосед способен повлиять, лежит ДО этой вехи. Ручка потока держит
  слот классом ``ask`` от ``retrieval`` до конца генерации
  (``async with queue.slot(ASK)`` в ``ask_stream``). После вехи слот принадлежит
  вопросу, и чужая индексация в нём не идёт. Остаток TTFT — prefill и первый
  токен модели. Сосед его не трогает, но размывает отношение. Разброс самой
  операции с моделью (129–241 с, замер решения 8) вшестеро больше того, что
  стоит соседу ВСЯ индексация без приоритета на этом наборе (17.1–20.8 с на
  заход, проба плана ``11-17``). Оценка «на первом токене проба не покраснеет»
  замером опровергнута, но лишь на грани (пункт ниже).
* Литеральные полосы первого токена сняты планом ``11-29`` (2026-11-08, модель
  под лимитом контейнера 7500m, брокер остановлен, команда ``D-11-06``). Холостая
  медиана 0.316 с, p95 под нагрузкой 3.771 с, отношение 11.95. Эффективный
  порог в секундах — 80 × 0.316 = 25.3 с. Под нагрузкой группа памяти ``llm``
  набрала +1 крупную ошибку страницы на 40 вопросов: веса индексация не
  вытесняла. Проба срывом на первом токене красна на грани: 84.22 при
  холостой медиане 0.267 с (порог 21.4 с), а с медианой первого прогона дала бы
  71.0. Поэтому полоса первого токена ограничивает вытеснение весов, а
  способность ловить снятый приоритет держит гейт на вызове модели (196.5–200.1,
  запас 2.5 раза). Веха полос остаётся :data:`MODEL_CALL`, и это решение
  принято правилом ДО замера: в полной полосе модели нет, и узел на первом
  токене там пропускался бы. Прибор умеет обе вехи, и канарейка ниже проверяет
  его как раз на первом токене против мёртвого движка.

**Знаменатель — МЕДИАНА холостой полосы, а не её p95, и это замер, а не вкус.**
План называл ``p95 / p95``. Одиннадцать холостых полос (десять по 40 прогонов, одна по
20) дали p95 от 0.179 до 0.847 с (вчетверо), а медиану от 0.091 до 0.102 с. Хвост
холостой полосы —
погода бокса, а не сосед. Отношение ``p95 / p95`` наследовало её целиком:
6.1–17.0 при работающем приоритете против 21.1–83.4 на пробе. Зазор там 1.2
раза, и порог в нём был бы подгонкой. ``p95`` под нагрузкой при этом устойчив
(2.94–3.11 с), потому что его держит батч соседа, а не погода. Числитель
остаётся тем, что требует критерий, — p95 под нагрузкой. Знаменатель — типичное
холостое время того же тенанта.

Процедура прогона, топология контура и ожидания числами описаны в
``docs/RUNBOOK.md``, раздел «Приёмочный прогон шумного соседа». Этот модуль
привязывает раздел узлами: документ, на который не смотрит ни один гейт,
устаревает молча.
"""

from __future__ import annotations

import json
import math
import statistics
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest

from corecrm.app.ask.prompt import CONTEXT_LEAD, SYSTEM_PROMPT
from corecrm.app.ask.session import HISTORY_LEAD
from corecrm.cli import main
from tests.conftest import (
    BACKEND_ROOT,
    LLM_URL_ENV,
    WORKER_URL_ENV,
    resolve_service,
    service_absent_reason,
)
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import (
    TEST_MASTER_SEED,
    TEST_NEIGHBOUR_TENANT_ID,
    TEST_TENANT_ID,
    laid_tenant,
)

HEALTH_PATH: Final = "/internal/health"
STREAM_PATH: Final = "/internal/ask/stream"
LEDGER_PATH: Final = "/internal/admission/ledger"
BACKGROUND_PATH: Final = "/internal/index/background"

#: Величина, которую проверяет узел, словами. Её же обязан назвать раздел
#: ``docs/RUNBOOK.md``, и узел привязки сверяет это литералом.
GATE_QUANTITY: Final = "отношение p95 под нагрузкой к медиане холостой полосы"

#: Порог отношения. ЕДИНСТВЕННОЕ его объявление. ``RUNBOOK.md`` его цитирует как
#: ожидание для сверки.
#:
#: **Выбран ПО ЗАМЕРУ, после прогона и пробы срывом, а не назначен заранее.**
#: Первая редакция стояла на 1.0 («сосед не меняет ничего»). Она покраснела
#: числом 32.40, и это ожидаемо: на CPU сосед даёт очередь, а не ноль.
#:
#: * Приоритет работает. Вопрос соседа ждёт не дольше ОДНОГО батча A, то есть
#:   пересборки одного клиента (1.5–2.9 с холодной). Четыре полосы дали 30.0,
#:   29.8, 32.3 и 32.4. После выбора порога ещё два прогона дали 32.0 и 33.0.
#: * Приоритет снят (``should_yield`` возвращает ``False``, проба ``11-17``).
#:   Вопрос ждёт ВСЮ индексацию A, 17.1–20.8 с на заход. Три полосы дали 196.5,
#:   200.1 и 200.1. Третья снята уже на пороге 80, и узел на ней красен.
#:
#: Порог 80 стоит около среднего геометрического (√(32.4 · 200.1) ≈ 80.5). Запас
#: вверх от худшего зелёного — 2.5 раза, вниз до пробы — 2.5 раза. В секундах это
#: ~7.6 с при медиане 0.095 с, то есть «сосед стоит нескольких батчей чужой
#: индексации, но не всей». Число зависит от набора (батч A против retrieval B на
#: профиле ``isolation``). На другом профиле его выбирают заново тем же
#: способом, а не переносят.
NEIGHBOUR_P95_RATIO_LIMIT: Final = 80.0

#: Профиль двух контуров, загруженный ПРОДУКТОВОЙ командой ``corecrm seed``.
#: ``demo`` (8 клиентов) — шумный тенант A, ``neighbour`` (4 клиента) — сосед B.
ISOLATION_PROFILE: Final = "isolation"

#: Вопрос соседа. Тот же, что у ``test_admission.py``: типовой вопрос о договоре,
#: на который у обоих контуров есть что найти, то есть модель БЫЛА БЫ позвана.
QUESTION: Final = "Когда закрываем приёмку по договору?"

#: Сколько измеренных прогонов в полосе. Выбрано ПОСЛЕ замера разброса.
#:
#: Холостая полоса на этом боксе имеет тяжёлый хвост. Медиана 0.09 с, но от 1 до
#: 4 прогонов из 40 стоят 0.3–2.3 с (замер ``11-17``, семь полос по 40). Какой у
#: хвоста источник, не установлено. Строгой привязки ни к циклу переподключения
#: NATS, ни к числу запросов нет.
#: p95 по ближайшему рангу — это значение номер ``ceil(0.95 · n)`` снизу:
#:
#: * при ``n = 12`` это максимум, и любой одиночный выброс становится ответом;
#: * при ``n = 20`` второе сверху, и замер дал 0.847 с против медианы 0.091;
#: * при ``n = 40`` третье сверху, и два выброса уже не делают ответ.
#:
#: Больше сорока не берём: под нагрузкой каждый прогон ждёт батч соседа (до 3 с),
#: а под пробой срывом всю индексацию (~18 с). Сорок прогонов пробы — 13 минут.
RUNS: Final = 40

#: Пауза между вопросами внутри полосы, одна на обе полосы.
#:
#: Без паузы холостая полоса давала выброс ~2 с на каждый одиннадцатый вопрос
#: (замер 60 прогонов подряд: позиции 10, 21, 32, 43, 54). С паузой 0.25 с
#: выбросов от 1 до 4 на 40. Человек не спрашивает чаще, а под нагрузкой пауза
#: меньше батча соседа (1.5–2.9 с), поэтому каждый вопрос всё равно попадает в
#: занятый слот.
PAUSE_SECONDS: Final = 0.25

#: Сколько первых вызовов прибор отбрасывает. Первый вопрос к клиенту строит
#: store (на свежем контейнере это ещё и загрузка эмбеддера: 29.6 с замером),
#: а это стоимость индекса, а не очереди.
WARMUP_CALLS: Final = 1


class InstrumentFailure(AssertionError):
    """Прибор не получил своей вехи. Числа нет, и подменять его нулём нельзя.

    Наследник ``AssertionError``, а не ``RuntimeError``. Упавший прибор означает
    проваленный узел, а не сломанную обвязку. pytest показывает его как отказ
    утверждения, и в отчёте он не теряется среди ошибок фикстур.
    """


@dataclass(frozen=True, slots=True)
class Milestone:
    """Событие потока, на котором секундомер останавливается."""

    name: str
    event: str
    stage: str | None = None

    def reached(self, payload: Mapping[str, Any]) -> bool:
        if payload.get("event") != self.event:
            return False
        return self.stage is None or payload.get("stage") == self.stage


#: Первый кусок ответа модели, то есть литеральный TTFT. Нужна поднятая модель.
#: Снят планом ``11-29`` (``D-11-06``): холостая медиана 0.267–0.316 с,
#: отношение 11.95, проба 84.22. Полосы им не меряются, довод — в докстроке модуля.
FIRST_TOKEN: Final = Milestone("first-token", "token")

#: Последнее событие перед вызовом модели. Слот уже выдан вопросу, retrieval
#: кончен, и дальше идёт только счёт модели, которого сосед не касается.
MODEL_CALL: Final = Milestone("model-call", "stage", "generation")

#: Веха, на которой снимаются ОБЕ полосы. Одна на модуль, а не параметр узла:
#: две вехи у двух полос дали бы отношение разных величин.
BAND_MILESTONE: Final = MODEL_CALL


@dataclass(frozen=True, slots=True)
class Contour:
    """Кто спрашивает: тенант и клиент, о котором вопрос."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class Contours:
    """Два контура профиля ``isolation``. ``a`` шумит, ``b`` спрашивает."""

    a_tenant: uuid.UUID
    a_clients: tuple[uuid.UUID, ...]
    b: Contour

    @property
    def a(self) -> Contour:
        """Контур A в роли СПРАШИВАЮЩЕГО. Нужен только предпосылке различимости."""
        return Contour(self.a_tenant, self.a_clients[0])


@dataclass(frozen=True, slots=True)
class Band:
    """Полоса одним прибором. Три числа, а не одно.

    На измерении с таким разбросом одно число — совпадение, выданное за замер.
    """

    samples: tuple[float, ...]

    @classmethod
    def of(cls, samples: Iterable[float]) -> Band:
        collected = tuple(samples)
        if not collected:
            raise InstrumentFailure("полоса пуста: прибор не вернул ни одного прогона")
        return cls(collected)

    @property
    def median(self) -> float:
        return statistics.median(self.samples)

    @property
    def p95(self) -> float:
        """p95 по ближайшему рангу: значение номер ``ceil(0.95 · n)`` снизу."""
        ordered = sorted(self.samples)
        return ordered[math.ceil(0.95 * len(ordered)) - 1]

    @property
    def low(self) -> float:
        return min(self.samples)

    @property
    def high(self) -> float:
        return max(self.samples)

    def describe(self) -> str:
        return (
            f"медиана {self.median:.3f} с, p95 {self.p95:.3f} с, "
            f"размах {self.low:.3f}–{self.high:.3f} с (n={len(self.samples)})"
        )

    def listing(self) -> str:
        return ", ".join(f"{value:.3f}" for value in self.samples)


def _ask_payload(contour: Contour, question: str) -> dict[str, Any]:
    """Тот же запрос, что собирает ``corecrm.api.ask``. Окно диалога пустое."""
    return {
        "tenant_id": str(contour.tenant_id),
        "client_id": str(contour.client_id),
        "chain_ids": [str(contour.client_id)],
        "question": question,
        "system": SYSTEM_PROMPT,
        "lead": CONTEXT_LEAD,
        "history": [],
        "history_lead": HISTORY_LEAD,
    }


def _label(payload: Mapping[str, Any]) -> str:
    stage = payload.get("stage")
    return f"{payload.get('event')}:{stage}" if stage else str(payload.get("event"))


def _stopwatch(
    lines: Iterable[str],
    until: Milestone,
    *,
    started: float,
    clock: Callable[[], float],
) -> float:
    """Секунды от ``started`` до вехи ``until``. Без вехи отказ, а не ноль.

    Чистая функция над строками потока. Логику прибора она позволяет проверить
    на записанном потоке, без воркера. Ноль здесь невозможен по построению.
    Прибор, вернувший ноль на мёртвом движке, дал бы идеальную холостую полосу
    и идеальное отношение.
    """
    seen: list[str] = []
    try:
        for line in lines:
            if not line.strip():
                continue
            payload = json.loads(line)
            seen.append(_label(payload))
            if until.reached(payload):
                elapsed = clock() - started
                if not elapsed > 0:
                    raise InstrumentFailure(
                        f"веха {until.name} достигнута за {elapsed!r} с: секундомер не шёл"
                    )
                return elapsed
            if payload.get("event") == "done":
                raise InstrumentFailure(
                    f"поток закрылся раньше вехи {until.name}: {seen} — модель не "
                    "звалась (отказ retrieval), мерить было нечего"
                )
    except httpx.HTTPError as broken:
        raise InstrumentFailure(
            f"поток оборван ({type(broken).__name__}) раньше вехи {until.name}: {seen}"
        ) from broken
    raise InstrumentFailure(f"поток кончился без вехи {until.name}: {seen}")


def measure_ttft(
    worker: httpx.Client,
    contour: Contour,
    question: str,
    *,
    runs: int,
    until: Milestone = FIRST_TOKEN,
) -> list[float]:
    """Стенные секунды от отправки вопроса до вехи ``until``, по прогону на число.

    ЕДИНСТВЕННЫЙ прибор модуля, им снимаются обе полосы. Умолчание вехи —
    литеральный TTFT (:data:`FIRST_TOKEN`). Полосы передают
    :data:`BAND_MILESTONE` явно, и причина записана в докстроке модуля.

    Первые :data:`WARMUP_CALLS` вызова отбрасываются, между вызовами стоит
    :data:`PAUSE_SECONDS`. Оба правила действуют одинаково на обе полосы,
    потому что живут здесь, а не у вызывающего.

    Поток закрывается сразу на вехе. Закрытие доходит до воркера, тот выходит
    из ``async with queue.slot(ASK)`` и освобождает слот. Дочитывать ответ
    незачем: время после вехи предметом не является.
    """
    if runs < 1:
        raise ValueError(f"runs={runs}: полоса без прогонов — это не замер")
    payload = _ask_payload(contour, question)
    samples: list[float] = []
    for index in range(WARMUP_CALLS + runs):
        started = time.perf_counter()
        try:
            with worker.stream("POST", STREAM_PATH, json=payload) as response:
                if response.status_code != 200:
                    response.read()
                    raise InstrumentFailure(
                        f"ручка потока ответила {response.status_code}: {response.text[:300]}"
                    )
                elapsed = _stopwatch(
                    response.iter_lines(), until, started=started, clock=time.perf_counter
                )
        except httpx.HTTPError as broken:
            raise InstrumentFailure(
                f"воркер недоступен ({type(broken).__name__}): прибор не дошёл до потока"
            ) from broken
        if index >= WARMUP_CALLS:
            samples.append(elapsed)
        time.sleep(PAUSE_SECONDS)
    return samples


def _ledger(worker: httpx.Client) -> dict[str, Any]:
    response = worker.get(LEDGER_PATH)
    assert response.status_code == 200, (response.status_code, response.text[:300])
    snapshot: dict[str, Any] = response.json()
    return snapshot


def _last_seq(worker: httpx.Client) -> int:
    grants = _ledger(worker)["grants"]
    return int(grants[-1]["seq"]) if grants else 0


def _grants_since(worker: httpx.Client, seq: int) -> list[dict[str, Any]]:
    return [grant for grant in _ledger(worker)["grants"] if int(grant["seq"]) > seq]


# ---------------------------------------------------------------------------
# Фикстуры: воркер, два контура, холостая полоса
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def worker_url() -> str:
    """Адрес воркера или честный пропуск. Спрашивается ДО загрузки контуров."""
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture(scope="module")
def worker(worker_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=worker_url, timeout=900.0) as client:
        assert client.get(HEALTH_PATH).status_code in (200, 503)
        yield client


def _clients_of(conn: psycopg.Connection[Any], tenant_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
    rows = conn.execute(
        "select id from public.client where tenant_id = %s order by id", (tenant_id,)
    ).fetchall()
    return tuple(uuid.UUID(str(row[0])) for row in rows)


@pytest.fixture(scope="module")
def contours(
    worker_url: str, migrated_db: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Contours]:
    """Два контура, загруженных ровно той командой, которой их поднимает администратор.

    ``worker_url`` в аргументах стоит ради порядка: без воркера загружать
    контуры незачем, и пропуск обязан случиться раньше загрузки. Уборка идёт
    импортированной ``_wipe_seed_tenant``, по вызову на контур. Её список таблиц
    приходит из продуктового ``loader.WIPE_ORDER``.
    """
    manifest = tmp_path_factory.mktemp("noisy") / "anchors.isolation.json"
    code = main(
        [
            "--database-url",
            migrated_db,
            "seed",
            "--profile",
            ISOLATION_PROFILE,
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(manifest),
        ]
    )
    assert code == 0, f"seed --profile {ISOLATION_PROFILE} вышел кодом {code}"
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        # По выведенным идентификаторам, а не по слагу (D-12-04, узел C7 переписи сида).
        a_tenant = laid_tenant(conn, TEST_TENANT_ID)
        b_tenant = laid_tenant(conn, TEST_NEIGHBOUR_TENANT_ID)
        a_clients = _clients_of(conn, a_tenant)
        b_clients = _clients_of(conn, b_tenant)
    assert a_clients, "у шумного контура нет клиентов: индексировать нечего"
    assert b_clients, "у соседа нет клиентов: спрашивать не о ком"
    try:
        yield Contours(a_tenant=a_tenant, a_clients=a_clients, b=Contour(b_tenant, b_clients[0]))
    finally:
        _wipe_seed_tenant(migrated_db, b_tenant)
        _wipe_seed_tenant(migrated_db, a_tenant)


@dataclass(frozen=True, slots=True)
class IdleBand:
    band: Band
    foreign_grants: tuple[str, ...]
    busy_at_start: str | None


@pytest.fixture(scope="module")
def idle_band(worker: httpx.Client, contours: Contours) -> IdleBand:
    """Холостая полоса соседа на ТИХОМ контуре. Тишину подтверждает журнал слота.

    «Фоновых задач нет» здесь не предполагается, а снимается. В журнале выдач
    слота за время полосы не должно быть ни одного ЧУЖОГО класса. Чужой класс
    означал бы, что холостая полоса уже несёт соседа, и отношение сравнивало бы
    нагрузку с нагрузкой.

    Проверяется отсутствие чужих, а не присутствие ``ask``, и это замер, а не
    осторожность. Выдачу ``ask``, чей поток закрыл читатель, журнал не пишет
    вовсе: сорок один такой вопрос оставил журнал пустым (``D-11-07``). Фон
    закрывает свои выдачи штатно, и его классы журнал видит.
    """
    busy = _ledger(worker)["busy_with"]
    seq = _last_seq(worker)
    samples = measure_ttft(worker, contours.b, QUESTION, runs=RUNS, until=BAND_MILESTONE)
    foreign = tuple(
        str(grant["cls"]) for grant in _grants_since(worker, seq) if grant["cls"] != "ask"
    )
    return IdleBand(band=Band.of(samples), foreign_grants=foreign, busy_at_start=busy)


# ---------------------------------------------------------------------------
# Задача 1: прибор, его канарейки, предпосылка и холостая полоса
# ---------------------------------------------------------------------------

#: Поток мёртвого движка в том виде, в каком его отдаёт живой воркер без
#: ``llama-server``. Снят планом ``11-17``: четыре события до вызова модели, затем
#: обрыв ``RemoteProtocolError`` («incomplete chunked read»).
_DEAD_ENGINE_LINES: Final = (
    '{"event": "stage", "stage": "history"}',
    '{"event": "stage", "stage": "retrieval"}',
    '{"event": "sources", "refs": ["r1"], "meta": {}}',
    '{"event": "stage", "stage": "generation"}',
)


def _dead_engine_stream() -> Iterator[str]:
    yield from _DEAD_ENGINE_LINES
    raise httpx.RemoteProtocolError(
        "peer closed connection without sending complete message body (incomplete chunked read)"
    )


def test_the_idle_stopwatch_never_returns_zero_on_a_stream_without_its_milestone() -> None:
    """Канарейка прибора на ЗАПИСАННОМ потоке. Идёт в быстрой полосе, без воркера.

    Три способа не получить вехи, и каждый обязан кончиться отказом, а не числом:
    обрыв после вызова модели (мёртвый движок), отказ retrieval до вызова модели
    и поток, кончившийся молча. Четвёртая проверка обратная: секундомер, который
    не шёл, тоже отказ. Пятая — живой поток даёт ровно прошедшее время.
    """
    with pytest.raises(InstrumentFailure, match="first-token"):
        _stopwatch(_dead_engine_stream(), FIRST_TOKEN, started=0.0, clock=lambda: 5.0)

    refused = (*_DEAD_ENGINE_LINES[:3], '{"event": "done", "refused": true}')
    with pytest.raises(InstrumentFailure, match="закрылся раньше"):
        _stopwatch(iter(refused), MODEL_CALL, started=0.0, clock=lambda: 5.0)

    with pytest.raises(InstrumentFailure, match="кончился без вехи"):
        _stopwatch(iter(_DEAD_ENGINE_LINES[:2]), MODEL_CALL, started=0.0, clock=lambda: 5.0)

    with pytest.raises(InstrumentFailure, match="секундомер не шёл"):
        _stopwatch(iter(_DEAD_ENGINE_LINES), MODEL_CALL, started=7.0, clock=lambda: 7.0)

    live = (*_DEAD_ENGINE_LINES, '{"event": "token", "text": "Приёмка"}')
    assert _stopwatch(iter(live), FIRST_TOKEN, started=1.0, clock=lambda: 3.5) == 2.5
    assert _stopwatch(iter(live), MODEL_CALL, started=1.0, clock=lambda: 1.25) == 0.25


#: Причина пропуска живой канарейки. Это не «сервис не поднят», а обратное:
#: движок объявлен ЖИВЫМ, и мёртвого движка для канарейки нет. Логику прибора на
#: мёртвом потоке при этом держит узел на записанном потоке выше, и он идёт всегда.
DEAD_ENGINE_ABSENT: Final = (
    f"движок объявлен живым ({LLM_URL_ENV} задан): мёртвого движка для живой "
    "канарейки нет; логику прибора держит узел на записанном потоке"
)


@pytest.mark.slow
@pytest.mark.db
def test_the_idle_instrument_fails_on_a_dead_engine_instead_of_returning_zero(
    worker: httpx.Client, contours: Contours
) -> None:
    """Канарейка прибора на НАСТОЯЩЕМ воркере без модели. Прибор падает, нуля нет.

    Воркер поднят, ``llama-server`` нет. Поток доходит до ``stage: generation`` и
    обрывается. Прибор на литеральной вехе обязан упасть именно ПОСЛЕ вызова
    модели. Это и отличает мёртвый движок от мёртвого воркера, у которого не
    было бы ни одного события.
    """
    if resolve_service(LLM_URL_ENV)[0] == "live":
        pytest.skip(DEAD_ENGINE_ABSENT)

    with pytest.raises(InstrumentFailure) as failure:
        measure_ttft(worker, contours.b, QUESTION, runs=1, until=FIRST_TOKEN)

    assert "stage:generation" in str(failure.value), (
        f"прибор упал не там: ожидался обрыв после вызова модели, получено {failure.value}"
    )


def _sources(worker: httpx.Client, contour: Contour, question: str) -> tuple[str, ...]:
    """``refs`` события ``sources``, то есть то, на что модель ответила бы."""
    with worker.stream("POST", STREAM_PATH, json=_ask_payload(contour, question)) as response:
        assert response.status_code == 200, response.status_code
        for line in response.iter_lines():
            if not line.strip():
                continue
            payload = json.loads(line)
            if payload.get("event") == "sources":
                return tuple(str(ref) for ref in payload["refs"])
    raise AssertionError("поток кончился без события sources")


@pytest.mark.slow
@pytest.mark.db
def test_the_premise_of_the_idle_band_the_two_contours_answer_differently(
    worker: httpx.Client, contours: Contours, migrated_db: str
) -> None:
    """Предпосылка прогона: два контура РАЗНЫЕ, и вопрос в них получает разное.

    Если контуры неразличимы, мерить нечего. «Сосед» оказался бы тем же
    тенантом, и его полоса под нагрузкой была бы полосой самого шумного.
    Модели на боксе нет, поэтому «ответ» здесь — фрагменты, которые ушли бы в
    prefill. Они обязаны принадлежать СВОЕМУ контуру и не совпадать.
    """
    refs_a = _sources(worker, contours.a, QUESTION)
    refs_b = _sources(worker, contours.b, QUESTION)
    assert refs_a, "у контура A вопрос не нашёл фрагментов — сравнивать нечего"
    assert refs_b, "у соседа вопрос не нашёл фрагментов — сравнивать нечего"

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        rows = conn.execute(
            "select id::text, tenant_id, text from public.content_span where id::text = any(%s)",
            (list(refs_a + refs_b),),
        ).fetchall()
    owner = {str(row[0]): uuid.UUID(str(row[1])) for row in rows}
    text = {str(row[0]): str(row[2]) for row in rows}

    assert set(owner) == set(refs_a + refs_b), "часть ref_id не разрешилась в content_span"
    assert {owner[ref] for ref in refs_a} == {contours.a_tenant}, "A получил чужие фрагменты"
    assert {owner[ref] for ref in refs_b} == {contours.b.tenant_id}, "B получил чужие фрагменты"
    assert [text[ref] for ref in refs_a] != [text[ref] for ref in refs_b], (
        "оба контура ответили бы одним и тем же текстом: соседи неразличимы"
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_idle_band_is_measured_on_a_quiet_contour(idle_band: IdleBand) -> None:
    """Холостая полоса снята, тиха и описана тремя числами.

    Числа печатаются. Зелёный узел иначе молчит, а SUMMARY и ``RUNBOOK.md``
    требуют полосу целиком.
    """
    band = idle_band.band
    print(f"\nnoisy-neighbour idle[{BAND_MILESTONE.name}]: {band.describe()}")
    print(f"noisy-neighbour idle samples: {band.listing()}")

    assert idle_band.busy_at_start is None, (
        f"слот был занят классом {idle_band.busy_at_start} в начале холостой полосы"
    )
    assert idle_band.foreign_grants == (), (
        f"в журнале слота за холостую полосу есть чужие классы {idle_band.foreign_grants}: "
        "полоса снята не на тихом контуре"
    )
    assert len(band.samples) == RUNS
    assert band.low > 0, f"прогон короче нуля: {band.listing()}"


# ---------------------------------------------------------------------------
# Задача 2: шумный сосед — нагрузка продуктовым путём, отношение и порог
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Job:
    """Один заход массовой индексации контура A."""

    seconds: float
    rebuilt: int
    yields: int


class BulkIndexing:
    """Массовая индексация контура A ПРОДУКТОВЫМ путём, пока идёт полоса соседа.

    **Путь.** ``POST /internal/index/background`` воркера ведёт в
    ``_rebuild_clients``. Это та же функция, которой воркер пересобирает индекс
    по событию ``interaction.created`` из NATS. Слот у неё класса
    ``index.build``, ``yield_if_asked`` стоит на границе клиента, пересборка
    идёт с ``rebuild=True``. Процесс тот же, что в поставке. Синтетическая
    занятость процессора померила бы машину и прошла бы мимо очереди, ради
    которой критерий написан.

    **Кэш эмбеддингов A гасится перед каждым заходом, и это предмет, а не
    уловка.** Тёплый кэш превращает пересборку в перепаковку: восемь клиентов за
    0.55 с против 15.5 с на холодном (замер ``11-17``). «Массовая индексация»
    тогда — 70 мс на клиента, и сосед мерил бы тишину. Холодный кэш моделирует
    то, ради чего массовая индексация вообще случается, — новое содержимое.
    Кэш расходуем по построению: это производное от ``content_span``.

    Заходы идут подряд, пока полоса не кончится. Один заход (~18 с) короче
    полосы под нагрузкой (~2 мин), и без повтора её хвост пришёлся бы на тишину.
    """

    def __init__(
        self, *, worker_url: str, dsn: str, tenant_id: uuid.UUID, clients: Iterable[uuid.UUID]
    ) -> None:
        self._worker_url = worker_url
        self._dsn = dsn
        self._tenant_id = tenant_id
        self._clients = [str(client) for client in clients]
        self._stop = threading.Event()
        self._failure: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="noisy-tenant-a", daemon=True)
        self.jobs: list[Job] = []

    def _cold(self) -> None:
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            conn.execute("delete from app.embed_cache where tenant_id = %s", (self._tenant_id,))

    def _run(self) -> None:
        try:
            with httpx.Client(base_url=self._worker_url, timeout=900.0) as client:
                while not self._stop.is_set():
                    self._cold()
                    started = time.perf_counter()
                    response = client.post(
                        BACKGROUND_PATH,
                        json={"tenant_id": str(self._tenant_id), "client_ids": self._clients},
                    )
                    if response.status_code != 200:
                        raise InstrumentFailure(
                            f"фон ответил {response.status_code}: {response.text[:300]}"
                        )
                    body = response.json()
                    self.jobs.append(
                        Job(
                            seconds=time.perf_counter() - started,
                            rebuilt=int(body["rebuilt"]),
                            yields=int(body["yields"]),
                        )
                    )
        except BaseException as broken:  # отказ потока обязан доехать до узла
            self._failure = broken

    @contextmanager
    def running(self, worker: httpx.Client) -> Iterator[None]:
        """Индексация идёт всё время блока. Начало спрашивается у слота, а не у часов.

        Ожидание начала стоит ВНУТРИ ``try`` (WR-72 ревью фазы 11). Поток стартует
        до него, и прерванное ожидание — таймаут 60 с, ``assert`` внутри
        ``_ledger``, упавший ``GET`` — оставляло ``_stop`` невзведённым: цикл
        ``_run`` крутился до конца процесса pytest, стирая кэш эмбеддингов A и
        дёргая фон воркера в каждом следующем модуле сессии, а после уборки
        контуров — без пауз.
        """
        self._thread.start()
        try:
            deadline = time.monotonic() + 60.0
            while _ledger(worker)["busy_with"] != "index.build":
                if self._failure is not None:
                    raise InstrumentFailure("фон упал до начала полосы") from self._failure
                if time.monotonic() > deadline:
                    raise InstrumentFailure("за 60 с слот так и не оказался у index.build")
                time.sleep(0.05)
            yield
        finally:
            self._stop.set()
            self._thread.join(timeout=900.0)
        if self._failure is not None:
            raise InstrumentFailure("фон упал во время полосы") from self._failure

    def describe(self) -> str:
        return ", ".join(
            f"{job.seconds:.1f} с/{job.rebuilt} кл./{job.yields} отд." for job in self.jobs
        )


@pytest.mark.slow
@pytest.mark.db
def test_bulk_indexing_at_one_tenant_does_not_drop_the_neighbours_ttft(
    worker: httpx.Client,
    worker_url: str,
    migrated_db: str,
    contours: Contours,
    idle_band: IdleBand,
) -> None:
    """Под массовой индексацией у A время до вызова модели у B не хуже N холостых.

    Предмет — :data:`GATE_QUANTITY` и порог :data:`NEIGHBOUR_P95_RATIO_LIMIT`.
    Что именно оно меряет: ожидание соседа в ОЧЕРЕДИ. На CPU конкурентность не
    даёт пропускной способности, только ожидание (``CLAUDE.md``: concurrency 1 —
    597 мс, concurrency 8 — 13 498 мс при тех же ~10 TPS). Ожидание в очереди и
    есть то, что человек переживает как «стало медленнее».

    **Чего этот узел НЕ утверждает — две вещи поимённо.**

    1. Он НЕ утверждает, что модель не деградирует под соседом. Она и не
       деградирует: на CPU конкурентность даёт очередь, а не замедление счёта. К
       тому же секундомер останавливается ДО вызова модели (:data:`MODEL_CALL`),
       и её счёт в полосу не входит вовсе.
    2. Он НЕ утверждает, что приоритет ``ask`` над фоном работает. Это доказывает
       ``test_admission.py::test_ask_preempts_background`` журналом слота. Здесь
       утверждается ровно одно: время соседа под нагрузкой не хуже холостого
       более чем в :data:`NEIGHBOUR_P95_RATIO_LIMIT` раз.

    То, что нагрузка дошла до очереди, не предполагается, а снимается журналом
    слота: за время полосы в нём обязан быть ``index.build``. Без этого зелёное
    отношение могло бы значить «соседа не было».
    """
    load = BulkIndexing(
        worker_url=worker_url,
        dsn=migrated_db,
        tenant_id=contours.a_tenant,
        clients=contours.a_clients,
    )
    seq = _last_seq(worker)
    with load.running(worker):
        loaded = Band.of(
            measure_ttft(worker, contours.b, QUESTION, runs=RUNS, until=BAND_MILESTONE)
        )
    grants = _grants_since(worker, seq)
    builds = sum(1 for grant in grants if grant["cls"] == "index.build")

    idle = idle_band.band
    ratio = loaded.p95 / idle.median
    numbers = (
        f"холостая [{BAND_MILESTONE.name}]: {idle.describe()}; "
        f"под нагрузкой: {loaded.describe()}; "
        f"{GATE_QUANTITY} = {loaded.p95:.3f} / {idle.median:.3f} = {ratio:.2f} "
        f"при пороге {NEIGHBOUR_P95_RATIO_LIMIT}; "
        f"заходы A: {load.describe()}; index.build в журнале за полосу: {builds}"
    )
    print(f"\nnoisy-neighbour gate: {numbers}")
    print(f"noisy-neighbour loaded samples: {loaded.listing()}")

    assert load.jobs, f"ни один заход индексации A не завершился — соседа не было: {numbers}"
    assert builds >= 1, (
        f"в журнале слота за полосу нет index.build: нагрузка не дошла до очереди — {numbers}"
    )
    assert ratio <= NEIGHBOUR_P95_RATIO_LIMIT, (
        f"массовая индексация у A уронила время соседа: {numbers}. Первое, что "
        "стоит проверить, — отдаёт ли фон слот на границе батча "
        "(test_admission.py::test_ask_preempts_background)"
    )


# ---------------------------------------------------------------------------
# Задача 3: раздел `docs/RUNBOOK.md`, привязанный узлами
# ---------------------------------------------------------------------------

#: Документ процедуры. До плана ``11-17`` ни один узел бэкенда его не читал
#: (``grep -r RUNBOOK backend/`` давал ноль), и он мог устареть молча.
RUNBOOK: Final = BACKEND_ROOT.parent / "docs" / "RUNBOOK.md"

#: Заголовок раздела литералом. Переименование раздела красит узел (а).
RUNBOOK_SECTION: Final = "## Приёмочный прогон шумного соседа"

#: Имя прибора, которое раздел обязан назвать. Считается от СВОЕГО пути, а не
#: пишется вторым литералом: переезд модуля обязан покрасить узел (в), а не
#: оставить раздел ссылаться на файл, которого нет.
INSTRUMENT_MODULE: Final = Path(__file__).resolve().relative_to(BACKEND_ROOT).as_posix()

#: Оговорка, без которой число в документе становится вторым домом порога.
RUNBOOK_CAVEAT: Final = "ожидание для сверки"


def _runbook_section(
    heading: str = RUNBOOK_SECTION,
    lost: str = "процедура шумного соседа выпала из документа",
) -> str:
    """Текст раздела ``heading`` до следующего ``## ``. Нет раздела — отказ.

    Узел стоит на ЧТЕНИИ файла, а не на его существовании: существующий пустой
    файл прошёл бы проверку существования.

    Помощник один на все разделы, привязанные узлами: второе применение —
    ``test_upgrade_procedure.py`` (план ``11-18``). Второй помощник того же
    назначения был бы вторым домом правила «раздел — до следующего ``## ``», и
    два правила разошлись бы на первом же подразделе.
    """
    text = RUNBOOK.read_text(encoding="utf-8")
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == heading]
    assert len(starts) == 1, (
        f"в {RUNBOOK.name} раздела «{heading[3:]}» нет (найдено {len(starts)}): "
        f"{lost}, и её некому воспроизвести"
    )
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


def test_the_runbook_has_the_noisy_neighbour_section() -> None:
    """(а) Раздел существует по заголовку, ровно один."""
    assert _runbook_section().strip(), f"раздел «{RUNBOOK_SECTION[3:]}» пуст"


def test_the_runbook_section_names_the_quantity_the_instrument_measures() -> None:
    """(б) Раздел называет ТУ ЖЕ величину, что проверяет узел: отношение, а не абсолют."""
    assert GATE_QUANTITY in _runbook_section(), (
        f"раздел не называет величину «{GATE_QUANTITY}»: документ описывает не то, что "
        "меряет прибор, — читатель снимет абсолют в секундах и сравнит его с погодой"
    )


def test_the_runbook_section_names_the_instrument_module() -> None:
    """(в) Раздел называет модуль-прибор путём, по которому его запускают."""
    assert INSTRUMENT_MODULE in _runbook_section(), (
        f"раздел не называет прибор {INSTRUMENT_MODULE}: процедура есть, а чем мерить — "
        "нет, и следующий читатель напишет второй прибор"
    )


def test_the_runbook_section_quotes_the_limit_as_an_expectation() -> None:
    """(г) Порог в разделе — ЦИТАТА числа из узла, и она названа ожиданием.

    Дом у порога один: :data:`NEIGHBOUR_P95_RATIO_LIMIT`. Число в документе без
    оговорки следующий читатель поправил бы в документе вместо перепрогона.
    """
    section = _runbook_section()
    quoted = f"{NEIGHBOUR_P95_RATIO_LIMIT:g}"
    assert f"**{quoted}**" in section, (
        f"раздел не цитирует порог {quoted} (жирным): число в документе разошлось с узлом"
    )
    assert RUNBOOK_CAVEAT in section, (
        f"раздел не называет числа «{RUNBOOK_CAVEAT}»: без оговорки документ "
        "становится вторым домом порога"
    )
