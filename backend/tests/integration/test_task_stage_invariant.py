"""Рубеж «закрыта ⇔ финальный этап; этап живой» и нейтральный отказ отката (план ``12.2-02``).

Критерий 5 § Phase 12.2 «Прежнее не ломается» и схемная половина критерия 1. Ревизия ``0055``
держит инвариант ОДНОЙ строки неотложенным AFTER-триггером ``task_stage_fits`` (довод (в) её
докстроки): generic-откат пишет мимо команд, применяя ``changed_cols`` откатываемого действия,
и без рубежа в базе два достижимых пути молча дают «закрыта на рабочем» или «открыта на
финальном». Отказ рубежа — ``check_violation`` (``23514``) с именем констрейнта, и откатчик
переводит ИМЕННО эти два имени в «Прежнее значение сейчас не подходит» (решение CONTEXT
«Решено после исследования»), а не в 500. Иной ``23514`` остаётся громким, как был.

Что здесь доказано:

* рубеж в базе — прямым ``update`` РОЛЬЮ ПРИЛОЖЕНИЯ, мимо команд: закрыть задачу на рабочем
  этапе, поставить открытую на финальный, перевести на убранный этап — три отказа по имени;
* команды ``12.2-01`` на этапах: ``task.create`` — в начало первого рабочего, ``task.close`` —
  в начало финального, повторное закрытие — прежним текстом;
* откат закрытия ПОСЛЕ ревизии — прежний этап и прежнее место («снять сделано»);
* откат закрытия, сделанного ДО ревизии (его образ знает только ``closed_at``), — объявленный
  отказ ``REVERT_VALUE_REJECTED``, задача остаётся закрытой на финальном этапе. Ограничение
  называется в RUNBOOK планом ``12.2-16``; обход — перенести задачу на рабочий этап на доске.

После каждого сценария — ноль задач, нарушающих инвариант (:func:`_broken`). Сценарий
«принудительный откат переноса поверх позднего закрытия» требует команды переноса и
доказывается планом ``12.2-06``.

Только testcontainers: последний узел опускает базу до ``0054`` и поднимает обратно.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands import action_revert
from corecrm.app.commands.action_revert import REVERT_VALUE_REJECTED, RevertAction
from corecrm.app.commands.task_close import ALREADY_CLOSED, CloseTask
from corecrm.app.commands.task_create import CreateTask
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.domain.ids import ClientId
from tests.conftest import APP_ROLE
from tests.integration import test_agent_shadow, test_auth, test_bus
from tests.task_stage_support import task_board_literal, task_stages_of

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Ревизия ДО доски задач — состояние, в котором жил дорелизный ``task.close``.
BEFORE_TASK_BOARD = "0054_contour_liveness"

#: Имена двух отказов рубежа — ЛИТЕРАЛОМ из шапки ревизии, а не из откатчика: узел мерит, что
#: база отказывает ИМЕННО этими именами, а равенство с множеством откатчика держит отдельный
#: узел ниже. Возьми узел имена у откатчика — опечатка в обоих местах сошлась бы сама с собой.
STAGE_LIVE = str(task_board_literal("STAGE_LIVE"))
CLOSED_IFF_FINAL = str(task_board_literal("CLOSED_IFF_FINAL"))

#: Права людей, которыми узлы ставят, закрывают и откатывают. Агент здесь не нужен: рубеж —
#: свойство строки, а не актора.
TASK_CREATE = "task:create"
TASK_CLOSE = "task:close"
ACTION_REVERT = "action:revert"

TITLE = "Сверить акт приёмки этапа 2"


def _broken(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Сколько задач контура нарушают «закрыта ⇔ этап финальный». Ожидание всегда — ноль."""
    row = conn.execute(
        "select count(*) from app.task as t"
        "  join app.task_stage as s on s.tenant_id = t.tenant_id and s.id = t.stage_id"
        " where t.tenant_id = %s and (t.closed_at is not null) <> s.is_final",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _column(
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


def _where(conn: psycopg.Connection[TupleRow], task_id: uuid.UUID) -> tuple[uuid.UUID, Any, bool]:
    """Где стоит задача: ``(этап, ранг, закрыта)``."""
    row = conn.execute(
        "select stage_id, rank, closed_at is not null from app.task where id = %s", (task_id,)
    ).fetchone()
    assert row is not None, f"задачи {task_id} нет"
    return uuid.UUID(str(row[0])), row[1], bool(row[2])


def _tasks_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> set[uuid.UUID]:
    return {
        uuid.UUID(str(row[0]))
        for row in conn.execute("select id from app.task where tenant_id = %s", (tenant_id,))
    }


async def _create(
    bus: CommandBus,
    domain: Contour,
    client_id: uuid.UUID,
    owner_: psycopg.Connection[TupleRow],
) -> uuid.UUID:
    """Поставить задачу командой и вернуть её идентификатор — разностью до и после."""
    known = _tasks_of(owner_, domain.tenant_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE)
    outcome = await bus.execute(
        CreateTask(
            client_id=ClientId(client_id),
            title=TITLE,
            due_at=datetime.now(UTC) + timedelta(days=1),
            assignee_user_id=domain.admin.user_id,
        ),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"задача не прошла шину: {outcome}"
    fresh = _tasks_of(owner_, domain.tenant_id) - known
    assert len(fresh) == 1, f"команда положила задач: {len(fresh)}"
    return fresh.pop()


async def _close(bus: CommandBus, domain: Contour, client_id: uuid.UUID, task_id: uuid.UUID) -> int:
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CLOSE)
    outcome = await bus.execute(
        CloseTask(client_id=ClientId(client_id), task_id=task_id),
        actor,
        idempotency_key=f"close-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"закрытие не прошло шину: {outcome}"
    return int(outcome.action_id)


@contextmanager
def _as_app(migrated_db: str, tenant_id: uuid.UUID) -> Iterator[psycopg.Connection[TupleRow]]:
    """Транзакция РОЛЬЮ ПРИЛОЖЕНИЯ с тенантом контура — всегда откатываемая.

    ``set local role``, а не вход паролем роли: роль та же (RLS, колоночные гранты, право
    исполнять функцию рубежа — её), а транзакция одна, и проба срывом может снять триггер в
    ней же и вернуть его откатом (DDL в Postgres транзакционен). Роль сессии утверждается, а
    не подразумевается (урок ``D-11-30``).
    """
    with psycopg.connect(migrated_db) as conn:
        try:
            conn.execute(f"set local role {APP_ROLE}")
            conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            role = conn.execute("select current_user").fetchone()
            assert role is not None and str(role[0]) == APP_ROLE, f"роль сессии: {role}"
            yield conn
        finally:
            conn.rollback()


def _refusal(failure: BaseException) -> tuple[str | None, str | None]:
    """``(SQLSTATE, имя констрейнта)`` отказа базы."""
    diagnostics = getattr(failure, "diag", None)
    return getattr(failure, "sqlstate", None), getattr(diagnostics, "constraint_name", None)


# ---------------------------------------------------------------------------
# Имена — один факт в двух домах
# ---------------------------------------------------------------------------


def test_the_reverter_names_exactly_the_two_refusals_of_the_revision() -> None:
    """Множество откатчика == два имени отказов ревизии ``0055``.

    Откатчик ревизию не импортирует (слой ``app`` миграций не знает), и литерал там —
    второй дом имени. Переименуй констрейнт в ревизии без откатчика — откат дорелизного
    закрытия снова ответит 500, и узел ниже это поймал бы, но назвал бы следствие, а не
    причину. Этот узел называет причину.
    """
    assert frozenset({STAGE_LIVE, CLOSED_IFF_FINAL}) == action_revert._TASK_STAGE_CONSTRAINTS


class _Refused(Exception):
    """Отказ базы формой драйвера: ``sqlstate`` и ``diag.constraint_name``."""

    def __init__(self, sqlstate: str, constraint: str) -> None:
        super().__init__(constraint)
        self.sqlstate = sqlstate
        self.diag = type("Diag", (), {"constraint_name": constraint})()


def test_only_the_two_refusals_of_the_board_become_a_neutral_answer() -> None:
    """``23514`` рубежа — нейтральный отказ; ``23514`` любого иного ``check`` — по-прежнему громко.

    Сужение по ИМЕНИ, а не по SQLSTATE: ``check`` на форме строки (например, пустое имя
    этапа) при откате означал бы, что образ журнала разошёлся со схемой, — это дефект, и
    «Прежнее значение сейчас не подходит» про него было бы неправдой (довод ``42501`` в
    докстроке ``_neutral_conflict``).
    """
    for name in (STAGE_LIVE, CLOSED_IFF_FINAL):
        neutral = action_revert._neutral_conflict(_Refused("23514", name))
        assert isinstance(neutral, CommandRejected), f"{name}: {neutral!r}"
        assert str(neutral) == REVERT_VALUE_REJECTED
    assert action_revert._neutral_conflict(_Refused("23514", "task_stage_name_check")) is None, (
        "иной check_violation стал нейтральным отказом — дефект схемы спрятан за текстом"
    )


# ---------------------------------------------------------------------------
# Рубеж в базе — мимо команд, ролью приложения
# ---------------------------------------------------------------------------


async def test_the_base_refuses_a_closed_task_on_a_working_stage_and_an_open_one_on_the_final(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Прямой ``update`` роли приложения: обе половины «⇔» отказывают по имени.

    Первая половина — «закрыть, не перенося»: ровно то, что сделал бы откат дорелизного
    закрытия наоборот. Вторая — «перенести на финальный, не закрывая»: то, что сделал бы
    откат переноса поверх позднего закрытия. Обе — ``check_violation`` с именем
    ``task_closed_iff_final``, оба оператора откатываются, задача стоит, где стояла.
    """
    client_id = seed_client(owner, domain)
    task_id = await _create(CommandBus(database), domain, client_id, owner)
    stages = task_stages_of(owner, domain.tenant_id)
    before = _where(owner, task_id)

    with (
        _as_app(migrated_db, domain.tenant_id) as conn,
        pytest.raises(psycopg.errors.CheckViolation) as closed_on_working,
    ):
        conn.execute("update app.task set closed_at = now() where id = %s", (task_id,))
    assert _refusal(closed_on_working.value) == ("23514", CLOSED_IFF_FINAL)

    with (
        _as_app(migrated_db, domain.tenant_id) as conn,
        pytest.raises(psycopg.errors.CheckViolation) as open_on_final,
    ):
        conn.execute("update app.task set stage_id = %s where id = %s", (stages.final, task_id))
    assert _refusal(open_on_final.value) == ("23514", CLOSED_IFF_FINAL)

    assert _where(owner, task_id) == before
    assert _broken(owner, domain.tenant_id) == 0


async def test_the_base_refuses_a_task_on_an_archived_stage(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Перевод на убранный этап — ``task_stage_live``: задача молча исчезла бы с доски.

    Тот же дефект, что WR-02 нашёл у сделок: откат переноса, чей исходный этап с тех пор
    убран, посадил бы задачу на архивный этап, которого доска не рисует.
    """
    client_id = seed_client(owner, domain)
    task_id = await _create(CommandBus(database), domain, client_id, owner)
    archived = task_stages_of(owner, domain.tenant_id).by_name["На проверке"]
    owner.execute("update app.task_stage set archived_at = now() where id = %s", (archived,))

    with (
        _as_app(migrated_db, domain.tenant_id) as conn,
        pytest.raises(psycopg.errors.CheckViolation) as refused,
    ):
        conn.execute("update app.task set stage_id = %s where id = %s", (archived, task_id))
    assert _refusal(refused.value) == ("23514", STAGE_LIVE)
    assert _broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Команды 12.2-01 на этапах
# ---------------------------------------------------------------------------


async def test_a_new_task_lands_open_on_top_of_the_first_working_stage(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``task.create`` — в начало первого рабочего этапа; вторая задача встаёт ВЫШЕ первой."""
    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    first = await _create(bus, domain, client_id, owner)
    stages = task_stages_of(owner, domain.tenant_id)

    stage, _, closed = _where(owner, first)
    assert stage == stages.first_working and not closed, (stage, closed)
    assert _column(owner, domain.tenant_id, stages.first_working) == [first]

    second = await _create(bus, domain, client_id, owner)
    assert _column(owner, domain.tenant_id, stages.first_working) == [second, first], (
        "новая задача встала не в начало колонки (решение C2)"
    )
    assert _broken(owner, domain.tenant_id) == 0


async def test_closing_moves_the_task_to_the_top_of_the_final_stage_once(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``task.close`` — в начало финального этапа; повторное — прежним ``ALREADY_CLOSED``."""
    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    earlier = await _create(bus, domain, client_id, owner)
    later = await _create(bus, domain, client_id, owner)
    stages = task_stages_of(owner, domain.tenant_id)

    await _close(bus, domain, client_id, earlier)
    await _close(bus, domain, client_id, later)

    stage, _, closed = _where(owner, later)
    assert stage == stages.final and closed, (stage, closed)
    assert _column(owner, domain.tenant_id, stages.final) == [later, earlier], (
        "закрытая последней задача — не первая на финальном этапе"
    )
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CLOSE)
    with pytest.raises(CommandRejected) as again:
        await bus.execute(
            CloseTask(client_id=ClientId(client_id), task_id=later),
            actor,
            idempotency_key=f"close-{uuid.uuid4()}",
        )
    assert str(again.value) == ALREADY_CLOSED
    assert _broken(owner, domain.tenant_id) == 0


async def test_reverting_a_close_returns_the_task_to_its_stage_and_its_place(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Снять сделано» после ревизии — прежний этап, прежний ранг, ``closed_at is null``.

    Закрывается СРЕДНЯЯ из трёх задач: откат, вернувший задачу «в начало» или «в конец», а не
    на её место, дал бы другой порядок колонки, и узел увидел бы это сравнением колонки.
    """
    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    bottom = await _create(bus, domain, client_id, owner)
    middle = await _create(bus, domain, client_id, owner)
    top = await _create(bus, domain, client_id, owner)
    stages = task_stages_of(owner, domain.tenant_id)
    assert _column(owner, domain.tenant_id, stages.first_working) == [top, middle, bottom]
    before = _where(owner, middle)

    closed = await _close(bus, domain, client_id, middle)
    assert _where(owner, middle)[0] == stages.final

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CLOSE, ACTION_REVERT)
    outcome = await bus.execute(
        RevertAction(action_id=closed, subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат не прошёл: {outcome}"
    assert _where(owner, middle) == before, (
        f"откат закрытия вернул задачу не туда: {_where(owner, middle)} вместо {before}"
    )
    assert _column(owner, domain.tenant_id, stages.first_working) == [top, middle, bottom]
    assert _broken(owner, domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Откат закрытия, сделанного ДО ревизии, — объявленный отказ, а не 500
# ---------------------------------------------------------------------------


async def test_a_pre_revision_close_refuses_to_revert_neutrally(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Дорелизное закрытие: образ знает только ``closed_at`` — откат отказывает нейтрально.

    Контур опускается до ``0054``, и закрытие делается ФОРМОЙ дорелизной команды: строка
    журнала ``task.close``, ``app.action_id`` транзакции и ``update app.task set closed_at``
    — образ ``U`` с ``changed_cols = {closed_at}``. Подъём ``0055`` ставит закрытую задачу на
    финальный этап при погашенном аудите (поздних образов у строки нет — конфликта у отката
    тоже нет), и откат того действия шиной на голове применил бы ``closed_at = null`` к
    задаче на финальном. Рубеж отказывает, откатчик отвечает ``REVERT_VALUE_REJECTED`` —
    не исключением базы и не 500; задача осталась закрытой, действие не помечено откатанным.

    Ограничение принято (CONTEXT «Решено после исследования») и называется в RUNBOOK планом
    ``12.2-16``; обход — перенести задачу на рабочий этап на доске: она откроется.
    """
    cfg = _alembic_config(migrated_db)
    client_id = seed_client(owner, domain)
    task_id = uuid.uuid4()
    try:
        command.downgrade(cfg, BEFORE_TASK_BOARD)
        with psycopg.connect(migrated_db) as conn:
            conn.execute(
                "insert into app.task"
                " (id, tenant_id, client_id, title, due_at, assignee_user_id)"
                " values (%s, %s, %s, %s, %s, %s)",
                (
                    task_id,
                    domain.tenant_id,
                    client_id,
                    TITLE,
                    datetime.now(UTC) + timedelta(days=1),
                    domain.admin.user_id,
                ),
            )
        with psycopg.connect(migrated_db) as conn:
            row = conn.execute(
                "insert into app.action_log (tenant_id, actor_kind, actor_id, command, params,"
                " subject_kind, subject_id, reversibility, idempotency_key, outcome, finished_at)"
                " values (%s, 'human', %s, %s, %s::jsonb, 'client', %s, 'reversible', %s,"
                " 'ok', now()) returning id",
                (
                    domain.tenant_id,
                    domain.admin.user_id,
                    CloseTask.Meta.name,
                    json.dumps({"client_id": str(client_id), "task_id": str(task_id)}),
                    client_id,
                    f"old-close-{task_id.hex[:16]}",
                ),
            ).fetchone()
            assert row is not None
            action_id = int(row[0])
            conn.execute("select set_config('app.action_id', %s, true)", (str(action_id),))
            conn.execute("update app.task set closed_at = now() where id = %s", (task_id,))
        image = [
            (str(found[0]), list(found[1]))
            for found in owner.execute(
                "select op, changed_cols from audit.change_log where action_id = %s",
                (action_id,),
            )
        ]
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert image == [("U", ["closed_at"])], f"образ дорелизного закрытия не той формы: {image}"
    stages = task_stages_of(owner, domain.tenant_id)
    assert _where(owner, task_id)[0::2] == (stages.final, True), (
        "подъём 0055 не поставил закрытую задачу на финальный этап"
    )

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CLOSE, ACTION_REVERT)
    with pytest.raises(CommandRejected) as rejected:
        await CommandBus(database).execute(
            RevertAction(action_id=action_id, subject_id=ClientId(client_id)),
            actor,
            idempotency_key=f"revert-{uuid.uuid4()}",
        )
    assert str(rejected.value) == REVERT_VALUE_REJECTED, (
        f"отказ отката назвал больше, чем «прежнее не подходит»: {rejected.value!s}"
    )
    assert _where(owner, task_id)[0::2] == (stages.final, True), (
        "задача после отказа отката не осталась закрытой на финальном этапе"
    )
    undone = owner.execute(
        "select undone_by from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert undone is not None and undone[0] is None, f"действие помечено откатанным: {undone}"
    assert _broken(owner, domain.tenant_id) == 0
