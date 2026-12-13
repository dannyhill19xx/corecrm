"""Сид кладёт дорожки записи своих звонков — продуктовой цепочкой (``D-12.1-32``, план ``12.1-23``).

С ревизии ``0049`` (план ``12.1-13``) адрес записи звонка живёт в ДВУХ местах: адрес первой,
скачиваемой дорожки — в ``app.call.recording_sha256`` (контракт P9-11), все дорожки — строками
``app.call_track``; их читают расшифровка, сметание сроков хранения, бэкап и перенос раскладки.
Единственный писатель пары — ``recording.attach_tracks``. Сид до плана ``12.1-23`` звал прежний
``attach_recording`` (только адрес звонка), и контур, засеянный после ``0049``, нёс ноль дорожек,
а база разработки, обновлённая до ``0049``, — 180 (обратное заполнение ревизии кладёт дорожку
каждому звонку с адресом). Два пути к одному набору давали разные строки.

Узел утверждает форму, которую дала база разработки обратным заполнением, — правило позиции
``0049``: одна дорожка на звонок с живым адресом записи, сторона ``client`` (адрес звонка —
первая, скачиваемая дорожка), формат ``wav``, хэш и имя — адреса звонка. Звонок, чья запись снята
по сроку хранения, дорожек не имеет: их снимает продуктовое сметание (``retention``) вместе с
адресом. Звонок без записи — тоже.

**Дайджест набора от правки не меняется, и это не пропуск** (``GOLDEN_DATASET_DIGEST``,
``tests/seed/test_determinism.py``): звонки и их дорожки кладёт продуктовая цепочка, а не
генератор, и в ``_DIGEST_TABLES`` их нет по объявленному доводу. Что легло в базу, сверяет карта
``_READBACK`` того же модуля — туда внесена ``app.call_track``.

Только testcontainers: сид тестовой идентичности, ``TEST_DATABASE_URL`` не задан.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.seed import loader
from tests.seed_identity_support import TEST_TENANT_ID, small_test_dataset, wipe_seed_tenant

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сторона и формат дорожки сидового звонка — правило позиции обратного заполнения ``0049``.
SEED_SIDE: Final = "client"
SEED_FORMAT: Final = "wav"


@pytest.fixture(scope="module")
def seeded(migrated_db: str) -> Iterator[str]:
    dataset = small_test_dataset()
    assert dataset.tenant.id == TEST_TENANT_ID
    loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        yield migrated_db
    finally:
        wipe_seed_tenant(migrated_db, TEST_TENANT_ID)


def _calls(
    conn: psycopg.Connection[TupleRow],
) -> list[tuple[uuid.UUID, str | None, str | None, bool]]:
    return [
        (uuid.UUID(str(row[0])), row[1], row[2], row[3] is not None)
        for row in conn.execute(
            "select id, recording_sha256, recording_path, recording_deleted_at"
            " from app.call where tenant_id = %s order by id",
            (TEST_TENANT_ID,),
        )
    ]


def _tracks(conn: psycopg.Connection[TupleRow]) -> dict[uuid.UUID, list[tuple[str, str, str, str]]]:
    found: dict[uuid.UUID, list[tuple[str, str, str, str]]] = {}
    for call_uuid, side, content_hash, recording_format, filename in conn.execute(
        "select call_uuid, side, content_hash, recording_format, filename"
        " from app.call_track where tenant_id = %s order by call_uuid, side",
        (TEST_TENANT_ID,),
    ):
        found.setdefault(uuid.UUID(str(call_uuid)), []).append(
            (str(side), str(content_hash), str(recording_format), str(filename))
        )
    return found


def test_the_seed_lays_a_track_for_every_call_with_a_live_recording_address(seeded: str) -> None:
    with psycopg.connect(seeded, autocommit=True) as conn:
        calls = _calls(conn)
        tracks = _tracks(conn)

    live = [(call, sha, path) for call, sha, path, deleted in calls if sha and not deleted]
    assert live, "в наборе нет ни одного звонка с живым адресом записи — узел слеп"
    expected = {call: [(SEED_SIDE, sha, SEED_FORMAT, path)] for call, sha, path in live}
    assert tracks == expected, (
        f"дорожек {sum(map(len, tracks.values()))} у {len(tracks)} звонков, а звонков с живым "
        f"адресом записи {len(live)}: сид обязан класть дорожку тем же писателем, что команда "
        "call.attach_recording (recording.attach_tracks)"
    )


def test_a_call_whose_recording_was_erased_or_never_came_has_no_track(seeded: str) -> None:
    with psycopg.connect(seeded, autocommit=True) as conn:
        calls = _calls(conn)
        tracks = _tracks(conn)

    without = [call for call, sha, _path, deleted in calls if not sha or deleted]
    assert without, "в наборе нет звонков без записи или со снятой записью — узел слеп"
    assert not [call for call in without if call in tracks], (
        "у звонка без живой записи лежит дорожка: сметание сроков снимает дорожки вместе с адресом"
    )
