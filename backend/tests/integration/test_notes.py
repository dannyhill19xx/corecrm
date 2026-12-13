"""CLIENT-09: заметка человека — обычная запись истории класса ``observed``.

Заметка проверяется целиком через шину и через ленту, а не через таблицу
``public.note``: требование фазы — «написал заметку, она появилась в истории», и
строка в таблице этого не доказывает. Именно на этом пути живут два свойства,
ради которых заметка вообще сделана командой, а не своим эндпоинтом:

* **ровно одна** строка ленты на одну заметку (шина — единственный писатель);
* заметка и её запись в ленте создаются **одной транзакцией**.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.commands import load_all
from corecrm.app.commands.client_add_note import EMPTY_NOTE, FEED_TITLE
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

NOTE_TEXT = (
    "Созвонились по срокам этапа 2. Заказчик просит сдвинуть приёмку на две недели, "
    "готовы подписать допсоглашение."
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


async def _add_note(http: AsyncClient, client_id: uuid.UUID, body: str = NOTE_TEXT) -> Any:
    return await send(
        http,
        "client.add_note",
        {"client_id": str(client_id), "body": body},
        key=f"note-{uuid.uuid4()}",
    )


async def _feed(http: AsyncClient, client_id: uuid.UUID) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _count(conn: psycopg.Connection[TupleRow], table: str, tenant_id: uuid.UUID) -> int:
    row = conn.execute(
        f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Заметка попадает в ленту как наблюдение с автором-человеком
# ---------------------------------------------------------------------------


async def test_a_note_appears_in_the_feed_as_an_observation(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка `CLIENT-09`: написал заметку — она в истории, помечена наблюдением."""
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    written = await _add_note(client, client_id)
    assert written.status_code == 200, written.text
    assert written.json()["outcome"] == "ok"

    page = await _feed(client, client_id)
    assert len(page["items"]) == 1, page
    item = page["items"][0]

    assert item["record_class"] == "observed"
    assert item["source_kind"] == "note"
    assert item["actor"]["kind"] == "human"
    assert item["actor"]["name"] == "Человек admin"
    assert item["title"] == FEED_TITLE
    assert item["body"] == NOTE_TEXT
    assert item["tool"] == "client.add_note"
    assert item["action_id"] == written.json()["action_id"]
    assert item["reversibility"] == "reversible"

    stored = owner.execute(
        "select body, record_class, author_user_id from public.note where client_id = %s",
        (client_id,),
    ).fetchall()
    assert len(stored) == 1, stored
    assert stored[0][0] == NOTE_TEXT
    assert stored[0][1] == "observed"
    assert stored[0][2] == domain.admin.user_id, (
        "автор заметки не человек: класс observed без автора-человека — это уже derived"
    )


