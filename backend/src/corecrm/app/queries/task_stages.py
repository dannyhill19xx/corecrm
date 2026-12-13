"""Состав этапов задач — единственное место, где этапы читаются для Экрана 43 (TASK-05).

Модуль отделён от :mod:`corecrm.app.tasks.stages` тем же разрезом, что ``queries/pipeline.py``
от ``app/deals/stages.py``: там чистые правила (название, перестановка рабочих, «последний
рабочий остаётся»), здесь — запрос к ``app.task_stage``. Запись — команды
``task_stage.init|create|rename|reorder|archive`` (план ``12.2-03``), а не этот модуль.

**Кэша нет, и это решение** — то же, что в ``queries/custom_fields.py`` и
``queries/pipeline.py``: «изменение применяется сразу» — свойство КОНСТРУКЦИИ, а не правильно
написанной инвалидации. Этапов у контура единицы, запрос идёт по ``(tenant_id, position)``.

**Счёт задач на этапе законен, а общий счёт списка — нет, и различие записывается здесь
(P10-05).** ``queries/clients.py`` запрещает счётчик любой формы у страницы списка: «12 из 40»
раскрывает объём невидимого (D-18). ``task_count`` на этот запрет не наступает: он считает не
«сколько всего», а «сколько ОТКРЫТЫХ задач ВИДНО спрашивающему на этом этапе» — знаменателя
«из N» у него нет. Поле называется существительным предмета, а не ``count``
(``tests/boundary/test_openapi_contract.py``).

**Открытые — потому что закрытые живут на финальном этапе вечно** (``0055``): «сколько задач на
этапе» у финального читало бы всю историю закрытий. Экран у финального числа не печатает
(``12.2-UI-SPEC`` § Экран 43: «финальный этап» на месте счёта), а сервер отвечает честным нулём
открытых — умолчания у поля нет.

**Скоуп видимости даётся JOIN'ом, а не вторым предикатом в Python** — дословно
``queries/pipeline.py``: ``join public.client`` под транзакцией спрашивающего есть скоуп;
невидимую карточку отсекает RESTRICTIVE-политика ``visibility`` ревизии ``0005`` до того, как
строка попадёт в агрегат. RLS ``app.task`` — только тенант (``0022``), поэтому без соединения с
карточкой менеджер увидел бы объём чужих задач. Проба срывом — у ``_STAGES_SQL``.

**Края считает сервер** (``can_move_up``/``can_move_down``, правило «нет обработчика — нет
кнопки», ``10-UI-SPEC § Экран 36``): у финального оба ложны — он неподвижен (решение B2); у
рабочего перед финальным «Ниже» ложно — рабочий не встаёт ниже финального; у первого рабочего
«Выше» ложно. Края — по ЖИВЫМ РАБОЧИМ: убранный этап и финальный краёв рабочим не задают.

**Версия состава — ОДНОЙ функцией с воронкой** (:func:`composition_version` из
``queries/pipeline.py``): открытая доска задач (план ``12.2-08``) сверяет её с вкладкой, и две
формулы одной строки разошлись бы на первом изменении формата. Версия — НЕ ключ кэша: она
ничего не инвалидирует и в чтении ни с чем не сверяется (узел
``test_the_version_is_the_pipeline_function_and_is_never_compared``).

Фильтрации по тенанту в ``where`` нет — её делает RLS. Дублировать предикат означало бы завести
второе место, где изоляция может разойтись с первым.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final, LiteralString
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.pipeline import composition_version

__all__ = ["TaskStageRow", "TaskStagesView", "composition_version", "task_stages"]


class TaskStageRow(BaseModel):
    """Живой этап задач глазами спрашивающего: счёт видимых открытых задач и края."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    position: int
    is_final: bool
    task_count: int
    can_move_up: bool
    can_move_down: bool


class TaskStagesView(BaseModel):
    """Живые этапы задач контура в порядке ``position`` и версия их состава."""

    model_config = ConfigDict(frozen=True)

    stages: list[TaskStageRow]
    composition_version: str


#: Версия состава — число живых этапов и ``max(updated_at)`` по ВСЕМ этапам контура: заведение,
#: переименование, перестановка и уборка двигают хотя бы одну из двух половин (все пять команд
#: ставят ``updated_at = now()`` тронутым строкам). Метки — часами базы, а не процесса.
_VERSION_SQL: Final[LiteralString] = """
select count(*) filter (where archived_at is null), max(updated_at)
  from app.task_stage
"""

#: Живые этапы со счётом ВИДИМЫХ ОТКРЫТЫХ задач и признаками краёв.
#:
#: ``order by position, id`` — тай-брейк ``id``, а не ``name``: переименование этапа не имеет
#: права менять порядок колонок доски. Ничьей в позициях не существует по построению
#: (уникальность ``task_stage_tenant_position_uq``).
#:
#: **Скоуп — внутреннее ``join public.client`` внутри скобок.** Задача попадает в
#: ``count(t.id)`` только вместе со СВОЕЙ карточкой, а карточку отсекает политика
#: ``visibility`` до соединения. Скобки несущие: ``s left join t join c`` без них читалось бы
#: как ``(s left join t) join c`` и выбрасывало бы этапы без задач целиком. Счёт — по
#: ``t.id``, а не по ``c.id``: при ``left join`` с карточкой невидимая карточка дала бы
#: ``null``, и ``count(c.id)`` оставался бы верным — проба ниже была бы слепа.
#:
#: **Проба срывом:** замена этого ``join public.client`` на ``left join`` немедленно
#: показывает менеджеру чужие числа — узел ``test_the_task_count_counts_only_open_tasks_the_
#: asker_sees`` отвечает 8 вместо 3.
#:
#: Края — оконными функциями ПО ЖИВЫМ РАБОЧИМ (``filter (where not s.is_final)``) после
#: группировки; у финального оба ложны.
_STAGES_SQL: Final[LiteralString] = """
select s.id, s.name, s.position, s.is_final,
       count(t.id),
       not s.is_final
         and s.position > min(s.position) filter (where not s.is_final) over (),
       not s.is_final
         and s.position < max(s.position) filter (where not s.is_final) over ()
  from app.task_stage as s
  left join (app.task as t
             join public.client as c
               on c.tenant_id = t.tenant_id and c.id = t.client_id)
    on t.tenant_id = s.tenant_id and t.stage_id = s.id and t.closed_at is null
 where s.archived_at is null
 group by s.id, s.name, s.position, s.is_final
 order by s.position, s.id
"""


async def task_stages(uow: UnitOfWork) -> TaskStagesView:
    """Живые этапы задач контура в порядке ``(position, id)`` и версия состава.

    Контур без этапов отвечает пустым списком, а не ``None``: этапы у контура продукта есть
    всегда (ревизия ``0055``, онбординг), и пустой ответ — честное отражение дефекта поставки,
    а не «записи нет».
    """
    cursor = await uow.execute(_VERSION_SQL)
    head = await cursor.fetchone()
    alive = 0 if head is None else int(head[0])
    changed_at: datetime | None = None if head is None else head[1]

    cursor = await uow.execute(_STAGES_SQL)
    rows = await cursor.fetchall()
    return TaskStagesView(
        stages=[
            TaskStageRow(
                id=UUID(str(row[0])),
                name=str(row[1]),
                position=int(row[2]),
                is_final=bool(row[3]),
                task_count=int(row[4]),
                can_move_up=bool(row[5]),
                can_move_down=bool(row[6]),
            )
            for row in rows
        ],
        composition_version=composition_version(alive, changed_at),
    )
