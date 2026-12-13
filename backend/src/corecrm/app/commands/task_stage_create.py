"""``task_stage.create`` — завести этап задач; он встанет последним среди рабочих (TASK-05).

**Заводит администратор в интерфейсе** (решение B1), путь — шина команд, как у
``stage.create``: строка ``action_log``, образы ``audit.change_log``, право
``task_stage:create`` (ревизия ``0055`` и ``DEFAULT_ROLES`` — только ``ADMIN``).

**Новый этап встаёт ПОСЛЕДНИМ среди рабочих, а не последним вообще.** Финальный этап всегда
последний (решение B2), поэтому вставка «в конец» поставила бы рабочий этап ниже финального.
Команда пишет ДВА оператора: финальный этап уходит на ``max(position) + 1``, новый встаёт на
его прежнее место.

**Почему «сначала финальный, потом вставка», а не ``set constraints … deferred``** (выбор
``12.2-PATTERNS`` факт 17). Уникальность ``(tenant_id, position)`` объявлена ``deferrable
initially immediate``, и отложить её можно. Но при этом порядке ни один оператор не проходит
через совпавшие позиции: финальный уходит в СВОБОДНЫЙ слот, вставка занимает освободившийся.
Рычаг отложенности был бы объявлением намерения без предмета, а немедленная проверка
оставляет всплытие констрейнта у того оператора, который его вызвал (довод
``stage_reorder.py``: «откладывает только тот, кто попросил»).

**Позиция считается по ВСЕМ строкам контура, включая убранные:** уникальность позиции не
частичная, убранный этап свой слот не отпускает. Финальный при этом и так стоит на максимуме
(каждое заведение уводит его на ``max + 1``, перестановка его не двигает), но команда
полагается на счёт, а не на это наблюдение. Оба числа читаются под блокировкой строки контура:
писатели состава этапов (``task_stage.init|create|rename|reorder|archive``) идут по очереди, и
окно между чтением и записью закрыто блокировкой, а не надеждой на read committed.

**``compensatable``, а не ``reversible``** — довод ``stage.create`` дословно: обратный дифф
для INSERT есть DELETE, а ``delete`` на ``app.task_stage`` прикладной роли не выдан
(``0055``); удалённый этап осиротил бы before-образы задач, а откат бессрочен (D-15).
Компенсация продуктовая — ``task_stage.archive``; хука ``@compensates`` НЕТ намеренно, и узел
``test_the_create_is_compensated_by_the_archive_command_and_not_by_a_delete`` держит обе
половины.

**``surfaces`` — только ``api``**, довод ``stage.create``: агент, умеющий завести этап и
перенести туда задачу, обошёл бы любую проверку состава доски.

**Строки ленты нет** — субъект не клиент; след полный: строка ``action_log`` и два образа
(сдвиг финального и вставка) под одним ``action_id``.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, constraint_name_of, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import STAGE_NAME_MAX
from corecrm.app.tasks.stages import NAME_TAKEN, validate_task_stage_name

__all__ = [
    "NAME_TAKEN",
    "NO_FINAL_STAGE_TO_PRECEDE",
    "POSITION_CLASH",
    "CreateTaskStage",
    "create_task_stage",
]

#: Всплытие уникальности позиции — ДЕФЕКТ, и текст обязан это говорить, а не притворяться
#: отказом по вводу: позиция снаружи не подаётся, а считается под блокировкой.
POSITION_CLASH: Final = (
    "Позиции этапов разошлись: заведение этапа задело занятую позицию, хотя позиция "
    "считается в базе под блокировкой"
)

#: У контура нет финального этапа — новому этапу не перед чем встать. Дефект поставки, а не
#: отказ по вводу: состав кладёт ``task_stage.init`` (онбординг) или ревизия ``0055``.
NO_FINAL_STAGE_TO_PRECEDE: Final = (
    "У контура нет финального этапа задач: новый этап встаёт перед ним — сначала нужен набор "
    "этапов целиком"
)

#: Строка контура под блокировкой — довод у ``task_stage_init._LOCK_CONTOUR_SQL``.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Финальный этап под блокировкой строки: его позиция сейчас переедет.
_FINAL_SQL: Final[LiteralString] = (
    "select id, position from app.task_stage where is_final for update"
)

#: Наибольшая позиция по ВСЕМ строкам контура, включая убранные (довод в докстроке).
_TOP_SQL: Final[LiteralString] = "select max(position) from app.task_stage"

#: Первый оператор: финальный — в свободный слот. ``updated_at`` двигается: из него собрана
#: версия состава (``queries/pipeline.composition_version``), и открытая доска замечает
#: перестройку только по ней.
_MOVE_FINAL_SQL: Final[LiteralString] = (
    "update app.task_stage set position = %s, updated_at = now() where id = %s"
)

#: Второй оператор: новый этап — на прежнее место финального.
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.task_stage (id, tenant_id, name, position) values (%s, %s, %s, %s)"
)


@register
class CreateTaskStage(Command):
    """Завести этап задач; он встанет последним среди рабочих, перед финальным."""

    #: Идентификатор приходит снаружи — довод ``stage.create``: без него субъект действия
    #: неизвестен до вставки, а повтор доставки создал бы второй этап.
    stage_id: UUID
    name: str = Field(description=f"Название этапа по-русски, до {STAGE_NAME_MAX} знаков")

    class Meta(CommandMeta):
        name = "task_stage.create"
        surfaces = frozenset({"api"})
        capability = "task_stage:create"
        # Право сводится к capability целиком: состав этапов — настройка контура, у неё нет
        # ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("task_stage", "stage_id")
        idempotency = "required"

    @field_validator("name")
    @classmethod
    def _name_is_a_task_stage_name(cls, value: str) -> str:
        """Правило — общее с доской сделок, слова — этапа; возвращается ОБРЕЗАННОЕ."""
        return validate_task_stage_name(value)


@handles(CreateTaskStage)
async def create_task_stage(command: CreateTaskStage, ctx: CommandContext) -> FeedFacts:
    """Контур → финальный под блокировкой → финальный на ``max + 1`` → вставка на его место."""
    await ctx.uow.execute(_LOCK_CONTOUR_SQL)

    cursor = await ctx.uow.execute(_FINAL_SQL)
    final = await cursor.fetchone()
    if final is None:
        raise CommandRejected(NO_FINAL_STAGE_TO_PRECEDE)
    final_id, final_position = str(final[0]), int(final[1])

    cursor = await ctx.uow.execute(_TOP_SQL)
    top = await cursor.fetchone()
    highest = final_position if top is None or top[0] is None else int(top[0])

    try:
        await ctx.uow.execute(_MOVE_FINAL_SQL, (highest + 1, final_id))
        await ctx.uow.execute(
            _INSERT_SQL,
            (str(command.stage_id), str(ctx.actor.tenant), command.name, final_position),
        )
    except Exception as conflict:
        # Конфликт читается по ИМЕНИ констрейнта (`0055` объявляет имена списком), а не по
        # тексту драйвера. Отказ откатывает и сдвиг финального: транзакция шины одна.
        constraint = constraint_name_of(conflict)
        if constraint == "task_stage_live_name_uq":
            raise CommandRejected(NAME_TAKEN) from conflict
        if constraint == "task_stage_tenant_position_uq":
            raise CommandRejected(POSITION_CLASH) from conflict
        raise

    # Имени в payload нет: этапы переименовываемы, а журнал бессрочен (форма `stage.create`).
    return FeedFacts(
        title=f"Заведён этап «{command.name}»",
        payload={"stage_id": str(command.stage_id), "final_stage_id": final_id},
    )
