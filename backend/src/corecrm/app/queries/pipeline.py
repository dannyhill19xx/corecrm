"""Состав воронки — единственное место, где стадии читаются (DEAL-02).

Модуль отделён от :mod:`corecrm.app.deals.stages` тем же разрезом, что
``queries/custom_fields.py`` от ``app/custom_fields.py``: там чистые правила
(название, перестановка, инвариант «последняя остаётся»), здесь — запрос к
``app.stage``. Слить их означало бы, что каждый тест формы порядка платит
контейнером с PostgreSQL.

**Кэша нет, и это решение** — то же, что принято в ``queries/custom_fields.py``
(строки 8–15), и по той же причине. ``DEAL-02`` звучит как «изменение
применяется сразу», а кэш — это ровно тот механизм, который это требование
нарушает, если инвалидация где-нибудь не сработает. Запрос идёт по
``stage_tenant_pipeline_position_uq``, стадий у воронки единицы, и «сразу»
становится свойством КОНСТРУКЦИИ, а не свойством правильно написанной
инвалидации. Прибор на открытой доске — план ``10-22``; здесь его нечем
сорвать, потому что инвалидировать нечего.

**Счёт сделок на стадии законен, а общий счёт списка — нет, и различие
записывается здесь, а не только в контракте (P10-05).** ``queries/clients.py``
(строки 108–116) запрещает счётчик любой формы у страницы списка: «12 из 40»
раскрывает объём невидимого (D-18). ``deal_count`` на этот запрет не
наступает, потому что считает не «сколько всего», а «сколько ВИДНО
спрашивающему на этой стадии» — наименьший ответ на вопрос стадии, и число,
которое он уже видит карточками на доске. Знаменателя «из N» у него нет и не
будет; поле называется существительным предмета, а не ``count``
(``tests/boundary/test_openapi_contract.py``).

**Скоуп видимости даётся JOIN'ом, а не вторым предикатом в Python** — дословно
``queries/agent_metrics.py``: ``join public.client`` под транзакцией
спрашивающего есть скоуп; невидимую карточку отсекает RESTRICTIVE-политика
``visibility`` ревизии ``0005`` ДО того, как строка попадёт в агрегат. Проба
срывом стоит на этом соединении — см. комментарий у ``_STAGES_SQL``.

**``pipeline_version`` — НЕ ключ кэша.** Он ничего не инвалидирует и ни с чем в
чтении не сверяется: он только позволяет открытой доске заметить, что состав
сменился (P10-15), и перечитать его тем же запросом. Как только его начнут
сверять ради экономии запроса, вернётся та инвалидация, от которой абзац выше
отказался письменно. Узел
``test_the_version_is_not_compared_anywhere_in_the_reading`` держит это
разбором дерева, а не докстрокой.

Фильтрации по тенанту в ``where`` нет — её делает RLS. Дублировать предикат
означало бы завести второе место, где изоляция может разойтись с первым.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final, LiteralString
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork

__all__ = ["PipelineView", "StageRow", "composition_version", "pipeline_stages"]


class StageRow(BaseModel):
    """Стадия воронки как её видит спрашивающий: счёт видимых сделок и края."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    position: int
    deal_count: int
    can_move_up: bool
    can_move_down: bool
    archived_at: datetime | None


class PipelineView(BaseModel):
    """Воронка и её стадии в порядке ``position``."""

    model_config = ConfigDict(frozen=True)

    pipeline_id: UUID
    name: str
    stages: list[StageRow]
    pipeline_version: str


#: Живая воронка тенанта и версия её состава ОДНОЙ строкой.
#:
#: Воронка у тенанта одна (решение 1 владельца), но схема заложена под многие:
#: ``order by position, id`` и ``limit 1`` отвечают детерминированно и тогда,
#: когда вторая станет строкой.
#:
#: Версия — число живых стадий и ``max(updated_at)`` по ВСЕМ стадиям воронки:
#: заведение, перестановка (``updated_at = now()`` в ``stage.reorder``) и
#: архивация меняют хотя бы одну из двух половин. Считается в базе, а не в
#: процессе: метки времени приезжают часами базы, и второй источник времени
#: разошёлся бы с ними на границе секунды.
_PIPELINE_SQL: Final[LiteralString] = """
select p.id, p.name,
       count(s.id) filter (where s.archived_at is null),
       max(s.updated_at)
  from app.pipeline as p
  left join app.stage as s
    on s.tenant_id = p.tenant_id and s.pipeline_id = p.id
 where p.archived_at is null
 group by p.id, p.name, p.position
 order by p.position, p.id
 limit 1
"""

