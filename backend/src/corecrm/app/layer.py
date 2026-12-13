"""Слой заказчика: загрузчик точек входа и его отказы на старте (критерий 3 фазы 12, PLAT-06).

Скелет приезжает заказчику колесом; доработки заказчика живут в ЕГО пакете, который
ставится рядом и объявляет точки входа (``entry_points``) двух групп. Точек
расширения в v1 ровно две (решение B3):

* ``core_crm.tools`` — инструменты агента. Значение точки — модуль, который
  регистрирует ОБЫЧНЫЕ команды декоратором ``@register`` в тот же
  ``COMMAND_REGISTRY``, что у скелета (B4): с обратимостью, правом и поверхностями;
  в таблицы скелета команда слоя пишет только через шину, обработчиком в ``ctx.uow``;
* ``core_crm.identity_canonicalize`` — реализации порта
  :class:`~corecrm.app.ports.IdentityCanonicalizer`. Имя точки —
  ``<пространство слоя>.<имя>``, значение — ``модуль:вызываемое``.

## Один слой на установку, включение — по тенанту (A4)

В установке не больше одного слоя заказчика: точки входа больше чем одного
дистрибутива — отказ старта. Всё, что слой приносит, у каждого тенанта ВЫКЛЮЧЕНО,
пока конфигурация тенанта его не включит (канон «generic core default-off»): блок
инструментов тенанта строится по скелету (:func:`~corecrm.app.tool_registry.\
skeleton_model_facing_commands`), включение по тенанту — план ``12-14``.

## Отказ — на старте и громко, строкой «что — почему — что сделать»

Загрузчик проверяет каждую НОВУЮ команду реестра — всё, что зарегистрировано за
загрузку слоя, какой бы точкой ни пришло (CR-B01), — после ``ep.load()`` в порядке:
дистрибутив → пространство имён → право → подписи → обратимость → схема → предел →
импорты → имена скелета. Нарушение — :class:`LayerContractError`, которое роняет процесс на старте
(API строит роутер из реестра при импорте, агент — блок инструментов), а не экран у
человека. Отказ ЛИПКИЙ: следующий ``load_all()`` того же процесса поднимает то же
исключение, а не принимает слой, наполовину оставшийся в реестре.

* **Пространство имён одно и не скелета.** Префикс до первой точки общий у всех
  команд и канонизаторов слоя и не совпадает ни с одним префиксом команд скелета:
  подмена или дополнение ``client.*``/``task.*`` невозможны.
* **Право — только своё** (ревизия 1 плана, блокер 2): capability команды слоя
  начинается с ``<пространство>:`` и не совпадает ни с одним правом скелета
  (``DEFAULT_ROLES`` всех ролей и ``Meta.capability`` команд скелета). Иначе
  инструмент, объявивший ``client:create``, при включении тенанту отпер бы агенту
  команды скелета, уже стоящие в блоке, чей единственный замок — право. То же
  правило — :func:`layer_capability_is_own`, второй замок ``12-14``.
* **Подписи обязательны** (UI-SPEC P12-19): без глагола действия и существительного
  строки ленты команда слоя не регистрируется — машинное имя на экран не выходит. И у
  каждого инструмента слоя своя: две одинаковые подписи (без учёта регистра и пробелов) —
  отказ (WR-F02), иначе экран политики агента показал бы две неразличимые строки порогов.
  Совпадение с подписью СКЕЛЕТА загрузчик не видит: подписи скелета живут только в
  ``copy.ts`` фронтенда, и различать такие строки — дело экрана.
* **Необратимое агенту не отдаётся** (решение владельца после исследования):
  agent-команда слоя ``irreversible`` либо ``compensatable`` без компенсации —
  отказ. Правило «нечем откатить» берётся у
  :func:`~corecrm.app.commands.agent_policy_set.unrecoverable_commands`, а не
  формулируется здесь заново: иначе политика ``default_mode="auto"`` не прошла бы
  проверку ни у одного тенанта, включая тех, кому слой не включён.
* **Схема плоская** — тот же :func:`~corecrm.app.tool_registry.tool_schema_of`
  (союз роняет весь блок инструментов, шаблон модели отвечает 400) и тот же список
  :data:`~corecrm.app.tool_registry.PCRE_SHORTCUTS`, что у гейтов скелета.
* **Предел** :data:`LAYER_TOOL_LIMIT` agent-команд (B4).
* **Своего соединения у слоя нет.** Ни один ``.py`` дистрибутива слоя — по ВСЕМ
  файлам ``dist.files``, не только по модулю точки входа — не импортирует драйвер
  базы, ORM, адаптеры и загрузчик сида скелета (:data:`LAYER_FORBIDDEN_IMPORTS`):
  своё соединение — это запись мимо аудита и отката. У точки без дистрибутива
  (узлы с построенным руками ``EntryPoint``) смотрятся модули её пакета в
  ``sys.modules``. Граница названа: проверка СТАТИЧЕСКАЯ — импорт, собранный строкой
  во время исполнения, она не видит; это рубеж честной ошибки, а не песочница.
* **Из скелета — только имена Python-API слоя** (:data:`LAYER_API`, ``D-12-29``). Тот же
  обход тех же файлов, ПОСЛЕ запрещённых импортов (их строка говорит автору больше):
  имя ``corecrm.*`` вне списка, модуль скелета целиком (``import corecrm.x``,
  ``from corecrm.app import bus``) и ``*`` — отказ. Форма каждого имени списка
  печатается в раздел ``layer_api`` золотого файла ``corecrm/public_surface.json``:
  смена её — смена серии, а имя вне списка скелет меняет без смены серии, и слой
  сломался бы на обновлении, которое его пин принимает молча. Импорты под
  ``if TYPE_CHECKING:`` проверяются тоже (проверка статическая); граница та же, что у
  запрещённых.

Строки отказа кодируются в cp1251 (P12-21): значения из слоя — через
:func:`~corecrm.app.operator_text.echoed`; знаков ``×``, ``≥``, ``≤``, ``→`` в строках нет.

## По происхождению

:data:`LAYER_ORIGIN` — первый в продукте признак «чья это команда»: имя → (дистрибутив,
версия). По нему блок инструментов, генератор фикстуры воркера и гейты словарей
скелета отличают скелет от слоя, а не по списку имён.

## Один вход читателей — :func:`layer_registry`

Загрузчик ленив, а читатели реестров слоя живут в процессах, где до них ничто не
зовёт ``load_all()``: ``_agent_serve`` строит ``deps_for`` и гонит сверку раньше
первого хода, шина грузит слой только в ``handler_for`` — после валидации команды.
Поэтому :data:`LAYER_ORIGIN` и :data:`CANONICALIZERS` — ВНУТРЕННИЕ имена модуля (в
``__all__`` их нет, гейт ``tests/boundary/test_layer_registry_readers.py`` краснит
прямое чтение вне модуля), а читатель получает неизменяемый снимок из
:func:`layer_registry`, который сам зовёт ``load_all()`` при первом обращении и
запоминает результат: его зовут на КАЖДОЕ сообщение канала. Память ставится только
после ВНЕШНЕГО ``load_all()`` — вложенный вызов во время загрузки не замораживает
неполный реестр. :func:`reset_layer_registry` — для узлов со снимком реестров.

Импорты ``corecrm.app.commands`` (пакет), ``tool_registry`` и ``agent_policy_set`` —
в теле функций, и это названный цикл: пакет команд зовёт этот модуль из
``load_all``, а ``tool_registry`` зовёт его из ``skeleton_model_facing_commands``.
"""

