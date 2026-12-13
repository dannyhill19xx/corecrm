"""Живая АТС: звонок → конец звонка → продуктовый забор → «Скачать запись» тем же sha256 (кр. 5).

ПРЕДМЕТ
-------

Критерий 5 § Phase 12.1: запись разговора лежит в хранилище контура, а не только её адрес, —
байты приезжают с машины АТС ПРОДУКТОВЫМ путём, и «Скачать запись» отдаёт файл. Узел идёт на
настоящем Asterisk 22.9.0 тестового образа (``pbx_support``, спайк ``12.1-11``) и исполняет ТУ
ЖЕ функцию, что процесс ``ari`` (:func:`corecrm.cli._ari_pbx`): сокет событий с подпиской на
канал, мост в базу контура, забор записи HTTP GET, команду шины, сверку и снятие копии на АТС.
Процесс ``ari`` и compose не поднимаются: учётка — тестовой АТС, пароль — файлом ``tmp_path``.

Что утверждается числами:

* **конец звонка зафиксирован** — ``ChannelDestroyed`` пришёл, потому что процесс подписался на
  канал после ``StasisStart`` (``D-12.1-23``); без подписки (проба ``nosubscribe``) конец не
  дописывается, и забор не будится;
* **запись присоединена** обеими дорожками: ``-r`` — клиент и скачиваемая (замер ``12.1-11``);
* **байты те же**: sha256 тела «Скачать запись» = sha256 файла, закрытого ``MixMonitor`` на АТС
  (свидетель — копия post-process в ``/tmp`` контейнера);
* **копия на АТС удалена** после проверенного присоединения (``GET stored/{name}`` → 404), а у
  контура с ``keep_copy_on_pbx = true`` — сохранена и совпадает с присоединённой.

Пробы срывом — данными (``CORECRM_PBX_PROBE``): ``nomove`` — плечо без переноса post-process,
запись в ARI не появляется, и забор ждёт до предела УЗЛА (продукт ждал бы ``DELIVERY_WAIT``);
``nosubscribe`` — подписка процесса на канал снята.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.ari_client import AriClient
from corecrm.adapters.db.uow import Database
from corecrm.app.documents.storage import path_for
from tests.integration import (
    test_auth,
    test_bus,
    test_document_intake,
    test_rls,
    test_telephony_settings,
)
from tests.pbx_support import (
    ARI_APP,
    ARI_PASSWORD,
    ARI_USER,
    CLIENT_NUMBER,
    Pbx,
    ari_get,
    build_context,
    built_image,
    originate,
    probe,
    recording_name,
    running_pbx,
    witness_sha256,
)

pytestmark = [pytest.mark.pbx, pytest.mark.slow, pytest.mark.db]

Contour = test_auth.Contour
login = test_auth.login
app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_rls.database
store_root = test_document_intake.store_root
client = test_document_intake.client

#: Предел ожидания КОНЦА звонка от ``originate``: звонок ``rec`` — 44,4 с речи и 5 с хвоста.
END_LIMIT_SECONDS: Final = 120.0

#: Предел ожидания присоединения от конца звонка — параметр УЗЛА. Запись видна в ARI через
#: 0,17–0,19 с после конца (замер ``12.1-11``); продукт ждал бы ``DELIVERY_WAIT`` (2 ч).
FETCH_LIMIT_SECONDS: Final = 30.0

#: Предел регистрации приложения Stasis после старта задачи контура.
SOCKET_LIMIT_SECONDS: Final = 30.0

LEGS: Final = ("r", "t")


@dataclass
class Fetched:
    """Что показал звонок, проведённый продуктовым процессом. Узлы утверждают по числам."""

    exten: str
    image_id: str
    call_uuid: uuid.UUID | None = None
    linkedid: str = ""
    client_id: uuid.UUID | None = None
    interaction_id: uuid.UUID | None = None
    duration_ms: int | None = None
    state: str = ""
    recording_sha256: str | None = None
    tracks: dict[str, str] = field(default_factory=dict)
    ended_after: float | None = None
    attached_after_end: float | None = None
    stored_after: dict[str, int] = field(default_factory=dict)
    #: Сторона дорожки → записано ли подтверждение снятия её копии на АТС (``D-12.1-31``).
    copies_removed: dict[str, bool] = field(default_factory=dict)
    #: Сторона дорожки → помечена ли копия «оставлена по политике» контура (``D-12.1-34``).
    copies_kept: dict[str, bool] = field(default_factory=dict)

    def names(self) -> dict[str, str]:
        return {leg: recording_name(self.linkedid, leg) for leg in LEGS}


@pytest.fixture(scope="module")
def pbx(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pbx]:
    """Тестовая АТС на модуль: сборка образа и контейнер; оба удаляются в конце модуля."""
    context = build_context(tmp_path_factory.mktemp("pbx-fetch"))
    with built_image(context) as image_id, running_pbx(image_id) as running:
        yield running


@pytest.fixture
def card(owner: psycopg.Connection[TupleRow], domain: Contour) -> uuid.UUID:
    """Карточка клиента с лицом, чей номер — номер плеч записи тестовой АТС."""
    client_id = seed_client(owner, domain)
    test_telephony_settings.seed_contact(owner, domain, client_id, number=CLIENT_NUMBER)
    return client_id


def _row(pbx: Pbx, domain_: Contour, password_file: Path, *, keep_copy: bool) -> Any:
    password_file.write_text(ARI_PASSWORD, encoding="utf-8")
    return cli._PbxRow(
        tenant_id=domain_.tenant_id,
        host=pbx.host,
        port=pbx.port,
        app=ARI_APP,
        username=ARI_USER,
        password_file=str(password_file),
        keep_copy_on_pbx=keep_copy,
    )


async def _registered(pbx: Pbx) -> None:
    """Приложение Stasis появилось в ARI — сокет процесса поднят."""
    deadline = time.monotonic() + SOCKET_LIMIT_SECONDS
    while time.monotonic() < deadline:
        answer = await asyncio.to_thread(ari_get, pbx, f"applications/{ARI_APP}")
        if answer.status_code == 200:
            return
        await asyncio.sleep(0.25)
    raise AssertionError(f"сокет процесса не поднялся за {SOCKET_LIMIT_SECONDS} с\n{pbx.logs()}")


def _observe(owner_: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, seen: Fetched) -> None:
    row = owner_.execute(
        "select id, call_id, duration_ms, transcript_state, recording_sha256, client_id,"
        " interaction_id from app.call where tenant_id = %s",
        (tenant_id,),
    ).fetchone()
    if row is None:
        return
    seen.call_uuid = uuid.UUID(str(row[0]))
    seen.linkedid = str(row[1])
    seen.duration_ms = None if row[2] is None else int(row[2])
    seen.state = str(row[3])
    seen.recording_sha256 = None if row[4] is None else str(row[4])
    seen.client_id = None if row[5] is None else uuid.UUID(str(row[5]))
    seen.interaction_id = None if row[6] is None else uuid.UUID(str(row[6]))
    seen.tracks = {
        str(side): str(digest)
        for side, digest in owner_.execute(
            "select side, content_hash from app.call_track where call_uuid = %s",
            (seen.call_uuid,),
        ).fetchall()
    }


async def _through_the_process(
    pbx: Pbx,
    database_: Database,
    owner_: psycopg.Connection[TupleRow],
    domain_: Contour,
    password_file: Path,
    *,
    exten: str,
    keep_copy: bool,
) -> Fetched:
    """Звонок ``exten`` через задачу контура процесса ``ari``: конец, затем присоединение."""
    seen = Fetched(exten=exten, image_id=pbx.image_id)
    row = _row(pbx, domain_, password_file, keep_copy=keep_copy)
    task = asyncio.create_task(
        cli._ari_pbx(database_, row, journal=cli._contour_journal(database_))
    )
    try:
        await _registered(pbx)
        started = time.monotonic()
        await asyncio.to_thread(originate, pbx, exten)
        while time.monotonic() - started < END_LIMIT_SECONDS:
            _observe(owner_, domain_.tenant_id, seen)
            if seen.duration_ms is not None:
                seen.ended_after = time.monotonic() - started
                break
            await asyncio.sleep(0.5)
        assert seen.call_uuid is not None, (
            f"звонок {exten} не завёл строку за {END_LIMIT_SECONDS} с\n{pbx.logs()}"
        )
        assert seen.duration_ms is not None, (
            f"конец звонка {exten} не зафиксирован за {END_LIMIT_SECONDS} с: ChannelDestroyed не "
            f"пришёл (D-12.1-23 — процесс подписан на канал?); состояние {seen.state}"
        )
        ended = time.monotonic()
        while time.monotonic() - ended < FETCH_LIMIT_SECONDS:
            _observe(owner_, domain_.tenant_id, seen)
            if seen.state == "queued" and seen.tracks:
                seen.attached_after_end = time.monotonic() - ended
                break
            await asyncio.sleep(0.25)
        assert seen.state == "queued", (
            f"забор не присоединил запись звонка {exten} за {FETCH_LIMIT_SECONDS} с после конца: "
            f"состояние {seen.state}, дорожек {len(seen.tracks)}"
        )
        # Снятие копии идёт ПОСЛЕ присоединения той же задачей — дождаться его исхода.
        for _ in range(int(FETCH_LIMIT_SECONDS / 0.25)):
            seen.stored_after = {
                leg: (
                    await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{name}")
                ).status_code
                for leg, name in seen.names().items()
            }
            # Подтверждение снятия пишется ПОСЛЕ ответа АТС на DELETE (D-12.1-31): ждать и его.
            seen.copies_removed = {
                str(side): bool(removed)
                for side, removed in owner_.execute(
                    "select side, pbx_copy_removed_at is not null from app.call_track"
                    " where call_uuid = %s",
                    (seen.call_uuid,),
                ).fetchall()
            }
            # Отметка «оставлена по политике» пишется той же задачей после присоединения
            # (D-12.1-34): у контура, хранящего копии, ждать её, а не первого опроса.
            seen.copies_kept = {
                str(side): bool(kept)
                for side, kept in owner_.execute(
                    "select side, pbx_copy_kept_at is not null from app.call_track"
                    " where call_uuid = %s",
                    (seen.call_uuid,),
                ).fetchall()
            }
            if (keep_copy and set(seen.copies_kept.values()) == {True}) or (
                set(seen.stored_after.values()) == {404}
                and set(seen.copies_removed.values()) == {True}
            ):
                break
            await asyncio.sleep(0.25)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    print(
        f"PBX-FETCH exten={exten} image={pbx.image_id[:19]} ended_after={seen.ended_after}"
        f" attached_after_end={seen.attached_after_end} stored_after={seen.stored_after}"
        f" copies_removed={seen.copies_removed} copies_kept={seen.copies_kept}"
    )
    return seen


@pytest.fixture
async def process_probe() -> AsyncIterator[None]:
    """Проба ``nosubscribe``: подписка процесса на канал снята ДАННЫМИ, исходник не тронут."""
    if probe() != "nosubscribe":
        yield
        return

    async def nothing(self: AriClient, channel_id: str) -> None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AriClient, "subscribe_channel", nothing)
        yield


async def test_a_live_call_ends_is_fetched_by_the_product_and_downloads_with_the_pbx_sha256(
    pbx: Pbx,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    card: uuid.UUID,
    client: AsyncClient,
    store_root: Path,
    tmp_path: Path,
    process_probe: None,
) -> None:
    exten = "rec-nomove" if probe() == "nomove" else "rec"
    seen = await _through_the_process(
        pbx, database, owner, domain, tmp_path / "ari_password", exten=exten, keep_copy=False
    )

    assert seen.client_id == card, "звонок не нашёл карточку по номеру плеча"
    assert set(seen.tracks) == {"client", "internal"}, seen.tracks
    assert seen.recording_sha256 == seen.tracks["client"], (
        "скачиваемая дорожка — не клиентская: первая обязана быть -r (замер 12.1-11)"
    )
    witness = {leg: witness_sha256(pbx, seen.linkedid, leg) for leg in LEGS}
    assert witness == {"r": seen.tracks["client"], "t": seen.tracks["internal"]}, (
        f"присоединены не те байты, что закрыл MixMonitor: {witness} против {seen.tracks}"
    )
    for digest in seen.tracks.values():
        stored = store_root / path_for(domain.tenant_id, digest)
        assert hashlib.sha256(stored.read_bytes()).hexdigest() == digest, stored
    assert seen.stored_after == {"r": 404, "t": 404}, (
        f"копия на АТС после проверенного присоединения не снята: {seen.stored_after}"
    )
    assert seen.copies_removed == {"client": True, "internal": True}, (
        f"снятие копий на АТС не записано у дорожек: {seen.copies_removed} — перезапуск "
        "процесса слал бы DELETE снова, а обрыв до DELETE не нашёлся бы ничем (D-12.1-31)"
    )
    assert seen.copies_kept == {"client": False, "internal": False}, (
        f"контур снимает копии, а дорожки помечены «оставлена по политике»: {seen.copies_kept}"
    )

    event_id = owner.execute(
        "select id from public.history_event where tenant_id = %s and source_id = %s"
        " order by occurred_at desc, id desc limit 1",
        (domain.tenant_id, seen.interaction_id),
    ).fetchone()
    assert event_id is not None, "у звонка нет строки ленты — «Скачать запись» адресовать нечем"
    await login(client, domain.admin)
    answer = await client.get(f"/api/clients/{card}/history/{event_id[0]}/recording")
    assert answer.status_code == 200, answer.text[:300]
    assert hashlib.sha256(answer.content).hexdigest() == witness["r"], (
        "«Скачать запись» отдаёт не тот файл, что лежит на АТС"
    )


async def test_a_contour_that_keeps_the_copy_finds_it_on_the_pbx_and_equal_to_the_attached(
    pbx: Pbx,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    card: uuid.UUID,
    store_root: Path,
    tmp_path: Path,
) -> None:
    if probe() is not None:
        pytest.skip("пробы срывом меряют первый узел модуля")
    seen = await _through_the_process(
        pbx, database, owner, domain, tmp_path / "ari_password", exten="rec-tones", keep_copy=True
    )
    assert set(seen.tracks) == {"client", "internal"}, seen.tracks
    assert seen.stored_after == {"r": 200, "t": 200}, (
        f"keep_copy_on_pbx = true, а копия на АТС снята: {seen.stored_after}"
    )
    assert seen.copies_removed == {"client": False, "internal": False}, (
        f"keep_copy_on_pbx = true, а снятие копий записано: {seen.copies_removed}"
    )
    assert seen.copies_kept == {"client": True, "internal": True}, (
        f"keep_copy_on_pbx = true, а копии не помечены «оставлена по политике»: "
        f"{seen.copies_kept} — выключение политики сняло бы их повтором (D-12.1-34)"
    )
    for leg, side in (("r", "client"), ("t", "internal")):
        body = await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{seen.names()[leg]}/file")
        assert body.status_code == 200, body.status_code
        assert hashlib.sha256(body.content).hexdigest() == seen.tracks[side], (
            f"сохранённая копия плеча {leg} не совпадает с присоединённой"
        )
