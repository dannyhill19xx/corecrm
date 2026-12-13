"""Кто правил поверх откатываемого действия — **одним** запросом (D-13).

`01-RESEARCH § Pattern 3` задаёт форму дословно: взять строки `audit.change_log`
откатываемого действия, определить границу по максимальному `id`, найти более
поздние изменения тех же строк и оставить те, у которых наборы изменённых колонок
**пересекаются**. Пересечение массивов (`&&`) — работа планировщика, а не диффа в
Python: под него в ревизии `0004` заведён GIN-индекс `change_log_changed_cols_gin`,
и на бессрочном журнале (D-15) это разница между индексным доступом и полным
проходом.

**Почему конфликт ищется по `changed_cols`, а не по ключам `before`/`after`.**
План `01-08` вырезал из `changed_cols` бухгалтерские колонки (`updated_at`,
`last_login_at`) ровно затем, чтобы этот запрос работал: `updated_at` меняется при
каждой правке, поэтому пересечение по ключам образов было бы непустым **всегда**,
когда поверх действия была хоть одна правка любого поля. Экран 5 показывался бы на
каждом откате, а `force=true` стал бы рефлексом — то есть гейт превратился бы в
rubber-stamping, прямо запрещённый anti-feature. Образы при этом по-прежнему
содержат бухгалтерские колонки: откат обязан уметь восстановить строку целиком.

**Строка сопоставляется по `pk`, а не только по `row_id`.** У таблиц с составным
первичным ключом (`app.role_capability`) `row_id` пуст по построению — триггер
заполняет его только при одноколоночном ключе (план `01-08`). Сравнение по одному
`row_id` склеило бы **все** строки такой таблицы в одну (`NULL is not distinct from
NULL`), то есть выдало бы ложные конфликты. Поэтому условий два: `row_id` (ради
индекса `change_log_tenant_row_idx`) и `pk` (ради корректности).

**Соединение с журналом действий — LEFT, а не INNER.** Исследование пишет
`join app.action_log`, но изменение, пришедшее мимо шины (прямой SQL, скрипт
починки данных, миграция), имеет `action_id IS NULL` — и это ровно тот случай,
ради которого слой 2 существует. При внутреннем соединении такой конфликт исчез бы
из выдачи, и откат затёр бы его **молча**: пользователь увидел бы «конфликтов нет»
там, где строку правили в обход продукта. Актор у такой правки неизвестен, и
интерфейс обязан сказать это словом, а не выдать её за действие человека.

**Границы видимости.** `audit.change_log` и `app.action_log` закрыты только
тенант-политикой: политики видимости на журнале нет и быть не может (журнал знает
о записи больше, чем сама запись, и переживает её). Поэтому проверку «субъект
действия виден спрашивающему» делает :func:`revert_target` — до того, как кто-либо
увидит содержимое конфликтов.

**`value_now` строки задачи разрешается здесь, в запросе, а не в Python и не в
интерфейсе** (план `12.2-08`, задача Б UI-SPEC, PATTERNS § 0 факт 6). Экран 5
печатает «что там сейчас» как есть, а образ переноса задачи несёт `rank` — число
ручного порядка, которое человеку не говорит ничего, — и `stage_id` — uuid этапа.
Для `app.task` ключ `stage_id` отдаётся ИМЕНЕМ этапа (`app.task_stage` по
`(tenant_id, id)` строки изменения), а ключ `rank` опускается; колонка `rank`
остаётся в `overlapping_cols`: что затрёт откат, человек видит, числа — нет. Выбор
места назван: соединение в том же запросе читает этап той же транзакцией и под той
же RLS, что сам журнал, без второго запроса и без разбора uuid в приложении;
постобработка в Python отдала бы наружу то же самое ценой второго обхода. Конфликт
классифицирует сервер, подписывает — клиент (`REVERT_FIELD_LABELS`, ключи
`app.task.*`). Остальные таблицы — как были: `stage_id` СДЕЛКИ приезжает
идентификатором (остаток `10-10` п. 2, `D-12.2-09`).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import ActionId

__all__ = [
    "RevertConflict",
    "RevertTarget",
    "revert_conflicts",
    "revert_target",
]


class RevertConflict(BaseModel):
    """Одно изменение, сделанное ПОВЕРХ откатываемого действия.

    Ровно то, что рисует Экран 5: какое поле, кто правил, когда и что там сейчас.
    """

    model_config = ConfigDict(frozen=True)

    #: Номер строки журнала изменений. Технический идентификатор, но он же —
    #: единственный способ сослаться на конкретное изменение при разборе.
    conflicting_change_id: int

    #: `None` — изменение пришло мимо шины команд (прямой SQL, миграция).
    conflicting_action_id: int | None

    actor_kind: str | None
    actor_id: uuid.UUID | None

    #: Имя человека. `None` — либо актор системный, либо правка мимо шины.
    display_name: str | None

    #: Когда правили. Для правки мимо шины — момент самой транзакции.
    changed_at: datetime | None

    table_name: str
    row_id: uuid.UUID | None

    #: Пересечение наборов изменённых колонок. Непусто по построению запроса.
    overlapping_cols: list[str]

    #: Значения тех же колонок после чужой правки — «что там сейчас». У строки
    #: задачи (`app.task`) этап — ИМЕНЕМ, а ранга нет вовсе (`_CONFLICTS_SQL`).
    value_now: dict[str, Any] | None


class RevertTarget(BaseModel):
    """Действие, которое просят откатить, — до всякого применения.

    Модель существует отдельно от строки журнала намеренно: наружу из неё выходит
    только то, что нужно решению «можно ли откатывать», и ни `params`, ни ключ
    идемпотентности сюда не попадают.
    """

    model_config = ConfigDict(frozen=True)

    action_id: int
    command: str
    subject_kind: str | None
    subject_id: uuid.UUID | None
    reversibility: str | None
    outcome: str
    undone_by: int | None

    #: Виден ли субъект действия спрашивающему. Считается **обычным чтением**
    #: доменной таблицы: RESTRICTIVE-политика отсекает невидимое до того, как
    #: строку увидит `where`, поэтому «нет» и «не видно» неразличимы по
    #: построению, а не по дисциплине автора запроса (D-18, правило 4).
    subject_visible: bool


#: Строка журнала действий плюс видимость её субъекта.
#:
#: Проверка видимости выражена `exists`-подзапросами по виду субъекта, а не одним
#: `join`: у действий разных видов разные доменные таблицы, и «клиента нет» не
#: должно означать «человека нет». Архивные карточки из проверки НЕ исключаются —
#: `archived_at` фильтруют поверхности чтения, а не политика, и откат архивации
#: обязан находить свою запись (иначе убранная карточка становится недостижимой
#: навсегда).
_TARGET_SQL: Final[LiteralString] = """
select a.id,
       a.command,
       a.subject_kind,
       a.subject_id,
       a.reversibility,
       a.outcome,
       a.undone_by,
       case a.subject_kind
         when 'client' then exists (select 1 from public.client c where c.id = a.subject_id)
         when 'user'   then exists (select 1 from app.app_user u where u.id = a.subject_id)
         else false
       end as subject_visible
  from app.action_log a
 where a.id = %(action_id)s
