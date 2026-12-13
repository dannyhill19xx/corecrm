"""domain shape: клиент, лица, идентификаторы, переписка, заметки, лента, спаны, индекс

Revision ID: 0003_domain_shape
Revises: 0002_access
Create Date: 2026-08-08

Эта ревизия объявляет **форму данных, ретрофит которой означает переписать
домен**. Большинство её колонок в фазе 1 пустует: `content_span` заработает в
фазе 2, `identity` — в фазе 3, `history_event.tool` и `group_id` — в фазе 6.
Они объявляются сейчас не «на всякий случай», а потому что цена объявления
пустой колонки сегодня и цена миграции таблицы, на которую уже ссылаются
выданные ответы и бессрочный аудит, различаются на два порядка.

Что здесь неочевидно и стоило отдельного решения:

* **Каждый внешний ключ композитный `(tenant_id, …)`.** Однокол`оночная ссылка
  `references public.client(id)` пропустила бы строку тенанта B, ссылающуюся на
  строку тенанта A. RLS от этого не защищает: она фильтрует строки при выборке,
  а ссылочная целостность проверяется системой **от имени владельца**, для
  которого политики не действуют. Урок ревизии `0002`, где той же ошибкой можно
  было назначить пользователю роль чужого контура.

* **`public.history_event` — физическая таблица, а не UNION-представление.**
  Решение владельца 2026-08-07, отменяющее рекомендацию
  `01-RESEARCH.md § Open Questions 7`. В ленту пишет каждый источник: заметки
  человека — уже в фазе 1 (план 01-11), каналы — в фазах 3 и 7–9, ходы агента —
  в фазе 6. Переезд из представления в таблицу означал бы миграцию всей ленты,
  то есть ровно того объекта, который по D-15 хранится бессрочно.

* **У `content_span` НЕТ уникальности по `(source_id, ord)`.** Это не пропуск,
  а требование: новая версия чанкера добавляет строки **рядом** со старыми, а не
  заменяет их. С уникальностью пересборка индекса ломала бы все ранее выданные
  ссылки на фрагменты — то есть Core Value продукта («ответ со ссылками на
  источники») переставал бы работать задним числом.

* **`audience` входит в первичный ключ `app.index_state`.** D-20: контекст
  агента и контекст пользовательского вопроса — два разных вызова с разным
  scope, а не два фильтра поверх одного пути. Ключ, в котором `audience` есть
  физически, не даёт переиспользовать агентский store для вопроса пользователя.

* **Триггеров аудита эта ревизия не ставит.** Они приходят с `0004` (план
  01-08). Три таблицы (`client`, `contact`, `note`) стоят в `NOT_AUDITED`
  **временно** и обязаны быть оттуда убраны планом 01-08; пять — постоянно, и у
  каждой своя причина. См. `tests/boundary/test_db_guards.py`.

* **Гранты неоднородны и кодируют смысл.** У `history_event` нет `delete` —
  лента append-only по конструкции. У `content_span` нет `update` — новая версия
  чанкера добавляет строки. У `app.index_state` нет `delete` — состояние индекса
  не удаляют, ему поднимают `epoch`.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_domain_shape"
down_revision: str | None = "0002_access"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001 и 0002. Одна строка на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Класс записи (CLIENT-04). Присутствует на четырёх таблицах: вывод агента не
#: должен читаться как наблюдённый факт ни в ленте, ни в спане, из которого
#: собирается ответ.
RECORD_CLASS_CHECK = "check (record_class in ('observed','derived'))"

#: Сентинел «скоуп всего тенанта» для ``app.index_state.scope_id``.
#:
#: Исследование рисует ``scope_id uuid`` nullable и одновременно кладёт его в
#: первичный ключ — это невозможно: колонки первичного ключа NOT NULL по
#: определению. Замена на уникальный индекс была бы хуже: NULL'ы в уникальном
#: индексе по умолчанию различны, и две строки «весь тенант» прошли бы молча.
#: Поэтому «тенант целиком» кодируется нулевым UUID, а CHECK не даёт ни
#: перепутать его с настоящим person_id, ни забыть проставить.
NIL_UUID = "'00000000-0000-0000-0000-000000000000'::uuid"


def _rls(table: str, *, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001 и 0002.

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
    # ----------------------------------------------------------------- client
    #
    # `short_name` — ХРАНИМОЕ поле, а не CSS-обрезка. «Общество с ограниченной
    # ответственностью „Производственное объединение Северный Стандарт"»,
    # обрезанное многоточием на 24 символах, не идентифицирует клиента; UI-SPEC
    # § 0.2 прямо называет обрезку юрлица приёмом, который «умирает на деловых
    # данных». Короткое имя задаёт человек, а не CSS.
    #
    # `extensions` объявлен уже здесь, хотя определения кастомных полей приезжают
    # планом 01-13: форма ответа карточки не должна меняться между волнами.
    op.execute(
        """
        create table public.client (
          id                  uuid        not null primary key,
          tenant_id           uuid        not null references app.tenant(id),
          legal_name          text        not null,
          short_name          text        not null,
          inn                 text,
          kpp                 text,
          ogrn                text,
          legal_address       text,
          responsible_user_id uuid        not null,
          extensions          jsonb       not null default '{}'::jsonb,
          last_activity_at    timestamptz,
          created_at          timestamptz not null default now(),
          updated_at          timestamptz not null default now(),
          constraint client_responsible_same_tenant_fk
            foreign key (tenant_id, responsible_user_id)
            references app.app_user (tenant_id, id)
        )
        """
    )
    # Цель композитных ссылок из contact / interaction / note / history_event.
    # Формально избыточен относительно первичного ключа, по существу — нет: без
    # него ссылка не может быть ограничена тенантом.
    op.execute("create unique index client_tenant_id_uq on public.client (tenant_id, id)")
    # Уникальность ИНН per-tenant, а не глобальная (та же причина, что у почты в
    # 0001). Наружу нарушение этого индекса выходит нейтральным текстом
    # «Проверьте ИНН — значение не подходит» — иначе, подставляя ИНН, можно
    # перечислить всю базу, не видя ни одной записи (Pitfall 6, UI-SPEC § Экран 8
    # правило 8).
    op.execute(
        "create unique index client_tenant_inn_uq on public.client (tenant_id, inn)"
        " where inn is not null"
    )
    # `jsonb_path_ops` вместо дефолтного `jsonb_ops`: индекс вдвое меньше и
    # быстрее на запросах вида «поле = значение», а операторы существования
    # ключа кастомным полям не нужны.
    op.execute(
        "create index client_extensions_gin on public.client using gin (extensions jsonb_path_ops)"
    )
    # Два индекса под keyset-пагинацию списка: с фильтром по ответственному и
    # без него. `nulls last` в объявлении обязателен — иначе индекс не совпадает
    # с порядком запроса (`order by last_activity_at desc nulls last`), потому
    # что умолчание для DESC — NULLS FIRST, и планировщик его не возьмёт.
    op.execute(
        "create index client_tenant_activity_idx on public.client"
        " (tenant_id, last_activity_at desc nulls last, id desc)"
    )
    op.execute(
        "create index client_tenant_responsible_activity_idx on public.client"
        " (tenant_id, responsible_user_id, last_activity_at desc nulls last, id desc)"
    )
    _rls("public.client")
    op.execute(f"grant select, insert, update, delete on public.client to {APP_ROLE}")

    # ---------------------------------------------------------------- contact
    #
    # D-06: клиент — компания, у неё контактные лица с ролями. Взаимодействие
    # цепляется к лицу через identity, а не напрямую к компании.
    op.execute(
        """
        create table public.contact (
          id         uuid        not null primary key,
          tenant_id  uuid        not null references app.tenant(id),
          client_id  uuid        not null,
          full_name  text        not null,
          role_title text,
          extensions jsonb       not null default '{}'::jsonb,
          created_at timestamptz not null default now(),
          constraint contact_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id)
        )
        """
    )
    op.execute("create unique index contact_tenant_id_uq on public.contact (tenant_id, id)")
    op.execute(
        "create index contact_tenant_client_idx on public.contact (tenant_id, client_id, full_name)"
    )
    _rls("public.contact")
    op.execute(f"grant select, insert, update, delete on public.contact to {APP_ROLE}")

    # --------------------------------------------------------------- identity
    #
    # В фазе 1 таблицу заполняет только сид. Её форма — предусловие CLIENT-06 и
    # всей фазы 3: ретрофит связи `Person ← Identity ← Interaction` дороже, чем
    # объявить таблицу пустой сейчас.
    op.execute(
        """
        create table public.identity (
          id         uuid        not null primary key,
          tenant_id  uuid        not null references app.tenant(id),
          contact_id uuid        not null,
          kind       text        not null check (kind in ('email','phone','account')),
          value      text        not null,
          created_at timestamptz not null default now(),
          constraint identity_contact_same_tenant_fk
            foreign key (tenant_id, contact_id) references public.contact (tenant_id, id)
        )
        """
    )
    # Один идентификатор принадлежит одному лицу в пределах тенанта. Именно это
    # ограничение делает слияние личностей (CLIENT-07/08, фаза 10) обязанным
    # быть явной операцией, а не побочным эффектом ingest'а.
    op.execute(
        "create unique index identity_tenant_kind_value_uq on public.identity"
        " (tenant_id, kind, value)"
    )
    op.execute(
        "create index identity_tenant_contact_idx on public.identity (tenant_id, contact_id)"
    )
    _rls("public.identity")
    op.execute(f"grant select, insert, update, delete on public.identity to {APP_ROLE}")

    # ------------------------------------------------------------ interaction
    #
    # Триггер аудита на эту таблицу НЕ ставится и не будет поставлен: массовый
    # ingest фаз 3+ удвоил бы объём БД before/after-образами переписки, которую
    # никто не правит. Она аудируется своим фактом существования — строка
    # взаимодействия и есть наблюдение.
    op.execute(
        f"""
        create table public.interaction (
          id           uuid        not null primary key,
          tenant_id    uuid        not null references app.tenant(id),
          client_id    uuid,
          contact_id   uuid,
          channel      text        not null,
          direction    text        not null check (direction in ('in','out','internal')),
          occurred_at  timestamptz not null,
          subject      text,
          body         text        not null,
          record_class text        not null {RECORD_CLASS_CHECK},
          external_id  text,
          created_at   timestamptz not null default now(),
          constraint interaction_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint interaction_contact_same_tenant_fk
            foreign key (tenant_id, contact_id) references public.contact (tenant_id, id)
        )
        """
    )
    # Форма идемпотентности канала (CHAN-02) закладывается сейчас: повторная
    # доставка того же письма не должна создавать вторую строку. Частичный
    # индекс — потому что у внутренних записей внешнего идентификатора нет.
    op.execute(
        "create unique index interaction_tenant_channel_external_uq on public.interaction"
        " (tenant_id, channel, external_id) where external_id is not null"
    )
    op.execute(
        "create index interaction_tenant_client_occurred_idx on public.interaction"
        " (tenant_id, client_id, occurred_at desc, id desc)"
    )
    _rls("public.interaction")
    op.execute(f"grant select, insert, update, delete on public.interaction to {APP_ROLE}")

    # ------------------------------------------------------------------- note
    #
    # Значения по умолчанию у `record_class` нет НАМЕРЕННО: класс задаёт бизнес-
    # логика (CLIENT-04/CLIENT-09), и умолчание `observed` означало бы, что
    # заметка, сгенерированная агентом, по умолчанию читается как наблюдение —
    # ровно тот bootstrap poisoning, от которого класс записи и защищает.
    op.execute(
        f"""
        create table public.note (
          id             uuid        not null primary key,
          tenant_id      uuid        not null references app.tenant(id),
          client_id      uuid        not null,
          author_user_id uuid        not null,
          body           text        not null,
          record_class   text        not null {RECORD_CLASS_CHECK},
          occurred_at    timestamptz not null default now(),
          created_at     timestamptz not null default now(),
          constraint note_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint note_author_same_tenant_fk
            foreign key (tenant_id, author_user_id) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "create index note_tenant_client_occurred_idx on public.note"
        " (tenant_id, client_id, occurred_at desc, id desc)"
    )
    _rls("public.note")
    op.execute(f"grant select, insert, update, delete on public.note to {APP_ROLE}")

    # ---------------------------------------------------------- history_event
    #
    # Физическая append-only лента истории. `group_id`, `tool` и источник
    # `agent_run` присутствуют пустыми ради AUDIT-06 фазы 6: несколько действий
    # одного хода агента схлопываются в карточку хода с общей кнопкой «Откатить
    # ход», и группировать их задним числом было бы нечем.
    #
    # `action_id` — bigint, а не uuid: журнал действий нумеруется
    # `bigint generated always as identity`, потому что откат применяет
    # change_log в порядке `id desc`, а конфликт ищется как «всё, что новее».
    # Внешнего ключа на `audit.action_log` здесь нет: таблица приезжает
    # ревизией 0004, и ссылка вперёд сделала бы порядок ревизий обратным.
    op.execute(
        f"""
        create table public.history_event (
          id                  uuid        not null primary key,
          tenant_id           uuid        not null references app.tenant(id),
          client_id           uuid        not null,
          occurred_at         timestamptz not null,
          source_kind         text        not null
                              check (source_kind in ('action','note','interaction','agent_run')),
          source_id           uuid,
          action_id           bigint,
          actor_kind          text        not null
                              check (actor_kind in ('human','agent','system')),
          actor_id            uuid,
          record_class        text        not null {RECORD_CLASS_CHECK},
          title               text        not null,
          body                text,
          tool                text,
          payload             jsonb       not null default '{{}}'::jsonb,
          group_id            uuid,
          undone_by_action_id bigint,
          created_at          timestamptz not null default now(),
          constraint history_event_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id)
        )
        """
    )
    # Лента карточки: единственный запрос, который выполняется на каждом
    # открытии клиента и обязан быть индексным на трёхлетней истории.
    op.execute(
        "create index history_event_tenant_client_idx on public.history_event"
        " (tenant_id, client_id, occurred_at desc, id desc)"
    )
    # Общая лента действий агента (фаза 6).
    op.execute(
        "create index history_event_tenant_occurred_idx on public.history_event"
        " (tenant_id, occurred_at desc, id desc)"
    )
    # Связывание с откатом: «какие записи ленты породило это действие» и
    # «какое действие эту запись отменило».
    op.execute(
        "create index history_event_tenant_action_idx on public.history_event"
        " (tenant_id, action_id) where action_id is not null"
    )

    # Append-only по конструкции, а не по договорённости. BEFORE-триггер
    # запрещает DELETE и правку любой колонки, кроме `undone_by_action_id`:
    # отметка «это откатили» — единственное, что может измениться в уже
    # записанном факте.
    #
    # Функция НЕ security definer: ей не нужны чужие права, она только
    # отказывает. Появление здесь `security definer` уронило бы
    # `test_security_definer_functions_match_contract`, и правильно.
    op.execute(
        """
        create function public.history_event_is_append_only()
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
    # Префикс `aa_` — чтобы запрет срабатывал ДО триггера аудита `zz_audit`,
    # который приедет ревизией 0004 на другие таблицы: порядок триггеров в
    # PostgreSQL алфавитный, и отказ должен случиться раньше побочных эффектов.
    op.execute(
        """
        create trigger aa_history_event_append_only
          before update or delete on public.history_event
          for each row execute function public.history_event_is_append_only()
        """
    )
    _rls("public.history_event")
    # DELETE не выдан: лента — журнал, и стёртая строка журнала есть отсутствие
    # журнала. UPDATE выдан ради `undone_by_action_id` и сужен триггером выше.
    op.execute(f"grant select, insert, update on public.history_event to {APP_ROLE}")

    # ----------------------------------------------------------- content_span
    #
    # Дословно по `01-RESEARCH.md § Code Examples`. Все колонки под все четыре
    # вида источников присутствуют пустыми: символьные границы — письмо и
    # заметка, `page` — документ, `ts_from`/`ts_to` — транскрипт звонка.
    # Добавлять колонку в фазе 9 к таблице, на которую уже ссылаются выданные
    # ответы, дороже, чем объявить её пустой сейчас.
    #
    # `id` вычисляется ТОЛЬКО функцией `corecrm.domain.spans.span_id`
    # (`uuid5(NS, "{source_id}|{ord}|{chunker_version}")`), и это закреплено
    # golden-тестом `tests/unit/test_span_id.py` с зафиксированными векторами.
    #
    # `record_class` здесь с умолчанием `observed` — так в исследовании, и это
    # осознанное отличие от `note`, где умолчания нет. Причина различия: спан
    # наследует класс своего источника, а писатель у него один — индексатор
    # фазы 2. Тем не менее умолчание работает в опасную сторону (derived,
    # записанный молча, прочитается как факт), поэтому фаза 2 обязана ставить
    # значение явно, а не полагаться на default.
    op.execute(
        f"""
        create table public.content_span (
          id              uuid        not null primary key,
          tenant_id       uuid        not null references app.tenant(id),
          source_kind     text        not null,
          source_id       uuid        not null,
          ord             int         not null,
          chunker_version text        not null,
          person_id       uuid,
          record_class    text        not null default 'observed' {RECORD_CLASS_CHECK},
          char_from       int,
          char_to         int,
          page            int,
          ts_from         numeric,
          ts_to           numeric,
          quote           text        not null,
          text            text        not null,
          created_at      timestamptz not null default now()
        )
        """
    )
    # УНИКАЛЬНОСТИ ПО (source_id, ord) НЕТ — и это требование, а не пропуск.
    # Новая версия чанкера добавляет строки РЯДОМ со старыми: без этого все
    # ранее выданные ссылки на фрагменты перестают резолвиться, а «ответ со
    # ссылками на источники» — центральная ценность продукта. Тот, кто однажды
    # захочет «навести порядок» уникальным индексом, обязан прочитать эту строку.
    op.execute(
        "create index content_span_tenant_source_idx on public.content_span"
        " (tenant_id, source_kind, source_id, ord)"
    )
    # `person_id` — будущий domain_id скоупа индекса (D-20). Без него store на
    # (tenant, person) пришлось бы достраивать джойном.
    op.execute(
        "create index content_span_tenant_person_idx on public.content_span"
        " (tenant_id, person_id, record_class)"
    )
    _rls("public.content_span")
    # UPDATE не выдан: спан append-only. Правка текста фрагмента означала бы,
    # что выданная цитата задним числом стала другой.
    op.execute(f"grant select, insert, delete on public.content_span to {APP_ROLE}")

    # ------------------------------------------------------- app.index_state
    #
    # Фаза 1 не строит индексов; она фиксирует ФОРМУ КЛЮЧА, чтобы фаза 2 могла
    # завести два разных вызова, а не два фильтра поверх одного пути (D-20).
    op.execute(
        f"""
        create table app.index_state (
          tenant_id           uuid   not null references app.tenant(id),
          scope_kind          text   not null check (scope_kind in ('tenant','person')),
          scope_id            uuid   not null default {NIL_UUID},
          audience            text   not null default 'agent'
                              check (audience in ('agent','user')),
          epoch               bigint not null default 1,
          watermark_outbox_id bigint,
          chunk_count         int,
          built_at            timestamptz,
          embed_model_version text,
          engine_version      text,
          chunker_version     text,
          primary key (tenant_id, scope_kind, scope_id, audience),
          constraint index_state_scope_id_matches_kind check (
            (scope_kind = 'tenant' and scope_id = {NIL_UUID})
            or (scope_kind = 'person' and scope_id <> {NIL_UUID})
          )
        )
        """
    )
    _rls("app.index_state")
    # DELETE не выдан: состояние индекса не удаляют, ему поднимают `epoch`.
    # Удалённая строка означала бы «индекса никогда не было», а нужно
    # «индекс устарел».
    op.execute(f"grant select, insert, update on app.index_state to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров, ни функций и предложила бы их удалить.
    Без рукописного downgrade `test_downgrade_upgrade_roundtrip` (контракт
    OPS-04) краснеет на первой же ревизии после `0001`.
    """
    op.execute(f"revoke select, insert, update on app.index_state from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.index_state")
    op.execute("alter table app.index_state no force row level security")
    op.execute("alter table app.index_state disable row level security")
    op.execute("drop table app.index_state")

    op.execute(f"revoke select, insert, delete on public.content_span from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.content_span")
    op.execute("alter table public.content_span no force row level security")
    op.execute("alter table public.content_span disable row level security")
    op.execute("drop index public.content_span_tenant_person_idx")
    op.execute("drop index public.content_span_tenant_source_idx")
    op.execute("drop table public.content_span")

    op.execute(f"revoke select, insert, update on public.history_event from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.history_event")
    op.execute("alter table public.history_event no force row level security")
    op.execute("alter table public.history_event disable row level security")
    op.execute("drop trigger aa_history_event_append_only on public.history_event")
    op.execute("drop function public.history_event_is_append_only()")
    op.execute("drop index public.history_event_tenant_action_idx")
    op.execute("drop index public.history_event_tenant_occurred_idx")
    op.execute("drop index public.history_event_tenant_client_idx")
    op.execute("drop table public.history_event")

    op.execute(f"revoke select, insert, update, delete on public.note from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.note")
    op.execute("alter table public.note no force row level security")
    op.execute("alter table public.note disable row level security")
    op.execute("drop index public.note_tenant_client_occurred_idx")
    op.execute("drop table public.note")

    op.execute(f"revoke select, insert, update, delete on public.interaction from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.interaction")
    op.execute("alter table public.interaction no force row level security")
    op.execute("alter table public.interaction disable row level security")
    op.execute("drop index public.interaction_tenant_client_occurred_idx")
    op.execute("drop index public.interaction_tenant_channel_external_uq")
    op.execute("drop table public.interaction")

    op.execute(f"revoke select, insert, update, delete on public.identity from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.identity")
    op.execute("alter table public.identity no force row level security")
    op.execute("alter table public.identity disable row level security")
    op.execute("drop index public.identity_tenant_contact_idx")
    op.execute("drop index public.identity_tenant_kind_value_uq")
    op.execute("drop table public.identity")

    op.execute(f"revoke select, insert, update, delete on public.contact from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.contact")
    op.execute("alter table public.contact no force row level security")
    op.execute("alter table public.contact disable row level security")
    op.execute("drop index public.contact_tenant_client_idx")
    op.execute("drop index public.contact_tenant_id_uq")
    op.execute("drop table public.contact")

    op.execute(f"revoke select, insert, update, delete on public.client from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on public.client")
    op.execute("alter table public.client no force row level security")
    op.execute("alter table public.client disable row level security")
    op.execute("drop index public.client_tenant_responsible_activity_idx")
    op.execute("drop index public.client_tenant_activity_idx")
    op.execute("drop index public.client_extensions_gin")
    op.execute("drop index public.client_tenant_inn_uq")
    op.execute("drop index public.client_tenant_id_uq")
    op.execute("drop table public.client")
