"""TASK-05, чтение состава этапов задач: запрос без кэша и ручка ``GET /api/settings/task-stages``.

Форма — ``test_pipeline_query.py`` дословно: две половины одного среза (запрос
:func:`corecrm.app.queries.task_stages.task_stages` и ручка ``api/task_stages.py``); узлы ручки
— с префиксом ``api``.

**Узел про счёт видимого построен на контуре «три из восьми», и это несущее.** На контуре, где
спрашивающий видит всё, узел зелен и у запроса, который не скоупит ничего. Администратор —
корень дерева и видит восемь; менеджер видит три своих. **Проба срывом:** замена скоупящего
``join public.client`` на ``left join`` показывает менеджеру восемь (T-12.2-03-06).

**Счёт — ОТКРЫТЫЕ задачи.** Закрытые живут на финальном этапе вечно (``0055``), и «сколько
задач на этапе» у финального читало бы всю историю закрытий; у финального экран числа не
печатает (``12.2-UI-SPEC`` § Экран 43), а сервер отвечает честным нулём открытых.
"""

from __future__ import annotations

import ast
import inspect
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.app.queries import pipeline as pipeline_query
from corecrm.app.queries import task_stages as subject
from corecrm.app.queries.task_stages import TaskStageRow, TaskStagesView, task_stages
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_rls,
)
from tests.task_stage_support import task_stages_of, top_of

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

database = test_rls.database
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько открытых задач видит менеджер и сколько есть всего. СТРОГО меньше — довод в
#: докстроке модуля.
MINE: Final = 3
THEIRS: Final = 5

#: Поля строки ответа — ровно контракт ``12.2-UI-SPEC`` § «Этапы (Экран 43)».
ROW_FIELDS: Final = frozenset(
    {"id", "name", "position", "is_final", "task_count", "can_move_up", "can_move_down"}
)


def a_task_on(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    stage_id: uuid.UUID,
    closed: bool = False,
) -> uuid.UUID:
    """Задача, положенная МИМО шины: проверяется чтение, а не постановка."""
    task_id = uuid.uuid4()
    now = datetime.now(UTC)
    conn.execute(
        "insert into app.task"
        " (id, tenant_id, client_id, title, due_at, assignee_user_id, closed_at, stage_id, rank)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            task_id,
            contour.tenant_id,
            client_id,
            f"Задача {task_id.hex[:6]}",
            now + timedelta(days=2),
            contour.admin.user_id,
            now if closed else None,
            stage_id,
            top_of(conn, contour.tenant_id, stage_id),
        ),
    )
    return task_id


