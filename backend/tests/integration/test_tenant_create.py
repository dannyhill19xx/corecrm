"""``corecrm tenant create``: изолированный работающий контур ОДНОЙ операцией (план ``11-08``).

Образец — ``test_pipeline_init.py``, и копируются не утверждения, а ПРИБОРЫ: они
берутся ``import``'ом из ``tests/boundary/test_seed_call_path.py`` и
``test_pipeline_init.py``, а не копией. Предметов четыре, и ни один не выводится из
другого:

1. **Состав.** После прохода тенант владеет РОВНО объявленным составом
   (``onboarding.CONTOUR_PARTS``) — сверяется ЗАПРОСАМИ по таблицам, а не полями
   отчёта: отчёт — это то, что проход СКАЗАЛ, а узел обязан спрашивать у базы.
   Второй копии состава в этом файле нет (довод ``10-11``: второй список и есть
   второй дом). Таблиц мало: с плана ``11-22`` две части лежат в
   ``app.app_user``, поэтому у каждой части есть ещё и свой ФАКТ
   (:data:`PART_FACTS`, части-учётки — по коду роли), сверяемый с составом в обе
   стороны.
2. **Путь.** Проход зовёт команды по имени и отправляет КАЖДУЮ через шину; вставки
   в семь таблиц состава нет ни в теле, ни в константах; воронку кладёт ТА ЖЕ
   точка входа, что у ``pipeline init``. Узел «не вставляет сам» зелен и у прохода,
   который не делает ничего, — поэтому обязательна вторая половина.
3. **Числа.** Первый прогон кладёт точное число строк в семи местах, второй — ноль;
   прерванный прогон ДОСТРАИВАЕТСЯ, и имена достроенного возвращаются. «Больше
   нуля» здесь бессмысленно: проход, зовущий команду один раз и дописывающий
   строки сам, прошёл бы такую проверку (докстрока ``test_pipeline_init.py``).
4. **Имя и роль.** Имя в 33 знака отвергается ДО первой команды, 32 — принимается;
   прогон ролью, обходящей RLS, отвергается объявленным текстом.

**Под какой ролью идут узлы.** Проход исполняется ПРИКЛАДНОЙ ролью — тем путём,
каким его позовёт обёртка поставки (контейнер ``api``). Владелец кластера —
суперпользователь с ``rolbypassrls = t`` (``D-10-36``): им узлы только СЧИТАЮТ по
всему кластеру и убирают контуры (``loader.wipe_tenant``), а не действуют.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.security.passwords import PASSWORDS, verify_password
from corecrm.app.commands.tenant_create import NAME_TOO_LONG, default_role_spec
from corecrm.app.deals.stages import DEFAULT_PIPELINE_NAME, DEFAULT_STAGE_NAMES
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.policy import DEFAULT_POLICY_REVISION
from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES
from corecrm.app.tenants import onboarding
from corecrm.app.tenants.onboarding import (
    CONTOUR_PARTS,
    OUTSIDE_THE_CONTOUR,
    RUN_AS_BYPASS,
    ContourPart,
    TenantCreateReport,
    contour_id_for,
    create_tenant,
)
from corecrm.seed import loader
from corecrm.settings import get_settings
from tests.boundary.test_delivery_contract import COMPOSE, service_block, without_comments
from tests.boundary.test_seed_call_path import _called_names, _product_callers, _strings_of
from tests.boundary.test_vocabulary import PATTERN as BANNED_VOCABULARY
from tests.integration import test_auth
from tests.integration.test_pipeline_init import _sent_commands
from tests.task_stage_support import seed_task_stages

app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.db]

#: Имя прохода. Переименование обязано краснеть здесь, а не молча выключать гейт.
PASS_NAME: Final = "create_tenant"

#: Подкоманда — единственный вызывающий прохода в продукте.
SUBCOMMAND: Final = "_cmd_tenant_create"

#: Команды, которые проход собирает и отправляет сам. Воронка и стадии — через
#: ``init_pipeline`` (узел пути проверяет и этот переход). Этапы задач (план ``12.2-05``) —
#: САМ, одной командой ``task_stage.init``: порт, как у воронки, нужен только проходу из
#: двух команд (факт 12 ``12.2-PATTERNS.md`` § 0).
PASS_COMMANDS: Final[tuple[str, ...]] = (
    "CreateTenant",
    "CreateUser",
    "SetAgentPolicy",
    "InitTaskStages",
    "CreateAgentAccount",
)
PIPELINE_COMMANDS: Final[tuple[str, ...]] = ("CreatePipeline", "CreateStage")

#: Вставка в семь таблиц состава мимо шины — то, чего в проходе быть не может. Седьмая —
#: ``app.task_stage`` (план ``12.2-05``): этапы задач кладёт ``task_stage.init`` шиной.
FORBIDDEN_INSERT: Final = re.compile(
    r"insert\s+into\s+app\.(?:tenant|app_user|role|role_capability|pipeline|stage|task_stage)\b",
    re.IGNORECASE,
)

#: Таблицы СЛЕДА шины, а не состава: строка журнала, образ аудита и событие
#: transactional outbox ложатся у каждой команды по построению, и составом контура
#: они не являются. ``app.outbox`` найден первым прогоном этого узла (10 строк —
#: по одной на команду), а не вписан заранее: узел краснеет на таблице, о которой
#: молчат и состав, и этот список.
TRACE_TABLES: Final[frozenset[str]] = frozenset(
    {"app.action_log", "app.outbox", "audit.change_log"}
)

EXPECTED_ROLES: Final = len(DEFAULT_ROLES)
EXPECTED_RIGHTS: Final = sum(len(item.capabilities) for item in DEFAULT_ROLES.values())
EXPECTED_STAGES: Final = len(DEFAULT_STAGE_NAMES)
EXPECTED_TASK_STAGES: Final = len(DEFAULT_TASK_STAGE_NAMES)

#: Пароль узлов — латиницей: поиск подстроки в журнале не должен слепнуть на
#: ``\\uXXXX`` (урок ``11-07``).
PASSWORD: Final = "Pass-phrase-of-11-08-3b9d27c4"

WRAPPER: Final = Path(__file__).resolve().parents[3] / "bin" / "corecrm"


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ по всему кластеру, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` прикладной ролью — тем же путём, каким ходит подкоманда."""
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
def laid(migrated_db: str) -> Iterator[list[uuid.UUID]]:
    """Контуры, рождённые узлом. Снимаются ПРОДУКТОВОЙ уборкой ``loader.wipe_tenant``.

    Журналы (``app.action_log``, ``audit.change_log``) не снимаются и не могут:
    они бессрочны (D-15). Узлы опираются на свои идентификаторы, а не на «пусто
    до прогона». Именно поэтому снятый контур тем же слагом заново не заводится —
    его журнал увидело бы второе воплощение (CR-02, узел снятого контура ниже).
    """
    created: list[uuid.UUID] = []
    yield created
    for contour_id in created:
        loader.wipe_tenant(migrated_db, tenant_id=contour_id)


