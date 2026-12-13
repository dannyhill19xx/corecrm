"""Поверхность кандидатов-дублей. Только чтение.

Решения принимаются не здесь: «Объединить» — команда ``client.merge``, «Это
разные» — ``client.not_duplicate``, обе через ``POST /api/commands/{name}``, то
есть через шину, журнал и откат. Эндпоинт записи рядом с очередью был бы вторым
путём записи, и решать, что попадает в бессрочный журнал, стали бы ДВА места
(реестр — ``api/commands.py``, ``build_router``).

ДВА МАРШРУТА, ДВА РАЗНЫХ ПРАВА, И РАЗЛИЧИЕ НАЗВАНО
---------------------------------------------------

``GET /api/duplicates`` — ``client:read``. Очередь показывает те же карточки,
что список клиентов, и видит её каждый, кто видит карточки; скоуп внутри держит
ЗАПРОС (соединение с ``public.client`` под RESTRICTIVE-политикой), а не право.
Отдельное право «читать кандидатов» было бы декоративным — оно создавало бы
ложное представление о рубеже, ничего не ограничивая (дословный довод
``api/reports.py``).

``GET /api/duplicates/preview`` — **``client:merge``**, и это не осторожность.
Состояние 5 Экрана 38 дословно: «„Объединить“ отсутствует, „Это разные“
остаётся: отметить пару неверной вправе тот, кто её видит». Сухой прогон есть
СОДЕРЖИМОЕ диалога Экрана 39, и существует он ровно для того, кто может нажать
«Объединить»; выдать его всем значило бы печатать числа решения, которое человек
принять не вправе, — то есть нарисовать кнопку, которой нет.

ЧИСЛА ПРИЕЗЖАЮТ СУХИМ ПРОГОНОМ, А НЕ СЧИТАЮТСЯ ВО ФРОНТЕНДЕ
------------------------------------------------------------

Форма ``revert/preview`` фазы 6. При нажатии «Поменять местами» экран
спрашивает ручку ЗАНОВО с переставленными сторонами: пересчёт в браузере был бы
вторым местом, где решается, что перенесётся, и разошёлся бы с сервером на
первой же правке списка рёбер. Несимметричность ответа — свойство, а не
случайность, и на неё стоит узел на контуре «сорок записей против трёх».

ПОРЯДОК ОТКАЗОВ ПОВТОРЯЕТ ПОРЯДОК КОМАНДЫ
------------------------------------------

Сначала направление (одна карточка парой не бывает — ``400`` с существующим
``SAME_CARD``), потом видимость обеих сторон (``404`` с существующим «Такой
записи нет»). Тот же порядок, что у ``client.merge``: сухой прогон обязан
отказывать там же, где откажет сама команда, иначе диалог откроется на паре,
которую нажатие «Объединить» отвергнет.

Отдельного текста для «пара устарела» роутер НЕ заводит: состояние 3 Экрана 38
использует существующее «Такой записи нет», и второй словарь отказов ради одного
состояния был бы вторым домом языка продукта.

ПОРЯДОК МАРШРУТОВ БЕЗРАЗЛИЧЕН, И ЭТО УТВЕРЖДЕНИЕ, А НЕ УМОЛЧАНИЕ
------------------------------------------------------------------

``/api/duplicates/preview`` — ЛИТЕРАЛЬНЫЙ второй сегмент, а шаблонных маршрутов
под ``/api/duplicates/`` роутер не объявляет вовсе. Случая
``/api/clients/lookup`` против ``/api/clients/{client_id}`` здесь не возникает:
перехватывать литерал нечему.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, status

from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.clients.merge import MergeDirectionRejected
from corecrm.app.commands.client_merge import MergePreview, merge_preview
from corecrm.app.queries.duplicates import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    DuplicateCandidate,
    duplicate_candidates,
    visible_sides,
)
from corecrm.domain.access import Capability, capability

__all__ = ["MERGE_CLIENTS", "READ_DUPLICATES", "router"]

router = APIRouter(tags=["duplicates"])

#: Право очереди — то же, что у списка карточек. Довод в докстроке модуля.
READ_DUPLICATES: Final = capability("client:read")

#: Право сухого прогона — то же, что у самого объединения. Довод там же.
MERGE_CLIENTS: Final = capability("client:merge")


def _authorize(profile: Session, needed: Capability, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену."""
    try:
        require_capability(profile.actor, needed, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


@router.get("/api/duplicates", response_model=list[DuplicateCandidate])
async def queue(
    profile: Session,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> list[DuplicateCandidate]:
    """Кандидаты-дубли: пары по двум точным признакам, причина словом с сервера.

    Пустой список — законный ответ и состояние 2 Экрана 38 («Дублей не
    нашлось»), а не признак сбоя: очередь ПУСТЕЕТ, и это решение (докстрока
    ``app/queries/duplicates.py``).
    """
    _authorize(profile, READ_DUPLICATES, "duplicates.read")
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await duplicate_candidates(connection, limit=limit)


@router.get("/api/duplicates/preview", response_model=MergePreview)
async def preview(profile: Session, keep: uuid.UUID, absorb: uuid.UUID) -> MergePreview:
    """Сухой прогон объединения: что переедет и что останется.

    ``keep``/``absorb`` — выбор человека, а не порядок в очереди: направление
    выбирается, а не угадывается (``P10-21``). «Поменять местами» спрашивает эту
    же ручку с переставленными сторонами.
    """
    _authorize(profile, MERGE_CLIENTS, "duplicates.preview")
    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        try:
            seen = await visible_sides(connection, (keep, absorb))
        except MergeDirectionRejected as refusal:  # pragma: no cover - см. ниже
            # Недостижимо: направление проверяет merge_preview ниже. Ветка
            # объявлена, а не обойдена, чтобы отказ направления не превратился
            # в 500, если чтение однажды начнёт его поднимать.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(refusal)
            ) from refusal
        if keep != absorb and len(seen) < 2:
            # Одна форма отказа на «нет» и «не видно» (D-18, правило 4). Условие
            # `keep != absorb` держит ПОРЯДОК отказов команды: одна карточка,
            # названная дважды, получает SAME_CARD, а не «такой записи нет».
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
        try:
            return await merge_preview(connection, keep_id=keep, absorb_id=absorb)
        except MergeDirectionRejected as refusal:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(refusal)
            ) from refusal
