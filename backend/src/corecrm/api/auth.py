"""Вход, выход и «кто я» (ACCESS-01, ASVS V2/V3/V13).

Три свойства, ради которых модуль устроен именно так:

1. **Форма входа не является списком учёток.** Несуществующая почта и неверный
   пароль дают один статус, одно тело и сопоставимое время: хеш проверяется даже
   тогда, когда проверять нечего (:data:`~corecrm.adapters.security.passwords.DUMMY_HASH`).
   Текст ошибки объявлен **ровно один раз** — :data:`LOGIN_FAILED`; второе
   объявление означало бы, что где-то он может разойтись.
2. **Идентификатор сессии меняется при каждом входе.** Все прежние сессии
   человека отзываются до выдачи новой. Иначе токен, заранее подсунутый жертве,
   становится действующим ровно в тот момент, когда она вошла.
3. **Небезопасные методы проверяют ``Origin``.** ``SameSite=Lax`` — первый
   рубеж, но он про cookie, а не про запрос, и его семантика различается между
   браузерами. Проверка ``Origin`` — второй рубеж, дешёвый и независимый.
4. **Пароль выбирает учётку** (решение владельца по ``D-11-12``, 2026-11-04,
   план ``11-21``). Почта уникальна per-tenant, форма тенант не спрашивает,
   значит одной почте соответствует несколько учёток — и администратор любого
   контура может завести у себя почту человека соседнего. Вход сверяет пароль
   со ВСЕМИ учётками почты фиксированным числом проверок
   (:data:`LOGIN_HASH_CHECKS`); одно совпадение — вход, несколько — вопрос о
   контуре (409 :class:`ContourChoice`), и только ПОСЛЕ верного пароля.

Троттлинг перебора живёт в памяти процесса. Это честное ограничение, а не
заглушка: контур фазы 1 — один процесс API (``compose.yaml``), и общего
хранилища счётчиков в нём нет. Когда появится вторая реплика, счётчик обязан
переехать в Postgres — до тех пор он работает ровно так, как написано.
"""

from __future__ import annotations

import asyncio
import socket
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from corecrm.adapters.security.passwords import (
    DUMMY_HASH,
    hash_password,
    needs_rehash,
    verify_password,
)
from corecrm.adapters.security.sessions import IDLE_TTL, SESSION_COOKIE, LoginCandidate
from corecrm.api.deps import (
    ActorProfile,
    Session,
    current_token,
    get_database,
    get_session_store,
    load_actor,
    service_actor,
)
from corecrm.app.context import current_actor
from corecrm.app.layer import tool_labels_catalog
from corecrm.app.queries.agent_runs import agent_identity
from corecrm.app.queries.tenant_theme import TenantThemeFacts, tenant_theme
from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = [
    "CONTOUR_CHOICE",
    "CROSS_SITE_REJECTED",
    "LOGIN_FAILED",
    "LOGIN_HASH_CHECKS",
    "AccentPair",
    "ContourChoice",
    "ContourOption",
    "TenantAccent",
    "TenantLogoRef",
    "close_login_gate",
    "confirmed_accounts",
    "open_login_gate",
    "require_same_site",
    "reset_login_throttle",
    "router",
]

log = get_logger("corecrm.auth")

router = APIRouter(tags=["auth"])

#: Единый текст отказа на входе. UI берёт свою копию из ``frontend/src/lib/copy.ts``
#: (константа ``LOGIN_FAILED``) и тоже ровно одну — правило «пустая выдача и
#: выдача, опустошённая правами, дают дословно одинаковый текст» выполнимо только
#: при одном источнике строки.
LOGIN_FAILED: Final = "Неверная почта или пароль"

#: Отказ на межсайтовом запросе. Не называет проверку — знать, какой именно
#: рубеж сработал, атакующему незачем.
CROSS_SITE_REJECTED: Final = "Запрос отклонён"

#: Отказ при переборе. Текст нейтральный: он не сообщает, существует ли учётка.
TOO_MANY_ATTEMPTS: Final = "Слишком много попыток входа. Повторите позже"

#: Сколько неудач по паре (адрес, логин) допускается в окне.
MAX_FAILED_ATTEMPTS: Final = 10

#: Ширина окна в секундах.
THROTTLE_WINDOW_SECONDS: Final = 300.0

#: Сколько проверок argon2id стоит КАЖДАЯ попытка входа — и потолок числа
#: учёток одной почты, при котором вход работает (``D-11-12``, план ``11-21``).
#:
#: **Число — выбор с ценой, и цена записана рядом.** Несколько контуров одной
#: почты — законный случай (консультант, обслуживающий несколько контуров одной
#: поставки); четыре — потолок, за которым это уже повод для разговора с
#: оператором. Но платит за потолок КАЖДАЯ попытка, в том числе анонимная:
#: медиана одного ``verify_password`` на целевом боксе — ≈150 мс (по 20 вызовов,
#: пять серий 2026-11-04: 150.0 / 150.2 / 150.5 / 118.0 / 150.5 мс; умолчания
#: ``argon2-cffi`` 25.1: ``time_cost=3``, ``memory_cost`` 64 МиБ,
#: ``parallelism=4``), то есть ≈600 мс ЦП на попытку против прежних ≈150 (четыре
#: подряд — 602.5 мс). Перебор РАЗНЫХ почт порог пары ``(ip, почта)`` не видит
#: (``T-11-21-07``); его держит бюджет адреса поверх всех почт
#: (:data:`MAX_FAILED_ATTEMPTS_PER_ADDRESS`), а цену всей установки — допуск входа
#: (:data:`LOGIN_ADMISSION`), оба с WR-203 ревью фазы 11.
LOGIN_HASH_CHECKS: Final = 4

#: Текст ответа выбора контура (409). Для клиентов API: экран входа говорит
#: строками ``copy.ts`` (``LOGIN_CONTOUR_QUESTION``) и это тело не печатает —
#: принцип одного источника строки, тот же, что у :data:`LOGIN_FAILED`.
CONTOUR_CHOICE: Final = (
    "Почта и пароль подходят к нескольким контурам: повторите вход с полем contour"
)

