"""``task.move_stage`` — перенос задачи между этапами доски (критерии 3 и 4 § Phase 12.2).

**Предмет — одна команда шины человека и агента** (решения CONTEXT C1–C5, D-20): журнал
действий, строка ленты клиента по ФАКТУ и откат (``12.2-06``); агентская поверхность той же
команды — порог политики, только рабочие этапы, обязательная ссылка на наблюдённый факт
(``12.2-07``).

Что здесь доказано:

* место: якорь, видимый спрашивающему и стоящий на целевом этапе, — сразу после него; следующий
  ранг читается по ВСЕМ задачам этапа (невидимая задача держит своё место); невидимый, чужой и
  стоящий на другом этапе якорь ≡ отсутствующий — в начало, без оракула (T-12.2-06-02);
* финальный этап: перенос на него закрывает задачу, с него — открывает, тем же оператором; оба
  требуют сверх ``task:move`` права ``task:close`` — и вперёд, и откатом (C1, T-12.2-06-03);
* строка ленты печатает ровно одну пару «было → стало» — ИМЕНАМИ этапов, без ранга, uuid и
  момента закрытия (P12.2-18, T-12.2-06-06); у ``task.close`` после ревизии — то же;
* откат переноса возвращает этап и ранг; принудительный откат переноса поверх позднего
  закрытия упирается в рубеж ``task_stage_fits`` и отвечает нейтрально (критерий 5);
* агент (критерий 4): переносит открытую задачу между РАБОЧИМИ этапами по порогу политики и
  только с наблюдённым фактом этого клиента; на финальный этап и с него — ``AGENT_NOT_ON_FINAL``
  даже с правом закрывать (C4); без ссылки — отказ ДО транзакции; порог по умолчанию — ``deny``
  НАЗВАННОЙ строкой (C5); откат его переноса идёт путём человеческого (урок ``05-18``).

После каждого сценария, меняющего этап, — ноль задач, нарушающих «закрыта ⇔ этап финальный».

Только testcontainers (``slow``): узлы кладут и снимают домен контура.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import (
    AgentSurfaceFieldForbidden,
    AgentSurfaceFieldMissing,
    CommandBus,
    CommandOutcome,
    CommandRejected,
    SubjectNotFound,
)
from corecrm.app.commands.action_revert import (
    REVERT_VALUE_REJECTED,
    RevertAction,
    RevertConflictDetected,
)
from corecrm.app.commands.deal_move_stage import SPAN_NOT_OF_THIS_CLIENT
from corecrm.app.commands.task_close import FEED_TITLE as CLOSED_TITLE
from corecrm.app.commands.task_close import TASK_UNKNOWN, CloseTask
from corecrm.app.commands.task_create import CreateTask
from corecrm.app.commands.task_move_stage import (
    AGENT_NOT_ON_FINAL,
    CLOSE_RIGHT_REQUIRED,
    FEED_TITLE,
    FEED_TITLE_REOPENED,
    SAME_STAGE,
    STAGE_NOT_LIVE,
    MoveTaskStage,
)
from corecrm.app.policy import DEFAULT_POLICY_RULES, NARROWEST, PolicyDenied
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from tests.integration import test_agent_shadow, test_auth, test_bus, test_tasks
from tests.task_stage_support import TaskStages, task_stages_of

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
agent_user = test_agent_shadow.agent_user
agent_actor_as_seeded = test_agent_shadow.agent_actor_as_seeded
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps
a_span_of = test_tasks.a_span_of
shadow_off = test_tasks.shadow_off

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Имя команды — ключ строки политики и строки журнала.
MOVE = "task.move_stage"

#: Права узлов — строками, как их несёт актор.
TASK_CREATE = "task:create"
TASK_MOVE = "task:move"
TASK_CLOSE = "task:close"
ACTION_REVERT = "action:revert"

#: Колонки, которые пишет перенос «рабочий → рабочий», — и только они попадают в образ.
MOVED_COLUMNS = ["rank", "stage_id"]


# ---------------------------------------------------------------------------
# Помощники — общие с узлами task.reorder и двух соединений
# ---------------------------------------------------------------------------


def a_client(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    responsible: uuid.UUID,
    name: str = "Северный Стандарт",
) -> uuid.UUID:
    """Карточка с заданным ответственным, мимо шины и без ИНН (ИНН уникален в контуре).

    Ответственный — рычаг видимости: менеджер видит свои карточки и не видит карточку, чей
    ответственный — администратор над ним (дерево подчинения ``0005``).
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, responsible),
    )
    return client_id


def tasks_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> set[uuid.UUID]:
    return {
        uuid.UUID(str(row[0]))
        for row in conn.execute("select id from app.task where tenant_id = %s", (tenant_id,))
    }


