"""``cli.init_task_stages``: этапы задач контура — командой ``task_stage.init`` (план ``12.2-05``).

Общая точка входа для сида (план ``12.2-09``): ТА ЖЕ команда, которой онбординг кладёт
шестую часть контура, тем же путём, каким её отправил бы администратор, — со строкой
``app.action_log``, образами ``audit.change_log`` и правом. Форма — ``init_pipeline``: актор —
АКТИВНЫЙ администратор контура (``_activity_admin``, ``D-12-41``), поколение — по журналу,
отчёт — dataclass. Глагола CLI у прохода нет и не будет: живым контурам этапы положила
ревизия ``0055``, новым — онбординг.

Три исхода, и все три законны:

1. **этапов нет** — заводятся четыре по умолчанию ОДНОЙ командой;
2. **этапы есть** — не делается ничего: ни команды, ни строки журнала;
3. **полукомплекта не бывает** — состав кладёт одна транзакция команды. Узел гонки
   доказывает и обратное: этапы, положенные ДРУГИМ путём между чтением и командой,
   читаются как «уже», и второго набора поверх первого нет.

Узлы стоят на ТОЧНЫХ числах (одна строка ``task_stage.init``, четыре образа вставки с её
``action_id``): проход, зовущий команду и дописывающий этапы сам, прошёл бы «больше нуля».

**Под какой ролью идут узлы.** Проход исполняется ПРИКЛАДНОЙ ролью — тем путём, каким его
позовёт сид; владелец только СЧИТАЕТ и готовит контур (снимает засеянные фикстурой этапы).
"""

from __future__ import annotations

import ast
import inspect
import re
from collections.abc import AsyncIterator
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus
from corecrm.app.commands.task_stage_init import InitTaskStages
from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES
from corecrm.settings import get_settings
from tests.boundary.test_seed_call_path import _called_names, _strings_of
from tests.integration import test_auth, test_bus
from tests.integration.test_pipeline_init import _sent_commands
from tests.task_stage_support import forget_task_stages, seed_task_stages

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
owner = test_bus.owner

pytestmark = [pytest.mark.db]

#: Имя прохода в ``cli.py``. Переименование обязано краснеть здесь, а не молча выключать узлы.
PASS_NAME: Final = "init_task_stages"

#: Вставка этапа мимо шины — то, чего в проходе быть не может.
FORBIDDEN_INSERT: Final = re.compile(r"insert\s+into\s+app\.task_stage\b", re.IGNORECASE)

