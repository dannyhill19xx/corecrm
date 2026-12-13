"""Ручной порядок задач внутри этапа — ранг на ``numeric``, и он проверяется арифметикой.

Контейнера в файле нет: правило ранга — чистые функции ``app/tasks/rank.py``, и
платить поднятием PostgreSQL за сложение двух чисел — ровно то, от чего отказался
``tests/unit/test_stage_rules.py``. Живая база проверяет ДРУГОЕ (два соединения,
план ``12.2-06``).

Что ловится, по одному симптому на узел:

* **«В начало» не встало перед первой.** ``rank_top`` обязан дать ``min − 1``, а
  пустой колонке — ноль.
* **«После якоря» вышло не строго между.** Ничья рангов законна только после
  отката (тай-брейк ``id``), но вставка обязана её не порождать: «отпустил сюда» —
  это место, а не случайный порядок двух равных.
* **Середина посчитана делением.** Деление ``Decimal`` округляет до точности
  контекста (28 знаков по умолчанию), и после ~90 вставок в одну точку середина
  совпадает с якорем. Узел предсказания прогоняет ИМЕННО это деление и утверждает
  две половины: наивная середина ничью даёт, текущая функция там же — нет.
* **Ловушка ``Inexact`` снята.** Функция, у которой точность занижена, а
  ловушки нет, молча округлила бы; с ловушкой — падает. Проба подменяет расчёт
  точности на 28 знаков и требует исключения, а не тихой ничьи.
* **Модуль пошёл в инфраструктуру.** Канарейка разбирает исходник на импорты —
  прибор взят у ``test_stage_rules.py`` импортом.
"""

from __future__ import annotations

import decimal
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Final

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from corecrm.app.tasks import rank
from corecrm.app.tasks.rank import rank_after, rank_top
from tests.unit.test_stage_rules import infrastructure_in

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

RANK_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "tasks" / "rank.py"

#: Сколько вставок «после якоря» в одну точку выдерживает правило в узлах.
#: Двести — с запасом больше точки срыва наивного деления (~90 при якоре 1 и
#: соседе 2): узел, гоняющий меньше точки срыва, был бы зелёным и у деления.
CHAIN: Final = 200


def _exact_midpoint(anchor: Decimal, following: Decimal) -> Fraction:
    """Середина в рациональных числах — эталон без единой цифры округления."""
    return (Fraction(anchor) + Fraction(following)) / 2


def _chain_after(anchor: Decimal, following: Decimal, inserts: int) -> list[Decimal]:
    """Вставки «после якоря» в ОДНУ точку: каждая новая встаёт между якорем и прошлой.

    Это худший случай роста длины ранга: каждый шаг делит один и тот же отрезок
    пополам у самого якоря. Возвращается цепочка в порядке колонки — от якоря к
    исходному соседу.
    """
    placed: list[Decimal] = []
    nearest = following
    for _ in range(inserts):
        nearest = rank_after(anchor, nearest)
        placed.append(nearest)
    return [anchor, *reversed(placed), following]


# ---------------------------------------------------------------------------
# «В начало»
# ---------------------------------------------------------------------------


def test_the_top_of_an_empty_stage_is_zero() -> None:
    """Пустой этап — ноль: первой задаче не с чем сравниваться."""
    assert rank_top(None) == Decimal(0)


def test_the_top_is_one_below_the_first() -> None:
    """``min − 1``: вычитание целого точно, длина ранга от этого не растёт."""
    assert rank_top(Decimal("3.5")) == Decimal("2.5")
    assert rank_top(Decimal(0)) == Decimal(-1)
    assert rank_top(Decimal(-7)) == Decimal(-8)


def test_the_top_keeps_every_digit_of_a_long_rank() -> None:
    """Длинный ранг (больше 28 знаков) не округляется при вычитании единицы.

    Без своей точности ``first - 1`` в контексте по умолчанию округлил бы
    тридцатизначный ранг — и «в начало» встало бы РАВНЫМ первому.
    """
    first = Decimal("0." + "1" * 40)
    top = rank_top(first)
    assert Fraction(top) == Fraction(first) - 1
    assert top < first


# ---------------------------------------------------------------------------
# «После якоря»
# ---------------------------------------------------------------------------


def test_after_the_last_is_one_above() -> None:
    """Соседа нет — ``anchor + 1``."""
    assert rank_after(Decimal(4), None) == Decimal(5)
    assert rank_after(Decimal("-0.5"), None) == Decimal("0.5")


def test_between_two_is_strictly_between_and_exact() -> None:
    """Середина строго между и равна рациональной середине без округления."""
    got = rank_after(Decimal(1), Decimal(2))
    assert Decimal(1) < got < Decimal(2)
    assert Fraction(got) == _exact_midpoint(Decimal(1), Decimal(2))


@pytest.mark.parametrize(
    ("anchor", "following"),
    [(Decimal(2), Decimal(2)), (Decimal(3), Decimal(2)), (Decimal("1.5"), Decimal("1.50"))],
    ids=["равные", "сосед меньше якоря", "равные с разной записью"],
)
def test_a_following_rank_not_above_the_anchor_is_refused(
    anchor: Decimal, following: Decimal
) -> None:
    """«Следующий» не больше якоря — это не сосед, а дефект чтения: отказ, а не ранг."""
    with pytest.raises(ValueError, match="строго больше"):
        rank_after(anchor, following)


