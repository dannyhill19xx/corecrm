"""messenger: провенанс реплики канала и конфиг канала тенанта

Revision ID: 0026_messenger
Revises: 0025_digest_capability
Create Date: 2026-09-08

Входящая половина фазы каналов. Обе таблицы ревизии — **калька уже стоящих**
(``app.mail_message`` и ``app.mailbox``, ревизия ``0013``), и отличия названы
поимённо, а не выведены заново читателем.

## Чем провенанс реплики отличается от провенанса письма — три отличия

* **``direction`` есть СРАЗУ и он ``not null``.** У письма направление
  выводится из папки (``INBOX`` против ``Sent``), у сообщения оно приезжает в
  самом апдейте платформы. Выводить его здесь неоткуда и незачем.
* **``folder``, ``uid``, ``uidvalidity`` не нужны вовсе.** У канала нет ни
  папок, ни UID-пространства; курсор канала — ``offset`` платформы, и живёт он
  не в схеме (план ``07-11``). Колонка «на всякий случай» в бессрочной таблице
  стоит дороже, чем кажется, и снимается потом только новой ревизией.
* **``body_offset`` добавлен, и у письма его нет.** Письмо ЕСТЬ единица
  истории; сессия мессенджера РАСТЁТ — реплики дописываются в одно тело
  ``public.interaction.body``. ``body_offset`` — смещение начала реплики в этом
  теле, то есть КООРДИНАТА цитаты (CHAN-13, ``07-UI-SPEC`` P7-07).

**Почему координата хранится, а не считается при чтении.** Искать реплику по
тексту нельзя: в диалоге «Да» и «Хорошо» повторяются десятками, и подсветка по
совпадению подсветила бы первое из них. Считать смещение при чтении означало бы
второй разбор склеенного тела на КАЖДОЙ странице ленты. И главное: колонка
закладывается сейчас потому, что **ретрофит её невозможен** — у уже склеенных
тел координат больше нет. Ровно этим был невозможен ретрофит
``public.content_span.char_from`` в фазе 1.

## ``raw jsonb not null`` — апдейт целиком, и потолок на тело ставит НЕ схема

``raw`` — байты из-за границы доверия и одновременно единственный способ
разобрать инцидент, не обращаясь к платформе (у платформы этих байт уже нет:
Telegram отдаёт апдейт один раз). Потолок на длину ``body_text`` ставит слой
``app`` (``MAX_BODY_CHARS``, план ``07-07``), а **не** ``CHECK``: число,
записанное в схему, невозможно изменить без новой ревизии, а ревизия,
применённая на контуре заказчика, не переписывается (T-07-01-04).

## Почему конфиг канала — ТАБЛИЦА, а не переменная окружения

Продукт мультитенантный: один контур несёт несколько заказчиков, и «канал
включён» — свойство ТЕНАНТА, а не процесса. Переменная окружения включила бы
канал сразу всем или никому. Прецедент прямой и того же класса —
``app.mailbox``: ящик почты тоже конфиг тенанта в базе, а не в окружении.

## Почему ``last_seen_at`` здесь, а не в реестре каналов

Это **наблюдение** («канал в последний раз отвечал тогда-то»), а реестр
каналов (план ``07-03``) — **декларация**. Наблюдение живёт в данных,
декларация — в коде. Экран 26 показывает именно наблюдение (``07-UI-SPEC``
§ Экран 26), и писатель у отметки ровно один — процесс, который ходит в
платформу (план ``07-11``): наблюдать может только тот, кто наблюдал.

## Значение секрета в схеме отсутствует ПО ПОСТРОЕНИЮ

У ``app.messenger_channel`` есть только ``token_file`` — путь к файлу-секрету
в контуре. **Колонки со значением токена нет и не будет**: строка конфига
читается прикладной ролью, и значение секрета в ней означало бы, что каждая
такая дорога — дорога к секрету (T-07-01-02). Решение и формулировка —
``app.mailbox.password_file`` (``0013_mail.py``) дословно, включая то, что
свойство проверяется ЗАПРОСОМ к ``information_schema.columns``, а не этой
докстрокой: докстрока описывает намерение автора, каталог — состояние базы, и
расходятся они молча.

## ``forbidden_by_law`` — конфиг ТЕНАНТА, а не вывод кода

41-ФЗ адресует КЛАСС организаций (госорганы, финансовые организации, субъекты
НПС), и продукт не имеет права угадывать класс заказчика по его данным.
Умолчание — ``false``, и это записано с доводом: объём закона сверен по трём
согласующимся вторичным источникам и НЕ сверен против ``pravo.gov.ru``
(Assumption A2 исследования). При умолчании ``false`` ошибочно широкая
заглушка не блокирует никого автоматически; при умолчании ``true`` она
заблокировала бы канал у всех и молча.

## ``enabled = false`` — единственная причина заглушки, живущая в ДАННЫХ

Она же единственная, которая «чинится администратором» (ключ
``not_configured``). Остальные четыре причины — ``no_public_endpoint``,
``blocked_in_region``, ``policy_uncertain``, ``forbidden_by_law`` как свойство
самого канала — суть свойства канала или сети, а не конфигурации тенанта, и их
дом реестр каналов плана ``07-03``. Умолчание ``false`` у ``enabled`` тоже
несущее: канал, включённый одним лишь появлением строки, включался бы раньше,
чем администратор положит секрет.

## Строк для существующих тенантов ревизия НЕ создаёт — и это решение

Отсутствие строки означает ``not_configured``, то есть ровно то же умолчание,
которое даёт пустая таблица. Записано явно, чтобы следующий читатель не завёл
backfill из симметрии с ревизиями прав ``0019``–``0025``: там он ОБЯЗАТЕЛЕН
(право, не выданное существующему тенанту, не появится у него никогда), здесь
ВРЕДЕН (строка, не созданная тенанту, значит ровно то же, что строка с
``enabled = false``, и вдобавок тянет вопрос «а с каким ``token_file``»).

Писателя таблице заводит план ``07-18`` — глагол ``corecrm channel set`` и
строка сида. До него таблица пуста, и это состояние названо, а не случайно.

## Гранты: провенанс без ``delete``, конфиг — с КОЛОНОЧНЫМ ``update``

**``delete`` на ``app.messenger_message`` прикладной роли НЕ выдан** —
``app.mail_message`` (``0013``) дословно: провенанс не удаляют. Отличие от
плана названо честно: план предписывал ``select, insert, update, delete``, но
триггера аудита на таблице нет (см. ``NOT_AUDITED`` в
``tests/boundary/test_db_guards.py``), а значит удалённая строка не оставила бы
даже before-образа — то есть право удаления было бы правом стирать входящее без
следа. ``update`` выдан и нужен: им проставляется ``interaction_id`` и меняется
``classification`` (решение триажа).

**У ``app.messenger_channel`` прикладная роль читает всю строку и пишет ОДНУ
колонку** — ``update (last_seen_at)``. Это ровно граница «наблюдение пишет
процесс, декларацию пишет владелец»: включение канала, путь к секрету и запрет
по праву кладёт администратор контура ролью-владельцем (план ``07-18``), а
процесс канала имеет право отметить только то, что наблюдал. Колоночный грант
здесь не украшение: строчный ``update`` дал бы процессу право включить себе
канал и подменить путь к секрету, и заметить это по флагам RLS было бы нельзя —
политика тенанта такую правку пропускает, тенант-то свой.

## Чего ревизия НЕ делает

* **Не открывает ни одной SECURITY DEFINER-двери.** Словари
  ``SECURITY_DEFINER_FUNCTIONS`` и ``NOT_SECURITY_DEFINER``
  (``tests/boundary/test_db_guards.py``) остаются согласованными без правки.
* **Не трогает ``public.interaction``** — колонки сессии там уже есть с
  ревизии ``0003`` (``channel``, ``direction``, ``external_id``, ``body``), и
  частичная уникальность ``(tenant_id, channel, external_id)`` тоже.
* **Не заводит capability и не выдаёт прав.** Право ``messenger:send`` —
  исходящая половина, ревизия ``0027`` (план ``07-06``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0026_messenger"
down_revision: str | None = "0025_digest_capability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0025. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Каналы фазы. Кортеж, а не два литерала по месту: обе таблицы обязаны
#: говорить об ОДНОМ множестве, и разошедшиеся копии перечня дали бы канал,
#: который можно настроить и нельзя записать.
CHANNELS = ("telegram", "whatsapp")


def _channel_check(column: str = "channel") -> str:
    """Текст CHECK'а закрытого перечня каналов."""
    values = ", ".join(f"'{name}'" for name in CHANNELS)
    return f"check ({column} in ({values}))"


