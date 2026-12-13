"""Поверхность списка клиентов и карточки.

Два эндпоинта, и оба — только чтение. Запись приезжает шиной команд (план
`01-08`) и правкой реквизитов (план `01-15`); заводить здесь ещё один путь
записи означало бы завести второй способ изменить данные мимо `action_log`.

**404 не объясняет причину.** Несуществующий идентификатор и запись, которой
спрашивающий не видит, дают один и тот же статус и одно и то же тело (D-18,
правило 4). Различить их не может и сам обработчик: RLS отфильтровывает чужую
строку до того, как её увидит запрос, поэтому `client_card` возвращает `None` в
обоих случаях одинаково — это свойство конструкции, а не дисциплина.

**Ни `total`, ни `total_count`.** Модель страницы объявлена в слое приложения и
содержит ровно два поля. Контракт-тест на весь OpenAPI приезжает планом `01-09`;
до него свойство держат тест страницы и текстовый гейт по `app/queries`.

ВЫГРУЗКА В ФАЙЛ ЖИВЁТ ЗДЕСЬ ОБЩИМ ДОМОМ (план `10-12`)
------------------------------------------------------

`csv_download` — единственное место, где собирается ответ-файл, и зовут его
две поверхности закрытого списка: список клиентов (Экран 2) отсюда и доска
стадий (Экран 34) из `api/deals.py`. Дом здесь, а не там, по тому же доводу,
по которому отсюда же едут `FORBIDDEN_DETAIL`, `NOT_FOUND_DETAIL` и
`BAD_CURSOR_DETAIL`: клиенты — первая поверхность продукта, и вторая копия
заголовков выгрузки разошлась бы с первой ровно так, как расходятся все копии.

**Транзакция держится ВСЁ ВРЕМЯ ОТДАЧИ ТЕЛА, и это единственное такое место
продукта.** Разбор — в докстроке самой `csv_download`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from corecrm.adapters.db.uow import Database
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.exports import (
    CSV_MEDIA_TYPE,
    EXPORT_SLOTS,
    Slice,
    TooManyExports,
    csv_chunks,
    export_filename,
    stream_rows,
)
from corecrm.app.queries.assignees import AssigneeOption, assignable_responsibles
from corecrm.app.queries.client_card import ClientCardView, client_card
from corecrm.app.queries.clients import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    ClientPage,
    InvalidCursor,
    clients_export,
    list_clients,
)
from corecrm.app.queries.facets import ResponsibleOption, responsible_facet
from corecrm.domain.access import Capability, capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, UserId

__all__ = ["TOO_MANY_EXPORTS_DETAIL", "csv_download", "router"]

router = APIRouter(tags=["clients"])

#: Право, без которого поверхность не открывается. Есть у всех трёх ролей: не
#: видеть клиентов вовсе — это не роль, это отсутствие доступа в контур.
READ_CLIENTS = capability("client:read")

#: Право ДЕЙСТВИЯ, ради которого существует список «кому можно назначить».
#:
#: Совпадает с ``SetClientResponsible.Meta.capability`` — совпадение охраняется
#: узлом ``test_responsible.py::test_the_options_surface_is_gated_on_the_action_it_serves``,
#: а не комментарием. Читать его прямо из класса команды нельзя: HTTP-поверхность
#: чтения не должна зависеть от модуля записи, чтобы «список людей» не
#: подтягивал за собой обработчик передачи записи.
#:
#: Почему не ``client:read``: ``app.role_capability`` — это данные тенанта, а не
#: константа сборки. Тенант, выдавший роли только чтение, отдал бы ей перечень
#: имён всего своего поддерева — поверхность, которую ``GET /api/settings/team``
#: намеренно держит за ``user:read`` (``01-REVIEW § WR-04``).
UPDATE_CLIENTS = capability("client:update")

#: Отказ не называет недостающее право: имя capability описывает модель прав
#: контура. В логе оно есть (`authz.denied`), в ответе — нет.
FORBIDDEN_DETAIL = "Недостаточно прав"

#: Тело 404. Дословно совпадает с заголовком Экрана 8 во фронтенде
#: (`NOT_FOUND_TITLE` в `frontend/src/lib/copy.ts`). Ни слова про доступ, права
#: или администратора — иначе ответ сообщает, что запись существует.
NOT_FOUND_DETAIL = "Такой записи нет"

#: Тело 400 на испорченный курсор. Курсор непрозрачен, поэтому объяснять, чем
#: именно он плох, нечего и незачем.
BAD_CURSOR_DETAIL = "Ссылка на продолжение списка не действует"

#: Тело 429 при исчерпанном потолке одновременных выгрузок.
#:
#: Отказ ОБЪЯВЛЕН, а не заменён ожиданием: соединение занято на КЛИЕНТСКОЙ
#: скорости, и очередь без предела — та же занятая связь, только невидимая
#: (разбор — в докстроке `app/exports.py`). Текст говорит, что делать, и не
#: называет ни пула, ни числа: устройство контура — не дело нажавшего.
TOO_MANY_EXPORTS_DETAIL = "Сейчас идут другие выгрузки. Повторите через минуту"


def _authorize(profile: Session, command: str, needs: Capability = READ_CLIENTS) -> None:
    """Пропустить или отказать. Умолчание — чтение: у двух маршрутов из трёх оно.

    Параметр появился ради третьего маршрута и объявлен с умолчанием намеренно:
    так право поверхности пишется там, где оно отличается, и не переписывается
    там, где нет.
    """
    try:
        require_capability(profile.actor, needs, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


def _attachment(filename: str) -> str:
    """``Content-Disposition`` для имени, собранного НАМИ, но по-русски.

    Форма ``api/telephony.py::_attachment`` дословно и по той же причине:
    заголовок разбирает клиент, и неэкранированный знак в имени есть инъекция
    заголовка. ``quote`` со ``safe=""`` кодирует всё, что не является
    незарезервированным знаком; кириллица незарезервированной не является.
    """
    return f"attachment; filename*=UTF-8''{quote(filename, safe='')}"


def csv_download(database: Database, actor: Actor, cut: Slice) -> StreamingResponse:
    """Файл ПОТОКОМ, и транзакция держится ВСЁ ВРЕМЯ ОТДАЧИ ТЕЛА.

    **Это единственное место продукта, где так, и форма прецедента здесь
    НЕПРИМЕНИМА БУКВАЛЬНО.** Оба существующих ``StreamingResponse``
    (``api/telephony.py``, ``api/documents.py``) отдают байты ИЗ ХРАНИЛИЩА:
    ``unit_of_work`` открывается, отдаёт метаданные, закрывается — и только
    потом открывается файловый дескриптор. Здесь поток идёт ИЗ КУРСОРА, а
    тенант-контекст ставится ``set_config('app.tenant_id', …, is_local=true)``
    и действует РОВНО ОДНУ транзакцию (утверждение 2 докстроки
    ``adapters/db/uow.py``; это и есть замок, из-за которого плейн ``SET``
    запрещён).

    **Отсюда несущая деталь конструкции:** ``async with`` стоит ВНУТРИ
    генератора тела, а не вокруг ``return``. Написанное наоборот — «открыть
    транзакцию, объявить генератор замыканием, вернуть ответ, не покидая
    блока» — выглядит правильно и НЕ работает: ``return`` исполняет
    ``__aexit__`` ДО того, как Starlette возьмёт первый кусок, и выгрузка
    отдаёт пустой файл либо, при живом соединении из пула, чужие строки. Это
    единственное место фазы, где рубеж изоляции теряется МОЛЧА, и держат его
    два узла: поведенческий (``tests/integration/test_export_rls.py``,
    половина (а) пробы срывом) и формальный, разбирающий этот самый исходник.

    **Потолок объявляется ПРОБОЙ, а слот берётся ВНУТРИ тела (``WR-05``).**
    Прежняя редакция брала слот здесь, до создания ответа, и возвращала его из
    ``finally`` генератора. ``finally`` асинхронного генератора исполняется
    только если генератор БЫЛ ЗАПУЩЕН: отмени Starlette ``stream_response``
    раньше первого ``__anext__`` (клиент отвалился между заголовками и телом —
    обычное дело у выгрузки, которую жмут и отменяют), генератор закрывается не
    начавшись, ``finally`` не исполняется, и слот остаётся занятым НАВСЕГДА.
    Три таких события — и потолок из трёх исчерпан на всю жизнь процесса: любая
    выгрузка отвечает ``429`` с текстом «Повторите через минуту», который уже
    никогда не станет правдой.

    Взятие и возврат теперь стоят в ОДНОМ ``try`` внутри генератора, а ``429``
    объявляется дешёвой пробой ``EXPORT_SLOTS.full`` до возврата ответа: статус
    по-прежнему выбирается один раз и до первого байта. Гонки между пробой и
    взятием нет — цикл однопоточен, и между ними ни одного ``await``.
    """
    # Отказ поднимается ДО StreamingResponse: статус ответа выбирается один раз.
    if EXPORT_SLOTS.full:
        raise TooManyExports(
            f"одновременных выгрузок уже {EXPORT_SLOTS.taken} из {EXPORT_SLOTS.limit}"
        )

    async def body() -> AsyncIterator[str]:
        EXPORT_SLOTS.take()
        try:
            async with database.unit_of_work(actor) as connection:
                rows = stream_rows(
                    connection,
                    cut.sql,
                    cut.params,
                    name=f"corecrm_export_{uuid.uuid4().hex}",
                )
                async for chunk in csv_chunks(cut.header, rows):
                    yield chunk
        finally:
            EXPORT_SLOTS.give_back()

    return StreamingResponse(
        body(),
        media_type=CSV_MEDIA_TYPE,
        headers={
            "Content-Disposition": _attachment(
                export_filename(cut.title, datetime.now(UTC).date())
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


def busy_denial() -> HTTPException:
    """Исчерпанный потолок — состояние контура, а не дефект: ``429``, не ``500``.

    Один дом отказа на две поверхности: второй текст «занято» разошёлся бы с
    первым ровно так, как расходятся все копии.
    """
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=TOO_MANY_EXPORTS_DETAIL
    )


@router.get("/api/clients", response_model=ClientPage)
async def clients(
    profile: Session,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    responsible: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> ClientPage:
    """Страница списка клиентов и курсор на следующую.

    Фильтр по ответственному безопасен сам по себе: RESTRICTIVE-политика не
    покажет чужие записи, даже если подставить чужой идентификатор. Состав
    выпадающего списка при этом — отдельная поверхность и отдельная утечка, и он
    строится в ``GET /api/clients/facets/responsible``, а не здесь.
    """
    _authorize(profile, "clients.list")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            return await list_clients(
                connection,
                cursor=cursor,
                limit=limit,
                responsible_user_id=None if responsible is None else UserId(responsible),
                query=q,
            )
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken


#: Маршрут объявлен ДО шаблона `/api/clients/{client_id}` и не сталкивается с
#: ним: `export` — литеральный сегмент, и FastAPI выбирает литерал раньше
#: параметра независимо от порядка. Тот же довод, что у фасета ниже.
@router.get("/api/clients/export")
async def clients_export_file(
    profile: Session,
    responsible: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> StreamingResponse:
    """«Выгрузить в файл» списка клиентов (Экран 2, `DATA-05`).

    **Параметры — ТЕ ЖЕ, что у чтения, и ни одного сверх** (P10-26):
    выгружается текущая выдача с текущими фасетами. Ни `cursor`, ни `limit`
    здесь нет — выгрузка страницами это не выгрузка. Рубеж видимости уважает
    СЕРВЕР: файл собирается ВНУТРИ транзакции спрашивающего, и невидимая
    карточка не доходит до курсора, а не отфильтровывается после.

    `response_model` не объявлен намеренно: тело — файл, а не модель, и
    выдуманная схема ответа уехала бы в OpenAPI и в типы фронтенда.
    """
    _authorize(profile, "clients.export")

    try:
        return csv_download(
            get_database(),
            profile.actor,
            clients_export(
                responsible=None if responsible is None else UserId(responsible),
                query=q,
            ),
        )
    except TooManyExports as busy:
        raise busy_denial() from busy


#: Маршрут объявлен ДВУМЯ сегментами после `/api/clients` намеренно: одного
#: сегмента хватило бы, но он совпал бы с шаблоном `/api/clients/{client_id}`
#: ниже, и порядок объявления в файле стал бы несущим. Два сегмента снимают
#: вопрос — шаблон с одним параметром через `/` не проходит.
@router.get("/api/clients/facets/responsible", response_model=list[ResponsibleOption])
async def responsible_options(profile: Session) -> list[ResponsibleOption]:
    """Люди для фасета «Ответственный»: поддерево спрашивающего ∩ владельцы видимого.

    Пустой список означает «фасет не показывать». Это относится и к случаю
    «записей нет», и к случаю «все записи мои»: полный список сотрудников в
    выпадающем фильтре раскрывает, что у коллеги есть клиенты, даже если ни один
    из них не виден (Pitfall 7, UI-SPEC § Экран 8 правило 6).

    Счётчика записей рядом с именем нет: он раскрывает объём чужой работы ровно
    так же, как запрещённое «показано 12 из 40».
    """
    _authorize(profile, "clients.facet")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await responsible_facet(connection)


@router.get("/api/clients/{client_id}/responsible-options", response_model=list[AssigneeOption])
async def responsible_assignees(profile: Session, client_id: uuid.UUID) -> list[AssigneeOption]:
    """Кому спрашивающий вправе передать эту запись: его поддерево, и только оно.

    Список отличается от фасета «Ответственный» двумя вещами и обеими намеренно:
    в него попадает коллега, у которого записей ещё нет (иначе передать работу
    новому человеку было бы некому), и из него не исчезает единственный элемент
    (порог осмыслен у фильтра, а не у назначения). Разбор — в докстроке
    ``app/queries/assignees.py``.

    **Порядок объявления маршрутов подгонять не нужно.** Комментарий выше про
    два сегмента у ``/api/clients/facets/responsible`` говорит обратное тому,
    как его легко прочесть: два сегмента выбраны ЗАТЕМ, чтобы порядок объявления
    перестал быть несущим. Этот путь не сталкивается ни с
    ``/api/clients/{client_id}`` (у того на сегмент меньше), ни с фасетом
    (третий сегмент различается).

    404 отвечает дословно тем же, чем ``GET /api/clients/{client_id}``: разный
    ответ на невидимую и на несуществующую карточку сам сообщал бы, что запись
    существует (D-18, правило 4).
    """
    # **Право здесь — право ДЕЙСТВИЯ, а не чтения** (`UPDATE_CLIENTS`). Список
    # существует ради `client.set_responsible`, и видеть, кому запись можно
    # передать, — это не то же самое, что видеть саму запись.
    #
    # Комментарием, а не докстрокой, и это не вкус: докстрока обработчика
    # уезжает в `description` документа OpenAPI, оттуда — в закоммиченный
    # `frontend/src/lib/openapi.json` и в сгенерированный из него
    # `api-types.d.ts`. Внутренний довод про модель прав не является частью
    # публичного контракта API и не должен тащить за собой перегенерацию двух
    # артефактов фронтенда.
    _authorize(profile, "clients.responsible_options", UPDATE_CLIENTS)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        options = await assignable_responsibles(connection, ClientId(client_id))

    if options is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return options


@router.get(
    "/api/clients/{client_id}",
    response_model=ClientCardView,
    response_model_exclude_unset=True,
)
async def client(profile: Session, client_id: uuid.UUID) -> ClientCardView:
    """Карточка клиента одним запросом.

    Ответ на несуществующий и на невидимый идентификатор совпадает побайтово,
    включая статус.
    """
    # **`response_model_exclude_unset` объявлен ради ОДНОГО поля — `brief`.**
    # Карточка без блока «Коротко» обязана не иметь этого ключа вовсе, а не
    # присылать объект с двумя `null`: UI рисует по различию «блока нет» и «блок
    # с пустой строкой», и заголовка без содержимого не бывает (D-72). Механика
    # — в SQL: ключ дописывается к документу только когда колонка непуста,
    # поэтому у карточки без блока поле остаётся неустановленным.
    #
    # На остальные поля режим не влияет, и это свойство запроса, а не надежда:
    # `jsonb_build_object` в `_CARD_SQL` перечисляет их ВСЕГДА, значит после
    # `model_validate` они установлены всегда — включая те, чьё значение `null`
    # (`inn`, `kpp`, `ogrn`, `legal_address`, `last_activity_at`). Держит это
    # утверждение отдельный узел, а не рассуждение: `test_client_brief.py::
    # test_the_exclude_unset_mode_drops_the_absent_block_and_nothing_else`
    # сверяет состав документа с составом модели ЦЕЛИКОМ — поле, переставшее
    # приезжать из запроса, иначе исчезло бы из ответа молча.
    _authorize(profile, "clients.card")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        card = await client_card(connection, ClientId(client_id))

    if card is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return card
