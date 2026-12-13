"""CR-F01 (ревью фазы 12): статус отдаёт писателям политики только то, что валидатор примет.

Ревизия политики переживает код. С ``261109-inm`` первое же сохранение Экрана 20 называет
в ``rules`` каждое имя ``proposable`` — значит и включённый инструмент слоя; выпуск слоя,
снявший или переименовавший его, оставляет имя в ревизии. Правило 1 ``agent.policy_set``
отказывает ВСЕМУ снимку с таким именем, а пульт и оба переключателя паузы шлют ``rules``
обратно таким, каким его отдал статус: стоп-кран не работал.

Узлы здесь — без базы, быстрой полосой: они держат СВЯЗЬ двух читателей одного правила.
Статус делит пороги :func:`rules_now`, валидатор отказывает по :func:`policy_tool_names`, и
это одно множество. Сквозной путь по HTTP (статус → пауза → 200) — узел
``tests/integration/test_agent_api.py::test_cr_f01_…``.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from corecrm.app.commands.agent_policy_set import (
    NOT_AN_AGENT_TOOL,
    SetAgentPolicy,
    policy_tool_names,
    rules_now,
    unrecoverable_commands,
)
from corecrm.app.tool_registry import model_facing_commands

#: Имя, которого в установке нет: так выглядит порог инструмента, снятого выпуском слоя.
GONE = "sample.gone_tool"


def snapshot(rules: dict[str, str], *, paused: bool = True) -> SetAgentPolicy:
    """Снимок так, как его шлёт переключатель паузы: пороги как есть, пауза перевёрнута."""
    return SetAgentPolicy.model_validate(
        {"policy_id": uuid.uuid4(), "paused": paused, "rules": rules, "default_mode": "deny"}
    )


def test_the_set_is_the_tool_block_of_the_whole_installation() -> None:
    names = policy_tool_names()
    assert names == frozenset(name for name, _ in model_facing_commands())
    assert names, "пустое множество сделало бы узлы ниже зелёными ни о чём"
    assert GONE not in names


def test_a_vanished_name_in_the_snapshot_jams_the_pause_and_the_split_unjams_it() -> None:
    """Сама поломка и её снятие одним узлом: сырые пороги — отказ, живые — приняты."""
    stored = {"client.add_note": "gate", GONE: "deny"}

    with pytest.raises(ValidationError) as refused:
        snapshot(stored)
    assert NOT_AN_AGENT_TOOL.format(name=GONE) in str(refused.value)

    now = rules_now(stored)
    assert now.live == {"client.add_note": "gate"}
    assert now.orphaned == [GONE]
    snapshot(now.live)


def test_every_live_name_is_accepted_and_every_orphan_would_be_refused() -> None:
    """Деление и отказ — ОДНО множество: живое проходит правило 1, исчезнувшее — нет.

    Порог — ``gate``: ``auto`` у необратимой команды отказывает правило 2, и узел
    проверял бы не то.
    """
    stored = {name: "gate" for name in policy_tool_names()} | {
        GONE: "deny",
        "client.no_such_command": "gate",
        "agent.propose": "gate",
    }
    now = rules_now(stored)

    assert set(now.live) == policy_tool_names()
    assert now.orphaned == sorted([GONE, "agent.propose", "client.no_such_command"])
    snapshot(now.live)
    for name in now.orphaned:
        with pytest.raises(ValidationError):
            snapshot({name: "gate"})


def test_the_split_keeps_the_written_mode_and_does_not_touch_autonomy() -> None:
    """Деление не переписывает порог: живой ``auto`` остаётся ``auto``, необратимое — как есть."""
    reversible = next(
        name for name in sorted(policy_tool_names()) if name not in unrecoverable_commands()
    )
    now = rules_now({reversible: "auto", GONE: "auto"})
    assert now.live == {reversible: "auto"}
    assert now.orphaned == [GONE]


def test_no_orphan_means_the_same_rules() -> None:
    stored = {"client.add_note": "auto", "email.send": "deny"}
    assert rules_now(stored) == (stored, [])
    assert rules_now({}) == ({}, [])
