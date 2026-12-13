"""Доска стадий: одна ручка чтения для Экрана 34. Только ``GET``.

Форма — ``api/pipeline.py`` и ``api/clients.py`` дословно: ``_authorize``
первой строкой, ``database.unit_of_work(profile.actor)`` (он и ставит ``SET
LOCAL app.tenant_id``), возврат модели ЗАПРОСА без перекладывания полей.
``response_model`` объявлен моделью запроса, а не отдельной моделью роутера:
вторая модель на границе — это второе объявление контракта.

КОМАНД В ЭТОМ РОУТЕРЕ НЕТ И НЕ БУДЕТ ПО ПОСТРОЕНИЮ
--------------------------------------------------

Запись в сделки — ``deal.create`` / ``deal.update`` / ``deal.move_stage`` —
приезжает на HTTP-поверхность САМА: роутер команд собирается из реестра
(``api/commands.py``, ``build_router``), и команда, объявившая ``"api"`` в
``surfaces``, получает свой URL вместе со своей схемой, своим правом и своей
записью в журнале. Метод записи, дописанный сюда, был бы вторым путём к тому
же состоянию — мимо ключа идемпотентности, мимо ``action_log`` и мимо отката.

ПРАВО — ``client:read``, ТО ЖЕ, ЧТО У СОСТАВА ВОРОНКИ
-----------------------------------------------------

Доска — это карточки, разложенные по колонкам, и видит её каждый, кто видит
карточки. Скоуп видимости внутри доски держит запрос (``join public.client``
под RESTRICTIVE-политикой), а не право: отдельное право «читать доску» было бы
декоративным — оно создавало бы ложное представление о рубеже, ничего не
ограничивая (довод ``api/pipeline.py``). Новое право потребовало бы ревизии,
backfill'а и сдвига трёх пиннингов ради нуля различий в модели прав.

КУРСОР — ИЗ-ЗА ГРАНИЦЫ ДОВЕРИЯ
------------------------------

Курсор приходит из адресной строки и подделывается тривиально.
:class:`InvalidCursor` переводится в ``400`` тем же текстом, что у списка
клиентов: ``500`` на подделанном курсоре — это отказ сервера по воле клиента
(T-10-09-03).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from corecrm.api.clients import (
    BAD_CURSOR_DETAIL,
    FORBIDDEN_DETAIL,
    NOT_FOUND_DETAIL,
    busy_denial,
    csv_download,
)
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.exports import TooManyExports
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.deals import (
    BoardView,
    ClientDeal,
    board,
    board_export,
    client_deals,
)
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId

__all__ = ["READ_DEALS", "router"]

router = APIRouter(tags=["deals"])

#: Право поверхности — довод в докстроке модуля.
READ_DEALS: Final = capability("client:read")


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену."""
    try:
        require_capability(profile.actor, READ_DEALS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/deals", response_model=BoardView)
async def deals_board(
    profile: Session,
    responsible: uuid.UUID | None = None,
    #: Курсор адресует КОЛОНКУ, а не доску: «Показать ещё» тянет одну стадию.
    #: Общий курсор на доску означал бы, что окно одной колонки двигает окна
    #: всех — и ответ на «ещё» в третьей колонке перерисовывал бы шесть.
    #: Стадию курсор несёт внутри себя (``queries/deals.py``); ``stage`` рядом
    #: с ним — сужение ответа до одной колонки и сверка, что курсор её и
    #: адресует. Это не упрощение, которое надо «починить» общим курсором.
    stage: uuid.UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> BoardView:
    """Доска стадий: колонки с шапкой (счёт, суммы по валютам, «без суммы») и окном карточек.

    Фильтр по ответственному безопасен сам по себе: RESTRICTIVE-политика не
    покажет чужие записи, даже если подставить чужой идентификатор.
    """
    _authorize(profile, "deals.board")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            found = await board(connection, responsible=responsible, cursor=cursor, stage=stage)
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found


@router.get("/api/deals/export")
async def deals_export_file(
    profile: Session,
    responsible: uuid.UUID | None = None,
    stage: uuid.UUID | None = None,
) -> StreamingResponse:
    """«Выгрузить в файл» доски стадий (Экран 34, ``DATA-05``).

    **Параметры — ТЕ ЖЕ, что у чтения доски, и ни одного сверх** (P10-26):
    выгружается текущая выдача с текущими фасетами. ``cursor`` здесь нет —
    он адресует ОКНО одной колонки, а у файла окна не бывает: выгрузка
    страницами это не выгрузка.

    **Порядок строк файла РАВЕН порядку доски** (``BOARD_ORDER`` плюс позиция
    стадии впереди): две сортировки одного списка — это два ответа на один
    вопрос. До появления этой ручки правило держала канарейка ``10-09``; она
    снята вместе с её появлением, и на её месте стоит узел равенства
    последовательностей (``tests/integration/test_export_rls.py``).

    Транзакция держится всё время отдачи тела — разбор в докстроке
    ``api/clients.py::csv_download``; форма прецедента телефонии здесь
    неприменима, потому что ``set_config(…, is_local=true)`` действует ровно
    одну транзакцию.

    ``response_model`` не объявлен: тело — файл, а не модель.
    """
    _authorize(profile, "deals.export")

    try:
        return csv_download(
            get_database(), profile.actor, board_export(responsible=responsible, stage=stage)
        )
    except TooManyExports as busy:
        raise busy_denial() from busy


@router.get("/api/clients/{client_id}/deals", response_model=list[ClientDeal])
async def client_deals_block(profile: Session, client_id: uuid.UUID) -> list[ClientDeal]:
    """Блок «Сделки» карточки клиента: строки Экрана 35 в порядке колонки доски.

    **Ручка живёт в роутере сделок, а не клиентов, хотя адрес начинается с
    карточки.** Адрес принадлежит клиенту (сделка без клиента не существует,
    ``DEAL-03``), а предмет — сделкам: модель ответа, порядок и запрос лежат в
    ``queries/deals.py``, и вторая точка входа в тот же запрос из соседнего
    модуля была бы вторым местом, где объявлен контракт блока.

    Отказ ОДИН на два случая — «карточки нет» и «карточка не видна». Различить
    их значило бы сообщить, что запись существует (D-18); запрос их не
    различает и сам — RESTRICTIVE-политика отсекает чужую строку до ``where``.

    **Пустой список — это 200, а не 404.** Карточка есть, сделок нет: блока на
    экране нет вовсе (D-72), и это ответ, а не отсутствие ответа.
    """
    _authorize(profile, "clients.deals")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await client_deals(connection, ClientId(client_id), asker=profile.actor)

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found
