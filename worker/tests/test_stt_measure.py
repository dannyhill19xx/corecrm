"""Замер распознавания речи на золотом наборе: RTFx, WER, разделимость logprob.

**Зачем модуль существует.** План `09-01` объявил шесть порогов ДО первого
прогона, план `09-02` построил набор, на котором меряют. Здесь появляются
ЧИСЛА, и обе развилки фазы — ветка распознавания (`09-04`) и ранг четвёртого
класса очереди (`09-05`) — принимаются ИЗ них, а не до них.

**ЧТО ИМЕННО МЕРЯЕТСЯ, и почему именно это.** Спайк `S5` в `STACK.md`
поставлен как «пройдёт ли RTFx стоп-условие». Постановка устарела: RTFx
опубликован издателем `onnx-asr` — E2E RNN-T 41.9 против E2E CTC 59.0 на
AMD Ryzen 7 9800X3D, — и стоп-условие `rtfx_min = 2.0` сработало бы только на
машине, которая медленнее эталона в 21 раз (класс «одноплатник»: Cortex-A53
даёт 1.5). Поэтому настоящая ценность замера другая: **сколько СЕКУНД СЛОТА
стоит звонок эталонной длины**. Это единственное число, которым назначается
ранг четвёртого класса очереди, и им же закрывается `D-08-07`.

**Порог НЕ двигается ни при каком исходе.** Замер ниже порога — это вход в
решение о ветке, а не повод править `stt_thresholds.toml`: его историю в один
коммит стережёт узел `tests/test_stt_numbers.py`. Ни одного числового
литерала-порога в этом модуле нет, и это утверждается не дисциплиной автора, а
узлом :func:`test_no_number_of_this_run_has_a_second_home_in_the_worker_tree`,
который зовёт СКАНЕР плана `09-01`, а не свою копию правила.

**РОДОВ УЗЛОВ ЗДЕСЬ ТРИ, и они приезжают тремя задачами плана `09-03`:**

* **RTFx и секунды слота** (задача 1). Четыре величины: RTFx ветки RNN-T,
  RTFx ветки CTC (цена ветки fallback, названная ЧИСЛОМ, а не памятью о
  `STACK.md`), RTFx квантизованной ветки и секунды слота на звонок эталонной
  длины. Каждая — не меньше трёх прогонов, холодный и тёплый раздельно.
* **WER тремя прогонами одного набора** (задача 2). Порог стоит на РАЗНОСТИ
  «8 кГц вход минус 16 кГц источник», а не на абсолюте: абсолютное число
  мерило бы наш синтетический набор.
* **Разделимость logprob, ветка и квантизация** (задача 3). Порог ненадёжного
  фрагмента ВЫВОДИТСЯ из измеренной разделимости либо честно объявляется
  несуществующим.

**Прогон живёт в дереве ВОРКЕРА, а набор и порог — в дереве бэкенда, и это не
непоследовательность.** `backend/.venv` не содержит `onnx-asr`; воркер есть
единственный процесс продукта, который будет распознавать. Дом ПОРОГА и дом
НАБОРА при этом остаются там же, где у фазы 8 (`backend/tests/eval/`), потому
что второй каталог требований — это второй ответ на вопрос «где лежат
требования».

**Маркер `stt` несёт ВЕСЬ модуль.** Полоса исключена из умолчания воркера
(`addopts = "-ra -m 'not sc1 and not sdoc and not stt'"`): замеру нужны
2.08 ГиБ весов и десятки минут аудио. Без весов узлы ПРОПУСКАЮТСЯ с названной
причиной (фикстура `tests/conftest.py::stt_weights`), а под
`CORECRM_STT_REQUIRE_WEIGHTS=1` пропуск становится падением.

**ЧЕГО В ЭТОМ МОДУЛЕ НЕТ И НЕ БУДЕТ.** Ни строки продуктового конвейера
телефонии. Всё, что здесь написано, — ПРИБОР: он читает набор, объявленный
манифестом, гоняет распознаватель и порождает машиночитаемый замер
`backend/tests/eval/stt_measurement.toml`. Конвейер приезжает планами `09-04`
и далее, и ни одно число этого замера не доезжает до колонки БД или до схемы
API: наружу едет булево `unreliable`.
"""

from __future__ import annotations

import json
import re
import statistics
import subprocess  # nosec B404 — замер поднимает СВОЙ интерпретатор, см. _spawn
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Final

import pytest

from tests.stt_profile_support import stt_pins_by_name

pytestmark = pytest.mark.stt

#: Корень репозитория: `worker/tests/x.py` → `worker/tests` → `worker` → корень.
#: Форма списана с `tests/test_stt_numbers.py` дословно вместе с доводом: второй
#: способ добраться до корня разошёлся бы с первым при первом же переносе файла.
REPO: Final = Path(__file__).resolve().parents[2]

#: Манифест набора. Состав замера берётся ОТСЮДА, а не обходом каталога:
#: каталог показывает, что файлы есть, и молчит о том, что в них. Путь
#: записывается В ЗАМЕР ключом `golden_set` — так читатель замера узнаёт, по
#: чему считали, не заглядывая в код прибора.
GOLDEN_SET_RELATIVE: Final = "backend/tests/eval/stt_golden/manifest.toml"
GOLDEN_SET_PATH: Final = REPO / GOLDEN_SET_RELATIVE

#: Машиночитаемый результат. ПОРОЖДАЕТСЯ ПРОГОНОМ и переписывается целиком.
MEASUREMENT_RELATIVE: Final = "backend/tests/eval/stt_measurement.toml"
MEASUREMENT_PATH: Final = REPO / MEASUREMENT_RELATIVE

#: Профиль железа: туда уезжает слагаемое памяти под распознаванием (`D-09-04`)
#: и оттуда берётся `sha256` энкодера — ревизия весов, которая поедет в версию
#: транскрипта планом `09-04`.
PROFILE_RELATIVE: Final = "deploy/hardware-profile.toml"
PROFILE_PATH: Final = REPO / PROFILE_RELATIVE

#: Длина ЭТАЛОННОГО звонка в секундах. Объявляется ЧИСЛОМ, а не
#: подразумевается: «секунды слота на звонок» без названной длины звонка —
#: величина без единицы. Четырнадцать минут — правдоподобная длина разговора
#: сопровождения, и именно она даёт сравнимое число: при RTFx 8 это 105 с
#: слота, при RTFx 4 — 210 с. Сравнивать есть с чем: ход агента — 258.9 с
#: одного холодного prefill (замер `06-21`), разбор документа — ~36 с потолка
#: (замер `08-04`).
REFERENCE_CALL_SECONDS: Final = 840.0

#: Числа пишутся в файл с ЧЕТЫРЬМЯ знаками после запятой, и всякое тождество,
#: пересчитанное ИЗ файла, верно с точностью округления своих слагаемых. Допуск
#: равен двум округлениям — по одному на слагаемое. Узел с допуском 1e-9 краснел
#: бы от ФОРМАТА ЗАПИСИ, а не от расхождения: прогнано, 0.0461 в файле против
#: 0.1118 − 0.0658 = 0.0460 из файла же.
FILE_PRECISION: Final = 1e-4

#: Сколько прогонов стоит за каждой величиной. Один прогон на ноутбуке с
#: термотроттлингом числом не является; печатаются `min`/`median`/`max`.
RUNS: Final = 3

#: Сколько проходов по набору делает ОДИН процесс замера. Первый идёт сразу
#: после загрузки и даёт ХОЛОДНОЕ число, второй — ТЁПЛОЕ. Меньше двух проходов
#: не позволило бы разделить их вовсе, больше — умножило бы и без того
#: десятки минут.
PASSES_PER_SAMPLE: Final = 2

#: Потоки ONNX Runtime. РАВНЫ продуктовым, и это не стиль: умолчание
#: `onnxruntime` — число ядер, и замер на четырёх ядрах при продукте на одном
#: есть два разных числа под одним именем (`T-09-03-03`). Число печатается в
#: замер, чтобы читатель не искал его в коде прибора.
THREADS_INTRA: Final = 1
THREADS_INTER: Final = 1

#: Потолок VAD-сегмента, при котором СДЕЛАН этот замер. Он НЕ является
#: рекомендацией: рекомендация (`vad_max_speech_duration_s`) выводится из
#: измеренного RTFx и порога задержки вытеснения. Разделены намеренно —
#: «чем мерили» и «что назначаем» суть разные числа.
VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN: Final = 20.0

#: Три конфигурации, каждую читает конкретный потребитель:
#: `rnnt_fp32` — выбор ветки; `ctc_fp32` — цена ветки fallback ЧИСЛОМ;
#: `rnnt_int8` — квантизация, которая на эталоне издателя бесплатна по скорости
#: и экономит 635 МиБ. На четырёх ядрах это может быть иначе — за этим и меряем.
CONFIGURATIONS: Final[dict[str, dict[str, str | None]]] = {
    "rnnt_fp32": {"model": "gigaam-v3-e2e-rnnt", "quantization": None},
    "ctc_fp32": {"model": "gigaam-v3-e2e-ctc", "quantization": None},
    "rnnt_int8": {"model": "gigaam-v3-e2e-rnnt", "quantization": "int8"},
}

#: Файл энкодера каждой конфигурации. Его `sha256` и есть РЕВИЗИЯ весов:
#: «ревизия», взятая из имени файла, ревизией не является. Суммы пиннит
#: `deploy/hardware-profile.toml` § `[stt.sha256]`, и сверку с диском делает
#: `tests/test_stt_numbers.py` — здесь сумма только ЧИТАЕТСЯ и едет в замер.
ENCODER_FILES: Final[dict[str, str]] = {
    "rnnt_fp32": "v3_e2e_rnnt_encoder.onnx",
    "ctc_fp32": "v3_e2e_ctc.onnx",
    "rnnt_int8": "v3_e2e_rnnt_encoder.int8.onnx",
}

#: Опубликованные издателем `onnx-asr` числа на эталонной машине
#: (AMD Ryzen 7 9800X3D, `CPUExecutionProvider`). Нужны РОВНО для одного: чтобы
#: отношение «наша машина / эталон» было посчитано, а допущение `A1` («медленнее
#: не более чем в ~10 раз») перестало быть допущением.
REFERENCE_MACHINE: Final = "AMD Ryzen 7 9800X3D"
REFERENCE_MACHINE_RTFX: Final[dict[str, float]] = {
    "rnnt_fp32": 41.9,
    "ctc_fp32": 59.0,
    "rnnt_int8": 42.5,
}

#: Процессор ЭТОЙ машины. Строка объявленная, а не добытая
#: `platform.processor()`: тот отдаёт «Intel64 Family 6 Model 140 Stepping 1»,
#: по которому следующий читатель не узнает ни числа ядер, ни поколения.
CPU: Final = "Intel Core i7-1165G7 (4C/8T)"


# ---------------------------------------------------------------------------
# Чтение набора и замера — с ГРОМКИМ отказом
# ---------------------------------------------------------------------------
def manifest() -> dict[str, Any]:
    """Разобранный манифест набора. Отсутствие файла — отказ, а не пустой словарь."""
    if not GOLDEN_SET_PATH.is_file():
        raise AssertionError(
            f"манифеста набора нет: {GOLDEN_SET_PATH}\n"
            "Он кладётся планом 09-02 генератором `build_stt_golden.py`. "
            "Без него мерить не на чем, и ни один узел этого модуля не "
            "утверждает ничего."
        )
    return tomllib.loads(GOLDEN_SET_PATH.read_text("utf-8"))


def tracks() -> list[dict[str, Any]]:
    """Дорожки набора — списком записей манифеста, в объявленном им порядке."""
    return [dict(item) for item in manifest()["track"]]


def rtfx_track_ids() -> tuple[str, ...]:
    """Состав набора RTFx: 8 кГц, речь, И ОБА знаменателя объявлены манифестом.

    **Правило отбора объявлено здесь и записано в замер, а не подразумевается.**
    Берутся дорожки, у которых (а) частота 8000 — это вход продукта;
    (б) `transcript` непуст — тишина и музыка ожидания меряют не пропускную;
    (в) объявлен `speech_s` — без него второй знаменатель пришлось бы считать
    прибором для одних дорожек и брать из манифеста для других, а это два разных
    числа под одним именем.

    Под (в) не попадает пара `two_sides`: манифест `speech_s` у неё не
    объявляет. Это исключение НАЗВАНО, а не случилось, и записано в замер
    ключом `set_excluded_ids`.
    """
    chosen = [
        str(track["id"])
        for track in tracks()
        if int(track.get("sample_rate", 0)) == 8000
        and str(track.get("transcript", "")).strip() != ""
        and "speech_s" in track
    ]
    return tuple(chosen)


def measured() -> dict[str, Any]:
    """Разобранный замер. Отсутствие файла — отказ с названной командой починки.

    Молчаливое умолчание означало бы узлы, зелёные на дереве БЕЗ замера, то есть
    ровно тот «зелёный на непрогоне», против которого написан `bin/corecrm-eval`.
    """
    if not MEASUREMENT_PATH.is_file():
        raise AssertionError(
            f"файла замера нет: {MEASUREMENT_PATH}\n"
            "Он ПОРОЖДАЕТСЯ ПРОГОНОМ этого модуля, а не набирается руками. "
            "Прогнать: cd worker && CORECRM_MODELS_DIR=... "
            "CORECRM_STT_REQUIRE_WEIGHTS=1 uv run pytest "
            "tests/test_stt_measure.py -m stt -q -rs"
        )
    return tomllib.loads(MEASUREMENT_PATH.read_text("utf-8"))


def section(name: str) -> dict[str, Any]:
    """Раздел замера по имени. Отсутствие раздела — отказ, называющий раздел."""
    document = measured()
    if name not in document:
        raise AssertionError(
            f"в замере нет раздела [{name}]: {MEASUREMENT_PATH}\n"
            f"Разделы, которые в нём есть: {sorted(document)}\n"
            "Раздел порождается своим прогоном; отсутствие означает, что прогон "
            "не состоялся, а не что мерить было нечего."
        )
    value = document[name]
    assert isinstance(value, dict), f"[{name}] не таблица: {type(value).__name__}"
    return value


def _profile() -> dict[str, Any]:
    return tomllib.loads(PROFILE_PATH.read_text("utf-8"))


def track_path(track: dict[str, Any]) -> Path:
    """Путь дорожки ОТ манифеста, а не от каталога: файл называет манифест."""
    return GOLDEN_SET_PATH.parent / str(track["file"])


def weights_root() -> Path:
    """Каталог весов из окружения. Зовётся только внутри узлов полосы `stt`."""
    from tests.conftest import models_dir

    root = models_dir()
    assert root is not None, (
        "CORECRM_MODELS_DIR не задан — фикстура stt_weights обязана была пропустить узел"
    )
    return root


# ---------------------------------------------------------------------------
# Дочерний процесс замера: СВОЙ интерпретатор на каждый прогон
# ---------------------------------------------------------------------------
#
# **Почему подпроцесс, а не второй объект модели в этом же процессе.** Три
# причины, и ни одна не про аккуратность:
#
# 1. ХОЛОДНОЕ обязано быть холодным. Второй `load_model` в том же процессе
#    попадает на прогретые арены `onnxruntime` и на уже импортированный пакет —
#    это «повторная загрузка», а не «первая». Число под именем «холодное»,
#    измеренное вторым способом, было бы числом про другое.
# 2. Три конфигурации в одном процессе — это три сессии одновременно,
#    ~2.5 ГиБ рабочего набора. Пик, снятый в таком процессе, приписал бы одной
#    ветке память трёх.
# 3. Пик рабочего набора процесса имеет смысл, только если в процессе живёт
#    РОВНО то, что мы меряем. Тот же довод, которым план `09-01` мерил
#    загрузку отдельными процессами на ветку.
_MODEL_DIR_NAME: Final = "gigaam-v3-onnx"
_VAD_DIR_NAME: Final = "silero-vad-onnx"


