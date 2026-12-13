"""``task_stage.reorder`` — «Выше»/«Ниже» у рабочего этапа задач: одно нажатие, одна команда.

Форма — ``stage_reorder.py`` целиком; отличия названы ниже.

**Порядок команда не подаёт — она его ЧИТАЕТ** (довод ``stage.reorder``): подпись — этап и
направление. Живые этапы читаются под блокировкой, чистое правило
:func:`corecrm.app.tasks.stages.reorder_working` считает новый порядок РАБОЧИХ, и ответ
пишется одним оператором — одна строка журнала, один обратный дифф.

**Финальный этап неподвижен** (решение B2): его слот последний всегда, поэтому вход правила —
только рабочие этапы, а финальный — отдельным аргументом. Отказы у этапов — двух родов края, и
каждый словом: финальный двигают — :data:`FINAL_STAGE_FIXED`; рабочий над финальным «вниз» —
:data:`NOT_BELOW_FINAL`; первый «вверх» — :data:`ALREADY_AT_THE_EDGE`. Кнопок у краёв на экране
нет (``can_move_*`` считает сервер), но путь мимо экрана существует.

**Ответ правила — ПОРЯДОК, а пишутся СЛОТЫ** (довод ``stage_reorder.py`` дословно):
уникальность ``(tenant_id, position)`` не частичная, убранный этап свой слот не отпускает, и
плотные ``1..N`` заняли бы слот убранного. k-й этап нового порядка встаёт в k-й по возрастанию
слот РАБОЧИХ — множество занятых позиций не меняется, слот финального не трогается.

**Отложенная проверка включается КОМАНДОЙ, а не ревизией** — довод ``stage_reorder.py``:
``task_stage_tenant_position_uq`` объявлен ``deferrable initially immediate`` (``0055``), обмен
одним оператором проходит и без рычага, но рычаг — объявление намерения транзакции, и ровно
там, где запись разбита на операторы (обратный дифф отката), он несущий.

**Замки — «контур, потом этапы»** (``12.2-RESEARCH`` Pattern 3): строка ``app.tenant`` своего
контура ``for no key update`` (писатели состава по очереди; совместимо с ``for key share``
живости ``0054``), затем живые этапы ``for update``. Тот же порядок у всех пяти команд состава.

**``reversible`` без ``@compensates``**: один ``UPDATE`` нескольких строк, обратный дифф
вернёт все позиции разом (``zz_audit`` на ``app.task_stage`` с ``0055``). Кнопки «Откатить» нет
— субъект не клиент; узел ``test_the_reverse_diff_of_one_reorder_restores_all_positions``
проверяет обратный дифф напрямую.

**``surfaces`` — только ``api``**: агент, умеющий переставить этапы, переставил бы смысл доски.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import Direction, StageInvariantError
from corecrm.app.tasks.stages import (
    ALREADY_AT_THE_EDGE,
    FINAL_STAGE_FIXED,
    NO_FINAL_STAGE,
    NOT_BELOW_FINAL,
    ORDER_HAS_A_REPEAT,
    STAGE_NOT_FOUND,
    WORKING_STAGE_NOT_IN_ORDER,
    reorder_working,
)

__all__ = [
    "ALREADY_AT_THE_EDGE",
    "FINAL_STAGE_FIXED",
    "NOT_BELOW_FINAL",
    "STAGE_NOT_FOUND",
    "ReorderTaskStage",
    "reorder_task_stage",
]

#: Отказы правила, которые значат «спрашивают не про этот контур», — наружу «Такой записи нет».
_NOT_IN_THIS_CONTOUR: Final = frozenset({WORKING_STAGE_NOT_IN_ORDER, ORDER_HAS_A_REPEAT})

#: Строка контура под блокировкой — довод у ``task_stage_init._LOCK_CONTOUR_SQL``.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Живые этапы В ТЕКУЩЕМ порядке, под блокировкой строк — вход чистого правила.
_LIVE_STAGES_SQL: Final[LiteralString] = (
    "select id, position, is_final from app.task_stage"
    " where archived_at is null order by position for update"
)

#: Рычаг отложенной проверки — внутри транзакции команды. Довод в докстроке.
_DEFER_SQL: Final[LiteralString] = "set constraints app.task_stage_tenant_position_uq deferred"

#: Полный набор пар одним оператором. ``s.position <> v.position`` сужает ЗАПИСЬ: строки, чья
#: позиция не изменилась, не получают ни ``updated_at``, ни образа в журнале. ``updated_at``
#: несущий — из него собрана версия состава (``queries/pipeline.composition_version``).
_REORDER_SQL: Final[LiteralString] = (
    "update app.task_stage as s set position = v.position, updated_at = now()"
    "  from unnest(%s::uuid[], %s::int[]) as v(id, position)"
    " where s.id = v.id and s.position <> v.position"
)


@register
class ReorderTaskStage(Command):
    """Сдвинуть рабочий этап задач на одну позицию выше или ниже."""

    stage_id: UUID
    direction: Direction

    class Meta(CommandMeta):
        name = "task_stage.reorder"
        surfaces = frozenset({"api"})
        capability = "task_stage:reorder"
        # Право сводится к capability целиком: состав этапов — настройка контура, у неё нет
        # ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("task_stage", "stage_id")
        idempotency = "required"


@handles(ReorderTaskStage)
async def reorder_task_stage(command: ReorderTaskStage, ctx: CommandContext) -> FeedFacts:
    """Контур → живые этапы под блокировкой → чистое правило → слоты одним оператором."""
    await ctx.uow.execute(_LOCK_CONTOUR_SQL)

    cursor = await ctx.uow.execute(_LIVE_STAGES_SQL)
    rows = await cursor.fetchall()
    if command.stage_id not in {UUID(str(row[0])) for row in rows}:
        # Чужой контур, убранный и несуществующий этап неразличимы снаружи: RLS отфильтровывает
        # чужую строку до `where`, а убранного нет среди живых.
        raise SubjectNotFound(STAGE_NOT_FOUND)
    finals = [UUID(str(row[0])) for row in rows if row[2]]
    if not finals:
        # Дефект поставки, а не отказ по вводу: финальный этап невыразимо убрать (`0055`).
        raise CommandRejected(NO_FINAL_STAGE)
    working = [UUID(str(row[0])) for row in rows if not row[2]]
    slots = [int(row[1]) for row in rows if not row[2]]

    try:
        pairs = reorder_working(working, command.stage_id, command.direction, final=finals[0])
    except StageInvariantError as refused:
        text = str(refused)
        if text in _NOT_IN_THIS_CONTOUR:
            raise SubjectNotFound(STAGE_NOT_FOUND) from refused
        raise CommandRejected(text) from refused

    # Порядок — от чистого правила; слоты — существующие позиции рабочих по возрастанию.
    assigned_ids = [str(stage_id) for stage_id, _ in pairs]
    assigned_positions = [slots[place - 1] for _, place in pairs]

    await ctx.uow.execute(_DEFER_SQL)
    await ctx.uow.execute(_REORDER_SQL, (assigned_ids, assigned_positions))

    # Позиций в payload нет: их дом — `audit.change_log` (довод `stage.reorder`).
    return FeedFacts(
        title="Порядок этапов задач изменён",
        payload={"stage_id": str(command.stage_id), "direction": command.direction},
    )
