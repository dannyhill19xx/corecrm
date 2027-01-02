"""Поверхность MCP: внешний агент видит ровно то, что видит хозяин ключа, и ничего не меняет.

Узлы ходят НАСТОЯЩИМ клиентом официального SDK через настоящий сокет: рубеж ключа, заголовки и
передача актора инструменту живут в связке «ASGI → SDK → инструмент», и вызов функции в обход неё
не проверил бы ни одного из трёх.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx2
import psycopg
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg.rows import TupleRow

from corecrm.adapters.security.mcp_tokens import new_mcp_token
from corecrm.adapters.security.sessions import token_digest
from corecrm.api import deps, mcp_server
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.commands import load_all
from corecrm.cli import main
from corecrm.settings import get_settings
from tests.integration import test_ask_stream, test_auth, test_bus

Contour = test_auth.Contour
Person = test_auth.Person

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
domain = test_bus.domain
owner = test_bus.owner

pytestmark = [pytest.mark.slow, pytest.mark.db]

PUBLIC_URL: Final = "https://crm.example.test"
TOOLS: Final = {
    "ask_client",
    "deals_board",
    "find_clients",
    "get_client",
    "list_client_history",
    "read_source",
    "search_history",
    "tasks_today",
}

Connect = Callable[..., AbstractAsyncContextManager[Client]]


@dataclass(frozen=True, slots=True)
class Card:
    client_id: uuid.UUID
    event_id: uuid.UUID
    span_id: uuid.UUID
    body: str


def _card(
    conn: psycopg.Connection[TupleRow], contour: Contour, responsible: Person, mark: str
) -> Card:
    """Карточка с одним письмом, его записью в ленте и фрагментом АКТИВНОЙ нарезки."""
    card = Card(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), f"Приёмку {mark} закрываем до тридцатого")
    source, at = uuid.uuid4(), datetime.now(UTC) - timedelta(days=30)
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (card.client_id, contour.tenant_id, f"ООО «{mark}»", mark, responsible.user_id),
    )
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body, record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (source, contour.tenant_id, card.client_id, at, f"Сроки {mark}", card.body),
    )
    conn.execute(
        "insert into public.history_event (id, tenant_id, client_id, occurred_at, source_kind,"
        " source_id, actor_kind, record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s, %s)",
        (card.event_id, contour.tenant_id, card.client_id, at, source, f"Сроки {mark}", card.body),
    )
    conn.execute(
        "insert into public.content_span (id, tenant_id, source_kind, source_id, ord,"
        " chunker_version, subject_id, record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'email', %s, 0, %s, %s, 'observed', 0, %s, %s, %s)",
        (
            card.span_id,
            contour.tenant_id,
            source,
            ACTIVE_CHUNKER_VERSION,
            card.client_id,
            len(card.body),
            card.body,
            card.body,
        ),
    )
    return card


def _key(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    person: Person,
    *,
    expired: bool = False,
    revoked: bool = False,
) -> str:
    key = new_mcp_token()
    conn.execute(
        "insert into app.mcp_token (id, tenant_id, user_id, name, token_hash, created_at,"
        " expires_at, revoked_at) values (%s, %s, %s, 'узел', %s, now() - interval '2 days',"
        " now() + %s, case when %s then now() end)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            person.user_id,
            token_digest(key),
            timedelta(days=-1 if expired else 1),
            revoked,
        ),
    )
    return key


@pytest.fixture
def own(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка менеджера."""
    return _card(owner, domain, domain.manager, "Своя")


