"""``client.create`` — завести карточку клиента.

Одна декларация даёт четыре артефакта: HTTP-эндпоинт, tool-схему агента, запись
аудита и правило отката (``Pattern 1``).

**Почему ``client_id`` приходит снаружи, а не генерируется здесь.** Субъект
действия объявляется полем команды (``Subject("client", "client_id")``) — без
него лента карточки не сможет показать создание, а фаза 5 не сможет посчитать
бюджет хода агента. Заодно это делает идемпотентность сквозной: повторная
доставка того же сообщения не создаёт вторую карточку не только по ключу, но и
по первичному ключу.

**Ответственный по умолчанию — тот, кто заводит.** Принимать чужой
идентификатор можно (руководитель заводит карточку на подчинённого), но
подставлять — нельзя: ``NULL`` в ``responsible_user_id`` запрещён схемой, а
«ответственный кто-нибудь» означает запись, невидимую в модели видимости D-17.
Композитный внешний ключ при этом не даст назначить человека чужого тенанта.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, constraint_name_of, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.client import (
    INVALID_TAX_ID,
    ClientCore,
    ClientInvariantError,
    is_tax_id_conflict,
)
from corecrm.domain.ids import ClientId, UserId

__all__ = ["CreateClient", "create_client"]

_INSERT_SQL: Final[LiteralString] = (
    "insert into public.client"
    " (id, tenant_id, legal_name, short_name, inn, kpp, ogrn, legal_address,"
    "  responsible_user_id)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)

#: Заголовок записи ленты. Родовая формулировка: вокабуляра заказчика в скелете
#: нет и быть не может (PLAT-05).
FEED_TITLE: Final = "Клиент заведён"


@register
class CreateClient(Command):
    """Завести карточку клиента, когда письма-основания нет: перенос из старой таблицы, \
диктовка менеджера, отдельное юрлицо действующего заказчика. Если карточка \
заводится ИЗ входящего письма и это письмо надо привязать к ней тем же \
действием — triage.new_client."""

    client_id: ClientId
    legal_name: str
    short_name: str
    inn: str | None = None
    kpp: str | None = None
    ogrn: str | None = None
    legal_address: str | None = None
    responsible_user_id: UserId | None = None

    class Meta(CommandMeta):
        name = "client.create"
        surfaces = frozenset({"api", "agent"})
        capability = "client:create"
        # Право сводится к capability целиком: у новой карточки ещё нет
        # владельца по дереву, поэтому предикату владения не на чём стоять.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"


@handles(CreateClient)
async def create_client(command: CreateClient, ctx: CommandContext) -> FeedFacts:
    """Проверить инварианты доменом, вставить строку, вернуть факты для ленты."""
    core = ClientCore(
        legal_name=command.legal_name,
        short_name=command.short_name,
        responsible_user_id=command.responsible_user_id or UserId(ctx.actor.id),
        inn=command.inn,
        kpp=command.kpp,
        ogrn=command.ogrn,
    )

    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (
                str(command.client_id),
                str(ctx.actor.tenant),
                core.legal_name,
                core.short_name,
                core.inn,
                core.kpp,
                core.ogrn,
                command.legal_address,
                str(core.responsible_user_id),
            ),
        )
    except Exception as conflict:
        # Занятый ИНН и не сошедшаяся контрольная сумма отвечают ДОСЛОВНО
        # одинаково: уникальность проверяется НИЖЕ RLS, поэтому отдельный текст
        # «уже существует» позволил бы перечислить всю базу, не видя ни одной
        # записи (Pitfall 6).
        if is_tax_id_conflict(constraint_name_of(conflict)):
            raise ClientInvariantError("inn", INVALID_TAX_ID) from conflict
        raise

    return FeedFacts(
        title=FEED_TITLE,
        body=core.legal_name,
        payload={"short_name": core.short_name, "inn": core.inn},
    )
