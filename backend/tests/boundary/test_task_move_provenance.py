"""Звено 7–8 цепочки критерия 4 § Phase 12.2: у переноса задачи, сделанного агентом, ФАКТ ЕСТЬ.

Форма — ``test_deal_move_provenance.py`` дословно, и по той же причине. «Агент двигает задачи
по политике со ссылкой на факт» держится не узлом, а формой: ``span_id`` у ``task.move_stage``
необязателен ТИПОМ (человек на доске ссылку не подаёт) и обязателен агенту ОБЪЯВЛЕНИЕМ
``Meta.agent_required`` — в ``required`` tool-схемы и рубежом шины до транзакции. Перенос без
ссылки на экране не падает: строки ``AgentFactRow`` просто не будет, и обоснование переноса
пропадёт БЕЗ КРАСНОГО (``12.2-UI-SPEC`` § Цепочка звеньев критерия 4, звено 8).

ДВЕ ПОЛОВИНЫ, И НИ ОДНА НЕ ЗАМЕНЯЕТ ВТОРУЮ
-------------------------------------------

(а) **Схема.** ``required`` tool-схемы — то, что видит МОДЕЛЬ; читается ИЗ СХЕМЫ реестра
(``tool_registry.tool_schema_of``), а не грепом по исходнику: греп зелен у команды, где
объявление есть, а схема его не прочла.

(б) **Журнал.** Среди строк ``app.action_log`` с ``actor_kind = 'agent'`` и именем
``task.move_stage`` нет ни одной с пустым ``span_id`` в ``params`` — ЛЮБОГО исхода, включая
отказ: строка об отказе несёт те же ``params``, что строка об успехе, и рубеж, отказывающий
ВНУТРИ транзакции, оставил бы здесь строку с пустой ссылкой.

Узел (б) НЕ зелен на пустой выборке: он сам производит перенос агента и утверждает, что
выборка непуста. И он ПЫТАЕТСЯ провести перенос без ссылки: сегодня шина отказывает ДО
транзакции (``AgentSurfaceFieldMissing``); в день, когда объявление снимут, перенос пройдёт,
доедет до журнала — и покраснеет здесь.

ПРОБА СРЫВОМ ДЛЯ ВСЕЙ ЦЕПОЧКИ — ОДНА
------------------------------------

Снять ``span_id`` из ``Meta.agent_required``: обязаны покраснеть ОБЕ функции этого гейта
(схема — нет в ``required``; журнал — перенос агента без ссылки прошёл), а узел отката
``test_task_move_stage.py::test_the_agent_move_reverts_like_a_human_one`` остаётся ЗЕЛЁНЫМ —
откат тут ни при чём.

ГРАНИЦА ГЕЙТА
-------------

Гейт не доказывает, что факт ДОЕДЕТ до экрана (строка ``AgentFactRow`` очереди «Что
происходит» — звено 8, общее с ходом по сделке), и не доказывает, что человек увидит кнопку
отката. Здесь проверяется только то, что перенос агента без факта НЕ СОБИРАЕТСЯ и что в
журнале его нет. Порог политики — ``test_task_move_stage.py``.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands import load_all
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of
from tests.integration import test_task_move_stage as moves

Contour = moves.Contour
contour = moves.contour
app_role_url = moves.app_role_url
domain = moves.domain
owner = moves.owner
database = moves.database
agent_user = moves.agent_user

MOVE: Final = "task.move_stage"
FACT_FIELD: Final = "span_id"


def agent_moves_in_the_journal(
    conn: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[int, dict[str, Any]]]:
    """Все переносы задач АГЕНТОМ в журнале тенанта — любого исхода: ``(id, params)``."""
    return [
        (int(row[0]), dict(row[1]))
        for row in conn.execute(
            "select id, params from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command = %s order by id",
            (contour.tenant_id, MOVE),
        )
    ]


def assert_every_agent_move_carries_a_span(rows: list[tuple[int, dict[str, Any]]]) -> None:
    """(б): у каждого переноса задачи агентом в журнале ссылка ЕСТЬ и она — адрес."""
    assert rows, "в журнале нет ни одного переноса задачи агентом — гейт направлен в пустоту"
    for action_id, params in rows:
        span = params.get(FACT_FIELD)
        assert span, (
            f"перенос задачи {action_id} записан агентом БЕЗ ссылки на факт: строки "
            f"AgentFactRow не будет, обоснование переноса пропадёт без красного (звено 8)"
        )
        uuid.UUID(str(span))


# ---------------------------------------------------------------------------
# (а) Схема: то, что видит модель
# ---------------------------------------------------------------------------


def test_the_task_move_cannot_be_assembled_by_the_agent_without_a_fact() -> None:
    """``span_id`` стоит в ``required`` tool-схемы, и схема ДОХОДИТ до модели."""
    registry = load_all()
    assert MOVE in registry, f"{MOVE} не зарегистрирована — гейту нечего стеречь"
    assert MOVE in {name for name, _ in model_facing_commands()}, (
        f"{MOVE} не в tool-блоке модели: required схемы, которую модель не видит, ничего не держит"
    )
    schema = tool_schema_of(registry[MOVE])["parameters"]
    assert FACT_FIELD in schema.get("properties", {}), f"в схеме нет поля {FACT_FIELD}"
    assert FACT_FIELD in schema.get("required", []), (
        f"{FACT_FIELD} не в required tool-схемы {MOVE}: модель МОЖЕТ предложить перенос задачи "
        f"без ссылки на наблюдённый факт. Схема: {schema}"
    )


# ---------------------------------------------------------------------------
# (б) Журнал: то, что продукт записал
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_every_agent_task_move_in_the_journal_carries_a_span(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Живой перенос агента — в журнале со ссылкой; перенос без ссылки до журнала не доходит.

    Вторая попытка (без ``span_id``) — не «лишняя проверка рубежа»: под пробой срывом она
    ПРОЙДЁТ (обработчик ссылку не требует — её требует объявление) и покрасит узел здесь,
    на журнале, а не только на схеме. Ловится только отказ команды: исход «прошло» и есть
    то, что гейт обязан увидеть в журнале.
    """
    bus = CommandBus(database)
    mine = moves.a_client(owner, domain, responsible=domain.admin.user_id)
    stages = moves.task_stages_of(owner, domain.tenant_id)
    task = await moves.create_task(bus, domain, mine, owner)
    span = moves.a_span_of(owner, domain, mine)
    moves.shadow_off(monkeypatch)
    moves.let_the_agent_move_tasks(owner, domain)
    agent = moves.agent_actor_as_seeded(agent_user, domain.tenant_id)

    founded = await moves.agent_move(bus, agent, mine, task, stages.by_name["В работе"], span=span)
    assert founded.outcome == "ok", founded

    try:
        await moves.agent_move(bus, agent, mine, task, stages.by_name["На проверке"], span=None)
    except CommandRejected:
        pass

    rows = agent_moves_in_the_journal(owner, domain)
    assert len(rows) >= 1
    assert_every_agent_move_carries_a_span(rows)


