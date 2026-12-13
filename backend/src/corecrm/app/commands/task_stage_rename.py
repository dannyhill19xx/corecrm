"""``task_stage.rename`` — переименовать этап задач, в том числе финальный (TASK-05, B2, B5).

**Команды переименования у стадий сделок нет, и это решение, а не пробел** (решение B5): у
этапов задач она есть потому, что финальный этап нельзя убрать и завести заново — его можно
только переименовать (решение B2), а «убрать и завести» у рабочего этапа стоило бы переноса
всех его задач. Аналога в дереве нет; форма — ``stage_create.py`` (конфликт имени по ИМЕНИ
констрейнта) и ``pipeline_create.py`` (замок контура).

**Место этапа не меняется.** Пишется ``name`` и ``updated_at``; позиция и финальность не
трогаются (``is_final`` правке прикладной роли не выдан, ``0055``). ``updated_at = now()``
несущий: из него собрана версия состава (``queries/pipeline.composition_version``), и
открытая доска замечает переименование только по ней.

**Имя занято среди ЖИВЫХ без учёта регистра** — :data:`NAME_TAKEN` по констрейнту
``task_stage_live_name_uq``. Своё же имя другим регистром законно: индекс сравнивает строку с
самой собой. Убранный этап имя отпускает (индекс частичный).

**Убранный этап не переименовывается** — :data:`ALREADY_ARCHIVED` словом, а не молчанием: его
нет ни на доске, ни на вкладке, и правка его имени была бы пустым действием в бессрочном
журнале. Нет и чужое — ``SubjectNotFound`` (:data:`STAGE_NOT_FOUND` в шине, «Такой записи нет»
наружу, D-18): RLS отфильтровывает чужую строку до ``where``.

**``reversible`` без ``@compensates``.** Один ``UPDATE`` одной строки; обратное к ``op = 'U'``
— возврат прежних ``name`` и ``updated_at`` из ``audit.change_log`` (``zz_audit`` стоит на
``app.task_stage`` с ``0055``). Колоночный ``update (name, …, updated_at)`` прикладной роли
выдан ревизией ``0055``. Кнопки «Откатить» у действия нет — субъект не клиент
(``action_revert``: откат через HTTP знает только клиентов), и узел
``test_the_reverse_diff_of_one_rename_restores_the_name`` проверяет обратный дифф напрямую.

**``surfaces`` — только ``api``**, довод ``stage.create``. **Строки ленты нет** — субъект не
клиент; след полный: строка ``action_log`` и образ строки этапа.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import (
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    constraint_name_of,
    handles,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import STAGE_NAME_MAX
from corecrm.app.tasks.stages import (
    ALREADY_ARCHIVED,
    NAME_TAKEN,
    STAGE_NOT_FOUND,
    validate_task_stage_name,
)

__all__ = [
    "ALREADY_ARCHIVED",
    "NAME_TAKEN",
    "STAGE_NOT_FOUND",
    "RenameTaskStage",
    "rename_task_stage",
]

#: Строка контура под блокировкой — довод у ``task_stage_init._LOCK_CONTOUR_SQL``.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Этап под блокировкой и перечитанный под ней: до блокировки контура его мог убрать другой
#: администратор.
_STAGE_SQL: Final[LiteralString] = "select archived_at from app.task_stage where id = %s for update"

_RENAME_SQL: Final[LiteralString] = (
    "update app.task_stage set name = %s, updated_at = now() where id = %s"
)


@register
class RenameTaskStage(Command):
    """Переименовать этап задач; место и финальность не меняются."""

    stage_id: UUID
    name: str = Field(description=f"Новое название этапа по-русски, до {STAGE_NAME_MAX} знаков")

    class Meta(CommandMeta):
        name = "task_stage.rename"
        surfaces = frozenset({"api"})
        capability = "task_stage:rename"
        # Право сводится к capability целиком: состав этапов — настройка контура, у неё нет
        # ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("task_stage", "stage_id")
        idempotency = "required"

    @field_validator("name")
    @classmethod
    def _name_is_a_task_stage_name(cls, value: str) -> str:
        """Правило — общее с доской сделок, слова — этапа; возвращается ОБРЕЗАННОЕ."""
        return validate_task_stage_name(value)


@handles(RenameTaskStage)
async def rename_task_stage(command: RenameTaskStage, ctx: CommandContext) -> FeedFacts:
    """Контур → этап под блокировкой → одно ``UPDATE`` имени."""
    await ctx.uow.execute(_LOCK_CONTOUR_SQL)

    cursor = await ctx.uow.execute(_STAGE_SQL, (str(command.stage_id),))
    stage = await cursor.fetchone()
    if stage is None:
        raise SubjectNotFound(STAGE_NOT_FOUND)
    if stage[0] is not None:
        raise CommandRejected(ALREADY_ARCHIVED)

    try:
        await ctx.uow.execute(_RENAME_SQL, (command.name, str(command.stage_id)))
    except Exception as conflict:
        if constraint_name_of(conflict) == "task_stage_live_name_uq":
            raise CommandRejected(NAME_TAKEN) from conflict
        raise

    # Ни прежнего, ни нового имени в payload нет: их дом — образ строки в `audit.change_log`.
    return FeedFacts(
        title=f"Этап переименован в «{command.name}»",
        payload={"stage_id": str(command.stage_id)},
    )
