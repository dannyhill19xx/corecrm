"""``action.revert_run`` — откатить ХОД агента целиком (AUDIT-05, уровень 2).

**Предмет отката, а не размер.** Уровень 2 отличается от уровня 1 не количеством
действий, а тем, ЧТО человек отменяет: не «эту правку», а «то, что агент сделал
по этому письму». Множество берётся селектором
(:func:`~corecrm.app.queries.revert_scope.run_scope`), а откатывает его та же
механика фазы 1 — ни строкой не переписанная.

**Здесь же живёт :func:`revert_many` — примитив «откатить МНОЖЕСТВО в одной
транзакции», которым пользуется и уровень 3.** Место выбрано так, а не третьим
модулем, по одной причине: третий модуль ради одной функции — это дом,
придуманный для симметрии, а не для содержания. Уровень 2 понадобился ей первым,
и ``action_revert_chain`` импортирует её отсюда явно.

## Почему обработчик зовёт ``revert_action`` целиком, а не собирает шаги заново

План предписывал «для каждого члена прогнать ``_requires()`` +
``apply_declared_authorization``, затем ``apply_reverse_diff``, затем проставить
``undone_by``». Это дословно тело ``revert_action`` — и оно вызывается ЦЕЛИКОМ,
функцией, а не пересобирается по шагам. Довод сильнее удобства: пересборка
означала бы второй порядок проверок рядом с первым, и первая же правка модели
прав (а она уже случалась — ``01-REVIEW § CR-01``) поправила бы один из двух.
Обе приватные детали, которые пришлось бы иначе экспортировать швом
(``_requires``, ``_restored_writes``), остаются приватными.

``bus.execute`` изнутри обработчика при этом НЕ зовётся: вызывается функция
обработчика, а не шина. Поэтому транзакция остаётся одна — та, что открыла шина
для ЭТОЙ команды, — и второго ``action_id`` не появляется.

## Почему члены множества не конфликтуют друг с другом

``revert_conflicts`` фазы 1 отвечает на вопрос «что затрёт откат ОДНОГО
действия», и для него второе действие того же хода стоит «поверх» первого:
правка того же поля с бо́льшим ``id``. Для уровня 2 это не чужая работа, а второй
член того же предмета — он тоже откатывается. Требовать у человека подтверждения
на такое значило бы показывать диалог «поверх правили» на каждом ходе из двух
действий, то есть превращать гейт D-13 в rubber-stamping ровно там, где
подтверждать нечего.

Поэтому конфликты считаются ОДИН раз и ДО применения
(:func:`~corecrm.app.queries.revert_scope.outside_conflicts`), а
``revert_action`` зовётся с ``force=True``: гейт уже отработал, и второй его
прогон внутри увидел бы вдобавок строки, которые пишет этот же откат. Тот же
вычет читает сухой прогон — иначе диалог показывал бы человеку одно, а команда
проверяла бы другое.

## Право

``capability = "action:revert"`` — то же, что у отката единицы, и второго права
не заводится. «``action:revert_run``» читалось бы как отдельный рубеж, ничего не
ограничивая: кто может откатить каждое действие хода по одному, тот может
откатить и ход. Настоящий рубеж — по-прежнему право откатываемой КОМАНДЫ, и оно
проверяется для каждого члена обеими половинами.

``surfaces = frozenset({"api"})`` — агенту команда не отдаётся ни при какой
политике: право откатывать чужие действия у актора, который эти действия и
делает, отменяет сам рубеж.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Final

from corecrm.app.bus import (
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    handles,
)
from corecrm.app.commands.action_revert import (
    NOTHING_TO_REVERT,
    RevertAction,
    RevertConflictDetected,
    revert_action,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.queries.revert_conflict import RevertConflict
from corecrm.app.queries.revert_scope import (
    outside_conflicts,
    revert_order,
    run_scope,
    run_subject,
)
from corecrm.domain.ids import ActionId, ClientId

__all__ = [
    "FEED_TITLE",
    "RUN_NOT_FOUND",
    "RevertRun",
    "RevertedSet",
    "overwritten",
    "revert_many",
    "revert_run",
]

#: Один текст на три случая: хода нет, ход в чужом тенанте, ход по другой
#: карточке. Различать их наружу нельзя (D-18, правило 4): перебирая номера
#: ходов, можно было бы пересчитать контур, не увидев ни одной записи. Константа,
#: а не f-строка, по той же причине, что :data:`~corecrm.app.commands.
#: action_revert.SUBJECT_NOT_FOUND`.
RUN_NOT_FOUND: Final = "такого хода нет"

#: Заголовок строки ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
#: Числа в заголовке нет намеренно — сколько действий откатано, видно из
#: ``payload.reverted_action_ids``, и второе представление того же числа
#: разошлось бы с первым при первом же расхождении.
FEED_TITLE: Final = "Ход агента откатан"


@register
class RevertRun(Command):
    """Откатить ход агента целиком."""

    #: Номер хода из ``app.agent_run``. Отдаётся наружу лентой действий агента.
    run_id: uuid.UUID

    #: Карточка, которой принадлежит ход. Приезжает полем команды, потому что
    #: субъект в контракте команды статичен: шина берёт его ДО открытия
    #: транзакции. Значение сверяется с журналом хода в обработчике, поэтому
    #: подставить чужую карточку нельзя (``T-06-03-03``).
    client_id: ClientId

    #: Применить откат, несмотря на чужие правки поверх. Ставится **вторым**
    #: вызовом, после того как человек увидел перечень конфликтов (D-13).
    force: bool = False

    class Meta(CommandMeta):
        name = "action.revert_run"
        surfaces = frozenset({"api"})
        capability = "action:revert"
        # Своего предиката у отката нет: он прогоняет ОБЪЯВЛЕННУЮ авторизацию
        # каждой откатываемой команды — чужую половину, а не свою.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        # Двойной клик по «Откатить ход» обязан дать один откат. Второй рубеж
        # того же свойства — условие `undone_by is null` в селекторе.
        idempotency = "required"


@dataclass(frozen=True, slots=True)
class RevertedSet:
    """Что откатило множество и что при этом затёрло.

    Две половины ответа, и обе нужны строке ленты: перечень членов отвечает на
    «сколько откатано», перечень затёртого — на «чью работу это перезаписало».
    Второй список непуст только при ``force``.
    """

    members: list[ActionId]
    overwrote: list[RevertConflict]


def overwritten(conflicts: list[RevertConflict]) -> list[dict[str, Any]]:
    """Перечень затёртого в форме, которую кладёт в ленту откат фазы 1.

    Форма повторяется дословно, потому что её читает интерфейс: две редакции
    одного перечня заставили бы UI различать, каким уровнем сделан откат, —
    а он про уровни знать не должен.
    """
    return [
        {
            "change_id": conflict.conflicting_change_id,
            "action_id": conflict.conflicting_action_id,
            "actor": conflict.display_name,
            "cols": conflict.overlapping_cols,
        }
        for conflict in conflicts
    ]


async def revert_many(
    ctx: CommandContext,
    subject_id: ClientId,
    action_ids: list[ActionId],
    *,
    force: bool,
) -> RevertedSet:
    """Откатить множество действий В ОДНОЙ транзакции — целиком или никак.

    Транзакцию открыла шина; здесь не открывается ни одной. Поэтому отказ на
    третьем члене из пяти не оставляет откатанными первые два: их откатывает та
    же транзакция, и она не коммитится. Частично откатанное множество — это
    состояние, которого никогда не было, и оно хуже неоткатанного.

    Порядок — :func:`~corecrm.app.queries.revert_scope.revert_order`, то есть
    строго убывающий: более позднее откатывается раньше.
    """
    members = revert_order(action_ids)
    if not members:
        # Тихий успех на пустом предмете дал бы строку журнала «откатано», за
        # которой ничего не стоит: человек считает работу сделанной, а она не
        # делалась.
        raise CommandRejected(NOTHING_TO_REVERT)

    outside = await outside_conflicts(ctx.uow, members)
    if outside and not force:
        raise RevertConflictDetected(outside)

    for action_id in members:
        # `force=True` намеренно: гейт D-13 уже отработал выше на ПОЛНОМ
        # множестве и с вычетом своих членов. Внутренний прогон увидел бы
        # вдобавок строки, которые пишет этот же откат, — то есть счёл бы
        # конфликтом сам себя.
        await revert_action(
            RevertAction(action_id=action_id, subject_id=subject_id, force=True), ctx
        )
    return RevertedSet(members=members, overwrote=outside)


@handles(RevertRun)
async def revert_run(command: RevertRun, ctx: CommandContext) -> FeedFacts:
    """Проверить, что ход принадлежит названной карточке, и откатить его целиком."""
    # Проверка субъекта стоит ПЕРВОЙ и до всего остального: актор, которому ход
    # не виден, не должен узнавать, есть ли в нём что откатывать (`T-06-03-02`).
    # Тем же запросом её делает сухой прогон — и это ОДНА функция, а не две
    # копии условия: разойдясь, они разошлись бы в сторону разрешения.
    if await run_subject(ctx.uow, command.run_id) != command.client_id:
        raise SubjectNotFound(RUN_NOT_FOUND)

    reverted = await revert_many(
        ctx, command.client_id, await run_scope(ctx.uow, command.run_id), force=command.force
    )

    # ОДНА строка ленты на команду, а не N: откат хода — это одно действие
    # человека, и кнопка «Откатить» под ним обязана адресовать его целиком.
    return FeedFacts(
        title=FEED_TITLE,
        body=None,
        payload={
            "run_id": str(command.run_id),
            "reverted_action_ids": [int(action_id) for action_id in reverted.members],
            "forced": command.force,
            "overwrote": overwritten(reverted.overwrote),
        },
    )
