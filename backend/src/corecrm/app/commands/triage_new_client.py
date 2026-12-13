"""``triage.new_client`` — «новый клиент»: карточка из письма одним действием.

Клиент + контактное лицо + identity + привязка группы + решение очереди — в
ОДНОЙ команде и одной транзакции, под одним ``action_id``: единица отката —
действие. Разложенная на два-три вызова, операция оставляла бы после отката
лицо без клиента или identity без лица — ровно те половинные состояния,
которые слой команд существует чтобы исключить.

**Автосоздания клиента здесь нет и не появилось** (locked decision фазы:
«over-merge дороже under-merge»). Команду зовёт человек с экрана разбора;
pg_trgm-подсказки ранжируют кандидатов, но никогда не вызывают её сами —
узел ``test_no_silent_client_creation``.

**``client_id`` приходит снаружи** — тот же механизм, что у ``client.create``:
субъект действия объявляется полем команды (без него лента карточки не покажет
создание), а идемпотентность становится сквозной — повторная доставка не
создаёт вторую карточку и по первичному ключу тоже.

**Одно поле «Название»** (UI-SPEC, Sheet «Новый клиент из письма»): из письма
юрлицо и короткое имя не различимы, оба получают введённое человеком значение,
а расщепит их правка реквизитов, когда появится что расщеплять.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import Field

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.triage_attach import (
    EMPTY_CONTACT_NAME,
    MAX_NAME_LENGTH,
    attach_identity,
    require_unattached_mail,
    resolve_item,
)
from corecrm.app.mail.ingest import EventOrigin, record_attached_group
from corecrm.domain.client import ClientCore
from corecrm.domain.ids import ClientId, UserId

__all__ = ["TriageNewClient", "triage_new_client"]

#: Заголовок записи ленты. Родовой (PLAT-05): вокабуляра заказчика нет.
FEED_TITLE: Final = "Клиент заведён из письма"

_INSERT_CLIENT_SQL: Final[LiteralString] = (
    "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
    " values (%s, %s, %s, %s, %s)"
)

_INSERT_CONTACT_SQL: Final[LiteralString] = (
    "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
    " values (%s, %s, %s, %s, %s)"
)


@register
class TriageNewClient(Command):
    """Завести клиента ИЗ входящего письма одним действием: карточка, контактное лицо, \
identity адреса и привязка самого письма. Это команда для первого письма \
незнакомого отправителя. Если письма-основания нет и привязывать нечего — \
client.create."""

    mail_message_id: uuid.UUID
    client_id: ClientId
    client_name: str = Field(
        min_length=1,
        max_length=MAX_NAME_LENGTH,
        description="Название клиента: и юрлицо, и короткое имя (см. докстроку модуля).",
    )
    contact_full_name: str = Field(
        min_length=1,
        max_length=MAX_NAME_LENGTH,
        description="Имя контактного лица — identity адреса создаётся у него.",
    )
    contact_role_title: str | None = Field(
        default=None,
        max_length=MAX_NAME_LENGTH,
        description="Должность. Пустая — законное состояние (D-06).",
    )

    class Meta(CommandMeta):
        name = "triage.new_client"
        surfaces = frozenset({"api", "agent"})
        capability = "triage:resolve"
        # Право сводится к capability целиком: у новой карточки ещё нет
        # владельца по дереву — предикату владения не на чем стоять (та же
        # строка, что у client.create).
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        feed = FeedSpec()


@handles(TriageNewClient)
async def triage_new_client(command: TriageNewClient, ctx: CommandContext) -> FeedFacts:
    """Проверить письмо, скомпоновать создание и привязку, вернуть факты ленте.

    Порядок записей намеренный: клиент → лицо → identity → группа в историю →
    решение очереди. Каждый следующий шаг ссылается на предыдущий композитным
    ключом, а конфликт identity (адрес уже привязан) откатывает всё разом —
    полкарточки после отказа не остаётся.
    """
    from_addr, _subject_raw, group_id = await require_unattached_mail(ctx, command.mail_message_id)

    # Инварианты — доменом (пустое после strip имя падает здесь), ответственный
    # по умолчанию — тот, кто заводит: та же модель, что у client.create.
    core = ClientCore(
        legal_name=command.client_name,
        short_name=command.client_name,
        responsible_user_id=UserId(ctx.actor.id),
    )
    await ctx.uow.execute(
        _INSERT_CLIENT_SQL,
        (
            str(command.client_id),
            str(ctx.actor.tenant),
            core.legal_name,
            core.short_name,
            str(core.responsible_user_id),
        ),
    )

    contact_name = command.contact_full_name.strip()
    if not contact_name:
        raise CommandRejected(EMPTY_CONTACT_NAME)
    contact_id = uuid.uuid4()
    await ctx.uow.execute(
        _INSERT_CONTACT_SQL,
        (
            str(contact_id),
            str(ctx.actor.tenant),
            str(command.client_id),
            contact_name,
            command.contact_role_title,
        ),
    )

    await attach_identity(ctx, contact_id, from_addr)

    await record_attached_group(
        ctx.uow,
        tenant_id=uuid.UUID(str(ctx.actor.tenant)),
        mail_message_id=command.mail_message_id,
        client_id=uuid.UUID(str(command.client_id)),
        contact_id=contact_id,
        action_id=int(ctx.action_id),
        # Событие о новом взаимодействии называет актора ЭТОЙ транзакции, а не
        # «человека» литералом: с фазы 6 команду исполняет и агент, и тогда
        # предел глубины обязан увидеть агентское происхождение (AGENT-11).
        origin=EventOrigin.of(ctx.actor),
    )

    item_id = await resolve_item(
        ctx,
        command.mail_message_id,
        resolution="new_client",
        group_id=group_id,
        address=from_addr,
    )

    return FeedFacts(
        title=FEED_TITLE,
        body=core.legal_name,
        payload={
            "mail_message_id": str(command.mail_message_id),
            "group_id": str(group_id),
            "triage_item_id": str(item_id),
            "short_name": core.short_name,
        },
    )
