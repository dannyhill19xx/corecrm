"""Порядок применения отката — чистая функция, и потому property-тест.

Внутри ОДНОГО действия порядок обратных диффов держит ``_CHANGES_SQL``
(``order by c.id desc``, ``action_revert.py``) и его property-тест в
``test_revert.py``. Между действиями предмета такого не было вовсе: уровни 2 и 3
впервые откатывают НЕСКОЛЬКО действий одной командой, и порядок между ними —
ровно то же свойство и ровно с тем же доводом.

**Довод, ради которого узел существует.** Действия, применённые в прямом
порядке, оставляют промежуточное состояние, которого не было НИКОГДА: правка
№2 поверх правки №1 откатывается первой, иначе обратный дифф №1 вернёт значение,
поверх которого №2 уже успело записать своё. Свойство формулируется одной
строкой — «строго убывает» — и потому проверяется на произвольном множестве, а
не на трёх примерах, которые автор придумал сам.

Без БД намеренно: предмет — функция, а не запрос. Узел идёт в БЫСТРОЙ полосе,
где обратная связь измеряется секундами.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Final

from hypothesis import given
from hypothesis import strategies as st

from corecrm.app.queries.revert_scope import revert_order

#: Номера действий — bigint журнала. Диапазон широкий намеренно: журнал
#: бессрочен, и номер за пределами int32 в нём законен.
ACTION_IDS: Final = st.lists(st.integers(min_value=1, max_value=2**40), min_size=0, max_size=40)


def strictly_decreasing(numbers: list[int]) -> bool:
    """Проверяемое свойство, выписанное ОДИН раз.

    Живёт отдельной функцией, потому что её проверяет и сама проба, и канарейка
    ниже. Два написания одного предиката разошлись бы, и канарейка перестала бы
    стеречь то, что стережёт узел.
    """
    return all(earlier > later for earlier, later in pairwise(numbers))


@given(action_ids=ACTION_IDS)
def test_the_order_of_application_is_strictly_decreasing(action_ids: list[int]) -> None:
    """Более позднее действие откатывается раньше — на любом множестве номеров."""
    assert strictly_decreasing(revert_order(action_ids)), (
        f"порядок применения не убывает строго: {revert_order(action_ids)}"
    )


@given(action_ids=ACTION_IDS)
def test_the_order_keeps_every_action_and_invents_none(action_ids: list[int]) -> None:
    """Множество сохраняется целиком: ни одно действие не потеряно и не выдумано.

    Половина, без которой первый узел зелен на функции ``return []``: пустой
    список убывает строго.
    """
    assert set(revert_order(action_ids)) == set(action_ids)


@given(action_ids=ACTION_IDS)
def test_a_repeated_number_is_applied_once(action_ids: list[int]) -> None:
    """Повтор в множестве даёт ОДНО применение.

    Второе применение к тому же действию — это ``ALREADY_UNDONE`` в середине
    цепочки, то есть отказ команды на половине предмета. Дедупликация здесь
    вторая половина того же рубежа, что ``union`` (а не ``union all``) в
    селекторе: одно свойство, два носителя, и оба обязаны его держать.
    """
    doubled = revert_order([*action_ids, *action_ids])
    assert doubled == revert_order(action_ids)
    assert len(doubled) == len(set(doubled))


@given(action_ids=ACTION_IDS)
def test_ordering_an_ordered_set_changes_nothing(action_ids: list[int]) -> None:
    """Идемпотентность: порядок применения — свойство множества, а не истории."""
    once = revert_order(action_ids)
    assert revert_order(once) == once


def test_the_property_actually_catches_the_wrong_order() -> None:
    """Канарейка: предикат краснеет на возрастающем порядке.

    Без неё «строго убывает» неотличимо от «что-нибудь вернулось»: проба,
    зелёная на неверном ответе, пробой не является (находка 05-18).
    """
    assert not strictly_decreasing([1, 2, 3]), "предикат пропускает возрастающий порядок"
    assert not strictly_decreasing([3, 3, 1]), "предикат пропускает повтор"
    assert strictly_decreasing([3, 2, 1])
    assert strictly_decreasing([])
