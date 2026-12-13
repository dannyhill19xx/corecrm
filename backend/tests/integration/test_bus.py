"""Шина команд — единственный путь записи, и это проверяется, а не декларируется.

Все тесты идут через настоящее ASGI-приложение и настоящий PostgreSQL: HTTP,
cookie, RLS, ``SECURITY DEFINER``-функция ``app.begin_action`` и generic-триггер
``audit.log_change`` участвуют целиком. Проверять шину на моках бессмысленно —
ровно те свойства, ради которых она так устроена (журнал, который приложение не
может подделать; откат транзакции, уносящий и запись журнала; идемпотентность
ограничением, а не проверкой), живут в базе.

**Почему тесты чистят домен сами.** Фикстура ``contour`` из ``test_auth``
удаляет пользователей тенанта, а ``public.client`` ссылается на них композитным
внешним ключом. Значит клиенты обязаны исчезнуть раньше — и вместе с ними лента,
которая append-only и удаляется только с временно выключенным триггером. Это тот
же приём, который Pitfall 4 предписывает загрузчику сида: выключить триггер на
время служебной операции, а не ослабить его.
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.domain.access import Role
from tests.integration import test_auth

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Таблицы домена, которые тест обязан убрать за собой, в порядке зависимостей.
DOMAIN_TABLES = (
    # Фрагменты идут первыми: внешнего ключа на источник у них нет (ревизия
    # `0003` — новая версия нарезки кладётся РЯДОМ со старой), но ключ на
    # `app.tenant` есть, и оставленная строка не даёт разобрать контур.
    "public.content_span",
    "public.note",
    # Почтовые таблицы (ревизия 0013, план 03-02) — РАНЬШЕ interaction:
    # app.mail_message ссылается на него композитным ключом, и уборка домена
    # без этой пятёрки падала бы ForeignKeyViolation у каждого ingest-узла.
    # Порядок внутри пятёрки задан ссылками: triage_item → mail_message →
    # (noise_rule, mailbox); mail_cursor → mailbox. Тот же порядок, что в
    # продуктовом WIPE_ORDER (seed/loader.py).
    "app.triage_item",
    "app.mail_message",
    "app.mail_cursor",
    "app.noise_rule",
    "app.mailbox",
    # Мессенджерные таблицы (ревизии 0026 и 0027, планы 07-01 и 07-06) — по той
    # же причине и в том же месте, что почтовые: `app.messenger_message` и
    # `app.outbound_message` ссылаются на `public.interaction` композитным
    # ключом, и уборка домена без них падает ForeignKeyViolation у КАЖДОГО узла,
    # который завёл сессию канала. Найдено первым же таким узлом (план 07-06):
    # продуктовый `WIPE_ORDER` (seed/loader.py) обе таблицы знал, а помощник
    # тестов — нет, и разошлись эти два списка молча.
    "app.messenger_message",
    "app.outbound_message",
    # Документные таблицы (ревизия 0028, план 08-03) — по той же причине и в
    # том же месте: `app.document` ссылается на `public.interaction` и на
    # `public.client` композитными ключами. Второй раз подряд подтверждается
    # то же наблюдение, что и у мессенджера: продуктовый `WIPE_ORDER` знает про
    # таблицу, а помощник тестов — нет, и списки расходятся МОЛЧА, до первого
    # узла, который завёл документ. `app.document_page` стоит явно, хотя каскад
    # унёс бы её и сам: симметрия со списком сида дороже одной строки.
    "app.document_page",
    "app.document",
    # Телефонные таблицы (ревизия 0031, план 09-06) — ТРЕТИЙ раз подряд то же
    # наблюдение: продуктовый `WIPE_ORDER` (seed/loader.py) знает про них с того
    # же дня, помощник тестов — нет, и списки расходятся МОЛЧА, до первого узла,
    # который завёл звонок. `app.call` ссылается на `public.interaction` и на
    # `public.client` композитными ключами, значит обязана уйти раньше обеих;
    # `app.call_reply` и `app.call_transcript` стоят явно, хотя каскад от звонка
    # унёс бы их и сам, — симметрия со списком сида дороже двух строк.
    #
    # `app.telephony_config` здесь НЕТ намеренно: она ссылается только на
    # `app.tenant`, домен её не держит, и убирает её уборка КОНТУРА, а не домена.
    "app.call_reply",
    "app.call_transcript",
    "app.call",
    "public.identity",
    "public.interaction",
    # Ход агента (ревизия 0014) ссылается на клиента композитным ключом
    # `(tenant_id, client_id)`, значит обязан уйти раньше клиента. В списке он
    # не «на всякий случай»: узел, оставивший ход, ронял бы уборку СОСЕДНЕГО
    # узла — ForeignKeyViolation на удалении клиента, то есть отказ в чужом
    # файле, объяснимый только чтением этого.
    "app.agent_run",
    # Черновик письма (ревизия 0020) ссылается на клиента И на человека
    # композитными ключами, значит обязан уйти раньше обоих. В списке он не «на
    # всякий случай»: узел, оставивший черновик, ронял бы уборку СОСЕДНЕГО узла
    # — ForeignKeyViolation на удалении клиента, то есть отказ в чужом файле,
    # объяснимый только чтением этого.
    "app.email_draft",
    # Задача (ревизия 0022) ссылается на клиента И на человека композитными
    # ключами, а отметка о напоминании — на задачу. Порядок внутри пары задан
    # этим ключом; обе обязаны уйти раньше клиента. В списке они не «на всякий
    # случай»: узел, оставивший задачу, ронял бы уборку СОСЕДНЕГО узла —
    # ForeignKeyViolation на удалении клиента, то есть отказ в чужом файле,
    # объяснимый только чтением этого.
    "app.task_reminder",
    "app.task",
    # Кейс оценочного набора (ревизия 0023) ссылается на клиента И на человека
    # композитными ключами, значит обязан уйти раньше обоих. В списке он не «на
    # всякий случай»: узел, оставивший кейс, ронял бы уборку СОСЕДНЕГО узла —
    # ForeignKeyViolation на удалении клиента, то есть отказ в чужом файле,
    # объяснимый только чтением этого. Замерено при исполнении плана 06-12.
    "app.agent_eval_case",
    # Состояние разбора очереди (ревизия 0024) ссылается на человека композитным
    # ключом, значит обязано уйти раньше людей контура. На клиента ссылки нет —
    # пометка адресует ХОД, — но место в списке от этого не «на всякий случай»:
    # узел, оставивший пометку, ронял бы уборку контура ForeignKeyViolation на
    # удалении пользователя, то есть отказ в чужом файле.
    "app.agent_feed_triage",
    # Отклонённая пара (ревизия 0040, план 10-18) ссылается на клиента ДВУМЯ
    # композитными ключами (обе стороны) и на человека третьим, значит обязана
    # уйти раньше всех трёх. В списке она не «на всякий случай»: строка
    # приехала по ИЗМЕРЕННОМУ отказу — узел, отклонивший пару, ронял уборку
    # `domain` с ForeignKeyViolation на `duplicate_dismissal_right_same_tenant_fk`,
    # то есть давал ошибку в teardown чужого файла, объяснимую только чтением
    # этого.
    "app.duplicate_dismissal",
    "public.contact",
    "public.client",
)


def wipe_domain(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Убрать доменные строки тенанта, временно погасив append-only ленты.

    Тот же приём, что предписан загрузчику сида (Pitfall 4): служебная операция
    выключает триггер на время своей работы, а не ослабляет его навсегда.
    """
    conn.execute("alter table public.history_event disable trigger aa_history_event_append_only")
    try:
        conn.execute("delete from public.history_event where tenant_id = %s", (tenant_id,))
    finally:
        conn.execute("alter table public.history_event enable trigger aa_history_event_append_only")
    # Ревизии политики (ревизия 0017) — вторая append-only-таблица контура, и
    # приём тот же. Убрать её обязан ИМЕННО этот помощник, а не фикстура
    # `contour`: та ходит по `WIPE_ORDER` обычными `delete`, и append-only
    # триггер FOR EACH ROW не срабатывает на нуле строк — то есть уборка
    # контура остаётся зелёной ровно потому, что политика уже убрана здесь.
    # Тот же порядок и та же причина, что у ленты выше.
    conn.execute("alter table app.agent_policy disable trigger aa_agent_policy_append_only")
    try:
        conn.execute("delete from app.agent_policy where tenant_id = %s", (tenant_id,))
    finally:
        conn.execute("alter table app.agent_policy enable trigger aa_agent_policy_append_only")
    for table in DOMAIN_TABLES:
        conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.outbox where tenant_id = %s", (tenant_id,))


