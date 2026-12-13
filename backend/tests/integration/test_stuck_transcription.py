"""Зависшая расшифровка возвращается по МОМЕНТУ ЗАЯВКИ и снова доходит до воркера (кр. 15 § 12.1).

ПРЕДМЕТ, ЧИСЛОМ (``D-09-29``, лечащая половина)
-----------------------------------------------

До плана ``12.1-15`` у правила «зависший звонок возвращается в очередь» были ДВА изъяна, и оба
названы записью ``D-09-29``:

1. **часы — начало разговора, а не заявка.** Колонки с моментом перехода ``queued`` →
   ``transcribing`` в ``app.call`` не было, и порог мерился от ``started_at`` суммой
   ``RECORDING_WAIT + TRANSCRIPTION_WAIT``: свежий звонок, чей процесс убит сразу после заявки,
   висел до 4 ч 45 мин ПОСЛЕ НАЧАЛА РАЗГОВОРА (``T-09-18-06``), а звонок, чья запись приехала
   позже порога, отбирался у ЖИВОГО воркера на первой перевыдаче (``T-09-18-07``, наблюдено
   ``09-18``);
2. **вызывающий — только перевыдача.** Ушло сообщение из стрима — звать возврат некому, и звонок
   остаётся «Расшифровывается» навсегда.

Ревизия ``0050_transcription_claim_moment`` заводит момент заявки и его писателя одной правкой;
возврат мерит от него и в ТОЙ ЖЕ транзакции кладёт в ``app.outbox`` копию события присоединения
(Pitfall 2 исследования фазы: возврат без события оставил бы звонок «В очереди» навсегда —
консюмер расшифровки ждёт сообщения, а не строки). Третий вызывающий — проход ``sweep`` по
времени, не ``_ari_sweep`` (вторая ``D-09-28``).

Файл держит три предмета: правило возврата (функция домена), дверь кросс-тенантного обхода и
процесс ``sweep`` целиком с переписью вызывающих.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.outbox import PUBLIC_EVENTS
from corecrm.app.telephony import recording as recording_module
from corecrm.app.telephony.recording import (
    STATE_AFTER_ATTACH,
    STATE_AFTER_DELETION,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_TRANSCRIBING,
    TRANSCRIPTION_WAIT,
    claim_for_transcription,
    release_stuck_transcription,
)
from tests.boundary import test_delivery_contract as delivery
from tests.integration import (
    test_call_pipeline,
    test_call_recording,
    test_stt_consumer,
    test_telephony_sweep,
)

Domain = test_call_recording.Domain
app_role_url = test_call_recording.app_role_url
database = test_call_recording.database
domain = test_call_recording.domain
store_root = test_call_recording.store_root

attach_a_recording = test_stt_consumer.attach_a_recording
FakeMsg = test_call_pipeline.FakeMsg
GoldenStt = test_call_pipeline.GoldenStt
stt_pass_over = test_call_pipeline.stt_pass_over

pytestmark = [pytest.mark.db]

#: Имя команды присоединения — subject строки outbox и последний сегмент subject NATS.
ATTACH: Final = AttachCallRecording.Meta.name

#: Дорожка золотого набора — та же, что у сквозного узла (``test_call_pipeline``).
TRACK: Final = "one-side-client-01"

#: «Заявка 46 минут назад» плана: на минуту старше порога :data:`TRANSCRIPTION_WAIT`.
STUCK_FOR: Final = TRANSCRIPTION_WAIT + timedelta(minutes=1)

#: «Заявка 10 минут назад» плана: живая работа воркера, отнимать её нельзя.
FRESH_FOR: Final = timedelta(minutes=10)

#: Правило возврата и его модуль-владелец: определение вызовом не является.
RETURN_ENTRY: Final = "release_stuck_transcription"
RETURN_OWNER: Final = "app/telephony/recording.py"

#: Читатель кандидатов прохода — вторая половина массовой операции (``D-09-29``, пункт 1).
STUCK_READER: Final = "stuck_transcriptions"

#: Строка журнала, которой проход называет отказ ТРЕТЬЕЙ работы порознь от двух других.
UNSTICK_FAILED: Final = "sweep.telephony.unstick.failed"
EXPIRE_FAILED: Final = test_telephony_sweep.EXPIRE_FAILED

_sweep_once = test_telephony_sweep._sweep_once
_cli_calls = test_telephony_sweep._cli_calls
_reachable = test_telephony_sweep._reachable
_Journal = test_telephony_sweep._Journal


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[list[uuid.UUID]]:
    """Три голых контура БЕЗ АТС — владельцем. Убирает за собой (форма ``test_call_tracks``)."""
    laid = [uuid.uuid4() for _ in range(3)]
    for tenant_id in laid:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"s-{tenant_id.hex[:12]}", "Узел зависшей расшифровки"),
        )
    yield laid
    for table in ("app.call_track", "app.call", "app.telephony_config"):
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (laid,))
    owner.execute("delete from app.tenant where id = any(%s)", (laid,))


def plant_claimed(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    started_at: datetime,
    claimed_at: datetime,
    state: str = STATE_WHILE_TRANSCRIBING,
) -> uuid.UUID:
    """Строка звонка в заданном состоянии с заданным моментом заявки — ОБСТАНОВКА, владельцем.

    Предмет узлов двери — предфильтр по часам, а не цепочка события ARI: её держат узлы
    правила ниже, где состояние ставит продуктовый ``claim_for_transcription``.
    """
    call_uuid = uuid.uuid4()
    owner.execute(
        "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
        " transcript_state, recording_path, recording_sha256, transcription_claimed_at)"
        " values (%s, %s, %s, 'in', '+70000000000', %s, %s, 'r.wav16', %s, %s)",
        (
            call_uuid,
            tenant_id,
            f"stuck-{call_uuid.hex[:12]}",
            started_at,
            state,
            "a" * 64,
            claimed_at,
        ),
    )
    return call_uuid


async def claimed(database_: Database, domain_: Domain, root: Path) -> tuple[Any, datetime]:
    """Звонок ПРОДУКТОВОЙ цепочкой (событие ARI → шина → outbox) и его ЗАЯВКА — продуктом же.

    Возвращает повод расшифровки и момент заявки, прочитанный у строки: часы базы, а не узла.
    """
    trigger = await attach_a_recording(database_, domain_, root)
    async with database_.unit_of_work(domain_.actor) as conn:
        assert await claim_for_transcription(conn, call_uuid=trigger.call_uuid), (
            "обстановка не собралась: заявка на свежепривязанный звонок не удалась"
        )
    moment = await claim_moment_of(database_, domain_, trigger.call_uuid)
    assert moment is not None, (
        "заявка не записала момент: колонка transcription_claimed_at пуста после "
        "queued → transcribing — возврату по времени мерить нечем"
    )
    return trigger, moment


async def claim_moment_of(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> datetime | None:
    async with database_.unit_of_work(domain_.actor) as conn:
        cursor = await conn.execute(
            "select transcription_claimed_at from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None, "строка звонка исчезла"
    found = row[0]
    assert found is None or isinstance(found, datetime), found
    return found


async def attach_events(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> list[dict[str, Any]]:
    """События присоединения ЭТОГО звонка в ``app.outbox`` — в порядке записи."""
    async with database_.unit_of_work(domain_.actor) as conn:
        cursor = await conn.execute(
            "select payload::text from app.outbox"
            " where tenant_id = %s and subject = %s and payload->>'subject_id' = %s"
            " order by id",
            (str(domain_.tenant_id), ATTACH, str(call_uuid)),
        )
        rows = await cursor.fetchall()
    return [json.loads(str(row[0])) for row in rows]


# ===========================================================================
# 1. Заявка пишет свой момент
# ===========================================================================


@pytest.mark.slow
async def test_the_claim_writes_its_moment_in_the_same_update(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """``queued`` → ``transcribing`` ставит ``transcription_claimed_at`` ТЕМ ЖЕ оператором.

    Момент — часы базы на транзакции заявки: узел берёт окно вокруг заявки по часам процесса
    (одна машина) с запасом в пять секунд, а не точное равенство.
    """
    before = datetime.now(UTC)
    trigger, moment = await claimed(database, domain, store_root)
    after = datetime.now(UTC)
    slack = timedelta(seconds=5)
    assert before - slack <= moment <= after + slack, (
        f"момент заявки {moment} вне окна заявки [{before}, {after}]: колонку пишет не заявка"
    )
    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == (
        STATE_WHILE_TRANSCRIBING
    )


# ===========================================================================
# 2. Возврат по моменту заявки — и событие заново
# ===========================================================================


@pytest.mark.slow
async def test_a_call_claimed_46_minutes_ago_comes_back_and_its_trigger_is_published_again(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Заявка 46 мин назад → ``queued``, момент погашен, ОДНО новое событие — копия присоединения.

    Копия — равенством ВСЕГО payload событию шины: ``action_id`` — исходное присоединение (из
    журнала, а не выдуманное, ``T-12.1-15-03``), ключи — ``per_command_payload`` поверхности.
    Затем событие проходит через консюмер расшифровки ровно так, как его довезёт релей, и звонок
    становится ``done``: «вернулся в очередь» без этого конца был бы зелен и у возврата, после
    которого расшифровка не наступает никогда.
    """
    trigger, moment = await claimed(database, domain, store_root)
    events = await attach_events(database, domain, trigger.call_uuid)
    assert len(events) == 1, f"событий присоединения до возврата: {events}"

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn, call_uuid=trigger.call_uuid, now=moment + STUCK_FOR
        )
    assert released is True, "звонок с заявкой 46 мин назад не вернулся в очередь"
    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == (
        STATE_AFTER_ATTACH
    )
    assert await claim_moment_of(database, domain, trigger.call_uuid) is None, (
        "возврат в очередь оставил момент заявки: в очереди заявки нет"
    )

    events = await attach_events(database, domain, trigger.call_uuid)
    assert len(events) == 2, (
        f"событий присоединения после возврата {len(events)}, а не 2: звонок вернулся в "
        "queued без нового сообщения и застрянет «В очереди» навсегда (Pitfall 2)"
    )
    original, again = events
    assert set(again) == set(PUBLIC_EVENTS["per_command_payload"]), sorted(again)
    assert again == original, (
        f"повторное событие — не копия события присоединения: {again} против {original}"
    )
    assert again["action_id"] == trigger.action_id

    msg = FakeMsg(
        subject=f"corecrm.{domain.tenant_id}.events.{ATTACH}",
        data=json.dumps(again).encode("utf-8"),
    )
    done = await stt_pass_over(msg, database, GoldenStt([TRACK]))
    assert done == 1, "повторное событие не довело звонок до расшифровки"
    assert msg.acks == 1, msg.acks
    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == "done"


