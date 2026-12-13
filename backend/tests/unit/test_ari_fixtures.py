"""Форма событий ARI утверждается ФИКСТУРАМИ, снятыми с исходников Asterisk.

**Живой АТС в контуре нет и не будет.** `command -v asterisk` пуст, настоящих
записей звонков нет и по `CLAUDE.md` быть не может (локально только синтетика).
Значит у фазы телефонии два входа в реальность, и оба СДЕЛАНЫ, а не получены:
синтезированные дорожки (`backend/tests/eval/stt_golden/`) и записанные здесь
события. Это ОБЪЯВЛЕННАЯ граница, а не дыра; форма её повторяет ту, которую
фаза 8 применила к отсутствующему Tesseract.

**Откуда взята форма — адрес назван, чтобы её можно было оспорить.**
`ast_channel_snapshot_to_json` (`main/stasis_channels.c:1314`) сериализует ровно:

    id · name · state · protocol_id · caller · connected · accountcode ·
    dialplan · creationtime · language
      + caller_rdnis (если непуст)
      + channelvars (если объявлены)
      + tenantid    (если непуст)

**`linkedid` в этот список НЕ входит**, хотя на самом снапшоте поле есть
(`snapshot->linkedid`, `stasis_channels.c:322`). То есть `Channel.id` в ARI —
это `uniqueid` ОДНОГО ПЛЕЧА: входящий звонок на внутренний номер порождает
минимум два канала, и ключ `(tenant_id, Channel.id)` дал бы ДВЕ строки истории
на ОДИН разговор, причём обе выглядели бы исправными. `linkedid` приезжает
только через `ari.conf` → `channelvars = CHANNEL(linkedid)`.

Лишнее поле в фикстуре сделало бы приёмник зелёным на данных, которых АТС не
присылает. `linkedid` на верхнем уровне снапшота — самая вероятная и самая
вредная из таких добавок, поэтому его ОТСУТСТВИЕ утверждается отдельным узлом.

**ЧЕГО УЗЛЫ ЭТОГО МОДУЛЯ НЕ ДОКАЗЫВАЮТ.** Они про ФОРМУ ФИКСТУРЫ. Продуктовые
утверждения — «повтор события не создаёт дубля», «отсутствие `linkedid` есть
ГРОМКИЙ отказ, а не тихий откат на `Channel.id`», «канал, не достигавший `Up`,
даёт `duration_ms = 0`» — приезжают планом `09-06`. Разделение названо здесь,
чтобы «фикстура правильной формы» не была принята за «продукт работает».

Ни базы, ни сети: узлы читают JSON с диска.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

FIXTURES: Final = Path(__file__).resolve().parents[1] / "fixtures" / "ari_events"

#: Состав полей снапшота канала — ровно тот, что сериализует
#: `ast_channel_snapshot_to_json`. Множество ЗАКРЫТО: поле сверх него означает,
#: что фикстура описывает воображаемую АТС.
SNAPSHOT_FIELDS: Final = frozenset(
    {
        "id",
        "name",
        "state",
        "protocol_id",
        "caller",
        "connected",
        "accountcode",
        "dialplan",
        "creationtime",
        "language",
        "caller_rdnis",
        "channelvars",
        "tenantid",
    }
)

#: Поля, которые снапшот несёт ВСЕГДА (остальные три — условные).
SNAPSHOT_REQUIRED: Final = frozenset(
    {
        "id",
        "name",
        "state",
        "protocol_id",
        "caller",
        "connected",
        "accountcode",
        "dialplan",
        "creationtime",
        "language",
    }
)

#: Два плеча ОДНОГО разговора. Разные `Channel.id`, один `linkedid`.
LEG_A: Final = "stasis_start_leg_a"
LEG_B: Final = "stasis_start_leg_b"

#: Ключ звонка живёт ЗДЕСЬ и нигде больше: `channel.channelvars`.
LINKEDID_VAR: Final = "CHANNEL(linkedid)"


def _event(name: str) -> dict[str, Any]:
    """Записанное событие по имени файла. Отсутствие файла — громкий отказ."""
    path = FIXTURES / f"{name}.json"
    assert path.is_file(), f"нет фикстуры {path.name}"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), name
    return payload


def _all_events() -> dict[str, dict[str, Any]]:
    return {path.stem: _event(path.stem) for path in sorted(FIXTURES.glob("*.json"))}


def _snapshots(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Снапшоты каналов внутри события — там, где они есть."""
    found: list[dict[str, Any]] = []
    channel = event.get("channel")
    if isinstance(channel, dict):
        found.append(channel)
    return found


#: Сколько снапшотов обязан увидеть сканирующий узел. Без этого числа «находок
#: нет» неотличимо от «смотреть было не на что»: узел, перебирающий пустой
#: каталог, зелен по построению. Форма — из `09-01` (гейт единственного дома
#: возвращает находки И ЧИСЛО разобранных файлов).
MIN_SCANNED_SNAPSHOTS: Final = 8


