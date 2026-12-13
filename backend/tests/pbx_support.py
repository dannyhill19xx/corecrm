"""Тестовая АТС для узлов ``pbx``: образ Asterisk, контейнер, звонок, ARI (план ``12.1-11``).

Критерий 5 § Phase 12.1 решает, как продукт забирает запись разговора с АТС. Читать исходники
Asterisk для этого мало, нужен замер на настоящем ARI и настоящем ``MixMonitor``. Этот модуль
даёт узлам такую АТС в тестовой обстановке. В поставку она не едет: образ собирается здесь,
локально, из пакета дистрибутива, и удаляется в конце модуля. Охрану держит
``tests/boundary/test_pbx_fixture_is_test_only.py``.

**Звонок без телефонов.** Пара локальных каналов. Сторона ``;2`` исполняет плечо записи
(``extensions.conf``, контекст ``corecrm-test``) и играет звук оператора. Сторона ``;1`` — это
звонящий (контекст ``corecrm-caller``), она играет звук клиента. Обе стороны играют
одновременно, а Asterisk пишет в реальном времени: звонок из 20 секунд тона идёт 20 секунд
(плюс 5 секунд хвоста тишины).

**Публикация порта.** Только ``127.0.0.1`` и случайный порт хоста. Контейнер ни с чем на этой
машине не сталкивается и снаружи не виден.

**Пробы срывом — данными, а не правкой узла.** :data:`PROBE_ENV` выбирает поломку:

* ``nomove`` — звонок идёт в плечо ``rec-nomove``, где у ``MixMonitor`` нет post-process
  переноса;
* ``swap`` — в копии диалплана контекста сборки ``r()`` и ``t()`` меняются местами.

Неизвестное значение — громкий отказ, а не тихий звонок по умолчанию.
"""

from __future__ import annotations

import array
import asyncio
import math
import os
import shutil
import sys
import time
import wave
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Final

import httpx

from corecrm.adapters.ari_client import AriCredentials

TESTS_ROOT: Final = Path(__file__).resolve().parent

#: Каталог фикстуры в репозитории: ``Dockerfile`` и ``etc/*.conf``. Звуков в нём нет.
FIXTURE: Final = TESTS_ROOT / "fixtures" / "asterisk"

#: Речь — синтезированные дорожки золотого набора фазы 9: 8000 Гц, моно, 16 бит, 44.4 с.
SPEECH_TRACKS: Final = TESTS_ROOT / "eval" / "stt_golden" / "tracks"
SPEECH: Final[Mapping[str, Path]] = {
    "client": SPEECH_TRACKS / "two-sides-client-01.wav",
    "operator": SPEECH_TRACKS / "two-sides-internal-01.wav",
}

#: Тег тестового образа. Единственный дом: охрана поставки читает его отсюда.
IMAGE_TAG: Final = "corecrm-test-pbx:12.1"

#: ARI: порт HTTP-сервера Asterisk, учётка и приложение Stasis — те же, что в ``etc/*.conf``.
ARI_PORT: Final = 8088
ARI_USER: Final = "corecrm"
ARI_PASSWORD: Final = "pbx-spike-Qw7Lm2Xc9"
ARI_APP: Final = "corecrm-test"

#: Контексты диалплана: плечо записи (``;2``) и звонящий (``;1``).
RECORD_CONTEXT: Final = "corecrm-test"
CALLER_CONTEXT: Final = "corecrm-caller"

#: Каталоги спула: ``MixMonitor`` пишет в ``monitor``, ARI отдаёт хранимые записи из ``recording``.
SPOOL: Final = "/var/spool/asterisk"
MONITOR_DIR: Final = f"{SPOOL}/monitor"
RECORDING_DIR: Final = f"{SPOOL}/recording"

#: Тоны: 8000 Гц, моно, 16 бит. Частоты разнесены больше чем вдвое, чтобы стороны не путались.
TONE_RATE: Final = 8000
TONE_SECONDS: Final = 20
TAIL_SECONDS: Final = 5
TONE_AMPLITUDE: Final = 12000
CLIENT_HZ: Final = 440
OPERATOR_HZ: Final = 1000

#: Плечо записи → звонящий (extension контекста ``corecrm-caller``).
CALLS: Final[Mapping[str, str]] = {
    "rec": "client",
    "rec-tones": "tone440",
    "rec-nomove": "tone440",
}

