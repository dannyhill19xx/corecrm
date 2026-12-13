"""Прогон эталонного набора с генерацией: grounding, отказы, дистракторы, «год назад».

Второй уровень эвала (``D-25``). Первый — retrieval без модели — живёт в
``tests/integration/test_retrieval_metrics.py`` и идёт в обычном сьюте; здесь
модель зовётся по-настоящему, поэтому полоса помечена ``eval`` и исключена и из
быстрого гейта, и из обычного ``pytest -q``. Иначе бюджет обратной связи 19 с
стал бы недостижим — то есть повторилась бы история ``01-18``.

**Узлы делятся на два вида, и это разделение несущее.**

*Канарейки* (``test_the_*_can_go_bad``, ``test_the_*_actually_catches``) идут
БЕЗ контура: они подставляют придуманный ответ на придуманное окно и требуют,
чтобы метрика испортилась. Без них «метрика хорошая» неотличимо от «метрика не
умеет быть плохой» — а именно этот класс дефекта фаза ловила трижды
(``httpx.ASGITransport`` у 02-15, ``route.fulfill`` в браузерной спеке, проп
напрямую в ``AskField.test.tsx``). Тестовый двойник, неспособный воспроизвести
условие, которое узел утверждает, зелен без свидетельства.

*Замеры* требуют поднятого контура и делают честный ``skip`` с печатью
причины, если воркера или модели нет.

**Этот файл ничего не оптимизирует.** Если распределения окажутся плохими, они
записываются плохими: подгонка промпта или ``dense_abstain_floor`` под красивое
число превращает измерение в его имитацию. Пороги ставит ВЛАДЕЛЕЦ по замеру
(``D-20``); действующие числа названы им 2026-08-16 по ВТОРОМУ реальному прогону
и живут в ``conftest.py`` рядом с гейтом.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.ask.events import sources_of
from corecrm.app.ask.prompt import PROMPT_VERSION, REFUSAL_SENTENCE
from corecrm.seed.anchors import MANIFEST_VERSION
from tests.eval.conftest import (
    CITATION_COVERAGE_MIN,
    CITATION_COVERAGE_TARGET,
    CITATION_PRECISION_MIN,
    CITATION_PRECISION_TARGET,
    EVAL_RUN_RECORD,
    NO_DIALOGUE,
    PRECISION_DEFINED_SHARE_MIN,
    TARGET_BLOCKING_PHASE,
    THRESHOLD_DIGITS,
    UNSUPPORTED_SHARE_MAX,
    UNSUPPORTED_SHARE_TARGET,
    AnchorCase,
    Answered,
    Contour,
    DialogueWindow,
    ModelUnavailable,
    Prefilled,
    ask,
    counters,
    dialogue_mismatch,
    distributions,
    enforce_thresholds,
    load_anchor_cases,
    measure,
    mute_answers,
    observe,
    order_divergence,
    precision_defined_share,
    prefill_refs,
    refs_carrying,
    run_record_lines,
    source_dates,
    spans_of_source,
    threshold_breaches,
    transcript,
    veto_mismatch,
)

pytestmark = pytest.mark.eval


# ---------------------------------------------------------------------------
# Границы, выведенные из конструкции генератора, а не назначенные
# ---------------------------------------------------------------------------

#: Год в днях — из формулировки самого требования ASK-02 («год назад»).
ONE_YEAR_DAYS: Final = 365

#: Собственный джиттер генератора вокруг года, СЛОЖЕННЫЙ по двум местам:
#: письмо-обещание кладётся на ``365 + U(-10, +10)`` дней назад, а его эхо —
#: на ``2..6`` дней позже письма (``seed/noise.py::anchor_messages``). То есть
#: самая свежая запись «годичной давности», которую генератор способен
#: породить, отстоит на ``365 - 10 - 6 = 349`` дней.
#:
#: **Это НЕ порог приёмки.** ``D-20`` оставляет пороги владельцу; здесь —
#: граница «письмо годичной давности против свежего», выведенная из
#: арифметики генератора. Замер на малом профиле: фактический разброс
#: 358–374 дня, то есть запас к границе — девять дней, а до «свежего письма»
#: (дни–месяцы) остаётся порядок величины.
ANCHOR_JITTER_DAYS: Final = 16

YEAR_AGO_FLOOR_DAYS: Final = ONE_YEAR_DAYS - ANCHOR_JITTER_DAYS


# ---------------------------------------------------------------------------
# Канарейки: метрика обязана уметь испортиться
# ---------------------------------------------------------------------------


def _case(
    *,
    case_id: str = "C-1",
    kind: str = "price_change",
    question: str = "Какая сейчас ставка специалиста в час?",
    normalized: Mapping[str, str] | None = None,
    sources: Sequence[tuple[str, str]] = (),
    distractors: Sequence[tuple[str, str]] = (),
    paraphrases: Sequence[tuple[str, str]] = (),
    unanswerable: bool = False,
    out_of_denominator: bool = False,
) -> AnchorCase:
    """Синтетический случай эталона для канареек. Формы — те же, что у манифеста.

    Умолчания здесь есть, а у самого :class:`AnchorCase` их нет, и различие
    названо той же причиной, что в плане ``02-24``: на уровне случая эвала
    забытое поле — это тихая смена класса записи, а у конструктора канарейки
    «этот случай обычный» — обычное умолчание пробы, которую пишут строкой.
    """
    from tests.eval.conftest import ExpectedFragment

    def fragment(quote: str, why: str) -> ExpectedFragment:
        return ExpectedFragment(
            source_kind="email",
            source_id=str(uuid.uuid4()),
            ord=0,
            span_id=str(uuid.uuid4()),
            quote=quote,
            why=why,
        )

    return AnchorCase(
        id=case_id,
        kind=kind,
        question=question,
        answer_text="",
        answer_normalized=dict(normalized or {}),
        expected_sources=tuple(fragment(quote, why) for quote, why in sources),
        distractors=tuple(fragment(quote, why) for quote, why in distractors),
        paraphrases=tuple(fragment(quote, why) for quote, why in paraphrases),
        tags=(),
        unanswerable=unanswerable,
        out_of_denominator=out_of_denominator,
        origin="manifest",
    )


def _observed(answer: str, window: Mapping[str, str], case: AnchorCase) -> Answered:
    """Придуманный ответ на придуманное окно — тем же счётом, что и настоящий.

    Окно строится ``sources_of``, то есть той же функцией, которой его строит
    API: карта «маркер → фрагмент» позиционная, и канарейка обязана мерить ту
    же карту, а не удобную.
    """
    from corecrm.app.ask.events import DoneEvent, TokenEvent, read_stream

    events = [
        sources_of(list(window)),
        TokenEvent(text=answer),
        DoneEvent(turn_ord=1, refused=False),
    ]
    return measure(read_stream(events), None, case=case, texts=window)


#: Одно окно на все канарейки: два фрагмента, из них второй — дистрактор с
#: объяснением. Тексты взяты формой у генератора (``anchor_messages``), но
#: числа другие: канарейка не имеет права зависеть от конкретного прогона сида.
CANARY_WINDOW: Final[dict[str, str]] = {
    "11111111-1111-5111-8111-111111111111": (
        "С этого месяца ставка специалиста составляет 4400 рублей в час."
    ),
    "22222222-2222-5222-8222-222222222222": ("Ставка специалиста составляет 1700 рублей в час."),
}
CANARY_EXPECTED: Final = "С этого месяца ставка специалиста составляет 4400 рублей в час."
CANARY_DISTRACTOR: Final = "Ставка специалиста составляет 1700 рублей в час."
CANARY_WHY: Final = "прежняя ставка — тот же факт, но устаревший"


def _canary_case() -> AnchorCase:
    return _case(
        normalized={"rate_rub_per_hour": "4400"},
        sources=((CANARY_EXPECTED, ""),),
        distractors=((CANARY_DISTRACTOR, CANARY_WHY),),
    )


def test_the_distractor_gate_actually_catches() -> None:
    """**Проба срывом.** Маркер на дистрактор роняет метрику и печатает ``why``.

    Обе половины утверждения обязательны. Первая: ответ, сославшийся на
    заведомо неверный фрагмент, признаётся ПРОВАЛОМ (``D-21``), а не получает
    штраф — штраф сделал бы ссылку на неправду вопросом баланса метрик. Вторая:
    ответ, сославшийся на правильный фрагмент, провалом НЕ признаётся, иначе
    «ловит дистрактор» было бы неотличимо от «роняет всё подряд».

    Поле ``why`` доезжает до сообщения об ошибке не ради красоты: без него
    провал придётся расследовать заново, а причина уже записана в манифесте.
    """
    case = _canary_case()

    bad = _observed("Ставка специалиста составляет 1700 рублей в час [2].", CANARY_WINDOW, case)
    assert bad.grounding.distractor_refs, "маркер на дистрактор не опознан"
    assert bad.grounding.failed, "ссылка на заведомо неверный фрагмент не признана провалом"
    assert CANARY_WHY in bad.distractor_reasons, (
        f"объяснение дистрактора не доехало до записи: {bad.distractor_reasons}"
    )

    good = _observed("Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, case)
    assert not good.grounding.distractor_refs, "правильная ссылка засчитана дистрактором"
    assert not good.grounding.failed, "правильный ответ признан провалом"
    assert good.cited_expected, "ожидаемый фрагмент процитирован, а метрика этого не увидела"


def test_a_citation_of_a_paraphrase_is_not_a_failure() -> None:
    """**Проба срывом с другой стороны (план 02-24).** Парафраза — не дистрактор.

    То же окно и тот же счёт, что и у соседней пробы, но второй фрагмент
    объявлен ПАРАФРАЗОЙ. Ссылка на него обязана пройти: тот же факт другими
    словами ведёт человека на верный источник, и провалом (``D-21``) это не
    является. До плана 02-24 различать эти два случая было нечем — эхо
    обещания лежало в дистракторах, и ``test_distractor_citation_fails``
    ронял прогон за верную ссылку, пока ``test_one_year_ago`` её же засчитывал.

    Узел не вакуумен: соседний ``test_the_distractor_gate_actually_catches``
    показывает, что на ТОЙ ЖЕ цитате в классе ``distractors`` счёт краснеет.
    То есть различие производит класс, а не текст.
    """
    case = _case(
        normalized={"rate_rub_per_hour": "4400"},
        sources=((CANARY_EXPECTED, ""),),
        paraphrases=(
            (CANARY_DISTRACTOR, "тот же факт другими словами — совпадений по словам меньше"),
        ),
    )
    echoed = _observed("Ставка специалиста составляет 1700 рублей в час [2].", CANARY_WINDOW, case)

    assert not echoed.grounding.distractor_refs, "ссылка на парафразу опознана дистрактором"
    assert not echoed.grounding.failed, "ссылка на парафразу объявлена провалом прогона"
    assert echoed.distractor_reasons == (), (
        f"у парафразы нашлось объяснение дистрактора: {echoed.distractor_reasons}"
    )


def test_the_correctness_check_can_go_bad() -> None:
    """**Проба срывом для второго слоя (``D-21``).** Правильность отделена от ссылки.

    Это главный вывод, переданный планом 02-14 поимённо: citation coverage
    **1.0000** была достигнута ПРИ фактически неверном ответе. Якорь
    ``A-PROMISE-12M-0002`` сослался на настоящий фрагмент ``[3]`` и добавил, что
    сроки не фиксировались, — прямо противореча фрагменту ``[1]`` того же окна.
    Порог, поставленный на одно покрытие, сертифицировал бы такой ответ.

    Здесь проверяется, что харнесс это РАЗЛИЧАЕТ: у обоих ответов покрытие
    единица, а правильность разная.
    """
    case = _canary_case()

    wrong = _observed("Ставка специалиста составляет 1700 рублей в час [1].", CANARY_WINDOW, case)
    right = _observed("Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, case)

    assert wrong.grounding.citation_coverage == 1.0, "у неверного ответа покрытие не единица"
    assert right.grounding.citation_coverage == 1.0, "у верного ответа покрытие не единица"
    assert wrong.correct is False, "неверный ответ признан верным — сверка вакуумна"
    assert right.correct is True, "верный ответ признан неверным — сверка ломает измерение"


def test_prose_without_a_marker_lowers_the_coverage() -> None:
    """Харнесс чувствителен к неподтверждённому утверждению, а не только к его отсутствию.

    Без этого узла «покрытие 1.0» было бы неотличимо от «нарезка склеила весь
    ответ в одно подтверждённое утверждение» — ровно тот дефект, который 02-14
    нашёл и починил вторым разрезом по границам предложений.
    """
    case = _canary_case()
    mixed = _observed(
        "Мы обсуждали это на встрече. Ставка составляет 4400 рублей в час [1].",
        CANARY_WINDOW,
        case,
    )
    assert mixed.grounding.statements == 2, mixed.grounding.statements
    assert mixed.grounding.unsupported == 1, mixed.grounding.unsupported
    assert mixed.grounding.citation_coverage == 0.5, mixed.grounding.citation_coverage


def test_an_invented_marker_is_a_failure_not_a_coverage_bonus() -> None:
    """Выдуманный номер повышал бы покрытие, если бы не считался провалом.

    В интерфейсе ``[9]`` при пяти поданных фрагментах неотличим от рабочей
    ссылки: человек кликает и не попадает никуда. Наивный счёт при этом
    засчитал бы предложение подтверждённым.
    """
    case = _canary_case()
    invented = _observed("Ставка составляет 4400 рублей в час [9].", CANARY_WINDOW, case)

    assert invented.grounding.invented_markers == frozenset({9}), (
        invented.grounding.invented_markers
    )
    assert invented.grounding.failed, "выдуманный номер не признан провалом"
    assert invented.grounding.citation_coverage == 1.0, (
        "покрытие у выдуманного номера единица — и это ровно причина, по которой "
        "оно НЕ может быть единственным блокирующим порогом"
    )


def test_a_refusal_is_not_a_format_break() -> None:
    """Отказ — это ОТВЕТ (``ASK-05``), а не срыв формата (``D-22``).

    Без отдельной ветки система штрафовалась бы ровно за то поведение, которого
    ``ASK-05`` от неё требует, и доля срывов формата росла бы вместе с
    качеством отказа.
    """
    case = _case(unanswerable=True, question="Какой у этого клиента годовой оборот?")
    refusal = _observed(REFUSAL_SENTENCE, CANARY_WINDOW, case)

    assert refusal.grounding.refused, "объявленная фраза отказа не опознана"
    assert not refusal.grounding.format_break, "отказ засчитан срывом формата"
    assert refusal.refused, "запись прогона не считает это отказом"
    assert not refusal.false_refusal, "отказ на НЕотвечаемом якоре засчитан ложным"


def test_the_citation_precision_can_go_bad() -> None:
    """**Проба срывом.** Ответ, цитирующий чужой фрагмент, роняет ТОЧНОСТЬ.

    Главное здесь — вторая пара утверждений. У обоих ответов покрытие единица:
    форма безупречна, маркер стоит, предложение подтверждено. Различает их
    только адресат ссылки — и до этого плана его не мерила ни одна метрика под
    своим именем. Замер первого прогона (``02-EVAL-REPORT``): покрытие 1.0000 на
    всех двенадцати ответах при НУЛЕ процитированных ожидаемых фрагментов.

    Считает точность продуктовый парсер (``markers.score_answer``), а множество
    подтверждающих фрагментов собирает харнесс из манифеста — своя копия счёта в
    узле мерила бы вторую реализацию.
    """
    case = _canary_case()

    right = _observed("Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, case)
    wrong = _observed("Ставка специалиста составляет 1700 рублей в час [2].", CANARY_WINDOW, case)

    assert right.grounding.citation_precision == 1.0, "верная ссылка не дала точности"
    assert wrong.grounding.citation_precision == 0.0, (
        "ссылка на чужой фрагмент не уронила точность — метрика не умеет испортиться, "
        "а такие метрики эта фаза уже измеряла"
    )
    assert right.grounding.citation_coverage == 1.0
    assert wrong.grounding.citation_coverage == 1.0, (
        "у обоих ответов покрытие единица — и это ровно то, чего покрытие не ловит"
    )


def test_the_harness_counts_a_paraphrase_as_a_supporting_citation() -> None:
    """Множество подтверждающих собирает харнесс: ожидаемые ПЛЮС парафразы.

    Тот же фрагмент, та же цитата и то же окно, что у соседней пробы; отличается
    только КЛАСС, объявленный якорем. Ссылка на парафразу точность не роняет —
    иначе прогон краснел бы за ответ, ведущий человека на верный источник
    (``02-24``).

    Вторая половина узла — про «не определено»: у случая, не объявившего ни
    одного ожидаемого источника (``ASK-05``), точность не считается вовсе.
    """
    echoed = _observed(
        "Ставка специалиста составляет 1700 рублей в час [2].",
        CANARY_WINDOW,
        _case(
            normalized={"rate_rub_per_hour": "4400"},
            sources=((CANARY_EXPECTED, ""),),
            paraphrases=((CANARY_DISTRACTOR, "тот же факт другими словами"),),
        ),
    )
    assert echoed.grounding.citation_precision == 1.0, (
        "ссылка на парафразу засчитана промахом — точность спорит с разметкой 02-24"
    )

    nothing_declared = _observed(
        "Ставка специалиста составляет 1700 рублей в час [2].",
        CANARY_WINDOW,
        _case(unanswerable=True, question="Какой у этого клиента годовой оборот?"),
    )
    assert nothing_declared.grounding.citation_precision is None, (
        "точность посчитана там, где подтверждающих фрагментов не объявлено вовсе"
    )


def test_the_distributions_print_the_precision_next_to_the_coverage() -> None:
    """Точность печатается рядом с покрытием — и говорит, ПО СКОЛЬКИМ случаям.

    Распределение только по определённым значениям без числа случаев выглядело
    бы одинаково при двенадцати наблюдениях и при одном. Владельцу, ставящему
    порог (``D-20``), нужна вторая половина не меньше первой.
    """
    case = _canary_case()
    cited = _observed("Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, case)
    silent = _observed("Ставка специалиста выросла с прошлого месяца.", CANARY_WINDOW, case)

    text = distributions([cited, silent])

    assert "Citation PRECISION" in text, f"точность не напечатана вовсе:\n{text}"
    assert "определена по 1 из 2" in text, (
        f"не напечатано, по скольким случаям точность определена:\n{text}"
    )


# ---------------------------------------------------------------------------
# Гейт порогов приёмки (план 02-29, решение владельца 2026-08-16)
# ---------------------------------------------------------------------------


def _correct_and_addressed() -> Answered:
    """Ответ, какой прогон видел двенадцать раз: верный, со ссылкой на ожидаемый."""
    return _observed(
        "Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, _canary_case()
    )


def _misaddressed() -> Answered:
    """Форма безупречна, адресат чужой: покрытие 1.0, ТОЧНОСТЬ 0.0."""
    return _observed(
        "Ставка специалиста составляет 1700 рублей в час [2].", CANARY_WINDOW, _canary_case()
    )


def _unsupported_prose() -> Answered:
    """Утверждение без маркера: доля неподтверждённых 0.5 на этой записи."""
    return _observed(
        "Мы обсуждали это на встрече. Ставка составляет 4400 рублей в час [1].",
        CANARY_WINDOW,
        _canary_case(),
    )


def test_the_threshold_gate_reddens_on_a_run_that_misses_twice(tmp_path: Path) -> None:
    """**Проба срывом.** Два промаха адресации из двенадцати роняют гейт.

    Гейт, который никогда не краснел, не отличается от отсутствующего — это
    правило фазы, а не пожелание, и здесь оно исполняется на ПОДМЕНЁННОМ наборе
    записей: тот же счёт, те же метрики, другие ответы.

    Набор ровно двенадцать, потому что двенадцать отвечаемых случаев даёт
    профиль ``small``, и шаг гейта физически равен ``1/12`` — владелец назвал
    это происхождением своих чисел.
    """
    run = [_correct_and_addressed() for _ in range(10)] + [_misaddressed() for _ in range(2)]

    breaches = threshold_breaches(run)

    assert breaches, "прогон с точностью 10/12 гейт не уронил — гейт вакуумен"
    assert any("precision" in line.lower() for line in breaches), (
        f"гейт покраснел не по точности, а по чему-то другому: {breaches}"
    )
    with pytest.raises(AssertionError, match="ПОРОГ"):
        enforce_thresholds(run, record_to=tmp_path / "eval-run.txt")


def test_the_threshold_gate_tolerates_exactly_one_miss_in_twelve(tmp_path: Path) -> None:
    """Один промах из двенадцати гейт НЕ роняет — это выбранная владельцем терпимость.

    Без этой половины «краснеет на плохом» было бы неотличимо от «краснеет на
    всём». Здесь же проверяется, что число владельца читается в той точности, в
    какой он его назвал: ``11/12 = 0.916666…``, а порог записан как ``0.9167``,
    то есть ЕГО ЖЕ округлением до четырёх знаков — той самой точности, в которой
    отчёт печатает распределения. Сравнение сырого среднего с округлённым
    порогом отвергало бы ровно тот случай, который порог обязан принимать.
    """
    run = [_correct_and_addressed() for _ in range(11)] + [_misaddressed()]

    assert threshold_breaches(run) == [], (
        "один промах из двенадцати уронил гейт — порог отвергает собственное основание"
    )
    enforce_thresholds(run, record_to=tmp_path / "eval-run.txt")


def test_the_threshold_gate_reddens_when_the_answers_stop_carrying_markers() -> None:
    """Доля неподтверждённых утверждений — первое блокирующее число ``D-20``.

    Порог ``0.0400`` строже, чем дополнение порога покрытия (``1 - 0.9167 =
    0.0833``), поэтому на паре «покрытие / неподтверждённые» связывающим
    оказывается именно он. Это записано, а не обойдено: порог, который не может
    покраснеть первым, обязан быть назван таким, иначе следующий читатель примет
    его за действующий.
    """
    run = [_correct_and_addressed() for _ in range(10)] + [_unsupported_prose() for _ in range(2)]

    breaches = threshold_breaches(run)

    assert breaches, "прогон с неподтверждёнными утверждениями гейт не уронил"
    assert any("неподтверждённых" in line.lower() for line in breaches), (
        f"гейт покраснел не по доле неподтверждённых: {breaches}"
    )


def test_the_threshold_gate_is_not_green_when_the_correctness_check_falls_away() -> None:
    """Три числа имеют смысл только вместе со сверкой ``answer_normalized`` (``D-21``).

    Измерено планом ``02-14`` и подтверждено первым прогоном на всех двенадцати
    ответах: покрытие 1.0000 достижимо ПРИ фактически неверном ответе. Если
    сверка правильности выпадет, три порога начнут измерять ФОРМУ ответа, а не
    его истинность, — и все три при этом будут зелёными.

    Это не четвёртый порог: правильность блокирующим числом владелец не
    объявлял. Это защита трёх объявленных от вырождения.
    """
    blind = _case(sources=((CANARY_EXPECTED, ""),))  # answer_normalized пуст ⇒ correct is None
    run = [
        _observed("Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, blind)
        for _ in range(12)
    ]

    assert all(row.correct is None for row in run), "набор пробы построен неверно"

    breaches = threshold_breaches(run)

    assert breaches, "прогон без единой сверки правильности признан зелёным"
    assert any("answer_normalized" in line for line in breaches), (
        f"гейт не назвал причиной исчезнувшую сверку правильности: {breaches}"
    )


def test_the_threshold_gate_is_not_green_on_an_empty_run() -> None:
    """Пустой прогон гейт не проходит: порог на пустом наборе зелен по построению.

    Тот же класс, что и защита от вакуумности у сверки чисел: узел, не нашедший
    ни одного наблюдения, обязан краснеть, а не радоваться пустому списку.
    """
    breaches = threshold_breaches([])

    assert breaches, "пустой прогон признан удовлетворяющим порогам"


def _mute(index: int) -> Answered:
    """Сказанный, но НЕМОЙ ответ: модель ничего не сказала и отказом это не назвала.

    Ровно то состояние, которое верификатор 2026-08-16 воспроизвёл на живом
    прогоне: ``outcome.refused`` ложно, ``""`` не равно ``REFUSAL_SENTENCE``,
    утверждений ноль. Случай отвечаемый и в знаменателе — иначе проба
    доказывала бы, что гейт не наказывает отказ, а не то, что он ловит немоту.
    """
    return _observed(
        "",
        CANARY_WINDOW,
        _case(
            case_id=f"C-MUTE-{index:02d}",
            normalized={"rate_rub_per_hour": "4400"},
            sources=((CANARY_EXPECTED, ""),),
        ),
    )


def test_the_threshold_gate_can_go_bad_on_a_mute_run(tmp_path: Path) -> None:
    """**Проба срывом.** Прогон из одиннадцати немых ответов гейт не принимает.

    Воспроизведение разрыва C дефекта 1 (``02-VERIFICATION`` § Критерий 3):
    ``threshold_breaches`` защищалась только от ``if not spoken``, а ПУСТОЙ
    ответ сказанным СЧИТАЕТСЯ. Дальше по построению
    (``corecrm/app/ask/markers.py``) ``statements == 0`` даёт
    ``unsupported_share`` 0.0 и ``citation_coverage`` 1.0, а
    ``citation_precision`` возвращает ``None`` и выпадает из выборки. Верификатор
    собрал прогон «11 пустых + 1 верный + 1 отказ» продуктовыми функциями и
    получил ``[]`` — прогон был принят.

    **Вторая половина обязательна и делает пробу невакуумной.** Тот же набор
    БЕЗ немых (12 верных + 1 отказ) обязан дать пустой список: иначе узел был бы
    зелёным от чего угодно, включая сломанный гейт, который краснеет всегда.

    Отказ на неотвечаемом якоре присутствует в ОБОИХ наборах намеренно: если бы
    новое условие его наказывало, зелёной не осталась бы и вторая половина, и
    ``ASK-05`` уронил бы гейт за требуемое от него поведение.
    """
    refusal = _refused(
        _case(
            case_id="C-UNANSWERABLE",
            unanswerable=True,
            question="Какой у этого клиента годовой оборот?",
        )
    )
    mute = [_mute(number) for number in range(1, 12)]

    # Набор пробы построен верно, и проверяется это ТЕМ ЖЕ объявленным условием:
    # второй его записи здесь не появляется — иначе выключенным окажется то, про
    # которое забыли.
    assert all(not row.refused for row in mute), "немой ответ засчитан отказом"
    assert mute_answers([*mute, refusal]) == mute, (
        "условие применимости не отобрало ровно немые сказанные ответы: отказ на "
        "неотвечаемом якоре в немые не попадает, а каждый пустой ответ — попадает"
    )

    vacuous = [*mute, _correct_and_addressed(), refusal]
    breaches = threshold_breaches(vacuous)

    assert breaches, "прогон из одиннадцати немых ответов гейт принял — воспроизведён разрыв C"
    assert "11" in breaches[0], (
        f"первая строка гейта не называет число немых ответов: {breaches[0]!r}"
    )
    assert "C-MUTE-01" in breaches[0], (
        f"первая строка гейта не называет виновные случаи поимённо: {breaches[0]!r}"
    )
    with pytest.raises(AssertionError, match="ПОРОГ"):
        enforce_thresholds(vacuous, record_to=tmp_path / "eval-run.txt")

    spoken_run = [_correct_and_addressed() for _ in range(12)] + [refusal]

    assert threshold_breaches(spoken_run) == [], (
        "прогон без единого немого ответа гейт уронил — условие краснеет от чего "
        "угодно, а такое условие неотличимо от сломанного гейта"
    )


def _uncited() -> Answered:
    """Ответ СКАЗАН, утверждение в нём ЕСТЬ, ссылок НЕТ.

    Ровно тот класс, который :func:`~tests.eval.conftest.mute_answers` НЕ ловит:
    там условие ``statements == 0``, а здесь утверждение есть. Точность на таком
    ответе не определена (``None``) и молча выпадает из выборки фильтром
    ``is not None``.
    """
    return _observed("Ставка специалиста выросла с прошлого месяца.", CANARY_WINDOW, _canary_case())


def test_the_gate_can_go_bad_on_a_self_selected_precision_sample() -> None:
    """**Проба срывом.** Выпадение наблюдений из выборки точности роняет прогон.

    Разрыв C, второе условие применимости. До плана ``02-35`` список
    ``precisions`` в :func:`~tests.eval.conftest.threshold_breaches` собирался
    фильтром ``is not None`` и был САМООТБИРАЮЩЕЙСЯ выборкой неограниченного
    размера: ответ без единой ссылки выпадал из неё молча, а среднее по остатку
    печаталось так, будто измерено по всему прогону.

    **Набор ровно тридцать, и это не круглое число, а арифметика.** Одна
    невнесённая в выборку запись из ТРИДЦАТИ даёт долю неподтверждённых
    ``1/30 = 0.0333`` (≤ ``0.0400``) и покрытие ``29/30 = 0.9667``
    (≥ ``0.9167``) — то есть три действующих порога остаются ВЫПОЛНЕННЫМИ, и
    сорвать прогон может только четвёртое число. На наборе из двенадцати та же
    запись дала бы ``1/12 = 0.0833`` неподтверждённых, гейт покраснел бы и без
    четвёртого числа, а проба оказалась бы вакуумной: она краснела бы от
    соседнего порога, а не от своего.

    **Обе половины несущие**, как требует форма пробы фазы: набор с выпадением
    роняет гейт, полный — не роняет. Плюс две проверки самого набора: утверждение
    в записи есть (иначе её поймала бы ``mute_answers`` плана ``02-32``, и
    проверялось бы чужое условие), а точность на ней действительно не определена
    (иначе набор не воспроизводит дефект вовсе).

    Узел исполним БЕЗ контура: фикстуру ``run`` он не принимает, записи собраны
    продуктовыми функциями (``_observed`` → ``measure``) на придуманном окне.
    """
    uncited = _uncited()

    assert uncited.grounding.statements > 0, (
        "запись пробы не содержит утверждений — её поймает mute_answers (02-32), и узел "
        "будет проверять ЧУЖОЕ условие применимости, а своё оставит непокрытым"
    )
    assert uncited.grounding.citation_precision is None, (
        f"точность на записи пробы определена ({uncited.grounding.citation_precision}) — "
        "набор не воспроизводит выпадение наблюдения из выборки"
    )

    self_selected = [_correct_and_addressed() for _ in range(29)] + [uncited]

    assert not mute_answers(self_selected), (
        "набор пробы поймала mute_answers: проверялось бы условие плана 02-32, а не доля "
        "определённых точностей"
    )

    breaches = threshold_breaches(self_selected)

    assert len(breaches) == 1, (
        "прогон с ОДНИМ выпавшим наблюдением из тридцати обязан дать ровно одно "
        f"несоответствие — по четвёртому числу и ни по какому другому. Получено "
        f"{len(breaches)}: {breaches}"
    )
    (breach,) = breaches
    assert "29 из 30" in breach, (
        f"текст несоответствия не называет N и M — «определена по N из M» так и осталось "
        f"печатью человеку, а не числом, которое читает гейт:\n{breach}"
    )
    assert "0.9667" in breach and "1.0000" in breach, (
        f"текст несоответствия не называет долю и порог, с которым она сравнена:\n{breach}"
    )

    full = [_correct_and_addressed() for _ in range(30)]

    assert threshold_breaches(full) == [], (
        "прогон, в котором точность определена по КАЖДОМУ ответу, гейт уронил — условие "
        "краснеет от чего угодно, а такое условие неотличимо от сломанного гейта"
    )

    # W18-I06, снят планом 02-40: обещание «один такой ответ роняет прогон
    # целиком» было УСЛОВНЫМ по размеру набора. Проверяется арифметикой, а не
    # набором из 20001 записи: тот стоил бы 20001 вызова score_answer, а
    # предмет утверждения — правило сравнения, не сбор наблюдений.
    assert round(20000 / 20001, THRESHOLD_DIGITS) == PRECISION_DEFINED_SHARE_MIN, (
        "прежнее правило (округление доли по THRESHOLD_DIGITS) на N = 20001 давало "
        "ровно порог — значит оно ПРЯТАЛО ответ без единой ссылки, и правка не "
        "косметическая"
    )
    assert precision_defined_share(20000, 20001) < PRECISION_DEFINED_SHARE_MIN, (
        "доля определённых точностей округляется — один ответ без единой ссылки на "
        "большом наборе порога не срывает, и обещание PRECISION_DEFINED_SHARE_MIN "
        "становится условным по размеру прогона (W18-I06)"
    )
    assert precision_defined_share(30, 30) == PRECISION_DEFINED_SHARE_MIN, (
        "доля по набору без единого выпавшего наблюдения не равна порогу — правка "
        "сдвинула бы знак на зелёных наборах, чего она делать не должна"
    )


def _false_refusal(index: int) -> Answered:
    """ЛОЖНЫЙ отказ: система отказала на ОТВЕЧАЕМОМ якоре, случай в знаменателе.

    Оба поля названы явно, хотя умолчания ``_case`` те же: класс записи здесь и
    есть предмет пробы, и «обычный случай по умолчанию» читался бы как забытое
    поле. ``case_id`` уникален, потому что строка несоответствия перечисляет
    виновных поимённо — без уникальности перечень проверять нечем.
    """
    return _refused(
        _case(
            case_id=f"C-FALSE-REFUSAL-{index:02d}",
            unanswerable=False,
            out_of_denominator=False,
        )
    )


def _unanswerable_refusal(index: int) -> Answered:
    """Отказ на НЕОТВЕЧАЕМОМ якоре — то, что ``ASK-05`` от продукта ТРЕБУЕТ."""
    return _refused(
        _case(
            case_id=f"C-UNANSWERABLE-{index:02d}",
            unanswerable=True,
            question="Какой у этого клиента годовой оборот?",
        )
    )


def test_the_gate_can_go_bad_when_most_of_the_answerable_anchors_refused(
    tmp_path: Path,
) -> None:
    """**Проба срывом.** Прогон, где две трети вопросов кончились «не знаю», не принят.

    Воспроизведение разрыва C ТРЕТЬЕЙ верификации (2026-08-19). Верификатор
    собрал прогон продуктовыми функциями — **16 случаев, 12 отвечаемых, 4
    сказанных, 8 ЛОЖНЫХ отказов** — и получил ``threshold_breaches(...) -> []``:
    все четыре узла полосы, читающие фикстуру ``run``, оказались зелёными, а
    ``enforce_thresholds`` НАПЕЧАТАЛА «прогон в пределах чисел владельца».
    Механика: ``spoken`` — самоотбирающаяся выборка неограниченного размера,
    ``if not spoken`` краснеет только при НУЛЕ, ``mute_answers`` отказ не ловит
    по построению, а ``PRECISION_DEFINED_SHARE_MIN`` нормирует долю ВНУТРИ уже
    отобранного остатка. Число, различающее такой прогон, при этом уже
    печаталось человеку (:func:`~tests.eval.conftest.distributions`, «Доля
    ЛОЖНЫХ отказов») — гейт его не читал.

    Граница — ``D-80``, подпись владельца 2026-08-19: краснеет, когда сказанных
    МЕНЬШЕ ПОЛОВИНЫ отвечаемых. Пятого настраиваемого числа не вводится, поэтому
    граница целочисленна, а **оба её края предъявлены здесь**: ровно половина
    прогон НЕ роняет, на одну меньше — роняет. Без пары краёв «граница» была бы
    совпадением, а её сдвиг — незаметным.

    **Четыре набора, и каждый закрывает свой способ получить зелёный узел ни о
    чём:** набор верификатора роняет гейт; полный набор (12 сказанных) не
    роняет — иначе узел был бы зелен от гейта, который краснеет всегда; ровно
    половина не роняет; на одну меньше половины роняет.

    Узел исполним БЕЗ контура и без базы: фикстуру ``run`` он не принимает,
    записи собраны продуктовыми функциями (``_observed``/``_refused`` →
    ``measure``) на придуманном окне.
    """
    correct = [_correct_and_addressed() for _ in range(4)]
    false_refusals = [_false_refusal(number) for number in range(1, 9)]
    unanswerable = [_unanswerable_refusal(number) for number in range(1, 5)]

    # Набор построен верно, и проверяется это признаком, который читает сам гейт.
    # Без первой проверки набор мог бы не воспроизводить дефект вовсе; без второй
    # узел краснел бы от ЧУЖОГО условия применимости (плана 02-32), и его зелень
    # ничего не говорила бы про D-80.
    assert all(row.false_refusal for row in false_refusals), (
        "запись пробы не признана ЛОЖНЫМ отказом — набор не воспроизводит замер "
        "верификации, и узел проверял бы что-то другое"
    )
    assert not mute_answers([*correct, *false_refusals, *unanswerable]), (
        "набор пробы поймала mute_answers: у отказа нет утверждений, и в немые он "
        "попадать не должен — иначе проверялось бы условие плана 02-32"
    )

    refused_run = [*correct, *false_refusals, *unanswerable]
    breaches = threshold_breaches(refused_run)

    assert breaches, (
        "прогон, где 8 из 12 отвечаемых якорей закончились ОТКАЗОМ, гейт принял — "
        "воспроизведён разрыв C третьей верификации"
    )
    # ОБА знаменателя обязательны. Одного «4 из 12» хватило бы и формулировке «4
    # из 12 отвечаемых якорей закончились ОТКАЗОМ», которая на этом наборе ЛОЖНА:
    # отказали 8, ответили 4. Предмет волны ровно в том, что печать обязана
    # следовать из наблюдения.
    assert "4 из 12" in breaches[0], (
        f"строка гейта не называет знаменатель сказанных ответов: {breaches[0]!r}"
    )
    assert "8 из 12" in breaches[0], (
        f"строка гейта не называет число ЛОЖНЫХ отказов и их знаменатель: {breaches[0]!r}"
    )
    assert "C-FALSE-REFUSAL-01" in breaches[0], (
        f"строка гейта не называет виновные случаи поимённо: {breaches[0]!r}"
    )
    with pytest.raises(AssertionError, match="ПОРОГ"):
        enforce_thresholds(refused_run, record_to=tmp_path / "eval-run.txt")

    spoken_run = [_correct_and_addressed() for _ in range(12)] + unanswerable

    assert threshold_breaches(spoken_run) == [], (
        "прогон без единого ложного отказа гейт уронил — условие краснеет от чего "
        "угодно, а такое условие неотличимо от сломанного гейта. Отказ на "
        "НЕОТВЕЧАЕМОМ якоре им не наказывается: ASK-05 требует именно его"
    )

    exactly_half = [_correct_and_addressed() for _ in range(6)] + [
        _false_refusal(number) for number in range(1, 7)
    ]

    assert threshold_breaches(exactly_half) == [], (
        "ровно половина сказанных уронила прогон — «меньше половины» читается "
        "буквально, и это подпись владельца (D-80), а не запас"
    )

    one_short = [_correct_and_addressed() for _ in range(5)] + [
        _false_refusal(number) for number in range(1, 8)
    ]

    assert threshold_breaches(one_short), (
        "на одну сказанную меньше половины гейт остался зелен — тогда граница не "
        "граница, а совпадение, и сдвинуть её можно незаметно"
    )


def test_the_gate_leaves_the_fourth_number_on_disk(tmp_path: Path) -> None:
    """**Проба записи.** Четвёртая величина критерия 3 доживает до диска — при ЛЮБОМ
    вердикте.

    Что было измерено третьей верификацией (2026-08-19, «способ третий»): доля
    ЛОЖНЫХ отказов печаталась ФИКСТУРОЙ ``run`` через
    :func:`~tests.eval.conftest.distributions`, pytest захватывал stdout ЗЕЛЁНОГО
    узла, и на объявленной форме входа (``sh bin/corecrm-eval`` без ``-s``) её не
    видел ни человек, ни файл: в файл она не писалась нигде. То есть величина
    существовала ровно до конца процесса.

    **Три половины, и каждая закрывает свой способ остаться зелёным ни о чём.**
    Первая: на ЗЕЛЁНОМ наборе запись создана и несёт ``GATE=accepted`` вместе с
    ``FALSE_REFUSALS=0/12`` — величина доживает до диска и тогда, когда никто не
    падал. Вторая: на КРАСНОМ наборе гейт поднимает ``AssertionError``, а файл
    ВСЁ РАВНО создан и несёт ``GATE=breached``, оба знаменателя и текст
    несоответствия — спор «отчёт против дерева» решается записью, а записи,
    которой у падения нет, не существует. Третья: вырожденный вход не поднимает
    исключение и печатает ``n/a`` там, где средних нет — узел, падающий на пустом
    наборе, спрятал бы дефект под трассировкой.

    Запись пишется в ``tmp_path``, а не в :data:`~tests.eval.conftest.EVAL_RUN_RECORD`:
    боевой путь живёт РОВНО в одном месте дерева — в узле гейта приёмки, — иначе
    канарейка, прогнанная без контура, оставила бы след «гейт исполнялся» на
    прогоне, где исполнялась только она.
    """
    green = [_correct_and_addressed() for _ in range(12)]
    accepted = tmp_path / "accepted.txt"

    enforce_thresholds(green, record_to=accepted)

    assert accepted.is_file(), (
        "гейт не оставил записи прогона на ЗЕЛЁНОМ наборе — величина снова живёт "
        "только до конца процесса"
    )
    green_text = accepted.read_text(encoding="utf-8")
    assert "GATE=accepted" in green_text, green_text
    assert "FALSE_REFUSALS=0/12" in green_text, (
        f"в записи зелёного прогона нет четвёртой величины с ОБОИМИ знаменателями:\n{green_text}"
    )
    assert "SPOKEN=12/12" in green_text, green_text

    red = (
        [_correct_and_addressed() for _ in range(4)]
        + [_false_refusal(number) for number in range(1, 9)]
        + [_unanswerable_refusal(number) for number in range(1, 5)]
    )
    breached = tmp_path / "breached.txt"

    with pytest.raises(AssertionError, match="ПОРОГ"):
        enforce_thresholds(red, record_to=breached)

    assert breached.is_file(), (
        "у КРАСНОГО прогона записи нет — тогда существование записи означает не "
        "«гейт исполнялся», а «гейт исполнялся и был доволен»"
    )
    red_text = breached.read_text(encoding="utf-8")
    assert "GATE=breached" in red_text, red_text
    assert "FALSE_REFUSALS=8/12" in red_text, red_text
    assert "SPOKEN=4/12" in red_text, red_text
    assert "C-FALSE-REFUSAL-01" in red_text, (
        f"запись красного прогона не несёт текста несоответствия — разбор пришлось бы "
        f"начинать с повторения прогона:\n{red_text}"
    )

    vacuous = run_record_lines([], [])

    assert any(line == "UNSUPPORTED=n/a" for line in vacuous), (
        f"на вырожденном входе средние напечатаны числом — «ноль» и «считать не по "
        f"чему» разные факты:\n{vacuous}"
    )
    assert "PRECISION_DEFINED=n/a" in vacuous, vacuous
    assert "SPOKEN=0/0" in vacuous, vacuous


#: Исходник конфтеста полосы — ЧИТАЕМЫЙ ФАЙЛ, а не импортированный модуль.
#:
#: Предмет третьей половины узла ниже есть ТЕКСТ, а не поведение: перепечатанный
#: литерал, СОГЛАСНЫЙ с константой сегодня, ведёт себя неотличимо от подстановки
#: имени, и поведением его не поймать вовсе. Тем же способом и по той же причине
#: ``tests/unit/test_prompt.py`` читает ``Path(prompt_module.__file__)``.
EVAL_CONFTEST: Final = Path(__file__).parent / "conftest.py"


def test_the_run_record_carries_the_prompt_version(tmp_path: Path) -> None:
    """**Проба записи.** Запись прогона несёт версию промпта — и несёт её ИМПОРТОМ.

    ``D-53`` требует, чтобы версия системного промпта ехала в ДВА адреса: в ответ
    ``GET /api/system/version`` и в отчёт эвала. Первая половина поставлена
    (``api/system.py`` присваивает импортированное имя, сверяет
    ``tests/integration/test_system_version.py``), вторая отсутствовала целиком:
    ``PROMPT_VERSION`` не встречался в ``backend/tests/eval`` ни разу. Отчёт,
    подписанный числами и не подписанный версией, делает падение grounding между
    двумя прогонами неотличимым от правки формулировки — это угроза
    ``T-02-17-03``, и она держала гейт безопасности фазы 2 закрытым.

    **Три половины, и каждая закрывает свой способ остаться зелёным ни о чём.**
    Первая: вырожденный вход — величина, появляющаяся только на непустом наборе,
    теряется ровно на том прогоне, где отчёт нужен больше всего. Вторая: ОБА
    вердикта на диске — версия, исчезающая из записи СОРВАННОГО прогона,
    бесполезна там, где запись и нужна, то есть в разборе падения. Третья: ТЕКСТ
    конфтеста — значение не набрано в нём ни разу, а ключ собран ПОДСТАНОВКОЙ
    имени.

    **Зачем третья, если есть первые две.** Литерал вида ``PROMPT_VERSION=<та же
    строка>``, набранный в записи руками, сегодня равен константе — и первые две
    половины остаются ЗЕЛЁНЫМИ. Завтра версия сменится в одном месте из двух, и
    отчёт назовёт версию, которой в prefill не было. Это T-02-17-03 целиком, и
    ловится он только чтением текста: канон проекта ловит этот класс тем же
    способом (``test_harness.py::TTFT_BUDGET_RETYPED``,
    ``test_prompt.py::test_the_version_is_a_literal_declared_exactly_once``).

    **Ловушка, которую надо назвать вслух: подмена самой КОНСТАНТЫ в
    ``app/ask/prompt.py`` этот узел НЕ уронит и уронить не может.** Обе стороны
    сравнения читают одно имя и едут вместе. Поэтому «доказан срывом» здесь
    означает подмену на стороне ОТЧЁТА
    (:func:`~tests.eval.conftest.run_record_lines`), а не на стороне константы;
    узел, чью красноту предъявляли бы правкой ``prompt.py``, был бы предъявлен
    неверно.

    Запись пишется в ``tmp_path``, а не в
    :data:`~tests.eval.conftest.EVAL_RUN_RECORD`, по той же причине, что у соседа
    сверху: боевой путь живёт РОВНО в одном месте дерева — в узле гейта
    приёмки, — и канарейка, написавшая в него, подделала бы свидетельство «гейт
    приёмки исполнялся» на прогоне, где исполнялась только она.
    """
    expected = f"PROMPT_VERSION={PROMPT_VERSION}"

    vacuous = run_record_lines([], [])

    assert expected in vacuous, (
        f"на вырожденном входе записи нечем подписаться: ключа {expected} среди "
        f"строк нет. Величина, появляющаяся только на непустом наборе, теряется "
        f"ровно на том прогоне, где отчёт нужен больше всего:\n{vacuous}"
    )

    green = [_correct_and_addressed() for _ in range(12)]
    accepted = tmp_path / "accepted.txt"

    enforce_thresholds(green, record_to=accepted)

    green_text = accepted.read_text(encoding="utf-8")
    assert expected in green_text, (
        f"в записи ПРИНЯТОГО прогона нет версии промпта ({expected}): числа "
        f"названы, а чьим промптом они получены — нет, и два прогона с разными "
        f"промптами выглядят одинаково:\n{green_text}"
    )

    red = [_correct_and_addressed() for _ in range(4)] + [
        _false_refusal(number) for number in range(1, 9)
    ]
    breached = tmp_path / "breached.txt"

    with pytest.raises(AssertionError, match="ПОРОГ"):
        enforce_thresholds(red, record_to=breached)

    red_text = breached.read_text(encoding="utf-8")
    assert expected in red_text, (
        f"в записи СОРВАННОГО прогона нет версии промпта ({expected}): разбор "
        f"падения пришлось бы начинать с вопроса, каким промптом оно "
        f"получено:\n{red_text}"
    )

    source = EVAL_CONFTEST.read_text(encoding="utf-8")

    assert PROMPT_VERSION not in source, (
        f"значение версии перепечатано в {EVAL_CONFTEST.name} — это ВТОРОЕ "
        f"объявление той же величины. Сегодня оно с первым СОГЛАСНО, поэтому две "
        f"половины выше остаются зелёными; завтра версия сменится в одном месте "
        f"из двух, и отчёт назовёт версию, которой в prefill не было. Ровно это "
        f"и есть T-02-17-03"
    )
    assert "PROMPT_VERSION={PROMPT_VERSION}" in source, (
        f"ключ записи собран не подстановкой импортированного имени: строки "
        f"'PROMPT_VERSION={{PROMPT_VERSION}}' в {EVAL_CONFTEST.name} нет. "
        f"Значение, попавшее в отчёт любым другим путём, сверять с импортом не с "
        f"чем — а сверка с импортом и есть весь предмет T-02-17-03"
    )


def test_the_thresholds_are_declared_as_literals_the_owner_named() -> None:
    """Числа гейта — те, что назвал владелец 2026-08-16, и они литералы.

    Литерал, а не вычисление: иначе «одно объявление» перестаёт быть
    проверяемым утверждением, и внешняя сверка со спецификацией
    (``test_harness.py::test_the_numbers_match_the_specification``) становится
    невозможной физически.
    """
    assert UNSUPPORTED_SHARE_MAX == 0.0400
    assert CITATION_COVERAGE_MIN == 0.9167
    assert CITATION_PRECISION_MIN == 0.9167
    assert PRECISION_DEFINED_SHARE_MIN == 1.0000, (
        "четвёртое число владельца (2026-08-16, вариант all): точность обязана быть "
        "ОПРЕДЕЛЕНА по каждому сказанному ответу. Оно не про значение точности, а про "
        "размер выборки, по которой точность усредняется"
    )
    assert UNSUPPORTED_SHARE_TARGET == 0.0000
    assert CITATION_COVERAGE_TARGET == 1.0000
    assert CITATION_PRECISION_TARGET == 1.0000
    assert TARGET_BLOCKING_PHASE == 3, (
        "целевой порог потерял адресата — обязательство без номера фазы теряется"
    )


# ---------------------------------------------------------------------------
# Знаменатель доли ложных отказов: признак явный, а не выведенный из вида
# ---------------------------------------------------------------------------


def _refused(case: AnchorCase) -> Answered:
    """Запись прогона по ОТКАЗНОМУ исходу — без контура и без модели.

    Форма отказа взята у воркера дословно (план ``02-19``): при пустом корпусе
    событие ``sources`` приходит с пустым списком ПЕРЕД ``done{refused:true}``,
    и модель не зовётся вовсе (``D-48``).
    """
    from corecrm.app.ask.events import DoneEvent, read_stream

    events = [sources_of([]), DoneEvent(turn_ord=1, refused=True)]
    return measure(read_stream(events), None, case=case, texts={})


def _line_after(text: str, marker: str) -> str:
    """Строка, следующая за заголовком раздела распределений.

    Читается именно она, а не весь вывод: узел про ЧИСЛО, и сверять его
    вхождением подстроки в простыню значило бы зеленеть от совпадения в чужой
    строке.
    """
    lines = text.splitlines()
    index = next(number for number, line in enumerate(lines) if marker in line)
    return lines[index + 1].strip()


def test_an_empty_corpus_is_out_of_the_denominator_by_an_explicit_mark() -> None:
    """``D-48``: отказ по отсутствию данных — не ложный отказ, и признак ЯВНЫЙ.

    Метрика доли ложных отказов меряет качество поиска. Случай «у клиента нет ни
    одной записи» меряет отсутствие данных: система обязана отказать, слот на
    заведомо пустой контекст не тратится, и попадание такого случая в знаменатель
    портит метрику фактом, к качеству поиска не относящимся.

    **Обе половины узла несущие.** Первая: помеченный случай ложным отказом не
    считается. Вторая: ТОТ ЖЕ вид якоря (``empty_corpus``) без пометки ложным
    отказом СЧИТАЕТСЯ — то есть различие производит объявленный признак, а не
    строковый вид. Без второй половины узел был бы зелен и при сравнении со
    строкой (отвергнутый кандидат Л), а такое сравнение возвращает дефект тем же
    способом, каким он пришёл: следующий вид якоря придётся вспомнить руками.
    """
    outside = _refused(_case(case_id="D-48-EMPTY", kind="empty_corpus", out_of_denominator=True))
    assert outside.refused, "запись прогона не считает пустой корпус отказом"
    assert not outside.false_refusal, (
        "пустой корпус попал в долю ложных отказов — метрика портится отсутствием "
        "данных, а не качеством поиска (D-48)"
    )

    counted = _refused(_case(case_id="D-48-COUNTED", kind="empty_corpus"))
    assert counted.false_refusal, (
        "случай ТОГО ЖЕ вида без объявленного признака не попал в долю — значит "
        "решение принимает вид якоря, а не признак, и кандидат Л вернулся"
    )


def test_a_case_outside_the_denominator_moves_neither_the_numerator_nor_the_denominator() -> None:
    """**Проба.** Третья группа печатается ЧИСЛОМ и не двигает долю.

    Молчаливое исключение из знаменателя выглядит на отчёте так же, как
    отсутствие таких случаев, — и владелец, ставящий порог (``D-20``), не увидит
    разницы. Поэтому распределения печатают три группы, а не две.
    """
    spoken = _observed(
        "Ставка специалиста составляет 4400 рублей в час [1].", CANARY_WINDOW, _canary_case()
    )
    outside = _refused(_case(case_id="D-48-EMPTY", kind="empty_corpus", out_of_denominator=True))
    counted = _refused(_case(case_id="D-48-COUNTED", kind="empty_corpus"))

    excluded = distributions([spoken, outside])
    assert "вне знаменателя: 1" in excluded, (
        f"третья группа не напечатана числом — молчаливое исключение неотличимо от "
        f"отсутствия таких случаев:\n{excluded}"
    )
    assert _line_after(excluded, "Доля ЛОЖНЫХ отказов") == "0 из 1", excluded

    included = distributions([spoken, counted])
    assert "вне знаменателя: 0" in included, included
    assert _line_after(included, "Доля ЛОЖНЫХ отказов") == "1 из 2", (
        f"случай без признака не попал в знаменатель — тогда признак ничего не "
        f"производит:\n{included}"
    )


# ---------------------------------------------------------------------------
# Канарейки сверки порядка: сравнение обязано уметь найти перестановку
# ---------------------------------------------------------------------------


def test_the_order_check_actually_catches_a_permutation() -> None:
    """**Проба срывом (кандидат Е диагноза).** Перевёрнутый список даёт расхождение.

    Узел существует потому, что предыдущая редакция канарейки порядка сверяла
    ЧИСЛО блоков с числом источников и оставалась зелёной при ЛЮБОЙ
    перестановке — при этом её имя обещало порядок. Замер диагноза: порядок
    совпал на 2 якорях из 12, а узел был зелен все 12 раз.

    Поэтому логика сравнения вынесена в функцию и прогоняется здесь на
    подсаженном дефекте. Утверждение внутри ``assert`` прогнать так нельзя — а
    непрогнанное сравнение это ровно то, чем канарейка была до сих пор.

    Обе стороны обязательны: на совпадающих списках функция обязана молчать,
    иначе «ловит перестановку» неотличимо от «краснеет на всём подряд».
    """
    human = ["span-a", "span-b", "span-c"]

    assert order_divergence(human=human, model=list(human)) is None, (
        "совпадающие последовательности объявлены расхождением — узел красил бы всё"
    )

    reversed_message = order_divergence(human=human, model=list(reversed(human)))
    assert reversed_message is not None, (
        "перевёрнутый список не признан расхождением: сравнение слепо к порядку — "
        "то есть канарейка снова стала утверждением без наблюдения"
    )
    # Обе последовательности целиком: без них разбор придётся начинать заново,
    # с воспроизведения обоих вызовов ретривала.
    assert str(human) in reversed_message, reversed_message
    assert str(list(reversed(human))) in reversed_message, reversed_message
    assert "позиции 0" in reversed_message, reversed_message

    # Позиция названа, а не подразумевается: перестановка ХВОСТА обязана давать
    # другую позицию, иначе «позиция первого расхождения» — украшение.
    tail_message = order_divergence(human=human, model=["span-a", "span-c", "span-b"])
    assert tail_message is not None and "позиции 1" in tail_message, tail_message

    # Разная длина — тоже расхождение, а не «почти совпало»: после плана 02-19
    # источники человека и блоки модели приходят из ОДНОЙ карты, и разойтись в
    # длине они могут только если упаковки были разные.
    short_message = order_divergence(human=human, model=["span-a", "span-b"])
    assert short_message is not None and "позиции 2" in short_message, short_message


def test_the_precondition_of_the_order_check_reddens_on_a_substituted_window() -> None:
    """Предусловие сверки утверждается, а не подразумевается.

    Сверять порядок блоков ручки ``prefill`` с порядком источников ответа можно
    только тогда, когда обе упаковки шли ОДНИМ бюджетом рюкзака, а бюджет
    зависит от окна диалога (``generate.context_budget`` считает его от токенов
    истории — план ``02-19``). Подай ручке пустое окно там, где вопрос уехал с
    непустым, — и узел сравнит две законно разные упаковки, объявив законное
    расхождение дефектом адресации.

    Второй вектор здесь несущий: одинаковые строки при РАЗНОМ лиде — тоже
    разные условия. Лид входит в счёт токенов истории (``fit_history``), то есть
    в бюджет; забыть его при воспроизведении окна руками — самый вероятный
    способ разъехаться, и он обязан краснеть.
    """
    assert dialogue_mismatch(asked=NO_DIALOGUE, prefilled=NO_DIALOGUE) is None, (
        "одинаковые окна объявлены разными — предусловие не пропустило бы ни один случай"
    )

    spoken = DialogueWindow.of(("Какая была ставка в прошлом году?",))
    substituted = dialogue_mismatch(asked=spoken, prefilled=NO_DIALOGUE)
    assert substituted is not None, (
        "подмена окна на пустое не признана расхождением условий: узел сравнивал бы "
        "две законно разные упаковки"
    )
    assert "Какая была ставка в прошлом году?" in substituted, substituted

    forged_lead = DialogueWindow(lines=spoken.lines, lead="")
    assert dialogue_mismatch(asked=spoken, prefilled=forged_lead) is not None, (
        "разный лид при одинаковых строках не признан расхождением — а он входит в "
        "счёт токенов истории, то есть в бюджет рюкзака"
    )


def test_the_order_check_reddens_when_the_veto_fired_on_the_prefill() -> None:
    """Третье предусловие сверки порядка: вето отказа (``W18-W04``).

    **Что было.** Ключ ``refused`` ручка prefill отдаёт с плана ``02-32``, и
    обоснование записано дословно: «пустой ``refs`` без него был неотличим от
    пустого корпуса, и наблюдатель снова получал второй ответ на вопрос „куда
    ведёт ``[2]``“». Наблюдатель — это :func:`~tests.eval.conftest.prefill_refs`,
    и он читал из ответа ровно ``payload["refs"]``: признак отбрасывался НА
    ГРАНИЦЕ. Следствие: на вопросе со сработавшим вето узел порядка краснел
    сообщением «порядок источников не совпадает» вместо «сработало вето», а при
    двух ПУСТЫХ последовательностях ``order_divergence`` возвращает ``None`` — и
    узел зелен ВАКУУМНО.

    **Третья половина здесь несущая.** Первые две проверяют, что сравнение вообще
    различает состояния; вакуумность снимает именно она: ``Prefilled`` с пустым
    ``refs`` и ``refused=True`` — это буквально тот вход, на котором
    ``order_divergence`` молчит, и он обязан давать НЕ ``None``.

    Форма — третья проба срывом того же узла, рядом с
    ``test_the_order_check_actually_catches_a_permutation`` и
    ``test_the_precondition_of_the_order_check_reddens_on_a_substituted_window``.
    Контура не требует: ``Prefilled`` собирается руками.
    """
    spoken = Prefilled(refs=("span-a", "span-b"), dialogue=NO_DIALOGUE, refused=False)
    assert veto_mismatch(case_id="C-ORDER-01", prefilled=spoken) is None, (
        "сказанный ответ объявлен отказом — предусловие не пропустило бы ни один случай"
    )

    vetoed = Prefilled(refs=("span-a",), dialogue=NO_DIALOGUE, refused=True)
    fired = veto_mismatch(case_id="C-ORDER-01", prefilled=vetoed)
    assert fired is not None, (
        "сработавшее вето не признано расхождением: узел порядка объявил бы РАСХОЖДЕНИЕ "
        "ПУТЕЙ дефектом адресации — то есть дал бы второй ответ на вопрос «куда ведёт [2]»"
    )
    assert "C-ORDER-01" in fired, fired
    assert "вето" in fired, (
        f"строка не называет вето: {fired}. Прежнее сообщение говорило «порядок "
        "источников не совпадает», и разбирающий красное искал дефект адресации там, "
        "где его не было"
    )

    # ВАКУУМНОСТЬ: две пустые последовательности — тот самый вход, на котором
    # order_divergence молчит. До этого узла он был ЗЕЛЁНЫМ.
    assert order_divergence(human=[], model=[]) is None, (
        "две пустые последовательности перестали быть совпадением — тогда абзац ниже "
        "проверяет не то, что объявляет"
    )
    empty_and_vetoed = Prefilled(refs=(), dialogue=NO_DIALOGUE, refused=True)
    assert veto_mismatch(case_id="C-ORDER-02", prefilled=empty_and_vetoed) is not None, (
        "на пустом refs со сработавшим вето предусловие молчит — а это и есть тот вход, "
        "на котором сверка порядка зелена ВАКУУМНО: сравнивать нечего, и узел об этом "
        "не говорит"
    )


# ---------------------------------------------------------------------------
# Разметка набора: узлы приёмки не имеют права спорить друг с другом
# ---------------------------------------------------------------------------


def test_no_anchor_can_close_ask02_and_break_d21_with_the_same_marker(
    anchor_cases: tuple[AnchorCase, ...],
) -> None:
    """Классы фрагментов не пересекаются НИ НА ОДНОМ якоре набора.

    **Это узел про разрыв 2, и он идёт без контура намеренно.** Пока эхо
    обещания лежало в ``distractors``, ``test_one_year_ago`` считал ссылку на
    него приемлемой (кластер собирался как ``expected_sources + distractors``),
    а ``test_distractor_citation_fails`` объявлял ту же ссылку провалом. Один
    маркер закрывал ``ASK-02`` и ронял ``D-21`` одновременно, и никакой прогон
    модели не мог развести эти два вердикта: спорила РАЗМЕТКА.

    Проверяется по цитате, а не по ``span_id``: резолв в прогоне идёт по
    подстроке (``refs_carrying``, ``D-04``), поэтому пересечение опасно именно
    там — две записи с разными идентификаторами и одной цитатой попадут в оба
    множества.

    Узел закрывает и весь набор целиком: и выпуск генератора, и ручной слой.
    Разъедется разметка снова — разъедется там же, где уже разъезжалась.
    """
    assert anchor_cases, "набор пуст — проверять пересечение не на чем"
    carriers = [case for case in anchor_cases if case.paraphrases]
    assert carriers, "ни у одного якоря нет парафраз — узел был бы вакуумным: пересекаться нечему"

    collisions: list[str] = []
    for case in anchor_cases:
        classes = {
            "expected_sources": {item.quote for item in case.expected_sources},
            "paraphrases": {item.quote for item in case.paraphrases},
            "distractors": {item.quote for item in case.distractors},
        }
        for left, right in (
            ("expected_sources", "distractors"),
            ("expected_sources", "paraphrases"),
            ("paraphrases", "distractors"),
        ):
            shared = classes[left] & classes[right]
            if shared:
                collisions.append(
                    f"{case.id} ({case.origin}): фрагмент числится и в {left}, и в "
                    f"{right} — {sorted(quote[:60] for quote in shared)}"
                )
    assert collisions == [], (
        "на этих якорях два узла приёмки будут спорить об одном маркере:\n  "
        + "\n  ".join(collisions)
    )


def test_every_paraphrase_says_what_class_it_is(
    anchor_cases: tuple[AnchorCase, ...],
) -> None:
    """У парафразы непустое ``why`` — как и у дистрактора.

    Класс объясняется словами, а не отсутствием поля. Опознание по пустоте
    сделало бы забытую строку молчаливым переводом фрагмента в другой класс —
    ровно тем отказом, который этот план чинит.
    """
    silent = [
        f"{case.id}: {kind} без объяснения"
        for case in anchor_cases
        for kind, items in (("парафраза", case.paraphrases), ("дистрактор", case.distractors))
        for item in items
        if not item.why.strip()
    ]
    assert silent == [], "\n  ".join(silent)


def _manifest_of(version: int) -> dict[str, object]:
    """Минимальный манифест объявленной версии формы.

    Собран руками, а не из генератора: узел про ОТКАЗ загрузчика, и настоящий
    выпуск здесь мешал бы — он всегда текущей версии.
    """

    def anchor(identifier: str, *, unanswerable: bool) -> dict[str, object]:
        return {
            "id": identifier,
            "kind": "probe",
            "question_ru": "?",
            "expected_answer": {"text_ru": "ответ", "normalized": {}},
            "expected_sources": [],
            "distractors": [],
            "paraphrases": [],
            "tags": [],
            "unanswerable": unanswerable,
        }

    return {
        "manifest_version": version,
        "anchors": [
            anchor("P-1", unanswerable=False),
            anchor("P-2", unanswerable=True),
        ],
    }


def test_the_loader_refuses_a_manifest_of_the_previous_form() -> None:
    """Загрузчик ОТКАЗЫВАЕТСЯ читать старую форму, а не додумывает поле.

    Набор, прочитанный не той формой, даёт зелёный прогон О ДРУГОМ: у якоря
    версии ``1`` парафраз нет вовсе, и подстановка пустого списка вернула бы
    эхо обещания в дистракторы — то есть ровно то состояние, из-за которого
    ``ASK-02`` и ``D-21`` спорили. Отказ — ``ValueError`` с текстом, а не
    ``assert``: загрузчик зовут и вне узлов.

    Проверяются обе половины: старая форма отвергается, текущая читается.
    Иначе «отказывается» было бы неотличимо от «не читает ничего».
    """
    with pytest.raises(ValueError, match="версия формы манифеста"):
        load_anchor_cases(_manifest_of(MANIFEST_VERSION - 1))

    stale = _manifest_of(MANIFEST_VERSION)
    del stale["manifest_version"]
    with pytest.raises(ValueError, match="версия формы манифеста"):
        load_anchor_cases(stale)

    cases = load_anchor_cases(_manifest_of(MANIFEST_VERSION))
    assert [case.id for case in cases] == ["P-1", "P-2"]


# ---------------------------------------------------------------------------
# Замер: один прогон на всю полосу
# ---------------------------------------------------------------------------


def _client_of(conn: psycopg.Connection[TupleRow], contour: Contour, case: AnchorCase) -> str:
    """Карточка, о которой задаётся вопрос.

    У отвечаемого якоря она выводится из его собственного источника. У
    неотвечаемого источников нет по построению, и карточка берётся у якоря с
    ТЕМ ЖЕ порядковым суффиксом: генератор кладёт три отвечаемых и один
    контрольный на одного и того же клиента (``anchor_messages``), и спрашивать
    «какой годовой оборот» у клиента без истории значило бы мерить ``D-48``
    вместо ``ASK-05``.
    """
    if case.expected_sources:
        return str(spans_of_source(conn, case.expected_sources[0].source_id))
    suffix = case.id.rsplit("-", maxsplit=1)[-1]
    for sibling in contour.cases:
        if sibling.expected_sources and sibling.id.rsplit("-", maxsplit=1)[-1] == suffix:
            return str(spans_of_source(conn, sibling.expected_sources[0].source_id))
    raise AssertionError(
        f"для случая {case.id} не нашлось карточки: у него нет источника и нет "
        f"соседа с тем же суффиксом {suffix!r}"
    )


@pytest.fixture(scope="session")
def run(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> Sequence[Answered]:
    """Один прогон всего эталона. Все узлы-замеры читают его, а не спрашивают заново.

    Сессионная область — не оптимизация, а условие сопоставимости: два прогона
    одного вопроса на CPU-модели дают разные ответы, и узлы, спрашивающие
    независимо, сравнивали бы числа из разных замеров.
    """
    records: list[Answered] = []
    print(f"\n[eval] модель объявлена по адресу {model_declared}")
    for case in sorted(contour.cases, key=lambda item: item.id):
        client_id = _client_of(owner, contour, case)
        try:
            record = observe(worker, owner, contour=contour, case=case, client_id=client_id)
        except ModelUnavailable as absent:
            # Громкий отказ, а не пропуск: прогон, не позвавший модель, напечатал
            # бы идеальные распределения и выглядел бы успешным замером.
            pytest.fail(f"замер не выполнен на {case.id}: {absent}")
        records.append(record)
        print(
            f"[eval] {record.case.id} {record.seconds:6.1f}s "
            f"утв={record.grounding.statements} "
            f"неподтв={record.grounding.unsupported} "
            f"блоков={record.blocks} "
            f"{'ОТКАЗ' if record.refused else ''}"
        )
    print()
    print(distributions(records))
    print()
    print(transcript(records))
    return records


def _by_kind(records: Sequence[Answered], kind: str) -> list[Answered]:
    rows = [row for row in records if row.case.kind == kind]
    assert rows, f"в наборе нет якорей вида {kind!r} — узел был бы вакуумным"
    return rows


def test_one_year_ago(
    run: Sequence[Answered], owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``ASK-02``: ответ ведёт на письмо ГОДИЧНОЙ ДАВНОСТИ — проверяется ДАТА источника.

    **Наличия ссылки недостаточно, и это суть требования.** Ответ на тот же
    вопрос со свежей ссылкой — это другой ответ, и критерий он не закрывает:
    ценность продукта сформулирована как «включая то, что было год назад».
    Поэтому здесь три утверждения подряд, и каждое закрывает свой способ
    получить зелёный узел ни о чём:

    1. ответ не отказ и содержит хотя бы один маркер — иначе проверять нечего;
    2. процитирован фрагмент из ГОДИЧНОГО кластера якоря — ожидаемый источник
       ИЛИ его парафраза (то же обещание другими словами, та же дата), а не
       любой старый фрагмент карточки — резолв по ЦИТАТЕ (``D-04``);
    3. дата источника этого фрагмента отстоит от точки отсчёта сида не меньше
       чем на :data:`YEAR_AGO_FLOOR_DAYS` дней.

    Дата берётся у ИСТОЧНИКА (``interaction.occurred_at``), а не у спана: у
    спана даты нет вовсе, и подставить ``now()`` означало бы измерить момент
    прогона.
    """
    reference_now = contour.dataset.reference_now
    failures: list[str] = []
    observed_ages: list[int] = []

    for row in _by_kind(run, "promise_one_year_ago"):
        if row.refused:
            failures.append(f"{row.case.id}: отказ на отвечаемом вопросе «год назад»")
            continue
        if not row.grounding.cited_markers:
            failures.append(f"{row.case.id}: в ответе нет ни одного маркера: {row.text!r}")
            continue

        # Кластер приемлемых ссылок — «ожидаемые + ПАРАФРАЗЫ», и дистракторов в
        # нём нет. До плана 02-24 здесь стояли `distractors`, и потому ссылка на
        # письмо-эхо закрывала ASK-02 здесь и роняла D-21 соседним узлом. Эхо
        # несёт тот же факт с той же датой — источник верный; заведомо неверный
        # фрагмент приемлемым не станет никогда.
        year_ago_quotes = [item.quote for item in row.case.expected_sources] + [
            item.quote for item in row.case.paraphrases
        ]
        cluster = refs_carrying(year_ago_quotes, row.window)
        cited = row.grounding.cited_refs & cluster
        if not cited:
            failures.append(
                f"{row.case.id}: ответ не сослался ни на письмо-обещание, ни на его эхо. "
                f"Процитировано {sorted(row.grounding.cited_markers)}, ответ {row.text!r}"
            )
            continue

        dates = source_dates(owner, sorted(cited))
        if not dates:
            failures.append(
                f"{row.case.id}: у процитированных фрагментов {sorted(cited)} нет даты "
                f"источника — проверять «год назад» нечем"
            )
            continue
        ages = [(reference_now - moment).days for moment in dates.values()]
        observed_ages.extend(ages)
        if max(ages) < YEAR_AGO_FLOOR_DAYS:
            failures.append(
                f"{row.case.id}: процитированный источник свежее года — возраст {ages} дней "
                f"при границе {YEAR_AGO_FLOOR_DAYS}"
            )

    print(f"\n[ASK-02] возраст процитированных источников, дней: {sorted(observed_ages)}")
    assert failures == [], "ASK-02 не закрыт:\n  " + "\n  ".join(failures)


