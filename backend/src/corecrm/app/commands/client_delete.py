"""``client.delete`` — убрать карточку клиента из работы.

**Физическое удаление клиента невозможно по конструкции, и это не обход, а
следствие двух уже принятых решений.** ``public.history_event`` ссылается на
клиента композитным внешним ключом (ревизия ``0003``) и одновременно
append-only: BEFORE-триггер запрещает DELETE. Значит клиент, у которого есть
хоть одна запись ленты — а её пишет уже первая же выполненная над ним команда, —
физически не удаляется. Пытаться «починить» это каскадом означало бы разрешить
удалять историю, то есть отменить ``AUDIT-01`` ради формы одной команды.

Поэтому команда **архивирует** запись: проставляет ``archived_at``, после чего
карточка исчезает с обеих поверхностей чтения, а её след — журнал действий,
before-образы и лента — остаётся целиком.

**Почему ``compensatable``, а не ``reversible``.** Обратный дифф вернул бы одну
колонку и выглядел бы работающим откатом, но убранная из работы карточка — это
не только её строка: восстановление означает вернуть в оборот и всё, что на неё
ссылалось. Такое восстановление объявляется компенсацией, а не выводится
механически из before-образа (D-12), и generic-механизм плана ``01-14``
намеренно за него не берётся.

**Компенсация объявлена здесь же** (:func:`restore_client`, план ``01-14``), и
это не формальность, а единственный путь назад: убранная карточка невидима на
обеих поверхностях чтения, экрана «архив» в фазе 1 нет, и без объявленной
компенсации архивация оказалась бы необратимой потерей записи вместе со всей её
историей. Объявление живёт рядом с командой, а не в откатчике: «что значит
отменить меня» — это знание команды о себе.

**Строка ленты не пишется.** Обработчик возвращает ``None``: субъект перестаёт
быть видимым, и запись о нём в ленте этого же субъекта была бы записью, которую
никто не откроет. Факт действия при этом в журнале есть — там, где его ищет
откат.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.action_revert import compensates
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.queries.revert_conflict import RevertTarget
from corecrm.domain.ids import ClientId

__all__ = ["RESTORE_FAILED", "DeleteClient", "delete_client", "restore_client"]

_ARCHIVE_SQL: Final[LiteralString] = (
    "update public.client set archived_at = now(), updated_at = now()"
    " where id = %s and archived_at is null"
)

_RESTORE_SQL: Final[LiteralString] = (
    "update public.client set archived_at = null, updated_at = now()"
    " where id = %s and archived_at is not null"
)

#: Карточку уже вернули в работу другим способом. Отдельный текст, а не молчание:
#: «откат применён» на действии, которое ничего не изменило, — это ложь о факте,
#: попадающая в бессрочный журнал.
RESTORE_FAILED: Final = "Эта карточка уже в работе"


@register
class DeleteClient(Command):
    """Убрать карточку клиента из работы."""

    client_id: ClientId

    class Meta(CommandMeta):
        name = "client.delete"
        surfaces = frozenset({"api"})
        capability = "client:delete"
        # Право сводится к capability целиком: `client:delete` есть только у
        # администратора, а видимость карточки обеспечивает RLS.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("client", "client_id")
        idempotency = "optional"


@handles(DeleteClient)
async def delete_client(command: DeleteClient, ctx: CommandContext) -> FeedFacts | None:
    """Проставить ``archived_at``. Уже убранная и несуществующая — один ответ.

    Различать их наружу нечем и незачем: RLS отфильтровывает чужую строку до
    того, как её увидит запрос, поэтому «нет» и «не видно» неотличимы по
    построению (D-18, правило 4).
    """
    cursor = await ctx.uow.execute(_ARCHIVE_SQL, (str(command.client_id),))
    if cursor.rowcount == 0:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он уже убран из работы")
    return None


@compensates(DeleteClient)
async def restore_client(ctx: CommandContext, target: RevertTarget) -> None:
    """Вернуть убранную карточку в работу — компенсация ``client.delete``.

    Единственный путь назад для архивной записи: обеих поверхностей чтения она не
    достигает, экрана «архив» в фазе 1 нет, а физически она никуда не девалась.

    Компенсация — не обратный дифф, и разница видна прямо здесь: ``archived_at``
    ставится в ``null`` **явно**, а не восстанавливается из образа, потому что
    «вернуть в работу» — это утверждение продукта, а не арифметика над строкой.
    Побочно это делает компенсацию идемпотентной по смыслу: карточка, уже
    возвращённая в работу, второй раз не возвращается, и откат честно отказывает.

    Правка проходит через ту же транзакцию и тот же ``app.action_id``, поэтому
    generic-триггер аудита записывает её как обычное изменение — «откатить
    откат» после этого работает механизмом отката, без единого исключения.
    """
    cursor = await ctx.uow.execute(_RESTORE_SQL, (str(target.subject_id),))
    if cursor.rowcount == 0:
        raise CommandRejected(RESTORE_FAILED)
