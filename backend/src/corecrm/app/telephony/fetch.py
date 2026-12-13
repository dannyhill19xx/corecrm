"""Забор записи разговора с АТС: ЧТО спросить и КОГДА — без сети (критерий 5 § Phase 12.1).

ПУТЬ БАЙТОВ ВЫБРАН ЗАМЕРОМ (спайк ``12.1-11``, вердикт PRIMARY)
--------------------------------------------------------------

Диалплан заказчика пишет плечи ``MixMonitor`` в каталог ``monitor`` спула, а post-process
команда переносит ЗАКРЫТЫЕ файлы в ``recording`` — каталог хранимых записей ARI. Пока идёт
разговор, ``GET /ari/recordings/stored/<имя>`` отвечает 404; через 0,17–0,19 с после конца — 200,
и ``…/file`` по HTTP отдаёт целый WAV. События завершения у ``MixMonitor`` нет вовсе, поэтому
**готовность — это 200 после 404**, а не событие. Протокол живёт в ``adapters/ari_http.py``; здесь
— только решение.

ИМЕНА ВЫЧИСЛЯЮТСЯ, А НЕ ПРИНИМАЮТСЯ
-----------------------------------

Имя записи продукт строит сам из ``linkedid`` звонка (``app.call.call_id``):
``corecrm-<linkedid>-r`` и ``…-t``. ``linkedid`` проверяется формой ``^[0-9]+\\.[0-9]+$`` ДО
сборки имени, имя — строгим регексом ДО сборки адреса: строка из-за границы доверия в путь URL не
попадает
(``T-12.1-14-01``). Имена ``MIXMONITOR_FILENAME`` и ответов ARI продукт не читает вовсе, а путь
к байтам в хранилище — только ``storage.path_for(тенант, хэш)``.

СТОРОНЫ — ЗАМЕР, А НЕ ВЫВОД
---------------------------

``-r`` несёт КЛИЕНТА (440 Гц), ``-t`` — ОПЕРАТОРА (1000 Гц): три прогона спайка ``12.1-11``
одинаково, ``MixMonitor`` стоит на канале, обращённом к клиенту (``D-09-01`` замерен). Первая
дорожка — та, которую человек скачивает («Скачать запись» — одна кнопка, P9-11).

РАСПИСАНИЕ И ПРЕДЕЛ
-------------------

Опрос — с возрастающей паузой от :data:`FIRST_POLL` до :data:`POLL_CEILING`; предел —
:data:`~corecrm.app.telephony.recording.DELIVERY_WAIT` от конца разговора, и последний опрос
приходится РОВНО на предел. Конец неизвестен (``ChannelDestroyed`` потерян) — продукт считает
концом начало плюс :data:`~corecrm.app.telephony.recording.CONVERSATION_CEILING`, то есть ждёт ровно
как сметание (:data:`~corecrm.app.telephony.recording.RECORDING_WAIT` от начала): у правила одно
число. После предела звонок переводит в ``no_recording`` сметание (план ``12.1-13``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from corecrm.app.telephony import CALL_SIDES
from corecrm.app.telephony.recording import (
    CONVERSATION_CEILING,
    DELIVERY_WAIT,
    RECORDING_SUFFIXES,
)

__all__ = [
    "FIRST_POLL",
    "LEG_ORDER",
    "LEG_SIDES",
    "LINKEDID",
    "POLL_CEILING",
    "RECORDING_NAME",
    "Decision",
    "LinkedIdRefused",
    "TrackName",
    "call_end",
    "decide",
    "next_poll",
    "pbx_copy_name",
    "track_names",
]

#: Форма ``CHANNEL(linkedid)``: uniqueid первого канала разговора — секунды и номер через точку.
LINKEDID: Final = re.compile(r"^[0-9]+\.[0-9]+$")

#: Имя хранимой записи плеча — единственная форма, которую продукт спрашивает у АТС. Читает её
#: и адаптер (``adapters/ari_http.py``) — ДО сборки адреса: один дом правила на два слоя.
RECORDING_NAME: Final = re.compile(r"^corecrm-[0-9]+\.[0-9]+-[rt]$")

#: Буква плеча → сторона разговора. Замер ``12.1-11`` (``D-09-01``): ``r`` — клиент, ``t`` —
#: оператор. Значения — закрытый набор :data:`~corecrm.app.telephony.CALL_SIDES`.
LEG_SIDES: Final[Mapping[str, str]] = MappingProxyType({"r": "client", "t": "internal"})

#: Порядок дорожек в команде присоединения: первая — скачиваемая.
LEG_ORDER: Final = ("r", "t")

#: Первая пауза опроса. Запись видна в ARI через 0,05–0,2 с после конца (замер ``12.1-11``):
#: полсекунды — один повтор на обычном звонке, а не десяток.
FIRST_POLL: Final = timedelta(milliseconds=500)

#: Потолок паузы. Пять минут: за два часа предела — около тридцати опросов на звонок, а запись,
#: перенесённая поздно (АТС была под нагрузкой), ждёт продукт не дольше пяти минут.
POLL_CEILING: Final = timedelta(minutes=5)

#: Шаблон имени — один, рядом с регексом, который его проверяет.
_NAME_TEMPLATE: Final = "corecrm-{linkedid}-{leg}"

if set(LEG_SIDES.values()) != set(CALL_SIDES):  # pragma: no cover - охрана второго дома
    raise RuntimeError(f"стороны плеч {dict(LEG_SIDES)} разошлись с набором {CALL_SIDES}")


class LinkedIdRefused(ValueError):
    """``linkedid`` звонка не нашей формы — имя записи не собирается вовсе.

    Текст значения не повторяет: значение пришло из-за границы доверия, и печатать его в журнал
    целиком — то, от чего правило и стоит.
    """


@dataclass(frozen=True, slots=True)
class TrackName:
    """Хранимая запись одного плеча: буква, имя в ARI и сторона разговора."""

    leg: str
    name: str
    side: str


class Decision(StrEnum):
    """Что делать со звонком после опроса. Четыре исхода, ни один не молчит."""

    #: Обе дорожки на АТС — присоединить обе.
    ATTACH = "attach"
    #: Предел наступил, на АТС одна дорожка — присоединить её одну и сказать об этом строкой
    #: журнала контура: второе плечо потеряно у АТС, а не у продукта.
    ATTACH_ONE = "attach_one"
    #: Предел не наступил — ждать следующего опроса (одна дорожка тоже ждёт вторую).
    WAIT = "wait"
    #: Предел наступил, на АТС ничего — сдаться; ``no_recording`` поставит сметание.
    GIVE_UP = "give_up"


def track_names(call_id: str) -> tuple[TrackName, ...]:
    """Имена двух дорожек разговора по его ``linkedid`` — в порядке :data:`LEG_ORDER`."""
    if not LINKEDID.fullmatch(call_id):
        raise LinkedIdRefused(
            "ключ разговора не вида <секунды>.<номер>: имя записи на АТС не собирается"
        )
    names = tuple(
        TrackName(
            leg=leg, name=_NAME_TEMPLATE.format(linkedid=call_id, leg=leg), side=LEG_SIDES[leg]
        )
        for leg in LEG_ORDER
    )
    for track in names:  # pragma: no branch - охрана: шаблон и регекс — один дом
        if not RECORDING_NAME.fullmatch(track.name):
            raise LinkedIdRefused("имя записи вышло не нашей формы")
    return names


def pbx_copy_name(call_id: str, side: str, filename: str) -> str | None:
    """Имя копии на АТС, с которой забор взял дорожку; ``None`` — дорожка не с АТС.

    ОБРАЩЕНИЕ того, что записал забор: имя дорожки в базе — имя плеча плюс расширение её формата
    (``cli._ari_take``). Повтор снятия копии (``D-12.1-31``) идёт по дорожкам базы, и снимать он
    вправе только то, что забор взял с АТС: дорожка сида и обратного заполнения ``0049`` несёт
    другое имя, и ``DELETE`` по ней ушёл бы на АТС заказчика за чужим файлом. Сторона дорожки
    обязана совпасть с буквой плеча — замер ``12.1-11``, а не догадка.
    """
    try:
        names = track_names(call_id)
    except LinkedIdRefused:
        return None
    for track in names:
        if track.side != side:
            continue
        if filename in {f"{track.name}{suffix}" for suffix in RECORDING_SUFFIXES.values()}:
            return track.name
    return None


def call_end(started_at: datetime, duration_ms: int | None) -> datetime:
    """Конец разговора — либо позднейший возможный, если он неизвестен.

    ``duration_ms`` пуст, когда ``ChannelDestroyed`` не дошёл. Тогда концом считается начало плюс
    потолок разговора: ожидание кончается ровно там, где кончает его сметание
    (``RECORDING_WAIT`` от начала), — у правила одно число, а не два.
    """
    if duration_ms is None:
        return started_at + CONVERSATION_CEILING
    return started_at + timedelta(milliseconds=duration_ms)


def next_poll(attempt: int, since_end: timedelta) -> timedelta | None:
    """Пауза перед опросом ``attempt + 1`` либо ``None`` — предел наступил.

    Пауза удваивается от :data:`FIRST_POLL` до :data:`POLL_CEILING` и никогда не перелетает
    предел: последний опрос приходится РОВНО на ``DELIVERY_WAIT`` от конца разговора.
    """
    left = DELIVERY_WAIT - since_end
    if left <= timedelta(0):
        return None
    growth: int = 2 ** min(attempt, 32)
    pause: timedelta = min(FIRST_POLL * growth, POLL_CEILING)
    return min(pause, left)


def decide(present: Collection[str], *, final: bool) -> Decision:
    """Решение по буквам плеч, найденным на АТС; ``final`` — предел наступил."""
    if set(LEG_ORDER) <= set(present):
        return Decision.ATTACH
    if not final:
        return Decision.WAIT
    return Decision.ATTACH_ONE if present else Decision.GIVE_UP
