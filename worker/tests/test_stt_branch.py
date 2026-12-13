"""Ветка распознавания, исполненная планом ``09-04``: число замера в дереве.

**Почему модуль отдельный от ``test_stt_measure.py``.** Тот — ПРИБОР: он меряет
RTFx и WER и порождает ``stt_measurement.toml``, стоит 44 минуты и обязан
прогоняться целиком, иначе разделы замера окажутся из разных прогонов. Здесь же
— ПРОДУКТ: модуль распознавания воркера, его версия, его отказы и адреса его
фрагментов. Смешать их в один файл значило бы платить сорока минутами за узел,
которому нужны четыре дорожки, и потерять различие «прибор сломался» против
«конвейер сломался».

**Почему модуль отдельный от ``test_stt_numbers.py``.** Тому не нужны ни веса,
ни секунды: он разбирает файлы и исходники и потому живёт в ОБЫЧНОМ прогоне
воркера. Здесь половина узлов грузит 851 МиБ весов и распознаёт 16 минут аудио.
Тот же довод и та же пара, что у ``test_parse_surface.py`` против
``test_parse_branch.py``.

**Маркер ``stt`` на ВСЁМ модуле, и это решение.** Узлов без весов здесь два
(«ветка = число» и «версия собрана»), и вынести их в обычный прогон было бы
дешевле — но тогда файл стал бы наполовину в одной полосе, наполовину в другой,
и «сколько узлов дала полоса `stt`» перестало бы быть вопросом с одним ответом.
Полоса объявлена ПАРОЙ (маркер ``stt`` + третий шаг ``bin/corecrm-eval``), и
файл целиком принадлежит ей.

**РАСХОЖДЕНИЕ С КАРТОЙ ПРОВЕРОК ОБЪЯВЛЕНО, А НЕ УНАСЛЕДОВАНО.**
``09-RESEARCH § Phase Requirements → Test Map`` маршрутизировал три поведения
``CHAN-09`` в ``worker/tests/test_stt.py``. Такого файла в дереве нет и не
будет: узлы лежат здесь по доводу двумя абзацами выше. Три строки карты
поправлены пометкой с датой (2026-09-20), прежний адрес оставлен видимым — ровно
так фаза 8 правила ``08-VALIDATION.md``, вместо того чтобы оставить карту
расходиться с деревом.

**ЧЕГО ЗДЕСЬ НЕТ И ПОЧЕМУ.** Узла «ненадёжный фрагмент помечен» не существует:
замер ``09-03`` записал ``unreliable_logprob_floor = "null"``, и признака, из
которого пометку строить, НЕТ (``D-09-08``). Вместо узла пометки здесь стоит
узел РАЗВИЛКИ — он утверждает, что порога не назначили и что конвейер пометки
не производит. Узел, проверяющий пометку, поставленную по невыведенному порогу,
был бы зелёным на случайных фрагментах.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm_worker.numbers import (
    STT_INTER_OP_THREADS,
    STT_INTRA_OP_THREADS,
    UNRELIABLE_LOGPROB_FLOOR,
)
from corecrm_worker.stt import (
    STT_BRANCH,
    STT_ENCODER_FILE,
    STT_MODEL_NAME,
    STT_QUANTIZATION,
    STT_WEIGHTS_DIR_NAME,
    VAD_WEIGHTS_DIR_NAME,
    RecognisedSegment,
    RecordingUnreadable,
    load_recogniser,
    recognise_segments,
    transcribe_track,
    transcript_model,
    transcript_model_version,
    weights_revision,
)
from tests.stt_profile_support import delivered_stt_files, stt_directories

#: Вся полоса требует весов и минут. Маркер — на модуле, довод — в шапке.
pytestmark = pytest.mark.stt

REPO: Final = Path(__file__).resolve().parents[2]

#: Замер ``09-03`` — ЕДИНСТВЕННЫЙ дом ветки, квантизации и ревизии весов. Узлы
#: ниже сверяют с ним константы продукта: число, объявленное в продукте и не
#: сверенное с замером, есть вкус, а не измерение.
MEASUREMENT_RELATIVE: Final = "backend/tests/eval/stt_measurement.toml"
MEASUREMENT: Final = REPO / MEASUREMENT_RELATIVE

#: Золотой набор ``09-02``: манифест, дорожки и пять файлов форматов.
GOLDEN: Final = REPO / "backend" / "tests" / "eval" / "stt_golden"
MANIFEST: Final = GOLDEN / "manifest.toml"

#: Короткая чистая дорожка: 55.1 с файла, 53.5 с речи. Ей проверяются
#: таймстемпы — предмет, которому длина не нужна, а минуты стоят денег.
CLEAN_TRACK: Final = "clean-8k-01"


def measured() -> dict[str, Any]:
    """Разобранный замер. Отсутствие файла — ОТКАЗ, а не пустой словарь.

    Молчаливое умолчание означало бы узлы, зелёные на дереве БЕЗ замера, то есть
    ровно тот «зелёный на непрогоне», против которого написана вся полоса.
    """
    if not MEASUREMENT.is_file():
        raise AssertionError(
            f"замера нет: {MEASUREMENT}\n"
            "Он порождается прогоном `worker/tests/test_stt_measure.py` (план 09-03). "
            "Без него ни один узел этого модуля не утверждает ничего."
        )
    return tomllib.loads(MEASUREMENT.read_text("utf-8"))


def manifest() -> dict[str, Any]:
    """Разобранный манифест золотого набора — с тем же громким отказом."""
    if not MANIFEST.is_file():
        raise AssertionError(f"манифеста набора нет: {MANIFEST}")
    return tomllib.loads(MANIFEST.read_text("utf-8"))


def track(track_id: str) -> dict[str, Any]:
    """Запись манифеста по идентификатору дорожки. Отсутствие — отказ."""
    for entry in manifest()["track"]:
        if entry["id"] == track_id:
            return dict(entry)
    raise AssertionError(f"в манифесте нет дорожки {track_id!r}")


def chosen_configuration() -> dict[str, Any]:
    """Раздел замера той конфигурации, которую замер ВЫБРАЛ.

    Читается ключом ``chosen_configuration``, а не именем, набранным здесь:
    второе написание имени конфигурации разошлось бы с первым молча.
    """
    document = measured()
    return dict(document["rtfx"][str(document["chosen_configuration"])])


# ---------------------------------------------------------------------------
# Фикстуры: модель строится ОДИН раз на сессию
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def recogniser(stt_weights: Path) -> Any:
    """Построенный распознаватель. Сессионный: загрузка стоит 2.4–2.7 с и 851 МиБ.

    Просит ``stt_weights`` — фикстуру ``09-01``, которая либо отдаёт каталог
    весов, либо ПРОПУСКАЕТ с названной причиной (а под
    ``CORECRM_STT_REQUIRE_WEIGHTS`` роняет). Второго механизма «мерить нечем» в
    дереве воркера нет и заводиться не должно.
    """
    return load_recogniser(models_dir=stt_weights)


@pytest.fixture(scope="session")
def clean_segments(recogniser: Any) -> tuple[RecognisedSegment, ...]:
    """Сегменты чистой дорожки — одно распознавание на всю сессию."""
    return recognise_segments(GOLDEN / "tracks" / f"{CLEAN_TRACK}.wav", recogniser=recogniser)


# ---------------------------------------------------------------------------
# 1. Ветка видна В ДЕРЕВЕ, а не только в прозе
# ---------------------------------------------------------------------------
def test_the_branch_the_pipeline_executes_is_the_one_the_measurement_named() -> None:
    """Конфигурация конвейера совпадает с той, которую ВЫБРАЛ замер.

    Это и есть требование «выбор виден в дереве, а не только в прозе». Ветка,
    названная в SUMMARY и не названная в коде, проверяема только чтением; здесь
    она проверяема прогоном, и правка одного из двух домов красит узел.

    **Проба срывом — подмена ключа `branch` В ЗАМЕРЕ**, а не в коде. Проба,
    правящая код, доказывает меньше: она не отличает «ветка выбрана числом» от
    «ветка и число совпали».

    **Сверяются ЧЕТЫРЕ величины, а не одна**, потому что «модель» — это не одно
    имя: `e2e_rnnt` и `e2e_ctc` — разные ветки, `fp32` и `int8` — разные модели
    по качеству (цена измерена: +0.0047 WER), а файл энкодера и его sha256 суть
    ревизия весов. Совпадение имени ветки при разъехавшейся квантизации дало бы
    транскрипт другой модели под правильной подписью.
    """
    document = measured()
    branch = document["branch"]
    assert STT_BRANCH == branch, (
        f"конвейер исполняет ветку {STT_BRANCH!r}, а замер назвал {branch!r}: "
        f"ветка выбирается числом, и число живёт в {MEASUREMENT_RELATIVE}"
    )
    assert STT_QUANTIZATION == document["quantization"], (
        f"конвейер грузит {STT_QUANTIZATION!r}, замер выбрал {document['quantization']!r}"
    )

    configuration = chosen_configuration()
    assert STT_MODEL_NAME == configuration["model"], (
        f"ключ load_model у конвейера {STT_MODEL_NAME!r}, а замер мерил {configuration['model']!r}"
    )
    assert STT_ENCODER_FILE == configuration["encoder_file"], (
        f"файл энкодера у конвейера {STT_ENCODER_FILE!r}, замер мерил "
        f"{configuration['encoder_file']!r}"
    )


def test_the_model_key_is_derived_from_the_branch_and_not_spelled_twice() -> None:
    """Ключ ``load_model`` ПЕРЕСЧИТЫВАЕТСЯ из ключа ``branch``, а не набран рядом.

    **Замер пишет ветку через подчёркивание (``e2e_rnnt``), а `onnx_asr`
    адресует модель через дефис (``gigaam-v3-e2e-rnnt``)** — и это не опечатка
    ни там, ни там: первое есть имя РЕШЕНИЯ, второе — ключ ЧУЖОГО пакета. План
    ``09-04`` в примере узла писал префикс как ``gigaam-v3-{branch}``, то есть
    считал оба написания одним; узел ниже переход ПЕРЕСЧИТЫВАЕТ, потому что
    «выведено» и «набрано и совпало» иначе неразличимы.
    """
    branch = str(measured()["branch"])
    assert STT_MODEL_NAME == f"gigaam-v3-{branch.replace('_', '-')}", (
        f"ключ модели {STT_MODEL_NAME!r} не выводится из ветки {branch!r}: "
        "переход «подчёркивание → дефис» обязан быть вычислен, а не набран"
    )


# ---------------------------------------------------------------------------
# 2. Полоса: `sess_options` ПРЕДЪЯВЛЕНЫ, а не настроены
# ---------------------------------------------------------------------------
def _inference_sessions(obj: Any, seen: set[int] | None = None, depth: int = 0) -> list[Any]:
    """Все ``onnxruntime.InferenceSession`` внутри построенного распознавателя.

    Обход графа объектов, а не чтение своей же переменной: утверждение «опции
    переданы» обязано стоять на том, что ДОЕХАЛО до сессий. Узел, сверяющий
    ``options.intra_op_num_threads`` с числом реестра, проверял бы объект,
    который сам же и собрал, и остался бы зелёным, если аргумент ``sess_options``
    из вызова выпал.

    Глубина ограничена: цепочка адаптеров (`таймстемпы → VAD → модель`) короткая,
    а безграничный обход ушёл бы в чужие объекты пакета.
    """
    import onnxruntime as rt

    if seen is None:
        seen = set()
    if id(obj) in seen or depth > 8:
        return []
    seen.add(id(obj))
    if isinstance(obj, rt.InferenceSession):
        return [obj]
    found: list[Any] = []
    attributes = getattr(obj, "__dict__", None)
    if isinstance(attributes, dict):
        for value in attributes.values():
            found.extend(_inference_sessions(value, seen, depth + 1))
    elif isinstance(obj, list | tuple):
        for value in obj:
            found.extend(_inference_sessions(value, seen, depth + 1))
    elif isinstance(obj, dict):
        for value in obj.values():
            found.extend(_inference_sessions(value, seen, depth + 1))
    return found


def test_the_recogniser_is_built_with_the_session_options_the_lane_declares(
    recogniser: Any,
) -> None:
    """У КАЖДОЙ сессии распознавателя ровно те потоки, которые объявил реестр.

    **Умолчание ``onnxruntime`` — ноль, то есть «столько потоков, сколько ядер».**
    На этой машине это четыре, и «один одновременный звонок» был бы выполнен при
    том, что машина занята целиком, а `llama-server` рядом получил бы 1/N
    процессора. Критерий 4 оказался бы формально закрыт и фактически нарушен.

    **Проба срывом:** убрать ``sess_options=`` из вызова ``load_model`` — узел
    краснеет, потому что у сессий модели появляется ноль (у сессий VAD остаётся
    единица, и это делает красный ещё и информативным: видно, ГДЕ опции
    потерялись).

    Число сессий проверяется снизу: обход, не нашедший ни одной, зелен по
    причине, не имеющей отношения к предмету.
    """
    sessions = _inference_sessions(recogniser.model)
    assert len(sessions) >= 4, (
        f"в распознавателе найдено сессий: {len(sessions)}. Обход графа не дошёл "
        "до сессий — утверждать по нему нечего"
    )
    intra = sorted({session.get_session_options().intra_op_num_threads for session in sessions})
    inter = sorted({session.get_session_options().inter_op_num_threads for session in sessions})
    assert intra == [STT_INTRA_OP_THREADS], (
        f"intra_op_num_threads по сессиям: {intra}, объявлено {STT_INTRA_OP_THREADS}. "
        "Ноль означает «по числу ядер» — то есть опции до сессии не доехали"
    )
    assert inter == [STT_INTER_OP_THREADS], (
        f"inter_op_num_threads по сессиям: {inter}, объявлено {STT_INTER_OP_THREADS}"
    )


# ---------------------------------------------------------------------------
# 3. Таймстемпы: ловушка, которая молчит
# ---------------------------------------------------------------------------
def test_the_recognised_segment_carries_tokens_and_their_offsets(
    clean_segments: tuple[RecognisedSegment, ...],
) -> None:
    """У сегмента речи непусты И токены, И их смещения.

    **Ловушка, ради которой узел написан.** ``.with_timestamps().with_vad(vad)``
    компилируется, работает и МОЛЧА теряет токенные таймстемпы: наружу выходит
    ``SegmentResult`` без них, а границы у реплик всё равно есть — границы
    СЕГМЕНТА. Цепочка «у реплик есть таймкоды» остаётся целиком зелёной, а адрес
    фрагмента внутри реплики теряется.

    **Проба срывом обязательна:** переставить ``.with_timestamps()`` и
    ``.with_vad()`` местами — узел обязан покраснеть. Без неё он неотличим от
    узла, зелёного по построению.

    Утверждается ещё и то, что смещения ОТНОСИТЕЛЬНЫ: первое смещение первого
    сегмента дорожки лежит в пределах длины сегмента, а не рядом с его
    абсолютным началом. Это половина защиты от забытого слагаемого; вторая
    половина — узел абсолютного адреса на ``long-timecode-01``.
    """
    assert clean_segments, "на чистой дорожке не нашлось ни одного сегмента речи"
    first = clean_segments[0]
    assert first.tokens, f"у сегмента {first.start}–{first.end} пуст список токенов"
    assert first.token_offsets_in_segment, (
        f"у сегмента {first.start}–{first.end} пусты смещения токенов: "
        "порядок адаптеров потерял таймстемпы МОЛЧА — см. докстроку узла"
    )
    assert len(first.tokens) == len(first.token_offsets_in_segment), (
        f"токенов {len(first.tokens)}, смещений {len(first.token_offsets_in_segment)}: "
        "их обязано быть поровну, иначе адрес токена не определён"
    )
    assert first.token_offsets_in_segment[0] <= first.end - first.start, (
        "первое смещение больше длины сегмента — значит смещения не относительны "
        "его началу, и сложение с `start` дало бы двойной адрес"
    )


# ---------------------------------------------------------------------------
# 4. РАЗВИЛКА: порога ненадёжного фрагмента НЕ СУЩЕСТВУЕТ
# ---------------------------------------------------------------------------
def test_the_unreliable_floor_does_not_exist_and_the_pipeline_invents_none() -> None:
    """Порога «ненадёжного фрагмента» нет, и конвейер его НЕ придумывает.

    **Это узел РАЗВИЛКИ, а не узел пометки, и разница несущая.** Замер ``09-03``
    записал ``unreliable_logprob_floor = "null"`` по двум измерениям: выборки
    logprob на тишине НЕ СУЩЕСТВУЕТ вовсе (ноль сегментов на трёх дорожках без
    речи и ноль токенов при прогоне без детектора речи), а на паре «чистая речь
    против деградированной» доля верно упорядоченных пар — **0.5018** при
    требовании ``unreliable_separation_min = 0.90``. На ``quiet_clipped`` WER
    вдвое хуже (0.1042 против 0.0488), а среднее logprob отличается на 0.0002:
    модель одинаково «уверена», когда права и когда нет.

    Поэтому узла «на ``quiet_clipped`` помечено, на ``clean`` не помечено» здесь
    НЕТ: порог, выбранный на перекрывающихся распределениях, пометил бы
    случайные фрагменты и снял бы пометку с настоящих, а экран был бы исправен в
    обоих случаях. Такой узел был бы зелёным независимо от того, работает
    пометка или нет.

    Что этот узел СТЕРЕЖЁТ: попытку назначить число. Если кто-нибудь запишет в
    ``UNRELIABLE_LOGPROB_FLOOR`` величину, узел покраснеет и отправит читателя в
    ``D-09-08``, где названы признаки, подлежащие ВТОРОМУ замеру (доля
    неблэнковых кадров и длина сегмента).

    Владелец развилки — координатор фазы, не этот план.
    """
    document = measured()
    assert document["unreliable_logprob_floor"] == "null", (
        "замер перестал говорить «числа не существует» — значит его перепрогнали "
        "и развилка изменилась. Читать D-09-08 и решать заново, а не подгонять код"
    )
    assert UNRELIABLE_LOGPROB_FLOOR is None, (
        f"порогу ненадёжного фрагмента назначено значение {UNRELIABLE_LOGPROB_FLOOR!r}, "
        "а замер 09-03 доказал, что числа не существует (разделимость 0.5018 при "
        "требовании 0.90). Пометка по невыведенному порогу несёт шум вместо "
        "сведения — см. D-09-08"
    )


def test_no_result_of_the_pipeline_carries_a_mark_that_has_no_rule(
    clean_segments: tuple[RecognisedSegment, ...],
) -> None:
    """У выдачи конвейера нет поля пометки: правила его заполнить не существует.

    Вторая половина развилки, и она про ФОРМУ, а не про значение. Поле
    ``unreliable``, заведённое и всегда ложное, читается как «проверено и
    надёжно» — то есть утверждает ровно то, чего замер не доказал. Отсутствие
    поля читается как «признака нет», и это правда.

    Колонка ``app.call_reply.unreliable`` в схеме ЕСТЬ (ревизия ``0031``,
    ``not null default false``), и это не противоречие: схема описывает то, что
    продукт когда-нибудь запишет, а конвейер сегодня не пишет ничего и оставляет
    умолчание. Писателя спанов заводит план ``09-08``, и развилка адресована ему
    же.
    """
    assert clean_segments, "на чистой дорожке не нашлось ни одного сегмента речи"
    for segment in clean_segments:
        for forbidden in ("unreliable", "logprob", "logprobs", "confidence"):
            assert not hasattr(segment, forbidden), (
                f"у сегмента появилось поле {forbidden!r}: правила его заполнить не "
                "существует (D-09-08), а число уверенности наружу не едет вовсе"
            )


# ---------------------------------------------------------------------------
# 5. Версия транскрипта: четыре ПРОВЕРЯЕМЫЕ составляющие
# ---------------------------------------------------------------------------
def test_the_transcript_version_carries_the_name_of_the_branch() -> None:
    """Имя ветки доезжает до версии транскрипта — и это исполнение критерия 2.

    Человек видит «Расшифровка **GigaAM-v3-e2e-rnnt** · 12 марта 2025», то есть
    версию МОДЕЛИ распознавания (UI-SPEC, экран 32). Но важнее того, что видно:
    спаны, положенные разными ветками, становятся различимы ПОСЛЕ факта. Без
    имени в версии перепрогон другой веткой дал бы другой текст под той же
    подписью, и сравнить два транскрипта было бы нечем.

    **Расхождение с буквой плана названо, а не сглажено.** План ``09-04`` пишет
    ожидаемый префикс как ``gigaam-v3-{branch}``; замер пишет ветку
    ``e2e_rnnt``, а пакет адресует модель ``gigaam-v3-e2e-rnnt``. Буквальная
    склейка дала бы ``gigaam-v3-e2e_rnnt``, чего не существует ни в одном
    реестре. Узел утверждает ОБА конца: префикс равен ключу пакета, а ключ
    пакета пересчитывается из ключа замера (соседний узел).
    """
    assert transcript_model_version().startswith(f"{STT_MODEL_NAME}"), (
        f"версия транскрипта {transcript_model_version()!r} не начинается с имени "
        f"модели {STT_MODEL_NAME!r} — спаны двух веток неразличимы после факта"
    )


def test_the_transcript_version_is_assembled_from_four_checkable_parts() -> None:
    """Четыре составляющие версии, и ни одна не литерал В СТРОКЕ.

    * **имя модели** — ключ ``load_model``, вычисленный из ключа ``branch``
      замера. Различает ветки RNN-T и CTC, ради чего спайк ``S5`` и делался.
    * **квантизация** — ключ ``quantization`` замера. ``int8`` и ``fp32`` — это
      разные модели по качеству, и цена измерена: **+0.0047 WER**.
    * **ревизия весов** — ``sha256`` энкодера из
      ``deploy/hardware-profile.toml``. «Ревизия», взятая из имени файла,
      ревизией не является.
    * **версия пакета** — живой ``onnx_asr.__version__``. Декодирование
      (``_decoding``, ``_merge_segments``) живёт в ПАКЕТЕ, а не в весах:
      обновление меняет транскрипт при ТЕХ ЖЕ весах.

    Собирается в ОДНОМ месте и отдаётся ОДНОЙ функцией. Две сборки одной версии
    — в воркере и в бэкенде — разошлись бы на первом же обновлении пакета, и
    разошлись бы МОЛЧА: строка выглядела бы правильной в обоих местах.

    Четыре составляющие лежат в четырёх ОТДЕЛЬНЫХ колонках ``app.call_transcript``
    (``model``, ``quantization``, ``model_revision``, ``package_version``,
    ревизия ``0031``), поэтому наружу едет и разобранная форма, и собранная:
    разбирать строку обратно на стороне писателя значило бы завести парсер там,
    где достаточно поля.
    """
    parts = transcript_model()
    document = measured()
    configuration = chosen_configuration()

    assert parts.model == configuration["model"], (parts.model, configuration["model"])
    assert parts.quantization == document["quantization"], parts.quantization
    assert parts.model_revision == configuration["encoder_sha256"], (
        f"ревизия весов в версии {parts.model_revision!r}, а замер снимал число на "
        f"{configuration['encoder_sha256']!r}: это РАЗНЫЕ веса"
    )
    assert parts.package_version == document["package_version"], (
        f"версия пакета {parts.package_version!r}, замер прогонялся на "
        f"{document['package_version']!r}"
    )

    version = parts.version()
    assert version == transcript_model_version(), "две сборки одной версии разошлись"
    for piece in (parts.model, parts.quantization, parts.package_version):
        assert str(piece) in version, (piece, version)
    assert parts.model_revision[:8] in version, (
        f"ревизия весов не доехала до собранной строки {version!r}"
    )


def test_the_package_version_of_the_transcript_is_the_installed_one() -> None:
    """Версия пакета в подписи — ЖИВАЯ, а не переписанная из замера.

    Это и есть утверждение «ни одна составляющая не литерал»: узел сверяет
    подпись с ``onnx_asr.__version__`` процесса. Обновись пакет без перепрогона
    замера — покраснеет соседний узел (сверка с замером), а этот останется
    зелёным, и по паре красных будет видно, ЧТО именно разъехалось: дерево с
    замером или подпись с деревом.
    """
    import onnx_asr

    assert transcript_model().package_version == onnx_asr.__version__, (
        f"подпись несёт версию пакета {transcript_model().package_version!r}, а в "
        f"процессе стоит {onnx_asr.__version__!r}"
    )


def test_the_weights_revision_comes_from_the_profile_and_not_from_a_file_name() -> None:
    """Ревизия весов — ``sha256`` из профиля железа, и каталоги названы там же.

    **Считать сумму на старте нельзя**: файлы ветки весят 851 МиБ, и это секунды
    на каждом подъёме процесса. Сверка сумм принадлежит УСТАНОВКЕ весов и живёт
    в ``test_the_weights_are_the_revision_the_profile_pinned`` — тот узел читает
    2.08 ГиБ с диска и потому стоит в полосе, а не в быстром прогоне.

    Заодно сверяются имена каталогов: продукт адресует веса
    ``STT_WEIGHTS_DIR_NAME``/``VAD_WEIGHTS_DIR_NAME``, а манифест весов поставки (план
    ``12.1-20``) называет их первым словом путей своих файлов. Два написания
    одного каталога разошлись бы молча — образ собрался бы, а веса не нашлись.
    """
    profile = tomllib.loads((REPO / "deploy" / "hardware-profile.toml").read_text("utf-8"))
    directories = stt_directories(profile)

    assert directories["gigaam_v3_e2e_rnnt"] == {STT_WEIGHTS_DIR_NAME}, directories
    assert directories["silero_vad"] == {VAD_WEIGHTS_DIR_NAME}, directories
    delivered = delivered_stt_files(profile)
    assert weights_revision() == delivered[f"{STT_WEIGHTS_DIR_NAME}/{STT_ENCODER_FILE}"], (
        "ревизия весов в подписи не равна тому, что пиннит профиль"
    )
    assert len(weights_revision()) == 64, (
        f"ревизия весов длиной {len(weights_revision())}: sha256 — это 64 знака, а "
        "усечённая форма живёт только в СОБРАННОЙ строке версии"
    )


# ---------------------------------------------------------------------------
# 6. Абсолютный адрес токена: ловушка, которая врёт ПРАВДОПОДОБНО
# ---------------------------------------------------------------------------
#
# `onnx_asr` кладёт токенные таймстемпы В СЕГМЕНТ без сдвига на его начало
# (`vad.py::recognize_batch`). Забытое слагаемое даёт реплике двенадцатой минуты
# адрес «на 00:07» — число правильного вида с неправильным значением, и на глаз
# оно неотличимо от верного. Это тот же класс отказа, что ошибка в ЕДИНИЦЕ, и
# лечится он тем же: узлом на ИЗВЕСТНОМ значении.

#: Шаг сетки токенных таймстемпов, секунды: ``window_step 0.01 ×
#: subsampling_factor 4``. Физический предел точности адреса — не соглашение.
TOKEN_GRID_SECONDS: Final = 0.04

#: Допуск узла контрольной реплики. ПЯТЬ шагов сетки, и число не круглое:
#: RNN-T эмитирует токен на кадре, где РЕШИЛ, а не там, где звук начался, и
#: измеренное отставание первого токена от объявленного начала речи — **0.082 с**
#: (ровно два шага сетки). Допуск в пять шагов оставляет запас на другую
#: нарезку детектора и при этом отвергает обе ошибки адреса с огромным отрывом:
#: забытое слагаемое даёт 0.08 вместо 724.08, домножение на 1000 — 724082.
CHECKPOINT_TOLERANCE_SECONDS: Final = 5 * TOKEN_GRID_SECONDS

#: Дорожка с известным адресом контрольной реплики: 800.26 с, 54.1 % молчания,
#: реплика на 724.0 с — это 12:04.
LONG_TRACK: Final = "long-timecode-01"

#: Дорожка, у которой сторона ОБЪЯВЛЕНА В МАНИФЕСТЕ заранее.
ONE_SIDE_TRACK: Final = "one-side-client-01"


@pytest.fixture(scope="session")
def long_transcript(recogniser: Any) -> Any:
    """Расшифровка длинной дорожки — одно распознавание на всю сессию.

    Стоит ~85 с (800 с аудио при RTFx ~8 по длине файла). Сессионная фикстура,
    потому что второй прогон того же файла не добавил бы ни одного утверждения,
    а полтора часа полосы `stt` и так самый дорогой шаг входа.
    """
    return transcribe_track(
        GOLDEN / "tracks" / f"{LONG_TRACK}.wav", side="internal", recogniser=recogniser
    )


def _normalised(text: str) -> str:
    """Текст без пунктуации и регистра — для ПОИСКА реплики, не для сравнения.

    WER здесь не считается: узлу нужно найти известную реплику, а не оценить
    качество. Нормализация замера (разворот чисел в слова) тут была бы лишней и
    завела бы второй её дом.
    """
    return "".join(char for char in text.lower() if char.isalnum() or char.isspace()).strip()


def test_the_absolute_address_of_a_token_carries_the_start_of_its_segment(
    long_transcript: Any,
) -> None:
    """Контрольная реплика адресована 724.0 с — то есть «на 12:04», а не «на 00:07».

    **Почему узел стоит на ДВЕНАДЦАТОЙ минуте, а не на первой реплике.** Узел на
    первой реплике зелен при ОБЕИХ ошибках сразу: при забытом слагаемом
    (``seg.start`` там 1.47 с, и относительный адрес 0.12 с «почти совпадает») и
    при перепутанной единице (0.12 против 120 — тоже «рядом» на глаз человека,
    который ждёт начала разговора). На 724 секунде обе ошибки видны в лоб.

    **Адрес известен ДО прогона и не выведен из него:** ``checkpoint_ts = 724.0``
    в манифесте набора построен расчётом И измерен детектором по собранному
    звуку (``09-02``), и оба числа совпали до 724.000.

    **Проба срывом ДВУСТОРОННЯЯ и обязательна:** снять слагаемое ``seg.start`` —
    узел красный; домножить адрес на 1000 — узел красный. Проба в одну сторону
    не отличает «адрес проверяется» от «проверяется знак».
    """
    entry = track(LONG_TRACK)
    checkpoint = float(entry["checkpoint_ts"])
    anchor = " ".join(_normalised(str(entry["checkpoint_text"])).split()[:2])

    found = [
        reply for reply in long_transcript.replies if _normalised(reply.text).startswith(anchor)
    ]
    assert found, (
        f"контрольная реплика «{anchor}…» не найдена в расшифровке из "
        f"{len(long_transcript.replies)} реплик — искать адрес не у чего"
    )
    reply = found[0]
    assert reply.tokens, f"у контрольной реплики нет токенов: {reply.text!r}"

    address = reply.tokens[0].at
    assert abs(address - checkpoint) <= CHECKPOINT_TOLERANCE_SECONDS, (
        f"абсолютный адрес первого токена контрольной реплики {address:.3f} с, а "
        f"манифест объявляет её начало на {checkpoint:.3f} с "
        f"(допуск {CHECKPOINT_TOLERANCE_SECONDS:.2f} с = пять шагов сетки 40 мс). "
        f"Расхождение на величину `ts_from` реплики ({reply.ts_from:.3f}) означает "
        f"забытое слагаемое; расхождение в тысячу раз — перепутанную единицу"
    )


def test_every_token_address_lies_inside_the_reply_that_carries_it(
    long_transcript: Any,
) -> None:
    """Адрес КАЖДОГО токена лежит внутри своей реплики — все 145 сегментов.

    Узел на одной реплике доказывает, что слагаемое прибавлено ТАМ; этот
    доказывает, что оно прибавлено ВЕЗДЕ и что прибавлено именно начало СВОЕЙ
    реплики, а не первое попавшееся. Допуск на конце — один шаг сетки: последний
    токен законно эмитируется на границе сегмента.
    """
    assert long_transcript.replies, "расшифровка пуста — утверждать не о чем"
    for reply in long_transcript.replies:
        for token in reply.tokens:
            assert reply.ts_from - TOKEN_GRID_SECONDS <= token.at, (
                f"токен {token.text!r} адресован {token.at:.3f}, а его реплика "
                f"начинается в {reply.ts_from:.3f}: слагаемое потеряно"
            )
            assert token.at <= reply.ts_to + TOKEN_GRID_SECONDS, (
                f"токен {token.text!r} адресован {token.at:.3f}, а его реплика "
                f"кончается в {reply.ts_to:.3f}: слагаемое прибавлено дважды либо "
                f"единица перепутана"
            )


# ---------------------------------------------------------------------------
# 7. Метка стороны ПЕРЕЖИВАЕТ КОНВЕЙЕР — и только это
# ---------------------------------------------------------------------------
def test_the_side_label_of_a_track_survives_the_pipeline_unchanged(recogniser: Any) -> None:
    """Сторона, ОБЪЯВЛЕННАЯ у дорожки, возвращается ею же.

    **ЧТО ЭТОТ УЗЕЛ ДОКАЗЫВАЕТ.** Метка стороны переживает конвейер: не
    теряется, не переставляется между репликами и не выводится из текста.
    Сторона есть свойство ДОРОЖКИ раздельной записи, и распознавание обязано её
    донести, а не угадать.

    **ЧЕГО ОН НЕ ДОКАЗЫВАЕТ, и это надо сказать прямо: что ``r()`` и ``t()``
    сопоставлены сторонам ВЕРНО.** Дорожка ``one-side-client-01`` синтезирована
    и размечена нами (``09-02``, задача 1) и через ``MixMonitor`` не проходила; в
    плане ``09-05`` сторона подаётся на ВХОД расшифровки. Значит перепутанное
    сопоставление живёт ДО входа и этим узлом не ловится ни при какой
    обстановке — он остался бы зелёным и на контуре, где плечи поменяны местами.

    Живого Asterisk в контуре нет (``D-09-06``), поэтому сопоставление здесь
    неисполнимо ни одним узлом: оно стоит на ЧТЕНИИ ИСХОДНИКА
    (``include/asterisk/audiohook.h:49``, ``apps/app_mixmonitor.c:500-501``),
    объявлено непроверенным и несёт долг **``D-09-01``** (план ``09-07``). Узел,
    названный «проверкой направлений», был бы узлом, который не может
    покраснеть; поэтому и имя его, и эта докстрока называют предметом МЕТКУ.
    """
    entry = track(ONE_SIDE_TRACK)
    declared_side = str(entry["side"])
    transcript = transcribe_track(
        GOLDEN / "tracks" / f"{ONE_SIDE_TRACK}.wav", side=declared_side, recogniser=recogniser
    )

    assert transcript.side == declared_side, (
        f"манифест объявил сторону {declared_side!r}, конвейер вернул {transcript.side!r}"
    )
    assert transcript.replies, "у односторонней дорожки не нашлось ни одной реплики"
    got = sorted({reply.side for reply in transcript.replies})
    assert got == [declared_side], (
        f"манифест объявил сторону {declared_side!r}, у реплик встретились {got}: "
        "метка потерялась либо была переставлена внутри конвейера"
    )
    assert transcript.model_version == transcript_model_version(), (
        "подпись расшифровки собрана не той же функцией — две сборки разойдутся"
    )


# ---------------------------------------------------------------------------
# 8. Нечитаемый формат — НАЗВАННЫЙ отказ, а не пустой транскрипт
# ---------------------------------------------------------------------------
def _formats() -> list[dict[str, Any]]:
    """Пять записей раздела ``[formats]`` манифеста — состав объявлен там."""
    return [dict(entry) for entry in manifest()["format"]]


def test_the_manifest_declares_five_formats_with_both_outcomes() -> None:
    """Пять файлов, и ОБА исхода представлены — иначе параметризация холостая.

    Узел, параметризованный пустым списком, зелен и молчалив; узел,
    параметризованный пятью открывающимися файлами, доказал бы только, что
    чтение работает. Состав утверждается ЗДЕСЬ, а поведение — ниже.
    """
    entries = _formats()
    assert len(entries) == 5, [entry["file"] for entry in entries]
    outcomes = sorted({str(entry["expected"]) for entry in entries})
    assert outcomes == ["opens", "wave_error"], outcomes
    assert sum(1 for entry in entries if entry["expected"] == "wave_error") == 3, entries


@pytest.mark.parametrize("entry", _formats(), ids=lambda item: str(item["file"]).split("/")[-1])
def test_each_declared_format_either_opens_or_refuses_by_name(
    entry: dict[str, Any], recogniser: Any
) -> None:
    """Пять раздельных утверждений на пяти файлах Asterisk.

    **PCM (``wav``) распознаётся; ``.wav16`` тоже — ВОПРЕКИ расширению.** Второе
    названо отдельно, потому что логика, отбирающая файлы по ``.wav``, пропустит
    его МОЛЧА: Asterisk пишет 16 кГц именно с этим суффиксом.

    **A-law (6), µ-law (7) и GSM (49) дают НАЗВАННЫЙ отказ.** Стандартный
    ``wave`` читает только несжатый PCM, ``audioop`` из Python 3.13 удалён
    (PEP 594), а ffmpeg в поставку не входит (GPL). Значит эти форматы прочитать
    нечем — и продукту остаётся дать отказу ИМЯ, машинную причину, а не вернуть
    пустой транскрипт: пустой транскрипт неотличим от тишины, а тишина у этой
    модели даёт ровно ноль символов (измерено ``09-03``).

    Код формата утверждается ЧИСЛОМ и сверяется с манифестом: отказ «формат не
    поддерживается» без кода заставляет следующего читателя открывать файл
    шестнадцатеричным редактором.
    """
    path = GOLDEN / str(entry["file"])
    assert path.is_file(), f"файла формата нет: {path}"

    if entry["expected"] == "opens":
        transcript = transcribe_track(path, side="client", recogniser=recogniser)
        assert transcript.replies, f"{path.name} открылся, но реплик нет"
        assert _normalised(transcript.replies[0].text), f"{path.name}: текст пуст"
        return

    with pytest.raises(RecordingUnreadable) as refusal:
        transcribe_track(path, side="client", recogniser=recogniser)
    assert refusal.value.format_code == entry["wave_format_code"], (
        f"{path.name}: отказ назвал код формата {refusal.value.format_code}, "
        f"манифест объявляет {entry['wave_format_code']}"
    )
    assert refusal.value.status == "recording-format-unsupported", refusal.value.status
    assert str(entry["wave_format_code"]) in str(refusal.value), str(refusal.value)