#: Сколько сверок пароля входа идёт одновременно (WR-01 ревью фазы 11). Каждая —
#: :data:`LOGIN_HASH_CHECKS` argon2id подряд (≈600 мс ЦП, до 64 МиБ на проверку),
#: и до правки они шли в ОБЩЕМ пуле ``asyncio.to_thread`` — том же, откуда берут
#: потоки ``Argon2Passwords.hash`` (``user.create``) и прочие вызовы процесса API.
#: Поток анонимных входов занимал его целиком, на боксе, где 6.5 ГБ отданы модели.
#: Теперь у сверки свой исполнитель на два потока: он не занимает ни общего пула, ни
#: памяти сверх двух сверок, а сколько попыток его ждёт, ограничивает
#: :data:`LOGIN_ADMISSION`.
LOGIN_VERIFY_WORKERS: Final = 2

#: Сколько попыток входа допущено к поиску учёток и сверке разом — идущие и ждущие
#: потока (WR-203 ревью фазы 11). До правки очередь исполнителя была НЕОГРАНИЧЕННОЙ:
#: поток около трёх анонимных попыток в секунду (≈600 мс ЦП каждая, два потока)
#: ставил в неё вход каждого человека ЛЮБОГО контура, nginx отвечал 504 через
#: ``proxy_read_timeout``, а API сверял брошенные попытки и после атаки. Сверх допуска —
#: сразу 503 :data:`LOGIN_BUSY` без поиска и без сверки; ожидание допущенной попытки —
#: не больше четырёх сверок на поток, ≈2.4 с. Доля одного адреса в допуске ограничена
#: отдельно — :data:`MAX_CONCURRENT_PER_ADDRESS`.
LOGIN_ADMISSION: Final = 4 * LOGIN_VERIFY_WORKERS

#: Через сколько секунд повторить вход после отказа перегрузки (``Retry-After``).
LOGIN_BUSY_RETRY_SECONDS: Final = 5

#: Отказ перегрузки. Нейтральный, как :data:`TOO_MANY_ATTEMPTS`: не говорит, чьи
#: попытки заняли сверку.
LOGIN_BUSY: Final = "Вход сейчас занят проверкой других попыток. Повторите через несколько секунд"

#: Сколько неудач с ОДНОГО адреса по ВСЕМ почтам допускается в окне (WR-203). Порог
#: пары ``(адрес, почта)`` случайную почту не видит — каждая почта новый ключ, — и один
#: клиент сверял бы пароли чужих почт без счёта.
#:
#: **Число — суждение владельца 2026-11-28, не замер** (``D-11-46`` п. 1, критерий 13
#: § Phase 12.1; было ``3 * MAX_FAILED_ATTEMPTS`` = 30). **Цена в обе стороны.** Люди за
#: ОДНИМ адресом (NAT офиса; Docker Desktop, где все браузеры приходят адресом шлюза;
#: обратный прокси заказчика перед ``web``) делят бюджет: сто неудач любого из них — или
#: постороннего за тем же адресом — запирают вход всем им до конца окна (429, в том числе
#: с верным паролем); тридцать запирали втрое раньше. Платой за сто — сто паролей РАЗНЫХ
#: почт, которые один адрес сверит за окно, ≈60 с ЦП (:data:`LOGIN_HASH_CHECKS`), а не 18.
#: Долю допуска, которую адрес занимает, держит не бюджет, а
#: :data:`MAX_CONCURRENT_PER_ADDRESS`.
MAX_FAILED_ATTEMPTS_PER_ADDRESS: Final = 100

#: Сколько попыток с ОДНОГО адреса допущено к поиску учёток и сверке разом (``IN-305``).
#: Без предела один адрес занимал все :data:`LOGIN_ADMISSION` разрешений, и вход людей
#: всех контуров получал 503 :data:`LOGIN_BUSY`, пока сверялись его попытки: бюджет адреса
#: ограничивал лишь длительность (30 неудач — около 9 с общего 503 за окно), а не долю.
#:
#: **Число — суждение владельца 2026-11-28, не замер** (критерий 13 § Phase 12.1). С ним
#: весь допуск держат не меньше четырёх адресов разом. **Цена (``12.1-RESEARCH.md``
#: § Q6):** где адрес клиента не сохраняется — Docker Desktop (все браузеры приходят
#: адресом шлюза), возможно rootless Docker, NAT офиса, обратный прокси заказчика перед
#: ``web`` — «2 на адрес» значит «2 на всю установку»: третий человек, нажавший «Войти»
#: в ту же секунду (сверка ≈600 мс), получает 503 «вход занят» с ``Retry-After``
#: :data:`LOGIN_BUSY_RETRY_SECONDS` с — очереди сверх допуска нет. Две попытки адреса
#: могут занять оба потока сверки (:data:`LOGIN_VERIFY_WORKERS`): прочие допущенные ждут
#: их, но отказа не получают.
MAX_CONCURRENT_PER_ADDRESS: Final = 2


@dataclass
class _LoginGate:
    """Исполнитель сверки и счёт допущенных попыток — живут, пока живёт приложение.

    ``admitted`` — допущено сейчас всего (предел :data:`LOGIN_ADMISSION`); ``by_address`` —
    допущено сейчас с каждого адреса (предел :data:`MAX_CONCURRENT_PER_ADDRESS`,
    ``IN-305``). Адрес без допущенных попыток из словаря уходит: словарь не растёт числом
    адресов, когда-либо входивших.
    """

    pool: ThreadPoolExecutor
    admitted: int = 0
    by_address: dict[str, int] = field(default_factory=dict)

    def admit(self, address: str) -> bool:
        """Проверить оба предела и счесть попытку — один синхронный шаг без ``await``.

        Форма :func:`_reserve`: две попытки одного адреса не увидят свободным одно и то же
        последнее место. ``False`` — места нет, счёт не тронут.
        """
        if (
            self.admitted >= LOGIN_ADMISSION
            or self.by_address.get(address, 0) >= MAX_CONCURRENT_PER_ADDRESS
        ):
            return False
        self.admitted += 1
        self.by_address[address] = self.by_address.get(address, 0) + 1
        return True

    def dismiss(self, address: str) -> None:
        """Вернуть разрешение — общее и адреса — на любом исходе допущенной попытки."""
        self.admitted -= 1
        left = self.by_address.get(address, 0) - 1
        if left > 0:
            self.by_address[address] = left
        else:
            self.by_address.pop(address, None)


