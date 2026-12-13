"""Процесс ``ari`` забирает запись разговора, присоединяет её и снимает копию на АТС (кр. 5 § 12.1).

ПРЕДМЕТ
-------

До плана ``12.1-14`` байты записи в контур не приезжали ничем: команда ``call.attach_recording``
их ждала, а производителя у них не было (``D-09-17``, ``D-09-18``). Теперь процесс ``ari`` сам
опрашивает АТС контура HTTP GET хранимой записи (адаптер ``adapters/ari_http.py``), кладёт байты в
хранилище контура со счётом sha256 по мере чтения и присоединяет их командой шины от системного
актора с одним правом ``call:update``. Копия на АТС снимается ТОЛЬКО после проверенного
присоединения — sha256 байтов в хранилище равен скачанному, и дорожка с этим хэшем есть у звонка,
— и только у контура, не выключившего удаление (``keep_copy_on_pbx``).

Узлы идут против настоящего Postgres (testcontainers) и поддельного ARI через шов транспорта
``httpx.MockTransport``: 404, пока «post-process не перенёс файл», затем 200 — форма, замеренная
спайком ``12.1-11`` на настоящем Asterisk. Живую АТС узел ``pbx`` берёт в
``test_pbx_recording_fetch.py``.

Сюда же — шов ``D-12.1-23``: с подпиской продукта ``ChannelDestroyed`` не приходит, если процесс
не подписался на канал сам; подписку процесс ставит задачей, а не ожиданием внутри диспетчера
(ответ на команду читает тот же цикл, что событие).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest

from corecrm import cli
from corecrm.adapters import ari_http
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.documents.storage import path_for
from corecrm.app.telephony import fetch
from corecrm.app.telephony.recording import DELIVERY_WAIT, STATE_AFTER_ATTACH
from tests.integration import test_call_recording, test_rls
from tests.integration.test_ari_client import PASSWORD, USERNAME, Recorder, leaks_of

app_role_url = test_rls.app_role_url
database = test_rls.database
store_root = test_call_recording.store_root
call_domain = test_call_recording.domain
Domain = test_call_recording.Domain

pytestmark = [pytest.mark.db]

LINKEDID: Final = test_call_recording.CONVERSATION_KEY
NAMES: Final = {track.leg: track.name for track in fetch.track_names(LINKEDID)}
CLIENT_BYTES: Final = test_call_recording.RIFF_HEAD + b"client-leg-" + bytes(range(200)) * 8
OPERATOR_BYTES: Final = test_call_recording.RIFF_HEAD + b"operator-leg-" + bytes(range(200)) * 8
BODIES: Final = {NAMES["r"]: CLIENT_BYTES, NAMES["t"]: OPERATOR_BYTES}

#: Второй разговор того же контура — свой ``linkedid``, свои имена на АТС и свои байты
#: (``D-12.1-34``: в одном проходе повтора — копии, оставленные по политике, и прерванное снятие).
SECOND_LINKEDID: Final = "1773572651.4418"
SECOND_NAMES: Final = {track.leg: track.name for track in fetch.track_names(SECOND_LINKEDID)}
SECOND_BODIES: Final = {
    SECOND_NAMES["r"]: test_call_recording.RIFF_HEAD + b"second-client-" + bytes(range(150)) * 8,
    SECOND_NAMES["t"]: test_call_recording.RIFF_HEAD + b"second-operator-" + bytes(range(150)) * 8,
}


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


class FakeAri:
    """Хранимые записи АТС: ``absent`` опросов метаданных отвечают 404, потом 200.

    Состояние — по имени записи: «post-process ещё не перенёс файл» живёт у каждого плеча своё.
    Байты, ``DELETE`` и все обращения запоминаются — узел считает их, а не верит процессу.
    """

    def __init__(self, bodies: dict[str, bytes], *, absent: int = 0) -> None:
        self.bodies = dict(bodies)
        self.absent = {name: absent for name in bodies}
        self.deleted: list[str] = []
        self.seen: list[tuple[str, str]] = []
        self.failing: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append((request.method, path))
        if self.failing:
            return httpx.Response(self.failing.pop(0))
        prefix = f"{ari_http.STORED_PATH}/"
        assert path.startswith(prefix), path
        rest = path[len(prefix) :]
        name, _, tail = rest.partition("/")
        if name not in self.bodies or name in self.deleted:
            return httpx.Response(404, json={"message": "Recording not found"})
        if request.method == "DELETE":
            self.deleted.append(name)
            return httpx.Response(204)
        if tail == "file":
            if self.absent[name] > 0:
                return httpx.Response(404, json={"message": "Recording not found"})
            return httpx.Response(200, content=self.bodies[name])
        if self.absent[name] > 0:
            self.absent[name] -= 1
            return httpx.Response(404, json={"message": "Recording not found"})
        return httpx.Response(200, json={"name": name, "format": "wav16"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class Pauses:
    """Пауза расписания без ожидания: число записывается, время не тратится."""

    def __init__(self) -> None:
        self.taken: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.taken.append(seconds)


class LyingStore(FileDocumentStore):
    """Хранилище, кладущее под адрес хэша ДРУГИЕ байты — проба сверки перед удалением копии."""

    def put(self, tenant_id: uuid.UUID, temp_path: Path, content_hash: str) -> None:
        temp_path.write_bytes(b"not the recording that was downloaded")
        super().put(tenant_id, temp_path, content_hash)


@pytest.fixture
def password_file(tmp_path: Path) -> Path:
    secret = tmp_path / "ari_password"
    secret.write_text(f"{PASSWORD}\n", encoding="utf-8")
    return secret


@pytest.fixture
async def domain(call_domain: Domain, migrated_db: str) -> AsyncIterator[Domain]:
    """Контур звонка; строки журнала контура убираются ДО уборки тенанта (внешний ключ ``0044``)."""
    yield call_domain
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        owner.execute(
            "delete from app.contour_error where tenant_id = %s", (call_domain.tenant_id,)
        )


def pbx_row(domain_: Domain, password_file_: Path, *, keep_copy: bool = False) -> Any:
    """АТС контура строкой перечня — в памяти: путь пароля узла — файл ``tmp_path``."""
    return cli._PbxRow(
        tenant_id=domain_.tenant_id,
        host="127.0.0.1",
        port=8088,
        app="corecrm-telephony",
        username=USERNAME,
        password_file=str(password_file_),
        keep_copy_on_pbx=keep_copy,
    )


async def awaiting_call(database_: Database, domain_: Domain) -> tuple[Any, datetime]:
    """Звонок приёмником (``StasisStart``) и его строка ожидания — продуктовой выборкой."""
    from corecrm.app.telephony.recording import awaiting_calls

    call_uuid = await test_call_recording._plant_call(database_, domain_)
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        found = [call for call in await awaiting_calls(uow) if call.call_uuid == call_uuid]
    assert len(found) == 1, f"звонок {call_uuid} не виден выборкой ожидания: {found}"
    return found[0], found[0].started_at


async def second_awaiting_call(database_: Database, domain_: Domain) -> tuple[Any, datetime]:
    """Второй звонок контура ТОЙ ЖЕ продуктовой цепочкой — событие ``StasisStart`` с другим
    ``linkedid`` и каналом (:data:`SECOND_LINKEDID`); строка ожидания — продуктовой выборкой."""
    from corecrm.app.telephony.ingest import record_call_event
    from corecrm.app.telephony.recording import awaiting_calls

    event = json.loads(
        (test_call_recording.FIXTURES / "stasis_start_leg_a.json").read_text("utf-8")
    )
    event["channel"]["id"] = SECOND_LINKEDID
    event["channel"]["channelvars"]["CHANNEL(linkedid)"] = SECOND_LINKEDID
    async with database_.unit_of_work(domain_.actor) as conn:
        recorded = await record_call_event(conn, tenant_id=domain_.tenant_id, event=event)
    assert recorded is not None and recorded.call_id == SECOND_LINKEDID, recorded
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        found = [
            call for call in await awaiting_calls(uow) if call.call_uuid == recorded.call_row_id
        ]
    assert len(found) == 1, f"второй звонок не виден выборкой ожидания: {found}"
    return found[0], found[0].started_at


def clock_at(moment: datetime) -> Any:
    return lambda: moment


def owner_rows(dsn: str, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as owner:
        return [tuple(row) for row in owner.execute(sql, params).fetchall()]


def tracks_of(dsn: str, call_uuid: uuid.UUID) -> dict[str, str]:
    return {
        str(side): str(digest)
        for side, digest in owner_rows(
            dsn, "select side, content_hash from app.call_track where call_uuid = %s", call_uuid
        )
    }


def copies_removed(dsn: str, call_uuid: uuid.UUID) -> dict[str, bool]:
    """Сторона дорожки → подтверждено ли снятие её копии на АТС (``D-12.1-31``)."""
    return {
        str(side): removed is not None
        for side, removed in owner_rows(
            dsn,
            "select side, pbx_copy_removed_at from app.call_track where call_uuid = %s",
            call_uuid,
        )
    }


def copies_kept(dsn: str, call_uuid: uuid.UUID) -> dict[str, bool]:
    """Сторона дорожки → оставлена ли её копия на АТС ПО ПОЛИТИКЕ контура (``D-12.1-34``)."""
    return {
        str(side): kept is not None
        for side, kept in owner_rows(
            dsn,
            "select side, pbx_copy_kept_at from app.call_track where call_uuid = %s",
            call_uuid,
        )
    }


def journal_codes(dsn: str, tenant_id: uuid.UUID) -> list[str]:
    return [
        str(row[0])
        for row in owner_rows(
            dsn,
            "select code from app.contour_error where tenant_id = %s and component = 'ari'"
            " order by occurred_at",
            tenant_id,
        )
    ]


def state_of(dsn: str, call_uuid: uuid.UUID) -> str:
    rows = owner_rows(dsn, "select transcript_state from app.call where id = %s", call_uuid)
    assert rows, "строка звонка исчезла"
    return str(rows[0][0])


# ---------------------------------------------------------------------------
# 1. Забор: 404, 404, 200 — две дорожки, файлы по адресу, копии сняты
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_the_process_waits_for_the_move_takes_both_legs_attaches_and_deletes_the_copies(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
) -> None:
    ari = FakeAri(BODIES, absent=2)
    pauses = Pauses()
    call, started = await awaiting_call(database, domain)

    outcome = await cli._ari_fetch_call(
        database,
        pbx_row(domain, password_file),
        call,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=pauses,
        clock=clock_at(started + timedelta(minutes=1)),
    )

    assert outcome is cli._FetchOutcome.ATTACHED, outcome
    assert pauses.taken == [0.5, 1.0], f"расписание опроса: {pauses.taken}"
    assert state_of(migrated_db, call.call_uuid) == STATE_AFTER_ATTACH
    client_hash = hashlib.sha256(CLIENT_BYTES).hexdigest()
    operator_hash = hashlib.sha256(OPERATOR_BYTES).hexdigest()
    assert tracks_of(migrated_db, call.call_uuid) == {
        "client": client_hash,
        "internal": operator_hash,
    }
    downloadable = owner_rows(
        migrated_db, "select recording_sha256 from app.call where id = %s", call.call_uuid
    )
    assert downloadable == [(client_hash,)], "скачиваемая дорожка — не клиентская (-r)"
    for digest, data in ((client_hash, CLIENT_BYTES), (operator_hash, OPERATOR_BYTES)):
        stored = store_root / path_for(domain.tenant_id, digest)
        assert stored.read_bytes() == data, f"байты {digest[:12]} не по адресу path_for"
    assert ari.deleted == [NAMES["r"], NAMES["t"]], f"копии на АТС: {ari.deleted}"
    assert copies_removed(migrated_db, call.call_uuid) == {"client": True, "internal": True}, (
        "снятие копий на АТС не записано: перезапущенный процесс снимал бы их снова (D-12.1-31)"
    )
    assert journal_codes(migrated_db, domain.tenant_id) == []


@pytest.mark.slow
async def test_a_contour_that_keeps_the_copy_on_the_pbx_gets_no_delete(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
) -> None:
    ari = FakeAri(BODIES)
    call, started = await awaiting_call(database, domain)
    outcome = await cli._ari_fetch_call(
        database,
        pbx_row(domain, password_file, keep_copy=True),
        call,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock_at(started + timedelta(minutes=1)),
    )
    assert outcome is cli._FetchOutcome.ATTACHED, outcome
    assert len(tracks_of(migrated_db, call.call_uuid)) == 2
    assert ari.deleted == [], f"keep_copy_on_pbx = true, а копии сняты: {ari.deleted}"
    assert not [method for method, _path in ari.seen if method == "DELETE"]
    assert copies_removed(migrated_db, call.call_uuid) == {"client": False, "internal": False}
    assert copies_kept(migrated_db, call.call_uuid) == {"client": True, "internal": True}, (
        "копия, оставленная на АТС по политике контура, не помечена: выключение политики сняло "
        "бы её повтором вместе с новыми (D-12.1-34)"
    )


@pytest.mark.slow
async def test_the_copy_stays_on_the_pbx_when_the_stored_bytes_are_not_the_downloaded_ones(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
) -> None:
    """Сверка ПЕРЕД удалением: в хранилище не те байты — копия на АТС остаётся, строка журнала."""
    ari = FakeAri(BODIES)
    call, started = await awaiting_call(database, domain)
    outcome = await cli._ari_fetch_call(
        database,
        pbx_row(domain, password_file),
        call,
        journal=cli._contour_journal(database),
        store=LyingStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock_at(started + timedelta(minutes=1)),
    )
    assert outcome is cli._FetchOutcome.ATTACHED, outcome
    assert ari.deleted == [], f"копия удалена без проверки присоединённого: {ari.deleted}"
    assert journal_codes(migrated_db, domain.tenant_id) == ["pbx.recording_unverified"] * 2
    assert copies_removed(migrated_db, call.call_uuid) == {"client": False, "internal": False}


# ---------------------------------------------------------------------------
# 1б. Обрыв между присоединением и снятием копии — повтор DELETE (D-12.1-31)
# ---------------------------------------------------------------------------


async def killed_after_the_attachment(
    database_: Database,
    domain_: Domain,
    row: Any,
    store_root_: Path,
    ari: FakeAri,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Забор, убитый МЕЖДУ коммитом присоединения и ``DELETE`` копии — так, как его убьёт SIGTERM.

    Подмена — на имени, которое зовёт забор (``cli._ari_release_copies``): ``CancelledError``
    приходит туда, куда пришла бы отмена задачи на штатном рестарте контейнера. После обрыва
    звонок уже ``queued``, обе дорожки лежат, копии на АТС целы и снятие не подтверждено —
    перечень ждущих звонков (``recording.awaiting_calls``) этот звонок больше не находит.
    """
    call, started = await awaiting_call(database_, domain_)

    async def killed(*_args: Any, **_kwargs: Any) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_ari_release_copies", killed)
        with pytest.raises(asyncio.CancelledError):
            await cli._ari_fetch_call(
                database_,
                row,
                call,
                journal=cli._contour_journal(database_),
                store=FileDocumentStore(store_root_),
                transport=ari.transport,
                pause=Pauses(),
                clock=clock_at(started + timedelta(minutes=1)),
            )
    return call


