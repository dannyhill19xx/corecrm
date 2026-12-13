"""Блокировка строки реестра у ``pipeline.create`` и ``agent.account_create`` после ``0047``.

Решение «после проверки планов» (``12.1-CONTEXT.md``): ревизия ``0047`` отзывает у роли
приложения табличные ``update, delete`` на ``app.tenant`` и выдаёт колоночный ``update (id)``.
PostgreSQL требует для ``select … for no key update`` право ``UPDATE`` хотя бы на одну колонку
таблицы. Полный отзыв уронил бы обе команды ``InsufficientPrivilege`` на первом же операторе, а
две доставки одного контура перестали бы идти по очереди — то есть вернулись бы две воронки и
две учётки агента, ради отказа которым блокировка и стоит.

Узел на каждую команду утверждает две вещи, и ни одна не выводится из другой:

1. **Исполняется.** Доставка ролью приложения через шину — исход ``ok``.
2. **Сериализуется на строке реестра.** Первая доставка задержана ПОСЛЕ блокировки: третье
   соединение держит ``share`` на таблице, куда она пишет. Вторая ждёт именно строку реестра —
   её запрос в ``pg_stat_activity`` и есть оператор блокировки команды, а
   ``pg_blocking_pids`` называет первую. После отпускания первая отвечает ``ok``, вторая —
   объявленным отказом, строка субъекта одна. Гонку не ловят «по случаю»: порядок задан
   замками, а не временем.

**Проба срывом** (``12.1-09-SUMMARY.md``): ревизия без ``grant update (id)`` — первая доставка
падает ``InsufficientPrivilege`` до записи, узлы красны строкой с её исходом.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, LiteralString

import psycopg
import pytest
from psycopg import sql

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandOutcome
from corecrm.app.commands import Command, agent_account_create, pipeline_create
from corecrm.app.commands.agent_account_create import AGENT_ACCOUNT_EXISTS, CreateAgentAccount
from corecrm.app.commands.pipeline_create import PIPELINE_EXISTS, CreatePipeline
from corecrm.domain.actor import Actor
from tests.integration import test_auth, test_user_create

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
owner = test_user_create.owner
database = test_user_create.database
_admin_of = test_user_create._admin_of

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько ждать, пока доставка встанет на замок. Замок берётся за миллисекунды; секунды —
#: запас на холодный пул и медленную машину, а не на ожидаемую задержку.
WAIT_SECONDS: Final = 30.0
POLL_SECONDS: Final = 0.05


@dataclass(frozen=True)
class Case:
    """Команда, держащая строку реестра, и всё, чем узел её проверяет."""

    #: Имя команды — для сообщений.
    name: str
    #: Схема и таблица, куда первая доставка пишет ПОСЛЕ блокировки: на ней её и держат.
    target: tuple[str, str]
    #: Оператор блокировки — ИЗ модуля команды: копия разошлась бы с ним молча.
    lock_sql: str
    #: Объявленный отказ второй доставки.
    refusal: str
    #: Свежая команда — каждая доставка со своим субъектом и ключом.
    build: Callable[[], Command]
    #: Число строк субъекта в контуре после гонки.
    count_sql: LiteralString


CASES: Final[tuple[Case, ...]] = (
    Case(
        name="pipeline.create",
        target=("app", "pipeline"),
        lock_sql=pipeline_create._LOCK_CONTOUR_SQL,
        refusal=PIPELINE_EXISTS,
        build=lambda: CreatePipeline(pipeline_id=uuid.uuid4(), name="Продажи"),
        count_sql=(
            "select count(*) from app.pipeline where tenant_id = %s and archived_at is null"
        ),
    ),
    Case(
        name="agent.account_create",
        target=("app", "app_user"),
        lock_sql=agent_account_create._LOCK_CONTOUR_SQL,
        refusal=AGENT_ACCOUNT_EXISTS,
        build=lambda: CreateAgentAccount(user_id=uuid.uuid4()),
        count_sql=(
            "select count(*) from app.app_user u"
            "  join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
            " where u.tenant_id = %s and r.code = 'agent'"
        ),
    ),
)

#: Сессии роли приложения, стоящие на замке, и кто их держит.
_WAITING_SQL: Final = """
select pid, query, pg_blocking_pids(pid)
  from pg_stat_activity
 where usename = 'corecrm_app' and datname = current_database()
   and state = 'active' and wait_event_type = 'Lock'