def _peak_working_set_bytes() -> int | None:
    """`PeakWorkingSetSize` СВОЕГО процесса. Вне Windows — `None`, а не ноль.

    Ноль означал бы «памяти не занято», и слагаемое профиля железа, собранное
    из нулей чужой платформы, выглядело бы как измеренное. Форма списана с
    замера `09-01`, где тем же вызовом снято слагаемое загрузки.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _Counters(ctypes.Structure):
        # Форма структуры Win32: порядок полей несущий, менять нельзя.
        _fields_ = (
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        )

    # `restype` и `argtypes` объявлены ЯВНО, и это не педантизм: умолчание
    # `ctypes` для возврата — `c_int`, то есть 32 бита, а псевдодескриптор
    # `GetCurrentProcess()` на 64-битной Windows равен -1 как 64-битное
    # значение. Без объявления он усекается, вызов возвращает 0, и функция
    # ТИХО отдаёт «пика нет» — ровно тот отказ, который читается как «на этой
    # платформе не поддерживается». Прогнано: без объявления `ok = 0`, с
    # объявлением `ok = 1`.
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_Counters),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    counters = _Counters()
    counters.cb = ctypes.sizeof(_Counters)
    ok = psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    return int(counters.PeakWorkingSetSize) if ok else None


def _child_measure(request: dict[str, Any]) -> dict[str, Any]:
    """Один ПРОГОН замера: загрузка, затем `PASSES_PER_SAMPLE` проходов по набору.

    Порядок `.with_vad(...).with_timestamps()` НЕСУЩИЙ и написан буквально так,
    как предписывает `09-RESEARCH § Форма интеграции`: обратный порядок
    компилируется, работает и МОЛЧА теряет таймстемпы (`AsrAdapter.with_vad`
    возвращает адаптер, чей результат — `SegmentResult` без `timestamps`).
    """
    import onnx_asr
    import onnxruntime as rt

    options = rt.SessionOptions()
    options.intra_op_num_threads = int(request["threads_intra_op"])
    options.inter_op_num_threads = int(request["threads_inter_op"])

    started = time.perf_counter()
    vad = onnx_asr.load_vad("silero", request["vad_dir"], sess_options=options)
    model = (
        onnx_asr.load_model(
            request["model"],
            request["model_dir"],
            quantization=request["quantization"],
            sess_options=options,
        )
        .with_vad(vad, max_speech_duration_s=float(request["max_speech_duration_s"]))
        .with_timestamps()
    )
    load_seconds = time.perf_counter() - started

    passes: list[float] = []
    segments = 0
    characters = 0
    for _ in range(int(request["passes"])):
        at = time.perf_counter()
        segments = 0
        characters = 0
        for path in request["tracks"]:
            for segment in model.recognize(path):
                segments += 1
                characters += len(segment.text.strip())
        passes.append(time.perf_counter() - at)

    return {
        "load_seconds": load_seconds,
        "passes": passes,
        "segments": segments,
        "characters": characters,
        "peak_working_set_bytes": _peak_working_set_bytes(),
        "package_version": onnx_asr.__version__,
    }


def _spawn(request: dict[str, Any]) -> dict[str, Any]:
    """Позвать СВОЙ интерпретатор с этим же файлом и прочитать JSON последней строкой.

    `sys.executable` — интерпретатор venv воркера, тот самый, в котором стоит
    `onnx-asr`. Ни одной внешней команды здесь не запускается, и аргумент —
    сериализованный словарь, а не собранная строка оболочки.
    """
    completed = subprocess.run(  # nosec B603 — свой интерпретатор, аргумент сериализован
        [sys.executable, str(Path(__file__).resolve()), json.dumps(request)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        cwd=str(REPO / "worker"),
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"процесс замера вернул {completed.returncode}\n"
            f"запрос: {request}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        raise AssertionError(f"процесс замера ничего не напечатал; stderr:\n{completed.stderr}")
    return dict(json.loads(lines[-1]))


# ---------------------------------------------------------------------------
# Запись замера: файл ПОРОЖДАЕТСЯ прогоном и переписывается целиком
# ---------------------------------------------------------------------------
def _toml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.4f}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_toml_scalar(item) for item in value) + "]"
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _render(document: dict[str, Any], prefix: str = "") -> list[str]:
    lines: list[str] = []
    scalars = {key: value for key, value in document.items() if not isinstance(value, dict)}
    tables = {key: value for key, value in document.items() if isinstance(value, dict)}
    for key, value in scalars.items():
        lines.append(f"{key} = {_toml_scalar(value)}")
    for key, value in tables.items():
        path = f"{prefix}{key}"
        nested = _render(value, prefix=f"{path}.")
        if any(line and not line.startswith("[") for line in nested):
            lines += ["", f"[{path}]", *nested]
        else:
            lines += nested
    return lines


def _wrap(text: str, width: int = 74) -> list[str]:
    """Перенос абзаца шапки по словам. Шапка читается человеком, а не парсером."""
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def _header() -> str:
    """Шапка замера. ГРАНИЦА набора берётся из манифеста ДОСЛОВНО.

    Дословно — значит строкой `not_proven`, которую положил туда генератор
    набора (`09-02`), а не пересказом. Пересказ был бы вторым домом границы и
    разошёлся бы с манифестом на первой же пересборке набора; узел
    :func:`test_the_boundary_of_the_set_stands_in_the_header_verbatim`
    утверждает именно РАВЕНСТВО строк.
    """
    declared = manifest()
    block = [
        "# РЕЗУЛЬТАТ ЗАМЕРА распознавания речи на золотом наборе (план 09-03).",
        "#",
        "# ПОРОЖДЁН ПРОГОНОМ, а не набран руками: файл переписывается целиком",
        "# прогоном `worker/tests/test_stt_measure.py`. Правка руками будет затёрта",
        "# следующим прогоном — и это решение: замер, который можно поправить в",
        "# редакторе, перестаёт быть замером.",
        "#",
        "# ЭТО НЕ ПОРОГИ. Пороги объявлены планом 09-01 ДО первого прогона и живут",
        "# в `stt_thresholds.toml`; их история — ровно один коммит. Здесь лежит то,",
        "# что ПОЛУЧИЛОСЬ. Число ниже порога — вход в решение о ветке (09-04) или о",
        "# потолке VAD-сегмента (09-05), а не повод двигать порог.",
        "#",
        "# ДИФФ ЭТОГО ФАЙЛА НЕПУСТ ПОСЛЕ КАЖДОГО ПРОГОНА, и это свойство предмета,",
        "# а не небрежность: здесь лежат СЕКУНДЫ, а разброс между двумя соседними",
        "# прогонами на ноутбуке есть свойство машины. Именно поэтому печатаются",
        "# min/median/max по трём прогонам, а не одно среднее, которое разброс",
        "# прячет.",
        "#",
        "# ЧИТАЮТ ЭТОТ ФАЙЛ:",
        "#   09-04 — `branch`, `quantization`, `model_revision`, `package_version`,",
        "#           `unreliable_logprob_floor`;",
        "#   09-05 — `vad_max_speech_duration_s` (потолок сегмента) и",
        "#           `slot_seconds_per_reference_call` (ранг четвёртого класса",
        "#           очереди, долг D-08-07).",
        "#",
        f"# ГРАНИЦА. Набор СИНТЕТИЧЕСКИЙ: синтезирован голосом `{declared['voice']}`",
        "# и деградирован объявленной цепочкой телефонного канала",
        f"# ({declared['degradation']['chain']}). Дословно из манифеста набора:",
        "#",
    ]
    block += [f"#   {line}" for line in _wrap(str(declared["not_proven"]))]
    block += [
        "#",
        "# ЧЕГО ЗАМЕР НЕ ДОКАЗЫВАЕТ СВЕРХ ТОГО: настоящих записей звонков в контуре",
        "# нет и по CLAUDE.md быть не может, живой АТС тоже нет (D-09-06). Всякое",
        "# АБСОЛЮТНОЕ число ниже верно про наш набор и ни про какой другой —",
        "# полагаться следует на РАЗНОСТЬ двух прогонов, и порог фазы стоит именно",
        "# на разности.",
        "#",
        "# В TOML НЕТ ЗНАЧЕНИЯ `null`. Там, где замер обязан сказать «числа не",
        '# существует», стоит СТРОКА "null" и рядом ключ `*_reason` с доводом.',
        "# Пустой ключ читался бы как «забыли посчитать», ноль — как «посчитали и",
        "# вышло ноль»; ни то ни другое не есть находка, которую надо передать.",
    ]
    return "\n".join(block)


def write_measurement(sections: dict[str, Any]) -> dict[str, Any]:
    """Слить разделы в запись замера и переписать файл целиком.

    Слияние, а не перезапись: разделы порождаются РАЗНЫМИ фикстурами (RTFx, WER,
    logprob), и прогон одной из них не имеет права стереть разделы другой.
    Прецедент и форма — `worker/tests/sdoc_support.py::write_measurement`.
    """
    document: dict[str, Any] = {}
    if MEASUREMENT_PATH.exists():
        document = tomllib.loads(MEASUREMENT_PATH.read_text("utf-8"))
    document.update(sections)
    body = "\n".join(_render(document)).strip()
    MEASUREMENT_PATH.write_text(_header() + "\n\n" + body + "\n", encoding="utf-8")
    return document


def _spread(name: str, values: list[float]) -> dict[str, float]:
    """`min`/`median`/`max` одной величины — тремя ключами с общим префиксом."""
    return {
        f"{name}_min": min(values),
        f"{name}_median": statistics.median(values),
        f"{name}_max": max(values),
    }


# ---------------------------------------------------------------------------
# Задача 1: RTFx трёх конфигураций и секунды слота на звонок эталонной длины
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def rtfx_run(stt_weights: Path) -> dict[str, Any]:
    """Прогон RTFx: три конфигурации по три процесса, два прохода в каждом.

    **Раздел пишется ОДИН раз на модуль**, и фикстура не автоматическая: узлы
    просят её по имени. Это даёт прогнать раздел WER или раздел logprob
    отдельно (`-k`), не платя за сорок минут RTFx, — и ровно так исполнялись
    задачи 2 и 3 плана. Цена решения названа: подмножественный прогон
    переписывает СВОЙ раздел и оставляет чужие такими, какими их оставил
    предыдущий прогон, а `measured_at` при этом относится к последнему.
    """
    root = weights_root()
    chosen = rtfx_track_ids()
    paths = [str(track_path(track)) for track in tracks() if track["id"] in chosen]
    durations = {str(track["id"]): float(track["duration_s"]) for track in tracks()}
    speech = {str(track["id"]): float(track.get("speech_s", 0.0)) for track in tracks()}
    set_duration = sum(durations[name] for name in chosen)
    set_speech = sum(speech[name] for name in chosen)

    profile = _profile()
    pinned = stt_pins_by_name(profile)

    record: dict[str, Any] = {
        "golden_set": GOLDEN_SET_RELATIVE,
        "cpu": CPU,
        "threads_intra_op": THREADS_INTRA,
        "threads_inter_op": THREADS_INTER,
        "reference_machine": REFERENCE_MACHINE,
        "reference_call_seconds": REFERENCE_CALL_SECONDS,
        "runs": RUNS,
        "passes_per_run": PASSES_PER_SAMPLE,
        "vad_max_speech_duration_s_of_this_run": VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN,
        "set_ids": list(chosen),
        "set_excluded_ids": [
            str(track["id"])
            for track in tracks()
            if str(track["id"]) not in chosen and str(track.get("transcript", "")).strip()
        ],
        "set_duration_s": set_duration,
        "set_speech_s": set_speech,
        "denominator": "duration_s",
        "denominator_note": (
            "ПЕРВИЧНЫЙ знаменатель — duration_s (длина файла): это честная "
            "пропускная контура, секунды слота тратятся на весь файл, и именно "
            "так считает опубликованное число издателя. Рядом печатается второе "
            "число по speech_s, потому что VAD молчание пропускает: на "
            "long-timecode-01 молчания 54.1 %, и RTFx по файлу там завышен вдвое "
            "(D-09-05). Стоп-условие ветки сверяется с КОНСЕРВАТИВНЫМ числом по "
            "speech_s: порог, проходящий только по молчанию, не проходит."
        ),
        "formula": (
            "RTFx = сумма duration_s дорожек набора / суммарное время ТЁПЛОГО "
            "прохода по набору; rtfx_*_by_speech — то же с суммой speech_s в "
            "числителе"
        ),
        "slot_formula": (
            "slot_seconds_per_reference_call = reference_call_seconds / "
            "rtfx_warm_median; *_speech_bound — то же по rtfx_warm_by_speech_median "
            "(верхняя граница цены: звонок без молчания вовсе)"
        ),
    }

    package_version = ""
    for name, config in CONFIGURATIONS.items():
        request = {
            "model": config["model"],
            "quantization": config["quantization"],
            "model_dir": str(root / _MODEL_DIR_NAME),
            "vad_dir": str(root / _VAD_DIR_NAME),
            "tracks": paths,
            "threads_intra_op": THREADS_INTRA,
            "threads_inter_op": THREADS_INTER,
            "max_speech_duration_s": VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN,
            "passes": PASSES_PER_SAMPLE,
        }
        samples = [_spawn(request) for _ in range(RUNS)]
        package_version = str(samples[-1]["package_version"])

        loads = [float(sample["load_seconds"]) for sample in samples]
        firsts = [float(sample["passes"][0]) for sample in samples]
        warms = [float(sample["passes"][-1]) for sample in samples]
        colds = [load + first for load, first in zip(loads, firsts, strict=True)]
        warm_rtfx = [set_duration / value for value in warms]
        warm_rtfx_speech = [set_speech / value for value in warms]
        cold_rtfx = [set_duration / value for value in colds]
        peaks = [int(sample["peak_working_set_bytes"] or 0) for sample in samples]

        published = REFERENCE_MACHINE_RTFX[name]
        warm_median = statistics.median(warm_rtfx)
        speech_median = statistics.median(warm_rtfx_speech)

        record[name] = {
            "model": str(config["model"]),
            "quantization": str(config["quantization"] or "fp32"),
            "encoder_file": ENCODER_FILES[name],
            "encoder_sha256": str(pinned[ENCODER_FILES[name]]),
            "samples": RUNS,
            "segments": int(samples[-1]["segments"]),
            "characters": int(samples[-1]["characters"]),
            **_spread("load_seconds", loads),
            **_spread("first_pass_seconds", firsts),
            **_spread("cold_seconds", colds),
            **_spread("warm_seconds", warms),
            **_spread("rtfx_cold", cold_rtfx),
            **_spread("rtfx_warm", warm_rtfx),
            **_spread("rtfx_warm_by_speech", warm_rtfx_speech),
            "peak_working_set_bytes": max(peaks),
            "published_rtfx": published,
            "times_slower_than_published": published / warm_median,
            "slot_seconds_per_reference_call": REFERENCE_CALL_SECONDS / warm_median,
            "slot_seconds_per_reference_call_speech_bound": (
                REFERENCE_CALL_SECONDS / speech_median
            ),
        }

    write_measurement(
        {
            "measured_at": time.strftime("%Y-%m-%d"),
            "package_version": package_version,
            "rtfx": record,
        }
    )
    return record


def test_the_run_measured_the_set_the_manifest_declares(rtfx_run: dict[str, Any]) -> None:
    """Состав замера равен составу, объявленному МАНИФЕСТОМ, а не каталогом.

    Равенство КОРТЕЖЕЙ, а не вхождение: вхождение зелено и на замере, куда
    досыпали седьмую дорожку полегче, которой пропускную и поднимают. Путь
    манифеста записан в замер ключом `golden_set` — иначе читатель замера не
    знает, по чему считали.
    """
    record = section("rtfx")

    assert record["golden_set"] == GOLDEN_SET_RELATIVE, record["golden_set"]
    assert tuple(record["set_ids"]) == rtfx_track_ids(), record["set_ids"]

    declared_duration = sum(
        float(track["duration_s"]) for track in tracks() if track["id"] in rtfx_track_ids()
    )
    declared_speech = sum(
        float(track["speech_s"]) for track in tracks() if track["id"] in rtfx_track_ids()
    )
    assert record["set_duration_s"] == pytest.approx(declared_duration, abs=0.01)
    assert record["set_speech_s"] == pytest.approx(declared_speech, abs=0.01)


def test_the_three_configurations_are_written_by_name_each_with_its_reader(
    rtfx_run: dict[str, Any],
) -> None:
    """Три конфигурации ПОИМЁННО, и у каждой записано, чем она является.

    Поимённо, а не циклом по ключам файла: цикл без имён зелен и на замере, где
    конфигурацию переименовали, — он утверждает форму, а не состав. Модель,
    квантизация и `sha256` энкодера пишутся рядом с числом, потому что RTFx без
    ревизии весов есть число про «какую-то модель».
    """
    record = section("rtfx")

    for name, declared in CONFIGURATIONS.items():
        assert name in record, f"конфигурации {name} в замере нет: {sorted(record)}"
        measured_config = record[name]
        assert measured_config["model"] == declared["model"], measured_config
        expected_quantization = declared["quantization"] or "fp32"
        assert measured_config["quantization"] == expected_quantization, measured_config
        assert measured_config["encoder_file"] == ENCODER_FILES[name], measured_config
        assert len(str(measured_config["encoder_sha256"])) == 64, measured_config


def test_every_number_rests_on_at_least_three_runs_and_prints_min_median_max(
    rtfx_run: dict[str, Any],
) -> None:
    """За каждой величиной — не меньше трёх прогонов, и печатаются все три края.

    Один прогон на ноутбуке с термотроттлингом числом не является: разброс
    между соседними прогонами здесь есть свойство машины, а не шум измерения, и
    читатель обязан видеть его, а не среднее, которое его прячет.
    """
    record = section("rtfx")
    assert record["runs"] == RUNS, record["runs"]

    for name in CONFIGURATIONS:
        config = record[name]
        for prefix in ("load_seconds", "cold_seconds", "warm_seconds", "rtfx_warm"):
            low = config[f"{prefix}_min"]
            mid = config[f"{prefix}_median"]
            high = config[f"{prefix}_max"]
            assert low <= mid <= high, f"{name}.{prefix}: {low} / {mid} / {high}"
        assert config["samples"] == RUNS, f"{name}: прогонов {config['samples']}"


def test_cold_and_warm_are_separate_keys_and_cold_carries_the_load(
    rtfx_run: dict[str, Any],
) -> None:
    """Холодное и тёплое печатаются РАЗДЕЛЬНО, и холодное включает загрузку.

    Слить их значило бы повторить ошибку, которую фаза 6 нашла дважды: оценка
    49 с холодного prefill занижала реальные 258.9 с в 5.3 раза именно потому,
    что мерили не то. Здесь утверждается не «холодное больше» на глазок, а
    РАВЕНСТВО: холодное = загрузка плюс первый проход, и оба слагаемых лежат в
    замере порознь.
    """
    record = section("rtfx")

    for name in CONFIGURATIONS:
        config = record[name]
        composed = float(config["load_seconds_median"]) + float(config["first_pass_seconds_median"])
        assert float(config["cold_seconds_median"]) == pytest.approx(composed, rel=0.02), (
            f"{name}: холодное {config['cold_seconds_median']} не равно сумме "
            f"загрузки {config['load_seconds_median']} и первого прохода "
            f"{config['first_pass_seconds_median']}"
        )
        assert float(config["cold_seconds_median"]) > float(config["warm_seconds_median"]), name


def test_the_denominator_of_the_rtfx_is_declared_and_both_numbers_are_written(
    rtfx_run: dict[str, Any],
) -> None:
    """`D-09-05`: знаменатель RTFx ОБЪЯВЛЕН, и второе число лежит рядом.

    Долг, переданный планом `09-02`, требует дословно: длинная дорожка на 54.1 %
    состоит из молчания, VAD его пропускает, и RTFx по длине ФАЙЛА на ней
    завышен примерно вдвое. Стоп-условие, посчитанное по завышенному
    знаменателю, прошло бы ПО МОЛЧАНИЮ. Поэтому знаменатель называется ключом, а
    оба числа пишутся порознь — выбор сделан, а не случился.
    """
    record = section("rtfx")

    assert record["denominator"] == "duration_s", record["denominator"]
    assert "speech_s" in str(record["denominator_note"]), record["denominator_note"]

    for name in CONFIGURATIONS:
        config = record[name]
        by_duration = float(config["rtfx_warm_median"])
        by_speech = float(config["rtfx_warm_by_speech_median"])
        assert by_speech < by_duration, f"{name}: {by_speech} против {by_duration}"
        assert by_duration == pytest.approx(
            float(record["set_duration_s"]) / float(config["warm_seconds_median"]), rel=0.001
        )
        assert by_speech == pytest.approx(
            float(record["set_speech_s"]) / float(config["warm_seconds_median"]), rel=0.001
        )


def test_the_formula_is_printed_next_to_the_number(rtfx_run: dict[str, Any]) -> None:
    """Формула лежит В САМОМ файле замера, рядом с числом.

    Число без формулы через месяц становится фольклором: «RTFx 3.6» не
    отличается на вид от «RTFx 7.9», посчитанного по другому знаменателю на том
    же прогоне, — а это ровно те два числа, между которыми выбирает `D-09-05`.
    """
    record = section("rtfx")
    formula = str(record["formula"])
    assert "RTFx" in formula and "/" in formula, formula
    assert "ТЁПЛОГО" in formula or "тёплого" in formula, formula

    slot_formula = str(record["slot_formula"])
    assert "reference_call_seconds" in slot_formula, slot_formula


def test_the_slot_seconds_of_a_reference_call_follow_from_the_measured_rtfx(
    rtfx_run: dict[str, Any],
) -> None:
    """Секунды слота ВЫВЕДЕНЫ из измеренного RTFx, а не назначены.

    Это единственное число, которым назначается ранг четвёртого класса очереди
    (`D-08-07` требует дословно: «ранг становится выводимым, если разбор
    окажется дороже пересборки клиента»). Оно пересчитывается здесь из тех же
    слагаемых: длина эталонного звонка, делённая на измеренный RTFx.

    Печатаются ОБА числа — по длине файла и по секундам речи, — потому что
    настоящий звонок содержит молчание, а верхняя граница цены есть звонок без
    молчания вовсе.
    """
    record = section("rtfx")
    assert record["reference_call_seconds"] == pytest.approx(REFERENCE_CALL_SECONDS)

    for name in CONFIGURATIONS:
        config = record[name]
        assert float(config["slot_seconds_per_reference_call"]) == pytest.approx(
            REFERENCE_CALL_SECONDS / float(config["rtfx_warm_median"]), rel=0.001
        ), name
        assert float(config["slot_seconds_per_reference_call_speech_bound"]) == pytest.approx(
            REFERENCE_CALL_SECONDS / float(config["rtfx_warm_by_speech_median"]), rel=0.001
        ), name


def test_the_ratio_to_the_published_machine_is_recorded_for_every_configuration(
    rtfx_run: dict[str, Any],
) -> None:
    """Отношение «эталон издателя / наша машина» посчитано по КАЖДОЙ конфигурации.

    Это единственный способ, которым допущение `A1` («наша машина медленнее
    эталона не более чем в ~10 раз») перестаёт быть допущением. Число
    записывается независимо от того, подтвердило оно допущение или опровергло:
    замер, печатающий только подтверждения, меряет автора.
    """
    record = section("rtfx")
    assert record["reference_machine"] == REFERENCE_MACHINE, record["reference_machine"]

    for name in CONFIGURATIONS:
        config = record[name]
        assert float(config["published_rtfx"]) == pytest.approx(REFERENCE_MACHINE_RTFX[name])
        assert float(config["times_slower_than_published"]) == pytest.approx(
            REFERENCE_MACHINE_RTFX[name] / float(config["rtfx_warm_median"]), rel=0.001
        ), name


def test_the_threads_of_the_run_equal_the_threads_of_the_product(rtfx_run: dict[str, Any]) -> None:
    """`T-09-03-03`: замер идёт при тех же потоках, что уйдут в продукт.

    Умолчание `onnxruntime` — ЧИСЛО ЯДЕР, а не один поток. Замер на четырёх
    ядрах и продукт на одном — два разных числа под одним именем, и ранг
    очереди, назначенный по первому, в проде не выполняется. Число печатается в
    файл, чтобы читатель замера видел его, не заглядывая в код прибора.
    """
    record = section("rtfx")
    assert record["threads_intra_op"] == THREADS_INTRA, record["threads_intra_op"]
    assert record["threads_inter_op"] == THREADS_INTER, record["threads_inter_op"]
    assert record["cpu"] == CPU, record["cpu"]


def test_the_peak_working_set_under_recognition_reached_the_hardware_profile(
    rtfx_run: dict[str, Any],
) -> None:
    """`D-09-04`: пик памяти снят ПОД РАСПОЗНАВАНИЕМ и уехал в профиль железа.

    Число `09-01` (992 104 448 Б) снято на ЗАГРУЗКЕ, без единого распознанного
    сегмента: буферы активаций сегмента VAD в него не входят, а тир LLM уже
    занимает ~8.8 ГиБ из порога 16 ГиБ. Долг адресован этому плану ровно потому,
    что тот же прогон снимает пик за ноль дополнительных секунд.

    Утверждается ДВОЕ: число лежит в профиле с пометкой `measured` и сходится с
    тем, что намерил ЭТОТ прогон. Число в профиле, разошедшееся с замером, —
    это второй дом одной величины.

    **Сверка с допуском, а не байт в байт, и допуск объявлен доводом.** Пик
    рабочего набора есть величина МАШИНЫ: он зависит от того, сколько страниц
    ОС оставила процессу, и между двумя прогонами одного и того же кода
    расходится на единицы процентов. Узел, требующий точного равенства, краснел
    бы от состояния машины, а не от расхождения домов, — и его бы отключили.
    Пять процентов ловят подмену числа и пропускают дыхание страничного
    менеджера.
    """
    record = section("rtfx")
    profile = _profile()
    memory = profile["memory"]
    assert isinstance(memory, dict)

    key = "stt_peak_working_set_under_recognition_bytes"
    assert key in memory, f"в профиле железа нет ключа {key}: {sorted(memory)}"

    provenance = profile["provenance"]
    assert isinstance(provenance, dict)
    note = str(provenance[f"memory.{key}"])
    assert note.startswith("measured"), note
    assert "09-03" in note, note

    peaks = [int(record[name]["peak_working_set_bytes"]) for name in CONFIGURATIONS]
    assert int(memory[key]) == pytest.approx(max(peaks), rel=0.05), (peaks, memory[key])

    loading_only = int(memory["stt_peak_working_set_bytes"])
    assert int(memory[key]) > loading_only, (
        "пик под распознаванием не больше пика на загрузке — значит мерили не то: "
        f"{memory[key]} против {loading_only}"
    )


def test_no_number_of_this_run_has_a_second_home_in_the_worker_tree() -> None:
    """Ни одна величина замера не сравнивается с числовым ЛИТЕРАЛОМ ни в одном дереве.

    Узел зовёт СКАНЕР плана `09-01`
    (`tests/test_stt_numbers.py::scan_declared_trees`), а не свою копию правила:
    вторая копия правила «у порога один дом» — это второй дом правила.

    Он зелен и в RED-гейте этого плана, и это не случайность: пороги приходят из
    `backend/tests/eval/stt_thresholds.toml`, и утверждение «литерала нет»
    обязано быть верным ДО того, как появится первое число, — иначе его негде
    было бы нарушить.
    """
    from tests.test_stt_numbers import scan_declared_trees

    hits, seen = scan_declared_trees()
    assert seen > len(list(CONFIGURATIONS)), f"разобрано файлов: {seen}"
    assert hits == [], "\n".join(hits)


# ---------------------------------------------------------------------------
# Задача 2: WER тремя прогонами ОДНОГО набора, порог на РАЗНОСТИ
# ---------------------------------------------------------------------------
#: Прогоны WER: имя раздела → что оно есть. Три первых — те самые «три прогона
#: одного набора» дисциплины `S6`; два последних приехали отклонением (Rule 2)
#: и названы там же, где и остальные: решение о ветке fallback и решение о
#: квантизации принимаются по ДВУМ числам каждое (скорость И качество), а не по
#: одному.
WER_PRONGS: Final[dict[str, str]] = {
    "rnnt_8k": "(а) ветка RNN-T на 8 кГц входе — ресемплинг внутри пакета",
    "rnnt_16k": "(б) та же ветка на 16 кГц ИСТОЧНИКЕ — верхняя граница",
    "tone_8k": "(в) T-one на 8 кГц нативно",
    "ctc_8k": "цена ветки fallback ПО КАЧЕСТВУ на нашем наборе",
    "rnnt_int8_8k": "цена квантизации ПО КАЧЕСТВУ на нашем наборе",
}


def limits() -> dict[str, Any]:
    """Пороги фазы — из файла плана `09-01`, а не из литерала в этом модуле."""
    from tests.test_stt_numbers import declared

    return declared()


def silent_track_ids() -> tuple[str, ...]:
    """Дорожки БЕЗ речи: пустой `transcript` в манифесте и есть их объявление."""
    return tuple(
        str(track["id"]) for track in tracks() if str(track.get("transcript", "")).strip() == ""
    )


def delta_pair_ids() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Пара «8 кГц вход / 16 кГц источник» — ПО `source_id`, а не по имени файла.

    Разность (а) − (б) имеет смысл только на дорожках, у которых есть близнец в
    другой частоте: у остальных вычитать не из чего. Отбор идёт по `source_id`
    манифеста — тому самому ключу, которым генератор пометил «синтезировано из
    одного текста».
    """
    by_rate: dict[int, dict[str, str]] = {8000: {}, 16000: {}}
    for track in tracks():
        rate = int(track.get("sample_rate", 0))
        if rate in by_rate and str(track.get("transcript", "")).strip():
            by_rate[rate][str(track["source_id"])] = str(track["id"])
    shared = sorted(set(by_rate[8000]) & set(by_rate[16000]))
    return (
        tuple(by_rate[8000][source] for source in shared),
        tuple(by_rate[16000][source] for source in shared),
    )