async def create_task(
    bus: CommandBus,
    contour: Contour,
    client_id: uuid.UUID,
    owner_: psycopg.Connection[TupleRow],
    *,
    title: str = "Сверить акт приёмки",
) -> uuid.UUID:
    """Поставить задачу командой (администратор) и вернуть её идентификатор — разностью."""
    known = tasks_of(owner_, contour.tenant_id)
    actor = human_actor_with_caps(contour.admin.user_id, contour.tenant_id, TASK_CREATE)
    outcome = await bus.execute(
        CreateTask(
            client_id=ClientId(client_id),
            title=title,
            due_at=datetime.now(UTC) + timedelta(days=1),
            assignee_user_id=contour.admin.user_id,
        ),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"задача не прошла шину: {outcome}"
    fresh = tasks_of(owner_, contour.tenant_id) - known
    assert len(fresh) == 1, f"команда положила задач: {len(fresh)}"
    return fresh.pop()


def place(
    conn: psycopg.Connection[TupleRow], task_id: uuid.UUID, stage_id: uuid.UUID, rank: int
) -> None:
    """Поставить ОТКРЫТУЮ задачу на рабочий этап с заданным рангом — владельцем, мимо команд.

    Предмет узлов — где встанет ПЕРЕНОСИМАЯ задача; соседей удобнее расставить числом, чем
    цепочкой команд, каждая из которых сама была бы предметом.
    """
    conn.execute(
        "update app.task set stage_id = %s, rank = %s where id = %s", (stage_id, rank, task_id)
    )


def where(
    conn: psycopg.Connection[TupleRow], task_id: uuid.UUID
) -> tuple[uuid.UUID, Decimal, bool]:
    """Где стоит задача: ``(этап, ранг, закрыта)``."""
    row = conn.execute(
        "select stage_id, rank, closed_at is not null from app.task where id = %s", (task_id,)
    ).fetchone()
    assert row is not None, f"задачи {task_id} нет"
    return uuid.UUID(str(row[0])), Decimal(row[1]), bool(row[2])


def column(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, stage_id: uuid.UUID
) -> list[uuid.UUID]:
    """Задачи этапа в порядке колонки доски — ``(rank, id)``, как читает доска."""
    return [
        uuid.UUID(str(row[0]))
        for row in conn.execute(
            "select id from app.task where tenant_id = %s and stage_id = %s order by rank, id",
            (tenant_id, stage_id),
        )
    ]


def broken(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Сколько задач контура нарушают «закрыта ⇔ этап финальный». Ожидание всегда — ноль."""
    row = conn.execute(
        "select count(*) from app.task as t"
        "  join app.task_stage as s on s.tenant_id = t.tenant_id and s.id = t.stage_id"
        " where t.tenant_id = %s and (t.closed_at is not null) <> s.is_final",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


async def move(
    bus: CommandBus,
    actor: Actor,
    client_id: uuid.UUID,
    task_id: uuid.UUID,
    to_stage_id: uuid.UUID,
    *,
    after: uuid.UUID | None = None,
) -> int:
    """Перенести задачу командой шины и вернуть номер действия."""
    outcome = await bus.execute(
        MoveTaskStage(
            client_id=ClientId(client_id),
            task_id=task_id,
            to_stage_id=to_stage_id,
            after_task_id=after,
        ),
        actor,
        idempotency_key=f"task-move-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"перенос не прошёл шину: {outcome}"
    return int(outcome.action_id)


def feed_row(conn: psycopg.Connection[TupleRow], action_id: int) -> tuple[str, str, str, Any]:
    """Строка ленты действия: ``(tool, title, body, payload)``."""
    row = conn.execute(
        "select tool, title, body, payload from public.history_event where action_id = %s",
        (action_id,),
    ).fetchone()
    assert row is not None, f"у действия {action_id} нет строки ленты"
    return str(row[0]), str(row[1]), str(row[2]), row[3]


def image_cols(conn: psycopg.Connection[TupleRow], action_id: int) -> list[tuple[str, list[str]]]:
    """Образы действия: ``(op, отсортированные changed_cols)``."""
    return [
        (str(row[0]), sorted(row[1]))
        for row in conn.execute(
            "select op, changed_cols from audit.change_log where action_id = %s order by id",
            (action_id,),
        )
    ]


async def revert(
    bus: CommandBus,
    actor: Actor,
    client_id: uuid.UUID,
    action_id: int,
    *,
    force: bool = False,
) -> int:
    outcome = await bus.execute(
        RevertAction(action_id=action_id, subject_id=ClientId(client_id), force=force),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат не прошёл: {outcome}"
    return int(outcome.action_id)


def _stages(owner_: psycopg.Connection[TupleRow], contour: Contour) -> TaskStages:
    return task_stages_of(owner_, contour.tenant_id)


# ---------------------------------------------------------------------------
# Место
# ---------------------------------------------------------------------------


async def test_a_move_between_working_stages_lands_after_the_anchor(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Якорь видим и на целевом этапе — сразу после него; иначе — в начало, без оракула.

    Колонка «В работе» до переносов: ``a`` (1) · ``h`` (2, карточка менеджеру НЕ видна) ·
    ``b`` (3). Переносит МЕНЕДЖЕР:

    * ``x`` после ``a`` — между ``a`` и ``h``: следующий ранг читается по ВСЕМ задачам этапа,
      невидимая держит своё место, и «отпустил после a» не перепрыгивает через неё;
    * ``y`` после ``h`` (невидимый якорь) — в начало, как без якоря: ответ «после h» сообщил
      бы, что невидимая задача существует и где стоит (T-12.2-06-02);
    * ``z`` после задачи ДРУГОГО этапа — в начало;
    * ``w`` без якоря — в начало.

    Перенос между рабочими этапами задачу не закрывает; образ действия — ровно ``rank`` и
    ``stage_id``.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id, name="Мой клиент")
    hidden = a_client(owner, domain, responsible=domain.admin.user_id, name="Чужой клиент")
    stages = _stages(owner, domain)
    working = stages.by_name["В работе"]
    review = stages.by_name["На проверке"]

    a = await create_task(bus, domain, mine, owner, title="a")
    h = await create_task(bus, domain, hidden, owner, title="h")
    b = await create_task(bus, domain, mine, owner, title="b")
    elsewhere = await create_task(bus, domain, mine, owner, title="на другом этапе")
    place(owner, a, working, 1)
    place(owner, h, working, 2)
    place(owner, b, working, 3)
    place(owner, elsewhere, review, 1)
    x, y, z, w = [await create_task(bus, domain, mine, owner, title=n) for n in "xyzw"]

    manager = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_MOVE)
    moved = await move(bus, manager, mine, x, working, after=a)
    assert column(owner, domain.tenant_id, working) == [a, x, h, b], (
        "перенос «после a» встал не между a и невидимой задачей"
    )
    assert where(owner, x) == (working, Decimal("1.5"), False)
    assert image_cols(owner, moved) == [("U", MOVED_COLUMNS)]

    await move(bus, manager, mine, y, working, after=h)
    assert column(owner, domain.tenant_id, working)[0] == y, (
        "невидимый якорь сработал как якорь: перенос раскрыл место чужой задачи"
    )
    await move(bus, manager, mine, z, working, after=elsewhere)
    assert column(owner, domain.tenant_id, working)[0] == z, "якорь другого этапа сработал"
    await move(bus, manager, mine, w, working)
    assert column(owner, domain.tenant_id, working) == [w, z, y, a, x, h, b]
    assert all(not where(owner, task)[2] for task in (x, y, z, w))
    assert broken(owner, domain.tenant_id) == 0


async def test_the_refusals_name_the_task_and_the_stage(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Невидимый клиент — «нет записи»; чужая задача — один текст; убранный этап; тот же этап."""
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id, name="Мой клиент")
    other = a_client(owner, domain, responsible=domain.manager.user_id, name="Второй клиент")
    hidden = a_client(owner, domain, responsible=domain.admin.user_id, name="Чужой клиент")
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    hidden_task = await create_task(bus, domain, hidden, owner)
    working = stages.by_name["В работе"]
    manager = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_MOVE)

    with pytest.raises(SubjectNotFound):
        await move(bus, manager, hidden, hidden_task, working)
    with pytest.raises(CommandRejected) as foreign:
        await move(bus, manager, other, task, working)
    assert str(foreign.value) == TASK_UNKNOWN
    with pytest.raises(CommandRejected) as unknown:
        await move(bus, manager, mine, uuid.uuid4(), working)
    assert str(unknown.value) == TASK_UNKNOWN

    owner.execute(
        "update app.task_stage set archived_at = now() where id = %s",
        (stages.by_name["На проверке"],),
    )
    with pytest.raises(CommandRejected) as archived:
        await move(bus, manager, mine, task, stages.by_name["На проверке"])
    assert str(archived.value) == STAGE_NOT_LIVE
    with pytest.raises(CommandRejected) as nowhere:
        await move(bus, manager, mine, task, uuid.uuid4())
    assert str(nowhere.value) == STAGE_NOT_LIVE
    with pytest.raises(CommandRejected) as same:
        await move(bus, manager, mine, task, stages.first_working)
    assert str(same.value) == SAME_STAGE
    assert where(owner, task)[0] == stages.first_working


