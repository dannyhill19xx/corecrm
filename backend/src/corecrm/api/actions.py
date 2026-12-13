"""Откат из ленты истории и СУХОЙ ПРОГОН перед ним.

Тем в модуле две, и вторая приехала фазой 6: ``POST .../revert`` применяет
откат, ``POST .../revert/preview`` показывает, что он сделает, — «что
откатится» и «что останется». Сухой прогон стоит здесь же, а не в отдельном
роутере, потому что он отвечает про ТОТ ЖЕ предмет и обязан отказывать ТЕМ ЖЕ
текстом: разъехавшись по двум модулям, две проверки видимости разошлись бы и по
смыслу, а различие ответов на «нет» и «не видно» и есть оракул существования.

**Второго пути записи здесь нет.** Маршрут не пишет ничего сам: он собирает
команду ``action.revert`` и отдаёт её той же шине, тому же журналу и тому же
контролю прав, что любое другое изменение. Обработчик один и тот же и для этого
маршрута, и для ``POST /api/commands/action.revert``, который роутер записи
строит из реестра автоматически.

**Зачем тогда отдельный маршрут.** Ради **409**. Ответ на конфликт обязан нести
перечень «кто/когда/какое поле/что там сейчас» — из него рисуется Экран 5, — а
роутер записи собран из реестра и отвечает одинаково для всех команд: у него нет
и не должно быть места под тело, специфичное для одной. Вторая причина —
адрес: «откатить действие номер N» это операция над действием, а не над
карточкой, и путь обязан это говорить.

**Идентификатор карточки маршрут добывает сам.** Тело запроса — ``{"force":
bool}`` и ничего больше: интерфейс жмёт «Откатить» в строке ленты и знать про
субъект действия не обязан. Субъект читается из журнала под политикой
спрашивающего и подставляется в команду; обработчик сверяет его повторно, уже
внутри транзакции.

**Тело отказа.** 403 и 404 отвечают ровно тем же, чем поверхности чтения:
``{"detail": ...}`` с одним ключом и дословно тем же текстом — иначе разный ответ
сам сообщает, что запись существует (D-18, правило 4). У 409 тело шире, и это не
исключение из правила, а другой случай: 409 отвечают только тому, кто действие
уже видит, поэтому раскрывать им нечего. Машиночитаемый код по-прежнему едет
заголовком, как во всём остальном API.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Final

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from corecrm.api.auth import require_same_site
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.commands import (
    ERROR_CODE_HEADER,
    FORBIDDEN_CODE,
    IDEMPOTENCY_HEADER,
    NOT_FOUND_CODE,
    REJECTED_CODE,
)
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden
from corecrm.app.bus import CommandBus, CommandOutcome, CommandRejected, SubjectNotFound
from corecrm.app.commands.action_revert import RevertAction, RevertConflictDetected
from corecrm.app.queries.revert_conflict import RevertConflict, revert_target
from corecrm.app.queries.revert_scope import (
    RevertPreview,
    chain_scope,
    revert_preview,
    run_scope,
    run_subject,
)
from corecrm.domain.ids import ActionId, ClientId

__all__ = ["CONFLICT_CODE", "CONFLICT_DETAIL", "RevertConflictBody", "RevertRequest", "router"]

router = APIRouter(tags=["actions"])

#: Машиночитаемый код конфликта. Форма выбирает свою строку по нему, а не по
#: совпадению русского текста: сравнение текста завело бы второй источник правды
#: о нём и дало бы пустой диалог на первой же правке формулировки.
CONFLICT_CODE: Final = "revert_conflict"

#: Текст 409. Заголовок диалога живёт в `frontend/src/lib/copy.ts` и берётся по
#: коду; здесь — нейтральная строка для тех, кто ходит в API без интерфейса.
CONFLICT_DETAIL: Final = "Поверх этого действия уже правили"


class RevertRequest(BaseModel):
    """Тело запроса на откат. Ровно один флаг и ничего больше."""

    model_config = ConfigDict(extra="forbid")

    #: Применить откат, зная, что он затрёт чужую правку. Ставится **вторым**
    #: вызовом — после того, как человек увидел перечень конфликтов (D-13).
    #: Флажка «больше не спрашивать» нет ни здесь, ни в интерфейсе: он превращает
    #: гейт в rubber-stamping.
    force: bool = False


class RevertConflictBody(BaseModel):
    """Тело ответа 409: перечень того, что откат затрёт."""

    model_config = ConfigDict(frozen=True)

    detail: str
    conflicts: list[RevertConflict]


@router.post(
    "/api/actions/{action_id}/revert",
    response_model=CommandOutcome,
    responses={status.HTTP_409_CONFLICT: {"model": RevertConflictBody}},
)
async def revert(
    request: Request,
    action_id: int,
    payload: RevertRequest,
    profile: Session,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER)] = None,
) -> CommandOutcome | JSONResponse:
    """Откатить действие. 200 — применено, 409 — конфликт, 404 — действия не видно."""
    require_same_site(request)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        target = await revert_target(connection, ActionId(action_id))

    # Дословно тот же отказ, что у несуществующего номера действия: различить
    # «нет» и «не видно» нельзя и не нужно (D-18, правило 4). Проверка здесь —
    # ради ответа, а решение всё равно принимает обработчик внутри транзакции.
    if (
        target is None
        or target.subject_kind != "client"
        or target.subject_id is None
        or not target.subject_visible
    ):
        raise _refuse(NOT_FOUND_CODE, status.HTTP_404_NOT_FOUND, NOT_FOUND_DETAIL)

    command = RevertAction(
        action_id=ActionId(action_id),
        subject_id=ClientId(target.subject_id),
        force=payload.force,
    )

    bus = CommandBus(database)
    try:
        return await bus.execute(command, profile.actor, idempotency_key=idempotency_key)
    except RevertConflictDetected as conflict:
        # Не `HTTPException`: её тело — это всегда `{"detail": …}` с одним ключом,
        # а Экрану 5 нужен перечень. Ответ строится явно и по объявленной модели.
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=jsonable_encoder(
                RevertConflictBody(detail=CONFLICT_DETAIL, conflicts=conflict.conflicts)
            ),
            headers={ERROR_CODE_HEADER: CONFLICT_CODE},
        )
    except Forbidden as denial:
        raise _refuse(FORBIDDEN_CODE, status.HTTP_403_FORBIDDEN, FORBIDDEN_DETAIL) from denial
    except SubjectNotFound as missing:
        raise _refuse(NOT_FOUND_CODE, status.HTTP_404_NOT_FOUND, NOT_FOUND_DETAIL) from missing
    except CommandRejected as rejected:
        raise _refuse(REJECTED_CODE, status.HTTP_400_BAD_REQUEST, str(rejected)) from rejected


def _refuse(code: str, http_status: int, detail: str) -> HTTPException:
    """Отказ той же формы, что у всех остальных поверхностей."""
    return HTTPException(status_code=http_status, detail=detail, headers={ERROR_CODE_HEADER: code})


@router.post("/api/actions/{action_id}/revert/preview", response_model=RevertPreview)
async def revert_preview_of_action(
    request: Request, action_id: int, profile: Session
) -> RevertPreview:
    """Сухой прогон отката действия: что откатится и что останется.

    **Ручка НИЧЕГО не пишет.** Ни строки журнала, ни строки ленты, ни отметки
    «человек посмотрел»: просмотр — не действие. Записано это здесь, а не в
    голове автора, потому что следующий читатель заведёт такую строку «для
    симметрии» с откатом — и превратит просмотр в действие, которое само
    окажется в аудите и само потребует отката.

    ``will_revert`` не пуст никогда: как минимум само действие. Если у действия
    нет следствий, список из одной строки — и это тот случай, в котором диалога
    вообще не показывают (UI-SPEC P6-06): предмет отката виден целиком в строке
    ленты, и подтверждать нечего.

    ``POST``, а не ``GET``, по двум причинам: ручка адресует одно действие и
    отвечает телом, которое кешировать нельзя, а ``require_same_site`` — общее
    правило пишущих поверхностей, и снимать его с ручки, стоящей рядом с
    ``/revert``, значило бы заводить исключение ради удобства.
    """
    require_same_site(request)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        target = await revert_target(connection, ActionId(action_id))
        # Дословно тот же отказ, что у несуществующего номера: невидимое и
        # несуществующее обязаны быть неразличимы, иначе сухой прогон
        # превращается в оракул существования (`T-06-03-02`, D-18 правило 4).
        if (
            target is None
            or target.subject_kind != "client"
            or target.subject_id is None
            or not target.subject_visible
        ):
            raise _refuse(NOT_FOUND_CODE, status.HTTP_404_NOT_FOUND, NOT_FOUND_DETAIL)

        caused = await chain_scope(connection, ActionId(action_id))
        return await revert_preview(connection, [ActionId(action_id), *caused])


@router.post("/api/agent/runs/{run_id}/revert/preview", response_model=RevertPreview)
async def revert_preview_of_run(
    request: Request, run_id: uuid.UUID, profile: Session
) -> RevertPreview:
    """То же для уровня «ход»: что откатит откат хода и что уцелеет.

    Проверка видимости — та же функция, что у самой команды
    (:func:`~corecrm.app.queries.revert_scope.run_subject`), а не второе условие
    рядом: две копии одного предиката расходятся в сторону разрешения.

    ``will_revert`` здесь МОЖЕТ быть пустым, и это не дефект: ход мог не сделать
    ни одного действия либо всё уже откатано. Пустой список означает, что сама
    команда ответит ``NOTHING_TO_REVERT``, — и диалогу правильнее показать это
    заранее, чем узнать после нажатия.
    """
    require_same_site(request)

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        if await run_subject(connection, run_id) is None:
            raise _refuse(NOT_FOUND_CODE, status.HTTP_404_NOT_FOUND, NOT_FOUND_DETAIL)
        return await revert_preview(connection, await run_scope(connection, run_id))
