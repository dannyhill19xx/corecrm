"""foundation: схемы app и audit, тенант, пользователь, RLS с FORCE и политиками

Revision ID: 0001_foundation
Revises:
Create Date: 2026-08-08

Первая ревизия скелета. Здесь появляются ровно две доменные таблицы — тенант и
пользователь, — но появляется и правило, по которому будут заводиться все
остальные: таблица не считается созданной, пока на ней нет `enable` + `force row
level security`, политики изоляции и явных грантов роли приложения.

Три вещи, которые здесь неочевидны:

* **`force row level security`, а не только `enable`.** Владелец таблицы политики
  обходит. Без FORCE весь аудит перестаёт быть достоверным ровно в тот момент,
  когда кто-нибудь подключится владельцем.
* **`nullif(current_setting('app.tenant_id', true), '')`.** Проверено на живом
  PostgreSQL 18.4: после `set_config(..., is_local => true)` и COMMIT кастомный
  GUC остаётся **пустой строкой**, а не SQL NULL, и `''::uuid` — это ошибка
  `invalid input syntax for type uuid: ""`, а не NULL. Без `nullif` запрос вне
  контекста тенанта падал бы с ошибкой вместо того, чтобы вернуть ноль строк
  (fail-closed).
* **Роль `corecrm_app` создаётся идемпотентно и НЕ удаляется в `downgrade`.**
  Роль — объект кластера, а не схемы: в поставке её заводит `initdb`, и снести
  её откатом миграции значило бы сломать соседние базы того же кластера.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from alembic import op

revision: str = "0001_foundation"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Предикат изоляции. Одна строка на весь проект — расхождение форм между
#: таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"


def _quote_literal(value: str) -> str:
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


def _ensure_app_role() -> None:
    """Завести роль приложения, если её ещё нет.

    NOBYPASSRLS указан явно, хотя это и умолчание: guard-тест проверяет именно
    отсутствие обхода, и значение обязано быть видно в тексте миграции, а не
    подразумеваться.
    """
    op.execute(
        f"""
        do $$
        begin
          if not exists (select 1 from pg_roles where rolname = '{APP_ROLE}') then
            create role {APP_ROLE} login nobypassrls;
          end if;
        end $$;
        """
    )
    password = os.environ.get("CORECRM_APP_PASSWORD", "").strip()
    if password:
        op.execute(f"alter role {APP_ROLE} password {_quote_literal(password)}")


def upgrade() -> None:
    _ensure_app_role()

    op.execute("create schema app")
    op.execute("create schema audit")
    op.execute(f"grant usage on schema app to {APP_ROLE}")
    # На схему audit грантов нет намеренно: подделать журнал прикладная роль не
    # должна уметь. Таблицы аудита и их (неоднородные) гранты заводит план 01-02.

    # Только чтение служебной таблицы Alembic: GET /api/system/version отдаёт
    # версию схемы, а API ходит ролью corecrm_app, не владельцем. Без этого
    # гранта версия схемы видна из тестов (владелец) и null в проде — расхождение,
    # которое обнаружилось бы у заказчика. Таблицу к этому моменту уже создал сам
    # Alembic: версионную таблицу он заводит до запуска тела ревизии.
    op.execute(f"grant select on table public.alembic_version to {APP_ROLE}")

    # ---------------------------------------------------------------- tenant
    op.execute(
        """
        create table app.tenant (
          id           uuid        primary key,
          slug         text        not null unique,
          display_name text        not null,
          timezone     text        not null default 'Europe/Moscow',
          created_at   timestamptz not null default now()
        )
        """
    )
    op.execute("alter table app.tenant enable row level security")
    op.execute("alter table app.tenant force row level security")
    # У таблицы тенантов нет колонки tenant_id — её идентификатор и есть тенант.
    op.execute(
        f"""
        create policy tenant_isolation on app.tenant
          as permissive for all to {APP_ROLE}
          using      (id = {TENANT_GUC})
          with check (id = {TENANT_GUC})
        """
    )
    op.execute(f"grant select, insert, update, delete on app.tenant to {APP_ROLE}")

    # -------------------------------------------------------------- app_user
    op.execute(
        """
        create table app.app_user (
          id           uuid        primary key,
          tenant_id    uuid        not null references app.tenant(id),
          email        text        not null,
          display_name text        not null,
          manager_id   uuid        references app.app_user(id),
          is_active    boolean     not null default true,
          created_at   timestamptz not null default now()
        )
        """
    )
    # Уникальность per-tenant, а не глобальная: глобальный unique — канал утечки
    # факта существования записи у другого тенанта (ошибки целостности RLS не
    # подавляет). lower(email) — потому что почта регистронезависима.
    op.execute(
        "create unique index app_user_tenant_email_uq on app.app_user (tenant_id, lower(email))"
    )
    # tenant_id первой колонкой: композитный индекс под предикат RLS.
    op.execute("create index app_user_tenant_manager_idx on app.app_user (tenant_id, manager_id)")
    op.execute("alter table app.app_user enable row level security")
    op.execute("alter table app.app_user force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.app_user
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant select, insert, update, delete on app.app_user to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками, потому что автогенерации нет. `pass` здесь сделал бы
    `test_downgrade_upgrade_roundtrip` либо вакуумно зелёным, либо красным на
    повторном `create schema app`.
    """
    op.execute(f"revoke select, insert, update, delete on app.app_user from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.app_user")
    op.execute("alter table app.app_user no force row level security")
    op.execute("alter table app.app_user disable row level security")
    op.execute("drop index app.app_user_tenant_manager_idx")
    op.execute("drop index app.app_user_tenant_email_uq")
    op.execute("drop table app.app_user")

    op.execute(f"revoke select, insert, update, delete on app.tenant from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.tenant")
    op.execute("alter table app.tenant no force row level security")
    op.execute("alter table app.tenant disable row level security")
    op.execute("drop table app.tenant")

    op.execute(f"revoke select on table public.alembic_version from {APP_ROLE}")
    op.execute(f"revoke usage on schema app from {APP_ROLE}")
    op.execute("drop schema audit")
    op.execute("drop schema app")
    # Роль corecrm_app не удаляется: объект кластера, а не схемы. См. докстроку.