def _slug() -> str:
    return f"o-{uuid.uuid4().hex[:12]}"


async def _pass(database: Database, slug: str, **overrides: Any) -> TenantCreateReport:
    """Проход напрямую — с теми же портами, что подаёт подкоманда."""
    fields: dict[str, Any] = {
        "passwords": PASSWORDS,
        "lay_pipeline": cli.init_pipeline,
        "slug": slug,
        "display_name": "Контур проверки",
        "admin_email": f"first-{slug}@example.test",
        "admin_display_name": "Первый администратор",
        "admin_password": PASSWORD,
    }
    fields.update(overrides)
    return await create_tenant(database, **fields)


def _run_cli(url: str, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setenv("CORECRM_DATABASE_URL", url)
    get_settings.cache_clear()
    try:
        return cli.main(["--database-url", url, "tenant", "create", *argv])
    finally:
        get_settings.cache_clear()


def _cli_args(slug: str, *, name: str = "Контур проверки", password: bool = True) -> list[str]:
    argv = [
        "--slug",
        slug,
        "--name",
        name,
        "--admin-email",
        f"first-{slug}@example.test",
        "--admin-name",
        "Первый администратор",
    ]
    return [*argv, "--admin-password", PASSWORD] if password else argv


def _count(conn: psycopg.Connection[TupleRow], query: sql.Composable, *args: object) -> int:
    row = conn.execute(query, args).fetchone()
    assert row is not None
    return int(row[0])


def _rows_of(conn: psycopg.Connection[TupleRow], table: str, contour_id: uuid.UUID) -> int:
    """Строк таблицы, принадлежащих контуру. Строка реестра — по ``id``, остальные — по тенанту."""
    schema, name = table.split(".")
    column = "id" if table == "app.tenant" else "tenant_id"
    query = sql.SQL("select count(*) from {} where {} = %s").format(
        sql.Identifier(schema, name), sql.Identifier(column)
    )
    return _count(conn, query, contour_id)


def _numbers(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> dict[str, int]:
    """Величины контура — ТОЧНЫМИ числами, снятыми с базы владельцем, по ЕГО адресам.

    Счёта по всему кластеру здесь нет (WR-71 ревью фазы 11): число строк
    ``app.tenant`` кластера сдвигает любой соседний писатель — второй процесс
    pytest (``conftest.py`` называет его обычным случаем) или живой контур
    разработки, — и узел краснел бы при исправном проходе. Что проход не положил
    второго контура, держит величина «реестр: слаг контура» — строк с его
    машинным именем ровно одна, и это строка его идентификатора.
    """
    tables = (
        "app.tenant",
        "app.role",
        "app.role_capability",
        "app.app_user",
        "app.agent_policy",
        "app.pipeline",
        "app.stage",
        "app.task_stage",
        "app.action_log",
    )
    numbers = {table: _rows_of(conn, table, contour_id) for table in tables}
    numbers["реестр: слаг контура"] = _count(
        conn,
        sql.SQL(
            "select count(*) from app.tenant"
            " where slug = (select slug from app.tenant where id = %s)"
        ),
        contour_id,
    )
    return numbers


def _sent_by_a_full_run() -> int:
    """Сколько команд отправляет полный прогон: свои (``PASS_COMMANDS``), воронка и стадии."""
    return len(PASS_COMMANDS) + 1 + EXPECTED_STAGES


def _full() -> dict[str, int]:
    return {
        "app.tenant": 1,
        "app.role": EXPECTED_ROLES,
        "app.role_capability": EXPECTED_RIGHTS,
        # Две части в одной таблице: первый администратор и служебная учётка агента.
        "app.app_user": 2,
        "app.agent_policy": 1,
        "app.pipeline": 1,
        "app.stage": EXPECTED_STAGES,
        "app.task_stage": EXPECTED_TASK_STAGES,
        "app.action_log": _sent_by_a_full_run(),
        "реестр: слаг контура": 1,
    }


def _registry_rows_of(conn: psycopg.Connection[TupleRow], slug: str) -> int:
    """Строк реестра, которые мог положить проход со слагом ``slug``: по слагу ИЛИ по id.

    Адреса узла, а не счёт кластера (WR-71): отказ «ничего не положил» обязан
    видеть строку своего прохода и не видеть строк соседнего писателя.
    """
    return _count(
        conn,
        sql.SQL("select count(*) from app.tenant where slug = %s or id = %s"),
        slug,
        contour_id_for(slug),
    )


def _owned_tables(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> set[str]:
    """Каждая таблица кластера, в которой у контура есть хоть одна строка — по каталогу."""
    candidates = [
        f"{row[0]}.{row[1]}"
        for row in conn.execute(
            "select c.table_schema, c.table_name from information_schema.columns c"
            " join information_schema.tables t"
            "   on t.table_schema = c.table_schema and t.table_name = c.table_name"
            " where c.column_name = 'tenant_id' and t.table_type = 'BASE TABLE'"
            "   and c.table_schema not in ('pg_catalog', 'information_schema')"
        ).fetchall()
    ]
    owned = {table for table in candidates if _rows_of(conn, table, contour_id) > 0}
    if _rows_of(conn, "app.tenant", contour_id) > 0:
        owned.add("app.tenant")
    return owned


def _source_node(module: Any, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(inspect.getsource(module))
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
    ]
    assert len(found) == 1, f"ровно одна функция `{name}` ожидалась, найдено {len(found)}"
    return found[0]


# ---------------------------------------------------------------------------
# 1. Состав
# ---------------------------------------------------------------------------


async def test_after_the_pass_the_contour_owns_exactly_the_declared_parts(
    database: Database, owner: psycopg.Connection[TupleRow], laid: list[uuid.UUID]
) -> None:
    """Состав после прохода РАВЕН ``CONTOUR_PARTS`` — каждая часть есть, лишних нет.

    Спрашивается каталог и таблицы: какие таблицы кластера несут строки контура.
    Каждая объявленная часть обязана найтись (иначе контур неполон), и ни одной
    необъявленной таблицы сверх следа шины быть не должно (иначе проход кладёт
    то, о чём состав молчит).
    """
    slug = _slug()
    laid.append(contour_id_for(slug))

    await _pass(database, slug)

    owned = _owned_tables(owner, contour_id_for(slug))
    missing = {
        part.name: [table for table in part.tables if table not in owned]
        for part in CONTOUR_PARTS
        if any(table not in owned for table in part.tables)
    }
    assert missing == {}, f"после прохода у контура нет объявленных частей: {missing}"
    declared = {table for part in CONTOUR_PARTS for table in part.tables}
    assert owned - declared == set(TRACE_TABLES), (
        f"контур владеет таблицами сверх объявленного состава и следа шины: "
        f"{sorted(owned - declared - TRACE_TABLES)}; след: {sorted(owned & TRACE_TABLES)}"
    )


#: Учётки контура с ролью данного КОДА — факт частей-учёток. По коду роли, а не
#: по числу строк ``app.app_user``: две части лежат в одной таблице, и счёт строк
#: таблицы не отличил бы администратора без учётки агента от учётки агента без
#: администратора.
_HOLDERS_SQL: Final = sql.SQL(
    "select count(*) from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = %s"
)

#: ФАКТ каждой части — запросом владельца к базе: часть есть, если запрос
#: отвечает не нулём. Это не второй список состава, а его проверка: часть без
#: факта здесь краснит узел ниже, факт без части — тоже.
PART_FACTS: Final[dict[str, tuple[sql.Composable, tuple[object, ...]]]] = {
    "contour": (sql.SQL("select count(*) from app.tenant where id = %s"), ()),
    "roles": (sql.SQL("select count(*) from app.role where tenant_id = %s"), ()),
    "admin": (_HOLDERS_SQL, ("admin",)),
    "agent_policy": (sql.SQL("select count(*) from app.agent_policy where tenant_id = %s"), ()),
    "pipeline": (
        sql.SQL(
            "select count(*) from app.stage s join app.pipeline p on p.id = s.pipeline_id"
            " where p.tenant_id = %s and p.archived_at is null"
        ),
        (),
    ),
    # Живые этапы доски задач (план ``12.2-05``): факт тот же, что у прохода — число живых.
    "task_stages": (
        sql.SQL("select count(*) from app.task_stage where tenant_id = %s and archived_at is null"),
        (),
    ),
    "agent_account": (_HOLDERS_SQL, ("agent",)),
}


def _part_is_there(conn: psycopg.Connection[TupleRow], name: str, contour_id: uuid.UUID) -> bool:
    query, extra = PART_FACTS[name]
    return _count(conn, query, contour_id, *extra) > 0


async def test_after_the_pass_every_declared_part_is_there_by_its_own_fact(
    database: Database, owner: psycopg.Connection[TupleRow], laid: list[uuid.UUID]
) -> None:
    """После прохода КАЖДАЯ часть ``CONTOUR_PARTS`` есть в базе по своему факту.

    Узел состава выше сверяет ТАБЛИЦЫ и необъявленную часть, лежащую в таблице
    другой части, не замечает: у учётки агента таблица та же, что у
    администратора (``app.app_user``). Этот узел ловит необъявленную ЧАСТЬ, тот —
    необъявленную ТАБЛИЦУ; предметы разные, и ни один не заменяет другой (проба
    (а) плана ``11-22``: команда снята из прохода — этот узел красен, тот зелен).
    Спрашивается база владельцем, а не отчёт прохода.
    """
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    await _pass(database, slug)

    names = [part.name for part in CONTOUR_PARTS]
    unknown = sorted(set(names) - set(PART_FACTS))
    assert unknown == [], f"у части нет факта в узле — впишите запрос: {unknown}"
    stale = sorted(set(PART_FACTS) - set(names))
    assert stale == [], f"факт есть, а части в составе нет: {stale}"
    absent = [name for name in names if not _part_is_there(owner, name, contour_id)]
    assert absent == [], f"после прохода в базе нет объявленных частей по их факту: {absent}"


async def test_the_declared_parts_carry_the_declared_rows(
    database: Database, owner: psycopg.Connection[TupleRow], laid: list[uuid.UUID]
) -> None:
    """Содержимое частей — объявленное: ревизия 1, админ и агент по ролям, стадии и этапы."""
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    report = await _pass(database, slug)

    revision = owner.execute(
        "select revision, paused, default_mode from app.agent_policy where tenant_id = %s",
        (contour_id,),
    ).fetchall()
    assert [row[0] for row in revision] == [DEFAULT_POLICY_REVISION], revision
    role = owner.execute(
        "select r.code, u.email from app.app_user u join app.role r"
        " on r.tenant_id = u.tenant_id and r.id = u.role_id where u.tenant_id = %s"
        " order by r.code",
        (contour_id,),
    ).fetchall()
    assert role == [("admin", f"first-{slug}@example.test"), ("agent", f"agent@{slug}.invalid")], (
        role
    )
    # Учётку агента находит процесс агента СВОИМ поиском — ту, что назвал отчёт.
    assert await cli._agent_actor_required(database, contour_id) == report.agent_id
    stages = owner.execute(
        "select s.name from app.stage s join app.pipeline p on p.id = s.pipeline_id"
        " where s.tenant_id = %s order by s.position",
        (contour_id,),
    ).fetchall()
    assert [row[0] for row in stages] == list(DEFAULT_STAGE_NAMES)
    # Этапы задач: имена по списку сервера, позиции 1..N, финальный — ровно последний (B2).
    task_stages = owner.execute(
        "select name, position, is_final from app.task_stage"
        " where tenant_id = %s and archived_at is null order by position",
        (contour_id,),
    ).fetchall()
    last = len(DEFAULT_TASK_STAGE_NAMES)
    assert task_stages == [
        (name, position, position == last)
        for position, name in enumerate(DEFAULT_TASK_STAGE_NAMES, start=1)
    ], task_stages
    assert report.task_stages == last, report


def test_the_task_stages_part_stands_after_the_pipeline_and_before_the_agent_account() -> None:
    """Этапы задач — часть сразу ПОСЛЕ воронки и ДО учётки агента (план ``12.2-05``).

    Учётка агента — последней (``D-11-14``): контур без неё — объявленное состояние «агент не
    начинает ход», и прерванный на ней прогон обязан оставить всё остальное. Этапы ложатся
    рядом с воронкой — обе части — доски контура.
    """
    names = [part.name for part in CONTOUR_PARTS]
    assert names.count("task_stages") == 1, names
    assert names.index("task_stages") == names.index("pipeline") + 1, names
    assert names.index("task_stages") < names.index("agent_account"), names
    assert names[-1] == "agent_account", names
    part = next(part for part in CONTOUR_PARTS if part.name == "task_stages")
    assert part.tables == ("app.task_stage",), part


def test_the_parts_cover_every_contour_table_the_seed_lays() -> None:
    """Каждая таблица конфигурации, которой сид рождает тенанта, — в составе или ВНЕ его с доводом.

    Состав снимается у загрузчика сида (``loader._INSERTS``), и берётся у него
    ТОЛЬКО состав. Узел красный в обе стороны: новая таблица у сида без решения
    здесь — красная; запись «вне состава», которой у сида больше нет, — тоже.
    """
    seeded = {table for table in loader._INSERTS if table.startswith("app.")}
    declared = {table for part in CONTOUR_PARTS for table in part.tables}
    undecided = sorted(seeded - declared - set(OUTSIDE_THE_CONTOUR))
    assert undecided == [], (
        f"сид кладёт тенанту {undecided}, а онбординг о них молчит: впишите в "
        f"CONTOUR_PARTS или в OUTSIDE_THE_CONTOUR с доводом"
    )
    stale = sorted(set(OUTSIDE_THE_CONTOUR) - seeded)
    assert stale == [], f"«вне состава» объявлено то, чего сид не кладёт: {stale}"
    assert not declared & set(OUTSIDE_THE_CONTOUR), declared & set(OUTSIDE_THE_CONTOUR)
    assert all(text.strip() for text in OUTSIDE_THE_CONTOUR.values())
    assert all(part.why.strip() for part in CONTOUR_PARTS)


# ---------------------------------------------------------------------------
# 2. Путь
# ---------------------------------------------------------------------------


def test_the_pass_calls_its_commands_by_name_and_sends_each_through_the_bus() -> None:
    """Проход ЗОВЁТ три команды и отправляет КАЖДУЮ через ``execute`` (пара на каждую)."""
    node = _source_node(onboarding, PASS_NAME)
    called = _called_names(node)
    missing = [name for name in PASS_COMMANDS if name not in called]
    assert not missing, f"проход не зовёт {missing}: {sorted(called)}"
    assert "execute" in called, "команды собраны, но через шину не отправлена ни одна"
    unsent = sorted(set(PASS_COMMANDS) - _sent_commands(node))
    assert not unsent, f"команда собрана, но через шину не отправлена: {unsent}"


def test_the_pipeline_is_laid_by_the_entry_point_of_pipeline_init() -> None:
    """Воронку кладёт ``init_pipeline`` — ТА ЖЕ точка входа, а не вторая.

    Два перехода, и оба под узлом: подкоманда подаёт проходу именно
    ``init_pipeline`` аргументом ``lay_pipeline``, проход его зовёт, а он сам зовёт
    ``CreatePipeline`` и ``CreateStage``.
    """
    subcommand = _source_node(cli, SUBCOMMAND)
    given = [
        keyword.value.id
        for item in ast.walk(subcommand)
        if isinstance(item, ast.Call)
        and isinstance(item.func, ast.Name)
        and item.func.id == PASS_NAME
        for keyword in item.keywords
        if keyword.arg == "lay_pipeline" and isinstance(keyword.value, ast.Name)
    ]
    assert given == ["init_pipeline"], f"подкоманда подаёт проходу воронку {given}"
    assert "lay_pipeline" in _called_names(_source_node(onboarding, PASS_NAME))
    called = _called_names(_source_node(cli, "init_pipeline"))
    assert set(PIPELINE_COMMANDS) <= called, sorted(called)


def test_the_pass_inserts_into_none_of_the_seven_tables_itself() -> None:
    """Ни в модуле прохода целиком, ни в подкоманде и её константах вставки в состав нет."""
    module_texts = _strings_of(ast.parse(inspect.getsource(onboarding)))
    tree = ast.parse(inspect.getsource(cli))
    subcommand = _source_node(cli, SUBCOMMAND)
    used = {item.id for item in ast.walk(subcommand) if isinstance(item, ast.Name)}
    assigned = {
        target.id: item
        for item in tree.body
        if isinstance(item, ast.AnnAssign | ast.Assign)
        for target in ([item.target] if isinstance(item, ast.AnnAssign) else item.targets)
        if isinstance(target, ast.Name)
    }
    texts = (
        module_texts
        + _strings_of(subcommand)
        + [text for name in used if name in assigned for text in _strings_of(assigned[name])]
    )
    assert len(module_texts) > 20, "сканер почти ничего не нашёл в модуле прохода"
    offenders = [text for text in texts if FORBIDDEN_INSERT.search(text)]
    assert offenders == [], f"проход вставляет в состав сам, мимо шины: {offenders}"


def test_the_forbidden_insert_covers_all_seven_tables() -> None:
    """Канарейка: выражение ловит СЕМЬ таблиц и не ловит соседние имена и чтения."""
    for table in (
        "tenant",
        "app_user",
        "role",
        "role_capability",
        "pipeline",
        "stage",
        "task_stage",
    ):
        assert FORBIDDEN_INSERT.search(f"insert into app.{table} (id) values (%s)"), table
    assert FORBIDDEN_INSERT.search("INSERT  INTO app.app_user (id)")
    assert not FORBIDDEN_INSERT.search("insert into app.tenant_view (id)")
    assert not FORBIDDEN_INSERT.search("insert into app.agent_policy (id)")
    assert not FORBIDDEN_INSERT.search("select id from app.app_user")
    assert not FORBIDDEN_INSERT.search("select count(*) from app.task_stage")


def test_the_pass_has_a_product_caller() -> None:
    """У прохода есть вызывающий в продукте — подкоманда, а не только узлы."""
    callers = _product_callers(PASS_NAME)
    assert callers, f"у `{PASS_NAME}` нет ни одного вызывающего в продукте"
    assert any(path.endswith("cli.py") for path in callers), callers


def test_the_subcommand_parser_points_at_its_handler() -> None:
    """``tenant create`` — вложенный глагол, и он указывает на свой обработчик."""
    parsed = cli.build_parser().parse_args(
        ["tenant", "create", *_cli_args("o-parser"), "--timezone", "Europe/Moscow"]
    )
    assert parsed.func is cli._cmd_tenant_create
    assert (parsed.slug, parsed.timezone) == ("o-parser", "Europe/Moscow")
    defaults = cli.build_parser().parse_args(["tenant", "create", *_cli_args("o-parser")[:8]])
    assert (defaults.timezone, defaults.admin_password) == (None, None)


def test_the_entry_docstring_names_tenant_in_both_paragraphs() -> None:
    """Докстрока точки входа называет ``tenant`` и в перечне, и в абзаце о вложенности."""
    doc = cli.__doc__ or ""
    listing, _, rest = doc.partition("\n\n")
    assert "tenant" in listing, "подкоманда не названа в перечне точки входа"
    nesting = next((part for part in rest.split("\n\n") if "вложенными глаголами" in part), "")
    assert "``tenant``" in nesting, "абзац о вложенных глаголах не называет `tenant`"


# ---------------------------------------------------------------------------
# 3. Числа
# ---------------------------------------------------------------------------


async def test_a_second_run_is_idempotent_and_lays_nothing(
    database: Database, owner: psycopg.Connection[TupleRow], laid: list[uuid.UUID]
) -> None:
    """Первый прогон кладёт точные числа в восьми местах, второй — ноль, и говорит «уже»."""
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    first = await _pass(database, slug)
    after_first = _numbers(owner, contour_id)
    second = await _pass(database, slug)
    after_second = _numbers(owner, contour_id)

    assert after_first == _full(), after_first
    assert first.completed == tuple(part.name for part in CONTOUR_PARTS) and not first.already
    assert second.already and second.completed == (), second
    assert after_second == after_first, f"второй прогон положил строки: {after_second}"


class _Stopped(Exception):
    """Остановка прохода на границе частей — настоящая, а не подменённый флаг."""


@pytest.mark.parametrize(
    "stop_after", ["roles", "admin", "agent_policy", "pipeline", "task_stages"]
)
async def test_an_interrupted_run_is_resumed_and_names_what_it_completed(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    stop_after: str,
) -> None:
    """Прерванный прогон ДОСТРАИВАЕТСЯ: ``completed`` называет недостающие, числа сходятся.

    Остановка честная: тот же проход, остановленный сразу после фиксации части
    (сообщение о ней бросает исключение), — а не подмена флага «контур есть». Ни
    одна часть не удвоена: строк журнала ровно столько, сколько команд у полного
    прогона, потому что уже положенные части продолжению отвечают исходом первой
    доставки, а не отказом и не второй строкой.

    **Продолжение несёт ТОГО ЖЕ субъекта** (WR-205 ревью фазы 11) — сверяются
    идентификаторы, а не счёты: каждая строка журнала, положенная командой прохода,
    несёт актором первого администратора, и ревизию политики положил он же. Счёты
    этого не видят: продолжение, назначившее администратором нового человека,
    кладёт столько же строк.
    """
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    def _stop(part: ContourPart, *, laid: bool) -> None:
        if part.name == stop_after:
            raise _Stopped(part.name)

    with pytest.raises(_Stopped):
        await _pass(database, slug, progress=_stop)
    half = _numbers(owner, contour_id)
    # Последняя часть состава не легла ни при одной границе — остановка честная.
    assert half["app.tenant"] == 1 and not _part_is_there(owner, "agent_account", contour_id), half

    resumed = await _pass(database, slug)

    names = [part.name for part in CONTOUR_PARTS]
    assert resumed.completed == tuple(names[names.index(stop_after) + 1 :]), resumed
    assert not resumed.already
    assert _numbers(owner, contour_id) == _full()
    assert _pass_actors(owner, contour_id, slug) == [(resumed.admin_id,)], (
        f"основатель журнала и администратор разошлись после продолжения: акторы прохода "
        f"{_pass_actors(owner, contour_id, slug)}, администратор {resumed.admin_id}"
    )
    assert _policy_authors(owner, contour_id) == [(resumed.admin_id,)], (
        f"ревизию политики положил не администратор: {_policy_authors(owner, contour_id)}"
    )


def _pass_actors(
    conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID, slug: str
) -> list[tuple[Any, ...]]:
    """Акторы строк журнала, положенных командами ПРОХОДА этого слага — по ключам прохода."""
    return conn.execute(
        "select distinct actor_id from app.action_log"
        " where tenant_id = %s and idempotency_key like %s",
        (contour_id, f"tenant-create:{slug}:%"),
    ).fetchall()


def _policy_authors(
    conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select created_by from app.agent_policy where tenant_id = %s", (contour_id,)
    ).fetchall()


@pytest.mark.parametrize("stop_after", ["roles", "admin"])
async def test_a_neighbour_run_that_read_no_contour_goes_on_as_the_founder_of_the_journal(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    stop_after: str,
) -> None:
    """WR-204: два прогона одного слага — ОДИН основатель: тот, чей ``tenant.create`` лёг.

    Чередование детерминированное. Прогон B прочитал «контура нет» и стоит перед
    ``tenant.create``; прогон A кладёт контур (и администратора при
    ``stop_after="admin"``) и прерывается; затем B идёт дальше. До правки B нёс СВОЙ
    ``uuid4``: его ``tenant.create`` — повтор, но дальше он клал администратора
    другим человеком либо ревизию политики и учётку агента актором-человеком, учётки
    которого нет, — «поступок несуществующего человека» в бессрочном журнале.
    """
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.tenant_create import CreateTenant

    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    original = CommandBus.execute
    arrived = asyncio.Event()
    go = asyncio.Event()
    held = False

    async def held_execute(
        self: CommandBus, command: Any, actor: Any, *, idempotency_key: str | None = None
    ) -> Any:
        nonlocal held
        if not held and isinstance(command, CreateTenant):
            held = True
            arrived.set()
            await go.wait()
        return await original(self, command, actor, idempotency_key=idempotency_key)

    monkeypatch.setattr(CommandBus, "execute", held_execute)

    def _stop(part: ContourPart, *, laid: bool) -> None:
        if part.name == stop_after:
            raise _Stopped(part.name)

    late = asyncio.create_task(_pass(database, slug))
    try:
        async with asyncio.timeout(30):
            await arrived.wait()
        with pytest.raises(_Stopped):
            await _pass(database, slug, progress=_stop)
    finally:
        go.set()
    report = await late

    assert _pass_actors(owner, contour_id, slug) == [(report.admin_id,)], (
        f"основатель журнала и администратор разошлись: акторы прохода "
        f"{_pass_actors(owner, contour_id, slug)}, администратор {report.admin_id}"
    )
    assert _policy_authors(owner, contour_id) == [(report.admin_id,)], (
        f"ревизию политики положил не администратор: {_policy_authors(owner, contour_id)}"
    )
    assert _numbers(owner, contour_id) == _full()


async def test_a_contour_laid_by_hand_with_the_pass_keys_is_completed_and_not_refused(
    database: Database, owner: psycopg.Connection[TupleRow], laid: list[uuid.UUID]
) -> None:
    """Первая часть, положенная ВРУЧНУЮ той же командой и тем же ключом, — проход её достраивает.

    Вторая форма честной остановки (буква плана): прогон умер до того, как
    проход что-либо напечатал. Ключ — продуктовой функцией ``onboarding_key``, а
    не копией формата: копия разошлась бы с продуктом молча.
    """
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.tenant_create import CreateTenant
    from corecrm.app.defaults import capabilities_of
    from corecrm.domain.access import Role
    from corecrm.domain.actor import Actor
    from corecrm.domain.ids import TenantId, UserId

    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    founder = Actor(
        kind="system",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(contour_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    await CommandBus(database).execute(
        CreateTenant(
            contour_id=contour_id,
            slug=slug,
            display_name="Контур проверки",
            timezone="Europe/Moscow",
        ),
        founder,
        idempotency_key=onboarding.onboarding_key(slug, 1, "contour"),
    )

    resumed = await _pass(database, slug)

    assert resumed.completed == (
        "admin",
        "agent_policy",
        "pipeline",
        "task_stages",
        "agent_account",
    ), resumed
    assert _numbers(owner, contour_id) == _full()
    # Основатель строки, положенной вручную, и есть администратор продолжения (WR-205).
    assert resumed.admin_id == founder.id, (resumed.admin_id, founder.id)
    assert _pass_actors(owner, contour_id, slug) == [(founder.id,)]
    assert _policy_authors(owner, contour_id) == [(founder.id,)]


async def test_a_contour_wiped_and_laid_again_under_the_same_slug_is_refused_and_lays_nothing(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
) -> None:
    """Снятый контур тем же слагом заново НЕ заводится: журнал прежнего воплощения остался (CR-02).

    Идентификатор контура выводится из слага, а журналы (``app.action_log``,
    ``audit.change_log``) бессрочны и уборкой не снимаются (D-15). Второе
    воплощение получило бы ТОТ ЖЕ ``tenant_id`` и читало бы под своей RLS команды,
    параметры и полные образы строк прежнего заказчика. До правки проход заводил
    его (поколение в ключах делало второе воплощение «новой доставкой»); теперь —
    объявленный отказ до первой команды: ни строки реестра, ни строки журнала.
    """
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    await _pass(database, slug)
    loader.wipe_tenant(migrated_db, tenant_id=contour_id)
    assert _rows_of(owner, "app.tenant", contour_id) == 0
    journal_before = _rows_of(owner, "app.action_log", contour_id)
    assert journal_before > 0, "журнал прежнего воплощения пуст — узлу нечего проверять"

    with pytest.raises(onboarding.OnboardingRefused) as refused:
        await _pass(database, slug)

    assert str(refused.value) == onboarding.CONTOUR_LIVED_HERE, refused.value
    assert _rows_of(owner, "app.tenant", contour_id) == 0, "второе воплощение легло"
    assert _rows_of(owner, "app.action_log", contour_id) == journal_before, (
        "отказ оставил строку журнала: команда была отправлена"
    )


def test_the_subcommand_twice_exits_zero_and_says_already(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Подкоманда: первый прогон печатает состав поимённо, второй — «уже», оба — код 0."""
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug)) == 0
    first = capsys.readouterr().out
    after_first = _numbers(owner, contour_id)
    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug)) == 0
    second = capsys.readouterr().out

    assert after_first == _full()
    assert _numbers(owner, contour_id) == after_first
    for position, part in enumerate(CONTOUR_PARTS, start=1):
        assert f"{position}. {part.title} — заведено этим прогоном" in first, part.name
        assert f"{position}. {part.title} — уже было" in second, part.name
    assert "уже" in second and cli._TENANT_ALREADY in second
    assert PASSWORD not in first + second, "поданный пароль напечатан"


def test_the_generated_password_is_printed_once_and_it_logs_in(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Без ``--admin-password`` пароль сгенерирован, напечатан ОДИН раз и действует.

    Второй прогон пароля не печатает: администратор уже есть, и напечатанный
    пароль обязан действовать, а не быть строкой, которую некуда применить.
    """
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug, password=False)) == 0
    first = capsys.readouterr().out
    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug, password=False)) == 0
    second = capsys.readouterr().out

    printed = re.findall(r"больше нигде не хранится: (\S+)", first)
    assert len(printed) == 1, first
    stored = owner.execute(_ADMIN_HASH_SQL, (contour_id,)).fetchone()
    assert stored is not None and verify_password(str(stored[0]), printed[0])
    assert "больше нигде не хранится" not in second
    assert printed[0] not in second
    assert "администратор уже был" in second


#: Хеш пароля первого администратора — по коду роли: у служебной учётки агента
#: в той же таблице хеша нет вовсе.
_ADMIN_HASH_SQL: Final = (
    "select u.password_hash from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = 'admin'"
)


def _in_own_loop[T](
    url: str, monkeypatch: pytest.MonkeyPatch, work: Callable[[Database], Awaitable[T]]
) -> T:
    """Асинхронный шаг СИНХРОННОГО узла — своим циклом и своим пулом прикладной роли.

    Узел, который зовёт подкоманду, обязан быть синхронным: подкоманда сама
    открывает цикл (``asyncio.run``), а внутри работающего цикла это отказ
    ``RuntimeError`` — то есть ``EX_CONFIG`` вместо прогона. Цикл — тот же, что у
    подкоманды (``SelectorEventLoop``): psycopg на Windows иного не принимает.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", url)
    get_settings.cache_clear()

    async def _run() -> T:
        instance = Database(min_size=1, max_size=1)
        await instance.open()
        try:
            return await work(instance)
        finally:
            await instance.close()

    try:
        return asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
    finally:
        get_settings.cache_clear()


def test_a_contour_of_five_parts_is_completed_by_exactly_the_agent_account(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Контур пяти частей (заведённый до ``11-22``) повторный ``tenant create`` достраивает одной.

    Контур пяти частей — ровно то, что оставлял проход до плана: те же команды,
    те же ключи, конец после воронки. Он получен ЧЕСТНОЙ остановкой того же
    прохода сразу после воронки, а не копией его последовательности команд: копия
    разошлась бы с проходом молча. Повтор — ПОДКОМАНДОЙ без ``--admin-password``,
    тем путём, каким его позовёт администратор поставки: достроена одна часть,
    пароль администратора не напечатан и не сменён, процесс агента учётку находит.

    **Этапы задач у такого контура есть — их положила ревизия ``0055``** (план ``12.2-05``):
    контур, живший до неё, засеян ею, как любой живой контур. Узел кладёт их тем же
    содержимым владельцем ПОСЛЕ остановки — ровно то, что сделал подъём базы. Проход читает
    их фактом и команду части не шлёт: ``task_stage.init`` ответил бы ``STAGES_EXIST``, и
    достройка учётки агента встала бы на отказе части, которая ЕСТЬ. Поэтому строк журнала
    на одну меньше, чем у полного прогона: часть положила ревизия, а не команда.
    """
    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    def _stop_after_the_pipeline(part: ContourPart, *, laid: bool) -> None:
        if part.name == "pipeline":
            raise _Stopped(part.name)

    async def _lay_five_parts(database: Database) -> None:
        with pytest.raises(_Stopped):
            await _pass(database, slug, progress=_stop_after_the_pipeline)

    _in_own_loop(app_role_url, monkeypatch, _lay_five_parts)
    names = [part.name for part in CONTOUR_PARTS]
    five = [name for name in names if _part_is_there(owner, name, contour_id)]
    assert five == names[: names.index("pipeline") + 1], five
    # Засев ревизии 0055 — тем же содержимым, что кладёт она (довод в докстроке узла).
    seed_task_stages(owner, contour_id)
    six = [name for name in names if _part_is_there(owner, name, contour_id)]
    assert six == names[:-1], six

    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug, password=False)) == 0
    out = capsys.readouterr().out

    last = len(CONTOUR_PARTS)
    assert f"{last}. служебная учётка агента — заведено этим прогоном" in out, out
    for position, part in enumerate(CONTOUR_PARTS[:-1], start=1):
        assert f"{position}. {part.title} — уже было" in out, part.name
    assert f"достроено частей 1 из {last}" in out, out
    assert "больше нигде не хранится" not in out and "администратор уже был" in out, out
    stored = owner.execute(_ADMIN_HASH_SQL, (contour_id,)).fetchone()
    assert stored is not None and verify_password(str(stored[0]), PASSWORD), (
        "пароль первого администратора сменился повторным прогоном"
    )
    assert _numbers(owner, contour_id) == {**_full(), "app.action_log": _sent_by_a_full_run() - 1}
    agent = owner.execute(
        "select u.id from app.app_user u join app.role r"
        " on r.tenant_id = u.tenant_id and r.id = u.role_id"
        " where u.tenant_id = %s and r.code = 'agent'",
        (contour_id,),
    ).fetchall()
    assert len(agent) == 1, agent
    found = _in_own_loop(
        app_role_url, monkeypatch, lambda database: cli._agent_actor_required(database, contour_id)
    )
    assert found == agent[0][0]


