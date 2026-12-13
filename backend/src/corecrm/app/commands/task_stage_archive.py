"""``task_stage.archive`` — убрать этап задач и перенести его задачи ОДНОЙ командой (TASK-05).

Форма — ``stage_archive.py`` целиком: подпись несёт приёмник, архив этапа и перенос задач —
одна транзакция шины и одна строка ``app.action_log`` (две строки дали бы два отката, и
откативший «убирание» получил бы этап обратно без задач). Убирание — архивация: ``delete`` на
``app.task_stage`` прикладной роли не выдан (``0055``), убранный этап свой слот не отпускает.
Отличия от стадий названы ниже.

## Порядок проверок — каждая имеет смысл только после предыдущей

1. этап виден (иначе :data:`STAGE_NOT_FOUND` в шине, «Такой записи нет» наружу — D-18);
2. этап не убран (иначе :data:`ALREADY_ARCHIVED` — повтор отвергается словом);
3. этап не финальный (иначе :data:`FINAL_NOT_ARCHIVABLE` — решение B2: финальный только
   переименовывается; схема держит то же ``check`` ``task_stage_final_not_archived``, но отказ
   обязан прийти объявленным словом, а не нарушением ограничения);
4. рабочих этапов больше одного — :func:`can_archive_working`, иначе
   :data:`LAST_WORKING_STAGE`: правило по МНОЖЕСТВУ строк, и его объясняет диалог Экрана 43;
5. задачи на этапе есть — приёмник обязателен (:data:`RECEIVER_REQUIRED`);
6. приёмник — рабочий этап: финальный закрыл бы задачи уборкой (:data:`RECEIVER_IS_FINAL`);
   сам убираемый, убранный, чужой и несуществующий — один текст :data:`RECEIVER_INVALID`
   (приёмник выбирается из списка того же экрана, и различать причины значило бы отвечать
   оракулом про чужие контуры).

## Задачи встают ПОСЛЕ последней задачи приёмника, сохраняя свой порядок

Выбор ``12.2-RESEARCH`` OQ 9 (рекомендация принята): ручной порядок приёмника — договорённость
команды, и уборка чужого этапа её не переписывает; «в начало» (C2) — правило ОДИНОЧНОГО
переноса. Ранг k-й задачи убираемого этапа (порядок ``rank, id``) — ``max(ранг приёмника) +
k``, у пустого приёмника ``0 + k``: целые прибавки к ``numeric`` точны, и ни один ранг
приёмника не переписывается. Перенос — ОДНИМ оператором (``row_number()`` над задачами этапа),
а не циклом: N задач — одно ``UPDATE`` и N образов под одним ``action_id``.

Переезжают ВСЕ задачи этапа, включая невидимые вызывающему: RLS ``app.task`` — только тенант
(``0022``), видимость даёт соединение с карточкой, а уборка этапа — настройка контура, а не
выборка администратора. Оставить невидимую задачу на убранном этапе значило бы уронить уборку
рубежом ``task_stage_live`` (или, без рубежа, спрятать задачу с доски молча).

## Порядок операторов несущий — сначала задачи, потом этап

Образы ``audit.change_log`` ложатся в порядке операторов, а обратный дифф применяется ``id
desc``. Задачи первыми — значит при откате этап оживает РАНЬШЕ, чем на него возвращаются
задачи; обратный порядок уронил бы откат немедленным рубежом ``task_stage_live`` (``0055``:
задача на убранном этапе). Узел ``test_the_reverse_diff_of_one_archive_returns_the_stage_and_
its_tasks`` проверяет именно это.

## Замки — «контур → убираемый → приёмник → задачи»

Строка ``app.tenant`` своего контура ``for no key update`` (писатели состава по очереди), затем
убираемый этап ``for update`` (с ним конфликтует ``for no key update`` переноса и постановки
задачи на этот этап — они ждут коммита и, проснувшись, видят этап убранным), затем приёмник
``for no key update`` (с ``for key share`` внешнего ключа задач не конфликтует), и только потом
строки задач — оператором переноса. Тот же порядок «этапы, потом задачи» у всех писателей
(``12.2-RESEARCH`` Pitfall 2): при обратном порядке перенос задачи, зашедший в чужую уборку,
дал бы ``40P01``. Узел пары двух соединений — план ``12.2-06``.

**``reversible``** — проверено, а не объявлено: обе таблицы под ``zz_audit`` (``0022``,
``0055``), обратный дифф вернёт и ``archived_at`` этапа, и ``stage_id``/``rank`` задач.
**``surfaces`` — только ``api``**: агент, умеющий убрать этап и перенести с него задачи,
переписал бы доску целиком. **Строки ленты нет** — субъект не клиент; след полный.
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
from corecrm.app.tasks.stages import (
    ALREADY_ARCHIVED,
    LAST_WORKING_STAGE,
    STAGE_NOT_FOUND,
    can_archive_working,
)

__all__ = [
    "ALREADY_ARCHIVED",
    "FINAL_NOT_ARCHIVABLE",
    "LAST_WORKING_STAGE",
    "RECEIVER_INVALID",
    "RECEIVER_IS_FINAL",
    "RECEIVER_REQUIRED",
    "STAGE_NOT_FOUND",
    "ArchiveTaskStage",
    "archive_task_stage",
]

#: Финальный этап не убирается (решение B2): у контура ровно один, и он последний.
FINAL_NOT_ARCHIVABLE: Final = "Финальный этап не убирается — его можно только переименовать"

#: Задачи на этапе есть, а приёмник не назван.
RECEIVER_REQUIRED: Final = "Выберите, куда перенести задачи"

#: Приёмник не годится: сам убираемый, убранный, чужой или несуществующий — один текст.
RECEIVER_INVALID: Final = "Этап-приёмник должен быть рабочим этапом и не тем, что убирается"

#: Приёмник — финальный этап: уборка закрыла бы задачи, а «сделано» говорит тот, кто делал.
RECEIVER_IS_FINAL: Final = (
    "Задачи нельзя перенести на финальный этап при уборке этапа: это закрыло бы их"
)

#: Строка контура под блокировкой — довод у ``task_stage_init._LOCK_CONTOUR_SQL``.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Убираемый этап ПОД блокировкой и перечитанный под ней.
_STAGE_SQL: Final[LiteralString] = (
    "select name, is_final, archived_at from app.task_stage where id = %s for update"
)

#: Живые рабочие этапы контура — счёт под блокировкой контура не устареет до конца транзакции.
_WORKING_COUNT_SQL: Final[LiteralString] = (
    "select count(*) from app.task_stage where not is_final and archived_at is null"
)

#: Задачи этапа — ВСЕ, без соединения с карточкой (довод в докстроке).
_TASK_COUNT_SQL: Final[LiteralString] = "select count(*) from app.task where stage_id = %s"

#: Приёмник под блокировкой ``for no key update``: конфликтует с уборкой приёмника другим
#: администратором и не конфликтует с ``for key share`` внешнего ключа задач.
_RECEIVER_SQL: Final[LiteralString] = (
    "select is_final, archived_at from app.task_stage where id = %s for no key update"
)

#: Первая половина — перенос задач ОДНИМ оператором: k-я задача этапа (``rank, id``) встаёт на
#: ``max(ранг приёмника) + k``. Довод формы — в докстроке.
_MOVE_TASKS_SQL: Final[LiteralString] = """
with moved as (
  select t.id, row_number() over (order by t.rank, t.id) as place
    from app.task as t
   where t.stage_id = %(removed)s
),
tail as (
  select coalesce(max(r.rank), 0) as rank
    from app.task as r
   where r.stage_id = %(receiver)s
)
update app.task as t
   set stage_id = %(receiver)s, rank = tail.rank + moved.place
  from moved, tail
 where t.id = moved.id