async def read_as(database: Database, person: test_auth.Person, contour: Contour) -> Any:
    """Состав этапов глазами ``person`` — в транзакции ЕГО актора."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await task_stages(uow)


def rows_of(view: TaskStagesView) -> list[tuple[str, int, bool, int, bool, bool]]:
    """Строки ответа — «(имя, позиция, финальный, счёт, выше, ниже)»."""
    return [
        (row.name, row.position, row.is_final, row.task_count, row.can_move_up, row.can_move_down)
        for row in view.stages
    ]


# ---------------------------------------------------------------------------
# Форма модуля: без кэша, без тенанта в where, версия общей функцией и не сверяется
# ---------------------------------------------------------------------------


def _sql_literals() -> list[str]:
    tree = ast.parse(inspect.getsource(subject))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.search(r"\bselect\b", node.value, re.IGNORECASE)
    ]


def test_no_query_of_the_module_filters_by_tenant_in_where() -> None:
    """Тенант ставит RLS; второй предикат — второе место, где изоляция расходится."""
    literals = _sql_literals()
    assert literals, "в модуле не нашлось ни одного запроса — прибор смотрит не туда"
    offenders = []
    for text in literals:
        _head, separator, tail = text.lower().partition(" where ")
        if separator and "tenant_id" in tail.split(" group by ")[0].split(" order by ")[0]:
            offenders.append(text.strip()[:80])
    assert offenders == [], f"тенант в where: {offenders}"


def test_the_module_keeps_no_state_between_calls() -> None:
    """Кэша нет ПО ПОСТРОЕНИЮ: ни словаря, ни ``lru_cache``, ни модульной переменной."""
    source = inspect.getsource(subject)
    assert "lru_cache" not in source and "@cache" not in source
    tree = ast.parse(source)
    mutable = [
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
        if isinstance(target, ast.Name)
        and not target.id.startswith("__")
        and isinstance(node.value, ast.Dict | ast.List | ast.Set | ast.DictComp | ast.ListComp)
    ]
    assert mutable == [], f"состояние на уровне модуля: {mutable}"
    assert "**Кэша нет" in (subject.__doc__ or "")


def test_the_task_count_is_declared_lawful_next_to_the_ban_it_differs_from() -> None:
    """P10-05: счёт ЭТАПА законен, общий счёт — нет; различие записано с адресом запрета."""
    doc = subject.__doc__ or ""
    assert "queries/clients.py" in doc and "P10-05" in doc


def test_the_version_is_the_pipeline_function_and_is_never_compared() -> None:
    """Версия состава — ОДНА функция на два чтения (``queries/pipeline.composition_version``).

    Вторая формула той же строки разошлась бы с первой на первом изменении формата; сверка
    версии ради экономии запроса вернула бы инвалидацию, от которой дерево отказалось.
    """
    assert subject.composition_version is pipeline_query.composition_version
    tree = ast.parse(inspect.getsource(subject))
    compared = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and "composition_version" in ast.unparse(node)
    ]
    assert compared == [], f"версия сверяется: {compared}"


def test_the_response_models_are_the_declared_contract_without_defaults() -> None:
    """Поля — ровно контракт UI-SPEC; ни ``count``/``total``, ни умолчаний у полей ответа.

    Умолчание у поля ответа — это значение, которого сервер не посчитал: экран получил бы
    правдоподобный ноль вместо отказа.
    """
    assert set(TaskStageRow.model_fields) == ROW_FIELDS
    assert set(TaskStagesView.model_fields) == {"stages", "composition_version"}
    forbidden = {"total", "total_count", "count", "results_count"}
    assert not forbidden & (set(TaskStageRow.model_fields) | set(TaskStagesView.model_fields))
    defaulted = [
        f"{model.__name__}.{name}"
        for model in (TaskStageRow, TaskStagesView)
        for name, field in model.model_fields.items()
        if not field.is_required()
    ]
    assert defaulted == [], f"у полей ответа есть умолчания: {defaulted}"


# ---------------------------------------------------------------------------
# Порядок, края и только живые
# ---------------------------------------------------------------------------


async def test_the_order_and_the_edges_come_from_the_server(
    database: Database, domain: Contour
) -> None:
    """По ``position``; у первого нет «Выше», у рабочего перед финальным — «Ниже», у финального
    — ни того, ни другого (решение B2: финальный неподвижен)."""
    view = await read_as(database, domain.admin, domain)
    assert rows_of(view) == [
        ("Новая", 1, False, 0, False, True),
        ("В работе", 2, False, 0, True, True),
        ("На проверке", 3, False, 0, True, False),
        ("Готово", 4, True, 0, False, False),
    ]


async def test_only_live_stages_are_answered_and_the_edges_count_live_working_only(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Убранный этап не отдаётся; края считаются по ЖИВЫМ рабочим, и переименование порядок
    не меняет (``order by position, id``)."""
    stages = task_stages_of(owner, domain.tenant_id).by_name
    owner.execute("update app.task_stage set archived_at = now() where id = %s", (stages["Новая"],))
    owner.execute(
        "update app.task_stage set name = 'Аванс' where id = %s", (stages["На проверке"],)
    )
    view = await read_as(database, domain.admin, domain)
    assert rows_of(view) == [
        ("В работе", 2, False, 0, False, True),
        ("Аванс", 3, False, 0, True, False),
        ("Готово", 4, True, 0, False, False),
    ]


# ---------------------------------------------------------------------------
# Счёт — ВИДИМЫЕ спрашивающему ОТКРЫТЫЕ задачи, и это даёт JOIN
# ---------------------------------------------------------------------------


