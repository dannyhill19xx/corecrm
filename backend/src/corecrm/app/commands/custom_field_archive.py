"""``custom_field.archive`` — убрать поле с поверхностей, сохранив его значения.

**Удаления нет, и это решение, а не недоделка** (``T-01-13-07``; открытые
вопросы ``01-UI-SPEC § 1`` и ``§ 3``, ``01-RESEARCH § 2`` и ``§ 4`` — все четыре
закрываются здесь одним решением). Откат бессрочен (D-15), а before-образ правки
карточки хранит значения кастомных полей по их ключам. Удалив определение, мы
оставили бы в бессрочном журнале значения, которые нечем ни назвать, ни
показать, ни провалидировать при откате — то есть сломали бы AUDIT-01 ради формы
одной кнопки. Право ``delete`` на ``app.custom_field_def`` прикладной роли не
выдано вовсе (ревизия 0006), поэтому свойство держится конструкцией, а не
дисциплиной: физически удалить определение некому.

**``reversible``.** Архивация — обычный ``UPDATE`` одной колонки, и обратный
дифф из ``audit.change_log`` возвращает ``archived_at = NULL``, то есть поле
восстанавливается вместе со всеми своими значениями. Ровно это обещает текст
диалога § Copywriting Contract: «Значения у {N} клиентов сохранятся и вернутся,
если поле восстановить».

**Повторная архивация отвергается, а не молчит.** «Уже архивировано» и
«архивировано только что» — разные события, и второе не должно порождать пустое
действие в бессрочном журнале.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)

__all__ = ["ALREADY_ARCHIVED", "FIELD_NOT_FOUND", "ArchiveCustomField", "archive_custom_field"]

#: Отказ на несуществующее определение. Наружу выходит «Такой записи нет»
#: (D-18, правило 4) — граница API подставляет общий текст.
FIELD_NOT_FOUND: Final = "такого поля нет"

ALREADY_ARCHIVED: Final = "Поле уже архивировано"

_SELECT_SQL: Final[LiteralString] = (
    "select label, archived_at from app.custom_field_def where id = %s"
)

#: ``updated_at`` двигается вместе с ``archived_at``: колонка существует ровно
#: затем, чтобы «когда в последний раз меняли форму карточки» имело ответ.
_ARCHIVE_SQL: Final[LiteralString] = (
    "update app.custom_field_def set archived_at = now(), updated_at = now() where id = %s"
)


@register
class ArchiveCustomField(Command):
    """Архивировать кастомное поле."""

    field_id: UUID

    class Meta(CommandMeta):
        name = "custom_field.archive"
        surfaces = frozenset({"api"})
        capability = "custom_field:archive"
        # Право сводится к capability целиком: определение поля — метаданные
        # тенанта, у них нет ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("custom_field", "field_id")
        idempotency = "optional"


@handles(ArchiveCustomField)
async def archive_custom_field(command: ArchiveCustomField, ctx: CommandContext) -> FeedFacts:
    """Проставить ``archived_at``. Строка остаётся — вместе со своей историей."""
    cursor = await ctx.uow.execute(_SELECT_SQL, (str(command.field_id),))
    row = await cursor.fetchone()
    if row is None:
        # Чужой тенант и несуществующий идентификатор неразличимы: RLS
        # отфильтровывает строку до того, как её увидит `where`.
        raise SubjectNotFound(FIELD_NOT_FOUND)
    if row[1] is not None:
        raise CommandRejected(ALREADY_ARCHIVED)

    await ctx.uow.execute(_ARCHIVE_SQL, (str(command.field_id),))

    return FeedFacts(
        title=f"Поле «{row[0]}» архивировано",
        payload={"field_id": str(command.field_id)},
    )
