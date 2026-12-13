"""``task.close`` — «сделано»: один флажок экрана «На сегодня» (TASK-02).

Отдельная команда, а не поле ``closed_at`` внутри ``task.create``: закрытие —
другое действие, другого автора и в другой момент. Слитая команда сделала бы
«поставил» и «сделал» одной строкой журнала, то есть откат «сделано» вернул бы
задачу вместе с постановкой.

## Агенту её не отдают, и это решение

``surfaces = {"api"}``. Агент задачи СТАВИТ; говорить «сделано» за человека,
который делал, он не должен ни при какой политике. Право отдельное
(``task:close``) по той же причине, по которой ``email:draft`` отделено от
``email:send``: одно право на оба действия сделало бы «поручить» неотличимым от
«закрыть чужое», и рубеж между ними исчез бы, не будучи никем снят.

Следствие для tool-блока названо числом: команда в него НЕ попадает, поэтому
одиннадцать имён после этого плана, а не двенадцать.

## Субъект — клиент, как и у постановки

Тот же довод, что у ``task.create``, и он не про удобство: шина пишет строку
ленты только субъектам-клиентам, а generic-откат требует того же вида субъекта.
``task_id`` — обычное поле команды: адрес записи внутри карточки, а не субъект
действия.

**Пара «клиент + задача» проверяется ВМЕСТЕ, а не по отдельности.** Задача
чужого клиента, названная со своим ``client_id``, иначе закрывалась бы через
субъекта, к которому не относится, — и строка ленты появилась бы у карточки, с
которой ничего не произошло.

## С ревизии ``0055`` закрытие — перенос на финальный этап доски

Имя, поверхность, право, заголовок ленты и оба отказа прежние: «На сегодня» и
напоминание по-прежнему смотрят на ``closed_at``. Изменилось ВНУТРИ: задача
закрыта ⇔ стоит на финальном этапе контура (рубеж — триггер ``task_stage_fits``
ревизии ``0055``), поэтому закрытие переносит её туда — в начало этапа (решение
C2 фазы 12.2: карточка, перенесённая не перетаскиванием, встаёт первой).

**Порядок блокировок — «этап, потом задача»**, общий для всех писателей доски
(RESEARCH Pitfall 2): финальный этап ``for no key update`` — закрытия контура
выстраиваются в очередь на его строке, и два закрытия не прочтут один
``min(rank)``; затем строка задачи ``for update``. Обратный порядок у одного из
писателей дал бы ``40P01`` в паре с уборкой этапа.

## Обратимость

``REVERSIBLE`` без ``@compensates``: обработчик делает один ``UPDATE`` трёх
колонок (``stage_id``, ``rank``, ``closed_at``), обратное к нему — обратный дифф
из ``audit.change_log``, и применяет его generic-механизм: откат возвращает и
момент, и прежний этап, и прежнее место. Это и есть «Отмена закрытия — тот же
флажок» экрана 21: подтверждения нет, потому что действие обратимо. Откат
закрытия, сделанного ДО ревизии ``0055``, отказывает рубежом в базе: его образ
не знает этапа, и задача осталась бы открытой на финальном (обход — перенести её
на рабочий этап на доске; нейтральный отказ — план ``12.2-02``).

**Повторное закрытие отвергается по имени**, а не гасится «идемпотентно».
Второе закрытие переписало бы ``closed_at`` новым моментом, и откат ПЕРВОГО
закрытия вернул бы задачу к чужому значению — то есть «отменить закрытие» стало
бы «вернуть к прошлому закрытию». Отказ дешевле молчания.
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
from corecrm.app.tasks.rank import rank_top
from corecrm.app.tasks.stages import NO_FINAL_STAGE
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = ["ALREADY_CLOSED", "FEED_TITLE", "TASK_UNKNOWN", "CloseTask", "close_task"]

#: Отказ на повторное закрытие. Текст говорит о СОСТОЯНИИ, а не «нельзя»: задача
#: уже закрыта, и человек, нажавший флажок второй раз, хотел её открыть.
ALREADY_CLOSED: Final = "Задача уже закрыта"

#: Отказ: задачи нет, она не этого клиента или клиент не виден. Один текст на
#: три случая по правилу D-18 — различие сообщало бы, что чужая задача есть.
TASK_UNKNOWN: Final = "Такой задачи у этого клиента нет"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Задача закрыта"

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Финальный этап контура — ДО строки задачи (порядок блокировок в докстроке модуля). Он у
#: контура ровно один (частичный уникальный индекс ``0055``) и в архив невыразим (``check``),
#: поэтому ни ``limit``, ни предиката живости здесь нет. Тенант делает RLS.
_FINAL_STAGE_SQL: Final[LiteralString] = (
    "select id from app.task_stage where is_final for no key update"
)

#: Задача И её принадлежность карточке — одним чтением, под блокировкой строки. Возвращается
#: ``title`` (он станет подписью строки ленты) и признак закрытости: два отказа обязаны
#: различаться текстом, значит различить состояния нужно ДО ветвления.
_TASK_SQL: Final[LiteralString] = (
    "select title, closed_at is not null from app.task where id = %s and client_id = %s for update"
)

#: Верх финального этапа: наименьший ранг его задач по всему контуру; пустой — ``null``.
_TOP_RANK_SQL: Final[LiteralString] = "select min(rank) from app.task where stage_id = %s"

#: ОДИН оператор: этап, место и момент. Порознь рубеж ``task_stage_fits`` отказал бы на первом
#: же (закрыта на рабочем или открыта на финальном), а откат получил бы два образа вместо одного.
_CLOSE_SQL: Final[LiteralString] = (
    "update app.task set stage_id = %s, rank = %s, closed_at = now() where id = %s"
)


@register
class CloseTask(Command):
    """Закрыть задачу: отметить сделанной. Отмена закрытия — откат этого действия."""

    client_id: ClientId
    task_id: uuid.UUID = Field(description="Задача, которую закрывают.")

    class Meta(CommandMeta):
        name = "task.close"
        # Только человек. Агент задачи ставит, а «сделано» говорит тот, кто делал.
        surfaces = frozenset({"api"})
        capability = "task:close"
        # Право сводится к capability целиком: закрывает задачу тот, кто видит
        # карточку (RLS) и держит `task:close`. Предиката сверх нет — в отличие
        # от `task.create`, где право агента сужено ссылкой на факт.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        # `required`: ручка команд общая на все команды, и повторная доставка
        # нажатия флажка обязана дать одно действие, а не два.
        idempotency = "required"
        # `observed`: «задачу закрыли» — наблюдаемый факт о мире, а не вывод.
        # Класс различает НАБЛЮДЁННОЕ и ВЫВЕДЕННОЕ, а не человека и машину
        # (`06-UI-SPEC` § Класс записи), и закрытие делает человек.
        feed = FeedSpec(record_class=RecordClass.OBSERVED)


@handles(CloseTask)
async def close_task(command: CloseTask, ctx: CommandContext) -> FeedFacts:
    """Проверить карточку и задачу, перенести её на финальный этап, вернуть факты для ленты."""
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(_FINAL_STAGE_SQL)
    final = await cursor.fetchone()
    if final is None:
        raise CommandRejected(NO_FINAL_STAGE)
    final_id = str(final[0])

    cursor = await ctx.uow.execute(_TASK_SQL, (str(command.task_id), str(command.client_id)))
    row = await cursor.fetchone()
    if row is None:
        raise CommandRejected(TASK_UNKNOWN)
    if bool(row[1]):
        raise CommandRejected(ALREADY_CLOSED)

    cursor = await ctx.uow.execute(_TOP_RANK_SQL, (final_id,))
    top = await cursor.fetchone()
    rank = rank_top(None if top is None else top[0])
    await ctx.uow.execute(_CLOSE_SQL, (final_id, rank, str(command.task_id)))

    return FeedFacts(title=FEED_TITLE, body=str(row[0]), payload={"task_id": str(command.task_id)})
