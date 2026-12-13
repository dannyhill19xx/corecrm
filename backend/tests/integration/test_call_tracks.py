"""Дорожки записи звонка: у разговора двух плеч адресуемы ОБЕ (кр. 6 § Phase 12.1, ``D-09-14``).

ПРЕДМЕТ, ЧИСЛОМ
---------------

До плана ``12.1-13`` у ``app.call`` была ОДНА пара колонок адреса записи, и одно присоединение
давало одну дорожку: второе плечо разговора (``MixMonitor`` пишет ``r()``/``t()`` раздельно)
адресовать было нечем, расшифровка выходила с ``sides = 1``, а адрес, живущий только в
бессрочном ``app.action_log.params``, пережил бы срок хранения молча. Ревизия
``0049_call_tracks`` заводит дочернюю таблицу ``app.call_track`` — по строке на ПЛЕЧО:

* ``app.call.recording_sha256`` остаётся адресом ПЕРВОЙ дорожки — её скачивает человек
  (контракт P9-11: «Скачать запись» — одна кнопка), её читают лента и отчёт;
* ``app.call_track`` несёт ВСЕ дорожки, включая первую, — их читают расшифровка, сметание
  сроков, бэкап и перенос раскладки;
* один писатель — команда ``call.attach_recording`` — пишет оба в одной транзакции.

Файл держит три предмета порознь: **схему** (изоляция, аудит, гранты, закрытые наборы),
**дверь** сметания телефонии процесса ``sweep`` (``app.telephony_sweep_tenants``) и **путь
дорожек** через команду, расшифровку, срок хранения, бэкап и перенос раскладки.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg import errors
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm import cli
from corecrm.adapters import stt_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.bus import CommandBus
from corecrm.app.commands.action_revert import apply_reverse_diff
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.documents.intake import BytesNotStaged
from corecrm.app.documents.storage import path_for
from corecrm.app.telephony import CALL_SIDES
from corecrm.app.telephony.recording import (
    RECORDING_FORMATS,
    RECORDING_WAIT,
    STATE_AFTER_ATTACH,
    STATE_AFTER_DELETION,
    STATE_WHILE_WAITING,
)
from corecrm.app.telephony.retention import erase_expired_recordings
from corecrm.domain.ids import ActionId
from corecrm.settings import get_settings
from tests.integration import test_call_recording, test_recording_retention, test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database
store_root = test_call_recording.store_root
call_domain = test_call_recording.domain
#: Контур звонка с уборкой строки телефонии — обёртка узлов срока хранения.
domain = test_recording_retention.domain
Domain = test_call_recording.Domain

pytestmark = [pytest.mark.db]

#: Таблица дорожек и дверь сметания — литералами: узел сверяет БАЗУ, а не константу ревизии.
TRACKS: Final = "app.call_track"
DOOR: Final = "app.telephony_sweep_tenants"

#: Табличные права роли приложения на дорожки: ``update`` не выдан — дорожка не правится, а
#: снимается. Колоночный ``update`` — одна колонка наблюдения процесса ``ari`` (``0050``).
APP_GRANTS: Final = frozenset({"SELECT", "INSERT", "DELETE"})

#: Срок хранения строки телефонии узлов, дней.
RETENTION_DAYS: Final = 30


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[list[uuid.UUID]]:
    """Четыре голых контура — владельцем. Убирает за собой, звонки и дорожки тоже.

    Строки звонков узлы кладут владельцем, мимо приёмника: предмет — схема и дверь, а не
    цепочка события ARI (её держат ``test_call_recording.py`` и ``test_telephony_ingest.py``).
    """
    laid = [uuid.uuid4() for _ in range(4)]
    for tenant_id in laid:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"t-{tenant_id.hex[:12]}", "Узел дорожек"),
        )
    yield laid
    for table in ("app.call_track", "app.call", "app.telephony_config"):
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (laid,))
    owner.execute("delete from app.tenant where id = any(%s)", (laid,))


def plant_call(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    started_at: datetime,
    state: str = "awaiting_recording",
    recording_sha256: str | None = None,
) -> uuid.UUID:
    """Строка звонка — владельцем, с заданным началом, состоянием и адресом записи."""
    call_uuid = uuid.uuid4()
    owner.execute(
        "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
        " transcript_state, recording_path, recording_sha256)"
        " values (%s, %s, %s, 'in', '+70000000000', %s, %s, %s, %s)",
        (
            call_uuid,
            tenant_id,
            f"call-{call_uuid.hex[:12]}",
            started_at,
            state,
            None if recording_sha256 is None else "rec.wav16",
            recording_sha256,
        ),
    )
    return call_uuid


def configure(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, days: int) -> None:
    """Строка телефонии контура без АТС — только уведомление и срок хранения."""
    owner.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, 'Разговор записывается', %s)",
        (tenant_id, days),
    )


def track_row(
    tenant_id: uuid.UUID, call_uuid: uuid.UUID, side: str, content_hash: str
) -> tuple[object, ...]:
    return (uuid.uuid4(), tenant_id, call_uuid, side, content_hash, "wav16", f"{side}.wav16")


_INSERT_TRACK: Final = (
    "insert into app.call_track"
    " (id, tenant_id, call_uuid, side, content_hash, recording_format, filename)"
    " values (%s, %s, %s, %s, %s, %s, %s)"
)


# ===========================================================================
# 1. Схема — изоляция, аудит, гранты, закрытые наборы
# ===========================================================================


def test_the_track_table_is_isolated_forced_audited_and_never_updated(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Пять свойств таблицы, и каждое утверждается порознь.

    RLS включён И принуждён; политика несёт ``using`` И ``with check`` по ``app.tenant_id``;
    триггер аудита стоит (откат команды присоединения снимает дорожки обратным диффом
    ``op = 'I'``); роль приложения получает ``select, insert, delete`` и НЕ получает
    строчного ``update`` — дорожка не правится, а снимается сметанием; колоночный ``update``
    у неё ровно один — подтверждение снятия копии на АТС (ревизия ``0050``, ``D-12.1-31``),
    наблюдение процесса ``ari``, а не правка адреса; индексы — ключ «одно плечо — одна
    дорожка» и поиск ссылок на хэш.
    """
    flags = owner.execute(
        "select c.relrowsecurity, c.relforcerowsecurity from pg_class c"
        " join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'app' and c.relname = 'call_track'"
    ).fetchone()
    assert flags is not None, f"таблицы {TRACKS} нет — ревизия 0049 не применена"
    assert flags == (True, True), f"RLS включён/принуждён: {flags}"

    policy = owner.execute(
        "select qual, with_check from pg_policies"
        " where schemaname = 'app' and tablename = 'call_track'"
    ).fetchall()
    assert len(policy) == 1, policy
    qual, with_check = policy[0]
    assert "app.tenant_id" in str(qual) and "app.tenant_id" in str(with_check), policy

    triggers = {
        str(row[0])
        for row in owner.execute(
            "select tgname from pg_trigger where tgrelid = %s::regclass and not tgisinternal",
            (TRACKS,),
        ).fetchall()
    }
    assert "zz_audit" in triggers, f"аудита на дорожках нет: {triggers}"

    grants = {
        str(row[0])
        for row in owner.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = 'app' and table_name = 'call_track'"
            "   and grantee = 'corecrm_app'"
        ).fetchall()
    }
    assert grants == APP_GRANTS, f"права роли приложения на дорожки: {sorted(grants)}"
    writable = {
        str(row[0])
        for row in owner.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = 'app' and table_name = 'call_track'"
            "   and grantee = 'corecrm_app' and privilege_type = 'UPDATE'"
        ).fetchall()
    }
    assert writable == {"pbx_copy_removed_at", "pbx_copy_kept_at"}, (
        f"изменяемые колонки дорожки: {sorted(writable)} — правится только судьба копии на АТС "
        "(подтверждение снятия, D-12.1-31, и отметка «оставлена по политике», D-12.1-34); "
        "адрес, сторона и имя дорожки — тождество строки"
    )

    indexes = {
        str(row[0])
        for row in owner.execute(
            "select indexdef from pg_indexes where schemaname = 'app' and tablename = 'call_track'"
        ).fetchall()
    }
    assert any("UNIQUE" in item and "(tenant_id, call_uuid, side)" in item for item in indexes), (
        indexes
    )
    assert any("(tenant_id, content_hash)" in item for item in indexes), indexes


