"""Вход, серверная сессия и невозможность перечислить учётки (ACCESS-01, V2/V3).

Все тесты идут через настоящее ASGI-приложение и настоящий PostgreSQL: HTTP,
cookie, RLS и SECURITY DEFINER-резолверы участвуют целиком. Проверять вход на
моках бессмысленно — половина свойств, ради которых он так устроен (обход RLS
ровно в двух местах, хеш вместо токена, немедленная ревокация), живёт в базе.

Клиент ходит по ``https://testserver`` намеренно: cookie сессии помечена
``Secure``, и по ``http://`` её не сохранил бы ни один корректный клиент —
включая браузер. Тест на ``http`` был бы зелёным ровно до поставки.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any, Final

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient

from corecrm import cli
from corecrm.adapters.security.passwords import PASSWORDS, hash_password
from corecrm.adapters.security.sessions import SESSION_COOKIE, token_digest
from corecrm.api import auth as auth_api
from corecrm.api.app import create_app
from corecrm.api.auth import LOGIN_FAILED, reset_login_throttle
from corecrm.api.deps import get_database
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.tenants.onboarding import contour_id_for, create_tenant
from corecrm.seed import loader
from corecrm.seed.loader import WIPE_ORDER
from corecrm.settings import Settings, get_settings
from tests.boundary.test_delivery_contract import (
    COMPOSE,
    REPO_ROOT,
    declared_services,
    service_block,
    without_comments,
)
from tests.conftest import APP_ROLE, set_role_password
from tests.task_stage_support import seed_task_stages

pytestmark = [pytest.mark.slow, pytest.mark.db]

ADMIN_PASSWORD = "правильный-пароль-админа-8f2a"
MANAGER_PASSWORD = "правильный-пароль-менеджера-3c71"
ORIGIN = "https://testserver"

#: Адрес собеседника, которым ``httpx.ASGITransport`` представляет клиента
#: (``client=("127.0.0.1", 123)`` по умолчанию). Узлы, которым нужен путь «запрос
#: пришёл через прокси поставки», назначают прокси именно его.
ASGI_PEER: Final = "127.0.0.1"

#: Прокси узлов по умолчанию — адрес TEST-NET-1 (RFC 5737), которым ASGI-клиент
#: не бывает: «прокси есть, но этот клиент — не он», то есть путь прямого порта
#: API. Литерал, а не имя ``web``: имя, которого нет, Windows-бокс разрешает
#: ~7 с (LLMNR/NetBIOS), и каждый узел с ``X-Real-IP`` платил бы их.
NOT_THE_CLIENT: Final = "192.0.2.10"


def trust_the_proxy(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    """Назначить узлу прокси поставки — собеседника, чьему ``X-Real-IP`` API верит.

    Один дом подмены: КАК API узнаёт имя прокси, знает только эта функция. С плана
    ``12.1-19`` имя — настройка поставки ``CORECRM_TRUSTED_PROXY_HOST`` (критерий 13 § Phase
    12.1), и узел назначает его так же, как администратор, — переменной окружения. Адрес
    IP настройка оставляет как есть. Счётчики и кэш адреса прокси обнуляются здесь же —
    прежнее разрешение было бы другим именем.
    """
    monkeypatch.setenv("CORECRM_TRUSTED_PROXY_HOST", host)
    get_settings.cache_clear()
    reset_login_throttle()


#: Имена двух контуров узлов. Разные НАМЕРЕННО: «в какой контур вошёл» узлы
#: ``D-11-12`` читают именем из ``GET /api/me``.
CONTOUR_NAME: Final = "Тестовый контур"
NEIGHBOUR_NAME: Final = "Соседний контур"


@dataclass(frozen=True)
class Person:
    """Заведённый в БД пользователь и его пароль в открытом виде (только для теста)."""

    user_id: uuid.UUID
    email: str
    password: str
    role_code: str


@dataclass(frozen=True)
class Contour:
    """Тенант с тремя ролями и двумя людьми."""

    tenant_id: uuid.UUID
    admin: Person
    manager: Person


def with_credentials(url: str, user: str, password: str) -> str:
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"


@pytest.fixture(scope="session")
def app_role_url(migrated_db: str) -> str:
    """DSN роли приложения. Пароль ставится здесь — в поставке это делает initdb."""
    password = f"auth{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return with_credentials(migrated_db, APP_ROLE, password)


@pytest.fixture
def contour(migrated_db: str) -> Iterator[Contour]:
    """Онбординг тенанта: три роли с правами по умолчанию и два человека.

    Выполняется ролью-владельцем — это и есть путь онбординга: приложение не
    имеет INSERT ни на ``app.role``, ни на ``app.role_capability``, потому что
    выдать себе право не должно быть технически возможно.

    **Менеджер подчинён администратору**, и это не декорация. С ревизии ``0005``
    видимость даёт дерево подчинения, а не роль; с плана ``01-12`` по дереву
    ограничен и список людей на Экране 7. Два РОВЕСНИКА в этой фикстуре означали
    бы контур, в котором администратор не видит ни одной записи и ни одного
    человека, кроме себя, — то есть тесты проверяли бы поведение пустого
    поддерева. Ослаблять политику ради фикстуры не потребовалось: посылка
    «администратор — корень дерева тенанта» и есть то, что онбординг обязан
    делать (план ``01-09`` записал то же обязательство загрузчику сида).
    """
    laid = _lay_contour(migrated_db, CONTOUR_NAME)
    yield laid
    _wipe_contour(migrated_db, laid.tenant_id)


@pytest.fixture
def neighbour(migrated_db: str) -> Iterator[Contour]:
    """Второй контур того же кластера — СОСЕД, чью почту заводит администратор первого.

    Форма та же, что у :func:`contour`, имя другое: узлы ``D-11-12`` отвечают
    «в какой контур вошёл» именем из ``GET /api/me``, и два одинаковых имени
    сделали бы ответ слепым.
    """
    laid = _lay_contour(migrated_db, NEIGHBOUR_NAME)
    yield laid
    _wipe_contour(migrated_db, laid.tenant_id)


def _lay_contour(migrated_db: str, display_name: str) -> Contour:
    """Положить контур ролью-владельцем — довод у :func:`contour`."""
    tenant_id = uuid.uuid4()
    # Ключи берутся у ``DEFAULT_ROLES``, а не перечисляются: список трёх кодов
    # здесь был последней копией ролевого словаря в дереве, и четвёртая роль
    # (``agent``, ревизия 0014) обрушила бы её KeyError'ом ниже — то есть
    # онбординг тестового контура разошёлся бы с продуктовым молча.
    role_ids = {role.value: uuid.uuid4() for role in DEFAULT_ROLES}
    admin = Person(uuid.uuid4(), f"admin-{tenant_id.hex[:8]}@example.test", ADMIN_PASSWORD, "admin")
    manager = Person(
        uuid.uuid4(), f"manager-{tenant_id.hex[:8]}@example.test", MANAGER_PASSWORD, "manager"
    )

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"t-{tenant_id.hex[:12]}", display_name),
        )
        # Этапы доски задач (план 12.2-01): контур продукта после ревизии 0055 имеет их
        # ВСЕГДА — живым их кладёт ревизия, новым онбординг. Контур, положенный сырой вставкой
        # ПОСЛЕ миграций, засев ревизии не видит, и без этой строки `task.create` отвечал бы
        # «негде встать» каждому узлу, ставящему задачу. Уборка — продуктовым `WIPE_ORDER`.
        seed_task_stages(conn, tenant_id)
        for role, defaults in DEFAULT_ROLES.items():
            conn.execute(
                "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
                (role_ids[role.value], tenant_id, role.value, defaults.display_name),
            )
            for item in sorted(defaults.capabilities):
                conn.execute(
                    "insert into app.role_capability (tenant_id, role_id, capability)"
                    " values (%s, %s, %s)",
                    (tenant_id, role_ids[role.value], str(item)),
                )
        # Порядок обязателен: композитный ключ (tenant_id, manager_id) требует,
        # чтобы руководитель уже существовал.
        for person, manager_of in ((admin, None), (manager, admin)):
            conn.execute(
                "insert into app.app_user"
                " (id, tenant_id, email, display_name, role_id, password_hash, manager_id)"
                " values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    person.user_id,
                    tenant_id,
                    person.email,
                    f"Человек {person.role_code}",
                    role_ids[person.role_code],
                    hash_password(person.password),
                    None if manager_of is None else manager_of.user_id,
                ),
            )

    return Contour(tenant_id, admin, manager)


def _wipe_contour(migrated_db: str, tenant_id: uuid.UUID) -> None:
    """Снять контур продуктовым порядком уборки."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        # Порядок уборки берётся У ПРОДУКТА, а не перечисляется здесь.
        #
        # **Это второй экземпляр ровно той поломки, которую план 02-13 уже
        # чинил в `tests/seed/test_seed_cli.py`.** Там копия списка таблиц
        # разошлась с продуктовой в тот день, когда план начал писать в
        # `app.index_state`, и стоила семи упавших узлов при исправном писателе.
        # Здесь копия жила в этой фикстуре и разошлась дважды за один план:
        # сначала на таблицах диалога (ревизия 0012), потом на `index_state` и
        # `embed_cache` — их пишет не сьют, а ПОДНЯТЫЙ РЯДОМ ВОРКЕР, и до
        # появления узлов контура (план 02-15) фикстура о них знать не могла.
        #
        # Продуктовый список сверяется с `pg_constraint` узлом
        # `test_the_wipe_covers_every_table_that_points_at_the_tenant`; копию не
        # сверял никто. Список стал ОДИН.
        #
        # Имена подставляются в текст: они приходят из закрытой продуктовой
        # константы, а не снаружи, — тот же довод, что у `loader.set_triggers`,
        # где идентификатор в DDL параметризовать всё равно нельзя.
        for table in WIPE_ORDER:
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from app.tenant where id = %s", (tenant_id,))


