"""Звено 9 цепочки критерия 3: у переноса, сделанного агентом, ФАКТ ЕСТЬ.

**Почему это рубеж, а не деталь команды.** DEAL-05 звучит «агент двигает
сделку по стадиям с ОБЯЗАТЕЛЬНОЙ ссылкой на наблюдённый факт», и держится это
не узлом, а формой: ``span_id`` у ``deal.move_stage`` обязателен ВАЛИДАТОРОМ
модели, значит в tool-схеме агента он стоит в ``required`` — модель физически
не может предложить перенос без ссылки, а не «не должна» (``10-PATTERNS``
§ 2.2а, форма ``document_set_field.py``). Перенос без ссылки при этом **не
падает** на экране: строки ``AgentFactRow`` просто не будет, и обоснование
переноса пропадёт БЕЗ КРАСНОГО (``10-UI-SPEC`` § Цепочка звеньев, звено 6).
Симптом читается как «агент не объяснил», то есть как качество, а не как
поломка. Ровно тот класс, что звено 13 фазы 9 (``test_call_span_address.py``),
и гейт написан ЕГО формой намеренно.

ДВЕ ПОЛОВИНЫ, И НИ ОДНА НЕ ЗАМЕНЯЕТ ВТОРУЮ
-------------------------------------------

(а) **Схема.** ``required`` tool-схемы — это то, что видит МОДЕЛЬ; читается ИЗ
СХЕМЫ реестра (``tool_registry.tool_schema_of``), а не грепом по исходнику:
греп зелен у команды, где поле объявлено обязательным и переопределено ниже.

(б) **Журнал.** Среди строк ``app.action_log`` с ``actor_kind = 'agent'`` и
именем ``deal.move_stage`` нет ни одной с пустым ``span_id`` в ``params`` —
ЛЮБОГО исхода, включая отказ: продукт может писать журнал мимо схемы, а строка
об отказе несёт те же ``params``, что и строка об успехе. Схема может быть верной
у продукта, который журнал пишет мимо неё.

Узел (б) НЕ зелен на пустой выборке: он сам производит перенос агента и
утверждает, что выборка непуста. И он ПЫТАЕТСЯ собрать перенос без ссылки:
сегодня это ``ValidationError`` до шины; в день, когда поле сделают
необязательным, перенос соберётся, дойдёт до журнала — и покраснеет здесь.

ПРОБА СРЫВОМ ДЛЯ ВСЕЙ ЦЕПОЧКИ — ОДНА
------------------------------------

Снять ``span_id`` из обязательных (``uuid.UUID | None = None``): обязаны
покраснеть ОБЕ функции этого гейта, а узел звена 8
(``test_reverting_a_stage_move_goes_the_same_way_as_a_human_action``) обязан
остаться ЗЕЛЁНЫМ — откат тут ни при чём. Третий факт не менее важен двух
первых: он показывает, что пробы разведены по предмету. Проба, красящая только
звено 2 (подпись), доказывает работу самого громкого звена и ничего не говорит
о молчащих.

ГРАНИЦА ГЕЙТА
-------------

Гейт не доказывает, что факт ДОЕДЕТ до экрана (``agent_fact`` в ответе
карточки — звено 6, план ``10-21``), и не доказывает, что человек увидит
кнопку отката (звено 7). Здесь проверяется только то, что перенос без факта
НЕ СОБИРАЕТСЯ и что в журнале его нет.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus
from corecrm.app.commands import load_all
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of
from corecrm.domain.ids import ClientId
from tests.integration import test_deal_move_stage as moves
from tests.integration.test_deal_commands import a_deal

Contour = moves.Contour
client = moves.client
contour = moves.contour
app_role_url = moves.app_role_url
domain = moves.domain
owner = moves.owner
pipelines = moves.pipelines
database = moves.database
agent_user = moves.agent_user

__all__ = ["pipelines"]

MOVE: Final = "deal.move_stage"
FACT_FIELD: Final = "span_id"


def agent_moves_in_the_journal(
    conn: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[int, dict[str, Any]]]:
    """Все переносы АГЕНТА в журнале тенанта — любого исхода: ``(id, params)``."""
    return [
        (int(row[0]), dict(row[1]))
        for row in conn.execute(
            "select id, params from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command = %s order by id",
            (contour.tenant_id, MOVE),
        )
    ]


def assert_every_agent_move_carries_a_span(rows: list[tuple[int, dict[str, Any]]]) -> None:
    """Звено 9 (б): у каждого переноса агента в журнале ссылка ЕСТЬ и она — адрес."""
    assert rows, "в журнале нет ни одного переноса агента — гейт направлен в пустоту"
    for action_id, params in rows:
        span = params.get(FACT_FIELD)
        assert span, (
            f"перенос {action_id} записан агентом БЕЗ ссылки на факт: строки AgentFactRow "
            f"у сделки не будет, обоснование переноса пропадёт без красного (звено 6)"
        )
        uuid.UUID(str(span))


# ---------------------------------------------------------------------------
# (а) Схема: то, что видит модель
# ---------------------------------------------------------------------------


def test_the_stage_move_cannot_be_assembled_without_a_fact() -> None:
    """``span_id`` стоит в ``required`` tool-схемы, и схема ДОХОДИТ до модели."""
    registry = load_all()
    assert MOVE in registry, f"{MOVE} не зарегистрирована — гейту нечего стеречь"
    assert MOVE in {name for name, _ in model_facing_commands()}, (
        f"{MOVE} не в tool-блоке модели: required схемы, которую модель не видит, ничего не держит"
    )
    schema = tool_schema_of(registry[MOVE])["parameters"]
    assert FACT_FIELD in schema.get("properties", {}), f"в схеме нет поля {FACT_FIELD}"
    assert FACT_FIELD in schema.get("required", []), (
        f"{FACT_FIELD} не в required tool-схемы {MOVE}: модель МОЖЕТ предложить перенос "
        f"без ссылки на наблюдённый факт, и DEAL-05 держится «не должна» вместо «не может». "
        f"Схема: {schema}"
    )


# ---------------------------------------------------------------------------
# (б) Журнал: то, что продукт записал
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_every_agent_stage_move_in_the_journal_carries_a_span(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Живой перенос агента — в журнале со ссылкой; перенос без ссылки не собирается.

    Вторая попытка (без ``span_id``) — не «лишняя проверка валидатора»: это та
    строка, которая под пробой срывом ДОЕДЕТ до журнала и покрасит узел здесь,
    а не только в схеме.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    span = moves.a_span_of(owner, pipelines, client_id)
    moves.shadow_off(monkeypatch)
    moves.let_the_agent_move_deals(owner, pipelines)

    await moves.agent_moves(
        database, pipelines, agent_user, client_id, deal_id, stages["Переговоры"], span
    )

    unfounded = None
    try:
        unfounded = moves.MoveDealStage(  # type: ignore[call-arg]
            deal_id=deal_id, client_id=ClientId(client_id), to_stage_id=stages["Договор"]
        )
    except ValidationError:
        pass
    if unfounded is not None:
        # Схема пропустила перенос без факта — пусть его увидит журнал. Ловится
        # ЛЮБОЕ исключение, а не только отказ команды: под пробой срывом
        # обработчик падает на `str(None)` в SQL, и узел обязан покраснеть на
        # СВОЁМ предмете (журнал), а не на типе чужого исключения.
        with pytest.raises(Exception):  # noqa: B017 — довод в комментарии выше
            await CommandBus(database).execute(
                unfounded,
                moves.agent_actor_as_seeded(agent_user, pipelines.tenant_id),
                idempotency_key=f"agent-move-{uuid.uuid4()}",
            )

    rows = agent_moves_in_the_journal(owner, pipelines)
    assert len(rows) >= 1
    assert_every_agent_move_carries_a_span(rows)


# ---------------------------------------------------------------------------
# Канарейки и граница
# ---------------------------------------------------------------------------


def test_the_gate_reddens_on_a_planted_move_without_a_span() -> None:
    """Подсаженный перенос без ссылки красит (б) — ТОЙ ЖЕ функцией, что живой узел."""
    with pytest.raises(AssertionError, match="БЕЗ ссылки"):
        assert_every_agent_move_carries_a_span([(7, {"deal_id": "x", FACT_FIELD: None})])
    with pytest.raises(AssertionError, match="БЕЗ ссылки"):
        assert_every_agent_move_carries_a_span([(7, {"deal_id": "x"})])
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
    assert "ЗЕЛЁНЫМ" in probe, "третий факт пробы (звено 8 зелено) назван не был"
    _, _, boundary = doc.partition("ГРАНИЦА ГЕЙТА")
    assert "10-21" in boundary, "владелец звена 6 назван не был"
