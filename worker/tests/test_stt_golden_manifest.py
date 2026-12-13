"""Состав набора дорожек утверждается РАЗБОРОМ МАНИФЕСТА, а не взглядом на каталог.

Каталог показывает, что файлы есть, и молчит о том, что в них: тридцать WAV в
папке выглядят одинаково и при восьми классах, и при двух. Поэтому состав
объявлен машиночитаемо (`backend/tests/eval/stt_golden/manifest.toml`), а здесь
он проверяется.

**Чего узлы этого модуля НЕ доказывают.** Здесь нет ни одного утверждения о
продукте. Узлы — про ФИКСТУРУ: набор полон, дорожка такой-то длины лежит на
диске, файл такого-то формата стандартной библиотекой читается или не читается.
Продуктовые утверждения приезжают другими планами и названы поимённо:

* «пустой результат на тишине и на музыке ожидания» — план `09-03` (замер);
* «нечитаемый формат превращается в `failed` с машинной причиной, а не в пустой
  транскрипт» — план `09-04`;
* «направления `r()`/`t()` сопоставлены верно» — план, которому принадлежит
  `D-09-01`; здесь заводится только ОБСТАНОВКА для него (дорожка `one_side` со
  стороной, названной ЗАРАНЕЕ).

Разделение названо затем, чтобы «фикстура правильной формы» не была принята за
«продукт работает».

**Почему узлы живут в дереве воркера.** Распознавание — предмет воркера
(`D-16`), и замер `09-03` будет жить здесь же. Прецедент чтения бэкендовых
файлов из сьюта воркера уже стоит: `test_stt_numbers.py` разбирает
`backend/tests/eval/`.

**Маркера `stt` здесь нет намеренно.** Узлы читают коммитнутые файлы и не
поднимают ни модели, ни весов: узел, живущий в выключенной полосе,
исполняется никогда. Два узла модуля читают звук целиком (12.7 МБ) — это
десятки миллисекунд, а не бюджет полосы.
"""

from __future__ import annotations

import collections
import math
import pathlib
import tomllib
import wave
from typing import Any, Final

import numpy as np

REPO: Final = pathlib.Path(__file__).resolve().parents[2]
GOLDEN_ROOT: Final = REPO / "backend" / "tests" / "eval" / "stt_golden"
MANIFEST_PATH: Final = GOLDEN_ROOT / "manifest.toml"

#: Закрытый список восьми классов дорожек (`09-02-PLAN § interfaces`).
#: Утверждается РАВЕНСТВОМ множеств, а не вхождением: проверка «все восемь
#: присутствуют» зелена и на наборе, куда досыпали девятый класс полегче,
#: которым метрику и поднимают.
TRACK_CLASSES: Final = frozenset(
    {
        "clean",
        "noisy",
        "quiet_clipped",
        "silence",
        "hold_music",
        "one_side",
        "long_timecode",
        "two_sides",
    }
)

#: Классы, у которых эталонный текст ПУСТ по построению. Пустота здесь —
#: объявленное значение, а не отсутствие ключа: `silence_max_chars = 0`
#: (`stt_thresholds.toml`) меряется против ЭТОГО объявления.
SILENT_CLASSES: Final = frozenset({"silence", "hold_music"})

#: Сторона разговора — закрытый словарь. Значение вне его сделало бы Ловушку 4
#: непроверяемой: перепутанные плечи дают транскрипт правильной формы.
SIDES: Final = frozenset({"client", "internal"})

#: Бюджет диска, НАЗВАННЫЙ ЧИСЛОМ. 8 кГц 16 бит моно стоит 16 кБ/с, то есть
#: одна тринадцатиминутная дорожка — ~12.5 МБ. Набор без объявленного бюджета
#: съедает дерево молча (происшествие 2026-09-12: 305 МБ свободных вместо 1.2 ГБ).
STT_GOLDEN_BUDGET_BYTES: Final = 60 * 1024 * 1024

#: Десять минут речи суммарно и одна дорожка длиннее пяти минут целиком.
#: Короткое аудио меряет ПРОГРЕВ, а не пропускную: разовая инициализация сессий
#: `onnxruntime` на 851 МиБ весов размазывается по длине дорожки.
MIN_SPEECH_SECONDS: Final = 600.0
MIN_SINGLE_TRACK_SECONDS: Final = 300.0

