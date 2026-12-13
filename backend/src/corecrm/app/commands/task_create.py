"""``task.create`` — поручение с исполнителем и сроком: TASK-01, TASK-02, TASK-03.

Задача — обычный домен. Команда → шина → журнал → лента, и ничего
агент-специфичного в ней нет, кроме одного: агент обязан назвать факт, из
которого задача выросла.

## Развилка субъекта решена ДОВОДОМ, и вот таблица цены

``subject = Subject("client", "client_id")``, а не ``Subject("task", "task_id")``.
Причина не в эстетике — обе половины измерены по коду:

=====================================  =========================  ================================
что                                    ``Subject("client", …)``   ``Subject("task", …)``
=====================================  =========================  ================================
строка ленты                           пишется шиной сама         НЕ пишется: ``bus._run``
                                                                  зовёт ``_write_feed`` только при
                                                                  ``meta.subject.kind == "client"``
generic-откат                          работает                   НЕ работает:
                                                                  ``revert_conflict._TARGET_SQL``
                                                                  знает ровно два вида субъекта
                                                                  (``client`` и ``user``), для
                                                                  остальных ``subject_visible``
                                                                  ложно всегда
правок механики фазы 1                 ноль                       три: третий вид в ``_TARGET_SQL``,
                                                                  снятие ограничения откатчика,
                                                                  новая ветка записи ленты
=====================================  =========================  ================================

**Без этой таблицы следующий читатель заведёт «правильный» субъект и сломает обе
вещи молча:** ни лента, ни откат не падают — они просто перестают случаться.

Задача при этом принадлежит клиенту по существу, а не для удобства: экран
«На сегодня» показывает её строкой «{исполнитель} · срок …» под карточкой
клиента, и скоуп у списка — видимость КЛИЕНТА (``06-UI-SPEC`` § Экран 21).
Идентификатор самой задачи едет в ``payload`` строки ленты обычным полем.

## TASK-03 закрывается БЕЗ единой новой колонки

«Задача видна как поставленная агентом» — это ``app.action_log.actor_kind``
действия, которым она поставлена. Связь даёт ``audit.change_log``: триггер
``zz_audit`` пишет строку ``op = 'I'`` с ``row_id`` задачи и ``action_id``
действия, а журнал держит актора. Колонка ``created_by`` рядом была бы вторым
домом того же факта — и разошлась бы с журналом при первом сбое (тот же довод,
которым фаза отвергла четвёртый исход хода ``acted``).

## Рубеж факта: где он стоит и почему НЕ в валидаторе модели

План предписывал поставить его в модель по образцу
``agent_propose._a_proposal_needs_at_least_one_fact``. **Форма не переносится, и
причина измерима:** тот рубеж связывает два ПОЛЯ одной команды (``outcome`` и
``facts``), а этот зависит от АКТОРА, которого модель не видит вовсе —
``CommandBus.execute`` получает уже собранный объект. Сделать поле обязательным
для всех тоже нельзя: команда двухповерхностная, схема у поверхностей ОДНА
(гарантия 3 ``commands/base.py``), а в Sheet «Новая задача» (``06-UI-SPEC``
§ Экран 21) поля источника нет ни одного — человек назвать фрагмент не может.

Поэтому рубеж стоит в ОБЪЯВЛЕННОМ ПРАВЕ команды (:attr:`CreateTask.Meta.authorize`),
и это ровно тот шов, который заведён под этот класс правил: «право команды бывает
шире capability» (гарантия 6, план ``01-23``). Свойства, которые он даёт и
которых не дал бы ``if`` в обработчике:

* он ОБЪЯВЛЕН — виден в декларации рядом с остальным правом, а не спрятан в теле;
* его зовёт ОДНА точка (``bus.apply_declared_authorization``), и зовут её ОБА
  пути — прямой и обратный, — то есть откат не может разойтись с командой;
* он стоит ДО обработчика, значит за отказом не остаётся ни одной доменной
  строки.

Чего он не даёт: отказ приходит уже ВНУТРИ транзакции, поэтому в журнале
остаётся строка ``outcome = 'failed'``. Это не потеря, а та же форма, в которой
фаза 6 держит три остальных рубежа актора-агента (необратимость, shadow,
политика): «след попытки, а не тишина» (``bus.py``, шаги 4.4–4.47).

## `record_class = derived` объявлен ЯВНО

Задача, поставленная агентом, — вывод, а не наблюдение (``06-UI-SPEC`` § Класс
записи: строка задачи агента несёт пунктирный рельс и «вывод агента» в мете).
Умолчание :class:`~corecrm.app.commands.base.FeedSpec` — ``observed``, и забытый
параметр сделал бы поручение модели фактом о мире: самая дорогая ошибка в этом
месте (bootstrap poisoning, CLIENT-04).

**``source_kind`` остаётся ``action``, и это решение, а не пропуск** — то же
решение и тот же довод, что у ``email_draft.py`` и ``client_set_brief.py``. Пятое
значение закрытого словаря ``public.history_event.source_kind`` (ревизия
``0003``: ``action`` · ``note`` · ``interaction`` · ``agent_run``, проверено
запросом к ``pg_constraint`` 2026-09-07) сегодня НЕ НАБЛЮДАЕМО — подпись строки
ленты собирает ``FeedItem.toolLabel``, который спрашивает ``FEED_TOOLS[tool]``
первым, — зато откат у него ОДНОСТОРОННИЙ: словарь сузить можно, а строки
бессрочной append-only ленты с ушедшим значением удалить нечем. Класс записи от
этого не страдает: он едет своей колонкой ``record_class``.

## Цена в стабильном префиксе — числом

Появление этой команды делает tool-блок **одиннадцатиимённым вместо
десятиимённого** (``model_facing_commands()``: 8 в фазе 5, 9 после
``email.draft``, 10 после ``client.set_brief``, 11 сейчас). Порядок блока — по
имени, и ``task.create`` встаёт МЕЖДУ ``email.send`` и ``triage.attach``, то
есть ВНУТРЬ блока: измерено ``model_facing_commands()`` 2026-09-07 — позиция 7
из 11, за ней сдвигаются ЧЕТЫРЕ имени ``triage.*``. Это перестройка стабильного
префикса, а не дописывание в хвост: KV-кеш переиспользуется по общему префиксу
(``CLAUDE.md`` § 1), и всё, что стоит после точки вставки, пересчитывается
заново на первом же ходу. Величина сдвига измеряется планом ``06-21`` одним
числом. ``task.close`` в блок не попадает вовсе — она не agent-поверхностная.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final, LiteralString

from pydantic import Field, field_validator

from corecrm.app.agent.explanation import MAX_INFERENCE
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
from corecrm.app.tasks.rank import rank_top
from corecrm.app.tasks.stages import NO_WORKING_STAGE
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = [
    "AGENT_TASK_WITHOUT_A_FACT",
    "ASSIGNEE_UNKNOWN",
    "DUE_AT_NAIVE",
    "EMPTY_TITLE",
    "FEED_TITLE",
    "MAX_TASK_TITLE",
    "SPAN_UNKNOWN",
    "CreateTask",
    "create_task",
]

#: Отказ на задачу агента без ссылки на факт. Текст говорит, ЧЕГО не хватает и
#: почему это важно: задача без основания — не поручение, а шум, выдающий себя
#: за поручение, и живёт он в списке человека столько же, сколько настоящее.
AGENT_TASK_WITHOUT_A_FACT: Final = (
    "Задача агента без ссылки на факт, из которого выросла, не создаётся: "
    "поручение без основания проверить нечем"
)

#: Отказ на заголовок из одних пробелов. Отдельный текст нужен потому, что
#: ``min_length`` такую строку пропускает, а пустая задача в списке «на сегодня»
#: — строка с флажком и без содержания. Форма и довод — ``email_draft`` дословно.
EMPTY_TITLE: Final = "У задачи должно быть сказано, что сделать"

#: Отказ на срок без часового пояса. Форма и довод — ``access.grant`` дословно:
#: наивный момент договорился бы поясом сервера, а «срок 5 августа» у тенанта в
#: Москве и у сервера в UTC — разные сутки, то есть разная полоса экрана.
DUE_AT_NAIVE: Final = "Срок задачи обязан называть часовой пояс"

#: Отказ обработчика: исполнитель не виден или не существует. Текст один на оба
#: случая по правилу D-18 — различие сообщало бы, что чужая учётка существует.
ASSIGNEE_UNKNOWN: Final = "Такого исполнителя нет"

#: Отказ обработчика: ссылка названа, но никуда не ведёт. Текст не различает
#: «фрагмента нет» и «фрагмент не этого клиента» — тот же D-18, та же форма, что
#: у ``client_set_brief.SOURCE_UNKNOWN``.
SPAN_UNKNOWN: Final = "Ссылка на факт не ведёт в историю этого клиента"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Задача поставлена"

#: Потолок длины текста задачи. Взят ИМПОРТОМ у вывода агента, а не написан
#: вторым числом: обе величины ограничивают одно и то же — короткую фразу,
#: показанную человеку рядом с фактами. Геометрия строки экрана 21 требует того
#: же: текст идёт под ``line-clamp-2``, а то, что не влезло, обрезается — и
#: обрезанное поручение врёт молча.
MAX_TASK_TITLE: Final = MAX_INFERENCE

#: Карточка читается ПОД СВОИМИ политиками: RESTRICTIVE-политика ревизии ``0005``
#: уже отсекла невидимое.
_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Исполнитель — активная учётка ТОГО ЖЕ тенанта. ``is_active`` существен:
#: поручение уволенному не поручение, а строка в чужом списке навсегда.
_ASSIGNEE_SQL: Final[LiteralString] = "select 1 from app.app_user where id = %s and is_active"

#: Разрешение ссылки на факт. Фрагмент обязан принадлежать ЭТОМУ клиенту:
#: ``subject_id`` спана — это клиент (ревизия ``0008``), и RESTRICTIVE-политика
#: видимости отсекает чужого до ``where``, то есть «нет» и «не видно» здесь
#: неразличимы ПО ПОСТРОЕНИЮ, а не по дисциплине автора запроса (D-18).
#:
#: **«ЭТОМУ клиенту» — по ЦЕПОЧКЕ объединений** (``D-10-25``, исход 1). Команда
#: старше цепочки, и после её разрешения одиночный предикат стал неверен ровно
#: так же, как у ``deal.move_stage``: задача, поставленная по факту из
#: поглощённой истории, отвергалась бы при том, что сам факт карточке ВИДЕН.
#: Довод целиком — в ``deal_move_stage._SPAN_SQL``; повторён здесь коротко,
#: потому что гейт ``tests/boundary/test_merge_chain_scope.py`` теперь считает
#: оба файла читателями истории и требует довода на каждого.
_SPAN_SQL: Final[LiteralString] = (
    "select 1 from public.content_span where id = %s and subject_id = any(%s::uuid[])"
)

#: Первый РАБОЧИЙ этап доски задач контура — по позиции, из базы, в той же транзакции
#: (ревизия ``0055``, план ``12.2-01``). Новая задача встаёт в начало первого рабочего этапа
#: (решение C2 фазы 12.2); тенант делает RLS.
#:
#: **``for no key update``, а не ``for share``:** блокировка этапа сериализует писателей ранга
#: одного этапа — две вставки «в начало» иначе прочли бы один ``min(rank)`` и легли бы равными.
#: ``for share`` совместим сам с собой и этого не даёт; ``for no key update`` с ``for share`` и
#: собой конфликтует, а с ``for key share`` проверок внешних ключей и ``app.assert_contour_alive``
#: — нет (довод ``pipeline_create._LOCK_CONTOUR_SQL``). Этап блокируется ДО строки задачи —
#: общий порядок всех писателей доски («этап, потом задача», RESEARCH Pitfall 2).
#:
#: **Гонка с уборкой этапа — тот же исход, что ЗАМЕРЕН у сделки** (``deal_create._FIRST_STAGE_SQL``,
#: PostgreSQL 18.4): «ожидалось, что заблокированная строка после коммита архиватора
#: перечитывается (EvalPlanQual), предикат живости на ней не выполняется, строка отбрасывается —
#: и ``LIMIT``, уже „истраченный“ на неё, к следующей кандидатке НЕ переходит… Измерено обратное
#: и лучшее: … ``Limit`` считает ВОЗВРАЩЁННЫЕ строки, а отброшенная рехеком к счёту не
#: относится». Значит задача, поставленная во время уборки первого рабочего этапа, садится на
#: следующий живой рабочий; живых нет — ноль строк и громкий :data:`NO_WORKING_STAGE`. Узел гонки
#: для этапов задач — план ``12.2-06``.
_FIRST_WORKING_STAGE_SQL: Final[LiteralString] = (
    "select id from app.task_stage where not is_final and archived_at is null"
    " order by position, id limit 1 for no key update"
)

#: Верх этапа: наименьший ранг его задач — ВСЕХ задач этапа контура, а не видимых актору
#: (порядок доски один на контур, решение владельца). Пустой этап — ``null``.
_TOP_RANK_SQL: Final[LiteralString] = "select min(rank) from app.task where stage_id = %s"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.task"
    " (id, tenant_id, client_id, title, due_at, assignee_user_id, span_id, stage_id, rank)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


async def _an_agents_task_names_the_fact_it_grew_from(
    ctx: CommandContext, request: AuthorizationRequest
) -> None:
    """Право агента ставить задачи УЖЕ, чем ``task:create``: только со ссылкой.

    Хук, а не валидатор модели, и не строка в обработчике. Разбор обеих
    альтернатив — в докстроке модуля; коротко: модель актора не видит, а
    обработчик уже пишет.

    **Обратный путь пропускается сразу.** Откатывает задачу ЧЕЛОВЕК (у агента
    нет и не будет ``action:revert``), команды на обратном пути не существует —
    есть образ из журнала, — и требовать от отката ссылки на факт значило бы
    запретить снимать ровно те задачи, ради снятия которых откат и нужен.

    ``isinstance`` здесь не «на всякий случай»: :class:`AuthorizationRequest`
    объявляет ``command`` как ``Command | None``, и хук обязан быть верен на том
    типе, который объявлен, а не на том, который сегодня приезжает.
    """
    if request.direction != "forward" or ctx.actor.kind != "agent":
        return
    command = request.command
    if isinstance(command, CreateTask) and command.span_id is None:
        raise CommandRejected(AGENT_TASK_WITHOUT_A_FACT)


@register
class CreateTask(Command):
    """Поставить задачу по клиенту: что сделать, кому и к какому сроку. \
