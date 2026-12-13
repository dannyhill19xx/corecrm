"""Договор АТС: как продукт забирает запись разговора — ЗАМЕРОМ (план ``12.1-11``, критерий 5).

Исследование прочитало исходники Asterisk и предложило путь байтов. Эти узлы проверяют его на
настоящем ARI и настоящем ``MixMonitor`` (тестовая АТС из ``tests/pbx_support.py``). Звонок один
на модуль, утверждения раздельные:

* **(а)** Пока разговор идёт, файлы плеч пишутся в ``monitor``, а ``GET
  /ari/recordings/stored/corecrm-<linkedid>-r`` отвечает 404. После конца разговора post-process
  ``MixMonitor`` переносит ЗАКРЫТЫЕ файлы в ``recording``, и тот же запрос отвечает 200 (и для
  ``-t``). Появление записи и есть сигнал завершения: события конца у ``MixMonitor`` нет.
* **(б)** ``GET …/file`` по HTTP с basic-auth отдаёт целый WAV. ``wave`` его читает, длина равна
  длине звонка.
* **(в)** Тот же запрос кадром ``RESTRequest`` по сокету ARI (продуктовый ``AriClient.request``)
  получает 406: двоичное тело по сокету не отдаётся.
* **(г)** ``D-09-01``: клиент (сторона ``;1``) играет 440 Гц, оператор (плечо записи ``;2``) —
  1000 Гц. Частота каждой дорожки по переходам через ноль показывает, какая буква какую сторону
  несёт.
* **(д)** Задержка от конца разговора до первого 200. Конец — ``StasisEnd``: с подпиской
  продукта ``ChannelDestroyed`` до приложения не доходит (``D-12.1-23``, узел ниже).

Попутно замеряются три вещи. Ключ разговора берётся из снапшота ``StasisStart``
(``channelvars``). ``${ASTSPOOLDIR}`` раскрывается в диалплане (допущение A3). Хранимая запись
удаляется ``DELETE`` по HTTP — это политика копии на АТС планов ``12.1-12``/``12.1-14``.

**Пробы срывом — данными** (``CORECRM_PBX_PROBE``, ``tests/pbx_support.py``). ``nomove`` шлёт
звонок в плечо без переноса: запись в ARI не появляется до предела, и (а) красна. ``swap``
меняет ``r()``/``t()`` местами в копии диалплана, и (г) красна.

Узлы ``pbx`` и ``slow``: сборка образа и звонок в реальном времени (≈ 25 с). В быструю полосу они
не входят, полная полоса их исполняет. Базы им не нужно.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.adapters.ari_client import AriClient, AriRejected
from corecrm.app.telephony.ingest import LINKEDID_VAR
from tests.pbx_support import (
    CLIENT_HZ,
    MONITOR_DIR,
    OPERATOR_HZ,
    RECORDING_DIR,
    SPOOL,
    TAIL_SECONDS,
    TONE_SECONDS,
    Pbx,
    ari_delete,
    ari_get,
    build_context,
    built_image,
    first_present,
    next_event,
    originate,
    probe,
    read_track,
    recording_name,
    running_pbx,
    spool_files,
    tone_hz,
)

pytestmark = [pytest.mark.pbx, pytest.mark.slow]

#: Предел ожидания записи после конца разговора — параметр узла, а не ``DELIVERY_WAIT`` продукта.
WAIT_LIMIT_SECONDS: Final = 30.0

#: Бюджет (д): перенос идёт сразу после закрытия файлов, секунды — уже дефект формы.
DELAY_BUDGET_SECONDS: Final = 5.0

#: Окно, в которое ждётся ChannelDestroyed после StasisEnd. Когда событие доходит (подписка
#: на канал явная или ``subscribeAll=true``), оно приходит через 3–4 мс после StasisEnd —
#: замер спайка. Секунды окна — запас в тысячу раз.
DESTROYED_GRACE: Final = 3.0

#: (б): длина дорожки против длины звонка по часам теста.
DURATION_TOLERANCE_SECONDS: Final = 2.0

#: (г): допуск частоты тона.
HZ_TOLERANCE: Final = 0.05

#: Ключ разговора Asterisk: ``<секунды>.<счётчик>``.
LINKEDID: Final = re.compile(r"^[0-9]+\.[0-9]+$")

#: ``.wav16`` — WAV 16 кГц, моно, 16 бит.
WAV16_SHAPE: Final = (1, 2, 16000)

SIDES: Final = ("r", "t")


@dataclass
class Call:
    """Всё, что звонок показал. Узлы утверждают по этим числам, а не звонят сами."""

    exten: str
    image_id: str
    call_seconds: float = 0.0
    linkedid: str = ""
    channelvars: Mapping[str, Any] = field(default_factory=dict)
    a3: str | None = None
    during: dict[str, int] = field(default_factory=dict)
    monitor_during: dict[str, int] = field(default_factory=dict)
    appeared_after: dict[str, float | None] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    destroyed_after_end: float | None = None
    monitor_after: dict[str, int] = field(default_factory=dict)
    recording_after: dict[str, int] = field(default_factory=dict)
    socket_answer: str = ""
    stored: dict[str, Any] = field(default_factory=dict)
    file_status: dict[str, int] = field(default_factory=dict)
    content_type: dict[str, str] = field(default_factory=dict)
    bodies: dict[str, bytes] = field(default_factory=dict)
    deleted: tuple[int, int] | None = None

    def names(self) -> dict[str, str]:
        return {side: recording_name(self.linkedid, side) for side in SIDES}


async def _place(pbx: Pbx, exten: str, password_file: Path) -> Call:
    """Один звонок через продуктовый клиент ARI; наблюдения — в :class:`Call`."""
    call = Call(exten=exten, image_id=pbx.image_id)
    queue: asyncio.Queue[tuple[float, Mapping[str, Any]]] = asyncio.Queue()

    def seen(event: Mapping[str, Any]) -> None:
        call.events.append(str(event.get("type")))
        queue.put_nowait((time.monotonic(), event))

    client = AriClient(pbx.credentials(password_file), on_event=seen)
    async with client.connected():
        dialled = time.monotonic()
        await asyncio.to_thread(originate, pbx, exten)

        _, start = await next_event(queue, "StasisStart", timeout=TONE_SECONDS + 30)
        channel = start["channel"]
        call.channelvars = dict(channel.get("channelvars") or {})
        call.linkedid = str(await client.linkedid_of(start) or "")
        names = call.names()
        # (а), первая половина: разговор ещё идёт — ;2 в Stasis, ;1 играет хвост тишины.
        for side, name in names.items():
            answer = await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{name}")
            call.during[side] = answer.status_code
        call.monitor_during = await asyncio.to_thread(spool_files, pbx, MONITOR_DIR)
        try:
            call.a3 = await client.channel_variable(str(channel["id"]), "CORECRM_A3")
        except AriRejected as refusal:
            call.a3 = f"отказ: {refusal}"

        # Конец разговора. Подписка продукта — только через Stasis (subscribeAll=false), и
        # канал, положенный в Stasis, выходит из приложения (StasisEnd) раньше, чем
        # разрушается: ChannelDestroyed до приложения не доходит (D-12.1-23). Поэтому
        # маркер конца здесь — StasisEnd; ChannelDestroyed ждётся окном ниже и пишется.
        ended_at, _ = await next_event(queue, "StasisEnd", timeout=TAIL_SECONDS + 30)
        call.call_seconds = ended_at - dialled
        appeared = await first_present(pbx, list(names.values()), limit=WAIT_LIMIT_SECONDS)
        for side, name in names.items():
            moment = appeared[name]
            call.appeared_after[side] = None if moment is None else moment - ended_at
        try:
            destroyed_at, _ = await next_event(queue, "ChannelDestroyed", timeout=DESTROYED_GRACE)
            call.destroyed_after_end = destroyed_at - ended_at
        except (AssertionError, TimeoutError):
            call.destroyed_after_end = None

        # (в): тот же GET тем же сокетом, которым продукт шлёт команды.
        try:
            await client.request("GET", f"recordings/stored/{names['r']}/file")
            call.socket_answer = "200: тело отдано через сокет"
        except AriRejected as refusal:
            call.socket_answer = str(refusal)

    call.monitor_after = await asyncio.to_thread(spool_files, pbx, MONITOR_DIR)
    call.recording_after = await asyncio.to_thread(spool_files, pbx, RECORDING_DIR)
    for side, name in names.items():
        stored = await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{name}")
        call.stored[side] = stored.json() if stored.status_code == 200 else stored.status_code
        body = await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{name}/file")
        call.file_status[side] = body.status_code
        call.content_type[side] = body.headers.get("content-type", "")
        if body.status_code == 200:
            call.bodies[side] = body.content

    if call.file_status.get("t") == 200:
        gone = await asyncio.to_thread(ari_delete, pbx, f"recordings/stored/{names['t']}")
        after = await asyncio.to_thread(ari_get, pbx, f"recordings/stored/{names['t']}")
        call.deleted = (gone.status_code, after.status_code)
    return call


def _summary(call: Call) -> dict[str, Any]:
    """Числа звонка одной строкой вывода — источник таблицы SUMMARY."""
    tracks = {side: read_track(body) for side, body in call.bodies.items()}
    return {
        "exten": call.exten,
        "image_id": call.image_id,
        "linkedid": call.linkedid,
        "channelvars": dict(call.channelvars),
        "a3": call.a3,
        "during": call.during,
        "monitor_during": call.monitor_during,
        "call_seconds": round(call.call_seconds, 3),
        "events": call.events,
        "destroyed_after_end": call.destroyed_after_end,
        "appeared_after": {
            side: None if delay is None else round(delay, 3)
            for side, delay in call.appeared_after.items()
        },
        "monitor_after": call.monitor_after,
        "recording_after": call.recording_after,
        "socket_answer": call.socket_answer,
        "stored": call.stored,
        "file_status": call.file_status,
        "content_type": call.content_type,
        "tracks": {
            side: {
                "shape": [track.channels, track.width, track.rate],
                "seconds": round(track.seconds, 3),
                "hz": round(tone_hz(track), 1),
            }
            for side, track in tracks.items()
        },
        "deleted": call.deleted,
    }


@pytest.fixture(scope="module")
def pbx(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pbx]:
    """Тестовая АТС на модуль: сборка образа, контейнер; оба удаляются в конце модуля."""
    chosen = probe()
    context = build_context(tmp_path_factory.mktemp("pbx"), swap_sides=chosen == "swap")
    with built_image(context) as image_id, running_pbx(image_id) as running:
        yield running


@pytest.fixture(scope="module")
def call(pbx: Pbx, tmp_path_factory: pytest.TempPathFactory) -> Call:
    """Один звонок модуля: тоны 440/1000 Гц, либо плечо без переноса под пробой ``nomove``."""
    exten = "rec-nomove" if probe() == "nomove" else "rec-tones"
    password_file = tmp_path_factory.mktemp("ari") / "password"
    try:
        placed = asyncio.run(_place(pbx, exten, password_file))
    except (AssertionError, TimeoutError) as failure:
        raise AssertionError(f"звонок {exten} не состоялся: {failure}\n{pbx.logs()}") from failure
    print("PBX-SPIKE " + json.dumps(_summary(placed), ensure_ascii=False))
    return placed


def test_a_recording_is_absent_during_the_call_and_present_after_it(call: Call) -> None:
    """(а): 404, пока идёт разговор и файлы пишутся в ``monitor``; 200 после переноса."""
    assert call.during == {"r": 404, "t": 404}, (
        f"ARI видит запись во время разговора: {call.during} — недописанный файл выглядел бы "
        f"готовым, а заголовок WAV пишется только при закрытии"
    )
    expected = sorted(f"{name}.wav16" for name in call.names().values())
    written = sorted(name for name in call.monitor_during if name in expected)
    assert written == expected, (
        f"во время разговора в monitor нет обоих плеч: {call.monitor_during}"
    )
    assert all(call.monitor_during[name] > 44 for name in written), call.monitor_during
    missing = sorted(side for side, after in call.appeared_after.items() if after is None)
    assert not missing, (
        f"запись {missing} не появилась в ARI за {WAIT_LIMIT_SECONDS} с после конца разговора; "
        f"monitor: {call.monitor_after}, recording: {call.recording_after}"
    )
    assert sorted(call.recording_after) == expected, call.recording_after
    assert not set(expected) & set(call.monitor_after), (
        f"перенос оставил файлы в monitor: {call.monitor_after}"
    )


def test_the_recording_downloads_over_http_as_a_whole_wav(call: Call) -> None:
    """(б): HTTP GET отдаёт WAV, который ``wave`` читает; длина равна длине звонка."""
    for side, name in call.names().items():
        assert call.file_status.get(side) == 200, (
            f"GET recordings/stored/{name}/file: {call.file_status.get(side)}"
        )
        stored = call.stored[side]
        assert isinstance(stored, dict), stored
        assert stored.get("name") == name and stored.get("format") == "wav16", stored
        track = read_track(call.bodies[side])
        assert (track.channels, track.width, track.rate) == WAV16_SHAPE, (
            side,
            track.channels,
            track.width,
            track.rate,
        )
        assert abs(track.seconds - call.call_seconds) <= DURATION_TOLERANCE_SECONDS, (
            f"{name}: дорожка {track.seconds:.2f} с, звонок {call.call_seconds:.2f} с"
        )


def test_the_same_download_over_the_ari_socket_is_refused_with_406(call: Call) -> None:
    """(в): двоичное тело записи сокетом ARI не отдаётся — нужен отдельный HTTP GET."""
    assert re.search(r"\b406\b", call.socket_answer), call.socket_answer


def test_r_carries_the_client_and_t_the_operator(call: Call) -> None:
    """(г), ``D-09-01``: 440 Гц клиента — в ``-r``, 1000 Гц оператора — в ``-t``."""
    assert set(call.bodies) == set(SIDES), f"дорожки не скачаны: {call.file_status}"
    hz = {side: tone_hz(read_track(call.bodies[side])) for side in SIDES}
    assert abs(hz["r"] - CLIENT_HZ) <= CLIENT_HZ * HZ_TOLERANCE, (
        f"-r несёт {hz['r']:.1f} Гц, клиент играл {CLIENT_HZ}: {hz}"
    )
    assert abs(hz["t"] - OPERATOR_HZ) <= OPERATOR_HZ * HZ_TOLERANCE, (
        f"-t несёт {hz['t']:.1f} Гц, оператор играл {OPERATOR_HZ}: {hz}"
    )


def test_the_recording_appears_promptly_after_the_call_ends(call: Call) -> None:
    """(д): задержка от конца разговора (``StasisEnd``) до первого 200 — в пределах бюджета.

    Задача спрашивала про задержку от ``ChannelDestroyed``. С подпиской продукта это событие
    не приходит вовсе (узел ниже). Когда оно приходит, то через 3–4 мс после ``StasisEnd``,
    так что число переносится как есть.
    """
    delays = call.appeared_after
    assert set(delays) == set(SIDES) and all(delay is not None for delay in delays.values()), delays
    late = {
        side: delay
        for side, delay in delays.items()
        if delay is not None and not 0 <= delay <= DELAY_BUDGET_SECONDS
    }
    assert not late, f"запись появилась позже {DELAY_BUDGET_SECONDS} с: {late}"


def test_an_app_subscribed_through_stasis_alone_never_sees_channel_destroyed(call: Call) -> None:
    """``D-12.1-23``: канал, положенный трубкой в Stasis, уходит из приложения раньше разрушения.

    Подписка продукта — только через Stasis (``subscribeAll=false``). Приложение получает
    ``ChannelHangupRequest`` (диспетчер его отбрасывает) и ``StasisEnd``. На ``StasisEnd``
    приложение отписывается от канала, и ``ChannelDestroyed`` до него не доходит. А это
    единственное событие, которым продукт дописывает конец звонка (``ingest.END_EVENT_TYPE``).
    Узел держит измеренное поведение АТС. Если продукт начнёт подписываться на канал явно,
    узел покраснеет, и это будет сознательная правка договора.
    """
    assert "StasisEnd" in call.events, call.events
    assert call.destroyed_after_end is None, (
        f"ChannelDestroyed пришёл через {call.destroyed_after_end} с после StasisEnd: {call.events}"
    )


def test_the_conversation_key_comes_from_the_snapshot_of_stasis_start(call: Call) -> None:
    """Имя записи вычислимо: ``linkedid`` — в ``channelvars`` события, без лишнего запроса."""
    assert LINKEDID.match(call.linkedid), call.linkedid
    assert call.channelvars.get(LINKEDID_VAR) == call.linkedid, call.channelvars


def test_a3_the_spool_variable_resolves_in_the_dialplan(call: Call) -> None:
    """Допущение A3: ``${ASTSPOOLDIR}`` раскрывается в диалплане в корень спула."""
    assert call.a3 == SPOOL, call.a3


def test_a_stored_recording_is_deleted_over_http(call: Call) -> None:
    """Копию на АТС продукт может снять сам: ``DELETE`` → 204, затем ``GET`` → 404."""
    assert call.deleted == (204, 404), call.deleted