def _new_gate() -> _LoginGate:
    return _LoginGate(
        ThreadPoolExecutor(max_workers=LOGIN_VERIFY_WORKERS, thread_name_prefix="login-verify")
    )


#: Исполнитель приложения. Заводит lifespan API (:func:`open_login_gate`).
_gate: _LoginGate | None = None


def open_login_gate() -> None:
    """Завести исполнитель сверки — lifespan API, при старте."""
    global _gate
    close_login_gate()
    _gate = _new_gate()


def close_login_gate() -> None:
    """Погасить исполнитель сверки — lifespan API, при остановке (WR-203).

    Ждущие сверки снимаются (``cancel_futures``), идущие — их не больше
    :data:`LOGIN_VERIFY_WORKERS` — доживают сами. До правки исполнитель был модульным и
    не гасился нигде: выходной хук ``concurrent.futures`` держал ``docker stop``, пока
    очередь не опустеет, и контейнер уходил по SIGKILL.
    """
    global _gate
    if _gate is not None:
        _gate.pool.shutdown(wait=False, cancel_futures=True)
        _gate = None


def _login_gate() -> _LoginGate:
    """Исполнитель приложения; без lifespan (приложение, поднятое мимо него) — свой."""
    global _gate
    if _gate is None:
        _gate = _new_gate()
    return _gate


#: (ip, почта) → отметки неудач и занятых слотов внутри окна.
_failed_attempts: dict[tuple[str, str], list[float]] = {}

#: ip → отметки неудач и занятых слотов по ВСЕМ почтам внутри окна (WR-203).
_address_attempts: dict[str, list[float]] = {}


def _trusted_proxy_host() -> str:
    """Имя сервиса поставки, которому API ВЕРИТ заголовок ``X-Real-IP`` (WR-201 ревью фазы 11).

    **Настройка поставки, а не константа** (критерий 13 § Phase 12.1, ``D-11-46`` п. 4):
    ``CORECRM_TRUSTED_PROXY_HOST``, умолчание ``web.`` — сервис ``web`` из ``compose.yaml``;
    его nginx ставит заголовок сам, из ``$remote_addr``, ЗАМЕНЯЯ присланный клиентом
    (``deploy/nginx.conf``). Оверрайд заказчика, переименовавший ``web``, называет новое
    имя переменной, а не правкой скелета. От любого другого собеседника заголовок — слова
    клиента: порт API, опубликованный мимо nginx (``CORECRM_API_BIND_ADDR``, умолчание
    ``127.0.0.1``), приходит своим адресом. Имя, а не адрес: адрес ``web`` меняется при
    пересоздании контейнера (``D-11-45``), имя — нет.

    **Имя абсолютное — с точкой** (WR-302 ревью фазы 11, итерация 3). В контейнере
    ``resolv.conf`` несёт ``ndots:0`` и ``search`` хоста: когда встроенный DNS Docker
    имени не знает, glibc спросил бы ``web.<домен заказчика>``, и узел ЛВС с таким именем
    стал бы доверенным прокси. Точку ставит настройка (``Settings.trusted_proxy_host``),
    встроенный DNS отвечает на ``web.`` так же, как на ``web``.

    **Неразрешённое имя старт не останавливает** (решение владельца, критерий 13): ``web``
    ждёт ``api`` (``depends_on``), и ``api``, ждущий имени ``web``, не поднялся бы никогда.
    Что значит неудача для ключа — докстрока :func:`_refresh_proxy`.
    """
    return get_settings().trusted_proxy_host


#: Сколько секунд держится разрешённый адрес прокси. Разрешение нужно только запросу с
#: ``X-Real-IP``; без кэша поток попыток входа был бы потоком запросов к DNS контура.
TRUSTED_PROXY_TTL_SECONDS: Final = 10.0

#: Сколько секунд держится НЕУДАЧА разрешения (WR-302). Коротко: пока она держится, люди
#: за nginx, которых прокси ещё ни разу не представил, делят ключ адреса ``web``; и
#: всё-таки не ноль, чтобы при сбое DNS каждый вход не ставил новое разрешение.
TRUSTED_PROXY_RETRY_SECONDS: Final = 1.0

#: Сколько секунд вход ждёт разрешения имени прокси (WR-302). Встроенный DNS Docker
#: отвечает за миллисекунды; имя, которого он не знает, уходит на резолвер хоста, а в
#: закрытом контуре это тайм-ауты glibc (``timeout:5``, ``attempts:2``). Вызов, не
#: уложившийся в срок, — неудача; сам он доживает в потоке, и нового, пока он идёт, нет.
TRUSTED_PROXY_RESOLVE_SECONDS: Final = 1.0

#: Часы кэша прокси. Имя модуля, а не ``time.monotonic`` напрямую: узел срока неудачи
#: двигает их, не двигая часы цикла событий.
_clock = time.monotonic

#: (до какого момента верно, адреса прокси). ``None`` — ещё не разрешали.
_trusted_proxy: tuple[float, frozenset[str]] | None = None

#: Адреса последнего УДАЧНОГО разрешения. Неудача их не забывает (WR-302).
_known_proxy: frozenset[str] = frozenset()

#: Обновление кэша, которое идёт сейчас, — одно на всех ждущих (WR-302).
_refreshing: asyncio.Task[frozenset[str]] | None = None

#: Сам вызов ``getaddrinfo`` в потоке исполнителя. Переживает обновление, отрезанное по
#: сроку, и пока он идёт, следующее обновление ждёт его же: поток на разрешение один.
_lookup: asyncio.Future[frozenset[str]] | None = None