#: Числительные для нормализации. Женский род нужен ТОЛЬКО группе тысяч
#: («девяносто ДВЕ тысячи»), и он объявлен отдельным кортежем, а не правилом на
#: месте: правило, написанное внутри цикла, повторилось бы в следующем месте с
#: другим знаком.
_ONES: Final = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_FEMININE: Final = (
    "",
    "одна",
    "две",
    "три",
    "четыре",
    "пять",
    "шесть",
    "семь",
    "восемь",
    "девять",
)
_TEENS: Final = (
    "десять",
    "одиннадцать",
    "двенадцать",
    "тринадцать",
    "четырнадцать",
    "пятнадцать",
    "шестнадцать",
    "семнадцать",
    "восемнадцать",
    "девятнадцать",
)
_TENS: Final = (
    "",
    "",
    "двадцать",
    "тридцать",
    "сорок",
    "пятьдесят",
    "шестьдесят",
    "семьдесят",
    "восемьдесят",
    "девяносто",
)
_HUNDREDS: Final = (
    "",
    "сто",
    "двести",
    "триста",
    "четыреста",
    "пятьсот",
    "шестьсот",
    "семьсот",
    "восемьсот",
    "девятьсот",
)

#: Группы цифр, разделённые пробелом по три, — одно число. `e2e_*` печатает
#: «92 300», и без склейки это были бы ДВА числа: «девяносто два» и «триста».
_DIGIT_GROUP: Final = re.compile(r"\d+(?:[\s ]\d{3})+|\d+")

