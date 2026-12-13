"""Двое одновременно на доске задач: ранги, ``40P01`` и гонка с уборкой этапа (``12.2-06``).

Критерий 3 § Phase 12.2: «одновременные переносы двух пользователей не теряют и не дублируют».
Протокол блокировок (``12.2-RESEARCH`` Pattern 3) — «этап, потом задача» у всех писателей
доски, и этап ``for no key update``. Этот модуль доказывает три его следствия двумя
соединениями, а не чтением SQL:

* два переноса «после A» в один этап получают РАЗНЫЕ ранги, в порядке коммитов (Pitfall 1);
* перенос задачи «S2 → S3» и уборка S2 с приёмником S3 в ОБОИХ порядках завершаются без
  ``40P01`` (Pitfall 2);
* ``task.create`` во время уборки первого рабочего этапа садится на следующий живой рабочий
  (замер ``deal_create._FIRST_STAGE_SQL`` повторён для этапов задач);
* смена порядка, у которой задачу увели на другой этап, пока она ждала, — отказ словами этапа.

КАК УСТРОЕНА ГОНКА — И ПОЧЕМУ НЕ ФОРМОЙ ``_blocks_until_the_archiver_commits`` ДОСЛОВНО
-----------------------------------------------------------------------------------------

Форма-образец (``test_stage_archive.py``) гоняет ОДИН продуктовый оператор против архиватора,
набранного в тесте. Здесь предмет — ПОРЯДОК нескольких операторов внутри команды (этап до
задачи), и узел, набравший этот порядок у себя, проверял бы свою копию, а не обработчик.
Поэтому команды идут НАСТОЯЩЕЙ шиной (журнал, ключ, хук, обработчик — всё продуктовое), а
переплетение задаёт :class:`GatedTransactor`: транзакция одной команды встаёт ПЕРЕД названным
продуктовым оператором (константа импортируется из модуля команды — по тексту, а не по
шаблону) и ждёт, пока узел её отпустит. Вторая команда идёт свободно; «ждёт ли она» — ответ
на вопрос, держит ли первая нужную блокировку. Пробы срывом меняют ОБРАБОТЧИК, а не узел:
``for share`` вместо ``for no key update`` — равные ранги; задача раньше этапа — ``40P01``.

Только testcontainers (``slow``): узлы держат по две транзакции роли приложения.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands import task_create, task_move_stage, task_reorder, task_stage_archive
from corecrm.app.commands.task_create import CreateTask
from corecrm.app.commands.task_move_stage import SAME_STAGE, MoveTaskStage
from corecrm.app.commands.task_reorder import STAGE_CHANGED, ReorderTask
from corecrm.app.commands.task_stage_archive import ArchiveTaskStage
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from corecrm.settings import get_settings
from tests.integration import test_agent_shadow, test_auth, test_bus
from tests.integration.test_task_move_stage import (
    a_client,
    broken,
    column,
    create_task,
    place,
    tasks_of,
    where,
)
from tests.task_stage_support import task_stages_of

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько вторая команда может идти, прежде чем узел признает её ЖДУЩЕЙ. Тот же порядок, что
#: ``test_stage_archive.BLOCKED_AFTER_SECONDS``: исходы отличаются не на сотни миллисекунд, а
#: «ждёт, пока не отпустят» против «прошла за десятки миллисекунд».
BLOCKED_AFTER_SECONDS: Final = 0.5

#: Потолок любого ожидания узла: дольше — зависание, а не гонка.
STALL_SECONDS: Final = 30.0

#: SQLSTATE взаимной блокировки — часть стандарта SQL, а не деталь драйвера.
DEADLOCK: Final = "40P01"

#: Все права узлов разом: хук права закрывать при наличии ``task:close`` запросов не делает,
#: и пауза перед оператором обработчика срабатывает ровно один раз — в обработчике.
CAPS: Final = ("task:create", "task:move", "task:close", "task_stage:archive")


@dataclass
class Gate:
    """Пауза ОДНОЙ команды перед ОДНИМ продуктовым оператором — один раз."""

    statement: str
    reached: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)


class _GatedUow:
    """Соединение транзакции шины, встающее перед оператором ``gate`` до его отпускания."""

    def __init__(self, inner: Any, gate: Gate | None) -> None:
        self._inner = inner
        self._gate = gate

    async def execute(self, query: Any, params: Any = None, /) -> Any:
        gate = self._gate
        if gate is not None and query == gate.statement and not gate.reached.is_set():
            gate.reached.set()
            await gate.release.wait()
        return await self._inner.execute(query, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class GatedTransactor:
    """Источник транзакций шины поверх ``Database``: та же роль, тот же контекст, плюс пауза."""

    def __init__(self, database: Database, gate: Gate | None = None) -> None:
        self._database = database
        self._gate = gate

    @asynccontextmanager
    async def unit_of_work(self, actor: Actor, **scope: Any) -> AsyncIterator[_GatedUow]:
        async with self._database.unit_of_work(actor, **scope) as connection:
            yield _GatedUow(connection, self._gate)


@pytest.fixture
async def pool(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` ролью приложения с запасом соединений: две команды и запись отказа."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=4)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@dataclass
class Race:
    """Исход гонки: что вернула каждая команда и ждала ли вторая."""

    first: Any
    second: Any
    second_waited: bool


async def race(
    pool: Database,
    gate: Gate,
    first: Any,
    second: Any,
) -> Race:
    """Первая команда встаёт перед оператором ``gate``; вторая идёт; первая отпускается.

    ``first``/``second`` — фабрики корутин ``bus -> awaitable``: первой достаётся шина с паузой,
    второй — без. Исключения возвращаются значениями: узел обязан увидеть ``40P01``, а не
    упасть на нём раньше утверждения.
    """
    gated = CommandBus(GatedTransactor(pool, gate))
    free = CommandBus(GatedTransactor(pool))
    one = asyncio.ensure_future(first(gated))
    try:
        await asyncio.wait_for(gate.reached.wait(), STALL_SECONDS)
    except TimeoutError:
        gate.release.set()
        raise AssertionError(f"первая команда не дошла до оператора паузы: {one!r}") from None
    two = asyncio.ensure_future(second(free))
    done, _ = await asyncio.wait({two}, timeout=BLOCKED_AFTER_SECONDS)
    waited = two not in done
    gate.release.set()
    results = await asyncio.wait_for(
        asyncio.gather(one, two, return_exceptions=True), STALL_SECONDS
    )
    return Race(first=results[0], second=results[1], second_waited=waited)


def _deadlocked(result: Any) -> bool:
    """Исход — взаимная блокировка? Цепочка причин обходится: шина может обернуть отказ."""
    seen: BaseException | None = result if isinstance(result, BaseException) else None
    while seen is not None:
        if getattr(seen, "sqlstate", None) == DEADLOCK:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _ok(result: Any) -> bool:
    return not isinstance(result, BaseException) and getattr(result, "outcome", None) == "ok"


def _moving(
    actor: Actor, client_id: uuid.UUID, task_id: uuid.UUID, to: uuid.UUID, after: uuid.UUID | None
) -> Any:
    def run(bus: CommandBus) -> Any:
        return bus.execute(
            MoveTaskStage(
                client_id=ClientId(client_id), task_id=task_id, to_stage_id=to, after_task_id=after
            ),
            actor,
            idempotency_key=f"task-move-{uuid.uuid4()}",
        )

    return run


def _archiving(actor: Actor, stage_id: uuid.UUID, receiver: uuid.UUID | None) -> Any:
    def run(bus: CommandBus) -> Any:
        return bus.execute(
            ArchiveTaskStage(stage_id=stage_id, move_tasks_to=receiver),
            actor,
            idempotency_key=f"task-stage-archive-{uuid.uuid4()}",
        )

    return run


def _archived(conn: psycopg.Connection[TupleRow], stage_id: uuid.UUID) -> bool:
    row = conn.execute(
        "select archived_at is not null from app.task_stage where id = %s", (stage_id,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.fixture
def bus_for_setup(pool: Database) -> Iterator[CommandBus]:
    """Шина для подготовки узла — та же роль приложения, без паузы."""
    yield CommandBus(pool)


# ---------------------------------------------------------------------------
# Ранги: два переноса «после A»
# ---------------------------------------------------------------------------


async def test_two_moves_after_the_same_anchor_get_distinct_ranks(
    pool: Database,
    bus_for_setup: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Два «после a» в один этап — разные ранги; порядок колонки — порядок коммитов.

    Колонка «В работе»: ``a`` (1) · ``n`` (2). Первый перенос (``x``) встаёт перед своим
    ``UPDATE`` — к этому моменту он держит этап и прочёл соседа ``n``. Второй (``y``) обязан
    ЖДАТЬ на строке этапа: прочти он соседа сейчас, он прочёл бы тот же ``n`` и записал тот же
    ранг 1.5. Дождавшись коммита первого, он читает соседа СВЕЖИМ оператором — это уже ``x`` с
    1.5, — и встаёт между ``a`` и ``x``. Итог ``[a, y, x, n]``: каждый перенос исполнил «сразу
    после a» в момент своего коммита, ничьей нет.

    Проба срывом (``12.2-06-SUMMARY.md``): этап ``for share`` — второй не ждёт, ранги равны.
    """
    client_id = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    a = await create_task(bus_for_setup, domain, client_id, owner, title="a")
    n = await create_task(bus_for_setup, domain, client_id, owner, title="n")
    x = await create_task(bus_for_setup, domain, client_id, owner, title="x")
    y = await create_task(bus_for_setup, domain, client_id, owner, title="y")
    place(owner, a, working, 1)
    place(owner, n, working, 2)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, *CAPS)

    outcome = await race(
        pool,
        Gate(task_move_stage._MOVE_SQL),
        _moving(actor, client_id, x, working, a),
        _moving(actor, client_id, y, working, a),
    )

    assert _ok(outcome.first) and _ok(outcome.second), (outcome.first, outcome.second)
    rank_x, rank_y = where(owner, x)[1], where(owner, y)[1]
    assert rank_x != rank_y, f"два переноса «после a» легли одним рангом {rank_x}: ничья"
    assert column(owner, domain.tenant_id, working) == [a, y, x, n], (
        "порядок колонки — не порядок коммитов: второй перенос не прочёл ранг первого"
    )
    assert outcome.second_waited, (
        "второй перенос НЕ ждал на строке этапа — писатели ранга одного этапа не сериализованы"
    )
    assert broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Перенос против уборки этапа — без 40P01 в обоих порядках
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("first", ["archive", "move"])
async def test_a_move_and_a_stage_archive_do_not_deadlock(
    first: str,
    pool: Database,
    bus_for_setup: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Перенос ``x`` «В работе → На проверке» и уборка «В работе» с приёмником «На проверке».

    ``archive`` первой: уборка встаёт перед переносом задач — она держит строку контура,
    убираемый этап ``for update`` и приёмник ``for no key update``. Перенос обязан ЖДАТЬ на
    приёмнике, не взяв задачу: возьми он задачу раньше этапа, уборка упёрлась бы в задачу, а
    перенос — в этап, и Postgres снял бы одного ``40P01``. После коммита уборки ``x`` уже на
    приёмнике — перенос отвечает :data:`SAME_STAGE`, объявленным отказом, а не взаимоблокировкой.

    ``move`` первым: перенос встаёт перед своим ``UPDATE``, держа приёмник и ``x``. Уборка
    берёт убираемый этап и ждёт на приёмнике; после коммита переноса переносит оставшиеся
    задачи (``w``) и убирает этап.

    Проба срывом (``12.2-06-SUMMARY.md``): в переносе задача блокируется раньше этапа —
    ``[archive]`` краснеет ``40P01``.
    """
    client_id = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    removed, receiver = stages.by_name["В работе"], stages.by_name["На проверке"]
    x = await create_task(bus_for_setup, domain, client_id, owner, title="x")
    w = await create_task(bus_for_setup, domain, client_id, owner, title="w")
    place(owner, x, removed, 1)
    place(owner, w, removed, 2)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, *CAPS)
    moving = _moving(actor, client_id, x, receiver, None)
    archiving = _archiving(actor, removed, receiver)

    if first == "archive":
        outcome = await race(pool, Gate(task_stage_archive._MOVE_TASKS_SQL), archiving, moving)
        archive_result, move_result = outcome.first, outcome.second
    else:
        outcome = await race(pool, Gate(task_move_stage._MOVE_SQL), moving, archiving)
        move_result, archive_result = outcome.first, outcome.second

    assert not _deadlocked(archive_result) and not _deadlocked(move_result), (
        f"взаимная блокировка переноса и уборки: {archive_result!r} / {move_result!r}"
    )
    assert _ok(archive_result), f"уборка не прошла: {archive_result!r}"
    if first == "archive":
        assert isinstance(move_result, CommandRejected), move_result
        assert str(move_result) == SAME_STAGE
    else:
        assert _ok(move_result), f"перенос не прошёл: {move_result!r}"
    assert outcome.second_waited, "вторая команда не ждала на строке приёмника"
    assert _archived(owner, removed)
    assert {where(owner, x)[0], where(owner, w)[0]} == {receiver}
    assert broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Постановка задачи против уборки первого рабочего этапа
# ---------------------------------------------------------------------------


async def test_a_create_cannot_land_on_a_stage_being_archived(
    pool: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``task.create`` во время уборки первого рабочего этапа — на СЛЕДУЮЩИЙ живой рабочий.

    Уборка «Новой» (пустой) встаёт перед своим ``UPDATE`` архива, держа этап ``for update``.
    Постановка обязана ЖДАТЬ на нём (``_FIRST_WORKING_STAGE_SQL … for no key update``); после
    коммита уборки Postgres перечитывает строку (EvalPlanQual), предикат живости на ней не
    выполняется, строка отбрасывается — и ``LIMIT``, считающий ВОЗВРАЩЁННЫЕ строки, отдаёт
    следующую живую: «В работе». Тот же исход ЗАМЕРЕН у сделок
    (``test_stage_archive.test_a_create_cannot_land_on_a_stage_being_archived``); здесь он
    доказан для этапов задач настоящими командами.
    """
    client_id = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    first_working = stages.first_working
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, *CAPS)
    known = tasks_of(owner, domain.tenant_id)

    def creating(bus: CommandBus) -> Any:
        return bus.execute(
            CreateTask(
                client_id=ClientId(client_id),
                title="Поставлена во время уборки",
                due_at=datetime.now(UTC) + timedelta(days=1),
                assignee_user_id=domain.admin.user_id,
            ),
            actor,
            idempotency_key=f"task-{uuid.uuid4()}",
        )

    outcome = await race(
        pool,
        Gate(task_stage_archive._ARCHIVE_SQL),
        _archiving(actor, first_working, None),
        creating,
    )

    assert _ok(outcome.first) and _ok(outcome.second), (outcome.first, outcome.second)
    assert outcome.second_waited, "постановка НЕ ждала на строке убираемого этапа"
    fresh = tasks_of(owner, domain.tenant_id) - known
    assert len(fresh) == 1
    landed = where(owner, fresh.pop())[0]
    assert landed == stages.by_name["В работе"], (
        f"задача села не на следующий живой рабочий этап: {landed}; убираемый — {first_working}"
    )
    assert task_create._FIRST_WORKING_STAGE_SQL.endswith("for no key update")
    assert broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Смена порядка, у которой задачу увели на другой этап
