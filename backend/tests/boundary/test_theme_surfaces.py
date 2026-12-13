"""P12-07: таблица поверхностей сервера — копия ``index.css``, сверенная с оригиналом ТЕКСТОМ.

Сервер считает контраст акцента заказчика против трёх поверхностей своей темы
(P12-06 б), но фронтенд в рантайме не читает: колесо ``corecrm`` несёт только
backend (A1). Значит, в нём неизбежна копия шести значений —
``corecrm.app.theme.rules.SURFACES``. Копия без сверки с оригиналом — второй дом,
поэтому узел читает ``frontend/src/styles/index.css`` текстом (приём P11-20,
``test_health_dictionary.py``), берёт ``--background``, ``--card`` и ``--raised``
из блоков ``:root`` (светлая) и ``.dark`` (тёмная) и переводит ``oklch`` в 8-битный
sRGB тем способом, который назвал контракт: OKLab → линейный sRGB → ОТСЕЧЕНИЕ
(поканальная обрезка до [0, 1]) → гамма → 8 бит.

**Почему перевод живёт здесь, а не в продукте.** Продукт ``oklch`` не принимает
(P12-04: только ``#rrggbb``), и функция перевода в колесе была бы кодом без
вызывающего. Перевод — инструмент сверки копии с оригиналом.

**Почему способ перевода назван и проверен канарейкой.** Шесть поверхностей
нейтральны (хрома 0) и лежат в гамуте — на них способ не влияет, и узел сверки
был бы зелёным при ЛЮБОМ способе. Влияет он только на собственный светлый акцент
скелета ``oklch(0.62 0.15 172)``: он вне sRGB (линейный R = −0,0551), отсечение
даёт ``#00a27c``, сокращение хромы по CSS Color 4 — ``#00a17c``. Канарейка держит
отсечение, чтобы узел и человек с пипеткой получили одно число (UI-SPEC § Color).

Здесь же — два узла строк оператора (P12-21): эхо значения оператора и
кодировка cp1251 каждой константы ``Final`` модулей ``app/theme/rules.py`` и
``app/operator_text.py``.
"""

from __future__ import annotations

import ast
import inspect
import math
import re
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Final

import pytest

from corecrm.app import operator_text
from corecrm.app.operator_text import OPERATOR_ENCODING, echoed
from corecrm.app.theme import rules
from corecrm.app.theme.rules import SURFACES

#: Корень репозитория — тем же выражением, что у ``test_health_dictionary.py``.
REPO: Final[Path] = Path(__file__).resolve().parents[3]

#: Оригинал таблицы поверхностей: ЧУЖОЙ пакет, читается только текстом.
INDEX_CSS: Final[Path] = REPO / "frontend" / "src" / "styles" / "index.css"

#: Блок ``index.css`` -> тема таблицы сервера.
BLOCKS: Final[dict[str, str]] = {":root": "light", ".dark": "dark"}

#: Поверхности, против которых сервер проверяет акцент (P12-06 б). ``muted`` — нет.
TOKENS: Final[tuple[str, ...]] = ("background", "card", "raised")

_BLOCK: Final = re.compile(r"^(:root|\.dark)\s*\{(.*?)^\}", re.MULTILINE | re.DOTALL)
_DECLARATION: Final = re.compile(
    r"(?<![\w-])--(background|card|raised)\s*:\s*"
    r"oklch\(\s*([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s*\)\s*;"
)

#: Где чинить расхождение — оба места, как у узла P11-20.
FIX: Final = (
    "Копия разошлась с оригиналом: чините SURFACES в backend/src/corecrm/app/theme/rules.py "
    "(и шесть чисел UI-SPEC § Color) либо токен в frontend/src/styles/index.css"
)


def oklch_to_hex(lightness: float, chroma: float, hue: float) -> str:
    """``oklch`` -> ``#rrggbb``: OKLab -> линейный sRGB -> ОТСЕЧЕНИЕ -> гамма -> 8 бит.

    Константы OKLab — Björn Ottosson (те же, что в CSS Color 4). Код — 12-RESEARCH
    § Code Examples; совпадение с шестью числами UI-SPEC держит узел ниже.
    """
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = lightness + 0.3963377774 * a + 0.2158037573 * b
    m_ = lightness - 0.1055613458 * a - 0.0638541728 * b
    s_ = lightness - 0.0894841775 * a - 1.2914855480 * b
    long, medium, short = l_**3, m_**3, s_**3
    linear = (
        4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
        -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
        -0.0041960863 * long - 0.7034186147 * medium + 1.7076147010 * short,
    )

    def encoded(channel: float) -> float:
        channel = min(1.0, max(0.0, channel))  # ОТСЕЧЕНИЕ (P12-07)
        if channel <= 0.0031308:
            return 12.92 * channel
        return 1.055 * channel ** (1 / 2.4) - 0.055

    return "#" + "".join(f"{round(encoded(channel) * 255):02x}" for channel in linear)