#: Стадии воронки со счётом ВИДИМЫХ сделок и признаками краёв.
#:
#: ``order by position, id`` — тай-брейк ``id``, а не ``name``: переименование
#: стадии не имеет права менять порядок колонок доски (``app/deals/stages.py``,
#: «почему у стадии нет машинного ключа»). Ничьей в позициях не существует по
#: построению, тай-брейк здесь — форма, а не решение.
#:
#: **Скоуп — внутреннее ``join public.client`` внутри скобок.** Сделка
#: попадает в ``count(d.id)`` только вместе со СВОЕЙ карточкой, а карточку
#: отсекает политика ``visibility`` до соединения. Скобки несущие: ``s left join
#: d join c`` без них читалось бы как ``(s left join d) join c`` и выбрасывало
#: бы стадии без сделок целиком. Счёт идёт по ``d.id``, а не по ``c.id``,
#: намеренно: при ``left join`` с карточкой невидимая карточка даёт ``null`` и
#: ``count(c.id)`` оставался бы верным — то есть проба ниже была бы слепа.
#:
#: **Проба срывом:** замена этого ``join public.client`` на ``left join``
#: немедленно показывает менеджеру чужие числа — узел
#: ``test_the_deal_count_counts_only_what_the_asker_sees`` отвечает 8 вместо 3.
#:
#: Края считаются оконными функциями ПО ЖИВЫМ (``filter (where archived_at is
#: null)``), и отдаются булевыми: правило экрана — «нет обработчика — нет и
#: кнопки», а не «кнопка есть и погашена» (``10-UI-SPEC § Экран 36``).
#: У архивированной строки оба края ложны: двигать её некуда.
_STAGES_SQL: Final[LiteralString] = """
select s.id, s.name, s.position, s.archived_at,
       count(d.id),
       s.archived_at is null
         and s.position > min(s.position) filter (where s.archived_at is null) over (),
       s.archived_at is null
         and s.position < max(s.position) filter (where s.archived_at is null) over ()
  from app.stage as s
  left join (app.deal as d
             join public.client as c
               on c.tenant_id = d.tenant_id and c.id = d.client_id)
    on d.tenant_id = s.tenant_id and d.stage_id = s.id
 where s.pipeline_id = %s
 group by s.id, s.name, s.position, s.archived_at
 order by s.position, s.id
"""

#: Архивированные не отдаются: они ушли с доски и из меню «Перенести на
#: стадию». Их идентификаторы остаются в before-образах сделок — там их и
#: читает откат.
_ALIVE_SQL: Final[LiteralString] = _STAGES_SQL.replace(
    "where s.pipeline_id = %s", "where s.pipeline_id = %s and s.archived_at is null"
)


def composition_version(alive: int, changed_at: datetime | None) -> str:
    """Строка версии состава: ``{живых}:{max(updated_at)}``.

    Одна функция на ДВА чтения — состав (здесь) и доску (``queries/deals.py``):
    открытая доска сверяет версию с Экраном 36, и две формулы одной строки
    разошлись бы на первом же изменении формата.
    """
    return f"{alive}:{'' if changed_at is None else changed_at.isoformat()}"


async def pipeline_stages(
    uow: UnitOfWork, *, include_archived: bool = False
) -> PipelineView | None:
    """Живая воронка тенанта и её стадии в порядке ``(position, id)``.

    ``None`` — воронки у тенанта нет. Это состояние контура до ``corecrm
    pipeline init``, а не запись, и граница API отвечает на него тем же
    ``404``, что и на всё остальное.

    ``include_archived`` нужен диалогу «Убрать стадию» и команде архивации —
    отличить «стадии нет» от «стадия уже архивирована»: два разных ответа на два
    разных состояния честнее одного «нет такой стадии».
    """
    cursor = await uow.execute(_PIPELINE_SQL)
    head = await cursor.fetchone()
    if head is None:
        return None
    pipeline_id = UUID(str(head[0]))
    alive_count = int(head[2])
    changed_at: datetime | None = head[3]
    version = composition_version(alive_count, changed_at)

    cursor = await uow.execute(_STAGES_SQL if include_archived else _ALIVE_SQL, (str(pipeline_id),))
    rows = await cursor.fetchall()
    return PipelineView(
        pipeline_id=pipeline_id,
        name=str(head[1]),
        stages=[
            StageRow(
                id=UUID(str(row[0])),
                name=str(row[1]),
                position=int(row[2]),
                archived_at=row[3],
                deal_count=int(row[4]),
                can_move_up=bool(row[5]),
                can_move_down=bool(row[6]),
            )
            for row in rows
        ],
        pipeline_version=version,
    )
