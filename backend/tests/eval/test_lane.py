"""Полоса ``eval`` существует, собирается и получает пригодный набор.

**Один узел, и он не про модель.** Настоящие якорные узлы приезжают планом
``02-18`` и требуют поднятого ``llama-server``; этот проверяет саму полосу:
маркер объявлен, каталог собирается, загрузчик отдаёт записи, контракт доли
неотвечаемых выполняется на реальном выпуске генератора.

Без него ``pytest -m eval`` не собирал бы ни одного узла и завершался бы кодом
5 («тестов не найдено»). Разница существенная: «полоса пуста» и «полоса
сломана» выглядели бы одинаково — и ровно в тот момент, когда полосу заводят,
то есть когда отличить их важнее всего.
"""

from __future__ import annotations

import pytest

from tests.eval.conftest import MANUAL_CASES, AnchorCase

pytestmark = pytest.mark.eval


def test_the_eval_lane_gets_a_usable_golden_set(anchor_cases: tuple[AnchorCase, ...]) -> None:
    """Набор загружен, записи заполнены, отказ измерять есть чем.

    Проверяются свойства, без которых узлы ``02-18`` были бы вакуумны:
    у каждого случая есть вопрос и ожидаемый ответ; у отвечаемого есть хотя бы
    один источник с непустой цитатой; у неотвечаемого источников нет вовсе —
    иначе «не знаю» проверялось бы на вопросе, у которого ответ в истории есть.

    Долю неотвечаемых пересчитывать здесь незачем: её проверяет загрузчик на
    входе, и повтор был бы копией его условия. Здесь утверждается следствие —
    что неотвечаемые в наборе физически есть.
    """
    assert anchor_cases, "эталонный набор пуст"

    for case in anchor_cases:
        assert case.question.strip(), f"{case.id}: пустой вопрос"
        assert case.answer_text.strip(), f"{case.id}: пустой ожидаемый ответ"
        assert case.origin in {"manifest", "manual"}, f"{case.id}: неизвестное происхождение"

    unanswerable = [case for case in anchor_cases if case.unanswerable]
    assert unanswerable, "контрольных неотвечаемых вопросов нет — ASK-05 измерять нечем"
    for case in unanswerable:
        assert not case.expected_sources, f"{case.id}: у неотвечаемого якоря есть источник"

    for case in (item for item in anchor_cases if not item.unanswerable):
        assert case.expected_sources, f"{case.id}: отвечаемый якорь без источника"
        assert all(source.quote.strip() for source in case.expected_sources), (
            f"{case.id}: источник с пустой цитатой — сверять ответ не с чем"
        )

    for case in anchor_cases:
        for distractor in case.distractors:
            assert distractor.why.strip(), f"{case.id}: дистрактор без объяснения"


def test_the_manual_layer_is_declared_and_marked_as_such() -> None:
    """Ручной слой D-26 объявлен формой; наполняет его план ``02-18``.

    Узел существует, чтобы пустота слоя была ОБЪЯВЛЕННОЙ, а не случайной:
    пустой кортеж без узла неотличим от кортежа, который кто-то очистил.
    Когда ``02-18`` его наполнит, узел продолжит стеречь единственное правило
    слоя — происхождение записи.
    """
    assert all(case.origin == "manual" for case in MANUAL_CASES), (
        "в ручном слое запись с чужим происхождением: перегенерация сида её не воспроизведёт"
    )
