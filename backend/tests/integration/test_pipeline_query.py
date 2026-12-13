"""DEAL-02, чтение состава воронки: запрос без кэша и ручка ``GET /api/settings/pipeline``.

Файл держит две половины одного плана (``10-05``): запрос
:func:`corecrm.app.queries.pipeline.pipeline_stages` и ручку чтения
``api/pipeline.py``. Узлы ручки названы с префиксом ``api`` — по нему их
выбирает ``-k api``.

**«Применяется сразу» — свойство КОНСТРУКЦИИ, и узла на инвалидацию здесь нет
по построению.** Запрос читает ``app.stage`` каждый раз; кэша, который мог бы
отдать старый состав, не существует, — и это утверждается не узлом «после
правки видно новое» (он зелен и у кэша с исправной инвалидацией), а узлом
«в модуле нет ни одного состояния между вызовами». Прибор «применяется сразу
на открытой доске» — предмет плана ``10-22``.

**Узел про счёт видимого построен на контуре «три из восьми», и это несущее.**
На контуре, где спрашивающий видит всё, узел зелен и у запроса, который не
скоупит ничего: оба ответа совпадают. Администратор — корень дерева и видит
восемь; менеджер видит три своих. **Проба срывом:** замена скоупящего
``join public.client`` на ``left join`` показывает менеджеру восемь.

**Все живые узлы идут через настоящий PostgreSQL.** Скоуп даёт RESTRICTIVE-
политика ``visibility`` ревизии ``0005`` на ``public.client``, и тест на моках
подтвердил бы только то, что мы правильно записали собственные ожидания.
"""

from __future__ import annotations

import ast
import inspect
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.queries import pipeline as subject
from corecrm.app.queries.pipeline import PipelineView, StageRow, pipeline_stages
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_rls,
    test_stage_commands,
)

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

database = test_rls.database
pipelines = test_stage_commands.pipelines
seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Четыре стадии в порядке позиций. Имена нарочно НЕ в алфавитном порядке:
#: узел порядка обязан различать «по позиции» и «по имени», а на алфавитно
#: упорядоченных именах оба ответа совпадают.
FOUR: Final[tuple[str, ...]] = ("Переговоры", "Договор", "Согласование", "Первый контакт")

#: Сколько сделок видит менеджер и сколько есть всего. СТРОГО меньше — довод в
#: докстроке модуля.
MINE: Final = 3
THEIRS: Final = 5


def a_deal_on(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
) -> uuid.UUID:
    """Сделка, положенная МИМО шины: проверяется чтение, а не создание."""
    deal_id = uuid.uuid4()
    conn.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, stage_entered_at)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            deal_id,
            contour.tenant_id,
            client_id,
            pipeline_id,
            stage_id,
            f"Сделка {deal_id.hex[:6]}",
            datetime.now(UTC),
        ),
    )
    return deal_id