def declared_surfaces(css: str) -> dict[str, dict[str, str]]:
    """Тема -> токен -> hex по тексту ``index.css``. Нераспознанная запись — отсутствие."""
    found: dict[str, dict[str, str]] = {}
    for block, body in _BLOCK.findall(css):
        theme = BLOCKS[block]
        for token, lightness, chroma, hue in _DECLARATION.findall(body):
            found.setdefault(theme, {})[token] = oklch_to_hex(
                float(lightness), float(chroma), float(hue)
            )
    return found


def surface_mismatches(css: str) -> list[str]:
    """Расхождения копии с оригиналом — каждое с темой и токеном."""
    declared = declared_surfaces(css)
    mismatches = []
    for theme in BLOCKS.values():
        for token in TOKENS:
            original = declared.get(theme, {}).get(token)
            copy = SURFACES.get(theme, {}).get(token)
            if original != copy:
                mismatches.append(
                    f"тема {theme}, токен --{token}: index.css даёт {original or 'ничего'} "
                    f"(отсечением), таблица сервера — {copy or 'ничего'}"
                )
    return mismatches


def _index_css() -> str:
    assert INDEX_CSS.is_file(), (
        f"{INDEX_CSS} не найден: оригинал таблицы поверхностей сервера сверять не с чем. "
        f"Файл переехал — поправьте путь, а не снимайте узел"
    )
    return INDEX_CSS.read_text(encoding="utf-8")


def test_the_server_surface_table_is_index_css_converted_by_clipping() -> None:
    """Шесть hex сервера = шесть ``oklch`` ``index.css``, переведённых отсечением."""
    css = _index_css()
    declared = declared_surfaces(css)
    assert {theme: sorted(tokens) for theme, tokens in declared.items()} == {
        "light": sorted(TOKENS),
        "dark": sorted(TOKENS),
    }, (
        f"в index.css распознано {declared}: разбор ослеп — блок или запись поменяли "
        f"форму. Узел, не нашедший оригинала, зелен по построению; чините разбор"
    )
    mismatches = surface_mismatches(css)
    assert not mismatches, "\n".join([*mismatches, FIX])


def test_the_skeleton_accent_canary_holds_only_under_clipping() -> None:
    """Канарейка способа: светлый акцент скелета вне гамута — ``#00a27c`` только отсечением.

    CSS Color 4 (сокращение хромы) дал бы ``#00a17c``. Тёмный акцент в гамуте и
    одинаков при обоих способах. Проба срывом (г) плана: перевод сокращением
    хромы — узел краснеет, а узел сверки поверхностей остаётся зелёным.
    """
    assert oklch_to_hex(0.62, 0.15, 172) == "#00a27c"
    assert oklch_to_hex(0.84, 0.16, 172) == "#19ebbf"


def test_a_tampered_copy_is_named_by_theme_and_token(tmp_path: Path) -> None:
    """Канарейка сверки: ``--card`` тёмной темы сдвинут на 0,01 — расхождение названо."""
    original = "--card: oklch(0.21 0 0);"
    css = _index_css()
    assert css.count(original) == 1, f"в index.css не одна запись {original!r}"
    copy = tmp_path / "index.css"
    copy.write_text(css.replace(original, "--card: oklch(0.22 0 0);"), encoding="utf-8")
    mismatches = surface_mismatches(copy.read_text(encoding="utf-8"))
    assert len(mismatches) == 1, mismatches
    assert mismatches[0].startswith("тема dark, токен --card: index.css даёт #"), mismatches
    assert oklch_to_hex(0.22, 0, 0) != SURFACES["dark"]["card"]


# --- строки оператора: эхо и cp1251 (P12-21) ---------------------------------------


