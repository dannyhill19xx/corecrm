"""Точка сборки актора: cookie → сессия → :class:`Actor` → ``actor_scope``.

Здесь и только здесь HTTP-запрос превращается в актора. Ни один роутер не
собирает его сам — иначе «кто это» стало бы решением каждого обработчика, и
рано или поздно один из них решил бы иначе.

**Почему запрос ролей живёт в этом файле, а не в адаптере.** Проверка прав не
должна жить в адаптере — это правило фазы, и оно проверяется грep-гейтом по
каталогу ``corecrm/adapters``. Чтение таблицы ``app.role_capability`` — ещё не
проверка, но и не безобидное соседство: адаптер, который умеет читать права,
через один рефакторинг умеет их и сравнивать. Поэтому набор прав собирается на
границе API — ровно там, где ``ARCHITECTURE §1`` размещает сборку
``Actor(human)``, — и передаётся дальше уже посчитанным.

**Служебный актор.** Резолверы ``app.resolve_login`` и ``app.resolve_session``
вызываются до того, как тенант известен, а транзакции без актора не существует.
Поэтому такой вызов открывается под :func:`service_actor` — актором с нулевыми
идентификаторами и **пустым** набором прав. Пустой набор означает «нельзя
ничего» (см. ``app/authz.py``), а нулевой тенант в GUC означает, что любой
запрос этой транзакции, не идущий через ``SECURITY DEFINER``, вернёт ноль строк.
Обе половины — fail-closed.

**Цена в круговых запросах.** Аутентифицированный запрос стоит три транзакции:
резолв сессии, сборка актора, отметка активности. Это осознанный размен на
локальном сокете: слить их в одну означало бы либо читать права в адаптере, либо
писать SQL сессий в этом файле. Шина команд (план 01-08) получит уже собранного
актора и ничего к этому не добавит.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from corecrm.adapters.db.uow import Database
from corecrm.adapters.security.sessions import SESSION_COOKIE, SessionStore
from corecrm.app.context import actor_scope
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

__all__ = [
    "NOT_AUTHENTICATED",
    "SESSION_COOKIE",
    "ActorProfile",
    "Session",
    "close_database",
    "current_token",
    "get_database",
    "get_session_store",
    "load_actor",
    "open_database",
    "require_session",
    "resolve_profile",
    "service_actor",
]

#: Единый текст для «сессии нет» и «сессия больше не действует». Различать их
#: наружу незачем: и то и другое означает «войдите заново».
NOT_AUTHENTICATED = "Нужно войти"

_NIL = UUID(int=0)

_database: Database | None = None


# ---------------------------------------------------------------------------
# Жизненный цикл пула
# ---------------------------------------------------------------------------


async def open_database() -> None:
    """Открыть пул приложения. Повторный вызов — no-op."""
    global _database
    if _database is not None:
        return
    database = Database()
    await database.open()
    _database = database


async def close_database() -> None:
    """Закрыть пул. Повторный вызов — no-op."""
    global _database
    if _database is None:
        return
    await _database.close()
    _database = None


def get_database() -> Database:
    """Пул приложения.

    Отсутствие объявляется вслух: процесс, поднятый без ``CORECRM_DATABASE_URL``,
    отвечает только на ``/healthz``, и попытка войти обязана сказать почему, а не
    упасть где-то внутри драйвера.
    """
    if _database is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="База данных недоступна",
        )
    return _database


def get_session_store() -> SessionStore:
    """Хранилище сессий поверх того же пула."""
    return SessionStore(get_database())


# ---------------------------------------------------------------------------
# Сборка актора
# ---------------------------------------------------------------------------


def service_actor(tenant: TenantId | None = None, user_id: UserId | None = None) -> Actor:
    """Актор для транзакции, в которой тенант ещё не известен или права ещё не прочитаны.

    Права пустые намеренно: под этим актором не выполняется ни одна операция,
    требующая разрешения, — только вызов ``SECURITY DEFINER``-резолвера и работа
    с собственной сессией. Если пустой набор когда-нибудь начнёт означать
    «проверка не настроена, пропустить», этот актор станет универсальным ключом;
    тест ``test_an_actor_without_any_rights_is_denied_everything`` держит его
    закрытым.
    """
    return Actor(
        kind="system",
        id=UserId(_NIL) if user_id is None else user_id,
        tenant=TenantId(_NIL) if tenant is None else tenant,
        capabilities=frozenset(),
    )


#: Роль человека и её права одним запросом. ``left join`` — потому что человек
#: без роли существует (колонка ``role_id`` nullable) и обязан получить пустой
#: набор, а не отсутствие строки: «роли нет» — это «нельзя ничего», а не ошибка.
_ACTOR_SQL = (
    "select u.email, u.display_name, u.is_active, r.code,"
    "       coalesce(array_agg(rc.capability) filter (where rc.capability is not null),"
    "                array[]::text[])"
    "  from app.app_user u"
    "  left join app.role r"
    "         on r.tenant_id = u.tenant_id and r.id = u.role_id"
    "  left join app.role_capability rc"
    "         on rc.tenant_id = u.tenant_id and rc.role_id = u.role_id"
    " where u.id = %s"
    " group by u.email, u.display_name, u.is_active, r.code"
)


@dataclass(frozen=True, slots=True)
class ActorProfile:
    """Собранный актор вместе с тем, что показывает ``GET /api/me``."""

    actor: Actor
    email: str
    display_name: str
    role: str | None


async def load_actor(tenant: TenantId, user_id: UserId) -> ActorProfile | None:
    """Прочитать роль и её права, вернуть готового актора.

    Транзакция открывается служебным актором **того же тенанта**: RLS сужает
    выборку до одного контура, поэтому прочитать человека соседнего тенанта
    нельзя даже при подделанном идентификаторе.
    """
    database = get_database()
    async with database.unit_of_work(service_actor(tenant, user_id)) as connection:
        cursor = await connection.execute(_ACTOR_SQL, (str(user_id),))
        row = await cursor.fetchone()

    if row is None:
        return None
    email, display_name, is_active, role_code, granted = row
    if not bool(is_active):
        return None

    return ActorProfile(
        actor=Actor(
            kind="human",
            id=user_id,
            tenant=tenant,
            capabilities=frozenset(str(item) for item in granted),
        ),
        email=str(email),
        display_name=str(display_name),
        role=None if role_code is None else str(role_code),
    )


def current_token(request: Request) -> str | None:
    """Токен сессии из cookie, если он есть."""
    return request.cookies.get(SESSION_COOKIE)


async def resolve_profile(request: Request) -> ActorProfile | None:
    """Полный путь «cookie → актор». ``None`` — сессии нет либо она не действует."""
    token = current_token(request)
    if not token:
        return None

    store = get_session_store()
    resolved = await store.resolve(service_actor(), token)
    if resolved is None:
        return None

    profile = await load_actor(resolved.tenant, resolved.user_id)
    if profile is None:
        return None

    await store.touch(profile.actor, token)
    return profile


async def require_session(request: Request) -> AsyncIterator[ActorProfile]:
    """Зависимость FastAPI: без действующей сессии — 401, иначе актор в контексте.

    Зависимость **асинхронная** намеренно. Синхронную генераторную зависимость
    FastAPI исполняет в пуле потоков с копией контекста, и установленный там
    ``ContextVar`` до обработчика не доезжает — то есть ``current_actor()``
    внутри роутера бросал бы ``NoActorContext``. Асинхронная живёт в том же
    контексте исполнения, что и обработчик.
    """
    profile = await resolve_profile(request)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=NOT_AUTHENTICATED)
    with actor_scope(profile.actor):
        yield profile


#: Аннотация для обработчиков. ``Annotated``, а не значение по умолчанию:
#: ``Depends(...)`` в дефолте аргумента — вычисление на этапе определения
#: функции, и линтер справедливо на это ругается.
Session = Annotated[ActorProfile, Depends(require_session)]
