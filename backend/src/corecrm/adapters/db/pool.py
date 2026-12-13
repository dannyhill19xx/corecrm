"""Пул соединений для служебного чтения версии схемы.

Пул **приватный**: наружу из этого модуля торчит ровно одно именованное чтение —
версия схемы для ``GET /api/system/version``. Причина не в стиле: единственный
путь записи обязан быть единственным и на уровне доступности API. Если из любого
места можно взять соединение, то можно и записать мимо шины команд, а вместе с
этим мимо ``action_log`` и мимо аудита.

**Этот модуль не является путём к данным.** Доменные чтения и все записи ходят
через :class:`corecrm.adapters.db.uow.Database`, где транзакция открывается
только вместе с тенант-контекстом. Здесь контекст не ставится намеренно и
осмысленно: ``public.alembic_version`` — служебная таблица кластера, у неё нет
``tenant_id``, а её содержимое и так публикуется в ответе о версии.

``psycopg_dsn`` живёт здесь и переиспользуется обёрткой транзакции: приведение
DSN — свойство драйвера, и второй его копии в проекте быть не должно.
"""

from __future__ import annotations

from psycopg import AsyncConnection
from psycopg.rows import TupleRow
from psycopg_pool import AsyncConnectionPool

__all__ = ["close_pool", "is_open", "open_pool", "psycopg_dsn", "read_schema_version"]

_Pool = AsyncConnectionPool[AsyncConnection[TupleRow]]

_pool: _Pool | None = None


def psycopg_dsn(url: str) -> str:
    """Убрать диалект SQLAlchemy из DSN.

    Alembic хочет ``postgresql+psycopg://``, psycopg — обычный ``postgresql://``.
    Одна переменная окружения обслуживает оба, поэтому приведение живёт в коде,
    а не в инструкции для человека.
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    return f"{scheme.partition('+')[0]}://{rest}"


async def open_pool(database_url: str, *, min_size: int = 1, max_size: int = 8) -> None:
    """Открыть пул. Повторный вызов — no-op."""
    global _pool
    if _pool is not None:
        return
    pool: _Pool = AsyncConnectionPool(
        conninfo=psycopg_dsn(database_url),
        min_size=min_size,
        max_size=max_size,
        open=False,
    )
    await pool.open(wait=True, timeout=10.0)
    _pool = pool


async def close_pool() -> None:
    """Закрыть пул. Повторный вызов — no-op."""
    global _pool
    if _pool is None:
        return
    await _pool.close()
    _pool = None


def is_open() -> bool:
    return _pool is not None


async def read_schema_version() -> str | None:
    """Ревизия схемы из ``alembic_version``.

    ``None`` означает «миграции не применялись», и это честный ответ, а не
    подставленная строка: экран, показывающий версию, обязан отличать
    «не применены» от «применены и вот такая».
    """
    if _pool is None:
        return None
    async with _pool.connection() as conn:
        cursor = await conn.execute("select version_num from alembic_version")
        row = await cursor.fetchone()
    if row is None:
        return None
    return str(row[0])
