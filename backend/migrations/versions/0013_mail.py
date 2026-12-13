"""mail: схема почтовой фазы — ящики, курсор, провенанс писем, триаж, шум

Revision ID: 0013_mail
Revises: 0012_ask_session
Create Date: 2026-08-26

Вся схема данных фазы 3 одним куском: пять таблиц под FORCE RLS, ``pg_trgm``
для подсказок триажа и две новые capability. Ревизия одна, а не пять, потому
что таблицы ссылаются друг на друга композитными ключами и порознь не имеют
смысла: курсор без ящика — строка ни о чём, триаж без письма — тем более.

Помимо новых таблиц ревизия снимает два жёстких ограничения, найденных
исследованием фазы (03-RESEARCH.md, Pitfalls 4 и 6), — оба суть осознанные
пересечения границ фазы 1, с правкой контракт-тестов в этой же правке:

* **Append-only триггер ленты ослаблен ровно на ``group_id``.** Мост-письмо
  сливает две тред-группы, то есть требует UPDATE ``group_id`` у СТАРЫХ строк
  ``public.history_event`` — без этого CHAN-04 невыполним на позднем прибытии.
  Тред-принадлежность — derived-метаданные, наблюдённый факт письма не
  меняется; разрешены теперь ровно две колонки: ``undone_by_action_id``
  и ``group_id``.

* **Кросс-тенантные процессы получили письменный обход RLS.** Релей
  (``app.outbox_claim`` / ``app.outbox_mark_published``) и ingest
  (``app.mailbox_list``) ролью приложения без tenant-GUC не видят ни одной
  строки — три SECURITY DEFINER-функции по прецеденту ``app.begin_action``,
  каждая объявлена в контракте ``SECURITY_DEFINER_FUNCTIONS`` с причиной.

Что здесь неочевидно и стоило отдельного решения:

* **Секрет ящика в схеме отсутствует по построению.** У ``app.mailbox`` есть
  только ``password_file`` — путь к секрет-файлу в контуре. Колонки со
  значением секрета нет и не будет: строка конфига читается прикладной ролью
  (и через ``app.mailbox_list()`` — кросс-тенантно), и значение секрета в ней
  означало бы, что каждая из этих дорог — дорога к секрету (T-03-02-04).

* **``app.mail_message`` — провенанс КАЖДОГО письма, включая шум.** Шумовое
  письмо сохраняется (его можно переклассифицировать в триаже), но не создаёт
  interaction и не попадает в историю клиента — критерий 5 фазы. Поэтому
  ``interaction_id`` nullable, а ``classification`` — CHECK-перечень.

* **``group_id`` у ``app.mail_message`` NOT NULL, у ленты — nullable.** Письмо
  всегда принадлежит треду (в вырожденном случае — треду из одного себя),
  и JWZ-пересборка обязана иметь что обновлять. Записи ленты других источников
  (заметки) тред-группы не имеют.

* **Дедуп ресинка — уникальность ``(tenant_id, external_key)``.** Смена
  UIDVALIDITY означает полный ресинк ящика; повторный проход не создаёт дублей
  ровно потому, что стабильный ключ письма (Message-ID с fallback) уникален
  per-tenant, а не потому, что воркер аккуратный (CHAN-02, imapsync
  FAQ.Duplicates).

* **``pg_trgm`` ставится здесь и не дропается в downgrade.** Расширение —
  trusted с PG13 и ставится владельцем (миграции идут ролью ``corecrm_owner``,
  ``compose.yaml``); оно принадлежит кластеру, а не этой ревизии, и другой
  установивший его код от нашего downgrade страдать не должен. GIN-индексы
  ``gin_trgm_ops`` на ``public.identity.value`` и на оба имени клиента
  (``legal_name`` И ``short_name`` — у клиента нет одной колонки «название»,
  человек в триаже узнаёт и то и другое) — под ранжирование кандидатов
  «похоже на клиента X». Только подсказки: автопривязки нет, over-merge
  дороже under-merge (решение фазы).

* **Новые capability — ``email:send`` и ``triage:resolve`` — выданы менеджеру**
  (``backend/src/corecrm/app/defaults.py``) и через строгую вложенность ролей
  наследуются руководителем и админом. Экран разбора доступен всем ролям
  (A-16 UI-SPEC); над-клиентские права выражены отдельной capability, а не
  переиспользованием ``client:*`` — право «разобрать неопознанное» шире права
  «править конкретную карточку» и обязано быть видно в журнале своим именем.
  Backfill для уже существующих тенантов — INSERT ... SELECT по ``app.role``
  с ``ON CONFLICT DO NOTHING``: онбординг новых тенантов берёт права из
  ``DEFAULT_ROLES``, а старые контуры права без миграции не получили бы.

* **``resolved_action_id`` у ``app.triage_item`` — bigint без внешнего ключа**,
  как ``action_id`` у ``public.history_event``: журнал действий переживает
  запись, которую описывает (D-15), и внешний ключ связал бы их жизненные
  циклы в обратную сторону.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0013_mail"
down_revision: str | None = "0012_ask_session"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0012. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Права фазы почты. Добавляются в ``_MANAGER`` (``app/defaults.py``) для новых
#: тенантов и backfill'ятся здесь для существующих. Кортеж, а не два литерала по
#: месту: upgrade и downgrade обязаны говорить об одном и том же множестве.
NEW_CAPABILITIES = ("email:send", "triage:resolve")


def _rls(table: str, *, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001-0012.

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


def upgrade() -> None:
    # ---------------------------------------------------------------- pg_trgm
    #
    # Первым шагом: GIN-индексы ниже ссылаются на opclass расширения. Trusted
    # с PG13, исполняется владельцем — прав хватает по построению контура.
    op.execute("create extension if not exists pg_trgm")

    # Подсказки триажа: ранжирование кандидатов «похоже на identity Y /
    # клиента X». Индексы на ЧУЖИХ таблицах фазы 1 — это дискреция ревизии:
    # форма таблиц не меняется, добавляется только путь чтения.
    op.execute(
        "create index identity_value_trgm_ix on public.identity using gin (value gin_trgm_ops)"
    )
    op.execute(
        "create index client_legal_name_trgm_ix on public.client"
        " using gin (legal_name gin_trgm_ops)"
    )
    op.execute(
        "create index client_short_name_trgm_ix on public.client"
        " using gin (short_name gin_trgm_ops)"
    )

    # ---------------------------------------------------------------- mailbox
    #
    # Конфиг ящика тенанта. Заводится онбордингом/конфигом контура под ролью-
    # владельцем (UI-мастера подключения в фазе нет — решение CONTEXT), поэтому
    # прикладной роли выдан только select.
    op.execute(
        """
        create table app.mailbox (
          id            uuid        not null primary key,
          tenant_id     uuid        not null references app.tenant(id),
          imap_host     text        not null,
          imap_port     int         not null,
          imap_security text        not null
                        check (imap_security in ('unencrypted','ssl','starttls')),
          smtp_host     text        not null,
          smtp_port     int         not null,
          address       text        not null,
          username      text        not null,
          password_file text        not null,
          folders       text[]      not null default '{INBOX,Sent}',
          enabled       bool        not null default true,
          created_at    timestamptz not null default now()
        )
        """
    )
    # Цель композитных внешних ключей курсора и писем.
    op.execute("create unique index mailbox_tenant_id_uq on app.mailbox (tenant_id, id)")
    # Один и тот же адрес дважды у одного тенанта — это двойной ingest одного
    # ящика: дубли писем гасились бы дедупом, но каждый цикл платился бы дважды.
    op.execute("create unique index mailbox_tenant_address_uq on app.mailbox (tenant_id, address)")
    _rls("app.mailbox")
    # select без insert/update/delete: конфиг пишет владелец, приложение читает.
    op.execute(f"grant select on app.mailbox to {APP_ROLE}")

    # ------------------------------------------------------------ mail_cursor
    #
    # Позиция ingest'а: (ящик, папка) → (uidvalidity, last_uid). Perезапуск
    # воркера продолжает с курсора из БД — единственная стратегия
    # восстановления, покрывающая и обрыв IDLE, и смену UIDVALIDITY (CHAN-02).
    op.execute(
        """
        create table app.mail_cursor (
          tenant_id   uuid        not null references app.tenant(id),
          mailbox_id  uuid        not null,
          folder      text        not null,
          uidvalidity bigint      not null,
          last_uid    bigint      not null default 0,
          updated_at  timestamptz not null default now(),
          primary key (tenant_id, mailbox_id, folder),
          constraint mail_cursor_mailbox_same_tenant_fk
            foreign key (tenant_id, mailbox_id) references app.mailbox (tenant_id, id)
        )
        """
    )
    _rls("app.mail_cursor")
    # insert+update: курсор двигается каждым проходом ingest'а. delete не выдан:
    # курсор не удаляют — при смене UIDVALIDITY его перезаписывают.
    op.execute(f"grant select, insert, update on app.mail_cursor to {APP_ROLE}")

    # ------------------------------------------------------------- noise_rule
    #
    # Шумовые правила — конфиг тенанта в БД, не константа кода (решение
    # CONTEXT): Auto-Submitted, Precedence: bulk, List-Id, noreply@ и т.п.
    # Создаётся раньше mail_message: на неё ссылается noise_rule_id.
    op.execute(
        """
        create table app.noise_rule (
          id          uuid        not null primary key,
          tenant_id   uuid        not null references app.tenant(id),
          rule_kind   text        not null check (rule_kind in ('header','from_address')),
          header_name text,
          match_kind  text        not null,
          value       text        not null,
          enabled     bool        not null default true,
          note        text,
          created_at  timestamptz not null default now()
        )
        """
    )
    # Цель композитного внешнего ключа из mail_message.
    op.execute("create unique index noise_rule_tenant_id_uq on app.noise_rule (tenant_id, id)")
    _rls("app.noise_rule")
    # insert без update/delete: в этой фазе правила добавляются (дефолтный набор
    # тенанта — сидом/онбордингом); выключение правила как команда с аудитом —
    # решение фазы каналов, и до него update выдавать нечем оправдать.
    op.execute(f"grant select, insert on app.noise_rule to {APP_ROLE}")

    # ------------------------------------------------------- interaction (FK)
    #
    # Цель композитного внешнего ключа mail_message → interaction. Ревизия 0003
    # такой индекс не заводила: до этой фазы на interaction никто не ссылался.
    op.execute("create unique index interaction_tenant_id_uq on public.interaction (tenant_id, id)")

    # ------------------------------------------------------------ mail_message
    #
    # Провенанс каждого письма, включая шум (критерий 5 фазы). external_key —
    # Message-ID с fallback sha256(date|from|to|subject|префикс тела): дедуп
    # ресинка обязан работать и на письмах-врагах без Message-ID.
    op.execute(
        """
        create table app.mail_message (
          id             uuid        not null primary key,
          tenant_id      uuid        not null references app.tenant(id),
          mailbox_id     uuid        not null,
          folder         text        not null,
          uid            bigint      not null,
          external_key   text        not null,
          message_id     text,
          in_reply_to    text,
          references_ids text[]      not null default '{}',
          subject_raw    text,
          subject_norm   text,
          from_addr      text        not null,
          to_addrs       text[]      not null default '{}',
          date_hdr       timestamptz,
          internal_date  timestamptz,
          body_text      text        not null,
          headers        jsonb       not null default '{}'::jsonb,
          classification text        not null
                         check (classification in ('history','noise','triage')),
          noise_rule_id  uuid,
          interaction_id uuid,
          group_id       uuid        not null,
          created_at     timestamptz not null default now(),
          constraint mail_message_mailbox_same_tenant_fk
            foreign key (tenant_id, mailbox_id) references app.mailbox (tenant_id, id),
          constraint mail_message_noise_rule_same_tenant_fk
            foreign key (tenant_id, noise_rule_id) references app.noise_rule (tenant_id, id),
          constraint mail_message_interaction_same_tenant_fk
            foreign key (tenant_id, interaction_id) references public.interaction (tenant_id, id)
        )
        """
    )
    # Дедуп ресинка (CHAN-02): повторный проход по ящику не создаёт вторую
    # строку того же письма.
    op.execute(
        "create unique index mail_message_tenant_external_key_uq"
        " on app.mail_message (tenant_id, external_key)"
    )
    # Цель композитного внешнего ключа из triage_item.
    op.execute("create unique index mail_message_tenant_id_uq on app.mail_message (tenant_id, id)")
    # JWZ-слияние тредов: «все письма группы X» — горячий путь merge'а.
    op.execute(
        "create index mail_message_tenant_group_ix on app.mail_message (tenant_id, group_id)"
    )
    _rls("app.mail_message")
    # update нужен merge'у group_id и переклассификации (noise ↔ triage ↔
    # history — решение триажа меняет класс письма). delete не выдан:
    # провенанс не удаляют.
    op.execute(f"grant select, insert, update on app.mail_message to {APP_ROLE}")

    # ------------------------------------------------------------ triage_item
    #
    # Очередь разбора неопознанного (CLIENT-11): письмо без exact-match
    # identity не пропадает и не создаёт клиента молча — оно лежит здесь,
    # пока человек не решит.
    op.execute(
        """
        create table app.triage_item (
          id                 uuid        not null primary key,
          tenant_id          uuid        not null references app.tenant(id),
          mail_message_id    uuid        not null,
          status             text        not null check (status in ('open','resolved')),
          resolution         text        check (resolution in ('attached','new_client','noise')),
          resolved_action_id bigint,
          created_at         timestamptz not null default now(),
          constraint triage_item_mail_message_same_tenant_fk
            foreign key (tenant_id, mail_message_id) references app.mail_message (tenant_id, id)
        )
        """
    )
    # Одно письмо — не больше одной ОТКРЫТОЙ строки очереди: повторный ingest
    # того же неопознанного письма не плодит задач. Частичный индекс, потому
    # что resolved-строк у письма может накопиться несколько (переклассификация).
    op.execute(
        "create unique index triage_item_open_uq"
        " on app.triage_item (tenant_id, mail_message_id) where status = 'open'"
    )
    _rls("app.triage_item")
    # update: решение переводит open → resolved. delete не выдан: разобранная
    # строка — след решения, её место в истории очереди, а не в корзине.
    op.execute(f"grant select, insert, update on app.triage_item to {APP_ROLE}")

    # --------------------------------------------- history_event append-only
    #
    # Pitfall 4 исследования: мост-письмо (references в две группы) требует
    # UPDATE group_id у СТАРЫХ строк ленты — JWZ-слияние тредов на позднем
    # прибытии (Sent-scan после INBOX, ресинк) иначе падает restrict_violation,
    # и CHAN-04 невыполним. Тред-принадлежность — derived-метаданные: JWZ
    # пересчитывается, когда приходит недостающее звено, а сам НАБЛЮДЁННЫЙ факт
    # письма (кто, когда, что) не меняется. Поэтому ослабление ровно на одну
    # колонку: разрешены теперь undone_by_action_id и group_id, всё остальное
    # по-прежнему запрещено. Это осознанное пересечение границы фазы 1 —
    # контракт-тесты test_db_guards.py правятся в этой же правке.
    #
    # Функция остаётся НЕ security definer — причина из 0003 сохранена: ей не
    # нужны чужие права, она только отказывает. Появление здесь security
    # definer уронило бы test_security_definer_functions_match_contract,
    # и правильно. Триггер aa_history_event_append_only не пересоздаётся:
    # CREATE OR REPLACE меняет тело функции под существующим триггером.
    op.execute(
        """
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
    )
    op.execute(
        "comment on function public.history_event_is_append_only() is"
        " 'Ревизия 0013: из защищённого набора исключён group_id —"
        " тред-принадлежность есть derived-метаданные (JWZ пересчитывается при"
        " позднем прибытии моста), наблюдённый факт письма не меняется."
        " Разрешены ровно две колонки: undone_by_action_id и group_id.'"
    )

    # -------------------------------------------------- SECURITY DEFINER трио
    #
    # Pitfall 6 исследования: RLS-политика app.outbox — per-tenant по GUC,
    # а релей и ingest — КРОСС-тенантные процессы: релей публикует очередь всех
    # тенантов, ingest опрашивает ящики всех тенантов. Ролью приложения без
    # tenant-GUC оба видят ноль строк, а «релей работает, published_at пуст» —
    # ровно тот тихий отказ, который исследование называет симптомом. Обход
    # объявлен письменно: три функции по образцу app.begin_action (definer +
    # set search_path + revoke/grant пара), каждая внесена в контракт
    # SECURITY_DEFINER_FUNCTIONS в той же правке.
    #
    # Pitfall 10 (outbox-строки копятся с фазы 1) решён НЕ здесь и не задним
    # числом: outbox_claim честно возвращает всё незапубликованное, а формы
    # дофазовых событий фильтрует консюмер по subject — переписывать
    # published_at у старых строк значило бы подделать историю очереди.
    op.execute(
        """
        create function app.outbox_claim(p_limit int)
        returns table (id bigint, tenant_id uuid, subject text, payload jsonb,
                       created_at timestamptz)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select o.id, o.tenant_id, o.subject, o.payload, o.created_at
            from app.outbox as o
           where o.published_at is null
           order by o.id
           limit p_limit
        $$
        """
    )
    op.execute("revoke all on function app.outbox_claim(int) from public")
    op.execute(f"grant execute on function app.outbox_claim(int) to {APP_ROLE}")

    # Пометка «опубликовано» — вторая половина цикла claim → publish → mark.
    # Идемпотентна (and published_at is null): краш между publish и mark даёт
    # повторную публикацию, которую гасит JetStream-дедуп по Nats-Msg-Id.
    op.execute(
        """
        create function app.outbox_mark_published(p_ids bigint[])
        returns void
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          update app.outbox
             set published_at = now()
           where id = any(p_ids) and published_at is null
        $$
        """
    )
    op.execute("revoke all on function app.outbox_mark_published(bigint[]) from public")
    op.execute(f"grant execute on function app.outbox_mark_published(bigint[]) to {APP_ROLE}")

    # Ingest — такой же кросс-тенантный процесс, как релей, и та же дисциплина
    # письменного обхода: воркер опрашивает включённые ящики ВСЕХ тенантов,
    # а per-tenant GUC он ставит уже на записи конкретного письма.
    op.execute(
        """
        create function app.mailbox_list()
        returns table (id uuid, tenant_id uuid, imap_host text, imap_port int,
                       imap_security text, smtp_host text, smtp_port int,
                       address text, username text, password_file text,
                       folders text[])
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select m.id, m.tenant_id, m.imap_host, m.imap_port, m.imap_security,
                 m.smtp_host, m.smtp_port, m.address, m.username,
                 m.password_file, m.folders
            from app.mailbox as m
           where m.enabled
           order by m.tenant_id, m.id
        $$
        """
    )
    op.execute("revoke all on function app.mailbox_list() from public")
    op.execute(f"grant execute on function app.mailbox_list() to {APP_ROLE}")

    # ------------------------------------------------------------- capability
    #
    # Backfill для тенантов, существующих ДО этой ревизии: новые тенанты берут
    # права из DEFAULT_ROLES (defaults.py), а существующим их не выдал бы никто.
    # Выдаётся каждой роли: право наследуется вверх по строгой вложенности
    # (manager ⊂ head ⊂ admin), и раздача по всем ролям — то же множество.
    for cap in NEW_CAPABILITIES:
        op.execute(
            "insert into app.role_capability (tenant_id, role_id, capability)"
            f" select tenant_id, id, '{cap}' from app.role"
            " on conflict do nothing"
        )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов. ``pg_trgm`` НЕ дропается: расширение кластера — не
    собственность ревизии, и другой его потребитель не должен пострадать от
    нашего отката.
    """
    caps = ", ".join(f"'{cap}'" for cap in NEW_CAPABILITIES)
    op.execute(f"delete from app.role_capability where capability in ({caps})")

    op.execute("drop function app.mailbox_list()")
    op.execute("drop function app.outbox_mark_published(bigint[])")
    op.execute("drop function app.outbox_claim(int)")

    # Восстановление функции в редакции 0003: group_id возвращается в оба
    # защищённых перечня, комментарий этой ревизии снимается.
    op.execute(
        """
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
                   new.group_id, new.created_at)
               is distinct from
               row(old.id, old.tenant_id, old.client_id, old.occurred_at, old.source_kind,
                   old.source_id, old.action_id, old.actor_kind, old.actor_id,
                   old.record_class, old.title, old.body, old.tool, old.payload,
                   old.group_id, old.created_at)
            then
              raise exception
                'public.history_event append-only: изменять можно только undone_by_action_id'
                using errcode = 'restrict_violation';
            end if;
          end if;

          return new;
        end $$
        """
    )
    op.execute("comment on function public.history_event_is_append_only() is null")

    op.execute(f"revoke select, insert, update on app.triage_item from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.triage_item")
    op.execute("alter table app.triage_item no force row level security")
    op.execute("alter table app.triage_item disable row level security")
    op.execute("drop index app.triage_item_open_uq")
    op.execute("drop table app.triage_item")

    op.execute(f"revoke select, insert, update on app.mail_message from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.mail_message")
    op.execute("alter table app.mail_message no force row level security")
    op.execute("alter table app.mail_message disable row level security")
    op.execute("drop index app.mail_message_tenant_group_ix")
    op.execute("drop index app.mail_message_tenant_id_uq")
    op.execute("drop index app.mail_message_tenant_external_key_uq")
    op.execute("drop table app.mail_message")

    op.execute("drop index public.interaction_tenant_id_uq")

    op.execute(f"revoke select, insert on app.noise_rule from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.noise_rule")
    op.execute("alter table app.noise_rule no force row level security")
    op.execute("alter table app.noise_rule disable row level security")
    op.execute("drop index app.noise_rule_tenant_id_uq")
    op.execute("drop table app.noise_rule")

    op.execute(f"revoke select, insert, update on app.mail_cursor from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.mail_cursor")
    op.execute("alter table app.mail_cursor no force row level security")
    op.execute("alter table app.mail_cursor disable row level security")
    op.execute("drop table app.mail_cursor")

    op.execute(f"revoke select on app.mailbox from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.mailbox")
    op.execute("alter table app.mailbox no force row level security")
    op.execute("alter table app.mailbox disable row level security")
    op.execute("drop index app.mailbox_tenant_address_uq")
    op.execute("drop index app.mailbox_tenant_id_uq")
    op.execute("drop table app.mailbox")

    op.execute("drop index public.client_short_name_trgm_ix")
    op.execute("drop index public.client_legal_name_trgm_ix")
    op.execute("drop index public.identity_value_trgm_ix")
    # create extension if not exists pg_trgm остаётся применённым: см. докстроку.