#: Номер клиента на плечах записи (``Set(CALLERID(num)=…)`` диалплана, план ``12.1-14``):
#: приёмник продукта заводит строку звонка по второй стороне, а у пары локальных каналов её
#: нет. Узлы забора кладут в контур лицо с этим номером — звонок находит карточку.
CLIENT_NUMBER: Final = "+74999999177"

#: Каталог свидетеля в контейнере: post-process плеча ``rec`` КОПИРУЕТ закрытые файлы сюда,
#: прежде чем перенести их в ``recording``. Узел снимает sha256 файла АТС отсюда — после того,
#: как продукт удалил хранимую запись, гонки с удалением нет.
WITNESS_DIR: Final = "/tmp"

#: Проба срывом. Значения перечислены, неизвестное — отказ. ``nosubscribe`` (план ``12.1-14``,
#: ``D-12.1-23``) — процесс не подписывается на канал после ``StasisStart``.
PROBE_ENV: Final = "CORECRM_PBX_PROBE"
PROBES: Final = ("nomove", "swap", "nosubscribe")

#: Порог «звук есть» для анализа дорожки: тон играется амплитудой 12000, тишина — нули.
LOUD: Final = 1000


def probe() -> str | None:
    """Выбранная проба срывом либо ``None``. Опечатка в значении — громкий отказ."""
    value = os.environ.get(PROBE_ENV, "").strip()
    if not value:
        return None
    if value not in PROBES:
        raise ValueError(f"{PROBE_ENV}={value!r}: известны только {PROBES}")
    return value


# ---------------------------------------------------------------------------
# Контекст сборки: фикстура + звуки
# ---------------------------------------------------------------------------


def write_tone(path: Path, hz: float, seconds: float, *, rate: int = TONE_RATE) -> None:
    """Синус ``hz`` Гц длиной ``seconds``: моно, 16 бит. ``hz = 0`` — цифровая тишина."""
    count = int(seconds * rate)
    samples = array.array(
        "h",
        (
            int(TONE_AMPLITUDE * math.sin(2 * math.pi * hz * index / rate)) if hz else 0
            for index in range(count)
        ),
    )
    if sys.byteorder == "big":  # pragma: no cover - WAV хранит little-endian
        samples.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.tobytes())


def build_context(tmp: Path, *, swap_sides: bool = False) -> Path:
    """Собрать контекст образа во временном каталоге и вернуть его путь.

    Копия фикстуры (концы строк конфигов приведены к LF) плюс
    ``sounds/corecrm/{client,operator,tone440,tone1000,tail}.wav``. ``swap_sides`` — проба
    срывом ``swap``: в копии диалплана ``r()`` и ``t()`` меняются местами, исходник не трогается.
    """
    context = tmp / "asterisk-context"
    if context.exists():
        shutil.rmtree(context)
    shutil.copytree(FIXTURE, context)
    for conf in sorted((context / "etc").glob("*.conf")):
        conf.write_bytes(conf.read_bytes().replace(b"\r\n", b"\n"))

    sounds = context / "sounds" / "corecrm"
    sounds.mkdir(parents=True)
    for name, source in SPEECH.items():
        assert source.is_file(), f"нет дорожки речи {source}"
        shutil.copyfile(source, sounds / f"{name}.wav")
    write_tone(sounds / "tone440.wav", CLIENT_HZ, TONE_SECONDS)
    write_tone(sounds / "tone1000.wav", OPERATOR_HZ, TONE_SECONDS)
    write_tone(sounds / "tail.wav", 0, TAIL_SECONDS)

    if swap_sides:
        plan = context / "etc" / "extensions.conf"
        text = plan.read_text("utf-8")
        swapped = text.replace(",r(/", ",\0(/").replace(")t(/", ")r(/").replace(",\0(/", ",t(/")
        assert swapped != text, "проба swap: в диалплане не нашлось r()/t() — ломать нечего"
        plan.write_text(swapped, encoding="utf-8", newline="\n")
    return context