EXPECTED: Final = len(DEFAULT_TASK_STAGE_NAMES)


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` прикладной ролью — тем же путём, каким проход позовёт сид."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=1)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@pytest.fixture
def bare(contour: Contour, owner: psycopg.Connection[TupleRow]) -> Contour:
    """Контур БЕЗ этапов — ровно тот, что положил онбординг до плана ``12.2-05``.

    Общая фикстура кладёт контуру этапы (``_lay_contour``, контур продукта после ``0055``
    их имеет всегда); задач у свежего контура нет, и этапы снимаются владельцем. Уборку
    контура делает сама фикстура ``contour`` продуктовым ``WIPE_ORDER``.
    """
    forget_task_stages(owner, contour.tenant_id)
    return contour


def _pass_node() -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(inspect.getsource(cli))
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == PASS_NAME
    ]
    assert len(found) == 1, f"в cli.py ровно один `{PASS_NAME}` ожидался, найдено {len(found)}"
    return found[0]


def _stages(conn: psycopg.Connection[TupleRow], contour: Contour) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id, name, position, is_final from app.task_stage"
        " where tenant_id = %s order by position, id",
        (contour.tenant_id,),
    ).fetchall()


def _journal(
    conn: psycopg.Connection[TupleRow], contour: Contour, outcome: str = "ok"
) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id, actor_kind, actor_id, idempotency_key from app.action_log"
        " where tenant_id = %s and command = 'task_stage.init' and outcome = %s order by id",
        (contour.tenant_id, outcome),
    ).fetchall()


def _all_journal_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    row = conn.execute(
        "select count(*) from app.action_log where tenant_id = %s", (contour.tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def _defaults() -> list[tuple[str, int, bool]]:
    return [
        (name, position, position == EXPECTED)
        for position, name in enumerate(DEFAULT_TASK_STAGE_NAMES, start=1)
    ]


# ---------------------------------------------------------------------------
# 1. Путь
# ---------------------------------------------------------------------------


def test_the_pass_sends_task_stage_init_through_the_bus_as_the_active_admin() -> None:
    """Проход ЗОВЁТ ``InitTaskStages``, шлёт её через ``execute``, актор — от ``_activity_admin``.

    Узел «не вставляет сам» зелен и у прохода, который не делает ничего, — поэтому три
    половины: собрана, отправлена, вставки мимо шины нет. Актор — тот же читатель, что у
    трёх прежних проходов (``D-12-41``): выключенная учётка основателя писать не может.
    """
    node = _pass_node()
    called = _called_names(node)
    assert "InitTaskStages" in called, sorted(called)
    assert "_activity_admin" in called, f"проход берёт актора не через `_activity_admin`: {called}"
    assert "InitTaskStages" in _sent_commands(node), "команда собрана, но через шину не отправлена"
    offenders = [text for text in _strings_of(node) if FORBIDDEN_INSERT.search(text)]
    assert offenders == [], f"проход вставляет этапы сам, мимо шины: {offenders}"


def test_the_forbidden_insert_catches_the_stage_table_and_not_its_neighbours() -> None:
    """Канарейка: выражение ловит вставку этапа задач и не ловит стадии сделок и чтение."""
    assert FORBIDDEN_INSERT.search("insert into app.task_stage (id) values (%s)")
    assert FORBIDDEN_INSERT.search("INSERT  INTO app.task_stage (id)")
    assert not FORBIDDEN_INSERT.search("insert into app.stage (id) values (%s)")
    assert not FORBIDDEN_INSERT.search("select 1 from app.task_stage limit 1")


# ---------------------------------------------------------------------------
# 2. Три исхода
# ---------------------------------------------------------------------------


async def test_a_contour_without_stages_gets_the_four_defaults_by_one_command(
    database: Database, bare: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Этапов нет — четыре по умолчанию, финальный последний, ОДНА строка ``task_stage.init``.

    Актор — администратор контура человеком (форма ``init_pipeline``), а каждый образ вставки
    в ``audit.change_log`` принадлежит ровно этому действию: пустой ``action_id`` был бы
    событием, которого никто не совершал (``D-10-37``).
    """
    before = _all_journal_rows(owner, bare)

    report = await cli.init_task_stages(database, bare.tenant_id)

    assert report == cli.TaskStagesInitReport(created=DEFAULT_TASK_STAGE_NAMES, already=False)
    stages = _stages(owner, bare)
    assert [row[1:] for row in stages] == _defaults(), stages
    journal = _journal(owner, bare)
    assert [row[1:3] for row in journal] == [("human", bare.admin.user_id)], journal
    assert _all_journal_rows(owner, bare) - before == 1
    images = owner.execute(
        "select op, action_id from audit.change_log"
        " where table_name = 'app.task_stage' and row_id = any(%s) order by id",
        ([row[0] for row in stages],),
    ).fetchall()
    assert images == [("I", journal[0][0])] * EXPECTED, (
        f"образы этапов {images} не принадлежат действию {journal[0][0]}"
    )


async def test_a_contour_with_stages_gets_nothing_and_no_journal_row(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Этапы есть — ``already``, ни команды, ни строки журнала, этапы те же до идентификатора."""
    stages = _stages(owner, contour)
    assert len(stages) == EXPECTED, "фикстура контура перестала класть этапы — узел пуст"
    before = _all_journal_rows(owner, contour)

    report = await cli.init_task_stages(database, contour.tenant_id)

    assert report == cli.TaskStagesInitReport(created=(), already=True)
    assert _stages(owner, contour) == stages
    assert _all_journal_rows(owner, contour) == before


async def test_a_second_run_lays_nothing(
    database: Database, bare: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Идемпотентность: второй прогон — «уже», этапов четыре, строка ``task_stage.init`` одна."""
    first = await cli.init_task_stages(database, bare.tenant_id)
    laid = _stages(owner, bare)
    journal = _all_journal_rows(owner, bare)

    second = await cli.init_task_stages(database, bare.tenant_id)

    assert not first.already and second.already and second.created == ()
    assert _stages(owner, bare) == laid
    assert _all_journal_rows(owner, bare) == journal
    assert len(_journal(owner, bare)) == 1


async def test_stages_laid_by_another_path_between_the_read_and_the_command_read_as_already(
    database: Database,
    bare: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Этапы, положенные ДРУГИМ путём после чтения прохода, — «уже», а не второй набор и не отказ.

    Чередование детерминированное: шина, получив ``task_stage.init``, сначала даёт владельцу
    положить контуру этапы (так их положил бы онбординг или сид своим ключом), а потом
    исполняет команду. Команда отвечает ``STAGES_EXIST`` (строка ``failed`` в журнале — след
    отказа, как у любой отвергнутой команды), проход читает его как «уже». Этапов — ровно
    положенные другим путём: полукомплекта и второго набора нет.
    """
    original = CommandBus.execute
    other: list[Any] = []

    async def racing_execute(
        self: CommandBus, command: Any, actor: Any, *, idempotency_key: str | None = None
    ) -> Any:
        if isinstance(command, InitTaskStages) and not other:
            other.append(seed_task_stages(owner, bare.tenant_id))
        return await original(self, command, actor, idempotency_key=idempotency_key)

    monkeypatch.setattr(CommandBus, "execute", racing_execute)

    report = await cli.init_task_stages(database, bare.tenant_id)

    assert other, "шина не получила task_stage.init — гонке нечего было проверять"
    assert report == cli.TaskStagesInitReport(created=(), already=True)
    stages = _stages(owner, bare)
    assert [row[1:] for row in stages] == _defaults(), stages
    assert {row[0] for row in stages} == set(other[0].by_name.values())
    assert _journal(owner, bare) == []
    assert len(_journal(owner, bare, "failed")) == 1


async def test_a_contour_whose_stages_were_wiped_gets_new_stages_and_not_a_spent_key(
    database: Database, bare: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Журнал переживает стирание этапов — ключ прохода обязан это переживать тоже.

    Довод ``_default_pipeline_key`` дословно: сид стирает контур и заводит тот же тенант заново,
    а ``action_log`` бессрочен. Ключ «контур» отвечал бы второму прогону исходом доставки, чьих
    этапов больше нет. Поколение (число успешных ``task_stage.init`` контура) делает второй
    прогон новой доставкой: четыре живых этапа, две строки журнала с РАЗНЫМИ ключами.
    """
    assert not (await cli.init_task_stages(database, bare.tenant_id)).already
    forget_task_stages(owner, bare.tenant_id)

    again = await cli.init_task_stages(database, bare.tenant_id)

    assert again == cli.TaskStagesInitReport(created=DEFAULT_TASK_STAGE_NAMES, already=False)
    assert [row[1:] for row in _stages(owner, bare)] == _defaults()
    keys = [row[3] for row in _journal(owner, bare)]
    assert len(keys) == 2 and len(set(keys)) == 2, keys


async def test_without_an_active_admin_the_pass_refuses_and_lays_nothing(
    database: Database, bare: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Активного администратора нет — отказ строкой ``ACTIVITY_ADMIN_MISSING``, ни этапа, ни строки.

    Журнал назвал бы автором учётку, которая действовать не может (``D-12-41``): шина
    ``is_active`` у человека-актора не перепроверяет, поэтому рубеж — в читателе актора.
    """
    owner.execute("update app.app_user set is_active = false where id = %s", (bare.admin.user_id,))
    before = _all_journal_rows(owner, bare)

    with pytest.raises(cli.ActivityRefused) as refused:
        await cli.init_task_stages(database, bare.tenant_id)

    assert str(refused.value) == cli.ACTIVITY_ADMIN_MISSING.format(tenant=bare.tenant_id)
    assert _stages(owner, bare) == []
    assert _all_journal_rows(owner, bare) == before