# ---------------------------------------------------------------------------
# Канарейки и граница
# ---------------------------------------------------------------------------


def test_the_gate_reddens_on_a_planted_task_move_without_a_span() -> None:
    """Подсаженный перенос без ссылки красит (б) — ТОЙ ЖЕ функцией, что живой узел."""
    with pytest.raises(AssertionError, match="БЕЗ ссылки"):
        assert_every_agent_move_carries_a_span([(7, {"task_id": "x", FACT_FIELD: None})])
    with pytest.raises(AssertionError, match="БЕЗ ссылки"):
        assert_every_agent_move_carries_a_span([(7, {"task_id": "x"})])
    with pytest.raises(ValueError):
        assert_every_agent_move_carries_a_span([(7, {FACT_FIELD: "не адрес"})])
    with pytest.raises(AssertionError, match="в пустоту"):
        assert_every_agent_move_carries_a_span([])
    assert_every_agent_move_carries_a_span([(7, {FACT_FIELD: str(uuid.uuid4())})])


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Обе половины и граница стоят ПОД УЗЛОМ, а не в прозе."""
    doc = __doc__ or ""
    _, _, halves = doc.partition("ДВЕ ПОЛОВИНЫ")
    assert "грепом по исходнику" in halves, "довод про чтение из схемы исчез"
    assert "ЛЮБОГО исхода" in halves, "довод про строки отказа исчез"
    assert "непуста" in halves, "довод про невакуумность исчез"
    _, _, probe = doc.partition("ПРОБА СРЫВОМ")
    assert "ЗЕЛЁНЫМ" in probe, "третий факт пробы (узел отката зелен) назван не был"
    _, _, boundary = doc.partition("ГРАНИЦА ГЕЙТА")
    assert "AgentFactRow" in boundary, "звено, которое гейт не доказывает, названо не было"
