"""CLIENT-11: неопознанное не пропадает и не создаёт клиента молча — очередь триажа.

Триаж — то место, где exact-match-строгость фазы встречается с реальностью:
письмо с адреса без identity НЕ становится историей само и НЕ рождает клиента.
Оно ложится в явную очередь, а решение — всегда команда человека через шину
(аудит и откат бесплатно): «это клиент X», «новый клиент», «шум».

Узлы выписаны в Wave 0 против настоящих Dovecot и БД. Полезные нагрузки команд
``triage.*`` — предположение Wave 0, сосредоточенное в маленьких помощниках
ниже: план 03-09 выправит вызовы, не меняя СМЫСЛА сценариев (правка смысла —
запись в SUMMARY).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

pytest.importorskip(
    "corecrm.app.commands.triage_attach",
    reason="активируется планом 03-09: команд триажа ещё нет",
)
#: Сценариям нужен и ingest (письмо попадает в очередь только через него);
#: заодно переиспользуется его Wave-0-шов ``_ingest_pass`` — одно определение,
#: а не вторая копия, которая разошлась бы с первой молча.
mail = pytest.importorskip(
    "tests.integration.test_mail_ingest",
    reason="активируется планом 03-06: модуля corecrm.app.mail.ingest ещё нет",
)

from tests.integration import test_auth, test_bus  # noqa: E402
from tests.integration.conftest import DovecotImap  # noqa: E402

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Адрес, для которого identity НЕТ, — предмет всей очереди.
UNKNOWN_ADDR = "p.grachev@severles.ru"

#: Второй адрес того же домена — уже привязанный: топливо trgm-подсказки
#: «похоже на» в узле видимости.
KNOWN_SAME_DOMAIN = "a.karpov@severles.ru"


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def mailbox_user(
    owner: psycopg.Connection[TupleRow], domain: Contour, dovecot_imap: DovecotImap
) -> str:
    """Пользователь Dovecot + строка ``app.mailbox`` под него.

    Шов Wave 0 выправлен: ``corecrm ingest --once`` берёт координаты ящика из
    ``app.mailbox`` (03-06), поэтому конфиг заводится помощником
    ``_register_mailbox`` из test_mail_ingest — одним определением на все
    файлы, а не копией.
    """
    user = f"triage-{domain.tenant_id.hex[:12]}"
    mail._register_mailbox(owner, domain, dovecot_imap, user)
    return user


def _unknown_letter(msgid: str, subject: str, *, references: tuple[str, ...] = ()) -> bytes:
    """Письмо от неопознанного адреса; References — для узла «вся группа»."""
    msg = EmailMessage()
    msg["Message-ID"] = msgid
    msg["From"] = UNKNOWN_ADDR
    msg["To"] = mail.CRM_ADDR
    msg["Subject"] = subject
    msg["Date"] = format_datetime(mail.BASE_DT + timedelta(minutes=len(references)))
    if references:
        msg["References"] = " ".join(references)
        msg["In-Reply-To"] = references[-1]
    msg.set_content("Здравствуйте! Интересует поставка пиломатериалов в сентябре.")
    return bytes(msg)


def _ingest_unknown(
    dsn: str,
    domain: Contour,
    dovecot: DovecotImap,
    user: str,
    letters: tuple[bytes, ...],
) -> None:
    mail._append_all(dovecot, user, letters)
    # ``corecrm ingest --once`` внутри зовёт ``asyncio.run()``; async-узлы этого
    # файла держат цикл событий в своём потоке, и повторный run в нём — ошибка
    # рантайма. Проход уходит в отдельный поток; ожидание синхронное, так что
    # конкуренции за окружение (_ingest_pass правит CORECRM_DATABASE_URL) нет.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(mail._ingest_pass, dsn, domain, dovecot, user).result()


def _open_items(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[uuid.UUID]:
    return [
        row[0]
        for row in conn.execute(
            "select id from app.triage_item where tenant_id = %s and status = 'open'"
            " order by created_at",
            (tenant_id,),
        )
    ]


def _queue_message_ids(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[uuid.UUID]:
    """Письма открытых строк очереди — ДЕЙСТВУЮЩИЙ ключ команд триажа.

    План 03-09 (решение блокера, вариант a) ключует все четыре команды
    ``mail_message_id``: у rule-classified шума строки очереди нет вовсе, и
    единый ключ обеих вкладок — письмо, а не item.
    """
    return [
        row[0]
        for row in conn.execute(
            "select mail_message_id from app.triage_item"
            " where tenant_id = %s and status = 'open' order by created_at",
            (tenant_id,),
        )
    ]


def _classifications(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "select classification from app.mail_message where tenant_id = %s",
            (tenant_id,),
        )
    ]


def _seed_contact(
    conn: psycopg.Connection[TupleRow],
    domain: Contour,
    client_id: uuid.UUID,
    *,
    identity_value: str | None = None,
) -> uuid.UUID:
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, "Алексей Карпов", "снабжение"),
    )
    if identity_value is not None:
        conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'email', %s)",
            (uuid.uuid4(), domain.tenant_id, contact_id, identity_value),
        )
    return contact_id


async def _feed(http: AsyncClient, client_id: uuid.UUID) -> list[dict[str, Any]]:
    response = await http.get(f"/api/clients/{client_id}/history")
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def _candidates(http: AsyncClient, mail_message_id: uuid.UUID) -> list[str]:
    """Идентификаторы клиентов-кандидатов письма (блок «Похоже на»).

    Шов Wave 0 выправлен планом 03-09: кандидаты — отдельная ручка
    ``GET /api/triage/{mail_message_id}/candidates``, ключ — письмо. Смысл
    прежний: «кандидаты, которых видит спрашивающий».
    """
    response = await http.get(f"/api/triage/{mail_message_id}/candidates")
    assert response.status_code == 200, response.text
    return [str(candidate["client_id"]) for candidate in response.json()]


# ---------------------------------------------------------------------------
# Неопознанное ложится в очередь — не в историю и не в корзину
# ---------------------------------------------------------------------------


def test_unknown_sender_lands_in_queue(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Письмо без identity: открытый triage_item, interaction НЕТ, письмо цело."""
    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<triage-one@example.test>", "Запрос на поставку"),),
    )

    assert len(_open_items(owner, domain.tenant_id)) == 1
    assert test_bus.count(owner, "public.interaction", domain.tenant_id) == 0
    assert _classifications(owner, domain.tenant_id) == ["triage"], (
        "письмо пропало или классифицировано мимо очереди"
    )


