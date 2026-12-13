"""``custom_field.create`` — завести кастомное поле метаданными (PLAT-01, D-10).

**Заводит администратор в интерфейсе, а не разработчик правкой кода.** Ровно это
и означает D-10; поэтому путь один и тот же, что у любой другой записи — шина
команд. Второго пути («миграция с новой колонкой») не существует: значения живут
в ``jsonb``, а определение — строка ``app.custom_field_def``.

**``surfaces`` — только ``api``.** Агент не заводит себе инструменты. Право
менять форму документа для всего тенанта — это право администратора контура, а
не автономного актора; в фазе 5 это же ограничение не даст промпт-инжекшну
«заведи поле и запиши туда» стать путём обхода валидации.

**``compensatable``, а не ``reversible``.** Обратный дифф для INSERT — это
DELETE, а ``delete`` на ``app.custom_field_def`` прикладной роли **не выдан**
(ревизия 0006): удалённое определение осиротило бы before-образы, в которых
лежат значения этого поля, а откат бессрочен (D-15). Объявить команду
``reversible`` значило бы нарисовать кнопку «Откатить», падающую в рантайме.
Компенсация продуктовая и существует — ``custom_field.archive``.

**Строки ленты у этой команды нет, и это не пропуск.** Лента в фазе 1 — лента
**карточки клиента**, а определение поля не принадлежит ни одному клиенту: шина
пишет ``history_event`` только при ``subject.kind == "client"``. След действия
при этом есть и он полный — ``app.action_log`` плюс before/after-образ в
``audit.change_log`` (триггер ``zz_audit`` стоит с ревизии 0006).
"""

from __future__ import annotations

import json
from typing import Any, Final, Literal, LiteralString
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from corecrm.app.bus import CommandContext, CommandRejected, constraint_name_of, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.custom_fields import KEY_PATTERN, agent_writable_default, valid_key

__all__ = [
    "BAD_KEY",
    "ENUM_NEEDS_VALUES",
    "KEY_TAKEN",
    "CreateCustomField",
    "create_custom_field",
]

#: Отказ на ключ неверной формы. Называет требование, а не «неверный формат»:
#: сообщение, из которого непонятно, что исправить, чинят подбором.
BAD_KEY: Final = (
    "Системный ключ — латиница со строчной буквы, дальше буквы, цифры и "
    "подчёркивание, не длиннее 63 символов"
)

#: Список значений без значений — это не список, а поле, которое невозможно
#: заполнить: закрытый `enum` из нуля вариантов отвергает любой ввод.
ENUM_NEEDS_VALUES: Final = "У списка значений должен быть хотя бы один вариант"

#: Дубликат ключа в пределах тенанта и сущности. Не оракул: и ключи, и их
#: список спрашивающий видит на этом же экране.
KEY_TAKEN: Final = "Поле с таким системным ключом уже есть"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.custom_field_def"
    " (id, tenant_id, entity, key, label, field_type, required, options,"
    "  default_value, position, agent_writable)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)"
)


@register
class CreateCustomField(Command):
    """Завести кастомное поле карточки."""

    #: Идентификатор приходит снаружи — как у ``client.create`` (план 01-08).
    #: Без него субъект действия был бы неизвестен до вставки, а идемпотентность
    #: перестала бы быть сквозной: повтор доставки создал бы второе определение.
    field_id: UUID

    entity: Literal["client", "contact"] = "client"
    key: str = Field(description=f"Системный ключ, латиница: {KEY_PATTERN}")
    label: str = Field(description="Название поля по-русски — его видит человек")
    field_type: Literal["string", "number", "date", "enum", "reference"]
    required: bool = False

    #: ``enum`` → ``{"values": [...]}``; ``reference`` → ``{"target_entity": ...}``;
    #: ``string`` → ``{"max_length": N}``. Плоский словарь намеренно: вложенная
    #: схема опций дала бы конструкцию, которой ещё нет ни одного потребителя.
    options: dict[str, Any] = Field(
        default_factory=dict, description="Настройки типа: values, target_entity, max_length"
    )

    default_value: str | float | None = None
    position: int = 0

    #: ``None`` означает «умолчание типа»: у ``reference`` оно ``false``
    #: (см. :func:`corecrm.app.custom_fields.agent_writable_default`).
    agent_writable: bool | None = None

    class Meta(CommandMeta):
        name = "custom_field.create"
        surfaces = frozenset({"api"})
        capability = "custom_field:create"
        # Право сводится к capability целиком: определение поля — метаданные
        # тенанта, у них нет ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("custom_field", "field_id")
        idempotency = "optional"

    @field_validator("key")
    @classmethod
    def _key_is_latin_and_short(cls, value: str) -> str:
        """Кириллический ключ отвергается, кириллическое НАЗВАНИЕ — нет.

        Ключ уезжает в jsonb-путь и в имя свойства JSON Schema, а имя свойства
        читает модель в фазе 5. Название при этом обязано быть русским — его
        видит человек, и англицизмы в интерфейсе запрещены § Copywriting.
        """
        if not valid_key(value):
            raise ValueError(BAD_KEY)
        return value

    @field_validator("label")
    @classmethod
    def _label_is_not_blank(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text:
            raise ValueError("Название обязательно")
        return text

    @model_validator(mode="after")
    def _options_match_the_type(self) -> CreateCustomField:
        """Опции обязаны соответствовать типу — иначе схема будет пустой.

        Проверка стоит здесь, а не в ``CHECK``-ограничении: `enum` без значений
        собирается в валидную JSON Schema ``{"enum": []}``, которая молча
        отвергает любое значение. То есть поле выглядит заведённым и не
        работает — тихая заглушка, запрещённая каноном ``10 §1``.
        """
        if self.field_type == "enum":
            values = self.options.get("values")
            if not isinstance(values, list) or not values:
                raise ValueError(ENUM_NEEDS_VALUES)
            if len({str(value) for value in values}) != len(values):
                raise ValueError("Значения списка не должны повторяться")
        if self.field_type == "reference":
            target = self.options.get("target_entity", "client")
            if target not in ("client", "contact"):
                raise ValueError("Целевая сущность ссылки — клиент или контактное лицо")
        return self


@handles(CreateCustomField)
async def create_custom_field(command: CreateCustomField, ctx: CommandContext) -> FeedFacts:
    """Вставить определение. Тенант берётся из актора, а не из аргументов."""
    writable = (
        agent_writable_default(command.field_type)
        if command.agent_writable is None
        else command.agent_writable
    )

    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (
                str(command.field_id),
                str(ctx.actor.tenant),
                command.entity,
                command.key,
                command.label,
                command.field_type,
                command.required,
                json.dumps(command.options, ensure_ascii=False),
                json.dumps(command.default_value, ensure_ascii=False),
                command.position,
                writable,
            ),
        )
    except Exception as conflict:
        if constraint_name_of(conflict) == "custom_field_def_key_uq":
            raise CommandRejected(KEY_TAKEN) from conflict
        raise

    return FeedFacts(
        title=f"Заведено поле «{command.label}»",
        body=command.key,
        payload={"key": command.key, "field_type": command.field_type},
    )
