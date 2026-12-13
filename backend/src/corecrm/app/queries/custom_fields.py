"""Определения кастомных полей — единственное место, где они читаются.

Модуль отделён от :mod:`corecrm.app.custom_fields` намеренно: там живёт чистая
арифметика (метаданные → JSON Schema), которую можно проверить списком
словарей, здесь — единственный запрос к ``app.custom_field_def``. Слить их
означало бы, что каждый тест формы схемы платит контейнером с PostgreSQL.

**Кэша нет, и это решение.** План предполагал кэш по ``(tenant, max(updated_at))``
с инвалидацией при заведении поля. Кэш введён не был: требование PLAT-01/D-10
звучит как «завёл → сразу появилось», а кэш — это ровно тот механизм, который
это требование нарушает, если инвалидация где-нибудь не сработает. Запрос идёт
по индексу ``custom_field_def_order_idx``, определений у тенанта десятки, и
«сразу появилось» становится свойством конструкции, а не свойством правильно
написанной инвалидации. Когда полей станет тысяча — вернуться к кэшу, имея этот
абзац как объяснение, почему его не было.

Фильтрации по тенанту в запросе нет — её делает RLS. Дублировать предикат
означало бы завести второе место, где изоляция может разойтись с первым.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.custom_fields import CustomFieldDef
from corecrm.app.ports import UnitOfWork

__all__ = ["field_definitions"]

#: `ORDER BY (position, key)` совпадает с сортировкой в
#: :func:`corecrm.app.custom_fields.extensions_schema` и с составом индекса.
#: Совпадение не избыточно: индекс делает порядок дешёвым, сортировка в коде
#: делает его гарантированным даже при чтении из другого места.
_DEFS_SQL: Final[LiteralString] = """
select id, entity, key, label, field_type, required, options, default_value,
       position, agent_writable, archived_at
  from app.custom_field_def
 where entity = %s
 order by position, key
"""

#: Архивированные не отдаются: они ушли и с карточки, и из схемы. Значения по
#: ним остаются в `client.extensions` и в before-образах — там их и читает откат.
_ALIVE_SQL: Final[LiteralString] = _DEFS_SQL.replace(
    "where entity = %s", "where entity = %s and archived_at is null"
)


async def field_definitions(
    uow: UnitOfWork, entity: str, *, include_archived: bool = False
) -> list[CustomFieldDef]:
    """Определения полей сущности в порядке ``(position, key)``.

    ``include_archived`` нужен ровно одному потребителю — команде архивации,
    которой надо отличить «поля нет» от «поле уже архивировано»: два разных
    ответа на два разных состояния честнее одного «нет такого поля».
    """
    cursor = await uow.execute(_ALIVE_SQL if not include_archived else _DEFS_SQL, (entity,))
    rows = await cursor.fetchall()
    return [
        CustomFieldDef(
            id=row[0],
            entity=str(row[1]),
            key=str(row[2]),
            label=str(row[3]),
            field_type=str(row[4]),
            required=bool(row[5]),
            options=dict(row[6] or {}),
            default_value=row[7],
            position=int(row[8]),
            agent_writable=bool(row[9]),
            archived_at=row[10],
        )
        for row in rows
    ]