"""

#: То же самое со строчной блокировкой: два одновременных отката одного действия
#: обязаны сериализоваться, иначе оба увидят `undone_by is null` (`T-01-14-06`).
#: Блокировка берётся ТОЛЬКО обработчиком команды: поверхности чтения нужен ответ
#: «видно ли действие», а не право его менять.
_LOCK_SQL: Final[LiteralString] = _TARGET_SQL + "\n for update of a\n"

#: Обнаружение конфликта. Форма — `01-RESEARCH § Pattern 3`, с тремя правками,
#: разобранными в докстроке модуля: `pk` в сопоставлении строк, LEFT JOIN на
#: журнал действий и отдельная ветка для строк, которые действие ВСТАВИЛО или
#: УДАЛИЛО целиком.
#:
#: У строк `op = 'I'` и `op = 'D'` набор `changed_cols` пуст по построению
#: (образ снимается целиком), поэтому пересечение массивов для них всегда ложно.
#: Без отдельной ветки откат добавления заметки, текст которой потом правил
#: коллега, унёс бы чужую правку молча — то есть ровно то, против чего D-13.
#:
#: **Строка задачи (`board.projected`) — имя этапа и без ранга** (план `12.2-08`,
#: довод в докстроке модуля). Признак — по ТАБЛИЦЕ, а не по команде, как у
#: проекции ленты (`history_feed._ITEM_COLUMNS`): лента прячет колонки целиком,
#: и фильтр по таблице унёс бы строку `client_id` объединения, а здесь ни одна
#: колонка из `overlapping_cols` не исчезает — `value_now` теряет только ранг,
#: который не значит для человека ничего ни в одном действии. Приведение к `uuid` —
#: внутри `case` (приём `history_feed._ITEM_SOURCE`: порядок `and` в условии
#: соединения не гарантирован, и `stage_id` чужой таблицы уронил бы запрос);
#: соединение — по `tenant_id` СТРОКИ ИЗМЕНЕНИЯ (T-12.2-08-03) и под RLS
#: `app.task_stage`. Убранный этап разрешается так же: строки этапов не удаляются.
#: Неразрешённый этап (образ до ревизии `0055` этапа не знает) отдаёт `null` —
#: «значения нет», а не uuid. Строка, у которой пересекся только ранг, отдаёт
#: пустой объект, а не `null`: конфликт есть, печатать в ячейке нечего.
_CONFLICTS_SQL: Final[LiteralString] = """
with target as (
  select c.id, c.table_name, c.row_id, c.pk, c.op, c.changed_cols
    from audit.change_log c
   where c.action_id = %(action_id)s
),
boundary as (select coalesce(max(id), 0) as last_id from target)
select later.id                          as conflicting_change_id,
       later.action_id                   as conflicting_action_id,
       a.actor_kind                      as actor_kind,
       a.actor_id                        as actor_id,
       u.display_name                    as display_name,
       coalesce(a.finished_at, a.started_at, later.tx_time) as changed_at,
       t.table_name                      as table_name,
       t.row_id                          as row_id,
       o.cols                            as overlapping_cols,
       coalesce((
         select jsonb_object_agg(
                  k,
                  case when board.projected and k = 'stage_id'
                       then to_jsonb(stage_now.name)
                       else later.after -> k
                  end)
           from unnest(o.cols) as k
          where not (board.projected and k = 'rank')
       ), '{}'::jsonb)                   as value_now
  from target t
  join audit.change_log later
    on later.table_name = t.table_name
   and later.row_id is not distinct from t.row_id
   and later.pk = t.pk
   and later.id > (select last_id from boundary)
  cross join lateral (
    select case when t.op = 'U'
                then array(select unnest(t.changed_cols)
                           intersect
                           select unnest(later.changed_cols))
                else later.changed_cols
           end as cols
  ) o
  cross join lateral (select t.table_name = 'app.task' as projected) board
  left join app.task_stage stage_now
    on stage_now.tenant_id = later.tenant_id
   and stage_now.id = (case when board.projected
                            then later.after ->> 'stage_id' end)::uuid
  left join app.action_log a
    on a.tenant_id = later.tenant_id and a.id = later.action_id
  left join app.app_user u
    on u.tenant_id = a.tenant_id and u.id = a.actor_id
 where (t.op <> 'U' or later.changed_cols && t.changed_cols)
   and coalesce(array_length(o.cols, 1), 0) > 0
 order by later.id
"""


async def revert_target(
    uow: UnitOfWork, action_id: ActionId, *, lock: bool = False
) -> RevertTarget | None:
    """Действие, которое просят откатить, или ``None``, если его нет.

    «Нет» здесь включает «есть в чужом тенанте»: `app.action_log` закрыт
    тенант-политикой, поэтому чужая строка не приезжает вовсе и различить два
    случая нечем.

    ``lock=True`` берёт строчную блокировку — так читает **обработчик команды**,
    внутри своей транзакции. Поверхность API читает без блокировки: ей нужен
    ответ «видно ли действие», а не право его менять.
    """
    query = _LOCK_SQL if lock else _TARGET_SQL
    cursor = await uow.execute(query, {"action_id": int(action_id)})
    row = await cursor.fetchone()
    if row is None:
        return None

    visible = bool(row[7])
    return RevertTarget(
        action_id=int(row[0]),
        command=str(row[1]),
        subject_kind=None if row[2] is None else str(row[2]),
        subject_id=row[3],
        reversibility=None if row[4] is None else str(row[4]),
        outcome=str(row[5]),
        undone_by=None if row[6] is None else int(row[6]),
        subject_visible=visible,
    )


async def revert_conflicts(uow: UnitOfWork, action_id: ActionId) -> list[RevertConflict]:
    """Изменения, сделанные поверх действия. Пусто — откат применяется сразу.

    Пустой результат означает «конфликта нет», и тогда откат идёт **без
    подтверждения**: он сам обратим и сам попадает в аудит, а подтверждать всё —
    это rubber-stamping (§ Деструктивные действия фазы 1).
    """
    cursor = await uow.execute(_CONFLICTS_SQL, {"action_id": int(action_id)})
    rows = await cursor.fetchall()
    return [
        RevertConflict(
            conflicting_change_id=int(row[0]),
            conflicting_action_id=None if row[1] is None else int(row[1]),
            actor_kind=None if row[2] is None else str(row[2]),
            actor_id=row[3],
            display_name=None if row[4] is None else str(row[4]),
            changed_at=row[5],
            table_name=str(row[6]),
            row_id=row[7],
            overlapping_cols=list(row[8] or []),
            value_now=row[9],
        )
        for row in rows
    ]
