"""mcp_token: ключ доступа внешнего агента к поверхности MCP

Revision ID: 0056_mcp_token
Revises: 0055_task_board
Create Date: 2027-01-01

## Предмет

Поверхность MCP (``corecrm mcp serve``) отвечает ВНЕШНЕМУ агенту от имени конкретного человека
контура. Браузерная сессия для этого не годится: вход отзывает все прежние сессии человека
(``SessionStore.revoke_all_for``), то есть ключ агента умирал бы при каждом входе своего хозяина,
а срок сессии — часы. Отсюда отдельная строка со своим сроком, именем и отзывом.

Форма — ``app.session`` (``0002_access``) дословно там, где предмет тот же: в базе лежит sha256,
а не ключ; поиск идёт по одному хэшу, поэтому уникальный индекс без ``tenant_id``; ``delete``
прикладной роли не выдан — ключ отзывают, а не стирают.

## Чем ключ УЖЕ сессии

* ``expires_at`` обязателен и правке прикладной ролью недоступен: продления на активности нет.
* ``insert`` прикладной роли НЕ выдан: ключ выпускает администратор контура глаголом
  ``corecrm mcp issue`` ролью владельца. Процесс, открытый наружу, не может завести себе второй.
* ``update`` выдан одной колонкой — ``last_used_at``. Отзыв тоже делает глагол.

## Дверь ``app.resolve_mcp_token(text)``

Тенант определяется ПО ключу, то есть поставить тенант-контекст заранее не из чего — довод
``app.resolve_session`` слово в слово. Отозванный и истёкший ключ дверь не возвращает вовсе.
Активность человека проверяет не она, а сборка актора (``api.deps.load_actor``): второй дом того
же правила разошёлся бы с первым.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0056_mcp_token"
down_revision: str | None = "0055_task_board"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0055: одна форма на весь проект.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

RESOLVE_DOOR = "app.resolve_mcp_token(text)"


def upgrade() -> None:
    op.execute(
        """
        create table app.mcp_token (
          id           uuid        not null primary key,
          tenant_id    uuid        not null references app.tenant (id),
          user_id      uuid        not null,
          name         text        not null,
          token_hash   text        not null,
          created_at   timestamptz not null default now(),
          expires_at   timestamptz not null,
          last_used_at timestamptz,
          revoked_at   timestamptz,
          constraint mcp_token_user_same_tenant_fk
            foreign key (tenant_id, user_id) references app.app_user (tenant_id, id),
          constraint mcp_token_name_form check (name = btrim(name) and name <> ''
                                                and length(name) <= 100),
          constraint mcp_token_expires_later check (expires_at > created_at)
        )
        """
    )
    # Как у `session_token_hash_uq`: поиск идёт по одному хэшу, тенант ещё неизвестен.
    op.execute("create unique index mcp_token_hash_uq on app.mcp_token (token_hash)")
    op.execute("create index mcp_token_tenant_user_idx on app.mcp_token (tenant_id, user_id)")

    op.execute("alter table app.mcp_token enable row level security")
    op.execute("alter table app.mcp_token force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.mcp_token
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant select, update (last_used_at) on app.mcp_token to {APP_ROLE}")

    op.execute(
        """
        create function app.resolve_mcp_token(p_token_hash text)
        returns table (tenant_id uuid, user_id uuid, token_id uuid)
        language sql
        stable
        security definer
        set search_path = pg_catalog, app, pg_temp
        as $$
          select t.tenant_id, t.user_id, t.id
            from app.mcp_token t
           where t.token_hash = p_token_hash
             and t.revoked_at is null
             and now() < t.expires_at
        $$
        """
    )
    op.execute(f"revoke all on function {RESOLVE_DOOR} from public")
    op.execute(f"grant execute on function {RESOLVE_DOOR} to {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"revoke all on function {RESOLVE_DOOR} from {APP_ROLE}")
    op.execute(f"drop function {RESOLVE_DOOR}")
    op.execute(f"revoke select, update (last_used_at) on app.mcp_token from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.mcp_token")
    op.execute("drop table app.mcp_token")
