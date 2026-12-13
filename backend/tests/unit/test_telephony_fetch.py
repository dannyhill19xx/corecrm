"""Правила забора записи разговора с АТС — без сети (критерий 5 § Phase 12.1, ``D-09-18``).

Модуль ``app/telephony/fetch.py`` решает, ЧТО и КОГДА спросить у АТС, и не ходит в сеть сам:
протокол — адаптер ``adapters/ari_http.py``. Четыре предмета, каждый своим узлом:

* **имена** записей вычисляются из ``linkedid`` звонка (``corecrm-<linkedid>-r|t``) и проверяются
  строгим регексом ДО сборки адреса: строка из-за границы доверия в путь URL не попадает
  (``T-12.1-14-01``);
* **стороны** плеч — замер ``12.1-11``: ``-r`` несёт клиента (440 Гц), ``-t`` — оператора
  (1000 Гц); первая дорожка — скачиваемая;
* **расписание** опроса — возрастающая пауза с потолком; предел — :data:`DELIVERY_WAIT` от конца
  разговора, и последний опрос приходится РОВНО на предел, а не перелетает его;
* **решение** — обе дорожки есть → присоединить; к пределу одна → присоединить её одну; ни одной →
  сдаться (дальше сметание ставит ``no_recording``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from corecrm.app.telephony import CALL_SIDES, fetch
from corecrm.app.telephony.recording import (
    CONVERSATION_CEILING,
    DELIVERY_WAIT,
    RECORDING_WAIT,
)

LINKEDID = "1795841245.0"

# ---------------------------------------------------------------------------
# 1. Имена и стороны
# ---------------------------------------------------------------------------


def test_the_two_names_come_from_the_linkedid_and_the_first_is_the_client() -> None:
    """``corecrm-<linkedid>-r`` — клиент, ``-t`` — оператор; первая — та, что скачивают."""
    names = fetch.track_names(LINKEDID)
    assert [(track.leg, track.name, track.side) for track in names] == [
        ("r", f"corecrm-{LINKEDID}-r", "client"),
        ("t", f"corecrm-{LINKEDID}-t", "internal"),
    ]
    for track in names:
        assert fetch.RECORDING_NAME.fullmatch(track.name), track.name


def test_the_sides_of_the_legs_are_the_measured_ones_and_the_closed_set() -> None:
    """Замер ``12.1-11``: ``r`` = клиент, ``t`` = оператор; набор сторон — второго дома нет."""
    assert dict(fetch.LEG_SIDES) == {"r": "client", "t": "internal"}
    assert set(fetch.LEG_SIDES.values()) == set(CALL_SIDES)
    assert fetch.LEG_ORDER == ("r", "t"), "первая дорожка обязана быть скачиваемой — клиентской"


@pytest.mark.parametrize(
    "unkeyed",
    [
        "",
        "1795841245",
        "1795841245.0.1",
        "abc.def",
        " 1795841245.0",
        "1795841245.0\n",
        "../1795841245.0",
        "1795841245.0/../x",
        "1795841245.0?x=1",
        "1795841245.0-r",
    ],
)
def test_a_linkedid_of_another_form_is_refused_before_any_name_exists(unkeyed: str) -> None:
    """``linkedid`` вида ``^[0-9]+\\.[0-9]+$`` — иначе отказ: имя не собирается вовсе."""
    with pytest.raises(fetch.LinkedIdRefused):
        fetch.track_names(unkeyed)


@pytest.mark.parametrize(
    "name",
    [
        "corecrm-1795841245.0-x",
        "corecrm-1795841245.0-r/file",
        "corecrm-1795841245.0-r?x",
        "corecrm-../etc/passwd-r",
        "CORECRM-1795841245.0-r",
        "corecrm-1795841245.0-rt",
    ],
)
def test_the_name_rule_accepts_only_our_two_forms(name: str) -> None:
    assert not fetch.RECORDING_NAME.fullmatch(name), name


# ---------------------------------------------------------------------------
# 2. Расписание опроса
# ---------------------------------------------------------------------------


def test_the_pause_grows_is_capped_and_ends_at_the_delivery_wait() -> None:
    """Пауза растёт, упирается в потолок и после :data:`DELIVERY_WAIT` не назначается."""
    pauses = [fetch.next_poll(attempt, timedelta(0)) for attempt in range(12)]
    assert all(pause is not None for pause in pauses), pauses
    values = [pause for pause in pauses if pause is not None]
    assert values[0] == fetch.FIRST_POLL
    assert values == sorted(values), f"пауза не растёт: {values}"
    assert max(values) == fetch.POLL_CEILING, values
    assert fetch.next_poll(3, DELIVERY_WAIT) is None
    assert fetch.next_poll(0, DELIVERY_WAIT + timedelta(seconds=1)) is None


def test_the_last_pause_lands_on_the_deadline_and_not_past_it() -> None:
    """Последний опрос — ровно на пределе: опоздавшая запись не теряется паузой-перелётом."""
    near = DELIVERY_WAIT - timedelta(seconds=7)
    assert fetch.next_poll(20, near) == timedelta(seconds=7)


def test_the_wait_of_a_call_without_an_end_is_the_sweep_rule() -> None:
    """Конец неизвестен — ждём как сметание: :data:`RECORDING_WAIT` от начала, не меньше."""
    started = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
    assert fetch.call_end(started, None) == started + CONVERSATION_CEILING
    assert fetch.call_end(started, None) + DELIVERY_WAIT == started + RECORDING_WAIT
    assert fetch.call_end(started, 44_000) == started + timedelta(seconds=44)


# ---------------------------------------------------------------------------
# 3. Решение
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("present", "final", "decision"),
    [
        ({"r", "t"}, False, fetch.Decision.ATTACH),
        ({"r", "t"}, True, fetch.Decision.ATTACH),
        ({"r"}, False, fetch.Decision.WAIT),
        ({"t"}, False, fetch.Decision.WAIT),
        (set(), False, fetch.Decision.WAIT),
        ({"r"}, True, fetch.Decision.ATTACH_ONE),
        ({"t"}, True, fetch.Decision.ATTACH_ONE),
        (set(), True, fetch.Decision.GIVE_UP),
    ],
)
def test_both_legs_attach_one_leg_waits_until_the_deadline_and_none_gives_up(
    present: set[str], final: bool, decision: fetch.Decision
) -> None:
    assert fetch.decide(frozenset(present), final=final) is decision


# ---------------------------------------------------------------------------
# 4. Копия на АТС: имя, с которого забор взял дорожку (D-12.1-31)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "filename", "name"),
    [
        ("client", f"corecrm-{LINKEDID}-r.wav16", f"corecrm-{LINKEDID}-r"),
        ("internal", f"corecrm-{LINKEDID}-t.wav16", f"corecrm-{LINKEDID}-t"),
        ("client", f"corecrm-{LINKEDID}-r.wav", f"corecrm-{LINKEDID}-r"),
        # Сторона дорожки и буква плеча в имени разошлись — это не та копия.
        ("client", f"corecrm-{LINKEDID}-t.wav16", None),
        # Имя сида и обратного заполнения 0049 — не с АТС: снимать на АТС нечего.
        ("client", "r.wav16", None),
        ("client", "1773572651.4417-r.wav16", None),
        # Расширение не из форматов продукта — забор такого имени не писал.
        ("client", f"corecrm-{LINKEDID}-r.wav49", None),
        ("client", f"corecrm-{LINKEDID}-r", None),
    ],
)
def test_the_copy_on_the_pbx_is_named_by_the_fetch_that_took_the_track(
    side: str, filename: str, name: str | None
) -> None:
    """Имя копии на АТС — ОБРАЩЕНИЕ того, что записал забор (имя + расширение формата).

    Повтор снятия копии (``D-12.1-31``) идёт по дорожкам базы, и снимать он вправе только то,
    что забор взял с АТС: дорожка сида (адрес без байтов) или чужого пути имени забора не
    несёт, и ``DELETE`` по ней ушёл бы на АТС заказчика за чужим файлом.
    """
    assert fetch.pbx_copy_name(LINKEDID, side, filename) == name


def test_a_call_key_of_another_form_has_no_copy_on_the_pbx() -> None:
    """Ключ разговора не вида ``<секунды>.<номер>`` — имени нет, и копии на АТС тоже."""
    assert fetch.pbx_copy_name("call-1795841245", "client", "corecrm-call-r.wav16") is None