# ---------------------------------------------------------------------------
# Образ и контейнер
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pbx:
    """Поднятая тестовая АТС: контейнер, адрес ARI на ``127.0.0.1`` и образ, на котором она идёт."""

    container: Any
    port: int
    image_id: str
    host: str = "127.0.0.1"

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def credentials(self, password_file: Path) -> AriCredentials:
        """Учётка продуктового клиента ARI: пароль — файлом, как у процесса ``ari``."""
        password_file.write_text(ARI_PASSWORD, encoding="utf-8")
        return AriCredentials(
            host=self.host,
            port=self.port,
            app=ARI_APP,
            username=ARI_USER,
            password_file=password_file,
        )

    def logs(self, tail: int = 60) -> str:
        """Хвост вывода Asterisk — для текста отказа."""
        out, err = self.container.get_logs()
        text = (out + err).decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-tail:])

    def cli(self, command: str, *, seconds: int = 60) -> str:
        """Команда консоли Asterisk (``asterisk -rx``). Ненулевой код — отказ с выводом.

        ``docker exec`` своего предела не знает. Поэтому команда идёт под ``timeout``
        busybox внутри контейнера: зависшая загрузка АТС даёт отказ, а не вечный прогон.
        """
        argv = ["timeout", str(seconds), "asterisk", "-rx", command]
        code, output = self.container.exec(argv)
        text = output.decode("utf-8", errors="replace")
        assert code == 0, f"asterisk -rx {command!r}: код {code}\n{text}"
        return text


@contextmanager
def built_image(context: Path) -> Iterator[str]:
    """Собрать образ :data:`IMAGE_TAG` из ``context``; удалить его на выходе. Отдаёт ID образа."""
    from testcontainers.core.image import DockerImage

    with DockerImage(path=context, tag=IMAGE_TAG, clean_up=True) as image:
        identity = image.get_wrapped_image().id
        assert isinstance(identity, str)
        yield identity


def ari_get(pbx: Pbx, path: str, *, timeout: float = 10.0) -> httpx.Response:
    """``GET /ari/<path>`` по HTTP с basic-auth тестовой учётки."""
    return httpx.get(f"{pbx.base_url}/ari/{path}", auth=(ARI_USER, ARI_PASSWORD), timeout=timeout)


def ari_delete(pbx: Pbx, path: str, *, timeout: float = 10.0) -> httpx.Response:
    """``DELETE /ari/<path>`` по HTTP с basic-auth тестовой учётки."""
    return httpx.delete(
        f"{pbx.base_url}/ari/{path}", auth=(ARI_USER, ARI_PASSWORD), timeout=timeout
    )


def _wait_ready(pbx: Pbx, seconds: float) -> None:
    """Asterisk загрузился целиком, и ARI отвечает 200 на ``asterisk/info``."""
    pbx.cli("core waitfullybooted")
    deadline = time.monotonic() + seconds
    last = "нет ответа"
    while time.monotonic() < deadline:
        try:
            answer = ari_get(pbx, "asterisk/info", timeout=2.0)
            if answer.status_code == 200:
                return
            last = f"{answer.status_code} {answer.text[:200]}"
        except httpx.HTTPError as failure:
            last = repr(failure)
        time.sleep(0.5)
    raise AssertionError(f"ARI тестовой АТС не поднялся за {seconds} с: {last}\n{pbx.logs()}")


@contextmanager
def running_pbx(image_id: str, *, ready_seconds: float = 90.0) -> Iterator[Pbx]:
    """Контейнер тестовой АТС на ``127.0.0.1:<случайный порт>``; удаляется на выходе."""
    from testcontainers.core.container import DockerContainer

    container = DockerContainer(IMAGE_TAG)
    # Только loopback и порт, выбранный Docker: ни столкновения, ни публикации наружу.
    container.ports[f"{ARI_PORT}/tcp"] = ("127.0.0.1",)
    with container:
        pbx = Pbx(container=container, port=container.get_exposed_port(ARI_PORT), image_id=image_id)
        _wait_ready(pbx, ready_seconds)
        yield pbx


# ---------------------------------------------------------------------------
# Звонок и наблюдение
# ---------------------------------------------------------------------------


def originate(pbx: Pbx, exten: str) -> None:
    """Звонок на паре локальных каналов: ``;2`` — плечо ``exten``, ``;1`` — его звонящий."""
    caller = CALLS[exten]
    output = pbx.cli(
        f"channel originate Local/{exten}@{RECORD_CONTEXT} extension {caller}@{CALLER_CONTEXT}"
    )
    assert not output.strip(), f"originate {exten}: {output}"


def recording_name(linkedid: str, side: str) -> str:
    """Имя хранимой записи плеча ``corecrm-<linkedid>-<r|t>``: без расширения, как его видит ARI."""
    assert side in ("r", "t"), side
    return f"corecrm-{linkedid}-{side}"


