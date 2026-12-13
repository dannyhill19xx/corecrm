"""audit: журнал действий, before-образы, outbox и неподделываемость

Revision ID: 0004_audit
Revises: 0003_domain_shape
Create Date: 2026-08-08

Ревизия ставит второй и третий слои аудита из ``STACK.md §3``: один append-only
журнал действий (``app.action_log``) и generic AFTER-триггер с before-образами
(``audit.change_log``), связанные через транзакционный GUC ``app.action_id``.

**Почему триггер в базе, а не декоратор в питоновском хендлере.** Декоратор
корректен ровно до первого куска кода, который забыл его вызвать: прямой SQL,
скрипт починки данных, миграция, `bulk_update` ORM. Триггер видит их все — и
именно это делает слой 2 достоверным, а не удобным. Оба альтернативных варианта
(pgaudit, sqlalchemy-continuum) разобраны и отвергнуты поимённо в ``STACK.md §3``
и ``ARCHITECTURE §3``; воскрешать их не нужно.

Что здесь неочевидно и стоило отдельного решения:

* **``audit.change_log.action_id`` — без внешнего ключа.** Ссылка на журнал
  сделала бы невозможными записи из миграций и прямого SQL, а поймать именно их
  и есть смысл слоя 2. ``action_id IS NULL`` — это не пропуск, а метка
  происхождения: «изменение пришло не через шину команд».

* **``TG_ARGV`` в PL/pgSQL нумеруется с НУЛЯ.** Пример в исследовании читает
  ``tg_argv[1]`` — на однокол`оночном ключе это даёт ``NULL`` и делает строку
  журнала невыбираемой по индексу и неоткатываемой. Массив здесь нормализуется
  через ``array(select ... from unnest(...))``, после чего индексация 1-based и
  не зависит от базы исходного массива.

* **Бухгалтерские колонки исключены из ``changed_cols``, но не из образов.**
  ``updated_at`` меняется при каждой правке, поэтому её попадание в
  ``changed_cols`` дало бы ЛОЖНЫЙ конфликт (D-13) при откате **любого**
  действия, поверх которого была хоть одна правка: пересечение массивов
  всегда непусто. ``last_login_at`` меняется на каждом входе и превратила бы
  журнал изменений в журнал входов — след входа живёт в ``structlog`` и
  ``app.session`` (та же причина, по которой ``app.session`` не аудируется).
  В ``before``/``after`` они попадают: откат обязан уметь восстановить строку
  целиком.

* **Секретные колонки маскируются в образах.** ``password_hash`` и
  ``token_hash`` заменяются на «скрыто»: журнал хранится бессрочно (D-15), и
  хеш пароля в нём — это разложенная надолго поверхность (``T-01-08-07``).
  Факт изменения при этом виден — имя колонки остаётся в ``changed_cols``.

* **Неподделываемость — три независимых механизма, а не один.** (1) У роли
  приложения отозваны INSERT/UPDATE/DELETE на ``audit.change_log``, а пишет туда
  ``SECURITY DEFINER``-функция от имени владельца. (2) BEFORE-триггер на
  ``app.action_log`` запрещает DELETE и правку всех колонок, кроме ``outcome``,
  ``finished_at`` и ``undone_by``. (3) Гранта INSERT на ``app.action_log`` у
  приложения нет вовсе — номер действия назначает только ``app.begin_action``.

* **Идемпотентность — ограничением, а не проверкой.** «Посмотреть, потом
  вставить» гоночно: две доставки одного сообщения проходят проверку
  одновременно. Уникальный частичный индекс делает второй вызов нарушением
  целостности, которое шина превращает в возврат прошлого исхода.

* **``public.client.archived_at`` — потому что физическое удаление клиента
  невозможно по конструкции.** ``public.history_event`` ссылается на клиента
  композитным внешним ключом и одновременно append-only (BEFORE-триггер
  ревизии ``0003`` запрещает DELETE). Значит клиент, у которого есть хоть одна
  запись ленты — а её пишет уже первая же команда, — физически не удаляется.
  Команда ``client.delete`` архивирует запись; это же и есть смысл
  ``Reversibility.COMPENSATABLE``: восстановление — объявленная компенсация, а
  не обратный дифф.

* **RLS на всех трёх новых таблицах.** Форма — как везде: политики только
  ``to corecrm_app``. ``corecrm_owner`` — суперпользователь, поэтому
  ``SECURITY DEFINER``-функции, исполняющиеся от его имени, RLS обходят, и
  политика для владельца была бы мёртвым кодом (проверяется
  ``test_owner_privileges_match_the_declared_contract``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_audit"
down_revision: str | None = "0003_domain_shape"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0003. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс `zz` — чтобы он срабатывал ПОСЛЕДНИМ: PostgreSQL
#: вызывает row-триггеры в алфавитном порядке имён, и образ обязан сниматься
#: после того, как отработали все BEFORE-триггеры, меняющие строку. Допущение A1
#: исследования; проверено на живой БД, результат — в SUMMARY плана.
AUDIT_TRIGGER = "zz_audit"

#: Таблицы, получающие триггер аудита этой ревизией, и колонки их первичного
#: ключа. **Аргументы задаются потаблично, и это не формальность:**
#: у ``app.role_capability`` первичный ключ составной и колонки ``id`` нет вовсе,
#: поэтому аргумент ``'id'`` дал бы ``pk = {"id": null}`` и ``row_id = NULL`` —
#: строки аудита этой таблицы стали бы неоткатываемыми и невыбираемыми по
#: индексу.
#:
#: ``public.interaction`` в списке НЕТ и не будет: массовый ingest фаз 3+ удвоил
#: бы объём БД before/after-образами переписки, которую никто не правит.
#: ``app.role`` и ``app.role_capability`` в списке ЕСТЬ: изменение состава прав —
#: ровно то, что обязано быть в аудите.
#:
#: Планы 01-09 и 01-13 дописывают сюда ``app.record_grant('id')`` и
#: ``app.custom_field_def('id')``.
AUDITED_TABLES: dict[str, tuple[str, ...]] = {
    "public.client": ("id",),
    "public.contact": ("id",),
    "public.note": ("id",),
    "app.app_user": ("id",),
    "app.role": ("id",),
    "app.role_capability": ("tenant_id", "role_id", "capability"),
}


def _audit_trigger(table: str, key_columns: tuple[str, ...]) -> None:
    """Повесить generic-триггер аудита, назвав ему колонки первичного ключа."""
    arguments = ", ".join(f"'{column}'" for column in key_columns)
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on {table}
          for each row execute function audit.log_change({arguments})
        """
    )


