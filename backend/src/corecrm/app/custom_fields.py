"""Кастомное поле как метаданные: один генератор на всех потребителей.

Потребителей три и они появляются в разное время:

1. **карточка клиента** — подпись, тип виджета и порядок (D-09/D-10, фаза 1);
2. **HTTP-API** — валидация тела команды ``client.update_fields`` (фаза 1);
3. **схема инструментов агента** — свойство ``fields`` в tool-схеме (фаза 5).

Генератор здесь один намеренно. Вторая реализация «специально для агента»
разошлась бы с первой молча, и обнаружилось бы это на первом ходу агента в фазе
5 — то есть через четыре фазы после того, как ошибка была бы сделана.

**Модуль чистый: ни SQL, ни ``UnitOfWork``, ни ``pydantic``-модели ответа.**
Чтение определений живёт в :mod:`corecrm.app.queries.custom_fields`. Разделение
не косметическое: форма схемы — арифметика, и проверять её на живом PostgreSQL
значило бы платить контейнером за то, что проверяется списком словарей.

Три решения, принятых здесь, ломаются далеко отсюда — поэтому каждое закреплено
тестом:

* **PCRE-шорткаты запрещены.** JSON Schema → GBNF в llama.cpp не поддерживает
  ``\\d`` / ``\\w`` / ``\\s`` и **молча пропускает** неподдержанное
  (``CLAUDE.md § What NOT to Use``, llama.cpp issue #22314). Схема с
  ``^\\d{4}-...`` соберётся без единой ошибки, а tool-call сломается в фазе 4 с
  сообщением, не указывающим на причину. Отсюда явные классы символов
  (``[0-9]``) и тест ``test_no_pcre_shortcuts_in_generated_patterns``.

* **Порядок свойств стабилен и задан парой ``(position, key)``.**
  ``CLAUDE.md § 1``: блок tool-схем обязан быть **стабильным префиксом** и не
  переупорядочиваться между шагами, иначе каждый шаг агента снова платит ~49 с
  prefill. Порядок строк, пришедших из базы, таким свойством не обладает —
  ``ORDER BY`` в запросе есть, но полагаться на две гарантии, одна из которых
  «мы не забыли написать сортировку», нельзя. Сортировка выполняется здесь ещё
  раз, и именно она проверяется тестом.

* **Схемы плоские.** Ни ``$ref``, ни ``anyOf``, ни ``oneOf``, ни вложенных
  объектов: каждая такая конструкция — отдельный риск при трансляции в GBNF, а
  выразительности они кастомному полю не добавляют.

**Неверифицируемое до фазы 5** названо прямо, чтобы не выглядеть проверенным:
движка в фазе 1 нет, поэтому «GBNF принимает эту грамматику» здесь **не**
проверено. Проверено то, что проверяемо без движка: набор конструкций закрыт,
шорткатов нет, порядок стабилен. Первый спайк фазы 5 (S1) обязан прогнать
``llama-gbnf-validator`` на выводе :func:`extensions_schema`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, get_args

from corecrm.domain.client import ClientInvariantError

__all__ = [
    "DATE_PATTERN",
    "FIELD_TYPES",
    "JSON_SCHEMA_BY_TYPE",
    "KEY_PATTERN",
    "UNKNOWN_FIELD",
    "UUID_PATTERN",
    "CustomFieldDef",
    "FieldType",
    "agent_writable_default",
    "extensions_schema",
    "validate_extensions",
]

#: Пять типов и ровно пять (D-09). ``Literal``, а не ``StrEnum``: значение
#: приезжает строкой из БД и уезжает строкой в JSON Schema, и промежуточный
#: объект добавил бы два преобразования без единого нового свойства.
type FieldType = Literal["string", "number", "date", "enum", "reference"]

FIELD_TYPES: Final[tuple[str, ...]] = get_args(FieldType.__value__)

#: Системный ключ. Тот же текст стоит ``CHECK``-ограничением в ревизии 0006:
#: приложение обязано отказать раньше и понятнее, база — отказать вообще всегда.
KEY_PATTERN: Final = "^[a-z][a-z0-9_]{0,62}$"

#: Дата. **Явные классы символов, не ``\\d``** — см. докстроку модуля.
DATE_PATTERN: Final = "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"

#: Идентификатор записи для поля-ссылки. Тоже без шорткатов.
UUID_PATTERN: Final = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

#: Отказ на ключ, которого нет среди определений. Называет ключ, потому что ключ
#: прислал сам вызывающий: это не разглашение, а единственный способ понять, что
#: исправить. Текст совпадает с тем, что объявил план 01-08 для ядра карточки —
#: две формулировки на один отказ читались бы как два разных отказа.
UNKNOWN_FIELD: Final = "Такого поля нет"

_KEY_RE: Final = re.compile(KEY_PATTERN)
_DATE_RE: Final = re.compile(DATE_PATTERN)
_UUID_RE: Final = re.compile(UUID_PATTERN)


def _string_schema(options: Mapping[str, Any]) -> dict[str, Any]:
    limit = options.get("max_length")
    schema: dict[str, Any] = {"type": "string"}
    if isinstance(limit, int) and limit > 0:
        schema["maxLength"] = limit
    return schema


def _number_schema(_: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "number"}


def _date_schema(_: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "string", "pattern": DATE_PATTERN}


def _enum_schema(options: Mapping[str, Any]) -> dict[str, Any]:
    raw = options.get("values")
    values = (
        [str(value) for value in raw]
        if isinstance(raw, Sequence) and not isinstance(raw, str | bytes)
        else []
    )
    # Порядок НЕ сортируется: список значений — решение администратора.
    return {"type": "string", "enum": values}


def _reference_schema(options: Mapping[str, Any]) -> dict[str, Any]:
    target = str(options.get("target_entity") or "client")
    return {
        "type": "string",
        "pattern": UUID_PATTERN,
        "description": f"Идентификатор записи «{target}»",
    }


#: Тип поля → его JSON Schema. Единственная таблица соответствия в проекте:
#: карточка, API и агент читают её, а не свою копию.
JSON_SCHEMA_BY_TYPE: Final[dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]]] = {
    "string": _string_schema,
    "number": _number_schema,
    "date": _date_schema,
    "enum": _enum_schema,
    "reference": _reference_schema,
}


def agent_writable_default(field_type: str) -> bool:
    """Умолчание флага «агент может писать это поле».

    Для ``reference`` — ``False``: ссылка тянет права видимости (D-09/D-17), и
    отдавать модели сырой UUID означает приглашать её галлюцинировать
    идентификаторы, каждый из которых имеет шанс указать на запись, которую
    спрашивающий не видит. Флаг оставлен изменяемым: фаза 5 решит, вводить ли
    двухшаговый «найти → выбрать».
    """
    return field_type != "reference"


@dataclass(frozen=True, slots=True)
class CustomFieldDef:
    """Определение кастомного поля — ровно строка ``app.custom_field_def``.

    ``dataclass``, а не ``pydantic``-модель: это внутренняя форма слоя
    приложения. Наружу (в HTTP) она уезжает отдельной моделью ответа, которую
    объявляет ``api/meta.py``, — чтобы поле, добавленное здесь, не появлялось в
    публичном контракте само собой.
    """

    id: Any
    entity: str
    key: str
    label: str
    field_type: str
    required: bool
    options: Mapping[str, Any]
    default_value: Any
    position: int
    agent_writable: bool
    archived_at: Any

    @property
    def alive(self) -> bool:
        return self.archived_at is None


def _ordered(defs: Iterable[CustomFieldDef]) -> list[CustomFieldDef]:
    """Стабильный порядок: ``(position, key)`` и ничего больше.

    Сортировка выполняется здесь, а не только в ``ORDER BY`` запроса, потому что
    стабильность префикса tool-схем (``CLAUDE.md § 1``) обязана держаться на
    свойстве кода, а не на том, что никто не забыл написать сортировку в новом
    месте чтения.
    """
    return sorted(defs, key=lambda field: (field.position, field.key))


def extensions_schema(defs: Iterable[CustomFieldDef], *, for_agent: bool) -> dict[str, Any]:
    """JSON Schema объекта ``extensions`` по определениям полей.

    ``for_agent=True`` дополнительно убирает поля с ``agent_writable = false``.
    Архивированные не попадают ни в одну из версий: архивация — это уход поля с
    поверхностей записи при сохранении уже записанных значений.

    ``additionalProperties: false`` обязателен на обеих версиях (T-01-13-01):
    без него «схема» перестаёт быть рубежом и становится подсказкой.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []

    for field in _ordered(defs):
        if not field.alive:
            continue
        if for_agent and not field.agent_writable:
            continue
        builder = JSON_SCHEMA_BY_TYPE.get(field.field_type)
        if builder is None:  # pragma: no cover - CHECK в БД не пропустит
            continue
        properties[field.key] = {**builder(field.options), "title": field.label}
        if field.required:
            required.append(field.key)

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    schema["additionalProperties"] = False
    return schema