def witness_sha256(pbx: Pbx, linkedid: str, side: str) -> str:
    """sha256 файла плеча, каким его закрыл ``MixMonitor``: копия свидетеля."""
    path = f"{WITNESS_DIR}/{recording_name(linkedid, side)}.wav16"
    code, output = pbx.container.exec(["sha256sum", path])
    text = output.decode("utf-8", errors="replace")
    assert code == 0, f"свидетеля {path} нет: {text}"
    return text.split()[0]


def spool_files(pbx: Pbx, directory: str) -> dict[str, int]:
    """Файлы каталога спула и их размеры в байтах (снимок в момент вызова)."""
    script = f'for f in {directory}/*; do [ -f "$f" ] && stat -c "%n %s" "$f"; done; true'
    code, output = pbx.container.exec(["sh", "-c", script])
    assert code == 0, output
    found: dict[str, int] = {}
    for line in output.decode("utf-8", errors="replace").splitlines():
        path, _, size = line.rpartition(" ")
        found[path.rsplit("/", 1)[-1]] = int(size)
    return found


async def next_event(
    queue: asyncio.Queue[tuple[float, Mapping[str, Any]]], kind: str, *, timeout: float
) -> tuple[float, Mapping[str, Any]]:
    """Первое событие типа ``kind`` из очереди ``(момент, событие)``; прочие пропускаются."""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise AssertionError(f"событие {kind} не пришло за {timeout} с")
        moment, event = await asyncio.wait_for(queue.get(), timeout=left)
        if event.get("type") == kind:
            return moment, event


async def first_present(
    pbx: Pbx,
    names: Sequence[str],
    *,
    limit: float,
    first_pause: float = 0.05,
    factor: float = 1.5,
    cap: float = 1.0,
) -> dict[str, float | None]:
    """Опрос ``GET stored/{name}`` с возрастающей паузой до ``limit`` секунд.

    Отдаёт для каждого имени момент первого ``200`` (``time.monotonic()``) либо ``None``.
    Пауза растёт от ``first_pause`` в ``factor`` раз до ``cap`` — разрешение замера задержки
    в начале опроса 50 мс.
    """
    appeared: dict[str, float | None] = dict.fromkeys(names)
    deadline = time.monotonic() + limit
    pause = first_pause
    async with httpx.AsyncClient(auth=(ARI_USER, ARI_PASSWORD), timeout=5.0) as client:
        while True:
            for name in names:
                if appeared[name] is not None:
                    continue
                answer = await client.get(f"{pbx.base_url}/ari/recordings/stored/{name}")
                if answer.status_code == 200:
                    appeared[name] = time.monotonic()
            if all(moment is not None for moment in appeared.values()):
                return appeared
            if time.monotonic() >= deadline:
                return appeared
            await asyncio.sleep(pause)
            pause = min(cap, pause * factor)


# ---------------------------------------------------------------------------
# Анализ дорожки
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    """Разобранный WAV: форма и отсчёты."""

    channels: int
    width: int
    rate: int
    samples: array.array[int]

    @property
    def seconds(self) -> float:
        return len(self.samples) / self.rate


def read_track(body: bytes) -> Track:
    """Прочитать WAV модулем ``wave``: именно его отказ и есть «файл недописан»."""
    with wave.open(BytesIO(body)) as source:
        channels, width, rate = source.getnchannels(), source.getsampwidth(), source.getframerate()
        frames = source.readframes(source.getnframes())
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder == "big":  # pragma: no cover - WAV хранит little-endian
        samples.byteswap()
    return Track(channels=channels, width=width, rate=rate, samples=samples)


def tone_hz(track: Track) -> float:
    """Частота тона по переходам через ноль в средней половине звучащего участка.

    Синус ``f`` Гц пересекает ноль ``2f`` раз в секунду. Нули (цифровая тишина) переходом не
    считаются. Края звучащего участка отрезаны по четверти, чтобы начало и конец
    проигрывания не мешали счёту. ``numpy`` не нужен.
    """
    loud = [index for index, value in enumerate(track.samples) if abs(value) > LOUD]
    if not loud:
        return 0.0
    first, last = loud[0], loud[-1]
    quarter = (last - first) // 4
    window = track.samples[first + quarter : last - quarter]
    crossings = 0
    previous = 0
    for value in window:
        if value == 0:
            continue
        if previous and (value > 0) != (previous > 0):
            crossings += 1
        previous = value
    seconds = len(window) / track.rate
    return crossings / 2 / seconds if seconds else 0.0
