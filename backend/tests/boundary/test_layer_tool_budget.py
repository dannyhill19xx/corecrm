"""Бюджет блока инструментов агента: предел слоя заказчика + блок скелета = 26 (план ``12.2-07``).

**Довод — токены, а не секунды** (``CLAUDE.md``, спайк ``06-21``): команда стоит в блоке ~159
токенов, запас ``n_ctx`` агентского контекста — около 26 команд; прирост блока на 476 токенов
(+15.7 %) дал −0.2 с, то есть ценой является не время, а место в окне. Блок планируется ПО
ТОКЕНАМ, и предел слоя (B4, ``layer.LAYER_TOOL_LIMIT``) — то, что остаётся после скелета.

До ``12.2-07`` скелет занимал 13 команд и предел был 13; ``task.move_stage`` (критерий 4 § Phase
12.2, решение C4) стал четырнадцатой, и предел слоя стал 12 — «бюджет слоя 13 → 12 — записать»
(CONTEXT C4). Этот узел и есть запись: следующая agent-команда скелета покраснит его в тот же
прогон, в котором приедет, и предел придётся сдвинуть РЕШЕНИЕМ, а не обнаружить у заказчика
переполненным окном.

Скелет считается из реестра по ПРОИСХОЖДЕНИЮ (``skeleton_model_facing_commands``), а не списком
имён: команда слоя, установленного рядом, в счёт скелета не входит.

Два литерала, которые иначе молча отстали бы от числа, сверяются здесь же: текст отказа слоя
(«N из них заняты скелетом») и README шаблона слоя.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from corecrm.app import layer
from corecrm.app.layer import LAYER_TOOL_LIMIT, reset_layer_registry
from corecrm.app.tool_registry import skeleton_model_facing_commands

#: Запас ``n_ctx`` агентского контекста в командах (159 токенов на команду, спайк ``06-21``).
BLOCK_BUDGET: Final = 26

TEMPLATE_README: Final = (
    Path(__file__).resolve().parents[3] / "customer-layer-template" / "README.md"
)


def _skeleton_tools() -> int:
    """Число инструментов скелета — по происхождению, с чистым реестром слоя на входе и выходе.

    ``layer_registry()`` мемоизирует: читатель, позванный раньше в том же процессе, заморозил
    бы пустой реестр (заметка проверяющего план фазы 12, п. 1).
    """
    reset_layer_registry()
    try:
        return len(skeleton_model_facing_commands())
    finally:
        reset_layer_registry()


def test_the_layer_limit_plus_the_skeleton_block_fill_the_budget() -> None:
    """``LAYER_TOOL_LIMIT + len(скелет) == 26`` — ни больше (окно), ни меньше (слой обделён)."""
    skeleton = _skeleton_tools()
    total = LAYER_TOOL_LIMIT + skeleton
    assert total == BLOCK_BUDGET, (
        f"предел слоя {LAYER_TOOL_LIMIT} + блок скелета {skeleton} = {total}, "
        f"а запас n_ctx — {BLOCK_BUDGET} команд (159 токенов на команду, спайк 06-21). Блок "
        f"скелета изменился — сдвиньте layer.LAYER_TOOL_LIMIT решением и назовите его в тексте "
        f"отказа и README шаблона"
    )


def test_the_refusal_names_the_skeleton_block_by_its_size() -> None:
    """Текст отказа слоя называет ЧИСЛО скелета, а не прошлое число."""
    skeleton = _skeleton_tools()
    text = " ".join(
        layer._over_limit(("example-layer", "1.0.0"), [f"x.t{i}" for i in range(13)]).split()
    )
    assert f"{skeleton} из них заняты скелетом" in text, text
    assert f"не больше {LAYER_TOOL_LIMIT}" in text, text


def test_the_template_readme_names_the_same_numbers() -> None:
    """README шаблона слоя — то, что читает автор слоя до первой установки."""
    skeleton = _skeleton_tools()
    text = " ".join(TEMPLATE_README.read_text(encoding="utf-8").split())
    assert f"Не больше {LAYER_TOOL_LIMIT} инструментов" in text
    assert f"{skeleton} из них уже заняты скелетом" in text