from __future__ import annotations

import ast
import io
import sys
import tokenize
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, cast

from corecrm.app.commands.base import COMMAND_REGISTRY, CommandContractError, Reversibility
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.operator_text import echoed
from corecrm.app.ports import IdentityCanonicalizer
from corecrm.domain.access import is_capability

__all__ = [
    "CANONICALIZE_COLLISIONS",
    "CANONICALIZE_GROUP",
    "CANONICALIZE_KEY",
    "CAUSE_ABOVE",
    "LAYER_API",
    "LAYER_FORBIDDEN_IMPORTS",
    "LAYER_NOT_INSTALLED",
    "LAYER_TOOL_LIMIT",
    "TOOLS_GROUP",
    "TOOLS_KEY",
    "UNKNOWN_CANONICALIZER",
    "UNKNOWN_TOOL",
    "LayerContractError",
    "LayerIdentity",
    "LayerRegistry",
    "canonicalize_collisions",
    "layer_capability_is_own",
    "layer_identity",
    "layer_registry",
    "layer_tools",
    "load_layer",
    "reset_layer_registry",
    "tool_labels_catalog",
    "unknown_canonicalizer",
    "unknown_tool",
]

#: Группа точек входа инструментов агента (B3).
TOOLS_GROUP: Final = "core_crm.tools"

#: Группа точек входа реализаций ``identity.canonicalize`` (B3). Имя реализации —
#: имя точки (``<пространство>.<имя>``), значение — ``модуль:вызываемое``.
CANONICALIZE_GROUP: Final = "core_crm.identity_canonicalize"

_GROUPS: Final = (TOOLS_GROUP, CANONICALIZE_GROUP)

#: Предел agent-команд слоя (B4). Довод — цена блока инструментов в токенах, а не в
#: секундах: 159 токенов на команду, запас ``n_ctx`` — около 26 команд, и 14 из них
#: заняты скелетом (замер спайка ``06-21``, ``CLAUDE.md``).
#:
#: **13 → 12 планом ``12.2-07``** (решение C4 фазы 12.2: «блок растёт на одну команду,
#: бюджет слоя 13 → 12 — записать»): четырнадцатой командой скелета стал
#: ``task.move_stage`` (~159 токенов). Сумму «предел + блок скелета = 26» держит узел
#: ``tests/boundary/test_layer_tool_budget.py`` — следующая agent-команда скелета покраснит
#: его в тот же прогон, и предел сдвигается решением, а не обнаруживается у заказчика.
LAYER_TOOL_LIMIT: Final = 12

#: Что модуль слоя не импортирует: драйверы базы (``psycopg``, его пул, ``psycopg2``,
#: ``asyncpg``), ORM (``sqlalchemy``), адаптеры и загрузчик сида скелета. Своё
#: соединение — запись мимо шины, то есть мимо ``zz_audit`` и отката (B4); загрузчик
#: сида работает ролью-владельцем и гасит триггеры аудита. Список повторяет запреты
#: контрактов import-linter 2 и 4 для ``app``/``api`` — слой стоит по ту же сторону.
LAYER_FORBIDDEN_IMPORTS: Final[tuple[str, ...]] = (
    "psycopg",
    "psycopg_pool",
    "psycopg2",
    "asyncpg",
    "sqlalchemy",
    "corecrm.adapters",
    "corecrm.seed",
)

