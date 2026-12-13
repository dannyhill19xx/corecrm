"""``task.reorder`` — порядок задачи внутри её этапа: одно перетаскивание, одна команда (C3).

Критерий 3 § Phase 12.2 в редакции решения C3: смена порядка внутри колонки доски — команда шины
со строкой журнала действий и образом строки ``audit.change_log``, но БЕЗ строки ленты клиента.
Лента — история КЛИЕНТА; «поднял карточку выше» — факт доски команды, а не событие клиента.

## Субъект — задача, и строки ленты поэтому нет

``Subject("task", "task_id")`` — форма ``stage_reorder.py:135-144``. Шина пишет
``history_event`` только субъекту-клиенту (``bus._write_feed``), поэтому строка ленты у этой
команды не появляется ПО ПОСТРОЕНИЮ, а не дисциплиной обработчика. Обработчик всё равно
возвращает факты (``stage_reorder`` делает так же): смена субъекта на клиента превратилась бы в
строку ленты сразу — узел ``test_task_reorder.py::test_no_feed_row_but_a_journal_image``
краснеет, а не молчит.

**Кнопки «Откатить» нет, и это не пропуск.** Generic-откат отвергает любой не-клиентский
субъект прежде всего остального (``action_revert.revert_action``: «Такой записи нет»), а
отмена смены порядка — перетащить карточку обратно (C3). ``REVERSIBLE`` при этом не украшение:
обработчик пишет один ``UPDATE`` одной колонки, обратный дифф из ``audit.change_log`` возвращает
прежний ранг, и это проверяет узел ``test_the_reverse_diff_restores_the_rank`` напрямую через
``apply_reverse_diff`` (прецедент ``stage.reorder``, ``12.2-PATTERNS.md`` § 0, факт 9).

## Подпись — клиент, задача и сосед; этапа в ней нет

Порядок меняется ТОЛЬКО внутри этапа, на котором задача стоит; перенос на другой этап — другая
команда (``task.move_stage``) со своей строкой ленты. ``client_id`` — адрес задачи и рубеж
видимости (задача невидимой карточки — «нет записи»), а не субъект. Место — от соседа, тем же
правилом, что у переноса (:func:`~corecrm.app.commands.task_move_stage.rank_in_stage`):
видимый сосед этапа задачи — сразу после него, иначе в начало.

## Блокировки — «этап, потом задача», и этап читается ДО блокировки

Этап задачи неизвестен, пока не прочитана задача, а блокировать задачу раньше этапа нельзя —
общий порядок всех писателей доски (RESEARCH Pitfall 2: обратный порядок у одного писателя даёт
``40P01`` в паре с уборкой этапа). Поэтому три шага: прочитать ``stage_id`` БЕЗ блокировки →
заблокировать этот этап ``for no key update`` (писатели ранга одного этапа по очереди — довод у
``task_move_stage._TARGET_STAGE_SQL``) → перечитать задачу ``for update``. Этап сменился, пока
команда шла к блокировке, — отказ :data:`STAGE_CHANGED`: ранг, посчитанный от соседей прежнего
этапа, на новом ничего не значит. Узел гонки — ``test_task_move_concurrency.py``.

## Право — ``task:move``, общее с переносом

Порядок общий для всех пользователей контура (решение владельца), и двигать карточку в колонке
— то же действие доски, что двигать её между колонками. Финального рубежа у смены порядка нет:
задача остаётся на своём этапе, ``closed_at`` не трогается.

**``surfaces`` — только ``api``**: агент порядок не меняет (решение C4).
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
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.task_close import TASK_UNKNOWN
from corecrm.app.commands.task_move_stage import MOVE_CAPABILITY, rank_in_stage
from corecrm.domain.ids import ClientId

__all__ = ["FEED_TITLE", "STAGE_CHANGED", "ReorderTask", "reorder_task"]

#: Задачу перенесли на другой этап, пока команда шла к блокировке этапа.
STAGE_CHANGED: Final = "задача уже на другом этапе: порядок меняется только внутри этапа"

#: Заголовок фактов команды. В ленту клиента не пишется (субъект — задача, докстрока модуля) и
#: держится затем, чтобы смена субъекта на клиента дала строку ленты, а не тишину.
FEED_TITLE: Final = "Порядок задач в этапе изменён"

#: Клиент — рубеж видимости: RLS отфильтрует чужую строку до ``where``.
_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Этап задачи — БЕЗ блокировки: он нужен, чтобы знать, какой этап блокировать.
_CURRENT_STAGE_SQL: Final[LiteralString] = (
    "select stage_id from app.task where id = %s and client_id = %s"
)

#: Этап задачи под блокировкой — ДО строки задачи. Довод выбора ``for no key update`` — у
#: ``task_move_stage._TARGET_STAGE_SQL``. Предиката живости нет: задача на убранном этапе
#: невыразима (рубеж ``task_stage_fits``), а уборка, закоммиченная, пока команда ждала,
#: переносит задачу — и это ловит перечитывание задачи ниже.
_STAGE_SQL: Final[LiteralString] = "select 1 from app.task_stage where id = %s for no key update"

#: Задача ЭТОГО клиента под блокировкой — после этапа; ``stage_id`` перечитывается.
_TASK_SQL: Final[LiteralString] = (
    "select stage_id from app.task where id = %s and client_id = %s for update"
)

#: Один ``UPDATE`` одной колонки: образ ``changed_cols = {rank}`` и один обратный дифф.
_REORDER_SQL: Final[LiteralString] = "update app.task set rank = %s where id = %s"


@register
class ReorderTask(Command):
    """Поставить задачу в её этапе сразу после названной задачи или в начало этапа."""

    client_id: ClientId = Field(description="Клиент задачи — адрес и рубеж видимости")
    task_id: uuid.UUID = Field(description="Задача, чьё место меняется")
    after_task_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Задача того же этапа, сразу после которой встанет эта. Не названа, не видна или "
            "стоит на другом этапе — задача встаёт в начало этапа"
        ),
    )

    class Meta(CommandMeta):
        name = "task.reorder"
        # Агент порядок не меняет (решение C4).
        surfaces = frozenset({"api"})
        # Общее с переносом право двигать карточки доски.
        capability = MOVE_CAPABILITY
        # Право сводится к capability целиком: финального рубежа у смены порядка нет.
        authorize = None
        # REVERSIBLE и это проверяемо: один UPDATE одной колонки, обратный дифф возвращает
        # ранг. Кнопки нет — субъект не клиент (докстрока модуля).
        reversibility = Reversibility.REVERSIBLE
        # Субъект — задача: строки ленты клиента у смены порядка нет (решение C3).
        subject = Subject("task", "task_id")
        # `required`: повторная доставка перетаскивания — одно действие, а не два.
        idempotency = "required"


@handles(ReorderTask)
async def reorder_task(command: ReorderTask, ctx: CommandContext) -> FeedFacts:
    """Прочитать этап, заблокировать его, перечитать задачу, записать ранг одним оператором."""
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(
        _CURRENT_STAGE_SQL, (str(command.task_id), str(command.client_id))
    )
    seen = await cursor.fetchone()
    if seen is None:
        raise CommandRejected(TASK_UNKNOWN)
    stage_id = uuid.UUID(str(seen[0]))

    await ctx.uow.execute(_STAGE_SQL, (str(stage_id),))
    cursor = await ctx.uow.execute(_TASK_SQL, (str(command.task_id), str(command.client_id)))
    task = await cursor.fetchone()
    if task is None:
        raise CommandRejected(TASK_UNKNOWN)
    if uuid.UUID(str(task[0])) != stage_id:
        raise CommandRejected(STAGE_CHANGED)

    rank = await rank_in_stage(
        ctx.uow, stage_id=stage_id, task_id=command.task_id, after_task_id=command.after_task_id
    )
    await ctx.uow.execute(_REORDER_SQL, (rank, str(command.task_id)))

    # Ранга в payload нет: его дом — `audit.change_log`, а наружу он не выходит вовсе.
    return FeedFacts(
        title=FEED_TITLE,
        payload={"task_id": str(command.task_id), "stage_id": str(stage_id)},
    )
