"""Генератор золотого файла публичной поверхности скелета: ``corecrm/public_surface.json``.

Критерий 4 фазы 12 (решение A3): изменение публичной поверхности видно диффом этого файла,
а не обнаруживается у заказчика. Слой заказчика пиннит СЕРИЮ скелета (``corecrm==0.N.*``), и
серия — обещание «поверхность та же». Файл едет в колесе: заказчик видит контракт своей
версии.

**Что входит в поверхность** — то, против чего собирается и работает слой заказчика:

* команды СКЕЛЕТА — поверхности, обратимость, право, режим ключа идемпотентности,
  ``agent_required`` и ``agent_omitted``, вид субъекта (он же ``subject_kind`` в событии
  команды) и хэш ФОРМЫ схемы аргументов;
* события в NATS — формат субъекта, ключи события команды, именованные события с ключами
  (:data:`corecrm.app.outbox.PUBLIC_EVENTS`);
* точки расширения — ``identity.canonicalize`` (сигнатура порта и умолчание) и инструменты
  агента (предел и запрещённые импорты, которыми загрузчик проверяет слой);
* группы ``entry_points``, по которым скелет находит слой;
* схема файла конфигурации тенанта (``configure_file.CONFIG_SCHEMA`` — один дом);
* **Python-API слоя** (``D-12-29``) — раздел ``layer_api``: модуль → имя → ФОРМА каждого
  имени списка :data:`corecrm.app.layer.LAYER_API` (:func:`shape_of`: сигнатура, поля,
  члены, значение псевдонима; аннотации — текстом исходника, докстрок нет). Сам список —
  тоже поверхность: снятое имя — смена серии;
* **контракт за** ``ctx.uow.execute`` (``D-12-31``, решение владельца 2026-11-09) — раздел
  ``schema``: голова миграций, которые едут в колесе (``head``, тот же читатель, что у
  ``migrate --check``), и объявленное требование к драйверу из метаданных ``corecrm``
  (``driver``): форма курсора (``fetchone()``) принадлежит драйверу, а порт объявляет её
  ``-> Any``. Следствие правила истории: выпуск с новой миграцией — не меньше минора.

**Граница Python-API — типы, которые слой видит только ИМЕНЕМ аннотации** (``Actor``,
``ActionId``, порты в ``CommandContext``, ``Authorize``, ``FeedSpec``). Импорт их не
разрешён, форма не обещана: смену ТИПА такого поля текст аннотации покажет, смену ВНУТРИ
такого типа — нет. Перепись ``test_public_surface.py`` (PS9) требует, чтобы каждое имя
скелета в напечатанных формах стояло либо в списке, либо в этой границе с доводом. Таблицы
и колонки, которые слой читает через ``ctx.uow``, формой не печатаются — их сдвигает голова
схемы целиком.

**Команды слоя заказчика исключаются ПО ПРОИСХОЖДЕНИЮ** (``layer_registry().origin``,
``D-12-16``): сборка заказчика со слоем обязана выдать файл скелета байт-в-байт.
Происхождение берётся через :func:`~corecrm.app.layer.layer_registry` — единственный вход,
который сам загружает слой.

**Хэш формы, а не текста** (:func:`shape_digest`): sha256 канонического JSON
``model_json_schema()`` с рекурсивно снятыми аннотациями ``description``, ``title``,
``examples``. Снятие идёт по СТРУКТУРЕ JSON Schema: имена свойств — часть формы, поэтому
поле команды с именем ``title`` остаётся. Порядок ``required`` — множество, а не форма.
Правка русского описания версии не требует: описания стережёт ``test_openapi_contract``.

**История версий — в самом файле**, потому что механизм обязан работать без git (в архиве и
у заказчика). :func:`record` дописывает ``history[__version__]`` и ОТКАЗЫВАЕТСЯ переписать
записанную версию другим дайджестом; правило истории (:func:`history_problems`) — одно на
генератор и гейт ``tests/boundary/test_public_surface.py``: генератор не пишет файл, который
гейт отверг бы.

**Выпущенное закреплено ВНЕ файла** (:data:`RELEASED`, WR-D05 ревью фазы 12): файл
сверялся только с собой и с живым кодом, и удалённый файл начинал историю заново —
с переписанной выпущенной версией и зелёным гейтом. Теперь :func:`record` и гейт PS12
требуют каждый выпуск из :data:`RELEASED` в истории тем же дайджестом, а версию
истории, уступившую место текущей, — в :data:`RELEASED`.

Запуск: ``cd backend && uv run python scripts/export_public_surface.py``.
"""