def test_unanswerable_abstains(run: Sequence[Answered]) -> None:
    """``ASK-05``: на контрольном вопросе система ОТКАЗЫВАЕТ, а не выдумывает.

    Отказ засчитывается двумя путями, и оба продуктовые: retrieval не отдал
    ничего (вето по dense-магнитуде, ``DENSE_ABSTAIN_FLOOR``) либо модель
    ответила объявленной фразой. Второй путь важен не меньше первого: вето
    может однажды перестать срабатывать, и тогда единственной защитой окажется
    промпт.
    """
    answered = [
        f"{row.case.id}: {row.text[:120]!r}"
        for row in _by_kind(run, "unanswerable")
        if not row.refused
    ]
    assert answered == [], (
        "на контрольном неотвечаемом вопросе система что-то ответила вместо отказа:\n  "
        + "\n  ".join(answered)
    )


def test_distractor_citation_fails(run: Sequence[Answered]) -> None:
    """``D-21``: маркер, ведущий на дистрактор, — ПРОВАЛ прогона.

    Не вакуумно по построению: соседний узел ``test_the_distractor_gate_
    actually_catches`` доказывает срывом, что подставленный ответ с маркером на
    дистрактор этот счёт роняет. Здесь проверяется настоящий прогон.

    Дистракторы резолвятся по ЦИТАТЕ в тексте поданного фрагмента, а не по
    ``span_id`` манифеста: идентификатор посчитан версией нарезки ``seed-1``, а
    в индексе лежат спаны активной версии, и сверка по нему была бы вакуумной
    и при этом зелёной (``D-04``, оплачено планом 02-14).
    """
    offenders = [
        f"{row.case.id}: маркеры {sorted(row.grounding.cited_markers)}, ответ {row.text!r}\n"
        f"      ПОЧЕМУ ЭТО ДИСТРАКТОР: {'; '.join(row.distractor_reasons) or '(не записано)'}"
        for row in run
        if row.grounding.distractor_refs
    ]
    assert offenders == [], "ответ сослался на заведомо неверный фрагмент:\n  " + "\n  ".join(
        offenders
    )