def upgrade() -> None:
    # ------------------------------------------------------------ action_log
    #
    # `subject_kind` / `subject_id` присутствуют С САМОГО НАЧАЛА. Их ретрофит
    # означает миграцию журнала, который к тому времени бессрочный (D-15,
    # Pitfall 10): в фазе 5 выяснится, что бюджет хода «один субъект» нечем
    # посчитать, а индекс ленты карточки — не индексный.
    #
    # `id` — bigint identity, а не uuid: откат применяет `change_log` в порядке
    # `id desc`, а конфликт ищется как «всё, что новее». UUID такого порядка не
    # даёт. Это же зафиксировано типом `ActionId` (NewType над int).
    #
    # `tenant_id NOT NULL` — сильнее, чем в исследовании, и намеренно: строка
    # журнала с NULL-тенантом не видна ни одной политике, то есть была бы
    # невидимым действием. Вызов `begin_action` вне тенант-контекста обязан
    # падать громко, а не создавать сироту.
    op.execute(
        """
        create table app.action_log (
          id              bigint      generated always as identity primary key,
          tenant_id       uuid        not null,
          actor_kind      text        not null check (actor_kind in ('human','agent','system')),
          actor_id        uuid,
          command         text        not null,
          params          jsonb       not null default '{}'::jsonb,
          subject_kind    text,
          subject_id      uuid,
          reversibility   text        check (
                            reversibility in ('reversible','compensatable','irreversible')),
          idempotency_key text,
          outcome         text        not null check (outcome in ('started','ok','failed')),
          started_at      timestamptz not null default now(),
          finished_at     timestamptz,
          undone_by       bigint
        )
        """
    )
    # Цель композитной ссылки `undone_by` — см. ниже. Формально избыточен
    # относительно первичного ключа, по существу — нет: без него ссылка не может
    # быть ограничена тенантом.
    op.execute("create unique index action_log_tenant_id_uq on app.action_log (tenant_id, id)")
    # Композитный внешний ключ, а не `references app.action_log(id)`. Урок
    # ревизий 0002 и 0003: однокол`оночная ссылка пропустила бы строку тенанта B,
    # объявляющую себя отменённой действием тенанта A. RLS от этого не защищает —
    # она фильтрует строки при выборке, а целостность проверяется системой от
    # имени владельца, для которого политики не действуют.
    op.execute(
        """
        alter table app.action_log
          add constraint action_log_undone_by_same_tenant_fk
          foreign key (tenant_id, undone_by) references app.action_log (tenant_id, id)
        """
    )
    # Лента карточки: единственный запрос, который выполняется на каждом
    # открытии клиента и обязан быть индексным на бессрочном журнале.
    op.execute(
        "create index action_log_tenant_subject_idx on app.action_log"
        " (tenant_id, subject_kind, subject_id, id desc)"
    )
    # Общая лента действий агента (фаза 6).
    op.execute("create index action_log_tenant_id_desc_idx on app.action_log (tenant_id, id desc)")
    # Идемпотентность ОГРАНИЧЕНИЕМ, а не проверкой: «посмотреть, потом вставить»
    # гоночно — две доставки одного сообщения проходят проверку одновременно.
    op.execute(
        "create unique index action_log_idempotency_uq on app.action_log"
        " (tenant_id, command, idempotency_key) where idempotency_key is not null"
    )

    # Append-only ПО КОНСТРУКЦИИ, а не по договорённости. Функция НЕ security
    # definer: ей не нужны чужие права, она только отказывает. Появление здесь
    # `security definer` уронило бы контракт списка обходов RLS, и правильно.
    op.execute(
        """
        create function app.action_log_is_append_only()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'DELETE' then
            raise exception
              'app.action_log append-only: удаление записи журнала запрещено'
              using errcode = 'restrict_violation';
          end if;

          if row(new.id, new.tenant_id, new.actor_kind, new.actor_id, new.command,
                 new.params, new.subject_kind, new.subject_id, new.reversibility,
                 new.idempotency_key, new.started_at)
             is distinct from
             row(old.id, old.tenant_id, old.actor_kind, old.actor_id, old.command,
                 old.params, old.subject_kind, old.subject_id, old.reversibility,
                 old.idempotency_key, old.started_at)
          then
            raise exception
              'app.action_log append-only: изменять можно только outcome, finished_at и undone_by'
              using errcode = 'restrict_violation';
          end if;

          return new;
        end $$
        """
    )
    # Префикс `aa_` — тот же приём, что у `public.history_event`: запрет обязан
    # сработать ДО любых побочных эффектов, а порядок триггеров алфавитный.
    op.execute(
        """
        create trigger aa_action_log_append_only
          before update or delete on app.action_log
          for each row execute function app.action_log_is_append_only()
        """
    )

    op.execute("alter table app.action_log enable row level security")
    op.execute("alter table app.action_log force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.action_log
          as permissive for select to {APP_ROLE}
          using (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(
        f"""
        create policy tenant_isolation_outcome on app.action_log
          as permissive for update to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # INSERT не выдан: строку журнала заводит только `app.begin_action`.
    # DELETE не выдан: журнал append-only и на уровне прав, и на уровне триггера.
    # UPDATE выдан ради `outcome`/`finished_at`/`undone_by` и сужен триггером.
    op.execute(f"grant select, update on app.action_log to {APP_ROLE}")

    # ------------------------------------------------------------ change_log
    #
    # Схема `audit` заведена ревизией 0001 без единого гранта — намеренно.
    # Здесь она открывается ровно настолько, насколько нужно ленте: USAGE и
    # SELECT, ни байта на запись.
    op.execute("revoke usage on schema audit from public")
    op.execute(f"grant usage on schema audit to {APP_ROLE}")
    op.execute(
        """
        create table audit.change_log (
          id           bigint      generated always as identity primary key,
          tenant_id    uuid,
          action_id    bigint,
          table_name   text        not null,
          row_id       uuid,
          pk           jsonb       not null,
          op           char(1)     not null check (op in ('I','U','D')),
          before       jsonb,
          after        jsonb,
          changed_cols text[]      not null default '{}',
          tx_time      timestamptz not null default clock_timestamp(),
          txid         bigint      not null default txid_current()
        )
        """
    )
    # `action_id` БЕЗ внешнего ключа — см. докстроку ревизии. `tenant_id` тоже
    # без ссылки на `app.tenant`: журнал переживает запись, которую описывает
    # (D-15), поэтому удаление тенанта не должно упираться в его собственный след.
    op.execute(
        "create index change_log_tenant_row_idx on audit.change_log"
        " (tenant_id, table_name, row_id, id desc)"
    )
    op.execute("create index change_log_action_idx on audit.change_log (action_id)")
    # GIN по массиву изменённых колонок: обнаружение конфликта (D-13) ищет
    # ПЕРЕСЕЧЕНИЕ массивов (`&&`), а это индексируемая операция.
    op.execute(
        "create index change_log_changed_cols_gin on audit.change_log using gin (changed_cols)"
    )

    op.execute("alter table audit.change_log enable row level security")
    op.execute("alter table audit.change_log force row level security")
    # Тенант-изоляция доходит и до журнала: у приложения есть SELECT, и без
    # политики оно прочитало бы before-образы чужого контура.
    op.execute(
        f"""
        create policy tenant_isolation on audit.change_log
          as permissive for select to {APP_ROLE}
          using (tenant_id = {TENANT_GUC})
        """
    )
    # ТОЛЬКО select. Прямой SQL и миграции пишут сюда строки без установленного
    # `app.tenant_id`, и это работает именно потому, что пишет триггер от имени
    # суперпользователя-владельца, минуя политику: сценарий, ради которого
    # существует слой 2, остаётся рабочим (`test_raw_sql_is_still_captured`).
    op.execute(f"revoke all on audit.change_log from {APP_ROLE}")
    op.execute(f"grant select on audit.change_log to {APP_ROLE}")

    # ---------------------------------------------------------------- outbox
    #
    # Transactional outbox: событие пишется в ТОЙ ЖЕ транзакции, что доменное
    # изменение. Прямая публикация из хендлера дала бы «закоммитили, но не
    # опубликовали» при краше между commit и publish.
    #
    # Релея в фазе 1 НЕТ: потребителей событий не существует до фазы 3. Это
    # объявлено вслух в стартовом баннере (`outbox relay disabled: no consumers
    # until phase 3`), а не подразумевается — канон `10 §1`.
    op.execute(
        """
        create table app.outbox (
          id           bigint      generated always as identity primary key,
          tenant_id    uuid        not null references app.tenant(id),
          subject      text        not null,
          payload      jsonb       not null,
          created_at   timestamptz not null default now(),
          published_at timestamptz
        )
        """
    )
    op.execute("create index outbox_unpublished_idx on app.outbox (id) where published_at is null")
    op.execute("alter table app.outbox enable row level security")
    op.execute("alter table app.outbox force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.outbox
          as permissive for select to {APP_ROLE}
          using (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(
        f"""
        create policy tenant_isolation_publish on app.outbox
          as permissive for insert to {APP_ROLE}
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant select, insert on app.outbox to {APP_ROLE}")

    # ----------------------------------------------------------- begin_action
    #
    # Начало действия — ОДНОЙ SECURITY DEFINER-функцией, чтобы прикладная роль
    # не могла ни подделать запись, ни назначить себе номер действия.
    #
    # `app.action_id` НЕ перечислен в SET-клаузе функции, поэтому его значение
    # переживает выход из функции и живёт до конца транзакции; `search_path` в
    # клаузе при этом безопасен. Документация PostgreSQL: «если к функции
    # присоединена клауза SET, то эффект SET LOCAL внутри функции ДЛЯ ТОЙ ЖЕ
    # переменной ограничен функцией» — для другой переменной ограничения нет.
    # Поведение проверено на живой БД, результат записан в SUMMARY плана.
    op.execute(
        """
        create function app.begin_action(
            p_command         text,
            p_params          jsonb,
            p_subject_kind    text,
            p_subject_id      uuid,
            p_reversibility   text,
            p_idempotency_key text
        ) returns bigint
        language plpgsql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
        declare
          v_id bigint;
        begin
          insert into app.action_log(
              tenant_id, actor_kind, actor_id, command, params,
              subject_kind, subject_id, reversibility, idempotency_key, outcome)
          values (
              nullif(current_setting('app.tenant_id', true), '')::uuid,
              coalesce(nullif(current_setting('app.actor_kind', true), ''), 'system'),
              nullif(current_setting('app.actor_id', true), '')::uuid,
              p_command, coalesce(p_params, '{}'::jsonb), p_subject_kind, p_subject_id,
              p_reversibility, p_idempotency_key, 'started')
          returning id into v_id;

          perform set_config('app.action_id', v_id::text, true);
          return v_id;
        end $$
        """
    )
    op.execute(
        "revoke all on function app.begin_action(text, jsonb, text, uuid, text, text) from public"
    )
    op.execute(
        "grant execute on function app.begin_action(text, jsonb, text, uuid, text, text)"
        f" to {APP_ROLE}"
    )

    # ------------------------------------------------------------ log_change
    op.execute(
        """
        create function audit.log_change() returns trigger
        language plpgsql
        security definer
        set search_path = pg_catalog, audit, public, pg_temp
        as $fn$
        declare
          -- Колонки, которые меняются сами по себе и потому не являются
          -- изменением по существу. См. докстроку ревизии.
          v_bookkeeping constant text[] := array['updated_at', 'last_login_at'];
          -- Колонки, значения которых не попадают в бессрочный журнал.
          v_secret      constant text[] := array['password_hash', 'token_hash'];
          v_mask        constant jsonb  := to_jsonb('«скрыто»'::text);
          v_key_cols text[];
          v_old      jsonb;
          v_new      jsonb;
          v_row      jsonb;
          v_touched  text[];
          v_changed  text[];
          v_before   jsonb;
          v_after    jsonb;
          v_pk       jsonb;
        begin
          -- TG_ARGV нумеруется с НУЛЯ. Нормализация через unnest снимает вопрос
          -- о базе индексации: дальше массив гарантированно 1-based.
          v_key_cols := array(select k from unnest(tg_argv) as t(k));

          v_old := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
          v_new := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
          v_row := coalesce(v_new, v_old);

          select jsonb_object_agg(k, v_row -> k) into v_pk from unnest(v_key_cols) as k;

          if tg_op = 'UPDATE' then
            select coalesce(array_agg(e.key order by e.key), '{}')
              into v_touched
              from jsonb_each(v_new) as e(key, val)
             where e.val is distinct from (v_old -> e.key);

            select coalesce(array_agg(col order by col), '{}')
              into v_changed
              from unnest(v_touched) as col
             where not (col = any (v_bookkeeping));

            -- «Пустой» UPDATE (и UPDATE, тронувший только бухгалтерию) журнал
            -- не засоряет.
            if coalesce(array_length(v_changed, 1), 0) = 0 then
              return null;
            end if;

            -- Только изменённые ключи: 200–300 байт на правку против 2 КБ при
            -- целых строках, а конфликт D-13 превращается в пересечение
            -- массивов вместо диффа при чтении.
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_old -> col end)
              into v_before from unnest(v_touched) as col;
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_new -> col end)
              into v_after from unnest(v_touched) as col;
          else
            -- INSERT и DELETE — целиком, иначе строку не восстановить.
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_before
              from jsonb_each(coalesce(v_old, '{}'::jsonb)) as e(key, val);
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_after
              from jsonb_each(coalesce(v_new, '{}'::jsonb)) as e(key, val);
            v_changed := '{}';
          end if;

          insert into audit.change_log(
              tenant_id, action_id, table_name, row_id, pk, op, before, after, changed_cols)
          values (
              nullif(v_row ->> 'tenant_id', '')::uuid,
              nullif(current_setting('app.action_id', true), '')::bigint,
              tg_table_schema || '.' || tg_table_name,
              case when array_length(v_key_cols, 1) = 1
                   then nullif(v_row ->> v_key_cols[1], '')::uuid end,
              v_pk, left(tg_op, 1), v_before, v_after, coalesce(v_changed, '{}'));
          return null;
        end $fn$
        """
    )
    # Триггерную функцию нельзя вызвать напрямую — PostgreSQL отвечает «trigger
    # functions can only be called as triggers». EXECUTE выдаётся роли
    # приложения только ради однородности контракта списка обходов RLS; PUBLIC
    # его не получает, как и у резолверов ревизии 0002.
    op.execute("revoke all on function audit.log_change() from public")
    op.execute(f"grant execute on function audit.log_change() to {APP_ROLE}")

    for table, key_columns in AUDITED_TABLES.items():
        _audit_trigger(table, key_columns)

    # ------------------------------------------------- client.archived_at
    #
    # Физическое удаление клиента невозможно по конструкции — см. докстроку
    # ревизии. Колонка добавляется здесь, а не в 0003, потому что смысл ей даёт
    # команда `client.delete`, приезжающая этим же планом.
    op.execute("alter table public.client add column archived_at timestamptz")
    op.execute(
        "create index client_tenant_archived_idx on public.client (tenant_id, archived_at)"
        " where archived_at is not null"
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров, ни функций и предложила бы их удалить.
    Без рукописного downgrade `test_downgrade_upgrade_roundtrip` (контракт
    OPS-04) краснеет на первой же ревизии после `0001`.
    """
    op.execute("drop index public.client_tenant_archived_idx")
    op.execute("alter table public.client drop column archived_at")

    for table in reversed(list(AUDITED_TABLES)):
        op.execute(f"drop trigger {AUDIT_TRIGGER} on {table}")

    op.execute(f"revoke all on function audit.log_change() from {APP_ROLE}")
    op.execute("drop function audit.log_change()")

    op.execute(
        "revoke all on function app.begin_action(text, jsonb, text, uuid, text, text)"
        f" from {APP_ROLE}"
    )
    op.execute("drop function app.begin_action(text, jsonb, text, uuid, text, text)")

    op.execute(f"revoke select, insert on app.outbox from {APP_ROLE}")
    op.execute("drop policy tenant_isolation_publish on app.outbox")
    op.execute("drop policy tenant_isolation on app.outbox")
    op.execute("alter table app.outbox no force row level security")
    op.execute("alter table app.outbox disable row level security")
    op.execute("drop index app.outbox_unpublished_idx")
    op.execute("drop table app.outbox")

    op.execute(f"revoke select on audit.change_log from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on audit.change_log")
    op.execute("alter table audit.change_log no force row level security")
    op.execute("alter table audit.change_log disable row level security")
    op.execute("drop index audit.change_log_changed_cols_gin")
    op.execute("drop index audit.change_log_action_idx")
    op.execute("drop index audit.change_log_tenant_row_idx")
    op.execute("drop table audit.change_log")
    op.execute(f"revoke usage on schema audit from {APP_ROLE}")

    op.execute(f"revoke select, update on app.action_log from {APP_ROLE}")
    op.execute("drop policy tenant_isolation_outcome on app.action_log")
    op.execute("drop policy tenant_isolation on app.action_log")
    op.execute("alter table app.action_log no force row level security")
    op.execute("alter table app.action_log disable row level security")
    op.execute("drop trigger aa_action_log_append_only on app.action_log")
    op.execute("drop function app.action_log_is_append_only()")
    op.execute("drop index app.action_log_idempotency_uq")
    op.execute("drop index app.action_log_tenant_id_desc_idx")
    op.execute("drop index app.action_log_tenant_subject_idx")
    op.execute("alter table app.action_log drop constraint action_log_undone_by_same_tenant_fk")
    op.execute("drop index app.action_log_tenant_id_uq")
    op.execute("drop table app.action_log")