#: Всё, что не буква и не пробел, выбрасывается ПОСЛЕ разворота цифр в слова.
_NOT_A_WORD: Final = re.compile(r"[^a-zа-я ]+")

#: Объявленная нормализация — ОДНА, и её описание уезжает в замер рядом с
#: числом. Читатель обязан знать, что именно сравнивалось, не заглядывая в код.
NORMALISATION: Final = (
    "одна на обе стороны: (1) нижний регистр и ё→е; (2) группы цифр "
    "разворачиваются в русские количественные числительные (92 300 → «девяносто "
    "две тысячи триста»), потому что вокабуляр T-one — 33 кириллических символа "
    "плюс пробел и цифру он выдать не может физически; (3) всё, кроме букв и "
    "пробелов, выбрасывается; (4) пробелы схлопываются. WER считается по СЛОВАМ "
    "корпусно: сумма расстояний Левенштейна по набору делится на сумму слов "
    "эталона"
)

NORMALISATION_STEPS: Final = (
    "lower + ё→е",
    "группы цифр → русские числительные",
    "выброс всего, кроме букв и пробелов",
    "схлопывание пробелов",
)

#: ВТОРАЯ нормализация печатается рядом и порога не имеет. Она нужна ровно
#: затем, чтобы читатель видел, сколько из абсолютного WER стоит РАЗВОРОТ ЧИСЕЛ,
#: а сколько — распознавание. Выбор нормализации, показанный одним числом,
#: неотличим от выбора нормализации под результат.
SECONDARY_NORMALISATION: Final = (
    "без разворота чисел: нижний регистр, ё→е, выброс всего кроме букв, цифр и "
    "пробелов, схлопывание пробелов. Порога НЕ имеет: на ней GigaAM пишет «92 "
    "300», а T-one — «девяносто две тысячи триста», и сравнивались бы формы "
    "записи числа"
)

WER_FORMULA: Final = (
    "WER = сумма расстояний Левенштейна ПО СЛОВАМ между эталоном манифеста и "
    "выдачей / сумма слов эталона; обе стороны прошли одну объявленную "
    "нормализацию"
)

#: Цена ветки T-one, названная ДО прогона (план `09-01`, довод порога
#: `tone_must_beat_rnnt_by`). Три слагаемых, и все три проверены, а не
#: предположены.
TONE_PRICE: Final = (
    "вокабуляр 34 токена (33 кириллических символа плюс пробел) ⇒ нет ни "
    "пунктуации, ни заглавных, ни нормализации чисел: реплики перестают "
    "читаться как речь, а quote теряет границы предложений; у издателя RTFx "
    "26.3 против 41.9 у RNN-T ⇒ секунда слота дорожает в 1.6 раза (на ЭТОЙ "
    "машине измерено иначе, см. ключ tone_rtfx_note)"
)

#: Каталог весов T-one. Он ЛЕЖИТ ОТДЕЛЬНО от `gigaam-v3-onnx` и НЕ припинен в
#: профиле железа — и это граница, а не пропуск: профиль описывает ПОСТАВКУ, а
#: T-one в поставку не едет, пока его не выбрали. Ревизия весов, на которых
#: снято число, пиннится В ЗАМЕРЕ (`tone_model_sha256`) — там, где живёт само
#: число.
TONE_DIR_NAME: Final = "t-one-onnx"
TONE_MODEL: Final = "t-tech/t-one"
TONE_MODEL_FILE: Final = "model.onnx"