def reset_login_throttle() -> None:
    """Обнулить счётчики и кэш адреса прокси. Нужен тестам, чтобы они не зависели друг от друга."""
    global _trusted_proxy, _known_proxy, _refreshing, _lookup
    _failed_attempts.clear()
    _address_attempts.clear()
    _trusted_proxy = None
    _known_proxy = frozenset()
    _refreshing = None
    _lookup = None


def _resolve_proxy(host: str) -> frozenset[str]:
    """Адреса имени — в потоке исполнителя: ``getaddrinfo`` блокирует."""
    found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return frozenset(str(item[4][0]) for item in found)


async def _refresh_proxy() -> frozenset[str]:
    """Одно разрешение :func:`_trusted_proxy_host` на всех ждущих — со сроком и громкой неудачей.

    **Ключ при неудаче — выбор с ценой (WR-302, ``D-11-46`` п. 4).** Неудача после удачи
    оставляет адреса, которые уже разрешались: адрес ``web`` меняется только при
    пересоздании контейнера, а сбой DNS этого не означает. Иначе каждый сбой сводил бы
    всех людей за nginx к одному ключу: бюджет адреса
    (:data:`MAX_FAILED_ATTEMPTS_PER_ADDRESS`) кого угодно запирал бы вход всей установке,
    а предел одновременных попыток адреса (:data:`MAX_CONCURRENT_PER_ADDRESS`) пускал бы
    к сверке двоих на всех. Оставленный адрес — адрес сети контура, а не внешнего
    клиента: прямой порт API приходит адресом шлюза или самого клиента, поэтому WR-201
    он не открывает.
    Имя, не разрешившееся НИ РАЗУ (сервис переименован, а настройка
    ``CORECRM_TRUSTED_PROXY_HOST`` — нет), не открывает ничего: ключом остаётся адрес
    соединения, и это видно строкой ``auth.proxy.unresolved`` с именем из настройки на
    каждой неудаче, а не молча.
    """
    global _trusted_proxy, _known_proxy, _lookup
    host = _trusted_proxy_host()
    loop = asyncio.get_running_loop()
    if _lookup is None or _lookup.done() or _lookup.get_loop() is not loop:
        _lookup = loop.run_in_executor(None, _resolve_proxy, host)
    try:
        async with asyncio.timeout(TRUSTED_PROXY_RESOLVE_SECONDS):
            addresses = await asyncio.shield(_lookup)
    except (OSError, TimeoutError) as failed:
        log.warning(
            "auth.proxy.unresolved",
            host=host,
            reason=str(failed) or f"нет ответа за {TRUSTED_PROXY_RESOLVE_SECONDS} с",
            kept=sorted(_known_proxy),
            retry_seconds=TRUSTED_PROXY_RETRY_SECONDS,
        )
        _trusted_proxy = (_clock() + TRUSTED_PROXY_RETRY_SECONDS, _known_proxy)
        return _known_proxy
    _known_proxy = addresses
    _trusted_proxy = (_clock() + TRUSTED_PROXY_TTL_SECONDS, addresses)
    return addresses


async def _trusted_proxy_addresses() -> frozenset[str]:
    """Адреса :func:`_trusted_proxy_host` — разрешённые в сети контура, с кэшем.

    Удача держится :data:`TRUSTED_PROXY_TTL_SECONDS`, неудача —
    :data:`TRUSTED_PROXY_RETRY_SECONDS`; что значит неудача для ключа — докстрока
    :func:`_refresh_proxy`. Входы, пришедшие во время обновления, ждут ОДНО обновление, и
    не дольше :data:`TRUSTED_PROXY_RESOLVE_SECONDS` (WR-302): до правки каждый ставил своё
    разрешение в общий исполнитель, без срока.
    """
    global _refreshing
    cached = _trusted_proxy
    if cached is not None and _clock() < cached[0]:
        return cached[1]
    loop = asyncio.get_running_loop()
    if _refreshing is None or _refreshing.done() or _refreshing.get_loop() is not loop:
        _refreshing = loop.create_task(_refresh_proxy())
    return await asyncio.shield(_refreshing)


async def _client_ip(request: Request) -> str:
    """Адрес клиента для ключа троттлинга: ``X-Real-IP`` — только от прокси поставки.

    WR-01 ревью фазы 11. Перед API стоит nginx (``deploy/nginx.conf``): он ставит
    ``X-Real-IP`` сам, из ``$remote_addr``, ЗАМЕНЯЯ присланный клиентом, а к
    ``X-Forwarded-For`` лишь ДОПИСЫВАЕТ адрес (``$proxy_add_x_forwarded_for``).
    Первый элемент XFF поэтому пишет клиент, и ключ, взятый из него, менялся на
    каждом запросе — перебор пароля одной почты не упирался ни во что.

    WR-201: тот же довод верен и для ``X-Real-IP``, когда его прислал НЕ nginx. Порт
    API публикуется и мимо nginx (с плана ``12.1-19`` — своей ``CORECRM_API_BIND_ADDR``,
    умолчание ``127.0.0.1``), и клиент, дошедший до API напрямую, писал заголовок сам —
    новый на каждом запросе. Поэтому заголовок
    читается, только когда собеседник — :func:`_trusted_proxy_host`; иначе ключ —
    адрес соединения, которого клиент не выбирает. Каков ключ, когда имя прокси не
    разрешилось, — :func:`_refresh_proxy` (WR-302).
    """
    peer = request.client.host if request.client else "unknown"
    real = request.headers.get("x-real-ip", "").strip()
    if real and peer in await _trusted_proxy_addresses():
        return real
    return peer


async def _throttle_key(request: Request, email: str) -> tuple[str, str]:
    return (await _client_ip(request), email.strip().lower())


def _live[K](marks: dict[K, list[float]], key: K) -> list[float]:
    """Отметки ключа внутри окна. Заодно вычищает отметки, вышедшие из окна."""
    horizon = time.monotonic() - THROTTLE_WINDOW_SECONDS
    attempts = [moment for moment in marks.get(key, []) if moment > horizon]
    if attempts:
        marks[key] = attempts
    else:
        marks.pop(key, None)
    return attempts