#: Python-API слоя (``D-12-29``, решение владельца 2026-11-09): модуль скелета → имена,
#: которые модуль слоя вправе импортировать. ОДИН дом: загрузчик отказывает импорту
#: ``corecrm.*`` вне списка, генератор ``scripts/export_public_surface.py`` печатает форму
#: каждого имени в раздел ``layer_api`` золотого файла. Одна запись — один путь импорта:
#: имя, реэкспортированное другим модулем, по второму пути не разрешено.
#:
#: * ``commands.base`` — объявление команды; ``Idempotency`` — значения
#:   ``Meta.idempotency`` (текст аннотации ``ClassVar[Idempotency]`` их смену не показал бы);
#: * ``bus`` — обработчик: ``Handler`` — форма функции (сигнатура ``handles`` называет его
#:   ИМЕНЕМ), ``CommandRejected`` — объявленный способ отказать по правилу слоя ответом
#:   API, а не ошибкой сервера;
#: * ``ports`` — ``UnitOfWork`` (то, что даёт ``ctx.uow``) и ``IdentityCanonicalizer``
#:   (контракт реализации точки ``identity.canonicalize``);
#: * ``commands.action_revert`` и ``queries.revert_conflict`` — компенсация: строки отказа
#:   ``_irreversible``/``_uncompensated`` отправляют автора слоя к ``@compensates``.
#:
#: Типы, которые слой видит только ИМЕНЕМ аннотации (``ctx.actor``, порты в ``ctx``,
#: ``Meta.authorize``, ``Meta.feed``), в списке нет: их форма не обещана. Строки — данные:
#: модули списка этот модуль не импортирует (названный цикл, см. выше).
LAYER_API: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "corecrm.app.bus": (
            "CommandContext",
            "CommandRejected",
            "Handler",
            "SubjectNotFound",
            "handles",
        ),
        "corecrm.app.commands.action_revert": ("Compensation", "compensates"),
        "corecrm.app.commands.base": (
            "Command",
            "CommandMeta",
            "FeedFacts",
            "Idempotency",
            "Reversibility",
            "Subject",
            "register",
        ),
        "corecrm.app.ports": ("IdentityCanonicalizer", "UnitOfWork"),
        "corecrm.app.queries.revert_conflict": ("RevertTarget",),
    }
)

#: Корень пакета скелета: импорт отсюда проверяется списком :data:`LAYER_API`.
_SKELETON: Final = "corecrm"


class LayerContractError(CommandContractError):
    """Слой заказчика нарушил контракт загрузки: процесс со слоем не стартует."""


# ---------------------------------------------------------------------------
# Строки отказа ВКЛЮЧЕНИЯ слоя тенанту (план ``12-14``). Один дом на двух писателей:
# команду ``tenant.set_layer`` и проход ``corecrm tenant configure`` (``12-15``). Тексты —
# UI-SPEC § Copywriting «Слой заказчика» дословно; путь к ключу — раздел ``[layer]``
# файла конфигурации контура. Кодируются в cp1251 (P12-21); имена — через ``echoed()``.
# ---------------------------------------------------------------------------

#: Путь к ключу инструментов агента, включённых контуру.
TOOLS_KEY: Final = "layer.tools"

#: Путь к ключу реализации точки ``identity.canonicalize``, включённой контуру.
CANONICALIZE_KEY: Final = "layer.identity_canonicalize"

#: Хвост строки отказа загрузки, у которой есть исключение-причина (``raise … from``):
#: процесс печатает трейсбэк, и причина стоит в нём ВЫШЕ строки. Глагол, который
#: трейсбэка не печатает (``tenant configure``), заменяет этот хвост своим указателем
#: (WR-D03 ревью фазы 12) — поэтому хвост один и назван.
CAUSE_ABOVE: Final = "причина названа исключением выше"

#: В установке нет слоя, а включить из него что-то просят.
LAYER_NOT_INSTALLED: Final = "layer: слой заказчика не установлен — включать нечего"

#: Инструмента нет в установленном слое (или он не инструмент агента).
UNKNOWN_TOOL: Final = "{key}: «{name}» — такого инструмента установленный слой заказчика не даёт"

#: Реализации точки расширения нет в установленном слое.
UNKNOWN_CANONICALIZER: Final = (
    "{key}: «{name}» — такой реализации точки identity.canonicalize установленный слой не даёт"
)

#: Новая реализация склеила бы идентичности разных записей. Строки в UI-SPEC нет —
#: правила § Copywriting: что не так — почему — что сделать; число — формой с двоеточием
#: («столкновений: 1»), без согласования числительного (довод «ошибок в файле: 3»).
CANONICALIZE_COLLISIONS: Final = (
    "{key}: реализация «{name}» склеила бы идентичности разных записей — "
    "столкновений: {collisions}; ничего не применено, разберите дубли во вкладке «Дубли» "
    "или оставьте прежнюю реализацию"
)


def unknown_tool(name: str, key: str = TOOLS_KEY) -> str:
    """Строка отказа :data:`UNKNOWN_TOOL` для имени ``name``."""
    return UNKNOWN_TOOL.format(key=key, name=echoed(name))


def unknown_canonicalizer(name: str, key: str = CANONICALIZE_KEY) -> str:
    """Строка отказа :data:`UNKNOWN_CANONICALIZER` для имени ``name``."""
    return UNKNOWN_CANONICALIZER.format(key=key, name=echoed(name))


def canonicalize_collisions(name: str, collisions: int, key: str = CANONICALIZE_KEY) -> str:
    """Строка отказа :data:`CANONICALIZE_COLLISIONS`: реализация ``name``, ``collisions`` ключей."""
    return CANONICALIZE_COLLISIONS.format(key=key, name=echoed(name), collisions=collisions)


#: Имя команды слоя → (дистрибутив, версия). ВНУТРЕННЕЕ: читатели — только через
#: :func:`layer_registry` (гейт ``test_layer_registry_readers.py``).
LAYER_ORIGIN: Final[dict[str, tuple[str, str]]] = {}

#: Имя реализации ``identity.canonicalize`` → вызываемое. ВНУТРЕННЕЕ, как и
#: :data:`LAYER_ORIGIN`.
CANONICALIZERS: Final[dict[str, IdentityCanonicalizer]] = {}

#: Загруженные точки: (группа, имя, значение) → происхождение. Память
#: идемпотентности: точка, уже загруженная, второй раз не грузится.
_POINTS: Final[dict[tuple[str, str, str], tuple[str, str]]] = {}