def test_a_contour_laid_before_the_task_stages_part_is_completed_by_exactly_it(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Контур, положенный проходом ДО части этапов (после ``0055``, до ``12.2-05``), достроен ею.

    Такой контур — ровно то, что оставлял проход шести частей: все части, кроме этапов, и ключ
    ``onboarding_key(slug, 1, "task_stages")`` НЕ израсходован — прежний проход этой команды
    не знал. Ревизия ``0055`` его не засеяла: она засевает тех, кто жил до неё. Прежний проход
    получен ТЕМ ЖЕ проходом, у которого шина на ``task_stage.init`` отвечает «уже было», не
    отправив команды (ключ остаётся свободным, как у прежнего прохода), — а не копией
    последовательности команд. Повтор — подкомандой: достроена ровно одна часть, пароль не
    напечатан, этапы — четыре по умолчанию, их строка журнала — одна, актором администратора.
    """
    from corecrm.app.bus import CommandBus, CommandOutcome
    from corecrm.app.commands.task_stage_init import InitTaskStages

    slug = _slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)

    original = CommandBus.execute

    async def without_task_stages(
        self: CommandBus, command: Any, actor: Any, *, idempotency_key: str | None = None
    ) -> Any:
        if isinstance(command, InitTaskStages):
            return CommandOutcome(action_id=0, outcome="ok", replayed=True)
        return await original(self, command, actor, idempotency_key=idempotency_key)

    with monkeypatch.context() as patched:
        patched.setattr(CommandBus, "execute", without_task_stages)
        _in_own_loop(app_role_url, monkeypatch, lambda database: _pass(database, slug))
    names = [part.name for part in CONTOUR_PARTS]
    present = [name for name in names if _part_is_there(owner, name, contour_id)]
    assert present == [name for name in names if name != "task_stages"], present

    assert _run_cli(app_role_url, monkeypatch, *_cli_args(slug, password=False)) == 0
    out = capsys.readouterr().out

    position = names.index("task_stages") + 1
    title = CONTOUR_PARTS[position - 1].title
    assert f"{position}. {title} — заведено этим прогоном" in out, out
    for number, part in enumerate(CONTOUR_PARTS, start=1):
        if part.name != "task_stages":
            assert f"{number}. {part.title} — уже было" in out, part.name
    assert f"достроено частей 1 из {len(CONTOUR_PARTS)}" in out, out
    assert "больше нигде не хранится" not in out, out
    assert _numbers(owner, contour_id) == _full()
    journal = owner.execute(
        "select actor_kind, actor_id, idempotency_key from app.action_log"
        " where tenant_id = %s and command = 'task_stage.init' and outcome = 'ok'",
        (contour_id,),
    ).fetchall()
    admin = owner.execute(_ADMIN_ID_SQL, (contour_id,)).fetchone()
    assert admin is not None
    assert journal == [("human", admin[0], onboarding.onboarding_key(slug, 1, "task_stages"))], (
        journal
    )


#: Первый администратор контура — по коду роли (форма :data:`_ADMIN_HASH_SQL`).
_ADMIN_ID_SQL: Final = (
    "select u.id from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = 'admin'"
)


# ---------------------------------------------------------------------------
# 4. Имя, вокабуляр и роль прогона
# ---------------------------------------------------------------------------


def test_a_name_of_33_signs_is_refused_before_any_command_and_32_is_accepted(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """33 знака — ``EX_CONFIG`` и строка, ни одной строки журнала; 32 — контур заведён.

    Обе границы, а не одна: узел, проверяющий только отказ, зелен и у команды,
    отвергающей всё. «До отправки» доказывается нулём строк журнала: отправленная
    и отвергнутая команда оставила бы строку ``failed``.
    """
    refused_slug = _slug()

    code = _run_cli(app_role_url, monkeypatch, *_cli_args(refused_slug, name="Я" * 33))
    streams = capsys.readouterr()
    assert code == cli._EX_CONFIG, code
    assert NAME_TOO_LONG in streams.err and "Traceback" not in streams.err, streams.err
    assert _registry_rows_of(owner, refused_slug) == 0
    assert _rows_of(owner, "app.action_log", contour_id_for(refused_slug)) == 0

    accepted_slug = _slug()
    laid.append(contour_id_for(accepted_slug))
    assert _run_cli(app_role_url, monkeypatch, *_cli_args(accepted_slug, name="Я" * 32)) == 0
    name = owner.execute(
        "select display_name from app.tenant where id = %s", (contour_id_for(accepted_slug),)
    ).fetchone()
    assert name == ("Я" * 32,)


def test_no_default_of_the_pass_is_customer_vocabulary() -> None:
    """PLAT-05 на КОНСТАНТАХ прохода: тексты частей, отказов, роли, воронка, стадии, этапы задач."""
    declared = [
        value
        for name, value in vars(onboarding).items()
        if name.isupper() and isinstance(value, str)
    ]
    declared += [text for part in CONTOUR_PARTS for text in (part.name, part.title, part.why)]
    declared += list(OUTSIDE_THE_CONTOUR.values())
    spec = json.loads(default_role_spec())
    declared += [str(item["display_name"]) for item in spec]
    declared += [
        DEFAULT_PIPELINE_NAME,
        *DEFAULT_STAGE_NAMES,
        *DEFAULT_TASK_STAGE_NAMES,
        cli._TENANT_ALREADY,
    ]
    assert len(declared) >= 25, f"сканер констант почти ничего не нашёл: {declared}"
    offenders = [text for text in declared if BANNED_VOCABULARY.search(text)]
    assert offenders == [], offenders


def test_a_run_by_a_role_that_bypasses_rls_is_refused_and_lays_nothing(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Прогон соединением ВЛАДЕЛЬЦА отличим от прогона прикладной ролью — он отвергнут.

    Под владельцем (``rolbypassrls = t``) ни ``with check`` реестра, ни RLS-сужение
    запросов прохода не проверяются, и зелёный прогон не значил бы ничего
    (``D-10-36``). Отказ — до первой команды: ни строки реестра, ни строки журнала.
    """
    slug = _slug()

    code = _run_cli(migrated_db, monkeypatch, *_cli_args(slug))

    streams = capsys.readouterr()
    assert code == cli._EX_CONFIG, (code, streams.err)
    assert RUN_AS_BYPASS in streams.err, streams.err
    assert _registry_rows_of(owner, slug) == 0
    assert _rows_of(owner, "app.action_log", contour_id_for(slug)) == 0


def test_the_wrapper_runs_the_pass_in_the_app_role_container() -> None:
    """Обёртка поставки зовёт подкоманду контейнером ``api``, а у ``api`` — DSN прикладной роли."""
    wrapper = WRAPPER.read_text("utf-8")
    assert "tenant) cmd_tenant" in wrapper, "обёртка не разбирает `tenant`"
    assert "api corecrm tenant" in wrapper, "глагол идёт не контейнером `api`"
    # Контейнером `migrate` идёт ровно `tenant delete` — операция ВЛАДЕЛЬЦА (план 12.1-10, узел
    # test_backup_restore.py::test_cli_wrapper_runs_tenant_delete_in_migrate_…). Онбординг и
    # конфигурация пишут шиной под RLS, и секрет владельца, обходящий её, им не годится.
    in_migrate = re.findall(r"migrate corecrm tenant (\S+)", wrapper)
    assert in_migrate == ["delete"], (
        "глагол онбординга идёт контейнером `migrate` — с секретом владельца, который обходит"
        f" RLS: {in_migrate}"
    )
    assert "bin/corecrm tenant" in wrapper.split("set -eu")[0], "команды нет в справке обёртки"

    block = without_comments(service_block(COMPOSE.read_text("utf-8"), "api"))
    dsn = [line for line in block if "CORECRM_DATABASE_URL:" in line]
    assert len(dsn) == 1 and f"//{test_auth.APP_ROLE}@" in dsn[0], dsn
    assert not any("db_owner_password" in line for line in block), (
        "у `api` секрет владельца — обёртка, выбравшая `api` ради прикладной роли, "
        "получила бы владельца"
    )


# ---------------------------------------------------------------------------
# tenant configure — второй вложенный глагол контура (план 12-15)
# ---------------------------------------------------------------------------


def test_the_configure_parser_points_at_its_handler_and_refuses_abbreviations() -> None:
    """``tenant configure --slug --from`` — свой обработчик; ``--from`` уезжает в ``from_file``."""
    parsed = cli.build_parser().parse_args(
        ["tenant", "configure", "--slug", "o-parser", "--from", "layer/tenant.toml"]
    )
    assert parsed.func is cli._cmd_tenant_configure
    assert (parsed.slug, parsed.from_file) == ("o-parser", "layer/tenant.toml")
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            ["tenant", "configure", "--slug", "o-parser", "--fro", "layer/tenant.toml"]
        )


