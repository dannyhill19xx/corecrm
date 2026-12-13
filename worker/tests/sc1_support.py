"""Помощники гейта SC1: КТО обслуживает запрос и ЧТО он вернул (тестовое дерево).

Модуль существует ради одного: «зелёный SC1» обязан значить то, что написано в
критерии фазы — «валидный вызов инструмента по JSON-схеме, на русском запросе и
**на целевом кванте Q4_K_M**». До него обе половины держались словом:
``Q4_K_M`` жил в докстроке харнесса и в тексте skip-причины (полоса, направленная
``CORECRM_SC1_LLM_URL`` на чужие веса, зеленела бы молча), а «валидность по
схеме» была сверкой множеств ключей — без типов, форматов и длин.

**Где проходит граница.** Здесь проверяется ФОРМА аргументов: тип, длина, формат,
закрытость объекта, состав обязательных полей. СМЫСЛ (существует ли клиент с этим
``client_id``, имеет ли право автор действия) держит pydantic-модель команды —
второй рубеж, который вызывается на стороне backend'а. Воркер физически не может
его позвать: у него своя виртуальная среда, ``corecrm`` не объявлен его
зависимостью, и эта граница названа явно в ``backend/scripts/export_tool_schemas.py``
(схемы едут к воркеру ДАННЫМИ, не кодом). Поэтому проверка идёт по ПОЛНОЙ
JSON-схеме той же команды, а согласие этой проверки с настоящей pydantic-моделью
утверждается отдельным гейтом на стороне backend'а.

**Почему без ``jsonschema``.** Пакета в воркере нет, и тянуть зависимость ради
замкнутого множества из девяти ключевых слов живой фикстуры — плохой обмен, когда
согласие с настоящим рубежом всё равно приходится утверждать гейтом, а не верой в
чужую реализацию. Цена решения названа вслух и закрыта конструкцией: множество
:data:`KNOWN_KEYWORDS` ЗАМКНУТО, и схема, отрастившая незнакомое слово, даёт
:class:`UnknownSchemaKeyword` — ГРОМКИЙ отказ по образцу ``_value_for`` из плана
04-05 («упавшая генерация для новой команды — красный узел с именем, а расширение
— осознанная правка, не молчание»). Молчаливый пропуск ослабил бы проверку РОВНО
там, где выросла схема.

**Только stdlib и никаких импортов из дерева** — ни пакета воркера, ни соседних
модулей тестового дерева: модуль обязан грузиться ``importlib``-ом по пути из
ЧУЖОГО венва, именно так гейт согласия на стороне backend'а его и позовёт (та же
техника, что в ``backend/tests/boundary/test_tool_schema_fixture.py`` для
генератора схем). Свойство не декларируется, а проверяется — узел
``test_the_module_is_autonomous_and_loads_by_path`` разбирает исходник этого
файла и грузит его по пути.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

#: Целевые веса фазы — ОДНО объявление модели и кванта на весь харнесс SC1.
#: Имя файла несёт и архитектуру, и квант: «тот же вес другим квантом» — это уже
#: другой прогон, и критерий фазы называет именно ``Q4_K_M``.
MODEL_FILE: Final = "GigaChat3.1-10B-A1.8B-q4_K_M.gguf"

#: Ключевые слова, которые проверка УМЕЕТ держать. Множество замкнуто: всё, чего
#: здесь нет, — :class:`UnknownSchemaKeyword`. Девять первых встречаются в живой
#: фикстуре agent-команд; ``enum``/``pattern``/``default`` приезжают кастомными
#: полями тенанта (``custom_fields.JSON_SCHEMA_BY_TYPE``) и потому знакомы заранее.
#:
#: ``title``/``description``/``default`` — аннотации: они ничего не запрещают и
#: проверкой не используются, но знакомы, иначе каждое описание поля было бы
#: отказом.
KNOWN_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        # структура
        "type",
        "properties",
        "required",
        "additionalProperties",
        # ограничения
        "format",
        "maxLength",
        "minLength",
        "enum",
        "pattern",
        # аннотации
        "title",
        "description",
        "default",
    }
)


class UnknownSchemaKeyword(RuntimeError):
    """Схема выросла, а проверка — нет. Громко, потому что тихо — опаснее.

    Незнакомое ключевое слово означает ровно одно: гейт SC1 больше не проверяет
    всё, что объявляет контракт. Пропустить его молча — значит оставить зелёный
    гейт, который слабее собственного текста. Лечится осознанным расширением
    :data:`KNOWN_KEYWORDS` вместе с кодом, который новое слово исполняет.
    """


#: Соответствие ``type`` схемы питоновским типам. ``integer``/``number`` стоят
#: отдельно от ``boolean`` намеренно: ``bool`` — подкласс ``int``, и наивная
#: ``isinstance(value, int)`` пропустила бы ``true`` в числовое поле.
_PYTHON_TYPES: Final[dict[str, tuple[type, ...]]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (Mapping,),
    "array": (list,),
}


def model_identity(props: Mapping[str, Any]) -> str | None:
    """Первое строковое значение ответа ``/props``, содержащее :data:`MODEL_FILE`.

    Ключ ответа НЕ угадывается: в разных ревизиях llama-server путь модели лежит
    то в ``model_path``, то в ``model``, то в ``default_generation_settings.model``.
    Совпадение ищется по ЗНАЧЕНИЮ на любой глубине — узел SC1 не сломается от
    переименования ключа и не позеленеет от того, что ключ переименовали.

    ``None`` означает «сервер обслуживает НЕ наши веса (или не сказал, какие)» —
    для узла это падение, а не пропуск: адрес сервера приходит из окружения, и
    доверять ему на слово значит потерять вторую половину критерия фазы.
    """
    return _first_string_with(props, MODEL_FILE.lower())


def _first_string_with(node: Any, needle: str) -> str | None:
    if isinstance(node, str):
        return node if needle in node.lower() else None
    if isinstance(node, Mapping):
        for value in node.values():
            found = _first_string_with(value, needle)
            if found is not None:
                return found
        return None
    if isinstance(node, (list, tuple)):
        for item in node:
            found = _first_string_with(item, needle)
            if found is not None:
                return found
    return None


def schema_keywords(node: Mapping[str, Any]) -> set[str]:
    """Все ключевые слова схемы на любой глубине — обходчик замкнутости.

    Тот же обходчик зовут и гейт покрытия («ключевые слова живой фикстуры ⊆
    :data:`KNOWN_KEYWORDS`»), и :func:`schema_violations` перед проверкой: гейт,
    который ходил бы своей копией обхода, доказывал бы работоспособность копии.

    Ключи ``properties`` — ИМЕНА ПОЛЕЙ, а не ключевые слова, поэтому обход
    спускается в значения ``properties``, но не считает её ключи. В ``enum``,
    ``required`` и ``default`` лежат ДАННЫЕ — туда обход не спускается вовсе.
    """
    seen: set[str] = set()
    seen.update(node.keys())
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for value in properties.values():
            if isinstance(value, Mapping):
                seen |= schema_keywords(value)
    extra = node.get("additionalProperties")
    if isinstance(extra, Mapping):
        seen |= schema_keywords(extra)
    return seen


def schema_violations(arguments: Mapping[str, Any], parameters: Mapping[str, Any]) -> list[str]:
    """Список нарушений формы аргументов по ПОЛНОЙ схеме команды; пусто = валидно.

    Покрыто: недостающие ``required``; лишние ключи при ``additionalProperties:
    false``; ``type`` (с отдельным разбором ``bool``); ``enum``; ``minLength`` /
    ``maxLength`` строк; ``format: uuid``; ``pattern``; вложенные объекты — той же
    рекурсией и по тем же правилам.

    Длина проверяется ЗДЕСЬ и больше нигде: план 04-05 намеренно снял непосильные
    ``maxLength`` из грамматики (``email.send.body`` 100000, ``client.add_note.body``
    10000), передав их «второму рубежу» pydantic, а в фазе 4 этот рубеж не
    вызывается ни разу.

    :raises UnknownSchemaKeyword: схема содержит слово вне :data:`KNOWN_KEYWORDS`.
    """
    unknown = schema_keywords(parameters) - KNOWN_KEYWORDS
    if unknown:
        raise UnknownSchemaKeyword(
            f"схема содержит ключевые слова, которых проверка не знает: "
            f"{sorted(unknown)}. Молча пропустить их значило бы оставить гейт SC1 "
            f"слабее собственного текста — расширить KNOWN_KEYWORDS вместе с кодом, "
            f"который эти слова исполняет"
        )
    return _object_violations(arguments, parameters, prefix="")


def _object_violations(
    arguments: Mapping[str, Any], schema: Mapping[str, Any], *, prefix: str
) -> list[str]:
    violations: list[str] = []
    properties = schema.get("properties")
    known: Mapping[str, Any] = properties if isinstance(properties, Mapping) else {}
    declared = schema.get("required")
    required = declared if isinstance(declared, Sequence) and not isinstance(declared, str) else []
    for name in required:
        if name not in arguments:
            violations.append(f"{prefix}{name}: обязательное поле отсутствует (required)")

    extra_schema = schema.get("additionalProperties")
    for name, value in arguments.items():
        if name in known:
            violations += _value_violations(value, known[name], path=f"{prefix}{name}")
        elif isinstance(extra_schema, Mapping):
            violations += _value_violations(value, extra_schema, path=f"{prefix}{name}")
        elif extra_schema is False:
            violations.append(
                f"{prefix}{name}: лишнее поле — объект закрыт (additionalProperties: false)"
            )
    return violations


def _value_violations(value: Any, schema: Mapping[str, Any], *, path: str) -> list[str]:
    """Нарушения ОДНОГО значения по схеме его поля.

    Порядок несущий: не сойдясь типом, значение дальше не проверяется — «длина
    None» была бы вторым отказом об одном и том же и утопила бы первый.
    """
    expected = schema.get("type")
    names = expected if isinstance(expected, list) else [expected]
    if expected is not None and not any(_matches_type(value, name) for name in names):
        return [f"{path}: ожидался тип {expected!r}, пришло {type(value).__name__} ({value!r:.80})"]

    violations: list[str] = []
    choices = schema.get("enum")
    if isinstance(choices, list) and value not in choices:
        violations.append(f"{path}: значение {value!r} вне enum {choices!r}")

    if isinstance(value, str):
        minimum = schema.get("minLength")
        if isinstance(minimum, int) and len(value) < minimum:
            violations.append(f"{path}: длина {len(value)} меньше minLength {minimum}")
        maximum = schema.get("maxLength")
        if isinstance(maximum, int) and len(value) > maximum:
            violations.append(f"{path}: длина {len(value)} больше maxLength {maximum}")
        if schema.get("format") == "uuid":
            try:
                uuid.UUID(value)
            except ValueError:
                violations.append(f"{path}: значение {value!r} не разбирается как uuid (format)")
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            violations.append(f"{path}: значение {value!r} не совпало с pattern {pattern!r}")

    if isinstance(value, Mapping):
        violations += _object_violations(value, schema, prefix=f"{path}.")
    return violations


def _matches_type(value: Any, name: Any) -> bool:
    """``bool`` числом НЕ считается: в Python это подкласс ``int``.

    Наивная ``isinstance(True, int)`` вернула бы истину, и ``true`` проехало бы в
    числовое поле кастомного поля тенанта — молча.
    """
    if not isinstance(name, str) or name not in _PYTHON_TYPES:
        raise UnknownSchemaKeyword(
            f"тип {name!r} вне множества, которое проверка умеет держать: {sorted(_PYTHON_TYPES)}"
        )
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _PYTHON_TYPES[name])