@pytest.fixture
async def client(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    """ASGI-клиент к настоящему приложению, с прогнанным lifespan."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    trust_the_proxy(monkeypatch, NOT_THE_CLIENT)
    application = create_app()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
            yield http
    get_settings.cache_clear()


async def login(
    http: AsyncClient,
    person: Person,
    password: str | None = None,
    *,
    contour: uuid.UUID | None = None,
) -> Any:
    """Вход формой. ``contour`` уходит в тело ТОЛЬКО когда назван — обычный путь двухпольный."""
    body: dict[str, str] = {
        "email": person.email,
        "password": person.password if password is None else password,
    }
    if contour is not None:
        body["contour"] = str(contour)
    return await http.post("/api/auth/login", json=body, headers={"Origin": ORIGIN})


async def me_with(http: AsyncClient, token: str) -> object:
    """Спросить ``/api/me``, предъявив конкретный токен.

    Банка cookie очищается, а токен уходит заголовком напрямую. Через
    ``client.cookies.set`` этого не сделать: httpx положил бы вторую cookie с тем
    же именем рядом с действующей, и запрос ушёл бы с обеими — тест «прежний
    токен больше не работает» оказался бы зелёным, ничего не проверив.
    """
    http.cookies.clear()
    return await http.get("/api/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"})


# ---------------------------------------------------------------------------
# Вход
# ---------------------------------------------------------------------------


async def test_login_sets_a_hardened_cookie(client: AsyncClient, contour: Contour) -> None:
    """Вход отдаёт 204 и cookie с тремя флагами разом.

    Флаги проверяются по сырому заголовку, а не по разобранному объекту: httpx
    хранит имя и значение, а ``HttpOnly``/``Secure``/``SameSite`` — это атрибуты,
    которые легко потерять по дороге и не заметить.
    """
    response = await login(client, contour.admin)

    assert response.status_code == 204, response.text
    assert not response.content
    raw = response.headers["set-cookie"]
    assert raw.startswith(f"{SESSION_COOKIE}=")
    assert "HttpOnly" in raw, raw
    assert "Secure" in raw, raw
    assert "SameSite=lax" in raw.replace("SameSite=Lax", "SameSite=lax"), raw
    assert "Path=/" in raw, raw
    assert client.cookies.get(SESSION_COOKIE)


async def test_the_database_never_stores_the_token(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """В ``app.session`` лежит sha256 токена, а не сам токен.

    Это то свойство, ради которого сессия вообще устроена так: дамп таблицы
    сессий не даёт войти ни под кем.
    """
    await login(client, contour.admin)
    token = client.cookies.get(SESSION_COOKIE)
    assert token

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        rows = conn.execute(
            "select token_hash from app.session where tenant_id = %s", (contour.tenant_id,)
        ).fetchall()

    stored = {row[0] for row in rows}
    assert stored == {token_digest(token)}
    assert token not in stored


async def test_unknown_email_and_wrong_password_are_indistinguishable(
    client: AsyncClient, contour: Contour
) -> None:
    """V2: форма входа не является списком учёток.

    Совпадать обязаны и статус, и тело. Разный текст («такого пользователя нет»
    против «неверный пароль») превращает форму входа в оракул: подставляя почты,
    можно перечислить сотрудников, не зная ни одного пароля.
    """
    unknown = Person(uuid.uuid4(), f"ghost-{uuid.uuid4().hex[:8]}@example.test", "любой", "manager")

    no_such_user = await login(client, unknown)
    wrong_password = await login(client, contour.admin, password="совершенно-другой-пароль")

    assert no_such_user.status_code == wrong_password.status_code == 401
    assert no_such_user.json() == wrong_password.json()
    assert no_such_user.json() == {"detail": LOGIN_FAILED}
    assert "set-cookie" not in no_such_user.headers
    assert "set-cookie" not in wrong_password.headers


async def test_the_error_body_does_not_leak_which_half_failed(
    client: AsyncClient, contour: Contour
) -> None:
    """Ни одно слово ответа не называет ни почту, ни пароль по отдельности."""
    response = await login(client, contour.admin, password="не тот")
    body = response.text.lower()
    for leak in ("не найден", "не существует", "неверный пароль", "неизвестн"):
        assert leak not in body, f"тело ответа называет причину отказа: {response.text}"


async def test_session_id_rotates_on_login(client: AsyncClient, contour: Contour) -> None:
    """Повторный вход выдаёт новый токен, а прежний перестаёт действовать.

    Фиксация сессии работает так: злоумышленник заранее подсовывает жертве свой
    идентификатор и ждёт, пока та войдёт. Если вход не меняет идентификатор,
    подсунутый становится действующим.
    """
    await login(client, contour.admin)
    first = client.cookies.get(SESSION_COOKIE)

    await login(client, contour.admin)
    second = client.cookies.get(SESSION_COOKIE)

    assert first and second and first != second

    stale = await me_with(client, first)
    assert stale.status_code == 401, "прежний токен пережил повторный вход"


# ---------------------------------------------------------------------------
# Сессия
# ---------------------------------------------------------------------------


async def test_me_requires_a_session(client: AsyncClient, contour: Contour) -> None:
    assert (await client.get("/api/me")).status_code == 401


async def test_me_returns_role_and_capabilities(client: AsyncClient, contour: Contour) -> None:
    await login(client, contour.manager)
    response = await client.get("/api/me")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["role"] == "manager"
    assert body["email"] == contour.manager.email
    assert "client:update" in body["capabilities"]
    assert "client:delete" not in body["capabilities"]
    assert "password_hash" not in body
    assert "token" not in body


async def test_a_forged_cookie_is_not_a_session(client: AsyncClient, contour: Contour) -> None:
    """Подделать cookie нельзя: в базе ищется хеш, а не значение."""
    assert (await me_with(client, "s" * 43)).status_code == 401


async def test_logout_revokes_immediately(client: AsyncClient, contour: Contour) -> None:
    """ACCESS-03 в миниатюре: отзыв действует со следующего запроса, без джоба.

    Проверяется **тот самый** токен, который был выдан, а не пустая банка cookie:
    «после выхода запрос без cookie получает 401» — утверждение про отсутствие
    cookie, а не про ревокацию, и оно было бы зелёным даже если бы сессия жила
    дальше.
    """
    await login(client, contour.admin)
    token = client.cookies.get(SESSION_COOKIE)
    assert token
    assert (await client.get("/api/me")).status_code == 200

    logout = await client.post("/api/auth/logout", headers={"Origin": ORIGIN})
    assert logout.status_code == 204

    assert (await me_with(client, token)).status_code == 401


async def test_a_revoked_session_stays_revoked_in_the_database(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """Ревокация — отметка, а не удаление строки: «кто и когда входил» не стирается."""
    await login(client, contour.admin)
    token = client.cookies.get(SESSION_COOKIE)
    assert token
    await client.post("/api/auth/logout", headers={"Origin": ORIGIN})

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "select revoked_at is not null from app.session where token_hash = %s",
            (token_digest(token),),
        ).fetchone()

    assert row is not None, "строка сессии удалена вместо отзыва"
    assert row[0] is True


# ---------------------------------------------------------------------------
# CSRF и троттлинг
# ---------------------------------------------------------------------------


async def test_a_cross_site_origin_is_rejected(client: AsyncClient, contour: Contour) -> None:
    """T-01-06-05. ``SameSite=Lax`` — первый рубеж, проверка ``Origin`` — второй."""
    response = await client.post(
        "/api/auth/login",
        json={"email": contour.admin.email, "password": contour.admin.password},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


async def test_a_request_without_origin_still_works(client: AsyncClient, contour: Contour) -> None:
    """Не-браузерный клиент (curl, тест, скрипт поставки) заголовок не шлёт.

    Отказ на отсутствующий ``Origin`` не добавил бы защиты — CSRF по определению
    исполняется браузером, а браузер этот заголовок на межсайтовом POST шлёт
    всегда, — но сломал бы всё, что ходит в API не из браузера.
    """
    response = await client.post(
        "/api/auth/login",
        json={"email": contour.admin.email, "password": contour.admin.password},
    )
    assert response.status_code == 204


async def test_repeated_failures_are_throttled(client: AsyncClient, contour: Contour) -> None:
    """T-01-06-06. Перебор пароля упирается в счётчик по паре (адрес, логин)."""
    statuses = [
        (await login(client, contour.admin, password=f"мимо-{attempt}")).status_code
        for attempt in range(15)
    ]
    assert 429 in statuses, f"перебор не ограничен: {statuses}"
    assert statuses.index(429) >= 5, f"троттлинг сработал слишком рано: {statuses}"

    # Верный пароль после срабатывания тоже отклонён — иначе счётчик обходится
    # одним удачным угадыванием.
    assert (await login(client, contour.admin)).status_code == 429


async def test_a_forwarded_for_written_by_the_client_does_not_reset_the_throttle(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-01: перед API стоит nginx, и ПЕРВЫЙ элемент ``X-Forwarded-For`` пишет сам клиент.

    nginx ставит ``X-Real-IP`` из ``$remote_addr`` (``deploy/nginx.conf``), а
    ``X-Forwarded-For`` лишь ДОПИСЫВАЕТ к присланному. До правки ключ троттлинга
    брал первый элемент XFF, и перебор пароля одной почты с новым XFF на каждом
    запросе не упирался ни во что. Здесь — ровно то, что доходит до API за nginx:
    собеседник — прокси поставки (WR-201), адрес клиента один, XFF каждый раз свой.
    """
    trust_the_proxy(monkeypatch, ASGI_PEER)
    statuses = []
    for attempt in range(auth_api.MAX_FAILED_ATTEMPTS + 2):
        response = await client.post(
            "/api/auth/login",
            json={"email": contour.admin.email, "password": f"мимо-{attempt}"},
            headers={
                "Origin": ORIGIN,
                "X-Real-IP": "203.0.113.7",
                "X-Forwarded-For": f"198.51.100.{attempt}, 203.0.113.7",
            },
        )
        statuses.append(response.status_code)
    assert 429 in statuses, f"подменой X-Forwarded-For перебор не ограничен: {statuses}"


async def test_a_real_ip_written_by_a_client_that_is_not_the_proxy_does_not_reset_the_throttle(
    client: AsyncClient, contour: Contour
) -> None:
    """WR-201: ``X-Real-IP`` от собеседника, который не прокси поставки, — слова клиента.

    Порт API публикуется той же переменной ``CORECRM_BIND_ADDR``, что порт веба
    (``compose.yaml``), и контур, открытый в сеть, отдаёт ``:8000`` мимо nginx.
    Заголовок там не заменяет никто: до правки клиент ставил новый ``X-Real-IP`` на
    каждый запрос, ключ ``(адрес, почта)`` каждый раз был новым, и порог не
    срабатывал никогда. Собеседник здесь — НЕ прокси (прибор ``client``), значит
    ключ — адрес соединения, который клиент не выбирает.
    """
    statuses = []
    for attempt in range(auth_api.MAX_FAILED_ATTEMPTS + 2):
        response = await client.post(
            "/api/auth/login",
            json={"email": contour.admin.email, "password": f"мимо-{attempt}"},
            headers={"Origin": ORIGIN, "X-Real-IP": f"10.9.{attempt}.{attempt + 1}"},
        )
        statuses.append(response.status_code)
    assert 429 in statuses, (
        f"сменой X-Real-IP мимо прокси перебор одной почты не ограничен: {statuses}"
    )


async def test_behind_the_proxy_each_client_address_keeps_its_own_counter(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-201, вторая половина: от прокси поставки ``X-Real-IP`` — адрес клиента, и он читается.

    Без этой половины правку «не верить заголовку» исполнил бы и вход, который не
    читает его вовсе: тогда все люди за nginx — один адрес ``web``, и чужие опечатки
    запирали бы почту человека. Адрес A исчерпывает порог почты, адрес B на той же
    почте получает обычный отказ, а не 429.
    """
    trust_the_proxy(monkeypatch, ASGI_PEER)

    async def attempt(address: str, number: int) -> int:
        response = await client.post(
            "/api/auth/login",
            json={"email": contour.admin.email, "password": f"мимо-{number}"},
            headers={"Origin": ORIGIN, "X-Real-IP": address},
        )
        return response.status_code

    first = [await attempt("203.0.113.21", n) for n in range(auth_api.MAX_FAILED_ATTEMPTS + 1)]
    assert first[-1] == 429, f"адрес A не упёрся в порог: {first}"
    other = await attempt("203.0.113.22", 0)
    assert other == 401, f"адрес B за прокси получил отказ адреса A: {other}"


def test_the_trusted_proxy_is_the_delivery_service_whose_nginx_sets_the_real_ip() -> None:
    """WR-201: умолчание имени прокси — сервис поставки, а не догадка.

    Имя прокси — настройка поставки ``CORECRM_TRUSTED_PROXY_HOST`` (критерий 13 § Phase
    12.1, ``D-11-46`` п. 4); узел читает её УМОЛЧАНИЕ — то, что получит поставка с пустой
    переменной. Доверие держится на трёх фактах, и узел сверяет каждый ЧТЕНИЕМ поставки:
    сервис с этим именем объявлен в ``compose.yaml``; его образ — nginx этой поставки
    (``deploy/Dockerfile.frontend``); nginx ставит ``X-Real-IP`` из ``$remote_addr``,
    то есть ЗАМЕНЯЕТ присланный клиентом. Переименованный сервис ключ не открывает
    (разрешения нет — ключом становится адрес соединения), но запер бы всех людей за
    nginx в один адрес — тихо; здесь это краснеет. Имя абсолютное, с точкой (WR-302):
    сервис поставки — оно без точки.
    """
    proxy = str(Settings.model_fields["trusted_proxy_host"].default).rstrip(".")
    compose = COMPOSE.read_text("utf-8")
    assert proxy in declared_services(compose), (
        f"сервиса {proxy!r} в поставке нет: заголовку X-Real-IP не верит никто"
    )
    block = "\n".join(without_comments(service_block(compose, proxy)))
    assert "deploy/Dockerfile.frontend" in block, f"сервис {proxy!r} собран не образом nginx"
    nginx = (REPO_ROOT / "deploy" / "nginx.conf").read_text("utf-8")
    assert re.search(r"^\s*proxy_set_header\s+X-Real-IP\s+\$remote_addr;", nginx, re.MULTILINE), (
        "nginx поставки не ставит X-Real-IP из $remote_addr — заголовок пишет клиент"
    )


async def test_password_checks_of_concurrent_logins_are_bounded(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-01: каждая анонимная попытка — четыре argon2id (≈600 мс ЦП, до 64 МиБ на проверку).

    До правки сверка шла в общем пуле ``asyncio.to_thread`` — том же, из которого
    берут потоки ``Argon2Passwords.hash`` и прочие вызовы процесса API, — и поток
    анонимных входов занимал его целиком. Теперь у сверки свой ограниченный
    исполнитель: одновременно идут не больше ``LOGIN_VERIFY_WORKERS`` сверок.
    Мерится числом одновременно идущих проверок шпионом на имени модуля входа.

    Попытки приходят через прокси поставки с РАЗНЫХ адресов: с одного адреса допуск
    пускает не больше ``MAX_CONCURRENT_PER_ADDRESS`` (``IN-305``, план ``12.1-19``), и
    пачка с одного адреса мерила бы предел адреса, а не исполнитель.
    """
    import threading
    import time as clock

    trust_the_proxy(monkeypatch, ASGI_PEER)
    lock = threading.Lock()
    running = 0
    peak = 0

    def slow_verify(stored_hash: str, password: str) -> bool:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        clock.sleep(0.05)
        with lock:
            running -= 1
        return False

    monkeypatch.setattr(auth_api, "verify_password", slow_verify)
    attempts = 8
    responses = await asyncio.gather(
        *(
            client.post(
                "/api/auth/login",
                json={"email": f"nobody-{index}@example.test", "password": "мимо"},
                headers={"Origin": ORIGIN, "X-Real-IP": f"203.0.113.{index}"},
            )
            for index in range(attempts)
        )
    )
    assert [response.status_code for response in responses] == [401] * attempts
    bound = getattr(auth_api, "LOGIN_VERIFY_WORKERS", None)
    assert bound is not None and peak <= bound, (
        f"одновременно шли {peak} сверок пароля из {attempts}: сверка не ограничена"
    )


async def test_parallel_attempts_on_one_email_never_pass_the_limit(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-202: порог держит и ПАРАЛЛЕЛЬНЫЕ попытки — слот занимается до сверки, а не после.

    До правки порог проверялся до сверки, а неудача записывалась после неё: все
    попытки, вставшие в очередь сверки, прошли проверку при одном и том же счёте, и
    окно «проверил → записал» задавал атакующий числом соединений. Здесь на счётчике
    почты уже ``MAX_FAILED_ATTEMPTS - 2`` неудач, и разом приходят ещё
    ``MAX_FAILED_ATTEMPTS``: сверить разрешено ровно две. Пачка меньше
    допуска входа (WR-203) — отказывать в ней обязан порог, а не допуск.
    """
    import threading
    import time as clock

    lock = threading.Lock()
    checks = 0

    def counted_verify(stored_hash: str, password: str) -> bool:
        nonlocal checks
        with lock:
            checks += 1
        clock.sleep(0.02)
        return False

    monkeypatch.setattr(auth_api, "verify_password", counted_verify)
    limit = auth_api.MAX_FAILED_ATTEMPTS
    spent = limit - 2

    async def attempt(number: int) -> int:
        response = await login(client, contour.admin, password=f"мимо-{number}")
        return int(response.status_code)

    before = [await attempt(n) for n in range(spent)]
    assert before == [401] * spent, before
    burst = await asyncio.gather(*(attempt(spent + n) for n in range(limit)))

    assert checks <= limit * auth_api.LOGIN_HASH_CHECKS, (
        f"параллельная пачка прошла порог: сверено {checks // auth_api.LOGIN_HASH_CHECKS} "
        f"паролей одной почты при пороге {limit}; ответы пачки {sorted(burst)}"
    )
    assert sorted(burst) == [401] * 2 + [429] * (limit - 2), sorted(burst)


def _admission() -> int:
    """Сколько попыток держат сверку занятой целиком — допуск входа (WR-203).

    Читается из модуля в момент узла, а не импортом: до правки константы нет, и узел
    краснел своим исходом (вход ждёт в очереди), а не ошибкой импорта.
    """
    return int(getattr(auth_api, "LOGIN_ADMISSION", 4 * auth_api.LOGIN_VERIFY_WORKERS))


async def test_a_saturated_password_pool_refuses_another_contours_login_at_once_and_recovers(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WR-203: пул сверки, занятый чужими попытками, отказывает СРАЗУ, а не держит вход в очереди.

    До правки исполнитель на два потока стоял за НЕОГРАНИЧЕННОЙ очередью: поток
    анонимных попыток со случайными почтами ставил в неё вход каждого человека
    ЛЮБОГО контура, nginx отвечал 504 через 300 с, а API сверял брошенные попытки и
    после атаки. Здесь сверки чужих попыток стоят (двойник сверки ждёт сигнала),
    пока вход администратора СОСЕДНЕГО контура не получит ответ. Ответ обязан прийти
    сразу — 503 без сверки, — а после того как пул освободился, тот же вход проходит.

    Чужие попытки идут через прокси поставки с нескольких адресов, по
    ``MAX_CONCURRENT_PER_ADDRESS`` с каждого (``IN-305``, план ``12.1-19``): с одного
    адреса весь допуск больше не занять, и узел мерил бы предел адреса, а не общий.
    Вход соседа — со своего адреса, у которого в допуске нет ни одной попытки.
    """
    import threading

    from corecrm.adapters.security import sessions

    trust_the_proxy(monkeypatch, ASGI_PEER)
    real_verify = auth_api.verify_password
    released = threading.Event()
    lock = threading.Lock()
    held = 0

    def held_verify(stored_hash: str, password: str) -> bool:
        nonlocal held
        if not password.startswith("мимо"):
            return real_verify(stored_hash, password)
        with lock:
            held += 1
        released.wait(30)
        return False

    real_find = sessions.SessionStore.find_logins
    looked_up = 0

    async def counted_find(self: Any, actor: Any, email: str, *, limit: int) -> Any:
        nonlocal looked_up
        found = await real_find(self, actor, email, limit=limit)
        if email.startswith("flood-"):
            # Счёт растёт в том же шаге цикла, в котором попытка идёт дальше к сверке.
            looked_up += 1
        return found

    monkeypatch.setattr(auth_api, "verify_password", held_verify)
    monkeypatch.setattr(sessions.SessionStore, "find_logins", counted_find)
    flood = _admission()
    per_address = auth_api.MAX_CONCURRENT_PER_ADDRESS

    async def from_address(person: Person, address: str) -> Any:
        return await client.post(
            "/api/auth/login",
            json={"email": person.email, "password": person.password},
            headers={"Origin": ORIGIN, "X-Real-IP": address},
        )

    ghosts = [
        Person(uuid.uuid4(), f"flood-{index}-{uuid.uuid4().hex[:6]}@example.test", "мимо", "x")
        for index in range(flood)
    ]
    attackers = [
        asyncio.create_task(from_address(ghost, f"203.0.113.{40 + index // per_address}"))
        for index, ghost in enumerate(ghosts)
    ]
    try:
        async with asyncio.timeout(20):
            while looked_up < flood:
                await asyncio.sleep(0.01)
        try:
            async with asyncio.timeout(5):
                during = await from_address(neighbour.admin, "203.0.113.60")
        except TimeoutError:
            pytest.fail(
                f"вход другого контура ждал за {flood} чужими попытками дольше 5 с: "
                "очередь сверки не ограничена"
            )
    finally:
        released.set()
        answered = await asyncio.gather(*attackers, return_exceptions=True)

    assert during.status_code == 503, (during.status_code, during.text)
    assert during.headers.get("retry-after"), "отказ перегрузки не называет, когда повторить"
    assert [getattr(item, "status_code", item) for item in answered] == [401] * flood, answered
    assert held == flood * auth_api.LOGIN_HASH_CHECKS, (
        f"сверено {held} хешей при {flood} допущенных попытках: отказ перегрузки сверял пароль"
    )
    after = await login(client, neighbour.admin)
    assert after.status_code == 204, f"после атаки вход не восстановился: {after.status_code}"


async def test_one_address_cycling_emails_is_stopped_before_it_owns_the_pool(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-203: один адрес, перебирающий РАЗНЫЕ почты, упирается в свой бюджет, а не в пул всех.

    Порог по ``(адрес, почта)`` случайную почту не видит: каждая — новый ключ, и
    один клиент держал бы пул сверки занятым целиком, а вход людей всех контуров —
    в отказе перегрузки. Бюджет адреса по всем почтам кончается — дальше 429 без
    единой сверки, а вход с другого адреса проходит.
    """
    trust_the_proxy(monkeypatch, ASGI_PEER)
    real_verify = auth_api.verify_password
    checks = 0

    def counted_verify(stored_hash: str, password: str) -> bool:
        nonlocal checks
        if not password.startswith("мимо"):
            return real_verify(stored_hash, password)
        checks += 1
        return False

    monkeypatch.setattr(auth_api, "verify_password", counted_verify)
    budget = int(
        getattr(auth_api, "MAX_FAILED_ATTEMPTS_PER_ADDRESS", 3 * auth_api.MAX_FAILED_ATTEMPTS)
    )

    async def attempt(email: str, password: str, address: str) -> int:
        response = await client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
            headers={"Origin": ORIGIN, "X-Real-IP": address},
        )
        return int(response.status_code)

    statuses = [
        await attempt(f"cycle-{n}-{uuid.uuid4().hex[:6]}@example.test", "мимо", "203.0.113.31")
        for n in range(budget + 5)
    ]
    verified = checks // auth_api.LOGIN_HASH_CHECKS
    assert verified == budget, (
        f"с одного адреса сверено {verified} паролей разных почт при бюджете {budget}: {statuses}"
    )
    assert statuses == [401] * budget + [429] * 5, statuses
    other = await attempt(contour.admin.email, contour.admin.password, "203.0.113.32")
    assert other == 204, f"вход с другого адреса отказан бюджетом чужого: {other}"


async def test_the_password_pool_stops_with_the_application(
    app_role_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-203: исполнитель сверки гаснет с приложением, а не держит его остановку.

    До правки пул был модульным и не гасился нигде: на ``docker stop`` выходной хук
    ``concurrent.futures`` дожидался опустошения очереди, и контейнер уходил по
    SIGKILL. Исполнитель, которым шла сверка, после выхода из lifespan обязан
    отказывать в новой работе.
    """
    from concurrent.futures import Executor

    used: list[Executor] = []
    original = asyncio.BaseEventLoop.run_in_executor

    def spy(self: Any, executor: Any, func: Any, *args: Any) -> Any:
        if executor is not None:
            used.append(executor)
        return original(self, executor, func, *args)

    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", spy)
    get_settings.cache_clear()
    trust_the_proxy(monkeypatch, NOT_THE_CLIENT)
    application = create_app()
    try:
        async with application.router.lifespan_context(application):
            transport = ASGITransport(app=application)
            async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
                response = await http.post(
                    "/api/auth/login",
                    json={"email": f"stop-{uuid.uuid4().hex[:8]}@example.test", "password": "мимо"},
                    headers={"Origin": ORIGIN},
                )
    finally:
        get_settings.cache_clear()

    assert response.status_code == 401, response.text
    assert used, "сверка пароля шла не через исполнитель"
    try:
        used[-1].submit(int).result(timeout=5)
    except RuntimeError:
        pass
    else:
        pytest.fail("после остановки приложения исполнитель сверки принимает работу")


async def test_a_successful_login_clears_the_counter(client: AsyncClient, contour: Contour) -> None:
    """Счётчик считает провалы, а не входы: обычная опечатка не блокирует человека."""
    for attempt in range(3):
        typo = await login(client, contour.admin, password=f"опечатка-{attempt}")
        assert typo.status_code == 401
    assert (await login(client, contour.admin)).status_code == 204
    assert (await login(client, contour.admin, password="снова мимо")).status_code == 401


# ---------------------------------------------------------------------------
# D-11-12: пароль выбирает учётку (план 11-21)
# ---------------------------------------------------------------------------
#
# Решение владельца от 2026-11-04 (`deferred-items.md` § D-11-12): вход сверяет
# пароль со ВСЕМИ учётками почты, число проверок хеша фиксировано, одно
# совпадение — вход, несколько — вопрос о контуре, и только после верного
# пароля. Узлы ниже — его форма проверки. Константы входа читаются ИЗ МОДУЛЯ в
# момент узла (`auth_api.LOGIN_HASH_CHECKS`), а не импортом: так узел о первом
# пути краснел до правки своим исходом (401 вместо 204), а не ошибкой импорта.

#: Пароль человека контура A, которому администратор A завёл почту соседа.
#: Отличается от пароля соседа — иначе это был бы случай «один пароль в двух
#: контурах» (узел вопроса), а не D-11-12.
STRANGER_PASSWORD: Final = "пароль-человека-контура-A-5e1d"

#: Пароль первого администратора контура, заведённого проходом онбординга.
FOUNDER_PASSWORD: Final = "пароль-первого-администратора-c94b"

#: Имя контура, заведённого проходом онбординга.
ONBOARDED_NAME: Final = "Контур онбординга"


@dataclass(frozen=True)
class Crowd:
    """Одна почта и один пароль в ``LOGIN_HASH_CHECKS + 1`` контурах."""

    email: str
    password: str
    tenants: tuple[uuid.UUID, ...]


def _lay_person(
    migrated_db: str,
    tenant_id: uuid.UUID,
    email: str,
    password: str | None,
    *,
    active: bool = True,
) -> uuid.UUID:
    """Положить человека владельцем — расклад узла, а не путь, который узел мерит."""
    user_id = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        role = conn.execute(
            "select id from app.role where tenant_id = %s and code = 'manager'", (tenant_id,)
        ).fetchone()
        assert role is not None, f"в контуре {tenant_id} нет роли manager"
        conn.execute(
            "insert into app.app_user"
            " (id, tenant_id, email, display_name, role_id, password_hash, is_active)"
            " values (%s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                tenant_id,
                email,
                "Человек расклада",
                role[0],
                None if password is None else hash_password(password),
                active,
            ),
        )
    return user_id


async def create_person_as(
    http: AsyncClient, admin: Person, *, email: str, password: str
) -> uuid.UUID:
    """Администратор заводит человека ПРОДУКТОВЫМ путём — вход и ``user.create`` по HTTP."""
    signed_in = await login(http, admin)
    assert signed_in.status_code == 204, signed_in.text
    user_id = uuid.uuid4()
    created = await http.post(
        "/api/commands/user.create",
        json={
            "user_id": str(user_id),
            "email": email,
            "display_name": "Человек, заведённый командой",
            "role": "manager",
            "password": password,
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": f"d-11-12-{user_id}"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["outcome"] == "ok", created.text
    http.cookies.clear()
    return user_id


async def tenant_of_session(http: AsyncClient) -> tuple[str, str]:
    """(имя контура, почта) из ``GET /api/me`` — куда именно вошёл вход."""
    me = await http.get("/api/me")
    assert me.status_code == 200, me.text
    body = me.json()
    return body["tenant_name"], body["email"]


@pytest.fixture
def crowd(migrated_db: str) -> Iterator[Crowd]:
    """Почта, заведённая в контурах СВЕРХ потолка: ``LOGIN_HASH_CHECKS + 1`` штук.

    Контуры минимальные — строка тенанта, роль ``manager`` без прав и один
    человек: узлам потолка нужен только счёт учёток почты. Хеш посчитан один
    раз и положен всем — соль общая, и узлу это безразлично.
    """
    email = f"crowd-{uuid.uuid4().hex[:8]}@example.test"
    password = "один-пароль-во-всех-контурах-91d0"
    stored = hash_password(password)
    tenants = tuple(uuid.uuid4() for _ in range(auth_api.LOGIN_HASH_CHECKS + 1))
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for tenant_id in tenants:
            role_id = uuid.uuid4()
            conn.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (tenant_id, f"c-{tenant_id.hex[:12]}", "Контур толпы"),
            )
            conn.execute(
                "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
                (role_id, tenant_id, "manager", "Менеджер"),
            )
            conn.execute(
                "insert into app.app_user"
                " (id, tenant_id, email, display_name, role_id, password_hash)"
                " values (%s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), tenant_id, email, "Человек толпы", role_id, stored),
            )
    yield Crowd(email, password, tenants)
    for tenant_id in tenants:
        _wipe_contour(migrated_db, tenant_id)


@pytest.fixture
def verify_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Шпион на ИМЕНИ, которое видит ``api/auth.py``: каждый вызов ``verify_password``.

    Подменяется ``corecrm.api.auth.verify_password``, а не функция модуля
    паролей: сверка обязана брать имя из глобалей своего модуля в момент вызова,
    иначе подмена не дошла бы до потока и узел счёта был бы зелен у любой
    реализации. Счёт, а не секундомер: стенные часы этого бокса разбегаются
    втрое между соседними прогонами (``11-CONTEXT``, решение 8).
    """
    calls: list[str] = []
    real = auth_api.verify_password

    def spy(stored_hash: str, password: str) -> bool:
        calls.append(stored_hash)
        return real(stored_hash, password)

    monkeypatch.setattr(auth_api, "verify_password", spy)
    return calls


@pytest.fixture
def auth_log(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Структурные строки входа. Подменяется ЛОГГЕР МОДУЛЯ (форма ``test_document_parse``)."""
    captured: list[dict[str, Any]] = []

    class Spy:
        def info(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

        def warning(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

    monkeypatch.setattr(auth_api, "log", Spy())
    return captured


async def test_a_neighbours_email_laid_by_user_create_does_not_lock_the_neighbour_out(
    client: AsyncClient, contour: Contour, neighbour: Contour
) -> None:
    """D-11-12, первый путь: администратор A заводит командой почту администратора B.

    Это замер находки в живом виде. До решения владельца читатель резолвера
    отвечал «никого» на двух учётках одной почты, и сосед получал 401,
    неотличимый от неверного пароля. Теперь пароль выбирает учётку: B входит
    своим паролем в B, человек A — своим в A, и ``GET /api/me`` называет, куда.
    """
    await create_person_as(
        client, contour.admin, email=neighbour.admin.email, password=STRANGER_PASSWORD
    )

    neighbour_login = await login(client, neighbour.admin)
    assert neighbour_login.status_code == 204, (
        "D-11-12: почта соседа, заведённая в контуре A командой user.create, отняла у соседа "
        f"вход — {neighbour_login.status_code} {neighbour_login.text}"
    )
    assert await tenant_of_session(client) == (NEIGHBOUR_NAME, neighbour.admin.email)

    client.cookies.clear()
    stranger = Person(uuid.uuid4(), neighbour.admin.email, STRANGER_PASSWORD, "manager")
    own_login = await login(client, stranger)
    assert own_login.status_code == 204, own_login.text
    assert await tenant_of_session(client) == (CONTOUR_NAME, neighbour.admin.email)


async def test_a_neighbours_email_laid_by_tenant_create_does_not_lock_the_neighbour_out(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """D-11-12, второй путь: ``tenant create --admin-email`` с почтой человека другого контура.

    Проход онбординга — продуктовый, с теми же портами, что подаёт подкоманда
    (``PASSWORDS``, ``cli.init_pipeline``), и ролью приложения (пул процесса).
    Пароль первого администратора подан явно — тот, который подкоманда
    напечатала бы оператору.
    """
    slug = f"o-{uuid.uuid4().hex[:12]}"
    contour_id = contour_id_for(slug)
    try:
        await create_tenant(
            get_database(),
            passwords=PASSWORDS,
            lay_pipeline=cli.init_pipeline,
            slug=slug,
            display_name=ONBOARDED_NAME,
            admin_email=contour.admin.email,
            admin_display_name="Первый администратор",
            admin_password=FOUNDER_PASSWORD,
        )

        neighbour_login = await login(client, contour.admin)
        assert neighbour_login.status_code == 204, (
            "D-11-12: почта соседа, отданная первому администратору нового контура, отняла у "
            f"соседа вход — {neighbour_login.status_code} {neighbour_login.text}"
        )
        assert await tenant_of_session(client) == (CONTOUR_NAME, contour.admin.email)

        client.cookies.clear()
        founder = Person(uuid.uuid4(), contour.admin.email, FOUNDER_PASSWORD, "admin")
        founder_login = await login(client, founder)
        assert founder_login.status_code == 204, founder_login.text
        assert await tenant_of_session(client) == (ONBOARDED_NAME, contour.admin.email)
    finally:
        loader.wipe_tenant(migrated_db, tenant_id=contour_id)


# ---------------------------------------------------------------------------
# CR-01 (ревью фазы 11): идентификаторы субъектов онбординга и глобальные ключи
# ---------------------------------------------------------------------------
#
# Первичные ключи `app.app_user` и `app.agent_policy` глобальны, а идентификатор
# строки `user.create`, `agent.account_create` и `agent.policy_set` приходит от
# вызывающего. Пока проход онбординга выводил идентификаторы субъектов будущего
# контура из слага открытым алгоритмом, администратор ЛЮБОГО контура мог (1)
# занять их заранее и навсегда остановить заведение чужого контура и (2) спросить
# «занят ли этот uuid» и по ответу 500/200 узнать, заведён ли контур с таким слагом.

#: Открытый алгоритм идентификаторов онбординга ДО правки CR-01 — повторён здесь
#: намеренно, а не взят у продукта: узел мерит, что продукт им БОЛЬШЕ не пользуется.
_OPEN_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://tenant-create")


def _open_derivation(slug: str, part: str) -> uuid.UUID:
    """Идентификатор части первого воплощения контура, как его считал бы посторонний."""
    return uuid.uuid5(_OPEN_NAMESPACE, f"{contour_id_for(slug)}:1:{part}")


async def _command(http: AsyncClient, name: str, body: dict[str, Any]) -> Any:
    """Команда по HTTP от имени уже вошедшего — со своим ключом идемпотентности."""
    return await http.post(
        f"/api/commands/{name}",
        json=body,
        headers={"Origin": ORIGIN, "Idempotency-Key": f"cr-01-{uuid.uuid4()}"},
    )


def _person_body(user_id: uuid.UUID) -> dict[str, Any]:
    return {
        "user_id": str(user_id),
        "email": f"squat-{uuid.uuid4().hex[:8]}@example.test",
        "display_name": "Человек с чужим идентификатором",
        "role": "manager",
        "password": STRANGER_PASSWORD,
    }


def _policy_body(policy_id: uuid.UUID) -> dict[str, Any]:
    from corecrm.app.policy import (
        DEFAULT_POLICY_DEFAULT_MODE,
        DEFAULT_POLICY_PAUSED,
        DEFAULT_POLICY_RULES,
    )

    return {
        "policy_id": str(policy_id),
        "paused": DEFAULT_POLICY_PAUSED,
        "rules": dict(DEFAULT_POLICY_RULES),
        "default_mode": DEFAULT_POLICY_DEFAULT_MODE,
    }


async def _onboard(slug: str) -> Any:
    return await create_tenant(
        get_database(),
        passwords=PASSWORDS,
        lay_pipeline=cli.init_pipeline,
        slug=slug,
        display_name=ONBOARDED_NAME,
        admin_email=f"first-{slug}@example.test",
        admin_display_name="Первый администратор",
        admin_password=FOUNDER_PASSWORD,
    )


async def test_ids_squatted_before_a_contour_exists_do_not_stop_its_onboarding(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """CR-01, сценарий 2: администратор A заранее занимает идентификаторы будущего контура B.

    Все три — администратора, ревизии политики и учётки агента — посчитаны тем
    открытым алгоритмом, которым проход пользовался до правки, и положены в A
    ПРОДУКТОВЫМ путём (HTTP, три команды с правом администратора). Затем оператор
    заводит B. До правки проход вставал на части «первый администратор»
    нарушением `app_user_pkey` — и вставал бы на каждом повторе. Теперь контур
    заведён целиком, и ни один его субъект не равен занятому.
    """
    slug = f"o-{uuid.uuid4().hex[:12]}"
    squatted = {
        part: _open_derivation(slug, part) for part in ("admin", "agent_policy", "agent_account")
    }
    signed_in = await login(client, contour.admin)
    assert signed_in.status_code == 204, signed_in.text
    laid = [
        await _command(client, "user.create", _person_body(squatted["admin"])),
        await _command(client, "agent.policy_set", _policy_body(squatted["agent_policy"])),
        await _command(client, "agent.account_create", {"user_id": str(squatted["agent_account"])}),
    ]
    assert [response.status_code for response in laid] == [200, 200, 200], [
        response.text for response in laid
    ]
    client.cookies.clear()

    try:
        report = await _onboard(slug)

        assert report.completed == (
            "contour",
            "roles",
            "admin",
            "agent_policy",
            "pipeline",
            "agent_account",
        ), report
        with psycopg.connect(migrated_db, autocommit=True) as owner:
            policy = owner.execute(
                "select id from app.agent_policy where tenant_id = %s", (report.tenant_id,)
            ).fetchall()
        assert len(policy) == 1, policy
        laid_ids = {
            "admin": report.admin_id,
            "agent_policy": policy[0][0],
            "agent_account": report.agent_id,
        }
        assert not {part for part, laid_id in laid_ids.items() if laid_id == squatted[part]}, (
            f"субъект контура равен идентификатору, выводимому из слага: {laid_ids}"
        )
    finally:
        loader.wipe_tenant(migrated_db, tenant_id=contour_id_for(slug))
        # Ревизия политики A append-only: уборка фикстуры (`_wipe_contour`, без
        # гашения триггеров) её не сняла бы — снимает продуктовая уборка.
        loader.wipe_tenant(migrated_db, tenant_id=contour.tenant_id)


async def test_an_id_taken_in_another_contour_is_refused_exactly_like_one_taken_here(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """CR-01, второй рубеж: отказ на занятый идентификатор не говорит, ГДЕ он занят.

    Контур B заведён проходом. Администратор A шлёт три команды с идентификатором,
    занятым в B, и те же три — с идентификатором, занятым у себя. До правки
    нарушение `*_pkey` уходило из обработчика как есть (500 — сырой отказ на
    поверхности и ответ «где-то занято»). Теперь оба ответа — один и тот же
    объявленный отказ 400: тело, код и статус совпадают побайтово.
    """
    slug = f"o-{uuid.uuid4().hex[:12]}"
    try:
        report = await _onboard(slug)
        with psycopg.connect(migrated_db, autocommit=True) as owner:
            row = owner.execute(
                "select id from app.agent_policy where tenant_id = %s", (report.tenant_id,)
            ).fetchone()
        assert row is not None
        foreign_policy = row[0]

        signed_in = await login(client, contour.admin)
        assert signed_in.status_code == 204, signed_in.text
        own_policy = uuid.uuid4()
        laid = await _command(client, "agent.policy_set", _policy_body(own_policy))
        assert laid.status_code == 200, laid.text

        pairs = {
            "user.create": (
                _person_body(report.admin_id),
                _person_body(contour.manager.user_id),
            ),
            "agent.policy_set": (_policy_body(foreign_policy), _policy_body(own_policy)),
            # У контура A учётки агента нет (фикстура кладёт двух людей), поэтому
            # обе попытки доходят до вставки, а не до `AGENT_ACCOUNT_EXISTS`.
            "agent.account_create": (
                {"user_id": str(report.agent_id)},
                {"user_id": str(contour.manager.user_id)},
            ),
        }
        answers: dict[str, list[tuple[int, str, str | None]]] = {}
        for name, (elsewhere, here) in pairs.items():
            answers[name] = []
            for body in (elsewhere, here):
                response = await _command(client, name, body)
                answers[name].append(
                    (response.status_code, response.text, response.headers.get("X-Error-Code"))
                )
        for name, (elsewhere, here) in answers.items():
            assert elsewhere[0] == 400, (name, elsewhere)
            assert elsewhere == here, f"{name}: ответ различает «занято у соседа» и «занято здесь»"
    finally:
        client.cookies.clear()
        loader.wipe_tenant(migrated_db, tenant_id=contour_id_for(slug))
        loader.wipe_tenant(migrated_db, tenant_id=contour.tenant_id)


async def test_one_password_in_two_contours_asks_which_contour_and_names_only_the_matches(
    client: AsyncClient, contour: Contour, neighbour: Contour
) -> None:
    """Один человек, один пароль, два контура — 409 с двумя контурами, и выбор входит.

    Тело называет РОВНО совпавшие контуры — идентификатором и именем, в порядке
    резолвера (``order by tenant_id``). Сессии нет (cookie нет): вопрос — не вход.
    Повтор с ``contour`` входит выбранным; ``contour``, которого нет среди
    совпавших, отвечает тем же 401, что неизвестная почта.
    """
    await create_person_as(
        client, neighbour.admin, email=contour.admin.email, password=contour.admin.password
    )

    asked = await login(client, contour.admin)
    assert asked.status_code == 409, (
        f"один пароль в двух контурах: ждали вопрос о контуре — {asked.status_code} {asked.text}"
    )
    assert "set-cookie" not in asked.headers, "ответ выбора выдал сессию"
    expected = sorted([(contour.tenant_id, CONTOUR_NAME), (neighbour.tenant_id, NEIGHBOUR_NAME)])
    assert asked.json() == {
        "detail": auth_api.CONTOUR_CHOICE,
        "contours": [{"contour_id": str(tenant), "name": name} for tenant, name in expected],
    }

    chosen = await login(client, contour.admin, contour=neighbour.tenant_id)
    assert chosen.status_code == 204, chosen.text
    assert await tenant_of_session(client) == (NEIGHBOUR_NAME, contour.admin.email)

    client.cookies.clear()
    home = await login(client, contour.admin, contour=contour.tenant_id)
    assert home.status_code == 204, home.text
    assert await tenant_of_session(client) == (CONTOUR_NAME, contour.admin.email)

    client.cookies.clear()
    foreign = await login(client, contour.admin, contour=uuid.uuid4())
    assert foreign.status_code == 401, foreign.text
    assert foreign.json() == {"detail": LOGIN_FAILED}
    assert "set-cookie" not in foreign.headers


async def test_a_wrong_password_on_a_shared_email_answers_exactly_like_an_unknown_email(
    client: AsyncClient, contour: Contour, neighbour: Contour
) -> None:
    """Вопрос о контуре — только ПОСЛЕ верного пароля: постороннему оракула нет.

    Та же пара контуров, что в узле вопроса, и неверный пароль: тело ответа
    ДОСЛОВНО равно телу неизвестной почты, и ни имени, ни идентификатора
    контура в тексте нет. Вопрос, заданный до сверки, отдал бы постороннему
    список контуров почты — ровно оракул, отвергнутый решением владельца.
    """
    await create_person_as(
        client, neighbour.admin, email=contour.admin.email, password=contour.admin.password
    )
    ghost = Person(uuid.uuid4(), f"ghost-{uuid.uuid4().hex[:8]}@example.test", "мимо", "manager")

    no_such_user = await login(client, ghost)
    wrong_password = await login(client, contour.admin, password="совершенно-другой-пароль")

    assert wrong_password.status_code == no_such_user.status_code == 401, wrong_password.text
    assert wrong_password.content == no_such_user.content
    assert wrong_password.json() == {"detail": LOGIN_FAILED}
    for leak in (CONTOUR_NAME, NEIGHBOUR_NAME, str(contour.tenant_id), str(neighbour.tenant_id)):
        assert leak not in wrong_password.text, f"ответ на неверный пароль называет {leak!r}"
    assert "set-cookie" not in wrong_password.headers


async def test_every_login_attempt_checks_exactly_the_cap_of_hashes(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    crowd: Crowd,
    migrated_db: str,
    verify_calls: list[str],
) -> None:
    """Число проверок хеша ФИКСИРОВАНО: шесть раскладов — ровно ``LOGIN_HASH_CHECKS`` у каждого.

    Время ответа формы не должно говорить, в скольких контурах заведена почта.
    Утверждается СЧЁТ вызовов, а не время. Статусы сверены рядом — иначе расклад
    мог бы мерить не то, что назван.
    """
    cap = auth_api.LOGIN_HASH_CHECKS
    # Две учётки, одно совпадение: почта менеджера A есть и в B, с другим паролем.
    _lay_person(migrated_db, neighbour.tenant_id, contour.manager.email, STRANGER_PASSWORD)
    # Две учётки, два совпадения: почта и пароль администратора A есть и в B.
    _lay_person(migrated_db, neighbour.tenant_id, contour.admin.email, contour.admin.password)

    ghost = Person(uuid.uuid4(), f"ghost-{uuid.uuid4().hex[:8]}@example.test", "мимо", "manager")
    crowded = Person(uuid.uuid4(), crowd.email, crowd.password, "manager")
    cases: list[tuple[str, Person, str | None, int]] = [
        ("неизвестная почта", ghost, None, 401),
        ("одна учётка, пароль мимо", neighbour.manager, "не-тот-пароль", 401),
        ("одна учётка, пароль верный", neighbour.manager, None, 204),
        ("две учётки, одно совпадение", contour.manager, None, 204),
        ("две учётки, два совпадения", contour.admin, None, 409),
        (f"{cap + 1} учёток — сверх потолка", crowded, None, 401),
    ]

    counted: dict[str, int] = {}
    statuses: dict[str, int] = {}
    for name, person, password, _ in cases:
        client.cookies.clear()
        verify_calls.clear()
        response = await login(client, person, password)
        counted[name] = len(verify_calls)
        statuses[name] = response.status_code

    assert statuses == {name: status for name, _, _, status in cases}, statuses
    assert counted == {name: cap for name, _, _, _ in cases}, (
        f"число проверок хеша зависит от числа учёток почты (ждали {cap} у всех): {counted}"
    )


async def test_an_email_over_the_cap_is_refused_loudly_with_the_same_checks(
    client: AsyncClient,
    crowd: Crowd,
    verify_calls: list[str],
    auth_log: list[dict[str, Any]],
) -> None:
    """Сверх потолка — 401, ровно ``LOGIN_HASH_CHECKS`` проверок и строка ``auth.login.over_cap``.

    Отказ громкий в логе, а не тихий: «проверить первые четыре» сделало бы
    пятую учётку недостижимой без единого следа. Почты в строке лога нет —
    журнал процесса не место персональным данным.
    """
    cap = auth_api.LOGIN_HASH_CHECKS
    response = await login(client, Person(uuid.uuid4(), crowd.email, crowd.password, "manager"))

    assert response.status_code == 401, response.text
    assert response.json() == {"detail": LOGIN_FAILED}
    assert len(verify_calls) == cap, verify_calls
    lines = [line for line in auth_log if line["event"] == "auth.login.over_cap"]
    assert len(lines) == 1, auth_log
    assert lines[0]["rows"] == cap + 1, lines[0]
    assert crowd.email not in repr(lines[0]), f"строка лога несёт почту: {lines[0]}"


async def test_an_inactive_or_hashless_account_never_matches(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Неактивная учётка с верным паролем и учётка без хеша не совпадают НИКОГДА.

    Половина вторая сильнее первой: сверка, которой ЛЮБОЙ хеш отвечает «да»,
    всё равно никого не впускает — слоты таких учёток и добивка сверяются с
    ``DUMMY_HASH`` и в совпадения не попадают по построению, а не потому, что
    фиктивный хеш не сошёлся. Служебная учётка агента — ровно такая (без пароля
    и неактивная, ``test_agent_identity.py``).

    **Расклада два, и второй — не повтор первого.** На общей почте (неактивная
    в A, беспарольная в B) прежний читатель отвечал «никого» уже потому, что
    строк две, и узел был бы зелен у входа, который впускает беспарольную
    учётку. Поэтому беспарольная АКТИВНАЯ учётка стоит и одна на своей почте:
    прежний вход сверял её с ``DUMMY_HASH`` и впускал, если проверка дала «да» —
    а открытый текст фиктивного хеша лежит в исходнике.
    """
    password = "пароль-спящей-учётки-77a1"
    shared = f"dormant-{uuid.uuid4().hex[:8]}@example.test"
    _lay_person(migrated_db, contour.tenant_id, shared, password, active=False)
    _lay_person(migrated_db, neighbour.tenant_id, shared, None)
    hashless = f"hashless-{uuid.uuid4().hex[:8]}@example.test"
    _lay_person(migrated_db, contour.tenant_id, hashless, None)
    people = {
        "неактивная и беспарольная на одной почте": Person(uuid.uuid4(), shared, password, "x"),
        "беспарольная активная одна": Person(uuid.uuid4(), hashless, password, "x"),
    }

    honest = {name: (await login(client, person)).status_code for name, person in people.items()}
    assert honest == dict.fromkeys(people, 401), honest

    monkeypatch.setattr(auth_api, "verify_password", lambda stored_hash, password: True)
    for name, person in people.items():
        credulous = await login(client, person)
        assert credulous.status_code == 401, (
            f"{name}: учётка совпала на входе, когда проверка хеша сказала «да» — "
            f"{credulous.status_code} {credulous.text}"
        )
        assert credulous.json() == {"detail": LOGIN_FAILED}
        assert "set-cookie" not in credulous.headers


async def test_the_contour_question_does_not_spend_the_throttle(
    client: AsyncClient, contour: Contour, neighbour: Contour, migrated_db: str
) -> None:
    """Вопрос — не отказ: ``MAX_FAILED_ATTEMPTS`` ответов 409 подряд не запирают вход.

    Пароль верный, значит перебора нет: человек, перечитавший вопрос и
    отправивший форму заново, не должен упереться в 429 на собственном пароле.
    """
    _lay_person(migrated_db, neighbour.tenant_id, contour.admin.email, contour.admin.password)

    statuses = [
        (await login(client, contour.admin)).status_code
        for _ in range(auth_api.MAX_FAILED_ATTEMPTS)
    ]
    assert statuses == [409] * auth_api.MAX_FAILED_ATTEMPTS, statuses

    chosen = await login(client, contour.admin, contour=neighbour.tenant_id)
    assert chosen.status_code == 204, (
        f"ответы выбора израсходовали счётчик троттлинга: {chosen.status_code} {chosen.text}"
    )
