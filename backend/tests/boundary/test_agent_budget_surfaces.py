"""Шесть бюджетов хода на ТРЁХ этажах: миграция, API, экран.

Шестой бюджет — ``cooldown`` на сущность — уже терялся молча однажды.
``REQUIREMENTS.md:116`` перечисляет шесть, ревизия ``0014`` приняла ключ в CHECK,
а ``05-CONTEXT`` и критерий 3 роадмапа назвали пять — и пять планов подряд
объявили AGENT-09 закрытым. Потеря была не в коде и не в базе: она была МЕЖДУ
объявлениями, и поймать её мог только узел, который сверяет их между собой.

План ``05-07`` закрыл нижние два этажа: ``test_three_declarations_of_the_closed
_dictionary_agree`` сверяет словарь причин остановки в коде петли, в CHECK'е
ревизии и в словаре якоря фазы. Здесь закрывается верхний: **число и состав
бюджетов в API и на ЭКРАНЕ**. Без этого узла шестая строка настроек могла бы
исчезнуть при живом шестом счётчике — то есть критерий «границы автономности
объявлены» перестал бы быть проверяемым человеком, оставаясь зелёным в тестах.

**Почему чтением чужого дерева, а не импортом.** ``frontend/src/lib/copy.ts`` —
TypeScript; импортировать его из Python нельзя, и это тот же случай, что чтение
исходника воркера в плане ``05-09`` (``D-16``): паритет с чужим деревом
проверяется чтением ЕГО исходника, а не копией значений в третьем месте.

Узел живёт в быстрой полосе: ни БД, ни сети ему не нужно, а предмет у него —
расхождение объявлений, которое обязано краснеть на КАЖДОЙ правке, а не на
интеграционном прогоне.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from corecrm.api.agent import AgentBudgets
from corecrm.app.agent import budget as budget_module
from corecrm.app.agent.budget import BUDGET_BLOCKERS
from tests.agent_blocker_support import acting_blocker_keys

# Закрытый словарь причин остановки читается ОБЩИМ читателем, а не путём к
# ревизии `0014`: с ревизии `0015` он живёт в двух файлах, и шесть бюджетных
# ключей — подмножество ДЕВЯТИ, а не восьми. Путь, прибитый к первой ревизии,
# зеленел бы на устаревшем наборе с того дня, как вторая изменила действующий.

#: Тексты экрана. Владелец — фронтенд (план ``05-08``), читатель — этот узел.
COPY: Final = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "copy.ts"

#: Соответствие «поле бюджета в API → ключ причины остановки». Шесть пар: у
#: каждого счётчика есть причина, которой он останавливает ход, и наоборот.
#: Словарь объявлен здесь, потому что это ЕДИНСТВЕННОЕ место, где две системы
#: имён встречаются: ``model_calls`` останавливает ходы ключом ``budget_model``,
#: а ``subjects`` — ключом ``out_of_scope`` (ход ушёл за пределы одного субъекта).
BLOCKER_OF_BUDGET: Final[dict[str, str]] = {
    "model_calls": "budget_model",
    "commands": "budget_commands",
    "seconds": "budget_time",
    "cooldown_seconds": "cooldown",
    "depth": "depth",
    "subjects": "out_of_scope",
}

#: Порядок строк секции «Режим» Экрана 17 — тот, в котором их читает человек.
#: Переставили строки на экране — обязаны переставить и здесь: узел сверяет
#: строку с её бюджетом по МЕСТУ, потому что «где-то в списке есть число 5»
#: зелено и у экрана, перепутавшего команды со временем.
SCREEN_ORDER: Final = (
    "model_calls",
    "commands",
    "subjects",
    "seconds",
    "depth",
    "cooldown_seconds",
)


def _budget_lines_of_the_screen() -> list[str]:
    """Строки бюджетов вкладки «Агент» из ``copy.ts``, в порядке экрана."""
    source = COPY.read_text(encoding="utf-8")
    match = re.search(r"AGENT_BUDGET_LINES:\s*readonly string\[\]\s*=\s*\[(.*?)\]", source, re.S)
    assert match is not None, "в copy.ts нет объявления AGENT_BUDGET_LINES"
    return re.findall(r"'([^']*)'", match.group(1))


def test_the_three_declarations_of_the_six_budgets_agree() -> None:
    """Шесть в коде, шесть в API, шесть на экране — и это одни и те же шесть.

    Утверждается СОСТАВ, а не только число: пять счётчиков и одно поле «прочее»
    дали бы то же самое число при потерянном бюджете.
    """
    api_fields = set(AgentBudgets.model_fields)

    assert api_fields == set(BLOCKER_OF_BUDGET)
    assert set(BLOCKER_OF_BUDGET.values()) == set(BUDGET_BLOCKERS)
    assert set(BUDGET_BLOCKERS) <= acting_blocker_keys()
    assert len(_budget_lines_of_the_screen()) == len(api_fields) == 6
    assert set(SCREEN_ORDER) == api_fields


def test_the_numbers_on_the_screen_are_the_numbers_the_turn_counts() -> None:
    """Число в строке настроек — то же, которым ход себя ограничивает.

    Иначе экран объявляет одни границы, а автомат держит другие: критерий 3
    («границы автономности агента объявлены и наблюдаемы») был бы зелен при
    ЛОЖНОМ объявлении, что хуже отсутствующего.

    Минуты, а не секунды, — потому что человеку показывают минуты; перевод
    делается ЗДЕСЬ и из константы, а не сверяется с числом, записанным руками.
    """
    lines = _budget_lines_of_the_screen()
    expected = {
        "model_calls": str(budget_module.MAX_MODEL_CALLS),
        "commands": str(budget_module.MAX_COMMANDS),
        "seconds": f"{int(budget_module.TIME_SECONDS // 60)} минут",
        "depth": str(budget_module.MAX_DEPTH),
        "cooldown_seconds": f"{int(budget_module.COOLDOWN_SECONDS // 60)} минут",
    }

    # Длина сверяется ДО разбора: ``zip(strict=True)`` на разошедшихся списках
    # бросает ValueError без имени пропавшего бюджета, а узел обязан называть
    # ПРЕДМЕТ расхождения, а не факт расхождения.
    assert len(lines) == len(SCREEN_ORDER), (
        f"строк бюджетов на экране {len(lines)}, а бюджетов {len(SCREEN_ORDER)}"
    )

    for line, name in zip(lines, SCREEN_ORDER, strict=True):
        if name == "subjects":
            # Единственный бюджет, который на экране назван СЛОВОМ: «Субъект —
            # один». Цифра здесь читалась бы как «одна штука из скольких-то»,
            # а правило другое — субъект у хода ровно один.
            assert budget_module.MAX_SUBJECTS == 1
            assert "один" in line
            continue
        assert expected[name] in line, f"строка экрана {line!r} разошлась с бюджетом {name}"