def test_echo_escapes_exactly_what_cp1251_lacks() -> None:
    """Замер P12-21: в cp1251 нет ``× ≥ ≤ →``, есть ``· — « » № ё …``."""
    assert echoed("#ff×000") == "#ff\\xd7000"
    assert echoed("≥≤→") == "\\u2265\\u2264\\u2192"
    kept = "ё Ё — « » № … ·"
    assert echoed(kept) == kept
    for value in ("#ff×000", "≥≤→", kept, "brand/логотип.png"):
        echoed(value).encode(OPERATOR_ENCODING)


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("#ff0000\r\x1b[2Kok", "#ff0000\\r\\x1b[2Kok"),
        ("слой\nзаказчика\tx", "слой\\nзаказчика\\tx"),
        ("\x00\x7f", "\\x00\\x7f"),
        ("мягкий\xadперенос", "мягкий\\xadперенос"),
        ("\u200eслева", "\\u200eслева"),
    ],
    ids=["cr-esc", "newline-tab", "nul-del", "soft-hyphen", "lrm"],
)
def test_echo_escapes_control_and_format_characters(value: str, shown: str) -> None:
    """WR-B07. Управляющие (Cc) и форматирующие (Cf) знаки — escape-последовательностью.

    ``backslashreplace`` экранирует только знаки ВНЕ cp1251, а ``\\x00-\\x1f``, ``\\x7f`` и
    мягкий перенос в cp1251 есть: значение ``"#ff0000\\r\\x1b[2Kok"`` вернуло бы курсор к
    началу строки и стёрло её на консоли оператора, оставив «ok»; ``\\n`` в имени
    дистрибутива разорвал бы строку отказа старта, на которую опирается оператор.
    """
    assert echoed(value) == shown
    assert not [ch for ch in echoed(value) if unicodedata.category(ch) in {"Cc", "Cf"}]
    echoed(value).encode(OPERATOR_ENCODING)


def _final_names(module: ModuleType) -> list[str]:
    """Имена модульных констант, объявленных ``Final`` или ``Final[…]``."""
    names = []
    for node in ast.parse(inspect.getsource(module)).body:
        if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)):
            continue
        annotation = node.annotation
        if isinstance(annotation, ast.Subscript):
            annotation = annotation.value
        if isinstance(annotation, ast.Name) and annotation.id == "Final":
            names.append(node.target.id)
    return names


def _strings(value: object) -> Iterator[str]:
    """Все строки значения: сама строка, элементы кортежа/списка, ключи и значения словаря."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, tuple | list | frozenset | set):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)


def test_every_final_string_of_the_operator_modules_encodes_in_cp1251() -> None:
    """Каждая константа ``Final`` строк оператора кодируется в cp1251 и без ``× ≥ ≤ →``.

    Чужое значение узел знать не может (его экранирует :func:`echoed`), но свои
    строки — может. Невакуумность: перепись обязана найти поимённые константы.
    """
    found: dict[str, list[str]] = {}
    for module in (rules, operator_text):
        for name in _final_names(module):
            found[f"{module.__name__}.{name}"] = list(_strings(getattr(module, name)))
    expected = {
        "corecrm.app.theme.rules.COLOR_FORMAT",
        "corecrm.app.theme.rules.FOREGROUND_NOT_GREY",
        "corecrm.app.theme.rules.ACCENT_INCOMPLETE",
        "corecrm.app.theme.rules.TEXT_UNREADABLE",
        "corecrm.app.theme.rules.ACCENT_MERGES",
        "corecrm.app.theme.rules.SURFACE_WORDS",
        "corecrm.app.theme.rules.LOGO_MISSING",
        "corecrm.app.theme.rules.LOGO_SVG",
        "corecrm.app.theme.rules.LOGO_OTHER_TYPE",
        "corecrm.app.theme.rules.LOGO_TOO_HEAVY",
        "corecrm.app.theme.rules.LOGO_DIMENSIONS",
        "corecrm.app.theme.rules.LOGO_ASPECT",
        "corecrm.app.theme.rules.LOGO_CORRUPT",
        "corecrm.app.operator_text.OPERATOR_ENCODING",
    }
    missing = sorted(expected - set(found))
    assert not missing, f"перепись констант Final не нашла {missing}: она ослепла"
    for name, strings in found.items():
        for text in strings:
            try:
                text.encode(OPERATOR_ENCODING)
            except UnicodeEncodeError as refused:
                raise AssertionError(
                    f"{name}: строка не кодируется в cp1251: {text!r}"
                ) from refused
            assert not set("×≥≤→") & set(text), f"{name}: знак вне cp1251 в {text!r}"
