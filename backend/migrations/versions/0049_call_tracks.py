"""call_tracks: дорожки записи звонка — по строке на плечо; дверь сметания телефонии процесса sweep

Revision ID: 0049_call_tracks
Revises: 0048_telephony_pbx
Create Date: 2026-11-28

## Предмет — у разговора двух плеч адресуемы ОБЕ дорожки (критерий 6 § Phase 12.1, ``D-09-14``)

``MixMonitor`` с ``r()``/``t()`` пишет на диск АТС ДВА файла, а ``app.call`` (ревизия ``0031``)
несёт ОДНУ пару колонок адреса записи. Одно присоединение давало одну дорожку: второе плечо
адресовать было нечем, расшифровка выходила с ``sides = 1`` при ``check (sides in (1, 2))``, а
адрес, живущий только в ``app.action_log.params``, пережил бы срок хранения молча — журнал
действий бессрочен, и байты второй дорожки остались бы в хранилище после срока (третье
требование ``D-09-14``, записанное планом ``09-09``: «адрес второго плеча обязан быть ВИДЕН
сметанию»).

## Дочерняя таблица, а не вторая пара колонок на ``app.call``

Развилка из двух законных решений была открыта с плана ``09-07``; выбрана таблица по решению
владельца (``12.1-CONTEXT.md``, «Подробности критерия 6»). Довод: вторая пара колонок завела бы
второй дом того, что человек СКАЧИВАЕТ (``recording_href`` один, контракт P9-11), и первый же
экран пришлось бы учить выбирать между двумя адресами. Таблица отвечает на другой вопрос — «какие
байты у этого разговора вообще есть» — и её читатели другие: расшифровка (``stt_consumer``),
сметание сроков (``retention``), бэкап и перенос раскладки (``cli._REFERENCED_BYTES_SQL``).

**Форма выбора.** ``app.call.recording_sha256`` остаётся адресом ПЕРВОЙ (скачиваемой) дорожки —
его читают лента, отчёт и ручка скачивания, и им ничего не меняется. ``app.call_track`` несёт ВСЕ
дорожки, включая первую. Один писатель — команда ``call.attach_recording`` — пишет оба в одной
транзакции; узел держит «хэш звонка есть среди его дорожек».

## Колонки — форма ``app.call_reply`` (``0031``)

* ``call_uuid`` — ссылка на ``app.call.id``. Имя НЕ ``call_id``, и довод ``0031`` дословный: в
  ``app.call`` колонка ``call_id`` несёт ТЕКСТОВЫЙ ключ АТС (``CHANNEL(linkedid)``), и два разных
  факта под одним именем — место, где джойн пишут не по той колонке;
* ``side`` — ``client`` либо ``internal``: тот же закрытый набор, что у ``app.call_reply.side``
  (второй дом — ``corecrm.app.telephony.CALL_SIDES``, мост — узел ``test_call_tracks.py``);
* ``content_hash`` — адрес байтов (с тенантом строки — ``storage.path_for``);
* ``recording_format`` — ``wav`` либо ``wav16`` (``recording.RECORDING_FORMATS``);
* ``filename`` — имя от АТС, метаданное показа и расследования: в путь к байтам не участвует;
* ``attached_at`` — момент присоединения.

``unique (tenant_id, call_uuid, side)`` — одно плечо, одна дорожка; индекс
``(tenant_id, content_hash)`` — поиск живых ссылок на хэш перед снятием байтов по сроку.
Внешний ключ ``(tenant_id, call_uuid) → app.call (tenant_id, id)`` композитный (урок ``0002``)
и ``on delete cascade`` — довод ``app.call_transcript``: строка звонка уходит со своими
дорожками.

## Гранты — ``select, insert, delete``; ``update`` не выдан

Дорожка не правится: присоединение кладёт строку, сметание её снимает. ``delete`` — ради двух
названных операций: снятие по сроку хранения (``retention.erase_recording``) и обратный дифф
generic-отката команды (``op = 'I'`` → ``DELETE``). Поэтому триггер аудита СТОИТ — без образа
вставки откат присоединения оставил бы дорожки звонку, у которого адрес уже снят.

## Дверь ``app.telephony_sweep_tenants(p_awaiting_before, p_now)`` — форма ``0037``

Сметание сроков телефонии переезжает из процесса ``ari`` в процесс ``sweep`` (решение
владельца): у ``ari`` множество контуров — те, чья АТС настроена (дверь ``app.telephony_list()``),
и у контура БЕЗ приёмника сроки не сметались вовсе (``D-09-28``: 104 записи из 240 старше срока
на свежезасеянном контуре). ``sweep`` КРОСС-тенантный и под per-tenant GUC не живёт, поэтому
тенантов ему называет definer-дверь. Она называет контуры (без надгробия ``0047``), у которых
есть работа: звонок ``awaiting_recording`` с ``started_at <= p_awaiting_before`` ЛИБО запись
(``recording_sha256``, состояние не ``recording_deleted``) старше ``retention_days`` строки
телефонии контура на момент ``p_now``. Работа идёт под RLS контура транзакцией ``_ingest_uow``.

**Моменты — параметрами** (довод ``0038``: предикат про ЧАСЫ). Порог ожидания считает
``recording.RECORDING_WAIT`` в приложении — число правила остаётся одним домом; срок хранения —
данные контура. Дверь — ПРЕДФИЛЬТР, правило живёт в ``app/telephony`` (довод ``0037``), и
тенант, у которого по правилу работы не оказалось, будет назван и тихо пройден. ``distinct`` +
``order by`` — детерминированный обход. Только чтение. Объявлена в
``SECURITY_DEFINER_FUNCTIONS`` (``test_db_guards.py``) с доводом.

## Обратное заполнение: звонок, присоединённый до ``0049``, получает ОДНУ дорожку (``D-12.1-29``)

Первая редакция ревизии строк-данных не заводила (довод ``0040``: доменная строка мимо шины и
журнала). Цена нашлась в плане ``12.1-13``: расшифровка читает дорожки ТОЛЬКО из таблицы, и звонок,
стоявший в ``queued`` в момент обновления, прочёл бы ноль дорожек и ушёл бы в ``failed`` с причиной
``recording-address-absent`` — громко, но без текста. Поправка координатора после ``12.1-13``:
заполнение — в самой ``0049`` (ревизия не выпущена, правка допустима, как ``0047`` в ``12.1-09``).

**Довод ``0040`` здесь не нарушается, и это не оговорка.** Заполнение не заводит нового факта: адрес
байтов уже лежит в ``app.call.recording_sha256``, и положил его либо писатель команды (действие в
журнале есть), либо сид. Ревизия ПЕРЕНОСИТ существующий адрес в его новый дом — форма засева
``0046`` (``match_key = value``), а не вставка домена мимо шины.

Правило — одна строка на звонок с адресом и без дорожек:

* **сторона** — из параметров ПОСЛЕДНЕГО успешного ``call.attach_recording`` этого звонка с тем
  же ``content_hash`` (поле ``side`` завёл план ``09-09``: его назвал контур, настроивший
  диалплан); без такой строки журнала (сид, присоединение до ``09-09``) — по замеру ``12.1-11``:
  буква ``-t`` в имени файла — оператор (``internal``), иначе — клиент. «Иначе» — не догадка о
  голосе, а правило ПОЗИЦИИ: адрес на строке звонка — первая, скачиваемая дорожка, а первой продукт
  забирает ``-r``, которую замер ``12.1-11`` назвал клиентом (440 Гц из трёх прогонов);
* **формат** — из тех же параметров, иначе по расширению имени (``.wav16`` — ``wav16``, иначе
  ``wav``, умолчание сида);
* **имя** — ``recording_path`` звонка (оно и есть имя от АТС), иначе имя из параметров;
* **момент** — окончание того действия, иначе момент заведения строки звонка.

Запись, удалённая по сроку хранения (``recording_deleted``), дорожки НЕ получает: байтов у неё нет,
и дорожка указала бы в пустоту. Заполнение идёт ДО включения RLS и до триггера аудита: образ вставки
в ``audit.change_log`` приписал бы ревизию действию, которого не было, и обратный дифф чужого
действия снимал бы строку, которую оно не клало.

## Откат

``downgrade`` снимает дверь, гранты, триггер и таблицу — вместе со строками, и строки обратного
заполнения уходят с ними: адрес, из которого они выведены, остаётся колонкой звонка, и повторный
``upgrade`` выведет их заново тем же правилом. Файлы второго
плеча после этого не имеют адреса в схеме прежнего образа: они лежат там, куда их положил шаг 2
отката (``storage relayout --to hash`` идёт ДО ``downgrade`` и читает дорожки по схеме ЭТОГО
выпуска), и следующий ``storage relayout`` назовёт их сиротами (RUNBOOK «Процедура отката»).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0049_call_tracks"
down_revision: str | None = "0048_telephony_pbx"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0048. Одна форма на весь проект.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Имя двери читают ``cli.py`` (процесс ``sweep``) и ``test_db_guards.py`` (контракт
#: definer-функций). Одно слово на все места; ``12.1-15`` пересоздаёт её тело и в своём
#: ``downgrade`` возвращает тело этой ревизии буквально.
TELEPHONY_SWEEP_DOOR = "app.telephony_sweep_tenants"

#: Стороны разговора — второй дом ``corecrm.app.telephony.CALL_SIDES`` (миграции приложение не
#: импортируют; мост — узел ``test_call_tracks.py``, равенством множеств).
CALL_SIDES = ("client", "internal")

#: Форматы записи — второй дом ``recording.RECORDING_FORMATS``; мост — тот же узел.
RECORDING_FORMATS = ("wav", "wav16")

#: Состояния, которые читает дверь. Литералами — довод выше.
STATE_WHILE_WAITING = "awaiting_recording"
STATE_AFTER_DELETION = "recording_deleted"

#: Имена объектов — их ловят узлы по имени отказа и по каталогу.
CALL_TRACK_CALL_FK = "call_track_call_same_tenant_fk"
CALL_TRACK_SIDE_UQ = "call_track_tenant_call_side_uq"
CALL_TRACK_HASH_IDX = "call_track_tenant_hash_ix"

#: Права роли приложения — одной строкой на выдачу и отзыв.
TABLE_GRANTS = "select, insert, delete"

#: Команда, чьи параметры несут сторону и формат присоединения до ``0049``. Литералом — миграции
#: приложение не импортируют; второй дом ``AttachCallRecording.Meta.name``.
ATTACH_COMMAND = "call.attach_recording"

#: Буква плеча ``t`` в имени файла записи перед расширением — оператор (замер ``12.1-11``).
OPERATOR_LEG_IN_NAME = r"-t\.[A-Za-z0-9]+$"

#: Расширение формата ``wav16`` (``recording.RECORDING_SUFFIXES``).
WAV16_SUFFIX = r"\.wav16$"


def _backfill_sql() -> str:
    """Одна дорожка каждому звонку с адресом и без дорожек — правило в докстроке ревизии.

    ``lateral`` берёт ПОСЛЕДНЕЕ успешное действие присоединения этого звонка с тем же хэшем: до
    ``0049`` присоединение законно и из ``no_recording`` (повторное), и сторону называет последнее.
    ``recording_sha256`` — ``char(64)``; приведение к ``text`` до сравнения с полем ``jsonb``.
    """
    sides = ", ".join(f"'{side}'" for side in CALL_SIDES)
    formats = ", ".join(f"'{name}'" for name in RECORDING_FORMATS)
    return f"""
        insert into app.call_track
          (id, tenant_id, call_uuid, side, content_hash, recording_format, filename, attached_at)
        select gen_random_uuid(),
               c.tenant_id,
               c.id,
               case
                 when a.params ->> 'side' in ({sides}) then a.params ->> 'side'
                 when c.recording_path ~ '{OPERATOR_LEG_IN_NAME}' then 'internal'
                 else 'client'
               end,
               c.recording_sha256,
               case
                 when a.params ->> 'recording_format' in ({formats})
                   then a.params ->> 'recording_format'
                 when c.recording_path ~ '{WAV16_SUFFIX}' then 'wav16'
                 else 'wav'
               end,
               coalesce(nullif(c.recording_path, ''),
                        nullif(a.params ->> 'filename', ''),
                        c.call_id),
               coalesce(a.finished_at, c.created_at)
          from app.call as c
          left join lateral (
                select l.params, l.finished_at
                  from app.action_log as l
                 where l.tenant_id = c.tenant_id
                   and l.command = '{ATTACH_COMMAND}'
                   and l.outcome = 'ok'
                   and l.subject_kind = 'call'
                   and l.subject_id = c.id
                   and l.params ->> 'content_hash' = c.recording_sha256::text
                 order by l.id desc
                 limit 1
               ) as a on true
         where c.recording_sha256 is not null
           and c.transcript_state <> '{STATE_AFTER_DELETION}'
           and not exists (
                 select 1 from app.call_track as t
                  where t.tenant_id = c.tenant_id and t.call_uuid = c.id)
        """


def _in_check(column: str, values: Sequence[str]) -> str:
    """Текст CHECK'а закрытого перечня — форма ``0031``."""
    listed = ", ".join(f"'{value}'" for value in values)
    return f"check ({column} in ({listed}))"


