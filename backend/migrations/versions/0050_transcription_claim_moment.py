"""transcription_claim_moment: момент заявки расшифровки, дверь сметания, снятие копии на АТС

Revision ID: 0050_transcription_claim_moment
Revises: 0049_call_tracks
Create Date: 2026-11-28

## Предмет — честные часы возврата зависшей расшифровки (критерий 15 § Phase 12.1, ``D-09-29``)

Заявка расшифровки (``recording.claim_for_transcription``) сдвигает ``queued`` → ``transcribing``
отдельной закоммиченной транзакцией. Процесс, убитый между заявкой и возвратом, оставляет звонок
«Расшифровывается», и вернуть его в очередь может только правило ПО ВРЕМЕНИ. До этой ревизии
момента заявки в схеме не было (``T-09-18-06``), и правило мерилось от ``started_at`` суммой
``RECORDING_WAIT + TRANSCRIPTION_WAIT``: свежий звонок висел до 4 ч 45 мин после начала разговора,
а звонок, чья запись приехала позже порога, отбирался у ЖИВОГО воркера на первой перевыдаче
(``T-09-18-07``, наблюдено планом ``09-18``). ``started_at`` при этом намеренно вне колоночного
``update`` ревизии ``0031`` — время начала есть тождество строки, — то есть честные часы заявки
требуют СВОЕЙ колонки, а не переиспользования чужой.

Колонка, ревизия и писатель — ОДНОЙ правкой (решение ``12.1-CONTEXT``; заводить колонку без
писателя запрещено прямо — это ``D-09-14`` дословно): ``_CLAIM_SQL`` пишет момент тем же
``update``, что сдвигает состояние.

## ``app.call.transcription_claimed_at`` — форма ``0041``

* ``timestamptz`` БЕЗ умолчания: ``null`` — «звонок не заявлен» (заявки не было либо звонок
  вернулся в очередь). Умолчание ``now()`` нарисовало бы заявку каждому звонку при рождении.
* Колоночный ``update`` — объявление писателя (заявка и возврат), довод ``0026``/``0041``:
  строчный ``update`` на звонке дал бы конвейеру право переписать ``call_id``.
* Аудит строки звонка стоит с ``0031`` и колонку видит: заявка — правка состояния, и её образ
  в журнале изменений был и прежде.

## Засев: звонок, стоящий в ``transcribing`` в момент обновления, получает момент ОБНОВЛЕНИЯ

Без засева такой звонок не вернулся бы НИКОГДА: ``null <= порог`` — не истина, а правило теперь
мерит только моментом заявки — то есть ревизия создала бы ту самую вечность, ради которой
написана. Момент заявки ревизия не знает и выдумывать его не будет; она ставит то, что знает
точно: «не позже обновления». Звонок, всё ещё висящий через ``TRANSCRIPTION_WAIT`` после
подъёма, вернётся проходом ``sweep``. Остальные звонки момента не получают (заявки у них нет).
Засев — форма ``0046`` (``update`` при стоящем аудите): обновление идёт на остановленном контуре.

## Дверь ``app.telephony_sweep_tenants`` — третий момент параметром

Пересоздаётся с ``p_claimed_before``: тенанты, у которых есть звонок ``transcribing`` с
``transcription_claimed_at <= p_claimed_before`` (порог ``now − TRANSCRIPTION_WAIT`` считает
приложение — число правила остаётся одним домом, довод ``0038``/``0049``). Сигнатура другая,
поэтому прежняя ДВУХпараметровая функция снимается (``create or replace`` с новой сигнатурой
завёл бы перегрузку — две двери одного имени). Дверь — ПРЕДФИЛЬТР: правило (предикат состояния,
действие присоединения, повторная публикация события) живёт одним домом в
``recording.release_stuck_transcription``.

## Второй предмет — подтверждение снятия копии записи на АТС (``D-12.1-31``, поправка координатора)

Процесс ``ari`` снимает копию записи на АТС (``DELETE /ari/recordings/stored/<имя>``) ПОСЛЕ
проверенного присоединения (план ``12.1-14``), и между коммитом присоединения и ``DELETE`` есть
промежуток. Процесс, убитый в нём, оставлял звонок ``queued`` с копией на АТС навсегда: перечень
ждущих звонков его больше не находит, а срок хранения продукта (152-ФЗ) снимает только копию в
контуре. Решение координатора — чинить, не ограничение (выбор владельца «данные в одном месте»):
снятие ПОДТВЕРЖДАЕТСЯ записью, и процесс ``ari`` при старте и по таймеру повторяет ``DELETE``
дорожкам с неподтверждённым снятием у контуров без ``keep_copy_on_pbx``; 404 — подтверждение.

``app.call_track.pbx_copy_removed_at`` — ``timestamptz`` без умолчания (``null`` — снятие не
подтверждено) на ДОРОЖКЕ: копия на АТС одна на плечо, ``DELETE`` идёт по имени плеча, и одно
плечо может сняться, а второе — нет. Колоночный ``update`` — объявление писателя (процесс ``ari``),
довод ``0041``: величина есть НАБЛЮДЕНИЕ того, кто сходил на АТС; строчного ``update`` у дорожки
по-прежнему нет (``0049``: дорожка не правится). Аудит дорожки (``0049``) колонку видит —
подтверждение пишется один раз на дорожку, а не на такт опроса. Существующим дорожкам ревизия
подтверждения не ставит: дорожка сида и обратного заполнения ``0049`` имени забора не несёт, и
повтор её не тронет (``fetch.pbx_copy_name``), а дорожка забора без подтверждения — ровно тот
случай, ради которого повтор написан.

Предмет второй, а ревизия одна: номер ``0051`` занят планом ``12.1-17`` (ключ отправителя
мессенджера), а поправка входит в тот же подъём ``0.5.0`` (``12.1-16``).

## Третий предмет — отметка «копия оставлена на АТС по политике» (``D-12.1-34``)

Решение владельца (2026-11-30, вариант (б) «не трогать старые»): выключение ``keep_copy_on_pbx``
действует на НОВЫЕ записи, а копии, оставленные на АТС, пока контур хранил их сам, повтор
снятия не трогает. Без отметки «снимать не нужно» и «снятие не подтверждено» в схеме одно и то
же (``pbx_copy_removed_at is null``), и первый же старт ``ari`` после выключения политики снял
бы на АТС копии ВСЕХ записей, забранных при «хранить».

``app.call_track.pbx_copy_kept_at`` — ``timestamptz`` без умолчания (``null`` — копию забор
по политике не оставлял). Ставит процесс ``ari``: забор при ``keep_copy_on_pbx = true`` — сразу
после проверенного присоединения, а повтор при той же политике — дорожкам забора, чья отметка
не легла из-за обрыва. Колоночный ``update`` тому же писателю, довод тот же, что у подтверждения
снятия. Две отметки взаимоисключающие: каждая ставится только при пустых обеих. Повтор
``DELETE`` идёт ТОЛЬКО по дорожкам без обеих отметок — это и есть прерванное снятие. Ревизия
не выпущена (подъём ``0.5.0`` — план ``12.1-16``), поэтому колонка входит в неё же, как
подтверждение снятия (``12.1-15``), а не в новую ревизию.

## Откат

``downgrade`` снимает колонки отметки и подтверждения с их грантами, трёхпараметровую дверь,
возвращает тело ``0049`` БУКВАЛЬНО (с его правами), снимает грант и колонку момента заявки. Моменты
заявок теряются вместе с колонкой; повторный ``upgrade`` засеет моментом обновления звонки, которые
к нему стоят в ``transcribing``. Подтверждения снятия копий теряются тоже: повторный ``upgrade``
оставит их пустыми, и процесс ``ari`` пошлёт ``DELETE`` по копиям, которых уже нет, — 404 и есть
подтверждение. Отметки «оставлена по политике» теряются так же: если к повторному ``upgrade`` контур
уже выключил ``keep_copy_on_pbx``, повтор снимет и копии, оставленные по политике, — откат через
``0050`` есть откат выпуска ``0.5.0``, а у прежнего выпуска отметки не было вовсе.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0050_transcription_claim_moment"
down_revision: str | None = "0049_call_tracks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Колонка момента заявки — имя читают ``recording.py`` и узлы схемы.
CLAIM_COLUMN = "transcription_claimed_at"

#: Дверь сметания телефонии — то же имя, что у ``0049``; сигнатуры две и меняются местами.
TELEPHONY_SWEEP_DOOR = "app.telephony_sweep_tenants"
DOOR_ARGS_0049 = "timestamptz, timestamptz"
DOOR_ARGS = "timestamptz, timestamptz, timestamptz"

#: Состояния, которые читает дверь. Литералами — миграции приложение не импортируют.
STATE_WHILE_WAITING = "awaiting_recording"
STATE_WHILE_TRANSCRIBING = "transcribing"
STATE_AFTER_DELETION = "recording_deleted"

#: Колонка подтверждения снятия копии записи на АТС — имя читают ``cli.py`` и узлы забора.
COPY_COLUMN = "pbx_copy_removed_at"

#: Колонка отметки «копия оставлена на АТС по политике контура» (``D-12.1-34``).
KEPT_COLUMN = "pbx_copy_kept_at"

_KEPT_COMMENT = (
    "Момент, когда процесс ari ОСТАВИЛ копию этой дорожки на АТС по политике контура "
    "keep_copy_on_pbx = true: снимать её было не нужно. Повтор DELETE такую дорожку не трогает, "
    "и после выключения политики копия на АТС остаётся — выключение действует на новые записи. "
    "null — копию по политике не оставляли. С pbx_copy_removed_at взаимоисключающая. Пишет "
    "только процесс ari, колоночным грантом (ревизия 0050, D-12.1-34)"
)

_COPY_COMMENT = (
    "Момент, когда процесс ari ПОДТВЕРДИЛ, что копии этой дорожки на АТС больше нет: DELETE "
    "/ari/recordings/stored/<имя> ответил 204 (снята) или 404 (её уже не было). null — снятие "
    "не подтверждено: процесс ari при старте и по таймеру повторяет DELETE, если контур не "
    "хранит копии сам (keep_copy_on_pbx). Пишет только процесс ari, колоночным грантом "
    "(ревизия 0050, D-12.1-31)"
)

_CLAIM_COMMENT = (
    "Момент ЗАЯВКИ расшифровки: queued -> transcribing ставит его тем же update "
    "(recording.claim_for_transcription). Часы возврата зависшей расшифровки — от него, а не от "
    "started_at: started_at есть начало разговора, и порог от него отнимал звонок у живого "
    "воркера (T-09-18-07). null — звонок не заявлен (заявки не было либо возврат в очередь). "
    "Умолчания нет намеренно (ревизия 0050, план 12.1-15, D-09-29)"
)


def _door_0049_sql() -> str:
    """Тело двери ревизии ``0049`` — БУКВАЛЬНО, для ``downgrade``."""
    return f"""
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