@dataclass(frozen=True, slots=True)
class LayerIdentity:
    """Установленный слой так, как его называет ``corecrm version``."""

    name: str
    version: str


@dataclass(frozen=True, slots=True)
class LayerRegistry:
    """Неизменяемый снимок реестров слоя — то, что получает читатель."""

    #: Имя команды слоя → (дистрибутив, версия).
    origin: Mapping[str, tuple[str, str]]
    #: Имя реализации ``identity.canonicalize`` → вызываемое.
    canonicalizers: Mapping[str, IdentityCanonicalizer]
    #: Имя команды слоя → ``{"action": …, "feed": …}`` — на ВСЮ установку.
    labels: Mapping[str, Mapping[str, str]]
    #: Установленный слой или ``None``.
    identity: LayerIdentity | None
    #: Пространство имён слоя или ``None``.
    namespace: str | None


@dataclass(slots=True)
class _Loader:
    """Состояние загрузчика процесса."""

    #: Идёт загрузка: вложенный ``load_all()`` из проверок слой не грузит.
    active: bool = False
    #: Установленные точки найдены и загружены — повторный поиск не нужен.
    installed: bool = False
    #: Липкий отказ: следующий вызов поднимает его же.
    refusal: LayerContractError | None = None
    #: Память :func:`layer_registry`.
    memo: LayerRegistry | None = None


_LOADER: Final = _Loader()


def load_layer(eps: Iterable[EntryPoint] | None = None) -> None:
    """Загрузить точки входа слоя и проверить их. Идемпотентен.

    ``eps=None`` — установленные точки обеих групп; узлы подают точки параметром
    (построенный руками ``EntryPoint`` без дистрибутива законен). Уже загруженная
    точка второй раз не грузится, поэтому повторный ``load_all()`` ничего не
    регистрирует заново. Вложенный вызов во время загрузки — пустой.

    :raises LayerContractError: слой нарушил контракт; отказ липкий.
    """
    if _LOADER.refusal is not None:
        raise _LOADER.refusal
    if _LOADER.active:
        return
    if eps is None and _LOADER.installed:
        return
    points = [*(_installed_points() if eps is None else eps)]
    pending = sorted((point for point in points if _key(point) not in _POINTS), key=_key)
    if pending:
        before = frozenset(COMMAND_REGISTRY)
        _LOADER.active = True
        try:
            _load(pending, before)
        except Exception as failure:
            for name in frozenset(COMMAND_REGISTRY) - before:
                del COMMAND_REGISTRY[name]
            refusal = (
                failure
                if isinstance(failure, LayerContractError)
                else LayerContractError(_broken(pending, failure))
            )
            _LOADER.refusal = refusal
            if refusal is failure:
                raise
            raise refusal from failure
        finally:
            _LOADER.active = False
        _LOADER.memo = None
    if eps is None:
        _LOADER.installed = True


def layer_registry() -> LayerRegistry:
    """ЕДИНСТВЕННЫЙ вход читателей реестров слоя: загружает слой сам, один раз на процесс.

    Память ставится только после ВНЕШНЕГО ``load_all()``: снимок, снятый внутри
    загрузки (вложенный вызов), был бы неполным и заморозил бы его.
    """
    memo = _LOADER.memo
    if memo is not None:
        return memo
    from corecrm.app.commands import load_all, load_in_progress

    load_all()
    registry = _snapshot()
    if not load_in_progress() and not _LOADER.active:
        _LOADER.memo = registry
    return registry


def reset_layer_registry() -> None:
    """Забыть снимок :func:`layer_registry`. Для узлов, наполняющих реестры слоя снимком."""
    _LOADER.memo = None


def layer_identity() -> LayerIdentity | None:
    """Установленный слой (дистрибутив и версия) либо ``None`` — для ``corecrm version``."""
    return layer_registry().identity


def tool_labels_catalog() -> dict[str, dict[str, str]]:
    """Подписи команд слоя на ВСЮ установку: ``{имя: {"action": …, "feed": …}}``.

    Каталог — на установку, а не на включённые тенанту инструменты: выключенный после
    использования инструмент иначе исчез бы из исторической ленты, а ветка «подписи
    нет» для команды слоя недостижима по построению (UI-SPEC P12-19).
    """
    return {name: dict(labels) for name, labels in layer_registry().labels.items()}


def layer_tools() -> tuple[str, ...]:
    """Инструменты агента установленного слоя, по имени: что вообще можно включить тенанту.

    Инструмент — команда слоя, которую видит модель: правило «что является инструментом
    агента» живёт ОДНИМ объявлением в
    :func:`~corecrm.app.tool_registry.model_facing_commands`, и здесь оно не пересказано, а
    пересечено с происхождением. api-команда слоя инструментом не является — включать её
    агенту нечего. ``layer_registry()`` зовётся ПЕРВЫМ: в процессе, не тронувшем шину, он
    и загружает слой (``12-11``).
    """
    from corecrm.app.tool_registry import model_facing_commands

    origin = layer_registry().origin
    return tuple(name for name, _ in model_facing_commands() if name in origin)


def layer_capability_is_own(capability: str) -> bool:
    """Право из своего пространства слоя и не совпадающее ни с одним правом скелета.

    Второй читатель — ``agent_capabilities_for`` (``12-14``): тот же замок на пути
    права к агенту, после замка загрузки.
    """
    registry = layer_registry()
    skeleton = frozenset(COMMAND_REGISTRY) - frozenset(registry.origin)
    return _own_capability(capability, registry.namespace, _skeleton_capabilities(skeleton))


# ---------------------------------------------------------------------------
# Загрузка и проверки — порядок проверок есть часть контракта
# ---------------------------------------------------------------------------


