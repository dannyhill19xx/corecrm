"""Состояние канала как ЧИТАЕМЫЙ факт: каналы клиента, каналы тенанта, очередь сессии.

Три поверхности одного плана (``07-13``), и каждая отвечает на свой вопрос:

* **Каналы клиента** (Экран 25) — «чем я могу написать ЭТОМУ клиенту». Строка
  показывается только там, где у клиента есть идентичность канала (P7-20):
  заглушка на каждой карточке была бы рекламой неработающего канала, повторённой
  двести раз. **С фазы 9 источников строки ДВА** — идентичность в провенансе
  мессенджера и состоявшийся РАЗГОВОР, — и форму строки выбирает источник, а не
  имя канала (``09-UI-SPEC`` § Открытые вопросы, пункт 6).
* **Каналы тенанта** (Экран 26) — «что вообще есть у продукта и в каком оно
  состоянии». Экран существует ради самого частого случая: канал, который не
  подключён ВОВСЕ, не имеет у клиентов ни одной идентичности, значит на
  карточках его нет по построению — и без этой вкладки заглушка была бы видна
  только в логе.
* **Очередь сессии** (Экран 24) — «что ещё не ушло ИЗ ЭТОЙ переписки».

**Обстановка строится продуктовой цепочкой** (:func:`corecrm.app.messenger.ingest.record_message`),
а не вставками: узел на самодельных строках зелен и на дереве, где цепочка
записи разошлась с тем, что читает поверхность (довод
``test_history_feed_messenger.py`` дословно).

**Узлы ходят и АДМИНИСТРАТОРОМ, и МЕНЕДЖЕРОМ**, и это не полнота ради полноты:
рубеж видимости у этих поверхностей — существующий механизм (RESTRICTIVE-политика
``visibility`` ревизии ``0005``), а не свой фильтр в Python. Доказать его можно
только двумя людьми одного тенанта с разной видимостью — кросс-тенантная проба
здесь ХОЛОСТА (случай №1 каталога: её удержала бы ``tenant_isolation``).
"""

from __future__ import annotations

import ast
import json
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.messenger import channels as registry
from corecrm.app.messenger import ingest, outbound
from corecrm.app.messenger import stub as stub_home
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.telephony import ingest as telephony
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_auth, test_bus, test_rls

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
database = test_rls.database

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Исходники, в которых имени канала быть не должно. Оба — путь ЧТЕНИЯ
#: состояния: запрос и роутер.
SOURCE_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"
READ_PATH: Final[tuple[Path, ...]] = (
    SOURCE_ROOT / "app" / "queries" / "channels.py",
    SOURCE_ROOT / "api" / "messenger.py",
)

TELEGRAM: Final = "telegram"
WHATSAPP: Final = "whatsapp"
CALL: Final = "call"

OPENED_AT: Final = datetime(2026, 9, 9, 10, 15, tzinfo=UTC)


# ---------------------------------------------------------------------------
# обстановка
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им кладутся карточки, лица и конфиг канала."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@dataclass(frozen=True, slots=True)
class Card:
    """Карточка клиента с лицом — то, к чему привязываются идентичности."""

    client_id: uuid.UUID
    contact_id: uuid.UUID


def _card(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    responsible: uuid.UUID,
    name: str,
) -> Card:
    """Клиент и одно контактное лицо. ``responsible`` решает, КТО его видит."""
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            tenant_id,
            f"ООО «{name}»",
            name,
            f"{uuid.uuid4().int % 10**10:010d}",
            responsible,
        ),
    )
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, tenant_id, client_id, f"Собеседник {name}"),
    )
    return Card(client_id=client_id, contact_id=contact_id)


def _identity(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, card: Card, value: str
) -> None:
    """Привязка ключа отправителя к лицу — ``kind='account'`` (``07-RESEARCH``)."""
    owner.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'account', %s)",
        (uuid.uuid4(), tenant_id, card.contact_id, value),
    )


def _configure(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    channel: str,
    *,
    enabled: bool = True,
    forbidden_by_law: bool = False,
) -> None:
    """Строка ``app.messenger_channel`` — путь владельца (гранта на неё у роли нет).

    Наблюдения (``last_seen_at``) строка НЕ несёт, и это не упрощение: ровно так
    её кладут ``corecrm channel set`` и сид — владелец пишет ДЕКЛАРАЦИЮ, а
    наблюдение появляется только от процесса, сходившего в платформу
    (:func:`_observed`). Фикстура, молча приписывавшая наблюдение включённому
    каналу, и была тем, из-за чего разрыв № 2 не покраснел ни разу (`D48`).
    """
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file,"
        " forbidden_by_law) values (%s, %s, %s, %s, %s)",
        (tenant_id, channel, enabled, "/run/secrets/tg" if enabled else None, forbidden_by_law),
    )


def _actor(contour: Contour) -> Actor:
    return Actor(
        kind="human",
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(),
    )


async def _reply(
    database: Database,
    contour: Contour,
    *,
    channel: str,
    chat: str,
    sender: str,
    text: str,
    moment: datetime,
    external: str,
) -> ingest.RecordedMessage:
    """Одна реплика ПРОДУКТОВОЙ цепочкой. Исход проверяется — молчание не обстановка."""
    parsed = ParsedMessage(
        external_key=external,
        chat_key=chat,
        sender_key=sender,
        sender_display="Собеседник",
        text=text,
        occurred_at=moment,
        direction="in",
        truncated=False,
    )
    async with database.unit_of_work(_actor(contour)) as uow:
        recorded = await ingest.record_message(
            uow,
            tenant_id=contour.tenant_id,
            channel=channel,
            parsed=parsed,
            raw={"update_id": abs(hash(external)) % 10**6, "message": {"text": text}},
        )
    assert recorded is not None, f"цепочка не приняла реплику {external} — обстановки нет"
    return recorded


async def _as(http: AsyncClient, person: Person) -> None:
    """Перелогиниться. Банка cookie чистится: две сессии рядом сделали бы узел слепым."""
    http.cookies.clear()
    response = await login(http, person)
    assert getattr(response, "status_code", None) == 204, "вход не состоялся — узел не о том"


#: Номер второй стороны — он же значение телефонной идентичности лица.
#: Без неё звонок клиента не находит, и строки канала в блоке не появляется.
PHONE: Final = "+74999999101"

ARI_FIXTURES: Final[Path] = Path(__file__).resolve().parents[1] / "fixtures" / "ari_events"


def _phone(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, card: Card, value: str = PHONE
) -> None:
    """Телефонная идентичность лица — ``kind='phone'`` (``telephony.IDENTITY_KIND``).

    Вид читается У ПРИЁМНИКА, а не пишется здесь строкой: узел со своей копией
    вида остался бы зелёным в день, когда продукт сменит её, — и молча перестал
    бы строить ту обстановку, ради которой написан.
    """
    owner.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, %s, %s)",
        (uuid.uuid4(), tenant_id, card.contact_id, telephony.IDENTITY_KIND, value),
    )


async def _call(
    database: Database,
    contour: Contour,
    *,
    key: str,
    moment: datetime,
    number: str = PHONE,
) -> None:
    """Один разговор ПРОДУКТОВОЙ цепочкой: событие ARI → приёмник → строка истории.

    Событие читается с диска и правится в трёх местах — ключ разговора, момент
    создания канала и номер второй стороны. Сочинять событие здесь значило бы
    строить обстановку по представлению узла об ARI, а не по снятому с него
    снимку (дословный довод ``test_telephony_ingest``).
    """
    event: dict[str, Any] = json.loads(
        (ARI_FIXTURES / "stasis_start_leg_a.json").read_text("utf-8")
    )
    event["channel"]["id"] = key
    event["channel"]["channelvars"]["CHANNEL(linkedid)"] = key
    event["channel"]["creationtime"] = moment.isoformat()
    event["channel"]["caller"]["number"] = number
    async with database.unit_of_work(_actor(contour)) as uow:
        recorded = await telephony.record_call_event(uow, tenant_id=contour.tenant_id, event=event)
    assert recorded is not None, f"цепочка не приняла событие {key} — обстановки нет"
    assert recorded.client_id is not None, (
        "звонок не нашёл клиента по номеру: без этого строки канала в блоке не будет, "
        "и узел мерил бы не то"
    )


# ---------------------------------------------------------------------------
# Каналы клиента
# ---------------------------------------------------------------------------


