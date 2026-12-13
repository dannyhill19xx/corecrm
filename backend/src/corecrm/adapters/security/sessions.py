"""Серверная сессия: токен у браузера, его sha256 — в базе (ASVS V3.4).

**Почему сессия в таблице, а не JWT.** Ревокация нужна немедленная: ``ACCESS-03``
говорит «доступ пропадёт сразу», и выход из системы обязан действовать со
следующего запроса. У JWT отзыв делается списком отозванных — то есть той же
таблицей, только рядом с токеном, который всё равно продолжает быть валидным для
всех, кто список не спросил. Горизонтального масштаба, ради которого JWT берут, у
on-prem-контура нет.

**Почему в базе хеш.** Утечка дампа таблицы сессий не даёт войти ни под кем:
из sha256 токен не восстанавливается. Это то же соображение, по которому в базе
лежит argon2 пароля, а не пароль.

**Почему методы принимают актора, а не заводят его сами.** ``unit_of_work``
требует актора — это единственная дверь к соединению. Кто именно открывает
транзакцию, решает точка сборки (``corecrm.api.deps``), а не адаптер: адаптер,
умеющий выдумать себе актора, умеет и выдумать себе тенанта.

**Чего в этом модуле нет.** Ни одного решения о правах. Роль и её набор прав
читает сборка актора на границе API; здесь только жизненный цикл сессии.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from corecrm.adapters.db.uow import Database
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

__all__ = [
    "ABSOLUTE_TTL",
    "IDLE_TTL",
    "SESSION_COOKIE",
    "LoginCandidate",
    "ResolvedSession",
    "SessionStore",
    "new_token",
    "token_digest",
]

#: Имя cookie. Без префикса ``__Host-``: он требует ``Secure`` **и** отсутствия
#: ``Domain`` **и** ``Path=/``, но по ``http://`` браузер такую cookie отвергает
#: целиком — включая dev-контур на localhost, где TLS не терминируется.
SESSION_COOKIE: Final = "corecrm_session"

#: 32 байта энтропии в base64url — 43 символа. ``secrets``, а не ``random``:
#: предсказуемый идентификатор сессии эквивалентен отсутствию пароля.
TOKEN_BYTES: Final = 32

#: Простой (idle) таймаут: сессия живёт, пока ею пользуются.
IDLE_TTL: Final = timedelta(hours=12)

#: Абсолютный потолок. Без него сессия, которую дёргают раз в час, не истекает
#: никогда — то есть украденная cookie действует бессрочно. Значения пока
#: константы модуля, а не настройки процесса: ни один контур фазы 1 их не
#: переопределяет, и объявлять переменную окружения без потребителя значило бы
#: заводить конфигурацию, которую никто не проверяет.
ABSOLUTE_TTL: Final = timedelta(days=7)


def new_token() -> str:
    """Новый токен сессии. Наружу уходит только он, в базу — только его хеш."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_digest(token: str) -> str:
    """sha256 токена в hex.

    Не argon2: токен — это 256 бит случайности, а не пароль. Перебирать его
    нечем, поэтому медленный хеш дал бы стоимость на каждом запросе и ни грамма
    защиты. Медленный хеш нужен там, где на входе низкая энтропия.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class LoginCandidate:
    """Что известно об одной учётке почты до проверки пароля."""

    tenant: TenantId
    user_id: UserId
    password_hash: str | None
    is_active: bool


@dataclass(frozen=True, slots=True)
class ResolvedSession:
    """Действующая сессия: тенант, человек и срок."""

    tenant: TenantId
    user_id: UserId
    expires_at: datetime


class SessionStore:
    """Жизненный цикл сессии поверх :class:`~corecrm.adapters.db.uow.Database`."""

    def __init__(self, database: Database) -> None:
        self._database = database

    # ------------------------------------------------------------------ вход

    async def find_logins(
        self, actor: Actor, email: str, *, limit: int
    ) -> tuple[LoginCandidate, ...]:
        """Все учётки почты через ``app.resolve_login`` — до ``limit`` строк, в его порядке.

        Резолвер — ``SECURITY DEFINER``, и это здесь необходимо: тенант
        определяется **по почте**, то есть в момент запроса его ещё не из чего
        поставить, а предикат политики без тенанта даёт ноль строк.

        **Строки отдаются как есть — включая неактивные и без хеша, — и решения
        здесь нет ни одного.** Уникальность почты в проекте per-tenant
        (``0001_foundation``), а форма входа тенант не спрашивает, поэтому одной
        почте законно соответствует несколько учёток. До решения владельца по
        ``D-11-12`` (2026-11-04) читатель брал ``limit 2`` и отвечал «никого» на
        двух строках: выбрать первого попавшегося означало бы впустить владельца
        одной почты в чужой контур. Но тот же отказ отдавал администратору
        ЛЮБОГО контура способ закрыть вход человеку соседнего — завести у себя
        его почту (``user.create``, ``tenant create --admin-email``). Теперь
        **пароль выбирает учётку**: кого впустить, решает сверка входа
        (:func:`corecrm.api.auth.confirmed_accounts`) — она сверяет пароль с
        каждой строкой фиксированным числом проверок хеша, неактивную и
        беспарольную не впускает никогда, а при нескольких совпадениях спрашивает
        контур. Читатель только читает.

        ``limit`` — параметр, а не константа модуля: потолок числа учёток почты —
        решение входа (``LOGIN_HASH_CHECKS``), и вход просит на одну строку
        больше, чтобы отличить «ровно потолок» от «сверх потолка». Порядок —
        порядок резолвера (``order by u.tenant_id``), и его же видит человек в
        вопросе о контуре.
        """
        async with self._database.unit_of_work(actor) as connection:
            cursor = await connection.execute(
                "select tenant_id, user_id, password_hash, is_active"
                " from app.resolve_login(%s) limit %s",
                (email, limit),
            )
            rows = await cursor.fetchall()

        return tuple(
            LoginCandidate(
                tenant=TenantId(UUID(str(tenant_id))),
                user_id=UserId(UUID(str(user_id))),
                password_hash=None if password_hash is None else str(password_hash),
                is_active=bool(is_active),
            )
            for tenant_id, user_id, password_hash, is_active in rows
        )

    async def record_login(self, actor: Actor, *, refreshed_hash: str | None = None) -> None:
        """Отметить успешный вход и, если нужно, переписать хеш пароля.

        Пересчёт хеша возможен ровно здесь: это единственный момент, когда
        открытый пароль был в памяти. Без него повышение параметров argon2 в
        будущем не коснулось бы ни одной существующей учётки.
        """
        async with self._database.unit_of_work(actor) as connection:
            if refreshed_hash is None:
                await connection.execute(
                    "update app.app_user set last_login_at = now() where id = %s",
                    (str(actor.id),),
                )
            else:
                await connection.execute(
                    "update app.app_user set last_login_at = now(), password_hash = %s"
                    " where id = %s",
                    (refreshed_hash, str(actor.id)),
                )

    # --------------------------------------------------------------- сессия

    async def create(self, actor: Actor, *, session_id: UUID) -> tuple[str, datetime]:
        """Завести сессию и вернуть ``(токен, срок действия)``.

        Токен возвращается вызывающему один раз и больше не существует нигде,
        кроме cookie браузера.
        """
        token = new_token()
        async with self._database.unit_of_work(actor) as connection:
            cursor = await connection.execute(
                "insert into app.session"
                " (id, tenant_id, user_id, token_hash, expires_at)"
                " values (%s, %s, %s, %s, now() + %s)"
                " returning expires_at",
                (
                    str(session_id),
                    str(actor.tenant),
                    str(actor.id),
                    token_digest(token),
                    IDLE_TTL,
                ),
            )
            row = await cursor.fetchone()
        if row is None:  # pragma: no cover - insert ... returning всегда даёт строку
            raise RuntimeError("сессия не создана: insert ... returning не вернул строку")
        return token, _as_datetime(row[0])

    async def resolve(self, actor: Actor, token: str) -> ResolvedSession | None:
        """Действующая сессия по токену, либо ``None``.

        Второй и последний ``SECURITY DEFINER``-путь: тенант определяется по
        токену, поэтому поставить тенант-контекст заранее не из чего. Отозванные
        и истёкшие сессии резолвер не возвращает вовсе — «протухла» и «не
        существует» неразличимы и снаружи, и внутри.
        """
        async with self._database.unit_of_work(actor) as connection:
            cursor = await connection.execute(
                "select tenant_id, user_id, expires_at from app.resolve_session(%s)",
                (token_digest(token),),
            )
            row = await cursor.fetchone()

        if row is None:
            return None
        return ResolvedSession(
            tenant=TenantId(UUID(str(row[0]))),
            user_id=UserId(UUID(str(row[1]))),
            expires_at=_as_datetime(row[2]),
        )

    async def touch(self, actor: Actor, token: str) -> None:
        """Продлить сессию на активности, не выходя за абсолютный потолок.

        ``least(created_at + ABSOLUTE_TTL, now() + IDLE_TTL)``: работающий
        человек не выбрасывается посреди дня, а украденная cookie всё равно
        перестаёт действовать через неделю после входа.
        """
        async with self._database.unit_of_work(actor) as connection:
            await connection.execute(
                "update app.session"
                "   set last_seen_at = now(),"
                "       expires_at = least(created_at + %s, now() + %s)"
                " where token_hash = %s and revoked_at is null",
                (ABSOLUTE_TTL, IDLE_TTL, token_digest(token)),
            )

    async def revoke(self, actor: Actor, token: str) -> None:
        """Отозвать сессию немедленно.

        Отметка, а не удаление строки: «кто и когда входил» относится к тому же
        классу фактов, что и аудит действий, и стирать его выходом из системы
        нельзя. Повторный отзыв — no-op.
        """
        async with self._database.unit_of_work(actor) as connection:
            await connection.execute(
                "update app.session set revoked_at = now()"
                " where token_hash = %s and revoked_at is null",
                (token_digest(token),),
            )

    async def revoke_all_for(self, actor: Actor) -> None:
        """Отозвать все действующие сессии человека.

        Вызывается перед выдачей новой при входе: идентификатор сессии обязан
        меняться, иначе заранее подсунутый жертве токен становится действующим
        ровно в момент, когда она вошла (session fixation, ASVS V3.3).
        """
        async with self._database.unit_of_work(actor) as connection:
            await connection.execute(
                "update app.session set revoked_at = now()"
                " where user_id = %s and revoked_at is null",
                (str(actor.id),),
            )


def _as_datetime(value: object) -> datetime:
    """Значение ``timestamptz`` из psycopg. Отдельная функция ради строгой типизации."""
    if not isinstance(value, datetime):  # pragma: no cover - драйвер отдаёт datetime
        raise TypeError(f"ожидался timestamptz, получено {type(value)!r}")
    return value
