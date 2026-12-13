"""Состав этапов задач: одна ручка чтения для Экрана 43 «Настройки → Этапы задач». Только ``GET``.

Форма — ``api/pipeline.py`` дословно: ``_authorize`` первой строкой,
``database.unit_of_work(profile.actor)`` (он и ставит ``SET LOCAL app.tenant_id``), возврат
модели ЗАПРОСА без перекладывания полей. ``response_model`` объявлен моделью запроса: вторая
модель на границе — второе объявление контракта.

КОМАНД В ЭТОМ РОУТЕРЕ НЕТ И НЕ БУДЕТ ПО ПОСТРОЕНИЮ
--------------------------------------------------

Запись в состав этапов — ``task_stage.init|create|rename|reorder|archive`` — приезжает на
HTTP-поверхность САМА: роутер команд собирается из реестра (``api/commands.py``,
``build_router``), и команда, объявившая ``"api"`` в ``surfaces``, получает свой URL вместе со
своей схемой, своим правом и своей записью в журнале. Метод записи, дописанный сюда, был бы
вторым путём к тому же состоянию — мимо ключа идемпотентности, мимо ``action_log`` и мимо отката.

ПРАВО — ``client:read``, И ЭТО ВЫБОР
-------------------------------------

Этапы — колонки доски задач, а доску видит каждый, кто видит карточки и их задачи: менеджер,
руководитель, администратор — как «Воронку» (довод ``api/pipeline.py``). Отдельного права
«читать этапы» не заводится: декоративное право хуже отсутствующего. ПРАВИТЬ состав может
только ``task_stage:*`` администратора (решение B1), и это правило держат команды, а не ручка
чтения.
"""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter, HTTPException, status

from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.task_stages import TaskStagesView, task_stages
from corecrm.domain.access import capability

__all__ = ["READ_TASK_STAGES", "router"]

router = APIRouter(tags=["task-stages"])

#: Право поверхности — довод в докстроке модуля.
READ_TASK_STAGES: Final = capability("client:read")


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену."""
    try:
        require_capability(profile.actor, READ_TASK_STAGES, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/settings/task-stages", response_model=TaskStagesView)
async def settings_task_stages(profile: Session) -> TaskStagesView:
    """Живые этапы задач со счётом видимых открытых задач и признаками краёв — Экран 43."""
    _authorize(profile, "settings.task_stages")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await task_stages(connection)
