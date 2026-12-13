"""Сборка FastAPI-приложения.

Баннер старта печатает то, по чему потом разбирают инцидент: версию приложения,
версию схемы, профиль сборки — и **строку ФАКТИЧЕСКОГО состояния релея outbox**.
Канон `10 §1`: состояние внешней интеграции называется вслух. С фазы 3 (план
03-11) релей существует — процесс `corecrm relay` публикует `app.outbox` в
JetStream, — и строка отвечает по конфигу: «включён (адрес)» при заданном
`CORECRM_NATS_URL`, объявленное выключенное состояние без него. Молчать нельзя
в обе стороны: «выключен молча» выяснится как «почему ничего не приходит»,
«включён молча» — как поиск дефекта в очереди, которая давно публикуется.

Текст строки живёт в `corecrm.adapters.outbox` и правится ТАМ, вместе с
состоянием, которое он описывает (один владелец — `relay_banner()`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

import corecrm
from corecrm.adapters.db import pool as db_pool
from corecrm.adapters.outbox import OUTBOX_RELAY_NOTICE, relay_banner
from corecrm.api import ask, auth, deps
from corecrm.api.access import router as access_router
from corecrm.api.actions import router as actions_router
from corecrm.api.agent import router as agent_router
from corecrm.api.agent_feed import router as agent_feed_router
from corecrm.api.ask import router as ask_router
from corecrm.api.auth import router as auth_router
from corecrm.api.clients import router as clients_router
from corecrm.api.commands import build_router as build_commands_router
from corecrm.api.deals import router as deals_router
from corecrm.api.documents import router as documents_router
from corecrm.api.duplicates import router as duplicates_router
from corecrm.api.health import router as health_router
from corecrm.api.history import router as history_router
from corecrm.api.imports import router as imports_router
from corecrm.api.mail_settings import router as mail_settings_router
from corecrm.api.messenger import router as messenger_router
from corecrm.api.meta import router as meta_router
from corecrm.api.pipeline import router as pipeline_router
from corecrm.api.reports import router as reports_router
from corecrm.api.search import router as search_router
from corecrm.api.settings_team import router as settings_team_router
from corecrm.api.system import router as system_router
from corecrm.api.task_stages import router as task_stages_router
from corecrm.api.tasks import router as tasks_router
from corecrm.api.telephony import router as telephony_router
from corecrm.api.tenant_logo import router as tenant_logo_router
from corecrm.api.triage import router as triage_router
from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = ["OUTBOX_RELAY_NOTICE", "app", "create_app"]

log = get_logger("corecrm.api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    schema_version: str | None = None

    if settings.database_url:
        await db_pool.open_pool(settings.database_url)
        schema_version = await db_pool.read_schema_version()
        # Второй пул — тот, через который ходят доменные транзакции. Он отдельный
        # от служебного намеренно: служебный умеет ровно одно чтение версии схемы
        # и не открывает тенант-контекст, а этот выдаёт соединение только вместе
        # с актором. Открывается здесь, чтобы вход не платил за открытие пула
        # первым запросом и чтобы закрытие было симметричным.
        await deps.open_database()
    else:
        log.warning(
            "startup.database.absent",
            detail="CORECRM_DATABASE_URL пуст: доступен только /healthz",
        )

    log.info(
        "startup.banner",
        # Из дома, атрибутом во время подъёма (план 12-04): умолчание настройки,
        # побеждавшее дом, удалено.
        app_version=corecrm.__version__,
        schema_version=schema_version,
        build_profile=settings.build_profile(),
        model=None,
        engine=None,
        outbox_relay=relay_banner(),
    )
    # Исполнитель сверки пароля входа живёт с приложением и гаснет с ним (WR-203):
    # модульный не гасился нигде и держал остановку контейнера своей очередью.
    auth.open_login_gate()
    try:
        yield
    finally:
        auth.close_login_gate()
        # Записи ответа ASK — ДО закрытия пула (план 11-24, D-11-38): обратный
        # порядок оставил бы запись без пула, который её ждёт, и без предела.
        await ask.drain_answer_writes()
        await deps.close_database()
        await db_pool.close_pool()
        log.info("shutdown.complete")


def create_app() -> FastAPI:
    application = FastAPI(
        title="Core CRM",
        # `info.version` OpenAPI — производное от дома, берётся при сборке
        # приложения; `frontend/src/lib/openapi.json` держит test_openapi_contract.
        version=corecrm.__version__,
        lifespan=lifespan,
    )
    application.include_router(system_router)
    application.include_router(auth_router)
    # ПОРЯДОК СУЩЕСТВЕНЕН. `GET /api/clients/lookup` — один сегмент после
    # `/api/clients`, то есть он совпадает с шаблоном `/api/clients/{client_id}`.
    # Starlette выбирает ПЕРВЫЙ подошедший маршрут, поэтому роутер поиска
    # подключается раньше роутера клиентов; наоборот — 422 на каждый запрос
    # пикера ссылок. Закреплено `test_the_lookup_route_wins_over_the_card_route`.
    application.include_router(search_router)
    application.include_router(clients_router)
    # Лента карточки. Двухсегментный путь `/api/clients/{id}/history` с шаблоном
    # карточки не совпадает (у того один сегмент), поэтому порядок относительно
    # `clients_router` значения не имеет — в отличие от `lookup`.
    application.include_router(history_router)
    # Роутер записи собирается заново на каждом создании приложения: реестр
    # команд наполняется побочным эффектом импорта, и модуль команды, доехавший
    # позже сборки константы, иначе не получил бы своего URL.
    application.include_router(build_commands_router())
    application.include_router(settings_team_router)
    # Настройки → Почта (план 03-15). Порядок относительно settings_team_router
    # безразличен: `/api/settings/mail` — литеральный сегмент, а у соседа
    # шаблоны `/api/settings/team` и `/api/settings/team/{user_id}/impact` —
    # литерал `mail` ни с одним из них не совпадает. «Порядок неважен» — это
    # утверждение, а не умолчание (тот же довод, что у `actions_router` ниже).
    application.include_router(mail_settings_router)
    application.include_router(access_router)
    # Метаданные карточки (план 01-13). Порядок безразличен: пути `/api/meta/*`
    # не пересекаются ни с одним шаблоном выше — в отличие от `/api/clients/lookup`.
    application.include_router(meta_router)
    # Очередь разбора (план 03-09). Относительно СОСЕДНИХ роутеров порядок
    # безразличен — первый сегмент `/api/triage` свой; порядок, который
    # существенен (`/api/triage/count` раньше `/api/triage/{id}`), живёт ВНУТРИ
    # роутера и прокомментирован там, где объявлены маршруты.
    application.include_router(triage_router)
    # Откат действия. Путь `/api/actions/{id}/revert` ни с одним из объявленных
    # выше шаблонов не пересекается — первый сегмент свой, поэтому порядок здесь
    # значения не имеет (в отличие от `lookup`).
    application.include_router(actions_router)
    # Поток ответа (план 02-15). `POST /api/ask` — один сегмент после `/api`, и
    # ни с одним шаблоном выше он не пересекается: у всех остальных первый
    # сегмент свой (`clients`, `commands`, `actions`, `meta`, `search`).
    # Порядок поэтому безразличен — записано строкой по той же причине, что и
    # для `actions_router`: «порядок неважен» это утверждение, а не умолчание,
    # и следующий читатель не должен выводить его заново.
    application.include_router(ask_router)
    # Наблюдаемость агента (план 05-10). Порядок безразличен, и это утверждение,
    # а не умолчание: `/api/agent/*` — свой первый сегмент, ни с одним шаблоном
    # выше он не пересекается, а `/api/clients/{client_id}/agent-pending` —
    # ДВУХсегментный путь с литеральным вторым сегментом, то есть не совпадает
    # ни с `/api/clients/{client_id}` (один сегмент), ни с `/api/clients/lookup`.
    application.include_router(agent_router)
    # Экран «На сегодня» (план 06-11). Порядок безразличен, и это утверждение, а
    # не умолчание: `/api/tasks/today` — свой первый сегмент, ни с одним
    # шаблоном выше он не пересекается.
    application.include_router(tasks_router)
    # Очередь «Что происходит» (план 06-13). Порядок относительно `agent_router`
    # безразличен, и это утверждение, а не умолчание: оба пути очереди
    # ЛИТЕРАЛЬНЫЕ (`/api/agent/feed` и `/api/agent/feed/new`), а `agent_router`
    # шаблонных маршрутов под `/api/agent/` не объявляет вовсе — его шаблон
    # живёт под `/api/agent/runs/{run_id}/…`, то есть на другой глубине и с
    # другим вторым сегментом.
    application.include_router(agent_feed_router)
    # Состояние каналов (план 07-13). Порядок безразличен, и это утверждение, а
    # не умолчание. Три пути роутера проверены поимённо: `/api/settings/messengers`
    # — ЛИТЕРАЛЬНЫЙ сегмент, а у соседей по `/api/settings/` шаблоны
    # `/api/settings/team/{user_id}/impact` и литерал `/api/settings/mail`, ни с
    # одним из которых `messengers` не совпадает; `/api/clients/{client_id}/channels`
    # — ДВУХсегментный путь с литеральным вторым сегментом, то есть не совпадает
    # ни с `/api/clients/{client_id}` (один сегмент), ни с `/api/clients/lookup`;
    # `/api/interactions/{interaction_id}/outbound` — свой первый сегмент, выше
    # такого нет ни одного.
    application.include_router(messenger_router)
    # Стейджинг байтов документа (план 08-03). Порядок безразличен, и это
    # утверждение, а не умолчание: оба пути роутера ЛИТЕРАЛЬНЫЕ
    # (`/api/documents/staging` и `/api/documents/limits`), первый сегмент
    # `documents` свой, и выше такого нет ни одного.
    #
    # Роутер подключается рядом с командным, но записи в домен не открывает:
    # он кладёт байты и отвечает их хэшем. Доменную запись делает команда
    # `document.attach` — см. докстроку модуля.
    application.include_router(documents_router)
    # Телефония (план 09-11). Порядок безразличен, и это утверждение, а не
    # умолчание. Три пути роутера проверены поимённо: `/api/settings/telephony`
    # — ЛИТЕРАЛЬНЫЙ сегмент, а у соседей по `/api/settings/` шаблон
    # `/api/settings/team/{user_id}/impact` и литералы `mail`/`messengers`, ни с
    # одним из которых `telephony` не совпадает; оба пути звонка —
    # ТРЁХсегментные под `/api/clients/{client_id}/history/{event_id}/…` с
    # литеральным последним сегментом (`call`, `recording`), то есть не
    # совпадают ни с `/api/clients/{client_id}` (один сегмент), ни с
    # `/api/clients/lookup`, ни с `…/file` и `…/pages` документов.
    application.include_router(telephony_router)
    # Фаза 10: состав воронки (план 10-05). Порядок безразличен, и это
    # утверждение, а не умолчание: единственный путь роутера —
    # `/api/settings/pipeline` — ЛИТЕРАЛЬНЫЙ сегмент, а у соседей по
    # `/api/settings/` шаблон `/api/settings/team/{user_id}/impact` и литералы
    # `mail`/`messengers`/`telephony`, ни с одним из которых `pipeline` не
    # совпадает. Команд состава воронки здесь нет — они у `commands_router`
    # (довод в докстроке `api/pipeline.py`).
    application.include_router(pipeline_router)
    # Фаза 12.2: состав этапов задач (план 12.2-03). Порядок безразличен, и это
    # утверждение, а не умолчание: единственный путь роутера — `/api/settings/task-stages`
    # — ЛИТЕРАЛЬНЫЙ сегмент, а у соседей по `/api/settings/` шаблон
    # `/api/settings/team/{user_id}/impact` (другая глубина) и литералы `mail`/`messengers`/
    # `telephony`/`pipeline`/`health`/`team`, ни с одним из которых `task-stages` не
    # совпадает. Команд состава здесь нет — они у `commands_router` (довод в докстроке
    # `api/task_stages.py`).
    application.include_router(task_stages_router)
    # Фаза 10: доска стадий (план 10-09). Порядок безразличен: единственный путь
    # `/api/deals` — ЛИТЕРАЛЬНЫЙ сегмент верхнего уровня, и ни один сосед не объявляет
    # шаблона `/api/{x}`. Команды сделок — у `commands_router` (довод в
    # докстроке `api/deals.py`).
    application.include_router(deals_router)
    # Фаза 10: фиксированные срезы отчётов (план 10-13). Порядок безразличен, и это
    # утверждение, а не умолчание: `/api/reports/funnel` — СВОЙ первый
    # сегмент `reports`, и выше такого нет ни у одного роутера, а
    # шаблона `/api/{x}` не объявляет никто. Команд здесь нет и не
    # будет: срез ничего не меняет (довод в докстроке `api/reports.py`).
    application.include_router(reports_router)
    # Фаза 10: загрузка из файла (план 10-16). Порядок безразличен, и это
    # утверждение, а не умолчание: два пути роутера ЛИТЕРАЛЬНЫЕ
    # (`/api/imports/staging`, `/api/imports/limits`), третий — шаблон
    # `/api/imports/{import_id}` под тем же СВОИМ первым сегментом `imports`,
    # которого нет ни у одного соседа; `staging` и `limits` объявлены ВЫШЕ
    # шаблона в самом роутере, поэтому ни один из них им не перехватывается.
    #
    # Роутер подключается рядом с командным, но записи в домен не открывает:
    # он кладёт байты и отвечает их хэшем. Доменную строку делает команда
    # `import.preview` — см. докстроку модуля.
    application.include_router(imports_router)
    # Фаза 10: кандидаты-дубли (план 10-18). Порядок безразличен, и это
    # утверждение, а не умолчание: `/api/duplicates` — СВОЙ первый сегмент
    # верхнего уровня, шаблона `/api/{x}` не объявляет никто, а второй путь
    # роутера (`/api/duplicates/preview`) — ЛИТЕРАЛЬНЫЙ сегмент под тем же
    # своим первым, и шаблонных маршрутов под `/api/duplicates/` нет вовсе —
    # перехватывать литерал нечему. Команды пар (`client.merge`,
    # `client.not_duplicate`) здесь не живут: они у `commands_router` (довод в
    # докстроке `api/duplicates.py`).
    application.include_router(duplicates_router)
    # Фаза 11: здоровье контура (план 11-11).
    application.include_router(health_router)
    # Фаза 12: логотип контура вошедшего (план 12-09). Шаблонных маршрутов под
    # `/api/tenant/` нет — перехватывать литерал нечему.
    application.include_router(tenant_logo_router)
    return application


app = create_app()
