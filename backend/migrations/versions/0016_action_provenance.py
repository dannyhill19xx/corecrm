"""action provenance: номер хода в журнале и номер породившего действия в ходе

Revision ID: 0016_action_provenance
Revises: 0015_agent_run_blocker
Create Date: 2026-09-06

Два провода, без которых уровни отката 2 («ход целиком») и 3 («причинная
цепочка») невыразимы вовсе. ``Actor.run_id`` объявлен с фазы 1
(``domain/actor.py:57``) ровно ради ``AUDIT-06``, но до журнала не доезжал:
колонки ``run_id`` в ``app.action_log`` не было ни в одной ревизии, а
``app.begin_action`` про ход не знала. Выборка «действия хода R» возвращала
ноль строк — не потому, что ход ничего не сделал, а потому, что вопрос нечем
задать.

Что здесь неочевидно и стоило отдельного решения:

* **``run_id`` едет GUC'ом, а не шестым аргументом функции.** Сигнатура
  ``app.begin_action(text, jsonb, text, uuid, text, text)`` известна четырём
  местам: ``_BEGIN_ACTION_SQL`` (``app/bus.py:386``), ``grant execute`` и
  ``revoke`` ревизии ``0004`` и её же ``downgrade``. Новый аргумент означал бы
  правку всех четырёх и — при промахе хотя бы в одном — состояние «функция
  есть, права на неё нет», обнаруживаемое в рантайме на первом же действии.
  Актор внутрь функции уже едет тем же путём (``current_setting('app.actor_id')``),
  и провенанс — свойство того же контекста транзакции, что и актор.
  ``CREATE OR REPLACE`` при неизменной сигнатуре сохраняет и OID, и ACL: гранты
  ревизии ``0004`` переоформлять не нужно и нельзя.

* **ЛОВУШКА, ради которой переписывается второй ``row(...)``.** Защищённый
  список ``app.action_log_is_append_only()`` — это ЯВНЫЙ перечень колонок
  внутри двух ``row(...)``, а не «всё, кроме трёх разрешённых». Колонка вне
  перечня не сравнивается вовсе, то есть новая колонка по умолчанию **молча
  редактируема**. Для провенанса это не косметика: ``run_id`` — основание
  отката уровня «ход целиком», и колонка, которую можно переписать после
  вставки, превращает откат в отмену не тех действий. Мест ``row(...)`` ДВА —
  ``new`` и ``old``, — и пропуск любого из них даёт ``is distinct from``,
  сравнивающий разное число полей, то есть ошибку, а не дыру; пропуск ОБОИХ
  даёт тихую дыру. Поэтому функция переписана целиком, а не пропатчена.

* **Обе колонки журнала ``nullable``, и это решение, а не забывчивость.**
  Журнал бессрочен (``D-15``), а действия человека хода не имеют вовсе:
  ``NOT NULL`` потребовал бы backfill бессрочной таблицы значением, которого не
  существует. ``nullif(current_setting(..., true), '')`` — та же форма, что уже
  применена к ``actor_id``: после ``set_config`` и COMMIT кастомный GUC остаётся
  ПУСТОЙ СТРОКОЙ, а не SQL NULL (``A3``, узел
  ``test_guc_after_commit_is_empty_string_so_nullif_is_mandatory``), и ``''::uuid``
  — это ошибка, а не NULL.

* **``app.agent_run.trigger_action_id`` — БЕЗ внешнего ключа на журнал.** Тот же
  довод, что у ``action_log.actor_id`` и у ``agent_run.trigger_event_id``:
  журнал бессрочен, ход — нет, и ключ связал бы срок жизни двух записей с
  РАЗНОЙ политикой хранения. Провенанс адресует, а не авторизует: чужой номер в
  этой колонке ничего не открывает, потому что сам журнал закрыт RLS.

* **Ключ идемпотентности хода не трогается.** ``agent_run_trigger_uq
  (tenant_id, trigger_event_id)`` остаётся ровно тем, чем был:
  ``trigger_action_id`` — провенанс, а не дедуп, и смешение этих двух ролей
  сделало бы повтор доставки события зависимым от того, было ли породившее
  действие.

* **Второй индекс заводится здесь, хотя нужен не этому плану.**
  ``action_log_agent_ix`` понадобится метрикам и седьмому бюджету. Это
  единственная ревизия фазы, правящая ``app.action_log``; вторая правка того же
  индексного набора стоила бы второго прохода по бессрочной таблице. Оба
  индекса ЧАСТИЧНЫЕ: ``action_log_run_ix`` без ``where run_id is not null``
  покрывал бы весь журнал ради выборки по ходу, а ``action_log_agent_ix`` без
  ``where actor_kind = 'agent'`` был бы дубликатом уже существующего
  ``action_log_tenant_id_desc_idx`` ревизии ``0004``.

* **RLS этой ревизией не трогается вовсе, и это правильно.** Обе таблицы уже
  закрыты политиками (``0004`` и ``0014``); колонка не заводит своей политики, а
  ``force row level security`` на таблице уже стоит. Ревизия, «на всякий случай»
  переоформляющая политику, разошлась бы с той, что накатана в контуре.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_action_provenance"
down_revision: str | None = "0015_agent_run_blocker"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Тела функций — ЧЕТЫРЕ ЛИТЕРАЛА, и отступ в них несущий.
#:
#: PostgreSQL хранит исходный текст тела (``pg_proc.prosrc``) ДОСЛОВНО, вместе с
#: пробелами: ``pg_get_functiondef`` отдаёт ровно то, что было между ``$$``.
#: Ревизия ``0004`` объявила обе функции внутри ``op.execute("""…""")``, то есть
#: с отступом в восемь пробелов на каждой строке тела. Тело, восстановленное
#: ``downgrade``-ом без этого отступа, семантически то же, а физически другое —
#: и база после отката перестаёт быть НЕОТЛИЧИМОЙ от той, что оставила ``0015``.
#: Обнаружено узлом ``test_the_provenance_revision_rolls_back_to_the_state_of_0015``
#: при первом же прогоне: он сравнивает ``pg_get_functiondef`` с эталоном,
#: построенным из ``base``, а не с ожиданием теста.
#:
#: Поэтому все четыре литерала выписаны с тем же отступом, что в ``0004``:
#: «скопировать, а не примерно» здесь означает буквально — вплоть до пробела.
#: Побочная выгода: редакции ``_0004`` и ``_0016`` теперь сравнимы построчным
#: diff'ом, и видно, что расхождение ровно в двух строках ``row(...)``.

#: Тело ``app.begin_action`` в редакции ревизии ``0004`` — БУКВАЛЬНОЕ.
BEGIN_ACTION_0004 = """
        create or replace function app.begin_action(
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

#: Та же функция с провенансом. Сигнатура ТА ЖЕ — см. докстроку ревизии.
BEGIN_ACTION_0016 = """
        create or replace function app.begin_action(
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
              subject_kind, subject_id, reversibility, idempotency_key,
              run_id, policy_revision, outcome)
          values (
              nullif(current_setting('app.tenant_id', true), '')::uuid,
              coalesce(nullif(current_setting('app.actor_kind', true), ''), 'system'),
              nullif(current_setting('app.actor_id', true), '')::uuid,
              p_command, coalesce(p_params, '{}'::jsonb), p_subject_kind, p_subject_id,
              p_reversibility, p_idempotency_key,
              nullif(current_setting('app.run_id', true), '')::uuid,
              nullif(current_setting('app.policy_revision', true), '')::int,
              'started')
          returning id into v_id;

          perform set_config('app.action_id', v_id::text, true);
          return v_id;
        end $$
        """

#: Защищённый список append-only-триггера в редакции ``0004`` — БУКВАЛЬНЫЙ.
APPEND_ONLY_0004 = """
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

#: Тот же список плюс ДВЕ колонки провенанса в ОБОИХ ``row(...)``. Разрешённый
#: набор при этом не сужен и не расширен: правыми остаются ``outcome``,
#: ``finished_at`` и ``undone_by``, и текст исключения это по-прежнему говорит.
APPEND_ONLY_0016 = """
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


def upgrade() -> None:
    # ------------------------------------------- 1. провенанс в строке журнала
    op.execute("alter table app.action_log add column run_id uuid")
    op.execute("alter table app.action_log add column policy_revision int")
    op.execute(
        "comment on column app.action_log.run_id is"
        " 'Ход агента, внутри которого сделано действие (AUDIT-06). Значение"
        " приезжает GUC-ом app.run_id в app.begin_action, а не аргументом:"
        " сигнатуру функции знают четыре места. NULL намеренно разрешён —"
        " действия человека хода не имеют, а журнал бессрочен (D-15), и NOT NULL"
        " потребовал бы backfill значением, которого не существует.'"
    )
    op.execute(
        "comment on column app.action_log.policy_revision is"
        " 'Редакция политики прав, действовавшая в момент действия. NULL по той"
        " же причине, что у run_id: журнал бессрочен и старше любой политики.'"
    )

    # --------------------------------------- 2. породившее действие в строке хода
    op.execute("alter table app.agent_run add column trigger_action_id bigint")
    op.execute(
        "comment on column app.agent_run.trigger_action_id is"
        " 'Действие, породившее ход, — вторая половина причинной цепочки"
        " (уровень отката 3). Внешнего ключа на app.action_log НЕТ намеренно:"
        " журнал бессрочен, ход — нет, и ключ связал бы срок жизни двух записей"
        " с разной политикой хранения. Ключ идемпотентности хода"
        " (tenant_id, trigger_event_id) этой колонкой НЕ затронут: провенанс —"
        " не дедуп.'"
    )

    # ------------------------------- 3. begin_action пишет провенанс из GUC
    op.execute(BEGIN_ACTION_0016)

    # ------------------- 4. append-only-триггер видит обе новые колонки. ОБА row()
    op.execute(APPEND_ONLY_0016)

    # ------------------------------------------------- 5. два частичных индекса
    #
    # «Все действия хода R» — запрос уровня отката 2 и единственный, ради
    # которого колонка заводится.
    op.execute(
        "create index action_log_run_ix on app.action_log"
        " (tenant_id, run_id, id desc) where run_id is not null"
    )
    # Общая лента действий АГЕНТА. Отличается от action_log_tenant_id_desc_idx
    # ревизии 0004 предикатом: тот покрывает журнал целиком.
    op.execute(
        "create index action_log_agent_ix on app.action_log"
        " (tenant_id, id desc) where actor_kind = 'agent'"
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Тела ОБЕИХ функций возвращаются в редакции ревизии ``0004``, скопированной
    буквально. Откат, вернувший колонки, но оставивший переписанную
    ``begin_action``, дал бы функцию, вставляющую несуществующие колонки, — то
    есть падение на первом же действии после отката, а не «состояние 0015».

    Порядок значим: индексы зависят от колонок, а функции обязаны перестать
    ссылаться на колонки ДО их удаления.
    """
    op.execute("drop index app.action_log_agent_ix")
    op.execute("drop index app.action_log_run_ix")

    op.execute(APPEND_ONLY_0004)
    op.execute(BEGIN_ACTION_0004)

    op.execute("alter table app.agent_run drop column trigger_action_id")
    op.execute("alter table app.action_log drop column policy_revision")
    op.execute("alter table app.action_log drop column run_id")