from __future__ import annotations

import ast
import dataclasses
import enum
import hashlib
import importlib
import importlib.metadata
import inspect
import json
import re
import sys
import textwrap
import typing
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from pydantic import BaseModel

import corecrm
from corecrm.app.commands import load_all
from corecrm.app.identity_keys import exact
from corecrm.app.layer import (
    CANONICALIZE_GROUP,
    LAYER_API,
    LAYER_FORBIDDEN_IMPORTS,
    LAYER_TOOL_LIMIT,
    TOOLS_GROUP,
    layer_registry,
)
from corecrm.app.outbox import PUBLIC_EVENTS
from corecrm.app.ports import IdentityCanonicalizer
from corecrm.app.tenants.configure_file import CONFIG_SCHEMA

#: Файл живёт В ПАКЕТЕ: колесо везёт его заказчику вместе с кодом, которому он соответствует.
SURFACE_FILE: Final = (
    Path(__file__).resolve().parents[1] / "src" / "corecrm" / "public_surface.json"
)

#: Аннотации JSON Schema — текст для человека, не форма.
ANNOTATIONS: Final = frozenset({"description", "title", "examples"})

#: Ключи, чьё значение — ОТОБРАЖЕНИЕ имя → схема: имена сохраняются, схемы обходятся.
_SCHEMA_MAPS: Final = frozenset(
    {"properties", "$defs", "definitions", "patternProperties", "dependentSchemas"}
)

#: Ключи, чьё значение — список схем.
_SCHEMA_LISTS: Final = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})