"""


async def _deliver(
    database: Database, actor: Actor, command: Command, key: str
) -> CommandOutcome | Exception:
    """Доставка шиной; исход — значение узла, а не авария (форма ``11-06``)."""
    try:
        return await CommandBus(database).execute(command, actor, idempotency_key=key)
    except Exception as refusal:  # исход — значение узла, а не авария
        return refusal


async def _waiting(
    watcher: psycopg.AsyncConnection[tuple[object, ...]],
    found: Callable[[int, str, list[int]], bool],
    first: asyncio.Task[CommandOutcome | Exception],
    what: str,
) -> int:
    """Номер сессии, стоящей на замке по признаку ``found``; иначе — отказ с исходом первой."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        cursor = await watcher.execute(_WAITING_SQL)
        for pid, query, blockers in await cursor.fetchall():
            if found(int(str(pid)), str(query), [int(str(item)) for item in blockers or []]):
                return int(str(pid))
        if first.done():
            raise AssertionError(
                f"{what}: не дождались — первая доставка уже закончилась исходом {first.result()!r}"
            )
        await asyncio.sleep(POLL_SECONDS)
    raise AssertionError(f"{what}: не дождались за {WAIT_SECONDS} с")


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
async def test_two_deliveries_run_under_the_app_role_and_queue_on_the_registry_row(
    case: Case,
    database: Database,
    owner: psycopg.Connection[tuple[object, ...]],
    contour: Contour,
    migrated_db: str,
) -> None:
    """Первая — ``ok``; вторая ждёт строку реестра, держит её первая, ответ — объявленный отказ."""
    admin = _admin_of(contour.tenant_id, contour.admin.user_id)
    lock_target = sql.SQL("lock table {} in share mode").format(sql.Identifier(*case.target))

    second_database = Database(min_size=1, max_size=1)
    await second_database.open()
    blocker = await psycopg.AsyncConnection.connect(migrated_db)
    watcher = await psycopg.AsyncConnection.connect(migrated_db, autocommit=True)
    first: asyncio.Task[CommandOutcome | Exception] | None = None
    second: asyncio.Task[CommandOutcome | Exception] | None = None
    try:
        await blocker.execute(lock_target)
        blocker_pid = blocker.info.backend_pid

        first = asyncio.create_task(
            _deliver(database, admin, case.build(), f"first-{uuid.uuid4()}")
        )
        first_pid = await _waiting(
            watcher,
            lambda _pid, _query, blockers: blocker_pid in blockers,
            first,
            f"{case.name}: первая доставка после блокировки строки реестра",
        )

        second = asyncio.create_task(
            _deliver(second_database, admin, case.build(), f"second-{uuid.uuid4()}")
        )
        await _waiting(
            watcher,
            lambda _pid, query, blockers: query.strip() == case.lock_sql and first_pid in blockers,
            first,
            f"{case.name}: вторая доставка на строке реестра за первой",
        )

        await blocker.rollback()
        outcomes = await asyncio.wait_for(asyncio.gather(first, second), WAIT_SECONDS)
    finally:
        # Замок отпускается ПЕРВЫМ: доставка, задержанная им, иначе осталась бы висеть на
        # соединении пула, которое фикстура закрывает следом.
        await blocker.close()
        for task in (first, second):
            if task is not None and not task.done():
                try:
                    await asyncio.wait_for(task, WAIT_SECONDS)
                except Exception:  # исход уже не предмет узла — он упал раньше
                    task.cancel()
        await watcher.close()
        await second_database.close()

    laid, refused = outcomes
    assert isinstance(laid, CommandOutcome) and laid.outcome == "ok", (
        f"{case.name}: первая доставка ролью приложения не исполнилась — {laid!r}"
    )
    assert isinstance(refused, Exception) and str(refused) == case.refusal, (
        f"{case.name}: вторая доставка ответила не объявленным отказом — {refused!r}"
    )
    row = owner.execute(case.count_sql, (contour.tenant_id,)).fetchone()
    assert row == (1,), f"{case.name}: строк субъекта после двух доставок — {row}"
