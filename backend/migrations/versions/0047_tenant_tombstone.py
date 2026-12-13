"""tenant_tombstone: надгробие контура, охраны «только дописывать» и обезличивание журналов

Revision ID: 0047_tenant_tombstone
Revises: 0046_identity_match_key
Create Date: 2026-11-28

## Предмет — схемная половина критерия 10 § Phase 12.1 («снятый контур не оставляет байтов»)

Решение владельца (``12.1-CONTEXT.md`` § «Удаление контура», ``D-11-27``): операция
``bin/corecrm tenant delete`` снимает строки и байты контура и оставляет след самого
удаления; строка ``app.tenant`` остаётся НАДГРОБИЕМ, слаг занят навсегда. Решение «после
исследования»: удаление — операция ВЛАДЕЛЬЦА базы, а не команда шины; охраны «только
дописывать» учатся надгробию; онбординг на надгробии отказывает. Сама операция — план
``12.1-10``; эта ревизия кладёт то, без чего она невозможна, и ничего сверх.

## Колонка надгробия

``app.tenant.deleted_at`` — ``timestamptz`` без умолчания (форма ``0041``): ``null`` есть
«контур жив», ``now()`` по умолчанию похоронил бы каждый новый контур. Писатель один —
операция удаления владельцем; прикладной роли колонка недоступна для записи (ниже).

## Три охраны: та же форма, одно новое условие

Без правки охран удаление невозможно даже владельцу (поправка 6 исследования):
``aa_history_event_append_only`` и охрана ``app.agent_policy`` отвергают ``DELETE``, а
охрана ``app.action_log`` — правку ``params``. Каждая переписывается ``create or replace``
под ЖИВЫМ триггером (``0013``): триггеры не пересоздаются, OID и ACL функций те же.

Условие одно на все три: ``exists (select 1 from app.tenant t where t.id = old.tenant_id and
t.deleted_at is not null)``. Оно ОСЛАБЛЯЕТ запрет ровно на контур с надгробием и ни на что
больше:

* ``public.history_event`` и ``app.agent_policy`` — ``DELETE`` проходит, правка — по-прежнему
  по правилам своей редакции;
* ``app.action_log`` — ``DELETE`` запрещён ВСЕГДА: след удаления и обезличенный журнал обязаны
  пережить удаление (кто, когда, какая команда, исход). Правка ``params`` и
  ``idempotency_key`` пускается только как СТИРАНИЕ (``'{}'`` и ``null``) и только у
  надгробия; подмена значения — отказ и у надгробия.

Функции остаются НЕ security definer, и это несущее: надгробие охрана читает правами того,
кто удаляет. Владелец (суперпользователь) видит реестр целиком; сессия роли приложения
видит под RLS только СВОЙ контур, а поставить ему надгробие не может (права ниже).

**Тела прежних редакций — БУКВАЛЬНЫЕ константы** (довод ``0016``: узел отката сравнивает
``pg_get_functiondef`` с эталоном, построенным заново, и тело, восстановленное «примерно», —
другая база). Отступ в восемь пробелов несущий. Одно отличие от исходника названо: ``0017``
заводил охрану политики ``create function``, а откат обязан её ЗАМЕНИТЬ — ``create or
replace``; тело (``prosrc``) от этого не меняется, а заголовок ``pg_get_functiondef``
печатает по-своему.

## Обезличивание — отдельный объект ревизии, только владельцу

``app.depersonalise_contour(p_tenant uuid)`` — обычная plpgsql (НЕ definer):
``EXECUTE`` отозван у ``PUBLIC``, роли приложения не выдан. Исполняет владелец базы внутри
операции удаления (``12.1-10``), после надгробия. На живом контуре — отказ ``TD001``
(«контур не удалён»): обезличенный журнал живого контура — это потерянный журнал.

Что стирается (152-ФЗ, ст. 5 ч. 7 и ст. 21 — ПРОЧТЕНИЕ исполнителя; формулировку
подтверждает владелец при чтении RUNBOOK):

* ``audit.change_log.before/after := null`` у строк контура (``tenant_id``) и у образов
  строки реестра этого контура (``table_name = 'app.tenant' and row_id``): образы, положенные
  между ``0042`` и ``0043``, несут пустой тенант (``D-11-09``), и по ``tenant_id`` их не найти;
* ``app.action_log.params := '{}'``, ``idempotency_key := null`` — ключи несут, например,
  ``Message-ID`` писем.

Что остаётся: кто (``actor_kind``, ``actor_id``), когда (``started_at``, ``finished_at``,
``tx_time``), какая команда, исход, субъект (вид и ``uuid``), таблица, операция, ключ строки
(``pk`` — идентификаторы) и имена изменённых колонок. Проверка повторного слага (``D-11-43``,
``command = 'tenant.create' and outcome = 'ok'``) продолжает работать на обезличенном
журнале. Функция идемпотентна: повтор стирает ноль строк и возвращает нули. Триггеров
аудита она не гасит и не задевает: ``app.action_log`` и ``audit.change_log`` под
``zz_audit`` не стоят (Pitfall 6).

## Права роли приложения на реестр — колоночный ``update (id)`` вместо табличных ``update, delete``

С ``0001`` роль приложения держит ``select, insert, update, delete`` на ``app.tenant``. С
табличным ``update`` она поставила бы надгробие СВОЕМУ контуру и тем открыла бы себе правку
собственного журнала; с ``delete`` — сняла бы строку реестра мимо операции владельца. Код
приложения ни то ни другое не использует (``tenant.create`` — ``insert``, сид — владелец).

Решение координатора «после проверки планов»: не полный отзыв, а ``revoke update, delete``
и ``grant update (id)``. ``pipeline.create`` и ``agent.account_create`` держат строку
контура ``select … for no key update``, а PostgreSQL требует для неё ``UPDATE`` хотя бы на
одну колонку. Колонка ``id``, потому что сменить её нельзя и с этим правом: политика реестра
``with check (id = app.tenant_id)`` не пускает новую строку чужим идентификатором, а внешние
ключи всех таблиц контура (``on update no action``) — строку, на которую ссылаются.

**Вставка — тоже колонками** (план ``12.1-09``, отклонение по правилу 2 против угрозы
``T-12.1-09-01``). С табличным ``insert`` сессия роли приложения ставит GUC на идентификатор
контура, чью строку реестра сняла уборка сида (журнал при этом остался, ``D-11-43``), вставляет
строку, РОЖДЁННУЮ надгробием (``with check (id = GUC)`` её пропускает), — и охрана журнала
пускает стирание осиротевших ``params``. Поэтому ``insert`` выдаётся ровно колонками
``tenant.create`` (``id, slug, display_name, timezone``) — ``deleted_at`` среди них нет.

Порядок несущий: ``revoke`` табличный ПЕРВЫМ — он снимает и колоночные права того же рода
(PostgreSQL), — затем колоночные ``grant``. Откат — зеркально: колоночные ``revoke``, затем
``grant insert, update, delete`` — вместе с оставшимся ``select`` это ровно ``0001``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0047_tenant_tombstone"
down_revision: str | None = "0046_identity_match_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

REGISTRY = "app.tenant"
COLUMN = "deleted_at"

#: Дверь обезличивания полной сигнатурой: ``revoke``/``drop`` адресуют функцию по ней.
DEPERSONALISE = "app.depersonalise_contour(uuid)"

#: Колонки вставки строки реестра — ровно те, что пишет ``tenant.create``
#: (``app/commands/tenant_create.py``, ``_INSERT_SQL``). ``created_at`` берёт умолчание.
INSERT_COLUMNS = "id, slug, display_name, timezone"

#: SQLSTATE отказа на живом контуре. Класс ``TD`` (удаление контура) лежит в диапазоне,
#: отданном стандартом реализациям, как ``TP`` двери провижининга (``0042``).
NOT_DELETED = "TD001"

_COMMENT = (
    "Надгробие контура: момент удаления операцией владельца базы (bin/corecrm tenant delete,"
    " критерий 10 § Phase 12.1). null — контур жив. Строка реестра остаётся, слаг занят"
    " навсегда; охраны только дописывать пускают удаление и обезличивание лишь при надгробии."
    " Роли приложения запись недоступна: у неё только колоночный update (id) ради блокировки"
    " for no key update."
)

# ---------------------------------------------------------------------------
# Редакции ДО — буквально
# ---------------------------------------------------------------------------

#: ``public.history_event_is_append_only`` в редакции ``0013`` (``0013_mail.py:346-376``).
HISTORY_EVENT_GUARD_0013 = """
        create or replace function public.history_event_is_append_only()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'DELETE' then
            raise exception
              'public.history_event append-only: удаление записи истории запрещено'
              using errcode = 'restrict_violation';
          end if;

          if row(new.*) is distinct from row(old.*) then
            if row(new.id, new.tenant_id, new.client_id, new.occurred_at, new.source_kind,
                   new.source_id, new.action_id, new.actor_kind, new.actor_id,
                   new.record_class, new.title, new.body, new.tool, new.payload,
                   new.created_at)
               is distinct from
               row(old.id, old.tenant_id, old.client_id, old.occurred_at, old.source_kind,
                   old.source_id, old.action_id, old.actor_kind, old.actor_id,
                   old.record_class, old.title, old.body, old.tool, old.payload,
                   old.created_at)
            then
              raise exception
                'public.history_event append-only: изменять можно только'
                ' undone_by_action_id и group_id'
                using errcode = 'restrict_violation';
            end if;
          end if;

          return new;
        end $$
        """

#: ``app.action_log_is_append_only`` в редакции ``0016`` (``APPEND_ONLY_0016``).
ACTION_LOG_GUARD_0016 = """
        create or replace function app.action_log_is_append_only()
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
                 new.idempotency_key, new.started_at, new.run_id, new.policy_revision)
             is distinct from
             row(old.id, old.tenant_id, old.actor_kind, old.actor_id, old.command,
                 old.params, old.subject_kind, old.subject_id, old.reversibility,
                 old.idempotency_key, old.started_at, old.run_id, old.policy_revision)
          then
            raise exception
              'app.action_log append-only: изменять можно только outcome, finished_at и undone_by'
              using errcode = 'restrict_violation';
          end if;

          return new;
        end $$
        """

#: ``app.agent_policy_is_append_only`` в редакции ``0017`` (``0017_agent_policy.py:186-200``).
#: Заголовок ``create or replace`` вместо ``create`` — см. докстроку; тело буквально.
AGENT_POLICY_GUARD_0017 = """
        create or replace function app.agent_policy_is_append_only()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'DELETE' then
            raise exception
              'app.agent_policy append-only: удаление ревизии политики запрещено'
              using errcode = 'restrict_violation';
          end if;

          raise exception
            'app.agent_policy append-only: политика меняется НОВОЙ ревизией, а не правкой'
            using errcode = 'restrict_violation';
        end $$
        """

# ---------------------------------------------------------------------------
# Редакции ПОСЛЕ — то же плюс надгробие
# ---------------------------------------------------------------------------

#: Лента: ``DELETE`` пускается у контура с надгробием, правка — как в ``0013``.
HISTORY_EVENT_GUARD_0047 = """
        create or replace function public.history_event_is_append_only()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'DELETE' then
            -- Ревизия 0047: строки удалённого контура снимает операция владельца базы
            -- (критерий 10 § Phase 12.1). Надгробие читается правами удаляющего.
            if exists (select 1 from app.tenant t
                        where t.id = old.tenant_id and t.deleted_at is not null) then
              return old;
            end if;
            raise exception
              'public.history_event append-only: удаление записи истории запрещено'
              using errcode = 'restrict_violation';
          end if;

          if row(new.*) is distinct from row(old.*) then
            if row(new.id, new.tenant_id, new.client_id, new.occurred_at, new.source_kind,
                   new.source_id, new.action_id, new.actor_kind, new.actor_id,
                   new.record_class, new.title, new.body, new.tool, new.payload,
                   new.created_at)
               is distinct from
               row(old.id, old.tenant_id, old.client_id, old.occurred_at, old.source_kind,
                   old.source_id, old.action_id, old.actor_kind, old.actor_id,
                   old.record_class, old.title, old.body, old.tool, old.payload,
                   old.created_at)
            then
              raise exception
                'public.history_event append-only: изменять можно только'
                ' undone_by_action_id и group_id'
                using errcode = 'restrict_violation';
            end if;
          end if;

          return new;
        end $$
        """

#: Журнал: ``DELETE`` запрещён всегда; ``params`` и ``idempotency_key`` у надгробия только
#: СТИРАЮТСЯ. Оба ``row(...)`` редакции ``0016`` теряют ровно эти две колонки — их судит
#: второй блок, — и ни одной больше.
ACTION_LOG_GUARD_0047 = """
        create or replace function app.action_log_is_append_only()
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
                 new.subject_kind, new.subject_id, new.reversibility,
                 new.started_at, new.run_id, new.policy_revision)
             is distinct from
             row(old.id, old.tenant_id, old.actor_kind, old.actor_id, old.command,
                 old.subject_kind, old.subject_id, old.reversibility,
                 old.started_at, old.run_id, old.policy_revision)
          then
            raise exception
              'app.action_log append-only: изменять можно только outcome, finished_at и undone_by'
              using errcode = 'restrict_violation';
          end if;

          -- Ревизия 0047: параметры и ключ идемпотентности стираются ('{}' и null) — и
          -- только стираются — у контура с надгробием (152-ФЗ, критерий 10 § Phase 12.1).
          if row(new.params, new.idempotency_key)
             is distinct from
             row(old.params, old.idempotency_key)
          then
            if not exists (select 1 from app.tenant t
                            where t.id = old.tenant_id and t.deleted_at is not null) then
              raise exception
                'app.action_log append-only: изменять можно только outcome, finished_at и undone_by'
                using errcode = 'restrict_violation';
            end if;
            if (new.params is distinct from old.params
                and new.params is distinct from '{}'::jsonb)
               or (new.idempotency_key is distinct from old.idempotency_key
                   and new.idempotency_key is not null)
            then
              raise exception
                'app.action_log append-only: у удалённого контура params и idempotency_key'
                ' только стираются'
                using errcode = 'restrict_violation';
            end if;
          end if;

          return new;
        end $$
        """

#: Политика: ``DELETE`` пускается у контура с надгробием, правка — по-прежнему никогда.
AGENT_POLICY_GUARD_0047 = """
        create or replace function app.agent_policy_is_append_only()
        returns trigger
        language plpgsql
        as $$
        begin
          if tg_op = 'DELETE' then
            -- Ревизия 0047: ревизии политики удалённого контура снимает операция владельца
            -- базы (критерий 10 § Phase 12.1). Надгробие читается правами удаляющего.
            if exists (select 1 from app.tenant t
                        where t.id = old.tenant_id and t.deleted_at is not null) then
              return old;
            end if;
            raise exception
              'app.agent_policy append-only: удаление ревизии политики запрещено'
              using errcode = 'restrict_violation';
          end if;

          raise exception
            'app.agent_policy append-only: политика меняется НОВОЙ ревизией, а не правкой'
            using errcode = 'restrict_violation';
        end $$
        """

#: Обезличивание журналов контура с надгробием. Возвращает числа стёртых строк.
DEPERSONALISE_0047 = f"""
        create function app.depersonalise_contour(p_tenant uuid)
        returns table (audit_images bigint, journal_rows bigint)
        language plpgsql
        as $$
        declare
          v_images bigint;
          v_rows   bigint;
        begin
          if not exists (select 1 from app.tenant t
                          where t.id = p_tenant and t.deleted_at is not null) then
            raise exception
              'app.depersonalise_contour: контур % не удалён — обезличивается только контур'
              ' с надгробием', p_tenant
              using errcode = '{NOT_DELETED}';
          end if;

          -- Образы строк контура и образы СТРОКИ РЕЕСТРА контура: между 0042 и 0043 они
          -- ложились с пустым тенантом (D-11-09), и по tenant_id их не найти.
          update audit.change_log
             set before = null, after = null
           where (tenant_id = p_tenant
                  or (table_name = 'app.tenant' and row_id = p_tenant))
             and (before is not null or after is not null);
          get diagnostics v_images = row_count;

          update app.action_log
             set params = '{{}}'::jsonb, idempotency_key = null
           where tenant_id = p_tenant
             and (params is distinct from '{{}}'::jsonb or idempotency_key is not null);
          get diagnostics v_rows = row_count;

          return query select v_images, v_rows;
        end $$
        """


def upgrade() -> None:
    # ------------------------------------------------------- 1. колонка надгробия
    # БЕЗ default: null есть «контур жив» (форма 0041).
    op.execute(f"alter table {REGISTRY} add column {COLUMN} timestamptz")
    op.execute(f"comment on column {REGISTRY}.{COLUMN} is '{_COMMENT}'")

    # ------------------------------------- 2. охраны учатся надгробию (под живыми триггерами)
    op.execute(HISTORY_EVENT_GUARD_0047)
    op.execute(ACTION_LOG_GUARD_0047)
    op.execute(AGENT_POLICY_GUARD_0047)

    # ----------------------------------------- 3. обезличивание — только владельцу
    op.execute(DEPERSONALISE_0047)
    op.execute(f"revoke all on function {DEPERSONALISE} from public")
    op.execute(
        f"comment on function {DEPERSONALISE} is"
        " 'Ревизия 0047: обезличивание журналов контура с надгробием (152-ФЗ — прочтение"
        " исполнителя, формулировку подтверждает владелец). Стирает before/after образов"
        " контура и его строки реестра, params и idempotency_key журнала; оставляет кто,"
        " когда, команду, исход и субъект. Только владельцу базы, только на надгробии"
        " (иначе TD001). Повтор — нули.'"
    )

    # ------------- 4. права на реестр: колонками вместо табличных insert, update, delete
    # Табличный revoke ПЕРВЫМ: он снимает и колоночные права того же рода.
    op.execute(f"revoke insert, update, delete on app.tenant from {APP_ROLE}")
    # Вставка — колонками tenant.create: строку, рождённую надгробием, не положить.
    op.execute(f"grant insert ({INSERT_COLUMNS}) on app.tenant to {APP_ROLE}")
    # Блокировка `for no key update` в pipeline.create и agent.account_create требует
    # UPDATE хотя бы на одну колонку. id сменить нельзя: RLS `with check (id = GUC)` и
    # внешние ключи контура (`on update no action`).
    op.execute(f"grant update (id) on app.tenant to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Права — ровно как у ``0001``: колоночные ``revoke`` ПЕРВЫМИ, затем табличный ``grant``.
    Тела охран — буквальные редакции до ревизии, ДО снятия колонки, о которой знают
    редакции после.
    """
    op.execute(f"revoke update (id) on app.tenant from {APP_ROLE}")
    op.execute(f"revoke insert ({INSERT_COLUMNS}) on app.tenant from {APP_ROLE}")
    op.execute(f"grant insert, update, delete on app.tenant to {APP_ROLE}")

    op.execute(f"drop function {DEPERSONALISE}")

    op.execute(AGENT_POLICY_GUARD_0017)
    op.execute(ACTION_LOG_GUARD_0016)
    op.execute(HISTORY_EVENT_GUARD_0013)

    op.execute(f"alter table {REGISTRY} drop column {COLUMN}")
