"""Триггер хода агента: происхождение события, второй консюмер, предел глубины.

Полоса закрывает три требования и держит их РАЗНЫМИ рубежами, а не одним:

* **AGENT-11 (половина издателя).** Событие ``interaction.created`` до этой
  фазы несло ровно ``{interaction_id, client_id, action_id}`` — ни актора, ни
  глубины. Узлы ниже утверждают оба поля ПО СОДЕРЖИМОМУ опубликованного
  события, а не ``grep``'ом по исходнику: поле, потерянное при рефакторинге
  публикации, обязано красить узел, а не «остаться в коде».
* **Индексный консюмер расширением не задет.** Утверждение проверяется, а не
  предполагается, и проверяется БЕЗ импорта воркера (``D-16``: два дерева не
  ставятся в одно окружение): набор ключей, которые читает
  ``worker/events.py``, вынимается из ЕГО исходника и сверяется с ключами
  настоящего опубликованного payload'а. Переименование ``client_id`` у
  издателя красит узел — это и есть срыв, названный планом.
* **AGENT-07 и вторая половина AGENT-10.** Второй durable-консюмер на том же
  стриме: ход запускается событием, повторная доставка второго хода не даёт,
  ``ack`` уходит ПОСЛЕ коммита хода, а ``ack_wait`` больше бюджета хода —
  иначе переотправка приходит посреди живого хода и подтверждает сообщение за
  оригинал (T-05-09-06).

**Почему предел глубины доказывается подложенным событием.** В фазе 5 агент
ничего не пишет, значит настоящего агентского события не бывает и гейту нечего
ловить. Гейт, которому нечего ловить, неотличим от выключенного — поэтому
событие с ``actor_kind='agent'`` и ``depth=2`` публикуется в узле напрямую, тем
же способом, каким предикат ``irreversible`` доказывается канарейкой.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any, cast

import nats
import psycopg
import pytest
from nats.js import JetStreamContext
from psycopg.rows import TupleRow

from corecrm.adapters import agent_consumer, nats_relay
from corecrm.adapters.agent_consumer import DepsFn
from corecrm.adapters.db.uow import Database
from corecrm.app.agent.budget import RunBudget
from corecrm.app.agent.loop import AgentDeps, Outcome, Trigger
from corecrm.app.bus import CommandBus
from corecrm.app.commands.triage_attach import TriageAttach
from corecrm.app.defaults import capabilities_of
from corecrm.app.mail.ingest import (
    INTERACTION_CREATED,
    PAYLOAD_ACTOR_KIND,
    PAYLOAD_DEPTH,
    EventOrigin,
    IdentityMatch,
    process_one,
)
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_agent_run, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user

pytestmark = [pytest.mark.slow, pytest.mark.db]

_REPO_ROOT = Path(__file__).resolve().parents[3]

#: Исходник индексного консюмера. Читается ТЕКСТОМ, а не импортом: backend и
#: worker живут в разных окружениях и не импортируют друг друга (``D-16``) —
#: тот же приём, которым держится ``test_stream_config_parity_with_worker``.
_WORKER_SOURCE = _REPO_ROOT / "worker" / "src" / "corecrm_worker" / "events.py"

#: Адрес отправителя писем полосы. Один на файл: узлы различаются происхождением
#: события, а не корреспондентом.
_SENDER = "zakupki@severstandard.example"
_CRM_ADDR = "crm@example.test"


# ---------------------------------------------------------------------------
# Контур писем: ящик и письмо. Dovecot здесь НЕ нужен — предмет полосы не
# протокол, а payload события, и цепочка CHAN-01 зовётся напрямую.
# ---------------------------------------------------------------------------


@pytest.fixture
def mailbox_id(owner: psycopg.Connection[TupleRow], domain: Contour, tmp_path: Path) -> uuid.UUID:
    """Строка ``app.mailbox`` под внешний ключ письма — путь онбординга.

    Заводится ролью-владельцем (у приложения на ``app.mailbox`` только select,
    ревизия 0013). IMAP-координаты фиктивные намеренно: ни один узел этой
    полосы по ним не ходит.

    Своей уборки у фикстуры НЕТ намеренно: ящик убирает ``wipe_domain`` вместе
    с письмами, и в правильном порядке (``mail_message`` раньше ``mailbox``).
    Удаление здесь шло бы РАНЬШЕ него — фикстура разбирается прежде ``domain``
    — и упиралось бы во внешний ключ письма.
    """
    box_id = uuid.uuid4()
    secret = tmp_path / "mail_password"
    secret.write_text("не-используется", encoding="utf-8")
    owner.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        "  smtp_port, address, username, password_file, folders)"
        " values (%s, %s, 'imap.invalid', 143, 'unencrypted', 'smtp.invalid',"
        "         1025, %s, %s, %s, %s)",
        (box_id, domain.tenant_id, _CRM_ADDR, f"box-{box_id.hex[:8]}", str(secret), ["INBOX"]),
    )
    return box_id


def _letter(msgid: str, *, subject: str = "Сроки приёмки этапа 2") -> bytes:
    """Входящее письмо клиента — то, с чего начинается ход агента."""
    message = EmailMessage()
    message["Message-ID"] = msgid
    message["From"] = _SENDER
    message["To"] = _CRM_ADDR
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now(UTC) - timedelta(minutes=5))
    message.set_content("Готовы сдвинуть приёмку на две недели и подписать допсоглашение.")
    return bytes(message)


def _actor(contour: Contour, *, kind: str = "human", depth: int = 0) -> Actor:
    """Актор транзакции. ``kind``/``depth`` — ровно то, что едет в payload."""
    return Actor(
        kind=kind,  # type: ignore[arg-type]
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
        depth=depth,
    )


def events(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[dict[str, object]]:
    """Payload'ы событий ``interaction.created`` этого тенанта, по порядку.

    Читается ОЧЕРЕДЬ, а не аргумент вызова: предмет узлов — что уедет в
    JetStream, а не что передали функции публикации.
    """
    return [
        json.loads(row[0]) if isinstance(row[0], str) else dict(row[0])
        for row in conn.execute(
            "select payload from app.outbox where tenant_id = %s and subject = %s order by id",
            (tenant_id, INTERACTION_CREATED),
        )
    ]


async def _receive_letter(
    database: Database,
    contour: Contour,
    mailbox_id: uuid.UUID,
    client_id: uuid.UUID,
    *,
    origin: EventOrigin | None = None,
    msgid: str = "<origin-one@example.test>",
) -> uuid.UUID | None:
    """Письмо известного клиента через настоящую цепочку CHAN-01.

    ``origin=None`` — приём канала: у него инициатора нет, и умолчание издателя
    обязано быть системным. Переданный ``origin`` — путь ``email.send`` и
    (с фазы 6) действие агента.
    """
    actor = _actor(contour)
    async with database.unit_of_work(actor) as uow:
        extra = {} if origin is None else {"origin": origin}
        recorded = await process_one(
            uow,
            tenant_id=contour.tenant_id,
            mailbox_id=mailbox_id,
            folder="INBOX",
            uid=abs(hash(msgid)) % 100_000,
            raw=_letter(msgid),
            internal_date=datetime.now(UTC) - timedelta(minutes=5),
            direction="in",
            rules=[],
            new_group_id=uuid.uuid4(),
            bound=IdentityMatch(client_id=client_id, contact_id=None),
            **extra,
        )
    return None if recorded is None else recorded.interaction_id


# ---------------------------------------------------------------------------
# Узлы происхождения события (Task 1)
# ---------------------------------------------------------------------------


async def test_payload_of_channel_mail_is_system_at_depth_zero(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    mailbox_id: uuid.UUID,
) -> None:
    """Приём письма каналом: ``actor_kind='system'``, ``depth=0``.

    Умолчание издателя, а не литерал вызова: ingest-цикл актора-инициатора не
    имеет — письмо принёс контур.
    """
    client_id = test_bus.seed_client(owner, domain)
    assert await _receive_letter(database, domain, mailbox_id, client_id) is not None

    published = events(owner, domain.tenant_id)
    assert len(published) == 1, published
    assert published[0][PAYLOAD_ACTOR_KIND] == "system"
    assert published[0][PAYLOAD_DEPTH] == 0
    # Прежние поля не потеряны: расширение — дополнение, а не замена формы.
    assert published[0]["client_id"] == str(client_id)


async def test_payload_of_triage_decision_carries_the_human(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    mailbox_id: uuid.UUID,
) -> None:
    """Триаж-решение: ``actor_kind`` — актор КОМАНДЫ, а не литерал издателя.

    Ход через настоящую шину: письмо от неизвестного адреса лежит в очереди,
    человек привязывает его к клиенту, и событие о новом взаимодействии обязано
    назвать того, кто это решил.
    """
    client_id = test_bus.seed_client(owner, domain)
    contact_id = uuid.uuid4()
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, "Пётр Закупкин"),
    )
    mail_message_id = await _land_in_triage(database, domain, mailbox_id)

    bus = CommandBus(database)
    await bus.execute(
        TriageAttach(
            mail_message_id=mail_message_id,
            client_id=client_id,  # type: ignore[arg-type]
            contact_id=contact_id,  # type: ignore[arg-type]
        ),
        _actor(domain),
        idempotency_key=f"attach-{uuid.uuid4()}",
    )

    published = events(owner, domain.tenant_id)
    assert len(published) == 1, published
    assert published[0][PAYLOAD_ACTOR_KIND] == "human"
    assert published[0][PAYLOAD_DEPTH] == 0
    assert published[0]["action_id"] is not None, "решение человека без действия в журнале"


async def test_payload_of_agent_origin_carries_depth(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    mailbox_id: uuid.UUID,
) -> None:
    """Форма агентского события объявлена СЕЙЧАС, а заполнит её фаза 6.

    В фазе 5 агент не пишет, поэтому настоящего агентского события не бывает;
    но издатель обязан уметь его выпустить, иначе фазе 6 пришлось бы
    мигрировать payload, на который уже подписан консюмер.
    """
    client_id = test_bus.seed_client(owner, domain)
    agent = _actor(domain, kind="agent", depth=1)
    assert (
        await _receive_letter(
            database,
            domain,
            mailbox_id,
            client_id,
            origin=EventOrigin.of(agent),
            msgid="<origin-agent@example.test>",
        )
        is not None
    )

    published = events(owner, domain.tenant_id)
    assert len(published) == 1, published
    assert published[0][PAYLOAD_ACTOR_KIND] == "agent"
    assert published[0][PAYLOAD_DEPTH] == 1, "глубина породившего хода потеряна"


async def test_index_consumer_reads_only_what_the_payload_still_carries(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    mailbox_id: uuid.UUID,
) -> None:
    """Расширение payload не задело индексный консюмер — проверено, не выведено.

    Что читает воркер, вынимается из ЕГО исходника (``payload.get("…")``), а не
    переписывается сюда литералом: копия ключа разъехалась бы молча, а ссылка
    на исходник краснеет. Утверждение: множество читаемых ключей — подмножество
    ключей НАСТОЯЩЕГО опубликованного события. Срыв узла — переименовать
    ``client_id`` у издателя: множество перестанет быть подмножеством.
    """
    client_id = test_bus.seed_client(owner, domain)
    assert await _receive_letter(database, domain, mailbox_id, client_id) is not None

    published = events(owner, domain.tenant_id)
    assert len(published) == 1, published

    read_keys = _keys_read_by_indexer()
    assert "client_id" in read_keys, (
        "в исходнике воркера не найдено ни одного payload.get — узел ослеп"
    )
    missing = read_keys - set(published[0])
    assert not missing, f"индексный консюмер читает {sorted(missing)}, а событие их больше не несёт"
    # И обратное направление: расширение ДОБАВИЛО поля, а не переписало форму —
    # консюмер индексации их просто не читает, и это законно.
    assert set(published[0]) >= {PAYLOAD_ACTOR_KIND, PAYLOAD_DEPTH} | read_keys


def _keys_read_by_indexer() -> frozenset[str]:
    """Ключи payload, которые читает ``worker/events.py`` — из его исходника."""
    source = _WORKER_SOURCE.read_text("utf-8")
    return frozenset(re.findall(r'payload\.get\(\s*"([^"]+)"', source))


async def _land_in_triage(database: Database, contour: Contour, mailbox_id: uuid.UUID) -> uuid.UUID:
    """Письмо неизвестного адреса → очередь триажа. Возвращает id письма."""
    async with database.unit_of_work(_actor(contour)) as uow:
        recorded = await process_one(
            uow,
            tenant_id=contour.tenant_id,
            mailbox_id=mailbox_id,
            folder="INBOX",
            uid=4242,
            raw=_letter("<triage-one@example.test>", subject="Запрос на поставку"),
            internal_date=datetime.now(UTC) - timedelta(minutes=9),
            direction="in",
            rules=[],
            new_group_id=uuid.uuid4(),
        )
    assert recorded is not None and recorded.classification == "triage", recorded
    return recorded.mail_message_id


# ---------------------------------------------------------------------------
# Второй консюмер (Task 2): ack_wait, предел глубины, порядок ack
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _jetstream(
    url: str, *, durable: str = agent_consumer.DURABLE_NAME
) -> AsyncIterator[JetStreamContext]:
    """Клиент + стрим + purge на входе, снятие консюмера на выходе.

    Purge — изоляция сценариев на session-scope сервере (прецедент
    ``test_outbox_relay``). Снятие durable-консюмера обязательно ИМЕННО здесь:
    консюмер живёт на сервере дольше узла, и оставленная позиция чтения (плюс
    неподтверждённые сообщения предыдущего узла) делала бы соседний узел
    зависимым от порядка запуска.
    """
    nc = await nats.connect(url)
    try:
        js = nc.jetstream()
        await nats_relay.ensure_stream(js)
        await js.purge_stream(nats_relay.STREAM_NAME)
        with suppress(Exception):
            await js.delete_consumer(nats_relay.STREAM_NAME, durable)
        yield js
    finally:
        with suppress(Exception):
            await js.delete_consumer(nats_relay.STREAM_NAME, durable)
        await nc.close()


async def _publish_interaction(
    js: JetStreamContext,
    tenant_id: uuid.UUID,
    *,
    interaction_id: uuid.UUID,
    client_id: uuid.UUID,
    actor_kind: str | None = None,
    depth: int | None = None,
    action_id: object = None,
    with_action_id: bool = True,
) -> None:
    """Событие ``interaction.created`` прямо в стрим — подложенное условие.

    ``actor_kind=None`` — дофазовое событие, лежащее в очереди с фазы 3: полей
    происхождения в нём нет вовсе, и консюмер обязан прочитать его с
    умолчаниями, а не упасть.

    ``with_action_id=False`` убирает КЛЮЧ целиком, а не ставит его в ``None``.
    Различие не косметическое: издатель сегодня всегда кладёт ключ (в чистом
    ingest'е — со значением ``None``), но payload приезжает из чужого процесса
    и доверенным не является (``T-06-01-03``), а ``payload[...]`` на
    отсутствующем ключе и ``payload.get(...)`` — это разное поведение
    консюмера.
    """
    payload: dict[str, object] = {
        "interaction_id": str(interaction_id),
        "client_id": str(client_id),
    }
    if with_action_id:
        payload["action_id"] = action_id
    if actor_kind is not None:
        payload[PAYLOAD_ACTOR_KIND] = actor_kind
    if depth is not None:
        payload[PAYLOAD_DEPTH] = depth
    await js.publish(
        f"corecrm.{tenant_id}.events.{INTERACTION_CREATED}",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={nats_relay.MSG_ID_HEADER: f"probe-{uuid.uuid4()}"},
    )


@asynccontextmanager
async def _no_journal(tenant_id: uuid.UUID) -> AsyncIterator[Any]:
    """Журнала отказов контура в этой полосе нет: её предмет — очередь, а не контур.

    ``journal`` у ``agent_pass`` обязателен с плана ``11-09`` (умолчание «без
    журнала» было бы тихой заглушкой). Узлы этой полосы роняют ход маркером или
    подменяют его и про строку журнала ничего не утверждают — её узлы живут в
    ``test_contour_journal.py``. Отказ открыть транзакцию писатель глотает и
    пишет в лог (``journal_failure``), а исходное исключение поднимается как
    раньше, — то есть каждый узел ниже видит ровно прежнее поведение очереди.
    """
    raise LookupError(f"журнала отказов в полосе очереди нет (тенант {tenant_id})")
    yield


class _StartedTurn(Exception):
    """Ход НАЧАЛСЯ: маркер, поднятый вместо сборки настоящих зависимостей.

    Точка подъёма выбрана не случайно: ``deps_for`` зовётся консюмером ровно
    тогда, когда событие прошло отсечку глубины и ход стартует. Маркер поэтому
    отвечает на два вопроса сразу — «ход начался?» и «что делает консюмер,
    когда ход падает?» — не заводя в продуктовом коде ни одного шва под тест.
    """


def _spy_deps() -> tuple[list[uuid.UUID], DepsFn]:
    """Сборщик зависимостей, который считает вызовы и роняет ход маркером."""
    seen: list[uuid.UUID] = []

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        seen.append(tenant_id)
        raise _StartedTurn(str(tenant_id))

    return seen, deps_for


async def _acked(
    js: JetStreamContext, *, durable: str = agent_consumer.DURABLE_NAME, timeout: float = 5.0
) -> int:
    """Дождаться, пока сервер УЧТЁТ подтверждения, и вернуть остаток неучтённых.

    ``msg.ack()`` в nats-py — публикация без ожидания ответа (тот же вызов, что
    у консюмера индексации), поэтому ``consumer_info`` сразу после прохода
    может ещё показывать сообщение неподтверждённым. Ожидание здесь — свойство
    ПОЛОСЫ, а не продукта: ослаблять контракт до ``ack_sync`` ради узла значило
    бы платить круговым обменом на каждом ходе.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    pending = -1
    while asyncio.get_running_loop().time() < deadline:
        info = await js.consumer_info(nats_relay.STREAM_NAME, durable)
        pending = int(info.num_ack_pending)
        if pending == 0:
            return 0
        await asyncio.sleep(0.05)
    return pending


def test_ack_wait_is_longer_than_the_run_budget() -> None:
    """``ack_wait`` больше бюджета хода — иначе повтор приходит посреди хода.

    Узел импортирует ОБЕ величины, а не повторяет числа: вырастет бюджет — и
    он покраснеет сам. Это единственная защита от того, что две константы
    разъедутся в разных модулях (T-05-09-06).
    """
    assert agent_consumer.ACK_WAIT_SECONDS > RunBudget().time_seconds, (
        "переотправка придёт ПОСРЕДИ живого хода: копия упрётся в дедуп шага 0 и"
        " подтвердит сообщение за оригинал — краш после этого теряет триггер"
    )


async def test_ack_wait_reaches_the_server(nats_js: str) -> None:
    """Константа доехала до JetStream: проверяется ``consumer_info``, не аргумент.

    ``pull_subscribe`` создаёт консюмера ТОЛЬКО если его ещё нет (``nats-py``
    2.15, ``client.py``: ``should_create = False`` при успешном
    ``consumer_info``) — значит переданный ему ``config`` на уже существующем
    durable молча игнорируется. Константа, не доехавшая до сервера, — это
    комментарий, а не настройка, и узел смотрит на сервер.
    """
    async with _jetstream(nats_js) as js:
        await agent_consumer.ensure_consumer(js)
        info = await js.consumer_info(nats_relay.STREAM_NAME, agent_consumer.DURABLE_NAME)
        assert info.config.ack_wait == agent_consumer.ACK_WAIT_SECONDS
        assert info.config.filter_subject == agent_consumer.FILTER_SUBJECT


async def test_a_new_interaction_starts_a_turn(nats_js: str) -> None:
    """AGENT-07: появление взаимодействия запускает ход — без участия человека.

    Событие ДОФАЗОВОЙ формы (без полей происхождения) читается с умолчаниями:
    ``actor_kind='system'``, ``depth=0`` — и ход стартует. Иначе очередь,
    накопленная с фазы 3, роняла бы консюмер на первом же сообщении.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    seen, deps_for = _spy_deps()
    async with _jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await _publish_interaction(
            js, tenant_id, interaction_id=interaction_id, client_id=client_id
        )
        with pytest.raises(_StartedTurn):
            await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
    assert seen == [tenant_id], "ход не начался — консюмер событие не подхватил"


async def test_agent_event_beyond_the_depth_limit_does_not_run(nats_js: str) -> None:
    """AGENT-11: событие агента глубже предела ходом не оборачивается.

    Гейт доказан ПОДЛОЖЕННЫМ условием: в фазе 5 агент ничего не пишет, значит
    настоящего агентского события не бывает, и гейт, которому нечего ловить,
    неотличим от выключенного.

    Утверждается ещё и то, что отсечка стоит ДО сборки зависимостей: событие,
    хода не порождающее, не должно стоить ни транзакции, ни соединения.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    seen, deps_for = _spy_deps()
    async with _jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await _publish_interaction(
            js,
            tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            actor_kind="agent",
            depth=2,
        )
        assert (
            await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
            == 0
        )
        assert await _acked(js) == 0, "срезанное событие осталось неподтверждённым"
        info = await js.consumer_info(nats_relay.STREAM_NAME, agent_consumer.DURABLE_NAME)
        assert info.num_pending == 0
    assert seen == [], "отсечка сработала ПОСЛЕ сборки зависимостей"


async def test_agent_event_inside_the_limit_still_runs(nats_js: str) -> None:
    """Граница предела: ``depth=1`` даёт ход на глубине 2 — предел, а не запрет.

    Роадмап называет ПРЕДЕЛ: агент, привязавший письмо, законно порождает
    взаимодействие, разбор которого — полезная работа. Узел держит именно эту
    половину: запрет «агент не триггерит агента» покрасил бы её.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    seen, deps_for = _spy_deps()
    async with _jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await _publish_interaction(
            js,
            tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            actor_kind="agent",
            depth=1,
        )
        with pytest.raises(_StartedTurn):
            await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
    assert seen == [tenant_id], "предел превратился в запрет: ход на глубине 2 не начался"


async def test_a_failed_turn_leaves_the_message_unacknowledged(nats_js: str) -> None:
    """Pitfall 6: ``ack`` уходит ПОСЛЕ хода, значит упавший ход не подтверждён.

    Проверяется состояние НА СЕРВЕРЕ (``num_ack_pending``), а не отсутствие
    вызова в коде: подтверждение — свойство очереди, и обратный порядок
    (``ack`` до хода) превратил бы at-least-once в потерю хода молча.

    Повторную ВЫДАЧУ узел наблюдает на консюмере-зонде с коротким ``ack_wait``:
    ждать продуктовые 420 с в полосе нельзя, а механизм — тот же серверный.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _, deps_for = _spy_deps()
    async with _jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        await _publish_interaction(
            js, tenant_id, interaction_id=interaction_id, client_id=client_id
        )
        with pytest.raises(_StartedTurn):
            await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
        info = await js.consumer_info(nats_relay.STREAM_NAME, agent_consumer.DURABLE_NAME)
        assert info.num_ack_pending == 1, "упавший ход подтвердил сообщение — триггер потерян"

    probe = "agent-redelivery-probe"
    async with _jetstream(nats_js, durable=probe) as js:
        await agent_consumer.ensure_consumer(js, durable=probe, ack_wait=1.0)
        psub = await js.pull_subscribe_bind(probe, stream=nats_relay.STREAM_NAME)
        await _publish_interaction(
            js, tenant_id, interaction_id=interaction_id, client_id=client_id
        )
        with pytest.raises(_StartedTurn):
            await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
        await asyncio.sleep(1.5)
        again = await psub.fetch(1, timeout=5)
        assert len(again) == 1, "неподтверждённое сообщение не перевыдано"
        payload = json.loads(again[0].data.decode("utf-8"))
        assert payload["interaction_id"] == str(interaction_id)
        await again[0].ack()


def test_stream_config_is_declared_once_in_the_backend() -> None:
    """Третьего объявления StreamConfig в дереве бэкенда не появилось.

    Консюмер берёт литералы стрима ИМПОРТОМ из релея: третье объявление стало
    бы третьим местом расхождения, а узел паритета с воркером сверяет два
    файла, а не три.
    """
    source = (
        _REPO_ROOT / "backend" / "src" / "corecrm" / "adapters" / "agent_consumer.py"
    ).read_text("utf-8")
    for name in ("STREAM_NAME", "STREAM_SUBJECTS", "DUPLICATE_WINDOW_SECONDS"):
        assert not re.search(rf"^{name}: Final = ", source, re.MULTILINE), (
            f"{name} объявлен в консюмере повторно — паритет держит уже два файла"
        )
    assert "from corecrm.adapters.nats_relay import" in source


async def test_two_deliveries_of_one_trigger_make_one_run(
    nats_js: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """AGENT-10 сквозной половиной: повторная доставка второго хода не даёт.

    Ход настоящий — та же петля, та же шина, та же БД, что в якоре фазы;
    двойники ровно два (индекс и модель), как и там. Повтор доставки приходит
    ВТОРЫМ сообщением того же триггера: именно так он выглядит после
    переотправки, и именно на нём шаг 0 обязан ответить ``ALREADY_RAN``.
    """
    trigger, deps, client_id, _ = await test_agent_run.a_finished_turn(
        domain, owner, database, agent_user
    )

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        assert tenant_id == domain.tenant_id
        return deps

    async with _jetstream(nats_js) as js:
        psub = await agent_consumer.subscribe(js)
        for _ in range(2):
            await _publish_interaction(
                js,
                domain.tenant_id,
                interaction_id=trigger.interaction_id,
                client_id=client_id,
            )
            assert (
                await agent_consumer.agent_pass(
                    psub, deps_for=deps_for, journal=_no_journal, timeout=5
                )
                == 1
            )

        assert await _acked(js) == 0, "ход прошёл, а сообщение не подтверждено"

    runs = owner.execute(
        "select count(*) from app.agent_run where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert runs is not None and runs[0] == 1, "повторная доставка завела второй ход"
    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, "повторная доставка удвоила строку ленты"


# ---------------------------------------------------------------------------
# AGENT-06: ход помнит действие, которым порождён (план 06-01)
# ---------------------------------------------------------------------------


def _trigger_spy(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Trigger]:
    """Перехватить ПОВОД, с которым консюмер зовёт ход.

    Подмена стоит на ``run_agent_turn``, а не на ``_trigger``: предмет узла —
    то, что консюмер СОБРАЛ и передал дальше, а не то, что вернула внутренняя
    функция. Двойник хода при этом ничего не пишет — строку ``app.agent_run``
    проверяет полоса ``test_action_provenance.py`` на настоящем ходе.
    """
    seen: list[Trigger] = []

    async def spy(trigger: Trigger, deps: AgentDeps) -> Outcome:
        seen.append(trigger)
        return Outcome.NOTHING_TO_DO

    monkeypatch.setattr(agent_consumer, "run_agent_turn", spy)
    return seen


async def _one_pass(js: JetStreamContext, **published: Any) -> None:
    """Опубликовать событие и сделать ровно один проход консюмера.

    Зависимости не собираются: ход подменён двойником и до них не доходит, а
    настоящая сборка стоила бы узлу соединения с БД ради утверждения, целиком
    лежащего в payload.
    """
    psub = await agent_consumer.subscribe(js)
    await _publish_interaction(js, **published)

    async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
        return cast(AgentDeps, None)

    assert (
        await agent_consumer.agent_pass(psub, deps_for=deps_for, journal=_no_journal, timeout=5)
        == 1
    )


async def test_the_trigger_carries_the_action_that_spawned_it(
    nats_js: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Четвёртый ключ payload доезжает до повода хода.

    До этого плана ``_trigger()`` читал ТРИ ключа из пяти: ``client_id``,
    ``interaction_id`` и тенанта из subject-сегмента. ``action_id`` событие
    несло с фазы 3 (``app/mail/ingest.py``), и консюмер его выбрасывал — то
    есть причинная цепочка обрывалась на границе очереди, а не в базе.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    seen = _trigger_spy(monkeypatch)

    async with _jetstream(nats_js) as js:
        await _one_pass(
            js,
            tenant_id=tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            action_id=4242,
        )

    assert len(seen) == 1, "ход не начался — читать нечего"
    assert seen[0].trigger_action_id == 4242, (
        f"повод хода не несёт породившего действия: {seen[0].trigger_action_id!r}"
    )


@pytest.mark.parametrize(
    ("published", "why"),
    [
        ({"action_id": None}, "чистый ingest кладёт ключ со значением null"),
        ({"with_action_id": False}, "ключа нет вовсе — payload из чужого процесса"),
        ({"action_id": "не-число"}, "значение нечитаемо — провенанс, а не условие"),
    ],
    ids=["null", "absent", "unreadable"],
)
async def test_a_turn_without_a_readable_action_id_still_runs(
    nats_js: str,
    monkeypatch: pytest.MonkeyPatch,
    published: dict[str, object],
    why: str,
) -> None:
    """Провенанс НЕ является условием хода — ни в одном из трёх видов «нет».

    Три случая держатся одним правилом и разными причинами:

    * ``null`` — сегодняшняя форма события чистого ingest'а (``ingest.py:579``
      кладёт ключ со значением ``None``; план ``06-01`` описал это как «событие
      ключа не несёт», и здесь зафиксирована ИЗМЕРЕННАЯ форма);
    * ключа нет — payload приезжает из чужого процесса и доверенным не
      является (``T-06-01-03``);
    * значение нечитаемо — и это самый важный из трёх: ``int('не-число')``
      внутри общего ``try`` консюмера превратил бы кривой провенанс в ПОТЕРЮ
      триггера, то есть в отказ обслуживать ход одним лишним полем.

    Во всех трёх ход обязан НАЧАТЬСЯ, а ``trigger_action_id`` — быть ``None``.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    seen = _trigger_spy(monkeypatch)

    async with _jetstream(nats_js) as js:
        await _one_pass(
            js,
            tenant_id=tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            **published,
        )

    assert len(seen) == 1, f"ход не начался, хотя {why}"
    assert seen[0].trigger_action_id is None, (
        f"{why}: ожидался None, получено {seen[0].trigger_action_id!r}"
    )


async def test_watchdog_runs_between_passes(nats_js: str) -> None:
    """Сверка незакрытых ходов зовётся МЕЖДУ проходами вечного цикла.

    Отдельного процесса под watchdog не заводится (иначе поставка получила бы
    четвёртый сервис ради одного SELECT), поэтому «между проходами» — не
    пожелание, а место вызова, и у него обязан быть узел: незакрытый ход,
    которого никто не подобрал, остаётся открытым навсегда.

    Проход завершается мгновенно, потому что событие подложено срезанным по
    глубине: ход не начинается, ``ack`` уходит, цикл идёт к сверке — ждать
    :data:`~corecrm.adapters.agent_consumer.FETCH_TIMEOUT_SECONDS` не нужно.
    """
    tenant_id, client_id, interaction_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _, deps_for = _spy_deps()
    calls = 0

    async def reconcile() -> None:
        nonlocal calls
        calls += 1

    async with _jetstream(nats_js) as js:
        await _publish_interaction(
            js,
            tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            actor_kind="agent",
            depth=2,
        )
        task = asyncio.create_task(
            agent_consumer.run_agent_consumer(
                nats_url=nats_js, deps_for=deps_for, reconcile=reconcile, journal=_no_journal
            )
        )
        try:
            deadline = asyncio.get_running_loop().time() + 15.0
            while calls == 0 and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    assert calls >= 1, "цикл сделал проход и не сверил незакрытые ходы"
