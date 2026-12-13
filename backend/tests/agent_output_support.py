"""Канареечная команда белого списка K-6 — одна форма на две полосы.

Белый список :data:`~corecrm.app.commands.base.AGENT_OUTPUT_COMMANDS` читают
ровно двое: предикат shadow в шине (пропускает) и ``all_tool_schemas``
(не показывает модели). Оба читателя проверяются узлами, и обоим нужна команда
с именем ИЗ КОНСТАНТЫ, а не с именем, переписанным в тест руками.

**Почему канарейка, а не настоящая команда.** ``agent.propose`` заводит план
``05-05`` — следующий в той же волне; на момент ``05-04`` её в реестре нет, и
узел, написанный на несуществующем имени, был бы зелен вакуумно. Канарейка
берёт имя у самой константы: переименование канала вывода красит узлы, а не
проходит мимо них.

**Почему настоящая команда снимается на время узла.** Когда ``05-05`` её
заведёт, предмет узлов не изменится: они проверяют ПРЕДИКАТ и ФИЛЬТР, а не
обработчик предложения, которому нужны ход, спаны и ключ идемпотентности.
Поэтому реестр и таблица обработчиков подменяются на время узла и возвращаются
как были — узел остаётся про своё и не начинает зависеть от чужого плана.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

from corecrm.app import bus as bus_module
from corecrm.app.commands import (
    COMMAND_REGISTRY,
    Command,
    Meta,
    Reversibility,
    Subject,
    load_all,
    register,
)
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS

__all__ = ["PROPOSE_NAME", "canary_output_command"]

#: Имя канала вывода агента — берётся у константы, а не пишется строкой.
PROPOSE_NAME: Final[str] = next(iter(AGENT_OUTPUT_COMMANDS))


@contextmanager
def canary_output_command(handler: Any = None) -> Iterator[type[Command]]:
    """Команда белого списка, живущая ровно на время узла.

    ``handler`` — обработчик, который шина позовёт, если узел доходит до
    исполнения. ``None`` означает «узел до обработчика не дойдёт» (проверяется
    фильтр tool-блока, а не исполнение).
    """
    # Настоящие модули команд импортируются ДО подмены: иначе первый же
    # `load_all()` внутри узла зарегистрировал бы настоящую `agent.propose`
    # (план 05-05) поверх канарейки того же имени и упал бы на занятом имени.
    load_all()

    registry_snapshot = dict(COMMAND_REGISTRY)
    handlers_snapshot = dict(bus_module._HANDLERS)
    COMMAND_REGISTRY.pop(PROPOSE_NAME, None)
    bus_module._HANDLERS.pop(PROPOSE_NAME, None)
    try:

        @register
        class CanaryOutput(Command):
            """Канал вывода агента: предложение, а не действие над доменом."""

            client_id: uuid.UUID

            class Meta(Meta):
                name = PROPOSE_NAME
                surfaces = frozenset({"agent"})
                capability = "agent_run:record"
                subject = Subject("client", "client_id")
                reversibility = Reversibility.REVERSIBLE
                authorize = None

        if handler is not None:
            bus_module._HANDLERS[PROPOSE_NAME] = handler
        yield CanaryOutput
    finally:
        COMMAND_REGISTRY.clear()
        COMMAND_REGISTRY.update(registry_snapshot)
        bus_module._HANDLERS.clear()
        bus_module._HANDLERS.update(handlers_snapshot)
