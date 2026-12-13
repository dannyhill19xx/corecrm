"""Стейджинг байтов файла импорта: транспорт, и ТОЛЬКО транспорт.

ГРАНИЦА ЭТОГО РОУТЕРА, И ОНА ОБЪЯВЛЕНА, А НЕ ПОДРАЗУМЕВАЕТСЯ
-------------------------------------------------------------

``POST /api/imports/staging`` **не пишет ни строки ленты, ни строки
``app.action_log``, ни единой доменной записи.** Он кладёт байты в хранилище
контура и отвечает их ``sha256``. Доменную строку — предпросмотр
``app.import_batch`` — делает команда ``import.preview``: через шину, журнал и
права, как всякое изменение.

Формулировка взята у ``api/documents.py:1-21`` дословно, вместе с её доводом:
без этой записи следующий читатель сделает одно из двух, и оба дороги, — либо
сочтёт стейджинг ВТОРЫМ путём записи в домен (рубеж фазы 6, стоивший девяти
блокеров), либо начнёт дописывать сюда доменную логику, и «единственная
поверхность записи» перестанет быть правдой незаметно.

**Отказ стейджинга не оставляет ничего, кроме осиротевшего блоба.** Это та же
объявленная граница, что у документов, и тот же отложенный пункт
(``deferred-items.md``, ``D-08-05``): политика чистки хранилища — отдельное
решение с retention, а не строка в загрузчике.

ПОЧЕМУ ДВА ШАГА, А НЕ ОДИН
--------------------------

Причина техническая и проверяемая (``api/documents.py:22-30``).
``api/commands.py`` строит эндпоинт команды с телом ``payload: Command``, то
есть строго ``application/json``, а гейт ``tests/boundary/
test_openapi_contract.py`` требует у команды ровно ``{"post"}`` с
``requestBody.content["application/json"]``. Байты через команду не поедут.
Base64 в поле команды уехал бы в ``app.action_log.params``, который хранится
БЕССРОЧНО, — то есть список клиентов заказчика лежал бы в журнале второй раз.

ПОТОЛОК ПРОВЕРЯЕТСЯ НА КАЖДОМ КУСКЕ
-----------------------------------

:data:`~corecrm.app.imports.formats.MAX_IMPORT_BYTES` сверяется на КАЖДОМ
куске, а не по ``Content-Length``: заголовок приходит из-за границы доверия, и
потолок, сверенный после приёма, не защищает ни от чего (``T-10-16-01``).
Проверяется это узлом на ЧИСЛЕ прочитанных байтов, а не на коде ответа: ``413``
вернёт и роутер, дочитавший двадцать мегабайт.

ОПОЗНАНИЕ ФОРМАТА ПРИХОДИТ ПОСЛЕ ПРИЁМА, И РАЗМЕН ЗАПИСАН ЧИСЛОМ
-----------------------------------------------------------------

Документы опознаются на ПЕРВОМ куске (``formats.sniff``), импорт — нет, и это
замер, а не небрежность (``10-RESEARCH § 1.4, Ловушка 2``; докстрока
``app/imports/formats.py``): в книге на 50 000 строк ``xl/workbook.xml`` лежит
на смещении **6 584 727**, то есть ЗА первым куском (``CHUNK_BYTES`` — 1 МиБ),
и смещение растёт вместе с файлом всегда. Опознание по первому куску отвечало
бы «формат не принимается» на исправной книге заказчика, и отказ выглядел бы
исправным. Поэтому :func:`~corecrm.app.imports.formats.recognise` читает
ЦЕНТРАЛЬНЫЙ КАТАЛОГ zip, а зовётся она ПОСЛЕ того, как файл дочитан. Цена
названа вслух: отказ по формату приходит в конце приёма, то есть 20 МиБ
читаются двадцатью кусками зря. Правильного ответа на неправильном смещении не
даёт ни один.

ХРАНИЛИЩЕ — ТО ЖЕ, ЧТО У ДОКУМЕНТОВ, И СЛЕДСТВИЕ НАЗВАНО
---------------------------------------------------------

Адрес байтов считается из ``sha256`` и только из него (``app/documents/
storage.py``). Второй корень под тем же хэшем дал бы два ответа на вопрос
«лежат ли эти байты», а ``import.preview`` и ``document.attach`` спрашивают его
одним и тем же портом. Следствие: файл импорта живёт в том же каталоге
контура, что документы, и чистка осиротевших блобов у них общая и отложена
одним пунктом (``D-08-05``).
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Annotated, Final

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.api.auth import require_same_site
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.commands import ERROR_CODE_HEADER
from corecrm.api.deps import Session, get_database
from corecrm.api.documents import (
    CHUNK_BYTES,
    STORE_UNAVAILABLE_CODE,
    TOO_LARGE_CODE,
    TOO_LARGE_DETAIL,
    UNSUPPORTED_FORMAT_CODE,
    UNSUPPORTED_FORMAT_DETAIL,
)
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.documents.storage import DocumentStoreUnavailable
from corecrm.app.imports.formats import (
    ACCEPTED,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    accepted_mimes,
    recognise,
)
from corecrm.app.imports.sweep import PREVIEW_TTL
from corecrm.app.queries.imports import PreviewView, preview
from corecrm.domain.access import capability
from corecrm.logging import get_logger

__all__ = ["IMPORT_STORE", "AcceptedFormatView", "ImportLimits", "StagedImport", "router"]

log = get_logger("corecrm.api.imports")

router = APIRouter(tags=["imports"])

#: Хранилище байтов контура. ТО ЖЕ, что у документов, и это не переиспользование
#: ради экономии: путь считается из ``sha256`` содержимого, а порт
#: ``DocumentStore`` спрашивают обе команды. Имя своё, чтобы у узла был предмет
#: подмены, а не чтобы корней стало два.
IMPORT_STORE: Final = DOCUMENT_STORE

#: Право залить файл. То же, что требуют команды ``import.preview`` и
#: ``import.apply``: стейджинг без права дал бы всякому, кто вошёл, возможность
#: занимать диск контура файлами, на которые он всё равно не сможет сослаться.
IMPORT_CLIENTS = capability("client:import")

#: Текст отказа хранилища — тот же, что у документов: человек видит один
#: продукт, и два разных слова про одно означали бы два разных правила.
STORE_UNAVAILABLE_DETAIL: Final = "Хранилище файлов недоступно"


class StagedImport(BaseModel):
    """Байты, положенные в хранилище, и их адрес.

    ``content_hash`` — вход команды ``import.preview``. Пути в файловой системе
    в ответе нет намеренно: путь считается из хэша, и знать его вызывающему не
    нужно и не следует.
    """

    content_hash: str = Field(description="sha256 содержимого, 64 знака нижнего регистра")
    size_bytes: int = Field(description="Размер принятых байтов")
    filename: str = Field(description="Имя файла, как его прислал браузер. Метаданное показа")
    mime: str = Field(description="MIME, определённый по СОДЕРЖИМОМУ файла")
    format: str = Field(description="Вид файла словом: CSV либо XLSX")


class AcceptedFormatView(BaseModel):
    """Формат в ответе ручки лимитов — ровно то, что нужно интерфейсу."""

    mime: str
    extension: str
    label: str


class ImportLimits(BaseModel):
    """Единственный дом ЧЕТЫРЁХ ответов для интерфейса (P8-28).

    Все четыре приезжают с сервера, и каждый — потому, что его дом на сервере:
    потолок байтов и потолок строк объявлены каталогом форматов и измерены
    (``10-RESEARCH § 1.3``), срок предпросмотра — константой домена
    (``app/imports/sweep.PREVIEW_TTL``), список форматов — самим каталогом.
    Литерал «Принимаются CSV и XLSX» во фронтенде пережил бы день, когда XLSX
    перестанет проходить приёмку, и соврал бы молча.
    """

    max_bytes: int
    max_rows: int
    preview_ttl_hours: int
    accepted_formats: list[AcceptedFormatView]


def _refuse(code: str, http_status: int, detail: str) -> HTTPException:
    """Отказ формой ``api/commands.py``: код заголовком, тело как у чтения.

    Тело остаётся ``{"detail": ...}`` с одним ключом — побайтовый контракт
    поверхности чтения. Две формы отказа в одном API означали бы, что
    вызывающий обязан знать, к какой из них готовиться.
    """
    return HTTPException(status_code=http_status, detail=detail, headers={ERROR_CODE_HEADER: code})


def _require(profile: Session, *, command: str) -> None:
    try:
        require_capability(profile.actor, IMPORT_CLIENTS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/imports/limits", response_model=ImportLimits)
async def limits(profile: Session) -> ImportLimits:
    """Потолки, срок и принимаемые форматы — числами и списком, а не текстом.

    Право спрашивается то же, что на загрузку: ручка отвечает на вопрос «что я
    могу загрузить», и тому, кто загружать не может, отвечать на него нечего.
    """
    _require(profile, command="imports.limits")
    return ImportLimits(
        max_bytes=MAX_IMPORT_BYTES,
        max_rows=MAX_IMPORT_ROWS,
        # Час — единица подписи экрана («Предпросмотр хранится 24 часа»), и
        # переводится она ЗДЕСЬ, из единственного дома числа. Отдавать секунды
        # значило бы отдать фронтенду вторую формулу деления.
        preview_ttl_hours=int(PREVIEW_TTL.total_seconds() // 3600),
        accepted_formats=[
            AcceptedFormatView(mime=item.mime, extension=item.extension, label=item.label)
            for item in ACCEPTED
        ],
    )


@router.post(
    "/api/imports/staging",
    response_model=StagedImport,
    status_code=status.HTTP_200_OK,
)
async def stage(
    request: Request,
    profile: Session,
    file: Annotated[UploadFile, File(description="Один файл. Байты, и ничего кроме байтов")],
) -> StagedImport:
    """Принять байты потоком, посчитать ``sha256`` ПО МЕРЕ чтения, опознать, перенести.

    Порядок действий — часть предмета, а не деталь реализации:

    1. потолок сверяется на КАЖДОМ куске — иначе он не защищает ни от чего;
    2. хэш считается по мере чтения — байты не поднимаются в память целиком;
    3. формат опознаётся ПОСЛЕ приёма, по центральному каталогу zip (размен
       записан числом в шапке модуля);
    4. перенос в конечное имя одним ``os.replace``.

    На любом отказе временный файл убирает контекст стейджинга, и под конечным
    именем не появляется НИЧЕГО.
    """
    require_same_site(request)
    _require(profile, command="imports.staging")

    digest = hashlib.sha256()
    size = 0
    try:
        with IMPORT_STORE.staging() as temp_path:
            with temp_path.open("wb") as sink:
                while chunk := await file.read(CHUNK_BYTES):
                    size += len(chunk)
                    if size > MAX_IMPORT_BYTES:
                        log.info("imports.staging.refused", code=TOO_LARGE_CODE, read_bytes=size)
                        raise _refuse(
                            TOO_LARGE_CODE,
                            status.HTTP_413_CONTENT_TOO_LARGE,
                            TOO_LARGE_DETAIL,
                        )
                    digest.update(chunk)
                    sink.write(chunk)

            # Файл дочитан и закрыт — только теперь у zip есть конец, в котором
            # лежит центральный каталог. Пустой файл опознание тоже отвергает:
            # ни каталога, ни декодируемой головы у него нет.
            mime = recognise(temp_path)
            if mime not in accepted_mimes():
                log.info(
                    "imports.staging.refused",
                    code=UNSUPPORTED_FORMAT_CODE,
                    recognised=mime,
                    claimed=file.content_type,
                )
                raise _refuse(
                    UNSUPPORTED_FORMAT_CODE,
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    UNSUPPORTED_FORMAT_DETAIL,
                )
            content_hash = digest.hexdigest()
            # Каталог ТЕНАНТА СЕССИИ (план ``12.1-07``): тот же тенант спросит
            # хранилище командой ``import.preview`` и прочтёт файл процессом
            # ``importparse`` по тенанту партии.
            IMPORT_STORE.put(profile.actor.tenant, temp_path, content_hash)
    except DocumentStoreUnavailable as failure:
        # Отказ хранилища — НЕ пятисотка: это объявленное состояние контура
        # (канон 10 §1). Пятисотка читалась бы как дефект продукта и отправила
        # бы искать его в коде, а не в монтировании тома.
        log.warning("imports.staging.store_unavailable", detail=str(failure))
        raise _refuse(
            STORE_UNAVAILABLE_CODE,
            status.HTTP_503_SERVICE_UNAVAILABLE,
            STORE_UNAVAILABLE_DETAIL,
        ) from failure

    log.info("imports.staging.accepted", content_hash=content_hash, size_bytes=size, mime=mime)
    return StagedImport(
        content_hash=content_hash,
        size_bytes=size,
        filename=file.filename or "",
        mime=mime,
        format=next(item.label for item in ACCEPTED if item.mime == mime),
    )


@router.get("/api/imports/{import_id}", response_model=PreviewView)
async def read_preview(profile: Session, import_id: uuid.UUID) -> PreviewView:
    """Предпросмотр по адресу — ВЕСЬ, включая срок и состояние.

    Просроченная строка отдаётся наравне с живой: истечение — объявленное
    состояние экрана (состояние 8 Экрана 37), а не фильтр. Довод целиком — в
    докстроке ``app/queries/imports.py``.
    """
    _require(profile, command="imports.preview")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await preview(connection, import_id)

    if found is None:
        # Одна форма отказа на две причины: строки нет и строка чужого тенанта.
        # Различить их не может и сам обработчик — RLS отсекает чужую строку до
        # того, как её увидит `where` (D-18, правило 4).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found
