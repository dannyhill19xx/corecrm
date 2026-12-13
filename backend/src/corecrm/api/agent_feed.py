"""Поверхность очереди «Что происходит»: страница и два числа. Только чтение.

Мутаций здесь нет и быть не может: очередь разбирается командой
``agent.feed_triage``, откатывается ``action.revert*``, а политика меняется
``agent.policy_set`` — все они едут общей ручкой ``POST /api/commands/{name}``
или своим маршрутом отката. Поверхность, у которой нет ни одного ``POST``,
нельзя использовать для правки — это свойство конструкции, а не проверка (форма
``api/tasks.py`` и ``api/mail_settings.py``).

**Право — ``client:read``, и это выбор.** Очередь скоуплена ВИДИМОСТЬЮ карточек:
кто видит карточку, тот видит и работу агента по ней. Отдельное право «читать
очередь» провело бы рубеж, который уже проведён RLS, — то есть было бы
декоративным, а декоративное право читается как настоящее (тот же довод, по
которому у агента нет ни одной read-capability). ``agent_feed:triage`` тем более
не подходит: право РАЗБИРАТЬ очередь не обязано совпадать с правом её видеть, и
человек без права разбора обязан видеть, что происходит.

## Push через NATS→SSE НЕ введён, и это решение

Контракт требует ровно двух вещей: строки «Появилось {N}» и того, чтобы лента не
переставлялась сама (``06-UI-SPEC`` § Открытые вопросы, п. 3). Опрос дешёвой
ручки раз в :data:`NEW_ACTIONS_POLL_SECONDS` секунд даёт обе; push дал бы то же
самое, но добавил бы в поставку второй механизм доставки — его пришлось бы
отдельно поставлять, отдельно чинить и отдельно объяснять заказчику, у которого
за прокси не проходит SSE.

**Условие возврата к push названо:** если опрос станет заметен в профиле
нагрузки — то есть если число открытых вкладок × частота опроса начнёт
показываться в измерениях БД. До этого момента цена принята сознательно и
записана угрозой ``T-06-13-04`` с диспозицией ``accept``.

Что решение исполнено, проверяет узел
``test_the_api_did_not_introduce_a_second_delivery_mechanism``: он разбирает КОД
модуля, а не ищет подстроку в этом абзаце. Гейт, красный на собственном
объяснении, живёт недолго — его сужают, потом выключают, и в этой фазе так пало
два сторожа.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, status

from corecrm.api.clients import BAD_CURSOR_DETAIL, FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.agent_feed import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AgentFeedCounts,
    AgentFeedPage,
    agent_feed_counts,
    agent_feed_page,
)
from corecrm.app.queries.clients import InvalidCursor
from corecrm.domain.access import capability

__all__ = ["NEW_ACTIONS_POLL_SECONDS", "router"]

router = APIRouter(tags=["agent"])

#: Право поверхности — довод в докстроке модуля.
READ_FEED = capability("client:read")

#: Как часто лента спрашивает, не появилось ли новое.
#:
#: **Десять секунд, и число НЕ выбрано здесь заново.** Оно унаследовано у
#: ``AGENT_PENDING_POLL_MS`` фазы 5 вместе с доводом: ход агента идёт ≈76 с, и
#: секундный опрос дал бы шестьдесят запросов ради того же ответа. Константа
#: объявлена именно константой, чтобы литерал на экране не стал вторым местом
#: жительства числа (правило ``05-14``); совпадение двух домов держит узел
#: ``test_the_polling_interval_of_the_api_is_one_number_in_two_homes_that_agree``,
#: который читает исходник фронтенда.
NEW_ACTIONS_POLL_SECONDS: Final = 10


def _require_read(profile: Session) -> None:
    """Отказ ДО обращения к домену: отказ не должен стоить запроса в БД."""
    try:
        require_capability(profile.actor, READ_FEED, command="agent.feed.read")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


# ПОРЯДОК СУЩЕСТВЕНЕН НЕ БУДЕТ — и это утверждение, а не умолчание. Оба пути
# литеральные и не пересекаются (`/api/agent/feed/new` против `/api/agent/feed`),
# поэтому Starlette разведёт их при любом порядке объявления. Ручка счётчиков
# стоит первой затем, чтобы следующий читатель, добавляя сюда шаблонный маршрут
# `/api/agent/feed/{...}`, увидел уже сложившийся порядок «литерал раньше
# шаблона» — тот самый, отсутствие которого стоило фазе 3 отдельной находки
# (`/api/triage/count` уходил в разбор UUID).


@router.get("/api/agent/feed/new", response_model=AgentFeedCounts)
async def feed_counts(
    profile: Session,
    since: Annotated[int | None, Query(ge=1)] = None,
) -> AgentFeedCounts:
    """Два числа ленты: сколько появилось и сколько ждёт решения.

    ``since`` — номер самого нового действия, которое клиент уже показал.
    Без него ``appeared`` равен нулю: «нового относительно ничего» не бывает.

    Оба числа считаются под видимостью спрашивающего и одним запросом. Число в
    бейдже навигации — ``awaiting_decision``, и оно считает ТОЛЬКО ждущих
    решения: неразобранное — это работа, а не блокировка, и её объём виден на
    самом экране.
    """
    # Довод про право живёт в комментарии, а не в докстроке: докстрока уезжает в
    # `description` публичного документа OpenAPI, и рассуждение о правах
    # оказалось бы в контракте браузера (правило `02-01`).
    _require_read(profile)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await agent_feed_counts(connection, since=since)


@router.get("/api/agent/feed", response_model=AgentFeedPage)
async def feed(
    profile: Session,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    triaged: Annotated[bool, Query()] = False,
) -> AgentFeedPage:
    """Страница очереди: действия агента по всем видимым карточкам.

    По умолчанию разобранное не показывается — очередь, которая не пустеет,
    очередью не является. ``?triaged=1`` возвращает его той же лентой.

    Действия по карточкам, которых спрашивающий не видит, в ответ не попадают и
    о своём существовании не сообщают — ни строкой, ни числом.

    Пустая очередь — два пустых списка, а не 404: экран без действий рисует
    пустое состояние, а не ошибку.
    """
    _require_read(profile)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            return await agent_feed_page(
                connection, cursor=cursor, limit=limit, with_triaged=triaged
            )
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken
