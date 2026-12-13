"""``client.add_note`` — заметка как обычная запись истории класса ``observed``.

D-08: заметка **не** является отдельной сущностью со своим экраном и своей
лентой. Она — запись истории того же вида, что письмо или правка поля, и живёт в
той же хронологии. Отдельная «доска заметок» рядом с историей означала бы два
места, где написано, что происходило с клиентом, — то есть два ответа на вопрос
«что тут было».

**Обработчик пишет только ``public.note``.** Строку ``public.history_event``
пишет шина — единственный писатель ленты (контракт плана ``01-03``, поведение
плана ``01-08``, AST-гейт ``test_no_handler_writes_the_feed_directly``). Если бы
обработчик писал её сам, одна заметка дала бы **две** записи в главном виджете
фазы; в фазе 6 тот же виджет становится лентой действий агента, где двоение
особенно дорого.

**Класс ``observed`` задаётся явно через ``FeedSpec``.** У колонки
``record_class`` есть умолчание на уровне схемы (иначе миграция не смогла бы
добавить её к существующим строкам), но на уровне бизнес-логики умолчания быть не
должно: забытый параметр сделал бы вывод модели наблюдением, а это самая дорогая
ошибка в этом месте. Заметка человека — наблюдение по определению: её автор
видел то, о чём пишет.

**Поверхность ``agent`` объявлена сейчас, а не в фазе 6.** Реестр команд — это
и HTTP-контракт, и tool-схема; добавить поверхность позже означает поменять
реестр, схему агента и её тест разом. Объявить дешевле: право ``note:create`` у
агента появится вместе с его актором, а до тех пор ``require_capability``
отказывает.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import Field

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
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = ["EMPTY_NOTE", "MAX_NOTE_LENGTH", "AddClientNote", "add_client_note"]

#: Отказ на заметку из одних пробелов. Отдельный текст нужен потому, что
#: ``min_length`` модели такую строку пропускает, а пустая запись в бессрочной
#: ленте — это шум, который потом никто не сможет отличить от потерянного текста.
EMPTY_NOTE: Final = "Заметка не может быть пустой"

#: Потолок длины заметки. Существует не ради красоты: текст заметки уезжает в
#: `action_log.params`, который хранится бессрочно, и «вставил сюда весь договор»
#: не должно быть способом раздуть журнал.
MAX_NOTE_LENGTH: Final = 10_000

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Заметка"

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

_INSERT_SQL: Final[LiteralString] = (
    "insert into public.note (id, tenant_id, client_id, author_user_id, body, record_class)"
    " values (%s, %s, %s, %s, %s, %s)"
)


@register
class AddClientNote(Command):
    """Написать заметку по клиенту: зафиксировать обстоятельство, для которого поля в \
карточке нет, — устную договорённость, риск, итог встречи или звонка. Если во \
входящем названо новое значение поля карточки — client.update_fields."""

    client_id: ClientId
    body: str = Field(
        min_length=1,
        max_length=MAX_NOTE_LENGTH,
        description="Текст заметки. Попадает в ленту истории как наблюдение.",
    )

    class Meta(CommandMeta):
        name = "client.add_note"
        surfaces = frozenset({"api", "agent"})
        capability = "note:create"
        # Право сводится к capability целиком: писать заметку может тот, кто
        # видит карточку (RLS) и держит `note:create`. Предиката сверх нет.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        feed = FeedSpec(source_kind="note", record_class=RecordClass.OBSERVED)


@handles(AddClientNote)
async def add_client_note(command: AddClientNote, ctx: CommandContext) -> FeedFacts:
    """Вставить строку заметки и вернуть факты для ленты.

    Существование клиента проверяется отдельным чтением, а не ловлей нарушения
    внешнего ключа: ``SubjectNotFound`` даёт тот же 404 и то же тело, что чтение
    карточки, а нарушение ключа дало бы 500 и текст драйвера. Разницу между «нет»
    и «не видно» этот запрос не наблюдает и наблюдать не может — RLS
    отфильтровывает чужую строку до того, как её увидит ``where``.
    """
    body = command.body.strip()
    if not body:
        raise CommandRejected(EMPTY_NOTE)

    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(uuid.uuid4()),
            str(ctx.actor.tenant),
            str(command.client_id),
            str(ctx.actor.id),
            body,
            str(RecordClass.OBSERVED),
        ),
    )

    # `payload` намеренно не повторяет текст: он уже в `body` строки ленты, а в
    # `action_log.params` — целиком. Третья копия бессрочного текста ни на один
    # вопрос не отвечает.
    return FeedFacts(title=FEED_TITLE, body=body, payload={"length": len(body)})
