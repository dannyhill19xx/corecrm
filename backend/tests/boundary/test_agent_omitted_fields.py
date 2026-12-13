"""``CommandMeta.agent_omitted`` — поля, которых НЕТ у агента (``12.2-07``, блокер 4 ревизии 1).

Зеркало ``agent_required``: то объявляет, что агенту ОБЯЗАТЕЛЬНО подать, это — что агенту
ЗАПРЕЩЕНО подавать. Одно множество имён, два читателя, как у зеркала:

* ``tool_registry._tighten_for_the_agent`` убирает эти свойства из tool-схемы агента
  (``properties`` и ``required``) — модель о поле не знает и токенов блока на него не платит;
* ``CommandBus.execute`` отвергает актора-агента, подавшего непустое значение, ДО транзакции —
  вызов, собранный мимо показанной схемы, не попытка действия, а промах (довод
  ``agent_required``), и строки журнала за ним нет.

Первый и сегодня единственный случай — ``task.move_stage``: место карточки в колонке выбирает
ЧЕЛОВЕК (решения C2 и C4 § Phase 12.2), поэтому ``after_task_id`` в схеме агента нет, а перенос
агента встаёт в начало колонки.

ЧТО ДОКАЗАНО ЗДЕСЬ
------------------

* схема агента ``task.move_stage`` не несёт ``after_task_id`` ни в ``properties``, ни в
  ``required``, а схема API (документ приложения) — несёт: расхождение поверхностей ровно
  объявленное, и порядок оставшихся свойств — порядок модели (стабильный префикс блока);
* у КАЖДОЙ команды реестра ``agent_omitted`` — подмножество её полей и не пересекается с
  ``agent_required``: поле не может быть одновременно обязательным агенту и запрещённым ему;
* рубеж шины читает то же множество (:func:`~corecrm.app.bus.agent_omitted_present`);
* декоративное объявление — опечатка, поле, обязательное типом, пересечение с
  ``agent_required``, команда без поверхности агента — падающий ``register``, а не код-ревью.

Узел места (агент встаёт в начало, человек — после якоря, ненулевое значение агента без строки
журнала) — ``tests/integration/test_task_move_stage.py::test_the_agent_cannot_choose_placement``.

ПРОБЫ СРЫВОМ
------------

Убрать имя из ``Meta.agent_omitted`` — красен узел схемы; снять проверку в шине — красен узел
места (агент встал после якоря).
"""

from __future__ import annotations

import uuid
from typing import Any, Final

import pytest