def _scanned_snapshots() -> list[tuple[str, dict[str, Any]]]:
    scanned = [
        (name, snapshot)
        for name, payload in _all_events().items()
        for snapshot in _snapshots(payload)
    ]
    assert len(scanned) >= MIN_SCANNED_SNAPSHOTS, (
        f"разобрано снапшотов: {len(scanned)} — сканирующий узел зелен потому, "
        f"что смотреть было не на что"
    )
    return scanned


# ---------------------------------------------------------------------------
# Состав набора фикстур
# ---------------------------------------------------------------------------
def test_every_fixture_parses_and_names_its_scenario_in_the_file_name() -> None:
    """Восемь и более сценариев, каждый — одно событие в JSON.

    Имя файла называет сценарий, потому что читать его будут глазами: набор, где
    файлы зовутся `event_1.json`, заставляет открыть каждый, чтобы понять, чего
    в нём не хватает.
    """
    events = _all_events()
    assert len(events) >= 8, f"фикстур {len(events)}, требуется не меньше восьми"
    for name, payload in events.items():
        assert payload.get("type"), f"{name}: у события нет типа"
        assert payload.get("application"), f"{name}: у события нет приложения Stasis"
        assert payload.get("timestamp"), f"{name}: у события нет отметки времени"


def test_the_fixtures_cover_the_scenarios_the_phase_has_to_survive() -> None:
    """Состав — закрытый, потому что каждый сценарий заведён под свой отказ.

    Шумное `ChannelVarset` здесь не украшение: официальный образец Asterisk
    отбрасывает его ПЕРВОЙ строкой `handle_any`, и приёмник, который этого не
    делает, захлебнётся на нём раньше, чем дойдёт до разговора.
    """
    events = _all_events()
    types = [payload["type"] for payload in events.values()]

    assert types.count("StasisStart") >= 3, types
    assert types.count("ChannelDestroyed") >= 4, types
    assert "ChannelVarset" in types, types
    assert "RecordingFinished" in types, types


# ---------------------------------------------------------------------------
# Идемпотентность: два плеча, один разговор
# ---------------------------------------------------------------------------
def test_the_two_legs_of_one_call_carry_different_channel_ids() -> None:
    """`Channel.id` — это `uniqueid` ПЛЕЧА, а не идентификатор звонка.

    Оба числа печатаются: «разные» без значений не отличить от «разные, потому
    что одно пустое».
    """
    first = _event(LEG_A)["channel"]["id"]
    second = _event(LEG_B)["channel"]["id"]
    assert first != second, f"у двух плеч один и тот же Channel.id: {first!r}"
    assert first and second, (first, second)


def test_the_two_legs_of_one_call_share_one_linkedid_through_channelvars() -> None:
    """Ключ звонка приезжает ТОЛЬКО через `channelvars = CHANNEL(linkedid)`.

    Путь проверен в исходнике: `channel_set_external_vars` помечает запись
    `isfunc = 1` при `strchr(var, '(')` (`main/channel.c:7888`), а
    `channel_get_external_vars` зовёт для таких `ast_func_read2`
    (`main/channel.c:8008`). Цена названа самой Asterisk: «Note that this does
    incur a performance penalty».
    """
    first = _event(LEG_A)["channel"]["channelvars"][LINKEDID_VAR]
    second = _event(LEG_B)["channel"]["channelvars"][LINKEDID_VAR]
    assert first == second, f"плечи несут РАЗНЫЕ linkedid: {first!r} против {second!r}"
    assert first, "linkedid пуст"


def test_no_snapshot_carries_linkedid_at_its_top_level() -> None:
    """Самая вредная из возможных добавок — и поэтому отдельный узел.

    `ast_channel_snapshot_to_json` `linkedid` НЕ сериализует. Фикстура, которая
    его туда положила бы, сделала бы приёмник зелёным на данных, которых АТС не
    присылает, — и отказ случился бы у заказчика, где его нечем расследовать.
    """
    offenders = [name for name, snapshot in _scanned_snapshots() if "linkedid" in snapshot]
    assert offenders == [], (
        f"linkedid лежит на верхнем уровне снапшота: {offenders} — "
        f"ast_channel_snapshot_to_json (stasis_channels.c:1314) его не сериализует"
    )


def test_the_snapshot_field_set_is_exactly_what_the_source_serialises() -> None:
    """Ни лишнего поля, ни недостающего обязательного."""
    problems: list[str] = []
    for name, snapshot in _scanned_snapshots():
        extra = set(snapshot) - SNAPSHOT_FIELDS
        missing = SNAPSHOT_REQUIRED - set(snapshot)
        if extra:
            problems.append(f"{name}: поля, которых АТС не присылает: {sorted(extra)}")
        if missing:
            problems.append(f"{name}: нет обязательных полей: {sorted(missing)}")
    assert problems == [], "\n  ".join(problems)