async def test_the_task_count_counts_only_open_tasks_the_asker_sees(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-12.2-03-06: менеджер, видящий три карточки из восьми, видит 3, а не 8.

    Администратор — корень дерева — видит все восемь: узел на нём один подтвердил бы фикстуру,
    а не скоуп. Закрытые задачи (на финальном) не считаются ни у кого. **Проба срывом:**
    ``left join public.client`` в запросе — менеджеру приезжает 8.
    """
    stages = task_stages_of(owner, domain.tenant_id)
    first = stages.first_working
    for index in range(MINE):
        mine = a_client_of(owner, domain, domain.manager.user_id, short_name=f"Моя {index}")
        a_task_on(owner, domain, client_id=mine, stage_id=first)
        a_task_on(owner, domain, client_id=mine, stage_id=stages.final, closed=True)
    for index in range(THEIRS):
        theirs = a_client_of(owner, domain, domain.admin.user_id, short_name=f"Чужая {index}")
        a_task_on(owner, domain, client_id=theirs, stage_id=first)

    boss = await read_as(database, domain.admin, domain)
    hand = await read_as(database, domain.manager, domain)
    assert boss.stages[0].task_count == MINE + THEIRS, (
        "администратор не видит все восемь — сломана фикстура контура, а не скоуп"
    )
    assert hand.stages[0].task_count == MINE, (
        f"менеджеру видно {hand.stages[0].task_count} задач из {MINE + THEIRS}: счёт считает "
        "чужие карточки, то есть сообщает объём контура (D-18)"
    )
    assert [row.task_count for row in hand.stages[1:]] == [0, 0, 0], (
        "закрытые задачи финального этапа попали в счёт открытых"
    )
    assert boss.stages[-1].task_count == 0


async def test_the_version_changes_with_every_composition_change(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``composition_version`` меняется от переименования, перестановки, уборки и заведения.

    Это не ключ кэша: он ничего не инвалидирует, он только даёт открытой доске заметить смену
    состава (P12.2-11). Метки — часами базы (``clock_timestamp()``): в одной транзакции
    ``now()`` не двигался бы.
    """
    stages = task_stages_of(owner, domain.tenant_id).by_name
    seen = [(await read_as(database, domain.admin, domain)).composition_version]
    for statement, args in (
        (
            "update app.task_stage set name = 'В деле', updated_at = clock_timestamp()"
            " where id = %s",
            (stages["В работе"],),
        ),
        (
            "update app.task_stage set position = 9, updated_at = clock_timestamp() where id = %s",
            (stages["Новая"],),
        ),
        (
            "update app.task_stage set archived_at = now(), updated_at = clock_timestamp()"
            " where id = %s",
            (stages["На проверке"],),
        ),
        (
            "insert into app.task_stage (id, tenant_id, name, position) values (%s, %s, %s, 7)",
            (uuid.uuid4(), domain.tenant_id, "Согласование"),
        ),
    ):
        owner.execute(statement, args)  # type: ignore[arg-type]
        seen.append((await read_as(database, domain.admin, domain)).composition_version)
    assert len(set(seen)) == len(seen), f"версия не сменилась на одном из шагов: {seen}"


# ---------------------------------------------------------------------------
# Ручка чтения — узлы с префиксом ``api``
# ---------------------------------------------------------------------------


def test_api_router_declares_only_reads_and_says_why() -> None:
    """Роутер содержит ТОЛЬКО ``GET``; причина названа с адресом ``api/commands.py``."""
    from corecrm.api import task_stages as surface

    methods = {
        method for route in surface.router.routes for method in getattr(route, "methods", set())
    }
    assert methods == {"GET"}, methods
    assert "api/commands.py" in (surface.__doc__ or "")


def test_api_authorizes_before_touching_the_domain() -> None:
    """``_authorize`` — первая строка тела ручки, до ``get_database``."""
    from corecrm.api import task_stages as surface

    source = inspect.getsource(surface.settings_task_stages)
    assert source.index("_authorize(") < source.index("get_database()")


async def test_api_answers_the_view_of_the_query_without_reshaping(
    client: AsyncClient, domain: Contour
) -> None:
    """Ответ — модель запроса: имена полей совпадают, перекладывания нет; видит и менеджер."""
    for person in (domain.admin, domain.manager):
        await login(client, person)
        answer = await client.get("/api/settings/task-stages")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert set(body) == {"stages", "composition_version"}
        assert [row["name"] for row in body["stages"]] == [
            "Новая",
            "В работе",
            "На проверке",
            "Готово",
        ]
        assert all(set(row) == ROW_FIELDS for row in body["stages"])
        assert body["stages"][-1]["is_final"] is True
        assert body["stages"][-1]["can_move_up"] is False


async def test_api_refuses_without_the_right(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой, и запроса к домену не было."""
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)
    answer = await client.get("/api/settings/task-stages")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL
