"""``triage.reopen`` — «вернуть в разбор»: симметрия ``triage.mark_noise``.

Шумовое письмо — по правилу при ingest ИЛИ вручную — возвращается в очередь
неопознанных: класс снова 'triage', открытая строка очереди создаётся заново.
Симметрия — не удобство, а страховка решения «шум сохраняется» (CHAN-05):
ошибочно отсечённое письмо возвращается без диалога (UI-SPEC A-13), потому
что оно никуда не удалялось.

**Работает и для писем, отсечённых правилами при ingest**: у них строки
очереди не было вовсе — создаётся первая. Повтор идемпотентен ограничением:
частичный уникальный индекс ``triage_item_open_uq`` держит не больше одной
открытой строки на письмо, INSERT идёт с ``ON CONFLICT DO NOTHING`` под его
предикатом (Pitfall 5: предикат в conflict target обязателен).

Субъект, ключ и причина отсутствия строки в клиентской ленте — те же, что у
``triage_mark_noise`` (см. его докстроку).
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.triage_attach import ALREADY_ATTACHED

__all__ = ["ALREADY_IN_QUEUE", "TriageReopen", "triage_reopen"]

#: Повторное «вернуть в разбор» по письму, которое уже в разборе.
ALREADY_IN_QUEUE: Final = "Письмо уже в разборе"

#: Заголовок для журнала. В клиентскую ленту не попадает (субъект не клиент).
FEED_TITLE: Final = "Возвращено в разбор"

_MAIL_SQL: Final[LiteralString] = "select classification from app.mail_message where id = %s"

# noise_rule_id обнуляется вместе с классом: письмо больше не шум, и причина
# «правило: {паттерн}» не должна пережить решение человека о возврате.
_REOPEN_SQL: Final[LiteralString] = (
    "update app.mail_message set classification = 'triage', noise_rule_id = null where id = %s"
)

_INSERT_OPEN_ITEM_SQL: Final[LiteralString] = (
    "insert into app.triage_item (id, tenant_id, mail_message_id, status)"
    " values (%s, %s, %s, 'open')"
    " on conflict (tenant_id, mail_message_id) where status = 'open' do nothing"
)


@register
class TriageReopen(Command):
    """Вернуть шумовое письмо в очередь разбора."""

    mail_message_id: uuid.UUID

    class Meta(CommandMeta):
        name = "triage.reopen"
        surfaces = frozenset({"api", "agent"})
        capability = "triage:resolve"
        # Право сводится к capability — довод дословно тот же, что у
        # triage.mark_noise: у письма очереди нет владельца по дереву.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("mail_message", "mail_message_id")
        idempotency = "required"
        feed = FeedSpec()


@handles(TriageReopen)
async def triage_reopen(command: TriageReopen, ctx: CommandContext) -> FeedFacts:
    """'noise' → 'triage' + новая открытая строка очереди, если её нет."""
    cursor = await ctx.uow.execute(_MAIL_SQL, (str(command.mail_message_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"письма {command.mail_message_id} нет или оно не видно")
    classification = str(row[0])
    if classification == "triage":
        raise CommandRejected(ALREADY_IN_QUEUE)
    if classification == "history":
        raise CommandRejected(ALREADY_ATTACHED)

    await ctx.uow.execute(_REOPEN_SQL, (str(command.mail_message_id),))
    await ctx.uow.execute(
        _INSERT_OPEN_ITEM_SQL,
        (str(uuid.uuid4()), str(ctx.actor.tenant), str(command.mail_message_id)),
    )

    return FeedFacts(title=FEED_TITLE, payload={"mail_message_id": str(command.mail_message_id)})
