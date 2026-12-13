"""Состояние канала: каналы клиента, каналы тенанта, очередь сессии. Только чтение.

Три ручки, которыми экраны узнают, что происходит с каналом. Форма — вкладка
«Настройки → Почта» (``api/mail_settings.py``) дословно: пары «подпись/значение»,
ни одного тумблера и ни одной кнопки «Проверить связь». Это конфиг, а не пульт.

**Мутационных ручек здесь нет и не будет по построению.** Включение канала, путь
к секрету и запрет по праву кладёт владелец (``app.messenger_channel`` выдаёт
прикладной роли колоночный ``update (last_seen_at)`` и ничего больше, ревизия
``0026``) — то есть «включить канал из UI» технически невозможно, а не запрещено
дисциплиной. Отправка приезжает шиной команд (``telegram.send``, план ``07-06``),
и второй путь записи здесь не заводится.

ГРАНИЦА С ``CHAN-12``, И ОНА НАЗВАНА ДОСЛОВНО
---------------------------------------------

Сводное состояние ВСЕХ каналов с диагностикой, историей падений и проверкой
достижимости — это ``CHAN-12``. **Его нет в требованиях этой фазы**, и строить
его здесь значило бы строить поверхность без требования. Когда ``CHAN-12``
придёт, он поглотит вкладку «Мессенджеры» целиком; до тех пор вкладка показывает
ровно два канала фазы и ровно то, чего требует ``CHAN-13``, — заглушку с
причиной. Запись стоит здесь затем, чтобы следующий план не начал достраивать
сюда диагностику по одной строке за раз.

ЭНДПОИНТЫ ЧТЕНИЯ ТОЧКОЙ ЭМИССИИ ВТОРОГО ДОМА ЗАГЛУШКИ НЕ ЯВЛЯЮТСЯ
------------------------------------------------------------------

Второй дом заглушки — строка ``channel.stub`` в логе эксплуатации, и у неё ровно
один писатель (:func:`corecrm.app.messenger.stub.emit_channel_stub`). Три точки
вызова названы поимённо константой
:data:`~corecrm.app.messenger.stub.STUB_EMISSION_SITES` (отказ команды · цикл
приёма · забор отправителя) и подключены планом ``07-11``. **Ни одна из них не
здесь: поверхности этого модуля точкой эмиссии заглушки не являются, и это
решение, а не забывчивость.**

Довод: чтение состояния — не обращение к каналу. Строка на каждый рендер вкладки
настроек и на каждое открытие карточки утопила бы лог тем самым событием, ради
которого он ведётся: у тенанта, не включавшего канал, каждая карточка писала бы
``not_configured``, и найти в этом потоке настоящую попытку отправки стало бы
нельзя. Заглушка пишется тогда, когда к каналу ОБРАЩАЮТСЯ, а не когда на него
смотрят. Без этой записи следующий читатель либо сочтёт эмиссию забытой и
добавит её, либо сочтёт второй дом необязательным.

ПРАВО — ``client:read``, И ЭТО ВЫБОР
-------------------------------------

Каналы клиента и очередь его сессии — это карточка: роль, которая видит запись,
но не видит, чем с ней говорят, в модели прав не существует (тот же довод, что у
ленты в ``api/history.py``). Вкладка «Мессенджеры» закрыта тем же правом по
прецеденту «Настройки → Почта»: состояние канала наблюдает тот, кто этим каналом
работает, а секретов и топологии в ответе нет по построению (``token_file`` не
входит ни в один SELECT-список ``app/queries/channels.py``).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status

from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.channels import (
    ChannelState,
    OutboundQueueItem,
    TenantChannelState,
    client_channels,
    session_outbound,
    tenant_channels,
)
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId

__all__ = ["router"]

router = APIRouter(tags=["messengers"])

#: Право поверхности — довод в докстроке модуля.
READ_CHANNELS = capability("client:read")


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену.

    Отказ не должен стоить запроса в БД — тот же порядок, что у всех
    read-поверхностей продукта.
    """
    try:
        require_capability(profile.actor, READ_CHANNELS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/clients/{client_id}/channels", response_model=list[ChannelState])
async def client_channel_state(profile: Session, client_id: uuid.UUID) -> list[ChannelState]:
    """Каналы, которыми можно говорить с этим клиентом (Экран 25).

    Карточка, которой спрашивающий не видит, отдаёт пустой список — тем же
    ответом, что и несуществующая. Различить их не может и сам обработчик:
    рубеж видимости отфильтровывает лица до того, как их увидит запрос
    (D-18, правило 4).
    """
    _authorize(profile, "clients.channels")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await client_channels(connection, client_id=ClientId(client_id))


@router.get("/api/settings/messengers", response_model=list[TenantChannelState])
async def messenger_settings(profile: Session) -> list[TenantChannelState]:
    """Оба канала фазы и их состояние — Экран 26.

    Пустого состояния у вкладки не бывает: множество строк есть реестр каналов,
    а не выборка из базы. Канал, которого у тенанта нет ни одной строкой конфига,
    показывается заглушкой ``not_configured`` — и это единственное место, где её
    видно, потому что идентичностей у неподключённого канала не бывает.
    """
    _authorize(profile, "settings.messengers")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await tenant_channels(connection)


@router.get("/api/interactions/{interaction_id}/outbound", response_model=list[OutboundQueueItem])
async def session_outbound_queue(
    profile: Session, interaction_id: uuid.UUID
) -> list[OutboundQueueItem]:
    """Очередь исходящих ЭТОЙ переписки — Экран 24.

    Спрашивается по СЕССИИ, а не по клиенту: у клиента бывает несколько каналов и
    несколько сессий, а поверхность ответа одна и стоит внутри конкретной
    раскрытой переписки (P7-08). Очередь ТЕНАНТА — предмет эксплуатации, а не
    карточки, и этой ручкой её не спросить.

    Чужая сессия и несуществующая отвечают одинаково (D-18, правило 4).
    """
    _authorize(profile, "interactions.outbound")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await session_outbound(connection, interaction_id=interaction_id)