def number_to_words(value: int) -> str:
    """Целое → русские количественные числительные. Ноль — «ноль», не пустая строка."""
    if value == 0:
        return "ноль"

    def group(number: int, feminine: bool) -> list[str]:
        out: list[str] = []
        if number >= 100:
            out.append(_HUNDREDS[number // 100])
            number %= 100
        if 10 <= number < 20:
            out.append(_TEENS[number - 10])
            number = 0
        if number >= 20:
            out.append(_TENS[number // 10])
            number %= 10
        if number:
            out.append((_ONES_FEMININE if feminine else _ONES)[number])
        return out

    def plural(number: int, forms: tuple[str, str, str]) -> str:
        tail = number % 100
        if 11 <= tail <= 14:
            return forms[2]
        tail %= 10
        if tail == 1:
            return forms[0]
        if 2 <= tail <= 4:
            return forms[1]
        return forms[2]

    parts: list[str] = []
    millions = value // 1_000_000
    thousands = (value // 1000) % 1000
    rest = value % 1000
    if millions:
        parts += group(millions, feminine=False)
        parts.append(plural(millions, ("миллион", "миллиона", "миллионов")))
    if thousands:
        parts += group(thousands, feminine=True)
        parts.append(plural(thousands, ("тысяча", "тысячи", "тысяч")))
    if rest:
        parts += group(rest, feminine=False)
    return " ".join(part for part in parts if part)


def normalise(text: str) -> str:
    """Объявленная нормализация. Применяется к ОБЕИМ сторонам сравнения."""
    lowered = text.lower().replace("ё", "е")
    expanded = _DIGIT_GROUP.sub(
        lambda match: " " + number_to_words(int(re.sub(r"\D", "", match.group(0)))) + " ",
        lowered,
    )
    return " ".join(_NOT_A_WORD.sub(" ", expanded).split())


def normalise_plain(text: str) -> str:
    """Вторая нормализация: без разворота чисел. Печатается, порога не имеет."""
    lowered = text.lower().replace("ё", "е")
    return " ".join(re.sub(r"[^a-zа-я0-9 ]+", " ", lowered).split())


def _edits(reference: list[str], hypothesis: list[str]) -> int:
    """Расстояние Левенштейна ПО СЛОВАМ. Одна строка таблицы — памяти O(слов)."""
    row = list(range(len(hypothesis) + 1))
    for index, word in enumerate(reference, start=1):
        previous, row[0] = row[0], index
        for column, other in enumerate(hypothesis, start=1):
            current = row[column]
            row[column] = min(row[column] + 1, row[column - 1] + 1, previous + (word != other))
            previous = current
    return row[len(hypothesis)]


def word_error_rate(pairs: list[tuple[str, str]], plain: bool = False) -> float:
    """Корпусный WER по списку пар «эталон, выдача».

    КОРПУСНЫЙ, а не среднее по дорожкам, и это решение: среднее уравнивает
    двадцатисекундную реплику с тринадцатиминутным разговором, то есть меряет
    состав набора, а не распознавание.
    """
    shape = normalise_plain if plain else normalise
    total = 0
    words = 0
    for reference, hypothesis in pairs:
        left = shape(reference).split()
        right = shape(hypothesis).split()
        total += _edits(left, right)
        words += len(left)
    return total / words if words else 0.0


def _child_transcribe(request: dict[str, Any]) -> dict[str, Any]:
    """Один проход по дорожкам с ВОЗВРАТОМ текста. Тот же порядок адаптеров."""
    import onnx_asr
    import onnxruntime as rt

    options = rt.SessionOptions()
    options.intra_op_num_threads = int(request["threads_intra_op"])
    options.inter_op_num_threads = int(request["threads_inter_op"])

    vad = onnx_asr.load_vad("silero", request["vad_dir"], sess_options=options)
    model = (
        onnx_asr.load_model(
            request["model"],
            request["model_dir"],
            quantization=request["quantization"],
            sess_options=options,
        )
        .with_vad(vad, max_speech_duration_s=float(request["max_speech_duration_s"]))
        .with_timestamps()
    )

    texts: dict[str, str] = {}
    started = time.perf_counter()
    for name, path in request["tracks"]:
        texts[name] = " ".join(segment.text for segment in model.recognize(path)).strip()
    return {
        "texts": texts,
        "seconds": time.perf_counter() - started,
        "package_version": onnx_asr.__version__,
    }


@pytest.fixture(scope="module")
def wer_run(stt_weights: Path) -> dict[str, Any]:
    """Прогон WER: пять проходов, по одному на прогон, ОДНА нормализация на всех.

    Три первых прогона — дисциплина `S6` дословно. Четвёртый и пятый приехали
    отклонением и названы в самом замере: решение о ветке fallback и решение о
    квантизации иначе принимались бы по половине свидетельства (скорость есть,
    качества нет).
    """
    import hashlib

    root = weights_root()
    gigaam_dir = str(root / _MODEL_DIR_NAME)
    tone_dir = root / TONE_DIR_NAME
    vad_dir = str(root / _VAD_DIR_NAME)

    by_id = {str(track["id"]): track for track in tracks()}
    eight_k = list(rtfx_track_ids())
    pair_8k, pair_16k = delta_pair_ids()
    silent = list(silent_track_ids())

    plan: dict[str, dict[str, Any]] = {
        "rnnt_8k": {"model": "gigaam-v3-e2e-rnnt", "q": None, "dir": gigaam_dir, "ids": eight_k},
        "rnnt_16k": {
            "model": "gigaam-v3-e2e-rnnt",
            "q": None,
            "dir": gigaam_dir,
            "ids": list(pair_16k),
        },
        "tone_8k": {"model": TONE_MODEL, "q": None, "dir": str(tone_dir), "ids": eight_k},
        "ctc_8k": {"model": "gigaam-v3-e2e-ctc", "q": None, "dir": gigaam_dir, "ids": eight_k},
        "rnnt_int8_8k": {
            "model": "gigaam-v3-e2e-rnnt",
            "q": "int8",
            "dir": gigaam_dir,
            "ids": eight_k,
        },
    }

    record: dict[str, Any] = {
        "golden_set": GOLDEN_SET_RELATIVE,
        "set_ids": eight_k,
        "delta_pair_8k": list(pair_8k),
        "delta_pair_16k": list(pair_16k),
        "silent_ids": silent,
        "normalisation": NORMALISATION,
        "normalisation_steps": list(NORMALISATION_STEPS),
        "secondary_normalisation": SECONDARY_NORMALISATION,
        "formula": WER_FORMULA,
        "reference": "transcript манифеста — ИСХОДНЫЙ текст синтеза, а не второй прогон",
    }
    silence_record: dict[str, Any] = {
        "note": (
            "у дорожек без речи 16 кГц-близнеца нет, поэтому прогон (б) мерит "
            "тишину на тех же 8 кГц-файлах, что (а): числа совпадают ПО "
            "ПОСТРОЕНИЮ, и это сказано здесь, а не выведено читателем"
        )
    }

    for name, prong in plan.items():
        heard = _spawn(
            {
                "kind": "texts",
                "model": prong["model"],
                "quantization": prong["q"],
                "model_dir": prong["dir"],
                "vad_dir": vad_dir,
                "tracks": [[item, str(track_path(by_id[item]))] for item in prong["ids"]],
                "threads_intra_op": THREADS_INTRA,
                "threads_inter_op": THREADS_INTER,
                "max_speech_duration_s": VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN,
            }
        )
        quiet = _spawn(
            {
                "kind": "texts",
                "model": prong["model"],
                "quantization": prong["q"],
                "model_dir": prong["dir"],
                "vad_dir": vad_dir,
                "tracks": [[item, str(track_path(by_id[item]))] for item in silent],
                "threads_intra_op": THREADS_INTRA,
                "threads_inter_op": THREADS_INTER,
                "max_speech_duration_s": VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN,
            }
        )

        texts = dict(heard["texts"])
        pairs = [(str(by_id[item]["transcript"]), texts[item]) for item in prong["ids"]]
        source_of = {str(by_id[item]["source_id"]): item for item in prong["ids"]}
        pair_sources = [str(by_id[item]["source_id"]) for item in pair_8k]
        pair_ids = [source_of[source] for source in pair_sources if source in source_of]
        pair_pairs = [(str(by_id[item]["transcript"]), texts[item]) for item in pair_ids]

        record[name] = {
            "meaning": WER_PRONGS[name],
            "model": str(prong["model"]),
            "quantization": str(prong["q"] or "fp32"),
            "sample_rate_in": int(by_id[prong["ids"][0]]["sample_rate"]),
            "normalisation": NORMALISATION,
            "set_ids": list(prong["ids"]),
            "seconds": float(heard["seconds"]),
            "wer_set": word_error_rate(pairs),
            "wer_pair": word_error_rate(pair_pairs),
            "wer_set_plain": word_error_rate(pairs, plain=True),
            "by_track": {
                item: word_error_rate([(str(by_id[item]["transcript"]), texts[item])])
                for item in prong["ids"]
            },
        }
        silence_record[name] = {item: len(str(quiet["texts"][item]).strip()) for item in silent}

    record["silence"] = silence_record
    record["delta_upsample"] = float(record["rnnt_8k"]["wer_pair"]) - float(
        record["rnnt_16k"]["wer_pair"]
    )
    margin = float(record["rnnt_8k"]["wer_set"]) - float(record["tone_8k"]["wer_set"])
    required = float(limits()["tone_must_beat_rnnt_by"])
    record["tone_beats_rnnt_by"] = margin
    record["tone_selected"] = margin >= required
    record["tone_shortfall"] = required - margin
    record["ctc_costs_over_rnnt"] = float(record["ctc_8k"]["wer_set"]) - float(
        record["rnnt_8k"]["wer_set"]
    )
    record["ctc_price_quoted"] = (
        "STACK.md § 4 называет цену ветки CTC как 13.2 % против 2.6 % WER на "
        "сложном тексте — ЧУЖОЙ набор, чужая разметка и другое поколение "
        "GigaAM. Число ctc_costs_over_rnnt снято здесь и на нашем наборе; "
        "цитата оставлена рядом как то, с чем сравнивали"
    )
    record["int8_costs_over_fp32"] = float(record["rnnt_int8_8k"]["wer_set"]) - float(
        record["rnnt_8k"]["wer_set"]
    )
    record["tone_price"] = TONE_PRICE
    record["tone_model_sha256"] = hashlib.sha256(
        (tone_dir / TONE_MODEL_FILE).read_bytes()
    ).hexdigest()
    record["tone_model_bytes"] = (tone_dir / TONE_MODEL_FILE).stat().st_size
    record["tone_in_delivery"] = False
    record["tone_rtfx_note"] = (
        "на этой машине T-one БЫСТРЕЕ ветки RNN-T, а не медленнее: измерено "
        "5.59 RTFx против 3.17 на дорожке clean-8k-01 при тех же потоках. "
        "Опубликованное отношение (26.3 против 41.9) здесь не воспроизводится, "
        "и это отдельная находка: довод «T-one дороже по слоту» снят замером, а "
        "решение о нём принято по КАЧЕСТВУ"
    )

    write_measurement({"wer": record})
    return record


def test_the_declared_normalisation_collapses_two_spellings_of_one_number() -> None:
    """ПОВЕДЕНИЕ объявленной нормализации: две записи одного числа — одна строка.

    Узел приехал вместе с прибором, а не вместе с числом, и потому красным до
    коммита не был. Предъявлен ПРОБОЙ СРЫВОМ: шаг разворота цифр, выброшенный из
    :func:`normalise`, красит именно его (записано в SUMMARY плана).

    Утверждается три вещи, и каждая закрывает свой способ ослепнуть: цифры
    схлопываются со словами (иначе сравнивали бы форму записи), регистр и
    пунктуация уходят (иначе сравнивали бы пунктуацию, которой у T-one нет), и
    повторное применение ничего не меняет (иначе нормализация зависела бы от
    того, сколько раз её позвали).
    """
    assert normalise("92 300 рублей") == normalise("девяносто две тысячи триста рублей")
    assert normalise("Счёт 7729.") == normalise("счет семь тысяч семьсот двадцать девять")
    assert number_to_words(0) == "ноль"
    assert number_to_words(4417) == "четыре тысячи четыреста семнадцать"

    once = normalise("Это 92 300₽, счёт № 7729!")
    assert normalise(once) == once, once
    assert normalise_plain("Это 92 300₽") == "это 92 300"


def test_the_three_prongs_of_the_wer_run_are_written_by_separate_keys(
    wer_run: dict[str, Any],
) -> None:
    """Три прогона ОДНОГО набора записаны порознь, и каждый назван тем, что он есть.

    Без прогона (б) провал (а) неотличим от «набор трудный»: абсолютный WER
    синтетического набора есть свойство набора, а не модели и не канала. Именно
    поэтому прогонов три, а не два, и именно поэтому порог фазы стоит на
    РАЗНОСТИ.
    """
    record = section("wer")

    for name, meaning in WER_PRONGS.items():
        assert name in record, f"прогона {name} в замере нет: {sorted(record)}"
        prong = record[name]
        assert prong["meaning"] == meaning, prong["meaning"]
        assert prong["model"], prong
        assert int(prong["sample_rate_in"]) in (8000, 16000), prong

    assert record["rnnt_8k"]["model"] == record["rnnt_16k"]["model"], record
    assert int(record["rnnt_8k"]["sample_rate_in"]) == 8000
    assert int(record["rnnt_16k"]["sample_rate_in"]) == 16000
    assert tuple(record["set_ids"]) == rtfx_track_ids(), record["set_ids"]


def test_the_threshold_stands_on_the_difference_and_the_difference_was_computed(
    wer_run: dict[str, Any],
) -> None:
    """Порог сверяется с РАЗНОСТЬЮ (а) − (б), а абсолют печатается без порога.

    Абсолютное число мерило бы наш СИНТЕТИЧЕСКИЙ набор: у него своя трудность, и
    она не свойство ни модели, ни канала. Разность меряет ровно одно — сколько
    стоит узкая полоса широкополосной модели.

    Разность считается на ПАРЕ, а не на всём наборе: 16 кГц-близнец есть только
    у двух классов, и вычитать «весь набор минус два класса» значило бы вычесть
    разные величины.
    """
    record = section("wer")
    pair_8k, pair_16k = delta_pair_ids()

    assert tuple(record["delta_pair_8k"]) == pair_8k, record["delta_pair_8k"]
    assert tuple(record["delta_pair_16k"]) == pair_16k, record["delta_pair_16k"]

    computed = float(record["rnnt_8k"]["wer_pair"]) - float(record["rnnt_16k"]["wer_pair"])
    assert float(record["delta_upsample"]) == pytest.approx(computed, abs=2 * FILE_PRECISION)
    assert float(record["delta_upsample"]) <= float(limits()["wer_delta_upsample_max"]), (
        f"узкая полоса стоит {record['delta_upsample']} WER при потолке "
        f"{limits()['wer_delta_upsample_max']} — это вход в решение о ветке "
        "(09-04), а не повод двигать порог"
    )


def test_one_normalisation_is_declared_and_the_same_one_served_every_prong(
    wer_run: dict[str, Any],
) -> None:
    """Нормализация ОДНА, объявлена В ЗАМЕРЕ и одна и та же у всех прогонов.

    `e2e_*` отдаёт пунктуацию и числа ЦИФРАМИ, T-one — вокабуляр из 33
    кириллических символов и пробела, то есть цифр он не выдаёт физически. Без
    общей нормализации сравнение мерило бы форму записи числа, а не
    распознавание.

    Здесь утверждается ОБЪЯВЛЕНИЕ: описание напечатано, шаги перечислены, и имя
    нормализации у каждого прогона то же самое. Поведение самой нормализации
    утверждает отдельный узел — она приходит вместе с прибором, а не вместе с
    числом.
    """
    record = section("wer")
    assert str(record["normalisation"]).strip(), record
    assert record["normalisation_steps"], record
    assert str(record["secondary_normalisation"]).strip(), record

    for name in WER_PRONGS:
        assert record[name]["normalisation"] == record["normalisation"], record[name]


def test_silence_and_hold_music_produce_nothing_and_a_number_says_so(
    wer_run: dict[str, Any],
) -> None:
    """Число символов на тишине и музыке ожидания НЕ БОЛЬШЕ порога — по каждой дорожке.

    Это количественная форма несущей опасности фазы: «не выдумывает ли
    нормализация `e2e_*` осмысленное из шума». Утверждать её надо числом, а не
    надеждой, и порознь по дорожкам — сумма по набору зелена и тогда, когда одна
    дорожка выдумала абзац, а остальные промолчали.
    """
    record = section("wer")["silence"]
    ceiling = limits()["silence_max_chars"]

    for prong in WER_PRONGS:
        assert prong in record, f"тишина не мерена прогоном {prong}: {sorted(record)}"
        for name in silent_track_ids():
            chars = int(record[prong][name])
            assert chars <= ceiling, (
                f"{prong} на дорожке {name} выдал {chars} символов при потолке "
                f"{ceiling}: на дорожке без речи распознавать нечего ПО "
                "ПОСТРОЕНИЮ, значит всякий символ выдуман"
            )


def test_the_decision_about_tone_is_written_with_its_number(wer_run: dict[str, Any]) -> None:
    """Решение о T-one принято ПО ОБЪЯВЛЕННОЙ ЗАРАНЕЕ цене и записано числом.

    Цена объявлена планом `09-01` в виде порога `tone_must_beat_rnnt_by` и трёх
    слагаемых при нём: нет пунктуации, нет нормализации чисел, RTFx хуже. Если
    T-one не берётся — записывается ВЕЛИЧИНА, на которую он не дотянул: «не
    взяли» без числа неотличимо от «не пробовали».
    """
    record = section("wer")
    required = float(limits()["tone_must_beat_rnnt_by"])

    beats = float(record["tone_beats_rnnt_by"])
    computed = float(record["rnnt_8k"]["wer_set"]) - float(record["tone_8k"]["wer_set"])
    assert beats == pytest.approx(computed, abs=2 * FILE_PRECISION)

    selected = record["tone_selected"]
    assert isinstance(selected, bool), selected
    assert selected is (beats >= required), (beats, required, selected)

    if not selected:
        assert float(record["tone_shortfall"]) == pytest.approx(
            required - beats, abs=2 * FILE_PRECISION
        )
    assert "пунктуац" in str(record["tone_price"]), record["tone_price"]
    assert "RTFx" in str(record["tone_price"]), record["tone_price"]


def test_the_price_of_the_fallback_branch_is_named_on_our_own_set(wer_run: dict[str, Any]) -> None:
    """Цена ветки fallback названа ЧИСЛОМ НАШЕГО набора, а не цитатой из STACK.md.

    `STACK.md` говорит «13.2 % против 2.6 % WER на сложном тексте» — это чужой
    набор, чужой язык разметки и другое поколение модели. Решение о ветке
    принимается по числу, снятому здесь; цитата остаётся в отчёте как то, с чем
    сравнивали.
    """
    record = section("wer")
    assert record["ctc_8k"]["model"] != record["rnnt_8k"]["model"], record
    assert tuple(record["ctc_8k"]["set_ids"]) == tuple(record["rnnt_8k"]["set_ids"])

    computed = float(record["ctc_8k"]["wer_set"]) - float(record["rnnt_8k"]["wer_set"])
    assert float(record["ctc_costs_over_rnnt"]) == pytest.approx(computed, abs=2 * FILE_PRECISION)
    assert str(record["ctc_price_quoted"]).strip(), record


def test_the_quantisation_carries_a_measured_wer_not_only_a_measured_speed(
    wer_run: dict[str, Any],
) -> None:
    """Квантизация выбирается по ДВУМ числам: скорость И качество, оба измерены.

    Отклонение плана, названное прямо: план требовал вывести `quantization` «из
    измеренной пары чисел и бюджета памяти». Пара чисел про СКОРОСТЬ есть в
    разделе RTFx, но квантизация меняет не только скорость — Q4 бьёт по точности
    сильнее, чем по прозе (`CLAUDE.md § What NOT to Use`). Решение по половине
    свидетельства — это решение по предпочтению.
    """
    record = section("wer")
    assert record["rnnt_int8_8k"]["quantization"] == "int8", record
    assert record["rnnt_int8_8k"]["model"] == record["rnnt_8k"]["model"], record
    assert tuple(record["rnnt_int8_8k"]["set_ids"]) == tuple(record["rnnt_8k"]["set_ids"])

    computed = float(record["rnnt_int8_8k"]["wer_set"]) - float(record["rnnt_8k"]["wer_set"])
    assert float(record["int8_costs_over_fp32"]) == pytest.approx(computed, abs=2 * FILE_PRECISION)


def test_no_threshold_was_copied_into_the_measurement(wer_run: dict[str, Any]) -> None:
    """Ни один ПОРОГ не переписан в замер: у порога один дом, и он в другом файле.

    Сканер `09-01` стережёт исходники; здесь стережётся сам замер. Число,
    скопированное в порождаемый файл, расходится с домом молча — и расходится
    ровно тогда, когда порог правят, то есть в единственный момент, когда это
    важно.

    **Узел возвращает находки И ЧИСЛО просмотренных ключей**, по форме `09-01`:
    «находок нет» и «смотреть было не на что» — разные исходы, и отрицательный
    гейт без нижней границы зелен на пустом файле.
    """
    document = measured()
    forbidden = set(limits()) - {"declared_at", "declared_before_first_run"}

    found: list[str] = []
    seen = 0

    def walk(table: dict[str, Any], path: str) -> None:
        nonlocal seen
        for key, value in table.items():
            seen += 1
            if key in forbidden:
                found.append(f"{path}{key}")
            if isinstance(value, dict):
                walk(value, f"{path}{key}.")

    walk(document, "")
    assert seen > len(forbidden), f"просмотрено ключей: {seen}"
    assert found == [], found


def test_the_boundary_of_the_set_stands_in_the_header_verbatim(wer_run: dict[str, Any]) -> None:
    """ГРАНИЦА набора стоит в шапке замера ДОСЛОВНО из манифеста.

    Дословно — значит строкой `not_proven`, которую положил туда генератор
    набора (`09-02`). Пересказ был бы вторым домом границы и разошёлся бы с
    манифестом на первой же пересборке набора; сверяется РАВЕНСТВО слов, а не
    наличие похожего абзаца.
    """
    text = MEASUREMENT_PATH.read_text("utf-8")
    header = text.split("\nmeasured_at", 1)[0]
    assert "ПОРОЖДЁН ПРОГОНОМ" in header, header[:200]

    stripped = " ".join(line.lstrip("# ").strip() for line in header.splitlines())
    declared_boundary = " ".join(str(manifest()["not_proven"]).split())
    assert declared_boundary in " ".join(stripped.split()), declared_boundary


# ---------------------------------------------------------------------------
# Задача 3: разделимость logprob, ветка, квантизация и потолок сегмента
# ---------------------------------------------------------------------------
#: Дорожки с РЕЧЬЮ, на которых снимается выборка logprob. Три класса, а не один:
#: чистая речь, шум линии и «тихо, потом клиппинг». Выборка с одного класса
#: описывала бы не речь, а класс.
LOGPROB_SPEECH_IDS: Final = ("clean-8k-01", "noisy-8k-01", "quiet-clipped-01")

#: Значение `null` в TOML отсутствует как тип. Замер, обязанный сказать «числа
#: не существует», говорит это СТРОКОЙ — и рядом кладёт ключ `*_reason`.
#: Пустой ключ читался бы как «забыли посчитать», ноль — как «посчитали и вышло
#: ноль»; ни то ни другое не есть находка, которую надо передать плану `09-04`.
ABSENT: Final = "null"

#: Отчёт фазы. Разделы объявлены здесь, а не в прозе: узел утверждает их
#: наличие, а не добросовестность автора.
REPORT_RELATIVE: Final = ".planning/phases/09-telephony/09-STT-MEASUREMENT.md"
REPORT_PATH: Final = REPO / REPORT_RELATIVE
REPORT_SECTIONS: Final = (
    "Дисциплина",
    "Числа",
    "Выбранная ветка",
    "Чего замер не доказывает",
)

#: Ключи, которые читают СЛЕДУЮЩИЕ планы. Список закрытый и проверяется
#: равенством: замер, чьих читателей не назвали, через две волны становится
#: файлом, который «кто-то когда-то положил».
KEYS_READ_BY_LATER_PLANS: Final[dict[str, tuple[str, ...]]] = {
    "09-04": (
        "branch",
        "quantization",
        "model_revision",
        "package_version",
        "unreliable_logprob_floor",
    ),
    "09-05": ("vad_max_speech_duration_s", "slot_seconds_per_reference_call"),
}


def _forbidden_confidence_words() -> frozenset[str]:
    """Слова, на которых краснеет дизайн-гейт, — ИЗ ЕГО ЕДИНСТВЕННОГО объявления.

    Список читается из `frontend/src/test/design-lint.test.ts` (`CONFIDENCE_SIGNALS`)
    — того самого объявления, которое читает и
    `backend/tests/boundary/test_design_no_score.py`. Своя копия списка была бы
    вторым домом запрета и разошлась бы с ним ровно тогда, когда запрет
    расширят.
    """
    text = (REPO / "frontend" / "src" / "test" / "design-lint.test.ts").read_text("utf-8")
    start = text.index("const CONFIDENCE_SIGNALS")
    block = text[start : text.index("\n]", start)]
    return frozenset(re.findall(r"[a-z]{4,}", block)) - {"const", "readonly"}


#: Как одна цифра получается из списка `seg.logprobs`. Объявлено ключом замера:
#: «logprob сегмента» без указания агрегации — величина без определения, и два
#: плана посчитали бы её по-разному.
LOGPROB_AGGREGATION: Final = (
    "logprob сегмента = СРЕДНЕЕ по токенам сегмента (seg.logprobs). Сумма росла "
    "бы с длиной реплики и мерила бы длину; минимум мерил бы один худший токен"
)


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def _summary(values: list[float]) -> dict[str, Any]:
    """Сводка выборки. Пустая выборка отдаёт ЧИСЛО ЭЛЕМЕНТОВ и больше ничего.

    Средним по пустой выборке был бы ноль, и ноль здесь читался бы как
    «logprob около нуля», то есть как «модель уверена». Пустая выборка обязана
    выглядеть пустой.
    """
    if not values:
        return {"samples": 0}
    return {
        "samples": len(values),
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "p05": _percentile(values, 0.05),
        # `p95` приехал вместе со вторым замером (A8): граница признака ставится
        # с той стороны, с которой он различает. У logprob сторона была известна
        # заранее (ненадёжное — НИЖЕ), у сигналов A8 направление есть РЕЗУЛЬТАТ
        # замера, и правило обязано уметь обе стороны.
        "p95": _percentile(values, 0.95),
        "min": min(values),
        "max": max(values),
    }


def _ordered_pairs_fraction(higher: list[float], lower: list[float]) -> float | None:
    """Доля пар, в которых элемент первой выборки БОЛЬШЕ элемента второй.

    Это AUC разделителя: она лежит в [0, 1] и не зависит ни от ветки, ни от
    способа агрегации — именно поэтому план `09-01` объявил требование к
    разделимости в безразмерной форме. `None` означает «пары строить не из
    чего», и это НЕ ноль: ноль означал бы «разделяет наоборот».
    """
    if not higher or not lower:
        return None
    wins = sum(1 for left in higher for right in lower if left > right)
    ties = sum(1 for left in higher for right in lower if left == right)
    return (wins + 0.5 * ties) / (len(higher) * len(lower))


def _child_logprobs(request: dict[str, Any]) -> dict[str, Any]:
    """Сегменты с их logprob — и, отдельно, проход БЕЗ детектора речи.

    Второй проход существует ровно затем, чтобы утверждение «на тишине пусто»
    было утверждением о МОДЕЛИ. С `with_vad` ноль сегментов означает «детектор
    не нашёл речи» и о модели не говорит ничего.
    """
    import onnx_asr
    import onnxruntime as rt

    options = rt.SessionOptions()
    options.intra_op_num_threads = int(request["threads_intra_op"])
    options.inter_op_num_threads = int(request["threads_inter_op"])

    vad = onnx_asr.load_vad("silero", request["vad_dir"], sess_options=options)
    base = onnx_asr.load_model(
        request["model"],
        request["model_dir"],
        quantization=request["quantization"],
        sess_options=options,
    )
    with_vad = base.with_vad(
        vad, max_speech_duration_s=float(request["max_speech_duration_s"])
    ).with_timestamps()
    without_vad = base.with_timestamps()

    segments: dict[str, list[dict[str, float]]] = {}
    for name, path in request["tracks"]:
        found: list[dict[str, float]] = []
        for segment in with_vad.recognize(path):
            values = list(segment.logprobs or [])
            # РАЗЛИЧНЫЕ индексы кадров, а не все таймстемпы: RNN-T законно
            # эмитирует несколько токенов на одном кадре энкодера, и счёт всех
            # мерил бы длину слова, а не заполненность кадров (A8). Индекс
            # получается делением на шаг сетки 40 мс — ту же величину, которой
            # пакет их и построил (`window_step * subsampling_factor`).
            offsets = list(segment.timestamps or [])
            frames = {round(float(at) / 0.04) for at in offsets}
            found.append(
                {
                    "start": float(segment.start),
                    "end": float(segment.end),
                    "tokens": len(values),
                    "characters": len(segment.text.strip()),
                    "mean_logprob": sum(values) / len(values) if values else 0.0,
                    "non_blank_frames": len(frames),
                }
            )
        segments[name] = found

    bare: dict[str, dict[str, int]] = {}
    for name, path in request["without_vad"]:
        result = without_vad.recognize(path)
        bare[name] = {
            "tokens": len(result.tokens or []),
            "characters": len(result.text.strip()),
        }

    return {"with_vad": segments, "without_vad": bare}


def derive_branch(rtfx: dict[str, Any], thresholds: dict[str, Any]) -> str:
    """Ветка ВЫВОДИТСЯ, а не назначается: правило в одной функции и одно.

    Сравнение идёт с КОНСЕРВАТИВНЫМ знаменателем (по секундам речи): стоп-условие,
    проходящее только на длине файла, проходит по молчанию набора (`D-09-05`).
    """
    fast_enough = float(rtfx["rnnt_fp32"]["rtfx_warm_by_speech_median"]) >= float(
        thresholds["rtfx_min"]
    )
    return "e2e_rnnt" if fast_enough else "e2e_ctc"


def derive_quantisation(
    rtfx: dict[str, Any], wer: dict[str, Any], thresholds: dict[str, Any]
) -> str:
    """Квантизация ВЫВОДИТСЯ из пары измеренных чисел, а не из предпочтения.

    Правило: `int8` берётся, только если она чем-то ОПЛАЧЕНА — либо fp32 не
    проходит стоп-условие по скорости (тогда квантизация покупает проход), либо
    по качеству она не хуже (тогда платить не приходится). Если fp32 проходит и
    int8 хуже, покупать нечего: память на объявленном профиле поставки (≥16 ГиБ,
    C-5) не является связывающим ограничением — тир LLM ~8.8 ГиБ плюс 1.74 ГиБ
    распознавания оставляют запас.
    """
    speed_needs_it = float(rtfx["rnnt_fp32"]["rtfx_warm_by_speech_median"]) < float(
        thresholds["rtfx_min"]
    )
    quality_is_free = float(wer["int8_costs_over_fp32"]) <= 0
    return "int8" if speed_needs_it or quality_is_free else "fp32"


def configuration_key(branch: str, quantisation: str) -> str:
    """Имя измеренной конфигурации по паре «ветка, квантизация». Пары вне замера — отказ."""
    name = {"e2e_rnnt": "rnnt", "e2e_ctc": "ctc"}[branch] + "_" + quantisation
    if name not in CONFIGURATIONS:
        raise AssertionError(
            f"конфигурация {name} решением выбрана, а замером не покрыта: "
            f"измерены {sorted(CONFIGURATIONS)}. Решение, опирающееся на "
            "неизмеренную пару, есть предпочтение"
        )
    return name


@pytest.fixture(scope="module")
def logprob_run(stt_weights: Path) -> dict[str, Any]:
    """Выборки logprob на речи и на тишине — для ВЫБРАННОЙ ветки.

    Ветка берётся из уже записанного раздела `[rtfx]`, а не выбирается заново:
    порог ненадёжного различается между ветками (у CTC logprob агрегируется
    `np.add.reduceat`, у RNN-T это `log_softmax(logits)[token]`), и снимать его
    не на той ветке, которую исполняет продукт, значило бы мерить не то.
    """
    root = weights_root()
    rtfx = section("rtfx")
    thresholds = limits()
    branch = derive_branch(rtfx, thresholds)
    chosen = configuration_key(branch, derive_quantisation(rtfx, section("wer"), thresholds))
    config = CONFIGURATIONS[chosen]

    by_id = {str(track["id"]): track for track in tracks()}
    silent = list(silent_track_ids())
    heard = _spawn(
        {
            "kind": "logprobs",
            "model": config["model"],
            "quantization": config["quantization"],
            "model_dir": str(root / _MODEL_DIR_NAME),
            "vad_dir": str(root / _VAD_DIR_NAME),
            "tracks": [
                [item, str(track_path(by_id[item]))] for item in [*LOGPROB_SPEECH_IDS, *silent]
            ],
            "without_vad": [[item, str(track_path(by_id[item]))] for item in silent],
            "threads_intra_op": THREADS_INTRA,
            "threads_inter_op": THREADS_INTER,
            "max_speech_duration_s": VAD_MAX_SPEECH_DURATION_S_OF_THIS_RUN,
        }
    )

    def values_of(names: list[str]) -> list[float]:
        return [
            float(item["mean_logprob"])
            for name in names
            for item in heard["with_vad"][name]
            if int(item["tokens"])
        ]

    speech = values_of(list(LOGPROB_SPEECH_IDS))
    silence = values_of(silent)
    separation = _ordered_pairs_fraction(speech, silence)
    degraded = _ordered_pairs_fraction(values_of(["clean-8k-01"]), values_of(["quiet-clipped-01"]))

    record: dict[str, Any] = {
        "branch_measured": branch,
        "configuration_measured": chosen,
        "aggregation": LOGPROB_AGGREGATION,
        "speech_ids": list(LOGPROB_SPEECH_IDS),
        "silent_ids": silent,
        "speech": {
            "segments": sum(len(heard["with_vad"][name]) for name in LOGPROB_SPEECH_IDS),
            **_summary(speech),
        },
        "silence": {
            "segments": sum(len(heard["with_vad"][name]) for name in silent),
            **_summary(silence),
        },
        "without_vad": dict(heard["without_vad"]),
        "by_class": {
            name: {
                "segments": len(heard["with_vad"][name]),
                **_summary(values_of([name])),
            }
            for name in LOGPROB_SPEECH_IDS
        },
    }

    if separation is None:
        record["separation_auc"] = ABSENT
        record["separation_reason"] = (
            "выборки на тишине НЕ СУЩЕСТВУЕТ: на всех трёх дорожках без речи "
            "распознаватель не выдал ни одного сегмента, а прогон БЕЗ детектора "
            "речи не выдал ни одного токена. Это не «распределения совпали» — "
            "это отсутствие одной из двух выборок, и порядок пар строить не из "
            "чего. Находка сильнее исходного опасения: пустота на тишине есть "
            "свойство МОДЕЛИ, а не порога"
        )
    else:
        record["separation_auc"] = separation
        record["separation_reason"] = "обе выборки непусты, доля верно упорядоченных пар посчитана"

    record["degraded_separation_auc"] = ABSENT if degraded is None else degraded
    record["second_feature_candidate"] = (
        "признак «речь против тишины» на logprob неизмерим ПО ПОСТРОЕНИЮ — "
        "тишина сегментов не порождает. Поэтому здесь же измерена вторая пара, "
        "которая в звонке ДЕЙСТВИТЕЛЬНО встречается: чистая речь против "
        "деградированной (quiet_clipped, WER вдвое хуже). Доля верно "
        f"упорядоченных пар — {ABSENT if degraded is None else round(degraded, 4)} "
        "при требовании unreliable_separation_min: это подбрасывание монеты. "
        "Модель одинаково «уверена», когда права и когда нет. Значит "
        "ненадёжность из logprob не строится ни на одной из двух пар, и ВТОРЫМ "
        "признаком замеру подлежат доля неблэнковых кадров и длина сегмента "
        "(09-RESEARCH, A8). Пока их нет — порога на одном признаке не назначать"
    )

    # ------------------------------------------------------------------
    # ВТОРОЙ ЗАМЕР ПРИЗНАКА (A8), исход 1 развилки: доля неблэнковых кадров и
    # длина сегмента. Снимается С ТЕХ ЖЕ сегментов и в том же прогоне —
    # дополнительных секунд не стоит, а сравнение двух признаков становится
    # сравнением ПРИЗНАКОВ, а не нарезок.
    # ------------------------------------------------------------------
    def feature_of(name: str, item: dict[str, float]) -> float | None:
        if name == "segment_seconds":
            return float(item["end"]) - float(item["start"])
        return _non_blank_share(item)

    def feature_values(name: str, names: list[str]) -> list[float]:
        found: list[float] = []
        for track_id in names:
            for item in heard["with_vad"][track_id]:
                if not int(item["tokens"]):
                    continue
                value = feature_of(name, item)
                if value is not None:
                    found.append(value)
        return found

    features: dict[str, Any] = {}
    for name, definition in SECOND_FEATURES.items():
        clean = feature_values(name, ["clean-8k-01"])
        degraded = feature_values(name, ["quiet-clipped-01"])
        auc = _ordered_pairs_fraction(clean, degraded)
        strength = separability_of(auc)
        features[name] = {
            "definition": definition,
            "speech": {
                "segments": sum(len(heard["with_vad"][item]) for item in LOGPROB_SPEECH_IDS),
                **_summary(feature_values(name, list(LOGPROB_SPEECH_IDS))),
            },
            "silence": {
                "segments": sum(len(heard["with_vad"][item]) for item in silent),
                **_summary(feature_values(name, silent)),
            },
            "by_class": {
                item: {
                    "segments": len(heard["with_vad"][item]),
                    **_summary(feature_values(name, [item])),
                }
                for item in LOGPROB_SPEECH_IDS
            },
            "degraded_separation_auc": ABSENT if auc is None else auc,
            "separability": ABSENT if strength is None else strength,
            "separation_reason": (
                "пары строить не из чего: одна из выборок пуста"
                if strength is None
                else (
                    "разделимость = max(auc, 1 - auc): порог 0.90 объяснён в файле "
                    "порогов ЧАСТОТОЙ ОШИБКИ получившейся пометки, а она симметрична "
                    "— сигнал, устойчиво НИЖЕ на деградированной речи, различает так "
                    "же, как устойчиво ВЫШЕ. Направленный AUC записан рядом: по нему "
                    "видно, в какую сторону ставить границу"
                )
            ),
        }

    record["second_measurement"] = (
        "признак A8 измерен ДРУГИМ сигналом по решению владельца (исход 1 "
        "развилки D-09-08): доля неблэнковых кадров и длина сегмента. Снят с ТЕХ "
        "ЖЕ сегментов и в том же прогоне — раздел [unreliable_signals]. Порог по "
        "logprob не тронут: он измерен про другой признак и остаётся про него "
        "верным"
    )

    signals = {
        "measured_for": "D-09-08, исход 1: второй признак вместо порога по logprob",
        "branch_measured": branch,
        "configuration_measured": chosen,
        "speech_ids": list(LOGPROB_SPEECH_IDS),
        "silent_ids": silent,
        "pair": ["clean-8k-01", "quiet-clipped-01"],
        "pair_reason": (
            "та же пара, что у logprob, и по той же причине: выборки на ТИШИНЕ не "
            "существует (ноль сегментов на трёх дорожках, ноль токенов без "
            "детектора речи), значит «речь против тишины» неизмеримо ПО "
            "ПОСТРОЕНИЮ. Измеряется пара, которая в звонке действительно "
            "встречается: чистая речь против деградированной, у которой WER вдвое "
            "хуже (0.1042 против 0.0488)"
        ),
        "threshold_key": "unreliable_separation_min",
        "token_grid_seconds": TOKEN_GRID_SECONDS,
        "features": features,
        # ---- Решение владельца, записанное РЯДОМ С ЧИСЛАМИ ----------------
        # Развилка `D-09-08` закрыта третьим исходом: требование снято. Оно
        # лежит здесь, а не только в SUMMARY плана, ровно по одному доводу:
        # три ключа `*_floor = "null"` без этой записи читаются как «порога ещё
        # не нашли», и следующий читатель заведёт третий замер — тот самый
        # перебор на одном наборе, который находит шум.
        "mark_required": False,
        "decided_at": DECISION_DATE,
        "decision": DECISION,
        "floors_are_not_a_todo": (
            "три ключа unreliable_*_floor = «null» ИЗМЕРЕНЫ и остаются верными "
            "про свои признаки. Они НЕ означают «порог ещё не нашли»: признака "
            "больше не требуется вовсе — см. ключ decision. Удалять их нельзя: "
            "замер, из которого выброшены отвергнутые гипотезы, перестаёт "
            "объяснять, почему признака нет"
        ),
    }
    write_measurement({"logprob": record, "unreliable_signals": signals})
    return record


@pytest.fixture(scope="module")
def decision_run(
    rtfx_run: dict[str, Any], wer_run: dict[str, Any], logprob_run: dict[str, Any]
) -> dict[str, Any]:
    """Решения фазы: ветка, квантизация, потолок сегмента, порог ненадёжного.

    Фикстура просит ВСЕ ТРИ прогона по имени, и это не удобство: решение,
    выведенное из разделов, записанных РАЗНЫМИ прогонами, относилось бы к файлу,
    а не к замеру. Здесь все числа — одного прогона.
    """
    rtfx = section("rtfx")
    wer = section("wer")
    thresholds = limits()

    branch = derive_branch(rtfx, thresholds)
    quantisation = derive_quantisation(rtfx, wer, thresholds)
    chosen = configuration_key(branch, quantisation)

    slowest = float(rtfx[chosen]["rtfx_warm_by_speech_min"])
    ceiling = float(thresholds["preemption_delay_seconds_max"]) * slowest

    floor: Any = logprob_run["separation_auc"]
    document: dict[str, Any] = {
        "branch": branch,
        "branch_rule": (
            "e2e_rnnt, если rtfx_warm_by_speech_median ветки RNN-T не ниже "
            "rtfx_min; иначе e2e_ctc. Знаменатель КОНСЕРВАТИВНЫЙ (секунды речи): "
            "стоп-условие, проходящее только по длине файла, проходит по "
            "молчанию набора (D-09-05)"
        ),
        "branch_price": (
            "цена другой ветки названа числом НАШЕГО набора: ctc_costs_over_rnnt "
            "в разделе [wer]. Цитата STACK.md (13.2 % против 2.6 %) оставлена "
            "там же как то, с чем сравнивали"
        ),
        "quantization": quantisation,
        "quantization_rule": (
            "int8 берётся, только если она ОПЛАЧЕНА: либо fp32 не проходит "
            "стоп-условие по скорости, либо int8 не хуже по качеству "
            "(int8_costs_over_fp32 <= 0). Иначе покупать нечего: на объявленном "
            "профиле поставки (>=16 ГиБ, C-5) память не связывает — тир LLM "
            "~8.8 ГиБ плюс измеренные 1.74 ГиБ распознавания оставляют запас"
        ),
        "quantization_flips_if": (
            "слагаемое STT перестаёт влезать в бюджет тенанта (бокс тоньше "
            "объявленного профиля) ИЛИ стоп-условие по скорости перестаёт "
            "проходить. Тогда берётся int8, и int8_costs_over_fp32 записывается "
            "как ПРИНЯТАЯ цена, а не как незамеченная"
        ),
        "chosen_configuration": chosen,
        "model_revision": str(rtfx[chosen]["encoder_sha256"]),
        "slot_seconds_per_reference_call": float(rtfx[chosen]["slot_seconds_per_reference_call"]),
        "reference_call_seconds": float(rtfx["reference_call_seconds"]),
        "vad_max_speech_duration_s": ceiling,
        "vad_max_speech_duration_s_formula": (
            "vad_max_speech_duration_s = preemption_delay_seconds_max * "
            "rtfx_warm_by_speech_min выбранной конфигурации. Знаменатель — САМЫЙ "
            "МЕДЛЕННЫЙ из трёх прогонов и по секундам РЕЧИ: гарантия, посчитанная "
            "по медиане, нарушается в половине случаев, а сегмент VAD состоит из "
            "речи. Это ПОТОЛОК: план 09-05 обязан взять его или меньше, никогда "
            "больше"
        ),
        "unreliable_logprob_floor": ABSENT
        if floor == ABSENT
        else float(logprob_run["speech"]["p05"]),
        "unreliable_logprob_floor_branch": branch,
        "unreliable_logprob_floor_reason": (
            "числа не существует: см. [logprob].separation_reason. Плану 09-04 "
            "надлежит прочитать строку «null» и ОСТАНОВИТЬСЯ развилкой, а не "
            "назначить число: помеченный ненадёжным фрагмент, отобранный по "
            "порогу, которого замер не подтвердил, несёт шум вместо сведения"
            if floor == ABSENT
            else "число выведено из измеренной разделимости выборок"
        ),
        "readers": {plan: list(keys) for plan, keys in KEYS_READ_BY_LATER_PLANS.items()},
        "report": REPORT_RELATIVE,
    }

    # Второй замер признака (A8), исход 1 развилки `D-09-08`. Ключи НОВЫЕ:
    # порог по logprob измерен про другой признак и остаётся про него верным,
    # а замер, в котором отвергнутый признак заменили принятым под тем же
    # именем, перестал бы хранить то, что уже стоило прогона.
    signals = section("unreliable_signals")
    required = float(thresholds["unreliable_separation_min"])
    for name in SECOND_FEATURES:
        derived = derive_unreliable_floor(signals["features"][name], required)
        document[f"unreliable_{name}_floor"] = derived["floor"]
        document[f"unreliable_{name}_floor_reason"] = derived["reason"]
        if "direction" in derived:
            document[f"unreliable_{name}_floor_direction"] = derived["direction"]

    write_measurement(document)
    return document


def test_both_logprob_samples_are_written_with_their_summary_values(
    logprob_run: dict[str, Any],
) -> None:
    """Обе выборки записаны сводными величинами, и обе названы числом элементов.

    Выборка без числа элементов не выборка: «среднее по нулю наблюдений» и
    «среднее по трёмстам» выглядят в файле одинаково. Именно счётчик и оказался
    здесь главным числом.
    """
    record = section("logprob")

    assert record["branch_measured"], record
    assert record["aggregation"], record
    assert tuple(record["speech_ids"]) == LOGPROB_SPEECH_IDS, record["speech_ids"]
    assert tuple(record["silent_ids"]) == silent_track_ids(), record["silent_ids"]

    for side in ("speech", "silence"):
        sample = record[side]
        assert "segments" in sample, sample
        assert "samples" in sample, sample
        if int(sample["samples"]):
            for key in ("mean", "median", "p05", "min", "max"):
                assert key in sample, (side, key, sorted(sample))


def test_the_emptiness_on_silence_was_checked_without_the_detector_too(
    logprob_run: dict[str, Any],
) -> None:
    """Пустота на тишине проверена И БЕЗ VAD: иначе это свойство детектора.

    С детектором речи ноль сегментов означает «VAD не нашёл речи» — и ничего не
    говорит о модели. Чтобы утверждение было про МОДЕЛЬ, тот же файл прогнан
    цепочкой без `with_vad`, где модель обязана выдать хоть что-то на весь файл.
    Ноль токенов там — уже свойство модели.
    """
    record = section("logprob")["without_vad"]

    for name in silent_track_ids():
        assert int(record[name]["tokens"]) == 0, (name, record[name])
        assert int(record[name]["characters"]) == 0, (name, record[name])


def test_the_separability_was_compared_with_the_threshold_or_declared_absent(
    logprob_run: dict[str, Any],
) -> None:
    """Мера расхождения выборок сверена с порогом ЛИБО честно объявлена несуществующей.

    Порог `unreliable_separation_min` объявлен планом `09-01` как условие того,
    что порог ненадёжного фрагмента вообще имеет право существовать. Если
    выборок для его проверки нет — это ИСХОД, а не неудача, и он обязан быть
    записан так, чтобы план `09-04` остановился развилкой, а не назначил число.
    """
    record = section("logprob")
    value = record["separation_auc"]

    if value == ABSENT:
        assert str(record["separation_reason"]).strip(), record
        assert int(record["silence"]["samples"]) == 0, record["silence"]
    else:
        assert float(value) >= float(limits()["unreliable_separation_min"]), (
            f"разделимость {value} ниже требования "
            f"{limits()['unreliable_separation_min']}: порога на одном признаке "
            "не существует, и это находка, а не повод округлить"
        )


def test_the_unreliable_floor_is_a_number_or_an_honest_null(
    decision_run: dict[str, Any],
) -> None:
    """`unreliable_logprob_floor` — число ЛИБО строка «null» с доводом и вторым признаком.

    Порог ненадёжного фрагмента измеряется ОТДЕЛЬНО для выбранной ветки: у CTC
    logprob агрегируется `np.add.reduceat`, у RNN-T это `log_softmax(logits)[token]`
    — разные величины, и перенос порога между ветками есть дефект. Поэтому в
    замере лежит и ветка, на которой он снят.
    """
    document = measured()
    value = document["unreliable_logprob_floor"]

    if value == ABSENT:
        assert str(document["unreliable_logprob_floor_reason"]).strip(), document
        assert str(section("logprob")["second_feature_candidate"]).strip(), document
    else:
        assert isinstance(value, float), value
    assert document["unreliable_logprob_floor_branch"] == document["branch"], document


def test_the_ceiling_of_the_vad_segment_follows_from_the_preemption_threshold(
    decision_run: dict[str, Any],
) -> None:
    """Потолок VAD-сегмента ВЫВЕДЕН из порога задержки вытеснения и измеренного RTFx.

    Задержка вытеснения = длина сегмента / RTFx: проверка `yield_if_asked` стоит
    на ГРАНИЦЕ сегмента, и раньше границы управление не отдаётся. Значит потолок
    — следствие порога, а не умолчание пакета (20 с).

    В знаменателе стоит САМЫЙ МЕДЛЕННЫЙ из трёх прогонов и знаменатель ПО РЕЧИ:
    сегмент VAD состоит из речи, а гарантия, посчитанная по медиане, нарушается
    в половине случаев.
    """
    document = measured()
    chosen = document["chosen_configuration"]
    slowest = float(section("rtfx")[chosen]["rtfx_warm_by_speech_min"])
    expected = float(limits()["preemption_delay_seconds_max"]) * slowest

    assert float(document["vad_max_speech_duration_s"]) == pytest.approx(
        expected, abs=2 * FILE_PRECISION
    )
    formula = str(document["vad_max_speech_duration_s_formula"])
    assert "preemption_delay_seconds_max" in formula, formula
    assert float(document["vad_max_speech_duration_s"]) < float(
        section("rtfx")["vad_max_speech_duration_s_of_this_run"]
    ), "выведенный потолок не меньше умолчания пакета — значит вывели не из порога"


def test_the_branch_follows_from_the_numbers_and_not_from_a_preference(
    decision_run: dict[str, Any],
) -> None:
    """`branch` ВЫВЕДЕН правилом из измеренного числа, и цена другой ветки названа.

    Правило пересчитывается здесь из тех же слагаемых: если RTFx ветки RNN-T не
    ниже стоп-условия — берётся она; иначе CTC, и цена печатается ЧИСЛОМ нашего
    набора, а не цитатой.
    """
    document = measured()
    passes = float(section("rtfx")["rnnt_fp32"]["rtfx_warm_by_speech_median"]) >= float(
        limits()["rtfx_min"]
    )
    assert document["branch"] == ("e2e_rnnt" if passes else "e2e_ctc"), document["branch"]
    assert str(document["branch_rule"]).strip(), document
    assert "ctc_costs_over_rnnt" in str(document["branch_price"]), document["branch_price"]


def test_the_quantisation_follows_from_the_numbers_and_the_memory_budget(
    decision_run: dict[str, Any],
) -> None:
    """`quantization` ВЫВЕДЕНА из пары измеренных чисел, и названо, чем она оплачена.

    Квантизация есть сделка: она покупает скорость и память и платит качеством.
    Правило говорит прямо — брать её, только если ПЛАТИТЬ НЕ ПРИХОДИТСЯ (по
    качеству она не хуже) либо если без неё не проходит стоп-условие по
    скорости. Оба слагаемых измерены; условие, при котором решение
    переворачивается, названо отдельным ключом.
    """
    document = measured()
    speed_ok = float(section("rtfx")["rnnt_fp32"]["rtfx_warm_by_speech_median"]) >= float(
        limits()["rtfx_min"]
    )
    quality_cost = float(section("wer")["int8_costs_over_fp32"])
    expected = "fp32" if speed_ok and quality_cost > 0 else "int8"

    assert document["quantization"] == expected, (document["quantization"], expected)
    assert str(document["quantization_rule"]).strip(), document
    assert str(document["quantization_flips_if"]).strip(), document


def test_the_keys_the_next_plans_read_are_all_present_at_the_top_level(
    decision_run: dict[str, Any],
) -> None:
    """Ключи, которые читают `09-04` и `09-05`, лежат НА ВЕРХНЕМ уровне и названы.

    Читатели перечислены В САМОМ замере. Замер, чьих читателей не назвали, через
    две волны становится файлом, который «кто-то когда-то положил», — и первым
    же рефакторингом теряет ключ, за которым к нему и ходили.
    """
    document = measured()
    readers = document["readers"]

    for plan, keys in KEYS_READ_BY_LATER_PLANS.items():
        assert plan in readers, (plan, sorted(readers))
        assert tuple(readers[plan]) == keys, (plan, readers[plan])
        for key in keys:
            assert key in document, f"{plan} читает {key}, а ключа в замере нет"

    chosen = document["chosen_configuration"]
    assert float(document["slot_seconds_per_reference_call"]) == pytest.approx(
        float(section("rtfx")[chosen]["slot_seconds_per_reference_call"]),
        abs=2 * FILE_PRECISION,
    )
    assert document["model_revision"] == section("rtfx")[chosen]["encoder_sha256"]


def test_no_key_of_this_measurement_is_a_name_the_design_gate_forbids(
    decision_run: dict[str, Any],
) -> None:
    """`T-09-03-02`: ни одно ИМЯ замера не есть имя, запрещённое дизайн-гейтом.

    Число уверенности распознавания физически производится этим планом, и
    соблазн вывести его наружу существует не в теории. Дом числа — замер, реестр
    величин воркера и отчёт; наружу едет булево `unreliable`. Обход через
    переименование поля был бы обходом ИНТЕНТА, поэтому здесь сверяются ИМЕНА, а
    список имён читается из единственного объявления гейта.
    """
    forbidden = _forbidden_confidence_words()
    assert len(forbidden) > len(REPORT_SECTIONS), f"из объявления гейта извлечено: {forbidden}"

    found: list[str] = []

    def walk(table: dict[str, Any], path: str) -> None:
        for key, value in table.items():
            tokens = set(re.split(r"[^a-z0-9]+", key.lower()))
            if tokens & forbidden:
                found.append(f"{path}{key}")
            if isinstance(value, dict):
                walk(value, f"{path}{key}.")

    walk(measured(), "")
    assert found == [], found


def test_the_report_of_the_phase_carries_its_four_sections_and_its_readers(
    decision_run: dict[str, Any],
) -> None:
    """Отчёт существует, несёт четыре раздела и называет читателей замера.

    Отчёт — не пересказ файла: в нём лежит ДИСЦИПЛИНА замера и то, чего замер НЕ
    доказывает. Разделы утверждаются узлом, потому что «чего замер не
    доказывает» есть первый раздел, который выпадает при сокращении.
    """
    assert REPORT_PATH.is_file(), f"отчёта нет: {REPORT_PATH}"
    text = REPORT_PATH.read_text("utf-8")

    for heading in REPORT_SECTIONS:
        assert heading in text, f"в отчёте нет раздела «{heading}»"
    for plan in KEYS_READ_BY_LATER_PLANS:
        assert plan in text, f"отчёт не называет читателя {plan}"

    document = measured()
    assert str(document["branch"]) in text, document["branch"]
    assert MEASUREMENT_RELATIVE in text, MEASUREMENT_RELATIVE


# ---------------------------------------------------------------------------
# ВТОРОЙ ЗАМЕР ПРИЗНАКА `A8` — доля неблэнковых кадров и длина сегмента
# ---------------------------------------------------------------------------
#
# **Зачем существует.** Первый признак — `logprob` — измерен и ОТВЕРГНУТ:
# выборки на тишине нет вовсе, а на паре «чистая речь против деградированной»
# доля верно упорядоченных пар 0.5018 при требовании 0.90 (`D-09-08`). Владелец
# фазы выбрал исход 1: померить признак заново ДРУГИМ сигналом, названным
# `09-RESEARCH § A8` поимённо, — доля неблэнковых кадров и длина сегмента.
#
# **Порог `unreliable_logprob_floor` НЕ трогается.** Он измерен и остаётся
# верным про logprob. Новый сигнал — новые ключи, а не подмена старого: замер,
# в котором отвергнутый признак заменили принятым под тем же именем, перестал
# бы хранить то, что уже стоило прогона.
#
# **Те же выборки, та же дисциплина, тот же порог.** Сигналы снимаются С ТЕХ ЖЕ
# сегментов, что и `logprob`, — одним дочерним процессом и одним проходом. Иначе
# сравнивались бы разные нарезки под одним именем, и «признак хуже» было бы
# неотличимо от «сегменты другие». Дополнительных секунд прогона это не стоит.


def _non_blank_share(segment: dict[str, float]) -> float | None:
    """Доля кадров энкодера, на которых декодер ЭМИТИРОВАЛ токен.

    Сетка токенных таймстемпов — 40 мс (`window_step 0.01 × subsampling_factor
    4`), поэтому число кадров сегмента есть его длительность, делённая на шаг, а
    неблэнковые кадры — РАЗЛИЧНЫЕ индексы кадров в `seg.timestamps`. Различные,
    а не все: RNN-T законно эмитирует несколько токенов на одном кадре, и
    считать их по разу значило бы мерить длину слова, а не заполненность.

    ``None`` — сегмент нулевой длины: доли от нуля не существует, и ноль здесь
    соврал бы «кадров нет вовсе».
    """
    duration = float(segment["end"]) - float(segment["start"])
    if duration <= 0.0:
        return None
    frames = duration / TOKEN_GRID_SECONDS
    return float(segment["non_blank_frames"]) / frames


def derive_unreliable_floor(feature: dict[str, Any], required: float) -> dict[str, Any]:
    """Порог по сигналу `A8` ВЫВОДИТСЯ правилом, объявленным ДО чисел.

    **Правило, и оно записано здесь раньше, чем прогон дал результат** — иначе
    порог мерил бы автора, а не признак (прескрипция `09-01`, исполненная фазой
    дословно):

    1. Разделимость ниже `unreliable_separation_min` ⇒ **порога не существует**,
       и это ИСХОД, а не неудача. Пишется строка «null» и довод рядом.
    2. Разделимость не ниже ⇒ граница ставится со стороны выборки, которую
       помечать НЕЛЬЗЯ, — по чистой речи. Направление берётся из знака
       направленного AUC: `auc > 0.5` означает «у чистой речи значение ВЫШЕ»,
       значит ненадёжное лежит НИЖЕ, и границей служит `p05` чистой выборки;
       `auc < 0.5` — зеркально, граница `p95`, а сравнение переворачивается.

    Форма границы (`p05`/`p95` той выборки, которую нельзя помечать) — та же,
    что уже применена к logprob в этом же файле: доля ложных пометок на чистой
    речи задаётся явно и равна пяти процентам.
    """
    strength = feature["separability"]
    auc = feature["degraded_separation_auc"]
    if strength == ABSENT or float(strength) < required:
        return {
            "floor": ABSENT,
            "reason": (
                f"числа не существует: разделимость {strength} ниже требования "
                f"{required}. Порог, назначенный на перекрывающихся распределениях, "
                "пометит случайные фрагменты и снимет пометку с настоящих, причём "
                "экран будет исправен в обоих случаях (D-09-08)"
            ),
        }
    clean = feature["by_class"]["clean-8k-01"]
    above = float(auc) > 0.5
    return {
        "floor": float(clean["p05"] if above else clean["p95"]),
        "reason": (
            "разделимость не ниже требования; граница поставлена по чистой речи "
            f"({'p05, ненадёжное НИЖЕ' if above else 'p95, ненадёжное ВЫШЕ'}), то "
            "есть доля ложных пометок на чистой речи объявлена явно и равна пяти "
            "процентам"
        ),
        "direction": "below" if above else "above",
    }


def separability_of(auc: float | None) -> float | None:
    """Разделимость как РАССТОЯНИЕ от подбрасывания монеты, а не как сырой AUC.

    **Почему `max(auc, 1 - auc)`, и почему это НЕ ослабление порога.** Файл
    порогов объясняет число 0.90 своими словами: «на 0.5 распределения совпадают
    и порога НЕ СУЩЕСТВУЕТ ни при каком выборе границы», «на 0.90 перевёрнута
    каждая десятая пара: порог существует, но каждая десятая пометка
    „ненадёжный“ неверна». Обе фразы про ЧАСТОТУ ОШИБКИ получившейся пометки, а
    она симметрична: сигнал, который на деградированной речи устойчиво НИЖЕ,
    различает ровно так же хорошо, как сигнал, который устойчиво ВЫШЕ, — меняется
    знак сравнения в правиле, а не качество различения.

    Сырой (направленный) AUC при этом записывается рядом и не прячется: по нему
    видно НАПРАВЛЕНИЕ, то есть в какую сторону ставить границу.

    Порог 0.90 не двинут ни на единицу: история `stt_thresholds.toml` — один
    коммит, и узел `09-01` это стережёт.
    """
    return None if auc is None else max(auc, 1.0 - auc)


#: Шаг сетки токенных таймстемпов, секунды: `window_step 0.01 ×
#: subsampling_factor 4`. Физический предел точности адреса и знаменатель доли
#: неблэнковых кадров — одно и то же число, и объявлено оно один раз.
TOKEN_GRID_SECONDS: Final = 0.04

#: Дата решения владельца о снятии требования. Отдельным ключом, а не внутри
#: прозы: «когда» у решения обязано быть машиночитаемым, иначе через год спорят
#: о том, до или после какого замера оно принято.
DECISION_DATE: Final = "2026-09-20"

#: Решение владельца по развилке `D-09-08`, записанное рядом с числами.
#:
#: **Говорит ДВА, а не одно.** Первое: порога не существует — это про замер.
#: Второе: признака больше не требуется — это про продукт. Одно без другого
#: читается неверно: «порога нет» без «не требуется» есть приглашение к третьему
#: замеру, а «не требуется» без «порога нет» выглядит капризом.
DECISION: Final = (
    "ТРЕБОВАНИЕ СНЯТО владельцем 2026-09-20 (исход 3 развилки D-09-08). Порога "
    "не существует НИ ПО ОДНОМУ из измеренных признаков: разделимость 0.5018 "
    "(logprob), 0.5861 (non_blank_frame_share) и 0.5495 (segment_seconds) при "
    "требовании unreliable_separation_min = 0.90. И признака больше НЕ "
    "ТРЕБУЕТСЯ: пометка достоверности убрана из 09-UI-SPEC (P9-13/P9-14 сняты), "
    "расшифровка показывается без пометок. Довод построения, снявший главный "
    "страх фазы: «галлюцинация на тишине» не случается — детектор речи на тишине "
    "сегментов не порождает вовсе, и это подтверждено на ОБОИХ признаках нулём "
    "сегментов и прогоном БЕЗ детектора (ноль токенов). Помечать оказалось "
    "нечего, а не нечем. Отсутствие пометки держит УЗЕЛ, а не строка в "
    "документе: backend/tests/boundary/test_transcript_has_no_reliability_mark.py "
    "краснеет, если пометка появится у выдачи расшифровки, в коде бэкенда, в "
    "схеме API или на экране. Вернуть её можно только вместе с НОВЫМ замером, "
    "который её подтвердит"
)

#: Сигналы второго замера — ИМЕНАМИ `09-RESEARCH § A8`, а не выбранные здесь.
#: Ключ словаря — имя в замере, значение — как величина получается из сегмента.
SECOND_FEATURES: Final[dict[str, str]] = {
    "non_blank_frame_share": (
        "доля кадров энкодера, на которых декодер эмитировал токен = число "
        "РАЗЛИЧНЫХ индексов кадров в seg.timestamps, делённое на длительность "
        "сегмента в кадрах (сетка 40 мс). Различных, а не всех: RNN-T законно "
        "эмитирует несколько токенов на одном кадре, и счёт всех мерил бы длину "
        "слова, а не заполненность"
    ),
    "segment_seconds": (
        "длина сегмента детектора речи = seg.end - seg.start, секунды. Второй "
        "признак A8, и самый дешёвый из всех: он известен ДО распознавания"
    ),
}


def test_the_second_feature_of_a8_is_measured_on_the_same_segments_as_logprob(
    logprob_run: dict[str, Any],
) -> None:
    """Оба сигнала `A8` сняты С ТЕХ ЖЕ сегментов, что и `logprob`.

    Это утверждение о МЕТОДЕ, и без него сравнение двух признаков пусто:
    признак, измеренный на другой нарезке, проигрывает или выигрывает по
    причине, не имеющей отношения к нему самому. Сходство проверяется числом
    сегментов по каждому классу — единственной величиной, которая различает две
    нарезки, не требуя хранить сами сегменты.
    """
    record = section("unreliable_signals")
    logprob = section("logprob")

    assert tuple(record["speech_ids"]) == LOGPROB_SPEECH_IDS, record["speech_ids"]
    assert tuple(record["silent_ids"]) == silent_track_ids(), record["silent_ids"]
    assert set(record["features"]) == set(SECOND_FEATURES), sorted(record["features"])

    for name in SECOND_FEATURES:
        feature = record["features"][name]
        assert str(feature["definition"]).strip(), name
        for class_name in LOGPROB_SPEECH_IDS:
            assert int(feature["by_class"][class_name]["segments"]) == int(
                logprob["by_class"][class_name]["segments"]
            ), (
                f"{name}/{class_name}: сегментов {feature['by_class'][class_name]['segments']}, "
                f"а у logprob {logprob['by_class'][class_name]['segments']} — значит "
                "признаки сняты на РАЗНЫХ нарезках и сравнивать их нельзя"
            )


def test_the_separability_of_each_second_feature_is_recomputed_from_its_own_auc(
    logprob_run: dict[str, Any],
) -> None:
    """Разделимость ПЕРЕСЧИТЫВАЕТСЯ из записанного AUC, а не берётся на веру.

    «Выведено» и «назначено и совпало» неразличимы иначе — то же различение, на
    котором стоят `derive_branch` и `derive_quantisation`. Здесь пересчёт
    дешёвый: `separability = max(auc, 1 - auc)`, и правило живёт отдельной
    функцией :func:`separability_of`.
    """
    record = section("unreliable_signals")

    for name in SECOND_FEATURES:
        feature = record["features"][name]
        auc = feature["degraded_separation_auc"]
        if auc == ABSENT:
            assert str(feature["separation_reason"]).strip(), name
            assert feature["separability"] == ABSENT, feature
            continue
        expected = separability_of(float(auc))
        assert expected is not None
        assert float(feature["separability"]) == pytest.approx(expected, abs=2 * FILE_PRECISION), (
            f"{name}: записана разделимость {feature['separability']}, а из AUC "
            f"{auc} следует {expected}"
        )


def test_each_second_feature_floor_is_a_number_or_an_honest_null(
    decision_run: dict[str, Any],
) -> None:
    """У каждого сигнала `A8` — порог ЧИСЛОМ либо строка «null» с доводом.

    И решение ПЕРЕСЧИТЫВАЕТСЯ: порог имеет право существовать ровно тогда, когда
    разделимость не ниже `unreliable_separation_min`. Узел, проверяющий только
    «ключ есть», был бы зелен и на файле, где число назначено вопреки замеру, —
    ровно то, что `D-09-08` запрещает.

    **Порог `unreliable_logprob_floor` здесь не участвует и не тронут.** Он
    измерен про ДРУГОЙ признак и остаётся про него верным; новый сигнал получил
    новые ключи.
    """
    document = measured()
    record = section("unreliable_signals")
    required = float(limits()["unreliable_separation_min"])

    assert document["unreliable_logprob_floor"] == ABSENT, (
        "порог по logprob перестал быть «null»: второй замер не имел права его "
        "трогать — он измерен про другой признак"
    )

    for name in SECOND_FEATURES:
        key = f"unreliable_{name}_floor"
        assert key in document, f"решение по сигналу {name} не записано вовсе"
        assert str(document[f"{key}_reason"]).strip(), key

        separability = record["features"][name]["separability"]
        deserved = separability != ABSENT and float(separability) >= required
        if deserved:
            assert document[key] != ABSENT, (
                f"{name}: разделимость {separability} не ниже {required}, а порог "
                "объявлен несуществующим — находка потеряна"
            )
        else:
            assert document[key] == ABSENT, (
                f"{name}: разделимость {separability} ниже {required}, а порог "
                f"назначен числом {document[key]} — это ровно то, что запрещает D-09-08"
            )


def test_the_second_measurement_did_not_move_the_declared_threshold() -> None:
    """Второй замер не подвинул `unreliable_separation_min` и не завёл второго.

    Требование объявлено планом `09-01` ДО первого прогона, история файла —
    один коммит. Признак, не дотянувший до порога, есть ИСХОД; порог, подвинутый
    под признак, отменяет оба замера сразу.

    Узел смотрит на ТЕКСТ файла порогов, а не на разобранное значение: правка
    числа и правка на «0.9» читались бы одинаково после разбора.
    """
    from tests.test_stt_numbers import THRESHOLDS_PATH

    text = THRESHOLDS_PATH.read_text("utf-8")
    assert text.count("unreliable_separation_min = ") == 1, (
        "объявлений требования к разделимости не одно: "
        f"{text.count('unreliable_separation_min = ')}. Второе объявление — второй "
        "дом порога, и краснеть будет не то"
    )
    assert "unreliable_separation_min = 0.90" in text, (
        "требование к разделимости изменено: оно объявлено до первого прогона и "
        "не двигается под результат"
    )


# ---------------------------------------------------------------------------
# Вход дочернего процесса замера
# ---------------------------------------------------------------------------
#
# Модуль исполняется КАК СКРИПТ ровно в одном случае: его зовёт :func:`_spawn`
# со своим же `sys.executable`. Импорта `tests.*` на этом пути нет намеренно —
# дочерний процесс не должен зависеть от того, собрал ли pytest пакет тестов.
#
# Ответ пишется В БАЙТАХ, а не `print`, и это замер, а не осторожность: консоль
# Windows отдаёт дочернему процессу кодовую страницу cp1251, и первый же символ
# вне её (`₽`, который `e2e_*` печатает вместо слова «рублей») уронил прогон
# `UnicodeEncodeError` ПОСЛЕ 131 секунды распознавания. Отказ на печати
# результата — самый дорогой из возможных: работа сделана и выброшена.
if __name__ == "__main__":  # pragma: no cover — путь дочернего процесса
    _REQUEST = json.loads(sys.argv[1])
    _KINDS = {"texts": _child_transcribe, "logprobs": _child_logprobs}
    _WORK = _KINDS.get(_REQUEST.get("kind", ""), _child_measure)
    sys.stdout.buffer.write(json.dumps(_WORK(_REQUEST), ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.write(b"\n")