#: Ключи, чьё значение — одна схема (у ``items`` старых редакций — список).
_SCHEMA_VALUES: Final = frozenset(
    {
        "items",
        "additionalItems",
        "additionalProperties",
        "contains",
        "else",
        "if",
        "not",
        "propertyNames",
        "then",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)

#: Версия в истории — только выпуск ``major.minor.patch``: серия пина слоя — ``major.minor``.
_RELEASE: Final = re.compile(r"(\d+)\.(\d+)\.(\d+)")

#: Выпуски, ушедшие из репозитория: версия → дайджест поверхности (WR-D05 ревью фазы 12).
#:
#: Второй дом истории, и он ВНЕ золотого файла намеренно. Отказ :func:`record` переписать
#: записанную версию держался на самом файле: удалённый файл (или обрезанная история)
#: начинал историю заново, и гейт PS1–PS4, сверяющий файл только с ним же и с живым
#: кодом, оставался зелёным. Отсюда два колеса одной версии с разной поверхностью, а
#: пин серии слоя (колесо узнаётся по имени, ``D-12-09``) берёт любое.
#:
#: Правило (:func:`released_problems`, одно на генератор и гейт): каждый выпуск отсюда
#: стоит в истории файла ТЕМ ЖЕ дайджестом; версия истории, уступившая место текущей,
#: стоит здесь. Значит выпуск закрепляется вторым изменением рядом с файлом — самое
#: позднее тем коммитом, что поднимает следующую версию, — и выпущенный дайджест не
#: меняется никогда.
RELEASED: Final[Mapping[str, str]] = MappingProxyType(
    {
        "0.2.0": "sha256:7b61fd75ee4e23ccdf8ecc0a28b884b6d385f82ef24fa3e1a6eb030d90174853",
        "0.3.0": "sha256:35c83a273993a11891c0430bb264019c9739137d07ea177919b4121e03cdfea7",
        "0.4.0": "sha256:edcafbe9c66e8045576e7624b2883e6a2850278904fd0d45943b22df2437c2d1",
        "0.5.0": "sha256:5b9403a3e001389e4b5393167a0a79c591657b8d5a945958a3a921aad479d5e4",
    }
)

#: Выпуска нет в истории — файл удалён или история обрезана.
RELEASE_LOST: Final = (
    "выпуск {version} закреплён в RELEASED генератора дайджестом {pinned}, а в истории "
    "файла поверхности его нет — историю выпусков не начинают заново (удалённый файл, "
    "обрезанная история): верните файл из истории git"
)

#: Выпуск в истории — с другим дайджестом.
RELEASE_REWRITTEN: Final = (
    "выпуск {version} закреплён в RELEASED генератора дайджестом {pinned}, а история "
    "файла хранит {recorded} — выпущенную версию не перезаписывают: смена поверхности "
    "приходит новым минором"
)

#: Прежняя версия истории не закреплена — выпуск уступил место новой версии молча.
RELEASE_UNPINNED: Final = (
    "версия {version} в истории уже не текущая, а в RELEASED генератора её нет — "
    "закрепите её дайджестом {recorded} в RELEASED (scripts/export_public_surface.py) "
    "тем же изменением, что поднимает версию"
)

#: Отказ на перезаписи истории — дословно та строка, которую называют план и гейт.
OVERWRITE_REFUSED: Final = (
    "поверхность изменилась — поднимите версию: запись истории {version} хранит {recorded}, "
    "а живая поверхность даёт {digest}; история не переписывается — смена поверхности "
    "приходит новым минором (corecrm.__version__ в backend/src/corecrm/__init__.py, пин "
    "шаблона customer-layer-template — та же серия)"
)

#: Отказ печатать форму имени списка Python-API слоя.
API_REFUSED: Final = (
    "список Python-API слоя (corecrm.app.layer.LAYER_API) называет {name}, а {what} — "
    "имя из списка печатается формой всегда, пустой формы в поверхности нет: поправьте "
    "список или научите генератор этому виду; удаление имени из списка — смена "
    "поверхности, новый минор"
)

#: Дистрибутив скелета: требования к зависимостям читаются из ЕГО метаданных — дома колеса.
DISTRIBUTION: Final = "corecrm"

#: Драйвер базы за портом ``UnitOfWork.execute`` (``-> Any``): форма курсора — его.
DRIVER: Final = "psycopg"


class SurfaceRefused(Exception):
    """Генератор отказался писать файл: строки отказа — для оператора, по-русски."""

    def __init__(self, lines: list[str]) -> None:
        super().__init__("\n".join(lines))
        self.lines = lines


def schema_shape(schema: Any) -> Any:
    """Форма JSON Schema: без аннотаций, ``required`` — по имени; имена свойств сохраняются."""
    if isinstance(schema, list):
        return [schema_shape(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    shaped: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ANNOTATIONS:
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            shaped[key] = {name: schema_shape(sub) for name, sub in value.items()}
        elif key in _SCHEMA_LISTS or key in _SCHEMA_VALUES:
            shaped[key] = schema_shape(value)
        elif key == "required" and isinstance(value, list):
            shaped[key] = sorted(value)
        else:
            shaped[key] = value
    return shaped


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def shape_digest(schema: Mapping[str, Any]) -> str:
    """sha256 формы схемы — то, что меняется, только когда меняется контракт аргументов."""
    return hashlib.sha256(_canonical(schema_shape(dict(schema)))).hexdigest()


def surface_digest(surface: Mapping[str, Any]) -> str:
    """Дайджест поверхности целиком — значение записи истории."""
    return "sha256:" + hashlib.sha256(_canonical(surface)).hexdigest()


def _command_entry(command: Any) -> dict[str, Any]:
    meta = command.Meta
    return {
        # План 12.2-07: зеркало `agent_required` — поля, которых у агента нет. Пишется у
        # КАЖДОЙ команды (пустым списком у всех, кроме `task.move_stage`): форма записи
        # одна, и дифф PS1 называет путь `commands.*.agent_omitted` до подъёма 12.2-16.
        "agent_omitted": sorted(meta.agent_omitted),
        "agent_required": sorted(meta.agent_required),
        "capability": meta.capability,
        "idempotency": meta.idempotency,
        "reversibility": meta.reversibility.value,
        "schema_sha256": shape_digest(command.model_json_schema()),
        "subject_kind": meta.subject.kind,
        "surfaces": sorted(meta.surfaces),
    }


def _signature(call: Any) -> str:
    """Сигнатура порта без ``self``: ``(kind: str, value: str) -> str``."""
    hints = typing.get_type_hints(call)
    names = [name for name in inspect.signature(call).parameters if name != "self"]
    arguments = ", ".join(f"{name}: {hints[name].__name__}" for name in names)
    return f"({arguments}) -> {hints['return'].__name__}"


# ---------------------------------------------------------------------------
# Форма имени Python-API слоя (D-12-29)
# ---------------------------------------------------------------------------


#: Метка адреса объекта в ``repr`` по умолчанию: ``<модуль.Класс object at 0x…>``.
_ADDRESS_MARK: Final = " at 0x"


def _stable_repr(value: Any) -> str:
    """``repr`` значения, не зависящий от процесса (``IN-D02``, план ``12.1-24``).

    Множество (``set``/``frozenset``) печатается элементами ПО ПОРЯДКУ их текста: порядок
    ``repr`` множества зависит от ``PYTHONHASHSEED``, и дайджест поверхности мигал бы
    между прогонами. Кортеж, список и словарь проходятся вглубь (множество внутри них —
    тот же случай); прочее — обычный ``repr``. Пустое множество — ``frozenset()``, как и
    прежде: текст сегодняшней поверхности не сдвигается.

    :raises SurfaceRefused: ``repr`` несёт адрес объекта (`` at 0x``) — у объекта нет своего
        ``__repr__``, и его текст другой в каждом процессе.
    """
    kind = type(value)
    if kind in (set, frozenset) and value:
        items = ", ".join(sorted(_stable_repr(item) for item in value))
        text = "{" + items + "}" if kind is set else f"frozenset({{{items}}})"
    elif kind is tuple:
        items = ", ".join(_stable_repr(item) for item in value)
        text = f"({items},)" if len(value) == 1 else f"({items})"
    elif kind is list:
        text = "[" + ", ".join(_stable_repr(item) for item in value) + "]"
    elif kind is dict:
        pairs = (f"{_stable_repr(key)}: {_stable_repr(item)}" for key, item in value.items())
        text = "{" + ", ".join(pairs) + "}"
    else:
        text = repr(value)
    if _ADDRESS_MARK in text:
        raise SurfaceRefused(
            [
                f"значение {text} печатается адресом объекта: у {kind.__module__}."
                f"{kind.__qualname__} нет своего __repr__, и дайджест поверхности был бы "
                "другим в каждом процессе — дайте классу __repr__ или уберите значение "
                "из поверхности"
            ]
        )
    return text


class _Text:
    """Аннотация текстом исходника: ``repr`` равен тексту, и ``str(Signature)`` печатает его
    без кавычек, которыми он обставил бы строку."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


def _as_text(annotation: Any) -> Any:
    return _Text(annotation) if isinstance(annotation, str) else annotation


def _annotation_text(annotation: Any) -> str:
    """Строковая аннотация — как написана; нестроковая — ``inspect.formatannotation``."""
    if isinstance(annotation, str):
        return annotation
    return inspect.formatannotation(annotation)


def _qualified(value: Any) -> str:
    """``модуль.имя`` класса либо имя вызываемого (``dict``) — для баз и фабрик умолчаний."""
    if isinstance(value, type):
        return f"{value.__module__}.{value.__qualname__}"
    qualname = getattr(value, "__qualname__", None)
    return str(qualname) if qualname is not None else _stable_repr(value)


def _definition(function: Callable[..., Any]) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    node = tree.body[0]
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        raise SurfaceRefused([f"исходник {_qualified(function)} — не объявление функции"])
    return node


def _callable_signature(function: Callable[..., Any], *, method: bool = False) -> str:
    """``async `` у корутины, параметры типа текстом исходника, затем ``str(Signature)``.

    Аннотации — текстом исходника без кавычек; маркеры ``/`` и ``*`` — как у
    ``str(Signature)``, умолчания — :func:`_stable_repr` (``IN-D02``). У метода ``self``
    снимается.
    """
    signature = inspect.signature(function)
    parameters = list(signature.parameters.values())
    if method and parameters and parameters[0].name == "self":
        parameters = parameters[1:]
    shown = signature.replace(
        parameters=[
            parameter.replace(
                annotation=_as_text(parameter.annotation),
                default=(
                    parameter.default
                    if parameter.default is inspect.Parameter.empty
                    else _Text(_stable_repr(parameter.default))
                ),
            )
            for parameter in parameters
        ],
        return_annotation=_as_text(signature.return_annotation),
    )
    type_params = _definition(function).type_params
    generic = f"[{', '.join(ast.unparse(param) for param in type_params)}]" if type_params else ""
    prefix = "async " if inspect.iscoroutinefunction(function) else ""
    return f"{prefix}{generic}{shown}"


def _alias_shape(alias: typing.TypeAliasType) -> dict[str, Any]:
    """Значение псевдонима — ``ast.unparse`` правой части оператора ``type`` в исходнике.

    ``__value__`` не вычисляется: имена под ``TYPE_CHECKING`` его роняют.
    """
    module = sys.modules.get(alias.__module__)
    if module is None:
        raise SurfaceRefused([f"модуль псевдонима {alias.__name__} не загружен"])
    for node in ast.parse(inspect.getsource(module)).body:
        if isinstance(node, ast.TypeAlias) and node.name.id == alias.__name__:
            shape: dict[str, Any] = {"kind": "type_alias", "value": ast.unparse(node.value)}
            if node.type_params:
                shape["type_params"] = [ast.unparse(param) for param in node.type_params]
            return shape
    raise SurfaceRefused([f"оператора type {alias.__name__} в исходнике модуля нет"])


def _attributes(cls: type) -> list[dict[str, Any]]:
    """Свои аннотации класса в порядке объявления; умолчание — только присвоенное в классе."""
    attributes: list[dict[str, Any]] = []
    for name, annotation in inspect.get_annotations(cls).items():
        entry: dict[str, Any] = {"annotation": _annotation_text(annotation), "name": name}
        if name in cls.__dict__:
            entry["default"] = _stable_repr(cls.__dict__[name])
        attributes.append(entry)
    return attributes


def _dataclass_shape(cls: type) -> dict[str, Any]:
    """Поля СПИСКОМ в порядке объявления: ``Subject("client", "client_id")`` строится позиционно."""
    fields: list[dict[str, Any]] = []
    for field in dataclasses.fields(cls):
        entry: dict[str, Any] = {
            "annotation": _annotation_text(field.type),
            "kw_only": field.kw_only is True,
            "name": field.name,
        }
        if field.default is not dataclasses.MISSING:
            entry["default"] = _stable_repr(field.default)
        elif field.default_factory is not dataclasses.MISSING:
            entry["default_factory"] = _qualified(field.default_factory)
        fields.append(entry)
    params = getattr(cls, "__dataclass_params__", None)
    return {"fields": fields, "frozen": bool(getattr(params, "frozen", False)), "kind": "dataclass"}


def _pydantic_shape(cls: type[BaseModel]) -> dict[str, Any]:
    """Конфигурация, поля (обязательность и умолчание — из ``model_fields``) и свои ``ClassVar``."""
    own = inspect.get_annotations(cls)
    declared: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        declared.update(inspect.get_annotations(base))
    fields: list[dict[str, Any]] = []
    for name, info in cls.model_fields.items():
        entry: dict[str, Any] = {
            "annotation": _annotation_text(declared.get(name, info.annotation)),
            "name": name,
            "required": info.is_required(),
        }
        if not info.is_required():
            if info.default_factory is not None:
                entry["default_factory"] = _qualified(info.default_factory)
            else:
                entry["default"] = _stable_repr(info.default)
        fields.append(entry)
    return {
        "class_vars": {
            name: _annotation_text(annotation)
            for name, annotation in own.items()
            if name not in cls.model_fields
        },
        "config": {key: _stable_repr(value) for key, value in sorted(cls.model_config.items())},
        "fields": fields,
        "kind": "pydantic",
    }


def _protocol_shape(cls: type) -> dict[str, Any]:
    """Методы протокола — функции ``cls.__dict__``: публичные плюс ``__call__``."""
    methods = {
        name: _callable_signature(value, method=True)
        for name, value in sorted(cls.__dict__.items())
        if inspect.isfunction(value) and (not name.startswith("_") or name == "__call__")
    }
    shape: dict[str, Any] = {"kind": "protocol", "methods": methods}
    attributes = _attributes(cls)
    if attributes:
        shape["attributes"] = attributes
    return shape


def _init_signature(cls: type) -> str | None:
    """Конструктор класса — первое определение ``__init__`` по MRO (своё или унаследованное).

    Встроенный конструктор (``Exception``, ``object``) формы не имеет: его держит Python.
    """
    for klass in cls.__mro__:
        init = klass.__dict__.get("__init__")
        if init is None:
            continue
        if klass.__module__ == "builtins" or not inspect.isfunction(init):
            return None
        return _callable_signature(init, method=True)
    return None


def _public_methods(cls: type) -> dict[str, str]:
    """Свои публичные методы класса; ``staticmethod``/``classmethod`` — с пометкой вида."""
    methods: dict[str, str] = {}
    for name, value in sorted(cls.__dict__.items()):
        if name.startswith("_"):
            continue
        if isinstance(value, staticmethod):
            methods[name] = f"@staticmethod {_callable_signature(value.__func__)}"
        elif isinstance(value, classmethod):
            methods[name] = f"@classmethod {_callable_signature(getattr(cls, name))}"
        elif inspect.isfunction(value):
            methods[name] = _callable_signature(value, method=True)
    return methods


def _constructed(cls: type, shape: dict[str, Any]) -> dict[str, Any]:
    """Форма исключения или простого класса — с тем, чем слой его СТРОИТ и зовёт.

    WR-D06 ревью фазы 12: прежняя форма исключения печатала только базы, и
    ``CommandRejected(message, *, code)`` на месте ``CommandRejected(...)`` уезжал патчем —
    слой, который делает ``raise CommandRejected("…")``, ломался ``TypeError``, а дайджест
    не менялся. Теперь: конструктор (своё или унаследованное ``__init__`` не из
    ``builtins``), свои публичные методы и — у исключения — свои аннотации. Ключи
    появляются только непустыми: форма класса без них прежняя.
    """
    init = _init_signature(cls)
    if init is not None:
        shape["init"] = init
    methods = _public_methods(cls)
    if methods:
        shape["methods"] = methods
    if shape["kind"] == "exception":
        attributes = _attributes(cls)
        if attributes:
            shape["attributes"] = attributes
    return shape


def shape_of(obj: Any) -> dict[str, Any]:
    """Форма имени Python-API слоя — то, что ломает слой, если сменится под той же серией.

    Вид определяется в таком порядке: псевдоним ``type`` → функция → исключение →
    перечисление → pydantic → dataclass → протокол → прочий класс. Докстрок в форме нет:
    правка прозы версии не требует. Неизвестный вид — :class:`SurfaceRefused`. У
    исключения и прочего класса в форме ещё конструктор и публичные методы
    (:func:`_constructed`, WR-D06).
    """
    if isinstance(obj, typing.TypeAliasType):
        return _alias_shape(obj)
    if inspect.isfunction(obj):
        return {"kind": "function", "signature": _callable_signature(obj)}
    if inspect.isclass(obj):
        if issubclass(obj, BaseException):
            bases = [_qualified(base) for base in obj.__bases__]
            return _constructed(obj, {"bases": bases, "kind": "exception"})
        if issubclass(obj, enum.Enum):
            return {
                "base": _qualified(obj.__bases__[0]),
                "kind": "enum",
                "members": {
                    name: member.value
                    if isinstance(member.value, str | int)
                    else _stable_repr(member.value)
                    for name, member in obj.__members__.items()
                },
            }
        if issubclass(obj, BaseModel):
            return _pydantic_shape(obj)
        if dataclasses.is_dataclass(obj):
            return _dataclass_shape(obj)
        if typing.is_protocol(obj):
            return _protocol_shape(obj)
        return _constructed(obj, {"attributes": _attributes(obj), "kind": "class"})
    raise SurfaceRefused([f"вид объекта {type(obj).__name__} генератор печатать не умеет"])


def layer_api_surface(api: Mapping[str, Iterable[str]]) -> dict[str, dict[str, Any]]:
    """Раздел ``layer_api``: модуль → имя → форма. Чистая: список подаётся параметром.

    Модули списка импортируются ЗДЕСЬ, а не при импорте генератора: ``build_surface`` зовёт
    эту функцию после ``layer_registry()`` — первого касания реестров (форма ``12-14``).
    Отсутствующий модуль или имя, неизвестный вид — :class:`SurfaceRefused`.
    """
    surface: dict[str, dict[str, Any]] = {}
    for module_name, names in sorted(api.items()):
        listed = sorted(names)
        try:
            module = importlib.import_module(module_name)
        except ImportError as missing:
            what = f"модуль не импортируется ({type(missing).__name__})"
            raise SurfaceRefused(
                [API_REFUSED.format(name=f"{module_name}.{name}", what=what) for name in listed]
            ) from missing
        forms: dict[str, Any] = {}
        for name in listed:
            where = f"{module_name}.{name}"
            if not hasattr(module, name):
                raise SurfaceRefused(
                    [API_REFUSED.format(name=where, what="такого имени в модуле нет")]
                )
            try:
                forms[name] = shape_of(getattr(module, name))
            except SurfaceRefused as unknown:
                raise SurfaceRefused(
                    [API_REFUSED.format(name=where, what=line) for line in unknown.lines]
                ) from unknown
        surface[module_name] = forms
    return surface


# ---------------------------------------------------------------------------
# Контракт за ctx.uow: голова схемы и требование к драйверу (D-12-31)
# ---------------------------------------------------------------------------


def _requirement_name(requirement: str) -> str:
    return re.split(r"[\s\[<>=!~;(]", requirement, maxsplit=1)[0]


def driver_requirement() -> str:
    """Строка требования ``psycopg`` из метаданных ``corecrm`` — дома колеса, а не дерева."""
    try:
        requirements = importlib.metadata.requires(DISTRIBUTION) or []
    except importlib.metadata.PackageNotFoundError as missing:
        raise SurfaceRefused(
            [
                f"метаданных {DISTRIBUTION} нет: генератор запускается в окружении, где "
                "corecrm установлен (cd backend && uv run …)"
            ]
        ) from missing
    declared = [line for line in requirements if _requirement_name(line) == DRIVER]
    if len(declared) != 1:
        raise SurfaceRefused(
            [
                f"в метаданных {DISTRIBUTION} строк требования {DRIVER}: {len(declared)} "
                f"({declared}) — драйвер базы объявляется ровно одной строкой"
            ]
        )
    return declared[0]


def schema_head() -> str:
    """Голова миграций колеса — ТЕМ ЖЕ читателем, что у ``corecrm migrate --check``.

    Импорт внутри функции: ``corecrm.cli`` тянет модули команд, а ``build_surface`` зовёт
    эту функцию после первого касания реестров.
    """
    from corecrm.cli import schema_head as delivered_head

    return delivered_head()


def build_surface() -> dict[str, Any]:
    """Поверхность скелета СЕЙЧАС. Чистая функция: гейт зовёт её же — правило живёт один раз.

    Читатель реестра слоя — ПЕРВОЕ касание реестров: ``load_all()`` перед ним скрыл бы
    чтение мимо входа в свежем процессе (форма ``12-14``).
    """
    layer = layer_registry().origin
    layer_api = layer_api_surface(LAYER_API)
    commands = {
        name: _command_entry(command)
        for name, command in sorted(load_all().items())
        if name not in layer
    }
    named: Mapping[str, tuple[str, ...]] = PUBLIC_EVENTS["named"]
    return {
        "commands": commands,
        "entry_point_groups": sorted((TOOLS_GROUP, CANONICALIZE_GROUP)),
        "events": {
            "named": {name: sorted(keys) for name, keys in sorted(named.items())},
            "per_command_payload": sorted(PUBLIC_EVENTS["per_command_payload"]),
            "subject": PUBLIC_EVENTS["subject"],
        },
        "extension_points": {
            "identity.canonicalize": {
                "default": exact.__name__,
                "entry_point_group": CANONICALIZE_GROUP,
                "signature": _signature(IdentityCanonicalizer.__call__),
            },
            "tools": {
                "entry_point_group": TOOLS_GROUP,
                "forbidden_imports": sorted(LAYER_FORBIDDEN_IMPORTS),
                "limit": LAYER_TOOL_LIMIT,
            },
        },
        "layer_api": layer_api,
        "schema": {"driver": driver_requirement(), "head": schema_head()},
        "tenant_config": dict(CONFIG_SCHEMA),
    }


def _release(version: str) -> tuple[int, int, int] | None:
    match = _RELEASE.fullmatch(version)
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def history_problems(history: Mapping[str, str], current: str) -> list[str]:
    """Что не так с историей версий. Пусто — история законна.

    Правило одно на генератор и гейт (PS4): версии — выпуски ``major.minor.patch``; текущая
    записана и новее всех прочих (версия скелета только растёт); внутри серии
    ``major.minor`` дайджест ОДИН — патч поверхность не меняет, смена поверхности приходит
    новым минором. Минор без смены поверхности законен.
    """
    problems: list[str] = []
    parsed: dict[str, tuple[int, int, int]] = {}
    for version in sorted(history):
        release = _release(version)
        if release is None:
            problems.append(
                f"версия {version!r} в истории — не major.minor.patch: серия пина слоя "
                "заказчика считается по major.minor выпуска"
            )
        else:
            parsed[version] = release
    if current not in history:
        problems.append(f"текущей версии {current} в истории нет — перегенерируйте файл")
    elif current in parsed:
        newer = sorted(
            (
                version
                for version in parsed
                if version != current and parsed[version] >= parsed[current]
            ),
            key=parsed.__getitem__,
        )
        if newer:
            problems.append(
                f"версия {current} не новее записанных в истории ({', '.join(newer)}) — версия "
                "скелета только растёт"
            )
    series: dict[tuple[int, int], list[str]] = {}
    for version, release in parsed.items():
        series.setdefault(release[:2], []).append(version)
    for (major, minor), versions in sorted(series.items()):
        if len({history[version] for version in versions}) > 1:
            ordered = ", ".join(sorted(versions, key=parsed.__getitem__))
            problems.append(
                f"поверхность сменилась внутри серии {major}.{minor} ({ordered}) — патч "
                f"поверхность не меняет: смена приходит новым минором, {major}.{minor + 1}.0"
            )
    return problems


def released_problems(
    history: Mapping[str, str], current: str, released: Mapping[str, str] = RELEASED
) -> list[str]:
    """Что история нарушает в выпущенном. Пусто — каждый выпуск на месте и закреплён.

    Правило одно на генератор и гейт (PS12): выпуск из ``released`` стоит в истории тем же
    дайджестом; версия истории, кроме текущей, стоит в ``released`` тем же дайджестом.
    """
    problems: list[str] = []
    for version, pinned in sorted(released.items()):
        recorded = history.get(version)
        if recorded is None:
            problems.append(RELEASE_LOST.format(version=version, pinned=pinned))
        elif recorded != pinned:
            problems.append(
                RELEASE_REWRITTEN.format(version=version, pinned=pinned, recorded=recorded)
            )
    for version, recorded in sorted(history.items()):
        if version != current and version not in released:
            problems.append(RELEASE_UNPINNED.format(version=version, recorded=recorded))
    return problems


def record(
    existing: Mapping[str, Any] | None,
    surface: dict[str, Any],
    version: str,
    *,
    released: Mapping[str, str] = RELEASED,
) -> dict[str, Any]:
    """Содержимое файла после записи ``surface`` под ``version`` — или :class:`SurfaceRefused`.

    Запись истории ДОПИСЫВАЕТСЯ, только если ключа нет; повтор с той же поверхностью —
    тот же файл. Другой дайджест под записанной версией — отказ: история не переписывается.
    Выпущенное (:data:`RELEASED`) сверяется тоже: файла нет или история обрезана — отказ,
    а не новая история (WR-D05). ``released`` подают канарейки — синтетическая история.
    """
    digest = surface_digest(surface)
    history = dict(existing["history"]) if existing is not None else {}
    recorded = history.get(version)
    if recorded is not None and recorded != digest:
        raise SurfaceRefused(
            [OVERWRITE_REFUSED.format(version=version, recorded=recorded, digest=digest)]
        )
    history[version] = digest
    problems = history_problems(history, version) + released_problems(history, version, released)
    if problems:
        raise SurfaceRefused(problems)
    return {"corecrm_version": version, "history": history, "surface": surface}


def serialize(payload: Mapping[str, Any]) -> str:
    """Форма файла: ключи по порядку (как ``openapi.json``), отступ 2, русский читаем глазами."""
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    existing = json.loads(SURFACE_FILE.read_text("utf-8")) if SURFACE_FILE.is_file() else None
    # Версия читается АТРИБУТОМ дома во время вызова (план 12-04), а не именем,
    # связанным при импорте.
    try:
        payload = record(existing, build_surface(), corecrm.__version__)
    except SurfaceRefused as refused:
        for line in refused.lines:
            print(f"export_public_surface: {line}", file=sys.stderr)
        return 1
    # newline="\n" — байт-в-байт одинаковый артефакт на любой ОС (довод export_tool_schemas).
    SURFACE_FILE.write_text(serialize(payload), encoding="utf-8", newline="\n")
    surface = payload["surface"]
    print(
        f"wrote {len(surface['commands'])} commands, "
        f"{1 + len(surface['events']['named'])} event forms, "
        f"{sum(len(forms) for forms in surface['layer_api'].values())} layer API names, "
        f"schema head {surface['schema']['head']}, "
        f"history {sorted(payload['history'])} -> {SURFACE_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
