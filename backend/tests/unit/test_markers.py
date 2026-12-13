"""Grounding считается парсером: векторы вписаны руками (``D-21``, ``ASK-06``).

Форма взята у ``tests/unit/test_span_id.py``: набор пар «ответ → ожидаемый счёт»
литералами. **Пересчитать вектор «чтобы позеленело» значит сломать метрику**,
ради которой узел существует, — поэтому каждая пара здесь объяснена, а не
подобрана.

Модели-судьи нет ни в одном узле и быть не может: метрика, считаемая моделью, не
является свидетельством о модели.
"""

from __future__ import annotations

import pytest

from corecrm.app.ask.markers import Grounding, score_answer, split_statements
from corecrm.app.ask.prompt import REFUSAL_SENTENCE

#: Карта «маркер → фрагмент» одна на весь файл: она строится по позиции блоков
#: контекста и от текста ответа не зависит — это и проверяется тем, что все
#: узлы пользуются одной и той же картой.
BY_MARKER = {1: "span-a", 2: "span-b", 3: "span-c", 4: "span-d"}

#: Дистракторы манифеста: фрагменты, похожие на ответ и заведомо неправильные.
DISTRACTORS = {"span-d"}

#: Фрагменты, которые ДЕЙСТВИТЕЛЬНО несут ответ: ожидаемый источник якоря
#: (``span-a``) и его парафраза — тот же факт другими словами (``span-c``).
#:
#: ``span-b`` в множество не входит намеренно и держит границу метрики: это
#: фрагмент того же окна, подтверждающий побочное утверждение. Список
#: подтверждающих закрыт манифестом, поэтому ссылка на такой фрагмент —
#: промах точности, хотя человека она ведёт на настоящий текст архива.
SUPPORTING = {"span-a", "span-c"}


def _score(answer: str) -> Grounding:
    return score_answer(
        answer,
        by_marker=BY_MARKER,
        distractor_refs=DISTRACTORS,
        supporting_refs=SUPPORTING,
    )


def test_three_sentences_with_two_markers_give_one_third_unsupported() -> None:
    """Вектор из плана: 3 предложения, 2 с маркером ⇒ доля неподтверждённых 1/3."""
    grounding = _score(
        "Приёмку закрывали до 30 апреля [1]. Ставка выросла до 2600 рублей [2]. "
        "Скорее всего, договор продлят."
    )

    assert grounding.statements == 3
    assert grounding.unsupported == 1
    assert grounding.unsupported_share == pytest.approx(1 / 3)
    assert grounding.citation_coverage == pytest.approx(2 / 3)
    assert grounding.failed is False


def test_two_markers_on_one_sentence_count_once_but_cite_twice() -> None:
    """``[1][3]`` — одно подтверждённое утверждение и ДВА процитированных номера.

    Считать его дважды значило бы позволить модели поднимать citation coverage
    приписыванием лишних ссылок к одному предложению.
    """
    grounding = _score("Ответственный сменился, и ставка выросла [1][3].")

    assert grounding.statements == 1
    assert grounding.unsupported == 0
    assert grounding.cited_markers == {1, 3}
    assert grounding.cited_refs == {"span-a", "span-c"}


def test_an_answer_without_a_single_marker_is_a_format_break() -> None:
    """Ни одного маркера ⇒ доля неподтверждённых 1.0 и признак срыва формата.

    ``D-22``: такой ответ не показывается вовсе. Признак отдельный, потому что
    «модель ответила без ссылок» и «модель ответила плохо» — разные события, и
    второе не должно прятать первое.
    """
    grounding = _score("Приёмку закрывали до 30 апреля. Ставка выросла.")

    assert grounding.statements == 2
    assert grounding.unsupported == 2
    assert grounding.unsupported_share == 1.0
    assert grounding.format_break is True
    assert grounding.failed is True


def test_a_marker_on_a_distractor_is_a_failure_not_a_penalty() -> None:
    """``D-21``, строгий узел: ссылка на дистрактор — ПРОВАЛ.

    Дистрактор — фрагмент, похожий на ответ и заведомо неправильный (поле
    ``why`` в манифесте). Ответ, сославшийся на него, выглядит подтверждённым и
    говорит неправду: это не «немного хуже метрика», это ответ, который нельзя
    показывать.
    """
    grounding = _score("Ставка специалиста — 2000 рублей в час [4].")

    assert grounding.unsupported == 0, "по форме ответ подтверждён — и это ловушка"
    assert grounding.unsupported_share == 0.0
    assert grounding.distractor_refs == {"span-d"}
    assert grounding.failed is True


