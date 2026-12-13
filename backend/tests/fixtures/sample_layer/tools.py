"""Инструмент агента тестового слоя: ``sample.check_limit``.

Обычная команда в том же реестре, что команды скелета (B4): ``@register`` +
``@handles``, своё пространство имён ``sample.``, своё право ``sample:check``
(право слоя — только из своего пространства и не совпадающее ни с одним правом
скелета), ``REVERSIBLE`` (агенту отдаётся только откатываемое — решение
владельца), подписи действия и строки ленты — словами слоя.

Обработчик только ЧИТАЕТ клиента через ``ctx.uow`` — транзакцию шины под
триггером аудита; своего соединения у слоя нет и быть не может (загрузчик
отказывает модулю слоя, импортирующему драйвер базы, ORM, адаптеры или загрузчик
сида).

Импорт этого модуля регистрирует команду в ГЛОБАЛЬНОМ реестре процесса — поэтому
его импортируют только узлы подпроцесса и узлы со снимком реестров
(``tests/unit/test_layer_loader.py``).
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.bus import CommandContext, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)

_CLIENT_SQL: Final[LiteralString] = (
    "select short_name from public.client where id = %s and archived_at is null"
)


@register
class CheckLimit(Command):
    """Проверить лимит клиента: прочитать карточку и сравнить с порогом."""

    client_id: UUID
    limit: int

    class Meta(CommandMeta):
        name = "sample.check_limit"
        surfaces = frozenset({"api", "agent"})
        capability = "sample:check"
        subject = Subject("client", "client_id")
        reversibility = Reversibility.REVERSIBLE
        authorize = None
        idempotency = "required"
        action_label = "Проверить лимит клиента"
        feed_label = "проверка лимита"


@handles(CheckLimit)
async def check_limit(command: CheckLimit, ctx: CommandContext) -> FeedFacts:
    """Прочитать клиента в транзакции шины; записи нет, кроме строки ленты самой шины."""
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")
    return FeedFacts(title=f"Лимит {command.limit} проверен: {row[0]}")