async def test_the_client_shows_only_the_channels_he_has_an_identity_for(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Строка канала есть там, где человек МОГ БЫ написать (P7-20).

    Второй канал реестра у клиента отсутствует не «тихо»: его состояние видно на
    Экране 26, там, где оно про продукт, а не про эту карточку.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Счёт получили, оплатим в понедельник.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    response = await client.get(f"/api/clients/{card.client_id}/channels")

    assert response.status_code == 200, response.text
    listed = [row["channel"] for row in response.json()]
    assert listed == [TELEGRAM], (
        f"каналы клиента: {listed}. Ожидался ровно тот, у которого есть идентичность: "
        f"строка второго канала была бы рекламой неработающего канала на каждой карточке"
    )


async def test_the_client_channel_carries_the_freshest_session_and_its_moment(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """``interaction_id`` ведёт в ПОСЛЕДНЮЮ сессию, ``last_message_at`` — её последняя реплика.

    Две сессии, а не одна: на одной сессии «последняя» зелена у любой реализации,
    включая ту, которая берёт первую попавшуюся.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)

    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Старая переписка.",
        moment=OPENED_AT - timedelta(days=9),
        external="-100441:1",
    )
    fresh = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100442",
        sender="tg-4471",
        text="Свежая переписка.",
        moment=OPENED_AT,
        external="-100442:1",
    )

    await _as(client, domain.admin)
    row = (await client.get(f"/api/clients/{card.client_id}/channels")).json()[0]

    assert row["interaction_id"] == str(fresh.interaction_id), (
        f"строка ведёт не в последнюю сессию: {row['interaction_id']} против "
        f"{fresh.interaction_id}. Кнопка «открыть переписку» открыла бы прошлогоднюю"
    )
    assert row["last_message_at"] is not None
    assert datetime.fromisoformat(row["last_message_at"]) == OPENED_AT


async def test_a_bound_channel_without_a_conversation_says_so_with_two_nulls(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Идентичность есть, переписки в истории нет — «Переписки ещё не было».

    **Обстановка не выдумана.** Реплика неопознанного собеседника уезжает
    провенансом с ``classification='triage'`` и истории не создаёт; лицо к ключу
    привязывают ПОТОМ. Ровно этот порядок даёт канал без сессии — и ровно он
    делает ``last_message_at = null`` достижимым, а строку — не кнопкой
    («нет обработчика — нет и кнопки»).
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _configure(owner, domain.tenant_id, TELEGRAM)
    unknown = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100443",
        sender="tg-9900",
        text="Здравствуйте, это по договору.",
        moment=OPENED_AT,
        external="-100443:1",
    )
    assert unknown.interaction_id is None, "реплика опознана — обстановки «без сессии» нет"
    _identity(owner, domain.tenant_id, card, "tg-9900")

    await _as(client, domain.admin)
    row = (await client.get(f"/api/clients/{card.client_id}/channels")).json()[0]

    assert row["channel"] == TELEGRAM
    assert row["last_message_at"] is None, (
        f"канал без переписки отдал дату {row['last_message_at']}: экран скажет «последнее "
        f"сообщение», которого в истории нет"
    )
    assert row["interaction_id"] is None, (
        "канал без сессии отдал адрес переписки — строка станет кнопкой в никуда"
    )


async def test_the_order_is_the_freshest_conversation_first_and_then_the_registry(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Свежие сверху; молчащие — ниже, в порядке РЕЕСТРА, а не алфавита.

    Ожидание собирается из живого реестра (:data:`registry.CHANNELS`), а не
    списком: сегодня порядок реестра совпадает с алфавитным, и список-литерал
    остался бы зелёным в день, когда третий канал их разведёт.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _configure(owner, domain.tenant_id, TELEGRAM)

    # Второй канал: реплика ДО привязки лица ⇒ канал у клиента есть, переписки нет.
    await _reply(
        database,
        domain,
        channel=WHATSAPP,
        chat="wa-77",
        sender="wa-201",
        text="Сообщение второго канала.",
        moment=OPENED_AT - timedelta(days=1),
        external="wamid.201",
    )
    _identity(owner, domain.tenant_id, card, "wa-201")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка, у которой есть сессия.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    listed = [
        row["channel"]
        for row in (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    ]

    assert listed[0] == TELEGRAM, f"канал с перепиской не сверху: {listed}"
    silent = [key for key in registry.CHANNELS if key in listed[1:]]
    assert listed[1:] == silent, (
        f"молчащие каналы отданы в порядке {listed[1:]}, реестр говорит {silent}. "
        f"Порядок на экране обязан быть воспроизводимым, а не «как ответила БД»"
    )


# ---------------------------------------------------------------------------
# Канал «Звонок» в блоке: ВТОРОЙ источник строки и ВТОРАЯ форма строки
# ---------------------------------------------------------------------------


async def test_a_client_who_was_called_gets_a_row_of_the_call_channel(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Разговор был ⇒ строка канала есть, и несёт она ``last_call_at``.

    **Производителя этой строки не строил НИ ОДИН план фазы, и найдено это
    чтением, а не падением.** ``client_channels`` знал ровно один источник —
    идентичность в провенансе ``app.messenger_message``, — а звонок такой строки
    не заводит: его идентичность есть НОМЕР, и связь с клиентом лежит в
    ``app.call.client_id``. Реестровый канал без строки в блоке — это канал,
    существующий только в коде (``09-UI-SPEC`` § 0).
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _phone(owner, domain.tenant_id, card)
    await _call(database, domain, key="1773572651.9001", moment=OPENED_AT)

    await _as(client, domain.admin)
    rows = (await client.get(f"/api/clients/{card.client_id}/channels")).json()

    assert [row["channel"] for row in rows] == [telephony.CALL_CHANNEL], (
        f"каналы клиента: {[row['channel'] for row in rows]}. Разговор состоялся, "
        f"а канала в блоке нет — значит он существует только в коде"
    )
    assert rows[0]["last_call_at"] is not None
    assert datetime.fromisoformat(rows[0]["last_call_at"]) == OPENED_AT


async def test_the_shape_of_the_row_is_the_fork_of_the_noun(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """ФОРМА строки и есть развилка существительного: полей-синонимов по одному.

    «Переписка с {дата}» против «Последний звонок {дата}» — развилка на два, и
    контракт требует, чтобы она выбиралась не именем канала внутри строки блока.
    Здесь она приезжает САМОЙ ФОРМОЙ: у строки переписки есть ``last_message_at``
    и нет ``last_call_at``, у строки разговоров — наоборот. Общее поле с ``null``
    не различило бы ПУСТЫЕ состояния («Переписки ещё не было» против «Звонков ещё
    не было»), а они — разные утверждения.

    Узел мерит карточку, где есть И переписка, И звонки: на одном канале он был
    бы зелен у любой реализации, включая ту, которая отдаёт оба поля всем.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _phone(owner, domain.tenant_id, card)
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Счёт получили, оплатим в понедельник.",
        moment=OPENED_AT - timedelta(days=2),
        external="-100441:1",
    )
    await _call(database, domain, key="1773572651.9002", moment=OPENED_AT)

    await _as(client, domain.admin)
    rows = {
        row["channel"]: row
        for row in (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    }

    assert set(rows) == {TELEGRAM, telephony.CALL_CHANNEL}, f"каналы клиента: {sorted(rows)}"
    assert "last_message_at" in rows[TELEGRAM] and "last_call_at" not in rows[TELEGRAM], (
        f"строка переписки несёт {sorted(rows[TELEGRAM])}: поле-синоним у неё лишнее, "
        f"и фронтенду пришлось бы выбирать существительное ИМЕНЕМ КАНАЛА"
    )
    call_row = rows[telephony.CALL_CHANNEL]
    assert "last_call_at" in call_row and "last_message_at" not in call_row, (
        f"строка разговоров несёт {sorted(call_row)}: та же цена с другой стороны"
    )


async def test_the_call_row_is_not_a_button_and_the_absence_is_in_the_shape(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """``interaction_id`` у строки разговоров НЕТ, и это отсутствие в ФОРМЕ, а не в значении.

    Строка канала становится кнопкой, когда есть куда вести И чем это назвать.
    Доступное имя у продукта одно — «{канал}: открыть переписку от {дата}», — а
    разговор перепиской не является; второго имени закрытая секция речи фазы 9 не
    объявляет. Кнопка с неверным доступным именем хуже отсутствия кнопки: зрячий
    прочтёт состояние, а скринридер — неправду.

    Поле отсутствует, а не равно ``null``, и разница несущая: ``null`` кто-нибудь
    заполнит, форму — нет.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _phone(owner, domain.tenant_id, card)
    await _call(database, domain, key="1773572651.9003", moment=OPENED_AT)

    await _as(client, domain.admin)
    row = (await client.get(f"/api/clients/{card.client_id}/channels")).json()[0]

    assert "interaction_id" not in row, (
        f"строка разговоров несёт адрес переписки: {row.get('interaction_id')}. "
        f"Строка стала бы кнопкой, а назвать её продукту нечем"
    )
    assert row["available"] is True and row["stub_reason"] is None, (
        "канал, доставивший разговор, отдан заглушённым: строка существует ПОТОМУ, "
        "что звонок состоялся, и другого входа в неё не бывает"
    )


async def test_the_freshest_row_is_on_top_whichever_shape_it_has(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Порядок блока один на ОБЕ формы: сортировщик спрашивает форму, а не имя канала.

    Две половины и обе несущие: звонок свежее переписки — сверху звонок;
    переписка свежее звонка — сверху переписка. Одна половина была бы зелена у
    сортировщика, который просто кладёт звонки в конец списка.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _phone(owner, domain.tenant_id, card)
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка старше разговора.",
        moment=OPENED_AT - timedelta(days=2),
        external="-100441:1",
    )
    await _call(database, domain, key="1773572651.9004", moment=OPENED_AT)

    await _as(client, domain.admin)
    listed = [
        row["channel"]
        for row in (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    ]
    assert listed[0] == telephony.CALL_CHANNEL, f"свежий разговор не сверху: {listed}"

    other = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Севертранс")
    _identity(owner, domain.tenant_id, other, "tg-4472")
    _phone(owner, domain.tenant_id, other, "+74999999102")
    await _call(
        database,
        domain,
        key="1773572651.9005",
        moment=OPENED_AT - timedelta(days=2),
        number="+74999999102",
    )
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100442",
        sender="tg-4472",
        text="Переписка свежее разговора.",
        moment=OPENED_AT,
        external="-100442:1",
    )

    listed = [
        row["channel"]
        for row in (await client.get(f"/api/clients/{other.client_id}/channels")).json()
    ]
    assert listed[0] == TELEGRAM, f"свежая переписка не сверху: {listed}"


async def test_the_two_sources_of_rows_do_not_overlap_today(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Пересечение источников ПУСТО, и день, когда оно наполнится, обязан быть красным.

    Форму строки выбирает источник: идентичность в провенансе мессенджера даёт
    строку переписки, состоявшийся разговор — строку разговоров. Канал, попавший
    в ОБА источника, — это третья форма строки, и тогда существительное состояния
    переезжает в реестр рядом с подписью, одной записью на канал.

    Сегодня пересечение пусто ПО ПОСТРОЕНИЮ: провенанс мессенджера звонков не
    порождает, а звонок реплик в ``app.messenger_message`` не пишет. Но «по
    построению» перестаёт быть верным МОЛЧА, поэтому утверждение стоит узлом:
    карточка, у которой есть и переписка, и звонки, обязана отдать РОВНО ОДНУ
    строку на канал.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _phone(owner, domain.tenant_id, card)
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка есть.",
        moment=OPENED_AT - timedelta(days=1),
        external="-100441:1",
    )
    await _call(database, domain, key="1773572651.9006", moment=OPENED_AT)

    await _as(client, domain.admin)
    listed = [
        row["channel"]
        for row in (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    ]

    assert len(listed) == len(set(listed)), (
        f"канал получил ДВЕ строки блока: {listed}. Источники пересеклись — значит "
        f"появилась третья форма строки, и существительное состояния пора переносить "
        f"в реестр рядом с подписью"
    )


async def test_the_channels_of_a_client_you_cannot_see_are_not_listed(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Обе стороны рубежа видимости, и обстановка ВНУТРИТЕНАНТНАЯ.

    Кросс-тенантная проба здесь холоста: её удержала бы ``tenant_isolation``, и
    узел был бы зелен при снятом рубеже видимости (случай №1 каталога). Поэтому
    карточка принадлежит администратору, а спрашивает менеджер — тот же тенант,
    другая видимость.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка карточки администратора.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    mine = (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    assert [row["channel"] for row in mine] == [TELEGRAM], (
        "видящий карточку не получил её каналов — рубеж закрыт в обе стороны, "
        "и это не рубеж, а стена"
    )

    await _as(client, domain.manager)
    theirs = await client.get(f"/api/clients/{card.client_id}/channels")
    assert theirs.status_code == 200, theirs.text
    assert theirs.json() == [], (
        f"менеджер увидел каналы карточки, которой не видит: {theirs.json()}. "
        f"Чужая карточка обязана отвечать как несуществующая (D-18)"
    )


# ---------------------------------------------------------------------------
# Каналы тенанта
# ---------------------------------------------------------------------------


async def test_the_tenant_tab_carries_every_channel_of_the_registry_always(
    client: AsyncClient, domain: Contour
) -> None:
    """Оба канала фазы — всегда. Пустого состояния у вкладки не бывает.

    Множество спрашивается у реестра, а не перечисляется: вкладка обязана
    показать третий канал в тот же день, когда он появится у продукта.
    """
    await _as(client, domain.admin)
    response = await client.get("/api/settings/messengers")

    assert response.status_code == 200, response.text
    listed = [row["channel"] for row in response.json()]
    assert listed == list(registry.CHANNELS), (
        f"вкладка отдала {listed}, реестр знает {list(registry.CHANNELS)}. Канал, которого "
        f"нет в ответе, не виден НИГДЕ, кроме лога"
    )


async def test_the_channel_nobody_has_an_identity_for_is_visible_exactly_here(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Самый частый случай: канал не подключён ⇒ идентичностей нет ⇒ карточки молчат.

    Это единственный узел, доказывающий, ЗАЧЕМ нужен Экран 26: без него
    требование «заглушка видна в двух местах» нарушалось бы ровно там, где
    заглушка и живёт.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Единственный канал, которым с клиентом говорят.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    on_the_card = [
        row["channel"]
        for row in (await client.get(f"/api/clients/{card.client_id}/channels")).json()
    ]
    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}

    assert WHATSAPP not in on_the_card, (
        f"канал без идентичностей вылез на карточку: {on_the_card}. Это реклама "
        f"неработающего канала, повторённая на каждой карточке"
    )
    assert WHATSAPP in tab, "канал без идентичностей не виден нигде, кроме лога"
    assert tab[WHATSAPP]["available"] is False
    assert tab[WHATSAPP]["stub_reason"] is not None, (
        "канал не работает, а причины нет: человек прочитает «не работает» и не узнает, "
        "чинится ли это"
    )


async def test_the_tenant_tab_carries_the_moment_the_channel_last_answered(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``last_seen_at`` — то же, что «Синхронизирован» на вкладке «Почта».

    Его пишет цикл приёма (``07-11``); вкладка обязана его показать, иначе
    состояние канала остаётся ненаблюдаемым, а «канал включён» — обещанием.
    """
    seen = datetime(2026, 9, 10, 8, 30, tzinfo=UTC)
    _configure(owner, domain.tenant_id, TELEGRAM)
    owner.execute(
        "update app.messenger_channel set last_seen_at = %s where tenant_id = %s and channel = %s",
        (seen, domain.tenant_id, TELEGRAM),
    )

    await _as(client, domain.admin)
    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}

    assert tab[TELEGRAM]["last_seen_at"] is not None, (
        "включённый канал отдал пустое наблюдение — состояние ненаблюдаемо"
    )
    assert datetime.fromisoformat(tab[TELEGRAM]["last_seen_at"]) == seen
    assert tab[WHATSAPP]["last_seen_at"] is None, (
        "канал, в который никто не ходил, отдал дату наблюдения — это выдуманный факт"
    )


# ---------------------------------------------------------------------------
# Одна причина по приоритету — и дом у приоритета один
# ---------------------------------------------------------------------------


async def test_three_live_reasons_hand_out_one_and_the_priority_lives_in_one_home(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Три действующие причины ⇒ наружу уходит ПЕРВАЯ по приоритету.

    И это доказывается перестановкой: приоритет, переставленный в ``stub.py``,
    меняет ответ ЭНДПОИНТА. Узел, утверждающий только «пришёл
    ``forbidden_by_law``», зелен и у запроса со своим списком приоритетов —
    то есть ровно у второго дома правила, ради отсутствия которого он написан.
    """
    _configure(owner, domain.tenant_id, WHATSAPP, enabled=False, forbidden_by_law=True)
    await _as(client, domain.admin)

    live = stub_home.stub_reasons(
        registry.channel_of(WHATSAPP), enabled=False, forbidden_by_law=True, reachable=True
    )
    assert len(live) >= 3, f"обстановка не даёт трёх действующих причин: {live}"

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    assert tab[WHATSAPP]["stub_reason"] == stub_home.ChannelStubReason.FORBIDDEN_BY_LAW, (
        f"наружу ушло {tab[WHATSAPP]['stub_reason']!r}: человеку показана не самая сильная "
        f"причина, и он пойдёт чинить то, что не чинится"
    )

    reordered = tuple(reversed(stub_home.STUB_PRIORITY))
    monkeypatch.setattr(stub_home, "STUB_PRIORITY", reordered)
    after = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    assert after[WHATSAPP]["stub_reason"] == next(key for key in reordered if key in live), (
        "перестановка приоритета в stub.py не изменила ответ эндпоинта — значит порядок "
        "причин посчитан ВТОРОЙ раз, и два дома разойдутся молча"
    )


@pytest.mark.parametrize(
    ("channel", "enabled", "observed", "forbidden", "expected", "usable"),
    [
        # «Работает» — это ДВА факта, а не один: администратор объявил канал
        # включённым И процесс сходил в платформу. До `D48` первая строка стояла
        # здесь без второго факта и была зелена ровно на том контуре, где
        # `tgingest` писал `not_configured` (разрыв приёмки № 2).
        (TELEGRAM, True, True, False, None, True),
        # Объявлен, но не подтверждён: причины НЕТ (канал подключён — декларация),
        # и пользоваться им нельзя (подтверждения нет). Третье состояние, а не
        # дефект: быстрая задача `261108-u11`, прочтение по `CHAN-12`.
        (TELEGRAM, True, False, False, None, False),
        (TELEGRAM, False, False, False, stub_home.ChannelStubReason.NOT_CONFIGURED, False),
        (TELEGRAM, True, True, True, stub_home.ChannelStubReason.FORBIDDEN_BY_LAW, False),
        (WHATSAPP, True, True, False, stub_home.ChannelStubReason.NO_PUBLIC_ENDPOINT, False),
    ],
)
async def test_availability_and_the_reason_are_two_halves_of_one_fact(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    channel: str,
    enabled: bool,
    observed: bool,
    forbidden: bool,
    expected: str | None,
    usable: bool,
) -> None:
    """«Работает, но с причиной» — дефект; «не работает, причины нет» — молчащий канал.

    Утверждаются ОБЕ половины пары, а не одна: узел на одной половине зелен у
    реализации, которая всегда отдаёт ``available = false``. С быстрой задачи
    ``261108-u11`` вторая пара перестала быть дефектом: причина заглушки
    отвечает «подключён ли канал» (ДЕКЛАРАЦИЯ, одна на все вкладки), а
    ``available`` — «можно ли им пользоваться» (декларация И подтверждение
    процесса, тот же вентиль, что у ``telegram.send``). Канал, который объявлен,
    но не подтверждён, подключён и молчит — так же его называет «Здоровье».
    """
    _configure(owner, domain.tenant_id, channel, enabled=enabled, forbidden_by_law=forbidden)
    if observed:
        _observed(owner, domain.tenant_id, channel, datetime(2026, 9, 10, 8, 30, tzinfo=UTC))
    await _as(client, domain.admin)

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    row = tab[channel]

    assert row["stub_reason"] == expected, (
        f"{channel}: причина {row['stub_reason']!r}, ожидалась {expected!r}"
    )
    assert row["available"] is usable, (
        f"{channel}: available={row['available']}, ожидалось {usable}, "
        f"причина={row['stub_reason']!r}"
    )
    assert not (row["available"] and row["stub_reason"] is not None), (
        "пара «работает и причина» — дефект при любом прочтении"
    )


async def test_the_pair_holds_on_the_card_too_and_not_only_on_the_tab(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Заглушка у клиента — та же пара и та же причина. Две поверхности, один дом.

    Узел, написанный только на вкладку, зелен у реализации, которая на карточке
    считает состояние ВТОРОЙ раз (и ошибётся в ней первым же изменением конфига).
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM, enabled=False)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка была, канал потом выключили.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    row = (await client.get(f"/api/clients/{card.client_id}/channels")).json()[0]

    assert row["available"] is False
    assert row["stub_reason"] == stub_home.ChannelStubReason.NOT_CONFIGURED, (
        f"на карточке причина {row['stub_reason']!r}: человек у карточки и человек у "
        f"настроек читают про один канал разное"
    )


# ---------------------------------------------------------------------------
# D48: экран и процесс говорят про ОДИН контур ОДНО
# ---------------------------------------------------------------------------
#
# Разрыв приёмки № 2, снятый одновременным чтением экрана и логов на ОДНОМ
# состоянии контура (канал `telegram` `enabled=true`, файл секрета — заготовка
# нулевой длины):
#
#   Экран 26      «Telegram · Подключён · сообщений ещё не было», заглушек 0
#   tgingest      {"reason": "not_configured", "reasons": ["not_configured"]}
#   channel list  заглушка   not_configured
#
# Причина: `enabled` считался ДВУМЯ способами. Читающие поверхности брали
# КОЛОНКУ, процессы и CLI — СЕКРЕТ. Каждое правило верно для своего места,
# неверен их разъезд — и приходится он ровно на состояние по умолчанию свежего
# контура, то есть на самый частый случай.
#
# Дом правила при этом ОДИН и остаётся один (`stub.stub_reasons`); расходился
# только АРГУМЕНТ. Второй копии правила «для экранов» здесь не заводится — это
# и есть предмет последнего узла раздела.


def _observed(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    channel: str,
    moment: datetime,
) -> None:
    """Отметить НАБЛЮДЕНИЕ: процесс сходил в платформу и она ответила.

    Ровно то, что пишет ``cli._tg_touch_channel`` (``update … set last_seen_at =
    now()``), и ровно та колонка, на которую ревизия ``0026`` выдала роли
    приложения КОЛОНОЧНЫЙ грант. Граница «наблюдение пишет процесс, декларацию
    пишет владелец» объявлена там дословно — здесь она только используется.
    """
    owner.execute(
        "update app.messenger_channel set last_seen_at = %s where tenant_id = %s and channel = %s",
        (moment, tenant_id, channel),
    )


async def test_the_default_contour_does_not_offer_a_channel_the_process_cannot_use(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Канал включён, путь к секрету назван, наблюдения НЕТ ⇒ пользоваться им нельзя.

    Это СОСТОЯНИЕ ПО УМОЛЧАНИЮ свежего контура, и до `D48` именно в нём продукт
    показывал человеку работающий канал, а в лог писал заглушку. Измерено на
    приёмке в обеих темах: заглушек на экране **0**, `adminHint: false`.

    С быстрой задачи ``261108-u11`` экран называет такой канал ПОДКЛЮЧЁННЫМ и
    НЕ ПОДТВЕРЖДЁННЫМ («Подключён · успеха ещё не было» — то же, что «Здоровье»),
    а не «не подключён»: причина заглушки — декларация, и владелец канал
    объявил. Несущая половина `D48` при этом цела: ``available`` ложно, значит
    экран не обещает работу, которой процесс дать не может, и не печатает
    дату ответа платформы, которой не было.

    Вторая половина — ИСХОД причины там, где канала владелец НЕ объявлял:
    `not_configured` единственная из пяти, которая чинится человеком, и совет
    «Обратитесь к администратору» обязан оставаться достижимым.
    """
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _as(client, domain.admin)

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    row = tab[TELEGRAM]

    assert (row["stub_reason"], row["available"]) == (None, False), (
        f"объявленный и не подтверждённый канал: причина {row['stub_reason']!r}, "
        f"available={row['available']} — ожидались «подключён» и «пользоваться нельзя»"
    )
    assert (row["last_seen_at"], row["last_success_at"]) == (None, None), (
        "у канала, в который процесс не ходил, есть дата — это выдуманный факт"
    )

    absent = tab[CALL]
    assert absent["stub_reason"] == stub_home.ChannelStubReason.NOT_CONFIGURED, absent
    assert stub_home.resolution(stub_home.ChannelStubReason(absent["stub_reason"])) == "admin", (
        "исход причины не «чинится администратором» — значит единственный исполнимый "
        "совет человеку по-прежнему недостижим ни на одном экране"
    )


async def test_the_confirmed_channel_is_not_stubbed_and_the_node_is_not_vacuous(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Вторая половина: канал, который процесс ПОДТВЕРДИЛ, заглушкой не становится.

    Без неё узел выше зелен и у реализации, которая заглушила канал ВСЕГДА, —
    то есть у починки, выключившей продукт целиком.
    """
    _configure(owner, domain.tenant_id, TELEGRAM)
    _observed(owner, domain.tenant_id, TELEGRAM, datetime(2026, 9, 10, 8, 30, tzinfo=UTC))
    await _as(client, domain.admin)

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    assert tab[TELEGRAM]["stub_reason"] is None, (
        f"подтверждённый канал заглушён причиной {tab[TELEGRAM]['stub_reason']!r}"
    )
    assert tab[TELEGRAM]["available"] is True


async def test_the_card_reads_the_same_fact_as_the_tab_about_an_unconfirmed_channel(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Карточка и вкладка — ОДНО правило и ОДИН аргумент, а не копия для экранов.

    Узел, написанный только на вкладку, зелен у реализации, которая согласовала
    аргумент в одном месте и оставила колонку во втором; тогда человек у
    карточки и человек у настроек читают про один канал разное — ровно
    предъявленный дефект, только между двумя экранами вместо экрана и лога.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-9001")
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100901",
        sender="tg-9001",
        text="Канал включили, токен ещё не положили.",
        moment=OPENED_AT,
        external="-100901:1",
    )

    await _as(client, domain.admin)
    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    card_row = (await client.get(f"/api/clients/{card.client_id}/channels")).json()[0]

    assert card_row["stub_reason"] == tab[TELEGRAM]["stub_reason"], (
        f"карточка говорит {card_row['stub_reason']!r}, вкладка — {tab[TELEGRAM]['stub_reason']!r}"
    )
    assert card_row["available"] == tab[TELEGRAM]["available"]
    # Объявлен, не подтверждён: подключён (причины нет) и пользоваться нельзя —
    # быстрая задача `261108-u11`. Композер карточки печатает на этом своё слово.
    assert (card_row["stub_reason"], card_row["available"]) == (None, False), card_row


async def test_the_reading_surface_and_the_process_answer_the_same_on_the_same_contour(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    tmp_path: Path,
) -> None:
    """ГЕЙТ РАЗРЫВА № 2: экран и процесс не расходятся в том, РАБОТАЕТ ли канал.

    Производителей ДВА, и вторым быть обязано: процесс читает СЕКРЕТ (он может),
    API читает ДЕКЛАРАЦИЮ и НАБЛЮДЕНИЕ (доступа к секрету у него нет и не должно
    быть — та же модель, по которой у него нет пароля владельца). Сверяется
    поэтому не способ, а ОТВЕТ на вопрос `D48`: «можно ли пользоваться каналом».
    Экран говорит «можно» (``available``) ровно тогда, когда процесс не пишет
    ни одной причины заглушки.

    **Причины на заготовке секрета расходятся, и это названная цена**, а не
    пропуск (быстрая задача ``261108-u11``): процесс пишет ``not_configured``
    (секрета нет), а экран — «подключён, не подтверждён» (владелец канал
    объявил): так же его называет «Здоровье», и соседние вкладки больше не
    говорят про один канал «не подключён» и «молчит». Расхождение утверждается
    здесь ЯВНО: правка, вернувшая экрану ``not_configured``, покраснеет и
    заставит выбрать прочтение заново, а не сменит его молча.

    Обстановки две, и обе несущие:

    * секрет — ЗАГОТОВКА НУЛЕВОЙ ДЛИНЫ, наблюдения нет (состояние приёмки);
    * секрет положен, процесс сходил и платформа ответила.

    Узел на одной обстановке зелен у реализации, которая заглушает всегда либо
    не заглушает никогда.
    """
    from corecrm import cli

    empty = tmp_path / "telegram_token"
    empty.write_text("", encoding="utf-8")
    filled = tmp_path / "telegram_token_real"
    filled.write_text("123456:AA-real-looking-token", encoding="utf-8")

    async def screen_says() -> tuple[bool, str | None]:
        tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
        usable: bool = tab[TELEGRAM]["available"]
        reason: str | None = tab[TELEGRAM]["stub_reason"]
        return usable, reason

    def process_says(token_file: Path) -> str | None:
        live = cli._tg_stub_reasons(
            cli._ChannelRow(
                tenant_id=domain.tenant_id,
                channel=TELEGRAM,
                token_file=str(token_file),
                forbidden_by_law=False,
                last_seen_at=None,
            )
        )
        return live[0].value if live else None

    _configure(owner, domain.tenant_id, TELEGRAM)
    owner.execute(
        "update app.messenger_channel set token_file = %s where tenant_id = %s and channel = %s",
        (str(empty), domain.tenant_id, TELEGRAM),
    )
    await _as(client, domain.admin)

    assert process_says(empty) == stub_home.ChannelStubReason.NOT_CONFIGURED.value
    usable, reason = await screen_says()
    assert usable is (process_says(empty) is None), (
        "на пустой заготовке секрета экран предлагает канал, которым процесс "
        "пользоваться не может, — это и есть разрыв № 2"
    )
    assert reason is None, (
        f"экран называет объявленный канал причиной {reason!r}: «Мессенджеры» снова "
        "говорят «не подключён» там, где «Здоровье» говорит «молчит» (261108-u11)"
    )

    owner.execute(
        "update app.messenger_channel set token_file = %s where tenant_id = %s and channel = %s",
        (str(filled), domain.tenant_id, TELEGRAM),
    )
    _observed(owner, domain.tenant_id, TELEGRAM, datetime(2026, 9, 10, 8, 30, tzinfo=UTC))

    assert process_says(filled) is None
    assert await screen_says() == (True, None), (
        "на положенном секрете и подтверждённом канале экран и процесс говорят разное"
    )


def test_the_rule_of_the_stub_keeps_exactly_one_home_in_the_read_path() -> None:
    """Правило заглушки в пути чтения зовётся ровно ИЗ ОДНОГО места — на ВСЕХ вкладках.

    `D48` чинится СОГЛАСОВАНИЕМ АРГУМЕНТА, а не второй копией правила для
    экранов. Вторая копия зелена на любом узле состояния — она отвечает
    уверенно и неправильно, а не падает, — поэтому её отсутствие утверждается
    разбором, а не договорённостью.

    **Путей чтения два, а не один** (быстрая задача ``261108-u11``): второй
    вызов правила с ДРУГИМ аргументом жил в ``queries/health.py``, и вкладки
    «Мессенджеры» и «Здоровье» говорили про один канал противоположное.
    Поэтому разбирается и он: правило зовёт ровно ``channels.channel_stub``, а
    «Здоровье» до правила доходит только через неё.
    """

    def callers_of(path: Path, names: set[str]) -> list[str]:
        tree = ast.parse(path.read_text("utf-8"))
        return [
            holder.name
            for holder in ast.walk(tree)
            if isinstance(holder, ast.FunctionDef | ast.AsyncFunctionDef)
            for call in ast.walk(holder)
            if isinstance(call, ast.Call)
            and (
                (isinstance(call.func, ast.Attribute) and call.func.attr in names)
                or (isinstance(call.func, ast.Name) and call.func.id in names)
            )
        ]

    queries = SOURCE_ROOT / "app" / "queries"
    rule = {"stub_reason", "stub_reasons", "channel_is_working"}
    assert callers_of(queries / "channels.py", {"stub_reason", "stub_reasons"}) == [
        "channel_stub"
    ], "правило заглушки в channels.py зовётся не ровно из channel_stub"
    assert callers_of(queries / "health.py", rule) == [], (
        "«Здоровье» зовёт правило заглушки само — у аргумента `enabled` второй "
        "производитель, и вкладки разойдутся молча"
    )
    assert callers_of(queries / "health.py", {"channel_stub"}), (
        "«Здоровье» не берёт причину у channel_stub — сверять нечего"
    )


# ---------------------------------------------------------------------------
# Пометка контура — из реестра, а не из списка имён
# ---------------------------------------------------------------------------


async def test_the_perimeter_mark_comes_from_the_registry_and_moves_with_it(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пометка «данные выходят за контур» — свойство КАНАЛА и один дом.

    Доказывается переносом свойства в реестре: у канала, которому реестр
    поменял пометку, меняется и ответ. Узел, утверждающий только «у WhatsApp
    ``true``», зелен и у запроса, сравнивающего имя канала со строкой.

    **Это двенадцатое звено цепочки критерия 2** (``test_api_contract_chain.py``):
    для канала без идентичностей Экран 26 — единственное место, где человек
    пометку физически может увидеть.
    """
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _as(client, domain.admin)

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    assert tab[WHATSAPP]["out_of_perimeter"] is True, "пометка не доехала до единственного места"
    assert tab[TELEGRAM]["out_of_perimeter"] is False

    moved = MappingProxyType(
        {
            key: registry.Channel(
                key=entry.key,
                label=entry.label,
                out_of_perimeter=not entry.out_of_perimeter,
                inherent_stub=entry.inherent_stub,
            )
            for key, entry in registry.CHANNELS.items()
        }
    )
    monkeypatch.setattr(registry, "CHANNELS", moved)
    after = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}

    assert after[TELEGRAM]["out_of_perimeter"] is True, (
        "реестр сказал «выходит за контур», ответ говорит прежнее — значит пометка "
        "посчитана вторым домом и разойдётся с реестром молча"
    )
    assert after[WHATSAPP]["out_of_perimeter"] is False


async def test_the_operator_travels_with_the_mark_and_is_not_invented_by_the_screen(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Имя того, к кому уходят данные, приезжает С СЕРВЕРА и из ТОГО ЖЕ дома.

    **Узел заведён потому, что отсутствие производителя было ОБЪЯВЛЕНО**
    (``D5``, план ``07-04``): текст пометки — «Переписка {WhatsApp} идёт через
    серверы {Meta} и не остаётся внутри контура» — требует двух имён, и второго
    не отдавал никто. Запись «Meta» во фронтенде была бы вторым списком имён
    каналов, запрещённым ``07-UI-SPEC`` § Экран 25 прямым текстом.

    Доказывается ПЕРЕНОСОМ в реестре, как и сама пометка: узел, утверждающий
    только «у WhatsApp написано Meta», зелен и у компонента, который это имя
    выдумал.
    """
    _configure(owner, domain.tenant_id, TELEGRAM)
    await _as(client, domain.admin)

    tab = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}
    assert tab[WHATSAPP]["perimeter_operator"] == "Meta", (
        "пометка называет, КУДА уйдут данные, и без имени оператора договаривает "
        "половину предложения"
    )
    assert tab[TELEGRAM]["perimeter_operator"] is None, (
        "у канала внутри контура оператора нет: имя рядом с «не выходит за контур» "
        "означает, что одно из двух утверждений неверно"
    )

    renamed = MappingProxyType(
        {
            key: registry.Channel(
                key=entry.key,
                label=entry.label,
                out_of_perimeter=entry.out_of_perimeter,
                inherent_stub=entry.inherent_stub,
                perimeter_operator=(
                    "Другой оператор" if entry.perimeter_operator is not None else None
                ),
            )
            for key, entry in registry.CHANNELS.items()
        }
    )
    monkeypatch.setattr(registry, "CHANNELS", renamed)
    after = {row["channel"]: row for row in (await client.get("/api/settings/messengers")).json()}

    assert after[WHATSAPP]["perimeter_operator"] == "Другой оператор", (
        "реестр назвал другого оператора, ответ говорит прежнее — значит имя "
        "посчитано вторым домом и разойдётся с реестром молча"
    )


def test_a_channel_that_leaves_the_perimeter_must_name_the_operator() -> None:
    """Признак и имя идут ПАРОЙ, и расхождение роняет импорт, а не молчит.

    Обе половины: канал «выходит за контур» без имени — половина предложения на
    экране; имя у канала, который контур не покидает, — два утверждения, из
    которых одно неверно, а какое, неизвестно.
    """
    with pytest.raises(RuntimeError, match="не назвал оператора"):
        registry._named_operators(
            {"x": registry.Channel(key="x", label="X", out_of_perimeter=True)}
        )
    with pytest.raises(RuntimeError, match="назван оператор"):
        registry._named_operators(
            {
                "y": registry.Channel(
                    key="y", label="Y", out_of_perimeter=False, perimeter_operator="Кто-то"
                )
            }
        )


def test_the_declared_registry_passes_the_same_check() -> None:
    """Вторая половина: законный реестр через ту же проверку проходит.

    Без неё проверка, отвергающая всё подряд, была бы неотличима от работающей.
    """
    assert registry._named_operators(registry.CHANNELS) is not None


# ---------------------------------------------------------------------------
# Имени канала в пути чтения нет — и это проверено разбором, а не грепом
# ---------------------------------------------------------------------------


def _code_strings(source: str) -> list[str]:
    """Строковые константы КОДА: без докстрок и без комментариев.

    Гейт, красный на собственном объяснении, живёт недолго — его сужают, потом
    выключают (урок фазы 6). Поэтому докстроки исключаются разбором, а не
    надеждой на то, что в них не встретится имя канала.
    """
    tree = ast.parse(source)
    docs: set[int] = set()
    for holder in ast.walk(tree):
        if isinstance(holder, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body: list[Any] = list(getattr(holder, "body", []))
            first = body[0] if body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docs.add(id(first.value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def _channel_literals(source: str) -> list[str]:
    """Имена каналов, встреченные в строковых константах кода.

    Перебирается ЖИВОЙ реестр, а не список имён: узел, читающий свой список,
    слеп к шестому каналу ровно так же, как код, который он сторожит (`07-02`).

    ПРИЗНАК СУЖЕН ДВАЖДЫ, И ОБА СУЖЕНИЯ ДОКАЗАНЫ ЗАМЕРОМ (план ``09-14``)
    ---------------------------------------------------------------------

    Прежняя редакция искала имя канала ПОДСТРОКОЙ где угодно, и на фазе 9 это
    покрасило два места, из которых ни одно ветвлением по каналу не является:

    * ``'... from app.call as v ...'`` — имя ТАБЛИЦЫ. Провенанс звонка обязан
      как-то называться, и называется он именем канала: запретить это значило бы
      требовать, чтобы таблица разговоров звалась иначе, чем разговоры;
    * ``'CallChannelState'`` в ``__all__`` — имя КЛАССА. ``call`` внутри
      ``CallChannelState`` — часть слова, а не ключ.

    Поэтому имя считается ключом канала, только если оно стоит ОТДЕЛЬНЫМ словом
    (``CallChannelState`` перестаёт совпадать) и не является хвостом
    квалифицированного идентификатора (``app.call`` перестаёт совпадать). Оба
    сужения держат канарейки ниже — и КАЖДАЯ проверяет ОБЕ стороны: что
    законное проходит И что запрещённое по-прежнему краснеет. Сужение без второй
    половины неотличимо от выключения гейта.
    """
    found: list[str] = []
    for text in _code_strings(source):
        lowered = text.lower()
        found.extend(
            key
            for key in registry.CHANNELS
            if re.search(rf"(?<![.\w]){re.escape(key)}(?!\w)", lowered) is not None
        )
    return found


def test_the_read_path_never_compares_a_channel_name_with_a_literal() -> None:
    """Ни в SQL, ни в модели ответа имени канала нет.

    Второй список имён каналов — второй дом факта ``out_of_perimeter``; он
    разойдётся с реестром в день, когда канал прибавится, и разойдётся МОЛЧА.
    """
    offenders: dict[str, list[str]] = {}
    for path in READ_PATH:
        assert path.exists(), f"{path.name} не существует — сторожить нечего"
        found = _channel_literals(path.read_text("utf-8"))
        if found:
            offenders[path.name] = found
    assert not offenders, (
        f"имя канала прибито в пути чтения: {offenders}. Свойство канала приезжает из "
        f"реестра (app/messenger/channels.py), иначе домов становится два"
    )


def test_the_reader_finds_a_planted_literal() -> None:
    """Первая половина: подсаженное сравнение прибор находит."""
    planted = "mark = True if key == 'whatsapp' else False\n"
    assert _channel_literals(planted) == [WHATSAPP]


def test_the_reader_ignores_the_prose_that_explains_the_rule() -> None:
    """Вторая половина: то же имя в докстроке и в комментарии прибором не считается.

    Без неё узел выше был бы «зелёным на пустом множестве» ровно до первого
    абзаца, объясняющего, почему WhatsApp — заглушка.
    """
    prose = '"""Пометку несёт whatsapp, а не telegram."""\n# telegram тоже упомянут\nx = 1\n'
    assert _channel_literals(prose) == []


def test_the_reader_skips_a_qualified_table_name_and_still_finds_a_bare_key() -> None:
    """СУЖЕНИЕ 1 — квалифицированное имя таблицы, и ОБЕ его стороны.

    Провенанс звонка лежит в ``app.call``, и таблица обязана как-то называться.
    Но сужение, проверенное только с законной стороны, неотличимо от выключения:
    вторая половина требует, чтобы ГОЛЫЙ ключ в том же SQL по-прежнему краснел.
    """
    lawful = 'SQL = "select v.id from app.call as v where v.client_id = %s"\n'
    assert _channel_literals(lawful) == []

    planted = "SQL = \"select id from public.interaction where channel = 'call'\"\n"
    assert _channel_literals(planted) == ["call"], (
        "сужение съело и голый ключ: предикат по имени канала в SQL — это второй дом "
        "реестра, и он обязан краснеть"
    )


def test_the_reader_skips_a_camel_case_class_name_and_still_finds_a_comparison() -> None:
    """СУЖЕНИЕ 2 — имя класса, и ОБЕ его стороны.

    ``call`` внутри ``CallChannelState`` — часть слова, а не ключ канала.
    Вторая половина: сравнение с тем же ключом отдельным словом краснеет.
    """
    lawful = '__all__ = ["CallChannelState", "MessagingChannelState"]\n'
    assert _channel_literals(lawful) == []

    planted = "shape = CallChannelState if key == 'call' else MessagingChannelState\n"
    assert _channel_literals(planted) == ["call"], (
        "форму строки выбирает ИСТОЧНИК, а не имя канала: это ровно то ветвление, "
        "ради запрета которого гейт и написан"
    )


def test_the_router_records_the_boundary_and_the_silence_about_the_second_home() -> None:
    """Два решения роутера объявлены УЗЛОМ, а не прозой (приём ``07-03``).

    Первое: граница с ``CHAN-12`` — сводное состояние ВСЕХ каналов с
    диагностикой не строится здесь, потому что требования на него у фазы нет.
    Второе: чтение состояния точкой эмиссии второго дома заглушки НЕ является —
    строка на каждый рендер утопила бы лог тем самым событием, ради которого он
    ведётся. Проза выпадает молча вместе с первым рефакторингом докстроки.
    """
    router = SOURCE_ROOT / "api" / "messenger.py"
    assert router.exists(), "роутера состояния канала нет — объявлять нечего"
    doc = ast.get_docstring(ast.parse(router.read_text("utf-8"))) or ""
    for claim in (
        "CHAN-12",
        "диагностик",
        "точкой эмиссии",
        "STUB_EMISSION_SITES",
        "на каждый рендер",
    ):
        assert claim in doc, f"из объявления решений роутера пропало: «{claim}»"


# ---------------------------------------------------------------------------
# Очередь исходящих — ПО СЕССИИ
# ---------------------------------------------------------------------------


def _queue_row(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    interaction_id: uuid.UUID | None,
    chat: str,
    body: str,
    state: str,
    failure: str | None = None,
) -> int:
    """Строка очереди исходящих владельцем.

    Продуктовый путь постановки в очередь (``telegram.send``) и продуктовый путь
    смены состояния (двери ``outbound_claim``/``outbound_mark``) доказаны своими
    узлами планов ``07-06`` и ``07-08``; предмет ЭТИХ узлов — ЧТЕНИЕ, и обстановка
    «строка в состоянии X» строится прямо, чтобы четыре состояния не требовали
    четырёх прогонов отправителя.
    """
    row = owner.execute(
        "insert into app.outbound_message"
        " (tenant_id, channel, chat_key, body, interaction_id, state, failure)"
        " values (%s, %s, %s, %s, %s, %s, %s) returning id",
        (tenant_id, TELEGRAM, chat, body, interaction_id, state, failure),
    ).fetchone()
    assert row is not None
    return int(row[0])


async def test_the_queue_shows_what_has_not_left_this_session_yet(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Три состояния очереди видны, ``sent`` не отдаётся ВОВСЕ.

    Ушедшее сообщение есть реплика сессии: показать его и в ленте, и в очереди
    значило бы удвоить факт, а человек прочитал бы это как «отправилось дважды».
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    session = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Когда пришлёте счёт?",
        moment=OPENED_AT,
        external="-100441:1",
    )
    assert session.interaction_id is not None
    planted = {
        state: _queue_row(
            owner,
            domain.tenant_id,
            interaction_id=session.interaction_id,
            chat="-100441",
            body=f"Ответ в состоянии {state}.",
            state=state,
        )
        for state in ("queued", "sending", "failed", "sent")
    }

    await _as(client, domain.admin)
    response = await client.get(f"/api/interactions/{session.interaction_id}/outbound")

    assert response.status_code == 200, response.text
    seen = {row["id"]: row["state"] for row in response.json()}
    assert set(seen) == {str(planted[state]) for state in ("queued", "sending", "failed")}, (
        f"очередь отдала {seen}. Ожидались три незавершённых состояния и ни одного «sent»: "
        f"ушедшее сообщение — строка сессии, а не строка очереди"
    )
    assert str(planted["sent"]) not in seen


async def test_a_message_of_another_session_never_reaches_your_surface(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Обстановка ВНУТРИКЛИЕНТСКАЯ: две сессии ОДНОГО клиента одного тенанта.

    Кросс-тенантная проба здесь холоста (случай №1 каталога: её удержала бы
    ``tenant_isolation``), и даже «два клиента» было бы слабее: у одного клиента
    бывает несколько сессий, а поверхность ответа стоит внутри ОДНОЙ раскрытой
    переписки. Текст, набранный в другом чате, в ней — чужой.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    mine = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Первый чат.",
        moment=OPENED_AT,
        external="-100441:1",
    )
    neighbour = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100442",
        sender="tg-4471",
        text="Второй чат того же клиента.",
        moment=OPENED_AT,
        external="-100442:1",
    )
    assert mine.interaction_id is not None and neighbour.interaction_id is not None
    assert mine.interaction_id != neighbour.interaction_id, "обстановки из двух сессий нет"

    _queue_row(
        owner,
        domain.tenant_id,
        interaction_id=mine.interaction_id,
        chat="-100441",
        body="Мой ответ.",
        state="queued",
    )
    stranger = _queue_row(
        owner,
        domain.tenant_id,
        interaction_id=neighbour.interaction_id,
        chat="-100442",
        body="Ответ соседней переписки.",
        state="queued",
    )

    await _as(client, domain.admin)
    listed = (await client.get(f"/api/interactions/{mine.interaction_id}/outbound")).json()

    texts = [row["text"] for row in listed]
    assert texts == ["Мой ответ."], (
        f"в поверхности ответа оказалось {texts}. Сообщение соседней переписки — чужой "
        f"текст в своём окне, и это утечка ВНУТРИ тенанта"
    )
    assert str(stranger) not in {row["id"] for row in listed}


async def test_the_queue_of_a_session_you_cannot_see_answers_as_if_it_did_not_exist(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Чужая сессия и несуществующая отвечают ОДИНАКОВО (D-18, правило 4).

    Различие раскрыло бы существование записи: «нет такой» против «не ваша» —
    это уже ответ на вопрос «а есть ли у них такой клиент». Обстановка
    внутритенантная: карточка администратора, спрашивает менеджер.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    session = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка карточки администратора.",
        moment=OPENED_AT,
        external="-100441:1",
    )
    assert session.interaction_id is not None
    hidden = "Ответ, которого менеджер видеть не должен."
    _queue_row(
        owner,
        domain.tenant_id,
        interaction_id=session.interaction_id,
        chat="-100441",
        body=hidden,
        state="queued",
    )

    await _as(client, domain.admin)
    mine = await client.get(f"/api/interactions/{session.interaction_id}/outbound")
    assert [row["text"] for row in mine.json()] == [hidden], (
        "видящий карточку не получил очереди своей сессии — рубеж закрыт в обе стороны"
    )

    await _as(client, domain.manager)
    theirs = await client.get(f"/api/interactions/{session.interaction_id}/outbound")
    nowhere = await client.get(f"/api/interactions/{uuid.uuid4()}/outbound")

    assert theirs.status_code == nowhere.status_code == 200, theirs.text
    assert theirs.json() == nowhere.json() == [], (
        f"чужая сессия ответила {theirs.json()}, несуществующая — {nowhere.json()}. "
        f"Разные ответы означают, что отказ рассказал о существовании записи"
    )


async def test_the_failure_key_comes_from_the_closed_dictionary_of_two(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Неизвестного ключа провала не бывает по построению — CHECK ревизии ``0027``.

    Утверждаются обе стороны: ключ, который доехал, принадлежит закрытому
    словарю двух, а строка без провала отдаёт ``null``, а не пустую строку —
    «не отправлено без причины» и «причина неизвестна» это разные вещи.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    session = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Вопрос клиента.",
        moment=OPENED_AT,
        external="-100441:1",
    )
    assert session.interaction_id is not None
    for key in sorted(outbound.FAILURES):
        _queue_row(
            owner,
            domain.tenant_id,
            interaction_id=session.interaction_id,
            chat="-100441",
            body=f"Провал {key}.",
            state="failed",
            failure=key,
        )
    _queue_row(
        owner,
        domain.tenant_id,
        interaction_id=session.interaction_id,
        chat="-100441",
        body="Ещё не уходило.",
        state="queued",
    )

    await _as(client, domain.admin)
    listed = (await client.get(f"/api/interactions/{session.interaction_id}/outbound")).json()

    failures = {row["failure"] for row in listed if row["state"] == "failed"}
    assert failures == set(outbound.FAILURES), (
        f"провалы доехали как {failures}, словарь знает {set(outbound.FAILURES)}"
    )
    waiting = [row for row in listed if row["state"] == "queued"]
    assert [row["failure"] for row in waiting] == [None], (
        "у строки без провала причина не пуста — экран покажет причину того, чего не было"
    )


async def test_the_text_of_a_queued_message_travels_whole(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Текст отдаётся ЦЕЛИКОМ: обрезку делает интерфейс, возврат в поле — полный.

    Обрезка на сервере сделала бы «Вернуть в поле» лживым: человек получил бы в
    поле не то, что набирал, и узнал бы об этом после отправки.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    session = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Вопрос клиента.",
        moment=OPENED_AT,
        external="-100441:1",
    )
    assert session.interaction_id is not None
    long_text = "Отвечаем подробно. " * 40
    _queue_row(
        owner,
        domain.tenant_id,
        interaction_id=session.interaction_id,
        chat="-100441",
        body=long_text,
        state="queued",
    )

    await _as(client, domain.admin)
    row = (await client.get(f"/api/interactions/{session.interaction_id}/outbound")).json()[0]

    assert row["text"] == long_text, (
        f"текст доехал длиной {len(row['text'])} из {len(long_text)} — «Вернуть в поле» "
        f"вернёт человеку не то, что он набирал"
    )


async def test_an_empty_queue_is_an_empty_list_and_not_a_refusal(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Пустая очередь ⇒ пустой список: блок на экране просто не появляется (D-72).

    404 означал бы «такой переписки нет», и экран показал бы ошибку там, где
    происходит нормальное: человек ничего не отправлял.
    """
    card = _card(owner, domain.tenant_id, responsible=domain.admin.user_id, name="Ветропарк")
    _identity(owner, domain.tenant_id, card, "tg-4471")
    _configure(owner, domain.tenant_id, TELEGRAM)
    session = await _reply(
        database,
        domain,
        channel=TELEGRAM,
        chat="-100441",
        sender="tg-4471",
        text="Переписка без единого ответа из CRM.",
        moment=OPENED_AT,
        external="-100441:1",
    )

    await _as(client, domain.admin)
    response = await client.get(f"/api/interactions/{session.interaction_id}/outbound")

    assert response.status_code == 200, response.text
    assert response.json() == []


def test_the_queue_dictionaries_have_one_home_each() -> None:
    """Словари состояний и провалов порождены из ЕДИНСТВЕННЫХ домов.

    Второй список тех же ключей разошёлся бы с первым молча: контракт экрана не
    падает от лишнего значения — он просто перестаёт его переводить. Поэтому
    множества сверяются здесь, а не читаются глазами в двух файлах.
    """
    from corecrm.app.queries import channels as queries

    assert set(queries.QUEUE_STATES) == {
        outbound.STATE_QUEUED,
        outbound.STATE_SENDING,
        outbound.STATE_FAILED,
    }, f"состояния очереди разошлись с домом отправителя: {queries.QUEUE_STATES}"
    assert outbound.STATE_SENT not in queries.QUEUE_STATES, (
        "«sent» попал в состояния очереди — ушедшее сообщение стало бы строкой очереди "
        "и строкой сессии одновременно"
    )
    assert set(queries.QUEUE_FAILURES) == set(outbound.FAILURES), (
        f"провалы разошлись с домом отправителя: {queries.QUEUE_FAILURES}"
    )


def _queue_inserts(source: str) -> list[str]:
    """Строковые константы кода, которые ПИШУТ в очередь исходящих.

    Разбор, а не греп: объяснение правила, написанное рядом, красить прибор не
    имеет права (урок фазы 6). Смежные литералы Python склеивает при разборе,
    поэтому запрос, собранный из пяти строк, приезжает сюда одной.
    """
    return [text for text in _code_strings(source) if "insert into app.outbound_message" in text]


def test_every_product_writer_of_the_queue_names_the_session() -> None:
    """Строка очереди БЕЗ сессии не видна ни на одном экране — и молча.

    Чтение очереди соединяется с ``public.interaction``: это вторая половина
    скоупа, и снять её нельзя. Цена соединения названа здесь и стережётся
    здесь же: строка, положенная без ``interaction_id``, не покажется нигде и
    не уронит ничего — ровно тот класс, который фаза ловит весь свой срок
    («механизм написан без пути, которым его видно»).

    Сегодня такой строки не бывает: единственный писатель — команда
    ``telegram.send`` — требует ``interaction_id`` полем модели. Утверждение
    держит разбор исходников, а не дисциплина следующего писателя.
    """
    writers: dict[str, list[str]] = {}
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        found = _queue_inserts(path.read_text("utf-8"))
        if found:
            writers[path.relative_to(SOURCE_ROOT).as_posix()] = found
    assert writers, "писателей очереди в дереве не нашлось — прибор зелен на пустом множестве"
    silent = {
        where: statements
        for where, statements in writers.items()
        if any("interaction_id" not in text for text in statements)
    }
    assert not silent, (
        f"в очередь пишут без сессии: {sorted(silent)}. Такая строка не видна ни на одном "
        f"экране и не роняет ничего — её просто нет для человека"
    )


def test_the_writer_reader_sees_an_insert_that_forgets_the_session() -> None:
    """Вторая половина прибора: подсаженный писатель без сессии находится.

    Без неё узел выше был бы зелен и у разбора, который не находит ничего.
    """
    planted = (
        'SQL = ("insert into app.outbound_message"\n'
        '    " (tenant_id, channel, chat_key, body, state)"\n'
        "    \" values (%s, %s, %s, %s, 'queued')\")\n"
    )
    found = _queue_inserts(planted)
    assert len(found) == 1, f"разбор не увидел писателя: {found}"
    assert "interaction_id" not in found[0]


def test_the_query_records_why_the_queue_is_asked_by_session() -> None:
    """Решение «по сессии, а не по клиенту» объявлено УЗЛОМ, а не прозой.

    У клиента бывает несколько каналов и несколько сессий, а поверхность ответа
    одна и стоит внутри конкретной раскрытой переписки (P7-08). Записанное
    прозой выпадает вместе с первым рефакторингом докстроки; следующий читатель
    «обобщит» запрос до клиента и сведёт в одно окно чужие тексты.
    """
    module = SOURCE_ROOT / "app" / "queries" / "channels.py"
    doc = ast.get_docstring(ast.parse(module.read_text("utf-8"))) or ""
    for claim in ("по СЕССИИ", "несколько сессий", "P7-08"):
        assert claim in doc, f"из объявления «очередь по сессии» пропало: «{claim}»"
