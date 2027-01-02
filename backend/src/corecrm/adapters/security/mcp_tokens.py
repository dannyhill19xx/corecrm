"""Ключ внешнего агента: у агента — ключ, в базе — его sha256 (ревизия ``0056``).

Форма — :mod:`corecrm.adapters.security.sessions`, и хэш берётся оттуда же: второе правило «как
хранится секрет» разошлось бы с первым молча.

**Ключ выпускают и отзывают глаголы ``corecrm mcp issue | revoke`` ролью владельца**, поэтому
здесь только чтение и отметка использования: процесс, открытый наружу, ключей не создаёт.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from corecrm.adapters.db.uow import Database
from corecrm.adapters.security.sessions import TOKEN_BYTES, token_digest
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

__all__ = ["MCP_TOKEN_PREFIX", "McpTokenStore", "ResolvedMcpToken", "new_mcp_token"]

#: Узнаваемое начало ключа: сканер секретов и человек отличают его от прочих строк.
MCP_TOKEN_PREFIX: Final = "corecrm_mcp_"


def new_mcp_token() -> str:
    """Новый ключ. Показывается один раз; в базу ложится только его хэш."""
    return MCP_TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


@dataclass(frozen=True, slots=True)
class ResolvedMcpToken:
    """Действующий ключ: чей он и какой."""

    tenant: TenantId
    user_id: UserId
    token_id: UUID


class McpTokenStore:
    """Чтение ключей поверх :class:`~corecrm.adapters.db.uow.Database`."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def resolve(self, actor: Actor, token: str) -> ResolvedMcpToken | None:
        """Действующий ключ либо ``None``: «отозван», «истёк» и «не было» неразличимы."""
        if not token.startswith(MCP_TOKEN_PREFIX):
            return None
        async with self._database.unit_of_work(actor) as connection:
            cursor = await connection.execute(
                "select tenant_id, user_id, token_id from app.resolve_mcp_token(%s)",
                (token_digest(token),),
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        return ResolvedMcpToken(
            tenant=TenantId(UUID(str(row[0]))),
            user_id=UserId(UUID(str(row[1]))),
            token_id=UUID(str(row[2])),
        )

    async def touch(self, actor: Actor, token_id: UUID) -> None:
        """Отметить использование — не чаще раза в минуту, чтобы чтения не писали на каждом шаге."""
        async with self._database.unit_of_work(actor) as connection:
            await connection.execute(
                "update app.mcp_token set last_used_at = now()"
                " where id = %s"
                "   and (last_used_at is null or last_used_at < now() - interval '1 minute')",
                (str(token_id),),
            )
