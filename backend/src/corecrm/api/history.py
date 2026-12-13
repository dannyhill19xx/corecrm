"""Поверхность ленты истории клиента. Только чтение.

**Заметка создаётся не здесь.** Второго пути записи не существует: заметка
приезжает через ``POST /api/commands/client.add_note``, то есть через ту же шину,
тот же журнал и тот же контроль прав, что любое другое изменение. Эндпоинт
``POST /api/clients/{id}/notes`` выглядел бы удобнее и был бы ровно тем вторым
путём, от которого защищает контракт ``import-linter``.

**Лента невидимого клиента и лента несуществующего идентификатора совпадают
побайтово, и это свойство конструкции, а не проверка.** Обработчик не спрашивает
«существует ли клиент»: RESTRICTIVE-политика ``visibility`` (план ``01-09``)
отфильтровывает строки ленты до того, как их увидит ``where``, поэтому оба случая
выполняют один и тот же SQL и оба дают пустую страницу. Отдельный 404 «такого
клиента нет» пришлось бы получать вторым запросом — и он же стал бы местом, где
два ответа однажды разойдутся.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.api.clients import BAD_CURSOR_DETAIL, FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.history_feed import (
    DEFAULT_HALF_WINDOW,
    DEFAULT_LIMIT,
    MAX_HALF_WINDOW,
    MAX_LIMIT,
    HistoryPage,
    HistorySource,
    history_feed,
    history_source,
    history_window,
)
from corecrm.app.queries.history_scale import HistoryScale, history_scale
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId

__all__ = ["router"]

router = APIRouter(tags=["history"])

#: Право на чтение ленты — то же, что на чтение карточки. Отдельного
#: ``history:read`` нет намеренно: лента — это карточка во времени, и роль,
#: которая видит запись, но не видит её историю, в модели прав не существует.
READ_CLIENTS = capability("client:read")


@router.get("/api/clients/{client_id}/history", response_model=HistoryPage)
async def history(
    profile: Session,
    client_id: uuid.UUID,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    after: Annotated[str | None, Query(max_length=256)] = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    span: uuid.UUID | None = None,
    event: uuid.UUID | None = None,
    half_window: Annotated[int, Query(ge=1, le=MAX_HALF_WINDOW)] = DEFAULT_HALF_WINDOW,
) -> HistoryPage:
    """Страница ленты истории клиента и курсоры на продолжение.

    ``before`` перематывает ленту к дате: скраббер времени обязан доводить до
    сентября 2023 за одно действие, а курсор умеет только продолжать текущую
    страницу. ``cursor`` продолжает ленту вниз, ``after`` догружает вверх.

    ``span`` и ``event`` — два вида адреса записи. Лента открывается ОКНОМ
    вокруг цели: столько же записей новее, сколько старее, и два курсора.
    Заданы оба — приоритет у ``span``: у ссылки на фрагмент есть цитата, у
    ссылки на событие её нет. Ссылка, которая никуда не ведёт, отдаёт обычную
    первую страницу.
    """
    try:
        require_capability(profile.actor, READ_CLIENTS, command="clients.history")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            if span is not None or event is not None:
                return await history_window(
                    connection,
                    ClientId(client_id),
                    span_id=span,
                    event_id=event,
                    half_window=half_window,
                    limit=limit,
                    documents=DOCUMENT_STORE,
                )
            return await history_feed(
                connection,
                ClientId(client_id),
                cursor=cursor,
                after=after,
                before=before,
                limit=limit,
                documents=DOCUMENT_STORE,
            )
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken


@router.get("/api/clients/{client_id}/history-scale", response_model=HistoryScale)
async def history_shelf(profile: Session, client_id: uuid.UUID) -> HistoryScale:
    """Плотность истории по месяцам и охват: сколько событий и с какого момента.

    Скраббер времени знает всю шкалу сразу, включая месяцы, до которых лента не
    догрузилась. Пара `event_count` + `oldest_at` — единственный источник строки
    охвата панели вопроса: строка существует до первого вопроса и остаётся при
    недоступной модели, поэтому из потока ответа прийти не может.
    """
    # Соседний путь, а не сегмент под `…/history/`: `…/history/{event_id}` уже
    # занят исходником записи, и литерал в том же месте шаблона попал бы в
    # разбор идентификатора — ровно та ловушка, которую закрепляет
    # `test_the_lookup_route_wins_over_the_card_route`. Форма
    # `…/{client_id}/history-scale` повторяет `…/{client_id}/responsible-options`
    # плана 01-13, то есть не заводит нового приёма.
    #
    # Право то же, `client:read`: шкала — это лента, показанная в другом
    # масштабе, и роли, которая видит ленту, но не видит её шкалу, в модели прав
    # не существует.
    try:
        require_capability(profile.actor, READ_CLIENTS, command="clients.history")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await history_scale(connection, ClientId(client_id))


@router.get("/api/clients/{client_id}/history/{event_id}", response_model=HistorySource)
async def history_record_source(
    profile: Session, client_id: uuid.UUID, event_id: uuid.UUID
) -> HistorySource:
    """Исходник одной записи ленты: сырое тело целиком (`CLIENT-03`).

    Путь на сегмент длиннее ленты, поэтому с её шаблоном не пересекается и
    порядок подключения роутеров не меняет.
    """
    # Довод про право живёт в комментарии, а не в докстроке: докстрока
    # обработчика уезжает в `description` публичного документа OpenAPI, и
    # рассуждение о правах оказалось бы в контракте браузера (правка `02-01`).
    #
    # Право то же, что у ленты и у карточки: исходник записи — часть той же
    # истории, и роли, которая видит строку ленты, но не имеет права прочитать
    # её текст, в модели прав не существует.
    try:
        require_capability(profile.actor, READ_CLIENTS, command="clients.history")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await history_source(connection, ClientId(client_id), event_id)

    if found is None:
        # Одна форма отказа на обе причины: «такой записи нет» и «эта запись не
        # ваша» неотличимы (D-18, правило 4). Имён объектов БД в теле нет.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found