async def read_as(database: Database, person: test_auth.Person, contour: Contour, **kw: Any) -> Any:
    """Состав воронки глазами ``person`` — в транзакции ЕГО актора."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await pipeline_stages(uow, **kw)


# ---------------------------------------------------------------------------
# Форма модуля: без кэша, без тенанта в where, без сверки версии
# ---------------------------------------------------------------------------


def _sql_literals() -> list[str]:
    """Строковые константы модуля, похожие на SQL."""
    tree = ast.parse(inspect.getsource(subject))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.search(r"\bselect\b", node.value, re.IGNORECASE)
    ]


def test_no_query_of_the_module_filters_by_tenant_in_where() -> None:
    """Тенант ставит RLS; второй предикат — второе место, где изоляция расходится.

    Проверяется ``where``-часть каждого запроса, а не весь текст: в условиях
    соединений ``tenant_id`` стоит формой (``d.tenant_id = s.tenant_id``), и это
    не фильтр по спрашивающему, а связь строк одного тенанта.
    """
    literals = _sql_literals()
    assert literals, "в модуле не нашлось ни одного запроса — прибор смотрит не туда"
    offenders = []
    for text in literals:
        _head, separator, tail = text.lower().partition(" where ")
        if separator and "tenant_id" in tail.split(" group by ")[0].split(" order by ")[0]:
            offenders.append(text.strip()[:80])
    assert offenders == [], f"тенант в where: {offenders}"


def test_the_module_keeps_no_state_between_calls() -> None:
    """Кэша нет ПО ПОСТРОЕНИЮ: ни словаря, ни ``lru_cache``, ни модульной переменной.

    Узел «после правки видно новое» зелен и у кэша с исправной инвалидацией;
    этот — красен у любого кэша вообще.
    """
    source = inspect.getsource(subject)
    assert "lru_cache" not in source and "@cache" not in source
    tree = ast.parse(source)
    mutable_module_state = [
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
        if isinstance(target, ast.Name)
        # `__all__` — список имён экспорта, а не состояние: дандеры не в счёт.
        and not target.id.startswith("__")
        and isinstance(node.value, ast.Dict | ast.List | ast.Set | ast.DictComp | ast.ListComp)
    ]
    assert mutable_module_state == [], f"состояние на уровне модуля: {mutable_module_state}"
    assert "**Кэша нет" in (subject.__doc__ or ""), "раздел про отсутствие кэша не объявлен"
    assert "queries/custom_fields.py" in (subject.__doc__ or ""), "адрес прецедента не назван"


def test_the_stage_count_is_declared_lawful_next_to_the_ban_it_differs_from() -> None:
    """P10-05: счёт СТАДИИ законен, общий счёт — нет, и различие записано в докстроке.

    Следующий читатель, увидев счёт, снимет его как нарушение D-18 — если рядом
    не будет написано, чем он отличается, с адресом запрета.
    """
    doc = subject.__doc__ or ""
    assert "queries/clients.py" in doc, "адрес запрета счётчиков не назван"
    assert "P10-05" in doc


def test_the_version_is_not_compared_anywhere_in_the_reading() -> None:
    """T-10-05-04: ``pipeline_version`` ничего не инвалидирует и ни с чем не сверяется.

    Как только его начнут сверять ради экономии запроса, вернётся ровно та
    инвалидация, от которой дерево отказалось письменно.
    """
    tree = ast.parse(inspect.getsource(subject))
    compared = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and "pipeline_version" in ast.unparse(node)
    ]
    assert compared == [], f"версия сверяется: {compared}"
    assert "version_hash" not in inspect.getsource(subject)


def test_the_response_models_carry_no_forbidden_counter_name() -> None:
    """Имена полей — ``deal_count``, а не ``count``/``total`` (гейт OpenAPI)."""
    forbidden = {"total", "total_count", "count", "results_count"}
    assert not forbidden & set(StageRow.model_fields)
    assert not forbidden & set(PipelineView.model_fields)
    assert "deal_count" in StageRow.model_fields
    assert {"can_move_up", "can_move_down", "archived_at", "position"} <= set(StageRow.model_fields)
    assert {"pipeline_id", "name", "stages", "pipeline_version"} == set(PipelineView.model_fields)


# ---------------------------------------------------------------------------
# Порядок, края, пара «живые / все»
# ---------------------------------------------------------------------------


async def test_the_order_is_by_position_and_a_rename_does_not_move_a_column(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``order by position, id``: переименование стадии порядок колонок не меняет."""
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR)

    before = await read_as(database, pipelines.admin, pipelines)
    assert before is not None
    assert [row.name for row in before.stages] == list(FOUR)
    assert [row.position for row in before.stages] == [1, 2, 3, 4]

    # Переименовать ПОСЛЕДНЮЮ в алфавитно первую: сортировка по имени подняла бы
    # её наверх, сортировка по позиции оставляет на месте.
    owner.execute("update app.stage set name = %s where id = %s", ("Аванс", stages[FOUR[-1]]))
    after = await read_as(database, pipelines.admin, pipelines)
    assert after is not None
    assert [row.id for row in after.stages] == [row.id for row in before.stages]
    assert after.stages[-1].name == "Аванс"


async def test_the_edges_come_from_the_server_over_live_stages_only(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """У первой живой ``can_move_up`` ложно, у последней — ``can_move_down``.

    Края считаются по ЖИВЫМ: архивированная стадия на позиции 1 не делает
    вторую «не первой» — кнопка «Выше» у неё не рисуется.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR)
    owner.execute("update app.stage set archived_at = now() where id = %s", (stages[FOUR[0]],))

    alive = await read_as(database, pipelines.admin, pipelines)
    assert alive is not None
    flags = [(row.name, row.can_move_up, row.can_move_down) for row in alive.stages]
    assert flags == [
        (FOUR[1], False, True),
        (FOUR[2], True, True),
        (FOUR[3], True, False),
    ], flags

    everything = await read_as(database, pipelines.admin, pipelines, include_archived=True)
    assert everything is not None
    gone = everything.stages[0]
    assert gone.name == FOUR[0] and gone.archived_at is not None
    assert (gone.can_move_up, gone.can_move_down) == (False, False)
    assert [row.name for row in everything.stages] == list(FOUR)


async def test_include_archived_distinguishes_gone_from_absent(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пара «живые / все» — тем же приёмом, что у ``queries/custom_fields.py``."""
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR[:2])
    owner.execute("update app.stage set archived_at = now() where id = %s", (stages[FOUR[1]],))

    alive = await read_as(database, pipelines.admin, pipelines)
    assert alive is not None and [row.name for row in alive.stages] == [FOUR[0]]
    everything = await read_as(database, pipelines.admin, pipelines, include_archived=True)
    assert everything is not None and [row.name for row in everything.stages] == list(FOUR[:2])


async def test_a_contour_without_a_pipeline_answers_none(
    database: Database, pipelines: Contour
) -> None:
    """Отсутствие воронки — состояние контура, а не запись: ``None``, не пустой список."""
    assert await read_as(database, pipelines.admin, pipelines) is None


# ---------------------------------------------------------------------------
# Счёт — ВИДИМОЕ спрашивающему, и это даёт JOIN
# ---------------------------------------------------------------------------