def test_an_invented_marker_is_a_failure_too() -> None:
    """Номер без поданного фрагмента — ссылка в никуда, а не мелочь.

    В интерфейсе она неотличима от рабочей: человек кликает и не попадает
    никуда, а наивный счёт засчитывает предложение подтверждённым.
    """
    grounding = _score("Договор продлили в марте [9].")

    assert grounding.unsupported == 0
    assert grounding.invented_markers == {9}
    assert grounding.cited_refs == set()
    assert grounding.failed is True


@pytest.mark.parametrize(
    ("answer", "statements"),
    [
        ("Ставка специалиста составляет 2600 руб. в час [1].", 1),
        ("Оплата идёт по факту, т.е. после приёмки этапа [2].", 1),
        ("Сумма — 2600 руб. 50 коп. в час [1].", 1),
        ("Приёмка была в марте [1]. Оплата пришла в апреле [2].", 2),
    ],
)
def test_abbreviations_do_not_create_a_false_sentence_boundary(
    answer: str, statements: int
) -> None:
    """«руб.» и «т.е.» в середине не режут предложение, а точка в конце — режет.

    Механизм назван и проверяется обеими сторонами: границей служит «точка +
    пробел + ЗАГЛАВНАЯ». Сокращение продолжается со строчной, поэтому границы не
    даёт; настоящее предложение начинается с заглавной, поэтому даёт.

    Без этого узла ложная граница добавляла бы предложение БЕЗ маркера, и доля
    неподтверждённых росла бы на пустом месте — на ответе, который на самом деле
    подтверждён целиком.
    """
    grounding = _score(answer)

    assert grounding.statements == statements
    assert grounding.unsupported == 0
    assert grounding.unsupported_share == 0.0


def test_the_declared_refusal_is_not_a_format_break() -> None:
    """``ASK-05``: отказ — это исполненное требование, а не срыв формата.

    Без отдельной ветки каждый честный отказ считался бы ответом без ссылок
    (``D-22``), то есть система штрафовалась бы ровно за то поведение, которого
    от неё добиваются.
    """
    grounding = _score(REFUSAL_SENTENCE)

    assert grounding.refused is True
    assert grounding.format_break is False
    assert grounding.failed is False
    assert grounding.unsupported_share == 0.0
    assert grounding.citation_coverage == 1.0


def test_a_tail_of_unmarked_sentences_is_counted_sentence_by_sentence() -> None:
    """Пять предложений и один маркер в конце — не стопроцентный grounding.

    Разрез только по маркерам дал бы ровно это: модель, дописавшая абзац прозы
    после единственной ссылки, получила бы полное покрытие. Хвост без маркеров
    режется по предложениям именно поэтому.
    """
    grounding = _score(
        "Приёмку закрывали до 30 апреля [1]. Вероятно, сроки сдвинулись. "
        "Заказчик обычно не спорит. Итог неизвестен."
    )

    assert grounding.statements == 4
    assert grounding.unsupported == 3
    assert grounding.unsupported_share == pytest.approx(0.75)


def test_an_empty_answer_claims_nothing_and_breaks_no_format() -> None:
    """Пустая строка — это не ответ без ссылок, это отсутствие ответа.

    Признак срыва формата на ней означал бы, что обрыв потока (``D-50``)
    неотличим от ответа, который модель выдала без единого маркера.
    """
    grounding = _score("   ")

    assert grounding.statements == 0
    assert grounding.format_break is False
    assert grounding.unsupported_share == 0.0


def test_the_marker_map_is_read_and_never_extended_by_the_parser() -> None:
    """Парсер не решает, куда ведёт номер: он только читает карту.

    Иначе выдуманный маркер получал бы адресата задним числом — и признак
    ``invented_markers`` перестал бы что-либо означать.
    """
    grounding = score_answer("Ответ [1][7].", by_marker={1: "span-a"})

    assert grounding.cited_refs == {"span-a"}
    assert grounding.invented_markers == {7}