def _is_throttled(key: tuple[str, str]) -> bool:
    """Исчерпан ли порог почты или бюджет адреса: неудачи и занятые слоты."""
    return (
        len(_live(_failed_attempts, key)) >= MAX_FAILED_ATTEMPTS
        or len(_live(_address_attempts, key[0])) >= MAX_FAILED_ATTEMPTS_PER_ADDRESS
    )


def _reserve(key: tuple[str, str]) -> float | None:
    """Занять слот попытки ДО сверки пароля (WR-202 ревью фазы 11). ``None`` — порог исчерпан.

    Проверка и запись — один синхронный шаг без ``await`` между ними, то есть один шаг
    событийного цикла: две попытки одной почты не увидят свободным один и тот же
    последний слот. До правки неудача записывалась ПОСЛЕ сверки, все попытки,
    вставшие в её очередь, проходили проверку при одном и том же счёте, и размер
    окна «проверил → записал» выбирал атакующий числом соединений.

    Слот попытки, которая паролем не ошиблась (вход, вопрос о контуре, отказ до
    сверки), снимает :func:`_release`. Неудача пароля оставляет его — это и есть
    запись неудачи.
    """
    if _is_throttled(key):
        return None
    moment = time.monotonic()
    _failed_attempts.setdefault(key, []).append(moment)
    _address_attempts.setdefault(key[0], []).append(moment)
    return moment


def _drop[K](marks: dict[K, list[float]], key: K, moment: float) -> None:
    attempts = marks.get(key)
    if attempts is not None and moment in attempts:
        attempts.remove(moment)
        if not attempts:
            marks.pop(key, None)


def _release(key: tuple[str, str], moment: float) -> None:
    """Снять слот попытки, которая не была неудачей пароля, — у почты и у адреса."""
    _drop(_failed_attempts, key, moment)
    _drop(_address_attempts, key[0], moment)


def _forget_failures(key: tuple[str, str]) -> None:
    """Успешный вход обнуляет счётчик почты: считаются провалы, а не попытки.

    Бюджет АДРЕСА успех не обнуляет: иначе клиент со своей учёткой обнулял бы его
    входом между догадками к чужим почтам.
    """
    _failed_attempts.pop(key, None)


def _same_site(request: Request) -> bool:
    """Пришёл ли небезопасный запрос со своей же поверхности.

    Сравнивается **хост** источника с хостом запроса, без порта. Порт опущен
    сознательно: ``SameSite`` в браузерах тоже его не различает, поэтому
    требование совпадения портов не добавило бы защиты, зато ломало бы
    dev-контур, где UI отвечает на 8080, а API — на 8000.

    Отсутствие ``Origin`` считается допустимым: заголовок ставит браузер, и на
    межсайтовом ``POST`` он ставит его всегда. Не-браузерный клиент (``curl``,
    скрипт поставки, тест) заголовка не шлёт и CSRF не подвержен по построению.
    """
    origin = request.headers.get("origin")
    if not origin:
        return True
    source = urlsplit(origin).hostname
    target = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    expected = urlsplit(f"//{target}").hostname
    return bool(source) and source == expected


def require_same_site(request: Request) -> None:
    """Отклонить межсайтовый небезопасный запрос.

    Публична намеренно: тот же рубеж нужен единственной поверхности записи
    (``POST /api/commands/{name}``, план 01-08), а вторая реализация той же
    проверки — это две реализации, которые разойдутся молча. Имя проверки в
    отказе не называется: знать, какой именно рубеж сработал, атакующему
    незачем.
    """
    if _same_site(request):
        return
    log.warning("auth.cross_site_rejected", origin=request.headers.get("origin"))
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CROSS_SITE_REJECTED)


class LoginRequest(BaseModel):
    """Тело входа. Роли нет, тенант — только ответом на вопрос сервера.

    На обычном пути полей два: тенант определяется по почте и паролю.
    ``contour`` уходит только тогда, когда сервер ответил выбором (409
    :class:`ContourChoice`): человек с одним паролем в нескольких контурах
    называет, в какой войти, и выбор проходит ту же сверку пароля заново.
    """

    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    contour: uuid.UUID | None = Field(
        default=None,
        description=(
            "Контур, в который войти: идентификатор из ответа выбора (409). На обычном "
            "пути не передаётся; контур, где этот пароль не подтверждён, отвечает тем "
            "же отказом, что неизвестная почта"
        ),
    )


class ContourOption(BaseModel):
    """Один контур, где введённый пароль УЖЕ подтверждён."""

    contour_id: uuid.UUID
    name: str


class ContourChoice(BaseModel):
    """Ответ 409 входа: пароль подошёл к нескольким контурам, вход спрашивает который.

    В список попадают ТОЛЬКО совпавшие учётки — после сверки пароля, а не все
    строки почты: постороннему, не знающему пароля, вопрос не задаётся вовсе, и
    оракула существования почты в чужих контурах нет. Имя каждого контура
    прочитано сессией совпавшей учётки (тем же ``agent_identity``, что у
    ``GET /api/me``), а не definer-резолвером: тот возвращает минимум полей
    (``test_db_guards.SECURITY_DEFINER_FUNCTIONS``), и расширить его именем
    значило бы выдать процессу имена ВСЕХ контуров почты ДО проверки пароля.
    """

    detail: str
    contours: list[ContourOption]


class AccentPair(BaseModel):
    """Акцент одной темы: цвет и текст на нём, ``#rrggbb`` строчными (P12-04, P12-26)."""

    accent: str
    accent_foreground: str


class TenantAccent(BaseModel):
    """Акцент контура — обе темы сразу: четыре значения задаются вместе (P12-05)."""

    light: AccentPair
    dark: AccentPair


class TenantLogoRef(BaseModel):
    """Адрес и стороны логотипа. Байты отдаёт ``GET /api/tenant/logo?v={sha256}`` (P12-15).

    ``width`` и ``height`` — пиксели из заголовка файла, прочитанные при записи; правило
    записи гарантирует ``1 ≤ width / height ≤ 10`` (P12-14).
    """

    sha256: str
    width: int
    height: int