async def test_note_produces_exactly_one_feed_row(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Одна заметка — **ровно одна** строка ленты с ``source_kind='note'``.

    Правило «ленту пишет только шина» существует ради этого узла: обработчик,
    написавший свою строку, дал бы ДВЕ записи об одном действии в главном виджете
    фазы. В фазе 6 тот же виджет становится лентой действий агента, где двоение
    особенно дорого — перестаёт быть понятно, сколько раз агент что-то сделал.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    assert (await _add_note(client, client_id)).status_code == 200

    rows = owner.execute(
        "select source_kind, count(*) from public.history_event"
        " where tenant_id = %s and client_id = %s group by source_kind",
        (domain.tenant_id, client_id),
    ).fetchall()
    assert rows == [("note", 1)], rows


async def test_the_note_leaves_an_action_in_the_journal(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Рядом с заметкой — строка ``action_log`` с ``command='client.add_note'``."""
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    written = await _add_note(client, client_id)
    assert written.status_code == 200, written.text

    rows = test_bus.journal(owner, domain)
    assert len(rows) == 1, rows
    action_id, command, outcome, subject_kind, subject_id, actor_id, finished, key, params = rows[0]
    assert command == "client.add_note"
    assert outcome == "ok"
    assert subject_kind == "client"
    assert subject_id == client_id
    assert actor_id == domain.admin.user_id
    assert finished is True
    assert key is not None, "команда объявлена идемпотентной, а ключ не закрепился"
    assert action_id == written.json()["action_id"]
    assert params["body"] == NOTE_TEXT


# ---------------------------------------------------------------------------
# Одна транзакция: падение после вставки заметки не оставляет ничего
# ---------------------------------------------------------------------------


async def test_a_failure_after_the_note_leaves_nothing_behind(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Заметка и её строка ленты создаются ОДНОЙ транзакцией.

    Падение подсаживается в шаг, идущий ПОСЛЕ обработчика (публикация события),
    то есть в момент, когда строка ``public.note`` уже вставлена, а строка ленты
    ещё нет. Если бы транзакция была не одна, в базе осталась бы заметка,
    которой нет в истории, — то есть запись, о которой лента молчит.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    async def explode(*_: object, **__: object) -> None:
        raise RuntimeError("подсаженный отказ после вставки заметки")

    monkeypatch.setattr("corecrm.app.bus.publish", explode)

    # Отказ намеренно НЕ доменный: доменный шина перевела бы в 400, и тест
    # проверял бы обработку ошибки, а не откат транзакции. Здесь исключение
    # проходит насквозь — ровно как повреждение соединения в поставке.
    with pytest.raises(RuntimeError):
        await _add_note(client, client_id)

    assert _count(owner, "public.note", domain.tenant_id) == 0
    assert _count(owner, "public.history_event", domain.tenant_id) == 0
    assert _count(owner, "app.outbox", domain.tenant_id) == 0

    # Сам факт неудачной попытки при этом сохранён: он пишется отдельной
    # короткой транзакцией и НЕ закрепляет за собой ключ идемпотентности.
    rows = test_bus.journal(owner, domain)
    assert len(rows) == 1, rows
    assert rows[0][1] == "client.add_note"
    assert rows[0][2] == "failed"
    assert rows[0][7] is None


# ---------------------------------------------------------------------------
# Границы: права, видимость, пустой текст
# ---------------------------------------------------------------------------


async def test_a_note_on_an_invisible_client_answers_like_a_missing_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Менеджеру карточка администратора не видна — и заметку он к ней не припишет.

    Ответ совпадает с ответом на несуществующий идентификатор: различить их и
    означало бы сообщить, что запись существует (D-18, правило 4).
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.manager)

    hidden = await _add_note(client, client_id)
    missing = await _add_note(client, uuid.uuid4())

    assert hidden.status_code == 404, hidden.text
    assert hidden.status_code == missing.status_code
    assert hidden.json() == missing.json()
    assert _count(owner, "public.note", domain.tenant_id) == 0


async def test_a_blank_note_is_refused(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Заметка из одних пробелов — это шум в бессрочной ленте, а не запись.

    ``min_length`` модели такую строку пропускает: она непустая. Поэтому отказ
    доменный, и он называет причину.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    response = await _add_note(client, client_id, body="   \n  ")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == EMPTY_NOTE
    assert _count(owner, "public.note", domain.tenant_id) == 0
    assert _count(owner, "public.history_event", domain.tenant_id) == 0


async def test_the_command_is_declared_on_both_surfaces() -> None:
    """``client.add_note`` объявлена и человеку, и агенту — сейчас, а не в фазе 6.

    Реестр команд — это одновременно HTTP-контракт и tool-схема. Добавить
    поверхность позже означает поменять реестр, схему агента и её тест разом;
    объявить сейчас — ничего не стоит, потому что право ``note:create`` у агента
    появится вместе с его актором.
    """
    command = load_all()["client.add_note"]
    assert command.Meta.surfaces == frozenset({"api", "agent"})
    assert command.Meta.capability == "note:create"
    assert str(command.Meta.reversibility) == "reversible"
    assert command.Meta.idempotency == "required"
    assert command.Meta.feed.source_kind == "note"
    assert str(command.Meta.feed.record_class) == "observed"
