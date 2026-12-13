"""``task.move_stage`` — перенос задачи на другой этап доски (критерий 3 § Phase 12.2, TASK-04).

Форма — ``deal_move_stage.py`` целиком (тот же класс действия: перенос карточки доски с
провенансом, строкой ленты клиента и откатом); отличия названы ниже своими абзацами
(``12.2-PATTERNS.md`` § 2.3).

## Поверхности — ``api`` и ``agent``, одна команда (D-20)

Человек переносит с доски, из меню карточки и с клавиатуры; агент — той же командой
(критерий 4 § Phase 12.2, план ``12.2-07``), но в трёх рамках, и каждая объявлена там, где её
нельзя обойти:

* **порог политики** — строка ``task.move_stage: deny`` в ``policy.DEFAULT_POLICY_RULES``
  (решение C5): автономию включает человек на Экране 20;
* **ссылка на наблюдённый факт** — ``Meta.agent_required = {"span_id"}``: в ``required``
  tool-схемы и рубежом шины ДО транзакции (довод ``deal_move_stage``);
* **только рабочие этапы** — ветка агента в хуке права, :data:`AGENT_NOT_ON_FINAL`
  (решение C4). Перенос на финальный этап закрывает задачу, перенос с него — открывает, а
  «сделано» говорит тот, кто делал (решение ``06-11``, ``task_close.py``: «говорить
  „сделано“ за человека, который делал, он не должен ни при какой политике»). Правило — про
  АКТОРА, а не про его права: агент, которому контур допишет ``task:close``, всё равно не
  закрывает. Хук, а не ``agent_required``: правило зависит от СОСТОЯНИЯ базы (на каком этапе
  задача сейчас), и до транзакции его не проверить; цена — строка журнала ``failed`` со
  ссылкой на факт (гейт провенанса её допускает: ссылка в ней есть).

* **место выбирает человек** — ``Meta.agent_omitted = {"after_task_id"}``: поля места нет в
  схеме агента, ненулевое значение от агента шина отвергает до транзакции, и перенос агента
  встаёт в начало колонки (решения C2 и C4: перенос не перетаскиванием — в начало).

Порядок внутри этапа агент не меняет — ``task.reorder`` ему не отдана.

## Субъект — КЛИЕНТ, а задача — поле

``Subject("client", "client_id")``: шина пишет строку ленты только субъекту-клиенту
(``bus._write_feed``), а generic-откат принимает только его (``action_revert.revert_action``).
Довод — таблица цены в докстроке ``task_create.py``. Пара «клиент + задача» проверяется
ВМЕСТЕ: задача чужой карточки под своим ``client_id`` переехала бы через субъекта, с которым
ничего не случилось.

## Право — ``task:move``, а на финальном рубеже ещё ``task:close`` (решение C1)

Перенос НА финальный этап закрывает задачу, перенос С него — открывает (``closed_at``
выводится из этапа тем же оператором, рубеж ``task_stage_fits`` ревизии ``0055``). Право
закрывать отдельное (``task_close.py``: «поручить» не равно «закрыть чужое»), и перенос не
вправе стать его обходом. Правило зависит от СОСТОЯНИЯ базы (на каком этапе задача сейчас),
поэтому до транзакции его не проверить — оно стоит в объявленном праве команды
(:attr:`MoveTaskStage.Meta.authorize`, форма ``task_create.py``), и его зовут ОБА пути:

* прямой — текущий или целевой этап финальный, а ``task:close`` у актора нет;
* обратный — откат собирается записать ``closed_at`` (``request.writes``): откат
  закрытия-переносом открыл бы задачу, откат открытия — закрыл.

Цена названа (как у ``task.create``): отказ хука приходит внутри транзакции, и в журнале
остаётся строка ``outcome = 'failed'`` — след попытки, а не тишина.

## Блокировки — «этап, потом задача», и этап ``for no key update``

Целевой этап блокируется ДО строки задачи — общий порядок всех писателей доски
(``task.create``, ``task.close``, ``task.reorder``, ``task_stage.archive``): обратный порядок у
одного из них даёт ``40P01`` в паре с уборкой этапа (RESEARCH Pitfall 2). Довод выбора
блокировки — у :data:`_TARGET_STAGE_SQL`. Хук права читает ТЕ ЖЕ строки ТЕМИ ЖЕ операторами и в
том же порядке: прочитанное им не устаревает до записи, а повторная блокировка в обработчике
ничего не стоит.

## Место — от соседа, не от номера (решение C2)

Команда несёт ``after_task_id``, а не позицию: «после этой карточки» переживает чужие переносы,
номер — нет. Якорь — ВИДИМАЯ спрашивающему задача ЦЕЛЕВОГО этапа; иначе (нет, невидим, стоит
на другом этапе) — «в начало», тем же ответом, что и без якоря: различие сообщило бы, что
невидимая задача существует и где стоит (D-18). Следующий ранг читается по ВСЕМ задачам этапа —
невидимая держит своё место. Арифметика — :mod:`corecrm.app.tasks.rank`; чтение под
блокировкой — :func:`rank_in_stage`, общий для переноса и ``task.reorder``.

## Строка ленты — по ФАКТУ (P12.2-18)

Рабочий → рабочий — :data:`FEED_TITLE`; на финальный — ``task_close.FEED_TITLE`` ИМПОРТОМ
(закрытая флажком и закрытая доской задача — одно событие истории, один дом заголовка); с
финального — :data:`FEED_TITLE_REOPENED`. ``payload`` называет адреса, а не имена (этапы
переименовываемы, лента бессрочна); «было → стало» ИМЕНАМИ этапов собирает чтение ленты
(``queries/history_feed.py``, проекция по команде строки). Мета строки ленты — подпись
инструмента: у закрытия флажком «закрытие поручения», у закрытия доской «смена этапа»
(``12.2-PATTERNS.md`` § 0, факт 10 — принято).

## ``REVERSIBLE`` без ``@compensates``

Один ``UPDATE`` одной строки: ``stage_id``, ``rank`` и — на финальном рубеже — ``closed_at``.
Обратное — прежние значения изменившихся колонок из ``audit.change_log``; колоночный
``update`` на все три выдан прикладной роли ревизией ``0055``. Откат, упёршийся в рубеж
(прежний этап убран, задача с тех пор закрыта), отвечает нейтрально — ветка ``23514``
``action_revert._neutral_conflict`` (план ``12.2-02``).

## Перенос на тот же этап — отказ

:data:`SAME_STAGE`, довод ``deal_move_stage``: перенос «никуда» писал бы строку ленты без
изменения и кнопку «Откатить», за которой ничего не стоит. Порядок внутри этапа — другая
команда (``task.reorder``) без строки ленты (решение C3).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Final, LiteralString

from pydantic import Field

from corecrm.app.bus import (
    AuthorizationRequest,
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    handles,
)
from corecrm.app.clients.chain import merge_chain
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.deal_move_stage import SPAN_NOT_OF_THIS_CLIENT
from corecrm.app.commands.task_close import FEED_TITLE as FEED_TITLE_CLOSED
from corecrm.app.commands.task_close import TASK_UNKNOWN, CloseTask
from corecrm.app.ports import UnitOfWork
from corecrm.app.tasks.rank import rank_after, rank_top
from corecrm.domain.access import capability, has_capability
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = [
    "AGENT_NOT_ON_FINAL",
    "CLOSE_RIGHT_REQUIRED",
    "FEED_TITLE",
    "FEED_TITLE_CLOSED",
    "FEED_TITLE_REOPENED",
    "MOVE_CAPABILITY",
    "SAME_STAGE",
    "STAGE_NOT_LIVE",
    "MoveTaskStage",
    "move_task_stage",
    "rank_in_stage",
]

#: Своё право, общее с ``task.reorder``. Одна константа на декларацию и на узлы.
MOVE_CAPABILITY: Final = "task:move"

#: Заголовок строки ленты переноса между рабочими этапами — про ДЕЙСТВИЕ: имена этапов
#: приезжают адресами и разрешаются на чтении.
FEED_TITLE: Final = "Этап задачи изменён"

#: Заголовок строки ленты переноса С финального этапа: задача открыта.
FEED_TITLE_REOPENED: Final = "Задача открыта снова"

#: Задача уже на целевом этапе — перенос «никуда» не действие (докстрока модуля).
SAME_STAGE: Final = "задача уже на этом этапе"

#: Целевого этапа нет среди живых этапов контура: убран, чужой или не существует — один
#: текст на три причины (D-18): различить их значило бы сообщить, что этап с таким
#: идентификатором существует в чужом контуре.
STAGE_NOT_LIVE: Final = "этапа нет в контуре или он убран"

#: Отказ хука права: перенос на финальный этап и с него — закрытие и открытие задачи.
CLOSE_RIGHT_REQUIRED: Final = (
    "перенос на финальный этап и с него закрывает или открывает задачу — для этого нужно "
    "право закрывать задачи"
)

#: Отказ хука актору-агенту: текущий или целевой этап финальный (решение C4). Текст — UI-SPEC
#: § Строки сервера; называет ПРАВИЛО, а не недостающее право: агент с ``task:close`` получает
#: тот же отказ.
AGENT_NOT_ON_FINAL: Final = (
    "агент не переносит задачу на финальный этап и с него: «сделано» говорит тот, кто делал"
)

#: Таблица задач — ключ ``request.writes`` на обратном пути (``action_revert._restored_writes``).
_TASK_TABLE: Final = "app.task"

#: Колонка, наличие которой в обратном диффе значит «откат закроет или откроет задачу».
_CLOSED_COLUMN: Final = "closed_at"

#: Клиент. Он же рубеж видимости: RLS отфильтрует чужую строку до ``where``.
_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Целевой этап: живой этап своего контура (тенант делает RLS) — под блокировкой, ДО задачи.
#:
#: **``for no key update``, а не ``for share`` прецедента ``WR-02``**
#: (``deal_move_stage._STAGE_SQL``). Довод ``WR-02`` остаётся в силе целиком: без блокировки
#: этот ``SELECT`` в ``read committed`` видит этап живым по снимку, снятому до коммита уборки,
#: и задача садится на убранный этап;
#: с блокировкой писатель, пришедший вторым, ждёт, после коммита уборки перечитывает строку
#: (EvalPlanQual), предикат ``archived_at is null`` на ней больше не выполняется — и команда
#: отвечает :data:`STAGE_NOT_LIVE`. Но у задач на строке этапа держится ещё и ПОРЯДОК: ранг
#: считается от соседей, прочитанных после блокировки. ``for share`` совместим сам с собой —
#: два переноса «после A» в один этап прочли бы одного соседа и записали один ранг, и «отпустил
#: сюда» стало бы ничьей с тай-брейком по ``id``. ``for no key update`` конфликтует с
#: ``for share``, с ``for update`` уборки и с самим собой — писатели ранга одного этапа
#: выстраиваются в очередь (транзакции — миллисекунды), — и не конфликтует с ``for key share``
#: проверок внешних ключей и ``app.assert_contour_alive`` (довод
#: ``pipeline_create._LOCK_CONTOUR_SQL``). Право на такую блокировку даёт колоночный
#: ``update`` прикладной роли на ``app.task_stage`` (довод ``0047``). Узел пары и проба
#: ``for share`` — ``tests/integration/test_task_move_concurrency.py``.
_TARGET_STAGE_SQL: Final[LiteralString] = (
    "select is_final from app.task_stage where id = %s and archived_at is null for no key update"
)

#: Задача ЭТОГО клиента под блокировкой строки — после этапа. ``stage_id`` перечитывается здесь:
#: пока команда ждала этап, задачу мог перенести другой писатель. Признак финальности
#: ТЕКУЩЕГО этапа — соединением: ``is_final`` у этапа неизменяем (ревизия ``0055``), а задача
#: под блокировкой с него не уйдёт. ``for update of t`` — блокировка только строки задачи.
_TASK_SQL: Final[LiteralString] = (
    "select t.stage_id, t.title, s.is_final"
    "  from app.task as t"
    "  join app.task_stage as s on s.tenant_id = t.tenant_id and s.id = t.stage_id"
    " where t.id = %s and t.client_id = %s"
    " for update of t"
)

#: Фрагмент-факт: истории ЭТОГО клиента и НАБЛЮДЁННЫЙ — форма и довод
#: ``deal_move_stage._SPAN_SQL`` (``D-10-25``: «этого клиента» — ЦЕПОЧКА объединений, а не
#: одна карточка; скоуп разрешает :func:`~corecrm.app.clients.chain.merge_chain`). Человек
#: ссылку не подаёт (у карточки доски её нечем взять, ``D-10-12``); названная — проверяется
#: у всех: ссылка, которая никуда не ведёт, — дно, которого нет, кто бы её ни назвал.
_SPAN_SQL: Final[LiteralString] = (
    "select 1 from public.content_span"
    " where id = %s and subject_id = any(%s::uuid[]) and record_class = 'observed'"
)

#: Якорь: ВИДИМАЯ спрашивающему задача (``join public.client`` — RESTRICTIVE-политика
#: видимости ``0005``) на этапе ``stage`` и не сама переносимая. Нет строки — «в начало».
_ANCHOR_SQL: Final[LiteralString] = (
    "select k.rank from app.task as k"
    "  join public.client as c on c.tenant_id = k.tenant_id and c.id = k.client_id"
    " where k.id = %s and k.stage_id = %s and k.id <> %s"
)

#: Следующий строго больший ранг — по ВСЕМ задачам этапа, не только видимым: невидимая
#: задача держит своё место в общем порядке контура (порядок один на контур, решение владельца).
_FOLLOWING_SQL: Final[LiteralString] = (
    "select min(rank) from app.task where stage_id = %s and id <> %s and rank > %s"
)

#: Верх этапа без самой задачи — для «в начало».
_TOP_SQL: Final[LiteralString] = "select min(rank) from app.task where stage_id = %s and id <> %s"

#: ОДИН оператор: этап, место и момент. ``closed_at`` выводится из ``is_final`` целевого этапа
#: ТЕМ ЖЕ оператором — по построению, а не дисциплиной: порознь рубеж ``task_stage_fits``
#: отказал бы на первом же операторе, а откат получил бы два образа вместо одного. Перенос
#: «рабочий → рабочий» оставляет ``closed_at`` прежним ``null``, и в образ он не попадает
#: (``audit.log_change`` пишет только изменившиеся колонки).
_MOVE_SQL: Final[LiteralString] = (
    "update app.task"
    "   set stage_id = %(stage)s, rank = %(rank)s,"
    "       closed_at = case when %(final)s then now() else null end"
    " where id = %(task)s"
)


async def rank_in_stage(
    uow: UnitOfWork,
    *,
    stage_id: uuid.UUID,
    task_id: uuid.UUID,
    after_task_id: uuid.UUID | None,
) -> Decimal:
    """Ранг задачи на этапе ``stage_id``: сразу после видимого якоря или в начало.

    **Вызывающий обязан держать блокировку этапа** (``for no key update``): соседи читаются
    СВЕЖИМИ операторами ``read committed`` уже под ней, и переносы в один этап видят ранги
    друг друга в порядке коммитов. Общий для ``task.move_stage`` и ``task.reorder`` — правило
    «невидимый якорь ≡ отсутствующий» живёт в одном месте.
    """
    anchor: Decimal | None = None
    if after_task_id is not None:
        cursor = await uow.execute(_ANCHOR_SQL, (str(after_task_id), str(stage_id), str(task_id)))
        row = await cursor.fetchone()
        anchor = None if row is None else Decimal(row[0])
    if anchor is None:
        cursor = await uow.execute(_TOP_SQL, (str(stage_id), str(task_id)))
        top = await cursor.fetchone()
        return rank_top(None if top is None or top[0] is None else Decimal(top[0]))
    cursor = await uow.execute(_FOLLOWING_SQL, (str(stage_id), str(task_id), anchor))
    following = await cursor.fetchone()
    return rank_after(
        anchor, None if following is None or following[0] is None else Decimal(following[0])
    )


async def _closing_needs_the_close_right(
    ctx: CommandContext, request: AuthorizationRequest
) -> None:
    """Финальный рубеж переноса: человеку — ещё ``task:close`` (C1), агенту — никогда (C4).

    Хук, а не строка обработчика: его зовут оба пути (``bus.apply_declared_authorization``), и
    откат не может разойтись с командой (довод ``task_create.py``).

    * **Обратный путь** — откат открывает или закрывает задачу ровно тогда, когда собирается
      записать ``closed_at`` (образ ``audit.log_change`` несёт только изменившиеся колонки:
      у переноса «рабочий → рабочий» её там нет); право закрывать есть — проверять нечего.
      Ветки агента здесь нет: откатывает человек (``action.revert`` агенту не отдана).
    * **Прямой путь, человек с правом закрывать** — проверять нечего, и запросов этот путь не
      стоит (на этом держится узел двух соединений: пауза срабатывает в обработчике).
    * **Прямой путь, агент — с правом закрывать или без** — и человек без права: те же три
      чтения, что у обработчика, тем же порядком блокировок («этап, потом задача»):
      прочитанное не устареет до записи. Текущий или целевой этап финальный — агенту
      :data:`AGENT_NOT_ON_FINAL` (правило про актора, а не про право: докстрока модуля),
      человеку — :data:`CLOSE_RIGHT_REQUIRED`. Невидимый клиент, чужая задача, убранный этап
      — хук молчит, и отказ приходит из обработчика своими словами: иначе хук стал бы
      оракулом «эта невидимая задача стоит на финальном этапе».
    """
    may_close = has_capability(ctx.actor, capability(CloseTask.Meta.capability))
    if request.direction == "revert":
        if not may_close and _CLOSED_COLUMN in request.writes.get(_TASK_TABLE, {}):
            raise CommandRejected(CLOSE_RIGHT_REQUIRED)
        return
    agent = ctx.actor.kind == "agent"
    if may_close and not agent:
        return
    command = request.command
    if not isinstance(command, MoveTaskStage):
        return
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        return
    cursor = await ctx.uow.execute(_TARGET_STAGE_SQL, (str(command.to_stage_id),))
    target = await cursor.fetchone()
    cursor = await ctx.uow.execute(_TASK_SQL, (str(command.task_id), str(command.client_id)))
    task = await cursor.fetchone()
    if target is None or task is None:
        return
    if bool(target[0]) or bool(task[2]):
        raise CommandRejected(AGENT_NOT_ON_FINAL if agent else CLOSE_RIGHT_REQUIRED)


@register
class MoveTaskStage(Command):
    """Перенести задачу клиента на другой этап доски — сразу после названной задачи \
