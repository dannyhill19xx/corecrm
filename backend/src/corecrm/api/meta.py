"""Метаданные карточки: определения кастомных полей и контракт инструментов.

``GET /api/meta/fields?entity=client`` — то, из чего карточка строит свою правую
полку. Без него подписью кастомного поля служит системный ключ (так и было до
этого плана), то есть человек видит ``contract_type`` вместо «Тип договора».

``GET /api/meta/tools`` — сгенерированный контракт инструментов агента. **В фазе
1 у него нет продуктового потребителя, и это объявлено, а не спрятано**: агент
приезжает в фазе 5. Поверхность существует затем, чтобы PLAT-01 был проверяем
сейчас (D-11) и чтобы фаза 5 начиналась с прогона ``llama-gbnf-validator`` по
готовому документу, а не с выяснения, совместима ли форма команды с constrained
decoding.

**Почему это не «тихая заглушка».** Заглушка — путь, который выглядит рабочим и
не работает. Здесь работает всё: определения читаются из БД под RLS, схема
порождается тем же генератором, которым пользуется валидация записи, ответ
настоящий. Отсутствует ровно один потребитель, и его отсутствие названо здесь,
в SUMMARY плана и в докстроке :mod:`corecrm.app.tool_registry`.

**Права.** ``/api/meta/fields`` требует ``client:read`` — это описание формы
карточки, и его видит любой, кто видит карточку. ``/api/meta/tools`` требует
``custom_field:create``: контракт инструментов перечисляет ВСЕ команды агента с
их параметрами, то есть является описанием модели записи контура целиком.
Менеджеру он не нужен и знать его состав ему незачем.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.custom_fields import extensions_schema
from corecrm.app.queries.custom_fields import field_definitions
from corecrm.app.tool_registry import all_tool_schemas
from corecrm.domain.access import Capability, capability

__all__ = ["CustomFieldView", "FieldDefinitions", "ToolContract", "router"]

router = APIRouter(tags=["meta"])

#: Форму карточки видит тот, кто видит карточку.
READ_FIELDS: Final[Capability] = capability("client:read")

#: Контракт инструментов — описание модели записи контура целиком.
READ_TOOLS: Final[Capability] = capability("custom_field:create")

#: Отказ не называет недостающее право (та же причина, что в остальных роутерах).
FORBIDDEN_DETAIL: Final = "Недостаточно прав"


class CustomFieldView(BaseModel):
    """Определение поля так, как его видит браузер.

    Модель отдельная от :class:`corecrm.app.custom_fields.CustomFieldDef`
    намеренно: колонка, добавленная во внутреннюю форму, не должна появляться в
    публичном контракте сама собой. Здесь нет ``tenant_id`` — он не является ни
    сведением для браузера, ни параметром чего-либо.
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    entity: str
    key: str
    label: str
    field_type: Literal["string", "number", "date", "enum", "reference"]
    required: bool
    options: dict[str, Any]
    default_value: Any = None
    position: int

    #: Пишет ли это поле агент. Браузеру нужно, чтобы § Экран 6 мог показать
    #: администратору последствие выбора типа, а не спрятать его до фазы 5.
    agent_writable: bool


class FieldDefinitions(BaseModel):
    """Определения полей сущности в порядке ``(position, key)``.

    Счётчика нет — ни здесь, ни где-либо ещё (D-18, правило 1): длина списка и
    так равна числу видимых элементов, а отдельное поле «всего» рано или поздно
    начинает считать невидимое.
    """

    model_config = ConfigDict(frozen=True)

    fields: list[CustomFieldView]

    #: Готовая JSON Schema объекта ``extensions`` — та же, что валидирует запись.
    #: Отдаётся вместе с определениями, чтобы браузер не собирал её второй раз
    #: своей копией правил.
    json_schema: dict[str, Any]


class ToolContract(BaseModel):
    """Сгенерированный контракт инструментов агента (PLAT-01, D-11)."""

    model_config = ConfigDict(frozen=True)

    tools: list[dict[str, Any]]


def _require(profile: Session, needed: Capability, command: str) -> None:
    try:
        require_capability(profile.actor, needed, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/meta/fields", response_model=FieldDefinitions)
async def fields(
    profile: Session,
    entity: Annotated[Literal["client", "contact"], Query()] = "client",
) -> FieldDefinitions:
    """Определения кастомных полей сущности.

    Архивированные не отдаются: они ушли и с карточки, и из схемы. Их значения
    при этом остаются в ``extensions`` и в before-образах — там их и читает
    откат (D-15).
    """
    _require(profile, READ_FIELDS, "meta.fields")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        defs = await field_definitions(connection, entity)

    return FieldDefinitions(
        fields=[
            CustomFieldView(
                id=field.id,
                entity=field.entity,
                key=field.key,
                label=field.label,
                field_type=field.field_type,  # type: ignore[arg-type]
                required=field.required,
                options=dict(field.options),
                default_value=field.default_value,
                position=field.position,
                agent_writable=field.agent_writable,
            )
            for field in defs
        ],
        json_schema=extensions_schema(defs, for_agent=False),
    )


@router.get("/api/meta/tools", response_model=ToolContract)
async def tools(profile: Session) -> ToolContract:
    """Контракт инструментов агента, порождённый из реестра команд.

    Потребитель приезжает в фазе 5. Поверхность существует сейчас потому, что
    иначе PLAT-01 остаётся непроверяемым до фазы 6 и всплывает там как
    переделка (D-11).
    """
    _require(profile, READ_TOOLS, "meta.tools")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return ToolContract(tools=await all_tool_schemas(connection))