from corecrm.api.app import create_app
from corecrm.app.bus import agent_omitted_present
from corecrm.app.commands import load_all
from corecrm.app.commands.base import (
    Command,
    CommandContractError,
    CommandMeta,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.task_move_stage import MoveTaskStage
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of
from corecrm.domain.ids import ClientId

MOVE: Final = "task.move_stage"
PLACEMENT: Final = "after_task_id"


def _api_body(name: str) -> dict[str, Any]:
    """Схема ТЕЛА HTTP-запроса команды — из документа приложения, а не из модели."""
    document = create_app().openapi()
    operation = document["paths"][f"/api/commands/{name}"]["post"]
    reference = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    schema: dict[str, Any] = document["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    return schema


def test_the_task_move_declares_the_placement_field_as_omitted_for_the_agent() -> None:
    """Объявление — ровно ``{after_task_id}``, и оно стоит у команды из блока агента."""
    assert MOVE in {name for name, _ in model_facing_commands()}, (
        f"{MOVE} не в блоке инструментов агента — объявлению нечего сужать"
    )
    assert MoveTaskStage.Meta.agent_omitted == frozenset({PLACEMENT}), (
        f"место карточки снова выбирает агент: Meta.agent_omitted = "
        f"{sorted(MoveTaskStage.Meta.agent_omitted)}"
    )


def test_the_agent_schema_has_no_placement_field_and_the_api_schema_has_it() -> None:
    """Схема агента без ``after_task_id``; схема человека — с ним; остальное — общее.

    Утверждение о РАЗНИЦЕ, а не о двух списках: свойства схемы агента — это свойства модели
    минус объявленное множество, в порядке модели. Перестановка оставшихся свойств — это
    перестройка стабильного префикса блока, оплачиваемая холодным prefill'ом (``CLAUDE.md``).
    """
    parameters = tool_schema_of(MoveTaskStage)["parameters"]
    assert PLACEMENT not in parameters.get("properties", {}), (
        f"{PLACEMENT} в схеме инструмента агента: модель может выбрать место карточки (C2, C4). "
        f"Свойства: {list(parameters.get('properties', {}))}"
    )
    assert PLACEMENT not in parameters.get("required", []), parameters.get("required")

    api = _api_body(MOVE)
    assert PLACEMENT in api.get("properties", {}), (
        f"{PLACEMENT} пропал из HTTP-контракта: человек на доске не может поставить карточку "
        "туда, куда отпустил"
    )

    expected = [name for name in MoveTaskStage.model_fields if name != PLACEMENT]
    assert list(parameters["properties"]) == expected, (
        f"свойства схемы агента разошлись с моделью не ровно на объявленное поле: "
        f"{list(parameters['properties'])} против {expected}"
    )


def test_every_omitted_field_is_a_field_and_never_required_of_the_agent() -> None:
    """У каждой команды реестра: ``agent_omitted`` ⊆ полей и ∩ ``agent_required`` = ∅."""
    registry = load_all()
    declared = {name: command.Meta.agent_omitted for name, command in registry.items()}
    assert any(declared.values()), "ни одна команда не объявляет agent_omitted — гейт в пустоте"
    for name, omitted in sorted(declared.items()):
        command = registry[name]
        unknown = sorted(omitted - set(command.model_fields))
        assert not unknown, f"{name}: agent_omitted называет поля, которых нет: {unknown}"
        both = sorted(omitted & command.Meta.agent_required)
        assert not both, f"{name}: поля {both} одновременно обязательны агенту и запрещены ему"
        for field in sorted(omitted):
            schema = tool_schema_of(command)["parameters"]
            assert field not in schema.get("properties", {}), (
                f"{name}: объявленное запрещённым поле {field} осталось в схеме агента"
            )


def test_the_bus_reads_the_same_set() -> None:
    """Рубеж шины читает ТО ЖЕ множество: непустое значение — названо, пустое — нет."""
    base: dict[str, Any] = {
        "client_id": ClientId(uuid.uuid4()),
        "task_id": uuid.uuid4(),
        "to_stage_id": uuid.uuid4(),
        "span_id": uuid.uuid4(),
    }
    placed = MoveTaskStage(**base, after_task_id=uuid.uuid4())
    unplaced = MoveTaskStage(**base)
    assert agent_omitted_present(placed, MoveTaskStage.Meta) == (PLACEMENT,)
    assert agent_omitted_present(unplaced, MoveTaskStage.Meta) == ()
    # Команда без объявления — рубеж молчит, что бы она ни несла.
    assert agent_omitted_present(placed, load_all()["deal.move_stage"].Meta) == ()


@pytest.mark.parametrize(
    ("omitted", "required", "surfaces", "expected"),
    [
        pytest.param(
            frozenset({"anchor"}),
            frozenset(),
            frozenset({"api", "agent"}),
            "которых\nнет",
            id="опечатка",
        ),
        pytest.param(
            frozenset({"client_id"}),
            frozenset(),
            frozenset({"api", "agent"}),
            "обязательны ТИПОМ",
            id="обязательно-типом",
        ),
        pytest.param(
            frozenset({"note"}),
            frozenset({"note"}),
            frozenset({"api", "agent"}),
            "agent_required",
            id="пересечение-с-обязательным",
        ),
        pytest.param(
            frozenset({"note"}),
            frozenset(),
            frozenset({"api"}),
            "без поверхности агента",
            id="нет-поверхности-агента",
        ),
    ],
)
def test_a_decorative_omission_does_not_register(
    omitted: frozenset[str], required: frozenset[str], surfaces: frozenset[str], expected: str
) -> None:
    """Четыре способа сделать ``agent_omitted`` бессмысленным — падающий ``register``.

    Опечатка не убрала бы из схемы ничего и не покраснела бы нигде; поле, обязательное типом,
    убранное из схемы, сделало бы команду несобираемой агентом; пересечение с
    ``agent_required`` — противоречие «обязан и не смеет»; объявление у команды без поверхности
    агента — сторож без охраняемого.
    """

    class Canary(Command):
        """Канарейка."""

        client_id: uuid.UUID
        note: str | None = None

        class Meta(CommandMeta):
            name = f"canary.agent_omitted.{uuid.uuid4().hex}"
            capability = "client:update"
            authorize = None
            reversibility = Reversibility.REVERSIBLE
            subject = Subject("client", "client_id")

    Canary.Meta.agent_omitted = omitted  # type: ignore[misc]
    Canary.Meta.agent_required = required  # type: ignore[misc]
    Canary.Meta.surfaces = surfaces  # type: ignore[misc]

    with pytest.raises(CommandContractError) as refusal:
        register(Canary)
    text = " ".join(str(refusal.value).split())
    assert all(part in text for part in expected.split("\n")), text