или в начало этапа. Перенос на финальный этап закрывает задачу, с него — открывает."""

    client_id: ClientId = Field(description="Клиент задачи — адрес строки ленты, а не приёмник")
    task_id: uuid.UUID = Field(description="Задача, которую переносят")
    to_stage_id: uuid.UUID = Field(
        description="Целевой этап. Живой этап контура; текущий этап задачи не принимается",
    )
    after_task_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Задача целевого этапа, сразу после которой встанет перенесённая. Не названа, не "
            "видна или стоит на другом этапе — перенесённая встаёт в начало этапа"
        ),
    )
    span_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Фрагмент истории этого клиента, из которого следует перенос (наблюдённый факт). "
            "Человек с доски его не подаёт"
        ),
    )

    class Meta(CommandMeta):
        name = "task.move_stage"
        # Человек и агент двигают задачу ОДНИМ путём (D-20, решение C4): агент — только
        # между рабочими этапами (хук `authorize`), по порогу политики и со ссылкой на факт.
        surfaces = frozenset({"api", "agent"})
        # Своё право, не `task:close` и не `task:create` — решение C1.
        capability = MOVE_CAPABILITY
        # Право ШИРЕ capability на финальном рубеже: человеку ещё `task:close`, агенту — никогда
        # (C4). Хук, а не строка обработчика, — его зовут и прямой путь, и откат (докстрока
        # модуля). `staticmethod` — форма `task_create.py`: без неё `mypy` связал бы первый
        # параметр.
        authorize = staticmethod(_closing_needs_the_close_right)
        # Ссылка на факт: НЕОБЯЗАТЕЛЬНА человеку (у карточки доски её нечем взять), ОБЯЗАТЕЛЬНА
        # агенту — в `required` его tool-схемы и рубежом шины ДО транзакции (форма и довод
        # `deal.move_stage`: хук отказал бы внутри транзакции и оставил бы строку журнала с
        # пустой ссылкой).
        agent_required = frozenset({"span_id"})
        # Место карточки выбирает ЧЕЛОВЕК (C2, C4): в схеме агента поля места нет, ненулевое
        # значение от агента шина отвергает ДО транзакции, и перенос агента встаёт в начало
        # колонки (`CommandMeta.agent_omitted`, зеркало `agent_required`).
        agent_omitted = frozenset({"after_task_id"})
        # Один UPDATE одной строки, обратное — обратный дифф generic-механизма.
        reversibility = Reversibility.REVERSIBLE
        # Субъект — клиент ради строки ленты и отката (докстрока модуля).
        subject = Subject("client", "client_id")
        # `required`: повторная доставка перетаскивания обязана дать один перенос, а не два.
        idempotency = "required"
        # OBSERVED ЯВНО: перенос СЛУЧИЛСЯ, это наблюдение, а не вывод (довод `deal_move_stage`).
        feed = FeedSpec(record_class=RecordClass.OBSERVED)


@handles(MoveTaskStage)
async def move_task_stage(command: MoveTaskStage, ctx: CommandContext) -> FeedFacts:
    """Проверить, перенести одним оператором, вернуть факты для ленты.

    Порядок ОТКАЗОВ — часть предмета (``deal_move_stage``): клиент виден → задача ЭТОГО
    клиента (:data:`~corecrm.app.commands.task_close.TASK_UNKNOWN`, один текст на «нет» и
    «чужая») → этап жив (:data:`STAGE_NOT_LIVE`) → не тот же этап (:data:`SAME_STAGE`) →
    фрагмент из наблюдённой истории цепочки. Порядок БЛОКИРОВОК — «этап, потом задача»:
    оба чтения идут раньше первого отказа, а отказы разбираются в порядке выше.
    """
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(_TARGET_STAGE_SQL, (str(command.to_stage_id),))
    target = await cursor.fetchone()
    cursor = await ctx.uow.execute(_TASK_SQL, (str(command.task_id), str(command.client_id)))
    task = await cursor.fetchone()
    if task is None:
        raise CommandRejected(TASK_UNKNOWN)
    if target is None:
        raise CommandRejected(STAGE_NOT_LIVE)
    from_stage_id, title, from_final = uuid.UUID(str(task[0])), str(task[1]), bool(task[2])
    to_final = bool(target[0])
    if from_stage_id == command.to_stage_id:
        raise CommandRejected(SAME_STAGE)

    if command.span_id is not None:
        # Цепочка разрешается ЗДЕСЬ, в транзакции команды и под видимостью актора.
        scope = list(await merge_chain(ctx.uow, command.client_id))
        cursor = await ctx.uow.execute(_SPAN_SQL, (str(command.span_id), scope))
        if await cursor.fetchone() is None:
            raise CommandRejected(SPAN_NOT_OF_THIS_CLIENT)

    rank = await rank_in_stage(
        ctx.uow,
        stage_id=command.to_stage_id,
        task_id=command.task_id,
        after_task_id=command.after_task_id,
    )
    await ctx.uow.execute(
        _MOVE_SQL,
        {
            "stage": str(command.to_stage_id),
            "rank": rank,
            "final": to_final,
            "task": str(command.task_id),
        },
    )

    if to_final:
        headline = FEED_TITLE_CLOSED
    elif from_final:
        headline = FEED_TITLE_REOPENED
    else:
        headline = FEED_TITLE
    # `payload` называет АДРЕСА, а не имена: этапы переименовываемы, лента бессрочна. Ключ
    # `span_id` присутствует всегда и несёт `null`, а не отсутствие (довод `deal_move_stage`).
    return FeedFacts(
        title=headline,
        body=title,
        payload={
            "task_id": str(command.task_id),
            "from_stage_id": str(from_stage_id),
            "to_stage_id": str(command.to_stage_id),
            "span_id": None if command.span_id is None else str(command.span_id),
        },
    )
