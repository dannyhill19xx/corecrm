"""``user.set_manager`` — переставить человека в дереве подчинения (D-17).

Единственная колонка, которую меняет команда, — ``app.app_user.manager_id``. За
всё остальное отвечает триггер ``zz_user_subtree_rebuild`` ревизии ``0005``: он
перестраивает транзитивное замыкание тенанта целиком, и приложению нечего ему
сообщать. Права на запись в ``app.user_subtree`` у прикладной роли нет вовсе.

**Кольцо отвергается ДО правки, и это не дублирование клаузы ``CYCLE``.**
Клауза, добавленная планом ``01-09``, снимает **зависание**: без неё рекурсивный
CTE перестроения уходит в бесконечность, то есть обычный ``UPDATE`` виснет
вместо того, чтобы упасть. Но саму проблему она не решает — строку, замыкающую
цикл, перестроение отбрасывает, и замыкание молча становится неполным: А видит
Б, Б видит А, и ни один из них не видит остальных своих подчинённых. Модель
видимости оказывается тихо испорченной, а команда при этом отвечает «ок».
Поэтому цикл ловится предикатом до записи.

**Предикат точный, а не эвристический.** Кольцо возникает тогда и только тогда,
когда новый руководитель уже является потомком переставляемого человека. Это
ровно строка ``app.user_subtree(ancestor = переставляемый, descendant = новый
руководитель)``. Петля длиной один (человек назначен руководителем себе) ловится
тем же запросом: пара ``(x, x, 0)`` есть в замыкании по построению.

**Что меняется у кого — противоположно первому впечатлению.** ``user_subtree``
связывает предка с потомком, а смена ``manager_id`` меняет **предков**
человека, а не его потомков. Значит собственная видимость переставленного
человека не меняется вовсе; меняется она у того, кто был его руководителем.
Формулировка § Экрана 7 «После сохранения {Имя} перестанет видеть {N} записей»
применима поэтому к прежнему руководителю — разбор и подсчёт в
``app/queries/team.py``.

**Строки в ленте нет.** Субъект действия — человек, а не клиент, и лента истории
в фазе 1 существует только у клиента. Факт действия при этом в журнале есть —
там, где его ищет откат.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.ids import UserId

__all__ = [
    "CYCLE_REJECTED",
    "MANAGER_UNKNOWN",
    "USER_UNKNOWN",
    "SetUserManager",
    "set_user_manager",
]

CYCLE_REJECTED: Final = (
    "Руководителем нельзя назначить собственного подчинённого: получилось бы кольцо"
)

MANAGER_UNKNOWN: Final = "такого руководителя нет в контуре"

USER_UNKNOWN: Final = "такого человека нет в контуре"

#: Кольцо: новый руководитель уже потомок переставляемого. Пара ``(x, x, 0)``
#: делает частным случаем и «сам себе руководитель».
_CYCLE_SQL: Final[LiteralString] = (
    "select 1 from app.user_subtree where ancestor_id = %s and descendant_id = %s"
)

_EXISTS_SQL: Final[LiteralString] = "select 1 from app.app_user where id = %s"

_UPDATE_SQL: Final[LiteralString] = "update app.app_user set manager_id = %s where id = %s"


@register
class SetUserManager(Command):
    """Назначить человеку руководителя или снять его."""

    user_id: UserId

    #: ``None`` — человек становится корнем собственной ветки. Это законное
    #: состояние: корень дерева тенанта именно так и выглядит.
    manager_id: UserId | None = None

    class Meta(CommandMeta):
        name = "user.set_manager"
        # Управление людьми агенту не отдаётся: правка дерева подчинения меняет
        # модель видимости всей организации, а не одну запись.
        surfaces = frozenset({"api"})
        capability = "user:update"
        # Право сводится к capability целиком. `app.user_subtree` в этом
        # модуле читается (`_CYCLE_SQL`), но как ДОМЕННЫЙ ИНВАРИАНТ «без
        # колец», а не как обращение за правом: право здесь выражено
        # `user:update` и ничем сверх. Ровно эта формулировка — единственное
        # именованное исключение гейта чтений в
        # `tests/boundary/test_command_registry.py`.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("user", "user_id")
        idempotency = "optional"


@handles(SetUserManager)
async def set_user_manager(command: SetUserManager, ctx: CommandContext) -> FeedFacts | None:
    """Отвергнуть кольцо, затем переставить человека. Замыкание перестроит триггер."""
    if command.manager_id is not None:
        cycle = await ctx.uow.execute(_CYCLE_SQL, (str(command.user_id), str(command.manager_id)))
        if await cycle.fetchone() is not None:
            raise CommandRejected(CYCLE_REJECTED)

        manager = await ctx.uow.execute(_EXISTS_SQL, (str(command.manager_id),))
        if await manager.fetchone() is None:
            raise CommandRejected(MANAGER_UNKNOWN)

    cursor = await ctx.uow.execute(
        _UPDATE_SQL,
        (None if command.manager_id is None else str(command.manager_id), str(command.user_id)),
    )
    if cursor.rowcount == 0:
        raise SubjectNotFound(USER_UNKNOWN)

    return None
