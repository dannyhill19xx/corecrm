"""agent_run: своя роль агенту и физическая память о ходе

Revision ID: 0014_agent_run
Revises: 0013_mail
Create Date: 2026-09-05

Плита, на которой стоит вся фаза 5. Две вещи, которые порознь не имеют смысла:
идентичность агента (ACCESS-04) и строка хода (AUDIT-03, AGENT-10). Ревизия
одна, потому что строка хода ссылается на актора, а актор без своей роли — это
менеджер по паспорту, то есть ровно то, против чего ACCESS-04.

**Решение координатора K-1 (locked): роль агента — ЧЕТВЁРТЫЙ код в CHECK.**
Не переиспользование ``manager`` и не служебная идентичность вне ролевой
системы. Довод записан здесь, а не только в плане, потому что читать его будут
отсюда: ACCESS-04 требует «собственная идентичность со СВОИМИ правами»,
миграция CHECK'а дешева и делает права **данными** — фаза 6 расширит их правкой
прав, а не правкой кода. Служебная идентичность вне ролей завела бы ВТОРОЙ путь
авторизации, и «у кого какие права» перестало бы отвечаться одним запросом.

Что здесь неочевидно и стоило отдельного решения:

* **Имя старого CHECK'а снимается ЗАПРОСОМ, а не угадывается.** Ревизия 0002
  объявила ``code text not null check (code in (...))`` инлайном, и имя
  ограничению дал Postgres. Сегодня это ``role_code_check``; завтра, на кластере,
  где таблица пересоздавалась, — что угодно ещё. ``do``-блок ниже находит
  ограничение по колонке ``code`` и снимает его через ``format('%I')``; новое
  ставится ИМЕНОВАННЫМ (``role_code_allowed``), чтобы следующая ревизия этого
  вопроса уже не имела.

* **Роль ``agent`` получает РОВНО одну capability — ``agent_run:record``.** Ни
  одной write-capability домена: это и есть «постоянная граница прав» фазы.
  Снятие shadow в фазе 6 само по себе права записи агенту не даёт — их придётся
  выдать явной правкой прав, и эта правка будет видна в диффе. Read-capability
  тоже НЕ выдаются: чтение в этом продукте охраняет RLS, а не
  ``require_capability``, и декоративное право читалось бы как настоящее.

* **Переучёт уже засеянных учёток агента ограничен замком, а не аккуратностью.**
  ``update … where role_id = <manager> and password_hash is null and is_active =
  false`` — под это условие не попадает ни один человек: у человека есть пароль
  и он активен. Условие не украшение: без него правка «перевести агента на его
  роль» была бы правкой «перевести кого-то на роль агента».

* **``outcome`` — БЕЗ ``NOT NULL``, и это не забывчивость.** Строка хода
  вставляется шагом 0, когда исход ещё неизвестен: дедуп обязан произойти ПЕРВЫМ
  (иначе повтор триггера после рестарта запустит второй ход), а исход появляется
  шагом 8. Форма исхода при этом замкнута ``CHECK``'ом, а незакрытый ход
  подбирает watchdog (план 05-07).

* **``blocker``, а не ``escalation_reason``.** Словарь причин уже объявлен
  закрытым в ``05-UI-SPEC.md`` под именем ``blocker``, и одно имя на трёх этажах
  (БД → API → экран) дешевле перевода между двумя. **Ключей восемь, и восьмой —
  ``cooldown``.** REQUIREMENTS.md перечисляет шесть бюджетов хода, шестой —
  «cooldown на сущность» (AGENT-09); и CONTEXT фазы, и критерий роадмапа
  перечислили пять, потеряв шестой молча. Счётчик восстановлен планом 05-07,
  а словарь обязан принять его ключ здесь — иначе исход cooldown-хода нечем
  записать, и потеря повторится уже в данных.

* **``finished_by`` отделяет ход, закрытый петлёй, от закрытого watchdog'ом.**
  Watchdog СВЕРЯЕТ, а не штампует (механика — план 05-07): есть строка ленты с
  ``payload->>'run_id' = agent_run.id`` ⇒ исход ``proposed``; нет ⇒
  ``escalated`` с ``blocker='budget_time'``. Слепой штамп ``escalated`` дал бы
  наблюдаемую ЛОЖЬ — лента показывает предложение, а ход утверждает «нужен
  человек», — то есть нарушил бы ровно тот AUDIT-03, ради которого таблица и
  заводится. «Крах» при этом не становится ключом словаря причин: он различается
  колонкой ``finished_by``, а не причиной.

* **Связь ленты с ходом — через ``payload->>'run_id'``, а НЕ через
  ``group_id``.** Колонка ``public.history_event.group_id`` занята: ревизия 0013
  и ``app/mail/ingest.py`` пишут в неё JWZ-тред письма (CHAN-04), ``FeedItem``
  рисует по ней группировку и отступ треда, а слияние тредов делает
  ``update … set group_id = %s where group_id = any(%s)``. Ход агента, положивший
  туда свой id, получил бы вид письма в треде и попал бы под запрос слияния.
  ``payload`` уже входит в защищённый набор append-only-триггера — значит новую
  колонку в триггер вписывать не нужно, и его форма этой ревизией не трогается
  вовсе.

* **Внешнего ключа на актора и на событие-триггер нет намеренно.** ``actor_id``
  — учётка агента, ``trigger_event_id`` — событие очереди; ход переживает и то,
  и другое (тот же довод, что у ``action_log.actor_id``, D-15). Ключ есть ровно
  один — композитный на клиента, и он есть потому, что «ход по клиенту соседнего
  тенанта» обязан быть непредставим, а не отфильтрован.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_agent_run"
down_revision: str | None = "0013_mail"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0013. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Четыре кода роли. Кортеж, а не литерал по месту: upgrade и downgrade обязаны
#: говорить об одном и том же множестве, и разойтись им негде.
ROLE_CODES = ("admin", "head", "manager", "agent")

#: Права роли ``agent`` в фазе 5. Ровно одна строка — см. докстроку.
AGENT_CAPABILITY = "agent_run:record"

#: Отображаемое имя роли. То же, что у учётки агента в сиде
#: (``seed/generator.py``) и в ``DEFAULT_ROLES[Role.AGENT]``: второго словаря
#: отображаемых имён в продукте не заводится.
AGENT_DISPLAY_NAME = "Автономный агент"


def _codes_sql(codes: Sequence[str]) -> str:
    """``'admin', 'head', …`` — тело ``in``-перечня CHECK'а."""
    return ", ".join(f"'{code}'" for code in codes)


