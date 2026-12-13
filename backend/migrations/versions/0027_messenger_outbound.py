"""messenger: очередь исходящих реплик, три двери процесса канала и право messenger:send

Revision ID: 0027_messenger_outbound
Revises: 0026_messenger
Create Date: 2026-09-08

Исходящая половина фазы каналов. Ревизия несёт три разнородные вещи, и каждая
названа своим доводом, а не выведена читателем.

## Почему очередь в Postgres, а не в JetStream

NATS в этом продукте есть **транспорт**, и это записано решением фазы. Очередь
исходящих требует трёх свойств, которых у транспорта нет:

* **сериализации по чату.** Платформа держит лимит не более одного сообщения в
  секунду на чат; JetStream перевыдаёт сообщение, но не знает, что две реплики
  адресованы одному чату, и не умеет придержать вторую;
* **состояния попытки.** «Сколько раз мы уже пробовали» и «когда можно
  следующий раз» — это данные, а не доставка. Живой замер D30 фазы 6
  (``digest.send`` против недоступного SMTP повторился без предела и написал 21
  строку журнала) есть прямое доказательство: **ретрай без предела приезжает
  сам, если его не запретить.** Поэтому ``attempts`` и ``not_before``
  объявляются ВМЕСТЕ с таблицей, а не «когда понадобятся»;
* **одной транзакции с действием.** Команда ``telegram.send`` кладёт строку
  очереди в ТОЙ ЖЕ транзакции, что строку журнала. Публикация в транспорт из
  обработчика дала бы «записали, но не опубликовали» при крахе между commit и
  publish — тот же довод, которым фаза 3 завела transactional outbox.

## Три двери, и все три — по одному доводу: процесс канала КРОСС-тенантный

Форма дословно совпадает с ``app.outbox_claim`` / ``app.outbox_mark_published``
/ ``app.mailbox_list`` (ревизия ``0013``): ``security definer``, фиксированный
``search_path``, ``revoke all from public`` и ``grant execute`` роли
приложения, объявление в ``SECURITY_DEFINER_FUNCTIONS`` с причиной в той же
правке.

**Ходить владельцем отвергнуто** — и это решение координатора, а не удобство:
на модели «приложение намеренно не владелец» стоит достоверность аудита
(владельца ни ``FORCE ROW LEVEL SECURITY``, ни политики не останавливают).
**Третья ревизия под дверь конфига каналов тоже отвергнута:** лишний владелец в
цепочке, а правка уже применённой ``0026`` есть класс «живой контур отстал
навсегда».

## Тело правила забора стоит ЗДЕСЬ ЦЕЛИКОМ

Дверь с пустым телом, уехавшая на контур, осталась бы там навсегда: **ревизия,
применённая однажды, не переписывается.** Поэтому предикат сериализации по
чату, окно лимита и ``for update skip locked`` живут в теле ``outbound_claim``,
а не у вызывающего. Вызывающего пишет план ``07-08``.

**Интервал окна приезжает ТОЛЬКО параметром.** Литерал ``interval '1 second'``
в теле означал бы замороженную копию числа в применённой ревизии: смена лимита
потребовала бы новой ревизии, а проба «изменил константу — поведение забора
изменилось» стала бы неспособна покраснеть, потому что дверь этой константы не
читает. Свойство утверждается разбором ОПРЕДЕЛЕНИЯ функции из каталога
(``tests/integration/test_telegram_send.py``), а не этой докстрокой: докстрока
описывает намерение автора, каталог — состояние базы, и расходятся они молча.

## Правило забора — три условия, и каждое закрывает свой способ нарушить лимит

1. **ни одной строки этого чата в состоянии ``sending``** — иначе перезапуск
   отправителя выдал бы вторую реплику, пока первая ещё в полёте;
2. **не больше одной строки чата в ОДНОМ заборе** — иначе пакет из пяти строк
   одного чата ушёл бы за одну секунду. Условие 1 этого не ловит: в момент
   выборки обе строки ещё ``queued``;
3. **с прошлой успешной отправки в этот чат прошло не меньше окна** — иначе
   лимит соблюдался бы только внутри одного оборота цикла.

Разные чаты при этом идут ПАРАЛЛЕЛЬНО, и это половина правила, а не поблажка:
последовательная очередь превратила бы контур с сотней переписок в ленту на сто
секунд. Обе половины под узлами.

## Гранты: ``select, insert`` — и ни ``update``, ни ``delete``

``delete`` — довод ``app.mail_message``: строка очереди есть след попытки
отправки, и право стереть её без следа было бы правом отправить сообщение и не
оставить об этом ничего.

``update`` — довод ``app.outbox`` (``0013``): пометить строку можно ТОЛЬКО
дверью. Прямой ``update`` дал бы процессу право перевести чужую строку в
``sent``, ничего не отправив, и заметить это по флагам RLS было бы нельзя —
политика тенанта такую правку пропускает, тенант-то свой.

## Право ``messenger:send`` — обеими половинами, и направление обратно ``0025``

``app/defaults.py`` — для свежих тенантов и сида; эта ревизия — для уже
заведённых. Одна половина без другой оставляет дыру ровно с одной стороны
(Pitfall 8, исполнен фазой 6 трижды).

Право едет ролям ЛЮДЕЙ — тем же, у кого уже есть ``email:send``: «ответить из
карточки» и «отправить письмо» есть одна и та же работа с записями. **Роли
``agent`` право НЕ выдаётся**, и это не осторожность, а следствие: поверхности
``agent`` у команды ``telegram.send`` нет вовсе, и право у роли агента
выглядело бы разрешением на то, чего команда ему не предлагает. Фаза про КАНАЛ,
а не про новый рот агента.

## Чего ревизия НЕ делает

* **Не заводит компенсации и не открывает пути к ней.** Отправленное сообщение
  необратимо по существу, как письмо: ``telegram.send`` объявлена
  ``COMPENSATABLE`` без зарегистрированной компенсации, и откат честно отвечает
  ``NOT_REVERSIBLE``.
* **Не трогает ``app.messenger_channel``** — ни колонкой, ни грантом. Ей
  добавлен только ЧИТАТЕЛЬ, и читатель этот — функция, а не право.
* **Не создаёт строк конфига существующим тенантам** (решение ``0026``:
  отсутствие строки И ЕСТЬ ``not_configured``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0027_messenger_outbound"
down_revision: str | None = "0026_messenger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0026. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Каналы фазы — тот же кортеж, что в ревизии ``0026``. Повторён литералом, а не
#: импортирован: миграция обязана применяться к базе, чей код давно уехал
#: вперёд, — правило соблюдают ревизии ``0019``–``0026``.
CHANNELS = ("telegram", "whatsapp")

#: Состояния строки очереди. Закрытый перечень: состояние вне списка означало бы
#: строку, которую не заберёт забор и не закроет пометка, — то есть тихо
#: потерянное сообщение.
STATES = ("queued", "sending", "sent", "failed")

#: Причины терминального отказа. РОВНО ДВЕ, и обе рождены клиентом Bot API
#: (план ``07-02``): ``TelegramRejected`` — платформа ответила отказом по
#: существу, ``TelegramUnreachable`` — до платформы не дошли. Третьей причины
#: здесь быть не может: клиент других не производит.
FAILURES = ("platform_rejected", "channel_unreachable")

#: Право ответа в канал. Владелец имени — ``app/commands/telegram_send.py``;
#: здесь оно повторено литералом по тому же правилу, что и перечень каналов.
MESSENGER_SEND = "messenger:send"

#: Роли, получающие право. Те же, у кого уже есть ``email:send``. ``agent`` в
#: списке НЕТ, и его отсутствие — предмет узла, а не умолчание.
SENDING_ROLE_CODES = ("admin", "head", "manager")


def _in_list(column: str, values: Sequence[str]) -> str:
    """Текст CHECK'а закрытого перечня."""
    listed = ", ".join(f"'{value}'" for value in values)
    return f"check ({column} in ({listed}))"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизия ``0025`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными
    оба порядка первого развёртывания — миграции до сида и сид до миграций.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах.

    Удаление идёт ЧЕРЕЗ соединение с ``app.role``, а не по одной capability:
    удаление «всех строк с таким правом» унесло бы право у чужой роли заодно,
    если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------- outbound_message
    #
    # `action_id` — bigint БЕЗ внешнего ключа, как `resolved_action_id` у
    # `app.triage_item`: журнал переживает запись, которую описывает (D-15), и
    # внешний ключ связал бы их жизненные циклы в обратную сторону.
    #
    # `interaction_id` — композитная ссылка на сессию, форма та же, что у
    # `app.messenger_message`: ответ адресован СЕССИИ, и строка очереди,
    # указывающая на несуществующую сессию, была бы ответом в никуда.
    op.execute(
        f"""
        create table app.outbound_message (
          id             bigserial   primary key,
          tenant_id      uuid        not null references app.tenant(id),
          channel        text        not null {_in_list("channel", CHANNELS)},
          chat_key       text        not null,
          body           text        not null,
          action_id      bigint,
          interaction_id uuid,
          state          text        not null {_in_list("state", STATES)},
          attempts       int         not null default 0,
          not_before     timestamptz not null default now(),
          claimed_at     timestamptz,
          sent_at        timestamptz,
          failure        text        {_in_list("failure", FAILURES)},
          created_at     timestamptz not null default now(),
          constraint outbound_message_interaction_same_tenant_fk
            foreign key (tenant_id, interaction_id) references public.interaction (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        comment on column app.outbound_message.attempts is
          'Заведена ВМЕСТЕ с таблицей, а не «когда понадобится»: замер D30 фазы 6 '
          '(digest.send против недоступного SMTP повторился без предела и написал '
          '21 строку журнала) есть доказательство, что ретрай без предела приезжает '
          'сам, если его не запретить. Счётчик растит дверь забора'
        """
    )
    # Забор: частичный по `queued`. Очередь бессрочна (ушедшие строки остаются
    # следом попытки), а незабранных в ней меньшинство — полный индекс рос бы
    # вместе с историей отправок.
    op.execute(
        "create index outbound_message_claim_ix on app.outbound_message"
        " (state, not_before, id) where state = 'queued'"
    )
    # Сериализация по чату: предикат правила забора спрашивается на КАЖДОМ
    # обороте цикла и по КАЖДОЙ строке-кандидату.
    op.execute(
        "create index outbound_message_chat_ix on app.outbound_message"
        " (tenant_id, channel, chat_key, state)"
    )
    # Чтение по сессии: экран показывает то, что ещё НЕ ушло. Ушедшее живёт в
    # ленте, а не в очереди, поэтому индекс частичный.
    op.execute(
        "create index outbound_message_session_ix on app.outbound_message"
        " (tenant_id, interaction_id) where state <> 'sent'"
    )
    op.execute("alter table app.outbound_message enable row level security")
    op.execute("alter table app.outbound_message force row level security")
    # `with check` выписан явно, хотя при его отсутствии Postgres переиспользует
    # `using` (замер 06-04). Причина не в поведении сегодня, а в том, что
    # политика без `with check` не говорит о вставке НИЧЕГО: следующая правка,
    # сузившая `using` до чтения, молча открыла бы запись.
    op.execute(
        f"""
        create policy tenant_isolation on app.outbound_message
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # Ни update, ни delete: пометка — только дверью, следа попытки не стирают.
    op.execute(f"grant select, insert on app.outbound_message to {APP_ROLE}")
    op.execute(f"grant usage on sequence app.outbound_message_id_seq to {APP_ROLE}")

    # ------------------------------------------------- дверь 1: забор очереди
    #
    # Тело правила стоит ЗДЕСЬ ЦЕЛИКОМ. Ревизия применяется однажды и не
    # переписывается — дверь, уехавшая с пустым телом, осталась бы пустой
    # навсегда, а план-вызывающий (07-08) дописал бы правило У СЕБЯ, то есть в
    # месте, которое RLS не обходит и порядок не гарантирует.
    #
    # Ни одного литерала длительности в теле нет: окно приезжает параметром
    # `p_min_interval`. Число, записанное сюда, замёрзло бы в применённой
    # ревизии, и проба «изменил константу — поведение изменилось» перестала бы
    # быть способной покраснеть.
    op.execute(
        """
        create function app.outbound_claim(p_limit int, p_min_interval interval)
        returns table (id bigint, tenant_id uuid, channel text, chat_key text,
                       body text, interaction_id uuid, attempts int)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          with locked as (
            select o.id, o.tenant_id, o.channel, o.chat_key, o.not_before
              from app.outbound_message as o
             where o.state = 'queued'
               and o.not_before <= now()
               -- (1) в этом чате нет попытки в полёте: перезапуск отправителя
               -- иначе выдал бы вторую реплику поверх первой.
               and not exists (
                     select 1
                       from app.outbound_message as flight
                      where flight.tenant_id = o.tenant_id
                        and flight.channel = o.channel
                        and flight.chat_key = o.chat_key
                        and flight.state = 'sending')
               -- (3) с прошлой успешной отправки в этот чат прошло не меньше
               -- окна. Окно — ПАРАМЕТР вызова, не литерал тела.
               and not exists (
                     select 1
                       from app.outbound_message as done
                      where done.tenant_id = o.tenant_id
                        and done.channel = o.channel
                        and done.chat_key = o.chat_key
                        and done.state = 'sent'
                        and done.sent_at > now() - p_min_interval)
             order by o.not_before, o.id
             limit p_limit
               for update skip locked
          ),
          -- (2) не больше одной строки чата в ОДНОМ заборе: условие (1) этого
          -- не ловит — в момент выборки обе строки ещё queued.
          first_of_each_chat as (
            select ranked.id
              from (select locked.id,
                           row_number() over (
                             partition by locked.tenant_id, locked.channel, locked.chat_key
                             order by locked.not_before, locked.id) as position
                      from locked) as ranked
             where ranked.position = 1
          )
          update app.outbound_message as target
             set state = 'sending',
                 claimed_at = now(),
                 attempts = target.attempts + 1
           where target.id in (select first_of_each_chat.id from first_of_each_chat)
          returning target.id, target.tenant_id, target.channel, target.chat_key,
                    target.body, target.interaction_id, target.attempts
        $$
        """
    )
    op.execute("revoke all on function app.outbound_claim(int, interval) from public")
    op.execute(f"grant execute on function app.outbound_claim(int, interval) to {APP_ROLE}")

    # ------------------------------------------ дверь 2: пометка исхода попытки
    #
    # Вторая половина цикла claim → send → mark. Адресует ТОЛЬКО строку в
    # состоянии `sending`: краш между отправкой и пометкой обязан давать повтор
    # ПОПЫТКИ, а не отмену состоявшегося факта.
    #
    # `p_retry_after` — параметр по тому же доводу, что и окно забора: платформа
    # присылает свой `retry_after` в отказе, и число это принадлежит ответу
    # платформы, а не схеме.
    op.execute(
        """
        create function app.outbound_mark(p_id bigint, p_state text, p_failure text,
                                          p_retry_after interval)
        returns void
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          update app.outbound_message
             set state = p_state,
                 sent_at = case when p_state = 'sent' then now() else sent_at end,
                 failure = case when p_state = 'failed' then p_failure else null end,
                 claimed_at = case when p_state = 'sending' then claimed_at else null end,
                 not_before = case
                                when p_state <> 'queued' then not_before
                                when p_retry_after is null then now()
                                else now() + p_retry_after
                              end
           where id = p_id and state = 'sending'
        $$
        """
    )
    op.execute("revoke all on function app.outbound_mark(bigint, text, text, interval) from public")
    op.execute(
        f"grant execute on function app.outbound_mark(bigint, text, text, interval) to {APP_ROLE}"
    )

    # -------------------------------- дверь 3: кросс-тенантное чтение каналов
    #
    # У `app.messenger_channel` (ревизия 0026) читателя не было ВОВСЕ: политика
    # таблицы per-tenant, а процессы канала — приёмник (07-11) и отправитель
    # (07-08) — кросс-тенантные, как ingest почты. Форма и довод —
    # `app.mailbox_list` дословно, включая фильтр по `enabled`: выключенный
    # канал не опрашивают и в него не пишут.
    #
    # `forbidden_by_law` возвращается ЗНАЧЕНИЕМ, а не фильтруется: запрет по
    # праву есть причина ЗАГЛУШКИ, а заглушку положено показать человеку и
    # записать в лог (app/messenger/stub.py), а не молча пропустить строку.
    # Секрет — только путём `token_file`; значения токена в схеме нет по
    # построению (0026).
    op.execute(
        """
        create function app.messenger_channel_list()
        returns table (tenant_id uuid, channel text, token_file text,
                       forbidden_by_law boolean, last_seen_at timestamptz)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select c.tenant_id, c.channel, c.token_file, c.forbidden_by_law, c.last_seen_at
            from app.messenger_channel as c
           where c.enabled
           order by c.tenant_id, c.channel
        $$
        """
    )
    op.execute("revoke all on function app.messenger_channel_list() from public")
    op.execute(f"grant execute on function app.messenger_channel_list() to {APP_ROLE}")

    # ------------------------------------------------------------- capability
    #
    # Backfill для тенантов, существующих ДО этой ревизии. Роли названы кодами,
    # а не «все»: `agent` право не получает, и его отсутствие — решение, а не
    # умолчание перечисления.
    for code in SENDING_ROLE_CODES:
        _grant(code, MESSENGER_SEND)


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    Право снимается полно и намеренно: ревизия, чей ``downgrade`` оставляет
    право отвечать в канал, объявляет откат существующим и им не является.
    Строки журнала об уже отправленных сообщениях откат НЕ трогает и трогать не
    может: ``app.action_log`` бессрочен и append-only (D-15).
    """
    for code in SENDING_ROLE_CODES:
        _revoke(code, MESSENGER_SEND)

    op.execute("drop function app.messenger_channel_list()")
    op.execute("drop function app.outbound_mark(bigint, text, text, interval)")
    op.execute("drop function app.outbound_claim(int, interval)")

    op.execute(f"revoke usage on sequence app.outbound_message_id_seq from {APP_ROLE}")
    op.execute(f"revoke select, insert on app.outbound_message from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.outbound_message")
    op.execute("alter table app.outbound_message no force row level security")
    op.execute("alter table app.outbound_message disable row level security")
    op.execute("drop index app.outbound_message_session_ix")
    op.execute("drop index app.outbound_message_chat_ix")
    op.execute("drop index app.outbound_message_claim_ix")
    op.execute("drop table app.outbound_message")