@pytest.mark.slow
async def test_a_claim_ten_minutes_old_stays_with_the_worker_even_on_an_old_call(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Заявка 10 мин назад не трогается — даже у звонка, начавшегося полгода назад.

    Звонок фикстуры ARI рождается с ``creationtime`` марта 2026 — то есть ровно случай
    ``T-09-18-07``: по старым часам (``started_at``) он «зависший» с первой секунды заявки, и
    возврат отнял бы его у живого воркера. По моменту заявки — работа идёт.
    """
    trigger, moment = await claimed(database, domain, store_root)

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn, call_uuid=trigger.call_uuid, now=datetime.now(UTC) + FRESH_FOR
        )
    assert released is False, (
        "свежая заявка отобрана у воркера: возврат мерит от начала разговора, а не от заявки "
        "(T-09-18-07) — тот же разговор будет расшифрован дважды"
    )
    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == (
        STATE_WHILE_TRANSCRIBING
    )
    assert await claim_moment_of(database, domain, trigger.call_uuid) == moment
    assert len(await attach_events(database, domain, trigger.call_uuid)) == 1


@pytest.mark.slow
@pytest.mark.parametrize("final", ["done", STATE_AFTER_DELETION])
async def test_a_finished_call_is_never_returned_whatever_its_claim_moment(
    database: Database, domain: Domain, store_root: Path, migrated_db: str, final: str
) -> None:
    """``done`` и ``recording_deleted`` не возвращаются: предикат состояния рядом с предикатом
    времени (``T-12.1-15-01``) — иначе в индекс вернулся бы текст, который контур обязался забыть.

    Состояние сдвигается ВЛАДЕЛЬЦЕМ при старом моменте заявки: предмет — именно предикат
    состояния, и до него узел доходит только если момент уже «просрочен».
    """
    trigger, moment = await claimed(database, domain, store_root)
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        admin.execute(
            "update app.call set transcript_state = %s where id = %s", (final, trigger.call_uuid)
        )

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn, call_uuid=trigger.call_uuid, now=moment + timedelta(days=1)
        )
    assert released is False, f"звонок в {final!r} возвращён в очередь"
    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == final
    assert len(await attach_events(database, domain, trigger.call_uuid)) == 1


@pytest.mark.slow
async def test_a_stuck_call_without_an_attach_action_is_left_where_it_is(
    database: Database, domain: Domain, migrated_db: str
) -> None:
    """Звонок в ``transcribing`` без действия присоединения НЕ возвращается и событие не пишется.

    Так выглядит звонок сида: адрес кладётся мимо шины (``seed/loader.py::write_calls``), заявка
    — продуктовым писателем. Повторить событие присоединения нечем — ``action_id`` взять негде,
    выдумывать его нельзя (``T-12.1-15-03``), а возврат БЕЗ события оставил бы звонок «В очереди»
    навсегда (Pitfall 2) — то есть поменял бы одну вечность на другую молча.
    """
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        call_uuid = plant_claimed(
            admin,
            domain.tenant_id,
            started_at=datetime.now(UTC) - timedelta(hours=6),
            claimed_at=datetime.now(UTC) - STUCK_FOR,
        )

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn, call_uuid=call_uuid, now=datetime.now(UTC)
        )
    assert released is False, "звонок без действия присоединения возвращён — событие выдумано"
    assert await test_stt_consumer.state_of(database, domain, call_uuid) == (
        STATE_WHILE_TRANSCRIBING
    )
    assert await attach_events(database, domain, call_uuid) == []


# ===========================================================================
# 3. Дверь называет контуры по моменту заявки
# ===========================================================================


async def test_the_door_names_a_contour_with_a_stuck_transcription_by_the_claim_moment(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: list[uuid.UUID]
) -> None:
    """Третья ветка двери ``app.telephony_sweep_tenants`` — по ``transcription_claimed_at``.

    Спрашивается ПРОДУКТОВЫМ путём (``cli._telephony_sweep_tenants``: транзакция нулевого
    тенанта, роль приложения). Три контура БЕЗ АТС:

    * заявка 46 мин назад, разговор начался только что — назван (часы — заявка, не разговор);
    * заявка 10 мин назад у разговора шестичасовой давности — не назван (``T-09-18-07``);
    * ``done`` с заявкой суточной давности — не назван (предикат состояния).
    """
    stuck, fresh, finished = tenants
    now = datetime.now(UTC)
    plant_claimed(owner, stuck, started_at=now, claimed_at=now - STUCK_FOR)
    plant_claimed(owner, fresh, started_at=now - timedelta(hours=6), claimed_at=now - FRESH_FOR)
    plant_claimed(owner, finished, started_at=now, claimed_at=now - timedelta(days=1), state="done")

    listed = set(await cli._telephony_sweep_tenants(database, now=now))

    assert stuck in listed, (
        "контур с расшифровкой, зависшей дольше TRANSCRIPTION_WAIT от заявки, дверью не назван: "
        "проход sweep его не обойдёт, и звонок останется «Расшифровывается» навсегда"
    )
    assert fresh not in listed, "дверь мерит от начала разговора, а не от момента заявки"
    assert finished not in listed, "дверь назвала контур, где расшифровка уже кончилась"


# ===========================================================================
# 4. Процесс sweep: третья телефонная работа прохода
# ===========================================================================


def age_the_claim(dsn: str, call_uuid: uuid.UUID, by: timedelta) -> None:
    """Сдвинуть момент заявки в прошлое — ОБСТАНОВКА, ролью владельца.

    Проход ``sweep`` мерит по часам процесса, и ждать сорок шесть минут узел не станет;
    предмет — правило прохода, а не терпение. Заявку ставит продукт, сдвигается только её
    момент.
    """
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(
            "update app.call set transcription_claimed_at = transcription_claimed_at - %s"
            " where id = %s",
            (by, call_uuid),
        )


@pytest.mark.slow
async def test_sweep_once_returns_a_stuck_call_of_a_contour_without_a_pbx_and_publishes_it(
    database: Database,
    domain: Domain,
    store_root: Path,
    migrated_db: str,
    app_role_url: str,
) -> None:
    """``corecrm sweep --once``: звонок контура БЕЗ конфигурации АТС, заявленный 46 мин назад,
    возвращён в ``queued`` и получил событие присоединения заново.

    Контур узла строки ``app.telephony_config`` не имеет вовсе: возврат по времени не зависит
    от приёмника АТС (вторая ``D-09-28`` — то, от чего ``D-09-29`` предостерегает). Проход —
    ПРОДУКТОВОЙ командой ролью приложения (``test_telephony_sweep._sweep_once``).
    """
    trigger, _moment = await claimed(database, domain, store_root)
    age_the_claim(migrated_db, trigger.call_uuid, STUCK_FOR)
    assert len(await attach_events(database, domain, trigger.call_uuid)) == 1

    # Команда — синхронная точка входа со своим `asyncio.run`: из цикла узла её зовут потоком
    # (SIGTERM-обработчик в не главном потоке процесс пропускает сам, `_sweep_serve`).
    assert await asyncio.to_thread(_sweep_once, app_role_url) == 0

    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == (
        STATE_AFTER_ATTACH
    ), (
        "sweep --once не вернул зависшую расшифровку: у правила по-прежнему нет вызывающего "
        "по времени, и звонок, чьё сообщение ушло из стрима, «Расшифровывается» навсегда"
    )
    events = await attach_events(database, domain, trigger.call_uuid)
    assert len(events) == 2 and events[1] == events[0], (
        f"проход вернул звонок без нового события присоединения: {events}"
    )


@pytest.mark.slow
async def test_a_failing_return_does_not_cancel_the_expiry_and_is_named(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenants: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ возврата зависших НЕ уносит перевод ожиданий в ``no_recording`` — эффектом в базе.

    Третья работа — своя транзакция и свой ``try/except`` (форма двух работ ``12.1-13``):
    общий блок сделал бы независимость недостижимой. Отказ назван своей строкой журнала.
    """
    tenant_id = tenants[0]
    waiting = test_telephony_sweep._plant_waiting(owner, tenant_id)

    async def _explode(uow: Any, *, now: Any) -> tuple[uuid.UUID, ...]:
        raise RuntimeError("момент заявки не читается")

    monkeypatch.setattr(recording_module, STUCK_READER, _explode)
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)

    await cli._telephony_sweep_tenant(database, tenant_id, now=datetime.now(UTC))

    state = owner.execute(
        "select transcript_state from app.call where id = %s", (waiting,)
    ).fetchone()
    assert state is not None and state[0] == STATE_AFTER_THE_WAIT, (
        "отказ возврата зависших унёс перевод в «Звонок не записан»: работы связаны одним блоком"
    )
    assert UNSTICK_FAILED in journal.names(), journal.names()