Задача, поставленная агентом, обязана назвать фрагмент-первоисточник."""

    client_id: ClientId
    title: str = Field(
        min_length=1,
        max_length=MAX_TASK_TITLE,
        description="Что сделать. Одной фразой, как в списке дел.",
    )
    due_at: datetime = Field(description="Срок задачи. С часовым поясом.")
    assignee_user_id: uuid.UUID = Field(description="Кому поручено.")
    span_id: uuid.UUID | None = Field(
        default=None,
        description="Фрагмент-первоисточник, из которого выросла задача. Обязателен для агента.",
    )

    class Meta(CommandMeta):
        name = "task.create"
        surfaces = frozenset({"api", "agent"})
        capability = "task:create"
        # Право ШИРЕ capability: агенту оно сужено до «только со ссылкой на
        # факт». Довод, почему рубеж стоит здесь, а не в модели и не в
        # обработчике, — в докстроке модуля.
        # ``staticmethod`` — форма ``client_set_responsible`` дословно: без неё
        # ``mypy`` считает атрибут класса МЕТОДОМ и связывает первый параметр,
        # а ``Authorize`` объявлен протоколом ровно затем, чтобы связывания не
        # было (докстрока протокола в ``commands/base.py``).
        authorize = staticmethod(_an_agents_task_names_the_fact_it_grew_from)
        # REVERSIBLE, и это проверяемо: обработчик делает один INSERT, обратное
        # к нему — DELETE, и применяет его generic-механизм. Грант `delete` у
        # прикладной роли выдан ревизией `0022` ровно ради этого.
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        # `required`, как у всех agent-поверхностных команд: задача ставится
        # ходом агента по входящему событию, а перевыданное JetStream'ом
        # сообщение обязано дать одну задачу, а не две.
        idempotency = "required"
        feed = FeedSpec(record_class=RecordClass.DERIVED)

    @field_validator("title")
    @classmethod
    def _the_task_says_what_to_do(cls, value: str) -> str:
        """Схлопнуть пробелы и убедиться, что поручение есть по существу."""
        text = " ".join(value.split())
        if not text:
            raise ValueError(EMPTY_TITLE)
        return text

    @field_validator("due_at")
    @classmethod
    def _the_deadline_names_its_timezone(cls, value: datetime) -> datetime:
        """Срок обязан называть пояс.

        Проверка стоит здесь, а не в ``CHECK``-ограничении, потому что
        ограничение отвечает нарушением целостности, то есть 500-й ошибкой, — а
        ошибка целиком в пользовательском вводе (форма ``access.grant``).

        Момента «в будущем» здесь НЕ требуется, и это решение: задача бывает
        просроченной по существу — экран 21 держит для неё отдельную полосу, —
        и запрет заводить её задним числом сделал бы невозможным перенос
        реального дела в продукт.
        """
        if value.tzinfo is None:
            raise ValueError(DUE_AT_NAIVE)
        return value


@handles(CreateTask)
async def create_task(command: CreateTask, ctx: CommandContext) -> FeedFacts:
    """Проверить три ссылки, вставить строку, вернуть факты для ленты.

    Порядок проверок тот же, что у остальных команд карточки: сначала
    существование субъекта (``SubjectNotFound`` — тот же 404 и то же тело, что у
    чтения карточки), потом доменные отказы, потом запись.

    **Ссылки проверяются ЧТЕНИЕМ, а не ловлей нарушения внешнего ключа.**
    Нарушение ключа дало бы 500 и текст драйвера; чтение даёт текст, который
    прочитает человек. Разницу между «нет» и «не видно» ни один из трёх запросов
    не наблюдает и наблюдать не может — RLS отфильтровывает чужую строку до
    того, как её увидит ``where`` (форма ``client_add_note``).

    **Ссылка на факт проверяется у ВСЕХ, а не только у агента**, хотя обязательна
    она только для агента. Названная ссылка, которая никуда не ведёт, — это дно,
    которого нет, кто бы её ни назвал: человек, приславший чужой ``span_id``,
    получил бы в списке кнопку, открывающую пустоту (P6-21).
    """
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(_ASSIGNEE_SQL, (str(command.assignee_user_id),))
    if await cursor.fetchone() is None:
        raise CommandRejected(ASSIGNEE_UNKNOWN)

    if command.span_id is not None:
        # Скоуп — цепочка объединений карточки, разрешённая в транзакции
        # команды и под видимостью актора (`D-10-25`, довод у `_SPAN_SQL`).
        scope = list(await merge_chain(ctx.uow, command.client_id))
        cursor = await ctx.uow.execute(_SPAN_SQL, (str(command.span_id), scope))
        if await cursor.fetchone() is None:
            raise CommandRejected(SPAN_UNKNOWN)

    # Этап — после проверок ссылок и ДО вставки: блокировка держится до конца транзакции,
    # и отказы выше не должны стоять в очереди за чужими писателями ранга.
    cursor = await ctx.uow.execute(_FIRST_WORKING_STAGE_SQL)
    stage = await cursor.fetchone()
    if stage is None:
        raise CommandRejected(NO_WORKING_STAGE)
    stage_id = str(stage[0])
    cursor = await ctx.uow.execute(_TOP_RANK_SQL, (stage_id,))
    top = await cursor.fetchone()

    task_id = uuid.uuid4()
    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(task_id),
            str(ctx.actor.tenant),
            str(command.client_id),
            command.title,
            command.due_at,
            str(command.assignee_user_id),
            None if command.span_id is None else str(command.span_id),
            stage_id,
            rank_top(None if top is None else top[0]),
        ),
    )

    # `task_id` в payload — ЕДИНСТВЕННАЯ ниточка от бессрочной строки ленты к
    # доменной записи, и она нужна не ленте, а экрану «На сегодня»: по ней
    # строка задачи находит действие, которым поставлена, и через него —
    # `actor_kind`. Без неё TASK-03 потребовал бы колонки.
    #
    # `body` несёт ТЕКСТ задачи: в отличие от письма и заметки, текст здесь
    # короткий по объявлению (`MAX_TASK_TITLE`), и третьей копией бессрочной
    # прозы он не становится — он и есть подпись строки.
    return FeedFacts(
        title=FEED_TITLE,
        body=command.title,
        payload={"task_id": str(task_id), "due_at": command.due_at.isoformat()},
    )