def _reject(key: str, message: str) -> ClientInvariantError:
    """Отказ по кастомному полю — тем же исключением, что и по ядру карточки.

    Заводить своё означало бы второй маппинг отказов в ``api/commands.py``, а
    два маппинга одного класса ошибок расходятся молча — ровно то, от чего
    защищается правило «единый маппинг отказов» плана 01-15.
    """
    return ClientInvariantError(key, message)


def _check_value(field: CustomFieldDef, value: Any) -> Any:
    """Проверить одно значение по зарегистрированной схеме его поля."""
    if value is None:
        # `null` — это «значения нет», а не «значение неверного типа». Иначе
        # очистить поле было бы нечем.
        return None

    match field.field_type:
        case "string":
            if not isinstance(value, str):
                raise _reject(field.key, "Значение поля должно быть строкой")
            limit = field.options.get("max_length")
            if isinstance(limit, int) and limit > 0 and len(value) > limit:
                raise _reject(field.key, f"Не больше {limit} символов")
            return value

        case "number":
            # `bool` — подкласс `int` в Python: без явной проверки `True`
            # записался бы числом 1 и прочитался бы как сумма.
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise _reject(
                    field.key,
                    "Введите число. Дробная часть — через запятую или точку",
                )
            return value

        case "date":
            if not isinstance(value, str) or not _DATE_RE.match(value):
                raise _reject(field.key, "Дата в формате ДД.ММ.ГГГГ")
            return value

        case "enum":
            values = _enum_schema(field.options)["enum"]
            if not isinstance(value, str) or value not in values:
                raise _reject(field.key, "Выберите значение из списка")
            return value

        case "reference":
            if not isinstance(value, str) or not _UUID_RE.match(value.lower()):
                # Тот же текст, что у пустой выдачи пикера: «такой записи нет» и
                # «идентификатор не той формы» неразличимы снаружи намеренно.
                raise _reject(field.key, "Ничего не найдено")
            return value.lower()

    raise _reject(field.key, UNKNOWN_FIELD)  # pragma: no cover - CHECK в БД


def validate_extensions(
    values: Mapping[str, Any], defs: Iterable[CustomFieldDef]
) -> dict[str, Any]:
    """Проверить значения кастомных полей по их определениям.

    **Неизвестный ключ отвергается, а не игнорируется** (T-01-13-01). Обе
    альтернативы плохи по-разному: молча выброшенный ключ означает, что
    вызывающий считает поле сохранённым, а его нет; молча принятый — что в
    ``jsonb`` попали данные, которые никто не сможет ни показать, ни
    провалидировать, ни найти. Архивированное поле в записи тоже отказывает:
    оно ушло с поверхностей записи, хотя его значения остались.
    """
    alive = {field.key: field for field in defs if field.alive}
    checked: dict[str, Any] = {}

    for key in values:
        field = alive.get(key)
        if field is None:
            raise _reject(key, UNKNOWN_FIELD)
        checked[key] = _check_value(field, values[key])

    return checked


def valid_key(key: str) -> bool:
    """Форма системного ключа. Кириллица отвергается, кириллическое название — нет."""
    return bool(_KEY_RE.match(key))