"""

#: Вторая половина — архив этапа, ПОСЛЕ задач (довод порядка — в докстроке). ``updated_at``
#: двигается: из него собрана версия состава.
_ARCHIVE_SQL: Final[LiteralString] = (
    "update app.task_stage set archived_at = now(), updated_at = now() where id = %s"
)


@register
class ArchiveTaskStage(Command):
    """Убрать этап задач; непустой — вместе с переносом задач на рабочий приёмник."""

    stage_id: UUID
    #: Этап-приёмник задач. Обязателен, когда на этапе есть задачи; у пустого допускается и
    #: проверяется так же, если назван.
    move_tasks_to: UUID | None = None

    class Meta(CommandMeta):
        name = "task_stage.archive"
        surfaces = frozenset({"api"})
        capability = "task_stage:archive"
        # Право сводится к capability целиком: состав этапов — настройка контура, у неё нет
        # ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("task_stage", "stage_id")
        idempotency = "required"


@handles(ArchiveTaskStage)
async def archive_task_stage(command: ArchiveTaskStage, ctx: CommandContext) -> FeedFacts:
    """Перенести задачи на приёмник и проставить ``archived_at`` — одной транзакцией."""
    await ctx.uow.execute(_LOCK_CONTOUR_SQL)

    cursor = await ctx.uow.execute(_STAGE_SQL, (str(command.stage_id),))
    stage = await cursor.fetchone()
    if stage is None:
        raise SubjectNotFound(STAGE_NOT_FOUND)
    name, is_final, archived_at = str(stage[0]), bool(stage[1]), stage[2]
    if archived_at is not None:
        raise CommandRejected(ALREADY_ARCHIVED)
    if is_final:
        raise CommandRejected(FINAL_NOT_ARCHIVABLE)

    cursor = await ctx.uow.execute(_WORKING_COUNT_SQL)
    working = await cursor.fetchone()
    if working is None or not can_archive_working(int(working[0])):
        raise CommandRejected(LAST_WORKING_STAGE)

    cursor = await ctx.uow.execute(_TASK_COUNT_SQL, (str(command.stage_id),))
    tasks = await cursor.fetchone()
    task_count = 0 if tasks is None else int(tasks[0])
    if task_count > 0 and command.move_tasks_to is None:
        raise CommandRejected(RECEIVER_REQUIRED)

    moved = 0
    if command.move_tasks_to is not None:
        if command.move_tasks_to == command.stage_id:
            raise CommandRejected(RECEIVER_INVALID)
        cursor = await ctx.uow.execute(_RECEIVER_SQL, (str(command.move_tasks_to),))
        receiver = await cursor.fetchone()
        if receiver is None or receiver[1] is not None:
            raise CommandRejected(RECEIVER_INVALID)
        if bool(receiver[0]):
            raise CommandRejected(RECEIVER_IS_FINAL)
        cursor = await ctx.uow.execute(
            _MOVE_TASKS_SQL,
            {"removed": str(command.stage_id), "receiver": str(command.move_tasks_to)},
        )
        # Число — из `rowcount` САМОГО переноса, а не вторым `count(*)`: второй запрос — второй
        # снимок, и на границе он разошёлся бы с первым (довод `stage.archive`).
        moved = max(int(cursor.rowcount), 0)

    await ctx.uow.execute(_ARCHIVE_SQL, (str(command.stage_id),))

    # Число перенесённых — счёт НАБЛЮДЁННОГО; имени этапа в payload нет — этапы
    # переименовываемы, а журнал бессрочен.
    return FeedFacts(
        title=f"Этап «{name}» убран",
        payload={
            "stage_id": str(command.stage_id),
            "move_tasks_to": None if command.move_tasks_to is None else str(command.move_tasks_to),
            "moved_tasks": moved,
        },
    )