async def test_attach_creates_identity_and_history(
    client: AsyncClient,
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """«Это клиент X»: identity появилась, письмо И ВСЯ ЕГО ГРУППА стали историей.

    «Вся группа» — несущая часть: привязка одного письма из цепочки, оставившая
    остальные в очереди, означала бы разорванный тред в ленте (UI-SPEC: «письмо
    (и вся его цепочка) становится историей клиента»).
    """
    client_id = test_bus.seed_client(owner, domain)
    contact_id = _seed_contact(owner, domain, client_id)
    first = "<thread-root@example.test>"
    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (
            _unknown_letter(first, "Запрос на поставку"),
            _unknown_letter(
                "<thread-reply@example.test>", "Re: Запрос на поставку", references=(first,)
            ),
        ),
    )
    mail_ids = _queue_message_ids(owner, domain.tenant_id)
    assert mail_ids, "очередь пуста — сценарию нечего привязывать"
    await login(client, domain.admin)

    # Шов Wave 0 выправлен планом 03-09: команды ключуются mail_message_id.
    attached = await send(
        client,
        "triage.attach",
        {
            "mail_message_id": str(mail_ids[0]),
            "client_id": str(client_id),
            "contact_id": str(contact_id),
        },
        key=f"attach-{uuid.uuid4()}",
    )
    assert attached.status_code == 200, attached.text
    assert attached.json()["outcome"] == "ok"

    identities = owner.execute(
        "select contact_id, kind, value from public.identity where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert identities == [(contact_id, "email", UNKNOWN_ADDR)], identities

    # Шов Wave 0 выправлен: лента несёт и строку самой привязки (FeedSpec
    # команды — «привязка письма» в copy.ts планом 03-12), поэтому «вся группа»
    # считается по interaction-строкам, а не по длине страницы. Смысл прежний.
    feed = await _feed(client, client_id)
    letters = [item for item in feed if item["source_kind"] == "interaction"]
    assert len(letters) == 2, (feed, "привязано письмо, но не вся его группа")
    assert any(item["tool"] == "triage.attach" for item in feed), (
        "решение о привязке не оставило записи в ленте"
    )

    assert _open_items(owner, domain.tenant_id) == [], "item не закрыт решением"


async def test_new_client_single_action(
    client: AsyncClient,
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """«Новый клиент»: клиент + лицо + identity + привязка — ОДНИМ действием.

    Одна команда = одна единица отката: откат «нового клиента» обязан убрать
    всё разом, а не оставить лицо без клиента или identity без лица.
    """
    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<new-client@example.test>", "Первое обращение"),),
    )
    mail_ids = _queue_message_ids(owner, domain.tenant_id)
    assert mail_ids
    await login(client, domain.admin)

    # Шов Wave 0 выправлен планом 03-09: ключ — mail_message_id; client_id
    # приходит снаружи (механизм client.create — субъект объявляется полем);
    # одно поле «Название» (UI-SPEC, Sheet «Новый клиент из письма»).
    new_client_id = uuid.uuid4()
    created = await send(
        client,
        "triage.new_client",
        {
            "mail_message_id": str(mail_ids[0]),
            "client_id": str(new_client_id),
            "client_name": "ООО «Северлес»",
            "contact_full_name": "Пётр Грачёв",
        },
        key=f"new-client-{uuid.uuid4()}",
    )
    assert created.status_code == 200, created.text
    action_id = created.json()["action_id"]

    journal = test_bus.journal(owner, domain)
    assert len(journal) == 1, (journal, "решение стоило больше одного действия")
    assert journal[0][1] == "triage.new_client"

    clients = owner.execute(
        "select id from public.client where tenant_id = %s", (domain.tenant_id,)
    ).fetchall()
    assert clients == [(new_client_id,)], clients

    identities = owner.execute(
        "select kind, value from public.identity where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert identities == [("email", UNKNOWN_ADDR)], identities

    feed = await _feed(client, new_client_id)
    assert feed, "письмо не стало историей нового клиента"
    assert {item["action_id"] for item in feed} == {action_id}, (
        "лента нового клиента собрана не одним action_id"
    )
    assert _open_items(owner, domain.tenant_id) == []


async def test_mark_noise_and_reopen_are_symmetric(
    client: AsyncClient,
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """«Это шум» обратим: mark_noise → 'noise' без истории, reopen → снова 'triage'.

    Симметрия — не удобство, а страховка решения «шум сохраняется»: ошибочно
    отсечённое письмо возвращается в разбор без диалога (UI-SPEC A-13), потому
    что оно никуда не удалялось.
    """
    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<noise-candidate@example.test>", "Коммерческое предложение"),),
    )
    mail_ids = _queue_message_ids(owner, domain.tenant_id)
    assert mail_ids
    mail_id = mail_ids[0]
    await login(client, domain.admin)

    # Шов Wave 0 выправлен планом 03-09: ключ всех команд — mail_message_id.
    muted = await send(
        client, "triage.mark_noise", {"mail_message_id": str(mail_id)}, key=f"noise-{uuid.uuid4()}"
    )
    assert muted.status_code == 200, muted.text
    assert _classifications(owner, domain.tenant_id) == ["noise"]
    assert test_bus.count(owner, "public.history_event", domain.tenant_id) == 0, (
        "шум просочился в историю"
    )
    assert _open_items(owner, domain.tenant_id) == []
    # Ручной шум отличим от правила: причину «правило: {паттерн}» пишет только
    # правило, у решения человека noise_rule_id пуст (план 03-09, Task 2).
    manual = owner.execute(
        "select noise_rule_id from app.mail_message where tenant_id = %s and id = %s",
        (domain.tenant_id, mail_id),
    ).fetchone()
    assert manual == (None,), (manual, "ручная классификация приписана правилу")

    reopened = await send(
        client, "triage.reopen", {"mail_message_id": str(mail_id)}, key=f"reopen-{uuid.uuid4()}"
    )
    assert reopened.status_code == 200, reopened.text
    assert _classifications(owner, domain.tenant_id) == ["triage"]
    assert len(_open_items(owner, domain.tenant_id)) == 1, "item не вернулся в разбор"


def test_no_silent_client_creation(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Ingest неопознанного не меняет число клиентов — автосоздания НЕТ вообще.

    Открытый вопрос роадмапа решён в сторону строгости (locked decision):
    pg_trgm ранжирует подсказки, но клиента создаёт только человек. Молчаливое
    создание — это over-merge, который REQUIREMENTS называет дороже
    under-merge.
    """
    test_bus.seed_client(owner, domain)
    before = test_bus.count(owner, "public.client", domain.tenant_id)

    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<no-magic@example.test>", "Хочу стать клиентом"),),
    )

    assert test_bus.count(owner, "public.client", domain.tenant_id) == before
    assert test_bus.count(owner, "public.contact", domain.tenant_id) == 0


async def test_candidates_scoped_by_visibility(
    client: AsyncClient,
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Подсказки «похоже на» не выдают клиента, невидимого спрашивающему.

    Правило против оракула из UI-SPEC: экран триажа доступен всем ролям (A-16),
    и кандидат, показанный менеджеру про чужого клиента, сообщил бы сам факт
    его существования — тот же класс утечки, что различимые 404 (D-18).
    Узел не вакуумный: сначала доказывается, что админ кандидата ВИДИТ.
    """
    invisible_client = test_bus.seed_client(owner, domain)  # responsible — admin
    _seed_contact(owner, domain, invisible_client, identity_value=KNOWN_SAME_DOMAIN)
    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<same-domain@example.test>", "Ещё один запрос"),),
    )
    mail_ids = _queue_message_ids(owner, domain.tenant_id)
    assert mail_ids
    mail_id = mail_ids[0]

    await login(client, domain.admin)
    assert str(invisible_client) in await _candidates(client, mail_id), (
        "админ не видит кандидата с тем же доменом — узел видимости вакуумен"
    )

    await login(client, domain.manager)
    assert str(invisible_client) not in await _candidates(client, mail_id), (
        "кандидат выдал менеджеру существование невидимого клиента"
    )


async def test_attach_directly_from_noise(
    client: AsyncClient,
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """«Привязка доступна прямо из шума» — ОДНОЙ командой (решение блокера, a).

    Письмо, отсечённое правилом при ingest, строки очереди не имеет вовсе —
    и всё равно привязывается одним ``triage.attach``: identity создана,
    письмо в истории, решённая строка очереди ПОЯВИЛАСЬ. Составной флоу
    reopen→attach дал бы два аудит-действия на одно человеческое решение.
    Захват шума привязкой НЕ нарушает критерий 5 фазы: запрещено
    АВТОМАТИЧЕСКОЕ попадание шума в историю, а здесь — явное решение
    человека, и CONTEXT прямо разрешает переклассификацию шума человеком.
    """
    client_id = test_bus.seed_client(owner, domain)
    contact_id = _seed_contact(owner, domain, client_id)
    # Шумовое правило тенанта: адресный префикс отправителя. Правила читает
    # ingest из app.noise_rule (03-06) — письмо отсечётся при приёме.
    owner.execute(
        "insert into app.noise_rule (id, tenant_id, rule_kind, header_name, match_kind, value)"
        " values (%s, %s, 'from_address', null, 'prefix_any', %s)",
        (uuid.uuid4(), domain.tenant_id, UNKNOWN_ADDR.split("@")[0] + "@"),
    )

    _ingest_unknown(
        app_role_url,
        domain,
        dovecot_imap,
        mailbox_user,
        (_unknown_letter("<noise-by-rule@example.test>", "Автоматическая рассылка"),),
    )
    assert _classifications(owner, domain.tenant_id) == ["noise"], (
        "правило не сработало — сценарий не про шум"
    )
    assert _open_items(owner, domain.tenant_id) == [], "у rule-шума item'а быть не должно"
    mail_id = owner.execute(
        "select id from app.mail_message where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert mail_id is not None

    await login(client, domain.admin)

    # Read-поверхность до решения: письмо на вкладке «Шум» с причиной-правилом,
    # счётчик неопознанных — ноль (шум решения не ждёт, A-11).
    noise_tab = await client.get("/api/triage", params={"tab": "noise"})
    assert noise_tab.status_code == 200, noise_tab.text
    noise_rows = noise_tab.json()["items"]
    assert [row["mail_message_id"] for row in noise_rows] == [str(mail_id[0])]
    assert noise_rows[0]["noise_reason"] == "правило: " + UNKNOWN_ADDR.split("@")[0] + "@"
    counted = await client.get("/api/triage/count")
    assert counted.status_code == 200 and counted.json() == {"pending": 0}

    attached = await send(
        client,
        "triage.attach",
        {
            "mail_message_id": str(mail_id[0]),
            "client_id": str(client_id),
            "contact_id": str(contact_id),
        },
        key=f"from-noise-{uuid.uuid4()}",
    )
    assert attached.status_code == 200, attached.text

    identities = owner.execute(
        "select contact_id, kind, value from public.identity where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert identities == [(contact_id, "email", UNKNOWN_ADDR)], identities

    feed = await _feed(client, client_id)
    letters = [item for item in feed if item["source_kind"] == "interaction"]
    assert len(letters) == 1, (feed, "шумовое письмо не стало историей решением человека")

    resolved = owner.execute(
        "select status, resolution from app.triage_item"
        " where tenant_id = %s and mail_message_id = %s",
        (domain.tenant_id, mail_id[0]),
    ).fetchall()
    assert resolved == [("resolved", "attached")], (
        resolved,
        "решение по шуму не оставило решённой строки очереди",
    )
    # И вкладка «Шум» больше не показывает письмо: класс стал 'history'.
    noise_after = await client.get("/api/triage", params={"tab": "noise"})
    assert noise_after.json()["items"] == []
