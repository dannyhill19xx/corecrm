"""Включение слоя заказчика по тенанту — два читателя одной строки конфигурации (план ``12-14``).

Критерий 3 § Phase 12, решения владельца A4 («инструменты и реализации точек
расширения включаются ПО ТЕНАНТУ и по умолчанию выключены») и B4 («capability
выдаётся агенту по тенанту»). Писатель конфигурации — команда ``tenant.set_layer``;
здесь — её ЧТЕНИЕ, и читателей ровно два, по одному на замок.

* :func:`enabled_layer_tools` — замок БЛОКА. ``all_tool_schemas`` ставит включённые
  тенанту инструменты слоя ПОСЛЕ скелета; инструмент, которого нет в блоке, модель
  назвать не может (enum стадии A).
* :func:`agent_capabilities_for` — замок ПРАВ. Права агента в процессе агента берутся
  из КОДА (``capabilities_of(Role.AGENT)``), а не из ``app.role_capability`` (поправка
  4 исследования): строка роли агенту ничего не дала бы. Поэтому право включённого
  инструмента добавляется здесь, и эту функцию зовут ОБЕ ветви процесса агента — ход
  (``cli._agent_deps_for``) и сверка (``cli._reconcile_actor``). Шина отказывает
  ``require_capability`` команде, чьего права нет.

Выключенный инструмент отказан и блоком, и правом — два замка, и один не опирается на
другой.

## Второй замок поверх отказа загрузчика

Загрузчик (``12-11``) уже не регистрирует команду слоя, чьё право не своё. Здесь то же
правило — :func:`~corecrm.app.layer.layer_capability_is_own` — стоит ещё раз, на пути
права к агенту: команда, оказавшаяся в реестре в обход загрузчика (или после его
ошибки), с правом скелета не отперла бы агенту команды скелета, чей замок — это право
(T-12-14-05). Не прошедшее — строка журнала ``layer.capability_refused``.

## Только через ``layer_registry()``

Процесс агента строит ``deps_for`` и гонит сверку ДО того, как шина что-либо загрузит
(шина грузит слой в ``handler_for``). Читатели здесь идут через
:func:`~corecrm.app.layer.layer_tools` — единственный вход реестра слоя, который сам
загружает слой; прямое чтение реестра нашло бы в таком процессе пустоту (гейт
``tests/boundary/test_layer_registry_readers.py``; свежий подпроцесс —
``tests/integration/test_layer_enablement_process.py``).

## Включённое, но не установленное — пропускается и называется

Слой обновили, инструмент из него ушёл, конфигурация контура его называет: блок и права
строятся по установленному (ход не роняется), и строка ``layer.tool_missing`` называет
контур, пропавшие имена и установленные инструменты — форма
``identity.canonicalizer_missing`` (``12-12``), ``CLAUDE.md`` Integrations: тихих
заглушек нет.

## Чтение — в транзакции вызывающего, по GUC тенанта

Строка конфигурации читается в ``uow`` вызывающего, предикат — GUC ``app.tenant_id``,
тот же, что читает RLS (решение ``D-12-20`` у ``identity_keys``): под ролью приложения
он совпадает с политикой, в сессии без тенанта не находит ничего — и сессия получает
скелет без слоя, то есть умолчание A4. Кэша нет: строка одна на контур и по первичному
ключу, а устаревший кэш выдал бы агенту выключенное.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.commands import load_all
from corecrm.app.defaults import capabilities_of
from corecrm.app.layer import layer_capability_is_own, layer_tools
from corecrm.app.ports import UnitOfWork
from corecrm.domain.access import Role
from corecrm.logging import get_logger

__all__ = [
    "CAPABILITY_REFUSED",
    "TOOL_MISSING",
    "agent_capabilities_for",
    "enabled_layer_tools",
]

#: Событие журнала: контуру включён инструмент, которого в установленном слое нет.
TOOL_MISSING: Final = "layer.tool_missing"

#: Событие журнала: право включённого инструмента не своё слою — агенту не выдаётся.
CAPABILITY_REFUSED: Final = "layer.capability_refused"

#: Инструменты, включённые контуру. Тенант — GUC транзакции, тот же, что читает RLS.
_ENABLED_SQL: Final[LiteralString] = (
    "select tenant_id, layer_tools from app.tenant_config"
    " where tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)

log = get_logger("corecrm.layer")


async def enabled_layer_tools(uow: UnitOfWork) -> tuple[str, ...]:
    """Инструменты слоя, включённые контуру транзакции ``uow`` и установленные, — по имени.

    Пересечение строки конфигурации с :func:`~corecrm.app.layer.layer_tools`. Нет строки
    или ничего не включено — пусто: блок тенанта — скелет байт-в-байт (A4).
    """
    installed = layer_tools()
    cursor = await uow.execute(_ENABLED_SQL)
    row = await cursor.fetchone()
    if row is None or not row[1]:
        return ()
    named = sorted({str(name) for name in row[1]})
    missing = [name for name in named if name not in installed]
    if missing:
        log.warning(
            TOOL_MISSING,
            tenant_id=str(row[0]),
            missing=missing,
            installed=sorted(installed),
        )
    return tuple(name for name in named if name in installed)


async def agent_capabilities_for(uow: UnitOfWork) -> frozenset[str]:
    """Права агента контура транзакции ``uow``: роли агента плюс права включённых инструментов.

    Право инструмента добавляется, только если оно своё слою
    (:func:`~corecrm.app.layer.layer_capability_is_own`) — второй замок; иначе строка
    журнала :data:`CAPABILITY_REFUSED`, и право агенту не уходит.
    """
    rights = {str(item) for item in capabilities_of(Role.AGENT)}
    # Читатель — ПЕРВЫМ: в процессе агента эта функция — первое касание реестра (сборка
    # зависимостей хода), и слой обязан загрузить вход `layer_registry()`, а не случайный
    # `load_all()` перед ним, который скрыл бы читателя мимо входа.
    enabled = await enabled_layer_tools(uow)
    commands = load_all()
    for name in enabled:
        capability = commands[name].Meta.capability
        if layer_capability_is_own(capability):
            rights.add(capability)
        else:
            log.warning(CAPABILITY_REFUSED, name=name, capability=capability)
    return frozenset(rights)