def _literals_of(owner: psycopg.Connection[TupleRow], column: str) -> set[str]:
    """Значения CHECK-а ``column in (...)`` — разбором определения из каталога."""
    rows = owner.execute(
        "select pg_get_constraintdef(oid) from pg_constraint"
        " where conrelid = %s::regclass and contype = 'c'",
        (TRACKS,),
    ).fetchall()
    found = [str(row[0]) for row in rows if f"({column} = ANY" in str(row[0])]
    assert len(found) == 1, f"CHECK по {column}: {rows}"
    return set(re.findall(r"'([^']+)'::text", found[0]))


def test_the_side_and_the_format_of_a_track_are_the_two_declared_sets(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Сторона — из ``CALL_SIDES``, формат — из ``RECORDING_FORMATS``: равенством множеств.

    Мост между двумя домами набора (ревизия литералом, приложение кортежем) — тот же, что у
    ``app.call_reply.side`` (``test_telephony_schema.py``): разойдись они — незнакомая сторона
    доехала бы до записи дорожки и упала бы там, а не на приёме команды.
    """
    assert _literals_of(owner, "side") == set(CALL_SIDES)
    assert _literals_of(owner, "recording_format") == set(RECORDING_FORMATS)


async def test_one_side_holds_one_track_and_a_neighbour_neither_sees_nor_writes_it(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: list[uuid.UUID]
) -> None:
    """Ключ «одно плечо — одна дорожка» и изоляция тенанта — ролью приложения.

    Три отказа: второе ``client`` у того же звонка — уникальность; дорожка с тенантом соседа —
    политика (``with check``); дорожка своего тенанта на звонок соседа — композитный внешний
    ключ ``(tenant_id, call_uuid)``. И чтение: сосед не видит ни одной строки чужого звонка.
    """
    mine, theirs = tenants[0], tenants[1]
    now = datetime.now(UTC)
    my_call = plant_call(owner, mine, started_at=now, state="queued", recording_sha256="a" * 64)
    their_call = plant_call(
        owner, theirs, started_at=now, state="queued", recording_sha256="b" * 64
    )
    owner.execute(_INSERT_TRACK, track_row(theirs, their_call, "client", "b" * 64))

    async with cli._ingest_uow(database, mine) as uow:
        await uow.execute(_INSERT_TRACK, track_row(mine, my_call, "client", "a" * 64))
        cursor = await uow.execute("select call_uuid from app.call_track")
        seen = {uuid.UUID(str(row[0])) for row in await cursor.fetchall()}
    assert seen == {my_call}, f"контур видит дорожки соседа: {seen}"

    with pytest.raises(errors.UniqueViolation):
        async with cli._ingest_uow(database, mine) as uow:
            await uow.execute(_INSERT_TRACK, track_row(mine, my_call, "client", "c" * 64))
    with pytest.raises(errors.InsufficientPrivilege):
        async with cli._ingest_uow(database, mine) as uow:
            await uow.execute(_INSERT_TRACK, track_row(theirs, their_call, "internal", "c" * 64))
    with pytest.raises(errors.ForeignKeyViolation):
        async with cli._ingest_uow(database, mine) as uow:
            await uow.execute(_INSERT_TRACK, track_row(mine, their_call, "internal", "c" * 64))


# ===========================================================================
# 2. Дверь сметания телефонии — продуктовым путём
# ===========================================================================


async def test_the_door_names_the_contours_with_telephony_work_and_nobody_else(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: list[uuid.UUID]
) -> None:
    """Дверь называет контуры, у которых есть работа сметания, — ролью приложения БЕЗ GUC.

    Спрашивается ПРОДУКТОВЫМ путём (``cli._telephony_sweep_tenants``: транзакция нулевого
    тенанта, один вызов двери; форма ``test_import_sweep.py``). Четыре контура:

    * ожидание записи старше срока ожидания — назван;
    * запись старше срока хранения строки телефонии, АТС у контура НЕТ — назван (это и есть
      клауза ``D-09-28``: контур без приёмника сметается так же, как с ним);
    * свежий звонок и свежая запись — не назван;
    * просроченное ожидание у контура с надгробием — не назван.
    """
    waiting, expired, fresh, tombstoned = tenants
    now = datetime.now(UTC)
    plant_call(owner, waiting, started_at=now - RECORDING_WAIT - timedelta(minutes=1))
    configure(owner, expired, days=RETENTION_DAYS)
    plant_call(
        owner,
        expired,
        started_at=now - timedelta(days=RETENTION_DAYS + 1),
        state="done",
        recording_sha256="d" * 64,
    )
    configure(owner, fresh, days=RETENTION_DAYS)
    plant_call(owner, fresh, started_at=now)
    plant_call(owner, fresh, started_at=now, state="done", recording_sha256="e" * 64)
    plant_call(owner, tombstoned, started_at=now - RECORDING_WAIT - timedelta(minutes=1))
    owner.execute("update app.tenant set deleted_at = now() where id = %s", (tombstoned,))

    listed = set(await cli._telephony_sweep_tenants(database, now=now))

    assert waiting in listed, "контур с просроченным ожиданием записи дверью не назван"
    assert expired in listed, (
        "контур без АТС с записью старше срока хранения дверью не назван — D-09-28: срок "
        "хранения у контура без приёмника не исполняется"
    )
    assert fresh not in listed, "контур без работы назван дверью"
    assert tombstoned not in listed, "дверь назвала контур с надгробием"


async def test_the_door_measures_by_the_moments_it_is_given(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: list[uuid.UUID]
) -> None:
    """Оба предиката — по ПЕРЕДАННОМУ моменту, а не по часам базы, и оба конца срока.

    Ожидание: звонок, начавшийся ровно ``RECORDING_WAIT`` назад, назван (граница включена, как
    у ``_EXPIRE_SQL``), начавшийся на секунду позже — нет. Срок хранения: запись старше срока
    на момент прохода названа, а тот же контур с моментом на двое суток раньше — нет.
    """
    waiting, expired = tenants[0], tenants[1]
    now = datetime.now(UTC).replace(microsecond=0)
    plant_call(owner, waiting, started_at=now - RECORDING_WAIT)
    configure(owner, expired, days=RETENTION_DAYS)
    plant_call(
        owner,
        expired,
        started_at=now - timedelta(days=RETENTION_DAYS, hours=1),
        state="done",
        recording_sha256="f" * 64,
    )

    on_time = set(await cli._telephony_sweep_tenants(database, now=now))
    assert {waiting, expired} <= on_time, on_time

    early = set(await cli._telephony_sweep_tenants(database, now=now - timedelta(seconds=1)))
    assert waiting not in early, "ожидание прервано до срока: дверь мерит не переданным моментом"

    earlier = set(await cli._telephony_sweep_tenants(database, now=now - timedelta(days=2)))
    assert expired not in earlier, "срок хранения мерен часами базы, а не моментом прохода"


# ===========================================================================
# 3. Команда присоединяет дорожки; расшифровка читает таблицу
# ===========================================================================

#: Плечи разговора узлов: имена файлов — как их даёт ``MixMonitor`` (замер ``12.1-11``:
#: ``-r`` — клиент, ``-t`` — оператор).
CLIENT_FILE: Final = "corecrm-1773572651.4417-r.wav16"
INTERNAL_FILE: Final = "corecrm-1773572651.4417-t.wav16"


def _track(content_hash: str, side: str, filename: str) -> dict[str, str]:
    return {
        "content_hash": content_hash,
        "side": side,
        "filename": filename,
        "recording_format": "wav16",
    }


class Legs:
    """Звонок с двумя дорожками, присоединёнными одной командой через шину."""

    def __init__(self, call_uuid: uuid.UUID, client: str, internal: str, action_id: int) -> None:
        self.call_uuid = call_uuid
        self.client = client
        self.internal = internal
        self.action_id = action_id


async def attach_two_legs(
    database_: Database, domain_: Domain, root: Path, *, label: bytes = b"call"
) -> Legs:
    """Строка звонка приёмником, байты двух плеч портом, ОДНА команда через шину."""
    call_uuid = await test_call_recording._plant_call(database_, domain_)
    head = test_call_recording.RIFF_HEAD
    client = test_call_recording._stage_bytes(root, domain_.tenant_id, head + label + b"-r")
    internal = test_call_recording._stage_bytes(root, domain_.tenant_id, head + label + b"-t")
    outcome = await CommandBus(database_, documents=FileDocumentStore(root)).execute(
        test_call_recording.attach_command(
            call_uuid,
            client,
            filename=CLIENT_FILE,
            side="client",
            more=(_track(internal, "internal", INTERNAL_FILE),),
        ),
        domain_.actor,
        idempotency_key=f"{client[:24]}-legs",
    )
    assert outcome.outcome == "ok", outcome
    return Legs(call_uuid, client, internal, int(outcome.action_id))


async def tracks_of(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> set[tuple[str, ...]]:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select side, content_hash, filename, recording_format from app.call_track"
            " where call_uuid = %s",
            (str(call_uuid),),
        )
        return {tuple(str(value) for value in row) for row in await cursor.fetchall()}


async def address_of(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> tuple[str, Any, Any]:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select transcript_state, recording_path, recording_sha256 from app.call where id = %s",
            (str(call_uuid),),
        )
        row = await cursor.fetchone()
    assert row is not None, "строка звонка исчезла"
    return str(row[0]), row[1], None if row[2] is None else str(row[2])


async def untracked_addresses(database_: Database, domain_: Domain) -> int:
    """Звонков контура, чей скачиваемый адрес НЕ найден среди его дорожек. Инвариант — 0."""
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select count(*) from app.call as c"
            " where c.recording_sha256 is not null"
            "   and not exists (select 1 from app.call_track as t"
            "                    where t.call_uuid = c.id and t.content_hash = c.recording_sha256)"
        )
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.slow
async def test_one_command_attaches_two_legs_and_the_first_is_the_one_to_download(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Две дорожки — одной командой: обе строки ``app.call_track``, адрес звонка — ПЕРВАЯ.

    ``app.call.recording_sha256`` и ``recording_path`` — дорожка, которую скачивает человек
    (контракт P9-11: одна кнопка «Скачать запись»); ``app.call_track`` — все дорожки, включая
    первую. Инвариант «хэш звонка есть среди его дорожек» держит единственный писатель — эта
    команда, обе записи в одной транзакции.
    """
    legs = await attach_two_legs(database, domain, store_root)

    state, path, sha = await address_of(database, domain, legs.call_uuid)
    assert state == STATE_AFTER_ATTACH, state
    assert (sha, path) == (legs.client, CLIENT_FILE), (
        f"адрес звонка — не первая дорожка: {(sha, path)}. Его скачивает человек, и выбирать "
        "между двумя адресами экран не умеет"
    )
    assert await tracks_of(database, domain, legs.call_uuid) == {
        ("client", legs.client, CLIENT_FILE, "wav16"),
        ("internal", legs.internal, INTERNAL_FILE, "wav16"),
    }
    assert await untracked_addresses(database, domain) == 0, (
        "у звонка скачиваемый адрес не найден среди его дорожек: команда записала их порознь"
    )


@pytest.mark.slow
async def test_a_single_leg_is_a_track_too(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Одна дорожка — тоже строка ``app.call_track``: читатели дорожек не ищут «запасной» адрес.

    Иначе расшифровка, сметание и бэкап читали бы два источника адресов — таблицу у звонков
    двух плеч и колонку звонка у одноплечих, — и любой новый читатель знал бы только один.
    """
    call_uuid = await test_call_recording._plant_call(database, domain)
    digest = test_call_recording._stage_bytes(
        store_root, domain.tenant_id, test_call_recording.RIFF_HEAD + b"one-leg"
    )
    outcome = await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        test_call_recording.attach_command(call_uuid, digest, filename=CLIENT_FILE),
        domain.actor,
        idempotency_key=f"{digest[:24]}-one",
    )
    assert outcome.outcome == "ok", outcome
    assert await tracks_of(database, domain, call_uuid) == {
        ("client", digest, CLIENT_FILE, "wav16")
    }
    assert await untracked_addresses(database, domain) == 0


def test_the_tracks_are_refused_on_intake_when_they_cannot_be_two_legs_of_one_call() -> None:
    """Набор дорожек проверяется НА ПРИЁМЕ — один дом набора, отказ видит отправитель.

    Четыре отказа порознь: ни одной дорожки; три (плеч у разговора не больше
    ``transcript.MAX_TRACKS``); две с одной стороной; сторона не из ``CALL_SIDES``. Без
    проверки на приёме два ``client`` доехали бы до уникального ключа таблицы — отказом
    базы посреди команды, а не названной причиной.
    """
    call_uuid = uuid.uuid4()
    one, two, three = "a" * 64, "b" * 64, "c" * 64
    bodies: dict[str, list[dict[str, str]]] = {
        "ни одной": [],
        "три": [
            _track(one, "client", "1.wav16"),
            _track(two, "internal", "2.wav16"),
            _track(three, "client", "3.wav16"),
        ],
        "одна сторона дважды": [
            _track(one, "client", "1.wav16"),
            _track(two, "client", "2.wav16"),
        ],
        "сторона не из двух": [_track(one, "unknown", "1.wav16")],
    }
    accepted = []
    for name, tracks in bodies.items():
        try:
            AttachCallRecording.model_validate({"call_uuid": call_uuid, "tracks": tracks})
        except ValidationError:
            continue
        accepted.append(name)
    assert not accepted, f"приняты наборы дорожек, которые не могут быть плечами: {accepted}"
    AttachCallRecording.model_validate(
        {
            "call_uuid": call_uuid,
            "tracks": [_track(one, "client", "1.wav16"), _track(two, "internal", "2.wav16")],
        }
    )


@pytest.mark.slow
async def test_a_second_leg_without_bytes_refuses_the_whole_attachment(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Байт второго плеча нет в хранилище контура — отказ ВСЕЙ команде, ни одной строки.

    Половина присоединения хуже отказа: звонок ушёл бы в очередь расшифровки с адресом,
    по которому байтов нет, и расшифровка второго плеча упала бы фоном, где отказ не видит
    никто.
    """
    call_uuid = await test_call_recording._plant_call(database, domain)
    client = test_call_recording._stage_bytes(
        store_root, domain.tenant_id, test_call_recording.RIFF_HEAD + b"only-client"
    )
    missing = "9" * 64
    with pytest.raises(BytesNotStaged):
        await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
            test_call_recording.attach_command(
                call_uuid,
                client,
                filename=CLIENT_FILE,
                more=(_track(missing, "internal", INTERNAL_FILE),),
            ),
            domain.actor,
            idempotency_key=f"{client[:24]}-half",
        )
    state, path, sha = await address_of(database, domain, call_uuid)
    assert (state, path, sha) == (STATE_WHILE_WAITING, None, None), (state, path, sha)
    assert await tracks_of(database, domain, call_uuid) == set()


@pytest.mark.slow
async def test_the_transcription_takes_both_legs_from_the_table(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Расшифровка берёт дорожки ИЗ ТАБЛИЦЫ — обе, порядком сторон, парой «адрес, сторона».

    Прежний источник — параметры действия в бессрочном журнале — нёс одну дорожку, и второе
    плечо до воркера не доезжало (``D-09-14``, ``sides = 1``).
    """
    legs = await attach_two_legs(database, domain, store_root)
    trigger = stt_consumer.SttTrigger(
        tenant_id=domain.tenant_id, call_uuid=legs.call_uuid, action_id=legs.action_id
    )
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        tracks = await stt_consumer._tracks_of(uow, trigger)
    assert tracks == ((legs.client, "client"), (legs.internal, "internal")), tracks


@pytest.mark.slow
async def test_the_reverse_diff_of_the_attachment_takes_both_tracks_away(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Откат команды механический: аудит дорожек снимает обе строки, звонок возвращается.

    ``REVERSIBLE`` без ``@compensates`` держится тем, что у каждой тронутой строки есть образ
    в ``audit.change_log``: ``op = 'U'`` у звонка и ``op = 'I'`` у каждой дорожки. Без
    триггера на ``app.call_track`` откат вернул бы звонок в «Запись ещё не пришла» и оставил
    бы ему две дорожки — расшифровка и сметание читали бы адреса звонка без записи.
    """
    legs = await attach_two_legs(database, domain, store_root)

    async with database.unit_of_work(domain.actor) as uow:
        changes = await apply_reverse_diff(uow, ActionId(legs.action_id))
    assert changes == 3, f"образов у действия {changes}, а тронуто три строки: звонок и две дорожки"
    assert await tracks_of(database, domain, legs.call_uuid) == set(), "дорожки пережили откат"
    state, path, sha = await address_of(database, domain, legs.call_uuid)
    assert (state, path, sha) == (STATE_WHILE_WAITING, None, None), (state, path, sha)


# ===========================================================================
# 4. Срок хранения снимает ОБЕ дорожки
# ===========================================================================


@pytest.mark.slow
async def test_retention_takes_both_legs_off_the_volume_and_the_rows(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Звонок двух дорожек старше срока: оба файла сняты, обе строки сняты, адрес погашен.

    Обе половины узла несущие: «сначала есть» (оба файла по ``path_for(тенант, хэш)``, две
    строки) и «потом нет». Число оставшихся файлов печатается: сметание, знающее только адрес
    звонка, оставляет ровно ОДИН — файл второго плеча, переживший срок хранения молча.
    """
    await test_recording_retention.configure(database, domain, retention_days=RETENTION_DAYS)
    legs = await attach_two_legs(database, domain, store_root, label=b"retention")
    hashes = (legs.client, legs.internal)

    def left() -> list[str]:
        return [
            digest
            for digest in hashes
            if (store_root / path_for(domain.tenant_id, digest)).exists()
        ]

    assert left() == list(hashes), "байтов нет — узел холост"
    assert len(await tracks_of(database, domain, legs.call_uuid)) == 2

    test_recording_retention.age_the_call(migrated_db, legs.call_uuid, days=RETENTION_DAYS + 1)
    store = FileDocumentStore(store_root)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        erased = await erase_expired_recordings(uow, store, now=None)

    assert not left(), (
        f"после сметания по сроку хранения осталось файлов {len(left())} из {len(hashes)}: "
        "дорожка, которую сметание не видит, переживает срок хранения молча (152-ФЗ)"
    )
    assert await tracks_of(database, domain, legs.call_uuid) == set(), "строки дорожек остались"
    state, path, sha = await address_of(database, domain, legs.call_uuid)
    assert (state, path, sha) == (STATE_AFTER_DELETION, None, None), (state, path, sha)
    assert [(item.files_removed, item.tracks_removed) for item in erased] == [(2, 2)], erased


# ===========================================================================
# 5. Бэкап и перенос раскладки видят ОБЕ дорожки (D-12.1-16)
# ===========================================================================


@pytest.fixture
def volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Корень тома документов узла — переменной окружения, как в поставке."""
    root = tmp_path / "documents"
    root.mkdir()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


#: Контур и два плеча узла снимка: байты — по ``path_for(тенант, хэш)``.
SNAPSHOT_TENANT: Final = uuid.UUID("3c3c3c3c-0000-4000-8000-0000000000c3")
SNAPSHOT_LEGS: Final = tuple(
    (data, hashlib.sha256(data).hexdigest())
    for data in (b"RIFF----WAVEfmt snapshot-r", b"RIFF----WAVEfmt snapshot-t")
)


def _lay_two_leg_call(conn: psycopg.Connection[Any]) -> None:
    """Звонок двух дорожек — владельцем, без приёмника и команды (их держат узлы выше)."""
    (_, client), (_, internal) = SNAPSHOT_LEGS
    call_uuid = uuid.uuid4()
    with conn.transaction():
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (SNAPSHOT_TENANT, f"legs-{SNAPSHOT_TENANT.hex[:8]}", "Снимок двух плеч"),
        )
        conn.execute(
            "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
            " transcript_state, recording_path, recording_sha256)"
            " values (%s, %s, 'call-legs', 'in', '+70000000000', now(), 'queued', %s, %s)",
            (call_uuid, SNAPSHOT_TENANT, CLIENT_FILE, client),
        )
        for side, digest, filename in (
            ("client", client, CLIENT_FILE),
            ("internal", internal, INTERNAL_FILE),
        ):
            conn.execute(
                _INSERT_TRACK,
                (uuid.uuid4(), SNAPSHOT_TENANT, call_uuid, side, digest, "wav16", filename),
            )


@pytest.mark.slow
def test_a_two_leg_call_enters_the_snapshot_with_both_legs(
    database_url: str, volume: Path, tmp_path: Path
) -> None:
    """``D-12.1-16``: строка записей звонков бэкапа считает ОБЕ дорожки двухплечего звонка.

    Запрос ссылок бэкапа (``cli._REFERENCED_BYTES_SQL``) — тот же, что у ``storage relayout``.
    Знай он одну колонку ``app.call.recording_sha256``, строка вывода занижала бы число адресов
    (1 вместо 2), а перенос раскладки оставлял бы второе плечо сиротой.
    """
    from tests.integration.test_backup_restore import _run_cli
    from tests.integration.test_storage_relayout import _throwaway

    for data, digest in SNAPSHOT_LEGS:
        target = volume / path_for(SNAPSHOT_TENANT, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    with _throwaway(database_url, _lay_two_leg_call) as owner_url:
        code, out = _run_cli(
            ["--database-url", owner_url, "backup", "--out", str(tmp_path / "snapshot")]
        )
    print(out)
    assert code == 0, out
    found = re.search(r"backup: записи звонков — адресов в базе (\d+), байты в томе у (\d+)", out)
    assert found is not None, out
    assert (int(found.group(1)), int(found.group(2))) == (2, 2), (
        f"строка записей звонков: адресов {found.group(1)}, байты у {found.group(2)} — "
        "бэкап видит не обе дорожки двухплечего звонка"
    )


# ===========================================================================
# 4. Обратное заполнение ревизии ``0049`` (``D-12.1-29``, поправка координатора к ``12.1-14``)
# ===========================================================================

#: Ревизия ДО дорожек: узел откатывает к ней, кладёт звонки «по-старому» и поднимает голову.
BEFORE_TRACKS: Final = "0048_telephony_pbx"

#: Адреса байтов звонков, присоединённых до ``0049``. Байты узлу не нужны: заполнение переносит
#: АДРЕС, а расшифровку исполняет двойник распознавания, читающий только сторону.
OLD_COMMAND_HASH: Final = hashlib.sha256(b"attached-by-the-old-command").hexdigest()
SEED_LIKE_HASH: Final = hashlib.sha256(b"seed-like-address").hexdigest()
T_LEG_HASH: Final = hashlib.sha256(b"t-leg-by-name").hexdigest()
DELETED_HASH: Final = hashlib.sha256(b"deleted-by-retention").hexdigest()

#: Имя файла у звонка прежней команды — с буквой ``-r``. Сторона в параметрах действия —
#: ``internal``: узел различает «сторона из журнала» и «сторона из имени», и журнал главнее.
OLD_COMMAND_FILE: Final = "1773572651.4417-r.wav16"


def _old_style_call(
    owner_: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    state: str,
    recording_path: str | None,
    recording_sha256: str | None,
) -> uuid.UUID:
    """Звонок схемы ``0048``: адрес записи — только колонками ``app.call``, дорожек нет."""
    call_uuid = uuid.uuid4()
    owner_.execute(
        "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
        " transcript_state, recording_path, recording_sha256)"
        " values (%s, %s, %s, 'in', '+70000000000', now() - interval '1 day', %s, %s, %s)",
        (
            call_uuid,
            tenant_id,
            f"old-{call_uuid.hex[:12]}",
            state,
            recording_path,
            recording_sha256,
        ),
    )
    return call_uuid


def _old_attach_action(
    owner_: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, call_uuid: uuid.UUID
) -> int:
    """Строка журнала прежней команды ``call.attach_recording`` — плоские поля, без ``tracks``.

    Форма параметров — команда планов ``09-09``…``12.1-07`` (поле ``side`` завёл ``09-09``).
    """
    params = {
        "call_uuid": str(call_uuid),
        "content_hash": OLD_COMMAND_HASH,
        "filename": OLD_COMMAND_FILE,
        "recording_format": "wav16",
        "side": "internal",
    }
    row = owner_.execute(
        "insert into app.action_log (tenant_id, actor_kind, actor_id, command, params,"
        " subject_kind, subject_id, reversibility, idempotency_key, outcome, finished_at)"
        " values (%s, 'human', %s, %s, %s::jsonb, 'call', %s, 'reversible', %s, 'ok', now())"
        " returning id",
        (
            tenant_id,
            uuid.uuid4(),
            AttachCallRecording.Meta.name,
            json.dumps(params),
            call_uuid,
            f"old-{call_uuid.hex[:16]}",
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.slow
async def test_a_call_attached_before_0049_gets_its_track_from_the_upgrade_and_is_transcribed(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    domain: Domain,
) -> None:
    """``D-12.1-29``: звонок, присоединённый до ``0049``, после ``upgrade`` имеет дорожку.

    Без заполнения расшифровка такого звонка, стоявшего в ``queued`` в момент обновления, читала
    НОЛЬ дорожек и ставила ``failed`` с причиной ``recording-address-absent``. Пять звонков, пять
    правил — каждое утверждено своим звонком:

    * прежняя команда — сторона и формат из параметров её успешного действия (журнал главнее
      буквы в имени файла);
    * сидовая форма имени без буквы плеча — первая, скачиваемая дорожка: по замеру ``12.1-11``
      это ``-r``, то есть клиент; формат — по расширению;
    * буква ``-t`` в имени без строки журнала — оператор (замер ``12.1-11``);
    * запись, удалённая по сроку хранения, — дорожки НЕ получает: байтов у неё нет;
    * звонок без адреса — тоже.
    """
    from alembic import command

    from tests.integration import test_call_pipeline, test_stt_consumer

    tenant_id = domain.tenant_id
    cfg = cli._alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_TRACKS)
        old = _old_style_call(
            owner,
            tenant_id,
            state=STATE_AFTER_ATTACH,
            recording_path=OLD_COMMAND_FILE,
            recording_sha256=OLD_COMMAND_HASH,
        )
        action_id = _old_attach_action(owner, tenant_id, old)
        seed_like = _old_style_call(
            owner,
            tenant_id,
            state="done",
            recording_path="0a1b2c3d4e5f-0001.wav",
            recording_sha256=SEED_LIKE_HASH,
        )
        t_leg = _old_style_call(
            owner,
            tenant_id,
            state="done",
            recording_path="corecrm-1795841245.0-t.wav16",
            recording_sha256=T_LEG_HASH,
        )
        deleted = _old_style_call(
            owner,
            tenant_id,
            state=STATE_AFTER_DELETION,
            recording_path="gone.wav16",
            recording_sha256=DELETED_HASH,
        )
        bare = _old_style_call(
            owner, tenant_id, state=STATE_WHILE_WAITING, recording_path=None, recording_sha256=None
        )
    finally:
        command.upgrade(cfg, "head")

    found = {
        uuid.UUID(str(row[0])): tuple(str(value) for value in row[1:])
        for row in owner.execute(
            "select call_uuid, side, content_hash, recording_format, filename from app.call_track"
            " where tenant_id = %s",
            (tenant_id,),
        ).fetchall()
    }
    assert found == {
        old: ("internal", OLD_COMMAND_HASH, "wav16", OLD_COMMAND_FILE),
        seed_like: ("client", SEED_LIKE_HASH, "wav", "0a1b2c3d4e5f-0001.wav"),
        t_leg: ("internal", T_LEG_HASH, "wav16", "corecrm-1795841245.0-t.wav16"),
    }, (
        f"заполнение дорожек 0049: {found}; удалённая {deleted} и пустая {bare} дорожек иметь "
        "не должны"
    )

    trigger = stt_consumer.SttTrigger(tenant_id=tenant_id, call_uuid=old, action_id=action_id)
    recogniser = test_call_pipeline.GoldenStt(["two-sides-internal-01"])
    outcome = await stt_consumer.transcribe_one(
        trigger, test_stt_consumer.deps_with(database, recogniser)
    )
    assert outcome is stt_consumer.SttOutcome.RECORDED, outcome
    assert recogniser.calls == 1, "распознавание не спрошено: дорожки звонка не нашлись"
    state = owner.execute("select transcript_state from app.call where id = %s", (old,)).fetchone()
    assert state is not None and state[0] == "done", state
