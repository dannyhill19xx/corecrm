"""Состав воронки: одна ручка чтения для Экрана 36 и доски. Только ``GET``.

Форма — ``api/telephony.py`` дословно: ``_authorize`` первой строкой,
``database.unit_of_work(profile.actor)`` (он и ставит ``SET LOCAL
app.tenant_id``), возврат модели ЗАПРОСА без перекладывания полей.
``response_model`` объявлен моделью запроса, а не отдельной моделью роутера:
вторая модель на границе — это второе объявление контракта, и расходиться они
начинают на третьем поле.

КОМАНД В ЭТОМ РОУТЕРЕ НЕТ И НЕ БУДЕТ ПО ПОСТРОЕНИЮ
--------------------------------------------------

Запись в состав воронки — ``stage.create`` / ``stage.reorder`` /
``stage.archive`` — приезжает на HTTP-поверхность САМА: роутер команд
собирается из реестра (``api/commands.py``, ``build_router``), и команда,
объявившая ``"api"`` в ``surfaces``, получает свой URL вместе со своей схемой,
своим правом и своей записью в журнале. Метод записи, дописанный сюда, был бы
вторым путём к тому же состоянию — мимо ключа идемпотентности, мимо
``action_log`` и мимо отката. Следующая команда состава воронки (план
``10-10``, ``deal.move_stage``) тоже появится там, а не здесь.

ПРАВО — ``client:read``, И ЭТО ВЫБОР
-------------------------------------

Состав воронки — это колонки доски, а доску видит каждый, кто видит карточки:
менеджер, руководитель, администратор. Роль, которая видит сделку, но не
видит, на какой она стадии, в модели прав не существует — тот же довод, что у
телефонии и у ленты (``api/history.py``). Отдельного права «читать воронку» не
заводится: декоративное право хуже отсутствующего — оно создаёт ложное
представление о рубеже, ничего не ограничивая. ПРАВИТЬ состав может только
``stage:*`` администратора (``10-02``), и это правило держат команды, а не
ручка чтения.

ОТКАЗ — ОДНОЙ ФОРМОЙ
--------------------

Воронки у тенанта нет до ``corecrm pipeline init`` — это состояние контура, а
не запись, и отвечать на него надо тем же ``404``, что и на всё остальное
(``api/telephony.py``: одна форма отказа на три причины). Отдельный текст
«воронки нет» был бы вторым словарём отказов ради состояния, которое живёт
до первого запуска подкоманды.
"""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter, HTTPException, status

from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.pipeline import PipelineView, pipeline_stages
from corecrm.domain.access import capability

__all__ = ["READ_PIPELINE", "router"]

router = APIRouter(tags=["pipeline"])

#: Право поверхности — довод в докстроке модуля.
READ_PIPELINE: Final = capability("client:read")


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену.

    Отказ не должен стоить запроса в БД — тот же порядок, что у всех
    read-поверхностей продукта.
    """
    try:
        require_capability(profile.actor, READ_PIPELINE, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/settings/pipeline", response_model=PipelineView)
async def settings_pipeline(profile: Session, include_archived: bool = False) -> PipelineView:
    """Стадии воронки со счётом видимых сделок и признаками краёв — Экран 36.

    ``include_archived`` — для диалога «Убрать стадию» и строки «Перенести
    сделки на стадию»: им нужно отличить «стадии нет» от «стадия уже убрана».
    """
    _authorize(profile, "settings.pipeline")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await pipeline_stages(connection, include_archived=include_archived)

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found
