"""Сквозная доставка события: app.outbox → релей → NATS JetStream (план 03-11).

Против НАСТОЯЩЕГО JetStream (фикстура ``nats_js``: внешний контур или
testcontainers) и настоящего Postgres: релей — кросс-тенантный процесс, и его
предмет — ровно граница, которую моками не проверить (Pitfall 6: «релей
работает, published_at пуст»).

Что доказывается:

* claim → publish → mark одним проходом: сообщение лежит в стриме с
  ``Nats-Msg-Id=outbox-{id}``, ``published_at`` проставлен;
* at-least-once с СЕРВЕРНЫМ дедупом: краш между publish и mark даёт повторную
  публикацию, которую JetStream гасит на окне ``duplicate_window`` — в стриме
  ОДНО сообщение (falsifiable-половина: без заголовка сообщений было бы два);
* per-tenant subject prefix: строки двух тенантов уходят в СВОИ subject'ы
  (T-03-11-01 — консюмер скоупит tenant_id из subject);
* Pitfall 10: дофазовые строки (subject = имя команды) публикуются честно и
  без переписывания — фильтрует консюмер (03-08, filter_subject), не релей;
* паритет StreamConfig с worker/events.py — source-level узел БЕЗ контейнера
  (маркер ``db`` у него не стоит намеренно): два дерева не импортируют друг
  друга (D-16), расхождение литералов обязано красить узел, а не расползаться.

Маркер ``db`` стоит на узлах, а не на файле: четырём узлам нужен живой
Postgres, узлу паритета — только два файла исходников.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import nats
import psycopg
import pytest
from nats.js import JetStreamContext
from psycopg import AsyncConnection
from psycopg.rows import TupleRow

from corecrm.adapters import nats_relay
from corecrm.app.outbox import publish as outbox_publish
from corecrm.domain.ids import TenantId
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.slow]

_REPO_ROOT = Path(__file__).resolve().parents[3]

#: Файлы, чьи StreamConfig-литералы обязаны совпадать (докстрока модуля).
_RELAY_SOURCE = _REPO_ROOT / "backend" / "src" / "corecrm" / "adapters" / "nats_relay.py"
_WORKER_SOURCE = _REPO_ROOT / "worker" / "src" / "corecrm_worker" / "events.py"


# ---------------------------------------------------------------------------
# Фикстуры: владелец, соединение роли приложения (async), два тенанта
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем — создание тенантов, сверка published_at."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def clean_outbox(owner: psycopg.Connection[TupleRow]) -> None:
    """Сценарий начинает с пустой ОЧЕРЕДИ: накопленное соседями — published.

    Соседние узлы сессии (ingest, email.send, команды) честно оставляют в
    ``app.outbox`` незапомеченные строки, а claim отдаёт ВСЁ незапомеченное
    в порядке id — с batch=1 первый проход вернул бы чужую строку, а счёт
    сообщений стрима считал бы соседей. Пометка тестовой уборкой — изоляция
    сценария на общей session-БД (та же роль, что purge_stream ниже), а НЕ
    ревизия продуктового решения Pitfall 10: продуктовый релей ничего задним
    числом не помечает.
    """
    owner.execute("update app.outbox set published_at = now() where published_at is null")


@pytest.fixture
async def relay_conn(migrated_db: str, app_role: str) -> AsyncIterator[AsyncConnection[TupleRow]]:
    """Async-соединение ролью ПРИЛОЖЕНИЯ — то, чем ходит настоящий релей.

    Autocommit, как у процесса: у каждой definer-двери своя транзакция.
    Tenant-GUC на нём НЕ ставится для claim/mark (дверь и есть видимость);
    для вставки события хелпер ниже открывает явную транзакцию с GUC — тот же
    контраст, что в проде между релеем и обработчиком команды.
    """
    password = f"relay{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    conn: AsyncConnection[TupleRow] = await AsyncConnection.connect(
        f"{scheme}://{APP_ROLE}:{password}@{host_and_db}", autocommit=True
    )
    yield conn
    await conn.close()


@pytest.fixture
def two_tenants(
    owner: psycopg.Connection[TupleRow],
) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта; уборка — их строки очереди и сами тенанты."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"r-{tenant_id.hex[:12]}", "Узел релея"),
        )
    yield pair
    owner.execute("delete from app.outbox where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


# ---------------------------------------------------------------------------
# Хелперы: JetStream на сценарий, событие через app/outbox.publish под тенантом
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _jetstream(url: str) -> AsyncIterator[JetStreamContext]:
    """Клиент + стрим (той же ensure_stream, что у релея) + purge на входе.

    Purge — изоляция сценариев на session-scope сервере (прецедент
    worker/tests/test_events.py): счёт сообщений стрима обязан считать только
    свои. Дедуп-состояние purge не трогает, но и не нужно: id строк outbox
    монотонны, коллизий Nats-Msg-Id между узлами не бывает по построению.
    """
    nc = await nats.connect(url)
    try:
        js = nc.jetstream()
        await nats_relay.ensure_stream(js)
        await js.purge_stream(nats_relay.STREAM_NAME)
        yield js
    finally:
        await nc.close()


async def _publish_event(
    conn: AsyncConnection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    subject: str,
    payload: dict[str, Any],
) -> int:
    """Строка очереди ЧЕРЕЗ app/outbox.publish под tenant-GUC. Возвращает id.

    Тот же путь, что у обработчиков команд и цепочки CHAN-01: явная
    транзакция, ``set_config(..., true)``, публикация в той же транзакции.
    """
    async with conn.transaction():
        await conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        await outbox_publish(conn, tenant=TenantId(tenant_id), subject=subject, payload=payload)
        cursor = await conn.execute(
            "select max(id) from app.outbox where tenant_id = %s", (tenant_id,)
        )
        row = await cursor.fetchone()
    assert row is not None and row[0] is not None
    return int(row[0])


def _published_at_is_set(owner: psycopg.Connection[TupleRow], row_id: int) -> bool:
    row = owner.execute(
        "select published_at is not null from app.outbox where id = %s", (row_id,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_claim_publish_mark_roundtrip(
    nats_js: str,
    relay_conn: AsyncConnection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    clean_outbox: None,
) -> None:
    """Один проход релея: строка доезжает до стрима, published_at проставлен.

    Заголовок сверяется буквально (``Nats-Msg-Id=outbox-{id}``): он — весь
    механизм дедупа, и молча потерянный заголовок оставил бы at-least-once
    без второй половины.
    """
    tenant_a, _ = two_tenants
    payload = {"interaction_id": str(uuid.uuid4()), "client_id": str(uuid.uuid4())}
    row_id = await _publish_event(
        relay_conn, tenant_a, subject="interaction.created", payload=payload
    )
    assert not _published_at_is_set(owner, row_id)

    async with _jetstream(nats_js) as js:
        assert await nats_relay.relay_pass(relay_conn, js, batch=1) == 1
        msg = await js.get_last_msg(
            nats_relay.STREAM_NAME,
            f"corecrm.{tenant_a}.events.interaction.created",
        )
        assert msg.headers is not None
        assert msg.headers[nats_relay.MSG_ID_HEADER] == f"outbox-{row_id}"
        assert msg.data is not None
        assert json.loads(msg.data.decode("utf-8")) == payload

    assert _published_at_is_set(owner, row_id)


@pytest.mark.db
async def test_republish_is_deduplicated(
    nats_js: str,
    relay_conn: AsyncConnection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    clean_outbox: None,
) -> None:
    """Краш между publish и mark: повторная публикация есть, второго сообщения нет.

    Имитация краша — владелец возвращает строке ``published_at IS NULL``:
    ровно состояние процесса, убитого после ``js.publish`` и до mark. Второй
    проход обязан опубликовать строку ПОВТОРНО (вернуть 1 — релей честен), а
    сервер обязан погасить дубль по ``Nats-Msg-Id`` — сообщений в стриме одно.
    """
    tenant_a, _ = two_tenants
    row_id = await _publish_event(
        relay_conn, tenant_a, subject="interaction.created", payload={"n": 1}
    )

    async with _jetstream(nats_js) as js:
        assert await nats_relay.relay_pass(relay_conn, js, batch=10) == 1
        owner.execute("update app.outbox set published_at = null where id = %s", (row_id,))
        # Повторная публикация происходит (1, не 0) — и НЕ добавляет сообщения.
        assert await nats_relay.relay_pass(relay_conn, js, batch=10) == 1
        info = await js.stream_info(nats_relay.STREAM_NAME)
        assert info.state.messages == 1, (
            f"дедуп не сработал: в стриме {info.state.messages} сообщений"
        )

    assert _published_at_is_set(owner, row_id)


@pytest.mark.db
async def test_two_tenants_two_subjects(
    nats_js: str,
    relay_conn: AsyncConnection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    clean_outbox: None,
) -> None:
    """Per-tenant prefix: строки двух тенантов уходят каждая в СВОЙ subject.

    Это исполнение T-03-11-01: консюмер (03-08) берёт tenant_id из
    subject-сегмента, и перепутанный префикс пересобрал бы индекс не тому
    тенанту — молча.
    """
    tenant_a, tenant_b = two_tenants
    id_a = await _publish_event(
        relay_conn, tenant_a, subject="interaction.created", payload={"who": "a"}
    )
    id_b = await _publish_event(
        relay_conn, tenant_b, subject="interaction.created", payload={"who": "b"}
    )

    async with _jetstream(nats_js) as js:
        assert await nats_relay.relay_pass(relay_conn, js, batch=10) == 2
        msg_a = await js.get_last_msg(
            nats_relay.STREAM_NAME, f"corecrm.{tenant_a}.events.interaction.created"
        )
        msg_b = await js.get_last_msg(
            nats_relay.STREAM_NAME, f"corecrm.{tenant_b}.events.interaction.created"
        )
        assert msg_a.headers is not None and msg_b.headers is not None
        assert msg_a.headers[nats_relay.MSG_ID_HEADER] == f"outbox-{id_a}"
        assert msg_b.headers[nats_relay.MSG_ID_HEADER] == f"outbox-{id_b}"
        assert msg_a.data is not None and msg_b.data is not None
        assert json.loads(msg_a.data.decode("utf-8")) == {"who": "a"}
        assert json.loads(msg_b.data.decode("utf-8")) == {"who": "b"}


@pytest.mark.db
async def test_prephase_rows_published_untouched(
    nats_js: str,
    relay_conn: AsyncConnection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    clean_outbox: None,
) -> None:
    """Pitfall 10: дофазовая строка (subject = имя команды) публикуется как есть.

    Ничего не переписывается задним числом: subject и payload доезжают до
    стрима буквально, а то, что консюмер индексации её НЕ читает, — предмет
    его собственного узла (worker/tests/test_events.py: filter_subject держит
    сервер). Здесь проверяется только публикация без переписывания.
    """
    tenant_a, _ = two_tenants
    payload = {"title": "приёмка до 30 апреля"}  # дофазовая форма — payload команды
    row_id = await _publish_event(relay_conn, tenant_a, subject="client.add_note", payload=payload)

    async with _jetstream(nats_js) as js:
        assert await nats_relay.relay_pass(relay_conn, js, batch=10) == 1
        msg = await js.get_last_msg(
            nats_relay.STREAM_NAME, f"corecrm.{tenant_a}.events.client.add_note"
        )
        assert msg.headers is not None
        assert msg.headers[nats_relay.MSG_ID_HEADER] == f"outbox-{row_id}"
        assert msg.data is not None
        assert json.loads(msg.data.decode("utf-8")) == payload

    assert _published_at_is_set(owner, row_id)


def test_stream_config_parity_with_worker() -> None:
    """StreamConfig релея и воркера — одни литералы (W6 ревизии, source-level).

    backend и worker живут в разных venv и не импортируют друг друга (D-16),
    поэтому паритет проверяется по ИСХОДНИКАМ обоих модулей: regex по
    объявлениям констант. Расхождение конфига стрима — красный узел, а не
    молчаливое расползание (в рантайме оно выглядело бы ошибкой JetStream у
    того, кто поднялся вторым, — то есть зависело бы от порядка старта).
    """
    relay_src = _RELAY_SOURCE.read_text("utf-8")
    worker_src = _WORKER_SOURCE.read_text("utf-8")

    def declared(source: str, name: str, where: Path) -> str:
        found = re.search(rf"^{name}: Final = (.+)$", source, re.MULTILINE)
        assert found is not None, f"константа {name} не найдена в {where}"
        return found.group(1).strip()

    for name, expected in (
        ("STREAM_NAME", '"CORECRM"'),
        ("STREAM_SUBJECTS", '"corecrm.*.events.>"'),
        ("DUPLICATE_WINDOW_SECONDS", "120"),
    ):
        relay_value = declared(relay_src, name, _RELAY_SOURCE)
        worker_value = declared(worker_src, name, _WORKER_SOURCE)
        assert relay_value == worker_value == expected, (
            f"{name}: релей {relay_value!r}, воркер {worker_value!r}, ожидалось {expected!r}"
        )
