"""Три уровня отката — три СЕЛЕКТОРА над одним механизмом (AUDIT-04, AUDIT-05).

Уровни различаются **предметом**, а не размером и не механикой: какое множество
номеров действий подаётся в уже существующий откат фазы 1.

======  ========================  ==============================================
Уровень  Предмет                  Селектор
======  ========================  ==============================================
  1      действие                 номер, пришедший снаружи (``action.revert``)
  2      ход агента               :func:`run_scope`
  3      причинная цепочка        :func:`chain_scope`
======  ========================  ==============================================

**Механика не дублируется.** ``apply_reverse_diff``, ``@compensates`` и
``RevertConflictDetected`` живут в ``app/commands/action_revert.py`` с фазы 1 и
этим модулем не переписываются ни строкой: второй механизм разошёлся бы с первым
на первой же новой команде, и разошёлся бы молча.

**Конфликт — это НЕ цепочка, и путать их нельзя.**
``queries/revert_conflict.py`` находит «всё, что случилось ПОСЛЕ по тем же
колонкам» — то, что откат ЗАТРЁТ, и о чём человека спрашивают диалогом. Цепочка —
то, что откатывается ВМЕСТЕ с корнем. Оба запроса нужны, и предметы у них разные.

**«После» и «из-за» — разные множества.** Действие человека, случившееся между
двумя действиями хода, в цепочку не попадает: связь берётся из журнала
(``action_log.run_id`` ↔ ``agent_run.trigger_action_id``, ревизия ``0016``), а не
из времени. Селектор по времени («всё, что позже корня») выглядел бы так же на
счастливом примере и отменял бы чужую работу на первом же настоящем.

**Скоуп даёт политика, а не ``where`` в коде (D-18).** Ни один из двух запросов
не фильтрует по тенанту: ``app.action_log`` и ``app.agent_run`` закрыты
тенант-политиками (ревизии ``0004`` и ``0014``), и второй фильтр в Python был бы
вторым источником правды о видимости. На план это не влияет: политика
подставляет ``tenant_id = current_setting('app.tenant_id')`` в тот же предикат,
из которого планировщик берёт частичный индекс ``action_log_run_ix``
``(tenant_id, run_id, id desc)``.

**Видимость СУБЪЕКТА здесь не проверяется, и это решение.** Селектор отвечает на
вопрос «что откатится», а «можно ли откатывать это действие» проверяет
``revert_target`` (``_TARGET_SQL``) при самом откате — там же, где фаза 1
поставила единый текст трёх отказов. Двойная проверка в двух местах разошлась бы
на первой правке, и разошлась бы в сторону разрешения.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Final, LiteralString, cast

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.revert_conflict import RevertConflict, revert_conflicts
from corecrm.domain.ids import ActionId

__all__ = [
    "RemainingItem",
    "RevertPreview",
    "RevertPreviewItem",
    "chain_scope",
    "outside_conflicts",
    "revert_order",
    "revert_preview",
    "run_scope",
    "run_subject",
]

#: Действия одного хода агента.
#:
#: ``undone_by is null`` — предмет отката, а не история хода: действие, откатанное
#: поштучно, откатывать нечего. Без этого условия первый же поштучный откат делал
#: бы уровень 2 недоступным навсегда — множество приезжало бы с уже откатанным
#: членом, и команда отказывала бы целиком (``ALREADY_UNDONE``).
#:
#: ``outcome = 'ok'`` — по той же причине и с большей ценой ошибки. Неудачная
#: попытка агента тоже несёт номер хода: ``CommandBus._record_failure`` пишет её
#: ОТДЕЛЬНОЙ транзакцией, открытой тем же актором, то есть с тем же GUC
#: ``app.run_id``. Изменений за такой строкой нет (её транзакция откатилась), а
#: ``revert_action`` отвечает на неё ``NOT_REVERSIBLE`` — значит без этого условия
#: ход, в котором хоть одна попытка не удалась, стал бы неоткатываемым НАВСЕГДА.
#: Найдено пробой срывом на атомарность, а не рассуждением.
#:
#: ``order by id desc`` — порядок ПРИМЕНЕНИЯ, а не порядок показа. Тот же довод,
#: что у ``_CHANGES_SQL`` внутри одного действия (``action_revert.py``): более
#: позднее откатывается раньше, иначе обратный дифф раннего вернёт значение,
#: поверх которого позднее уже успело записать своё, и останется промежуточное
#: состояние, которого не было никогда.
_RUN_SCOPE_SQL: Final[LiteralString] = """
select id
  from app.action_log
 where run_id = %(run_id)s
   and undone_by is null
   and outcome = 'ok'
 order by id desc
