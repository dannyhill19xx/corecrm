"""Критерий 2 / PLAT-03: правила темы — контраст и серый проверяются на ЗАПИСИ.

Решение владельца B2: «контраст не ниже 4,5:1 проверяется на записи, и запись
отказывает». UI-SPEC фазы 12 добавляет вторую проверку (P12-06 б: акцент против
трёх поверхностей своей темы не ниже 3:1 — кольцо фокуса и полоса активного
пункта небуквенные, WCAG 1.4.11) и требование серого текста на акценте (P12-26).

**Числа узлов — не выдуманы, а взяты из UI-SPEC § Color дословно.** Каждое
вычислено исследованием 2026-11-08 и перепроверено исполнителем плана ``12-08``
независимой копией формул (``scratchpad/12-08-numbers.py``: 24 контраста и 7
яркостей, расхождений ноль). Узел, считающий «правильное» число той же функцией,
которую проверяет, согласился бы сам с собой; здесь ожидание — текст контракта.

**Отбрасывание, а не округление.** Отказавшее значение 4,497 обязано печататься
«4,49»: строка «контраст 4,50:1, нужно не меньше 4,5:1» — отказ, который сам
себе противоречит. Сравнение с порогом — по СЫРОМУ числу, печать — после.

**Строки — дословно.** Текст отказа — контракт с оператором (§ Copywriting
«Тема»), поэтому узлы сравнивают строку целиком, а не ищут в ней слово: опечатка
в строке продукта — красный узел, а не находка ручной приёмки.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from corecrm.app.theme.rules import (
    SURFACE_CONTRAST_MIN,
    SURFACE_WORDS,
    SURFACES,
    TEXT_CONTRAST_MIN,
    Accent,
    accent_or_raise,
    validate_accent,
)
from corecrm.domain.contrast import contrast, luminance, shown

#: Палитра скелета, переведённая ОТСЕЧЕНИЕМ (P12-07): светлый `#00a27c`/`#161616`,
#: тёмный `#19ebbf`/`#0f0f0f`.
SKELETON: dict[str, dict[str, object]] = {
    "light": {"accent": "#00a27c", "accent_foreground": "#161616"},
    "dark": {"accent": "#19ebbf", "accent_foreground": "#0f0f0f"},
}

#: Та же палитра, переведённая сокращением хромы по CSS Color 4: светлый акцент
#: `#00a17c`. Канарейка P12-07 держится при ОБОИХ способах (UI-SPEC § Color).
SKELETON_CSS4: dict[str, dict[str, object]] = {
    "light": {"accent": "#00a17c", "accent_foreground": "#161616"},
    "dark": {"accent": "#19ebbf", "accent_foreground": "#0f0f0f"},
}

#: Образец заказчика из § Stitch и § Density Acceptance.
SAMPLE: dict[str, dict[str, object]] = {
    "light": {"accent": "#2d5bd1", "accent_foreground": "#ffffff"},
    "dark": {"accent": "#7aa5ff", "accent_foreground": "#111111"},
}


def palette(
    light: tuple[object, object] | None = None, dark: tuple[object, object] | None = None
) -> dict[str, dict[str, object]]:
    """Раздел ``theme`` в форме TOML: образец заказчика, где не сказано иначе."""
    section = {name: dict(values) for name, values in SAMPLE.items()}
    if light is not None:
        section["light"] = {"accent": light[0], "accent_foreground": light[1]}
    if dark is not None:
        section["dark"] = {"accent": dark[0], "accent_foreground": dark[1]}
    return section


# --- числа UI-SPEC § Color «Числа проверок контраста» -------------------------

#: (цвет, цвет, печать) — все 24 числа таблицы и строк отказа, дословно.
UI_SPEC_CONTRASTS: tuple[tuple[str, str, str], ...] = (
    # светлая: текст на акценте — скелет отсечением, скелет CSS Color 4, образец
    ("#161616", "#00a27c", "5,56"),
    ("#161616", "#00a17c", "5,50"),
    ("#ffffff", "#2d5bd1", "5,95"),
    # светлая: акцент / background
    ("#00a27c", "#fcfcfc", "3,16"),
    ("#00a17c", "#fcfcfc", "3,20"),
    ("#2d5bd1", "#fcfcfc", "5,80"),
    # светлая: акцент / card, raised
    ("#00a27c", "#ffffff", "3,25"),
    ("#00a17c", "#ffffff", "3,28"),
    ("#2d5bd1", "#ffffff", "5,95"),
    # светлая: акцент / muted — НЕ проверяется, но число записано контрактом
    ("#00a27c", "#f2f2f2", "2,90"),
    ("#00a17c", "#f2f2f2", "2,93"),
    ("#2d5bd1", "#f2f2f2", "5,31"),
    # тёмная: текст на акценте — скелет, образец
    ("#0f0f0f", "#19ebbf", "12,48"),
    ("#111111", "#7aa5ff", "7,78"),
    # тёмная: акцент / background, card, raised — скелет, образец
    ("#19ebbf", "#0f0f0f", "12,48"),
    ("#7aa5ff", "#0f0f0f", "7,89"),
    ("#19ebbf", "#181818", "11,56"),
    ("#7aa5ff", "#181818", "7,31"),
    ("#19ebbf", "#1f1f1f", "10,73"),
    ("#7aa5ff", "#1f1f1f", "6,79"),
    # отказы § Color «Отказы, на которых проверяется сама проверка»
    ("#ffffff", "#4c7dff", "3,69"),
    ("#fbfbfb", "#00a17f", "3,16"),
    ("#ffffff", "#1f3a93", "10,07"),
    ("#1f3a93", "#1f1f1f", "1,63"),
)


@pytest.mark.parametrize(("first", "second", "printed"), UI_SPEC_CONTRASTS)
def test_every_ui_spec_contrast_reproduces_to_the_hundredth(
    first: str, second: str, printed: str
) -> None:
    """Число контракта = число продукта, до сотых, в обе стороны пары."""
    assert shown(contrast(first, second)) == printed
    assert contrast(first, second) == contrast(second, first), "контраст обязан быть симметричным"


#: Яркости таблицы поверхностей сервера и `muted` (§ Color), четыре знака.
#: Яркость — число ТАБЛИЦЫ, а не строки отказа: печатается округлением
#: (`#0f0f0f` = 0,004777 → «0,0048»), отбрасывание касается только контраста.
UI_SPEC_LUMINANCES: tuple[tuple[str, str], ...] = (
    ("#fcfcfc", "0,9734"),
    ("#ffffff", "1,0000"),
    ("#0f0f0f", "0,0048"),
    ("#181818", "0,0091"),
    ("#1f1f1f", "0,0137"),
    ("#f2f2f2", "0,8879"),
    ("#242424", "0,0176"),
)


@pytest.mark.parametrize(("colour", "printed"), UI_SPEC_LUMINANCES)
def test_every_ui_spec_luminance_reproduces_to_four_places(colour: str, printed: str) -> None:
    assert f"{luminance(colour):.4f}".replace(".", ",") == printed


def test_the_ratio_is_truncated_and_never_rounded_up() -> None:
    """4,497 — «4,49», а не «4,50»: отказ не может печатать число не ниже порога."""
    assert shown(4.497) == "4,49"
    assert shown(4.5) == "4,50"
    assert shown(21.0) == "21,00"
    assert shown(2.999) == "2,99"


def test_truncation_does_not_lose_a_hundredth_to_binary_floats() -> None:
    """Правка образца RESEARCH: ``floor(r * 100) / 100`` печатает 1,13 как «1,12».

    ``1.13 * 100 == 112.99999999999999`` в двоичной плавающей точке, и пол
    отбрасывает целую сотую. Замер исполнителя: так ошибаются 141 из 2100
    значений с двумя знаками в диапазоне 1,00–21,99. Продукт отбрасывает по
    десятичной записи числа (кратчайшей, возвращающей то же число).
    """
    assert shown(1.13) == "1,13"
    assert shown(2.01) == "2,01"
    assert shown(4.29) == "4,29"


# --- поверхности ----------------------------------------------------------------


def test_the_server_surfaces_are_the_six_ui_spec_numbers() -> None:
    """Таблица сервера — дословно § Color (с `index.css` её сверяет boundary-узел)."""
    assert SURFACES == {
        "light": {"background": "#fcfcfc", "card": "#ffffff", "raised": "#ffffff"},
        "dark": {"background": "#0f0f0f", "card": "#181818", "raised": "#1f1f1f"},
    }
    assert SURFACE_WORDS == {
        "background": "фоном страницы",
        "card": "поверхностью карточек и панелей",
        "raised": "поверхностью всплывающих слоёв",
    }


def test_muted_is_not_a_checked_surface_and_checking_it_would_refuse_the_skeleton() -> None:
    """P12-06: `muted` не проверяется — это замер, а не послабление.

    Собственный светлый акцент скелета даёт на `muted` 2,90:1: проверка, которая
    его включает, отвергла бы палитру самого продукта. Узел держит обе половины:
    `muted` в таблице нет, и причина этого — число, а не вкус.
    """
    for theme, surfaces in SURFACES.items():
        assert "muted" not in surfaces, f"`muted` в таблице поверхностей темы {theme}"
    muted_light = "#f2f2f2"
    assert contrast("#00a27c", muted_light) < SURFACE_CONTRAST_MIN
    assert shown(contrast("#00a27c", muted_light)) == "2,90"


# --- принятые палитры (канарейки) -------------------------------------------------


@pytest.mark.parametrize("section", [SKELETON, SKELETON_CSS4], ids=["clip", "css-color-4"])
def test_the_skeleton_palette_is_accepted_under_both_conversions(
    section: Mapping[str, object],
) -> None:
    """Канарейка P12-07 / § Density 5: палитра скелета проходит собственные правила.

    Проба срывом (в) плана: `muted` в таблице поверхностей — узел краснеет.
    """
    assert validate_accent(section) == []


def test_the_sample_customer_palette_is_accepted() -> None:
    assert validate_accent(SAMPLE) == []
    assert accent_or_raise(SAMPLE) == Accent(
        accent_light="#2d5bd1",
        accent_foreground_light="#ffffff",
        accent_dark="#7aa5ff",
        accent_foreground_dark="#111111",
    )


def test_no_accent_at_all_is_not_an_error() -> None:
    """Темы нет — нечего проверять: отсутствие раздела тему не снимает (P12-23)."""
    assert validate_accent({}) == []
    assert accent_or_raise({}) is None
    assert validate_accent({"logo": "brand/logo.png"}) == []


# --- три отказа контраста § Color -----------------------------------------------

LIGHT_TEXT_REFUSAL = (
    "theme.light: текст на акценте не читается — контраст 3,69:1 между "
    "accent_foreground #ffffff и accent #4c7dff, нужно не меньше 4,5:1"
)

DARK_SURFACE_REFUSAL = (
    "theme.dark: акцент сливается с поверхностью всплывающих слоёв — контраст 1,63:1 "
    "между accent #1f3a93 и #1f1f1f, нужно не меньше 3:1, иначе кольцо фокуса и полоса "
    "активного пункта станут невидимы"
)


def test_text_below_four_and_a_half_is_refused_with_its_number() -> None:
    assert validate_accent(palette(light=("#4c7dff", "#ffffff"))) == [LIGHT_TEXT_REFUSAL]


def test_the_skeleton_p1_3_defect_reproduced_by_data_is_refused() -> None:
    """`#fbfbfb` на `#00a17f` — дефект P1-3 скелета, воспроизведённый данными."""
    assert validate_accent(palette(light=("#00a17f", "#fbfbfb"))) == [
        "theme.light: текст на акценте не читается — контраст 3,16:1 между "
        "accent_foreground #fbfbfb и accent #00a17f, нужно не меньше 4,5:1"
    ]


def test_an_accent_merging_with_a_surface_names_the_worst_of_three() -> None:
    """Тёмно-синий проходит текст (10,07:1), но кольцо фокуса на диалоге — 1,63:1.

    Против фона 1,90, против карточки 1,76, против всплывающих слоёв 1,63: строка
    называет ХУДШУЮ поверхность, одну.
    """
    assert shown(contrast("#ffffff", "#1f3a93")) == "10,07"
    assert validate_accent(palette(dark=("#1f3a93", "#ffffff"))) == [DARK_SURFACE_REFUSAL]


def test_the_threshold_is_compared_on_the_raw_number_and_printed_truncated() -> None:
    """`#ffffff` на `#008580` = 4,49995…: отказ, и печать «4,49», а не «4,50»."""
    raw = contrast("#ffffff", "#008580")
    assert 4.49 < raw < TEXT_CONTRAST_MIN
    assert validate_accent(palette(light=("#008580", "#ffffff"))) == [
        "theme.light: текст на акценте не читается — контраст 4,49:1 между "
        "accent_foreground #ffffff и accent #008580, нужно не меньше 4,5:1"
    ]


# --- серый (P12-26) ---------------------------------------------------------------

GREY_REFUSAL = (
    "theme.light.accent_foreground: текст на акценте задаётся оттенком серого — "
    "три равные пары, например #ffffff или #111111"
)


def test_a_coloured_foreground_is_refused_and_its_contrast_is_not_computed() -> None:
    """`#fffff0` — почти белый, но не серый: своя строка, контраста для пары нет."""
    assert validate_accent(palette(light=("#2d5bd1", "#fffff0"))) == [GREY_REFUSAL]


def test_a_coloured_foreground_on_an_unreadable_accent_still_gets_only_the_grey_line() -> None:
    """Цветной текст на `#4c7dff` (3,69 с белым) — всё равно ТОЛЬКО строка серого."""
    assert validate_accent(palette(light=("#4c7dff", "#fffff0"))) == [GREY_REFUSAL]


# --- формат (P12-04) ------------------------------------------------------------


def _format_line(path: str, echoed: str) -> str:
    return (
        f"{path}: цвет пишется решёткой и шестью шестнадцатеричными знаками, "
        f"например #2d5bd1 — в файле «{echoed}»"
    )


def test_upper_case_hex_is_accepted_and_stored_lower_case() -> None:
    section = palette(light=("#2D5BD1", "#FFFFFF"))
    assert validate_accent(section) == []
    accent = accent_or_raise(section)
    assert accent is not None
    assert (accent.accent_light, accent.accent_foreground_light) == ("#2d5bd1", "#ffffff")


@pytest.mark.parametrize(
    ("value", "echoed"),
    [
        ("#fff", "#fff"),
        ("rgb(0,0,0)", "rgb(0,0,0)"),
        ("2d5bd1", "2d5bd1"),
        ("#2d5bd1ff", "#2d5bd1ff"),
        ("#ff×000", "#ff\\xd7000"),
        (" #2d5bd1", " #2d5bd1"),
        ("#2d5bd1\n", "#2d5bd1\\n"),
        ("#2d5bd1;}", "#2d5bd1;}"),
        (123, "123"),
    ],
    ids=["three", "rgb", "no-hash", "alpha", "times-sign", "space", "newline", "css", "integer"],
)
def test_a_malformed_colour_is_refused_with_the_operators_value_echoed(
    value: object, echoed: str
) -> None:
    """Эхо значения — экранированное (P12-21): строка обязана кодироваться в cp1251.

    `#2d5bd1\\n` и `#2d5bd1;}` — инъекция CSS (T-12-08-03): проверка — шаблон
    ЦЕЛИКОМ, `$` с переводом строки перед ним не проходит.
    """
    errors = validate_accent(palette(light=(value, "#ffffff")))
    assert errors == [_format_line("theme.light.accent", echoed)]
    errors[0].encode("cp1251")


def test_a_malformed_foreground_is_refused_by_its_own_path() -> None:
    assert validate_accent(palette(dark=("#7aa5ff", "#111"))) == [
        _format_line("theme.dark.accent_foreground", "#111")
    ]


# --- полнота (P12-05) -------------------------------------------------------------


def test_three_of_four_values_is_refused_naming_the_missing_one() -> None:
    section = palette()
    del section["dark"]["accent_foreground"]
    assert validate_accent(section) == [
        "theme: акцент задаётся четырьмя значениями сразу — нет "
        "theme.dark.accent_foreground; иначе одна из тем осталась бы с акцентом по умолчанию"
    ]


def test_a_whole_missing_theme_is_refused_naming_both_values() -> None:
    section = palette()
    del section["dark"]
    assert validate_accent(section) == [
        "theme: акцент задаётся четырьмя значениями сразу — нет theme.dark.accent, "
        "theme.dark.accent_foreground; иначе одна из тем осталась бы с акцентом по умолчанию"
    ]


# --- все ошибки разом / первая для команды ----------------------------------------


def test_every_error_is_collected_at_once() -> None:
    """P12-20: оператор видит все ошибки за прогон, а не одну за запуск."""
    errors = validate_accent(palette(light=("#4c7dff", "#ffffff"), dark=("#1f3a93", "#ffffff")))
    assert errors == [LIGHT_TEXT_REFUSAL, DARK_SURFACE_REFUSAL]


def test_accent_or_raise_raises_the_first_line_of_the_same_texts() -> None:
    """Команда (`field_validator`) получает ПЕРВУЮ строку — тексты одни (P12-20)."""
    section = palette(light=("#4c7dff", "#ffffff"), dark=("#1f3a93", "#ffffff"))
    with pytest.raises(ValueError) as refused:
        accent_or_raise(section)
    assert str(refused.value) == LIGHT_TEXT_REFUSAL


# --- форма строк ------------------------------------------------------------------


def test_every_theme_line_follows_the_operator_line_form() -> None:
    """Без точки в конце, разделитель « — », ни одного знака вне cp1251 (P12-21)."""
    section = palette(light=("#4c7dff", "#fffff0"), dark=("#1f3a93", "#ff×000"))
    lines = [
        *validate_accent(section),
        *validate_accent(palette(light=("#4c7dff", "#ffffff"))),
        *validate_accent({"light": {"accent": "#2d5bd1"}}),
    ]
    # серый (светлая), формат текста и поверхность (тёмная), текст, полнота
    assert len(lines) == 5, lines
    for line in lines:
        assert not line.endswith("."), line
        assert " — " in line, line
        assert not set("×≥≤→·") & set(line), line
        line.encode("cp1251")


def test_the_thresholds_are_the_contract_numbers() -> None:
    """B2 — 4,5 (WCAG AA для текста 16/600); P12-06 б — 3 (WCAG 1.4.11)."""
    assert TEXT_CONTRAST_MIN == 4.5
    assert SURFACE_CONTRAST_MIN == 3.0