class ToolLabel(BaseModel):
    """Подписи команды слоя заказчика — словами слоя (UI-SPEC P12-19).

    ``action`` — глагол действия («Проверить лимит клиента»), ``feed`` — существительное
    строки ленты со строчной («проверка лимита»). Обе объявляет сама команда слоя
    (``Meta.action_label`` / ``Meta.feed_label``); без них загрузчик её не регистрирует.
    """

    action: str
    feed: str


def _accent_of(facts: TenantThemeFacts) -> TenantAccent | None:
    accent = facts.accent
    if accent is None:
        return None
    return TenantAccent(
        light=AccentPair(
            accent=accent.accent_light, accent_foreground=accent.accent_foreground_light
        ),
        dark=AccentPair(accent=accent.accent_dark, accent_foreground=accent.accent_foreground_dark),
    )


def _logo_of(facts: TenantThemeFacts) -> TenantLogoRef | None:
    logo = facts.logo
    if logo is None:
        return None
    return TenantLogoRef(sha256=logo.sha256, width=logo.width, height=logo.height)


class Me(BaseModel):
    """Кто вошёл и что ему можно.

    Набор прав отдаётся наружу намеренно: интерфейс обязан не показывать
    кнопку, которой всё равно не даст воспользоваться сервер. Это подсказка
    интерфейсу, а не разрешение: решение принимает ``require_capability``.

    **Имя контура отдаётся затем, чтобы человек с двумя открытыми вкладками
    браузера различал контуры БЕЗ догадки** (``11-UI-SPEC`` § Достройка A:
    верхняя панель отвечает на вопрос «в каком я контуре»). Это идентичность
    сессии, а не данные клиента: имя видно только вошедшему и только своё — на
    экране входа его нет, потому что до входа тенанта не существует. Поле
    обязательное и ``null`` не допускает: сессии без тенанта не бывает по
    построению, и ``null`` здесь означал бы ветку клиента, которая не выполнится
    никогда. Значение — то же, что строка «Тенант» вкладки «Агент»
    (``GET /api/agent/status``, ``AgentWho.tenant_name``): одно имя в двух
    местах — один факт, отвечающий на два вопроса, и узел
    ``test_health_api.py`` утверждает, что ручки не расходятся.

    **Тема контура — ``accent`` и ``logo``, два ключа рядом с именем** (план
    ``12-09``, UI-SPEC фазы 12 § «Данные, которые UI обязан получить»). Тема — тоже
    идентичность сессии: браузер красит оболочку тем контуром, в который вошёл, и
    читает её ТОЙ ЖЕ сессией, что имя, — второй ручки за тем же фактом нет. Ключи
    обязательные и допускают ``null`` (правило ``SystemVersion``): ``null`` —
    «акцента нет, действует акцент скелета» и «логотипа нет, в слоте вордмарк».
    Ключей два, а не один ``theme | null``: у одного «темы нет» было бы два
    представления, а акцент и логотип задаются независимо. Темы НЕТ там, где нет
    сессии: ни в ответе 409 выбора контура, ни в анонимной ``/api/system/version``
    (решение B2 — бренд до входа был бы оракулом существования контура).
    Новая тема видна после следующего чтения сессии (P12-15).

    **Подписи команд слоя заказчика — ``tool_labels``, каталог на ВСЮ установку**
    (план ``12-14``, UI-SPEC P12-19). Ключ обязательный и всегда есть; у скелета без
    слоя — ``{}``. Каталог один на установку, а не на включённые контуру инструменты, —
    решение владельца «подписи инструментов слоя видны всем тенантам установки»:
    инструмент, выключенный после использования, иначе исчез бы из исторической ленты, а
    ветка «подписи нет» для команды слоя недостижима по построению. Подпись — слово
    действия, а не данные клиента: контур, которому инструмент не включён, узнаёт только
    глагол, который установка умеет (T-12-14-03, accept). Браузер ищет подпись одной
    функцией на все места P12-19 — сначала словарь скелета ``copy.ts``, затем этот
    каталог; первая кнопка ряда предложения инструмента слоя берёт ``action``
    (``D-12-17``). Читается ``tool_labels_catalog()`` — через единственный вход реестра
    слоя, в транзакцию не ходит.
    """

    user_id: uuid.UUID
    email: str
    display_name: str
    role: str | None
    capabilities: list[str]
    tenant_name: str
    accent: TenantAccent | None
    logo: TenantLogoRef | None
    tool_labels: dict[str, ToolLabel]


def _set_session_cookie(response: Response, token: str) -> None:
    """Положить токен в cookie с тремя флагами.

    ``Secure`` выставляется безусловно, включая dev-контур: браузеры считают
    ``http://localhost`` защищённым контекстом и такую cookie принимают, а
    условный флаг означал бы, что в разработке проверяется не то, что поедет
    заказчику.
    """
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(IDLE_TTL.total_seconds()),
        path="/",
        httponly=True,
        secure=True,
        samesite="lax",
    )


def confirmed_accounts(
    candidates: Sequence[LoginCandidate], password: str
) -> tuple[LoginCandidate, ...]:
    """Учётки, чей пароль подтверждён, — ровно :data:`LOGIN_HASH_CHECKS` проверок, всегда.

    По одной проверке на каждый из первых ``LOGIN_HASH_CHECKS`` слотов: хеш
    строки, если учётка активна и хеш у неё есть, иначе :data:`DUMMY_HASH`;
    пустые слоты добиваются тем же :data:`DUMMY_HASH`. Совпадение — только
    активная учётка с хешем, чья проверка дала «да»: слот неактивной или
    беспарольной учётки (служебная учётка агента) в совпадения не попадает ПО
    ПОСТРОЕНИЮ, а не потому, что фиктивный хеш не сошёлся, — открытый текст
    фиктивного хеша лежит в исходнике.

    Синхронная намеренно: вход зовёт её одной задачей своего ограниченного
    исполнителя (:data:`LOGIN_VERIFY_WORKERS`). Имя
    ``verify_password`` берётся из глобалей ЭТОГО модуля в момент вызова — узел
    счёта проверок подменяет именно его.
    """
    matched: list[LoginCandidate] = []
    for slot in range(LOGIN_HASH_CHECKS):
        candidate = candidates[slot] if slot < len(candidates) else None
        stored_hash = DUMMY_HASH
        usable: LoginCandidate | None = None
        if candidate is not None and candidate.is_active and candidate.password_hash is not None:
            stored_hash = candidate.password_hash
            usable = candidate
        if verify_password(stored_hash, password) and usable is not None:
            matched.append(usable)
    return tuple(matched)