def test_the_entry_docstring_names_tenant_configure_among_the_nested_verbs() -> None:
    """Абзац о вложенных глаголах называет второй глагол контура — довод вложенности сбылся."""
    nesting = next(
        (part for part in (cli.__doc__ or "").split("\n\n") if "вложенными глаголами" in part), ""
    )
    assert "``tenant configure``" in nesting, nesting


#: Подменённый ``docker``: отвечает «да» на проверки обёртки, а аргументы ``compose run``
#: записывает по одному в строку — узел читает их, ничего не запуская.
FAKE_DOCKER: Final = """#!/bin/sh
if [ "$1" = compose ] && [ "$2" = run ]; then
    for argument in "$@"; do printf '%s\\n' "$argument"; done >"$FAKE_DOCKER_LOG"
fi
exit 0
"""

#: Каталог файла конфигурации внутри контейнера ``api`` — тот, что монтирует обёртка.
CONFIGURE_MOUNT: Final = "/etc/corecrm/configure"


def _wrapper_run(tmp_path: Path, *argv: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Копия обёртки в чужом каталоге установки, ``docker`` подменён; оператор стоит в ``work``.

    Копия — затем, чтобы ``ensure_secrets`` клал секреты во временный каталог, а не в дерево
    разработки. Оператор стоит НЕ в корне установки: относительный ``--from`` обязан
    считаться от его каталога, а не от каталога, в который обёртка переходит сама.
    """
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    shutil.copyfile(WRAPPER, root / "bin" / "corecrm")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "docker").write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    work = tmp_path / "work"
    (work / "layer").mkdir(parents=True)
    (work / "layer" / "tenant.toml").write_text("regulated_41fz = false\n", encoding="utf-8")
    log = tmp_path / "docker.log"
    env = dict(os.environ)
    env["PATH"] = f"{fake}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DOCKER_LOG"] = str(log)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        ["sh", str(root / "bin" / "corecrm"), "tenant", "configure", *argv],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return result, log


def test_the_wrapper_mounts_the_directory_of_the_configure_file_read_only(tmp_path: Path) -> None:
    """``bin/corecrm tenant configure`` монтирует КАТАЛОГ файла ``:ro`` в контейнер ``api``,
    подаёт путь внутри него и путь, набранный оператором, — переменной для заголовка (P12-27)."""
    result, log = _wrapper_run(tmp_path, "--slug", "o-wrapper", "--from", "layer/tenant.toml")
    assert result.returncode == 0, result.stderr
    argv = log.read_text(encoding="utf-8").splitlines()
    assert argv[:3] == ["compose", "run", "--rm"], argv
    # Монтажи и переменные — по содержимому, а не по позиции: с плана 12.1-01 вызов несёт ещё
    # каталог журнала одноразовых команд (`with_run_journal`), и он стоит первым.
    mounts = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "-v"]
    named = [mount for mount in mounts if f":{CONFIGURE_MOUNT}" in mount]
    assert len(named) == 1, mounts
    mount = named[0]
    host, _, mode = mount.rpartition(f":{CONFIGURE_MOUNT}")
    assert mode == ":ro", f"каталог файла смонтирован не только на чтение: {mount}"
    assert Path(host).resolve() == (tmp_path / "work" / "layer").resolve(), mount
    variables = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "-e"]
    assert "CORECRM_CONFIGURE_SHOWN_PATH=layer/tenant.toml" in variables, argv
    assert argv[argv.index("api") :] == [
        "api",
        "corecrm",
        "tenant",
        "configure",
        "--from",
        f"{CONFIGURE_MOUNT}/tenant.toml",
        "--slug",
        "o-wrapper",
    ], argv


def test_the_wrapper_refuses_a_file_whose_directory_does_not_exist_without_docker(
    tmp_path: Path,
) -> None:
    """Каталога нет — монтировать нечего: строка отказа той же формы, что у подкоманды, код 78."""
    result, log = _wrapper_run(tmp_path, "--slug", "o-wrapper", "--from", "nowhere/tenant.toml")
    assert result.returncode == 78, (result.stdout, result.stderr)
    assert (
        "tenant configure: файла «nowhere/tenant.toml» нет — проверьте путь в --from"
        in result.stderr
    ), result.stderr
    assert not log.exists(), "обёртка позвала docker compose run при отсутствующем файле"


@pytest.mark.parametrize(
    "argv",
    [
        ("--slug", "o-wrapper", "--from"),
        ("--from",),
        ("--from", "--slug", "o-wrapper"),
    ],
    ids=["from-last", "from-alone", "from-followed-by-a-flag"],
)
def test_wr_d04_a_from_without_a_path_is_the_wrappers_own_line_without_docker(
    tmp_path: Path, argv: tuple[str, ...]
) -> None:
    """WR-D04. ``--from`` без пути — строка обёртки и код 1, а не путь из соседнего аргумента.

    Разбор вращает чужие аргументы в конец ``"$@"``, поэтому ``$#`` не меньше числа
    оставшихся СВОИХ аргументов никогда: проверка ``[ $# -ge 2 ]`` пропускала ``--from``,
    стоящий последним, и забирала путём ``--slug``. Обёртка монтировала каталог оператора в
    ``api`` и звала подкоманду, а та отвечала английским «the following arguments are
    required» (P12-28). Значение, начинающееся с ``--``, — тоже не путь, а забытый путь.
    """
    result, log = _wrapper_run(tmp_path, *argv)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "tenant configure: --from требует путь к файлу" in result.stderr, result.stderr
    assert not log.exists(), (
        f"обёртка позвала docker compose run с забытым путём: {log.read_text('utf-8')}"
    )