"""

#: Причинная цепочка: что ПОРОДИЛОСЬ из действия, а не что случилось после него.
#:
#: Обход двудольный: действие → ходы, которые оно вызвало → действия этих ходов →
#: … Форма взята из ``06-RESEARCH § Pattern 2`` (Code Example 3) и отличается от
#: неё ровно одним — соединением с журналом в финальном ``select`` ради
#: ``undone_by is null`` и ``outcome = 'ok'``; доводы те же, что у
#: :data:`_RUN_SCOPE_SQL`. Оба условия стоят в финальном ``select``, а НЕ в
#: рекурсивной части: внутри рекурсии они
#: отрезали бы потомков откатанного звена, то есть меняли бы состав цепочки, а не
#: предмет отката.
#:
#: ``CYCLE action_id SET looped USING path`` объявлен не ради сегодняшнего
#: предела глубины (``MAX_DEPTH = 2``, ``app/agent/budget.py``), при котором цикл
#: недостижим. Довод другой и он переживает правку константы: журнал бессрочен, а
#: предел — константа кода, и запрос, зацикливающийся на данных прошлого года
#: после её правки, — это отказ базы, а не строка в логе. Цена конструкции
#: нулевая.
#:
#: ``union``, а не ``union all``. Исследование обосновывало это тем, что действие
#: достижимо двумя путями; на сегодняшней схеме такого пути нет — у действия ровно
#: один родитель (``run_id`` одно, ``trigger_action_id`` одно), то есть граф —
#: лес, и дубля не даст даже ``union all``. Довод, который остаётся верным:
#: ``union`` завершает рекурсию на цикле САМ, независимо от ``CYCLE``, — два
#: независимых рубежа против одного и того же отказа базы. Замер, на котором это
#: установлено, живёт в ``test_a_cycle_in_the_data_answers_instead_of_looping``.
#:
#: ``order by action_id desc`` — тот же порядок применения, что и у хода.
_CHAIN_SCOPE_SQL: Final[LiteralString] = """
with recursive chain(action_id) as (
      select %(root)s::bigint
    union
      select a.id
        from app.agent_run  as r
        join app.action_log as a on a.tenant_id = r.tenant_id and a.run_id = r.id
        join chain          as c on r.trigger_action_id = c.action_id
) cycle action_id set looped using path
select c.action_id
  from chain as c
  join app.action_log as a on a.id = c.action_id
 where c.action_id <> %(root)s
   and a.undone_by is null
   and a.outcome = 'ok'
 order by c.action_id desc