def _installed_points() -> list[EntryPoint]:
    return [point for group in _GROUPS for point in entry_points(group=group)]


def _key(point: EntryPoint) -> tuple[str, str, str]:
    return (point.group, point.name, point.value)


def _package_of(point: EntryPoint) -> str:
    """Пакет точки: модуль значения без последнего звена (``a.b.tools`` → ``a.b``)."""
    module = point.module
    return module.rpartition(".")[0] or module


def _origin(point: EntryPoint) -> tuple[str, str]:
    """Происхождение точки: дистрибутив и версия; без дистрибутива — пакет точки."""
    dist = point.dist
    if dist is not None:
        return (dist.name, dist.version)
    return (_package_of(point), "")


def _shown(origin: tuple[str, str]) -> str:
    name, version = origin
    return echoed(f"{name} {version}" if version else name)


def _load(pending: list[EntryPoint], before: frozenset[str]) -> None:
    from corecrm.app.tool_registry import AGENT_SURFACE

    origins = sorted({_origin(point) for point in pending} | set(_POINTS.values()))
    if len(origins) > 1:
        raise LayerContractError(_two_layers(origins, pending))
    origin = origins[0]
    skeleton = before - frozenset(LAYER_ORIGIN)

    targets: dict[str, Any] = {}
    for point in pending:
        if point.group == TOOLS_GROUP:
            _import(point, origin)
        elif point.group == CANONICALIZE_GROUP:
            targets[point.name] = _import(point, origin)
        else:
            raise LayerContractError(_foreign_group(origin, point))

    # Команды слоя — ВСЁ, что зарегистрировано за загрузку, какой бы точкой ни пришло
    # (CR-B01). Точки канонизатора по ключу сортировки идут раньше точек инструментов:
    # модуль, импортирующий модуль команд, общий помощник в пакете или ``@register`` в
    # самом модуле канонизатора зарегистрировали бы команду ДО «своей» точки, и разница
    # реестра у точки инструментов была бы пуста — команда шла бы мимо всех проверок
    # ниже и по происхождению числилась бы СКЕЛЕТОМ. Слой в установке один (проверено
    # выше), поэтому происхождение у всех них одно.
    new = sorted(frozenset(COMMAND_REGISTRY) - before)
    commands = {name: COMMAND_REGISTRY[name] for name in new}

    namespace = _namespace(origin, [*LAYER_ORIGIN, *new, *CANONICALIZERS, *targets], skeleton)

    skeleton_capabilities = _skeleton_capabilities(skeleton)
    for name, command in commands.items():
        capability = command.Meta.capability
        if not _own_capability(capability, namespace, skeleton_capabilities):
            raise LayerContractError(
                _borrowed_capability(
                    origin, name, capability, namespace, capability in skeleton_capabilities
                )
            )

    for name, command in commands.items():
        for attribute in ("action_label", "feed_label"):
            label = getattr(command.Meta, attribute, None)
            if not isinstance(label, str) or not label.strip():
                raise LayerContractError(_unlabelled(origin, name, attribute))

    # Подпись — единственное имя инструмента на экране (P12-19): две команды слоя с одной
    # подписью дали бы на экране политики две неразличимые строки порогов (WR-F02). Регистр
    # и пробелы различием не считаются. Подписи СКЕЛЕТА живут только в `copy.ts` фронтенда
    # (узел S1: второй их дом запрещён), поэтому совпадение с ними загрузчику не видно — его
    # различает экран.
    for attribute in ("action_label", "feed_label"):
        named: dict[str, str] = {}
        for name in sorted({*LAYER_ORIGIN, *new}):
            declared = COMMAND_REGISTRY.get(name)
            label = None if declared is None else getattr(declared.Meta, attribute, None)
            if not isinstance(label, str):
                continue
            key = " ".join(label.split()).casefold()
            if key in named:
                raise LayerContractError(_same_label(origin, named[key], name, attribute, label))
            named[key] = name

    agent = {
        name: command
        for name, command in commands.items()
        if AGENT_SURFACE in command.Meta.surfaces
    }
    unrecoverable = _unrecoverable() if agent else frozenset()
    for name, command in agent.items():
        if command.Meta.reversibility is Reversibility.IRREVERSIBLE:
            raise LayerContractError(_irreversible(origin, name))
        if name in unrecoverable:
            raise LayerContractError(_uncompensated(origin, name))

    for name, command in agent.items():
        _check_schema(origin, name, command)

    tools = sorted(
        {
            *agent,
            *(
                name
                for name in LAYER_ORIGIN
                if name in COMMAND_REGISTRY
                and AGENT_SURFACE in COMMAND_REGISTRY[name].Meta.surfaces
            ),
        }
    )
    if len(tools) > LAYER_TOOL_LIMIT:
        raise LayerContractError(_over_limit(origin, tools))

    for name, target in sorted(targets.items()):
        if not callable(target):
            raise LayerContractError(_not_callable(origin, name, target))

    trees = list(_layer_trees(pending, origin))
    offence = next(_forbidden_imports(trees), None)
    if offence is not None:
        raise LayerContractError(_forbidden_import(origin, *offence))

    unlisted = next(_unlisted_imports(trees), None)
    if unlisted is not None:
        raise LayerContractError(_unlisted_import(origin, *unlisted))

    for point in pending:
        _POINTS[_key(point)] = _origin(point)
    for name in new:
        LAYER_ORIGIN[name] = origin
    for name, target in targets.items():
        CANONICALIZERS[name] = cast(IdentityCanonicalizer, target)