# ---------------------------------------------------------------------------


async def test_a_reorder_refuses_once_its_task_left_the_stage(
    pool: Database,
    bus_for_setup: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Порядок прочёл этап без блокировки; пока он шёл к блокировке, задачу перенесли.

    Смена порядка встаёт перед блокировкой этапа — этап она уже прочла, но ничего не держит.
    Перенос той же задачи на другой этап проходит свободно. Отпущенная, смена порядка берёт
    ПРЕЖНИЙ этап, перечитывает задачу под ``for update`` и видит другой этап — отказ
    :data:`~corecrm.app.commands.task_reorder.STAGE_CHANGED`, а не ранг, посчитанный от соседей
    чужого этапа.
    """
    client_id = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    task = await create_task(bus_for_setup, domain, client_id, owner, title="уходящая")
    await create_task(bus_for_setup, domain, client_id, owner, title="соседка")
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, *CAPS)

    def reordering(bus: CommandBus) -> Any:
        return bus.execute(
            ReorderTask(client_id=ClientId(client_id), task_id=task, after_task_id=None),
            actor,
            idempotency_key=f"task-reorder-{uuid.uuid4()}",
        )

    outcome = await race(
        pool,
        Gate(task_reorder._STAGE_SQL),
        reordering,
        _moving(actor, client_id, task, stages.by_name["В работе"], None),
    )

    assert _ok(outcome.second), f"перенос не прошёл: {outcome.second!r}"
    assert not outcome.second_waited, "перенос ждал: смена порядка держала блокировку до этапа"
    assert isinstance(outcome.first, CommandRejected), outcome.first
    assert str(outcome.first) == STAGE_CHANGED
    assert where(owner, task)[0] == stages.by_name["В работе"]
