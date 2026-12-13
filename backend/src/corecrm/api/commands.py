"""``POST /api/commands/{name}`` — единственная HTTP-поверхность записи.

**Роутер строится ИЗ РЕЕСТРА, а не пишется руками.** Команда, добавленная
следующим планом, появляется на поверхности сама — вместе со своей схемой,
своим правом и своей записью в журнале. Руками написанный эндпоинт означал бы
второй источник истины о форме тела запроса, и он разошёлся бы с tool-схемой
агента на первой же правке (гарантия 3 из ``Pattern 1``, проверяется
``tests/boundary/test_openapi_contract.py``).

**Здесь нет ни одного правила.** Права проверяет шина, инварианты — домен,
запись — обработчик. Этот модуль делает ровно три вещи: превращает тело запроса
в команду, отдаёт её шине и переводит исключения в коды состояния. Правило,
поселившееся в роутере, защищало бы только поверхность человека — у команды их
две (``ARCHITECTURE §2.2``).

**Тексты отказов берутся из соседнего роутера, а не набираются заново.** «Такой
записи нет» обязано совпадать побайтово с ответом чтения: разный текст на двух
поверхностях сообщает, что запись существует (D-18, правило 4).

**Код отказа едет заголовком, а не полем тела.** Форме нужен машиночитаемый
признак: подставлять свою строку по совпадению русского текста — значит завести
второй источник правды о нём и получить пустое поле ошибки на первой же правке
формулировки. Но тело отказа — это **побайтовый контракт**: у поверхности чтения
оно имеет вид ``{"detail": ...}`` и ровно один ключ, а две формы отказа в одном
API означают, что вызывающий обязан знать, к какой из них готовиться. Поэтому
код и имя поля живут в заголовках, а тело остаётся тем же самым и там, и тут.

**Один код на две причины — это и есть мера, а не небрежность.** Нарушение
уникального индекса ``(tenant_id, inn)`` и провал контрольной суммы отдают
:data:`INVALID_TAX_ID_CODE` и одно и то же тело. Уникальность проверяется НИЖЕ
RLS, поэтому конфликт возникает и со строкой, которой спрашивающий не видит:
различие кодов вернуло бы оракул перечисления базы в обход одинакового текста
(``Pitfall 6``, UI-SPEC § Экран 8 правило 8). Владелец занятого значения не
называется **никогда**, в том числе когда он виден, — решение плана ``01-09``,
закреплённое узлом ``test_the_neutral_text_holds_even_when_the_owner_is_visible``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Final

from fastapi import APIRouter, Header, HTTPException, Request, status

from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.adapters.import_reader import IMPORT_ROWS
from corecrm.adapters.security.passwords import PASSWORDS
from corecrm.adapters.smtp_client import OUTGOING_MAIL
from corecrm.api.auth import require_same_site
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden
from corecrm.app.bus import (
    CommandBus,
    CommandOutcome,
    CommandRejected,
    SubjectNotFound,
    registered_commands,
)
from corecrm.app.commands import Command
from corecrm.app.documents.intake import AlreadyAttached
from corecrm.domain.client import INVALID_TAX_ID, ClientInvariantError

__all__ = [
    "ALREADY_ATTACHED_CODE",
    "ATTACHED_AT_HEADER",
    "ATTACHED_EVENT_HEADER",
    "ERROR_CODE_HEADER",
    "ERROR_FIELD_HEADER",
    "FORBIDDEN_CODE",
    "IDEMPOTENCY_HEADER",
    "INVALID_FIELD_CODE",
    "INVALID_TAX_ID_CODE",
    "NOT_FOUND_CODE",
    "REJECTED_CODE",
    "build_router",
    "router",
]

#: Заголовок ключа идемпотентности. Имя стандартное — тот же заголовок шлют
#: платёжные API, и относиться к нему будут так же.
IDEMPOTENCY_HEADER = "Idempotency-Key"

#: Машиночитаемый код отказа. По нему форма выбирает свою строку из
#: ``frontend/src/lib/copy.ts``, а не сравнивает русский текст.
ERROR_CODE_HEADER: Final = "X-Error-Code"

#: Поле, к которому относится отказ. Форма подсвечивает его, не разбирая текст.
#: Значение приходит из ``ClientInvariantError.field``, то есть из имени ключа,
#: который прислал сам вызывающий, — это не разглашение.
ERROR_FIELD_HEADER: Final = "X-Error-Field"

#: Реквизит не подходит. **Одно значение на две причины** — см. докстроку модуля.
INVALID_TAX_ID_CODE: Final = "invalid_tax_id"

#: Любой другой нарушенный инвариант карточки (пустое имя, неизвестный ключ).
INVALID_FIELD_CODE: Final = "invalid_field"

#: Записи нет — или её не видно. Различить нельзя и не нужно (D-18, правило 4).
NOT_FOUND_CODE: Final = "not_found"

#: Недостающее право. Какое именно — в ответе не называется.
FORBIDDEN_CODE: Final = "forbidden"

#: Команда отклонена шиной до выполнения (ключ идемпотентности и его отсутствие).
REJECTED_CODE: Final = "rejected"

#: Этот файл уже загружен (D-09). Отдельный код, а не общий ``rejected``, и это
#: несущее различие: повтор — не ошибка пользователя, а СОСТОЯНИЕ, которое форма
#: обязана показать иначе (P8-24), и выбирает она строку по коду.
ALREADY_ATTACHED_CODE: Final = "already_attached"

#: Дата ПЕРВОЙ загрузки, машиночитаемо (ISO-8601). Заголовком, а не полем тела:
#: тело отказа — побайтовый контракт ``{"detail": ...}`` с ОДНИМ ключом, общий у
#: всех поверхностей. Человеческая дата при этом стоит в самом тексте — повтор
#: обязан ГОВОРИТЬ и тому, кто читает экран, и тому, кто читает ответ.
ATTACHED_AT_HEADER: Final = "X-Document-Attached-At"

#: Адрес строки ленты ПЕРВОЙ загрузки — машиночитаемо, заголовком.
#:
#: Повтор обязан ВЕСТИ в существующую запись, а не только сообщать о ней
#: (Экран 27, состояние 6): лента адресуется событием (``?event=``), и без
#: этого заголовка действие «Показать документ» было бы кнопкой в никуда — то
#: есть тихой заглушкой. Заголовка НЕТ, когда вести некуда: строку ленты пишет
#: шина, и у документа, загруженного до плана ``08-07``, адреса источника в ней
#: не было вовсе (``D-08-08``). Отсутствие заголовка и отсутствие кнопки — одно
#: и то же утверждение, и второе следует из первого.
ATTACHED_EVENT_HEADER: Final = "X-Document-Event-Id"

#: Текст отказа повтора. Дата подставляется в СЕРВЕРЕ, потому что она приходит
#: из базы и форматируется по-русски один раз: вторая формула форматирования во
#: фронтенде разошлась бы с этой на первом же часовом поясе.
ALREADY_ATTACHED_DETAIL: Final = "Этот файл уже загружен {date}"


def _refuse(
    code: str,
    http_status: int,
    detail: str,
    *,
    field: str | None = None,
    extra: Mapping[str, str] | None = None,
) -> HTTPException:
    """Собрать отказ: тело как у поверхности чтения, код и поле — заголовками."""
    headers = {ERROR_CODE_HEADER: code}
    if field is not None:
        headers[ERROR_FIELD_HEADER] = field
    if extra is not None:
        headers.update(extra)
    return HTTPException(status_code=http_status, detail=detail, headers=headers)


def _code_of(invalid: ClientInvariantError) -> str:
    """Код нарушенного инварианта карточки.

    Сравнение идёт с **константой домена**, а не с литералом: единственный
    нейтральный текст реквизитов объявлен один раз в ``domain/client.py``, и обе
    его причины (занятое значение и не сошедшаяся контрольная сумма) приходят
    сюда уже неразличимыми. Здесь остаётся только не развести их обратно.
    """
    return INVALID_TAX_ID_CODE if str(invalid) == INVALID_TAX_ID else INVALID_FIELD_CODE


async def _dispatch(
    command: Command, profile: Session, idempotency_key: str | None
) -> CommandOutcome:
    """Отдать команду шине и перевести отказы в коды состояния.

    Единственный маппинг отказов на весь путь записи. Второй, заведённый в
    обработчике «только для этого случая», разошёлся бы с первым молча — и
    разошёлся бы именно там, где расхождение является утечкой.
    """
    # Порт исходящей почты кладётся здесь, а не в обработчике: слою `app`
    # адаптеры недоступны по контракту слоёв, а этой поверхности — законно
    # (механизм «порт в ctx», план 03-10; довод — докстрока MailGateway).
    # Второй порт кладётся здесь же и по тому же доводу: хранилище байтов
    # документа живёт в `adapters`, слою `app` они недоступны по контракту
    # слоёв, а этой поверхности — законно (план 08-03).
    # Третий порт кладётся здесь же и по тому же доводу: читатель файла импорта
    # живёт в `adapters` (там `openpyxl`, запрещённый слою `app` контрактом
    # слоёв), а этой поверхности он доступен законно (план 10-16).
    # Четвёртый — хешер пароля команды `user.create`, по тому же доводу:
    # argon2id живёт в `adapters/security`, прямое ребро `app -> adapters`
    # контракт слоёв запрещает (замер плана 11-07, `lint-imports`).
    bus = CommandBus(
        get_database(),
        mail=OUTGOING_MAIL,
        documents=DOCUMENT_STORE,
        imports=IMPORT_ROWS,
        passwords=PASSWORDS,
    )
    try:
        return await bus.execute(command, profile.actor, idempotency_key=idempotency_key)
    except Forbidden as denial:
        # Недостающее право в тело не попадает: имя capability — это описание
        # модели прав контура. В логе оно есть (`authz.denied`), в ответе нет.
        raise _refuse(FORBIDDEN_CODE, status.HTTP_403_FORBIDDEN, FORBIDDEN_DETAIL) from denial
    except SubjectNotFound as missing:
        raise _refuse(NOT_FOUND_CODE, status.HTTP_404_NOT_FOUND, NOT_FOUND_DETAIL) from missing
    except AlreadyAttached as duplicate:
        # 409, а не 400: повтор загрузки — не ошибка запроса, а СОСТОЯНИЕ
        # системы, и различить их обязан вызывающий. Ответ несёт дату первой
        # загрузки дважды: машиночитаемо заголовком и словами в тексте — тихое
        # отсутствие дубля неотличимо от тихой потери файла (D-09).
        raise _refuse(
            ALREADY_ATTACHED_CODE,
            status.HTTP_409_CONFLICT,
            ALREADY_ATTACHED_DETAIL.format(date=duplicate.attached_at.strftime("%d.%m.%Y")),
            extra=(
                {ATTACHED_AT_HEADER: duplicate.attached_at.isoformat()}
                if duplicate.event_id is None
                else {
                    ATTACHED_AT_HEADER: duplicate.attached_at.isoformat(),
                    ATTACHED_EVENT_HEADER: str(duplicate.event_id),
                }
            ),
        ) from duplicate
    except CommandRejected as rejected:
        raise _refuse(REJECTED_CODE, status.HTTP_400_BAD_REQUEST, str(rejected)) from rejected
    except ClientInvariantError as invalid:
        # Текст доменный и уже нейтральный: «занято» и «не сходится контрольная
        # сумма» отвечают дословно одинаково (Pitfall 6).
        raise _refuse(
            _code_of(invalid),
            status.HTTP_400_BAD_REQUEST,
            str(invalid),
            field=invalid.field,
        ) from invalid


def _endpoint_for(command_type: type[Command]) -> Any:
    """Собрать обработчик HTTP для одной команды.

    Аннотация ``payload`` подставляется **после** определения функции: под
    ``from __future__ import annotations`` все аннотации в модуле — строки, и
    имя переменной цикла FastAPI разрешить не смог бы. Подстановка настоящего
    класса снимает вопрос: строки FastAPI резолвит по глобальным именам модуля,
    а объект берёт как есть.
    """

    async def endpoint(
        request: Request,
        payload: Command,
        profile: Session,
        idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER)] = None,
    ) -> CommandOutcome:
        require_same_site(request)
        return await _dispatch(payload, profile, idempotency_key)

    endpoint.__annotations__["payload"] = command_type
    endpoint.__name__ = f"command_{command_type.Meta.name.replace('.', '_')}"
    endpoint.__doc__ = command_type.__doc__
    return endpoint


def build_router() -> APIRouter:
    """Роутер записи, собранный из реестра команд.

    Функция, а не только модульная константа: тест контракта схем строит
    приложение заново, и реестр к этому моменту обязан быть уже загружен.
    """
    built = APIRouter(tags=["commands"])
    for name, command_type in sorted(registered_commands().items()):
        if "api" not in command_type.Meta.surfaces:
            # Команда, объявленная только агенту, HTTP-поверхности не получает:
            # `surfaces` — это утверждение о доступности, а не подсказка.
            continue
        built.add_api_route(
            f"/api/commands/{name}",
            _endpoint_for(command_type),
            methods=["POST"],
            response_model=CommandOutcome,
            name=f"command_{name.replace('.', '_')}",
            summary=name,
            tags=["commands"],
        )
    return built


router = build_router()
