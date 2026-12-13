"""access: три роли, capability по типам объектов, серверные сессии, два резолвера

Revision ID: 0002_access
Revises: 0001_foundation
Create Date: 2026-08-08

Ревизия закрывает ACCESS-01: у пользователя есть роль, роль определяет права по
типам объектов, ролей три (D-16). Плюс серверная сессия — она выбрана вместо JWT
потому, что ревокация нужна немедленная (``ACCESS-03`` отзывает доступ «сразу»),
а горизонтального масштаба у on-prem-контура нет.

Что здесь неочевидно и стоило отдельного решения:

* **В БД лежит sha256 токена, а не токен.** Утечка дампа сессий не даёт войти:
  из хеша токен не восстанавливается. Уникальность объявлена на ``token_hash``
  и **глобальная, а не per-tenant** — в отличие от почты. Причина в том, что
  поиск сессии идёт по одному токену, до того как тенант известен: индекс с
  ``tenant_id`` первой колонкой был бы для этого запроса бесполезен. Утечкой
  существования это не является: подобрать чужой хеш нельзя, а конфликт
  уникальности на 256 битах энтропии недостижим.

* **Композитные внешние ключи ``(tenant_id, ...)`` вместо однокол`оночных.**
  ``app_user.role_id -> app.role(id)`` пропустил бы ссылку на роль ЧУЖОГО
  тенанта, а это прямая эскалация привилегий: capability приехали бы из
  соседнего контура. Поэтому ключи составные и упираются в уникальные индексы
  ``(tenant_id, id)``. RLS от этого не защищает: она фильтрует строки, а
  целостность проверяет система от имени владельца.

* **Ровно две ``SECURITY DEFINER``-функции.** Это единственные два места, где
  чтение идёт ДО установки тенант-контекста — потому что тенант в этот момент
  ещё неизвестен: по почте его только предстоит определить, по токену сессии —
  тоже. Обе с пиннингом ``search_path``, обе исполняются только ролью
  приложения, обе возвращают минимум полей. Список имён — контракт, сверяемый
  тестом ``test_db_guards.py::test_security_definer_functions_match_contract``:
  любая незаявленная функция такого рода роняет сборку.

  Обход RLS работает потому, что владелец схем — суперпользователь (это
  утверждается ``test_owner_privileges_match_the_declared_contract`` и записано
  в ``docs/BOM.md`` как контракт поставки). Если владельца когда-нибудь понизят,
  функции начнут возвращать ноль строк — вход перестанет работать целиком, а не
  протечёт.

* **Аудита у этих трёх таблиц нет.** ``app.role`` и ``app.role_capability`` —
  временно, до ревизии ``0004`` (план 01-08), где появляются триггеры;
  ``app.session`` — постоянно: сессии высокочастотны и содержат хеши токенов, их
  след — ``structlog``, а не ``change_log``. Все три объявлены в ``NOT_AUDITED``
  в ``tests/boundary/test_db_guards.py`` — это часть данной ревизии, а не чужой.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_access"
down_revision: str | None = "0001_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизии 0001. Расхождение форм между таблицами и есть
#: тот способ, которым RLS протекает, поэтому строка одна на весь проект.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Форма записи capability. Дублирует ``CAPABILITY_PATTERN`` из
#: ``corecrm.domain.access`` намеренно: проверка нужна и в типе, и в базе.
CAPABILITY_FORM = "^[a-z_]+:[a-z_]+$"


def _tenant_policy(table: str, column: str = "tenant_id") -> None:
    """Политика изоляции тенанта в канонической форме ревизии 0001."""
    op.execute(f"alter table {table} enable row level security")
    op.execute(f"alter table {table} force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on {table}
          as permissive for all to {APP_ROLE}
          using      ({column} = {TENANT_GUC})
          with check ({column} = {TENANT_GUC})
        """
    )