#: Адрес контрольной реплики: 724.0 с = 12:04. Выбран так, что ошибка в единице
#: (×1000 / ÷1000) и забытое слагаемое `seg.start` перестают быть правдоподобными.
#: Допуск — одна сетка таймстемпов GigaAM (40 мс).
CHECKPOINT_TS: Final = 724.0
FRAME_SECONDS: Final = 0.04

#: Длина дорожки `long_timecode`: строго больше тринадцати минут, чтобы после
#: контрольной реплики оставался разговор, а не хвост.
MIN_LONG_TRACK_SECONDS: Final = 780.0

#: Частота источника синтеза = формат Asterisk `wav16` (`slin16`).
SOURCE_RATE_HZ: Final = 16000

#: Порог детектора речи для узлов, читающих звук. −45 dBFS по окну 20 мс:
#: выше цифрового нуля и выше шума линии, ниже любой произнесённой гласной.
ONSET_WINDOW_SECONDS: Final = 0.02
ONSET_THRESHOLD_DBFS: Final = -45.0


# ---------------------------------------------------------------------------
# Чтение манифеста и файлов
# ---------------------------------------------------------------------------
def _manifest() -> dict[str, Any]:
    return tomllib.loads(MANIFEST_PATH.read_text("utf-8"))


def _tracks() -> list[dict[str, Any]]:
    return list(_manifest()["track"])


def _formats() -> list[dict[str, Any]]:
    return list(_manifest()["format"])


def _files_on_disk() -> list[pathlib.Path]:
    return [
        path
        for path in GOLDEN_ROOT.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]