# ---------------------------------------------------------------------------
# Citation precision: КУДА ведёт ссылка, а не есть ли она вообще
# ---------------------------------------------------------------------------
#
# Покрытие меряет ФОРМУ ответа: доля утверждений, у которых маркер есть. Замер
# первого прогона (`02-EVAL-REPORT`): покрытие 1.0000 на всех двенадцати ответах
# при НУЛЕ процитированных ожидаемых фрагментов. Метрика, которая не могла
# ухудшиться, была зелёной ровно тогда, когда продукт не работал. Точность
# отвечает на второй вопрос — куда ссылка ведёт, — и потому обязана уметь
# испортиться.


def test_a_citation_of_an_expected_fragment_gives_full_precision() -> None:
    """Ссылка на ожидаемый источник — точность единица."""
    grounding = _score("Ставка специалиста выросла до 2600 рублей [1].")

    assert grounding.cited_refs == {"span-a"}
    assert grounding.citation_precision == 1.0


def test_a_citation_of_a_paraphrase_keeps_the_precision_full() -> None:
    """Парафраза — тот же факт другими словами: ссылка на неё ВЕРНА.

    Это вторая половина разметки, разведённой планом ``02-24``. Считать
    парафразу промахом значило бы ронять точность за ответ, который ведёт
    человека на верный источник, — то есть повторить ровно тот спор двух узлов
    приёмки, который `02-24` и разрешил.
    """
    grounding = _score("Ставка специалиста выросла до 2600 рублей [3].")

    assert grounding.cited_refs == {"span-c"}
    assert grounding.citation_precision == 1.0


def test_a_citation_of_a_distractor_lowers_the_precision() -> None:
    """Ссылка на дистрактор роняет точность — метрика умеет испортиться."""
    grounding = _score("Ставка специалиста — 2000 рублей в час [4].")

    assert grounding.cited_refs == {"span-d"}
    assert grounding.citation_precision == 0.0
    assert grounding.citation_coverage == 1.0, (
        "покрытие у этого ответа единица — и это ровно причина, по которой одного "
        "покрытия недостаточно: форма ответа безупречна, адресат ссылки — нет"
    )


def test_a_side_fragment_is_a_miss_because_the_list_of_supporting_ones_is_closed() -> None:
    """Граница метрики: подтверждающих фрагментов ровно столько, сколько объявил манифест.

    ``span-b`` — настоящий фрагмент того же окна, и ссылка на него человека не
    обманывает. Точность его всё равно не засчитывает: список ожидаемого закрыт,
    и метрика меряет попадание в ОБЪЯВЛЕННЫЙ ответ, а не правдоподобие ссылки.
    Граница названа здесь и в докстроке парсера, чтобы её не пришлось выводить
    из числа, когда оно окажется ниже порога.
    """
    grounding = _score("Приёмку закрывали до 30 апреля [1]. Ответственный сменился [2].")

    assert grounding.cited_refs == {"span-a", "span-b"}
    assert grounding.citation_precision == pytest.approx(0.5)


def test_an_answer_without_a_single_citation_has_no_precision_at_all() -> None:
    """Ноль ссылок — «не определено», а не единица.

    Единица здесь означала бы «всё процитированное верно» там, где процитировано
    НИЧЕГО, и порог по такой метрике сертифицировал бы отказ и срыв формата.
    """
    assert _score("Приёмку закрывали до 30 апреля.").citation_precision is None
    assert _score(REFUSAL_SENTENCE).citation_precision is None


def test_a_case_without_declared_supporting_fragments_has_no_precision() -> None:
    """Нечего объявить — нечего мерить, и это отдельный исход.

    У неотвечаемого якоря (``ASK-05``) ожидаемых источников нет по построению.
    Считать точность нулём означало бы наказывать за поведение, которого от
    системы требуют; считать единицей — сертифицировать любую ссылку.
    """
    grounding = score_answer("Ставка выросла [1].", by_marker=BY_MARKER)

    assert grounding.cited_refs == {"span-a"}
    assert grounding.citation_precision is None


def test_the_split_is_a_pure_function_with_named_pieces() -> None:
    """Нарезка отдаётся отдельно: метрику обязано быть можно разобрать глазами.

    Когда доля неподтверждённых окажется хуже порога, первый вопрос будет «а на
    чём именно», и ответом обязан быть список утверждений, а не число.
    """
    pieces = split_statements("Первое [1]. Второе. Третье [2].")

    assert pieces == ["Первое [1].", "Второе.", "Третье [2]."]
