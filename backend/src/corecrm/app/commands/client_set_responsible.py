"""``client.set_responsible`` — передать запись другому ответственному (CLIENT-12).

**Почему это отдельная команда, а не ключ в ``client.update_fields``.**
``responsible_user_id`` — не реквизит. Ответственный является носителем
**видимости** записи (D-17): смена этого поля меняет не содержимое карточки, а
то, кто её вообще видит. Ключ в общем словаре ``fields`` означал бы, что правка
реквизитов и перекраивание доступа проходят одну и ту же проверку и оставляют
одинаковый след — и что случайный ключ в теле запроса уводит запись из-под
человека, который её только что правил. Поэтому ``CORE_FIELDS`` этого ключа не
знает и знать не должен: попытка прислать его отвергается как неизвестный.

**Три решения декларации, каждое отменяемо только осознанно.**

1. ``surfaces`` без ``"agent"``. Прецедент — ``user_set_manager.py:90-92``:
   D-19 отдаёт агенту весь тенант на чтение, но не право перекраивать чужую
   видимость. Передача записи — это решение про людей, а не про данные.
2. ``capability = "client:update"``, а не новое право ``client:reassign``.
   Новое право пришлось бы завести в ``app/defaults.py``, оно изменило бы состав
   ``app.role_capability`` и уронило ``GOLDEN_DATASET_DIGEST``
   (``tests/seed/test_determinism.py:56-67``). При этом граница, которую новое
   право провело бы, уже проведена — и проведена сильнее: предикатом поддерева в
   обработчике, который не зависит от роли вовсе (тот же довод в докстроке
   ``app/queries/team.py:14-22``).
3. ``REVERSIBLE`` без ``@compensates``. Generic-откат применяет обратный дифф из
   ``audit.change_log``; право ``update`` на ``public.client`` у прикладной роли
   есть, значит компенсация не нужна. Граница между двумя классами проведена в
   ``client_delete.py:16-27``: компенсация объявляется там, где обратный дифф
   был бы ложью, а здесь он — ровно то, что нужно.

**Ограничение поддеревом с ОБЕИХ сторон — не косметика.** Передать запись может
только тот, кто владеет ею по дереву подчинения, и только тому, кто в его же
поддереве. Первая половина не даёт обладателю временной выдачи
(``app.record_grant``) превратить срочное чтение в постоянное владение. Вторая
гарантирует, что передавший остаётся предком нового ответственного, то есть
**продолжает видеть запись**, то есть передача остаётся откатываемой: без этого
условия ``UPDATE`` отката упёрся бы в RESTRICTIVE-политику ревизии ``0005`` и
вернул бы ``rowcount = 0`` молча.

**Обе половины живут в ДЕКЛАРАЦИИ, а не в обработчике** (план ``01-23``).
До него они стояли в обработчике, и обратный путь их не спрашивал вовсе:
``action.revert`` перепроверял только ``capability``, а ``client:update`` есть у
каждой роли по умолчанию — обладатель временной выдачи получал постоянное
владение чужой записью, нажав «Откатить» на прошлой передаче
(``01-REVIEW § CR-01``). Хук :func:`authorize_set_responsible` объявлен
``Meta.authorize`` и прогоняется ОБОИМИ путями из одной точки
(``bus.apply_declared_authorization``); второго места, где написан тот же
предикат, не появилось.

**Следствие порядка, названное здесь, а не обнаруженное потом.** Предикат
владения стоит теперь ВПЕРЕДИ отсечения «ответственный не изменился». Актор, не
владеющий карточкой и приславший текущего ответственного, получит поэтому отказ
по правам, а не :data:`RESPONSIBLE_UNCHANGED`. Перемена намеренная: новый
порядок строго менее информативен для чужого, а «это не ваша запись» и «менять
нечего» отвечают на разные вопросы.

**Строка ленты не называет людей.** ``payload`` повторяет форму
``client_update_fields.py:185-189`` намеренно: кто выполнил действие, записано в
``app.action_log.actor_id``, а имена прежнего и нового ответственного в ленте
были бы новым каналом, которого до этого плана не было.
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.bus import (
    AuthorizationRequest,
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    handles,
)
from corecrm.app.commands.action_revert import REVERT_VALUE_REJECTED
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.ids import ClientId, UserId

__all__ = [
    "ASSIGNEE_UNKNOWN",
    "FEED_TITLE",
    "NOT_YOURS",
    "RESPONSIBLE_UNCHANGED",
    "SetClientResponsible",
    "authorize_set_responsible",
    "set_client_responsible",
]

#: Актор не является предком текущего ответственного, то есть запись видна ему
#: временной выдачей, а не владением. Текст не называет ни текущего
#: ответственного, ни причину, по которой запись видна: и то и другое описывает
#: чужую половину контура.
NOT_YOURS: Final = "Переназначить можно только записи своей ветки"

#: ОДИН текст на три причины: человека нет вовсе, человек неактивен, человек вне
#: поддерева. Прецедент — ``access_grant.py:102-104``; правило D-18: «нет» и «не
#: видно» неразличимы, иначе поле выбора превращается в способ перечислить штат.
ASSIGNEE_UNKNOWN: Final = "такого человека нет в контуре или он не в вашей ветке"

#: Присланный ответственный совпал с текущим. Действие без изменения оставило бы
#: в журнале строку, которой не соответствует ни одна правка, — и «Откатить» на
#: ней не откатывало бы ничего. Тот же довод, по которому отмена правки
#: реквизитов не шлёт команду вовсе.
RESPONSIBLE_UNCHANGED: Final = "Ответственный уже назначен"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Ответственный изменён"

#: Карточка читается **под своими политиками**: RESTRICTIVE-политика ревизии
#: ``0005`` уже отсекла невидимое, поэтому второго условия видимости здесь нет.
#: ``short_name`` читается тем же запросом — иначе строке ленты нечем было бы
#: заполнить ``body``, и понадобился бы второй круговой запрос.
_CURRENT_SQL: Final[LiteralString] = (
    "select responsible_user_id, short_name from public.client"
    " where id = %s and archived_at is null"
)

#: Владение записью по дереву подчинения. Пара ``(x, x, 0)`` есть в замыкании по
#: построению, поэтому собственную запись человек передаёт без особого случая.
_OWNS_SQL: Final[LiteralString] = (
    "select 1 from app.user_subtree where ancestor_id = %s and descendant_id = %s"
)

#: Получатель: в поддереве спрашивающего И действующий сотрудник. Назначить
#: работу уволенному — не отказ прав, а дефект данных, и ловится он здесь.
_ASSIGNEE_SQL: Final[LiteralString] = (
    "select 1 from app.user_subtree s"
    "  join app.app_user u on u.tenant_id = s.tenant_id and u.id = s.descendant_id"
    " where s.ancestor_id = %s and s.descendant_id = %s and u.is_active"
)

#: Обычный ``UPDATE`` одной колонки: before/after-образ пишет триггер ``zz_audit``,
#: и именно из него generic-откат соберёт обратный дифф. ``updated_at`` в
#: ``changed_cols`` не попадает (ревизия ``0004`` исключает бухгалтерские
#: колонки), поэтому ложного конфликта D-13 он не даёт.
_UPDATE_SQL: Final[LiteralString] = (
    "update public.client set responsible_user_id = %s, updated_at = now() where id = %s"
)

#: Таблица и колонка, которые команда меняет. Знание команды О СЕБЕ: механизм
#: отката собирает ``writes`` не зная ни одного имени колонки, а прочитать из
#: него нужную умеет только тот, кто её и записал.
_CLIENT_TABLE: Final = "public.client"
_RESPONSIBLE_COLUMN: Final = "responsible_user_id"


async def authorize_set_responsible(ctx: CommandContext, request: AuthorizationRequest) -> None:
    """Обе половины права передачи — один раз и на оба пути.

    Три шага, и все три — те же проверки, что до плана ``01-23`` стояли в
    обработчике. Переехали они не ради красоты: ``action.revert`` перепроверял
    только ``capability``, поэтому обратный путь их не спрашивал вовсе.

    1. **Карточка видна?** Тем же :data:`_CURRENT_SQL`, что читает обработчик —
       константа остаётся одна, второго места с тем же предикатом видимости не
       заводится. Отказ — :class:`SubjectNotFound` с тем же текстом, что стоял в
       обработчике: невидимая запись, отвечающая «не ваша ветка», превратила бы
       откат в оракул существования (D-18, правило 4).
    2. **Владение.** Актор обязан быть предком ТЕКУЩЕГО ответственного. Эта
       половина и закрывает ``CR-01``: обладатель временной выдачи предком не
       является, и обратный путь теперь спрашивает ровно это.
    3. **Значение, которое собираются записать.** На прямом пути его выбрал
       актор, на обратном — журнал.

    **Текст отказа третьего шага зависит от направления, и это не косметика.**
    На прямом пути актор ВЫБРАЛ человека, поэтому честно назвать выбор. На
    обратном человека выбрал журнал, и называть его незачем — берётся
    нейтральная константа обратного пути :data:`REVERT_VALUE_REJECTED`.

    **Цена, названная осознанно:** на прямом пути :data:`_CURRENT_SQL`
    выполняется дважды за команду — здесь ради текущего ответственного и в
    обработчике ради него же плюс ``short_name`` для ленты. Альтернатива —
    протащить прочитанную строку через :class:`AuthorizationRequest`, то есть
    заставить шину знать форму строки конкретной команды. Один запрос по
    первичному ключу в уже открытой транзакции этого не стоит.
    """
    cursor = await ctx.uow.execute(_CURRENT_SQL, (str(request.subject_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"клиента {request.subject_id} нет или он не виден")
    current_responsible = row[0]

    owns = await ctx.uow.execute(_OWNS_SQL, (str(ctx.actor.id), str(current_responsible)))
    if await owns.fetchone() is None:
        raise CommandRejected(NOT_YOURS)

    if isinstance(request.command, SetClientResponsible):
        intended = str(request.command.responsible_user_id)
        refusal = ASSIGNEE_UNKNOWN
    else:
        restored = request.writes.get(_CLIENT_TABLE, {}).get(_RESPONSIBLE_COLUMN)
        if restored is None:
            # Обратный дифф не трогает носителя видимости — проверять нечего.
            return
        intended = str(restored)
        refusal = REVERT_VALUE_REJECTED

    assignee = await ctx.uow.execute(_ASSIGNEE_SQL, (str(ctx.actor.id), intended))
    if await assignee.fetchone() is None:
        raise CommandRejected(refusal)


@register
class SetClientResponsible(Command):
    """Передать запись другому ответственному."""

    client_id: ClientId
    responsible_user_id: UserId

    class Meta(CommandMeta):
        name = "client.set_responsible"
        # Только человек: D-19 даёт агенту весь тенант на чтение, но не право
        # перекраивать чужую видимость — см. докстроку модуля, решение 1.
        surfaces = frozenset({"api"})
        capability = "client:update"
        # Право этой команды шире capability: `client:update` есть у каждой роли
        # по умолчанию, а передавать запись может только владелец её ветки.
        # `staticmethod` обязателен: без него `mypy` читает присвоенную функцию
        # как метод и требует `self`; форма обращения от этого не меняется.
        authorize = staticmethod(authorize_set_responsible)
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "optional"


@handles(SetClientResponsible)
async def set_client_responsible(command: SetClientResponsible, ctx: CommandContext) -> FeedFacts:
    """Отсечь пустую правку и переписать одну колонку.

    Три шага. **Ни одного отказа по правам здесь не осталось** — обе половины
    права объявлены декларацией (:func:`authorize_set_responsible`) и прогнаны
    шиной ДО входа сюда, одинаково прямым путём и откатом. Обработчик, который
    проверял бы их вторым разом, и был бы тем вторым местом, где предикат
    расходится с первым.

    Карточка читается первой: отказ «нет записи» обязан быть неотличим от «не
    видно» и стоить одного запроса, а ``short_name`` нужен строке ленты.
    Совпадение отсекается здесь, а не в декларации: оно не про права вовсе —
    действие без изменения оставило бы в журнале строку, которой не
    соответствует ни одна правка.
    """
    cursor = await ctx.uow.execute(_CURRENT_SQL, (str(command.client_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")
    current_responsible, short_name = row[0], str(row[1])

    if str(current_responsible) == str(command.responsible_user_id):
        raise CommandRejected(RESPONSIBLE_UNCHANGED)

    await ctx.uow.execute(_UPDATE_SQL, (str(command.responsible_user_id), str(command.client_id)))

    return FeedFacts(
        title=FEED_TITLE,
        body=short_name,
        payload={"fields": ["responsible_user_id"]},
    )
