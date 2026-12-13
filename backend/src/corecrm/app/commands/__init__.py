"""Команды приложения — единственный путь записи.

Одна команда = один модуль = четыре артефакта (HTTP-эндпоинт, tool-схема,
запись аудита, правило отката). Форма объявления живёт в :mod:`.base`, сами
команды приезжают планами ``01-07``…``01-14``.

В фазе 1 после этого плана реестр **пуст**, и это правильное состояние: контракт
объявлен раньше первой команды намеренно, чтобы команды писались против него, а
не изобретали форму каждая свою.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Mapping
from types import MappingProxyType

from corecrm.app.commands.base import (
    COMMAND_REGISTRY,
    FORBIDDEN_FIELD_NAMES,
    Command,
    CommandContractError,
    CommandMeta,
    CommandRejected,
    FeedFacts,
    FeedSpec,
    Idempotency,
    Meta,
    Reversibility,
    Subject,
    field_paths,
    register,
)

__all__ = [
    "COMMAND_REGISTRY",
    "FORBIDDEN_FIELD_NAMES",
    "Command",
    "CommandContractError",
    "CommandMeta",
    "CommandRejected",
    "FeedFacts",
    "FeedSpec",
    "Idempotency",
    "Meta",
    "Reversibility",
    "Subject",
    "field_paths",
    "load_all",
    "load_in_progress",
    "register",
]

#: Глубина вложенных вызовов :func:`load_all`. Проверки загрузчика слоя сами зовут
#: реестр всей установки (``unrecoverable_commands`` → ``model_facing_commands`` →
#: ``load_all``), а ``layer_registry()`` обязан запомнить снимок только после
#: ВНЕШНЕГО вызова: вложенный вызов во время загрузки увидел бы неполный реестр.
_depth = 0


def load_all() -> Mapping[str, type[Command]]:
    """Импортировать все модули команд, затем слой заказчика, и вернуть заполненный реестр.

    Реестр наполняется побочным эффектом импорта: команда попадает в него, когда
    исполняется декоратор :func:`~corecrm.app.commands.base.register`. Значит,
    проверка «ни одна команда не объявляет ``tenant_id``» обязана сначала
    импортировать все модули — иначе она вечно зелёная на пустом реестре и не
    заметит команду, добавленную следующей волной.

    **Слой заказчика — после скелета** (план ``12-11``): точки входа
    ``core_crm.tools``/``core_crm.identity_canonicalize`` грузит
    :func:`corecrm.app.layer.load_layer`, и только ВНЕШНИЙ вызов: проверки слоя
    зовут этот реестр сами. Загрузчик идемпотентен — ``load_all`` зовут многие
    места (``model_facing_commands``, ``handler_for``, роутер, узлы реестра), и
    повторный вызов не регистрирует точки заново. Импорт загрузчика — в теле
    функции: ``app.layer`` зовёт ``tool_registry`` и ``agent_policy_set``, а те
    импортируют этот пакет.

    Возвращается неизменяемое отображение: реестр наполняется регистрацией, а не
    правкой словаря снаружи.

    :raises corecrm.app.layer.LayerContractError: слой заказчика нарушил контракт —
        процесс со слоем не стартует.
    """
    global _depth
    _depth += 1
    try:
        for module in pkgutil.walk_packages(__path__, prefix=f"{__name__}."):
            if module.name == f"{__name__}.base":
                continue
            importlib.import_module(module.name)
        if _depth == 1:
            from corecrm.app.layer import load_layer

            load_layer()
    finally:
        _depth -= 1
    return MappingProxyType(COMMAND_REGISTRY)


def load_in_progress() -> bool:
    """Идёт ли сейчас :func:`load_all` — снимок реестров слоя в это время неполон."""
    return _depth > 0
