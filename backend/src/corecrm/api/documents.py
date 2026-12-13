"""Стейджинг байтов документа: транспорт, и ТОЛЬКО транспорт.

ГРАНИЦА ЭТОГО РОУТЕРА, И ОНА ОБЪЯВЛЕНА, А НЕ ПОДРАЗУМЕВАЕТСЯ
-------------------------------------------------------------

``POST /api/documents/staging`` **не пишет ни строки ленты, ни строки
``app.action_log``, ни единой доменной записи.** Он кладёт байты в хранилище
контура и отвечает их ``sha256``. Доменную запись делает команда
``document.attach`` — через шину, журнал и права, как всякое изменение.

Без этой записи следующий читатель сделает одно из двух, и оба дороги: либо
сочтёт стейджинг ВТОРЫМ путём записи в домен (рубеж фазы 6, стоивший девяти
блокеров), либо начнёт дописывать сюда доменную логику, и «единственная
поверхность записи» перестанет быть правдой незаметно.

**Отказ стейджинга не оставляет ничего, кроме осиротевшего блоба** — файла в
хранилище, на который никто не сослался. Это ОБЪЯВЛЕННАЯ граница, а не забытая
работа: чистка хранилища отложена явно (``deferred-items.md``, ``D-08-05``),
потому что откат удаления документа не должен терять файл (D-12), а значит
политика чистки — отдельное решение с retention, а не строка в загрузчике.

ПОЧЕМУ ДВА ШАГА, А НЕ ОДИН
--------------------------

Причина техническая и проверяемая. ``api/commands.py`` строит эндпоинт команды с
телом ``payload: Command``, то есть строго ``application/json``, а гейт
``tests/boundary/test_openapi_contract.py`` требует у команды ровно ``{"post"}``
с ``requestBody.content["application/json"]``. Байты через команду не поедут.
Base64 в поле команды уехал бы в ``app.action_log.params``, который хранится
БЕССРОЧНО, — то есть каждый загруженный договор лежал бы в журнале второй раз.

ПОТОЛОК ПРОВЕРЯЕТСЯ ДО ТОГО, КАК ФАЙЛ ДОЧИТАН
---------------------------------------------

``MAX_UPLOAD_BYTES`` сверяется на каждом куске, а не после чтения: иначе
«загрузка как способ занять диск» (T-08-03-03) работала бы ровно один раз на
файл любого размера. Число живёт в ``app/documents/storage.py`` и приезжает
интерфейсу ручкой ``GET /api/documents/limits`` (P8-28) — во фронтенде его
копии нет.

MIME ОПРЕДЕЛЯЕТСЯ ПО СИГНАТУРЕ СОДЕРЖИМОГО
------------------------------------------

Заголовок мультипарта и расширение имени — это то, что сказал браузер, а браузер
сказал то, что прочитал в имени файла (T-08-03-04). Опознание идёт по первым
байтам потока (``formats.sniff``), и текстовый файл, переименованный в ``.pdf``,
отвергается здесь, а не ломается в разборе через план.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from typing import Annotated, BinaryIO, Final
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.api.auth import require_same_site
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.commands import ERROR_CODE_HEADER
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.documents.formats import ACCEPTED, accepted_mimes, sniff
from corecrm.app.documents.storage import MAX_UPLOAD_BYTES, DocumentStoreUnavailable
from corecrm.app.queries.documents import (
    DocumentFieldRow,
    DocumentPagesView,
    client_document_fields,
    document_file,
    document_pages,
)
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId
from corecrm.logging import get_logger

__all__ = [
    "CHUNK_BYTES",
    "STORE_UNAVAILABLE_CODE",
    "TOO_LARGE_CODE",
    "TOO_LARGE_DETAIL",
    "UNSUPPORTED_FORMAT_CODE",
    "UNSUPPORTED_FORMAT_DETAIL",
    "DocumentLimits",
    "StagedDocument",
    "router",
]

log = get_logger("corecrm.api.documents")

router = APIRouter(tags=["documents"])

#: Право положить документ. То же, что требует команда ``document.attach``:
#: стейджинг без права дал бы всякому, кто вошёл, возможность занимать диск
#: контура файлами, на которые он всё равно не сможет сослаться (T-08-03-03 и
#: T-08-03-05 разом).
CREATE_DOCUMENTS = capability("document:create")

#: Право прочитать полку карточки. То же ``client:read``, что у блока «Каналы»,
#: и по тому же доводу: роль, которая видит запись, но не видит, что из этой
#: записи извлечено, в модели прав не существует. Отдельного «читать документы»
#: права нет и не заводится — документ виден через ленту карточки (``0028``).
READ_CLIENT = capability("client:read")

#: Размер куска чтения. 1 МиБ — компромисс между числом системных вызовов и
#: RSS процесса: поток не поднимается в память целиком ни на одном размере
#: файла, а 20 МиБ потолка читаются двадцатью кусками.
CHUNK_BYTES: Final = 1 << 20

#: Файл больше потолка. Код машиночитаемый — форма выбирает свою строку по
#: НЕМУ, а не сравнением русского текста: сравнение текста сделало бы
#: ``copy.ts`` вторым домом формулировки.
TOO_LARGE_CODE: Final = "too_large"

#: Формат не принимается — по СОДЕРЖИМОМУ, а не по расширению.
UNSUPPORTED_FORMAT_CODE: Final = "unsupported_format"

#: Хранилище байтов недоступно: нет прав, нет места, нет каталога.
STORE_UNAVAILABLE_CODE: Final = "store_unavailable"

#: Тексты отказов. Число потолка В ТЕКСТЕ НЕ НАЗЫВАЕТСЯ: оно приезжает ручкой
#: ``limits``, и повторённое здесь стало бы вторым домом, расходящимся с первым
#: молча — ровно в тот день, когда потолок изменят.
TOO_LARGE_DETAIL: Final = "Файл больше допустимого размера"
UNSUPPORTED_FORMAT_DETAIL: Final = "Этот формат файла не принимается"
STORE_UNAVAILABLE_DETAIL: Final = "Хранилище документов недоступно"


class StagedDocument(BaseModel):
    """Байты, положенные в хранилище, и их адрес.

    ``content_hash`` — вход команды ``document.attach``. Ответ намеренно НЕ
    содержит пути в файловой системе: путь считается из хэша, и знать его
    вызывающему не нужно и не следует.
    """

    content_hash: str = Field(description="sha256 содержимого, 64 знака нижнего регистра")
    size_bytes: int = Field(description="Размер принятых байтов")
    filename: str = Field(description="Имя файла, как его прислал браузер. Метаданное показа")
    mime: str = Field(description="MIME, определённый по СИГНАТУРЕ содержимого")


class AcceptedFormatView(BaseModel):
    """Формат в ответе ручки лимитов — ровно то, что нужно интерфейсу."""

    mime: str
    extension: str
    label: str


class DocumentLimits(BaseModel):
    """Единственный дом потолка и списка форматов ДЛЯ ИНТЕРФЕЙСА (P8-28).

    Список приезжает с сервера, потому что состав форматов решает ЗАМЕР
    (``app/documents/formats.py``, D-13), и продублированный во фронтенде он
    обещал бы пользователю то, чего сервер не принимает, — начиная с первого
    дня, когда замер изменит состав.
    """

    max_bytes: int
    accepted: list[AcceptedFormatView]


def _refuse(code: str, http_status: int, detail: str) -> HTTPException:
    """Отказ формой ``api/commands.py``: код заголовком, тело как у чтения.

    Тело остаётся ``{"detail": ...}`` с одним ключом — побайтовый контракт
    поверхности чтения. Две формы отказа в одном API означали бы, что
    вызывающий обязан знать, к какой из них готовиться.
    """
    return HTTPException(status_code=http_status, detail=detail, headers={ERROR_CODE_HEADER: code})


@router.get("/api/documents/limits", response_model=DocumentLimits)
async def limits(profile: Session) -> DocumentLimits:
    """Потолок и принимаемые форматы — числом и списком, а не текстом.

    Право спрашивается то же, что на загрузку: ручка отвечает на вопрос «что я
    могу загрузить», и тому, кто загружать не может, отвечать на него нечего.
    """
    try:
        require_capability(profile.actor, CREATE_DOCUMENTS, command="documents.limits")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    return DocumentLimits(
        max_bytes=MAX_UPLOAD_BYTES,
        accepted=[
            AcceptedFormatView(mime=item.mime, extension=item.extension, label=item.label)
            for item in ACCEPTED
        ],
    )


@router.post(
    "/api/documents/staging",
    response_model=StagedDocument,
    status_code=status.HTTP_200_OK,
)
async def stage(
    request: Request,
    profile: Session,
    file: Annotated[UploadFile, File(description="Один файл. Байты, и ничего кроме байтов")],
) -> StagedDocument:
    """Принять байты потоком, посчитать ``sha256`` ПО МЕРЕ чтения, перенести.

    Порядок действий — часть предмета, а не деталь реализации:

    1. первый кусок опознаёт формат — отказ по сигнатуре приходит ДО того, как
       прочитан весь файл;
    2. потолок сверяется на КАЖДОМ куске — иначе он не защищает ни от чего;
    3. хэш считается по мере чтения — байты не поднимаются в память целиком;
    4. перенос в конечное имя одним ``os.replace``.

    На любом отказе временный файл убирает контекст стейджинга, и под конечным
    именем не появляется НИЧЕГО.
    """
    require_same_site(request)
    try:
        require_capability(profile.actor, CREATE_DOCUMENTS, command="documents.staging")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    digest = hashlib.sha256()
    size = 0
    mime: str | None = None
    try:
        with DOCUMENT_STORE.staging() as temp_path:
            with temp_path.open("wb") as sink:
                while chunk := await file.read(CHUNK_BYTES):
                    if mime is None:
                        # Опознание на ПЕРВОМ куске: отказ по формату не обязан
                        # ждать, пока приедет двадцатый мегабайт.
                        mime = sniff(chunk)
                        if mime not in accepted_mimes():
                            log.info(
                                "documents.staging.refused",
                                code=UNSUPPORTED_FORMAT_CODE,
                                sniffed=mime,
                                claimed=file.content_type,
                            )
                            raise _refuse(
                                UNSUPPORTED_FORMAT_CODE,
                                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                UNSUPPORTED_FORMAT_DETAIL,
                            )
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        log.info("documents.staging.refused", code=TOO_LARGE_CODE, read_bytes=size)
                        raise _refuse(
                            TOO_LARGE_CODE,
                            status.HTTP_413_CONTENT_TOO_LARGE,
                            TOO_LARGE_DETAIL,
                        )
                    digest.update(chunk)
                    sink.write(chunk)
            if mime is None:
                # Пустой файл: ни одного куска не пришло, опознавать нечего.
                raise _refuse(
                    UNSUPPORTED_FORMAT_CODE,
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    UNSUPPORTED_FORMAT_DETAIL,
                )
            content_hash = digest.hexdigest()
            # Байты ложатся в каталог ТЕНАНТА СЕССИИ (план ``12.1-07``,
            # ``D-09-20``): тот же тенант спросит хранилище командой
            # ``document.attach`` (``ctx.actor.tenant``) — другого источника
            # тенанта у пары нет.
            DOCUMENT_STORE.put(profile.actor.tenant, temp_path, content_hash)
    except DocumentStoreUnavailable as failure:
        # Отказ хранилища — НЕ пятисотка: это объявленное состояние контура, и
        # называется оно вслух (канон 10 §1). Пятисотка читалась бы как дефект
        # продукта и отправила бы искать его в коде, а не в монтировании тома.
        log.warning("documents.staging.store_unavailable", detail=str(failure))
        raise _refuse(
            STORE_UNAVAILABLE_CODE,
            status.HTTP_503_SERVICE_UNAVAILABLE,
            STORE_UNAVAILABLE_DETAIL,
        ) from failure

    log.info(
        "documents.staging.accepted",
        content_hash=content_hash,
        size_bytes=size,
        mime=mime,
    )
    return StagedDocument(
        content_hash=content_hash,
        size_bytes=size,
        filename=file.filename or "",
        mime=mime,
    )


@router.get(
    "/api/clients/{client_id}/document-fields",
    response_model=list[DocumentFieldRow],
)
async def client_fields(profile: Session, client_id: uuid.UUID) -> list[DocumentFieldRow]:
    """Извлечённые поля клиента — блок «Из документов» на полке (Экран 30).

    Карточка, которой спрашивающий не видит, отдаёт ПУСТОЙ СПИСОК — тем же
    ответом, что и несуществующая, и тем же, что и карточка без единого
    извлечённого поля. Различить их не может и сам обработчик: рубеж видимости
    отфильтровывает строки до того, как их увидит запрос (D-18, правило 4).

    ``200`` с пустым списком, а не ``404``: полей у клиента может не быть ни
    одного, и тогда блока на экране просто нет (D-72). ``404`` сказал бы «такой
    карточки нет» — то есть соврал бы про карточку, которая открыта.
    """
    try:
        require_capability(profile.actor, READ_CLIENT, command="clients.document_fields")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await client_document_fields(connection, client_id=ClientId(client_id))


# ---------------------------------------------------------------------------
# Экран 29: страницы раскрытого документа и отдача исходного файла
# ---------------------------------------------------------------------------
#
# АДРЕС ОБЕИХ РУЧЕК — ЗАПИСЬ ЛЕНТЫ, И ОН НЕ ВЫБРАН ЗДЕСЬ, А УЖЕ ВЫДАН БРАУЗЕРУ.
#
# ``history_feed.DOCUMENT_FILE_HREF`` собран планом ``08-07`` в форме
# ``/api/clients/{client_id}/history/{event_id}/file`` и сопровождён строкой
# «сам эндпоинт отдачи приходит планом 08-09». Ручка по ``document_id`` ответила
# бы 404 на каждое нажатие «Скачать файл»: строка ленты ``document_id`` не несёт
# вовсе. Разбор — в докстроке ``app/queries/documents.py``.
#
# ПОЧЕМУ РУЧКИ ЖИВУТ В ЭТОМ РОУТЕРЕ, А НЕ В ``api/history.py``
#
# Модуль роутера и префикс пути — разные вещи, и прецедент стоит двумя строками
# выше: ``GET /api/clients/{client_id}/document-fields`` живёт здесь же с плана
# ``08-08``. Предмет этих ручек — ДОКУМЕНТ, и его дом — этот файл; лента о
# страницах не знает ничего и знать не должна.


def _attachment(filename: str) -> str:
    """Значение ``Content-Disposition`` для имени, пришедшего ИЗ-ЗА ГРАНИЦЫ.

    ``filename`` приехал из мультипарта, то есть из-за границы доверия
    (``T-08-03-01``), и в заголовок он попадает ТОЛЬКО процентным кодированием.
    Причина не в кириллице: заголовок — это строка, которую разбирает клиент, и
    неэкранированные ``CR``/``LF``/кавычка в ней есть инъекция заголовка.
    ``quote`` со ``safe=""`` кодирует всё, что не является незарезервированным
    знаком, — то есть и перевод строки, и кавычку, и точку с запятой.

    Формы ДВЕ («``filename``» и «``filename*``») здесь НЕТ намеренно: ASCII-
    запасное имя пришлось бы откуда-то взять, и оно стало бы вторым именем файла
    — тем, которое человек увидит в загрузках вместо настоящего. ``filename*``
    (RFC 5987/6266) понимают все живые браузеры.
    """
    return f"attachment; filename*=UTF-8''{quote(filename, safe='')}"


def _stream(handle: BinaryIO) -> Iterator[bytes]:
    """Байты кусками. Файл на 20 МБ в RSS процесса API не поднимается.

    Цена чтения целиком видна только под нагрузкой: один скан на двадцать
    мегабайт умножается на число одновременных нажатий. Кусок тот же, что у
    приёма (:data:`CHUNK_BYTES`), — два разных размера у одного файла были бы
    двумя ответами на вопрос «сколько держать в памяти».
    """
    with handle:
        while chunk := handle.read(CHUNK_BYTES):
            yield chunk


@router.get(
    "/api/clients/{client_id}/history/{event_id}/pages",
    response_model=DocumentPagesView,
)
async def document_pages_of_record(
    profile: Session, client_id: uuid.UUID, event_id: uuid.UUID
) -> DocumentPagesView:
    """Страницы раскрытого документа и ПОЛНЫЙ отчёт разбора (Экран 29).

    Страницы идут по возрастанию номера, страница 1 сверху. Страница без
    текстового слоя присутствует В ОТВЕТЕ записью с пустым текстом, а не
    пропускается: пропущенная страница на экране неотличима от несуществующей.

    Документ, разбор которого ещё идёт, отдаёт готовые страницы и своё
    состояние — это ответ, а не отказ.
    """
    # Право то же, что у ленты и у карточки: страницы документа — часть той же
    # истории, и роли, которая видит строку ленты, но не имеет права прочитать
    # её содержимое, в модели прав не существует. Довод живёт в комментарии, а
    # не в докстроке: докстрока уезжает в публичный документ OpenAPI.
    try:
        require_capability(profile.actor, READ_CLIENT, command="clients.document_pages")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await document_pages(connection, client_id=ClientId(client_id), event_id=event_id)

    if found is None:
        # Одна форма отказа на три причины: записи нет, запись чужой карточки,
        # карточка не видна. Форма — та же, что у исходника записи в
        # `api/history.py`, и текст тот же `NOT_FOUND_DETAIL`.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found


@router.get("/api/clients/{client_id}/history/{event_id}/file")
async def document_file_of_record(
    profile: Session, client_id: uuid.UUID, event_id: uuid.UUID
) -> StreamingResponse:
    """Исходный файл документа — ПОТОКОМ и ЧЕРЕЗ ТОТ ЖЕ РУБЕЖ, что карточка.

    Отдаётся вложением. Заголовки объявлены оба и оба несущие: ``attachment``
    не даёт браузеру рендерить PDF из недоверенного источника (встроенный
    JavaScript и внешние ссылки внутри файла — это ``T-08-09-02``), ``nosniff``
    не даёт ему додумать тип за нас.

    Байты адресуются по записи ленты, а НЕ по хэшу содержимого: хэш в адресе был
    бы оракулом «есть ли у вас ЭТОТ файл» (``T-08-07-01``).
    """
    try:
        require_capability(profile.actor, READ_CLIENT, command="clients.document_file")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await document_file(connection, client_id=ClientId(client_id), event_id=event_id)

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)

    try:
        # Тенант СЕССИИ, а не строки: запрос выше идёт под RLS сессии, и строку
        # чужого контура он не вернул бы — значит у строки и у сессии один тенант.
        handle = DOCUMENT_STORE.open(profile.actor.tenant, found.content_hash)
    except DocumentStoreUnavailable as missing:
        # Байтов нет, а доменная запись есть: том хранилища не смонтирован либо
        # блоб не доехал. Ответ ТОТ ЖЕ, что у невидимого документа, и это не
        # лень — различающийся ответ сделал бы поверхность оракулом «запись
        # есть, файла нет», то есть рассказал бы про чужой контур больше, чем
        # человеку положено. Строка лога при этом пишется: чинит контур
        # администратор, а не тот, кто нажал.
        log.warning(
            "documents.file.missing",
            client_id=str(client_id),
            event_id=str(event_id),
            detail=str(missing),
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL
        ) from missing

    return StreamingResponse(
        _stream(handle),
        media_type=found.mime,
        headers={
            "Content-Disposition": _attachment(found.filename),
            "X-Content-Type-Options": "nosniff",
        },
    )