@pytest.fixture
def domain(contour: Contour, migrated_db: str) -> Iterator[Contour]:
    """Контур, из которого после теста убраны все доменные строки.

    Зависит от ``contour``, поэтому разбирается РАНЬШЕ него: иначе удаление
    пользователей упрётся в композитный внешний ключ клиента.
    """
    yield contour
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        wipe_domain(conn, contour.tenant_id)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им тесты СМОТРЯТ в журнал, а не пишут в него."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


async def send(
    http: AsyncClient, name: str, payload: dict[str, Any], *, key: str | None = None
) -> Any:
    headers = {"Origin": ORIGIN}
    if key is not None:
        headers["Idempotency-Key"] = key
    return await http.post(f"/api/commands/{name}", json=payload, headers=headers)


def seed_client(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Клиент, заведённый МИМО шины — чтобы проверять правку, а не создание."""
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            contour.tenant_id,
            "ООО «Северный Стандарт»",
            "Северный Стандарт",
            "7707083893",
            contour.admin.user_id,
        ),
    )
    return client_id


def seed_agent_user(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Служебная учётка агента в контуре — такая же, какую заводит сид.

    Без пароля и неактивная: войти ею нельзя (``test_agent_identity``). Роль —
    ``agent``, четвёртый код ревизии ``0014``. Учётка нужна не для прав (права
    приезжают в акторе), а для внешних ключей: заметка ссылается на автора,
    а лента — на актора.

    **Функция, а не только фикстура ``test_agent_shadow.agent_user``, потому что
    потребителей стало два.** Полоса shadow сеет учётку соединением
    ``test_bus.owner`` (autocommit), а полоса политики держит под именем
    ``owner`` соединение с откатом — там сеять обязано ДРУГОЕ соединение
    (``journal``), иначе вставка остаётся незакоммиченной и невидимой пулу шины,
    то есть узел падает не на своём предмете, а на внешнем ключе. Тот же приём и
    тот же довод, что у ``canary_irreversible_command``: общая форма живёт в
    одном месте, а фикстур над ней может быть сколько угодно.
    """
    row = conn.execute(
        "select id from app.role where tenant_id = %s and code = %s",
        (contour.tenant_id, Role.AGENT.value),
    ).fetchone()
    assert row is not None, "в контуре нет роли agent — ревизия 0014 не применена"

    agent_id = uuid.uuid4()
    conn.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, role_id, password_hash, manager_id, is_active)"
        " values (%s, %s, %s, %s, %s, null, null, false)",
        (
            agent_id,
            contour.tenant_id,
            f"agent-{contour.tenant_id.hex[:8]}@example.test",
            "Автономный агент",
            row[0],
        ),
    )
    return agent_id