def _import(point: EntryPoint, origin: tuple[str, str]) -> Any:
    """``ep.load()``; любой отказ импорта — отказ старта с названной точкой.

    Занятое имя падает уже в ``register`` («Имя команды … уже занято»): исключение
    оборачивается, а не глотается — причина остаётся в цепочке трейсбэка.
    """
    try:
        return point.load()
    except LayerContractError:
        raise
    except Exception as failure:
        raise LayerContractError(_not_loaded(origin, point, failure)) from failure


def _namespace(
    origin: tuple[str, str], names: Iterable[str], skeleton: frozenset[str]
) -> str | None:
    """Одно пространство имён слоя, не занятое командами скелета."""
    declared = sorted(set(names))
    for name in declared:
        prefix, dot, rest = name.partition(".")
        if not (prefix and dot and rest):
            raise LayerContractError(_no_namespace(origin, name))
    prefixes = sorted({name.partition(".")[0] for name in declared})
    if len(prefixes) > 1:
        raise LayerContractError(_two_namespaces(origin, declared, prefixes))
    if not prefixes:
        return None
    namespace = prefixes[0]
    if namespace in {name.partition(".")[0] for name in skeleton}:
        raise LayerContractError(_skeleton_namespace(origin, declared[0], namespace))
    return namespace


def _skeleton_capabilities(skeleton: Iterable[str]) -> frozenset[str]:
    """Права скелета: права всех ролей по умолчанию и права команд скелета."""
    roles = {str(capability) for role in DEFAULT_ROLES.values() for capability in role.capabilities}
    commands = {
        COMMAND_REGISTRY[name].Meta.capability for name in skeleton if name in COMMAND_REGISTRY
    }
    return frozenset(roles | commands)


def _own_capability(
    capability: str, namespace: str | None, skeleton_capabilities: frozenset[str]
) -> bool:
    return (
        namespace is not None
        and is_capability(capability)
        and capability.partition(":")[0] == namespace
        and capability not in skeleton_capabilities
    )


def _unrecoverable() -> frozenset[str]:
    """Правило «нечем откатить» — у политики агента, а не здесь (один дом правила)."""
    from corecrm.app.commands.agent_policy_set import unrecoverable_commands

    return unrecoverable_commands()


def _check_schema(origin: tuple[str, str], name: str, command: Any) -> None:
    from corecrm.app.tool_registry import PCRE_SHORTCUTS, tool_schema_of

    try:
        schema = tool_schema_of(command)
    except ValueError as flat:
        raise LayerContractError(_not_flat(origin, name, flat)) from flat
    found = [
        f"{path}: {pattern}"
        for path, pattern in _patterns(schema["parameters"])
        if any(shortcut in pattern for shortcut in PCRE_SHORTCUTS)
    ]
    if found:
        raise LayerContractError(_pcre(origin, name, found))


