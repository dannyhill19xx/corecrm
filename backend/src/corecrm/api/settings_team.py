"""Настройки → Команда: дерево подчинения и последствия его правки (Экран 7).

``GET /api/settings/team`` требует ``user:read``, которого нет у роли
``manager``. Это и есть наблюдаемая половина ACCESS-01: «роль определяет права»
перестаёт быть декларацией ровно в тот момент, когда одна и та же ссылка отдаёт
200 админу и 403 менеджеру.

**Ответ ограничен поддеревом спрашивающего** (``T-01-12-05``, план ``01-12``).
До этого плана эндпоинт отдавал плоский список **всех** людей тенанта, и его
threat_flag был выписан планом ``01-06`` как «закрыт capability». Этого мало:
``user:read`` есть и у руководителя, то есть руководитель одного отдела получал
оргструктуру целиком. Утечка того же класса, что полный список сотрудников в
фасете «Ответственный» (``Pitfall 7``), только крупнее — она раскрывает не
«у кого есть записи», а весь штат. Границу теперь держит ``app.user_subtree``.

**Форма ответа не изменилась** — по-прежнему ``{"members": [...]}`` без единого
счётчика (D-18, правило 1: «показано 12 из 40» запрещено везде). У каждого
человека добавились ``depth`` (отступ 24px на уровень, § Экран 7) и
``visible_records`` («Видит записей: {N}»); имя второго поля выбрано так, чтобы
не совпасть с ``count`` — контракт-тест ``test_no_total_counters`` запрещает это
имя во всём документе OpenAPI, и запрет здесь работает на нас.

**Дерево возвращается плоским.** Вложенная схема потребовала бы рекурсивной
ссылки в OpenAPI, то есть ``openapi-typescript`` отдал бы фронтенду ``unknown``,
и цепочка гарантий типов, замкнутая планом ``01-09``, разомкнулась бы ровно на
этом экране. ``depth`` и ``manager_id`` восстанавливают дерево однозначно.

**Последствия правки считаются ДО правки.** ``GET
/api/settings/team/{user_id}/impact`` отвечает на вопрос «кто и сколько записей
перестанет видеть, если переставить этого человека». Ответ нужен инлайновому
предупреждению § Экрана 7, а предупреждение по определению показывается **до**
сохранения — значит оно не может приехать в ответе команды. Разбор того, кто
именно теряет видимость (прежний руководитель, а не переставляемый), —
в докстроке ``app/queries/team.py``.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.team import ManagerChangeImpact, manager_change_impact, team_tree
from corecrm.domain.access import Capability, capability
from corecrm.domain.ids import UserId

__all__ = ["Team", "TeamMember", "router"]

router = APIRouter(tags=["settings"])

#: Право, без которого поверхность не открывается.
READ_PEOPLE = capability("user:read")

#: Право на правку дерева. Спросить «что я потеряю» может только тот, кто может
#: это сделать: иначе вопрос сам становится способом померить чужую видимость.
UPDATE_PEOPLE = capability("user:update")

#: Отказ не называет недостающее право: имя capability — это описание модели
#: прав контура. В логе оно есть (``authz.denied``), в ответе — нет.
FORBIDDEN_DETAIL = "Недостаточно прав"


class TeamMember(BaseModel):
    """Человек тенанта: кто он, кому подчиняется и сколько записей видит."""

    user_id: uuid.UUID
    email: str
    display_name: str
    role: str | None
    manager_id: uuid.UUID | None
    is_active: bool

    #: Уровень в дереве относительно спрашивающего: 0 — он сам.
    depth: int

    #: «Видит записей: {N}» в границах спрашивающего.
    visible_records: int


class Team(BaseModel):
    """Дерево подчинения плоским списком. Никаких счётчиков — см. докстроку модуля."""

    members: list[TeamMember]


def _require(profile: Session, needed: Capability, command: str) -> None:
    try:
        require_capability(profile.actor, needed, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/settings/team", response_model=Team)
async def team(profile: Session) -> Team:
    """Люди в границах видимости спрашивающего, с ролью, руководителем и счётчиком.

    Проверка права идёт **до** обращения к домену: отказ не должен стоить
    запроса в БД, а тем более не должен зависеть от того, что этот запрос вернул.
    """
    _require(profile, READ_PEOPLE, "settings.team")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        nodes = await team_tree(connection)

    return Team(members=[TeamMember.model_validate(node.model_dump()) for node in nodes])


@router.get("/api/settings/team/{user_id}/impact", response_model=ManagerChangeImpact | None)
async def manager_impact(
    profile: Session, user_id: uuid.UUID, manager_id: uuid.UUID | None = None
) -> ManagerChangeImpact | None:
    """Кто перестанет видеть записи, если переставить человека, и сколько.

    ``null`` означает «никто ничего не потеряет» — и это самый частый ответ:
    перестановка внутри собственной ветки ничего не отнимает, а смена **роли**
    не отнимает вовсе никогда, потому что роль видимости не даёт (D-17).
    Предупреждение, которое всегда говорит «ноль записей», перестают читать,
    поэтому его показывает только непустой ответ.
    """
    _require(profile, UPDATE_PEOPLE, "settings.team.impact")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await manager_change_impact(
            connection,
            user_id=UserId(user_id),
            new_manager_id=None if manager_id is None else UserId(manager_id),
        )