def upgrade() -> None:
    # --------------------------------------------------------------- 1. таблица
    op.execute(
        f"""
        create table app.call_track (
          id               uuid        not null primary key,
          tenant_id        uuid        not null references app.tenant(id),
          call_uuid        uuid        not null,
          side             text        not null {_in_check("side", CALL_SIDES)},
          content_hash     char(64)    not null,
          recording_format text        not null {_in_check("recording_format", RECORDING_FORMATS)},
          filename         text        not null,
          attached_at      timestamptz not null default now(),
          constraint {CALL_TRACK_CALL_FK}
            foreign key (tenant_id, call_uuid) references app.call (tenant_id, id)
            on delete cascade
        )
        """
    )
    op.execute(
        """
        comment on table app.call_track is
          'Дорожки записи звонка — по строке на ПЛЕЧО (MixMonitor r()/t()). Адрес ПЕРВОЙ, '
          'скачиваемой дорожки остаётся в app.call.recording_sha256 (контракт P9-11: одна '
          'кнопка «Скачать запись»); здесь лежат ВСЕ дорожки, включая первую, — их читают '
          'расшифровка, сметание сроков хранения, бэкап и перенос раскладки. Единственный '
          'писатель — команда call.attach_recording, оба адреса в одной транзакции; снимает '
          'строки сметание сроков (retention.erase_recording). update не выдан: дорожка не '
          'правится (план 12.1-13, D-09-14)'
        """
    )
    op.execute(
        """
        comment on column app.call_track.call_uuid is
          'Ссылка на app.call.id. Имя отличается от call_id НАМЕРЕННО (довод 0031): в app.call '
          'колонка call_id несёт ТЕКСТОВЫЙ ключ АТС (CHANNEL(linkedid)), и два разных факта '
          'под одним именем — место, где джойн пишут не по той колонке'
        """
    )
    op.execute(
        """
        comment on column app.call_track.side is
          'Чьё это плечо: client либо internal — свойство ДОРОЖКИ раздельной записи, а не '
          'догадка о голосе. Знает его контур, настроивший MixMonitor r()/t() (замер 12.1-11: '
          'r — клиент, t — оператор). Одно плечо — одна дорожка (уникальность)'
        """
    )
    op.execute(
        """
        comment on column app.call_track.content_hash is
          'sha256 байтов дорожки — адрес в хранилище вместе с тенантом строки '
          '(storage.path_for). Перед снятием по сроку считаются живые ссылки на тот же хэш '
          'того же тенанта (индекс call_track_tenant_hash_ix)'
        """
    )
    op.execute(
        """
        comment on column app.call_track.filename is
          'Имя файла, как его назвала АТС. Метаданное показа и расследования: в путь к байтам '
          'НЕ участвует — строка приходит из-за границы доверия (T-09-07-02)'
        """
    )
    op.execute(
        f"create unique index {CALL_TRACK_SIDE_UQ} on app.call_track (tenant_id, call_uuid, side)"
    )
    op.execute(f"create index {CALL_TRACK_HASH_IDX} on app.call_track (tenant_id, content_hash)")
    # Обратное заполнение (D-12.1-29) — ДО RLS и до триггера аудита: довод в докстроке.
    op.execute(_backfill_sql())
    op.execute("alter table app.call_track enable row level security")
    op.execute("alter table app.call_track force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.call_track
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TABLE_GRANTS} on app.call_track to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.call_track
          for each row execute function audit.log_change('id')
        """
    )

    # ---------------------------------------------------------------- 2. дверь
    #
    # Кросс-тенантный обход для `corecrm sweep` — довод в докстроке. Обе ветки — ПРЕДФИЛЬТР:
    # правило ожидания живёт в `recording.expire_awaiting_recordings`, правило срока хранения —
    # в `retention.expired_recordings`. Вторая ветка повторяет форму `retention._EXPIRED_SQL`
    # (join на строку телефонии: контур без строки срока не назначал и ничего не теряет).
    op.execute(
        f"""
        create function {TELEPHONY_SWEEP_DOOR}(p_awaiting_before timestamptz, p_now timestamptz)
        returns table (tenant_id uuid)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select distinct v.tenant_id
            from app.call as v
            join app.tenant as t on t.id = v.tenant_id
            left join app.telephony_config as c on c.tenant_id = v.tenant_id
           where t.deleted_at is null
             and (
                   (v.transcript_state = '{STATE_WHILE_WAITING}'
                    and v.started_at <= p_awaiting_before)
                or (v.recording_sha256 is not null
                    and v.transcript_state <> '{STATE_AFTER_DELETION}'
                    and c.retention_days is not null
                    and v.started_at < p_now - make_interval(days => c.retention_days))
                 )
           order by v.tenant_id
        $$
        """
    )
    op.execute(
        f"revoke all on function {TELEPHONY_SWEEP_DOOR}(timestamptz, timestamptz) from public"
    )
    op.execute(
        f"grant execute on function {TELEPHONY_SWEEP_DOOR}(timestamptz, timestamptz) to {APP_ROLE}"
    )


def downgrade() -> None:
    """Снять дверь, гранты, триггер и таблицу — в обратном порядке. Руками.

    Полон намеренно: контур, откатанный до ``0048``, обязан стать контуром, в котором дорожек
    записи не существует вовсе, а сметание телефонии снова живёт в процессе ``ari`` (образом
    своего выпуска). Строки дорожек откат теряет вместе с таблицей; адрес первой дорожки
    остаётся в ``app.call.recording_sha256``, файлы второго плеча — сироты следующего
    ``storage relayout`` (RUNBOOK «Процедура отката»). ``app.action_log`` и
    ``audit.change_log`` откат не трогает: журнал бессрочен (``D-15``).
    """
    op.execute(f"drop function {TELEPHONY_SWEEP_DOOR}(timestamptz, timestamptz)")
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.call_track")
    op.execute(f"revoke {TABLE_GRANTS} on app.call_track from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.call_track")
    op.execute("alter table app.call_track no force row level security")
    op.execute("alter table app.call_track disable row level security")
    op.execute(f"drop index app.{CALL_TRACK_HASH_IDX}")
    op.execute(f"drop index app.{CALL_TRACK_SIDE_UQ}")
    op.execute("drop table app.call_track")
