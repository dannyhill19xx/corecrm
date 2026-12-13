"""Инструмент наполнения контура активностью агента — `corecrm seed --agent-activity`.

**Зачем он вообще есть.** Приёмка Экрана 18 (§ Density Acceptance, п. 2) требует
очереди из сотни ходов и трёхсот действий, а сид их не создаёт: ни
``app.agent_run``, ни ``app.action_log``, ни ``app.task`` не входят в
``seed/loader.py::_WRITE_ORDER``. Без инструмента шаг приёмки неисполним, и
самый дешёвый выход — «посмотреть на десяти строках», то есть принять экран на
объёме, на котором язык фаз 1–5 и так работал.

**Что здесь настоящее.** Postgres с RLS, шина команд со всеми её рубежами,
политика тенанта строкой в таблице, петля агента целиком, бессрочный журнал и
лента. Двойники ровно два и оба про сеть — индекс и решение модели: живая
модель этому инструменту не нужна и не должна быть нужна (ход ≈76 с, а
приёмочный объём — сотня ходов).

**Главное утверждение файла — путь записи, а не число строк.** Действия
попадают в ``app.action_log`` ЧЕРЕЗ ШИНУ, потому что другого пути нет по
построению: ``INSERT`` на ``app.action_log`` прикладной роли не выдан
(``tests/boundary/test_db_guards.py``). Числа проверяются рядом, чтобы объём
приёмки был объявленным, а не «сколько получилось».
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.cli import seed_agent_activity
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME
from tests.integration import test_agent_run, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
domain = test_bus.domain
owner = test_bus.owner

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько ходов и действий просит узел. Числа МАЛЫЕ намеренно: предмет — что
#: инструмент кладёт РОВНО объявленное и кладёт это шиной, а не что он выдержит
#: три сотни. Продуктовые умолчания (100 и 300) проверяются отдельным узлом по
#: разбору аргументов, без прогона.
RUNS = 3
ACTIONS = 7


def _a_contour_with_letters(
    conn: psycopg.Connection[TupleRow], domain: Contour, letters: int
) -> uuid.UUID:
    """Карточка с письмами и фрагментом источника — почва для ходов.

    Писем НЕСКОЛЬКО, потому что ключ дедупа хода — ``trigger_event_id``: одно
    письмо порождает ровно один ход, и инструмент обязан брать следующее, а не
    натыкаться на повтор доставки.
    """
    client_id = test_bus.seed_client(conn, domain)
    for _ in range(letters):
        test_agent_run._letter(conn, domain.tenant_id, client_id)
    test_agent_run.a_span(conn, domain.tenant_id, client_id)
    return client_id


def _agent_actions(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Действия агента ПО ДОМЕНУ: канал вывода хода в объём не входит."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, command, run_id, outcome from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command <> %s"
            " order by id",
            (tenant_id, PROPOSE_NAME),
        )
    ]


@pytest.fixture(autouse=True)
def _write_is_allowed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Инструмент пишет в домен, значит shadow снят — как в контуре фазы 6."""
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_the_tool_creates_the_declared_volume_of_runs_and_actions(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Ровно N ходов, ровно M действий, и каждое несёт свой ход."""
    _a_contour_with_letters(owner, domain, letters=RUNS + 2)

    report = await seed_agent_activity(
        database, tenant_id=domain.tenant_id, runs=RUNS, actions=ACTIONS
    )

    runs = owner.execute(
        "select count(*) from app.agent_run where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert runs is not None and runs[0] == RUNS
    assert report.runs == RUNS

    actions = _agent_actions(owner, domain.tenant_id)
    assert len(actions) == ACTIONS
    assert report.actions == ACTIONS
    # Провенанс (план 06-01) — не украшение: без `run_id` строка очереди не
    # группируется в ход, и заголовку хода не к чему прикрепиться.
    assert all(row[2] is not None for row in actions)


async def test_a_run_of_exactly_one_action_is_always_present(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Иначе состояние 2 Экрана 18 непроверяемо.

    Ход из одного действия заголовка не получает вовсе (P6-02), и приёмка обязана
    увидеть эту форму глазами. Объём, в котором все ходы одинаковой длины,
    проверяет одну форму из двух.
    """
    _a_contour_with_letters(owner, domain, letters=RUNS + 2)

    await seed_agent_activity(database, tenant_id=domain.tenant_id, runs=RUNS, actions=ACTIONS)

    lengths = [
        int(row[0])
        for row in owner.execute(
            "select count(*) from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command <> %s"
            " group by run_id",
            (domain.tenant_id, PROPOSE_NAME),
        )
    ]
    assert 1 in lengths, lengths
    # И хотя бы один ход ДЛИННЕЕ одного действия: заголовок хода без такого
    # объёма тоже нечем принимать.
    assert max(lengths) > 1, lengths


async def test_the_queue_gets_the_states_a_human_has_to_triage(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Ждущие решения и откаченные — обязательны, иначе ряды действий не увидеть.

    Состояние строки очереди считает проекция (`app/queries/agent_feed.py`), и
    считает она его из ЖУРНАЛА: `outcome='failed'` плюс `blocker='gated'` у хода
    даёт «ждёт решения», `undone_by` — «откачено». Инструмент обязан создать оба,
    иначе приёмка Экрана 18 увидит один ряд действий из четырёх.
    """
    _a_contour_with_letters(owner, domain, letters=RUNS + 2)

    await seed_agent_activity(database, tenant_id=domain.tenant_id, runs=RUNS, actions=ACTIONS)

    gated = owner.execute(
        "select count(*) from app.action_log a"
        "  join app.agent_run r on r.tenant_id = a.tenant_id and r.id = a.run_id"
        " where a.tenant_id = %s and a.outcome = 'failed' and r.blocker = 'gated'",
        (domain.tenant_id,),
    ).fetchone()
    assert gated is not None and gated[0] > 0

    undone = owner.execute(
        "select count(*) from app.action_log"
        " where tenant_id = %s and actor_kind = 'agent' and undone_by is not null",
        (domain.tenant_id,),
    ).fetchone()
    assert undone is not None and undone[0] > 0


async def test_the_tool_writes_the_journal_only_through_the_bus(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Каждое действие инструмента имеет исход и версию политики.

    **Это утверждение о ПУТИ, а не о содержимом.** Строку с `outcome` и
    `policy_revision` умеет писать только шина: номер действия назначает база
    (`app.begin_action`), исход дописывает шина, а версию политики она кладёт
    ДО вставки — колонки нет в разрешённом наборе append-only-триггера, и
    дописать её потом физически нельзя (план 06-01). Прямой `INSERT` мимо шины
    невозможен по построению: гранта нет у прикладной роли.
    """
    _a_contour_with_letters(owner, domain, letters=RUNS + 2)

    await seed_agent_activity(database, tenant_id=domain.tenant_id, runs=RUNS, actions=ACTIONS)

    rows = [
        tuple(row)
        for row in owner.execute(
            "select outcome, policy_revision from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command <> %s",
            (domain.tenant_id, PROPOSE_NAME),
        )
    ]
    assert rows
    assert all(row[0] in {"ok", "failed"} for row in rows), rows
    assert all(row[1] is not None for row in rows), rows


async def test_the_tool_refuses_to_run_with_the_shadow_gate_up(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shadow включён ⇒ громкий отказ, а не контур с одними отказами.

    Инструмент, отработавший при поднятом shadow, положил бы три сотни строк
    `outcome='failed'` и назвал бы это объёмом приёмки: экран показал бы один
    ряд действий вместо четырёх, а причина была бы не видна ниоткуда.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "1")
    get_settings.cache_clear()
    _a_contour_with_letters(owner, domain, letters=RUNS + 2)

    with pytest.raises(RuntimeError, match="CORECRM_AGENT_SHADOW"):
        await seed_agent_activity(database, tenant_id=domain.tenant_id, runs=RUNS, actions=ACTIONS)


@pytest.mark.parametrize(
    ("runs", "actions"),
    [
        # ОПАСНАЯ обстановка: ходов меньше, чем период порога, — то есть НИ ОДИН
        # ход не упирается в «спрашивает». Здесь единственный ход из одного
        # действия даёт оговорка «последнему дописок не достаётся», и больше
        # ничто.
        (2, 6),
        # Обстановка узла-прогона: порог сработал, и одиночный ход есть уже
        # поэтому. Стоит рядом НАМЕРЕННО — на ней проба на оговорку ХОЛОСТА, и
        # пара строк показывает, чем именно они отличаются.
        (3, 7),
        # Объём приёмки Экрана 18.
        (100, 300),
    ],
)
def test_the_layout_always_leaves_a_run_of_exactly_one_action(runs: int, actions: int) -> None:
    """Раскладка — чистая функция, и её свойства проверяются БЕЗ базы.

    **Узел заведён находкой: проба срывом над оговоркой оказалась ХОЛОСТОЙ.**
    Снятие «последнему ходу дописок не достаётся» на обстановке ``runs=3``
    не покрасило ничего — потому что рубеж там держит ДРУГОЙ механизм: каждый
    третий ход упирается в порог и остаётся одиночным сам по себе. Это случай 1
    каталога `EXECUTOR-BRIEF` («рубеж держит другой механизм»), и лечится он не
    удалением оговорки, а обстановкой, в которой она единственная: ходов меньше
    периода порога.
    """
    from corecrm.cli import _activity_plan

    lengths = _activity_plan(runs, actions)
    assert len(lengths) == runs
    assert sum(lengths) == actions
    assert 1 in lengths, lengths
    assert max(lengths) > 1, lengths


def test_the_layout_refuses_what_it_cannot_lay_out() -> None:
    """Отказ числами, а не «сколько получилось».

    Инструмент, молча положивший меньше запрошенного, дал бы объём приёмки,
    о котором никто не знает, что он не тот.
    """
    from corecrm.cli import _activity_plan

    with pytest.raises(ValueError, match="не разложить"):
        _activity_plan(3, 2)
    with pytest.raises(ValueError, match="не разложить"):
        _activity_plan(3, 100)


def test_the_subcommand_declares_the_acceptance_volume_by_default() -> None:
    """Умолчания — ровно объём § Density Acceptance, п. 2: 100 ходов, 300 действий.

    Разбор аргументов, а не прогон: числа — это ОБЪЯВЛЕНИЕ приёмки, и меняться
    они должны вместе с ней, а не вместе с терпением того, кто запускает.
    """
    from corecrm.cli import build_parser

    args = build_parser().parse_args(["seed", "--agent-activity"])
    assert args.agent_activity is True
    assert args.runs == 100
    assert args.actions == 300


def test_the_tool_says_out_loud_that_it_is_not_part_of_the_delivery() -> None:
    """Подкоманда печатает предупреждение: это инструмент контура.

    Инструмент, наполняющий домен синтетикой, обязан называть себя вслух в том
    же выводе, которым он отчитывается: молчаливый — это тот, чьи строки
    однажды примут за настоящую работу агента.
    """
    from corecrm.cli import ACTIVITY_WARNING

    assert "контур" in ACTIVITY_WARNING.lower()
    assert "поставк" in ACTIVITY_WARNING.lower()
