"""Правила этапов задач — названия, перестановка рабочих этапов, состав.

Модуль правил ``app/tasks/stages.py`` переиспользует проверку названия у доски
сделок ИМПОРТОМ, а свои слова держит словарём перевода (форма
``pipeline_create._PIPELINE_TEXT``). Отсюда главные симптомы, по одному на узел:

* **Отказ уехал словами сделок.** Человек на вкладке «Этапы задач» читает про
  этап; текст соседней доски был бы правдой о другом предмете. Узел сверяет
  ТЕКСТ отказа, а узел тотальности — что ключи словаря перевода ровно три
  константы правила: четвёртый отказ правила без пары уехал бы чужим текстом.
* **Финальный этап сдвинулся** или рабочий встал ниже финального. Финальный
  всегда последний (решение B2) — правило выражено функцией, а не надеждой на
  то, что кнопки нет.
* **Последний рабочий этап убран.** До финального обязан стоять хотя бы один
  рабочий: новой задаче иначе некуда встать, а «на финальный» значит «закрыта».
* **Этапы по умолчанию — не те или чужой словарь.** Дом списка — сервер
  (``PLAT-05``), сверка со словарём заказчика — тем же шаблоном, что сканер.
* **Модуль пошёл в инфраструктуру** — канарейка ``test_stage_rules.py`` импортом.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.deals import stages as deal_rules
from corecrm.app.tasks import stages as task_rules
from corecrm.app.tasks.stages import (
    ALREADY_AT_THE_EDGE,
    DEFAULT_TASK_STAGE_NAMES,
    FINAL_STAGE_FIXED,
    LAST_WORKING_STAGE,
    NOT_BELOW_FINAL,
    TASK_STAGE_NAME_CONTROL_CHARACTER,
    TASK_STAGE_NAME_EMPTY,
    TASK_STAGE_NAME_TOO_LONG,
    can_archive_working,
    reorder_working,
    validate_task_stage_name,
)
from tests.boundary.test_vocabulary import PATTERN as BANNED_VOCABULARY
from tests.unit.test_stage_rules import infrastructure_in

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

TASK_STAGES_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "tasks" / "stages.py"

#: Три рабочих этапа и финальный с говорящими идентификаторами: отказ узла
#: обязан называть, КАКОЙ этап встал не туда.
WORK_1: Final = uuid.UUID("00000000-0000-0000-0000-0000000000b1")
WORK_2: Final = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
WORK_3: Final = uuid.UUID("00000000-0000-0000-0000-0000000000b3")
FINAL: Final = uuid.UUID("00000000-0000-0000-0000-0000000000bf")

WORKING: Final[tuple[uuid.UUID, ...]] = (WORK_1, WORK_2, WORK_3)

#: Корень слова, которым у задач говорить нельзя (P12.2-20, решение B4).
_DEAL_WORD: Final = re.compile("стади", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Этапы по умолчанию
# ---------------------------------------------------------------------------


def test_the_default_stages_are_the_four_declared_words() -> None:
    """«Новая · В работе · На проверке · Готово» — порядок и есть ``position``."""
    assert DEFAULT_TASK_STAGE_NAMES == ("Новая", "В работе", "На проверке", "Готово")


def test_the_default_stages_pass_the_name_rule_and_differ() -> None:
    """Каждое имя проходит правило без изменений; без учёта регистра все разные."""
    for name in DEFAULT_TASK_STAGE_NAMES:
        assert validate_task_stage_name(name) == name, name
    assert len({name.lower() for name in DEFAULT_TASK_STAGE_NAMES}) == len(DEFAULT_TASK_STAGE_NAMES)


def test_no_default_stage_is_customer_vocabulary() -> None:
    """PLAT-05 на самом списке — тем же шаблоном, что сканер (форма ``test_pipeline_init``)."""
    offenders = [name for name in DEFAULT_TASK_STAGE_NAMES if BANNED_VOCABULARY.search(name)]
    assert offenders == [], offenders


def test_the_default_stages_are_russian_words() -> None:
    """Ни одного англицизма латиницей: имена читает русскоязычный экран."""
    latin = [name for name in DEFAULT_TASK_STAGE_NAMES if re.search(r"[A-Za-z]", name)]
    assert latin == [], latin


# ---------------------------------------------------------------------------
# Название — правило общее, слова свои
# ---------------------------------------------------------------------------

NAME_REJECTED: Final[list[dict[str, Any]]] = [
    {"case": "пустая строка", "value": "", "reason": TASK_STAGE_NAME_EMPTY},
    {"case": "одни пробелы", "value": "   ", "reason": TASK_STAGE_NAME_EMPTY},
    {
        "case": "на знак длиннее предела",
        "value": "я" * (deal_rules.STAGE_NAME_MAX + 1),
        "reason": TASK_STAGE_NAME_TOO_LONG,
    },
    {
        "case": "перевод строки внутри",
        "value": "На\nпроверке",
        "reason": TASK_STAGE_NAME_CONTROL_CHARACTER,
    },
    {
        "case": "табуляция внутри",
        "value": "В\tработе",
        "reason": TASK_STAGE_NAME_CONTROL_CHARACTER,
    },
]


@pytest.mark.parametrize("case", NAME_REJECTED, ids=lambda item: str(item["case"]))
def test_a_bad_name_is_refused_in_words_about_the_stage(case: dict[str, Any]) -> None:
    """Отказ — ``StageInvariantError`` с ТЕКСТОМ ЭТАПА и полем ``name``."""
    with pytest.raises(deal_rules.StageInvariantError) as raised:
        validate_task_stage_name(case["value"])
    assert str(raised.value) == case["reason"], (
        f"{case['case']}: получено «{raised.value}», ожидалось «{case['reason']}»"
    )
    assert raised.value.field == "name"
    assert not _DEAL_WORD.search(str(raised.value)), (
        f"отказ этапа задачи уехал словами доски сделок: «{raised.value}»"
    )


def test_a_good_name_comes_back_trimmed() -> None:
    """Принятое возвращается обрезанным; предел считается после обрезки."""
    assert validate_task_stage_name("  Готово ") == "Готово"
    at_limit = "я" * deal_rules.STAGE_NAME_MAX
    assert validate_task_stage_name(f"  {at_limit}  ") == at_limit


def test_the_texts_are_the_declared_sentences() -> None:
    """Тексты UI-SPEC § «Строки сервера» дословно; число — из предела правила."""
    assert TASK_STAGE_NAME_EMPTY == "Название этапа не может быть пустым"
    assert TASK_STAGE_NAME_TOO_LONG == (
        f"Название этапа длиннее {deal_rules.STAGE_NAME_MAX} знаков"
    )
    assert TASK_STAGE_NAME_CONTROL_CHARACTER == (
        "В названии этапа не может быть переводов строки и табуляций"
    )


def test_the_translation_covers_exactly_the_three_rule_refusals() -> None:
    """Тотальность словаря перевода: ключи — ровно три отказа правила названия.

    Четвёртый отказ правила без пары здесь уехал бы словами доски сделок — неточно,
    но не молча; узел делает это громким. Лишний ключ — перевод отказа, которого
    правило не даёт, то есть мёртвая строка.
    """
    assert set(task_rules._TASK_STAGE_TEXT) == {
        deal_rules.NAME_EMPTY,
        deal_rules.NAME_TOO_LONG,
        deal_rules.NAME_CONTROL_CHARACTER,
    }
    assert set(task_rules._TASK_STAGE_TEXT.values()) == {
        TASK_STAGE_NAME_EMPTY,
        TASK_STAGE_NAME_TOO_LONG,
        TASK_STAGE_NAME_CONTROL_CHARACTER,
    }


def test_no_string_of_the_module_speaks_about_deal_stages() -> None:
    """Ни одна строковая константа модуля не говорит словом доски сделок."""
    offenders = {
        name: value
        for name, value in vars(task_rules).items()
        if name.isupper() and isinstance(value, str) and _DEAL_WORD.search(value)
    }
    assert offenders == {}, offenders


# ---------------------------------------------------------------------------
# Перестановка рабочих этапов
# ---------------------------------------------------------------------------

REORDER_CASES: Final[list[dict[str, Any]]] = [
    {
        "case": "вверх у второго рабочего — обмен с первым",
        "moved": WORK_2,
        "direction": "up",
        "expected": ((WORK_2, 1), (WORK_1, 2), (WORK_3, 3)),
    },
    {
        "case": "вниз у первого рабочего — тот же обмен с другой стороны",
        "moved": WORK_1,
        "direction": "down",
        "expected": ((WORK_2, 1), (WORK_1, 2), (WORK_3, 3)),
    },
    {
        "case": "вниз у второго рабочего — обмен с третьим",
        "moved": WORK_2,
        "direction": "down",
        "expected": ((WORK_1, 1), (WORK_3, 2), (WORK_2, 3)),
    },
]


@pytest.mark.parametrize("case", REORDER_CASES, ids=lambda item: str(item["case"]))
def test_a_working_stage_swaps_with_a_working_neighbour(case: dict[str, Any]) -> None:
    """Полный набор рабочих с плотными позициями — финального в ответе нет."""
    got = reorder_working(WORKING, case["moved"], case["direction"], final=FINAL)
    assert got == case["expected"], f"{case['case']}: получено {got}"
    assert FINAL not in {stage for stage, _ in got}


REORDER_REFUSED: Final[list[dict[str, Any]]] = [
    {"case": "финальный вверх", "moved": FINAL, "direction": "up", "reason": FINAL_STAGE_FIXED},
    {"case": "финальный вниз", "moved": FINAL, "direction": "down", "reason": FINAL_STAGE_FIXED},
    {
        "case": "последний рабочий вниз — под финальный",
        "moved": WORK_3,
        "direction": "down",
        "reason": NOT_BELOW_FINAL,
    },
    {
        "case": "первый рабочий вверх — край",
        "moved": WORK_1,
        "direction": "up",
        "reason": ALREADY_AT_THE_EDGE,
    },
]


@pytest.mark.parametrize("case", REORDER_REFUSED, ids=lambda item: str(item["case"]))
def test_a_move_that_breaks_the_order_is_refused_by_name(case: dict[str, Any]) -> None:
    """Каждый отказ перестановки называет свою причину словами этапа."""
    with pytest.raises(deal_rules.StageInvariantError) as raised:
        reorder_working(WORKING, case["moved"], case["direction"], final=FINAL)
    assert str(raised.value) == case["reason"], f"{case['case']}: «{raised.value}»"


def test_a_single_working_stage_has_both_edges() -> None:
    """Один рабочий: вверх — край, вниз — под финальный. Две разные причины."""
    with pytest.raises(deal_rules.StageInvariantError, match=re.escape(ALREADY_AT_THE_EDGE)):
        reorder_working((WORK_1,), WORK_1, "up", final=FINAL)
    with pytest.raises(deal_rules.StageInvariantError, match=re.escape(NOT_BELOW_FINAL)):
        reorder_working((WORK_1,), WORK_1, "down", final=FINAL)


def test_a_stage_outside_the_list_or_a_repeat_is_refused_in_stage_words() -> None:
    """Этапа нет в списке или список с повтором — отказ, и словами этапа."""
    with pytest.raises(deal_rules.StageInvariantError) as missing:
        reorder_working(WORKING, uuid.uuid4(), "up", final=FINAL)
    with pytest.raises(deal_rules.StageInvariantError) as repeated:
        reorder_working((WORK_1, WORK_1), WORK_1, "down", final=FINAL)
    for refused in (missing.value, repeated.value):
        assert not _DEAL_WORD.search(str(refused)), str(refused)
        assert "этап" in str(refused).lower(), str(refused)


def test_the_final_stage_among_the_working_is_refused() -> None:
    """Финальный, поданный среди рабочих, — дефект вызывающего, а не перестановка."""
    with pytest.raises(deal_rules.StageInvariantError, match=re.escape(FINAL_STAGE_FIXED)):
        reorder_working((WORK_1, FINAL), WORK_1, "down", final=FINAL)


def test_the_order_texts_are_the_declared_sentences() -> None:
    """Тексты UI-SPEC § «Строки сервера» дословно."""
    assert ALREADY_AT_THE_EDGE == "Этап уже крайний: двигать его в эту сторону некуда"
    assert FINAL_STAGE_FIXED == "Финальный этап всегда последний: двигать его нельзя"
    assert NOT_BELOW_FINAL == "Рабочий этап не встаёт ниже финального"
    assert LAST_WORKING_STAGE == (
        "Последний рабочий этап убрать нельзя: до финального нужен хотя бы один."
    )


# ---------------------------------------------------------------------------
# Уборка: рабочих после уборки ≥ 1
# ---------------------------------------------------------------------------


def test_the_last_working_stage_cannot_be_archived() -> None:
    """``is False`` / ``is True``: ответ уезжает в JSON булевым."""
    assert can_archive_working(1) is False
    assert can_archive_working(2) is True
    assert can_archive_working(0) is False, "без рабочих убирать нечего: 0 — не «тем более можно»"


# ---------------------------------------------------------------------------
# Чистота модуля
# ---------------------------------------------------------------------------


def test_the_task_stage_rules_module_is_pure() -> None:
    """Ни ``psycopg``, ни ``pydantic``, ни адаптеров — разбором исходника."""
    found = infrastructure_in(TASK_STAGES_SOURCE.read_text(encoding="utf-8"))
    assert found == set(), f"модуль правил этапов пошёл в инфраструктуру: {sorted(found)}"