@pytest.fixture
def foreign(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка администратора: менеджеру, стоящему под ним, она не видна."""
    return _card(owner, domain, domain.admin, "Чужая")


@pytest.fixture(autouse=True)
def _no_keys_left(migrated_db: str, contour: Contour) -> Iterator[None]:
    yield
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("delete from app.mcp_token where tenant_id = %s", (contour.tenant_id,))


@pytest.fixture
async def url(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """Поднятый процесс поверхности под ролью ПРИЛОЖЕНИЯ: у владельца политик нет."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    monkeypatch.setenv("CORECRM_WORKER_URL", "")
    get_settings.cache_clear()
    await deps.open_database()
    server = uvicorn.Server(
        uvicorn.Config(
            mcp_server.create_mcp_app(public_url=PUBLIC_URL),
            host="127.0.0.1",
            port=0,
            log_config=None,
        )
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}{mcp_server.MCP_PATH}"
    finally:
        server.should_exit = True
        await serving
        await deps.close_database()
        get_settings.cache_clear()


@pytest.fixture
def connect(url: str) -> Connect:
    @asynccontextmanager
    async def _connect(key: str, **options: Any) -> AsyncIterator[Client]:
        headers = {"Authorization": f"Bearer {key}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=30) as http,
            Client(streamable_http_client(url, http_client=http), **options) as agent,
        ):
            yield agent

    return _connect


async def _data(agent: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await agent.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


async def _refusal(agent: Client, tool: str, **arguments: Any) -> str:
    result = await agent.call_tool(tool, arguments)
    assert result.is_error, result.structured_content
    # Имя инструмента впереди дописывает SDK; предмет узлов — наша половина текста.
    return str(result.content[0].text).removeprefix(f"Error executing tool {tool}: ")


async def _status(url: str, **headers: str) -> tuple[int, str]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    async with httpx2.AsyncClient() as http:
        answer = await http.post(
            url,
            json=body,
            headers={"Accept": "application/json, text/event-stream", **headers},
        )
    return answer.status_code, answer.text


# ---------------------------------------------------------------------------
# Состав
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_surface_is_eight_reads_in_both_protocol_generations(
    connect: Connect, owner: psycopg.Connection[TupleRow], domain: Contour, mode: str
) -> None:
    """Имён команд среди инструментов нет, и каждый объявлен чтением.

    ``legacy`` — рукопожатие редакций до 2026-07-28: ими говорит большинство клиентов сегодня.
    """
    async with connect(_key(owner, domain, domain.manager), mode=mode) as agent:
        tools = (await agent.list_tools()).tools
        assert (await _data(agent, "find_clients")) == {"items": [], "next_cursor": None}
    assert {tool.name for tool in tools} == TOOLS
    assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
    assert TOOLS.isdisjoint(name.replace(".", "_") for name in load_all())


# ---------------------------------------------------------------------------
# Ключ
# ---------------------------------------------------------------------------


async def test_every_dead_key_gets_the_same_refusal(
    url: str, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """Нет, чужой, истёк, отозван, сессия браузера — один ответ: различие было бы оракулом."""
    keys = [
        new_mcp_token(),
        _key(owner, domain, domain.manager, expired=True),
        _key(owner, domain, domain.manager, revoked=True),
        "corecrm_mcp_",
        "без-приставки-ключ-не-ищется".encode().hex(),
    ]
    answers = {await _status(url)}
    answers |= {await _status(url, Authorization=f"Bearer {key}") for key in keys}
    answers.add(await _status(url, Authorization=f"Basic {_key(owner, domain, domain.manager)}"))
    assert {status for status, _ in answers} == {401}
    assert len(answers) == 1, answers


async def test_revocation_and_dismissal_work_from_the_next_call(
    url: str, connect: Connect, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """Ключ проверяется на каждый запрос: уже открытый клиент доступа не сохраняет."""
    first, second = (_key(owner, domain, domain.manager) for _ in range(2))
    async with connect(first) as agent:
        await _data(agent, "find_clients")
        owner.execute(
            "update app.mcp_token set revoked_at = now() where token_hash = %s",
            (token_digest(first),),
        )
        with pytest.raises(Exception):  # noqa: B017 - вид отказа транспорта решает SDK
            await agent.call_tool("find_clients", {})

    assert (await _status(url, Authorization=f"Bearer {second}"))[0] != 401
    owner.execute(
        "update app.app_user set is_active = false where id = %s", (domain.manager.user_id,)
    )
    assert (await _status(url, Authorization=f"Bearer {second}"))[0] == 401


async def test_a_browser_and_a_foreign_host_are_turned_away(
    url: str, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """Страница чужого сайта и подмена DNS до инструментов не доходят даже с ключом."""
    bearer = f"Bearer {_key(owner, domain, domain.manager)}"
    page = await _status(url, Authorization=bearer, Origin="https://evil.example.test")
    rebound = await _status(url, Authorization=bearer, Host="evil.example.test")
    assert page[0] == 403, page
    assert rebound[0] == 421, rebound


# ---------------------------------------------------------------------------
# Права
# ---------------------------------------------------------------------------


async def test_an_invisible_card_is_indistinguishable_from_a_missing_one(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    foreign: Card,
) -> None:
    """Каждый инструмент: чужое = несуществующее, своё — на месте (D-18, ACCESS-02/05)."""
    nobody = uuid.uuid4()
    async with connect(_key(owner, domain, domain.manager)) as agent:
        seen = await _data(agent, "find_clients")
        assert [item["id"] for item in seen["items"]] == [str(own.client_id)]

        hits = await _data(agent, "search_history", query="приёмку")
        assert [item["client_id"] for item in hits["items"]] == [str(own.client_id)]
        assert hits["items"][0]["link"] == (
            f"{PUBLIC_URL}/clients/{own.client_id}?span={own.span_id}"
        )

        source = await _data(
            agent, "read_source", client_id=str(own.client_id), span_id=str(own.span_id)
        )
        assert (source["text"], source["quote"]) == (own.body, own.body)

        for client_id in (foreign.client_id, nobody):
            address = {"client_id": str(client_id)}
            assert await _refusal(agent, "get_client", **address) == NOT_FOUND_DETAIL
            assert (await _data(agent, "list_client_history", **address))["items"] == []
            for target in ({"span_id": str(foreign.span_id)}, {"event_id": str(foreign.event_id)}):
                refusal = await _refusal(agent, "read_source", **address, **target)
                assert refusal == NOT_FOUND_DETAIL
            answer = await _data(agent, "ask_client", **address, question="Когда приёмка?")
            assert answer["status"] == "empty-history"

        # Чужой фрагмент не открывается и с адреса СВОЕЙ карточки.
        refusal = await _refusal(
            agent, "read_source", client_id=str(own.client_id), span_id=str(foreign.span_id)
        )
        assert refusal == NOT_FOUND_DETAIL

    async with connect(_key(owner, domain, domain.admin)) as agent:
        seen = await _data(agent, "find_clients")
        assert {item["id"] for item in seen["items"]} == {
            str(own.client_id),
            str(foreign.client_id),
        }


async def test_the_neighbour_contour_does_not_exist(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    neighbour: Contour,
    own: Card,
) -> None:
    """Администратор соседнего контура не видит ни карточки, ни текста — видит он весь свой."""
    key = _key(owner, neighbour, neighbour.admin)
    try:
        async with connect(key) as agent:
            assert (await _data(agent, "find_clients"))["items"] == []
            assert (await _data(agent, "search_history", query="приёмку"))["items"] == []
            refusal = await _refusal(agent, "get_client", client_id=str(own.client_id))
            assert refusal == NOT_FOUND_DETAIL
    finally:
        owner.execute("delete from app.mcp_token where tenant_id = %s", (neighbour.tenant_id,))


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_simultaneous_agents_never_borrow_each_other(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    foreign: Card,
    mode: str,
) -> None:
    """Сорок вызовов двух людей вперемешку: актор едет в запросе, а не в общем контексте."""
    async with (
        connect(_key(owner, domain, domain.manager), mode=mode) as manager,
        connect(_key(owner, domain, domain.admin), mode=mode) as admin,
    ):
        pages = await asyncio.gather(
            *(_data(manager if turn % 2 else admin, "find_clients") for turn in range(40))
        )
    counts = [len(page["items"]) for page in pages]
    assert counts == [2, 1] * 20


async def test_the_key_carries_no_right_except_reading(
    url: str, connect: Connect, owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """Права администратора до агента не доезжают, а без ``client:read`` не работает ничего."""
    key = _key(owner, domain, domain.admin)
    caller = await mcp_server._resolve_caller(key)
    assert caller is not None
    assert caller.actor.capabilities == {"client:read"}

    owner.execute(
        "delete from app.role_capability where tenant_id = %s and capability = 'client:read'",
        (domain.tenant_id,),
    )
    something = str(uuid.uuid4())
    arguments: dict[str, dict[str, Any]] = {
        "ask_client": {"client_id": something, "question": "Когда приёмка?"},
        "get_client": {"client_id": something},
        "list_client_history": {"client_id": something},
        "read_source": {"client_id": something, "event_id": something},
        "search_history": {"query": "приёмка"},
    }
    async with connect(key) as agent:
        for tool in sorted(TOOLS):
            assert await _refusal(agent, tool, **arguments.get(tool, {})) == FORBIDDEN_DETAIL, tool


# ---------------------------------------------------------------------------
# Вопрос к модели: воркер-двойник, настоящей модели здесь нет
# ---------------------------------------------------------------------------


def _reply(*frames: dict[str, Any]) -> test_ask_stream.Reply:
    async def reply(writer: asyncio.StreamWriter) -> None:
        body = "".join(json.dumps(frame, ensure_ascii=False) + "\n" for frame in frames).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
            b"Content-Length: %d\r\n\r\n" % len(body) + body
        )
        await writer.drain()

    return reply


async def test_an_answer_arrives_with_quotes_read_under_the_askers_rights(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    foreign: Card,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Цитата — из базы. Чужой фрагмент и выдуманный номер названы неподтверждёнными."""
    frames = (
        {"event": "stage", "stage": "generation"},
        {"event": "sources", "refs": [str(own.span_id), str(foreign.span_id)]},
        {"event": "token", "text": "До тридцатого [1]. Со скидкой [2]. И с бонусом [7]."},
        {"event": "done", "refused": False},
    )
    async with (
        test_ask_stream._fake_worker(_reply(*frames)) as worker,
        connect(_key(owner, domain, domain.manager)) as agent,
    ):
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()
        answer = await _data(
            agent, "ask_client", client_id=str(own.client_id), question="Когда приёмка?"
        )
    assert answer["status"] == "answered"
    assert [(item["marker"], item["quote"]) for item in answer["citations"]] == [(1, own.body)]
    assert answer["citations"][0]["link"].endswith(f"?span={own.span_id}")
    assert answer["unresolved_markers"] == [2, 7]
    # Личный диалог хозяина ключа с карточкой не тронут.
    turns = owner.execute(
        "select count(*) from app.ask_session where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert turns == (0,)


async def test_a_broken_answer_is_not_presented_as_a_finished_one(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with (
        test_ask_stream._fake_worker(test_ask_stream._two_frames_then_a_broken_wire) as worker,
        connect(_key(owner, domain, domain.manager)) as agent,
    ):
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()
        answer = await _data(
            agent, "ask_client", client_id=str(own.client_id), question="Когда приёмка?"
        )
    assert answer["status"] == "interrupted"
    assert answer["citations"] == []


async def test_a_second_question_does_not_queue_before_people(
    connect: Connect,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    own: Card,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()

    async def slow(writer: asyncio.StreamWriter) -> None:
        await release.wait()
        await _reply({"event": "done", "refused": True})(writer)

    asked = {"client_id": str(own.client_id), "question": "Когда приёмка?"}
    async with (
        test_ask_stream._fake_worker(slow) as worker,
        connect(_key(owner, domain, domain.manager)) as agent,
    ):
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()
        first = asyncio.create_task(_data(agent, "ask_client", **asked))
        while not worker.live:
            await asyncio.sleep(0.01)
        assert "занята" in await _refusal(agent, "ask_client", **asked)
        release.set()
        assert (await first)["status"] == "refused"


# ---------------------------------------------------------------------------
# Глаголы администратора
# ---------------------------------------------------------------------------


def test_the_key_is_shown_once_and_its_life_is_visible(
    migrated_db: str, domain: Contour, capfd: pytest.CaptureFixture[str]
) -> None:
    """Выпуск → список → отзыв. В базе и в журнале ключа нет — только его хэш и номер."""
    base = ["--database-url", migrated_db, "mcp"]
    address = ["--tenant", str(domain.tenant_id), "--email", domain.manager.email]
    assert main([*base, "issue", *address, "--name", "Ассистент"]) == 0
    printed = capfd.readouterr()
    key = printed.out.splitlines()[-1]
    assert key.startswith("corecrm_mcp_")
    assert key not in printed.err
    with psycopg.connect(migrated_db) as conn:
        row = conn.execute(
            "select id, token_hash, user_id from app.mcp_token where tenant_id = %s",
            (domain.tenant_id,),
        ).fetchone()
    assert row is not None
    assert row[1:] == (token_digest(key), domain.manager.user_id)

    def listed() -> str:
        assert main([*base, "list", "--tenant", str(domain.tenant_id)]) == 0
        return capfd.readouterr().out

    shown = listed()
    assert "действует" in shown and "не использован" in shown and key not in shown
    assert main([*base, "revoke", "--id", str(row[0])]) == 0
    assert "отозван" in listed()
    assert main([*base, "revoke", "--id", str(row[0])]) == 78


def test_a_key_is_refused_to_nobody_and_forever(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    domain: Contour,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Чужой почте, уволенному и учётке без пароля ключа нет; бессрочного ключа нет никому."""
    base = ["--database-url", migrated_db, "mcp", "issue", "--tenant", str(domain.tenant_id)]
    person = ["--email", domain.manager.email, "--name", "x"]
    assert main([*base, "--email", "nobody@example.test", "--name", "x"]) == 78
    assert main([*base, *person, "--days", "0"]) == 78
    assert main([*base, *person, "--days", "3650"]) == 78
    owner.execute(
        "update app.app_user set password_hash = null where id = %s", (domain.manager.user_id,)
    )
    assert main([*base, *person]) == 78
    count = owner.execute(
        "select count(*) from app.mcp_token where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert count == (0,)
    assert "corecrm_mcp_" not in capfd.readouterr().out


def test_the_process_facing_outside_cannot_make_itself_a_key(
    app_role_url: str, domain: Contour
) -> None:
    """Прикладной роли не выданы ни выпуск, ни отзыв, ни продление."""
    for statement in (
        "insert into app.mcp_token (id, tenant_id, user_id, name, token_hash, expires_at)"
        " values (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'x', 'x', now())",
        "update app.mcp_token set expires_at = now() + interval '9 years'",
        "update app.mcp_token set revoked_at = null",
        "delete from app.mcp_token",
    ):
        with (
            psycopg.connect(app_role_url) as conn,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            conn.execute(statement)  # type: ignore[arg-type]