def journal(conn: psycopg.Connection[TupleRow], contour: Contour) -> list[tuple[Any, ...]]:
    """Журнал действий тенанта: то, что видит лента и откат."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, command, outcome, subject_kind, subject_id, actor_id,"
            "       finished_at is not null, idempotency_key, params"
            "  from app.action_log where tenant_id = %s order by id",
            (contour.tenant_id,),
        )
    ]


def count(conn: psycopg.Connection[TupleRow], table: str, tenant_id: uuid.UUID) -> int:
    row = conn.execute(
        f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Успешный путь
# ---------------------------------------------------------------------------


async def test_a_successful_command_writes_one_action_one_feed_row_and_one_event(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Одно действие — одна строка журнала, одна строка ленты, одно событие outbox.

    «Ровно одна» здесь несущее слово: правило «ленту пишет только шина»
    существует затем, чтобы обработчик, написавший свою строку, не дал ДВЕ
    записи об одном действии в главном виджете фазы.
    """
    client_id = seed_client(owner, domain)
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"short_name": "Северный"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "ok"
    assert body["replayed"] is False

    rows = journal(owner, domain)
    assert len(rows) == 1, rows
    action_id, command, outcome, subject_kind, subject_id, actor_id, finished, _, _ = rows[0]
    assert command == "client.update_fields"
    assert outcome == "ok"
    assert subject_kind == "client"
    assert subject_id == client_id
    assert actor_id == domain.admin.user_id
    assert finished is True
    assert body["action_id"] == action_id

    feed = owner.execute(
        "select source_kind, action_id, actor_kind, record_class, tool, client_id"
        "  from public.history_event where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(feed) == 1, f"лента получила {len(feed)} строк вместо одной: {feed}"
    assert feed[0][0] == "action"
    assert feed[0][1] == action_id
    assert feed[0][2] == "human"
    assert feed[0][3] == "observed"
    assert feed[0][4] == "client.update_fields"
    assert feed[0][5] == client_id

    changes = owner.execute(
        "select action_id, changed_cols, before, after from audit.change_log"
        " where tenant_id = %s and table_name = 'public.client' and op = 'U'",
        (domain.tenant_id,),
    ).fetchall()
    assert len(changes) == 1, changes
    assert changes[0][0] == action_id, "before-образ не связан с действием"
    # `changed_cols` — только по существу: `updated_at` меняется при каждой
    # правке, и её попадание сюда давало бы ложный конфликт D-13 при откате
    # любого действия, поверх которого была хоть одна правка.
    assert list(changes[0][1]) == ["short_name"]
    # А в образах она есть: откат обязан уметь восстановить строку целиком.
    assert set(changes[0][2]) == {"short_name", "updated_at"}, changes[0][2]
    assert changes[0][2]["short_name"] == "Северный Стандарт"
    assert changes[0][3]["short_name"] == "Северный"

    events = owner.execute(
        "select subject, payload, published_at from app.outbox where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(events) == 1, events
    assert events[0][0] == "client.update_fields"
    assert events[0][1]["action_id"] == action_id
    assert events[0][2] is None, "релея в фазе 1 нет — published_at обязан быть пуст"


async def test_a_created_client_is_visible_through_the_read_surface(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Команда создания и поверхность чтения говорят об одной и той же записи."""
    client_id = uuid.uuid4()
    await login(client, domain.admin)

    created = await send(
        client,
        "client.create",
        {
            "client_id": str(client_id),
            "legal_name": "ООО «Первый»",
            "short_name": "Первый",
            "inn": "7707083893",
        },
        key=f"create-{client_id}",
    )
    assert created.status_code == 200, created.text

    card = await client.get(f"/api/clients/{client_id}")
    assert card.status_code == 200, card.text
    assert card.json()["short_name"] == "Первый"
    assert card.json()["responsible"]["user_id"] == str(domain.admin.user_id)


async def test_an_archived_client_disappears_from_both_read_surfaces(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``client.delete`` убирает карточку из работы, а не стирает её след.

    Физическое удаление невозможно по конструкции: ``public.history_event``
    ссылается на клиента композитным ключом и одновременно append-only. Поэтому
    команда архивирует запись — это же делает её ``compensatable``, а не
    ``reversible``.
    """
    client_id = seed_client(owner, domain)
    await login(client, domain.admin)

    assert (await client.get(f"/api/clients/{client_id}")).status_code == 200
    deleted = await send(client, "client.delete", {"client_id": str(client_id)})
    assert deleted.status_code == 200, deleted.text

    assert (await client.get(f"/api/clients/{client_id}")).status_code == 404
    listing = await client.get("/api/clients")
    assert listing.status_code == 200
    assert all(item["id"] != str(client_id) for item in listing.json()["items"])

    row = owner.execute(
        "select archived_at is not null from public.client where id = %s", (client_id,)
    ).fetchone()
    assert row is not None, "строка клиента исчезла — след действия оборвался"
    assert row[0] is True


# ---------------------------------------------------------------------------
# Отказ по правам
# ---------------------------------------------------------------------------


async def test_denied_command_leaves_no_domain_change(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Шаг 1 шины — права, и он ДО открытия транзакции.

    Значит отказ не оставляет ни строки журнала, ни строки ленты, ни события:
    проверка, стоящая после начала действия, порождала бы журнал попыток, по
    которому видно, что менеджер пытался сделать и на какой записи.
    """
    client_id = seed_client(owner, domain)
    await login(client, domain.manager)

    denied = await send(client, "client.delete", {"client_id": str(client_id)})
    assert denied.status_code == 403, denied.text
    assert "client:delete" not in denied.text
    assert "capabilit" not in denied.text.lower()

    assert journal(owner, domain) == [], "отказ по правам оставил след в журнале действий"
    assert count(owner, "public.history_event", domain.tenant_id) == 0
    archived = owner.execute(
        "select archived_at from public.client where id = %s", (client_id,)
    ).fetchone()
    assert archived is not None and archived[0] is None, "запись изменилась вопреки отказу"


# ---------------------------------------------------------------------------
# Идемпотентность
# ---------------------------------------------------------------------------


async def test_idempotent_replay_returns_first_outcome(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Повтор с тем же ключом возвращает исход первого вызова и НЕ создаёт второго действия.

    Ловится нарушением уникального индекса, а не проверкой «есть ли уже»:
    «посмотреть, потом вставить» гоночно — две доставки одного сообщения
    проходят проверку одновременно и обе видят «ещё нет».
    """
    client_id = uuid.uuid4()
    payload = {
        "client_id": str(client_id),
        "legal_name": "ООО «Повтор»",
        "short_name": "Повтор",
    }
    key = f"delivery-{client_id}"
    await login(client, domain.admin)

    first = await send(client, "client.create", payload, key=key)
    assert first.status_code == 200, first.text
    second = await send(client, "client.create", payload, key=key)
    assert second.status_code == 200, second.text

    assert second.json()["action_id"] == first.json()["action_id"]
    assert second.json()["outcome"] == first.json()["outcome"] == "ok"
    assert second.json()["replayed"] is True
    assert first.json()["replayed"] is False

    rows = journal(owner, domain)
    assert len(rows) == 1, f"повторная доставка создала второе действие: {rows}"
    assert count(owner, "public.client", domain.tenant_id) == 1


async def test_a_command_that_requires_an_idempotency_key_refuses_without_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``idempotency = "required"`` — это отказ, а не пожелание."""
    await login(client, domain.admin)
    response = await send(
        client,
        "client.create",
        {"client_id": str(uuid.uuid4()), "legal_name": "ООО «Без ключа»", "short_name": "Без"},
    )
    assert response.status_code == 400, response.text
    assert journal(owner, domain) == []
    assert count(owner, "public.client", domain.tenant_id) == 0


# ---------------------------------------------------------------------------
# Падение обработчика
# ---------------------------------------------------------------------------


async def test_failed_handler_rolls_back_everything(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Падение уносит домен, ленту, outbox и before-образы — но не сам факт попытки.

    ``outcome='failed'`` пишется отдельной короткой транзакцией: строка,
    заведённая внутри упавшей, откатывается вместе с ней, и неудачные действия
    исчезли бы из журнала совсем.
    """
    client_id = seed_client(owner, domain)
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"inn": "1234567890"}},
    )
    assert response.status_code == 400, response.text

    unchanged = owner.execute(
        "select inn from public.client where id = %s", (client_id,)
    ).fetchone()
    assert unchanged is not None
    assert unchanged[0] == "7707083893", "домен изменился вопреки откату"

    updates = owner.execute(
        "select count(*) from audit.change_log"
        " where tenant_id = %s and table_name = 'public.client' and op = 'U'",
        (domain.tenant_id,),
    ).fetchone()
    assert updates is not None and updates[0] == 0, "before-образ пережил откат транзакции"

    assert count(owner, "public.history_event", domain.tenant_id) == 0
    assert count(owner, "app.outbox", domain.tenant_id) == 0

    rows = journal(owner, domain)
    assert len(rows) == 1, rows
    assert rows[0][2] == "failed"
    assert rows[0][6] is True, "у неудачного действия не проставлено время завершения"
    assert rows[0][7] is None, (
        "ключ идемпотентности остался за неудачной попыткой — повтор стал бы невозможен"
    )


async def test_the_journal_never_stores_a_secret(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``T-01-08-07``: журнал бессрочный, и значение пароля в нём живёт столько же."""
    client_id = seed_client(owner, domain)
    await login(client, domain.admin)

    await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"password": "очень-секретное-значение"}},
    )

    rows = journal(owner, domain)
    assert len(rows) == 1, rows
    params = rows[0][8]
    assert "очень-секретное-значение" not in str(params), params
    assert params["fields"]["password"] == "«скрыто»", params


# ---------------------------------------------------------------------------
# Второго пути записи не существует
# ---------------------------------------------------------------------------


def source_literals(path: Path) -> list[tuple[int, str]]:
    """Строковые литералы модуля, КРОМЕ докстрок.

    Тот же идиом, что у сканера вокабуляра и гейта ``COUNT(*)``: правило,
    красное на объяснении самого себя, сначала сужают, а потом выключают.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def package_dir(name: str) -> Path:
    return Path(__file__).resolve().parents[2] / "src" / "corecrm" / name


#: Формы пишущего SQL. `update ` с пробелом — чтобы не совпадать со словами
#: вроде `updated_at`, которые встречаются в именах колонок при чтении.
WRITE_SQL = ("insert into", "update ", "delete from")


#: Единственная колонка ленты, которую обработчику разрешено ТРОГАТЬ.
#:
#: Ровно её — и только её — пропускает BEFORE-триггер ревизии ``0003``: отметка
#: «это откатили» это единственное, что может измениться в уже записанном факте.
#: Писателя у неё до плана ``01-14`` не было вовсе, и написать её может только
#: откат: шина не знает, что откатывают, а ставить отметку она обязана была бы
#: для КАЖДОЙ команды, то есть проверять «а не откат ли это» по имени — то самое
#: знание команды внутри шины, от которого правило и защищает.
FEED_UNDO_MARK = "undone_by_action_id"


def test_no_handler_writes_the_feed_directly() -> None:
    """Писатель ленты ровно один — шина. Обработчик её не пишет никогда.

    Без этого правила команда с собственной записью в ленту (заметка — первый
    кандидат) даёт ДВЕ строки об одном действии в главном виджете фазы. В фазе 6
    тот же виджет становится лентой действий агента, где двоение особенно
    дорого: перестаёт быть понятно, сколько раз агент что-то сделал.

    **Исключение ровно одно и оно узкое** (план ``01-14``): ``UPDATE``, ставящий
    отметку :data:`FEED_UNDO_MARK`. Правило запрещает обработчику СОЗДАВАТЬ
    строку ленты; отметка «откатано» строку не создаёт и не меняет ни одного
    записанного факта — BEFORE-триггер ревизии ``0003`` не пропустил бы ничего
    другого. ``insert`` и ``delete`` остаются запрещёнными безусловно, поэтому
    расширить исключение молча нельзя: любой другой SQL по ленте снова красный.
    """
    modules = sorted(package_dir("app").joinpath("commands").glob("*.py"))
    assert modules, "модулей команд не найдено — проверка была бы вакуумной"
    offenders = [
        f"{path.name}:{line}: {literal.strip()[:90]}"
        for path in modules
        for line, literal in source_literals(path)
        if "history_event" in literal
        and not (
            FEED_UNDO_MARK in literal
            and "insert" not in literal.lower()
            and "delete" not in literal.lower()
        )
    ]
    assert offenders == [], "обработчик команды обращается к ленте напрямую:\n  " + "\n  ".join(
        offenders
    )


def test_the_feed_gate_still_catches_a_handler_that_writes_a_row() -> None:
    """Канарейка: сужение правила не должно превратить его в отсутствие правила.

    Проверяется на трёх формах сразу — вставка строки, удаление строки и правка
    произвольной колонки. Все три обязаны остаться нарушением; проходит только
    отметка отката.
    """

    def caught(literal: str) -> bool:
        return "history_event" in literal and not (
            FEED_UNDO_MARK in literal
            and "insert" not in literal.lower()
            and "delete" not in literal.lower()
        )

    assert caught("insert into public.history_event (id, tenant_id) values (%s, %s)")
    assert caught("delete from public.history_event where id = %s")
    assert caught("update public.history_event set title = %s where id = %s")
    assert caught("insert into public.history_event (undone_by_action_id) values (%s)"), (
        "вставка не перестаёт быть вставкой оттого, что в ней названа разрешённая колонка"
    )
    assert not caught(
        "update public.history_event set undone_by_action_id = %s where action_id = %s"
    )


def test_the_api_layer_contains_no_write_sql() -> None:
    """В ``corecrm.api`` нет ни одного пишущего запроса — второго пути записи нет.

    Контракт ``import-linter`` закрывает импорт репозиториев, этот гейт —
    попытку обойтись без них, написав SQL прямо в роутере.
    """
    modules = sorted(package_dir("api").rglob("*.py"))
    assert modules, "модулей API не найдено — проверка была бы вакуумной"
    offenders = [
        f"{path.name}:{line}: {literal.strip()[:90]}"
        for path in modules
        for line, literal in source_literals(path)
        if any(pattern in literal.lower() for pattern in WRITE_SQL)
    ]
    assert offenders == [], "пишущий SQL в слое API:\n  " + "\n  ".join(offenders)


def test_the_write_sql_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        '"""Докстрока со словами insert into — не нарушение."""\n'
        'SQL = "insert into public.client (id) values (%s)"\n',
        encoding="utf-8",
    )
    hits = [
        line
        for line, value in source_literals(probe)
        if any(pattern in value.lower() for pattern in WRITE_SQL)
    ]
    assert hits == [2], f"гейт не отличает литерал от докстроки: {hits}"
