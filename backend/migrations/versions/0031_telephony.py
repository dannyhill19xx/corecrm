"""telephony: звонок, версия его расшифровки, реплики и конфиг канала

Revision ID: 0031_telephony
Revises: 0030_document_fields
Create Date: 2026-09-20

Первая ревизия фазы телефонии. Форма — **калька ``0028_documents``**: та же
изоляция, те же политики с ``using`` И ``with check``, тот же точечный
``grant update``, та же дисциплина ``comment on column`` на каждой неочевидной
величине. Отличия названы поимённо ниже, а не выведены заново читателем.

## Ревизия ОДНА на четыре таблицы, и это решение

``alembic`` по одной ревизии на таблицу дал бы четыре точки отката там, где
откатывать надо целиком: звонок без версии расшифровки — это строка, которую
конвейер не сможет дописать, а версия без реплик — шапка без текста. Границы
между таблицами и есть предмет этой ревизии; разрезав её, мы бы объявили
границами точки отката.

## ЕДИНИЦА ``content_span.ts_from`` / ``ts_to`` — половина блокирующей задачи Б

Колонки существуют ПУСТЫМИ с ревизии ``0003``, и её комментарий называет их
назначение дословно: «``ts_from``/``ts_to`` — транскрипт звонка». **Имя закрыто,
единица — НЕТ.** ``numeric`` без объявленной единицы читается как секунды, и
ошибка в 1000 раз даёт «на 0:00.72» вместо «на 12:04» — **на экране это
исправная подпись**, от которой не краснеет ни одно звено цепочки критерия 3:
число доезжает целиком и выглядит правдоподобно.

Это **единственный момент в жизни продукта, когда единицу можно назначить
бесплатно**: колонки пусты, продуктовых читателей у них нет (проверено grep'ом
при исследовании — ни ``_SPAN_SQL``, ни ``_FACT_SPANS_SQL`` их не читают), и
миграции данных не требуется. Через один план у них появятся и данные, и
читатели, и тогда назначение единицы станет миграцией.

Выбраны СЕКУНДЫ с дробной частью, и довод не вкусовой: источник (``onnx-asr``)
отдаёт секунды (``SegmentResult.start = start / sample_rate``,
``timestamps = window_step(0.01) × subsampling(4) × idx``), сетка таймстемпов
40 мс, а миллисекунды потребовали бы умножения при записи и деления при
чтении — двух мест, где ошибка в 1000 раз и живёт.

Вторая половина задачи — узел на ИЗВЕСТНОМ значении («фрагмент, начинающийся на
12 минуте 4 секунде, даёт ровно „на 12:04"») — принадлежит плану ``09-10``.
Здесь исполняется первая: единица названа в КАТАЛОГЕ, то есть там, где её
прочитает следующий автор запроса, а не в закрытом плане.

## ``app.call.call_id`` — это ключ АТС, а не ссылка на строку

Колонка несёт значение ``CHANNEL(linkedid)``, то есть ``uniqueid`` ПЕРВОГО
канала разговора у конкретной АТС. Ключ идемпотентности — ``(tenant_id,
call_id)``, та же форма, что дважды доказана в дереве: ``(tenant_id,
trigger_event_id)`` фазы 5 и ``document_tenant_content_uq`` плана ``08-03``.

**Почему не ``Channel.id``.** Проверено чтением исходника:
``ast_channel_snapshot_to_json`` (``main/stasis_channels.c:1314``) не сериализует
``linkedid`` вовсе, а ``Channel.id`` в ARI — это ``uniqueid`` ОДНОГО плеча.
Входящий звонок на внутренний номер порождает минимум ДВА канала, и ключ
``(tenant_id, Channel.id)`` создал бы ДВЕ строки истории на один разговор — обе
выглядели бы исправными.

**Уникальность PER-TENANT, а не глобальная.** ``linkedid`` двух АТС двух
заказчиков совпадает запросто (это ``время.счётчик`` их собственных процессов);
глобальный индекс отказал бы второму тенанту вставку, то есть выдал бы факт
существования записи у первого (``T-09-06-03``).

**В дочерних таблицах ссылка называется ``call_uuid``, а не ``call_id``, и это
не описка.** Два разных факта под одним именем — это место, где джойн пишут не
по той колонке: в ``app.call`` ``call_id`` ТЕКСТОВЫЙ и приходит от АТС, а
дочерним таблицам нужен первичный ключ строки. Разные имена делают ошибку
синтаксической.

## ``client_id`` и ``interaction_id`` NULLABLE — форма ``app.messenger_message``

Неопознанный собеседник (номер, не сопоставленный ни одному лицу) обязан
оставить след: звонок с незнакомого номера — ровно то, что человек хочет
увидеть. Но истории клиента он не создаёт и клиента молча не заводит
(``CLIENT-11``), значит обе ссылки пусты. Тот же довод и та же форма, что у
``app.messenger_message.interaction_id`` (ревизия ``0026``).

Внешние ключи составные и per-tenant; при ``NULL`` в ведомой колонке
PostgreSQL (``MATCH SIMPLE``) ключ не проверяет — то есть NULLABLE здесь не
ослабляет рубеж «строка чужого тенанта», её держит ``tenant_id not null``.

## ``duration_ms`` NULLABLE, и ``0`` с ``null`` не сводятся

``0`` читается «0 с» — разговора не было; ``null`` — сегмента меты нет вовсе,
продукт не знает, сколько он шёл. ``not null default 0`` объявил бы каждый
незавершённый звонок несостоявшимся, и потеря была бы невидимой: обе ленты
выглядят одинаково исправными.

## ``transcript_state`` — ОДИН дом семи значений

Закрыт CHECK'ом. Семь, а не три, потому что человек принимает по ним разные
решения: ждать (три РАЗНЫХ «ждать»), искать другой источник, скачать и слушать
самому, или перестать искать вовсе. Набор повторён здесь литералом, потому что
**миграции не импортируют приложение** (ревизия обязана применяться к базе, чей
код давно уехал вперёд) — то же правило соблюдают ревизии ``0019``–``0028``.
Мостом между двумя домами служит узел ``tests/integration/
test_telephony_schema.py``: он сверяет множество значений CHECK'а с
``corecrm.app.telephony.TRANSCRIPT_STATES`` равенством МНОЖЕСТВ.

## Триггер аудита стоит на ``app.call`` и НЕ стоит на трёх остальных

На звонке он обязателен по тому же доводу, что у ``app.document``: без образа
``op = 'I'`` откат команды присоединения записи не имел бы обратного диффа.
Версия расшифровки и её реплики — append-only производное от файла, как
``public.content_span`` и ``app.document_page``; конфиг тенанта — декларация
администратора контура, как ``app.messenger_channel``. Все три внесены в
``NOT_AUDITED`` с письменной причиной: словарь ``tests/boundary/
test_db_guards.py`` правится каждой миграционной ревизией, и эта не исключение.

## Политик видимости (``visibility``) на этих таблицах НЕТ, и это сказано

Их шесть, все в схеме ``public``. ``app.call`` — провенанс, как
``app.mail_message`` и ``app.document``: изоляция тенанта на нём есть, поддерево
подчинения — нет. Видимость звонка решается его ``public.interaction`` и его
строкой ленты, на которых политика стоит. Седьмая политика здесь дала бы ДВА
ответа на вопрос «кому видно».

## Чего ревизия НЕ делает

* **Не трогает** ``public.interaction``: звонок въезжает в историю как
  ``channel = 'call'``, а CHECK'а на канале там нет вовсе (ревизия ``0003``), и
  частичная уникальность ``(tenant_id, channel, external_id)`` уже стоит.
* **Не трогает** ``public.history_event``: ``source_kind`` звонка —
  ``interaction``, одно из четырёх уже разрешённых значений CHECK'а.
* **Не выдаёт ни одного нового права роли**: строку звонка кладёт ПРИЁМНИК
  события, а не команда человека. Право присоединить запись приедет вместе со
  своей командой (план ``09-07``) — правом без производителя эта ревизия
  контур не засоряет.
* **Не заводит подписи канала «Звонок»**: реестр каналов правит вторая задача
  этого плана, вместе с ``copy.ts``, — обе половины одним коммитом.
* **Не открывает ни одной SECURITY DEFINER-двери.**
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0031_telephony"
down_revision: str | None = "0030_document_fields"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0030. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Состояния расшифровки. Второй дом набора — ``corecrm.app.telephony``;
#: миграции приложение не импортируют, и мостом служит узел схемы (см.
#: докстроку ревизии). Порядок жизненный, а не алфавитный.
TRANSCRIPT_STATES = (
    "awaiting_recording",
    "no_recording",
    "queued",
    "transcribing",
    "done",
    "failed",
    "recording_deleted",
)

#: Начальное состояние. Строку создаёт СОБЫТИЕ, аудио присоединяется отдельной
#: командой — значит отсутствие записи есть ЯВНОЕ состояние, а не ``null``.
TRANSCRIPT_STATE_INITIAL = "awaiting_recording"

#: Стороны разговора. Два значения и ровно два: сторона — свойство ДОРОЖКИ
#: раздельной записи, а не догадка о голосе. Третье значение (``unknown``)
#: открыло бы дверь диаризации по смешанному файлу, запрещённой фазой прямым
#: текстом.
CALL_SIDES = ("client", "internal")

#: Направления звонка. Те же три значения допускает ``public.interaction``
#: (ревизия ``0003``), но ``internal`` у звонка производителя не имеет и иметь
#: не будет: внутренние переговоры историей клиента не являются. Названо здесь,
#: а не обнаружено потом пустой выборкой.
CALL_DIRECTIONS = ("in", "out")


def _in_check(column: str, values: Sequence[str]) -> str:
    """Текст CHECK'а закрытого перечня — одна форма на все четыре таблицы."""
    listed = ", ".join(f"'{value}'" for value in values)
    return f"check ({column} in ({listed}))"