def _patterns(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Значения ключа ``pattern`` схемы с путём до них."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if key == "pattern" and isinstance(value, str):
                yield here, value
            yield from _patterns(value, here)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _patterns(item, f"{path}[{index}]")


def _layer_sources(points: Iterable[EntryPoint]) -> dict[Path, str]:
    """Все ``.py`` слоя: ``dist.files`` каждого дистрибутива плюс модули пакетов точек.

    Первая половина ловит модуль, который точка входа НЕ импортирует (в
    ``sys.modules`` его нет); вторая — точку без дистрибутива и установку, чей
    ``RECORD`` модулей пакета не перечисляет (editable).
    """
    sources: dict[Path, str] = {}
    for point in points:
        dist = point.dist
        if dist is not None:
            for file in dist.files or ():
                if file.suffix == ".py":
                    path = Path(str(dist.locate_file(file))).resolve()
                    sources.setdefault(path, file.as_posix())
        package = _package_of(point)
        for name, module in sorted(sys.modules.items()):
            if name != package and not name.startswith(f"{package}."):
                continue
            file_name = getattr(module, "__file__", None)
            if not file_name or not file_name.endswith(".py"):
                continue
            path = Path(file_name).resolve()
            shown = name.replace(".", "/") + (
                "/__init__.py" if path.name == "__init__.py" else ".py"
            )
            sources.setdefault(path, shown)
    return sources


def _imported_modules(tree: ast.Module) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module
            for alias in node.names:
                yield node.lineno, f"{node.module}.{alias.name}"


def _forbidden_of(module: str) -> str | None:
    for forbidden in LAYER_FORBIDDEN_IMPORTS:
        if module == forbidden or module.startswith(f"{forbidden}."):
            return forbidden
    return None


def _layer_trees(
    points: Iterable[EntryPoint], origin: tuple[str, str]
) -> Iterator[tuple[str, ast.Module]]:
    """(показанный путь, синтаксис) каждого ``.py`` слоя — в порядке файлов.

    Один разбор на оба прохода импортов: запрещённые и имена скелета смотрят одни и те
    же файлы, иначе второй проход мог бы увидеть другой слой, чем первый.

    **Исходник читается так, как его читает Python** (``IN-B02``, план ``12.1-24``):
    кодировка — из объявления PEP 263 в первых двух строках либо UTF-8
    (``tokenize.detect_encoding``). Модуль в cp1251 с ``# -*- coding: cp1251 -*-``
    импортируется — значит, и разбирается. Байты, которых его кодировка не читает, —
    отказ строкой, называющей файл, а не трейсбэк декодера.

    :raises LayerContractError: исходник не читается в своей кодировке.
    """
    for path, shown in sorted(_layer_sources(points).items(), key=lambda item: item[1]):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            continue  # строка RECORD без файла: импортировать его нельзя и так
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
            text = data.decode(encoding)
        except (SyntaxError, UnicodeDecodeError) as failure:
            raise LayerContractError(_unreadable_source(origin, shown)) from failure
        try:
            tree = ast.parse(text, filename=shown)
        except SyntaxError:
            continue  # такой модуль не импортируется и так — исполнить его нечем
        yield shown, tree


def _forbidden_imports(trees: Iterable[tuple[str, ast.Module]]) -> Iterator[tuple[str, int, str]]:
    """(файл, строка, запрещённое) по всем модулям слоя — в порядке файлов и строк."""
    for shown, tree in trees:
        for line, module in sorted(_imported_modules(tree)):
            forbidden = _forbidden_of(module)
            if forbidden is not None:
                yield shown, line, forbidden
                break


def _of_skeleton(module: str) -> bool:
    return module == _SKELETON or module.startswith(f"{_SKELETON}.")


def _api_home(name: str) -> str | None:
    """Модуль списка, под которым имя ``name`` разрешено, — для подсказки «откуда брать»."""
    return next((module for module, names in sorted(LAYER_API.items()) if name in names), None)


def _skeleton_names(tree: ast.Module) -> Iterator[tuple[int, str, str | None]]:
    """(строка, что импортировано, дом имени в списке) каждого импорта скелета вне списка."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _of_skeleton(alias.name):
                    yield node.lineno, f"модуль {echoed(alias.name)} целиком", None
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if not _of_skeleton(node.module):
                continue
            listed = LAYER_API.get(node.module, ())
            for alias in node.names:
                if alias.name == "*":
                    yield node.lineno, f"все имена {echoed(node.module)} (*)", None
                elif alias.name not in listed:
                    shown = echoed(f"{node.module}.{alias.name}")
                    yield node.lineno, shown, _api_home(alias.name)


def _unlisted_imports(
    trees: Iterable[tuple[str, ast.Module]],
) -> Iterator[tuple[str, int, str, str | None]]:
    """(файл, строка, что, дом) импортов скелета вне :data:`LAYER_API` — по файлам и строкам."""
    for shown, tree in trees:
        for line, what, home in sorted(_skeleton_names(tree), key=lambda found: found[0]):
            yield shown, line, what, home


def _snapshot() -> LayerRegistry:
    origin = dict(sorted(LAYER_ORIGIN.items()))
    labels: dict[str, Mapping[str, str]] = {}
    for name in origin:
        command = COMMAND_REGISTRY.get(name)
        if command is None:
            continue
        action, feed = command.Meta.action_label, command.Meta.feed_label
        if action is None or feed is None:  # загрузчик не пропускает — ветка недостижима
            continue
        labels[name] = MappingProxyType({"action": action, "feed": feed})
    identities = sorted(set(_POINTS.values()))
    names = sorted([*origin, *CANONICALIZERS])
    return LayerRegistry(
        origin=MappingProxyType(origin),
        canonicalizers=MappingProxyType(dict(sorted(CANONICALIZERS.items()))),
        labels=MappingProxyType(labels),
        identity=LayerIdentity(*identities[0]) if identities else None,
        namespace=names[0].partition(".")[0] if names else None,
    )


# ---------------------------------------------------------------------------
# Строки отказа: что не так — почему — что сделать. Кодируются в cp1251.
# ---------------------------------------------------------------------------


def _two_layers(origins: list[tuple[str, str]], pending: list[EntryPoint]) -> str:
    groups = ", ".join(sorted({point.group for point in pending}))
    named = ", ".join(f"«{_shown(origin)}»" for origin in origins)
    return (
        f"Слой заказчика: точки входа {groups} объявлены несколькими дистрибутивами ({named}) "
        "— в установке ровно один слой заказчика (решение A4): его инструменты и реализации "
        "точек расширения включаются по тенанту, а не выбором между слоями — оставьте один "
        "дистрибутив либо сведите точки в один пакет"
    )


def _broken(pending: list[EntryPoint], failure: Exception) -> str:
    points = ", ".join(f"«{echoed(point.name)}»" for point in pending)
    return (
        f"Слой заказчика: загрузка точек {points} прервалась ({type(failure).__name__}) — "
        f"процесс со слоем, загруженным наполовину, не стартует — {CAUSE_ABOVE}"
    )


def _not_loaded(origin: tuple[str, str], point: EntryPoint, failure: Exception) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: точка входа «{echoed(point.name)}» группы "
        f"{point.group} не загрузилась ({type(failure).__name__}) — модуль слоя упал при "
        "импорте, и процесс со слоем, загруженным наполовину, не стартует — исправьте модуль "
        f"слоя: {CAUSE_ABOVE}"
    )


def _foreign_group(origin: tuple[str, str], point: EntryPoint) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: точка «{echoed(point.name)}» группы "
        f"«{echoed(point.group)}» — такой точки расширения в скелете нет — в этой версии их "
        f"две: {TOOLS_GROUP} и {CANONICALIZE_GROUP}"
    )


def _no_namespace(origin: tuple[str, str], name: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: имя «{echoed(name)}» без пространства имён — "
        "по префиксу до первой точки скелет отличает свои команды от команд слоя — "
        "назовите «<пространство>.<имя>»"
    )


def _two_namespaces(origin: tuple[str, str], names: list[str], prefixes: list[str]) -> str:
    shown = ", ".join(f"«{echoed(prefix)}»" for prefix in prefixes)
    listed = ", ".join(echoed(name) for name in names)
    return (
        f"Слой заказчика «{_shown(origin)}»: имена {listed} лежат в разных пространствах "
        f"({shown}) — у слоя одно пространство имён до первой точки, общее для инструментов "
        "и реализаций точек расширения: по нему скелет отличает свои команды от команд слоя "
        "— переименуйте с одним префиксом"
    )


def _skeleton_namespace(origin: tuple[str, str], name: str, namespace: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: инструмент «{echoed(name)}» лежит в "
        f"пространстве «{echoed(namespace)}», занятом командами скелета — слой не подменяет "
        "и не дополняет команды скелета: журнал и права скелета говорили бы о чужом "
        "действии — выберите своё пространство имён"
    )


def _borrowed_capability(
    origin: tuple[str, str],
    name: str,
    capability: str,
    namespace: str | None,
    skeletal: bool,
) -> str:
    own = f"«{echoed(namespace)}:…»" if namespace else "своего пространства"
    what = (
        f"право «{echoed(capability)}» совпадает с правом скелета"
        if skeletal
        else f"право «{echoed(capability)}» не из пространства слоя {own}"
    )
    return (
        f"Слой заказчика «{_shown(origin)}»: инструмент «{echoed(name)}» требует права, "
        f"которое ему не принадлежит: {what} — право инструмента слоя только своё: иначе "
        "включение слоя тенанту отперло бы агенту команды скелета, чей замок — это право "
        f"— объявите право {own} с действием, которого у скелета нет"
    )


def _unlabelled(origin: tuple[str, str], name: str, attribute: str) -> str:
    what, example = (
        ("подпись действия", "глагол, как «Проверить лимит клиента»")
        if attribute == "action_label"
        else ("подпись строки ленты", "существительное со строчной, как «проверка лимита»")
    )
    return (
        f"Слой заказчика «{_shown(origin)}»: инструмент «{echoed(name)}» не объявил {what} "
        f"(Meta.{attribute}) — без подписи человек увидел бы машинное имя или пустую строку, "
        f"поэтому команда слоя без подписи не регистрируется (UI-SPEC P12-19) — объявите {example}"
    )


def _same_label(
    origin: tuple[str, str], first: str, second: str, attribute: str, label: str
) -> str:
    what = "подпись действия" if attribute == "action_label" else "подпись строки ленты"
    return (
        f"Слой заказчика «{_shown(origin)}»: инструменты «{echoed(first)}» и "
        f"«{echoed(second)}» объявили одну {what} (Meta.{attribute}) «{echoed(label)}» — "
        "подпись единственное имя инструмента на экране: две одинаковые строки порогов "
        "на экране политики агента администратор не различил бы, и «Делает сам» достался "
        "бы не тому инструменту — дайте каждому инструменту свою подпись"
    )


def _irreversible(origin: tuple[str, str], name: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: инструмент агента «{echoed(name)}» объявлен "
        "необратимым (irreversible) — агенту отдаётся только откатываемое действие (решение "
        "владельца): шина его агенту не даст, а политика default_mode=auto не прошла бы "
        "проверку ни у одного тенанта — объявите reversible или compensatable с компенсацией "
        "(@compensates)"
    )


def _uncompensated(origin: tuple[str, str], name: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: инструмент агента «{echoed(name)}» объявлен "
        "compensatable, а компенсации нет (@compensates) — его нечем откатить, то есть он "
        "необратим фактически (правило unrecoverable_commands) — зарегистрируйте компенсацию "
        "рядом с командой или объявите reversible"
    )


def _not_flat(origin: tuple[str, str], name: str, flat: ValueError) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: схема инструмента «{echoed(name)}» не плоская: "
        f"{echoed(str(flat))} — союз в схеме роняет весь блок инструментов у каждого тенанта, "
        "включившего слой — разделите варианты на отдельные команды"
    )


def _pcre(origin: tuple[str, str], name: str, found: list[str]) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: схема инструмента «{echoed(name)}» несёт "
        f"PCRE-шорткат в pattern ({echoed('; '.join(found))}) — трансляция JSON Schema в "
        "GBNF выбрасывает его молча — пишите классы символов явно: [0-9] вместо \\d"
    )


def _over_limit(origin: tuple[str, str], tools: list[str]) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: {len(tools)} инструментов агента "
        f"({', '.join(echoed(name) for name in tools)}) при пределе {LAYER_TOOL_LIMIT} — "
        "блок инструментов стоит 159 токенов на команду, запас n_ctx около 26 команд, и "
        f"14 из них заняты скелетом (B4) — оставьте агенту не больше {LAYER_TOOL_LIMIT}, "
        "остальные объявите только для api"
    )


def _not_callable(origin: tuple[str, str], name: str, target: object) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: реализация «{echoed(name)}» точки "
        f"identity.canonicalize не вызываемая ({type(target).__name__}) — скелет зовёт её "
        "как функцию (kind, value) -> str (порт IdentityCanonicalizer) — укажите в точке "
        "входа «модуль:функция»"
    )


def _unreadable_source(origin: tuple[str, str], shown: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: модуль {echoed(shown)} не читается в своей "
        "кодировке — Python читает исходник в UTF-8 либо в кодировке, объявленной в первых "
        "двух строках файла («# -*- coding: cp1251 -*-», PEP 263): сохраните модуль в UTF-8 "
        "или объявите его кодировку"
    )


def _forbidden_import(origin: tuple[str, str], shown: str, line: int, forbidden: str) -> str:
    return (
        f"Слой заказчика «{_shown(origin)}»: модуль {echoed(shown)}:{line} импортирует "
        f"{forbidden} — у слоя нет своего соединения с базой, адаптеров и загрузчика сида "
        "скелета: запись мимо шины обходит аудит и откат (B4) — пишите командой шины через "
        "ctx.uow"
    )


def _unlisted_import(
    origin: tuple[str, str], shown: str, line: int, what: str, home: str | None
) -> str:
    name = what.rpartition(".")[2]
    hint = f"; {name} импортируйте из {home}" if home is not None else ""
    return (
        f"Слой заказчика «{_shown(origin)}»: модуль {echoed(shown)}:{line} импортирует "
        f"{what} — этого нет в Python-API слоя (corecrm.app.layer.LAYER_API, раздел layer_api "
        "файла corecrm/public_surface.json): имя вне списка скелет меняет без смены серии, и "
        "слой сломался бы на обновлении, которое его пин принимает молча — импортируйте "
        f"только имена из списка{hint}"
    )
