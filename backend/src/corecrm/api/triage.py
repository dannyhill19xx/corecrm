"""Поверхность очереди разбора входящих. Только чтение.

Решения принимаются не здесь: «привязать», «новый клиент», «шум», «вернуть» —
команды ``triage.*`` через ``POST /api/commands/{name}``, то есть через шину,
журнал и откат. Эндпоинт записи рядом с очередью был бы вторым путём записи.

**Право всех ручек — ``triage:resolve``, и оно выдано всем ролям тенанта**
(решение A-16 UI-SPEC, backfill ревизии 0013): письмо очереди не принадлежит
ни одному клиенту, поэтому модель видимости по клиентам к самой очереди
неприменима по построению. Видимость КАНДИДАТОВ при этом остаётся моделью
спрашивающего — её доводит RLS в запросе кандидатов, и менеджер не увидит
подсказку про чужого клиента (правило против оракула, § Экран 12).

Ручки ключуются ``mail_message_id`` — единым идентификатором обеих вкладок
(решение блокера плана 03-09: у rule-classified шума строки очереди нет).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status

from corecrm.api.clients import BAD_CURSOR_DETAIL, FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.triage import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    CandidateRow,
    TriageCount,
    TriageDetail,
    TriagePage,
    triage_candidates,
    triage_count,
    triage_detail,
    triage_page,
)
from corecrm.domain.access import capability

__all__ = ["router"]

router = APIRouter(tags=["triage"])

#: Одно право на чтение очереди и на команды решений: роль, которая видит
#: очередь, но не может разобрать письмо, в модели прав не существует.
RESOLVE_TRIAGE = capability("triage:resolve")


def _require_triage(profile: Session) -> None:
    try:
        require_capability(profile.actor, RESOLVE_TRIAGE, command="triage.read")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


# ПОРЯДОК СУЩЕСТВЕНЕН — тот же случай, что `/api/clients/lookup`: путь
# `/api/triage/count` — один сегмент после `/api/triage`, то есть совпадает с
# шаблоном `/api/triage/{mail_message_id}`. Starlette берёт ПЕРВЫЙ подошедший
# маршрут, поэтому литеральный путь объявляется РАНЬШЕ шаблонного — иначе
# «count» уходит в разбор UUID и каждый запрос счётчика получает 422.


@router.get("/api/triage/count", response_model=TriageCount)
async def pending_count(profile: Session) -> TriageCount:
    """Число неразобранных писем — счётчик пункта «Разбор» (A-11).

    Считаются только неопознанные: шум решения не ждёт, в счётчик не входит.
    """
    _require_triage(profile)
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await triage_count(connection)


@router.get("/api/triage", response_model=TriagePage)
async def queue(
    profile: Session,
    tab: Annotated[Literal["pending", "noise"], Query()] = "pending",
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> TriagePage:
    """Страница очереди: вкладка «Неопознанные» (`pending`) или «Шум» (`noise`)."""
    _require_triage(profile)
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            return await triage_page(connection, tab=tab, cursor=cursor, limit=limit)
        except InvalidCursor as broken:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=BAD_CURSOR_DETAIL
            ) from broken


@router.get("/api/triage/{mail_message_id}", response_model=TriageDetail)
async def detail(profile: Session, mail_message_id: uuid.UUID) -> TriageDetail:
    """Деталь письма: мета, тема, сырое тело целиком, размер цепочки."""
    _require_triage(profile)
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await triage_detail(connection, mail_message_id)
    if found is None:
        # Одна форма отказа на «нет» и «не видно» (D-18, правило 4).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found


@router.get("/api/triage/{mail_message_id}/candidates", response_model=list[CandidateRow])
async def candidates(profile: Session, mail_message_id: uuid.UUID) -> list[CandidateRow]:
    """Блок «Похоже на»: до пяти видимых спрашивающему клиентов, причина словами."""
    _require_triage(profile)
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await triage_candidates(connection, mail_message_id)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found
