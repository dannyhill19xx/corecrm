"""Поиск и пикер ссылок — две поверхности чтения с одной формой пустого ответа.

``GET /api/search`` питает палитру ⌘K, ``GET /api/clients/lookup`` — пикер
поля-ссылки (план `01-13`). Обе отдают ту же модель страницы, что список
клиентов, и обе ограничены той же моделью видимости: границу держит
RESTRICTIVE-политика БД, а не текст этих обработчиков.

**Порядок подключения роутеров существенен.** ``/api/clients/lookup`` — это один
сегмент после ``/api/clients``, то есть он совпадает с шаблоном
``/api/clients/{client_id}`` из соседнего роутера. Starlette выбирает **первый
подошедший** маршрут, поэтому этот роутер подключается в ``api/app.py`` РАНЬШЕ
роутера клиентов; иначе ``lookup`` попадал бы в разбор идентификатора и отвечал
422 на каждый запрос. Свойство закреплено тестом, а не комментарием: порядок
``include_router`` — ровно та вещь, которую переставляют, наводя порядок в
импортах.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.clients import DEFAULT_LIMIT, MAX_LIMIT, ClientPage, InvalidCursor
from corecrm.app.queries.history_search import DEFAULT_LIMIT as HISTORY_LIMIT
from corecrm.app.queries.history_search import MAX_LIMIT as HISTORY_MAX_LIMIT
from corecrm.app.queries.history_search import (
    HistoryMatchPage,
    search_history,
)
from corecrm.app.queries.search import LOOKUP_LIMIT, lookup_clients, search_clients
from corecrm.domain.access import capability

__all__ = ["SearchResults", "router"]

router = APIRouter(tags=["search"])

#: То же право, что у списка и карточки: поиск не является отдельной привилегией,
#: он является другим способом дойти до тех же записей.
READ_CLIENTS = capability("client:read")

FORBIDDEN_DETAIL = "Недостаточно прав"
BAD_CURSOR_DETAIL = "Ссылка на продолжение списка не действует"


def _authorize(profile: Session, command: str) -> None:
    try:
        require_capability(profile.actor, READ_CLIENTS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


class SearchResults(BaseModel):
    """Две группы одной палитры: «Клиенты» и «В истории» (D-69).

    **Одна поверхность, а не две.** Вторая группа приезжает тем же запросом, что
    первая, потому что вход в поиск в продукте один — ⌘K. Второй эндпоинт
    означал бы второй способ спросить то же самое, и первым, что разошлось бы,
    стала бы форма пустого ответа: D-18 требует, чтобы «ничего не найдено» и
    «вам это не видно» совпадали дословно, а «дословно» держится ровно до тех
    пор, пока ответ один.

    Курсоры у групп РАЗНЫЕ и оба обязательны: «Показать ещё» поднимает потолок
    одной группы, не трогая другую, а общий курсор означал бы, что догрузка
    переписки перематывает список клиентов.
    """

    model_config = ConfigDict(frozen=True)

    clients: ClientPage
    history: HistoryMatchPage


@router.get("/api/search", response_model=SearchResults)
async def search(
    profile: Session,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    history_cursor: Annotated[str | None, Query(max_length=256)] = None,
    history_limit: Annotated[int, Query(ge=1, le=HISTORY_MAX_LIMIT)] = HISTORY_LIMIT,
) -> SearchResults:
    """Поиск для палитры ⌘K в границах видимости спрашивающего.

    Ответ на запрос, не нашедший ничего, и ответ на запрос, чью выдачу опустошили
    права, совпадают побайтово — различить их означало бы сообщить, что запись
    существует (D-18, правило 3). Это верно для обеих групп сразу: они лежат в
    одном теле и опустошаются одним и тем же механизмом — политикой БД.

    Обе группы читаются в ОДНОЙ транзакции: два соединения означали бы два
    момента времени, и строка, дописанная между ними, попадала бы в одну группу
    и не попадала в другую.
    """
    _authorize(profile, "search.clients")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            return SearchResults(
                clients=await search_clients(connection, query=q, cursor=cursor, limit=limit),
                history=await search_history(
                    connection, query=q, cursor=history_cursor, limit=history_limit
                ),
            )
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken


@router.get("/api/clients/lookup", response_model=ClientPage)
async def lookup(
    profile: Session,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = LOOKUP_LIMIT,
) -> ClientPage:
    """Источник пикера поля-ссылки: те же границы, та же форма пустого ответа.

    Виджет приезжает планом `01-13`; поверхность объявляется здесь, потому что
    именно она обязана быть закрыта D-18 с самого начала — значение поля-ссылки,
    чья цель невидима, отрисовывается прочерком, а её поиск не находит ничего.
    """
    _authorize(profile, "clients.lookup")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await lookup_clients(connection, query=q, limit=limit)