"""


def revert_order(action_ids: Iterable[int]) -> list[ActionId]:
    """Порядок применения отката: строго убывающий, без повторов.

    Отдельная **чистая** функция, а не ``sorted()`` в трёх местах, по двум
    причинам, и обе проверяемы:

    * порядок применения — свойство, которое обязано быть предметом
      property-теста (``tests/unit/test_revert_order.py``). Свойство,
      выраженное только в ``ORDER BY`` двух запросов, проверяется лишь на тех
      данных, которые придумал автор узла;
    * множество членов отката собирается из ДВУХ источников — корень плюс
      цепочка, — и склеенный список обязан быть упорядочен и дедуплицирован
      один раз, а не «обычно да». Повтор означает второе применение к тому же
      действию, то есть ``ALREADY_UNDONE`` посреди предмета.
    """
    return [
        ActionId(number) for number in sorted({int(number) for number in action_ids}, reverse=True)
    ]


async def run_scope(uow: UnitOfWork, run_id: uuid.UUID) -> list[ActionId]:
    """Действия ОДНОГО хода агента, в порядке применения отката.

    Пустой список — законный ответ: ход мог не сделать ни одного действия
    (исход ``nothing_to_do``) либо всё уже откатано. Различать «нечего
    откатывать» и «хода нет» селектор не обязан и не может: журнал закрыт
    тенант-политикой, и чужой ход не приезжает вовсе.
    """
    cursor = await uow.execute(_RUN_SCOPE_SQL, {"run_id": run_id})
    return [ActionId(int(row[0])) for row in await cursor.fetchall()]


async def chain_scope(uow: UnitOfWork, root_action_id: ActionId) -> list[ActionId]:
    """Действия, ПОРОЖДЁННЫЕ корневым, в порядке применения отката.

    **Корень в результат не входит.** Селектор отвечает на вопрос «что ещё», а
    сам корень вызывающему известен — он его и назвал. Включить корень значило
    бы отвечать на два вопроса одним списком, и первый же вызывающий, которому
    нужен только корень, вычитал бы его руками.
    """
    cursor = await uow.execute(_CHAIN_SCOPE_SQL, {"root": int(root_action_id)})
    return [ActionId(int(row[0])) for row in await cursor.fetchall()]


# ---------------------------------------------------------------------------
# Сухой прогон: что откатится и что ОСТАНЕТСЯ
# ---------------------------------------------------------------------------
#
# **Сухой прогон НИЧЕГО не пишет.** Ни строки журнала, ни строки ленты, ни
# отметки «просмотрено». Записано это здесь, а не в голове автора, потому что
# следующий читатель заведёт такую строку «для симметрии» с откатом — и
# превратит ПРОСМОТР в ДЕЙСТВИЕ, которое само окажется в аудите и само
# потребует отката.
#
# **`will_remain` берётся из `revert_conflicts` фазы 1, а не из нового запроса.**
# Вопрос «что по этим записям изменится позже и НЕ входит в предмет отката» уже
# задан один раз и один раз отвечен — с пересечением массивов на GIN-индексе и с
# LEFT JOIN на журнал ради правок мимо шины. Второй запрос того же смысла
# разошёлся бы с первым, и разошёлся бы в сторону «конфликтов нет».


class RevertPreviewItem(BaseModel):
    """Строка списка «откатится». Ровно три поля контракта UI."""

    model_config = ConfigDict(frozen=True)

    command: str
    subject_label: str
    occurred_at: datetime


class RemainingItem(BaseModel):
    """Строка списка «останется»: что по тем же записям изменилось позже.

    ``command`` и ``actor_name`` пусты у изменения, пришедшего МИМО шины
    (прямой SQL, миграция, скрипт починки данных). Фаза 1 такие изменения из
    выдачи не выбрасывает намеренно — это ровно тот случай, ради которого слой 2
    аудита существует, — и интерфейс обязан сказать «автор неизвестен» словом, а
    не выдать правку за действие человека.
    """

    model_config = ConfigDict(frozen=True)

    command: str | None
    subject_label: str
    occurred_at: datetime | None
    actor_name: str | None


class RevertPreview(BaseModel):
    """Ответ сухого прогона: два списка и ничего больше.

    **Оба поля обязательны, и пустой список — это ответ, а не пропуск.**
    ``will_remain: []`` означает «после этого по этим записям ничего не
    менялось», и интерфейс рисует по нему свою строку; отсутствие поля означало
    бы «мы не проверяли», а это разные вещи (UI-SPEC § Диалог отката).

    Ни ``total``, ни ``count``, ни ``results_count``: длина списка — это сам
    список, а «показано N из M» раскрывает объём невидимого (D-18).
    """

    model_config = ConfigDict(frozen=True)

    will_revert: list[RevertPreviewItem]
    will_remain: list[RemainingItem]


#: Строки журнала для показа человеку — предмета отката и того, что останется.
#:
#: Соединение с ``public.client`` ВНУТРЕННЕЕ и даёт скоуп политикой: действие
#: над невидимой карточкой не попадёт в список вовсе. Подпись субъекта — то же
#: короткое имя, которым карточка названа в списках и в поиске; второго словаря
#: человеческих имён здесь не заводится, а машинное имя команды уходит наружу
#: как есть — его переводит закрытый словарь интерфейса.
_DESCRIBE_SQL: Final[LiteralString] = """
select a.id,
       a.command,
       c.short_name,
       coalesce(a.finished_at, a.started_at) as occurred_at
  from app.action_log as a
  join public.client  as c
    on c.tenant_id = a.tenant_id and c.id = a.subject_id
 where a.id = any(%(ids)s)
   and a.subject_kind = 'client'
"""

#: Карточка хода — и она же проверка «ход виден спрашивающему».
#:
#: Соединение с ``public.client`` тоже внутреннее и по той же причине:
#: ``app.agent_run`` закрыт только тенант-политикой, поэтому без него ход чужого
#: поддерева приезжал бы целиком, и ответ «такого хода нет» отличался бы от
#: ответа «ход есть, но он не твой» (``T-06-03-02``). Это доказано пробой
#: срывом: снятое соединение краснит узел
#: ``test_an_invisible_run_is_refused_exactly_like_a_missing_one``.
_RUN_SUBJECT_SQL: Final[LiteralString] = """
select r.client_id
  from app.agent_run as r
  join public.client as c on c.tenant_id = r.tenant_id and c.id = r.client_id
 where r.id = %(run_id)s