def _tenant_policy(table: str, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001-0013.

    Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    индексы → ``enable`` → ``force`` → политика → гранты. ``force`` обязателен:
    без него владелец обходит политику, и весь аудит перестаёт быть достоверным
    в тот момент, когда кто-нибудь подключится владельцем.
    """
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


def _replace_role_code_check(new_name: str, codes: Sequence[str]) -> None:
    """Снять действующий CHECK на ``app.role.code`` и поставить свой, именованный.

    Имя действующего ограничения СНИМАЕТСЯ ЗАПРОСОМ: ревизия 0002 объявила его
    инлайном, значит имя дал Postgres, и вписывать сюда угаданное
    ``role_code_check`` означало бы поставить всю фазу в зависимость от
    неписаного правила именования. Поиск идёт по колонке (``conkey`` содержит
    ``attnum`` колонки ``code``), а не по имени и не по тексту определения.
    """
    op.execute(
        """
        do $$
        declare
          existing text;
        begin
          select c.conname into existing
            from pg_constraint as c
            join pg_attribute  as a
              on a.attrelid = c.conrelid and a.attname = 'code'
           where c.conrelid = 'app.role'::regclass
             and c.contype  = 'c'
             and a.attnum   = any (c.conkey);

          if existing is not null then
            execute format('alter table app.role drop constraint %I', existing);
          end if;
        end $$
        """
    )
    op.execute(
        f"alter table app.role add constraint {new_name} check (code in ({_codes_sql(codes)}))"
    )


def upgrade() -> None:
    # ------------------------------------------------- 1. четвёртый код роли
    #
    # K-1: права агента — ДАННЫЕ. Фаза 6 расширит их правкой прав, а не правкой
    # кода; служебная идентичность вне ролей завела бы второй путь авторизации.
    _replace_role_code_check("role_code_allowed", ROLE_CODES)
    op.execute(
        "comment on constraint role_code_allowed on app.role is"
        " 'Ревизия 0014 (решение K-1): четвёртый код agent — собственная роль"
        " автономного агента (ACCESS-04). Права агента становятся данными:"
        " фаза 6 расширяет их правкой app.role_capability, а не правкой кода.'"
    )

    # ------------------------------------- 2. роль agent каждому тенанту и её право
    #
    # Backfill по образцу 0013: новые тенанты берут роли из ``DEFAULT_ROLES``
    # (``app/defaults.py``), существующим контурам роль не выдал бы никто.
    op.execute(
        "insert into app.role (id, tenant_id, code, display_name)"
        f" select gen_random_uuid(), t.id, 'agent', '{AGENT_DISPLAY_NAME}'"
        "   from app.tenant as t"
        " on conflict do nothing"
    )
    # РОВНО одна capability. Ни одной write-capability домена — постоянная
    # граница прав фазы (см. докстроку ревизии).
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{AGENT_CAPABILITY}'"
        "   from app.role as r where r.code = 'agent'"
        " on conflict do nothing"
    )
    # Переучёт уже засеянных учёток агента: сид до этой ревизии приписывал им
    # роль менеджера, то есть агент нёс права менеджера буквально. Условие по
    # паролю и активности — замок, а не украшение: под него не попадёт человек.
    op.execute(
        """
        update app.app_user as u
           set role_id = agent.id
          from app.role as agent
          join app.role as manager
            on manager.tenant_id = agent.tenant_id and manager.code = 'manager'
         where agent.tenant_id  = u.tenant_id
           and agent.code       = 'agent'
           and u.role_id        = manager.id
           and u.password_hash  is null
           and u.is_active      = false
        """
    )

    # --------------------------------------------------------- 3. app.agent_run
    #
    # Память о ходе. Отвечает AUDIT-03 запросом (колонки версий) и гасит повтор
    # триггера уникальным индексом, который переживает рестарт (AGENT-10).
    op.execute(
        """
        create table app.agent_run (
          id               uuid        not null primary key,
          tenant_id        uuid        not null references app.tenant(id),
          trigger_event_id uuid        not null,
          client_id        uuid,
          actor_id         uuid        not null,
          depth            int         not null default 0,
          started_at       timestamptz not null default now(),
          finished_at      timestamptz,
          outcome          text        check (outcome in
                                        ('proposed','escalated','nothing_to_do')),
          blocker          text        check (blocker in
                                        ('budget_model','budget_commands','budget_time',
                                         'cooldown','depth','unverified_fact',
                                         'out_of_scope','model_down')),
          finished_by      text        check (finished_by in ('loop','watchdog')),
          model_file       text,
          engine_version   text,
          prompt_sha256    text,
          prompt_version   text,
          llm_calls        int         not null default 0,
          commands_tried   int         not null default 0,
          constraint agent_run_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on column app.agent_run.outcome is"
        " 'Без NOT NULL намеренно: строка вставляется шагом 0, когда исход ещё"
        " неизвестен — дедуп обязан произойти первым. Исход проставляется той же"
        " транзакцией, что запись предложения; незакрытый ход подбирает watchdog.'"
    )
    op.execute(
        "comment on column app.agent_run.blocker is"
        " 'Закрытый словарь причин остановки — те же восемь ключей, что переводит"
        " UI (05-UI-SPEC). cooldown здесь потому, что это ШЕСТОЙ бюджет хода"
        " (AGENT-09), потерянный при планировании молча: без ключа исход"
        " cooldown-хода нечем записать.'"
    )
    op.execute(
        "comment on column app.agent_run.finished_by is"
        " 'Кем закрыт ход: петлёй или watchdog. Watchdog сверяет ленту, а не"
        " штампует escalated: строка ленты с этим run_id есть ⇒ proposed, нет ⇒"
        " escalated/budget_time. Слепой штамп дал бы наблюдаемую ложь.'"
    )
    # Дедуп AGENT-10 живёт в БД и потому переживает рестарт процесса: повтор
    # триггера из JetStream упирается в уникальность, а не в память воркера.
    op.execute(
        "create unique index agent_run_trigger_uq on app.agent_run (tenant_id, trigger_event_id)"
    )
    # Журнал ходов тенанта (Экран 17): единственный запрос, который обязан быть
    # индексным на длинной истории агента.
    op.execute(
        "create index agent_run_tenant_started_ix on app.agent_run"
        " (tenant_id, started_at desc, id desc)"
    )
    _tenant_policy("app.agent_run")
    # update нужен шагу 8 (исход, finished_at, счётчики) и watchdog'у.
    # delete не выдан: ход — след, его место в истории, а не в корзине.
    op.execute(f"grant select, insert, update on app.agent_run to {APP_ROLE}")

    # ------------------------------------------------ 4. связь ленты с ходом
    #
    # Через payload, а не через group_id: колонка занята тредом письма — см.
    # докстроку ревизии. Триггер append-only при этом не трогается вовсе:
    # payload уже входит в его защищённый набор.
    op.execute(
        "create index history_event_agent_run_ix on public.history_event"
        " ((payload->>'run_id')) where source_kind = 'agent_run'"
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов. Порядок значим дважды: строки роли ``agent`` обязаны
    исчезнуть ДО возврата CHECK'а к трём кодам (иначе ограничение не наложится
    на существующие данные), а учётки агента — вернуться на роль менеджера ДО
    удаления роли (иначе упрётся внешний ключ).
    """
    op.execute("drop index public.history_event_agent_run_ix")

    op.execute(f"revoke select, insert, update on app.agent_run from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.agent_run")
    op.execute("alter table app.agent_run no force row level security")
    op.execute("alter table app.agent_run disable row level security")
    op.execute("drop index app.agent_run_tenant_started_ix")
    op.execute("drop index app.agent_run_trigger_uq")
    op.execute("drop table app.agent_run")

    # Учётки агента возвращаются на роль менеджера — то состояние, в котором их
    # оставлял сид до этой ревизии. Тот же замок по паролю и активности.
    op.execute(
        """
        update app.app_user as u
           set role_id = manager.id
          from app.role as agent
          join app.role as manager
            on manager.tenant_id = agent.tenant_id and manager.code = 'manager'
         where agent.tenant_id  = u.tenant_id
           and agent.code       = 'agent'
           and u.role_id        = agent.id
           and u.password_hash  is null
           and u.is_active      = false
        """
    )
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id and r.code = 'agent'"
    )
    op.execute("delete from app.role where code = 'agent'")

    # Имя возвращается к автосгенерированному ревизией 0002 — так следующий
    # upgrade найдёт ограничение тем же запросом по колонке, каким нашёл его
    # первый раз.
    _replace_role_code_check("role_code_check", ROLE_CODES[:3])
