"""Права агента по тенанту — в СВЕЖЕМ процессе, не тронувшем шину (план ``12-14``, P6).

Ревизия 2 плана, блокер «читатель в процессе агента»: ``_agent_serve`` строит
``deps_for`` и гонит сверку раньше первого хода, а шина грузит слой только в
``handler_for``. Узлы ``test_layer_enablement.py`` наполняют реестр слоя СНИМКОМ в
процессе pytest, где ``load_all()`` уже звали, — и потому не доказывают, что права
инструментов установленного слоя доезжают до процесса, устроенного как процесс агента.
Здесь — доказывают.

**Прибор** — тот же, что у ``test_identity_canonicalize_process.py`` (``12-13``):
образец кладётся во временный каталог как настоящий дистрибутив ``sample-layer 0.1`` с
``.dist-info``; ребёнок — интерпретатор проекта с ``PYTHONPATH=<каталог>``, без
``VIRTUAL_ENV``, чужого ``PYTHONPATH`` и всех ``CORECRM_*``, кроме DSN ПРИКЛАДНОЙ роли
testcontainers; ``PYTHONIOENCODING`` присваивается (``D-12-01``). Транзакция — та,
которую шина открывает агенту (``unit_of_work(actor, visibility_scope="tenant")``),
без импорта шины. До первого чтения ребёнок не импортирует ``corecrm.app.bus`` и не
зовёт ``load_all()`` — оба факта он печатает сам.

* P6 — образец установлен, контуру A включён ``sample.check_limit`` (строку конфигурации
  пишет родитель): ``agent_capabilities_for`` у A содержит ``sample:check``,
  ``enabled_layer_tools`` — ``sample.check_limit``; у соседа B — ни того, ни другого;
  код 0; строки ``layer.tool_missing`` нет.
* Контроль — тот же ребёнок без образца: у A права — только роли агента, инструментов нет,
  и одна строка ``layer.tool_missing`` на чтение называет пропавшее имя (включено, но не
  установлено).

**Только testcontainers** (``TEST_DATABASE_URL`` не задан).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import Role
from tests.integration import test_auth, test_bus
from tests.unit.test_consumer_layer_start import clean_env, run_clean
from tests.unit.test_layer_loader import Layer, install, sample_files

Contour = test_auth.Contour
contour = test_auth.contour
neighbour = test_auth.neighbour
domain = test_bus.domain
owner = test_bus.owner
app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.slow, pytest.mark.db]

SAMPLE_TOOL: Final = "sample.check_limit"
SAMPLE_RIGHT: Final = "sample:check"
MISSING_EVENT: Final = "layer.tool_missing"

#: Сценарий ребёнка — процесс агента без шины. Входы — окружением.
CHILD: Final = r"""
import asyncio
import json
import os
import sys
import uuid

import corecrm.app.commands as commands

state = {"outer": 0, "depth": 0}
real_load_all = commands.load_all


def counted_load_all():
    if state["depth"] == 0:
        state["outer"] += 1
    state["depth"] += 1
    try:
        return real_load_all()
    finally:
        state["depth"] -= 1


commands.load_all = counted_load_all

from corecrm.adapters.db.uow import Database
from corecrm.app.commands.base import COMMAND_REGISTRY
from corecrm.app.tenant_layer import agent_capabilities_for, enabled_layer_tools
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

CONTOURS = json.loads(os.environ["P6_CONTOURS"])


async def main():
    before = {
        "bus_imported": "corecrm.app.bus" in sys.modules,
        "load_all_calls": state["outer"],
        "commands_registered": len(COMMAND_REGISTRY),
    }
    db = Database()
    await db.open()
    seen = {}
    try:
        for label, (tenant, agent) in sorted(CONTOURS.items()):
            actor = Actor(
                kind="agent",
                id=UserId(uuid.UUID(agent)),
                tenant=TenantId(uuid.UUID(tenant)),
                capabilities=frozenset(),
            )
            async with db.unit_of_work(actor, visibility_scope="tenant") as uow:
                rights = sorted(await agent_capabilities_for(uow))
                tools = list(await enabled_layer_tools(uow))
            seen[label] = {"rights": rights, "tools": tools}
    finally:
        await db.close()
    print(json.dumps({"before": before, "after_load_all_calls": state["outer"], "seen": seen}))


if sys.platform == "win32":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
else:
    asyncio.run(main())
