"""``task_stage.init`` — завести состав этапов задач контура целиком (TASK-05, решение B2).

**Зачем отдельная команда, когда есть ``task_stage.create``.** Новый этап встаёт перед
финальным, а у контура без этапов финального нет: заводить состав по одному значило бы либо
пускать «финального нет» законным промежуточным состоянием (и ``task.create`` / ``task.close``
отвечали бы «негде встать» между шагами), либо подавать финальность снаружи — а её правке
прикладная роль не выдана (``0055``: ``is_final`` неизменяем). Состав кладётся ОДНОЙ
транзакцией: полукомплекта не бывает. Читатели команды — онбординг нового контура и сид (план
``12.2-05``) и раздел ``[tasks] stages`` файла контура на контуре без этапов; живым контурам
этапы положила ревизия ``0055``.

**Только контуру без этапов.** Этапы уже есть (хотя бы убранный) — объявленный отказ
:data:`STAGES_EXIST`, а не молчание: проход онбординга читает его как «уже», а второй набор
поверх первого дал бы второй финальный этап (``task_stage_one_final_uq``) и две позиции на
слот. Проверка идёт под блокировкой строки контура — две доставки разными ключами по очереди.

**``subject = Subject("tenant", "contour_id")``** — форма ``tenant.set_*``: предмет команды —
состав контура, у него нет одного этапа-предмета. Поле называется ``contour_id``, а не
``tenant_id``, и это НЕ обход TENANT-04 (довод ``tenant_create.py`` дословно): аргумент тенант
не ВЫБИРАЕТ, а называет субъект, и субъект обязан совпасть с тенантом сессии — иное значение
отвергается :data:`FOREIGN_CONTOUR` до записи, а ``with check`` политики ``0055`` — второй рубеж.

**``irreversible``** — форма ``tenant.create``: обратный дифф для INSERT есть DELETE, а
``delete`` на ``app.task_stage`` прикладной роли не выдан; продуктовой компенсации у «завести
состав целиком» нет — финальный этап не убирается (решение B2). Агенту команда недостижима
дважды: поверхности ``agent`` нет, права ``task_stage:create`` у роли агента нет.

**``surfaces`` — только ``api``**, довод ``stage.create``: агент, умеющий завести этапы,
умеет переписать доску задач целиком.

**Строки ленты нет** — субъект не клиент; след полный: строка ``app.action_log`` и образы
вставки в ``audit.change_log`` (триггер ``zz_audit`` стоит на ``app.task_stage`` с ``0055``).
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import STAGE_NAME_MAX
from corecrm.app.tasks.stages import validate_task_stage_name

__all__ = [
    "FOREIGN_CONTOUR",
    "STAGES_EXIST",
    "STAGE_NAMES_REPEAT",
    "TOO_FEW_STAGES",
    "InitTaskStages",
    "init_task_stages",
]

#: Чужой контур. Объявленный отказ ДО записи, а не молчаливый отказ RLS.
FOREIGN_CONTOUR: Final = (
    "Этапы задач заводятся только своему контуру: идентификатор не совпадает с контуром сессии"
)

#: Этапы у контура уже есть. Проход онбординга читает этот текст как «уже» — по равенству.
STAGES_EXIST: Final = "Этапы задач у контура уже есть: их меняют по одному на вкладке «Этапы задач»"

#: Меньше двух имён. До финального нужен хотя бы один рабочий (решение B2): новой задаче
#: иначе некуда встать, а «на финальный» значит «закрыта».
TOO_FEW_STAGES: Final = "Этапов нужно не меньше двух: хотя бы один рабочий и последний — финальный"

#: Два одинаковых названия без учёта регистра — то же правило, что держит
#: ``task_stage_live_name_uq`` у живых этапов, сказанное до вставки и словами набора.
STAGE_NAMES_REPEAT: Final = (
    "В наборе два этапа с одним названием: они дали бы две неразличимые кнопки «Поднять этап»"
)

#: Строка контура под блокировкой: писатели состава этапов идут по очереди. Предиката по
#: тенанту нет — его делает RLS. ``for no key update``, а не ``for update``: проверка внешнего
#: ключа и ``app.assert_contour_alive`` (``0054``) берут ``for key share``, и ``for update``
#: остановил бы на время транзакции любую вставку контура со ссылкой на реестр (довод
#: ``pipeline_create.py``). Прикладной роли для неё выдан колоночный ``update (id)`` (``0047``).
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Любая строка этапа — живая или убранная: убранный этап свой слот не отпускает, и набор
#: поверх него упёрся бы в уникальность позиции.
_ANY_STAGE_SQL: Final[LiteralString] = "select 1 from app.task_stage limit 1"

#: Набор целиком одним оператором. Позиции ``1..N`` — порядок имён (``with ordinality``);
#: финальный — последний, и это решает база тем же оператором, а не цикл в процессе.
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.task_stage (id, tenant_id, name, position, is_final)"
    " select v.id, %s, v.name, v.position::int, v.position = %s"
    "   from unnest(%s::uuid[], %s::text[]) with ordinality as v(id, name, position)"
)


@register
class InitTaskStages(Command):
    """Завести состав этапов задач контура; последний этап — финальный."""

    #: Контур, которому заводится состав. Обязан совпасть с контуром сессии — довод в
    #: докстроке модуля.
    contour_id: UUID
    names: list[str] = Field(
        description=(
            f"Названия этапов по порядку, до {STAGE_NAME_MAX} знаков каждое; последний — финальный"
        )
    )

    class Meta(CommandMeta):
        name = "task_stage.init"
        surfaces = frozenset({"api"})
        capability = "task_stage:create"
        # Право сводится к capability целиком: состав этапов — настройка контура, у неё нет
        # ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"

    @field_validator("names")
    @classmethod
    def _names_are_a_stage_set(cls, value: list[str]) -> list[str]:
        """Набор — не меньше двух имён, каждое по правилу этапа, без повторов без учёта регистра.

        Возвращаются ОБРЕЗАННЫЕ имена (довод ``stage.create``: два имени, различающиеся только
        пробелами по краям, разошлись бы с частичной уникальностью ``lower(name)``). Отказ —
        ``ValueError``, и pydantic отдаёт его контрактом с именем поля (``422``).
        """
        if len(value) < 2:
            raise ValueError(TOO_FEW_STAGES)
        names = [validate_task_stage_name(name) for name in value]
        if len({name.lower() for name in names}) != len(names):
            raise ValueError(STAGE_NAMES_REPEAT)
        return names


@handles(InitTaskStages)
async def init_task_stages(command: InitTaskStages, ctx: CommandContext) -> FeedFacts:
    """Под блокировкой контура: этапов нет — положить набор целиком. Тенант — из актора."""
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_CONTOUR)

    await ctx.uow.execute(_LOCK_CONTOUR_SQL)
    cursor = await ctx.uow.execute(_ANY_STAGE_SQL)
    if await cursor.fetchone() is not None:
        raise CommandRejected(STAGES_EXIST)

    # Идентификаторы рождаются здесь, а не приходят снаружи: повтор доставки отвечает исходом
    # первой по ключу идемпотентности, и второго набора не создаёт.
    stage_ids = [str(uuid.uuid4()) for _ in command.names]
    await ctx.uow.execute(
        _INSERT_SQL,
        (str(ctx.actor.tenant), len(command.names), stage_ids, list(command.names)),
    )

    # Имён в payload нет: этапы переименовываемы, а журнал бессрочен (форма `stage.create`).
    return FeedFacts(
        title="Заведены этапы задач",
        payload={"contour_id": str(command.contour_id), "stage_ids": stage_ids},
    )
