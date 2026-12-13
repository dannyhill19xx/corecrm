"""Правила сделки — арифметика, и она проверяется списком словарей.

Ни одного контейнера в файле нет и не будет: длина имени, форма кода валюты и
масштаб суммы проверяются на списках, и платить поднятием PostgreSQL за
сравнение двух ``Decimal`` — это ровно то, от чего отказался
``app/custom_fields.py:13-16``. Живая база в этом плане проверяет ДРУГОЕ —
что те же правила стоят ``CHECK``-ограничениями ревизии ``0036`` и что единица
суммы переживает круг «записал — прочитал» (``tests/integration/
test_deal_references.py``), и это другие утверждения.

Что именно ловится, по одному симптому на узел:

* **``0`` приравняли к ``None``.** «0 ₽» утверждает, что сумма известна и равна
  нулю; отсутствие сегмента — что её не заводили (``10-UI-SPEC § Деньги``).
  Это единственные два значения, на которых правильная реализация отличается
  от неправильной, и узел стоит на ОБОИХ поимённо.
* **Сумма прошла с тремя знаками после запятой.** База хранит ``numeric(14,2)``
  и ОКРУГЛИЛА БЫ молча — то есть человек ввёл бы 0,005, а прочитал 0,01, и это
  выглядело бы исправной подписью.
* **Сумма принята ``float``.** ``float`` не представляет ``450000.50`` точно, и
  первая же сумма с копейками разошлась бы с базой в последнем знаке.
* **Код валюты прошёл строчными или кириллицей.** Тот же текст стоит
  ``CHECK``-ограничением ревизии: приложение обязано отказать раньше и
  понятнее, база — отказать вообще всегда.
* **Имя сделки прошло пустым или с переводом строки.** Имя обязательно
  (P10-09): сделка без имени — карточка, которую нельзя опознать на доске.
* **Модуль пошёл в инфраструктуру.** Канарейка разбирает исходник на импорты
  тем же читателем, что стережёт ``stages.py``; собственная проба читателя
  обеими половинами живёт рядом с ним (``test_stage_rules.py``), и второй
  экземпляр читателя здесь был бы вторым домом того же гейта.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.deals.deal import (
    AMOUNT_MAX_DIGITS,
    AMOUNT_NEGATIVE,
    AMOUNT_SCALE,
    AMOUNT_TOO_LARGE,
    AMOUNT_TOO_PRECISE,
    CURRENCY_FORM,
    CURRENCY_PATTERN,
    DEAL_TITLE_MAX,
    TITLE_CONTROL_CHARACTER,
    TITLE_EMPTY,
    TITLE_TOO_LONG,
    DealInvariantError,
    amount_requires_currency,
    validate_amount,
    validate_currency,
    validate_title,
)
from tests.unit.test_stage_rules import infrastructure_in

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

DEAL_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "deals" / "deal.py"

#: Известное значение задачи Б контракта (``10-UI-SPEC § Задача Б``): сделка
#: на 450 000,50 обязана читаться обратно РОВНО как 450000.50, а не как
#: 45000050. Здесь это же число проверяет масштаб; круг через базу — в
#: ``test_deal_references.py``.
KNOWN_AMOUNT: Final = Decimal("450000.50")


# ---------------------------------------------------------------------------
# Имя: таблица случаев
# ---------------------------------------------------------------------------

#: Случаи отказа имени. Список СЛОВАРЕЙ: имя случая печатается в отказе узла,
#: и «случай 3 из 5» читателю ничего не говорит.
TITLE_REJECTIONS: Final[list[dict[str, Any]]] = [
    {"name": "пустая строка", "title": "", "message": TITLE_EMPTY},
    {"name": "одни пробелы", "title": "   \t ", "message": TITLE_EMPTY},
    {
        "name": "на знак длиннее предела",
        "title": "х" * (DEAL_TITLE_MAX + 1),
        "message": TITLE_TOO_LONG,
    },
    {
        "name": "перевод строки внутри",
        "title": "Поставка\nщитов",
        "message": TITLE_CONTROL_CHARACTER,
    },
    {"name": "табуляция внутри", "title": "Поставка\tщитов", "message": TITLE_CONTROL_CHARACTER},
]


@pytest.mark.parametrize("case", TITLE_REJECTIONS, ids=lambda case: str(case["name"]))
def test_the_title_is_rejected_with_its_own_message(case: dict[str, Any]) -> None:
    """Каждый отказ имени — своим текстом, и поле названо.

    Три разных починки («введите имя», «укоротите», «уберите перевод строки»)
    обязаны приходить тремя разными текстами: один общий отказ отправил бы
    человека перебирать.
    """
    with pytest.raises(DealInvariantError) as caught:
        validate_title(case["title"])
    assert caught.value.field == "title"
    assert str(caught.value) == case["message"], (
        f"случай «{case['name']}» отказан не тем текстом: {caught.value!s}"
    )


def test_the_title_is_returned_trimmed_and_the_limit_counts_after_trimming() -> None:
    """Возвращается ОБРЕЗАННОЕ имя, и предел считается после обрезки.

    «Сто двадцать знаков и два пробела» — это сто двадцать знаков, и отказывать
    на них значило бы отказывать за то, чего в базе не окажется.
    """
    assert validate_title("  Поставка щитов, 2 очередь  ") == "Поставка щитов, 2 очередь"
    exact = "х" * DEAL_TITLE_MAX
    assert validate_title(f"  {exact}  ") == exact


def test_the_title_limit_is_one_hundred_and_twenty() -> None:
    """Число объявлено ЗДЕСЬ и в ревизии ``0036``; расхождение ловит узел схемы."""
    assert DEAL_TITLE_MAX == 120


# ---------------------------------------------------------------------------
# Сумма: ноль и None — два РАЗНЫХ узла
# ---------------------------------------------------------------------------


def test_zero_is_a_lawful_amount_and_stays_zero() -> None:
    """``0`` — законное значение: сумма известна и равна нулю.

    Отдельный узел, а не строка таблицы: реализация ``amount or None``
    зелена на всех остальных значениях и красна ровно здесь.
    """
    got = validate_amount(Decimal(0))
    assert got is not None, "ноль превратился в None: «0 ₽» перестал отличаться от «суммы нет»"
    assert got == Decimal("0.00")


def test_none_is_the_absence_of_an_amount_and_stays_none() -> None:
    """``None`` — суммы не заводили; сегмента на карточке нет вовсе.

    Второй из двух узлов, на которых правильная реализация отличается от
    неправильной: ``validate_amount(None)`` обязан вернуть ``None``, а не
    ``Decimal(0)`` — иначе каждая незаполненная сделка печатала бы «0 ₽».
    """
    assert validate_amount(None) is None


def test_the_known_amount_survives_validation_exactly() -> None:
    """450 000,50 читается обратно РОВНО как 450000.50 — не 45000050 и не 450000.5."""
    got = validate_amount(KNOWN_AMOUNT)
    assert got is not None
    assert got == KNOWN_AMOUNT
    assert str(got) == "450000.50", f"масштаб суммы потерян: {got!s}"


def test_a_fraction_of_less_than_a_kopeck_is_rejected_not_rounded() -> None:
    """Три знака после запятой — отказ, а не молчаливое округление базой."""
    with pytest.raises(DealInvariantError) as caught:
        validate_amount(Decimal("0.005"))
    assert caught.value.field == "amount"
    assert str(caught.value) == AMOUNT_TOO_PRECISE


def test_a_negative_amount_is_rejected() -> None:
    """Отрицательная сумма — дефект ввода; тот же ``CHECK`` стоит в ревизии."""
    with pytest.raises(DealInvariantError) as caught:
        validate_amount(Decimal("-1"))
    assert caught.value.field == "amount"
    assert str(caught.value) == AMOUNT_NEGATIVE


def test_an_amount_beyond_fourteen_digits_is_rejected() -> None:
    """Предел ``numeric(14,2)``: двенадцать знаков до запятой — последняя законная."""
    largest = Decimal("999999999999.99")
    assert validate_amount(largest) == largest
    with pytest.raises(DealInvariantError) as caught:
        validate_amount(Decimal("1000000000000"))
    assert str(caught.value) == AMOUNT_TOO_LARGE
    assert AMOUNT_MAX_DIGITS == 14
    assert AMOUNT_SCALE == 2


def test_a_float_is_refused_outright() -> None:
    """``float`` не представляет ``450000.50`` точно — сумма принимается только ``Decimal``.

    ``TypeError``, а не отказ формы: это ошибка вызывающего кода, а не ввода
    человека, и показывать её человеку нечем.
    """
    with pytest.raises(TypeError):
        validate_amount(450000.50)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Валюта
# ---------------------------------------------------------------------------

CURRENCY_REJECTIONS: Final[list[dict[str, Any]]] = [
    {"name": "кириллица", "code": "руб"},
    {"name": "строчные", "code": "rub"},
    {"name": "два знака", "code": "RU"},
    {"name": "четыре знака", "code": "RUBL"},
    {"name": "с пробелом", "code": " RUB"},
    {"name": "пустая", "code": ""},
]


@pytest.mark.parametrize("case", CURRENCY_REJECTIONS, ids=lambda case: str(case["name"]))
def test_a_currency_code_off_the_form_is_rejected(case: dict[str, Any]) -> None:
    with pytest.raises(DealInvariantError) as caught:
        validate_currency(case["code"])
    assert caught.value.field == "currency"
    assert str(caught.value) == CURRENCY_FORM, (
        f"случай «{case['name']}» отказан не тем текстом: {caught.value!s}"
    )


def test_a_three_letter_upper_case_code_passes_unchanged() -> None:
    assert validate_currency("RUB") == "RUB"
    assert validate_currency("EUR") == "EUR"


def test_the_currency_pattern_is_the_one_the_revision_carries() -> None:
    """Тот же текст стоит ``CHECK``-ограничением ``deal_currency_form_ck``.

    Без PCRE-шорткатов (``\\d``/``\\w``): образец уедет в tool-схему агента,
    а JSON Schema → GBNF их не поддерживает (``app/custom_fields.py``).
    """
    assert CURRENCY_PATTERN == "^[A-Z]{3}$"
    assert "\\" not in CURRENCY_PATTERN


# ---------------------------------------------------------------------------
# Сумма без валюты — дефект, объявленный здесь
# ---------------------------------------------------------------------------

PAIRS: Final[list[dict[str, Any]]] = [
    {"name": "сумма без валюты", "amount": Decimal("1"), "currency": None, "defect": True},
    {
        "name": "НОЛЬ без валюты — тоже сумма",
        "amount": Decimal(0),
        "currency": None,
        "defect": True,
    },
    {"name": "ни суммы, ни валюты", "amount": None, "currency": None, "defect": False},
    {"name": "сумма с валютой", "amount": Decimal("1"), "currency": "RUB", "defect": False},
    {"name": "валюта до суммы — законно", "amount": None, "currency": "RUB", "defect": False},
]


@pytest.mark.parametrize("case", PAIRS, ids=lambda case: str(case["name"]))
def test_an_amount_without_a_currency_is_the_named_defect(case: dict[str, Any]) -> None:
    """Обе половины: сумма без валюты — дефект, валюта без суммы — нет.

    Валюта, выбранная до того, как названа сумма, — законное состояние Sheet
    «Новая сделка»; узел, знающий только про отказ, зелен и у правила, которое
    запрещает оба случая.
    """
    assert amount_requires_currency(case["amount"], case["currency"]) is case["defect"], (
        f"случай «{case['name']}» оценён неверно"
    )


# ---------------------------------------------------------------------------
# Единица суммы объявлена докстрокой, и канарейка чистоты
# ---------------------------------------------------------------------------


def test_the_unit_of_the_amount_is_named_in_the_module_docstring() -> None:
    """Единица объявлена числом и словом: ``numeric(14,2)`` и «рубл».

    Комментарий без единицы читается как «то, что первым придёт в голову»
    (``10-UI-SPEC § Задача Б``); узел на слове держит абзац от стилевого
    сокращения. Читается ИСХОДНИК, а не ``__doc__``: ``-OO`` вырезает докстроки.
    """
    source = DEAL_SOURCE.read_text(encoding="utf-8")
    docstring = source.split('"""', 2)[1]
    assert "numeric(14,2)" in docstring, "докстрока не называет тип хранения"
    assert "рубл" in docstring.lower(), "докстрока не называет единицу словом"
    assert "100 раз" in docstring, "докстрока не называет цену ошибки"


def test_the_rules_module_is_pure() -> None:
    """Ни ``psycopg``, ни ``pydantic``, ни адаптеров, ни поверхностей.

    Утверждается РАЗБОРОМ ИСХОДНИКА тем же читателем, что у ``stages.py``.
    """
    found = infrastructure_in(DEAL_SOURCE.read_text(encoding="utf-8"))
    assert found == set(), (
        f"чистый модуль правил пошёл в инфраструктуру: {sorted(found)}. Чтение "
        f"сделок живёт в app/queries/deals.py (план 10-09), SQL — там же"
    )