@pytest.mark.slow
async def test_a_failing_expiry_does_not_cancel_the_return_of_a_stuck_call(
    database: Database,
    domain: Domain,
    store_root: Path,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая сторона: отказ перевода ожиданий НЕ уносит возврат зависшей расшифровки."""
    trigger, _moment = await claimed(database, domain, store_root)
    age_the_claim(migrated_db, trigger.call_uuid, STUCK_FOR)

    async def _explode(uow: Any, *, now: Any) -> tuple[uuid.UUID, ...]:
        raise RuntimeError("тенант не виден")

    monkeypatch.setattr(recording_module, "expire_awaiting_recordings", _explode)
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)

    counts = await cli._telephony_sweep_tenant(database, domain.tenant_id, now=datetime.now(UTC))

    assert await test_stt_consumer.state_of(database, domain, trigger.call_uuid) == (
        STATE_AFTER_ATTACH
    ), "отказ перевода ожиданий унёс возврат зависшей расшифровки"
    assert counts == (0, 0, 1), counts
    assert EXPIRE_FAILED in journal.names(), journal.names()
    assert len(await attach_events(database, domain, trigger.call_uuid)) == 2


# ===========================================================================
# 5. Перепись: возврат по времени достижим из sweep и только из него
# ===========================================================================


def test_the_return_by_time_is_reached_from_the_sweep_and_never_from_the_ari_process() -> None:
    """Вызов возврата в ``cli.py`` — РОВНО одна функция, она достижима из главного цикла
    ``sweep`` (``_sweep_cycles``) и недостижима из входа процесса ``ari`` (``_ari_serve``).

    Запись ``D-09-29`` предостерегает дословно: возврат на проходе процесса ``ari`` знал бы
    контуры из перечня АТС, а расшифровка приходит и у контуров без приёмника — вышла бы
    вторая ``D-09-28``. Проба срывом: снять вызов из прохода ``sweep`` — узел красен.
    """
    graph = _cli_calls()
    homes = {name for name, called in graph.items() if RETURN_ENTRY in called}
    assert len(homes) == 1, (
        f"`{RETURN_ENTRY}` зовут функции cli.py: {sorted(homes)} — ожидалась ровно одна, "
        "третья работа прохода sweep"
    )
    home = homes.pop()
    assert home in _reachable(graph, test_telephony_sweep.SWEEP_ROOT), (
        f"`{RETURN_ENTRY}` зовёт `{home}`, а из главного цикла sweep он недостижим: "
        "зависшая расшифровка по времени не возвращается ничем"
    )
    assert home not in _reachable(graph, test_telephony_sweep.ARI_ROOT), (
        f"`{RETURN_ENTRY}` достижим из процесса ari через `{home}`: возврат знал бы только "
        "контуры с настроенной АТС — вторая D-09-28"
    )


def test_the_census_of_the_return_sees_the_redelivery_caller() -> None:
    """Канарейка прибора: перепись видит ПРЕЖНЕГО вызывающего — перевыдачу консюмера.

    Без неё узел «вызывающих ровно два» в контракте поставки зелен у прибора, который
    находит что угодно, кроме вызовов.
    """
    callers = delivery.product_callers(RETURN_ENTRY, owner=RETURN_OWNER)
    assert callers.get("adapters/stt_consumer.py") == 1, callers
