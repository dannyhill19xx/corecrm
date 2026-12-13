"""visibility: замыкание дерева подчинения, временный доступ и RESTRICTIVE-политики

Revision ID: 0005_visibility
Revises: 0004_audit
Create Date: 2026-08-08

Видимость (D-17) — это «ответственный + дерево подчинения», а невидимость
(D-18) — это «записи не существует», а не «403». Ревизия ставит обе половины
**ниже уровня кода**, потому что забытый фильтр в одном запросе обнуляет
модель целиком, а запросов чтения в продукте будет много.

Что здесь неочевидно и стоило отдельного решения:

* **Рекурсия исполняется при ПЕРЕСТРОЕНИИ дерева, а не в предикате.**
  Рекурсивный CTE внутри RLS-политики вызывается на каждую строку выборки
  (§ Anti-Patterns). Оргструктура — десятки человек и меняется раз в месяц,
  поэтому транзитивное замыкание материализуется в ``app.user_subtree``, а
  предикат превращается в два ``EXISTS`` по индексам, которые планировщик
  разворачивает в семиджойн для всей выборки.

* **``AS RESTRICTIVE`` обязателен.** Несколько PERMISSIVE-политик комбинируются
  через **OR**. Политика видимости, объявленная permissive, дала бы
  «тенант ИЛИ поддерево», то есть весь тенант — ровно противоположное тому,
  ради чего она пишется (``T-01-09-06``).

* **Администратор не получает обхода.** Он видит всё потому, что он корень
  дерева подчинения, а не потому, что у него роль. Второй администратор, не
  поставленный в дерево, не увидит ничего — и это правильное поведение: роль,
  дающая видимость, превращает «завести второго админа» в тихое расширение
  доступа ко всему контуру.

* **Приложение не может править замыкание.** Перестроение — ``SECURITY
  DEFINER``-функция триггера; роли ``corecrm_app`` на ``app.user_subtree``
  выдан **только** ``SELECT`` (``T-01-09-07``). Иначе видимость расширялась бы
  одним ``INSERT``.

* **``app.can_see`` НЕ является ``SECURITY DEFINER``.** Предикат обязан
  исполняться правами спрашивающего: функция с обходом RLS, вызываемая из
  политики, — это дыра, которую не видно ни в одном другом тесте. Проверяется
  ``test_security_definer_functions_match_contract`` и отдельным критерием
  ``prosecdef = f``.

* **Временный доступ истекает сам.** ``now() < valid_to`` стоит **в предикате**,
  а не проверяется фоновым джобом (допущение A9): джоб, который не запустился,
  оставляет доступ действующим, и обнаруживается это по факту. Отзыв —
  ``revoked_at``, а не ``DELETE``: строка обязана дожить в аудите.

* **``interaction`` без клиента невидимо человеку и видимо агенту.** У строки с
  ``client_id IS NULL`` нет ответственного, то есть нет и владельца, — показать
  её всем означало бы показать входящее до того, как решено, чьё оно. Ровно это
  и описывает D-19: разбирает такие строки агент, ходящий со слотом
  ``app.visibility_scope = 'tenant'``. В фазе 1 слот не ставится никогда.

* **Композитный внешний ключ на ``manager_id``.** Ревизия ``0001`` объявила
  ``manager_id uuid references app.app_user(id)`` — однокол`оночную ссылку,
  которая пропускает руководителя ЧУЖОГО тенанта. Урок ревизий ``0002``–``0004``
  применён здесь потому, что именно эта колонка стала несущей: на ней стоит вся
  модель видимости. Само замыкание кросс-тенантную ссылку и так игнорирует
  (перестроение соединяет ``u.tenant_id = s.tenant_id``), но полагаться на две
  разные защиты, одна из которых — форма запроса, нельзя.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005_visibility"
down_revision: str | None = "0004_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0004. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
#: `nullif(..., '')` обязателен — после COMMIT кастомный GUC читается ПУСТОЙ
#: СТРОКОЙ, а `''::uuid` это ошибка, а не NULL (проверено на живой БД,
#: `test_guc_after_commit_is_empty_string_so_nullif_is_mandatory`).
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"
ACTOR_GUC = "nullif(current_setting('app.actor_id', true), '')::uuid"

#: Имя триггера аудита. Тот же префикс `zz`, тот же смысл: срабатывать последним.
AUDIT_TRIGGER = "zz_audit"

#: Имя RESTRICTIVE-политики видимости. Одно на все пять таблиц: критерий приёмки
#: считает `polpermissive = false` по этому имени и требует ровно пять.
VISIBILITY_POLICY = "visibility"


#: Пять таблиц и то, как у каждой добывается ответственный.
#:
#: У ``public.client`` он лежит колонкой. У остальных четырёх — берётся через
#: родительского клиента скалярным подзапросом. Подзапрос читает ``public.client``
#: **под её собственными политиками**, то есть возвращает строку только если
#: клиент виден спрашивающему; если клиент невидим, подзапрос даёт NULL, и
#: `can_see` отвечает «нет» по обеим веткам. Рекурсии не возникает: политика
#: клиента ссылается только на ``app.user_subtree`` и ``app.record_grant``.
def _responsible_of(table: str, client_column: str = "client_id") -> str:
    return (
        f"(select c.responsible_user_id from public.client c"
        f"  where c.tenant_id = {table}.tenant_id and c.id = {table}.{client_column})"
    )


VISIBILITY_TABLES: dict[str, str] = {
    "public.client": "app.can_see('client', client.id, client.responsible_user_id)",
    "public.contact": (f"app.can_see('client', contact.client_id, {_responsible_of('contact')})"),
    "public.note": f"app.can_see('client', note.client_id, {_responsible_of('note')})",
    "public.interaction": (
        f"app.can_see('client', interaction.client_id, {_responsible_of('interaction')})"
    ),
    "public.history_event": (
        f"app.can_see('client', history_event.client_id, {_responsible_of('history_event')})"
    ),
}


def upgrade() -> None:
    # --------------------------------------------------- manager_id: композит
    #
    # Ищем ограничение по СОСТАВУ колонок, а не по имени: имя ревизии 0001
    # автогенерировано PostgreSQL, и приколачивать миграцию к нему значило бы
    # сделать её хрупкой к переименованию, которое к делу не относится.
    op.execute(
        """
        do $$
        declare
          v_name text;
        begin
          select con.conname into v_name
            from pg_constraint con
           where con.conrelid = 'app.app_user'::regclass
             and con.contype = 'f'
             and con.conkey = array[
                   (select att.attnum from pg_attribute att
                     where att.attrelid = 'app.app_user'::regclass
                       and att.attname = 'manager_id')];
          if v_name is not null then
            execute format('alter table app.app_user drop constraint %I', v_name);
          end if;
        end $$
        """
    )
    op.execute(
        """
        alter table app.app_user
          add constraint app_user_manager_same_tenant_fk
          foreign key (tenant_id, manager_id) references app.app_user (tenant_id, id)
        """
    )

    # ------------------------------------------------------------ user_subtree
    #
    # Транзитивное замыкание дерева подчинения, ВКЛЮЧАЯ пару (x, x, 0): человек
    # видит себя, и без этой пары предикат пришлось бы писать как «я ИЛИ мой
    # потомок», то есть в двух местах вместо одного.
    #
    # Внешних ключей у таблицы НЕТ, и это осознанно — второй такой случай в
    # проекте после `audit.change_log`. Ссылка на `app.app_user` проверялась бы
    # системой РАНЬШЕ, чем AFTER-триггер успел бы перестроить замыкание, то есть
    # удаление человека стало бы невозможным. Целостность держится конструкцией:
    # единственный писатель — триггер, и он перестраивает поддерево тенанта
    # целиком, а не правит его по кусочкам.
    op.execute(
        """
        create table app.user_subtree (
          tenant_id     uuid not null,
          ancestor_id   uuid not null,
          descendant_id uuid not null,
          depth         int  not null,
          primary key (tenant_id, ancestor_id, descendant_id)
        )
        """
    )
    # Первичный ключ обслуживает предикат `can_see` (тенант + предок + потомок).
    # Этот индекс — обратное направление: «кто видит эту запись», нужное экрану
    # 7 («Видит записей: N») и будущему предупреждению о смене руководителя.
    op.execute(
        "create index user_subtree_tenant_descendant_idx on app.user_subtree"
        " (tenant_id, descendant_id)"
    )
    op.execute("alter table app.user_subtree enable row level security")
    op.execute("alter table app.user_subtree force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.user_subtree
          as permissive for select to {APP_ROLE}
          using (tenant_id = {TENANT_GUC})
        """
    )
    # ТОЛЬКО select. INSERT/UPDATE/DELETE не выданы вовсе: замыкание пишет
    # триггер, приложение его читает. Выданный INSERT означал бы, что расширить
    # себе видимость можно одной строкой (`T-01-09-07`).
    op.execute(f"grant select on app.user_subtree to {APP_ROLE}")

    # --------------------------------------------------- перестроение замыкания
    #
    # ЕДИНСТВЕННОЕ место с рекурсией во всём проекте.
    #
    # `security definer` — потому что роли приложения запись в замыкание не
    # выдана, а перестраивать его обязана именно правка `app_user`, сделанная
    # этой ролью.
    #
    # Клауза `cycle` (PostgreSQL 14+) обязательна, а не украшение: цикл в
    # `manager_id` (A — руководитель B, B — руководитель A) без неё даёт
    # бесконечную рекурсию, то есть зависание миграции данных вместо ошибки.
    # Строку, замыкающую цикл, отбрасываем — иначе она нарушила бы первичный
    # ключ и отказ был бы менее понятным.
    op.execute(
        """
        create function app.rebuild_user_subtree() returns trigger
        language plpgsql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $fn$
        declare
          v_tenant uuid;
        begin
          v_tenant := coalesce(new.tenant_id, old.tenant_id);

          delete from app.user_subtree where tenant_id = v_tenant;

          insert into app.user_subtree (tenant_id, ancestor_id, descendant_id, depth)
          with recursive sub as (
            select u.tenant_id, u.id as ancestor_id, u.id as descendant_id, 0 as depth
              from app.app_user u
             where u.tenant_id = v_tenant
            union all
            select s.tenant_id, s.ancestor_id, u.id, s.depth + 1
              from sub s
              join app.app_user u
                on u.tenant_id = s.tenant_id and u.manager_id = s.descendant_id
          ) cycle descendant_id set is_cycle using cycle_path
          select tenant_id, ancestor_id, descendant_id, depth
            from sub
           where not is_cycle;

          return null;
        end $fn$
        """
    )
    op.execute("revoke all on function app.rebuild_user_subtree() from public")
    op.execute(f"grant execute on function app.rebuild_user_subtree() to {APP_ROLE}")
    # `update of manager_id` — узко намеренно: смена имени или роли человека
    # дерева не меняет, а перестроение тенанта на каждый `last_login_at` было бы
    # заметно на каждом входе.
    op.execute(
        """
        create trigger zz_user_subtree_rebuild
          after insert or delete or update of manager_id on app.app_user
          for each row execute function app.rebuild_user_subtree()
        """
    )

    # ------------------------------------------------------------ record_grant
    #
    # Временный доступ к ОДНОЙ записи (ACCESS-03). Таблица заводится здесь,
    # потому что на неё ссылается `can_see`; команды `access.grant` /
    # `access.revoke` и Экран 7 приезжают планом 01-12.
    #
    # `reason` обязателен: он попадает в аудит, и «зачем выдали доступ» — это
    # ровно тот вопрос, который задают через полгода. Поле без NOT NULL
    # заполняется в половине случаев.
    #
    # Ссылки композитные, как во всех ревизиях начиная с 0002: однокол`оночная
    # позволила бы выдать доступ человеку ЧУЖОГО тенанта — RLS фильтрует строки
    # при выборке, а целостность проверяется системой от имени владельца.
    op.execute(
        """
        create table app.record_grant (
          id              uuid        not null primary key,
          tenant_id       uuid        not null references app.tenant(id),
          subject_kind    text        not null check (subject_kind in ('client')),
          subject_id      uuid        not null,
          grantee_user_id uuid        not null,
          granted_by      uuid        not null,
          reason          text        not null,
          valid_from      timestamptz not null default now(),
          valid_to        timestamptz not null,
          revoked_at      timestamptz,
          created_at      timestamptz not null default now(),
          constraint record_grant_period_check check (valid_to > valid_from),
          constraint record_grant_grantee_same_tenant_fk
            foreign key (tenant_id, grantee_user_id) references app.app_user (tenant_id, id),
          constraint record_grant_granted_by_same_tenant_fk
            foreign key (tenant_id, granted_by) references app.app_user (tenant_id, id)
        )
        """
    )
    # Ровно тот порядок колонок, в котором его спрашивает `can_see`.
    op.execute(
        "create index record_grant_lookup_idx on app.record_grant"
        " (tenant_id, grantee_user_id, subject_kind, subject_id)"
    )
    op.execute("alter table app.record_grant enable row level security")
    op.execute("alter table app.record_grant force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.record_grant
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # DELETE не выдан: отзыв проставляет `revoked_at`, строка остаётся. Выданный
    # доступ — это факт, который обязан дожить в аудите до конца истории записи.
    op.execute(f"grant select, insert, update on app.record_grant to {APP_ROLE}")
    # Триггер аудита ставится В ЭТОЙ ЖЕ ревизии, поэтому таблица не попадает в
    # словарь `NOT_AUDITED` вовсе — и `test_exemption_dictionaries_do_not_rot`
    # нечему протухать.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.record_grant
          for each row execute function audit.log_change('id')
        """
    )

    # ---------------------------------------------------------------- can_see
    #
    # Один предикат на политику И на запросы чтения. Политика гарантирует
    # корректность, явный вызов в SQL запроса гарантирует ИНДЕКСНЫЙ план вместо
    # «отфильтруй всё и выбрось».
    #
    # `language sql stable` — чтобы планировщик мог заинлайнить тело в предикат
    # и развернуть оба `EXISTS` в семиджойн. `plpgsql` этого не позволил бы.
    #
    # Порядок веток не случаен: слот тенанта проверяется первым и стоит одно
    # чтение GUC, поддерево вторым (это 99% попаданий), временный доступ третьим
    # (таблица почти всегда пуста).
    op.execute(
        f"""
        create function app.can_see(
            p_subject_kind text,
            p_subject_id   uuid,
            p_responsible  uuid
        ) returns boolean
        language sql
        stable
        as $fn$
          select
            -- D-19: агент и сборка индекса видят весь тенант. В фазе 1 слот не
            -- ставится никогда — умолчание 'user' задано здесь, а не в вызове.
            coalesce(nullif(current_setting('app.visibility_scope', true), ''), 'user') = 'tenant'
            or exists (
              select 1
                from app.user_subtree s
               where s.tenant_id = {TENANT_GUC}
                 and s.ancestor_id = {ACTOR_GUC}
                 and s.descendant_id = p_responsible)
            or exists (
              select 1
                from app.record_grant g
               where g.tenant_id = {TENANT_GUC}
                 and g.subject_kind = p_subject_kind
                 and g.subject_id = p_subject_id
                 and g.grantee_user_id = {ACTOR_GUC}
                 and g.revoked_at is null
                 and now() < g.valid_to)
        $fn$
        """
    )
    op.execute("revoke all on function app.can_see(text, uuid, uuid) from public")
    op.execute(f"grant execute on function app.can_see(text, uuid, uuid) to {APP_ROLE}")

    # ------------------------------------------------- RESTRICTIVE-политики
    for table, predicate in VISIBILITY_TABLES.items():
        op.execute(
            f"""
            create policy {VISIBILITY_POLICY} on {table}
              as restrictive for all to {APP_ROLE}
              using      ({predicate})
              with check ({predicate})
            """
        )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров, ни функций и предложила бы их удалить.
    Без рукописного downgrade `test_downgrade_upgrade_roundtrip` (контракт
    OPS-04) краснеет на первой же ревизии после `0001`.
    """
    for table in reversed(list(VISIBILITY_TABLES)):
        op.execute(f"drop policy {VISIBILITY_POLICY} on {table}")

    op.execute(f"revoke all on function app.can_see(text, uuid, uuid) from {APP_ROLE}")
    op.execute("drop function app.can_see(text, uuid, uuid)")

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.record_grant")
    op.execute(f"revoke select, insert, update on app.record_grant from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.record_grant")
    op.execute("alter table app.record_grant no force row level security")
    op.execute("alter table app.record_grant disable row level security")
    op.execute("drop index app.record_grant_lookup_idx")
    op.execute("drop table app.record_grant")

    op.execute("drop trigger zz_user_subtree_rebuild on app.app_user")
    op.execute(f"revoke all on function app.rebuild_user_subtree() from {APP_ROLE}")
    op.execute("drop function app.rebuild_user_subtree()")

    op.execute(f"revoke select on app.user_subtree from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.user_subtree")
    op.execute("alter table app.user_subtree no force row level security")
    op.execute("alter table app.user_subtree disable row level security")
    op.execute("drop index app.user_subtree_tenant_descendant_idx")
    op.execute("drop table app.user_subtree")

    # Возвращается ИМЕННО та форма, что была до ревизии, включая имя, которое
    # PostgreSQL сгенерировал бы сам: слепок схемы в roundtrip-тесте сравнивает
    # индексы и политики, а расхождение по имени ограничения всплыло бы у
    # следующей ревизии, которая захочет его снять.
    op.execute("alter table app.app_user drop constraint app_user_manager_same_tenant_fk")
    op.execute(
        "alter table app.app_user"
        " add constraint app_user_manager_id_fkey"
        " foreign key (manager_id) references app.app_user (id)"
    )
