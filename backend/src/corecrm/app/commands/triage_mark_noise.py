"""``triage.mark_noise`` — «это шум»: обратимая переклассификация письма.

Письмо НЕ удаляется и не теряется: провенанс ``app.mail_message`` остаётся,
меняется только класс — с 'triage' на 'noise' — и закрывается строка очереди.
Ровно поэтому UI исполняет действие без диалога подтверждения (UI-SPEC A-13):
подтверждение обратимого — rubber-stamping, а обратная дорога — команда
``triage.reopen`` в соседнем модуле.

**``noise_rule_id`` ставится в NULL** — ручная классификация отличима от
правила: на вкладке «Шум» причина «правило: {паттерн}» пишется только там, где
решило правило, а решение человека причин не выдумывает.

**Субъект — ``mail_message``, не клиент.** У письма очереди клиента нет по
определению, и строки в клиентской ленте это действие не оставляет: шина
пишет ленту только для субъекта вида 'client' (``bus._run``), поэтому
возвращённые факты остаются журналу. Аудит и откат при этом полные —
``action_log`` + before-образы ``change_log`` записываются как у любой
команды; узел ``test_mark_noise_and_reopen_are_symmetric`` держит и «истории
нет», и обратимость.

Ключ — ``mail_message_id``, единый для всех четырёх команд триажа (решение
блокера плана 03-09, вариант a — см. докстроку ``triage_attach``).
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

__all__ = ["ALREADY_NOISE", "TriageMarkNoise", "triage_mark_noise"]

#: Повторное «это шум» по уже шумовому письму (гонка двух вкладок).
ALREADY_NOISE: Final = "Письмо уже отмечено как шум"

#: Заголовок для журнала. В клиентскую ленту не попадает (субъект не клиент).
FEED_TITLE: Final = "Отмечено как шум"

_MAIL_SQL: Final[LiteralString] = "select classification from app.mail_message where id = %s"

# Ручной шум: noise_rule_id обнуляется — см. докстроку модуля.
_MARK_SQL: Final[LiteralString] = (
    "update app.mail_message set classification = 'noise', noise_rule_id = null where id = %s"
)

_RESOLVE_ITEM_SQL: Final[LiteralString] = (
    "update app.triage_item set status = 'resolved', resolution = 'noise',"
    " resolved_action_id = %s"
    " where mail_message_id = %s and status = 'open'"
    " returning id"
)

# У письма класса 'triage' открытая строка очереди есть по построению (ingest
# либо reopen её завели); ветка ниже — та же дисциплина create-or-resolve, что
# у привязки: решение записывается решённой строкой, даже если открытой не
# нашлось, — история решений полна при любом пути письма.
_INSERT_RESOLVED_ITEM_SQL: Final[LiteralString] = (
    "insert into app.triage_item"
    " (id, tenant_id, mail_message_id, status, resolution, resolved_action_id)"
    " values (%s, %s, %s, 'resolved', 'noise', %s)"
)


@register
class TriageMarkNoise(Command):
    """Отметить письмо очереди шумом: массовая рассылка, реклама, приглашение, автоответ, \
уведомление сервиса — к делам клиента не относится, и из разбора его надо убрать. \
Если письмо по делу клиента и просто не требует ответа, шумом оно не является. \
Обратимо — triage.reopen."""

    mail_message_id: uuid.UUID

    class Meta(CommandMeta):
        name = "triage.mark_noise"
        surfaces = frozenset({"api", "agent"})
        capability = "triage:resolve"
        # Право сводится к capability: письмо очереди не принадлежит клиенту,
        # предикату владения не на чем стоять (A-16 — экран доступен всем).
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("mail_message", "mail_message_id")
        idempotency = "required"
        feed = FeedSpec()


@handles(TriageMarkNoise)
async def triage_mark_noise(command: TriageMarkNoise, ctx: CommandContext) -> FeedFacts:
    """'triage' → 'noise' вручную + resolve строки очереди. Письмо цело."""
    cursor = await ctx.uow.execute(_MAIL_SQL, (str(command.mail_message_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"письма {command.mail_message_id} нет или оно не видно")
    classification = str(row[0])
    if classification == "noise":
        raise CommandRejected(ALREADY_NOISE)
    if classification == "history":
        raise CommandRejected(ALREADY_ATTACHED)

    await ctx.uow.execute(_MARK_SQL, (str(command.mail_message_id),))

    cursor = await ctx.uow.execute(
        _RESOLVE_ITEM_SQL, (int(ctx.action_id), str(command.mail_message_id))
    )
    if await cursor.fetchone() is None:
        await ctx.uow.execute(
            _INSERT_RESOLVED_ITEM_SQL,
            (
                str(uuid.uuid4()),
                str(ctx.actor.tenant),
                str(command.mail_message_id),
                int(ctx.action_id),
            ),
        )

    return FeedFacts(title=FEED_TITLE, payload={"mail_message_id": str(command.mail_message_id)})