async def _contour_name(account: LoginCandidate) -> str:
    """Имя контура совпавшей учётки — её собственной сессией, тем же запросом, что ``/api/me``."""
    actor = service_actor(account.tenant, account.user_id)
    async with get_database().unit_of_work(actor) as connection:
        identity = await agent_identity(connection)
    return identity.tenant_name


@router.post(
    "/api/auth/login",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ContourChoice,
            "description": "Пароль подошёл к нескольким контурам: повторите вход с полем contour",
        }
    },
)
async def login(request: Request, payload: LoginRequest) -> Response:
    """Вход по почте и паролю.

    Порядок шагов важен: сначала CSRF, потом троттлинг, потом допуск, потом поиск
    учёток — и только затем проверка хеша, которая выполняется **всегда**, даже
    когда учётки нет. Ранний выход по «нет такой почты» экономил бы 60 миллисекунд
    и отдавал бы список сотрудников любому желающему.

    **Троттлинг занимает слот ДО сверки** (WR-202 ревью фазы 11) — у пары (адрес,
    почта), :data:`MAX_FAILED_ATTEMPTS` за окно, и у адреса поверх всех почт,
    :data:`MAX_FAILED_ATTEMPTS_PER_ADDRESS` (WR-203); исчерпано — 429
    :data:`TOO_MANY_ATTEMPTS`. Неудача пароля слот оставляет, любой другой исход
    снимает: параллельные попытки не видят свободным один и тот же счёт. Адрес —
    ``X-Real-IP`` только от прокси поставки, иначе адрес соединения (WR-201).

    **Пароль выбирает учётку** (``D-11-12``, решение владельца 2026-11-04).
    Читатель отдаёт ВСЕ учётки почты, сверка (:func:`confirmed_accounts`) —
    ровно :data:`LOGIN_HASH_CHECKS` проверок при любом их числе. Исходы: ноль
    совпадений — 401 :data:`LOGIN_FAILED`; одно — вход этой учёткой; несколько и
    ``contour`` не назван — 409 :class:`ContourChoice` без cookie; ``contour``
    назван — вход ТОЛЬКО если он среди совпавших, иначе тот же 401, что у
    неизвестной почты. Ответ выбора неудачей не считается: пароль верный, и
    человек, отправивший форму второй раз, не должен упереться в 429.

    **Потолок.** Число проверок фиксировано, потому что время ответа иначе
    говорило бы, в скольких контурах заведена почта. Цена — столько проверок
    argon2id на КАЖДУЮ попытку, в том числе анонимную: ≈600 мс ЦП против ≈150
    (замер и довод — у :data:`LOGIN_HASH_CHECKS`).

    **Сверх потолка — громкий отказ, а не «проверить первые четыре».** Читатель
    зовётся с пределом на одну строку больше потолка; если строк больше, все
    ``LOGIN_HASH_CHECKS`` проверок идут против :data:`DUMMY_HASH` (время то же),
    ответ — 401, а в лог уходит ``auth.login.over_cap`` с числом строк и
    адресом, без почты. «Проверить первые четыре» сделало бы пятую учётку
    недостижимой без единого следа: владелец её ни разу не вошёл бы и не узнал
    почему. Отказ требует от злоумышленника прав администратора в
    ≥ ``LOGIN_HASH_CHECKS`` других контурах (``T-11-21-05``, принято).

    **Сверка — одной задачей своего исполнителя, вне цикла, и только с допуском.**
    Четыре argon2id в событийном цикле процесса API держали бы запросы ВСЕХ
    тенантов на время каждой попытки входа; ``argon2-cffi`` отпускает GIL на вызове
    C, и цикл в потоке свободен (довод CR-04, ``adapters/import_reader.py``, и
    ``Argon2Passwords``). Исполнитель свой и ограничен (:data:`LOGIN_VERIFY_WORKERS`,
    WR-01) и гаснет вместе с приложением. К поиску учёток и сверке допущено не
    больше :data:`LOGIN_ADMISSION` попыток разом; сверх — сразу 503
    :data:`LOGIN_BUSY` с ``Retry-After``, без сверки (WR-203): вход человека любого
    контура не стоит в очереди за чужими попытками. Пересчёт хеша после входа
    остаётся в ``to_thread`` — он бывает только после верного пароля.
    """
    require_same_site(request)

    key = await _throttle_key(request, payload.email)
    reserved = _reserve(key)
    if reserved is None:
        log.warning("auth.throttled", ip=key[0])
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=TOO_MANY_ATTEMPTS)

    keep = False
    try:
        return await _sign_in(payload, key, _login_gate())
    except HTTPException as refused:
        # Неудача пароля оставляет занятый слот — это и есть её запись (WR-202).
        keep = refused.status_code == status.HTTP_401_UNAUTHORIZED
        raise
    finally:
        if not keep:
            _release(key, reserved)