def _rls(table: str, *, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001–0030.

    ``force`` обязателен, и его роль ровно одна: он закрывает ВЛАДЕЛЬЦА.
    Прикладной роли он не адресован вовсе — она не владелец таблиц, и это
    измерено (``06-04``: снятие ``force`` не роняет узел изоляции тенанта).
    Держать его всё равно обязательно: без него весь аудит перестаёт быть
    достоверным в тот момент, когда кто-нибудь подключится владельцем.

    ``with check`` выписан явно, хотя при его отсутствии Postgres переиспользует
    ``using`` (замер ``06-04``). Причина не в поведении сегодня, а в том, что
    политика без ``with check`` не говорит о вставке НИЧЕГО — и узел, который
    её удаление «проверяет», не краснеет ничем. Краснеет подмена на
    ``with check (true)``, и узел схемы написан именно в этой форме.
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
    # ------------------------------------------- 0. ЕДИНИЦА временного адреса
    #
    # Стоит ПЕРВОЙ, а не последней: это единственная правка ревизии, которая
    # адресована УЖЕ СУЩЕСТВУЮЩЕЙ таблице, и читатель обязан встретить её до
    # того, как увязнет в четырёх новых.
    op.execute(
        """
        comment on column public.content_span.ts_from is
          'Начало фрагмента звонка в СЕКУНДАХ с дробной частью от начала записи. '
          'НЕ миллисекунды: источник (onnx-asr) отдаёт секунды, сетка таймстемпов '
          '40 мс (window_step 0.01 x subsampling 4), а умножение при записи было бы '
          'местом, где живёт ошибка в 1000 раз — и на экране она выглядит исправной '
          'подписью «на 0:00.72» вместо «на 12:04». Пусто у источников без звука.'
        """
    )
    op.execute(
        """
        comment on column public.content_span.ts_to is
          'Конец фрагмента звонка в СЕКУНДАХ с дробной частью от начала записи. '
          'НЕ миллисекунды — по тому же доводу, что у ts_from, и комментарий стоит '
          'на ОБЕИХ колонках намеренно: длина цитаты есть РАЗНОСТЬ двух чисел, и '
          'единица, названная только у начала, оставляет конец законно двусмысленным. '
          'Пусто у источников без звука.'
        """
    )

    # ---------------------------------------------------------------- 1. звонок
    op.execute(
        f"""
        create table app.call (
          id                   uuid        not null primary key,
          tenant_id            uuid        not null references app.tenant(id),
          client_id            uuid,
          interaction_id       uuid,
          call_id              text        not null,
          direction            text        not null {_in_check("direction", CALL_DIRECTIONS)},
          counterpart          text        not null,
          started_at           timestamptz not null,
          duration_ms          bigint,
          answered             boolean     not null default false,
          transcript_state     text        not null default '{TRANSCRIPT_STATE_INITIAL}'
                               {_in_check("transcript_state", TRANSCRIPT_STATES)},
          notice_at            timestamptz,
          recording_path       text,
          recording_sha256     char(64),
          recording_deleted_at timestamptz,
          created_at           timestamptz not null default now(),
          constraint call_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint call_interaction_same_tenant_fk
            foreign key (tenant_id, interaction_id) references public.interaction (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        comment on column app.call.call_id is
          'Значение CHANNEL(linkedid) — uniqueid ПЕРВОГО канала разговора у АТС '
          'заказчика, он же ключ идемпотентности (tenant_id, call_id). НЕ Channel.id: '
          'ast_channel_snapshot_to_json (main/stasis_channels.c:1314) linkedid не '
          'сериализует вовсе, а Channel.id — это одно ПЛЕЧО, и входящий звонок на '
          'внутренний номер порождает минимум два. Ключ по плечу создал бы две строки '
          'истории на один разговор, и обе выглядели бы исправными. Тихий откат на '
          'Channel.id при отсутствии linkedid запрещён по той же причине'
        """
    )
    op.execute(
        """
        comment on column app.call.counterpart is
          'Вторая сторона разговора — номер, каким его назвала АТС. Not null: он и есть '
          'адрес канала, он же подставляется в замороженный заголовок ленты «Звонок '
          'с {кем}», который становится сегментом «где» у источника ответа ASK. '
          'Заголовок без второй стороны сделал бы ссылку безадресной'
        """
    )
    op.execute(
        """
        comment on column app.call.duration_ms is
          'Длительность разговора. ЗНАЧЕНИЕ 0 И ЗНАЧЕНИЕ null — РАЗНЫЕ: 0 читается '
          '«0 с» и означает, что разговора не было (канал не достиг Up); null означает, '
          'что конец неизвестен, и сегмента длительности в ленте нет ВОВСЕ. Свести их '
          'к одному значению значило бы потерять единственный признак несостоявшегося '
          'звонка, и потеря была бы невидимой — обе ленты выглядят исправными. Поэтому '
          'колонка nullable, а не not null default 0. Считается как «конец минус '
          'creationtime»: отдельного поля duration в модели Channel у ARI нет'
        """
    )
    op.execute(
        """
        comment on column app.call.answered is
          'Состоялся ли разговор. Признак стоит на state канала (достиг ли он Up), а НЕ '
          'на cause события ChannelDestroyed — и это не вкус: у ChannelDestroyed в части '
          'сценариев cause отсутствует вовсе (открытые баги апстрима asterisk#963 и '
          '#1660), то есть правило на одном cause молча перестало бы работать у '
          'заказчика, чья версия АТС попала в эти сценарии. cause_txt едет в лог как '
          'ПРИЧИНА, а не как признак'
        """
    )
    op.execute(
        """
        comment on column app.call.notice_at is
          'Отметка времени уведомления о записи (152-ФЗ, план 09-11). null — ОБЪЯВЛЕННОЕ '
          'состояние «не зафиксировано», а не отсутствие строки: шапка раскрытия '
          'показывает отметку ВСЕГДА, в одном из двух видов, значит пустота обязана '
          'иметь имя. Колонка not null заставила бы приёмник выдумать время уведомления, '
          'которого не было'
        """
    )
    op.execute(
        """
        comment on column app.call.transcript_state is
          'Состояние расшифровки, закрытый перечень из СЕМИ значений. Семь, а не три, '
          'потому что человек принимает по ним разные решения: ждать (awaiting_recording '
          '| queued | transcribing — три РАЗНЫХ «ждать»), искать другой источник '
          '(no_recording | failed), или перестать искать вовсе (recording_deleted). '
          'Второй дом набора — corecrm.app.telephony.TRANSCRIPT_STATES; миграции '
          'приложение не импортируют, и сверяет два дома узел схемы'
        """
    )
    op.execute(
        """
        comment on column app.call.client_id is
          'Клиент, чью историю составляет звонок. NULLABLE намеренно — форма '
          'app.messenger_message.interaction_id: номер, не сопоставленный ни одному '
          'лицу, обязан оставить след (звонок с незнакомого номера — ровно то, что '
          'человек хочет увидеть), но истории клиента не создаёт и клиента молча не '
          'заводит (CLIENT-11)'
        """
    )
    # Ключ «этот разговор уже учтён». Индекс ПОЛНЫЙ, не частичный, потому что
    # call_id объявлен not null, — предикат в conflict-target не нужен, в отличие
    # от public.interaction, где он обязателен («Ловушка 5» фаз 3/7).
    op.execute("create unique index call_tenant_call_id_uq on app.call (tenant_id, call_id)")
    # Под составные внешние ключи дочерних таблиц: PostgreSQL требует
    # уникальности на том, на что ссылается FK. Форма — document_tenant_id_uq.
    op.execute("create unique index call_tenant_id_uq on app.call (tenant_id, id)")
    # Лента клиента спрашивает звонки клиента по времени — это Экран 31, и
    # читатель у запроса появляется в этой же фазе (план 09-13). Индекс «на
    # будущее» здесь не заводится: его нет у app.document по тому же доводу.
    op.execute(
        "create index call_tenant_client_started_ix on app.call"
        " (tenant_id, client_id, started_at desc)"
    )
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.call
          for each row execute function audit.log_change('id')
        """
    )
    _rls("app.call")
    # delete — ради обратного диффа generic-отката (обратное к op = 'I' есть
    # DELETE), а не ради второго пути записи. update КОЛОНОЧНЫЙ: строчный дал бы
    # конвейеру право переписать call_id, то есть подменить ключ идемпотентности
    # у уже положенного звонка — после чего второе плечо создало бы вторую
    # строку истории, и обе выглядели бы исправными.
    #
    # Состав колонок — это перечень того, что у звонка вообще меняется ПОСЛЕ
    # приёма события: состояние расшифровки, итог разговора (приезжает
    # ChannelDestroyed'ом позже StasisStart'а), адрес записи и две отметки.
    # Ключ, направление, вторая сторона и время начала в перечень не входят:
    # они суть тождество строки.
    op.execute(f"grant select, insert, delete on app.call to {APP_ROLE}")
    op.execute(
        "grant update (transcript_state, duration_ms, answered, notice_at,"
        f" recording_path, recording_sha256, recording_deleted_at) on app.call to {APP_ROLE}"
    )

    # ------------------------------------------- 2. версия расшифровки звонка
    #
    # ВЕРСИЯ, а не расшифровка: перепрогон кладёт НОВУЮ строку, а не правит
    # старую. Причина названа контрактом интерфейса и блокирующей задачей А:
    # выданная ссылка на фрагмент обязана продолжать резолвиться после
    # перепрогона, а span_id заморожен на (source_id, ord, chunker_version).
    #
    # on delete cascade — не удобство: откат присоединения записи удаляет строку
    # звонка, и расшифрованные к тому моменту версии обязаны уйти вместе с ней.
    op.execute(
        """
        create table app.call_transcript (
          id               uuid        not null primary key,
          tenant_id        uuid        not null references app.tenant(id),
          call_uuid        uuid        not null,
          model            text        not null,
          model_revision   text        not null,
          quantization     text        not null,
          package_version  text        not null,
          made_at          timestamptz not null default now(),
          redone           boolean     not null default false,
          is_current       boolean     not null default true,
          sides            smallint    not null check (sides in (1, 2)),
          unreliable_count int         not null default 0,
          ord_from         int,
          ord_to           int,
          created_at       timestamptz not null default now(),
          constraint call_transcript_call_same_tenant_fk
            foreign key (tenant_id, call_uuid) references app.call (tenant_id, id)
            on delete cascade
        )
        """
    )
    op.execute(
        """
        comment on column app.call_transcript.call_uuid is
          'Ссылка на app.call.id. Имя отличается от call_id НАМЕРЕННО: в app.call '
          'колонка call_id несёт ТЕКСТОВЫЙ ключ АТС (CHANNEL(linkedid)), и два разных '
          'факта под одним именем — это место, где джойн пишут не по той колонке. '
          'Разные имена делают такую ошибку синтаксической'
        """
    )
    op.execute(
        """
        comment on column app.call_transcript.ord_from is
          'Первый порядковый номер спана public.content_span, записанного ЭТОЙ версией '
          'расшифровки. Заведена СРАЗУ, хотя писать в неё будет план 09-08: диапазон — '
          'единственное, чем корпусный запрос отличит спаны текущей версии от спанов '
          'прежней, не получая grant update на public.content_span (он append-only с '
          'ревизии 0003) и не заводя ему новой колонки. Поле, выглядящее '
          'неиспользуемым, сносят как уборку — довод записан здесь именно поэтому. '
          'null у версии, которая ещё не писала спанов'
        """
    )
    op.execute(
        """
        comment on column app.call_transcript.ord_to is
          'Последний порядковый номер спана public.content_span этой версии — вторая '
          'граница того же диапазона; довод целиком в комментарии ord_from. null у '
          'версии, которая ещё не писала спанов'
        """
    )
    op.execute(
        """
        comment on column app.call_transcript.is_current is
          'Эта версия — та, из которой читается текст звонка сегодня. Признак, а не '
          'вычисление по max(made_at): «текущая» и «последняя по времени» суть разные '
          'утверждения в день, когда перепрогон упал на середине'
        """
    )
    op.execute(
        "create index call_transcript_tenant_call_ix on app.call_transcript"
        " (tenant_id, call_uuid, made_at desc)"
    )
    op.execute(
        "create unique index call_transcript_tenant_id_uq on app.call_transcript (tenant_id, id)"
    )
    _rls("app.call_transcript")
    # Триггера аудита нет — см. докстроку ревизии и NOT_AUDITED.
    # update КОЛОНОЧНЫЙ и ровно на том, что меняется после записи версии:
    # признак текущей (его снимает перепрогон у прежней) и границы диапазона
    # спанов (их узнаёт писатель спанов, идущий следом).
    op.execute(f"grant select, insert, delete on app.call_transcript to {APP_ROLE}")
    op.execute(f"grant update (is_current, ord_from, ord_to) on app.call_transcript to {APP_ROLE}")

    # --------------------------------------------------------------- 3. реплики
    op.execute(
        f"""
        create table app.call_reply (
          id            uuid        not null primary key,
          tenant_id     uuid        not null references app.tenant(id),
          transcript_id uuid        not null,
          side          text        not null {_in_check("side", CALL_SIDES)},
          author        text,
          ts_from       numeric     not null,
          ts_to         numeric     not null,
          char_from     int         not null,
          char_to       int         not null,
          text          text        not null,
          unreliable    boolean     not null default false,
          created_at    timestamptz not null default now(),
          constraint call_reply_transcript_same_tenant_fk
            foreign key (tenant_id, transcript_id) references app.call_transcript (tenant_id, id)
            on delete cascade
        )
        """
    )
    op.execute(
        """
        comment on column app.call_reply.side is
          'Сторона разговора: client либо internal. Значений ровно ДВА, и это свойство '
          'ДОРОЖКИ раздельной записи (MixMonitor r()/t()), а не догадка о голосе. '
          'Третьего значения не бывает по построению; колонка, допускающая unknown, '
          'открыла бы дверь диаризации по смешанному файлу — а интерфейс, показывающий '
          'догадку о говорящем, обещает знание, которого у продукта нет'
        """
    )
    op.execute(
        """
        comment on column app.call_reply.author is
          'Имя стороны, каким его прочитает человек. null допустим ТОЛЬКО у внутренней '
          'стороны, когда внутренний номер не сопоставлен сотруднику, и вырождается на '
          'экране в объявленное слово. У клиентской стороны пустым не бывает: номер '
          'второй стороны известен всегда'
        """
    )
    op.execute(
        """
        comment on column app.call_reply.ts_from is
          'Начало реплики в СЕКУНДАХ с дробной частью от начала записи — ТА ЖЕ единица, '
          'что у public.content_span.ts_from, и второго мнения о том, что такое момент '
          'разговора, в продукте не заводится. НЕ миллисекунды'
        """
    )
    op.execute(
        """
        comment on column app.call_reply.char_from is
          'Смещение начала реплики в склеенном теле расшифровки. Хранится, а не ищется '
          'по тексту: в разговоре «Да» и «Хорошо» повторяются десятками, и подсветка по '
          'совпадению подсветила бы первое из них. Ретрофит невозможен — как у '
          'public.content_span.char_from и app.messenger_message.body_offset'
        """
    )
    op.execute(
        "create index call_reply_tenant_transcript_ix on app.call_reply"
        " (tenant_id, transcript_id, ts_from)"
    )
    _rls("app.call_reply")
    # update не выдан вовсе: реплика append-only. Перепрогон кладёт НОВУЮ
    # версию с новыми репликами, а не правит старые, — иначе выданная цитата
    # задним числом стала бы другой (тот же довод, что у public.content_span).
    op.execute(f"grant select, insert, delete on app.call_reply to {APP_ROLE}")

    # ------------------------------------------------------ 4. конфиг тенанта
    #
    # Таблица, а не переменная окружения: продукт мультитенантный, и текст
    # уведомления со сроком хранения — свойства ТЕНАНТА, а не процесса.
    # Прецедент — app.mailbox и app.messenger_channel.
    op.execute(
        """
        create table app.telephony_config (
          tenant_id      uuid        not null primary key references app.tenant(id),
          notice_text    text        not null,
          retention_days int         not null check (retention_days > 0),
          updated_at     timestamptz not null default now()
        )
        """
    )
    op.execute(
        """
        comment on column app.telephony_config.notice_text is
          'Текст, который продукт проговаривает звонящему до начала записи (152-ФЗ, '
          'план 09-11). Живёт в конфиге ТЕНАНТА и приезжает на экран с сервера: '
          'литерал во фронтенде обещал бы уведомление, которого АТС не произносит'
        """
    )
    op.execute(
        """
        comment on column app.telephony_config.retention_days is
          'Срок хранения записей звонков в днях. Удаление записи по сроку — '
          'КОНФИГУРАЦИЯ, а не кнопка в карточке: своя кнопка была бы вторым путём к '
          'тому же состоянию. Видимое лицо удаления — transcript_state = '
          'recording_deleted, и строка ленты при этом остаётся: звонок был'
        """
    )
    _rls("app.telephony_config")
    # delete не выдан: у тенанта либо есть конфиг телефонии, либо его канал не
    # настроен — но «строку конфига удалили» не является ни одним из состояний
    # канала. update КОЛОНОЧНЫЙ на обе содержательные колонки: tenant_id есть
    # тождество строки.
    op.execute(f"grant select, insert on app.telephony_config to {APP_ROLE}")
    op.execute(
        f"grant update (notice_text, retention_days, updated_at)"
        f" on app.telephony_config to {APP_ROLE}"
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке — КРОМЕ комментариев.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    **Комментарии с ``public.content_span.ts_from``/``ts_to`` НЕ снимаются, и это
    решение, а не забывчивость.** Колонки существуют с ревизии ``0003`` и этой
    ревизии не принадлежат; снятие комментария вернуло бы контур в состояние
    «единица не названа» — то есть ровно в тот дефект, ради которого ревизия и
    писалась. Откат схемы телефонии обязан сделать контур таким, в котором
    звонков не существует; он не обязан и не имеет права делать его таким, в
    котором адрес фрагмента снова двусмыслен.

    Симметрии здесь нет намеренно, и цена её отсутствия названа: повторный
    ``upgrade`` перезапишет комментарии тем же текстом (``comment on column``
    идемпотентен), а узел ``test_migrations.py``, сравнивающий состояние после
    отката с эталонным ``0030``, обязан знать про это отличие — оно объявлено
    здесь и проверяется узлом схемы, а не подразумевается.
    """
    op.execute(
        "revoke update (notice_text, retention_days, updated_at)"
        f" on app.telephony_config from {APP_ROLE}"
    )
    op.execute(f"revoke select, insert on app.telephony_config from {APP_ROLE}")
    _drop_rls("app.telephony_config")
    op.execute("drop table app.telephony_config")

    op.execute(f"revoke select, insert, delete on app.call_reply from {APP_ROLE}")
    _drop_rls("app.call_reply")
    op.execute("drop table app.call_reply")

    op.execute(
        f"revoke update (is_current, ord_from, ord_to) on app.call_transcript from {APP_ROLE}"
    )
    op.execute(f"revoke select, insert, delete on app.call_transcript from {APP_ROLE}")
    _drop_rls("app.call_transcript")
    op.execute("drop table app.call_transcript")

    op.execute(
        "revoke update (transcript_state, duration_ms, answered, notice_at,"
        f" recording_path, recording_sha256, recording_deleted_at) on app.call from {APP_ROLE}"
    )
    op.execute(f"revoke select, insert, delete on app.call from {APP_ROLE}")
    _drop_rls("app.call")
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.call")
    op.execute("drop table app.call")
