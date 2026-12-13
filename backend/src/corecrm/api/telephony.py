"""Телефония: вкладка конфига, раскрытый звонок и байты записи. Только чтение.

Три ручки, и все три — ``GET``. Форма — ``api/mail_settings.py`` и
``api/documents.py`` дословно: пары «подпись/значение» на вкладке, поток байтов
вложением, ни одного тумблера и ни одной кнопки «Проверить связь».

МУТАЦИОННЫХ РУЧЕК ЗДЕСЬ НЕТ И НЕ БУДЕТ ПО ПОСТРОЕНИЮ
------------------------------------------------------

**Ручной кнопки «Удалить запись» фаза не строит, и это решение, а не пропуск.**
Удаление записи — СРОК ХРАНЕНИЯ тенанта, то есть конфигурация; своя кнопка была
бы вторым путём к тому же состоянию и вторым местом, где надо помнить про четыре
адреса очистки (байты, транскрипт, индекс, кэш). Одно из четырёх забыли бы — и
удалённая по закону запись продолжила бы находиться поиском. Видимое лицо
удаления — состояние ``recording_deleted``.

Текст уведомления, срок хранения и АТС контура правит администратор контура
файлом конфигурации: часть «Телефония» ``tenant configure`` зовёт команду шины
``tenant.set_telephony`` (план ``12.1-12``) — с журналом и правом
``tenant:telephony``. Она приехала ШИНОЙ, как и было обещано здесь, а не вторым
методом на этом роутере: роутер по-прежнему только читает.

ПРАВО — ``client:read``, И ЭТО ВЫБОР
-------------------------------------

Расшифровка звонка и байты записи — это КАРТОЧКА: роль, которая видит запись, но
не видит, о чём по ней говорили, в модели прав не существует (тот же довод, что
у ленты в ``api/history.py`` и у страниц документа в ``api/documents.py``).
Вкладка «Телефония» закрыта тем же правом по прецеденту «Настройки → Почта»:
состояние канала наблюдает тот, кто этим каналом работает, а секретов и
топологии в ответе нет по построению (см. докстроку
``app/telephony/settings.py``).

Отдельного права «читать расшифровки» не заводится: декоративное право хуже
отсутствующего — оно создаёт ложное представление о рубеже, ничего не
ограничивая.

РУБЕЖ ВИДИМОСТИ НАСЛЕДУЕТСЯ, А НЕ ЗАВОДИТСЯ ЗАНОВО
----------------------------------------------------

Обе ручки звонка адресуются ЗАПИСЬЮ ЛЕНТЫ (``client_id`` + ``event_id``), и
политика ``visibility`` той же карточки отфильтровывает запись ДО того, как её
увидит запрос. Прямая ссылка на файл мимо этого рубежа была бы обходом
единственного места, где видимость решается, — поэтому адрес выдаёт СЕРВЕР, а
ручка отдачи проверяет ровно то же самое соединение.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import BinaryIO, Final
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse

from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.api.documents import CHUNK_BYTES
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.documents.storage import DocumentStoreUnavailable
from corecrm.app.queries.call_report import (
    RECORDING_MIME,
    CallView,
    call_recording,
    call_view,
)
from corecrm.app.telephony.settings import TelephonySettingsView, telephony_settings
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId
from corecrm.logging import get_logger

__all__ = ["READ_TELEPHONY", "router"]

log = get_logger("corecrm.api.telephony")

router = APIRouter(tags=["telephony"])

#: Право всех трёх поверхностей — довод в докстроке модуля.
READ_TELEPHONY: Final = capability("client:read")


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену.

    Отказ не должен стоить запроса в БД — тот же порядок, что у всех
    read-поверхностей продукта.
    """
    try:
        require_capability(profile.actor, READ_TELEPHONY, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


def _attachment(filename: str) -> str:
    """``Content-Disposition`` для имени, пришедшего ИЗ-ЗА ГРАНИЦЫ ДОВЕРИЯ.

    Форма ``api/documents._attachment`` дословно и по той же причине: имя файла
    назвала АТС, а заголовок — это строка, которую разбирает клиент.
    Неэкранированные ``CR``/``LF``/кавычка в ней есть инъекция заголовка.
    ``quote`` со ``safe=""`` кодирует всё, что не является незарезервированным
    знаком.
    """
    return f"attachment; filename*=UTF-8''{quote(filename, safe='')}"


def _stream(handle: BinaryIO) -> Iterator[bytes]:
    """Байты кусками. Часовой разговор в RSS процесса API не поднимается.

    Кусок тот же, что у документов (:data:`~corecrm.api.documents.CHUNK_BYTES`),
    и берётся ОТТУДА, а не объявляется заново: два разных размера у одного
    хранилища были бы двумя ответами на вопрос «сколько держать в памяти».
    """
    with handle:
        while chunk := handle.read(CHUNK_BYTES):
            yield chunk


@router.get("/api/settings/telephony", response_model=TelephonySettingsView)
async def settings_telephony(profile: Session) -> TelephonySettingsView:
    """Текст уведомления, срок хранения и наблюдение канала — Экран 33.

    Пустого состояния у вкладки не бывает: тенант без строки конфига получает
    ``null`` во всех четырёх величинах и ``configured: false``. Это ОТВЕТ, а не
    отказ — «канал не настроен» есть состояние канала.
    """
    _authorize(profile, "settings.telephony")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await telephony_settings(connection)


@router.get("/api/clients/{client_id}/history/{event_id}/call", response_model=CallView)
async def call_of_record(profile: Session, client_id: uuid.UUID, event_id: uuid.UUID) -> CallView:
    """Раскрытый звонок: отчёт, подпись расшифровки и реплики (Экран 32).

    Звонок, расшифровка которого ещё идёт, отдаёт своё состояние и пустой список
    реплик — это ответ, а не отказ: три разных «ждать» человек читает по-разному.
    """
    # Право то же, что у ленты и у карточки: разговор — часть той же истории.
    # Довод живёт в комментарии, а не в докстроке: докстрока уезжает в публичный
    # документ OpenAPI.
    _authorize(profile, "clients.call")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await call_view(
            connection,
            client_id=ClientId(client_id),
            event_id=event_id,
            documents=DOCUMENT_STORE,
        )

    if found is None:
        # Одна форма отказа на три причины: записи нет, запись чужой карточки,
        # карточка не видна. Различие между ними и есть оракул «этот звонок
        # существует» (D-18, правило 4).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found


@router.get("/api/clients/{client_id}/history/{event_id}/recording")
async def recording_of_record(
    profile: Session, client_id: uuid.UUID, event_id: uuid.UUID
) -> StreamingResponse:
    """Байты записи — ПОТОКОМ и ЧЕРЕЗ ТОТ ЖЕ РУБЕЖ, что карточка.

    Отдаётся вложением. Заголовки объявлены оба и оба несущие: ``attachment`` не
    даёт браузеру проигрывать чужой файл во вкладке, ``nosniff`` не даёт ему
    додумать тип за нас.

    Запись, удалённая по сроку хранения, отвечает ТАК ЖЕ, как несуществующая, —
    и это свойство запроса, а не проверка здесь: ``call_recording`` гасит ссылку
    состоянием.
    """
    _authorize(profile, "clients.call_recording")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await call_recording(connection, client_id=ClientId(client_id), event_id=event_id)

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)

    try:
        # Тенант СЕССИИ (план ``12.1-07``): строку звонка вернул запрос под RLS
        # сессии, значит у строки и у сессии один тенант — и байты в его каталоге.
        handle = DOCUMENT_STORE.open(profile.actor.tenant, found.content_hash)
    except DocumentStoreUnavailable as missing:
        # Байтов нет, а доменная запись есть: том хранилища не смонтирован либо
        # файл не доехал с машины АТС. Ответ ТОТ ЖЕ, что у невидимого звонка, и
        # это не лень — различающийся ответ сделал бы поверхность оракулом
        # «запись есть, файла нет». Строка лога при этом пишется: чинит контур
        # администратор, а не тот, кто нажал.
        log.warning(
            "telephony.recording.missing",
            client_id=str(client_id),
            event_id=str(event_id),
            detail=str(missing),
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL
        ) from missing

    return StreamingResponse(
        _stream(handle),
        media_type=RECORDING_MIME,
        headers={
            "Content-Disposition": _attachment(found.filename),
            "X-Content-Type-Options": "nosniff",
        },
    )
