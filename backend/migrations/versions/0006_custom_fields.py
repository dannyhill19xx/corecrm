"""custom_fields: определения кастомных полей как метаданные тенанта

Revision ID: 0006_custom_fields
Revises: 0005_visibility
Create Date: 2026-08-08

Значения кастомных полей уже живут в ``public.client.extensions`` и
``public.contact.extensions`` (ревизия 0003, вместе с GIN-индексом). Не хватало
единственного — **определений**: русского названия, типа, порядка и признака
«агент может это писать». Эта ревизия их заводит.

Решения, которые стоило принять сознательно:

* **Значения остаются в ``jsonb``, колонки на поле не заводятся.** Колонка на
  каждое поле означала бы DDL при заведении поля, то есть ``ALTER TABLE`` на
  доменной таблице по кнопке в интерфейсе. Это убивает D-10 («заводит админ в
  UI») и на первом же большом тенанте превращает добавление поля в блокирующую
  операцию. Индекс тоже один — GIN по ``extensions``; btree по выражению на
  каждое поле — это тот же DDL, только незаметнее (``T-01-13-05``).

* **Ключ ограничен ``CHECK``, а не только валидацией в модели.** Ключ уезжает в
  jsonb-путь и в имя свойства JSON Schema; форма, проверенная только на входе,
  обходится любым прямым ``INSERT`` из миграции или из ``psql``. Регулярное
  выражение здесь и ``KEY_PATTERN`` в ``app/custom_fields.py`` совпадают
  дословно (``T-01-13-04``).

* **Архивация, а не удаление** (``T-01-13-07``, открытые вопросы UI-SPEC 1 и 3,
  RESEARCH 2 и 4 — все закрыты одним решением). Откат бессрочен (D-15), а
  before-образ правки хранит значения кастомных полей по их ключам. Удалив
  определение, мы оставили бы в бессрочном журнале значения, которые нечем ни
  назвать, ни показать, ни провалидировать при откате. ``archived_at`` снимает
  вопрос целиком и меняет только текст диалога.

* **Триггер аудита ставится В ЭТОЙ ЖЕ ревизии**, поэтому таблица не попадает в
  словарь ``NOT_AUDITED`` вовсе и вычёркивать оттуда нечего. Та же дисциплина,
  что у ``app.record_grant`` в ревизии 0005.

* **Политика видимости (RESTRICTIVE) НЕ ставится, и это решение.** Определение
  поля — конфигурация тенанта, у него нет ответственного и нет ``client_id``;
  видимость по дереву подчинения к нему неприменима. Границу держит
  ``tenant_isolation``, право на запись — ``custom_field:create`` /
  ``custom_field:archive`` (есть только у роли ``admin``), право на чтение —
  сессия. Скрывать от менеджера **названия полей его собственной карточки**
  было бы бессмысленно: он их и так видит на экране.

* **Внешний ключ на ``app.tenant`` есть.** Определение поля без тенанта —
  сирота, невидимая ни одной политике. Следствие, о котором нельзя забыть:
  ``corecrm.seed.loader`` сверяет свой порядок уборки с ``pg_constraint``, и
  таблица дописана туда же этим планом.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006_custom_fields"
down_revision: str | None = "0005_visibility"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0005. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
#: `nullif(..., '')` обязателен — после COMMIT кастомный GUC читается ПУСТОЙ
#: СТРОКОЙ, а `''::uuid` это ошибка, а не NULL.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Тот же префикс `zz`, тот же смысл: срабатывать последним.
AUDIT_TRIGGER = "zz_audit"

#: Форма системного ключа. Дословная копия ``KEY_PATTERN`` из
#: ``corecrm/app/custom_fields.py``; расхождение двух форм означало бы, что
#: приложение принимает то, что база отвергает, — и наоборот.
KEY_CHECK = "^[a-z][a-z0-9_]{0,62}$"

#: Пять типов и ровно пять (D-09). Шестой, добавленный без правки
#: ``JSON_SCHEMA_BY_TYPE``, дал бы строку, для которой схемы не существует.
FIELD_TYPES = ("string", "number", "date", "enum", "reference")

#: Сущности, у которых есть колонка ``extensions`` (ревизия 0003).
ENTITIES = ("client", "contact")


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.execute(
        f"""
        create table app.custom_field_def (
          id             uuid        not null primary key,
          tenant_id      uuid        not null references app.tenant(id),
          entity         text        not null check (entity in ({_quoted(ENTITIES)})),
          key            text        not null check (key ~ '{KEY_CHECK}'),
          label          text        not null check (length(btrim(label)) > 0),
          field_type     text        not null check (field_type in ({_quoted(FIELD_TYPES)})),
          required       boolean     not null default false,
          options        jsonb       not null default '{{}}'::jsonb,
          default_value  jsonb,
          position       int         not null default 0,
          agent_writable boolean     not null default true,
          archived_at    timestamptz,
          created_at     timestamptz not null default now(),
          updated_at     timestamptz not null default now(),
          constraint custom_field_def_key_uq unique (tenant_id, entity, key)
        )
        """
    )
    # `tenant_id` ПЕРВОЙ колонкой во всех индексах: любой запрос идёт под RLS,
    # то есть с предикатом по тенанту, и индекс без него планировщик не возьмёт.
    #
    # Порядок колонок повторяет `ORDER BY` единственного запроса чтения
    # (`app/queries/custom_fields.py`): `(position, key)` — это и есть стабильный
    # префикс tool-схем из `CLAUDE.md § 1`, и он обязан браться индексом, а не
    # сортировкой в памяти.
    op.execute(
        "create index custom_field_def_order_idx on app.custom_field_def"
        " (tenant_id, entity, position, key)"
    )
    op.execute("alter table app.custom_field_def enable row level security")
    op.execute("alter table app.custom_field_def force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.custom_field_def
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # DELETE не выдан вовсе, и это не забывчивость: архивация — единственный
    # способ убрать поле с поверхностей (D-15). Отсутствие права делает
    # утверждение «определение переживает откат» свойством конструкции, а не
    # дисциплины: команду физического удаления просто некому исполнить.
    op.execute(f"grant select, insert, update on app.custom_field_def to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.custom_field_def
          for each row execute function audit.log_change('id')
        """
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров и предложила бы их удалить. Без
    рукописного downgrade `test_downgrade_upgrade_roundtrip` (контракт OPS-04)
    краснеет на первой же ревизии после `0001`.
    """
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.custom_field_def")
    op.execute(f"revoke select, insert, update on app.custom_field_def from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.custom_field_def")
    op.execute("alter table app.custom_field_def no force row level security")
    op.execute("alter table app.custom_field_def disable row level security")
    op.execute("drop index app.custom_field_def_order_idx")
    op.execute("drop table app.custom_field_def")