def restarted(database_: Database, row: Any, store_root_: Path, ari: FakeAri) -> Any:
    """Процесс ``ari`` после перезапуска — новый забор контура с теми же швами."""
    return cli._AriFetcher(
        database_,
        row,
        journal=cli._contour_journal(database_),
        store=FileDocumentStore(store_root_),
        transport=ari.transport,
    )


def deletes(ari: FakeAri) -> list[str]:
    return [path for method, path in ari.seen if method == "DELETE"]


@pytest.mark.slow
async def test_a_process_killed_between_the_attachment_and_the_delete_removes_the_copy_on_restart(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-12.1-31``: копия, оставшаяся после обрыва, снимается повтором — и снятие записано.

    До поправки звонок, ставший ``queued``, перечень ждущих не находил, и копия на АТС у
    контура без ``keep_copy_on_pbx`` оставалась навсегда — срок хранения продукта (152-ФЗ) её
    не снимает. Повтор идёт по ДОРОЖКАМ с неподтверждённым снятием, а второй проход не шлёт
    на АТС ничего: подтверждение — колонка, а не надежда.
    """
    ari = FakeAri(BODIES)
    row = pbx_row(domain, password_file)
    call = await killed_after_the_attachment(database, domain, row, store_root, ari, monkeypatch)
    assert state_of(migrated_db, call.call_uuid) == STATE_AFTER_ATTACH
    assert len(tracks_of(migrated_db, call.call_uuid)) == 2
    assert ari.deleted == [], "обстановка не собралась: копия снята до обрыва"
    assert copies_removed(migrated_db, call.call_uuid) == {"client": False, "internal": False}

    removed = await restarted(database, row, store_root, ari).release_pending()

    assert sorted(ari.deleted) == sorted([NAMES["r"], NAMES["t"]]), (
        f"после перезапуска копии на АТС не сняты: {ari.deleted} — копия, оставшаяся после "
        "обрыва, живёт на АТС навсегда (D-12.1-31)"
    )
    assert removed == 2, removed
    assert copies_removed(migrated_db, call.call_uuid) == {"client": True, "internal": True}

    seen = len(deletes(ari))
    assert await restarted(database, row, store_root, ari).release_pending() == 0
    assert len(deletes(ari)) == seen, "подтверждённое снятие повторено: подтверждение не записано"


@pytest.mark.slow
async def test_the_retry_leaves_the_copy_of_a_contour_that_keeps_it(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``keep_copy_on_pbx = true``: повтор не шлёт ни одного ``DELETE`` и ничего не подтверждает.

    Обрыв — тот же, что выше, но у контура, который хранит записи на АТС сам: решение
    владельца «копия — политика контура», и повтор её не отменяет.
    """
    ari = FakeAri(BODIES)
    keeping = pbx_row(domain, password_file, keep_copy=True)
    call = await killed_after_the_attachment(
        database, domain, keeping, store_root, ari, monkeypatch
    )

    removed = await restarted(database, keeping, store_root, ari).release_pending()

    assert removed == 0, removed
    assert deletes(ari) == [], f"keep_copy_on_pbx = true, а повтор снял копии: {ari.deleted}"
    assert copies_removed(migrated_db, call.call_uuid) == {"client": False, "internal": False}
    # Обрыв пришёлся между присоединением и отметкой «оставлена по политике» — повтор при
    # политике «хранить» доводит ОТМЕТКУ, как при политике «снимать» доводит снятие.
    assert copies_kept(migrated_db, call.call_uuid) == {"client": True, "internal": True}, (
        "повтор при keep_copy_on_pbx = true не довёл отметку прерванного забора: выключение "
        "политики сняло бы эту копию как прерванное снятие (D-12.1-34)"
    )
    switched_off = pbx_row(domain, password_file)
    assert await restarted(database, switched_off, store_root, ari).release_pending() == 0
    assert deletes(ari) == [], f"выключение политики сняло старые копии: {ari.deleted}"


@pytest.mark.slow
async def test_copies_kept_by_policy_survive_switching_it_off_and_an_interrupted_one_is_finished(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-12.1-34``, решение владельца (б) «не трогать старые».

    Звонок A забран, пока контур хранил копии на АТС сам (``keep_copy_on_pbx = true``): копии
    остались и помечены «оставлена по политике». Затем политику выключили, и звонок B забран
    уже под «снимать», но процесс убит между присоединением и ``DELETE``. Перезапуск ``ari``
    под выключенной политикой: повтор доводит ТОЛЬКО прерванное снятие B, копии A на АТС
    целы — выключение политики действует на новые записи, а не на всё, что контур хранил.
    """
    ari = FakeAri({**BODIES, **SECOND_BODIES})
    keeping = pbx_row(domain, password_file, keep_copy=True)
    kept, started = await awaiting_call(database, domain)
    outcome = await cli._ari_fetch_call(
        database,
        keeping,
        kept,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock_at(started + timedelta(minutes=1)),
    )
    assert outcome is cli._FetchOutcome.ATTACHED, outcome
    assert deletes(ari) == [], "обстановка не собралась: копии A сняты при политике «хранить»"

    switched_off = pbx_row(domain, password_file)
    interrupted, started = await second_awaiting_call(database, domain)

    async def killed(*_args: Any, **_kwargs: Any) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_ari_release_copies", killed)
        with pytest.raises(asyncio.CancelledError):
            await cli._ari_fetch_call(
                database,
                switched_off,
                interrupted,
                journal=cli._contour_journal(database),
                store=FileDocumentStore(store_root),
                transport=ari.transport,
                pause=Pauses(),
                clock=clock_at(started + timedelta(minutes=1)),
            )
    assert len(tracks_of(migrated_db, interrupted.call_uuid)) == 2
    assert deletes(ari) == [], "обстановка не собралась: копии B сняты до обрыва"

    removed = await restarted(database, switched_off, store_root, ari).release_pending()

    assert sorted(ari.deleted) == sorted(SECOND_NAMES.values()), (
        f"после выключения политики повтор снял на АТС {sorted(ari.deleted)}, а должен — ровно "
        f"прерванное снятие {sorted(SECOND_NAMES.values())}: копии, оставленные по политике, "
        "не трогаются (D-12.1-34)"
    )
    assert removed == 2, removed
    assert copies_kept(migrated_db, kept.call_uuid) == {"client": True, "internal": True}
    assert copies_removed(migrated_db, kept.call_uuid) == {"client": False, "internal": False}
    assert copies_kept(migrated_db, interrupted.call_uuid) == {
        "client": False,
        "internal": False,
    }
    assert copies_removed(migrated_db, interrupted.call_uuid) == {
        "client": True,
        "internal": True,
    }

    seen = len(deletes(ari))
    assert await restarted(database, switched_off, store_root, ari).release_pending() == 0
    assert len(deletes(ari)) == seen, f"второй проход тронул АТС: {deletes(ari)[seen:]}"


@pytest.mark.slow
async def test_a_copy_already_gone_from_the_pbx_counts_as_removed(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """404 на ``DELETE`` — подтверждение: копии на АТС нет, повторять нечего."""
    ari = FakeAri(BODIES)
    row = pbx_row(domain, password_file)
    call = await killed_after_the_attachment(database, domain, row, store_root, ari, monkeypatch)
    ari.bodies.clear()  # копии сняли на АТС сами (или их сняла прежняя попытка)

    removed = await restarted(database, row, store_root, ari).release_pending()

    assert len(deletes(ari)) == 2, deletes(ari)
    assert removed == 2, removed
    assert copies_removed(migrated_db, call.call_uuid) == {"client": True, "internal": True}, (
        "404 не засчитан подтверждением: повтор будет слать DELETE за отсутствующей копией вечно"
    )
    assert journal_codes(migrated_db, domain.tenant_id) == []


@pytest.mark.slow
async def test_the_retry_keeps_the_copy_when_the_stored_bytes_are_not_the_attached_ones(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Сверка перед повтором — та же, что перед первым снятием: байты в томе ≠ хэшу дорожки —
    копия на АТС остаётся (она может быть последней верной), строка журнала ОДНА на проход."""
    ari = FakeAri(BODIES)
    row = pbx_row(domain, password_file)
    call = await killed_after_the_attachment(database, domain, row, store_root, ari, monkeypatch)
    for digest in tracks_of(migrated_db, call.call_uuid).values():
        (store_root / path_for(domain.tenant_id, digest)).write_bytes(b"the volume lost them")

    removed = await restarted(database, row, store_root, ari).release_pending()

    assert removed == 0, removed
    assert deletes(ari) == [], f"копия снята без сверки байтов в томе: {ari.deleted}"
    assert copies_removed(migrated_db, call.call_uuid) == {"client": False, "internal": False}
    assert journal_codes(migrated_db, domain.tenant_id) == ["pbx.recording_unverified"]


async def test_the_retry_runs_at_start_and_then_on_the_timer() -> None:
    """Повтор — сразу при старте задачи контура и дальше раз в :data:`cli._ARI_COPY_RETRY_SECONDS`;
    отказ прохода — строка журнала процесса, а не смерть таймера."""

    class Stop(Exception):
        pass

    class Fetcher:
        def __init__(self) -> None:
            self.passes = 0

        async def release_pending(self) -> int:
            self.passes += 1
            if self.passes == 2:
                raise RuntimeError("база моргнула")
            return 0

    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 3:
            raise Stop

    fetcher = Fetcher()
    with pytest.raises(Stop):
        await cli._ari_copy_retrying(fetcher, uuid.uuid4(), pause=pause)
    assert fetcher.passes == 3, "первый проход не при старте либо отказ остановил таймер"
    assert pauses == [cli._ARI_COPY_RETRY_SECONDS] * 3, pauses


def test_the_retry_of_the_copies_is_reached_from_the_ari_process() -> None:
    """Таймер повтора поднимает задача АТС контура: он достижим из входа процесса ``ari``."""
    from tests.integration import test_telephony_sweep as sweep

    graph = sweep._cli_calls()
    assert "_ari_copy_retrying" in sweep._reachable(graph, sweep.ARI_ROOT), (
        "повтор снятия копий не достижим из процесса ari: копия после обрыва остаётся навсегда"
    )
    assert "release_pending" in graph["_ari_copy_retrying"], graph["_ari_copy_retrying"]


# ---------------------------------------------------------------------------
# 2. Перезапуск посреди ожидания и одна дорожка к пределу
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_a_restart_between_404_and_200_finds_the_waiting_call_and_finishes_it(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
) -> None:
    ari = FakeAri(BODIES, absent=10_000)
    call, started = await awaiting_call(database, domain)
    row = pbx_row(domain, password_file)
    clock = clock_at(started + timedelta(minutes=1))

    stuck = asyncio.Event()

    async def forever(_seconds: float) -> None:
        stuck.set()
        await asyncio.Event().wait()

    first = cli._AriFetcher(
        database,
        row,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=forever,
        clock=clock,
    )
    await first.scan()
    await asyncio.wait_for(stuck.wait(), timeout=30)
    await first.close()
    assert state_of(migrated_db, call.call_uuid) == "awaiting_recording"
    assert ari.deleted == []

    ari.absent = dict.fromkeys(BODIES, 0)
    second = cli._AriFetcher(
        database,
        row,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock,
    )
    await second.scan()
    await asyncio.wait_for(second.drain(), timeout=60)
    assert state_of(migrated_db, call.call_uuid) == STATE_AFTER_ATTACH
    assert len(tracks_of(migrated_db, call.call_uuid)) == 2
    assert ari.deleted == [NAMES["r"], NAMES["t"]]


@pytest.mark.slow
async def test_one_leg_at_the_deadline_is_attached_alone_and_said_in_the_journal(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
) -> None:
    ari = FakeAri({NAMES["r"]: CLIENT_BYTES})
    call, started = await awaiting_call(database, domain)
    deadline = fetch.call_end(started, None) + DELIVERY_WAIT
    outcome = await cli._ari_fetch_call(
        database,
        pbx_row(domain, password_file),
        call,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock_at(deadline),
    )
    assert outcome is cli._FetchOutcome.ATTACHED_ONE, outcome
    assert tracks_of(migrated_db, call.call_uuid) == {
        "client": hashlib.sha256(CLIENT_BYTES).hexdigest()
    }
    assert journal_codes(migrated_db, domain.tenant_id) == ["pbx.recording_one_track"]
    assert ari.deleted == [NAMES["r"]]


# ---------------------------------------------------------------------------
# 3. Пароль — не в журнале; отказ АТС — строка журнала контура и повтор
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_a_pbx_failure_is_one_journal_row_a_retry_and_no_password_anywhere(
    migrated_db: str,
    database: Database,
    domain: Domain,
    store_root: Path,
    password_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    monkeypatch.setattr(ari_http, "log", recorder)
    ari = FakeAri(BODIES)
    ari.failing = [503, 503, 401]
    call, started = await awaiting_call(database, domain)

    outcome = await cli._ari_fetch_call(
        database,
        pbx_row(domain, password_file),
        call,
        journal=cli._contour_journal(database),
        store=FileDocumentStore(store_root),
        transport=ari.transport,
        pause=Pauses(),
        clock=clock_at(started + timedelta(minutes=1)),
    )
    assert outcome is cli._FetchOutcome.ATTACHED, outcome
    assert journal_codes(migrated_db, domain.tenant_id) == ["pbx.recording_unreachable"], (
        "отказ АТС на забор — ОДНА строка журнала контура на звонок, а не на каждый опрос"
    )
    rendered = recorder.rendered()
    assert leaks_of(rendered, PASSWORD) == [], rendered
    reasons = owner_rows(
        migrated_db, "select reason from app.contour_error where tenant_id = %s", domain.tenant_id
    )
    assert leaks_of(json.dumps(reasons, ensure_ascii=False), PASSWORD) == []
    assert "ari.fetch.attached" in rendered, rendered


# ---------------------------------------------------------------------------
# 4. Конец звонка будит забор; подписка на канал — задачей (D-12.1-23)
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_the_end_of_the_call_wakes_the_fetch_of_that_call(
    database: Database, domain: Domain
) -> None:
    woken: list[uuid.UUID] = []
    bridge = cli._ari_bridge(database, domain.tenant_id, on_finished=woken.append)
    await bridge(test_call_recording._event("stasis_start_leg_a"))
    assert woken == [], "начало звонка забор не будит: записи ещё нет"
    await bridge(test_call_recording._event("channel_destroyed_answered"))
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        cursor = await uow.execute("select id from app.call where call_id = %s", (LINKEDID,))
        rows = await cursor.fetchall()
    assert len(rows) == 1, rows
    assert woken == [uuid.UUID(str(rows[0][0]))], f"конец звонка не разбудил забор: {woken}"


async def test_the_subscription_is_a_task_and_the_event_still_reaches_the_bridge() -> None:
    """``D-12.1-23``: на ``StasisStart`` процесс подписывается на канал — задачей, не ожиданием.

    Ответ на ``RESTRequest`` читает ТОТ ЖЕ цикл, что приносит событие: ожидание ответа внутри
    обработчика события держало бы цикл до таймаута (15 с), и подписка не состоялась бы никогда.
    """
    delivered: list[str] = []
    subscribed: list[str] = []
    released = asyncio.Event()

    async def bridge(event: Any) -> None:
        delivered.append(str(event.get("type")))

    async def subscribe(channel_id: str) -> None:
        await released.wait()
        subscribed.append(channel_id)

    on_event = cli._ari_subscribing(bridge, subscribe, uuid.uuid4())
    start = test_call_recording._event("stasis_start_leg_a")
    await asyncio.wait_for(on_event(start), timeout=2)
    assert delivered == ["StasisStart"], "событие не дошло до моста, пока подписка не ответила"
    assert subscribed == []
    released.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert subscribed == [str(start["channel"]["id"])], subscribed

    await on_event(test_call_recording._event("channel_destroyed_answered"))
    await asyncio.sleep(0)
    assert subscribed == [str(start["channel"]["id"])], "подписка не на StasisStart"


async def test_a_failed_subscription_is_a_log_line_and_not_a_lost_event() -> None:
    recorder = Recorder()
    delivered: list[str] = []

    async def bridge(event: Any) -> None:
        delivered.append(str(event.get("type")))

    async def refused(_channel_id: str) -> None:
        from corecrm.adapters.ari_client import AriRejected

        raise AriRejected("АТС отвергла POST applications/x/subscription: 404")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "log", recorder)
        on_event = cli._ari_subscribing(bridge, refused, uuid.uuid4())
        await on_event(test_call_recording._event("stasis_start_leg_a"))
        for _ in range(3):
            await asyncio.sleep(0)
    assert delivered == ["StasisStart"]
    assert [event for event, _fields in recorder.records] == ["ari.subscribe.failed"], (
        recorder.records
    )


def test_the_subscription_lives_in_the_process_and_not_in_the_dispatcher() -> None:
    """Подписка — в процессе (``cli``), не в ``AriClient``: узел спайка ``12.1-11`` — довод.

    Узел договора ``test_an_app_subscribed_through_stasis_alone_never_sees_channel_destroyed``
    держит поведение АТС для приложения, подписанного только через Stasis. Подписка в
    диспетчере адаптера красила бы его; в процессе — нет, и оба факта живут рядом.
    """
    adapter = (Path(cli.__file__).parent / "adapters" / "ari_client.py").read_text("utf-8")
    entry = Path(cli.__file__).read_text("utf-8")
    assert adapter.count("subscribe_channel(") == 1, "адаптер зовёт подписку сам, а не процесс"
    assert ".subscribe_channel(" in entry, "процесс ari не подписывается на канал"