async def test_the_deal_count_counts_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-05-01: менеджер, видящий три карточки из восьми, видит 3, а не 8.

    Администратор — корень дерева — видит все восемь: узел на нём один
    подтвердил бы фикстуру, а не скоуп. **Проба срывом:** ``left join
    public.client`` в запросе — менеджеру приезжает 8.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR)
    stage_id = stages[FOUR[0]]
    for index in range(MINE):
        mine = a_client_of(owner, pipelines, pipelines.manager.user_id, short_name=f"Моя {index}")
        a_deal_on(owner, pipelines, client_id=mine, pipeline_id=pipeline_id, stage_id=stage_id)
    for index in range(THEIRS):
        theirs = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name=f"Чужая {index}")
        a_deal_on(owner, pipelines, client_id=theirs, pipeline_id=pipeline_id, stage_id=stage_id)

    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None

    assert boss.stages[0].deal_count == MINE + THEIRS, (
        "администратор не видит все восемь — сломана фикстура контура, а не скоуп"
    )
    assert hand.stages[0].deal_count == MINE, (
        f"менеджеру видно {hand.stages[0].deal_count} сделок из {MINE + THEIRS}: счёт считает "
        f"чужие карточки, то есть сообщает объём контура (D-18)"
    )
    assert [row.deal_count for row in hand.stages[1:]] == [0, 0, 0]


async def test_the_version_changes_with_the_composition(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``pipeline_version`` меняется от заведения, перестановки и архивации.

    Это не ключ кэша: он ничего не инвалидирует, он только даёт открытой доске
    заметить смену состава (P10-15).
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR[:2])
    first = await read_as(database, pipelines.admin, pipelines)
    assert first is not None

    owner.execute(
        "update app.stage set position = 3, updated_at = clock_timestamp() where id = %s",
        (stages[FOUR[1]],),
    )
    second = await read_as(database, pipelines.admin, pipelines)
    assert second is not None and second.pipeline_version != first.pipeline_version

    owner.execute(
        "update app.stage set archived_at = now(), updated_at = clock_timestamp() where id = %s",
        (stages[FOUR[1]],),
    )
    third = await read_as(database, pipelines.admin, pipelines)
    assert third is not None and third.pipeline_version != second.pipeline_version


# ---------------------------------------------------------------------------
# Ручка чтения — узлы с префиксом ``api``
# ---------------------------------------------------------------------------


def test_api_router_declares_only_reads_and_says_why() -> None:
    """Роутер содержит ТОЛЬКО ``GET``; причина названа с адресом ``api/commands.py``."""
    from corecrm.api import pipeline as surface

    methods = {
        method for route in surface.router.routes for method in getattr(route, "methods", set())
    }
    assert methods == {"GET"}, methods
    assert "api/commands.py" in (surface.__doc__ or "")


def test_api_authorizes_before_touching_the_domain() -> None:
    """``_authorize`` — первая строка тела ручки, до ``get_database``."""
    from corecrm.api import pipeline as surface

    source = inspect.getsource(surface.settings_pipeline)
    assert source.index("_authorize(") < source.index("get_database()")


async def test_api_answers_the_view_of_the_query_without_reshaping(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ — модель запроса: множества имён полей совпадают, перекладывания нет."""
    pipeline_id = seed_pipeline(owner, pipelines)
    seed_stages(owner, pipelines, pipeline_id, FOUR)
    await login(client, pipelines.admin)

    answer = await client.get("/api/settings/pipeline")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == set(PipelineView.model_fields)
    assert body["pipeline_id"] == str(pipeline_id)
    assert [row["name"] for row in body["stages"]] == list(FOUR)
    assert all(set(row) == set(StageRow.model_fields) for row in body["stages"])
    assert body["stages"][0]["can_move_up"] is False
    assert body["stages"][-1]["can_move_down"] is False


async def test_api_include_archived_is_a_query_parameter(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Диалогу «Убрать стадию» нужны и архивированные — параметром, не второй ручкой."""
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR[:2])
    owner.execute("update app.stage set archived_at = now() where id = %s", (stages[FOUR[1]],))
    await login(client, pipelines.admin)

    alive = await client.get("/api/settings/pipeline")
    everything = await client.get("/api/settings/pipeline", params={"include_archived": "true"})
    assert [row["name"] for row in alive.json()["stages"]] == [FOUR[0]]
    assert [row["name"] for row in everything.json()["stages"]] == list(FOUR[:2])


async def test_api_refuses_without_the_right(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой, и запроса к домену не было."""
    seed_pipeline(owner, pipelines)
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (pipelines.tenant_id,),
    )
    await login(client, pipelines.manager)

    answer = await client.get("/api/settings/pipeline")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_api_answers_404_when_the_contour_has_no_pipeline(
    client: AsyncClient, pipelines: Contour
) -> None:
    """Воронки нет — тот же ``404``, что на всё остальное: одна форма отказа."""
    await login(client, pipelines.admin)
    answer = await client.get("/api/settings/pipeline")
    assert answer.status_code == 404, answer.text
    assert answer.json()["detail"] == NOT_FOUND_DETAIL