def _rls(table: str, *, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001-0025.

    Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    индексы → ``enable`` → ``force`` → политика → гранты.

    ``force`` обязателен, и его роль ровно одна: он закрывает ВЛАДЕЛЬЦА.
    Прикладной роли он не адресован вовсе — она не владелец таблиц, и это
    измерено (``06-04``: снятие ``force`` не роняет узел изоляции тенанта,
    потому что узел работает под ролью приложения). Держать его всё равно
    обязательно: без него весь аудит перестаёт быть достоверным в тот момент,
    когда кто-нибудь подключится владельцем.

    ``with check`` выписан явно, хотя при его отсутствии Postgres переиспользует
    ``using`` (замер ``06-04``). Причина не в поведении сегодня, а в том, что
    политика без ``with check`` не говорит о вставке НИЧЕГО: следующая правка,
    сузившая ``using`` до чтения, молча открыла бы запись.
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


def _drop_rls(table: str) -> None:
    """Снять политику и оба флага — в обратном порядке к :func:`_rls`."""
    op.execute(f"drop policy tenant_isolation on {table}")
    op.execute(f"alter table {table} no force row level security")
    op.execute(f"alter table {table} disable row level security")


def upgrade() -> None:
    # -------------------------------------------------------- messenger_message
    #
    # Провенанс КАЖДОЙ реплики, включая шум (критерий 5 фазы 3, повторённый
    # здесь): шумовая реплика сохраняется — её можно переклассифицировать, — но
    # не создаёт interaction и не попадает в историю клиента. Поэтому
    # interaction_id nullable, а classification — CHECK-перечень.
    op.execute(
        f"""
        create table app.messenger_message (
          id             uuid        not null primary key,
          tenant_id      uuid        not null references app.tenant(id),
          channel        text        not null {_channel_check()},
          external_key   text        not null,
          chat_key       text        not null,
          direction      text        not null check (direction in ('in','out')),
          sender_key     text,
          sender_display text,
          body_text      text        not null,
          body_offset    int         not null,
          raw            jsonb       not null,
          occurred_at    timestamptz not null,
          classification text        not null
                         check (classification in ('history','triage','noise')),
          interaction_id uuid,
          created_at     timestamptz not null default now(),
          constraint messenger_message_interaction_same_tenant_fk
            foreign key (tenant_id, interaction_id) references public.interaction (tenant_id, id)
        )
        """
    )
    # Утверждение о СПОСОБЕ живёт в схеме, а не в закрытом плане: следующий
    # автор запроса читает каталог, а не наши планы (прецедент —
    # comment on column public.client.brief, ревизия 0021).
    op.execute(
        """
        comment on column app.messenger_message.body_offset is
          'CHAN-13/P7-07: смещение начала реплики в public.interaction.body '
          'сессии. Хранится, а не вычисляется при чтении — подсветка цитаты '
          'находит реплику координатой; искать по тексту нельзя, в диалоге '
          '«Да» и «Хорошо» повторяются десятками'
        """
    )
    # CHAN-02 ОГРАНИЧЕНИЕМ, а не проверкой в коде: платформа перевыдаёт апдейт
    # при любом обрыве long polling, и «воркер сначала посмотрит» — это гонка.
    # channel в ключе несущий: ключи платформ живут в разных пространствах имён
    # (tg — chat_id:message_id, wa — wamid), и без него совпадение строк молча
    # теряло бы сообщение второй платформы.
    op.execute(
        "create unique index messenger_message_tenant_external_uq"
        " on app.messenger_message (tenant_id, channel, external_key)"
    )
    # Число реплик сессии в ленте И последняя реплика для превью (план 07-10) —
    # два запроса, один индекс. Без него оба становятся сканом бессрочной
    # таблицы.
    op.execute(
        "create index messenger_message_tenant_interaction_ix"
        " on app.messenger_message (tenant_id, interaction_id)"
    )
    # Поиск ОТКРЫТОЙ сессии чата (план 07-07): order by occurred_at desc limit 1.
    # desc — часть предмета: по возрастающему индексу тот же вопрос становится
    # проходом по всей переписке чата.
    op.execute(
        "create index messenger_message_tenant_chat_ix"
        " on app.messenger_message (tenant_id, channel, chat_key, occurred_at desc)"
    )
    _rls("app.messenger_message")
    # update нужен привязке к сессии (interaction_id) и переклассификации
    # (noise <-> triage <-> history). delete НЕ выдан: провенанс не удаляют —
    # app.mail_message дословно. Расхождение с планом названо в докстроке.
    op.execute(f"grant select, insert, update on app.messenger_message to {APP_ROLE}")

    # -------------------------------------------------------- messenger_channel
    #
    # Конфиг канала ТЕНАНТА (а не процесса) — прецедент app.mailbox. Ключ —
    # пара: у тенанта не бывает двух конфигураций одного канала, и первичный
    # ключ говорит это ограничением, а не соглашением. Строк существующим
    # тенантам ревизия не создаёт: отсутствие строки И ЕСТЬ not_configured.
    op.execute(
        f"""
        create table app.messenger_channel (
          tenant_id        uuid        not null references app.tenant(id),
          channel          text        not null {_channel_check()},
          enabled          boolean     not null default false,
          token_file       text,
          forbidden_by_law boolean     not null default false,
          last_seen_at     timestamptz,
          created_at       timestamptz not null default now(),
          primary key (tenant_id, channel)
        )
        """
    )
    op.execute(
        """
        comment on column app.messenger_channel.token_file is
          'Путь к файлу-секрету в контуре, НЕ значение токена. Колонки со '
          'значением секрета нет и не будет: строку конфига читает прикладная '
          'роль, и значение в ней сделало бы эту дорогу дорогой к секрету '
          '(прецедент app.mailbox.password_file, ревизия 0013)'
        """
    )
    op.execute(
        """
        comment on column app.messenger_channel.forbidden_by_law is
          'Конфиг ТЕНАНТА, а не вывод кода: 41-ФЗ адресует КЛАСС организаций, '
          'и продукт не имеет права угадывать класс заказчика. Умолчание false '
          '— ошибочно широкая заглушка не блокирует никого автоматически'
        """
    )
    _rls("app.messenger_channel")
    # Читает роль всю строку (состояние канала показывает Экран 26), пишет —
    # ОДНУ колонку: last_seen_at есть наблюдение, и наблюдать его может только
    # процесс, который ходил в платформу (план 07-11). Включение канала, путь к
    # секрету и запрет по праву кладёт владелец (план 07-18) — строчный update
    # дал бы процессу право включить себе канал и подменить путь к секрету.
    op.execute(f"grant select on app.messenger_channel to {APP_ROLE}")
    op.execute(f"grant update (last_seen_at) on app.messenger_channel to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.
    """
    op.execute(f"revoke update (last_seen_at) on app.messenger_channel from {APP_ROLE}")
    op.execute(f"revoke select on app.messenger_channel from {APP_ROLE}")
    _drop_rls("app.messenger_channel")
    op.execute("drop table app.messenger_channel")

    op.execute(f"revoke select, insert, update on app.messenger_message from {APP_ROLE}")
    _drop_rls("app.messenger_message")
    op.execute("drop index app.messenger_message_tenant_chat_ix")
    op.execute("drop index app.messenger_message_tenant_interaction_ix")
    op.execute("drop index app.messenger_message_tenant_external_uq")
    op.execute("drop table app.messenger_message")
