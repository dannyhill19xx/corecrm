"""Включение слоя по тенанту: блок инструментов и права агента — два замка (план ``12-14``).

Критерий 3 § Phase 12, решения владельца A4 («инструменты слоя у каждого тенанта ВЫКЛЮЧЕНЫ,
пока конфигурация тенанта их не включит») и B4 («capability выдаётся агенту по тенанту»).
Замер исследования (поправка 4): права агента в процессе агента берутся из КОДА
(``capabilities_of(Role.AGENT)``), строка ``app.role_capability`` агенту ничего не даёт —
значит включение обязано читаться там, где собираются права хода и сверки.

**Два читателя одной строки конфигурации — два замка.**

* **Блок инструментов** (``all_tool_schemas``): команды скелета по имени, ЗАТЕМ включённые
  тенанту команды слоя по имени. У тенанта без включения блок байт-в-байт прежний (P1) —
  стабильный префикс, prefill не платится заново; у тенанта с включением общий префикс не
  сдвинут (P2). «Всё по имени» вклинило бы ``sample.*`` между ``email.*`` и ``task.*``.
* **Права агента** (``agent_capabilities_for``): ``capabilities_of(Role.AGENT)`` плюс права
  включённых команд, ПРОШЕДШИХ ``layer_capability_is_own``. Одна функция на ход
  (``cli._agent_deps_for``) и на сверку (``cli._reconcile_actor``) — P3. Выключенная команда
  отказана и блоком, и правом (P4); право, заимствованное у скелета в обход загрузчика, до
  прав агента не доходит (P5, второй замок поверх отказа загрузчика ``12-11``).

**Реестры слоя наполняются ТОЛЬКО формой снимка**
(``tests.unit.test_layer_loader.layer_snapshot``) с ``reset_layer_registry()`` на входе и
выходе (замечание проверки планов фазы 12, п. 1). Свежий процесс без шины и без
``load_all()`` — соседний модуль ``test_layer_enablement_process.py`` (P6).

**Только testcontainers** (``TEST_DATABASE_URL`` не задан): узлы пишут строки конфигурации
и журнала; уборка — продуктовым порядком ``WIPE_ORDER`` фикстур контура.
"""

from __future__ import annotations

import importlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from types import ModuleType
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app import layer
from corecrm.app.authz import Forbidden
from corecrm.app.bus import CommandBus, CommandContext, handles
from corecrm.app.commands import load_all
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.tool_registry import all_tool_schemas, skeleton_model_facing_commands
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from tests.integration import test_agent_shadow, test_auth, test_bus
from tests.unit.test_layer_loader import layer_snapshot

Contour = test_auth.Contour
Person = test_auth.Person
contour = test_auth.contour
neighbour = test_auth.neighbour
domain = test_bus.domain
owner = test_bus.owner
app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
client = test_auth.client

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Модуль читателей конфигурации слоя — импортом во время узла: до него узлы краснеют
#: каждый своим ``ModuleNotFoundError``, а не ошибкой сборки модуля.
READERS_MODULE: Final = "corecrm.app.tenant_layer"

#: Инструмент образца, его право и точка — построенная руками (``dist=None`` законен).
SAMPLE_TOOL: Final = "sample.check_limit"
SAMPLE_RIGHT: Final = "sample:check"
TOOLS_POINT: Final = EntryPoint(
    name="sample", value="tests.fixtures.sample_layer.tools", group=layer.TOOLS_GROUP
)

#: Команда слоя, подсаженная В ОБХОД загрузчика, с правом скелета (P5).
BORROWER: Final = "sample.borrow"

#: Права агентской команды скелета, которого у роли агента НЕТ — то, что «заимствует» P5.
BORROWED: Final = "client:create"


def _readers() -> ModuleType:
    return importlib.import_module(READERS_MODULE)


@contextmanager
def _with_the_tool() -> Iterator[None]:
    """Инструмент образца в реестре процесса — формой снимка (``12-11``)."""
    with layer_snapshot():
        layer.load_layer([TOOLS_POINT])
        yield