@pytest.mark.parametrize(
    "value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")], ids=str
)
def test_a_non_finite_rank_is_refused(value: Decimal) -> None:
    """``numeric`` в PostgreSQL умеет ``NaN`` и бесконечность; порядком они не являются."""
    with pytest.raises(ValueError, match="конечн"):
        rank_top(value)
    with pytest.raises(ValueError, match="конечн"):
        rank_after(value, None)
    with pytest.raises(ValueError, match="конечн"):
        rank_after(Decimal(0), value)


# ---------------------------------------------------------------------------
# Цепочка вставок в одну точку — свойство
# ---------------------------------------------------------------------------

#: Ранги, которые реально живут в колонке: целые (засев ревизии — ``row_number``),
#: «в начало» (целые со знаком минус) и середины (конечные двоичные дроби).
_RANKS: Final = st.decimals(
    min_value=Decimal("-1000000"),
    max_value=Decimal("1000000"),
    allow_nan=False,
    allow_infinity=False,
    places=6,
)


@settings(max_examples=60, deadline=None)
@given(anchor=_RANKS, gap=_RANKS.filter(lambda value: value > 0), inserts=st.integers(1, CHAIN))
def test_inserts_after_one_anchor_stay_strictly_ordered_and_exact(
    anchor: Decimal, gap: Decimal, inserts: int
) -> None:
    """N ≤ 200 вставок «после якоря» в одну точку — строго возрастающая цепочка без ничьих.

    Каждая середина утверждается равной рациональной середине: функция, которая
    «почти» делит пополам, прошла бы проверку порядка и копила бы ошибку до ничьей.
    """
    following = anchor + gap
    chain = _chain_after(anchor, following, inserts)
    assert all(left < right for left, right in pairwise(chain)), (
        "цепочка вставок не строго возрастает — ничья или переворот"
    )
    assert len(set(chain)) == len(chain), "в цепочке есть равные ранги"
    nearest = following
    for placed in reversed(chain[1:-1]):
        assert Fraction(placed) == _exact_midpoint(anchor, nearest), (
            f"середина {placed} не равна точной середине {anchor} и {nearest}"
        )
        nearest = placed


def test_the_naive_division_ties_where_the_rule_does_not() -> None:
    """Предсказание с пробой срывом внутри узла: ``(a+b)/2`` в 28 знаках даёт ничью.

    Якорь 1, сосед 2: середины — ``1 + 2^-k``. В 28 значащих цифрах эта запись
    помещается, пока ``2^-k`` больше ``10^-27``, то есть примерно до 90-й вставки.
    Узел прогоняет НАИВНОЕ деление и требует ничьей в пределах цепочки (иначе
    предсказание неверно и узел ничего не стережёт), затем — что текущая функция
    на тех же входах ничьей не даёт.
    """
    anchor, following = Decimal(1), Decimal(2)
    tie_at: int | None = None
    with localcontext() as ctx:
        ctx.prec = 28
        nearest = following
        for step in range(1, CHAIN + 1):
            naive = (anchor + nearest) / 2
            if naive in (anchor, nearest):
                tie_at = step
                break
            nearest = naive
    assert tie_at is not None, "наивное деление не дало ничьей — предсказание неверно"
    assert 80 <= tie_at <= 100, f"ничья наивного деления на шаге {tie_at}, ожидалось ~90"

    chain = _chain_after(anchor, following, CHAIN)
    assert len(set(chain)) == len(chain), "текущая функция дала ничью там, где ждали деления"


def test_the_inexact_trap_fires_instead_of_a_silent_tie(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ловушка ``Inexact`` взведена: заниженная точность — исключение, а не ничья.

    Проба подменяет расчёт точности на 28 знаков (контекст по умолчанию). С
    ловушкой цепочка обрывается исключением ``decimal.Inexact``; без ловушки —
    дошла бы до конца с равными рангами внутри.
    """
    monkeypatch.setattr(rank, "_exact_prec", lambda *_: 28)
    with pytest.raises(decimal.Inexact):
        _chain_after(Decimal(1), Decimal(2), CHAIN)


def test_the_rule_does_not_leak_its_context() -> None:
    """Точность и ловушка живут в ``localcontext``: снаружи контекст прежний."""
    before = decimal.getcontext().copy()
    rank_after(Decimal(1), Decimal(2))
    rank_top(Decimal("0." + "3" * 40))
    after = decimal.getcontext()
    assert after.prec == before.prec
    assert after.traps[decimal.Inexact] == before.traps[decimal.Inexact]


# ---------------------------------------------------------------------------
# Чистота модуля
# ---------------------------------------------------------------------------


def test_the_rank_module_is_pure() -> None:
    """Ни ``psycopg``, ни ``pydantic``, ни адаптеров — разбором исходника."""
    found = infrastructure_in(RANK_SOURCE.read_text(encoding="utf-8"))
    assert found == set(), f"модуль ранга пошёл в инфраструктуру: {sorted(found)}"
