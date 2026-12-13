"""``access.revoke`` — отозвать временный доступ немедленно (ACCESS-03).

**Строка не удаляется, а помечается.** ``revoked_at`` входит в предикат
``app.can_see``, поэтому отзыв действует на следующем же запросе; сама строка при
этом остаётся, потому что история выдач — часть истории записи, и «кому и зачем
показывали клиента в марте» обязано быть отвечаемо в сентябре. ``delete`` на
``app.record_grant`` прикладной роли не выдан вовсе (ревизия ``0005``), так что
это не соглашение, а конструкция.

**Отозвать можно только выдачу на видимой записи.** Без этой проверки отзыв
превращается в оракул наоборот: по тому, нашлась ли строка, можно узнать, что на
чужой невидимой записи кто-то имеет доступ. Отказ идёт тем же исключением и тем
же текстом, что для несуществующей выдачи.

**Кто может отзывать.** Право ``access_grant:revoke`` в плане ``01-06``
принадлежало только администратору, и тот же план записал асимметрию в открытые
вопросы с прямой отсылкой сюда. Асимметрия снята: руководитель, который умеет
выдавать доступ, обязан уметь его и отозвать. Иначе ошибочная выдача не
исправляется вовсе — она только истекает, а «подождите три дня» не является
средством защиты. Расширение прав при этом одностороннее: отзыв **сужает**
доступ, и роль, которой доверена выдача, тем более может её отменить.

**``compensatable``, а не ``reversible``.** Обратный дифф для этого UPDATE
технически исполним (``revoked_at`` вернулся бы в ``NULL``), и именно поэтому
generic-откат сюда допускать нельзя: ``action:revert`` есть у **каждой** роли,
включая менеджера, — то есть менеджер откатывал бы отзыв, сделанный
администратором, и восстанавливал доступ, который у него самого нет права
выдавать. Восстановление доступа — это новая выдача с новым «зачем».
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, SubjectNotFound, handles
from corecrm.app.commands.access_grant import SUBJECT_NOT_FOUND
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.ids import ClientId

__all__ = ["RevokeRecordAccess", "revoke_record_access"]

_VISIBLE_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

_REVOKE_SQL: Final[LiteralString] = (
    "update app.record_grant set revoked_at = now()"
    " where id = %s and subject_id = %s and subject_kind = 'client' and revoked_at is null"
)

FEED_TITLE: Final = "Временный доступ отозван"


@register
class RevokeRecordAccess(Command):
    """Отозвать временный доступ к записи."""

    grant_id: uuid.UUID

    #: Запись, к которой выдан доступ. Поле обязательно не для удобства: субъект
    #: действия объявляется полем команды и читается шиной ДО открытия
    #: транзакции — без него отзыв не попал бы в ленту записи, то есть история
    #: выдач была бы видна только в журнале действий.
    subject_id: ClientId

    class Meta(CommandMeta):
        name = "access.revoke"
        surfaces = frozenset({"api"})
        capability = "access_grant:revoke"
        # Право сводится к capability целиком: отозвать выдачу может
        # обладатель `access_grant:revoke`; чужую выдачу он не увидит — её
        # отсекает тенант-политика и видимость субъекта.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("client", "subject_id")
        idempotency = "optional"


@handles(RevokeRecordAccess)
async def revoke_record_access(command: RevokeRecordAccess, ctx: CommandContext) -> FeedFacts:
    """Проставить ``revoked_at``. Уже отозванная и несуществующая — один ответ."""
    visible = await ctx.uow.execute(_VISIBLE_SQL, (str(command.subject_id),))
    if await visible.fetchone() is None:
        raise SubjectNotFound(SUBJECT_NOT_FOUND)

    cursor = await ctx.uow.execute(_REVOKE_SQL, (str(command.grant_id), str(command.subject_id)))
    if cursor.rowcount == 0:
        raise SubjectNotFound(SUBJECT_NOT_FOUND)

    return FeedFacts(title=FEED_TITLE, payload={"grant_id": str(command.grant_id)})