def _enable(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *tools: str) -> None:
    """Включить контуру инструменты строкой конфигурации — владельцем.

    Писатель конфигурации — команда ``tenant.set_layer`` (задача 1, её узлы — в
    ``test_identity_canonicalize.py``); здесь предмет — ЧТЕНИЕ включения двумя читателями.
    """
    conn.execute(
        "insert into app.tenant_config (tenant_id, layer_tools) values (%s, %s::text[])"
        " on conflict (tenant_id) do update set layer_tools = excluded.layer_tools",
        (tenant_id, list(tools)),
    )


def _reader(laid: Contour) -> Actor:
    """Человек контура без прав: блок и конфигурация читаются под RLS его транзакции."""
    return Actor(
        kind="human",
        id=UserId(laid.admin.user_id),
        tenant=TenantId(laid.tenant_id),
        capabilities=frozenset(),
    )


def _agent(agent_id: uuid.UUID, laid: Contour, rights: frozenset[str]) -> Actor:
    return Actor(
        kind="agent", id=UserId(agent_id), tenant=TenantId(laid.tenant_id), capabilities=rights
    )


async def _block(database: Database, laid: Contour) -> list[dict[str, Any]]:
    async with database.unit_of_work(_reader(laid)) as uow:
        return list(await all_tool_schemas(uow))


def _bytes(block: list[dict[str, Any]]) -> str:
    """Блок так, как он уходит в промпт: порядок ключей — как собран, без сортировки."""
    return json.dumps(block, ensure_ascii=False)


async def _rights(database: Database, laid: Contour) -> frozenset[str]:
    """``agent_capabilities_for`` в транзакции контура."""
    async with database.unit_of_work(_reader(laid)) as uow:
        found: frozenset[str] = await _readers().agent_capabilities_for(uow)
    return found


async def _tools(database: Database, laid: Contour) -> tuple[str, ...]:
    async with database.unit_of_work(_reader(laid)) as uow:
        found: tuple[str, ...] = await _readers().enabled_layer_tools(uow)
    return found


class _LogSpy:
    """Строки журнала модуля читателей — подменой ЛОГГЕРА МОДУЛЯ (прецедент ``12-12``)."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.lines.append({"event": event, **fields})

    debug = info = warning = error = exception = _record


class _NoChannel:
    """Порты модели хода: узел — про права, модель не зовётся."""


# ---------------------------------------------------------------------------
# P1, P2 — блок инструментов тенанта
# ---------------------------------------------------------------------------


async def test_p1_the_block_of_a_tenant_without_the_layer_is_byte_identical(
    database: Database, domain: Contour, neighbour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P1. Тенант без включения: блок байт-в-байт тот, что без слоя в процессе.

    Слой установлен, соседу A включён — блок B от этого не сдвинулся ни на байт: стабильный
    префикс (``CLAUDE.md § 1``) у тенанта без слоя тот же, prefill не платится заново.
    """
    without = _bytes(await _block(database, neighbour))
    _enable(owner, domain.tenant_id, SAMPLE_TOOL)
    with _with_the_tool():
        assert SAMPLE_TOOL in layer.layer_registry().origin, "образец не загрузился"
        installed = _bytes(await _block(database, neighbour))

    assert installed == without, "блок тенанта без включения сдвинулся от слоя в процессе"


