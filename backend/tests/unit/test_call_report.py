"""Арифметика звонка и его ключ — без базы и без сети, в быстрой полосе.

Предмет модуля — четыре чистых решения приёмника, и все четыре принимаются ДО
любой записи:

1. **Сколько шёл разговор**, и почему ``0`` не равно ``null``. ``0`` читается
   «0 с» — разговора не было; ``null`` — сегмента меты нет вовсе, продукт не
   знает. Свести их к одному значению значило бы потерять единственный признак
   несостоявшегося звонка в ленте, и потеря была бы НЕВИДИМОЙ: обе ленты
   выглядят одинаково исправными.
2. **Состоялся ли разговор**, и почему признак стоит на ``state``, а не на
   ``cause``. У ``ChannelDestroyed`` в части сценариев причина отсутствует
   вовсе (открытые баги апстрима ``asterisk#963``, ``#1660``), и правило на
   одном ``cause`` молча перестало бы работать у заказчика, чья версия АТС
   попала в эти сценарии.
3. **Кто вторая сторона**, и почему она непуста ВСЕГДА. Номер второй стороны и
   есть адрес канала; заголовок «Звонок» без имени сделал бы ссылку критерия 3
   безадресной.
4. **Какой у разговора ключ**, и почему это ``linkedid``, а не ``Channel.id``.
   Два плеча одного разговора несут РАЗНЫЕ ``Channel.id`` и ОДИН ``linkedid``;
   ключ по плечу создал бы две строки истории на один разговор, и обе выглядели
   бы исправными.

Узлы читают те же десять фикстур, что положил план ``09-02``, — то есть форму,
снятую с исходников Asterisk. **Граница объявлена и не снята** (``D-09-06``):
живой АТС в контуре нет, и эти узлы доказывают согласие приёмника с формой
прочитанной версии, а не с порядком событий реального звонка.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.telephony.ingest import (
    CALL_EVENT_TYPES,
    NOISY_EVENT_TYPE,
    LinkedIdMissing,
    call_id_of,
    call_parties,
    call_report,
    call_title,
    event_is_recordable,
)

FIXTURES: Final = Path(__file__).resolve().parents[1] / "fixtures" / "ari_events"

#: Нижняя граница просмотренного. Форма из ``09-01``/``09-02``: сканирующий узел
#: обязан нести число разобранного, иначе «находок нет» и «смотреть было не на
#: что» становятся одним исходом — и узел зелен на пустом каталоге.
FIXTURES_AT_LEAST: Final = 10

#: Внешний номер, с которого звонят в обеих фикстурах разговора. Объявлен
#: КОНСТАНТОЙ, а не повторён литералом в четырёх узлах: повтор строки в узле
#: проверяет согласие узла с самим собой.
EXTERNAL_NUMBER: Final = "+74999999101"

#: ``linkedid`` разговора двух плеч. Он же ``Channel.id`` ПЕРВОГО плеча — так
#: его и выставляет Asterisk, и это намеренная деталь фикстуры: ключ по
#: ``Channel.id`` выглядел бы рабочим ровно до появления второго плеча.
CONVERSATION_KEY: Final = "1773572651.4417"


def _event(name: str) -> dict[str, Any]:
    """Одно событие с диска. JSON читается, а не собирается здесь.

    Фикстура, собранная в узле, описывала бы воображаемую АТС и совпадала бы
    сама с собой всегда.
    """
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def _all_events() -> dict[str, dict[str, Any]]:
    """Все фикстуры каталога И проверка, что их не меньше объявленного."""
    found = {
        path.stem: json.loads(path.read_text("utf-8")) for path in sorted(FIXTURES.glob("*.json"))
    }
    assert len(found) >= FIXTURES_AT_LEAST, (
        f"фикстур событий ARI на диске {len(found)}, а объявлено не меньше "
        f"{FIXTURES_AT_LEAST}: узел ниже был бы зелен на почти пустом каталоге"
    )
    return found


# ---------------------------------------------------------------------------
# Длительность: 0 и null — РАЗНЫЕ значения
# ---------------------------------------------------------------------------


def test_a_channel_that_never_reached_up_reports_zero_seconds() -> None:
    """Не ответили ⇒ ``duration_ms = 0``: разговора НЕ БЫЛО, и лента это скажет.

    ``formatDuration(0)`` печатает «0 с», и человек читает «звонок был, разговора
    не было». Это единственный признак несостоявшегося звонка в ленте.

    Фикстура — ``cause = 19`` («User alerting, no answer») при ``state =
    Ringing``. Признак берётся со ВТОРОГО: причина здесь совпала с состоянием, а
    в фикстуре без причины — нет, и узел ниже это отдельно проверяет.
    """
    report = call_report(_event("channel_destroyed_no_answer_cause_19"))
    assert report.duration_ms == 0
    assert report.answered is False


def test_a_channel_with_an_unknown_end_reports_unknown_and_not_zero() -> None:
    """Конец неизвестен ⇒ ``duration_ms is None``: продукт НЕ ЗНАЕТ, и молчит.

    ``StasisStart`` — это начало: события конца ещё не было, и длительности не
    существует. ``0`` здесь означал бы «разговора не было» у звонка, который
    прямо сейчас идёт.
    """
    report = call_report(_event("stasis_start_leg_a"))
    assert report.duration_ms is None


def test_the_zero_and_the_unknown_are_two_different_values() -> None:
    """Третье утверждение, и без него первые два зелены у реализации, сводящей их.

    ``0 == None`` в Python ложно, но ``bool(0) == bool(None)`` истинно — и
    реализация, приводящая оба к ложному, прошла бы узлы выше по отдельности,
    если бы каждый проверял только «не истинно». Различие утверждается ПРЯМО.
    """
    silent = call_report(_event("channel_destroyed_no_answer_cause_19")).duration_ms
    unknown = call_report(_event("stasis_start_leg_a")).duration_ms
    assert silent is not None
    assert unknown is None
    assert silent != unknown


def test_the_answered_call_reports_the_measured_length() -> None:
    """Состоявшийся разговор: «конец минус ``creationtime``», и число проверено.

    ``10:12:47.351 − 10:04:11.470 = 8 мин 35.881 с = 515 881 мс``. Считается
    именно так, потому что отдельного поля ``duration`` в модели ``Channel`` у
    ARI нет вовсе — проверено чтением ``ast_channel_snapshot_to_json``.

    Число здесь ЛИТЕРАЛ намеренно: посчитанное в узле той же формулой совпало бы
    с реализацией и при общей ошибке в единице.
    """
    report = call_report(_event("channel_destroyed_answered"))
    assert report.answered is True
    assert report.duration_ms == 515_881


# ---------------------------------------------------------------------------
# Признак «состоялся» стоит на state, а не на cause
# ---------------------------------------------------------------------------


def test_the_missing_cause_does_not_break_the_answered_rule() -> None:
    """Причины нет ВОВСЕ — правило работает: оно стоит на ``state``.

    Фикстура воспроизводит открытые баги апстрима (``asterisk#963``, ``#1660``):
    ``ChannelDestroyed`` без ``cause`` и без ``cause_txt``. Приёмник, читающий
    причину, здесь либо упал бы, либо счёл звонок состоявшимся — и оба исхода
    выглядели бы в ленте исправно.
    """
    report = call_report(_event("channel_destroyed_without_cause"))
    assert report.cause is None
    assert report.cause_txt is None
    assert report.answered is False
    assert report.duration_ms == 0


def test_the_cause_travels_as_a_reason_and_not_as_the_flag() -> None:
    """``cause``/``cause_txt`` ЕДУТ, но признака не определяют — обе половины.

    Первая: причина доезжает до записи как есть, включая текст. Вторая:
    неизвестная причина НЕ превращается в догадку — у «занято» (``cause = 17``)
    признак ложен не потому, что 17 внесён в какой-то список, а потому, что
    ``state = Busy`` не есть ``Up``. Список кодов причин в продукте не
    заводится: он устарел бы на первой же версии АТС.
    """
    busy = call_report(_event("channel_destroyed_busy_cause_17"))
    assert busy.cause == 17
    assert busy.cause_txt == "User busy"
    assert busy.answered is False

    answered = call_report(_event("channel_destroyed_answered"))
    assert answered.cause == 16
    assert answered.cause_txt == "Normal Clearing"
    assert answered.answered is True


def test_the_answered_flag_is_not_read_off_the_cause_value() -> None:
    """Проба РАЗЛИЧАЮЩЕЙ обстановки: одинаковый ``state``, разные причины.

    Без неё «признак на state» и «признак на cause» неотличимы: в трёх фикстурах
    из четырёх они совпадают. Здесь ``state`` подменяется на ``Up`` при
    сохранённой причине «не ответили» — и признак обязан следовать за
    СОСТОЯНИЕМ, а не за причиной.
    """
    event = _event("channel_destroyed_no_answer_cause_19")
    event["channel"]["state"] = "Up"
    report = call_report(event)
    assert report.cause == 19, "проба испортила причину — она обязана остаться прежней"
    assert report.answered is True, (
        "признак «состоялся» следует за cause, а не за state: у заказчика, чья АТС "
        "не присылает причину, правило перестанет работать молча"
    )
    assert report.duration_ms == 30_341


# ---------------------------------------------------------------------------
# Вторая сторона и заголовок
# ---------------------------------------------------------------------------


def test_the_second_party_is_never_empty_on_any_fixture() -> None:
    """Контрагент непуст у КАЖДОГО снапшота на диске, а не у выбранных двух.

    Заголовок записи — «Звонок с {контрагентом}», и он становится сегментом
    «где» у источника ответа ASK. Пустая вторая сторона сделала бы ссылку
    критерия 3 безадресной, а вырождение в «Звонок» было бы невидимым: строка
    ленты выглядит исправной.
    """
    seen = 0
    for name, event in _all_events().items():
        channel = event.get("channel")
        if channel is None:
            continue
        seen += 1
        parties = call_parties(channel)
        assert parties.counterpart.strip(), f"{name}: вторая сторона пуста"
        assert parties.direction in {"in", "out"}, f"{name}: направление {parties.direction!r}"
    assert seen >= 9, f"снапшотов разобрано {seen} — узел смотрел почти в пустоту"


def test_the_external_number_is_the_counterpart_on_both_legs() -> None:
    """Оба плеча разговора называют ОДНУ вторую сторону — внешний номер.

    На плече A внешний номер стоит в ``caller``, на плече B — в ``connected``, а
    в ``caller`` там внутренний ``204``, равный набранному ``dialplan.exten``.
    Отбор «тот из двух номеров, который НЕ равен набранному» даёт на обоих
    плечах одно и то же значение — и это единственное свойство, ради которого
    правило написано именно так, а не «взять caller».
    """
    assert call_parties(_event("stasis_start_leg_a")["channel"]).counterpart == EXTERNAL_NUMBER
    assert call_parties(_event("stasis_start_leg_b")["channel"]).counterpart == EXTERNAL_NUMBER


def test_the_title_names_the_second_party_and_does_not_degenerate() -> None:
    """«Звонок с {кем}» — и без второй стороны заголовка не бывает вовсе.

    Пустое имя здесь означало бы заголовок «Звонок с », который выглядит как
    опечатка, и заголовок «Звонок», который выглядит исправным. Второй хуже:
    он не отличим от верного.
    """
    assert call_title(EXTERNAL_NUMBER) == f"Звонок с {EXTERNAL_NUMBER}"
    # Имя подставляется КАК ПРИШЛО: падеж продукт не склоняет и склонять не
    # умеет — то же решение и та же запись, что у `FEED_SESSION_TITLE` и у
    # заголовка сессии мессенджера. У звонка цена решения ниже прочих: вторая
    # сторона чаще всего НОМЕР, а номер не склоняется вовсе.
    assert call_title("Марина Соколова") == "Звонок с Марина Соколова"
    with pytest.raises(ValueError):
        call_title("   ")


# ---------------------------------------------------------------------------
# Ключ разговора
# ---------------------------------------------------------------------------


def test_two_legs_of_one_conversation_share_the_key_and_not_the_channel_id() -> None:
    """Ключ — ``linkedid``; ``Channel.id`` у плеч РАЗНЫЕ, и это проверяется тоже.

    Вторая половина обязательна: без неё узел был бы зелен и на фикстурах, у
    которых ``Channel.id`` совпадает, — то есть проверял бы согласие двух копий
    одного числа, а не выбор ключа.
    """
    leg_a, leg_b = _event("stasis_start_leg_a"), _event("stasis_start_leg_b")
    assert leg_a["channel"]["id"] != leg_b["channel"]["id"], (
        "фикстуры плеч несут ОДИН Channel.id — узел ниже перестал быть способным покраснеть"
    )
    assert call_id_of(leg_a) == CONVERSATION_KEY
    assert call_id_of(leg_b) == CONVERSATION_KEY


def test_a_snapshot_without_channelvars_refuses_loudly_and_names_the_repair() -> None:
    """Нет ``linkedid`` ⇒ ГРОМКИЙ отказ, называющий и настройку, и запасной путь.

    Тихий откат на ``Channel.id`` запрещён: он дал бы дубли строк истории,
    неотличимые от двух настоящих звонков, — то есть починил бы прогон и сломал
    продукт.

    У фикстуры ключа ``channelvars`` НЕТ ВОВСЕ (а не пустой объект): приёмник,
    написанный против пустого объекта, упал бы на ``KeyError`` там, где обязан
    был назвать причину.
    """
    with pytest.raises(LinkedIdMissing) as refusal:
        call_id_of(_event("stasis_start_without_channelvars"))
    said = str(refusal.value)
    for piece in ("ari.conf", "channelvars", "CHANNEL(linkedid)", "/variable"):
        assert piece in said, (
            f"отказ не называет {piece!r}: чинить его будет некому; сказано {said!r}"
        )
    assert "1773577208.5031" not in said, (
        "отказ предъявил Channel.id как значение: следующий читатель подставит его "
        "ключом, и дубли строк истории станут неотличимы от двух настоящих звонков"
    )


# ---------------------------------------------------------------------------
# Диспетчер: что приёмник берёт, а что отбрасывает
# ---------------------------------------------------------------------------


def test_the_noisy_event_is_dropped_by_the_first_line_of_the_dispatch() -> None:
    """``ChannelVarset`` отбрасывается ПЕРВОЙ строкой — так делает и образец ARI.

    Он приходит на каждую установку переменной канала, в том числе на
    ``MIXMONITOR_FILENAME``, и несёт полный снапшот — то есть выглядит ровно как
    событие, на котором можно завести звонок. Приёмник, не отбросивший его,
    завёл бы строку на записи файла.
    """
    assert NOISY_EVENT_TYPE == "ChannelVarset"
    assert NOISY_EVENT_TYPE not in CALL_EVENT_TYPES
    assert event_is_recordable(_event("channel_varset_noise")) is False


@pytest.mark.parametrize(
    ("name", "recordable"),
    [
        ("stasis_start_leg_a", True),
        ("stasis_start_leg_b", True),
        ("channel_destroyed_answered", True),
        ("channel_destroyed_without_cause", True),
        ("stasis_end_leg_a", False),
        ("recording_finished", False),
        ("channel_varset_noise", False),
    ],
)
def test_the_dispatch_takes_only_the_two_kinds_that_carry_the_whole_call(
    name: str, recordable: bool
) -> None:
    """Два типа заводят строку, остальные отбрасываются — поимённо, а не «прочее».

    ``StasisStart`` и ``ChannelDestroyed`` несут ПОЛНЫЙ снапшот канала, то есть
    всё, из чего строится строка: ключ, вторую сторону, время начала и состояние.
    ``StasisEnd`` несёт снапшот, но не несёт ни причины, ни конца разговора —
    канал всего лишь вышел из приложения; ``RecordingFinished`` не несёт канала
    вовсе и относится к пути ARI-``record``, который присоединяет запись
    отдельной командой (план ``09-07``).

    Список объявлен множеством, а не веткой ``if``: неизвестный тип обязан
    отбрасываться, а не угадываться, и «отбрасывается всё, чего нет в списке» —
    единственная форма, которая это гарантирует.
    """
    assert event_is_recordable(_event(name)) is recordable


def test_an_unknown_event_type_is_dropped_and_not_guessed() -> None:
    """Тип, которого продукт не знает, — отброшен. Даже со снапшотом внутри.

    Asterisk присылает десятки типов канальных событий, и новые прибавляются с
    версиями. Приёмник, решающий по наличию ``channel``, заводил бы строку на
    ``ChannelHold``, ``ChannelDtmfReceived`` и всём остальном, что несёт
    снапшот.
    """
    event = _event("stasis_start_leg_a")
    event["type"] = "ChannelDtmfReceived"
    assert event_is_recordable(event) is False
