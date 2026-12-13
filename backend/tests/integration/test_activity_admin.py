"""Актор-администратор служебных проходов — только АКТИВНЫЙ (``D-12-41``, критерий 26 § Phase 12.1).

``cli._ACTIVITY_ADMIN_SQL`` выбирает учётку, от имени которой три прохода пишут в журнал
действий: ``init_pipeline`` (``corecrm pipeline init`` и порт ``lay_pipeline`` онбординга),
``seed_agent_activity`` (``corecrm seed --agent-activity``) и ``seed_deals``. До плана ``12.1-23``
запрос брал САМОГО РАННЕГО администратора контура без ``u.is_active`` — тот же класс дефекта,
что ``WR-B06`` у ``tenant configure`` (закрыт ``93b9f02d``): шина не перепроверяет
``is_active`` у человека-актора, и выключенная учётка ушедшего основателя исполняла и
подписывала команду.

Что ловится, по одному симптому на узел:

* **Журнал от выключенного основателя.** Контур с выключенным основателем и активным
  преемником: ``pipeline init`` пишет ``pipeline.create`` и шесть ``stage.create`` от имени
  ПРЕЕМНИКА. Проба срывом — снять ``and u.is_active`` из запроса: узел красен именем основателя.
* **Исполнение вместо отказа.** Единственный администратор выключен: проход отказывает строкой
  ``cli.ACTIVITY_ADMIN_MISSING`` («в контуре нет активного администратора»), код 78, ни одной
  строки журнала.
* **Три вызывающих — три строки.** Запрос читает ОДНА функция (``cli._activity_admin``), и
  три прохода зовут её: строка отказа одна, а не три разных ``RuntimeError``.
"""

from __future__ import annotations

import ast
import inspect
import uuid
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.settings import get_settings
from tests.integration import test_auth, test_bus, test_stage_commands

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
pipelines = test_stage_commands.pipelines

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Три прохода, которые действуют от имени администратора контура (``D-12-41``: «1 запрос,
#: 3 вызывающих»).
CALLERS: Final[tuple[str, ...]] = ("init_pipeline", "seed_agent_activity", "seed_deals")

#: Единственный читатель запроса.
READER: Final = "_activity_admin"

#: Код отказа подкоманды (``EX_CONFIG``), тот же, что у прочих отказов ``pipeline init``.
EX_CONFIG: Final = 78


def _run_init(app_role_url: str, tenant_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    try:
        return cli.main(
            ["--database-url", app_role_url, "pipeline", "init", "--tenant", str(tenant_id)]
        )
    finally:
        get_settings.cache_clear()


def _add_admin(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Преемник-администратор — позже основателя (``created_at``), владельцем, как онбординг."""
    role = conn.execute(
        "select id from app.role where tenant_id = %s and code = 'admin'", (contour.tenant_id,)
    ).fetchone()
    assert role is not None
    successor = uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, role_id, created_at)"
        " values (%s, %s, %s, %s, %s, now() + interval '1 minute')",
        (
            successor,
            contour.tenant_id,
            f"successor-{contour.tenant_id.hex[:8]}@example.test",
            "Преемник основателя",
            role[0],
        ),
    )
    return successor


def _deactivate(conn: psycopg.Connection[TupleRow], user_id: uuid.UUID) -> None:
    conn.execute("update app.app_user set is_active = false where id = %s", (user_id,))


def _actors(conn: psycopg.Connection[TupleRow], contour: Contour) -> dict[str, set[str]]:
    rows = conn.execute(
        "select command, actor_id from app.action_log"
        " where tenant_id = %s and command in ('pipeline.create', 'stage.create')",
        (contour.tenant_id,),
    ).fetchall()
    found: dict[str, set[str]] = {}
    for command, actor in rows:
        found.setdefault(str(command), set()).add(str(actor))
    return found


def test_pipeline_init_acts_as_the_active_successor_not_the_deactivated_founder(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    founder = pipelines.admin.user_id
    successor = _add_admin(owner, pipelines)
    _deactivate(owner, founder)

    assert _run_init(app_role_url, pipelines.tenant_id, monkeypatch) == 0

    actors = _actors(owner, pipelines)
    assert actors == {
        "pipeline.create": {str(successor)},
        "stage.create": {str(successor)},
    }, f"журнал прохода подписан не преемником {successor} (основатель — {founder}): {actors}"


def test_without_an_active_admin_the_pass_refuses_with_the_line_and_writes_nothing(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _deactivate(owner, pipelines.admin.user_id)
    before = test_stage_commands.action_rows(owner, pipelines)

    code = _run_init(app_role_url, pipelines.tenant_id, monkeypatch)

    err = capsys.readouterr().err
    assert code == EX_CONFIG, (code, err)
    assert "в контуре нет активного администратора" in err, err
    assert test_stage_commands.action_rows(owner, pipelines) == before
    assert owner.execute(
        "select count(*) from app.pipeline where tenant_id = %s", (pipelines.tenant_id,)
    ).fetchone() == (0,)


def test_the_three_callers_read_the_actor_through_one_function_with_one_refusal() -> None:
    """Запрос читает одна функция; три прохода зовут её; запрос требует ``is_active``."""
    tree = ast.parse(inspect.getsource(cli))
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    assert READER in functions, f"в cli.py нет читателя актора `{READER}`"

    readers_of_sql = sorted(
        name
        for name, node in functions.items()
        if any(
            isinstance(item, ast.Name) and item.id == "_ACTIVITY_ADMIN_SQL"
            for item in ast.walk(node)
        )
    )
    assert readers_of_sql == [READER], f"_ACTIVITY_ADMIN_SQL читают: {readers_of_sql}"

    for caller in CALLERS:
        called = {
            item.func.id
            for item in ast.walk(functions[caller])
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
        }
        assert READER in called, f"`{caller}` берёт актора не через `{READER}`"

    assert "u.is_active" in cli._ACTIVITY_ADMIN_SQL
    assert cli.ACTIVITY_ADMIN_MISSING.startswith("в контуре нет активного администратора")