async def test_p2_the_enabled_tool_goes_after_the_skeleton_and_the_prefix_does_not_move(
    database: Database, domain: Contour, neighbour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P2. Тенант A с ``sample.check_limit``: блок = скелет по имени ++ ``[sample.check_limit]``.

    Первые N элементов байт-в-байт равны блоку соседа без слоя: общий префикс тенантов не
    сдвинут. Порядок скелета — тот же, что у ``skeleton_model_facing_commands()``.
    """
    _enable(owner, domain.tenant_id, SAMPLE_TOOL)
    with _with_the_tool():
        mine = await _block(database, domain)
        theirs = await _block(database, neighbour)
        skeleton = [name for name, _ in skeleton_model_facing_commands()]

    names = [str(schema["name"]) for schema in mine]
    assert names == [*skeleton, SAMPLE_TOOL], names
    assert [str(schema["name"]) for schema in theirs] == skeleton
    assert _bytes(mine[: len(theirs)]) == _bytes(theirs), "общий префикс тенантов сдвинут"


# ---------------------------------------------------------------------------
# P3, P4, P5 — права агента
# ---------------------------------------------------------------------------


async def test_p3_the_turn_and_the_reconcile_get_one_set_of_rights_per_tenant(
    database: Database, domain: Contour, neighbour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P3. ``agent_capabilities_for``: у A — ``sample:check``, у соседа — нет; ход и сверка — одно.

    Узел зовёт ОБЕ ветви процесса агента — сборку зависимостей хода
    (``cli._agent_deps_for``) и актора сверки (``cli._reconcile_actor``): расходиться им
    нельзя, иначе агент, пишущий предложение, и агент, сверяющий ленту, видели бы разные
    права.
    """
    from corecrm import cli

    test_bus.seed_agent_user(owner, domain)
    test_bus.seed_agent_user(owner, neighbour)
    _enable(owner, domain.tenant_id, SAMPLE_TOOL)
    bus = CommandBus(database)
    skeleton = frozenset(str(item) for item in capabilities_of(Role.AGENT))
    with _with_the_tool():
        rights = {laid.tenant_id: await _rights(database, laid) for laid in (domain, neighbour)}
        turn = {
            laid.tenant_id: (
                await cli._agent_deps_for(database, bus, _NoChannel(), laid.tenant_id)
            ).capabilities
            for laid in (domain, neighbour)
        }
        reconcile = {}
        for laid in (domain, neighbour):
            actor = await cli._reconcile_actor(database, bus, laid.tenant_id)
            assert actor is not None, "учётки агента нет — сверке нечем ходить"
            reconcile[laid.tenant_id] = actor.capabilities

    assert rights[domain.tenant_id] == skeleton | {SAMPLE_RIGHT}, rights[domain.tenant_id]
    assert rights[neighbour.tenant_id] == skeleton, rights[neighbour.tenant_id]
    assert turn == rights, f"права хода разошлись с правами контура: {turn}"
    assert reconcile == rights, f"права сверки разошлись с правами хода: {reconcile}"


async def test_p4_a_tool_not_enabled_is_refused_by_both_locks(
    database: Database, domain: Contour, neighbour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P4. Два замка: агент соседа зовёт ``sample.check_limit`` — отказ правом; в его блоке её нет.

    Контроль — агент A, которому инструмент включён, тот же вызов проходит рубеж прав (его
    отказывает уже следующий рубеж — shadow или политика, — но не ``require_capability``).
    """
    mine = test_bus.seed_agent_user(owner, domain)
    theirs = test_bus.seed_agent_user(owner, neighbour)
    my_client = test_bus.seed_client(owner, domain)
    their_client = test_bus.seed_client(owner, neighbour)
    _enable(owner, domain.tenant_id, SAMPLE_TOOL)
    bus = CommandBus(database)
    with _with_the_tool():
        sample = importlib.import_module("tests.fixtures.sample_layer.tools")
        their_rights = await _rights(database, neighbour)
        my_rights = await _rights(database, domain)
        their_block = [str(schema["name"]) for schema in await _block(database, neighbour)]
        with pytest.raises(Forbidden):
            await bus.execute(
                sample.CheckLimit(client_id=their_client, limit=10),
                _agent(theirs, neighbour, their_rights),
                idempotency_key=f"12-14-p4-{uuid.uuid4()}",
            )
        control: Exception | None = None
        try:
            await bus.execute(
                sample.CheckLimit(client_id=my_client, limit=10),
                _agent(mine, domain, my_rights),
                idempotency_key=f"12-14-p4-{uuid.uuid4()}",
            )
        except Exception as stopped:  # следующий рубеж — shadow или политика — не предмет узла
            control = stopped

    assert SAMPLE_RIGHT not in their_rights, their_rights
    assert SAMPLE_TOOL not in their_block, their_block
    assert not isinstance(control, Forbidden), f"агенту A с включённым инструментом: {control}"


@contextmanager
def _borrower() -> Iterator[None]:
    """Команда слоя с правом СКЕЛЕТА, подсаженная мимо загрузчика (его отказ — L17 ``12-11``).

    Второй замок обязан держать и тогда, когда первый обойдён: регистрация в реестр и
    запись происхождения — руками, внутри снимка.
    """
    with layer_snapshot():
        layer.load_layer([TOOLS_POINT])

        @register
        class Borrow(Command):
            """Заимствовать право скелета — только для узла P5."""

            client_id: uuid.UUID

            class Meta(CommandMeta):
                name = BORROWER
                surfaces = frozenset({"api", "agent"})
                capability = BORROWED
                subject = Subject("client", "client_id")
                reversibility = Reversibility.REVERSIBLE
                authorize = None
                idempotency = "required"
                action_label = "Заимствовать право"
                feed_label = "заимствование права"

        @handles(Borrow)
        async def _borrow(command: Any, ctx: CommandContext) -> FeedFacts:
            await ctx.uow.execute("select 1")
            return FeedFacts(title="заимствование")

        layer.LAYER_ORIGIN[BORROWER] = ("tests.fixtures.sample_layer", "")
        layer.reset_layer_registry()
        yield


async def test_a_borrowed_capability_never_reaches_the_agent(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P5 (блокер 2 ревизии 1). Право скелета, которого у роли агента нет, агенту не уходит.

    Команда слоя в обход загрузчика требует ``client:create`` — права agent-поверхностной
    команды скелета ``client.create``, которого у роли ``agent`` нет. Включение её тенанту A
    не выдаёт агенту A это право (``layer_capability_is_own``), строка журнала
    ``layer.capability_refused`` называет команду и право, а ``client.create`` агентом A —
    отказ правом.
    """
    from corecrm.app.commands.client_create import CreateClient

    skeleton_rights = frozenset(str(item) for item in capabilities_of(Role.AGENT))
    load_all()
    skeleton_tool_rights = {
        command.Meta.capability for _, command in skeleton_model_facing_commands()
    } - skeleton_rights
    assert BORROWED in skeleton_tool_rights, sorted(skeleton_tool_rights)

    agent_id = test_bus.seed_agent_user(owner, domain)
    _enable(owner, domain.tenant_id, SAMPLE_TOOL, BORROWER)
    spy = _LogSpy()
    readers = _readers()
    original = readers.log
    readers.log = spy
    try:
        with _borrower():
            rights = await _rights(database, domain)
            with pytest.raises(Forbidden):
                await CommandBus(database).execute(
                    CreateClient(
                        client_id=ClientId(uuid.uuid4()), legal_name="ООО «Заём»", short_name="Заём"
                    ),
                    _agent(agent_id, domain, rights),
                    idempotency_key=f"12-14-p5-{uuid.uuid4()}",
                )
    finally:
        readers.log = original

    assert BORROWED not in rights, f"право скелета дошло до агента через слой: {sorted(rights)}"
    assert rights == skeleton_rights | {SAMPLE_RIGHT}, sorted(rights)
    refused = [line for line in spy.lines if line["event"] == "layer.capability_refused"]
    assert [(line["name"], line["capability"]) for line in refused] == [(BORROWER, BORROWED)]


async def test_an_enabled_tool_the_layer_no_longer_has_is_skipped_with_a_journal_line(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Включённое, но не установленное — пропускается со строкой ``layer.tool_missing``.

    Слой обновили, инструмент из него ушёл, а конфигурация контура его называет: блок и
    права строятся по установленному, а не роняют ход (форма ``identity.canonicalizer_missing``
    ``12-12``) — и не молчат (``CLAUDE.md`` Integrations).
    """
    _enable(owner, domain.tenant_id, SAMPLE_TOOL, "sample.gone")
    spy = _LogSpy()
    readers = _readers()
    original = readers.log
    readers.log = spy
    try:
        with _with_the_tool():
            enabled = await _tools(database, domain)
    finally:
        readers.log = original

    assert enabled == (SAMPLE_TOOL,), enabled
    missing = [line for line in spy.lines if line["event"] == "layer.tool_missing"]
    assert len(missing) == 1, spy.lines
    assert missing[0]["missing"] == ["sample.gone"], missing
    assert missing[0]["tenant_id"] == str(domain.tenant_id), missing


def test_an_enabled_layer_tool_takes_the_narrowest_default_of_the_delivered_policy() -> None:
    """``D-12-17``, серверная половина: о команде слоя поставка не высказывается — ``deny``.

    Имя команды заказчика в ``DEFAULT_POLICY_RULES`` скелета невыразимо (Boundary), значит
    включённый инструмент слоя под ревизией поставки берёт ``DEFAULT_POLICY_DEFAULT_MODE`` —
    самый узкий порог. Включение по тенанту правила политики не пишет: порог инструменту
    называет администратор командой ``agent.policy_set``, чей перечень имён — вся установка.
    """
    from corecrm.app.policy import (
        DEFAULT_POLICY_DEFAULT_MODE,
        DEFAULT_POLICY_RULES,
        NARROWEST,
        ActingPolicy,
        verdict_of,
    )

    with _with_the_tool():
        sample = importlib.import_module("tests.fixtures.sample_layer.tools")
        delivered = ActingPolicy(
            revision=1,
            paused=False,
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
            rules=dict(DEFAULT_POLICY_RULES),
        )
        verdict = verdict_of(delivered, sample.CheckLimit.Meta)

    assert SAMPLE_TOOL not in DEFAULT_POLICY_RULES
    assert verdict.mode == NARROWEST == "deny", verdict


# ---------------------------------------------------------------------------
# Задача 3 — каталог подписей команд слоя в `/api/me`
# ---------------------------------------------------------------------------

#: Подписи образца — словами слоя (``Meta.action_label`` / ``Meta.feed_label``).
SAMPLE_LABELS: Final = {
    SAMPLE_TOOL: {"action": "Проверить лимит клиента", "feed": "проверка лимита"}
}


async def _labels_of(http: AsyncClient, person: Person) -> Any:
    """``tool_labels`` из ``GET /api/me`` сессии ``person`` — ключ обязан быть."""
    http.cookies.clear()
    signed = await test_auth.login(http, person)
    assert signed.status_code == 204, signed.text
    response = await http.get("/api/me")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "tool_labels" in body, f"ключа tool_labels в /api/me нет: {sorted(body)}"
    return body["tool_labels"]


async def test_me_carries_the_tool_labels_of_the_whole_installation(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``/api/me.tool_labels`` — каталог подписей команд слоя на ВСЮ установку.

    Без слоя — ``{}`` (ключ есть всегда). С образцом — подписи у ОБОИХ контуров, хотя
    включён инструмент только контуру A: решение владельца «подписи инструментов слоя
    видны всем тенантам установки» — выключенный после использования инструмент иначе
    исчез бы из исторической ленты, а подпись — слово действия, не данные клиента
    (T-12-14-03, accept).
    """
    assert await _labels_of(client, contour.admin) == {}
    _enable(owner, contour.tenant_id, SAMPLE_TOOL)
    with _with_the_tool():
        mine = await _labels_of(client, contour.admin)
        theirs = await _labels_of(client, neighbour.admin)

    assert mine == SAMPLE_LABELS, mine
    assert theirs == SAMPLE_LABELS, theirs


def test_the_tool_labels_key_of_me_is_required_in_the_contract() -> None:
    """В контракте ``tool_labels`` обязателен; у ``ToolLabel`` обязательны ``action`` и ``feed``."""
    from corecrm.api.app import create_app

    schemas = create_app().openapi()["components"]["schemas"]
    me = schemas["Me"]
    assert "tool_labels" in me["properties"], sorted(me["properties"])
    assert "tool_labels" in me["required"], me["required"]
    assert me["properties"]["tool_labels"]["additionalProperties"] == {
        "$ref": "#/components/schemas/ToolLabel"
    }, me["properties"]["tool_labels"]
    assert sorted(schemas["ToolLabel"]["required"]) == ["action", "feed"]