# ---------------------------------------------------------------------------
# Финальный этап: закрыть и открыть — одним оператором и правом закрывать
# ---------------------------------------------------------------------------


async def test_moves_to_and_from_the_final_stage_close_and_reopen(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """На финальный — закрыта, в начало; с финального — открыта; заголовок ленты — по факту.

    Три заголовка P12.2-18: «Этап задачи изменён» (рабочий → рабочий), «Задача закрыта» — ТА
    ЖЕ константа, что у ``task.close`` (закрытая флажком и закрытая доской задача — одно
    событие истории), «Задача открыта снова». ``closed_at`` выводится из ``is_final`` целевого
    этапа тем же оператором: образ закрытия переносом несёт ``closed_at`` рядом с этапом.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    earlier = await create_task(bus, domain, mine, owner, title="раньше")
    task = await create_task(bus, domain, mine, owner, title="Сверить акт приёмки")
    admin = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE)

    await move(bus, admin, mine, earlier, stages.final)
    closing = await move(bus, admin, mine, task, stages.final)
    stage, _, closed = where(owner, task)
    assert (stage, closed) == (stages.final, True)
    assert column(owner, domain.tenant_id, stages.final) == [task, earlier], (
        "закрытие переносом без якоря — не в начало финального этапа (C2)"
    )
    tool, title, body, payload = feed_row(owner, closing)
    assert (tool, title, body) == ("task.move_stage", CLOSED_TITLE, "Сверить акт приёмки")
    assert payload == {
        "task_id": str(task),
        "from_stage_id": str(stages.first_working),
        "to_stage_id": str(stages.final),
        "span_id": None,
    }
    # Образ несёт только изменившиеся колонки: ранг здесь может совпасть (верх одного этапа
    # и верх другого — оба «первый минус один»), а этап и момент закрытия меняются всегда.
    [(op, cols)] = image_cols(owner, closing)
    assert op == "U" and {"closed_at", "stage_id"} <= set(cols) <= set(MOVED_COLUMNS) | {
        "closed_at"
    }, cols

    review = stages.by_name["На проверке"]
    reopening = await move(bus, admin, mine, task, review)
    stage, _, closed = where(owner, task)
    assert (stage, closed) == (review, False)
    assert feed_row(owner, reopening)[1] == FEED_TITLE_REOPENED

    plain = await move(bus, admin, mine, task, stages.by_name["В работе"])
    assert feed_row(owner, plain)[1] == FEED_TITLE
    assert broken(owner, domain.tenant_id) == 0


async def test_the_final_stage_needs_the_close_right(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без ``task:close`` — ни на финальный, ни с него; рабочий → рабочий проходит (C1).

    Отказ объявленный (хук ``authorize``), текст — ``CLOSE_RIGHT_REQUIRED``; задача стоит,
    где стояла.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    closed_task = await create_task(bus, domain, mine, owner)
    admin = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE)
    await move(bus, admin, mine, closed_task, stages.final)

    mover = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    with pytest.raises(CommandRejected) as closing:
        await move(bus, mover, mine, task, stages.final)
    assert str(closing.value) == CLOSE_RIGHT_REQUIRED
    with pytest.raises(CommandRejected) as reopening:
        await move(bus, mover, mine, closed_task, stages.by_name["В работе"])
    assert str(reopening.value) == CLOSE_RIGHT_REQUIRED
    assert where(owner, task)[0::2] == (stages.first_working, False)
    assert where(owner, closed_task)[0::2] == (stages.final, True)

    await move(bus, mover, mine, task, stages.by_name["В работе"])
    assert where(owner, task)[0] == stages.by_name["В работе"]
    assert broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Лента — именами этапов
# ---------------------------------------------------------------------------


async def test_the_feed_row_names_stages(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """«было → стало» — ОДНА пара, именами этапов: без ранга, uuid и момента закрытия.

    Подзапрос ``changes`` ленты печатает все ``changed_cols`` образа; у переноса это ``rank``
    (число), ``stage_id`` (uuid) и — на финальный рубеж — ``closed_at`` (момент). Проекция
    по КОМАНДЕ строки оставляет у образов ``app.task`` с ``stage_id`` только эту колонку и
    разрешает её в имя (T-12.2-06-06). Строки ``task.close`` после ревизии и отката переноса —
    того же вида. Убранный этап по-прежнему называется: строки этапов не удаляются.

    Ранг в каждом действии узла МЕНЯЕТСЯ (перенос «после соседа», закрытие и откат) — иначе
    образ его не несёт, и узел был бы зелен на ленте без проекции ранга: первая проба срывом
    это и показала (``12.2-06-SUMMARY.md``).

    Проба (записана в ``12.2-06-SUMMARY.md``): снять фильтр проекции — в ленте ``rank`` и uuid.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    neighbour = await create_task(bus, domain, mine, owner, title="Соседняя задача")
    task = await create_task(bus, domain, mine, owner, title="Сверить акт приёмки")
    admin = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    await move(bus, admin, mine, neighbour, stages.by_name["В работе"])
    rank_before = where(owner, task)[1]
    await login(client, domain.admin)

    moved = await send(
        client,
        "task.move_stage",
        {
            "client_id": str(mine),
            "task_id": str(task),
            "to_stage_id": str(stages.by_name["В работе"]),
            "after_task_id": str(neighbour),
            "span_id": None,
        },
        key=f"move-{uuid.uuid4()}",
    )
    assert moved.status_code == 200, moved.text
    assert where(owner, task)[1] != rank_before, "ранг не изменился — узел ослеп к проекции"
    closed = await send(
        client,
        "task.close",
        {"client_id": str(mine), "task_id": str(task)},
        key=f"close-{uuid.uuid4()}",
    )
    assert closed.status_code == 200, closed.text
    reverted = await send(
        client,
        "action.revert",
        {"action_id": closed.json()["action_id"], "subject_id": str(mine)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert reverted.status_code == 200, reverted.text

    # «Новая» больше не нужна ни одной задаче — убрать её: имя обязано разрешаться и у
    # убранного этапа (строки этапов не удаляются, лента бессрочна).
    owner.execute(
        "update app.task_stage set archived_at = now() where id = %s", (stages.first_working,)
    )

    response = await client.get(f"/api/clients/{mine}/history")
    assert response.status_code == 200, response.text
    by_action = {item["action_id"]: item for item in response.json()["items"]}

    move_row = by_action[moved.json()["action_id"]]
    assert move_row["tool"] == "task.move_stage"
    assert move_row["title"] == FEED_TITLE
    assert move_row["body"] == "Сверить акт приёмки"
    assert move_row["changes"] == [{"field": "stage_id", "before": "Новая", "after": "В работе"}]

    close_row = by_action[closed.json()["action_id"]]
    assert close_row["changes"] == [
        {"field": "stage_id", "before": "В работе", "after": "Готово"}
    ], "строка task.close после ревизии печатает не одну пару именами"

    revert_row = by_action[reverted.json()["action_id"]]
    assert revert_row["changes"] == [{"field": "stage_id", "before": "Готово", "after": "В работе"}]

    printed = str([item["changes"] for item in by_action.values()])
    for leaked in ("rank", "closed_at", str(stages.final), str(stages.first_working)):
        assert leaked not in printed, f"в «было → стало» ленты вышло {leaked!r}: {printed}"


# ---------------------------------------------------------------------------
# Откат
# ---------------------------------------------------------------------------


async def test_the_revert_returns_stage_and_rank(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат переноса возвращает прежний этап и прежний ранг — задача встаёт на своё место.

    Переносится СРЕДНЯЯ из трёх задач колонки: откат, вернувший её «в начало» или «в конец»,
    дал бы другой порядок колонки.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    bottom = await create_task(bus, domain, mine, owner, title="низ")
    middle = await create_task(bus, domain, mine, owner, title="середина")
    top = await create_task(bus, domain, mine, owner, title="верх")
    assert column(owner, domain.tenant_id, stages.first_working) == [top, middle, bottom]
    before = where(owner, middle)

    admin = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, ACTION_REVERT)
    moved = await move(bus, admin, mine, middle, stages.by_name["На проверке"])
    assert where(owner, middle)[0] == stages.by_name["На проверке"]

    await revert(bus, admin, mine, moved)
    assert where(owner, middle) == before
    assert column(owner, domain.tenant_id, stages.first_working) == [top, middle, bottom]
    assert broken(owner, domain.tenant_id) == 0


async def test_the_revert_of_a_close_by_move_needs_the_close_right(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат закрытия-переносом открывает задачу — значит требует ``task:close`` (C1).

    Ветка ``revert`` хука читает ``closed_at`` в том, что обратный дифф собирается записать
    (``request.writes``). Без неё откат стал бы обходом права закрывать. Откат переноса
    «рабочий → рабочий» того же актора проходит: в его образе ``closed_at`` нет.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    plain_task = await create_task(bus, domain, mine, owner)
    closer = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE)
    closing = await move(bus, closer, mine, task, stages.final)
    plain = await move(bus, closer, mine, plain_task, stages.by_name["В работе"])

    reverter = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, TASK_MOVE, ACTION_REVERT
    )
    with pytest.raises(CommandRejected) as refused:
        await revert(bus, reverter, mine, closing)
    assert str(refused.value) == CLOSE_RIGHT_REQUIRED
    assert where(owner, task)[0::2] == (stages.final, True)

    await revert(bus, reverter, mine, plain)
    assert where(owner, plain_task)[0] == stages.first_working

    allowed = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE, ACTION_REVERT
    )
    await revert(bus, allowed, mine, closing)
    assert where(owner, task)[0::2] == (stages.first_working, False)
    assert broken(owner, domain.tenant_id) == 0


async def test_a_forced_revert_over_a_later_close_refuses_neutrally(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Критерий 5: откат переноса поверх позднего закрытия — нейтральный отказ, инвариант цел.

    Перенос «Новая → В работе», затем ``task.close`` (финальный этап). Откат переноса без
    ``force`` — конфликт (позднее действие тронуло ``stage_id``/``rank``). С ``force`` обратный
    дифф ставит закрытую задачу на рабочий этап — рубеж ``task_closed_iff_final`` отказывает
    внутри оператора, откатчик отвечает ``REVERT_VALUE_REJECTED`` (ветка ``23514``, план
    ``12.2-02``), а не 500; задача осталась закрытой на финальном.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    admin = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE, ACTION_REVERT
    )
    moved = await move(bus, admin, mine, task, stages.by_name["В работе"])
    closing = await bus.execute(
        CloseTask(client_id=ClientId(mine), task_id=task),
        admin,
        idempotency_key=f"close-{uuid.uuid4()}",
    )
    assert closing.outcome == "ok"

    with pytest.raises(RevertConflictDetected):
        await revert(bus, admin, mine, moved)
    with pytest.raises(CommandRejected) as refused:
        await revert(bus, admin, mine, moved, force=True)
    assert str(refused.value) == REVERT_VALUE_REJECTED, (
        f"отказ отката назвал больше, чем «прежнее не подходит»: {refused.value!s}"
    )
    assert where(owner, task)[0::2] == (stages.final, True)
    undone = owner.execute(
        "select undone_by from app.action_log where id = %s", (moved,)
    ).fetchone()
    assert undone is not None and undone[0] is None, f"действие помечено откатанным: {undone}"
    assert broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Агент (критерий 4, ``12.2-07``): рабочие этапы, порог политики, факт, откат
# ---------------------------------------------------------------------------


def let_the_agent_move_tasks(
    conn: psycopg.Connection[TupleRow], contour: Contour, mode: str = "auto"
) -> None:
    """Ревизия политики, открывающая агенту перенос задач, — ВЛАДЕЛЬЦЕМ.

    Форма и довод — ``test_deal_move_stage.let_the_agent_move_deals``: ``task.move_stage``
    приезжает в наборе порогов НАЗВАННОЙ строкой ``deny`` (C5), и узел, ставящий ревизию
    продуктовой командой, мерил бы валидатор ``agent.policy_set``, а не перенос.
    """
    conn.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, false, %s::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), contour.tenant_id, f'{{"{MOVE}": "{mode}"}}', contour.tenant_id),
    )