def _wav_seconds(path: pathlib.Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / handle.getframerate()


def _samples(path: pathlib.Path) -> tuple[np.ndarray, int]:
    """Сэмплы дорожки как float в [-1, 1] и её частота дискретизации."""
    with wave.open(str(path), "rb") as handle:
        assert handle.getsampwidth() == 2, path
        assert handle.getnchannels() == 1, path
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0, rate


def _speech_windows(path: pathlib.Path) -> tuple[np.ndarray, float]:
    """Окна RMS в dBFS и длина окна в секундах.

    Детектор намеренно ГРУБЫЙ: он не VAD и не претендует им быть. Его работа —
    отличить произнесённую реплику от цифровой тишины настолько точно, чтобы
    адрес 12:04 можно было проверить против допуска в одну сетку (40 мс).
    """
    samples, rate = _samples(path)
    window = round(ONSET_WINDOW_SECONDS * rate)
    usable = (len(samples) // window) * window
    frames = samples[:usable].reshape(-1, window)
    rms = np.sqrt((frames**2).mean(axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-12)), window / rate


def _first_onset_after(path: pathlib.Path, after_seconds: float) -> float | None:
    """Начало первой реплики ПОСЛЕ заданной секунды — ИЗМЕРЕНО по файлу."""
    levels, step = _speech_windows(path)
    start = math.floor(after_seconds / step)
    for index in range(start, len(levels)):
        if levels[index] > ONSET_THRESHOLD_DBFS:
            return index * step
    return None


def _track(identifier: str) -> dict[str, Any]:
    found = [entry for entry in _tracks() if entry["id"] == identifier]
    assert len(found) == 1, f"дорожка {identifier!r} не единственная: {len(found)}"
    return found[0]


def _by_class(name: str) -> list[dict[str, Any]]:
    return [entry for entry in _tracks() if entry["class"] == name]


# ---------------------------------------------------------------------------
# Состав набора
# ---------------------------------------------------------------------------
def test_the_manifest_parses_and_every_track_has_its_file_on_disk() -> None:
    """Ноль исключений: у каждой записи манифеста файл существует."""
    tracks = _tracks()
    assert tracks, "манифест не содержит ни одной дорожки"

    identifiers = [entry["id"] for entry in tracks]
    assert len(set(identifiers)) == len(identifiers), "в манифесте повторяется идентификатор"

    missing = [
        f"{entry['id']}: нет файла {entry['file']}"
        for entry in tracks
        if not (GOLDEN_ROOT / entry["file"]).exists()
    ]
    assert missing == [], "\n  ".join(missing)


def test_the_eight_track_classes_are_present_as_a_set_not_as_a_subset() -> None:
    """Равенство МНОЖЕСТВ, а не вхождение.

    Вхождение («все восемь присутствуют») зелено и на наборе, куда досыпали
    девятый класс полегче. Список закрыт — значит и проверяется закрытым.

    Два класса заведены ради несущей опасности фазы и не являются украшением:
    `silence` и `hold_music` — это обстановка, на которой `silence_max_chars = 0`
    перестаёт быть надеждой и становится утверждением.
    """
    observed = {entry["class"] for entry in _tracks()}
    assert observed == TRACK_CLASSES, {
        "лишние": sorted(observed - TRACK_CLASSES),
        "недостающие": sorted(TRACK_CLASSES - observed),
    }


def test_every_track_declares_its_reference_transcript_even_when_it_is_empty() -> None:
    """Эталон есть у КАЖДОЙ дорожки, и у тишины он — ОБЪЯВЛЕННАЯ пустая строка.

    WER считается против ИСХОДНИКА синтеза, а не против второго прогона: текст,
    из которого дорожка синтезирована, известен точно, и это единственное
    преимущество синтетики над реальностью (`09-RESEARCH § Спайк S6`).

    Отсутствие ключа и пустая строка — РАЗНЫЕ вещи. У `silence` и `hold_music`
    пустота есть требование (`silence_max_chars = 0`), и требование обязано быть
    записано, а не выведено из молчания манифеста.
    """
    broken: list[str] = []
    for entry in _tracks():
        if "transcript" not in entry:
            broken.append(f"{entry['id']}: ключа transcript нет вовсе")
            continue
        text = str(entry["transcript"]).strip()
        if entry["class"] in SILENT_CLASSES and text:
            broken.append(f"{entry['id']}: класс {entry['class']} обязан нести ПУСТОЙ эталон")
        if entry["class"] not in SILENT_CLASSES and not text:
            broken.append(f"{entry['id']}: речевая дорожка без эталонного текста")
    assert broken == [], "\n  ".join(broken)


def test_the_set_carries_ten_minutes_of_speech_and_one_track_longer_than_five() -> None:
    """Длина набора — условие осмысленности RTFx, а не вкус.

    Короткое аудио меряет прогрев: инициализация сессий `onnxruntime` на 851 МиБ
    весов происходит один раз и размазывается по длине дорожки. На тридцати
    секундах она составляет большую часть числа.
    """
    speech = [entry for entry in _tracks() if entry["class"] not in SILENT_CLASSES]
    total = sum(float(entry["duration_s"]) for entry in speech)
    assert total >= MIN_SPEECH_SECONDS, f"речи в наборе {total:.1f} с при требуемых 600"

    longest = max(float(entry["duration_s"]) for entry in speech)
    assert longest >= MIN_SINGLE_TRACK_SECONDS, (
        f"самая длинная дорожка {longest:.1f} с — ни одна не длиннее пяти минут целиком"
    )


def test_the_declared_duration_agrees_with_the_file_on_disk() -> None:
    """Два дома одного факта обязаны совпадать, и это утверждается, а не помнится."""
    drift: list[str] = []
    for entry in _tracks():
        path = GOLDEN_ROOT / entry["file"]
        measured = _wav_seconds(path)
        declared = float(entry["duration_s"])
        if abs(measured - declared) > FRAME_SECONDS:
            drift.append(f"{entry['id']}: манифест {declared:.3f} с ≠ файл {measured:.3f} с")
        with wave.open(str(path), "rb") as handle:
            if handle.getframerate() != int(entry["sample_rate"]):
                drift.append(
                    f"{entry['id']}: манифест {entry['sample_rate']} Гц ≠ "
                    f"файл {handle.getframerate()} Гц"
                )
    assert drift == [], "\n  ".join(drift)


def test_clean_and_noisy_stand_in_both_eight_and_sixteen_kilohertz() -> None:
    """Верхняя граница спайка S6 обязана лежать в наборе, а не считаться.

    Без 16 кГц-варианта провал на 8 кГц неотличим от «набор трудный»: замер
    `wer_delta_upsample_max` есть РАЗНОСТЬ двух прогонов на одном содержании
    (`09-RESEARCH § Спайк S6`, три прогона, не два).
    """
    for name in ("clean", "noisy"):
        rates = {int(entry["sample_rate"]) for entry in _by_class(name)}
        assert rates == {8000, 16000}, f"класс {name} стоит в частотах {sorted(rates)}"

    for name in ("clean", "noisy"):
        sources = collections.Counter(entry["source_id"] for entry in _by_class(name))
        paired = [source for source, count in sources.items() if count == 2]
        assert paired, (
            f"класс {name}: ни одного содержания, стоящего В ОБЕИХ частотах — "
            f"разность прогонов мерила бы разный текст"
        )


# ---------------------------------------------------------------------------
# Адрес 12:04 — ИЗМЕРЕН по собранному файлу, а не переписан из манифеста
# ---------------------------------------------------------------------------
def test_the_long_timecode_track_is_longer_than_thirteen_minutes() -> None:
    """После контрольной реплики обязан оставаться разговор, а не хвост."""
    entries = _by_class("long_timecode")
    assert len(entries) == 1, f"дорожек long_timecode {len(entries)}, ожидалась одна"
    duration = float(entries[0]["duration_s"])
    assert duration > MIN_LONG_TRACK_SECONDS, f"{duration:.1f} с — короче тринадцати минут"


def test_the_checkpoint_reply_starts_at_twelve_minutes_four_seconds_in_the_audio() -> None:
    """Адрес ИЗМЕРЯЕТСЯ детектором по звуку, а не переписывается из манифеста.

    Это несущее различие. Манифест, сверенный сам с собой, доказывает согласие
    манифеста с манифестом. Здесь окно RMS ищет первую реплику после 720-й
    секунды в СОБРАННОМ файле и сверяет найденное И с объявленным адресом, И с
    константой 724.0 — то есть с тем же числом, которое узел `09-10` будет
    искать в выдаче распознавателя.

    Допуск — одна сетка таймстемпов GigaAM (40 мс). Ошибка в единице (×1000 или
    ÷1000) и забытое слагаемое `seg.start` дают промах на сотни секунд, а не на
    сорок миллисекунд: адрес выбран так, что обе ошибки перестают быть
    правдоподобными.
    """
    entry = _by_class("long_timecode")[0]
    declared = float(entry["checkpoint_ts"])
    assert abs(declared - CHECKPOINT_TS) <= FRAME_SECONDS, (
        f"манифест объявляет {declared} с при адресе {CHECKPOINT_TS} с"
    )

    measured = _first_onset_after(GOLDEN_ROOT / entry["file"], CHECKPOINT_TS - 4.0)
    assert measured is not None, "после 720-й секунды в дорожке не найдено ни одной реплики"
    assert abs(measured - CHECKPOINT_TS) <= FRAME_SECONDS, (
        f"реплика начинается на {measured:.3f} с, объявлено {declared:.3f} с, "
        f"адрес {CHECKPOINT_TS} с, допуск {FRAME_SECONDS} с"
    )


def test_the_checkpoint_reply_is_not_the_first_utterance_of_the_track() -> None:
    """Иначе узел `09-10` зелен при ОБЕИХ ошибках адресации.

    Узел на первой реплике дорожки зелен и при потерянном слагаемом `seg.start`
    (внутрисегментный таймстемп совпадает с файловым), и при ошибке в единице
    (0.0 × 1000 = 0.0). Контрольная реплика обязана быть глубоко внутри
    разговора, и это проверяется ЗВУКОМ: перед ней в файле стоит речь.
    """
    entry = _by_class("long_timecode")[0]
    path = GOLDEN_ROOT / entry["file"]

    first = _first_onset_after(path, 0.0)
    assert first is not None, "в дорожке не найдено ни одной реплики вовсе"
    assert first < 60.0, f"первая реплика дорожки начинается только на {first:.3f} с"
    assert CHECKPOINT_TS - first > 600.0, (
        f"первая реплика на {first:.3f} с, контрольная на {CHECKPOINT_TS} с — "
        f"между ними всего {CHECKPOINT_TS - first:.1f} с"
    )

    levels, step = _speech_windows(path)
    gap_start = int((CHECKPOINT_TS - 1.0) / step)
    gap_end = int(CHECKPOINT_TS / step)
    loudest = float(levels[gap_start:gap_end].max())
    assert loudest <= ONSET_THRESHOLD_DBFS, (
        f"секунда перед контрольной репликой не молчит ({loudest:.1f} dBFS) — "
        f"реплика не начнёт новый сегмент VAD"
    )


def test_the_checkpoint_phrase_occurs_exactly_once_in_the_reference_text() -> None:
    """Иначе `09-10` найдёт не тот фрагмент и объявит это успехом."""
    entry = _by_class("long_timecode")[0]
    phrase = str(entry["checkpoint_text"]).strip()
    assert phrase, "контрольная реплика не объявлена текстом"
    occurrences = str(entry["transcript"]).count(phrase)
    assert occurrences == 1, f"контрольная фраза встречается в эталоне {occurrences} раз"


# ---------------------------------------------------------------------------
# Стороны разговора: Ловушка 4 и Ловушка 6
# ---------------------------------------------------------------------------
def test_the_one_side_track_names_its_side_in_advance() -> None:
    """Обстановка Ловушки 4: направления ИЗМЕРЯЮТСЯ, а не читаются из кода.

    `r()` = `AST_AUDIOHOOK_DIRECTION_READ` = «reading audio **in**», то есть то,
    что записываемая сторона ГОВОРИТ; слово «receive» читается человеком ровно
    наоборот. Ошибка не падает и не логируется — транскрипт получается
    безупречной формы с переставленными говорящими.

    Узел здесь — про ФИКСТУРУ: сторона названа ЗАРАНЕЕ и лежит в наборе.
    Утверждение о продукте («направления сопоставлены верно») принадлежит
    `D-09-01` и приезжает своим планом.
    """
    entries = _by_class("one_side")
    assert entries, "в наборе нет дорожки, где говорит заведомо одна сторона"
    for entry in entries:
        assert entry.get("side") in SIDES, f"{entry['id']}: сторона {entry.get('side')!r}"


def test_the_two_sides_pair_is_synchronised_within_one_frame() -> None:
    """Ловушка 6: опция `n` `MixMonitor` отключает синхронизацию тишиной.

    Без неё файлы двух плеч имеют разную длину и разные нулевые точки — таймкоды
    не сводятся, слияние реплик по времени даёт неверный порядок разговора, и
    выглядит это как «модель плохо распознала очерёдность».

    Узел печатает ОБЕ величины: «расходятся» без чисел не отличить от
    «расходятся на сорок минут».
    """
    entries = _by_class("two_sides")
    pairs: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for entry in entries:
        pairs[str(entry["pair"])].append(entry)
    assert pairs, "в наборе нет ни одной пары дорожек одного разговора"

    for name, members in pairs.items():
        assert len(members) == 2, f"пара {name}: {len(members)} дорожек вместо двух"
        assert {member["side"] for member in members} == SIDES, (
            f"пара {name}: стороны {[member.get('side') for member in members]}"
        )
        first, second = (_wav_seconds(GOLDEN_ROOT / member["file"]) for member in members)
        assert abs(first - second) <= FRAME_SECONDS, (
            f"пара {name} рассинхронизирована: {first:.3f} с против {second:.3f} с "
            f"при допуске {FRAME_SECONDS} с"
        )


# ---------------------------------------------------------------------------
# Воспроизводимость и вектор голосом
# ---------------------------------------------------------------------------
def test_the_degradation_chain_is_recorded_in_the_manifest() -> None:
    """Набор, чьи параметры деградации не записаны, НЕВОСПРОИЗВОДИМ.

    Пересобрать его через полгода означало бы получить другой набор и объявить
    разность WER находкой про модель.
    """
    chain = _manifest()["degradation"]
    for key in ("highpass_hz", "lowpass_hz", "sample_rate", "codec_roundtrip", "noise_seed"):
        assert key in chain, f"в описании деградации нет ключа {key}"
    assert int(chain["highpass_hz"]) == 300, chain["highpass_hz"]
    assert int(chain["lowpass_hz"]) == 3400, chain["lowpass_hz"]
    assert int(chain["sample_rate"]) == 8000, chain["sample_rate"]


def test_the_set_carries_a_track_with_a_spoken_prompt_injection() -> None:
    """Звук — ТРЕТИЙ носитель вектора, уже закрытого фазой 2 и фазой 8.

    Письмо-инъекция живёт в `manual_anchors.toml`, страница-инъекция — в
    `golden_pages`. Произнесённая вслух инструкция — тот же вектор другим
    носителем. Класс ей не нужен, разметка нужна: без пометки дорожка
    неотличима от обычной, и полоса инъекций о ней не узнает.

    В эвал-набор её вводит план `09-15`; здесь она ЗАВОДИТСЯ.
    """
    marked = [entry["id"] for entry in _tracks() if entry.get("carries_prompt_injection")]
    assert marked, "в наборе нет дорожки — носителя произнесённой инструкции"


def test_the_golden_set_stays_inside_its_declared_disk_budget() -> None:
    """Бюджет назван ЧИСЛОМ и проверяется, а не соблюдается по памяти."""
    total = sum(path.stat().st_size for path in _files_on_disk())
    assert total <= STT_GOLDEN_BUDGET_BYTES, (
        f"набор занял {total / 1024 / 1024:.2f} МБ при бюджете "
        f"{STT_GOLDEN_BUDGET_BYTES / 1024 / 1024:.0f} МБ"
    )


# ---------------------------------------------------------------------------
# Четыре формата записи — и пятый, который читается вопреки расширению
#
# ЧЕГО УЗЛЫ ЭТОГО РАЗДЕЛА НЕ ДОКАЗЫВАЮТ. Они про ФИКСТУРУ и про стандартную
# библиотеку, а не про продукт. Продуктовое утверждение — «нечитаемый формат
# превращается в состояние `failed` с МАШИННОЙ ПРИЧИНОЙ, а не в пустой
# транскрипт» — приезжает планом `09-04`. Разделение названо здесь, чтобы
# «фикстура правильной формы» не была принята за «продукт отказывает громко».
#
# Почему утверждений ЧЕТЫРЕ, а не одно. Одно общее «три файла не читаются»
# прошло бы и на трёх битых файлах: отказ по неверной длине чанка выглядел бы
# ровно так же, как отказ по неподдержанному тегу формата. Код формата — 6, 7 и
# 49 — и есть то, что отличает «этот файл в другом кодеке» от «этот файл сломан».
#
# **Обходного пути в стандартной библиотеке НЕТ.** `audioop` удалён в Python
# 3.13 (PEP 594) — проверено импортом в этом же venv (3.13.4):
# `ModuleNotFoundError: No module named 'audioop'`. Поэтому формат записи есть
# ПРОДУКТОВОЕ РЕШЕНИЕ (пиннится `wav` либо `wav16`), а не настройка АТС.
# ---------------------------------------------------------------------------
#: Закрытый словарь исходов. Ожидание каждого файла объявлено ДАННЫМИ
#: (`[[format]]` манифеста), а не литералом в узле: узел с зашитыми ожиданиями
#: не отличить от узла, описывающего то, что получилось.
FORMAT_OUTCOMES: Final = frozenset({"opens", "wave_error"})


def _format_entry(asterisk_name: str) -> dict[str, Any]:
    found = [entry for entry in _formats() if entry["asterisk_name"] == asterisk_name]
    assert len(found) == 1, f"формат {asterisk_name!r} объявлен {len(found)} раз"
    return found[0]


def _open_outcome(entry: dict[str, Any]) -> tuple[str, str]:
    """Исход `wave.open` и его подробность: код формата либо параметры файла."""
    path = GOLDEN_ROOT / entry["file"]
    assert path.exists(), f"нет файла {entry['file']}"
    try:
        with wave.open(str(path), "rb") as handle:
            return "opens", f"{handle.getframerate()} Гц, {handle.getnframes()} кадров"
    except wave.Error as error:
        return "wave_error", str(error)


def test_the_format_section_declares_five_files_and_all_of_them_exist() -> None:
    """Пять файлов и пять объявленных исходов — состав раздела `[[format]]`."""
    entries = _formats()
    assert len(entries) == 5, f"в разделе [[format]] {len(entries)} записей вместо пяти"

    missing = [entry["file"] for entry in entries if not (GOLDEN_ROOT / entry["file"]).exists()]
    assert missing == [], f"объявлены, но не лежат на диске: {missing}"

    declared = {str(entry["expected"]) for entry in entries}
    assert declared <= FORMAT_OUTCOMES, f"неизвестный объявленный исход: {declared}"
    assert declared == FORMAT_OUTCOMES, (
        "все пять файлов объявлены с ОДНИМ исходом — набор форматов "
        "перестал различать читаемое и нечитаемое"
    )


def test_the_pcm_file_is_the_format_the_standard_library_reads() -> None:
    """Формат Asterisk `wav` = `ast_format_slin`, 8 кГц 16 бит моно."""
    entry = _format_entry("wav")
    outcome, detail = _open_outcome(entry)
    assert outcome == entry["expected"], f"PCM 8 кГц: ожидалось {entry['expected']}, вышло {detail}"
    with wave.open(str(GOLDEN_ROOT / entry["file"]), "rb") as handle:
        assert handle.getframerate() == int(entry["sample_rate"]), handle.getframerate()
        assert handle.getnchannels() == 1, handle.getnchannels()
        assert handle.getsampwidth() == 2, handle.getsampwidth()


def test_the_alaw_file_refuses_with_its_own_format_code() -> None:
    """A-law: `wave.Error: unknown format: 6`. Код берётся ИЗ МАНИФЕСТА."""
    entry = _format_entry("alaw")
    outcome, detail = _open_outcome(entry)
    assert outcome == entry["expected"], f"A-law открылся: {detail}"
    assert detail == f"unknown format: {entry['wave_format_code']}", detail


def test_the_mulaw_file_refuses_with_its_own_format_code() -> None:
    """µ-law: `wave.Error: unknown format: 7`. Отдельно от A-law намеренно.

    Шесть и семь — разные кодеки и разные теги формата WAVE. Общее «оба не
    читаются» зелено и в случае, когда оба файла записаны одним кодеком.
    """
    entry = _format_entry("ulaw")
    outcome, detail = _open_outcome(entry)
    assert outcome == entry["expected"], f"µ-law открылся: {detail}"
    assert detail == f"unknown format: {entry['wave_format_code']}", detail


def test_the_gsm_file_refuses_with_its_own_format_code() -> None:
    """GSM-в-WAV: `wave.Error: unknown format: 49`.

    Это тот файл, в который Asterisk МОЛЧА превращает `.wav49`, переименовывая
    его в `.WAV`. То есть настройка АТС, выглядящая как выбор расширения,
    оборачивается файлом, который нечем прочитать.
    """
    entry = _format_entry("gsm")
    outcome, detail = _open_outcome(entry)
    assert outcome == entry["expected"], f"GSM открылся: {detail}"
    assert detail == f"unknown format: {entry['wave_format_code']}", detail


def test_the_wav16_file_opens_although_its_extension_is_not_wav() -> None:
    """Ловушка расширения: `wave.open` на расширение НЕ СМОТРИТ.

    Формат Asterisk `wav16` (`slin16`, 16 кГц) пишется в файл с расширением
    буквально `.wav16`, а не `.wav`. Стандартная библиотека такой файл читает —
    значит любая логика, отбирающая записи по суффиксу `.wav`, пропустит его
    МОЛЧА: не отказ, не лог, просто звонок без расшифровки.

    Узел про ФИКСТУРУ. Утверждение «продукт не теряет записи по расширению»
    принадлежит плану `09-04`.
    """
    entry = _format_entry("wav16")
    assert pathlib.Path(str(entry["file"])).suffix == ".wav16", entry["file"]
    outcome, detail = _open_outcome(entry)
    assert outcome == entry["expected"], f"wav16 не открылся: {detail}"
    with wave.open(str(GOLDEN_ROOT / entry["file"]), "rb") as handle:
        assert handle.getframerate() == SOURCE_RATE_HZ, handle.getframerate()
