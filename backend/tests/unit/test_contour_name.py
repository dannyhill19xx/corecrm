"""Имя контура не принимает управляющих символов (``D-12-40``, ``UR-10``, критерий 26 § Phase 12.1).

Имя контура печатают верхняя панель и экран выбора контура (409). До плана ``12.1-23``
:func:`~corecrm.app.commands.tenant_create.validate_contour_name` проверяла только пустоту и
длину, и в кластере разработки лежит контур с именем, несущим U+0090 (C1): невидимый «знак» на
панели. Правило — по КАТЕГОРИЯМ Юникода ``Cc`` (C0, DEL, C1) и ``Cf`` (невидимые знаки формата:
U+200B, U+FEFF), а не по диапазону ``< " "``: диапазон пропускает C1 и знаки формата.

Что ловится, по одному симптому на узел:

* **C0 и C1 внутри имени прошли.** ``\\n``, ``\\t`` (C0), U+007F (DEL), U+0090 (C1) — отказ
  строкой правила.
* **Невидимый знак формата прошёл.** U+200B (нулевой ширины пробел) и U+FEFF — категория ``Cf``.
* **Правило отвергает лишнее.** Кириллица, пробелы внутри, ``Ð`` (U+00D0 — буква, символ из
  принятого в ``12-20`` имени), неразрывный пробел (``Zs``) — проходят: узел, проверяющий только
  отказ, зелен и у правила, отвергающего всё.
* **Отказ пришёл не строкой правила.** Команда ``tenant.create`` отвергает то же имя ТЕМ ЖЕ
  текстом и в поле ``display_name`` — правило одно, у команды и у прохода онбординга.
"""

from __future__ import annotations

import unicodedata
import uuid
from typing import Final

import pytest
from pydantic import ValidationError

from corecrm.app.commands import tenant_create

#: Имена с управляющим символом ВНУТРИ (края обрезаются до проверки — это правило имени, а
#: пробельные C0 по краям в базу не попадают). Кортеж: (символ, категория по Юникоду).
REFUSED: Final[tuple[tuple[str, str], ...]] = (
    ("\n", "Cc"),
    ("\t", "Cc"),
    ("\x7f", "Cc"),
    ("\x90", "Cc"),
    ("​", "Cf"),
    ("﻿", "Cf"),
)

#: Имена, которые правило обязано пропустить.
ACCEPTED: Final[tuple[str, ...]] = (
    "Контур выбора",
    "Контур выбора Ð",
    "Север и юг",
    "  Отступ по краям  ",
)


def test_the_refused_characters_are_the_categories_the_rule_names() -> None:
    """Таблица узла — действительно ``Cc``/``Cf``: иначе отказ доказывал бы не то правило."""
    for character, category in REFUSED:
        assert unicodedata.category(character) == category, (character, category)
    for name in ACCEPTED:
        assert not any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in name.strip()), name


#: Идентификаторы узлов — номер символа: имя узла с самим управляющим символом нечитаемо.
REFUSED_IDS: Final[list[str]] = [f"U+{ord(c):04X}" for c, _ in REFUSED]


@pytest.mark.parametrize(("character", "category"), REFUSED, ids=REFUSED_IDS)
def test_a_control_character_inside_the_name_is_refused(character: str, category: str) -> None:
    name = f"Контур{character}выбора"
    with pytest.raises(ValueError) as refused:
        tenant_create.validate_contour_name(name)
    text = str(refused.value)
    assert text.startswith("Имя контура содержит управляющий символ"), text
    assert f"U+{ord(character):04X}" in text, text


@pytest.mark.parametrize("name", ACCEPTED)
def test_an_ordinary_name_passes(name: str) -> None:
    assert tenant_create.validate_contour_name(name) == name.strip()


def test_the_command_refuses_the_same_name_with_the_same_text() -> None:
    with pytest.raises(ValidationError) as refused:
        tenant_create.CreateTenant(
            contour_id=uuid.uuid4(),
            slug="choice-c",
            display_name="Контур выбора \x90",
            timezone="Europe/Moscow",
        )
    errors = refused.value.errors()
    assert errors[0]["loc"] == ("display_name",), errors
    assert "Имя контура содержит управляющий символ U+0090" in str(refused.value)