async def agent_move(
    bus: CommandBus,
    actor: Actor,
    client_id: uuid.UUID,
    task_id: uuid.UUID,
    to_stage_id: uuid.UUID,
    *,
    span: uuid.UUID | None,
) -> CommandOutcome:
    """Перенос АГЕНТОМ через шину; ``span`` — ссылка на факт или её отсутствие."""
    return await bus.execute(
        MoveTaskStage(
            client_id=ClientId(client_id),
            task_id=task_id,
            to_stage_id=to_stage_id,
            span_id=span,
        ),
        actor,
        idempotency_key=f"agent-task-move-{uuid.uuid4()}",
    )


def journal_size(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Строк журнала действий контура — ЛЮБОГО исхода."""
    row = conn.execute(
        "select count(*) from app.action_log where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def feed_provenance(
    conn: psycopg.Connection[TupleRow], action_id: int
) -> tuple[str, str, dict[str, Any]]:
    """Строка ленты действия: ``(record_class, actor_kind, payload)``."""
    row = conn.execute(
        "select record_class, actor_kind, payload from public.history_event where action_id = %s",
        (action_id,),
    ).fetchone()
    assert row is not None, f"у действия {action_id} нет строки ленты"
    return str(row[0]), str(row[1]), dict(row[2])


def a_derived_span_of(
    conn: psycopg.Connection[TupleRow], contour: Contour, client_id: uuid.UUID
) -> uuid.UUID:
    """ВЫВЕДЕННЫЙ фрагмент истории ЭТОГО клиента — второй кусок того же письма.

    Предмет — класс записи, а не принадлежность: фрагмент свой, но не наблюдённый, и перенос
    по нему — вывод из вывода, а не из факта (``_SPAN_SQL … record_class = 'observed'``).
    """
    observed = a_span_of(conn, contour, client_id)
    derived = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version,"
        "  subject_id, record_class, char_from, char_to, quote, text)"
        " select %s, tenant_id, source_kind, source_id, ord + 1, chunker_version,"
        "        subject_id, 'derived', char_from, char_to, quote, text"
        "   from public.content_span where id = %s",
        (derived, observed),
    )
    return derived


async def test_the_agent_moves_between_working_stages(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Агент с ПРОДУКТОВЫМ набором прав и открытой политикой: рабочий → рабочий проходит.

    Строка ленты — ``observed`` (перенос СЛУЧИЛСЯ), актор — агент, ссылка на факт — в
    ``payload`` адресом; журнал знает актора-агента и ту же ссылку. Задача остаётся открытой.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    span = a_span_of(owner, domain, mine)
    shadow_off(monkeypatch)
    let_the_agent_move_tasks(owner, domain)

    review = stages.by_name["На проверке"]
    outcome = await agent_move(
        bus, agent_actor_as_seeded(agent_user, domain.tenant_id), mine, task, review, span=span
    )
    assert outcome.outcome == "ok", outcome
    assert where(owner, task)[0::2] == (review, False)

    record_class, actor_kind, payload = feed_provenance(owner, int(outcome.action_id))
    assert (record_class, actor_kind) == ("observed", "agent")
    assert payload["span_id"] == str(span), payload
    assert payload["to_stage_id"] == str(review)
    row = owner.execute(
        "select actor_kind, outcome, params ->> 'span_id' from app.action_log where id = %s",
        (outcome.action_id,),
    ).fetchone()
    assert row is not None and tuple(row) == ("agent", "ok", str(span)), row
    assert broken(owner, domain.tenant_id) == 0


async def test_the_agent_never_touches_the_final_stage(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ни на финальный, ни с него — даже агентом, которому дописано право закрывать (C4).

    «Сделано» говорит тот, кто делал (решение ``06-11``, ``task_close.py``): правило — про
    АКТОРА, а не про его права. Поэтому первым идёт агент С ``task:close``: у него отказ
    приходит только от ветки агента в хуке, и под пробой (ветка снята) он закрыл бы задачу.
    Продуктовый агент права закрывать не имеет — у него отказ тот же, а не
    ``CLOSE_RIGHT_REQUIRED``: слова отказа называют правило, а не недостающее право.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    closed_task = await create_task(bus, domain, mine, owner)
    closer = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE)
    await move(bus, closer, mine, closed_task, stages.final)
    span = a_span_of(owner, domain, mine)
    shadow_off(monkeypatch)
    let_the_agent_move_tasks(owner, domain)

    seeded = agent_actor_as_seeded(agent_user, domain.tenant_id)
    able = agent_actor_with_caps(agent_user, domain.tenant_id, *seeded.capabilities, TASK_CLOSE)
    with pytest.raises(CommandRejected) as closing_with_the_right:
        await agent_move(bus, able, mine, task, stages.final, span=span)
    assert str(closing_with_the_right.value) == AGENT_NOT_ON_FINAL

    with pytest.raises(CommandRejected) as closing:
        await agent_move(bus, seeded, mine, task, stages.final, span=span)
    assert str(closing.value) == AGENT_NOT_ON_FINAL
    with pytest.raises(CommandRejected) as reopening:
        await agent_move(bus, seeded, mine, closed_task, stages.by_name["В работе"], span=span)
    assert str(reopening.value) == AGENT_NOT_ON_FINAL

    assert where(owner, task)[0::2] == (stages.first_working, False), "агент закрыл задачу"
    assert where(owner, closed_task)[0::2] == (stages.final, True), "агент открыл задачу"
    assert broken(owner, domain.tenant_id) == 0


async def test_the_agent_needs_an_observed_fact(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Без ссылки — отказ ДО транзакции; ссылка не того клиента или не наблюдённая — отказ.

    Отказ без ссылки — ``agent_required`` (форма ``deal.move_stage``): строки журнала нет, и
    гейт провенанса (``tests/boundary/test_task_move_provenance.py``) не видит переноса агента
    с пустой ссылкой ни одного исхода. Чужой, выведенный и несуществующий фрагмент — один
    текст ``SPAN_NOT_OF_THIS_CLIENT`` (импорт): различить их значило бы сообщить о фрагменте
    у кого-то ещё.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    other = a_client(owner, domain, responsible=domain.admin.user_id, name="Другой клиент")
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    shadow_off(monkeypatch)
    let_the_agent_move_tasks(owner, domain)
    agent = agent_actor_as_seeded(agent_user, domain.tenant_id)
    review = stages.by_name["На проверке"]

    rows_before = journal_size(owner, domain.tenant_id)
    with pytest.raises(AgentSurfaceFieldMissing, match="span_id"):
        await agent_move(bus, agent, mine, task, review, span=None)
    assert journal_size(owner, domain.tenant_id) == rows_before, (
        "отказ без ссылки оставил строку журнала: перенос агента с пустым span_id попал в "
        "app.action_log"
    )

    for unfounded in (
        a_span_of(owner, domain, other),
        a_derived_span_of(owner, domain, mine),
        uuid.uuid4(),
    ):
        with pytest.raises(CommandRejected) as refused:
            await agent_move(bus, agent, mine, task, review, span=unfounded)
        assert str(refused.value) == SPAN_NOT_OF_THIS_CLIENT
    assert where(owner, task)[0] == stages.first_working


async def test_the_default_policy_denies_agent_moves(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Порог по умолчанию — ``deny`` НАЗВАННОЙ строкой, и держит именно строка (C5).

    Ревизия — набор поставки ``DEFAULT_POLICY_RULES`` целиком, но с ``default_mode = auto``:
    так выглядит контур, где администратор включил полную автономию. Не назови поставка
    перенос задач — он получил бы автономию молча, вместе со всеми (довод строки
    ``deal.move_stage``). Узел краснеет при снятии строки, а не только при смене умолчания:
    живой ход идёт ПЕРВЫМ, и под пробой (строка снята) он применяется — красное на предмете, а
    не на утверждении о декларации, стоящем последним.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    task = await create_task(bus, domain, mine, owner)
    span = a_span_of(owner, domain, mine)
    shadow_off(monkeypatch)
    owner.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, false, %s, 'auto'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), domain.tenant_id, Jsonb(dict(DEFAULT_POLICY_RULES)), domain.tenant_id),
    )

    with pytest.raises(PolicyDenied):
        await agent_move(
            bus,
            agent_actor_as_seeded(agent_user, domain.tenant_id),
            mine,
            task,
            stages.by_name["На проверке"],
            span=span,
        )
    assert where(owner, task)[0] == stages.first_working, "ход агента под deny применён"
    assert DEFAULT_POLICY_RULES.get(MOVE) == NARROWEST, (
        "порог task.move_stage не назван в DEFAULT_POLICY_RULES"
    )


#: Путь отката — ОДИН на перенос человека и перенос агента (форма ``test_deal_move_stage``).
ONE_PATH: tuple[Any, ...] = (
    "action.revert",  # команда отката — существующая, generic
    "human",  # откатывает человек
    True,  # у переноса выставлен undone_by = действие отката
    (("U", MOVED_COLUMNS),),  # образ отката: один U по этапу и рангу
    True,  # задача вернулась на прежний этап и ранг
    "action.revert",  # «откатить откат» — тот же механизм
    (("U", MOVED_COLUMNS),),  # и тот же образ
    True,  # задача снова на целевом этапе
    True,  # у отката выставлен undone_by = повторный откат
)


async def revert_path(
    http: AsyncClient,
    owner_: psycopg.Connection[TupleRow],
    client_id: uuid.UUID,
    task_id: uuid.UUID,
    move_action_id: int,
    before: tuple[uuid.UUID, Decimal, bool],
    target: uuid.UUID,
) -> tuple[Any, ...]:
    """Путь отката одного переноса и отката этого отката — журнал, образы, домен."""

    async def revert_over_http(action_id: int) -> int:
        answer = await send(
            http,
            "action.revert",
            {"action_id": action_id, "subject_id": str(client_id)},
            key=f"revert-{uuid.uuid4()}",
        )
        assert answer.status_code == 200, answer.text
        return int(answer.json()["action_id"])

    def journal_row(action_id: int) -> tuple[str, str, int | None]:
        row = owner_.execute(
            "select command, actor_kind, undone_by from app.action_log where id = %s",
            (action_id,),
        ).fetchone()
        assert row is not None
        return str(row[0]), str(row[1]), None if row[2] is None else int(row[2])

    revert_id = await revert_over_http(move_action_id)
    restored = where(owner_, task_id)
    redo_id = await revert_over_http(revert_id)
    return (
        journal_row(revert_id)[0],
        journal_row(revert_id)[1],
        journal_row(move_action_id)[2] == revert_id,
        tuple(image_cols(owner_, revert_id)),
        restored == before,
        journal_row(redo_id)[0],
        tuple(image_cols(owner_, redo_id)),
        where(owner_, task_id)[0] == target,
        journal_row(revert_id)[2] == redo_id,
    )


async def test_the_agent_move_reverts_like_a_human_one(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Звено 9 цепочки критерия 4: два переноса, ОДИН путь отката, СРАВНЕНИЕ путей.

    Одну задачу переносит человек по HTTP, другую — агент через шину с продуктовым набором
    прав; каждый перенос откатывается существующим ``action.revert``, откат — им же. Ранги
    расставлены так, что каждое действие меняет и этап, и ранг: иначе образ нёс бы одну
    колонку, и «путь один» доказывался бы на неполном образе.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    by_human = await create_task(bus, domain, mine, owner, title="переносит человек")
    by_agent = await create_task(bus, domain, mine, owner, title="переносит агент")
    place(owner, by_human, stages.first_working, 5)
    place(owner, by_agent, stages.first_working, 7)
    span = a_span_of(owner, domain, mine)
    shadow_off(monkeypatch)
    let_the_agent_move_tasks(owner, domain)
    review = stages.by_name["На проверке"]
    await login(client, domain.admin)

    before_human = where(owner, by_human)
    human = await send(
        client,
        MOVE,
        {
            "client_id": str(mine),
            "task_id": str(by_human),
            "to_stage_id": str(review),
            "after_task_id": None,
            "span_id": None,
        },
        key=f"move-{uuid.uuid4()}",
    )
    assert human.status_code == 200, human.text
    before_agent = where(owner, by_agent)
    agent = await agent_move(
        bus, agent_actor_as_seeded(agent_user, domain.tenant_id), mine, by_agent, review, span=span
    )
    assert agent.outcome == "ok", agent
    kinds = {
        str(row[0])
        for row in owner.execute(
            "select actor_kind from app.action_log where tenant_id = %s and command = %s",
            (domain.tenant_id, MOVE),
        )
    }
    assert kinds == {"human", "agent"}, kinds

    human_path = await revert_path(
        client, owner, mine, by_human, int(human.json()["action_id"]), before_human, review
    )
    agent_path = await revert_path(
        client, owner, mine, by_agent, int(agent.action_id), before_agent, review
    )
    assert human_path == ONE_PATH, human_path
    assert agent_path == ONE_PATH, agent_path
    assert broken(owner, domain.tenant_id) == 0


async def test_the_agent_cannot_choose_placement(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Место карточки выбирает человек: агент встаёт в начало колонки (C2, C4).

    ``after_task_id`` объявлен ``Meta.agent_omitted``: в схеме агента его нет, а ненулевое
    значение от актора-агента шина отвергает ДО транзакции — строки журнала за таким вызовом
    нет, как у ``agent_required``. Тот же перенос без поля ставит задачу ПЕРВОЙ, хотя в
    колонке уже стоят карточки; человек с тем же якорем встаёт сразу после него.

    Первое утверждение — о КОЛОНКЕ, а не об исключении: под пробой (проверка в шине снята)
    узел краснеет тем, что агент встал после якоря, а не словами «не бросил».
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = _stages(owner, domain)
    review = stages.by_name["На проверке"]
    a = await create_task(bus, domain, mine, owner, title="a")
    b = await create_task(bus, domain, mine, owner, title="b")
    place(owner, a, review, 1)
    place(owner, b, review, 2)
    task = await create_task(bus, domain, mine, owner, title="переносит агент")
    human_task = await create_task(bus, domain, mine, owner, title="переносит человек")
    span = a_span_of(owner, domain, mine)
    shadow_off(monkeypatch)
    let_the_agent_move_tasks(owner, domain)
    agent = agent_actor_as_seeded(agent_user, domain.tenant_id)

    rows_before = journal_size(owner, domain.tenant_id)
    refused = False
    try:
        await bus.execute(
            MoveTaskStage(
                client_id=ClientId(mine),
                task_id=task,
                to_stage_id=review,
                after_task_id=a,
                span_id=span,
            ),
            agent,
            idempotency_key=f"agent-task-move-{uuid.uuid4()}",
        )
    except AgentSurfaceFieldForbidden:
        refused = True
    assert column(owner, domain.tenant_id, review) == [a, b], (
        f"агент выбрал место карточки: колонка {column(owner, domain.tenant_id, review)}"
    )
    assert refused, "ненулевое место от агента не отвергнуто шиной"
    assert journal_size(owner, domain.tenant_id) == rows_before, (
        "отказ месту агента оставил строку журнала: рубеж стоит внутри транзакции"
    )
    assert where(owner, task)[0] == stages.first_working

    placed = await agent_move(bus, agent, mine, task, review, span=span)
    assert placed.outcome == "ok", placed
    assert column(owner, domain.tenant_id, review) == [task, a, b], (
        "перенос агента без места встал не в начало колонки"
    )

    human = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    await move(bus, human, mine, human_task, review, after=a)
    assert column(owner, domain.tenant_id, review) == [task, a, human_task, b], (
        "человек с якорем встал не сразу после него"
    )
    assert broken(owner, domain.tenant_id) == 0
