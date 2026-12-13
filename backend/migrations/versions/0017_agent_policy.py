"""agent_policy: политика тенанта как append-only ревизии

Revision ID: 0017_agent_policy
Revises: 0016_action_provenance
Create Date: 2026-09-06

Второй из трёх замков, которые обязаны стоять ДО выдачи агенту права записи.
Ревизия ``0016`` завела колонку ``app.action_log.policy_revision`` — место под
ответ; здесь появляется то, на что она ссылается.

**SC3 требует «без деплоя и рестарта», значит политика — строка, а не файл.**
Файл требует деплоя; строка меняется командой администратора и действует со
следующего хода.

Три решения, которые стоили отдельного разбора и потому записаны здесь, а не
только в плане: читать их будут отсюда.

* **Версионируемость = НОВАЯ СТРОКА на каждое изменение, а не ``UPDATE``
  единственной.** Вопрос, на который таблица обязана отвечать, — «какая
  политика действовала в момент ЭТОГО действия», и ссылку на ответ уже держит
  ``action_log.policy_revision``. Колонка, переписываемая на месте, отвечает на
  другой вопрос — «какая политика действует сейчас», — и первым же изменением
  делает все прошлые ссылки ложью. Это ровно та ошибка, которую фаза 5
  исправляла колонками версий модели и промпта в ``app.agent_run``.

* **``paused`` — ПОЛЕ политики, а не отдельная таблица и не флаг процесса.**
  Два независимых выключателя рано или поздно рассинхронизируются, и человек не
  поймёт, какой из них держит: «агент на паузе» и «агенту всё запрещено» стали
  бы двумя состояниями с одним наблюдаемым поведением и разными способами
  снятия. Решение координатора (``06-CONTEXT``); UI получает одно поле и две
  афордансы (``06-UI-SPEC`` P6-14), а не два механизма.

* **``default_mode = 'deny'`` в колонке — ВТОРОЙ рубеж дефолта, а не первый.**
  Первый — ОТСУТСТВИЕ строки: тенант, которому политику не настроили, получает
  ``deny`` из того, что запрос «последняя ревизия» вернул ничего. Умолчание
  колонки закрывает другой случай — строку, вставленную без режима. Рубежи
  разные по предмету, и потерять можно любой.

* **``rules`` — снимок ЦЕЛИКОМ, а не дельта.** Ревизия обязана отвечать «что
  действовало», дельта отвечает «что поменяли»; собрать первое из вторых — это
  свёртка по всей истории политики на КАЖДОЕ чтение, то есть на каждый шаг
  каждого хода агента. Цена снимка — несколько сотен байт на смену политики,
  и она уплачена сознательно.

Что здесь неочевидно сверх этого:

* **Append-only держат ДВА рубежа, и они независимы.** Грант (``update`` и
  ``delete`` прикладной роли не выданы) правится одной строкой ``grant``;
  BEFORE-триггер правится миграцией. Механизм, который держится только на
  грантах, обходится одним ``psql`` под владельцем — поэтому триггер отказывает
  и владельцу тоже, как ``aa_action_log_append_only`` ревизии ``0004``.

* **``unique (tenant_id, revision)``, а не ``unique (revision)``.** Глобальная
  уникальность была бы каналом утечки факта существования записи у чужого
  тенанта: RLS ошибки целостности не подавляет (``STACK.md`` §6), и занятый
  номер сообщил бы соседу, что кто-то ещё меняет политику. Она же назначает
  исход гонки двух администраторов: второй получает ``unique_violation``, а не
  вторую ревизию с тем же номером.

* **``agent_policy_current_ix (tenant_id, revision desc)`` — не украшение.**
  «Действующая ревизия» спрашивается на каждом шаге агента как ``order by
  revision desc limit 1``; по возрастающему индексу это проход по всей истории
  политики тенанта вместо одного индексного шага.

* **Триггер аудита ``zz_audit`` здесь ЕСТЬ, в отличие от ``app.agent_run``.**
  Довод исключения ``agent_run`` («таблица сама является аудит-следом»)
  формально применим и сюда, но ближайший аналог у политики другой:
  ``app.role_capability`` — состав прав, — и он аудируется с ревизии ``0004`` со
  словами «изменение состава прав — ровно то, что обязано быть в аудите».
  Политика и есть состав прав агента. Объём при этом несопоставим с ``agent_run``:
  строка на действие администратора против строки на каждое входящее письмо.

* **``created_by`` без внешнего ключа на ``app.app_user`` — намеренно.** Тот же
  довод, что у ``action_log.actor_id`` (D-15): ревизия политики обязана
  пережить учётку того, кто её поставил, иначе увольнение администратора
  сделало бы историю политики неполной либо неудаляемой.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0017_agent_policy"
down_revision: str | None = "0016_action_provenance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0016. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Закрытый словарь порогов автономии. Кортеж, а не литерал по месту: ``upgrade``
#: и текст комментария обязаны говорить об одном множестве, и разойтись им негде.
#: Тот же словарь объявлен в ``corecrm.app.policy.POLICY_MODES``, переведён в
#: ``frontend/src/lib/copy.ts`` (``AGENT_POLICY_MODES``) и назван словами в
#: ``06-UI-SPEC`` P6-15; сводит четыре дома гейт
#: ``tests/boundary/test_agent_policy_dictionary.py``.
POLICY_MODES = ("auto", "gate", "deny")

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Имя BEFORE-триггера неизменности. Префикс ``aa_`` — чтобы запрет сработал ДО
#: любых побочных эффектов: порядок триггеров алфавитный.
APPEND_ONLY_TRIGGER = "aa_agent_policy_append_only"


def _modes_sql(modes: Sequence[str]) -> str:
    """``'auto', 'gate', …`` — тело ``in``-перечня CHECK'а."""
    return ", ".join(f"'{mode}'" for mode in modes)