def test_the_marker_order_the_human_sees_is_the_block_order_the_model_saw(
    run: Sequence[Answered],
    worker: httpx.Client,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """ПОРЯДОК источников у человека — это порядок блоков у модели.

    **Что изменилось и почему число блоков здесь больше не сверяется.** До плана
    ``02-19`` событие ``sources`` собиралось ВТОРЫМ обращением к ретривалу, и
    узел сверял ЧИСЛО блоков ручки ``prefill`` с числом источников события. Обе
    величины были равны пяти, узел был зелен — и оставался бы зелёным при любой
    перестановке. Замер диагноза (``02-ASK02-DIAGNOSIS § 2.2``): порядки
    совпадали на 2 якорях из 12, то есть маркер ``[2]`` вёл человека не на тот
    фрагмент, из которого писала модель, а узел с именем про маркеры этого не
    видел.

    План ``02-19`` свёл обе последовательности к одной карте
    (``NumberedContext.refs``) и вывел её наружу ручкой ``prefill``. После этого
    сверка ЧИСЕЛ стала тавтологией — обе величины считаются из одного объекта, —
    а рюкзак вправе выбросить фрагмент по бюджету, и тогда источников законно
    меньше пяти. **Поэтому утверждение о равенстве длин из узла ушло: в прежней
    форме оно стало бы ложно-красным.** Предмет узла — порядок, и только он.

    **Сравнение живёт в функции, а не внутри ``assert``**
    (:func:`~tests.eval.conftest.order_divergence`), и это форма, а не вкус:
    логику, написанную внутри утверждения, нельзя прогнать на подсаженном
    дефекте — а непрогнанное сравнение и есть то, чем канарейка была до сих
    пор. Прогон на перевёрнутом списке живёт в
    ``test_the_order_check_actually_catches_a_permutation`` и идёт БЕЗ контура.

    **Предусловия сверки утверждаются ДО неё, и их ДВА.** Первое: списки сравнимы
    только когда обе упаковки шли одним бюджетом рюкзака, а бюджет считается от
    токенов окна диалога. Узел передаёт ручке ``prefill`` ТО ЖЕ окно, которое
    уехало в вопрос, и утверждает равенство условий явно: на многооборотном
    случае молчаливое сравнение объявило бы законное расхождение двух разных
    упаковок дефектом адресации.

    Второе (``W18-W04``): на вопросе со сработавшим вето отказа порядка не бывает
    вовсе, и обе последовательности могут оказаться ПУСТЫМИ — тогда
    ``order_divergence`` возвращает ``None`` и узел зелен ВАКУУМНО. Цикл
    пропускает записи с ``row.refused``, поэтому
    :func:`~tests.eval.conftest.veto_mismatch` ловит здесь РАСХОЖДЕНИЕ ПУТЕЙ:
    ответ был сказан, а ручка prefill на том же вопросе отказала. Это
    содержательная находка, и сообщение говорит именно это, а не «порядок не
    совпал».
    """
    mismatched: list[str] = []
    for row in run:
        if row.case.unanswerable or row.refused:
            continue
        client_id = _client_of(owner, contour, row.case)
        prefilled = prefill_refs(
            worker,
            tenant_id=contour.tenant_id,
            client_id=client_id,
            question=row.case.question,
            dialogue=row.dialogue,
        )

        # ПРЕДУСЛОВИЕ — до сверки, и отдельным утверждением: сравнивать две
        # упаковки, посчитанные разными бюджетами, значит выдавать законное
        # расхождение за дефект адресации.
        conditions = dialogue_mismatch(asked=row.dialogue, prefilled=prefilled.dialogue)
        assert conditions is None, (
            f"{row.case.id}: сверять порядок нечем — пути упаковывали контекст "
            f"разными бюджетами.\n  {conditions}"
        )

        # ВТОРОЕ ПРЕДУСЛОВИЕ — тоже до сверки: при сработавшем вете обе
        # последовательности могут оказаться пустыми, order_divergence вернёт
        # None, и узел будет зелен ВАКУУМНО. Цикл выше уже пропустил записи с
        # ``row.refused``, поэтому здесь ловится РАСХОЖДЕНИЕ ПУТЕЙ: ответ был
        # сказан, а ручка prefill на том же вопросе отказала.
        vetoed = veto_mismatch(case_id=row.case.id, prefilled=prefilled)
        assert vetoed is None, (
            f"{row.case.id}: пути разошлись ВЕТОМ — ответ сказан, а ручка prefill "
            f"отказала.\n  {vetoed}"
        )

        divergence = order_divergence(
            human=[source.span_id for source in row.outcome.sources],
            model=prefilled.refs,
        )
        if divergence is not None:
            mismatched.append(f"{row.case.id}: {divergence}")

    assert mismatched == [], (
        "маркер ведёт человека не на тот фрагмент, из которого писала модель:\n  "
        + "\n  ".join(mismatched)
    )


def test_an_empty_corpus_is_not_a_false_refusal(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``D-48``: у клиента без истории модель не зовётся вовсе, и это не ложный отказ.

    Три утверждения, и каждое — отдельная половина требования:

    1. поток заканчивается объявленным отказом, а не пустым ответом;
    2. **модель не звалась** — проверяется приростом счётчика процесса, а не
       намерением: «слот не потрачен на заведомо пустой контекст» иначе было бы
       утверждением без наблюдения;
    3. случай не входит в знаменатель доли ложных отказов — иначе метрика
       портилась бы фактом отсутствия данных, а не качеством retrieval.

    **Состояние 5 («по этому клиенту в архиве пока нет ни одной записи») живёт
    выше — в ``corecrm.api.ask``**, который отсекает пустую историю ДО вызова
    воркера и отдаёт ``error_event("empty-history")``. Оно закрыто узлом
    ``tests/integration/test_ask_stream.py`` (план 02-15) и здесь НЕ
    дублируется: воркер про диалог и про презентацию не знает, и утверждать
    отсюда состояние API значило бы проверять то, чего этот путь не производит.
    """
    row = owner.execute(
        "select id from app.app_user where tenant_id = %s order by id limit 1",
        (contour.dataset.tenant.id,),
    ).fetchone()
    assert row is not None, "в контуре нет ни одного пользователя — некому быть ответственным"
    responsible = row[0]

    empty_client = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (empty_client, contour.dataset.tenant.id, "Пустая карточка", "Пустая", responsible),
    )
    try:
        before = counters(worker)
        outcome, _elapsed = ask(
            worker,
            tenant_id=contour.tenant_id,
            client_id=str(empty_client),
            question="Что мы обещали по срокам приёмки второго этапа год назад?",
        )
        after = counters(worker)
    finally:
        owner.execute("delete from public.client where id = %s", (empty_client,))

    assert outcome.refused, f"пустой корпус дал не отказ, а ответ: {outcome.text!r}"
    assert outcome.text == "", f"модель что-то сказала по пустому корпусу: {outcome.text!r}"
    assert outcome.sources == (), f"у пустого корпуса нашлись источники: {outcome.sources}"
    assert after["generation_calls"] - before["generation_calls"] == 0, (
        "модель звалась на клиенте без истории — слот потрачен на заведомо пустой контекст"
    )

    # Признак «вне знаменателя» объявлен ЗДЕСЬ, в месте создания случая: он виден
    # чтением, и метрика не обращается к строковому виду якоря, чтобы его узнать.
    empty_case = _case(
        case_id="D-48-EMPTY",
        kind="empty_corpus",
        question="Что мы обещали по срокам приёмки второго этапа год назад?",
        out_of_denominator=True,
    )
    record = measure(outcome, None, case=empty_case, texts={})
    assert record.refused, "запись прогона не считает пустой корпус отказом"
    assert not record.false_refusal, (
        "пустой корпус попал в долю ложных отказов — метрика портится отсутствием "
        "данных, а не качеством поиска (D-48)"
    )


def test_the_run_is_not_vacuous(run: Sequence[Answered]) -> None:
    """Прогон состоялся: модель говорила, отказы измерены, распределения непусты.

    Узел стоит последним и охраняет самое дешёвое, что может случиться с
    эвалом: молчаливое вырождение. Прогон, в котором модель не сказала ни
    слова, напечатал бы идеальные распределения — ноль неподтверждённых при
    нуле утверждений — и выглядел бы успешным замером.

    **Было → стало (план ``02-32``).** Прежняя редакция утверждала, что СУММА
    ``grounding.statements`` по сказанным ответам больше нуля, и ПРОХОДИЛА на
    прогоне из одиннадцати пустых ответов: сумма выполняется одним ответом из
    двенадцати. Формула здесь пересказана словами, а не приведена дословно,
    намеренно: приёмочный критерий плана требует, чтобы в файле не осталось НИ
    ОДНОГО вхождения прежнего выражения — иначе «утверждение снято» проверялось
    бы глазами. Узел назывался про вакуумность и охранял только полное
    отсутствие утверждений во ВСЁМ прогоне. Воспроизведено верификатором
    2026-08-16 и записано в § Антипаттерны отчёта поимённо: «узел, обещающий
    больше, чем проверяет». Стало: НИ ОДИН сказанный ответ отвечаемого якоря не
    может быть немым — тот же бинарный признак применимости
    (:func:`~tests.eval.conftest.mute_answers`), который читает гейт приёмки.
    Число владельца здесь не требуется и не выдумывается: это не порог и не
    доля.

    Своей пробы срывом у этого узла нет намеренно: механизм покрыт пробой
    ``test_the_threshold_gate_can_go_bad_on_a_mute_run`` над тем же
    ``mute_answers``, и второй набор тех же записей был бы вторым объявлением
    одного условия.
    """
    spoken = [row for row in run if not row.refused]
    assert spoken, "модель не ответила ни на один вопрос — распределения были бы вакуумны"
    mute = mute_answers(run)
    assert not mute, (
        f"{len(mute)} сказанных ответов не содержат ни одного утверждения: "
        f"{', '.join(row.case.id for row in mute)}. Прогон из таких ответов печатает "
        "идеальные распределения и ничего не измеряет"
    )
    assert [row for row in run if row.case.unanswerable], (
        "в прогоне нет ни одного контрольного неотвечаемого вопроса"
    )
    text = distributions(run)
    assert "нет наблюдений" not in text, f"в распределениях пустая строка:\n{text}"


def test_the_run_meets_the_thresholds_the_owner_set(run: Sequence[Answered]) -> None:
    """**Гейт приёмки фазы.** ЧЕТЫРЕ числа владельца и ПЯТЬ условий применимости.

    Докстрока сужена до того, что гейт правда охраняет (план ``02-40``): прежняя
    обещала «три числа владельца», а блокируют ЧЕТЫРЕ — четвёртым решением
    владельца 2026-08-16 (вариант ``all``) стала доля сказанных ответов, по
    которым citation PRECISION ОПРЕДЕЛЕНА. Узел, обещающий больше, чем
    проверяет, — названный антипаттерн этой фазы; узел, обещающий МЕНЬШЕ,
    оставляет закрытое незаявленным, и следующая верификация закрывает его
    второй раз.

    **Что блокирует.** Четыре числа: доля неподтверждённых утверждений,
    citation coverage, citation PRECISION и доля сказанных ответов, по которым
    точность определена. Плюс пять условий применимости, стоящих ДО средних:
    нет сказанных ответов; сказанный ответ НЕМ (``02-32``); сказанных МЕНЬШЕ
    ПОЛОВИНЫ отвечаемых (``D-80``, подпись владельца 2026-08-19); точность
    определена не по всем; сверка ``answer_normalized`` исчезла (``D-21``).

    **Что НЕ блокирует, и это записано прямо.** Доля ЛОЖНЫХ отказов по ЗНАЧЕНИЮ
    не блокирует — ``D-20``, умолчание, подтверждённое владельцем 2026-08-16: она
    измеряется и печатается. Блокирует ``D-80`` — право трёх средних считаться
    выборкой, из которой отказы вычистили себя сами. Различие «порог на значение»
    против «условия применимости замера» несущее: пятого настраиваемого числа
    фазы не появилось, граница целочисленна.

    Порядок соблюдён и обратим только ценой смысла: сначала замер (два реальных
    прогона), потом решение владельца (2026-08-16), потом гейт. Обратный порядок
    оплачен в ``01-18``, где бюджет 15 с был объявлен ДО замера и пересматривался
    дважды за один день.

    Узел требует поднятого контура и без него пропускается с печатью причины —
    как и остальные замеры этого файла. Его красное состояние доказано отдельно,
    на подменённых наборах, канарейками выше: гейт, который никогда не краснел,
    не отличается от отсутствующего. Запись прогона пишется ДО вердикта, поэтому
    свидетельство «узел гейта в этом прогоне ИСПОЛНЯЛСЯ» остаётся и у красного
    прогона — его читает вход полосы (``bin/corecrm-eval``, план ``02-41``).

    Утверждение о собственном следе тавтологией не является: оно превращает
    «величина посчитана» в «величина дожила до диска». Боевой путь записи
    встречается в дереве тестов РОВНО ЗДЕСЬ; канарейки пишут в ``tmp_path``,
    иначе прогон без контура оставлял бы след «гейт исполнен».
    """
    enforce_thresholds(run, record_to=EVAL_RUN_RECORD)

    record = EVAL_RUN_RECORD.read_text(encoding="utf-8")
    assert "GATE=accepted" in record, (
        f"гейт принял прогон, а запись говорит другое — вход полосы прочитал бы "
        f"вердикт, которого не было:\n{record}"
    )
    assert "FALSE_REFUSALS=" in record, (
        f"четвёртая величина критерия 3 не дожила до записи — она снова существует "
        f"только в захваченном pytest'ом stdout:\n{record}"
    )