"""


@pytest.fixture
def laid(
    owner: psycopg.Connection[TupleRow], domain: Contour, neighbour: Contour
) -> dict[str, list[str]]:
    """Два контура с учётками агента; контуру A включён инструмент образца — владельцем."""
    contours: dict[str, list[str]] = {}
    for label, place in (("a", domain), ("b", neighbour)):
        agent_id = test_bus.seed_agent_user(owner, place)
        contours[label] = [str(place.tenant_id), str(agent_id)]
    owner.execute(
        "insert into app.tenant_config (tenant_id, layer_tools) values (%s, %s::text[])",
        (domain.tenant_id, [SAMPLE_TOOL]),
    )
    return contours


def _child(root: Path, contours: dict[str, list[str]], app_role_url: str, *, sample: bool) -> Any:
    if sample:
        install(root, Layer(files=sample_files()))
    env = clean_env(
        str(root) if sample else "",
        CORECRM_DATABASE_URL=app_role_url,
        P6_CONTOURS=json.dumps(contours),
    )
    return run_clean(root, CHILD, env)


def _report(result: Any) -> dict[str, Any]:
    """Последняя строка stdout ребёнка — его отчёт JSON; оба потока — в перехват узла."""
    print(f"child returncode: {result.returncode}")
    print("child stdout:", result.stdout, sep="\n")
    print("child stderr:", result.stderr, sep="\n")
    assert result.returncode == 0, (
        f"ребёнок упал: код {result.returncode}\nstderr:\n{result.stderr[-3000:]}"
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert lines, f"ребёнок не напечатал отчёта:\n{result.stdout[-2000:]}"
    report: dict[str, Any] = json.loads(lines[-1])
    return report


def _missing(stderr: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        if MISSING_EVENT in line:
            try:
                found.append(json.loads(line))
            except json.JSONDecodeError:
                found.append({"event": MISSING_EVENT, "raw": line})
    return found


def _skeleton() -> list[str]:
    return sorted(str(item) for item in capabilities_of(Role.AGENT))


def test_p6_a_fresh_agent_process_reads_the_layer_rights_of_the_enabled_contour_only(
    tmp_path: Path, laid: dict[str, list[str]], app_role_url: str
) -> None:
    """P6. Образец установлен дистрибутивом: у A — право и инструмент, у B — нет; без шины."""
    result = _child(tmp_path, laid, app_role_url, sample=True)
    report = _report(result)

    assert report["before"] == {
        "bus_imported": False,
        "load_all_calls": 0,
        "commands_registered": 0,
    }, f"процесс тронул шину или реестр до чтения: {report['before']}"
    # Слой загрузили САМИ читатели. Внешних вызовов `load_all()` у них несколько
    # (`layer_registry`, `model_facing_commands`, реестр команд права) — после первого каждый
    # отдаёт готовый реестр; утверждается «до чтения ни одного, после — был».
    assert report["after_load_all_calls"] >= 1, report
    assert report["seen"] == {
        "a": {"rights": sorted([*_skeleton(), SAMPLE_RIGHT]), "tools": [SAMPLE_TOOL]},
        "b": {"rights": _skeleton(), "tools": []},
    }, f"права слоя не доехали до процесса агента: {report['seen']}"
    assert _missing(result.stderr) == [], result.stderr[-3000:]


def test_p6_control_without_the_sample_the_same_process_has_no_layer_right_and_says_so(
    tmp_path: Path, laid: dict[str, list[str]], app_role_url: str
) -> None:
    """P6, контроль. Без образца: у A только права роли, инструментов нет, строка «нет» есть.

    Контур по-прежнему включает ``sample.check_limit``, а установка его не несёт: читатель
    пропускает имя и называет его строкой ``layer.tool_missing`` на каждое чтение (права и
    блок читаются по разу — в ребёнке два чтения на контур A).
    """
    result = _child(tmp_path, laid, app_role_url, sample=False)
    report = _report(result)

    assert report["seen"] == {
        "a": {"rights": _skeleton(), "tools": []},
        "b": {"rights": _skeleton(), "tools": []},
    }, report["seen"]
    missing = _missing(result.stderr)
    assert len(missing) == 2, f"строк {MISSING_EVENT}: {len(missing)}\n{result.stderr[-3000:]}"
    assert all(line.get("tenant_id") == laid["a"][0] for line in missing), missing
    assert all(line.get("missing") == [SAMPLE_TOOL] for line in missing), missing
