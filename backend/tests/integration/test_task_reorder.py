"""``task.reorder`` — порядок задачи внутри этапа (критерий 3 § Phase 12.2, C3, ``12.2-06``).

Смена порядка — команда шины: строка журнала действий и образ строки ``audit.change_log`` есть,
строки ленты клиента — НЕТ. Лента — история КЛИЕНТА, порядок — факт доски команды; кнопки
«Откатить» у смены порядка нет (отмена — перетащить обратно), а объявление ``REVERSIBLE``
проверяется обратным диффом напрямую (``apply_reverse_diff``, прецедент ``stage.reorder``).

Что здесь доказано:

* строка журнала ``task.reorder`` с субъектом-задачей, образ ``U`` ровно с ``rank``, ноль строк
  ``public.history_event`` у действия;
* место — тем же правилом, что у переноса: видимый якорь этапа задачи — сразу после него,
  иначе в начало;
* обратный дифф возвращает ранг; generic-откат кнопкой отвергает не-клиентский субъект
  (``SubjectNotFound`` — «Такой записи нет»).

Гонка «задача ушла с этапа, пока порядок ждал» — в ``test_task_move_concurrency.py``.

Только testcontainers (``slow``).
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected, SubjectNotFound
from corecrm.app.commands.action_revert import RevertAction
from corecrm.app.commands.task_close import TASK_UNKNOWN
from corecrm.app.commands.task_reorder import ReorderTask
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from tests.integration import test_agent_shadow, test_auth, test_bus, test_stage_commands
from tests.integration.test_task_move_stage import (
    a_client,
    column,
    create_task,
    image_cols,
    place,
    where,
)
from tests.task_stage_support import task_stages_of

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
revert_in_one_transaction = test_stage_commands.revert_in_one_transaction

pytestmark = [pytest.mark.slow, pytest.mark.db]

TASK_MOVE = "task:move"
ACTION_REVERT = "action:revert"


async def reorder(
    bus: CommandBus,
    actor: Actor,
    client_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    after: uuid.UUID | None = None,
) -> int:
    """Сменить порядок задачи командой шины и вернуть номер действия."""
    outcome = await bus.execute(
        ReorderTask(client_id=ClientId(client_id), task_id=task_id, after_task_id=after),
        actor,
        idempotency_key=f"task-reorder-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"смена порядка не прошла шину: {outcome}"
    return int(outcome.action_id)


async def test_no_feed_row_but_a_journal_image(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Журнал действий и образ строки — есть; строки ленты клиента — нет (решение C3).

    Шина пишет ``history_event`` только субъекту-клиенту (``bus._write_feed``), и субъект
    ``task`` — это решение, а не пропуск: «поднял карточку выше» — не событие истории клиента.
    Узел утверждает все три половины, потому что каждая по отдельности зелена на неверной
    команде: без строки журнала действие не откатить и не разобрать, без образа — нечего
    вернуть, со строкой ленты — история клиента засорена перетаскиваниями.

    Проба (записана в ``12.2-06-SUMMARY.md``): субъект ``Subject("client", "client_id")`` —
    строка ленты появляется, узел красен.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    bottom = await create_task(bus, domain, mine, owner, title="низ")
    top = await create_task(bus, domain, mine, owner, title="верх")
    assert column(owner, domain.tenant_id, stages.first_working) == [top, bottom]

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    action_id = await reorder(bus, actor, mine, top, after=bottom)
    assert column(owner, domain.tenant_id, stages.first_working) == [bottom, top]

    feed = owner.execute(
        "select count(*) from public.history_event where action_id = %s", (action_id,)
    ).fetchone()
    assert feed is not None and int(feed[0]) == 0, "смена порядка написала строку ленты клиента"

    journal = owner.execute(
        "select command, subject_kind, subject_id, reversibility, outcome"
        "  from app.action_log where id = %s",
        (action_id,),
    ).fetchone()
    assert journal is not None
    assert (str(journal[0]), str(journal[1]), uuid.UUID(str(journal[2]))) == (
        "task.reorder",
        "task",
        top,
    )
    assert (str(journal[3]), str(journal[4])) == ("reversible", "ok")
    assert image_cols(owner, action_id) == [("U", ["rank"])], "образ смены порядка — не ровно ранг"


async def test_the_reverse_diff_restores_the_rank(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """``REVERSIBLE`` проверяется, а не объявляется: обратный дифф возвращает прежний ранг.

    Обратный дифф применяется тем механизмом, которым его применяет ``action.revert``
    (``apply_reverse_diff`` в одной транзакции, форма ``test_stage_commands``): кнопки у смены
    порядка нет — generic-откат отвергает не-клиентский субъект прежде всего остального
    (``12.2-PATTERNS.md`` § 0, факт 9), и узел это тоже утверждает.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.admin.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    a = await create_task(bus, domain, mine, owner, title="a")
    b = await create_task(bus, domain, mine, owner, title="b")
    c = await create_task(bus, domain, mine, owner, title="c")
    place(owner, a, working, 1)
    place(owner, b, working, 2)
    place(owner, c, working, 3)
    before = where(owner, c)

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, ACTION_REVERT)
    action_id = await reorder(bus, actor, mine, c, after=a)
    assert column(owner, domain.tenant_id, working) == [a, c, b]

    with pytest.raises(SubjectNotFound):
        await bus.execute(
            RevertAction(action_id=action_id, subject_id=ClientId(mine)),
            actor,
            idempotency_key=f"revert-{uuid.uuid4()}",
        )

    await revert_in_one_transaction(migrated_db, action_id)
    assert where(owner, c) == before
    assert column(owner, domain.tenant_id, working) == [a, b, c]


async def test_the_place_follows_the_move_rule_and_refusals_name_the_task(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без якоря и с невидимым якорем — в начало; задача чужой карточки — ``TASK_UNKNOWN``.

    Правило места ОДНО на перенос и порядок (``task_move_stage.rank_in_stage``): невидимый
    якорь ≡ отсутствующий, без оракула. Невидимая карточка — «нет записи»; задача названа со
    своим ``client_id`` чужой карточки — один текст на «нет» и «чужая».
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id, name="Мой клиент")
    other = a_client(owner, domain, responsible=domain.manager.user_id, name="Второй клиент")
    hidden = a_client(owner, domain, responsible=domain.admin.user_id, name="Чужой клиент")
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    a = await create_task(bus, domain, mine, owner, title="a")
    h = await create_task(bus, domain, hidden, owner, title="h")
    x = await create_task(bus, domain, mine, owner, title="x")
    place(owner, a, working, 1)
    place(owner, h, working, 2)
    place(owner, x, working, 3)

    manager = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_MOVE)
    await reorder(bus, manager, mine, x, after=h)
    assert column(owner, domain.tenant_id, working) == [x, a, h], "невидимый якорь сработал"
    await reorder(bus, manager, mine, x, after=a)
    assert column(owner, domain.tenant_id, working) == [a, x, h]
    await reorder(bus, manager, mine, x)
    assert column(owner, domain.tenant_id, working) == [x, a, h]

    with pytest.raises(SubjectNotFound):
        await reorder(bus, manager, hidden, h)
    with pytest.raises(CommandRejected) as foreign:
        await reorder(bus, manager, other, x)
    assert str(foreign.value) == TASK_UNKNOWN
    assert where(owner, x)[0] == working