def upgrade() -> None:
    # Уникальный ключ, на который смотрят все композитные ссылки этой ревизии.
    # Заводится первым, потому что без него `foreign key (tenant_id, user_id)`
    # не создастся: PostgreSQL требует уникальный индекс ровно по этим колонкам.
    op.execute("create unique index app_user_tenant_id_uq on app.app_user (tenant_id, id)")

    # ------------------------------------------------------------------ role
    op.execute(
        """
        create table app.role (
          id           uuid not null primary key,
          tenant_id    uuid not null references app.tenant(id),
          code         text not null check (code in ('admin', 'head', 'manager')),
          display_name text not null,
          created_at   timestamptz not null default now()
        )
        """
    )
    # Ролей у тенанта ровно три, и код в пределах тенанта уникален: две роли
    # `manager` у одного тенанта означали бы два разных набора прав под одним
    # именем — расхождение, которое нечем разрешить.
    op.execute("create unique index role_tenant_code_uq on app.role (tenant_id, code)")
    # Цель композитных внешних ключей. Формально избыточен относительно
    # первичного ключа, по существу — нет: без него ссылка не может быть
    # ограничена тенантом.
    op.execute("create unique index role_tenant_id_uq on app.role (tenant_id, id)")
    _tenant_policy("app.role")
    # Гранты неоднородны и кодируют смысл: роли заводит онбординг тенанта под
    # ролью-владельцем, приложение их только читает. INSERT сюда из приложения
    # означал бы, что право можно выдать себе самому.
    op.execute(f"grant select on app.role to {APP_ROLE}")

    # ------------------------------------------------------- role_capability
    op.execute(
        f"""
        create table app.role_capability (
          tenant_id  uuid not null,
          role_id    uuid not null,
          capability text not null check (capability ~ '{CAPABILITY_FORM}'),
          primary key (tenant_id, role_id, capability),
          foreign key (tenant_id, role_id) references app.role (tenant_id, id)
        )
        """
    )
    _tenant_policy("app.role_capability")
    op.execute(f"grant select on app.role_capability to {APP_ROLE}")

    # -------------------------------------------------------------- app_user
    op.execute(
        """
        alter table app.app_user
          add column role_id       uuid,
          add column password_hash text,
          add column last_login_at timestamptz
        """
    )
    # Роль обязана принадлежать тому же тенанту, что и пользователь. Ссылка на
    # роль соседнего тенанта была бы эскалацией привилегий через данные.
    op.execute(
        """
        alter table app.app_user
          add constraint app_user_role_same_tenant_fk
          foreign key (tenant_id, role_id) references app.role (tenant_id, id)
        """
    )
    op.execute("create index app_user_tenant_role_idx on app.app_user (tenant_id, role_id)")

    # --------------------------------------------------------------- session
    op.execute(
        """
        create table app.session (
          id           uuid        not null primary key,
          tenant_id    uuid        not null,
          user_id      uuid        not null,
          token_hash   text        not null,
          created_at   timestamptz not null default now(),
          last_seen_at timestamptz not null default now(),
          expires_at   timestamptz not null,
          revoked_at   timestamptz,
          foreign key (tenant_id, user_id) references app.app_user (tenant_id, id)
        )
        """
    )
    # Единственный индекс проекта, у которого tenant_id НЕ первая колонка, и это
    # не недосмотр: поиск сессии идёт по одному токену, тенант в этот момент ещё
    # неизвестен. См. докстроку ревизии.
    op.execute("create unique index session_token_hash_uq on app.session (token_hash)")
    op.execute("create index session_tenant_user_idx on app.session (tenant_id, user_id)")
    _tenant_policy("app.session")
    # DELETE не выдан намеренно: сессия не удаляется, она истекает по времени
    # или отзывается отметкой `revoked_at`. Удаляемая сессия — это стёртый след
    # входа, а «кто и когда входил» относится к тому же классу фактов, что и
    # аудит действий.
    op.execute(f"grant select, insert, update on app.session to {APP_ROLE}")

    # ------------------------------------------- SECURITY DEFINER-резолверы
    #
    # Оба обходят RLS, и оба обязаны это делать: тенант ещё неизвестен, а
    # предикат политики без тенанта даёт ноль строк (fail-closed). Ограничения,
    # которыми обход сужен: пиннинг search_path (иначе подменённый путь увёл бы
    # выборку в чужую таблицу), execute только роли приложения, минимальный
    # набор возвращаемых полей и STABLE (ничего не пишут).
    op.execute(
        """
        create function app.resolve_login(p_email text)
        returns table (tenant_id uuid, user_id uuid, password_hash text, is_active boolean)
        language sql
        stable
        security definer
        set search_path = pg_catalog, app, pg_temp
        as $$
          select u.tenant_id, u.id, u.password_hash, u.is_active
            from app.app_user u
           where lower(u.email) = lower(p_email)
           order by u.tenant_id
        $$
        """
    )
    op.execute(
        """
        create function app.resolve_session(p_token_hash text)
        returns table (tenant_id uuid, user_id uuid, expires_at timestamptz)
        language sql
        stable
        security definer
        set search_path = pg_catalog, app, pg_temp
        as $$
          select s.tenant_id, s.user_id, s.expires_at
            from app.session s
           where s.token_hash = p_token_hash
             and s.revoked_at is null
             and now() < s.expires_at
        $$
        """
    )
    # PUBLIC получает EXECUTE на новую функцию по умолчанию — отобрать надо
    # явно, иначе «execute только для роли приложения» остаётся намерением.
    for signature in ("app.resolve_login(text)", "app.resolve_session(text)"):
        op.execute(f"revoke all on function {signature} from public")
        op.execute(f"grant execute on function {signature} to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни функций и предложила бы их удалить.
    """
    for signature in ("app.resolve_session(text)", "app.resolve_login(text)"):
        op.execute(f"revoke all on function {signature} from {APP_ROLE}")
        op.execute(f"drop function {signature}")

    op.execute(f"revoke select, insert, update on app.session from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.session")
    op.execute("alter table app.session no force row level security")
    op.execute("alter table app.session disable row level security")
    op.execute("drop index app.session_tenant_user_idx")
    op.execute("drop index app.session_token_hash_uq")
    op.execute("drop table app.session")

    op.execute("drop index app.app_user_tenant_role_idx")
    op.execute("alter table app.app_user drop constraint app_user_role_same_tenant_fk")
    op.execute(
        "alter table app.app_user"
        " drop column last_login_at,"
        " drop column password_hash,"
        " drop column role_id"
    )

    op.execute(f"revoke select on app.role_capability from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.role_capability")
    op.execute("alter table app.role_capability no force row level security")
    op.execute("alter table app.role_capability disable row level security")
    op.execute("drop table app.role_capability")

    op.execute(f"revoke select on app.role from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.role")
    op.execute("alter table app.role no force row level security")
    op.execute("alter table app.role disable row level security")
    op.execute("drop index app.role_tenant_id_uq")
    op.execute("drop index app.role_tenant_code_uq")
    op.execute("drop table app.role")

    op.execute("drop index app.app_user_tenant_id_uq")
