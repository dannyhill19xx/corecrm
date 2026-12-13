"""Временный доступ: поверхность **только для чтения**.

Записи здесь нет и быть не может. Выдача и отзыв идут через
``POST /api/commands/access.grant`` и ``access.revoke``, то есть через ту же
шину, что все остальные изменения: второго пути записи не существует, и это
утверждение держится контрактом ``import-linter``, а не дисциплиной. Эндпоинт,
который «просто вставит строку», обошёл бы журнал действий, аудит и ленту —
то есть выдача доступа оказалась бы единственным действием в продукте, о котором
нельзя спросить «кто и зачем».

**Две поверхности, и права у них разные по существу.**

``GET /api/access/grants`` — управленческая сводка (§ Экран 7). Закрыта
``access_grant:create``: список «кому и к какой записи открыт доступ» — это
описание того, кто что видит, и отдавать его тому, кто сам выдавать доступ не
может, незачем. Границу держит не право, а ``join public.client`` внутри
запроса: выдача на невидимой записи не приходит вовсе, поэтому сводка не может
стать оракулом.

``GET /api/access/grants/mine`` — «что открыли лично мне». Права не требует
сверх сессии: человек и так видит эти записи, и сказать ему, ПОЧЕМУ он их видит
и до какого момента, — это не раскрытие, а объяснение. Без этой строки
временный доступ выглядит как обычная видимость, и в момент истечения запись
просто пропадает без объяснения.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.team import ActiveGrant, active_grants
from corecrm.domain.access import capability
from corecrm.domain.ids import UserId

__all__ = ["MANAGE_GRANTS", "router"]

router = APIRouter(tags=["access"])

#: Право, без которого сводка не открывается. То же, которым выдают доступ:
#: читать «кто кому что открыл» имеет смысл тому, кто этим управляет.
MANAGE_GRANTS = capability("access_grant:create")

#: Отказ не называет недостающее право — имя capability описывает модель прав
#: контура. В логе оно есть (``authz.denied``), в ответе нет.
FORBIDDEN_DETAIL = "Недостаточно прав"


@router.get("/api/access/grants/mine", response_model=list[ActiveGrant])
async def my_grants(profile: Session) -> list[ActiveGrant]:
    """Записи, которые открыты лично мне, и до какого момента.

    Маршрут объявлен ВЫШЕ сводки намеренно: ``mine`` — это сегмент пути, и если
    когда-нибудь рядом появится ``/api/access/grants/{grant_id}``, порядок уже
    будет правильным (та же ловушка, что у ``/api/clients/lookup``).
    """
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await active_grants(connection, grantee_id=UserId(profile.actor.id))


@router.get("/api/access/grants", response_model=list[ActiveGrant])
async def grants(
    profile: Session,
    subject_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[ActiveGrant]:
    """Действующие выдачи по записям, которые спрашивающий видит.

    Проверка права идёт **до** обращения к домену: отказ не должен стоить
    запроса в БД и тем более не должен зависеть от того, что этот запрос вернул.
    """
    try:
        require_capability(profile.actor, MANAGE_GRANTS, command="access.grants")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await active_grants(connection, subject_id=subject_id)
