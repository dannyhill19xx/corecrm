"""Экран 21 «На сегодня»: одна read-ручка на обе полосы.

Мутаций здесь нет и быть не может: задачу ставит команда ``task.create``,
закрывает ``task.close``, и обе едут общей ручкой ``/api/commands/{name}``.
Поверхность, у которой нет ни одного ``POST``, нельзя использовать для правки —
это свойство конструкции, а не проверка (форма ``api/mail_settings.py``).

**Право — ``client:read``, и это выбор.** Задача принадлежит карточке, а список
скоуплен ВИДИМОСТЬЮ карточки: кто видит карточку, тот видит и поручения по ней.
Отдельное право «читать задачи» провело бы рубеж, который уже проведён RLS, —
то есть было бы декоративным, а декоративное право читается как настоящее (тот
же довод, по которому у агента нет ни одной read-capability). ``task:create``
здесь тем более не подходит: право СТАВИТЬ задачи не обязано совпадать с правом
их видеть, и исполнитель без права постановки обязан видеть свой список.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.tasks import TodayTasks, today_tasks
from corecrm.domain.access import capability

__all__ = ["router"]

router = APIRouter(tags=["tasks"])

#: Право поверхности — довод в докстроке модуля.
READ_TASKS = capability("client:read")


@router.get("/api/tasks/today", response_model=TodayTasks)
async def tasks_today(profile: Session) -> TodayTasks:
    """Просроченные и сегодняшние задачи — Экран 21.

    Две группы приезжают ОДНИМ телом: две загрузки дали бы два разных момента
    «сегодня», а полночь между ними — задачу, которой нет ни в одной полосе.

    Задачи по карточкам, которых спрашивающий не видит, в ответ не попадают и о
    своём существовании не сообщают — ни строкой, ни числом.

    Задач нет — две пустые группы, а не 404: экран без задач рисует пустое
    состояние, а не ошибку.
    """
    # Довод про право живёт в комментарии, а не в докстроке: докстрока уезжает в
    # `description` публичного документа OpenAPI, и рассуждение о правах
    # оказалось бы в контракте браузера (правило `02-01`).
    #
    # Проверка стоит ДО обращения к домену: отказ не должен стоить запроса в БД.
    try:
        require_capability(profile.actor, READ_TASKS, command="tasks.today")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await today_tasks(connection)
