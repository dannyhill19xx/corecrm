"""Вход без базы: допуск к сверке и опознание прокси поставки (ревью фазы 11, итерация 3).

Узлы этого модуля базы НЕ требуют — их предмет живёт в памяти процесса API, поэтому они
идут в быстрой полосе, а не в ``tests/integration/test_auth.py`` (там всё — ``slow`` и
``db``). Допуск (WR-301) проверяется приложением целиком, вместе с lifespan: исполнитель
сверки и допуск заводит именно он. Опознание прокси (WR-302) — ключом троттлинга
(``_client_ip``) при подменённом ``socket.getaddrinfo``: настоящий DNS в быстрой полосе
не спрашивается.

Числа входа и предел одновременных попыток с адреса (критерий 13 § Phase 12.1, план
``12.1-19``) — тем же приложением с lifespan, но с двойником хранилища сессий: поиск
учёток ждёт сигнала узла, и попытка стоит в допуске столько, сколько узлу нужно. Адрес
клиента — собеседник ASGI (``ASGITransport(client=...)``), прокси узлам чисел не нужен.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest
from httpx import ASGITransport, AsyncClient, Response
from starlette.requests import Request

from corecrm.adapters.security.passwords import DUMMY_HASH
from corecrm.adapters.security.sessions import LoginCandidate
from corecrm.api import auth as auth_api
from corecrm.api import deps
from corecrm.api.app import create_app
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings

ORIGIN = "https://testserver"

#: Адрес, которым разрешается имя прокси поставки в двойнике DNS (TEST-NET-1, RFC 5737).
PROXY_PEER: Final = "192.0.2.77"

#: Адрес человека, который прокси пишет в ``X-Real-IP`` (TEST-NET-3).
CLIENT: Final = "203.0.113.5"


@pytest.fixture(autouse=True)
def _fresh_throttle() -> Iterator[None]:
    """Кэш прокси и счётчики — с нуля до и после каждого узла."""
    auth_api.reset_login_throttle()
    yield
    auth_api.reset_login_throttle()


def _proxy_name() -> str:
    """Имя прокси поставки, которое сейчас назначено настройкой (критерий 13 § Phase 12.1)."""
    return str(get_settings().trusted_proxy_host)


class Resolver:
    """Двойник ``socket.getaddrinfo``: имя прокси отвечает по сценарию узла, остальные — ОС.

    ``failing`` — отказ ``gaierror``, как у имени, которого нет; ``hold`` — разрешение
    висит, пока событие не поднято (тайм-ауты glibc в закрытом контуре).
    """

    def __init__(self, real: Any) -> None:
        self.real = real
        self.hosts: list[str] = []
        self.failing = False
        self.hold: threading.Event | None = None
        self.lock = threading.Lock()

    def __call__(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if str(host).rstrip(".") != _proxy_name().rstrip("."):
            return self.real(host, port, *args, **kwargs)
        with self.lock:
            self.hosts.append(str(host))
        if self.hold is not None:
            self.hold.wait(30)
        if self.failing:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PROXY_PEER, 0))]


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch) -> Resolver:
    double = Resolver(socket.getaddrinfo)
    monkeypatch.setattr(socket, "getaddrinfo", double)
    return double


@pytest.fixture
def proxy_log(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Строки лога входа. Подменяется ЛОГГЕР МОДУЛЯ (форма ``test_auth.auth_log``)."""
    captured: list[dict[str, Any]] = []

    class Spy:
        def info(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

        def warning(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

    monkeypatch.setattr(auth_api, "log", Spy())
    return captured


def _through(peer: str, real_ip: str = CLIENT) -> Request:
    """Запрос входа от собеседника ``peer`` с ``X-Real-IP`` — так его видит API за nginx."""
    return Request(
        {"type": "http", "client": (peer, 40000), "headers": [(b"x-real-ip", real_ip.encode())]}
    )


@pytest.fixture
async def no_database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    """Приложение, поднятое БЕЗ ``CORECRM_DATABASE_URL``: lifespan пишет
    ``startup.database.absent`` и поднимается, маршрут входа подключён."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", "")
    monkeypatch.setattr(deps, "_database", None)
    get_settings.cache_clear()
    auth_api.reset_login_throttle()
    application = create_app()
    try:
        async with application.router.lifespan_context(application):
            transport = ASGITransport(app=application)
            async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
                yield http
    finally:
        get_settings.cache_clear()
        auth_api.reset_login_throttle()


async def test_a_login_refused_for_an_absent_database_gives_its_admission_back(
    no_database: AsyncClient,
) -> None:
    """WR-301: отказ «База данных недоступна» возвращает разрешение допуска.

    До правки ``get_session_store()`` стоял между ``gate.admitted += 1`` и ``try``, а он
    бросает ``HTTPException(503)``, когда пула нет. Исключение уходило мимо ``finally``, и
    разрешение не возвращалось никогда: восемь входов в контур без DSN — и с девятого до
    рестарта ответ ``LOGIN_BUSY``, а в логе ``auth.login.busy admitted=8``. Оператор,
    разбирающий «никто не может войти», читал перегрузку входа, а не отсутствие базы.
    """
    admission = auth_api.LOGIN_ADMISSION
    answers = []
    for number in range(admission + 1):
        response = await no_database.post(
            "/api/auth/login",
            json={"email": f"nobody-{number}@example.test", "password": "мимо"},
            headers={"Origin": ORIGIN},
        )
        answers.append((response.status_code, response.json().get("detail")))
    assert answers == [(503, "База данных недоступна")] * (admission + 1), (
        f"после {admission} отказов базы вход отвечает перегрузкой — разрешения допуска"
        f" утекли: {answers}"
    )
    assert auth_api._login_gate().admitted == 0, "допуск не вернулся к нулю"


async def test_the_proxy_name_is_absolute_so_search_domains_never_answer(
    resolver: Resolver,
) -> None:
    """WR-302: имя прокси спрашивается С ТОЧКОЙ — поисковые домены хоста не участвуют.

    В контейнере ``resolv.conf`` несёт ``ndots:0`` и ``search`` хоста. Пока ``web``
    разрешается встроенным DNS Docker, это не играет; когда ``web`` нет, glibc спросил
    бы ``web.<домен заказчика>``, и узел ЛВС с таким именем стал бы доверенным прокси —
    при порте API, открытом в сеть, WR-201 вернулся бы с этого узла.
    """
    key = await auth_api._client_ip(_through(PROXY_PEER))
    assert resolver.hosts, "имя прокси не спрашивалось — узел проверял бы пустоту"
    assert all(host.endswith(".") for host in resolver.hosts), (
        f"имя прокси спрошено без точки: {resolver.hosts} — при неудаче встроенного DNS"
        " glibc спросит его в поисковых доменах хоста"
    )
    assert key == CLIENT, key


async def test_a_failed_proxy_lookup_is_loud_brief_and_keeps_the_proxy_it_knew(
    resolver: Resolver, proxy_log: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-302: неудача разрешения видна в логе, держится коротко и не схлопывает ключ.

    До правки неудача давала пустое множество на те же 10 с, что удача, и молча: каждый
    вход через nginx ключевался адресом ``web``, и бюджет адреса (30 неудач) становился
    общим для всех людей установки — один посторонний запирал вход всем. Теперь:

    1. имя не разрешилось ни разу — доверия нет (ключ — собеседник), в логе строка;
    2. неудача держится не дольше пары секунд, а не TTL удачи;
    3. неудача ПОСЛЕ удачи не забывает прокси, который уже был известен: ключ остаётся
       адресом человека, и строка лога называет, кому верят.

    Часы кэша подменены (``_clock``): узел не держится на таймере.
    """
    now = [1000.0]
    monkeypatch.setattr(auth_api, "_clock", lambda: now[0], raising=False)
    ttl = auth_api.TRUSTED_PROXY_TTL_SECONDS
    keys: list[str] = []
    lookups: list[int] = []

    async def ask() -> None:
        keys.append(await auth_api._client_ip(_through(PROXY_PEER)))
        lookups.append(len(resolver.hosts))

    resolver.failing = True
    await ask()  # 1. ни разу не разрешалось — ключ строгий
    await ask()  #    тот же миг — неудача из кэша, DNS не спрашивается
    now[0] += 2.0
    resolver.failing = False
    await ask()  # 2. через 2 с неудача уже не держится — имя разрешилось
    now[0] += ttl + 1.0
    resolver.failing = True
    await ask()  # 3. удача истекла, разрешение снова отказало

    assert keys == [PROXY_PEER, PROXY_PEER, CLIENT, CLIENT], (
        f"ключи входа через прокси по шагам: {keys}. Ожидалось: адрес прокси, пока имя"
        " ни разу не разрешалось; адрес человека, когда разрешилось; и он же, когда"
        " разрешение отказало ПОСЛЕ удачи — иначе все люди за nginx делят один ключ"
    )
    unresolved = [line for line in proxy_log if line["event"] == "auth.proxy.unresolved"]
    assert len(unresolved) == 2, f"неудача разрешения не видна в логе: {proxy_log}"
    assert [line.get("kept") for line in unresolved] == [[], [PROXY_PEER]], unresolved
    assert lookups == [1, 1, 2, 3], (
        f"обращения к DNS по шагам: {lookups} — неудача держится не коротко либо не держится вовсе"
    )


async def test_a_hanging_proxy_lookup_is_bounded_and_asked_once_for_all(
    resolver: Resolver, proxy_log: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-302: разрешение, которое висит, не держит вход и не множится по запросам.

    До правки срока не было: имя, которого нет во встроенном DNS Docker, уходит на
    резолвер хоста, а в закрытом контуре это тайм-ауты glibc — секунды на каждом
    обновлении кэша. И единого запроса не было: каждый вход с ``X-Real-IP``, пришедший во
    время медленного разрешения, ставил своё в ОБЩИЙ исполнитель — двадцать входов
    занимали двадцать его потоков. Здесь разрешение висит, пока узел его не отпустит.
    """
    monkeypatch.setattr(auth_api, "TRUSTED_PROXY_RESOLVE_SECONDS", 0.2, raising=False)
    resolver.failing = True
    resolver.hold = threading.Event()
    burst = 20
    try:
        async with asyncio.timeout(5):
            keys = await asyncio.gather(
                *(auth_api._client_ip(_through(PROXY_PEER, f"203.0.113.{n}")) for n in range(burst))
            )
    except TimeoutError:
        pytest.fail(
            f"{burst} входов ждали висящего разрешения имени прокси дольше 5 с: срока нет;"
            f" обращений к DNS {len(resolver.hosts)}"
        )
    finally:
        resolver.hold.set()

    assert keys == [PROXY_PEER] * burst, keys
    assert len(resolver.hosts) == 1, (
        f"{burst} входов разом спросили DNS {len(resolver.hosts)} раз: единого запроса нет"
    )
    assert [line["event"] for line in proxy_log] == ["auth.proxy.unresolved"], proxy_log


# ---------------------------------------------------------------------------
# Числа входа и предел одновременных попыток с адреса (критерий 13 § Phase 12.1)
# ---------------------------------------------------------------------------

#: Числа входа — решение владельца 2026-11-28 (``12.1-CONTEXT.md``, «Числа входа»,
#: ``D-11-46`` п. 1 и ``IN-305``). Это суждение, а не замер: узел держит их объявленными,
#: и смена любого — правка этой строки вместе с абзацем цены у константы в
#: ``api/auth.py`` и разделом RUNBOOK «Вход: пределы попыток и прокси поставки».
OWNER_LOGIN_NUMBERS: Final[dict[str, float]] = {
    "MAX_FAILED_ATTEMPTS": 10,
    "THROTTLE_WINDOW_SECONDS": 300.0,
    "MAX_FAILED_ATTEMPTS_PER_ADDRESS": 100,
    "MAX_CONCURRENT_PER_ADDRESS": 2,
    "LOGIN_ADMISSION": 8,
    "LOGIN_BUSY_RETRY_SECONDS": 5,
}

#: Адреса клиентов узлов чисел (TEST-NET-2, RFC 5737).
ADDRESS_A: Final = "198.51.100.11"
ADDRESS_B: Final = "198.51.100.12"

#: Пароль, который двойник сверки признаёт верным.
RIGHT: Final = "верный-пароль-узла"

#: Учётка, которую отдаёт двойник поиска на исходе «вход».
CANDIDATE: Final = LoginCandidate(
    tenant=TenantId(uuid.UUID(int=0x1219)),
    user_id=UserId(uuid.UUID(int=0x1219_0001)),
    password_hash=DUMMY_HASH,
    is_active=True,
)

#: Чем отвечает вход на каждом исходе двойника.
ANSWER_OF: Final = {"success": 204, "refused": 401, "exception": 500}


@dataclass
class HeldStore:
    """Двойник хранилища сессий: поиск учёток ждёт сигнала узла.

    Пока ``release`` не поднят, допущенная попытка стоит в допуске — между счётом и
    возвратом. ``entered`` — сколько попыток дошло до поиска, то есть было допущено.
    ``outcome`` — чем поиск кончится: ``refused`` (учёток нет — 401), ``success`` (одна
    учётка — 204), ``exception`` (база отказала посреди поиска — 500).
    """

    outcome: str = "refused"
    held: bool = True
    entered: int = 0
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def find_logins(self, actor: Any, email: str, *, limit: int) -> tuple[Any, ...]:
        self.entered += 1
        if self.held:
            await self.release.wait()
        if self.outcome == "exception":
            raise RuntimeError("двойник: база отказала посреди поиска учёток")
        return (CANDIDATE,) if self.outcome == "success" else ()

    async def revoke_all_for(self, actor: Any) -> None:
        return None

    async def create(self, actor: Any, *, session_id: uuid.UUID) -> tuple[str, None]:
        return f"token-{session_id.hex}", None

    async def record_login(self, actor: Any, *, refreshed_hash: str | None) -> None:
        return None


def _fast_confirm(candidates: Any, password: str) -> tuple[Any, ...]:
    """Двойник сверки: argon2id узлам чисел не нужен — 101 попытка не стоит минуты ЦП."""
    return tuple(candidates) if password == RIGHT else ()


@dataclass
class LoginHarness:
    """Приложение с lifespan и двойником хранилища; запросы — от выбранного адреса."""

    application: Any
    store: HeldStore

    async def post(self, address: str, email: str, password: str = "мимо") -> Response:
        transport = ASGITransport(
            app=self.application, client=(address, 40000), raise_app_exceptions=False
        )
        async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
            return await http.post(
                "/api/auth/login",
                json={"email": email, "password": password},
                headers={"Origin": ORIGIN},
            )

    def start(self, address: str, email: str, password: str = "мимо") -> asyncio.Task[Response]:
        return asyncio.create_task(self.post(address, email, password))


@pytest.fixture
async def held_login(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LoginHarness]:
    """Вход приложения с lifespan; хранилище сессий и сверка — двойники узла."""
    store = HeldStore()
    monkeypatch.setenv("CORECRM_DATABASE_URL", "")
    monkeypatch.setattr(deps, "_database", None)
    monkeypatch.setattr(auth_api, "get_session_store", lambda: store)
    monkeypatch.setattr(auth_api, "confirmed_accounts", _fast_confirm)
    get_settings.cache_clear()
    auth_api.reset_login_throttle()
    application = create_app()
    try:
        async with application.router.lifespan_context(application):
            yield LoginHarness(application, store)
    finally:
        store.release.set()
        get_settings.cache_clear()
        auth_api.reset_login_throttle()


async def _until(condition: Callable[[], bool], what: str, seconds: float = 5.0) -> None:
    try:
        async with asyncio.timeout(seconds):
            while not condition():
                await asyncio.sleep(0.01)
    except TimeoutError:
        pytest.fail(f"за {seconds} с не дождались: {what}")


def test_the_login_numbers_are_the_owners_declared_constants() -> None:
    """Числа входа — объявленные константы владельца, а не умолчание кода (критерий 13).

    Пара «адрес + почта» — 10 неудач за 300 с (как было); адрес по всем почтам — 100 за
    300 с (было 30); с одного адреса не больше 2 одновременных попыток из 8 общих.
    """
    declared = {name: getattr(auth_api, name, None) for name in OWNER_LOGIN_NUMBERS}
    assert declared == OWNER_LOGIN_NUMBERS, (
        f"числа входа разошлись с решением владельца 2026-11-28: {declared}"
    )


async def test_a_third_concurrent_attempt_from_one_address_is_busy_while_the_gate_is_free(
    held_login: LoginHarness,
) -> None:
    """``IN-305``: один адрес держит не больше 2 разрешений допуска из 8.

    До правки предела на адрес не было: один клиент занимал все 8 разрешений, и вход
    людей всех контуров получал 503, пока его попытки сверялись. Здесь две попытки с
    адреса A стоят в допуске; третья с того же адреса получает 503 ``LOGIN_BUSY`` с
    ``Retry-After`` СРАЗУ, хотя общий допуск свободен на три четверти, и до поиска
    учёток не доходит. Человек с адреса B в тот же момент допущен и входит — 204, а не
    503 (форма проверки ``IN-305`` в реестре фазы 11).
    """
    store = held_login.store
    store.outcome = "success"  # учётка есть: у A пароль неверный, у B — верный
    gate = auth_api._login_gate()
    first = [held_login.start(ADDRESS_A, f"a-{n}@example.test") for n in range(2)]
    other: asyncio.Task[Response] | None = None
    try:
        await _until(lambda: store.entered == 2, "две попытки адреса A в допуске")
        try:
            async with asyncio.timeout(5):
                third = await held_login.post(ADDRESS_A, "a-3@example.test")
        except TimeoutError:
            pytest.fail(
                f"третья одновременная попытка с адреса A допущена к поиску учёток"
                f" (дошло {store.entered}): один адрес держит допуск без предела"
            )
        free = auth_api.LOGIN_ADMISSION - gate.admitted
        other = held_login.start(ADDRESS_B, "b-1@example.test", RIGHT)
        await _until(lambda: store.entered == 3, "попытка адреса B в допуске рядом с A")
    finally:
        store.release.set()
        answers = await asyncio.gather(*first, *([other] if other else []))

    assert third.status_code == 503, (third.status_code, third.text)
    assert third.json()["detail"] == auth_api.LOGIN_BUSY, third.text
    assert third.headers.get("retry-after") == str(auth_api.LOGIN_BUSY_RETRY_SECONDS)
    assert free == auth_api.LOGIN_ADMISSION - 2, (
        f"при отказе третьей с адреса A свободно {free} разрешений: отказ дал не предел адреса"
    )
    assert [answer.status_code for answer in answers] == [401, 401, 204], answers


@pytest.mark.parametrize("outcome", sorted(ANSWER_OF))
async def test_an_address_gets_its_admission_back_after_every_outcome(
    held_login: LoginHarness, outcome: str
) -> None:
    """Слот адреса возвращается на любом исходе — вход, отказ пароля, исключение.

    Два раунда по две одновременные попытки с одного адреса: в каждом третья получает
    503, а второй раунд снова допускает две — то есть оба слота первого вернулись. Слот,
    не вернувшийся на исключении, запер бы адрес до рестарта API.
    """
    store = held_login.store
    store.outcome = outcome
    password = RIGHT if outcome == "success" else "мимо"
    for round_ in range(2):
        store.release = asyncio.Event()
        store.entered = 0
        pair = [
            held_login.start(ADDRESS_A, f"r{round_}-{n}@example.test", password) for n in range(2)
        ]
        try:
            await _until(lambda: store.entered == 2, f"раунд {round_}: две попытки в допуске")
            async with asyncio.timeout(5):
                extra = await held_login.post(ADDRESS_A, f"r{round_}-x@example.test", password)
        except TimeoutError:
            pytest.fail(f"раунд {round_}: третья одновременная с адреса допущена")
        finally:
            store.release.set()
            answers = await asyncio.gather(*pair)
        assert extra.status_code == 503, (round_, extra.status_code, extra.text)
        assert [answer.status_code for answer in answers] == [ANSWER_OF[outcome]] * 2, (
            round_,
            [(answer.status_code, answer.text) for answer in answers],
        )
    assert auth_api._login_gate().admitted == 0, "общий допуск не вернулся к нулю"


async def test_the_hundredth_failure_from_one_address_is_checked_and_the_next_is_refused(
    held_login: LoginHarness,
) -> None:
    """Адрес по всем почтам — 100 неудач за окно: сотая ещё сверяется, сто первая — 429.

    Отказ бюджета адреса приходит без поиска учёток. Другой адрес им не задет.
    """
    held_login.store.held = False
    budget = int(OWNER_LOGIN_NUMBERS["MAX_FAILED_ATTEMPTS_PER_ADDRESS"])
    statuses = [
        (await held_login.post(ADDRESS_A, f"cycle-{n}@example.test")).status_code
        for n in range(budget + 1)
    ]
    first_refusal = statuses.index(429) + 1 if 429 in statuses else None
    assert statuses == [401] * budget + [429], (
        f"первый отказ бюджета адреса — на попытке {first_refusal} из {budget + 1},"
        f" ожидался на {budget + 1}-й"
    )
    assert held_login.store.entered == budget, "отказ бюджета адреса дошёл до поиска учёток"
    other = await held_login.post(ADDRESS_B, "cycle-0@example.test")
    assert other.status_code == 401, f"чужой бюджет запер вход другого адреса: {other.status_code}"


async def test_the_address_budget_counts_only_the_window(held_login: LoginHarness) -> None:
    """Бюджет адреса считает неудачи последних 300 с: старше окна — не в счёт, внутри — в счёт."""
    held_login.store.held = False
    budget = int(OWNER_LOGIN_NUMBERS["MAX_FAILED_ATTEMPTS_PER_ADDRESS"])
    window = OWNER_LOGIN_NUMBERS["THROTTLE_WINDOW_SECONDS"]
    now = time.monotonic()
    auth_api._address_attempts[ADDRESS_A] = [now - window - 1.0] * budget
    outside = await held_login.post(ADDRESS_A, "window-1@example.test")
    auth_api._address_attempts[ADDRESS_B] = [now - window + 5.0] * budget
    inside = await held_login.post(ADDRESS_B, "window-2@example.test")
    assert (outside.status_code, inside.status_code) == (401, 429), (outside, inside)


async def test_the_pair_of_address_and_email_still_stops_at_ten(held_login: LoginHarness) -> None:
    """Пара «адрес + почта» — 10 неудач за окно, как до плана: одиннадцатая — 429.

    Порог держит именно пару: та же почта с другого адреса и другая почта с того же
    адреса после него сверяются.
    """
    held_login.store.held = False
    limit = int(OWNER_LOGIN_NUMBERS["MAX_FAILED_ATTEMPTS"])
    statuses = [
        (await held_login.post(ADDRESS_A, "pair@example.test")).status_code
        for _ in range(limit + 1)
    ]
    assert statuses == [401] * limit + [429], statuses
    same_email = await held_login.post(ADDRESS_B, "pair@example.test")
    same_address = await held_login.post(ADDRESS_A, "pair-other@example.test")
    assert (same_email.status_code, same_address.status_code) == (401, 401), (
        same_email,
        same_address,
    )


async def test_an_email_is_never_locked_beyond_the_pair_rule(held_login: LoginHarness) -> None:
    """``D-11-46`` п. 2: блокировки по почте нет — решение владельца, не упущение.

    Ключ «почта поверх всех адресов» дал бы любому запереть вход жертвы, зная только её
    почту. Пятьдесят неудач одной почты с пятидесяти адресов не запирают её пятьдесят
    первой попыткой с нового адреса: каждая пара ниже своего порога.
    """
    held_login.store.held = False
    held_login.store.outcome = "success"  # учётка есть: неверный пароль — 401, верный — 204
    spread = 50
    statuses = [
        (await held_login.post(f"203.0.113.{n + 1}", "victim@example.test")).status_code
        for n in range(spread)
    ]
    assert statuses == [401] * spread, statuses
    fresh = await held_login.post("203.0.113.201", "victim@example.test", RIGHT)
    assert fresh.status_code == 204, (
        f"после {spread} неудач с разных адресов почта заперта для нового адреса:"
        f" {fresh.status_code}"
    )


# ---------------------------------------------------------------------------
# Имя прокси поставки — настройка (критерий 13 § Phase 12.1, `D-11-46` п. 4)
# ---------------------------------------------------------------------------

#: Переменная поставки, которой называется прокси, чьему ``X-Real-IP`` верит вход.
PROXY_SETTING: Final = "CORECRM_TRUSTED_PROXY_HOST"

#: Имя, которое узлы назначают прокси вместо умолчания: так назвал бы его оверрайд
#: заказчика, переименовавший ``web``.
RENAMED_PROXY: Final = "edge-proxy"


@pytest.fixture
def renamed_proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Прокси поставки назван настройкой — без точки, как его напишет администратор."""
    monkeypatch.setenv(PROXY_SETTING, RENAMED_PROXY)
    get_settings.cache_clear()
    auth_api.reset_login_throttle()
    yield RENAMED_PROXY
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("written", "read"),
    [
        (None, "web."),
        ("", "web."),
        ("   ", "web."),
        ("web", "web."),
        (" edge-proxy ", "edge-proxy."),
        ("edge-proxy.", "edge-proxy."),
        ("192.0.2.77", "192.0.2.77"),
        ("2001:db8::77", "2001:db8::77"),
    ],
)
def test_the_proxy_setting_defaults_to_web_and_is_always_an_absolute_name(
    monkeypatch: pytest.MonkeyPatch, written: str | None, read: str
) -> None:
    """``CORECRM_TRUSTED_PROXY_HOST``: пусто — умолчание ``web.``; имя — всегда с точкой.

    Абсолютное имя — свойство безопасности (WR-302), а не вкус: имя без точки glibc
    спросил бы в поисковых доменах хоста, и узел ЛВС ``edge-proxy.<домен заказчика>``
    стал бы доверенным прокси. Администратор точку не обязан помнить — её ставит
    настройка. Адрес IP остаётся как есть: точка сделала бы из него имя, которого нет.
    Пустое значение — умолчание, как у остальных переменных ``.env.example``.
    """
    if written is None:
        monkeypatch.delenv(PROXY_SETTING, raising=False)
    else:
        monkeypatch.setenv(PROXY_SETTING, written)
    get_settings.cache_clear()
    try:
        assert get_settings().trusted_proxy_host == read
    finally:
        get_settings.cache_clear()


async def test_the_login_asks_the_proxy_the_delivery_setting_names(
    resolver: Resolver, renamed_proxy: str
) -> None:
    """Вход спрашивает DNS о прокси, которого назвала настройка, — и только о нём.

    До правки имя было константой модуля (``web.``): оверрайд заказчика, переименовавший
    ``web``, оставлял всех людей за nginx одним ключом — адресом прокси, — и бюджет адреса
    становился общим на установку без единой строки о причине, кроме ``auth.proxy.unresolved``.
    """
    key = await auth_api._client_ip(_through(PROXY_PEER))
    assert resolver.hosts == [f"{renamed_proxy}."], (
        f"вход спросил о прокси {resolver.hosts}, а настройка назвала {renamed_proxy!r}"
    )
    assert key == CLIENT, f"заголовок прокси, названного настройкой, не прочитан: {key}"


async def test_an_unresolved_proxy_name_does_not_stop_the_api_from_starting(
    resolver: Resolver,
    renamed_proxy: str,
    proxy_log: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Имя прокси, которого нет, — строка журнала, а не отказ старта ``api``.

    Отказ старта при неразрешённом имени (вторая альтернатива ``D-11-46`` п. 4) отвергнут
    решением владельца: ``web`` в поставке ждёт ``api`` (``depends_on``), и ``api``, ждущий
    имени ``web``, не поднялся бы никогда. Вместо отказа — ключ адресом соединения и строка
    ``auth.proxy.unresolved``, называющая имя из настройки.
    """
    resolver.failing = True
    monkeypatch.setenv("CORECRM_DATABASE_URL", "")
    monkeypatch.setattr(deps, "_database", None)
    get_settings.cache_clear()
    application = create_app()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, client=(PROXY_PEER, 40000))
        async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
            health = await http.get("/healthz")
            refused = await http.post(
                "/api/auth/login",
                json={"email": "nobody@example.test", "password": "мимо"},
                headers={"Origin": ORIGIN, "X-Real-IP": CLIENT},
            )
    assert health.status_code == 200, f"api с неразрешённым именем прокси не поднялся: {health}"
    assert refused.status_code == 503, refused.text  # база не поднята — дальше вход не идёт
    unresolved = [line for line in proxy_log if line["event"] == "auth.proxy.unresolved"]
    assert [line["host"] for line in unresolved] == [f"{renamed_proxy}."], proxy_log


# ---------------------------------------------------------------------------
# RUNBOOK называет числа входа и обе настройки поставки
# ---------------------------------------------------------------------------

RUNBOOK: Final = Path(__file__).resolve().parents[3] / "docs" / "RUNBOOK.md"
LOGIN_SECTION: Final = "## Вход: пределы попыток и прокси поставки"


def _runbook_section(heading: str) -> str:
    lines = RUNBOOK.read_text("utf-8").splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == heading]
    assert len(starts) == 1, f"раздела «{heading[3:]}» в RUNBOOK не один: {len(starts)}"
    tail = lines[starts[0] + 1 :]
    end = next((index for index, line in enumerate(tail) if line.startswith("## ")), len(tail))
    return "\n".join(tail[:end])


def test_the_runbook_names_the_login_numbers_their_price_and_both_delivery_settings() -> None:
    """Оператор узнаёт числа входа и их цену из RUNBOOK, и числа там — числа кода.

    Числа выводятся из констант ``api/auth.py``: правка числа без правки RUNBOOK краснеет
    здесь. Цена Docker Desktop (RESEARCH Q6) названа словами: все браузеры приходят адресом
    шлюза, и «2 на адрес» там — «2 на установку».
    """
    section = _runbook_section(LOGIN_SECTION)
    window = int(auth_api.THROTTLE_WINDOW_SECONDS)
    expected = [
        f"{auth_api.MAX_FAILED_ATTEMPTS} неудач за {window} с",
        f"{auth_api.MAX_FAILED_ATTEMPTS_PER_ADDRESS} неудач за {window} с",
        f"{auth_api.MAX_CONCURRENT_PER_ADDRESS} из {auth_api.LOGIN_ADMISSION}",
        f"Retry-After: {auth_api.LOGIN_BUSY_RETRY_SECONDS}",
        "Docker Desktop",
        "адресом шлюза",
        f"«{auth_api.MAX_CONCURRENT_PER_ADDRESS} на установку»",
        PROXY_SETTING,
        "CORECRM_API_BIND_ADDR",
        "127.0.0.1",
        "auth.proxy.unresolved",
    ]
    missing = [phrase for phrase in expected if phrase not in section]
    assert not missing, f"раздел RUNBOOK «{LOGIN_SECTION[3:]}» не называет: {missing}"
