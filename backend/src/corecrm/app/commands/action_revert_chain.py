"""``action.revert_chain`` — откатить действие И ВСЁ, ЧТО ИЗ НЕГО ВЫРОСЛО (уровень 3).

**Причинная цепочка, а не «всё, что случилось после».** Множество берётся
селектором :func:`~corecrm.app.queries.revert_scope.chain_scope`, который идёт по
журналу (``action_log.run_id`` ↔ ``agent_run.trigger_action_id``), а не по
времени. Правка человека, случившаяся между двумя действиями хода, следствием
корня не является и в предмет отката не попадает.

**Одна команда, один ``action_id``, одна транзакция** — решение координатора
(``06-CONTEXT``), и довод у него один: частично откатанная цепочка оставляет
состояние, которого никогда не было. Отсюда же вторая половина решения: лента
получает ОДНУ строку «откатана цепочка», а не N строк, — иначе кнопка «Откатить»
под строкой и сама строка говорили бы о разном.

**Корень входит в предмет, но не в селектор.** ``chain_scope`` отвечает на вопрос
«что ЕЩЁ откатится»; корень вызывающий назвал сам. Склеивает их
:func:`~corecrm.app.queries.revert_scope.revert_order`, он же ставит корень
последним: у корня наименьший номер, а применяется откат от позднего к раннему.

**Механики здесь нет вовсе.** Ни ``apply_reverse_diff``, ни проверок прав, ни
разбора компенсаций: всё это делает ``revert_many`` (уровень 2), а внутри него —
``revert_action`` фазы 1. Этот модуль объявляет команду и отвечает на один
вопрос: какое множество считать предметом.
"""

from __future__ import annotations

from typing import Final

from corecrm.app.bus import CommandContext, SubjectNotFound, handles
from corecrm.app.commands.action_revert import SUBJECT_NOT_FOUND
from corecrm.app.commands.action_revert_run import overwritten, revert_many
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.queries.revert_conflict import revert_target
from corecrm.app.queries.revert_scope import chain_scope
from corecrm.domain.ids import ActionId, ClientId

__all__ = ["FEED_TITLE", "RevertChain", "revert_chain"]

#: Заголовок строки ленты. Отличается от заголовка уровня 2 словом, а не числом:
#: предмет другой, и человек обязан видеть, что именно он отменил.
FEED_TITLE: Final = "Действие и его последствия откатаны"


@register
class RevertChain(Command):
    """Откатить действие вместе со всем, что оно породило."""

    #: Корень цепочки — номер действия из ``app.action_log``.
    action_id: ActionId

    #: Карточка, к которой относится корень. Сверяется с журналом в обработчике:
    #: субъект в контракте команды статичен, поэтому подставить чужую карточку
    #: каллер не может (``T-06-03-03``).
    client_id: ClientId

    #: Применить откат, несмотря на чужие правки поверх (D-13).
    force: bool = False

    class Meta(CommandMeta):
        name = "action.revert_chain"
        # Агенту не отдаётся ни при какой политике: право откатывать чужие
        # действия у актора, который эти действия и делает, отменяет рубеж.
        surfaces = frozenset({"api"})
        # То же право, что у отката единицы: кто может откатить каждое звено по
        # одному, тот может откатить цепочку. Второе право ничего не ограничило
        # бы и читалось бы как отдельный рубеж.
        capability = "action:revert"
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"


@handles(RevertChain)
async def revert_chain(command: RevertChain, ctx: CommandContext) -> FeedFacts:
    """Собрать предмет из корня и порождённого — и откатить его целиком."""
    target = await revert_target(ctx.uow, command.action_id)
    # Три отказа с одним текстом, дословно как в откате единицы: действия нет,
    # субъект не виден, субъект не клиент. Плюс четвёртый того же класса —
    # назван чужой субъект. Проверка стоит ПЕРВОЙ: без неё сухой прогон и сам
    # откат становятся оракулом существования (`T-06-03-02`).
    if (
        target is None
        or target.subject_kind != "client"
        or not target.subject_visible
        or target.subject_id != command.client_id
    ):
        raise SubjectNotFound(SUBJECT_NOT_FOUND)

    caused = await chain_scope(ctx.uow, command.action_id)
    reverted = await revert_many(
        ctx, command.client_id, [command.action_id, *caused], force=command.force
    )

    return FeedFacts(
        title=FEED_TITLE,
        body=None,
        payload={
            "root_action_id": int(command.action_id),
            "reverted_action_ids": [int(action_id) for action_id in reverted.members],
            "forced": command.force,
            "overwrote": overwritten(reverted.overwrote),
        },
    )