"""


async def run_subject(uow: UnitOfWork, run_id: uuid.UUID) -> uuid.UUID | None:
    """Карточка хода, или ``None`` — хода нет либо он не виден.

    Различить «нет» и «не видно» нельзя и не нужно: RESTRICTIVE-политика
    отсекает чужое поддерево до того, как строку увидит ``where`` (D-18).
    """
    cursor = await uow.execute(_RUN_SUBJECT_SQL, {"run_id": run_id})
    row = await cursor.fetchone()
    return None if row is None else cast("uuid.UUID | None", row[0])


async def outside_conflicts(uow: UnitOfWork, members: list[ActionId]) -> list[RevertConflict]:
    """Правки поверх предмета отката, сделанные НЕ ЧЛЕНАМИ этого предмета.

    Вычет своих членов — весь смысл функции. ``revert_conflicts`` отвечает на
    вопрос «что затрёт откат ОДНОГО действия», и для него второе действие того
    же хода стоит «поверх» первого. Откат хода откатывает оба, поэтому такой
    «конфликт» подтверждать нечем: гейт D-13 превратился бы в rubber-stamping на
    каждом ходе из двух правок одного поля.

    Изменение, пришедшее мимо шины (``conflicting_action_id is null``), своим
    членом не считается никогда — у него нет действия, которое можно было бы
    откатить вместе с предметом.

    Дедупликация по номеру строки журнала изменений: одну и ту же позднюю правку
    сообщат все члены, которых она перекрыла.
    """
    inside = set(members)
    seen: set[int] = set()
    found: list[RevertConflict] = []
    for action_id in members:
        for conflict in await revert_conflicts(uow, action_id):
            if conflict.conflicting_action_id in inside:
                continue
            if conflict.conflicting_change_id in seen:
                continue
            seen.add(conflict.conflicting_change_id)
            found.append(conflict)
    return found


async def _described(
    uow: UnitOfWork, action_ids: list[int]
) -> dict[int, tuple[str, str, datetime]]:
    """Команда, подпись карточки и момент — по номерам действий.

    Один запрос на оба списка диалога: у них одна форма строки и один источник
    правды о ней. Действие, которого здесь нет, спрашивающему не видно — и
    молчаливое отсутствие тут правильнее отказа: диалог показывает то, что
    человек и так вправе увидеть.
    """
    if not action_ids:
        return {}
    cursor = await uow.execute(_DESCRIBE_SQL, {"ids": action_ids})
    return {int(row[0]): (str(row[1]), str(row[2]), row[3]) for row in await cursor.fetchall()}


async def revert_preview(uow: UnitOfWork, members: list[ActionId]) -> RevertPreview:
    """Два списка сухого прогона. НИЧЕГО не пишет — см. комментарий выше.

    ``will_remain`` получает подпись субъекта от предмета отката, а не считает её
    заново: обе половины диалога говорят про ОДНУ карточку («по тем же
    записям»), и вторая выборка подписи разошлась бы с первой ровно тогда, когда
    карточку переименуют между двумя запросами.
    """
    ordered = revert_order(members)
    described = await _described(uow, [int(number) for number in ordered])
    will_revert = [
        RevertPreviewItem(
            command=described[int(number)][0],
            subject_label=described[int(number)][1],
            occurred_at=described[int(number)][2],
        )
        for number in ordered
        if int(number) in described
    ]

    conflicts = await outside_conflicts(uow, ordered)
    later = await _described(
        uow,
        [
            conflict.conflicting_action_id
            for conflict in conflicts
            if conflict.conflicting_action_id is not None
        ],
    )
    label = will_revert[0].subject_label if will_revert else ""
    will_remain: list[RemainingItem] = []
    for conflict in conflicts:
        described_later = (
            None
            if conflict.conflicting_action_id is None
            else later.get(conflict.conflicting_action_id)
        )
        will_remain.append(
            RemainingItem(
                command=None if described_later is None else described_later[0],
                subject_label=label,
                occurred_at=conflict.changed_at,
                actor_name=conflict.display_name,
            )
        )
    return RevertPreview(will_revert=will_revert, will_remain=will_remain)