def test_the_channel_without_channelvars_has_no_such_key_at_all() -> None:
    """Отсутствие ключа и пустой объект — РАЗНЫЕ вещи.

    `channelvars` появляется в снапшоте, только если переменные ОБЪЯВЛЕНЫ в
    `ari.conf`. У заказчика, который их не объявил, ключа нет вовсе — и
    приёмник, написанный против пустого объекта, упадёт на `KeyError` там, где
    должен был назвать причину.
    """
    snapshot = _event("stasis_start_without_channelvars")["channel"]
    assert "channelvars" not in snapshot, (
        "в фикстуре «без channelvars» ключ всё-таки есть: "
        f"{snapshot.get('channelvars')!r} — сценарий подменён на пустой объект"
    )


# ---------------------------------------------------------------------------
# Конец плеча: причина есть, причины нет, ответа не было
# ---------------------------------------------------------------------------
def test_the_unanswered_channel_never_reached_the_up_state() -> None:
    """Несостоявшийся звонок опознаётся СОСТОЯНИЕМ, а не только причиной.

    `cause = 19` («User alerting, no answer») Asterisk выставляет при таймауте
    `POST /channels/{id}/dial`. Но правило «ответили или нет» не может стоять на
    ОДНОМ `cause`: у `ChannelDestroyed` причина в ряде сценариев отсутствовала —
    открытые баги апстрима `asterisk#963` и `asterisk#1660`. Надёжнее: канал, чей
    `state` никогда не достигал `Up`, разговором не был.
    """
    event = _event("channel_destroyed_no_answer_cause_19")
    assert event["cause"] == 19, event["cause"]
    assert event["channel"]["state"] != "Up", event["channel"]["state"]
    assert event["cause_txt"], "причина без текста — в лог поедет число без смысла"


def test_the_busy_channel_carries_its_own_cause() -> None:
    """`cause = 17` (busy) — иной исход, чем «не ответили», и иная причина."""
    event = _event("channel_destroyed_busy_cause_17")
    assert event["cause"] == 17, event["cause"]
    assert event["channel"]["state"] != "Up", event["channel"]["state"]


def test_the_answered_channel_reached_up_and_ended_normally() -> None:
    """Состоявшийся разговор: `Up` в состоянии и обычная причина завершения."""
    event = _event("channel_destroyed_answered")
    assert event["channel"]["state"] == "Up", event["channel"]["state"]
    assert event["cause"] == 16, event["cause"]


def test_one_destroyed_event_arrives_without_any_cause_at_all() -> None:
    """Известное ограничение апстрима заведено ФИКСТУРОЙ, а не описано прозой.

    `asterisk#963` и `asterisk#1660`: у `ChannelDestroyed` причина в ряде
    сценариев отсутствует. Приёмник, читающий `event["cause"]` без оговорки,
    упадёт именно здесь — и упадёт у заказчика, а не в нашем прогоне.
    """
    event = _event("channel_destroyed_without_cause")
    assert event["type"] == "ChannelDestroyed", event["type"]
    assert "cause" not in event, f"причина всё-таки есть: {event.get('cause')!r}"
    assert "cause_txt" not in event, f"текст причины всё-таки есть: {event.get('cause_txt')!r}"


# ---------------------------------------------------------------------------
# Шум и запись
# ---------------------------------------------------------------------------
def test_the_varset_event_is_the_noisy_one_the_dispatcher_drops_first() -> None:
    """`ChannelVarset` несёт `variable`/`value` и приезжает пачками."""
    event = _event("channel_varset_noise")
    assert event["type"] == "ChannelVarset", event["type"]
    assert event["variable"], event
    assert "value" in event, event


def test_the_recording_finished_event_carries_a_live_recording() -> None:
    """Путь ARI-`record`: запись завершается событием с `LiveRecording`.

    Для `MixMonitor` этого события НЕТ — и это различие путей, а не деталь:
    приёмник, ждущий `RecordingFinished` на АТС, пишущей диалпланом, будет ждать
    вечно. Выбор пути — предмет плана `09-06`; здесь заведена обстановка.
    """
    event = _event("recording_finished")
    recording = event["recording"]
    assert recording["name"], recording
    assert recording["format"] in {"wav", "wav16"}, recording["format"]
    assert recording["state"] == "done", recording["state"]


def test_no_fixture_carries_a_dialplan_or_extension_that_could_become_a_literal() -> None:
    """Значения вымышленные — граница скелета, а не вкус.

    Внутренний номер, префикс контекста диалплана или имя Stasis-приложения,
    списанные с чужой АТС, есть вокабуляр заказчика в фикстуре (`PLAT-05`).
    Сканер `test_vocabulary.py` смотрит на `backend/tests/fixtures` и прогоняется
    на этом наборе; здесь утверждается вторая половина — что значения ВООБЩЕ
    объявлены и не пусты, иначе сканеру нечего было бы найти.
    """
    for name, snapshot in _scanned_snapshots():
        dialplan = snapshot["dialplan"]
        assert dialplan["context"], f"{name}: пустой контекст диалплана"
        assert dialplan["exten"], f"{name}: пустой внутренний номер"
        assert dialplan["app_name"], f"{name}: пустое имя приложения"