def _door_sql() -> str:
    """Дверь с третьей веткой — зависшая расшифровка по моменту заявки."""
    return f"""
        create function {TELEPHONY_SWEEP_DOOR}(
          p_awaiting_before timestamptz, p_now timestamptz, p_claimed_before timestamptz)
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
                or (v.transcript_state = '{STATE_WHILE_TRANSCRIBING}'
                    and v.{CLAIM_COLUMN} <= p_claimed_before)
                 )
           order by v.tenant_id
        $$
        """


def _grant_door(args: str) -> None:
    op.execute(f"revoke all on function {TELEPHONY_SWEEP_DOOR}({args}) from public")
    op.execute(f"grant execute on function {TELEPHONY_SWEEP_DOOR}({args}) to {APP_ROLE}")


def upgrade() -> None:
    """Колонка → комментарий → засев → колоночный грант → дверь с третьим моментом → две
    колонки судьбы копии на АТС (подтверждение снятия и отметка «оставлена по политике»)."""
    op.execute(f"alter table app.call add column {CLAIM_COLUMN} timestamptz")
    op.execute(f"comment on column app.call.{CLAIM_COLUMN} is '{_CLAIM_COMMENT}'")
    # Засев — довод в докстроке: без него звонок, стоящий в transcribing при обновлении, не
    # вернулся бы никогда.
    op.execute(
        f"update app.call set {CLAIM_COLUMN} = now()"
        f" where transcript_state = '{STATE_WHILE_TRANSCRIBING}'"
    )
    # ОДНУ колонку: строчный update дал бы конвейеру право переписать call_id (довод 0031).
    op.execute(f"grant update ({CLAIM_COLUMN}) on app.call to {APP_ROLE}")

    op.execute(f"drop function {TELEPHONY_SWEEP_DOOR}({DOOR_ARGS_0049})")
    op.execute(_door_sql())
    _grant_door(DOOR_ARGS)

    # Второй предмет (D-12.1-31): подтверждение снятия копии на АТС — колонкой дорожки.
    op.execute(f"alter table app.call_track add column {COPY_COLUMN} timestamptz")
    op.execute(f"comment on column app.call_track.{COPY_COLUMN} is '{_COPY_COMMENT}'")
    op.execute(f"grant update ({COPY_COLUMN}) on app.call_track to {APP_ROLE}")

    # Третий предмет (D-12.1-34): отметка «оставлена по политике» — тот же писатель.
    op.execute(f"alter table app.call_track add column {KEPT_COLUMN} timestamptz")
    op.execute(f"comment on column app.call_track.{KEPT_COLUMN} is '{_KEPT_COMMENT}'")
    op.execute(f"grant update ({KEPT_COLUMN}) on app.call_track to {APP_ROLE}")


def downgrade() -> None:
    """Снять подтверждение копий, вернуть дверь ``0049`` буквально, снять момент заявки.

    ``revoke`` колоночные: строчный отзыв на звонке снял бы заодно состояние расшифровки, итог
    разговора и адрес записи — то есть сломал бы конвейер звонка, не оставив следа в откате.
    """
    op.execute(f"revoke update ({KEPT_COLUMN}) on app.call_track from {APP_ROLE}")
    op.execute(f"alter table app.call_track drop column {KEPT_COLUMN}")
    op.execute(f"revoke update ({COPY_COLUMN}) on app.call_track from {APP_ROLE}")
    op.execute(f"alter table app.call_track drop column {COPY_COLUMN}")
    op.execute(f"drop function {TELEPHONY_SWEEP_DOOR}({DOOR_ARGS})")
    op.execute(_door_0049_sql())
    _grant_door(DOOR_ARGS_0049)
    op.execute(f"revoke update ({CLAIM_COLUMN}) on app.call from {APP_ROLE}")
    op.execute(f"alter table app.call drop column {CLAIM_COLUMN}")