def upgrade() -> None:
    # --------------------------------------------------------- 1. сама таблица
    op.execute(
        f"""
        create table app.agent_policy (
          id           uuid        not null primary key,
          tenant_id    uuid        not null references app.tenant(id),
          revision     int         not null,
          paused       boolean     not null default true,
          rules        jsonb       not null default '{{}}'::jsonb,
          default_mode text        not null default 'deny'
                                   check (default_mode in ({_modes_sql(POLICY_MODES)})),
          created_at   timestamptz not null default now(),
          created_by   uuid
        )
        """
    )
    op.execute(
        "comment on table app.agent_policy is"
        " 'Политика тенанта в отношении автономии агента, ревизиями. Строка"
        " append-only: смена политики — НОВАЯ строка, потому что таблица"
        " отвечает на вопрос «что действовало тогда», а не «что действует"
        " сейчас». Ссылку на ревизию держит app.action_log.policy_revision.'"
    )
    op.execute(
        "comment on column app.agent_policy.paused is"
        " 'Пауза агента — ПОЛЕ политики, а не отдельный механизм: два"
        " независимых выключателя рассинхронизируются, и человек не поймёт,"
        " какой из них держит. Умолчание true: тенант, которому политику не"
        " настроили, пишущего агента не получает.'"
    )
    op.execute(
        "comment on column app.agent_policy.default_mode is"
        " 'Порог для команд, не названных в rules. Умолчание deny — ВТОРОЙ"
        " рубеж; первый — отсутствие строки вовсе. Закрытый словарь из трёх"
        " значений: те же ключи в app/policy.py, в copy.ts и в 06-UI-SPEC P6-15.'"
    )
    op.execute(
        "comment on column app.agent_policy.rules is"
        " 'Снимок ЦЕЛИКОМ: имя команды → порог. Не дельта — дельта отвечает на"
        " вопрос «что поменяли», а ревизия обязана отвечать «что действовало»,"
        " и собирать второе из первых пришлось бы на каждое чтение.'"
    )
    op.execute(
        "comment on column app.agent_policy.created_by is"
        " 'Кто поставил ревизию. Без внешнего ключа намеренно (D-15, тот же"
        " довод, что у action_log.actor_id): ревизия обязана пережить учётку.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность per-tenant: глобальная была бы каналом утечки факта
    # существования записи у чужого тенанта. Она же назначает исход гонки двух
    # администраторов — unique_violation, а не две ревизии с одним номером.
    op.execute(
        "create unique index agent_policy_revision_uq on app.agent_policy (tenant_id, revision)"
    )
    # «Действующая ревизия» — один индексный проход, а не сортировка истории.
    op.execute(
        "create index agent_policy_current_ix on app.agent_policy (tenant_id, revision desc)"
    )

    # ------------------------------------------- 3. append-only: первый рубеж
    #
    # Функция НЕ security definer: ей не нужны чужие права, она только
    # отказывает. Появление здесь `security definer` уронило бы контракт списка
    # обходов RLS (`test_security_definer_functions_match_contract`), и правильно.
    op.execute(
        """
        create function app.agent_policy_is_append_only()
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
    )
    op.execute(
        f"""
        create trigger {APPEND_ONLY_TRIGGER}
          before update or delete on app.agent_policy
          for each row execute function app.agent_policy_is_append_only()
        """
    )

    # ------------------------------------------------------ 4. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты. `force` обязателен: без него
    # владелец обходит политику, и весь след перестаёт быть достоверным в тот
    # момент, когда кто-нибудь подключится владельцем.
    op.execute("alter table app.agent_policy enable row level security")
    op.execute("alter table app.agent_policy force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.agent_policy
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # ВТОРОЙ рубеж append-only, независимый от триггера: грант правится ролью,
    # триггер — миграцией, и держаться утверждение обязано не на одном из них.
    op.execute(f"grant select, insert on app.agent_policy to {APP_ROLE}")

    # --------------------------------------------------- 5. триггер аудита
    #
    # Ключ одноколоночный, поэтому `row_id` заполнится и строки аудита останутся
    # выбираемыми по индексу. Довод «почему аудит здесь есть» — в докстроке.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.agent_policy
          for each row execute function audit.log_change('id')
        """
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров. Функция снимается ПОСЛЕ своего триггера:
    ``drop function`` при живом триггере упирается в зависимость, и это тот
    случай, когда порядок обязателен, а не желателен.
    """
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.agent_policy")
    op.execute(f"revoke select, insert on app.agent_policy from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.agent_policy")
    op.execute("alter table app.agent_policy no force row level security")
    op.execute("alter table app.agent_policy disable row level security")
    op.execute(f"drop trigger {APPEND_ONLY_TRIGGER} on app.agent_policy")
    op.execute("drop function app.agent_policy_is_append_only()")
    op.execute("drop index app.agent_policy_current_ix")
    op.execute("drop index app.agent_policy_revision_uq")
    op.execute("drop table app.agent_policy")