async def _sign_in(payload: LoginRequest, key: tuple[str, str], gate: _LoginGate) -> Response:
    """Тело входа после занятого слота: допуск, учётки, сверка, исходы — докстрока :func:`login`.

    Неудача пароля — ``HTTPException`` 401: по ней :func:`login` оставляет слот занятым.
    Отказ перегрузки — 503, и слот снимается: пароль не сверялся.

    Допуск держит два предела: :data:`LOGIN_ADMISSION` попыток разом на всё приложение и
    :data:`MAX_CONCURRENT_PER_ADDRESS` из них с одного адреса (``IN-305``, критерий 13
    § Phase 12.1) — один адрес не держит допуск целиком. Отказ обоих — тот же 503
    :data:`LOGIN_BUSY`; какой предел сработал, называет строка лога ``auth.login.busy``
    (``admitted`` и ``from_address``), а не ответ. Этот довод живёт здесь, а не в
    докстроке :func:`login`: та уходит в описание OpenAPI, и её правка — правка контракта.
    """
    # Всё, что может отказать, — ДО счёта допуска (WR-301 ревью фазы 11): без пула
    # `get_session_store()` бросает 503, и, стоя между `+= 1` и `try`, он уносил разрешение
    # мимо `finally` навсегда — с девятого входа контур без базы отвечал перегрузкой.
    store = get_session_store()
    address = key[0]
    # Проверка и счёт допуска — общего и адреса (`IN-305`) — один шаг цикла без `await`
    # между ними (форма `_reserve`).
    if not gate.admit(address):
        log.warning(
            "auth.login.busy",
            ip=address,
            admitted=gate.admitted,
            from_address=gate.by_address.get(address, 0),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=LOGIN_BUSY,
            headers={"Retry-After": str(LOGIN_BUSY_RETRY_SECONDS)},
        )
    # Счёт и его возврат — одной парой: между `admit` и `try` не стоит ни одной строки.
    try:
        candidates = await store.find_logins(
            service_actor(), payload.email, limit=LOGIN_HASH_CHECKS + 1
        )
        over_cap = len(candidates) > LOGIN_HASH_CHECKS
        matched = await asyncio.get_running_loop().run_in_executor(
            gate.pool, confirmed_accounts, () if over_cap else candidates, payload.password
        )
    finally:
        gate.dismiss(address)
    if over_cap:
        log.warning("auth.login.over_cap", ip=key[0], rows=len(candidates), cap=LOGIN_HASH_CHECKS)

    chosen = (
        matched
        if payload.contour is None
        else tuple(account for account in matched if account.tenant == payload.contour)
    )
    if not chosen:
        log.info("auth.login.failed", ip=key[0])
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=LOGIN_FAILED)

    if len(chosen) > 1:
        # Имена — ПОСЛЕ сверки и только совпавших, каждое сессией своей учётки.
        options = [
            ContourOption(contour_id=account.tenant, name=await _contour_name(account))
            for account in chosen
        ]
        log.info("auth.login.contour_choice", ip=key[0], matches=len(chosen))
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=ContourChoice(detail=CONTOUR_CHOICE, contours=options).model_dump(mode="json"),
        )

    account = chosen[0]
    # Совпадение бывает только у учётки с хешем (`confirmed_accounts`).
    stored_hash = account.password_hash if account.password_hash is not None else DUMMY_HASH
    _forget_failures(key)
    bootstrap = service_actor(account.tenant, account.user_id)

    # Ротация: прежние сессии этого человека отзываются до выдачи новой.
    await store.revoke_all_for(bootstrap)
    token, _expires_at = await store.create(bootstrap, session_id=uuid.uuid4())

    refreshed = (
        await asyncio.to_thread(hash_password, payload.password)
        if needs_rehash(stored_hash)
        else None
    )
    await store.record_login(bootstrap, refreshed_hash=refreshed)

    log.info("auth.login.succeeded", actor_kind="human")
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _set_session_cookie(response, token)
    return response


@router.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request) -> Response:
    """Выход. Сессия отзывается немедленно, cookie удаляется.

    Зависимости на сессию нет намеренно: выход обязан работать и тогда, когда
    сессия уже недействительна, — иначе «выйти» становится невозможно ровно в
    той ситуации, где это нужнее всего.
    """
    require_same_site(request)

    token = current_token(request)
    if token:
        profile = await resolve_for_logout(request, token)
        if profile is not None:
            await get_session_store().revoke(profile.actor, token)
            log.info("auth.logout", actor_kind=profile.actor.kind)

    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


async def resolve_for_logout(request: Request, token: str) -> ActorProfile | None:
    """Актор для отзыва собственной сессии.

    Отдельная функция, а не зависимость: :func:`logout` обязан отвечать 204 и
    на недействительный токен, поэтому 401 здесь неуместен.
    """
    del request
    resolved = await get_session_store().resolve(service_actor(), token)
    if resolved is None:
        return None
    return await load_actor(resolved.tenant, resolved.user_id)


@router.get("/api/me", response_model=Me)
async def me(profile: Session) -> Me:
    """Кто вошёл.

    Актор берётся из ``current_actor()``, а не из аргумента, намеренно: так
    ответ доказывает, что контекст актора действительно доехал до обработчика.
    Если бы зависимость ставила его в чужом контексте исполнения, этот эндпоинт
    падал бы ``NoActorContext`` — то есть отказ был бы виден сразу, а не через
    две фазы в шине команд.
    """
    actor = current_actor()
    # Имя контура читается ТЕМ ЖЕ запросом, что у вкладки «Агент»
    # (`agent_identity`), а не вторым `select … from app.tenant`: выражение
    # живёт в одном месте, и копия разошлась бы с ним молча. Тенант ставит RLS
    # транзакции вошедшего, поэтому чужое имя не читается даже при подделке.
    #
    # Тема — ОТДЕЛЬНОЙ функцией в той же единице работы (план `12-09`): ответ 409
    # выбора контура зовёт `agent_identity` своей функцией (`_contour_name`) и темы
    # не получает по построению, а не потому, что её там забыли убрать.
    async with get_database().unit_of_work(actor) as connection:
        identity = await agent_identity(connection)
        theme = await tenant_theme(connection)
    return Me(
        user_id=actor.id,
        email=profile.email,
        display_name=profile.display_name,
        role=profile.role,
        capabilities=sorted(actor.capabilities),
        tenant_name=identity.tenant_name,
        accent=_accent_of(theme),
        logo=_logo_of(theme),
        tool_labels={
            name: ToolLabel(action=labels["action"], feed=labels["feed"])
            for name, labels in tool_labels_catalog().items()
        },
    )
