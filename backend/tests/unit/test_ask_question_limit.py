"""Потолок длины вопроса: одно число на два дерева и на эталонный набор.

**Почему на это нужен узел.** До плана ``02-22`` потолок был объявлен ТРИЖДЫ из
ДВУХ источников: сервер (`api/ask.py`) — 2000, браузер
(`frontend/src/lib/copy.ts`) — 500, докстрока потока (`features/ask/stream.ts`)
— тоже 500. Расхождение здесь молчит: человек видит счётчик «0 / 500», пишет
вопрос на 700 знаков, поле краснеет — и он не узнаёт, что сервер принял бы. А
после сужения сервера до 500 молчит уже другая сторона: вопрос, который поле
пропустит, поверхность отвергнет. Свести импортом нечем — деревья разные,
поэтому единственный канал сверки тот же, что у ``ACTIVE_CHUNKER_VERSION``:
ЧТЕНИЕ ИСХОДНИКА ТЕКСТОМ.

**Второй предмет файла — эталонный набор.** Эвал задаёт вопросы через
``POST /api/ask``, то есть новый потолок действует и на него. Вопрос длиннее
потолка отвалился бы 422 и выглядел бы ОТКАЗОМ МОДЕЛИ — то есть сужение
поверхности молча выключило бы часть замера и испортило метрику, которую
владелец читает как свойство продукта. Узел стоит здесь, а не в полосе эвала,
именно поэтому: полоса эвала исключена из обычного прогона (`-m 'not eval'`),
и гейт, живущий в ней, увидел бы расхождение только вместе с поднятой моделью.

Форма обоих узлов унаследована от ``test_chunker_version_agreement.py``:
регулярка на ЛИТЕРАЛ в присваивании плюс защита от вакуумности. Узел, не
нашедший ни одного объявления (или получивший пустой набор вопросов), обязан
краснеть, а не радоваться пустоте.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.api.ask import ASK_QUESTION_MAX_LENGTH
from corecrm.seed.anchors import build_manifest
from corecrm.seed.generator import build, generated_block
from corecrm.seed.profiles import profile_named
from tests.conftest import BACKEND_ROOT

#: Корень репозитория: `frontend/` лежит рядом с `backend/`.
REPO_ROOT = BACKEND_ROOT.parent

#: Где объявлено число у сервера и у браузера.
BACKEND_SOURCE = BACKEND_ROOT / "src" / "corecrm" / "api" / "ask.py"
BROWSER_SOURCE = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

#: Ручной слой эталонного набора (``D-26``).
MANUAL_ANCHORS = BACKEND_ROOT / "tests" / "eval" / "manual_anchors.toml"

#: Пропуск с НАЗВАННОЙ причиной для прогона вне репозитория (``WR-17``): сьют
#: бэкенда обязан работать и из установленного колеса, где `frontend/` рядом
#: нет. Молчаливый skip запрещён каноном «тихих заглушек нет»; ``addopts = -ra``
#: печатает эту строку. В репозитории файл есть, поэтому пропуск не наступает.
needs_browser = pytest.mark.skipif(
    not BROWSER_SOURCE.exists(),
    reason=f"{BROWSER_SOURCE} отсутствует (прогон вне репозитория) — сверять число не с чем",
)

#: Объявления. Форма зафиксирована: значение обязано быть литералом в
#: присваивании, а не вычисляться, — иначе «одно объявление» перестаёт быть
#: проверяемым утверждением, а сверка становится невозможной.
BACKEND_DECLARATION: Final = re.compile(
    r"^ASK_QUESTION_MAX_LENGTH:\s*Final\s*=\s*(\d+)$", re.MULTILINE
)
BROWSER_DECLARATION: Final = re.compile(
    r"^export const ASK_QUESTION_MAX_LENGTH = (\d+);?$", re.MULTILINE
)


def declared_in(path: Path, pattern: re.Pattern[str]) -> int:
    """Единственное объявление числа в файле. Ни одного или два — отказ.

    ``ValueError``, а не ``assert``: функция вызывается из двух узлов, и «сверять
    не с чем» обязано быть исключением с текстом, а не сорванным утверждением
    без объяснения. Заодно это делает защиту от вакуумности проверяемой
    подменой — см. канарейку ниже.
    """
    found = pattern.findall(path.read_text("utf-8"))
    if not found:
        raise ValueError(
            f"в {path.name} нет объявления ASK_QUESTION_MAX_LENGTH литералом — "
            "сверять не с чем. Переименование константы или вычисляемое значение "
            "прошло бы здесь зелёным, если бы не эта проверка"
        )
    if len(found) != 1:
        raise ValueError(
            f"в {path.name} объявлений ASK_QUESTION_MAX_LENGTH: {len(found)}, ожидалось одно"
        )
    return int(found[0])


@needs_browser
def test_the_question_ceiling_is_the_same_number_on_both_sides() -> None:
    """Потолок вопроса у сервера и у браузера — одно и то же число.

    Проверяются ОБА файла текстом, хотя серверное значение можно импортировать:
    импорт подтвердил бы, что число такое, каким его посчитал Python, а узел
    утверждает, что оно ОБЪЯВЛЕНО литералом — то есть что сверять вообще есть
    что. Вычислять потолок никто не собирается, и ровно поэтому запрет дешевле
    держать здесь, чем обнаруживать после.
    """
    backend = declared_in(BACKEND_SOURCE, BACKEND_DECLARATION)
    browser = declared_in(BROWSER_SOURCE, BROWSER_DECLARATION)

    assert backend == ASK_QUESTION_MAX_LENGTH, (
        f"объявление в {BACKEND_SOURCE.name} ({backend}) разошлось с импортированной "
        f"константой ({ASK_QUESTION_MAX_LENGTH}): значение стало вычисляемым"
    )
    assert backend == browser, (
        f"потолок длины вопроса разошёлся: сервер {backend}, браузер {browser}. "
        "Расхождение молчит: либо поле краснеет там, где поверхность приняла бы, "
        "либо поверхность отвергает то, что поле пропустило"
    )


def test_the_agreement_gate_actually_catches() -> None:
    """Канарейка: образец, ничего не находящий, неотличим от выключенного."""
    assert BACKEND_DECLARATION.findall("ASK_QUESTION_MAX_LENGTH: Final = 500") == ["500"]
    assert BACKEND_DECLARATION.findall("ASK_QUESTION_MAX_LENGTH = 500") == []
    assert BACKEND_DECLARATION.findall("ASK_QUESTION_MAX_LENGTH: Final = LIMIT") == []

    assert BROWSER_DECLARATION.findall("export const ASK_QUESTION_MAX_LENGTH = 500") == ["500"]
    assert BROWSER_DECLARATION.findall("export const ASK_QUESTION_MAX_LENGTH = 500;") == ["500"]
    assert BROWSER_DECLARATION.findall("const ASK_QUESTION_MAX_LENGTH = 500") == []

    with pytest.raises(ValueError, match="сверять не с чем"):
        declared_in(MANUAL_ANCHORS, BACKEND_DECLARATION)


# ---------------------------------------------------------------------------
# Эталонный набор: сужение потолка проверено на том, что через него ходит
# ---------------------------------------------------------------------------


def manifest_questions() -> tuple[str, ...]:
    """Вопросы МАШИННЫХ якорей — сборкой манифеста, а не чтением артефакта.

    Два вызова те же, что делает ``cli._cmd_seed``: манифест обязан приезжать из
    того же прогона генератора, что и данные. Профиль ``small`` — тот же, на
    котором идёт эвал (``tests/eval/conftest.eval_dataset``).
    """
    dataset = build(profile=profile_named("small"))
    manifest = build_manifest(generated=generated_block(dataset), anchors=dataset.anchors)
    anchors: Sequence[Any] = manifest["anchors"]
    return tuple(str(anchor["question_ru"]) for anchor in anchors)


def manual_questions() -> tuple[str, ...]:
    """Вопросы РУЧНОГО слоя (``D-26``).

    Читается ``tomllib`` напрямую, а не через загрузчик полосы эвала, и это
    решение: узел утверждает свойство ДЛИНЫ, а не семантику записи, а полный
    загрузчик живёт в ``tests/eval/conftest.py`` — то есть в полосе, которую
    обычный прогон не собирает (`-m 'not eval'`). Гейт, доступный только вместе
    с поднятой моделью, увидел бы расхождение последним.

    Прямое чтение — ровно то, что переживает план ``02-28``, который дописывает
    в ручной слой вопросы, провалившиеся в прогоне: новые записи попадают под
    гейт сами, без правки узла.
    """
    payload = tomllib.loads(MANUAL_ANCHORS.read_text("utf-8"))
    records: Sequence[Any] = payload.get("anchor", [])
    return tuple(str(record["question_ru"]) for record in records)


def longest_of(questions: Sequence[str], *, whose: str) -> tuple[str, int]:
    """Самый длинный вопрос набора и его длина. **Пустой набор — отказ.**

    Защита от вакуумности: утверждение «ни один вопрос не длиннее потолка»
    выполняется пустым списком идеально, и именно так гейт длины перестал бы
    что-либо стеречь — молча, в тот день, когда у записи переименуют поле.
    """
    if not questions:
        raise ValueError(
            f"набор вопросов ({whose}) пуст: утверждение «ни один не длиннее потолка» "
            "выполнено пустотой, а не свойством"
        )
    longest = max(questions, key=len)
    return longest, len(longest)


def test_no_question_of_the_golden_set_is_longer_than_the_ceiling() -> None:
    """Сужение потолка проверено на эталоне, через который ходит эвал.

    Вопрос длиннее потолка отвалился бы ``422`` и попал бы в прогон отказом —
    то есть выглядел бы провалом МОДЕЛИ. Метрика испортилась бы тихо, а разбор
    начался бы с ответа, которого никто не запрашивал.

    Оба слоя проверяются по отдельности и каждый со своей защитой от
    вакуумности: пропади машинные якоря — ручные четыре оставили бы узел
    зелёным, и наоборот.
    """
    machine = manifest_questions()
    manual = manual_questions()

    longest_machine, machine_length = longest_of(machine, whose="машинные якоря")
    longest_manual, manual_length = longest_of(manual, whose="ручной слой")

    print(
        f"\nпотолок вопроса: {ASK_QUESTION_MAX_LENGTH}\n"
        f"  машинных якорей: {len(machine)}, самый длинный {machine_length} знаков: "
        f"{longest_machine!r}\n"
        f"  ручных случаев: {len(manual)}, самый длинный {manual_length} знаков: "
        f"{longest_manual!r}"
    )

    for whose, question, length in (
        ("машинный якорь", longest_machine, machine_length),
        ("ручной случай", longest_manual, manual_length),
    ):
        assert length <= ASK_QUESTION_MAX_LENGTH, (
            f"{whose} длиной {length} не пролезает в потолок {ASK_QUESTION_MAX_LENGTH}: "
            f"{question!r}. Эвал получил бы 422 и записал бы это отказом модели"
        )


def test_the_length_gate_reddens_on_an_empty_set() -> None:
    """Канарейка: узел, зелёный на пустом наборе, неотличим от выключенного."""
    with pytest.raises(ValueError, match="выполнено пустотой"):
        longest_of([], whose="проба")

    assert longest_of(["раз", "два-три"], whose="проба") == ("два-три", 7)
