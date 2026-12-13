"""Экран 15 «Настройки → Почта»: конфиг наблюдаем, секреты не текут (CHAN-05).

Четыре узла одной поверхности ``GET /api/settings/mail``:

1. ящик отдаёт адрес/папки/время синхронизации — время берётся из
   ``app.mail_cursor``, то есть из того же места, куда его пишет проход ingest
   (``_CURSOR_ADVANCE_SQL``/``_CURSOR_RESET_SQL`` в ``cli.py`` ставят
   ``updated_at``). Узел заводит курсор той же формой записи, что ingest;
   то, что живой проход ЭТУ запись действительно совершает, доказано узлами
   ``test_mail_ingest.py`` (03-06) против настоящего Dovecot — гонять здесь
   второй Dovecot ради уже доказанного пролёта значило бы вынести файл из
   быстрой полосы без прибавки к утверждению;
2. ящика нет — ``mailbox: null`` (Экран 15 показывает «—» и строку про
   конфигурацию системы);
3. в сериализованном ответе НЕТ ни имён, ни значений секретных/топологических
   полей — grep-проба (T-03-15-01);
4. правила шума — правила ЭТОГО тенанта в порядке проверки классификатором;
   выключенное правило и правило соседа не видны.

Права: узлы ходят МЕНЕДЖЕРОМ — самой слабой ролью. Поверхность закрыта
``client:read`` (довод — докстрока ``api/mail_settings.py``), и зелёный узел
менеджером фиксирует этот выбор наблюдаемо.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.integration import test_auth

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

pytestmark = [pytest.mark.db]

#: Значения, которых в ответе быть не должно, — заводятся нарочно НЕПОХОЖИМИ на
#: адрес ящика, чтобы grep-проба узла 3 проверяла отсутствие, а не совпадение.
IMAP_HOST = "imap.internal.contour"
SMTP_HOST = "smtp.internal.contour"
MAIL_USERNAME = "mailer-login-distinct"
PASSWORD_FILE = "/run/secrets/mail_password"

EARLIER = datetime(2026, 8, 7, 11, 5, tzinfo=UTC)
LATEST = datetime(2026, 8, 7, 14, 32, tzinfo=UTC)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _register_mailbox(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, address: str
) -> uuid.UUID:
    """Строка ``app.mailbox`` ролью-владельцем — путь онбординга/конфига контура."""
    mailbox_id = uuid.uuid4()
    owner.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true)",
        (
            mailbox_id,
            tenant_id,
            IMAP_HOST,
            31143,
            "unencrypted",
            SMTP_HOST,
            1025,
            address,
            MAIL_USERNAME,
            PASSWORD_FILE,
            ["INBOX", "Sent"],
        ),
    )
    return mailbox_id


def _advance_cursor(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    mailbox_id: uuid.UUID,
    *,
    folder: str,
    updated_at: datetime,
) -> None:
    """Курсор той же формой, какой его ведёт ingest: upsert (папка, позиция).

    ``updated_at`` задаётся явно — узлу нужно детерминированное «когда», чтобы
    утверждать ``synced_at == max(...)`` равенством, а не «недавно».
    """
    owner.execute(
        "insert into app.mail_cursor"
        " (tenant_id, mailbox_id, folder, uidvalidity, last_uid, updated_at)"
        " values (%s, %s, %s, 1, 42, %s)"
        " on conflict (tenant_id, mailbox_id, folder)"
        " do update set updated_at = excluded.updated_at",
        (tenant_id, mailbox_id, folder, updated_at),
    )


def _add_rule(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    rule_kind: str,
    header_name: str | None,
    match_kind: str,
    value: str,
    note: str | None,
    enabled: bool = True,
    created_at: datetime,
) -> None:
    owner.execute(
        "insert into app.noise_rule"
        " (id, tenant_id, rule_kind, header_name, match_kind, value, enabled, note, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            uuid.uuid4(),
            tenant_id,
            rule_kind,
            header_name,
            match_kind,
            value,
            enabled,
            note,
            created_at,
        ),
    )


async def test_the_mailbox_shows_address_folders_and_sync_time(
    client, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Узел 1: адрес/папки/время; «Синхронизирован» — max по курсорам ящика."""
    address = f"sales@{contour.tenant_id.hex[:12]}.seed.local"
    mailbox_id = _register_mailbox(owner, contour.tenant_id, address=address)
    _advance_cursor(owner, contour.tenant_id, mailbox_id, folder="INBOX", updated_at=LATEST)
    _advance_cursor(owner, contour.tenant_id, mailbox_id, folder="Sent", updated_at=EARLIER)

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/settings/mail")
    assert answer.status_code == 200

    mailbox = answer.json()["mailbox"]
    assert mailbox is not None
    assert mailbox["address"] == address
    assert mailbox["folders"] == ["INBOX", "Sent"]
    # max из двух курсоров, а не «какой-нибудь»: Sent синхронизировался раньше.
    assert datetime.fromisoformat(mailbox["synced_at"]) == LATEST


async def test_without_a_mailbox_the_answer_is_null(client, contour: Contour) -> None:
    """Узел 2: ящик не подключён — ``mailbox: null``, а не 404 и не пустой объект."""
    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/settings/mail")
    assert answer.status_code == 200
    assert answer.json()["mailbox"] is None


async def test_no_secret_or_topology_fields_leak(
    client, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Узел 3 (T-03-15-01): grep-проба по сериализованному JSON целиком.

    Проверяются и ИМЕНА полей, и их ЗНАЧЕНИЯ: поле, переименованное в ответе,
    но несущее тот же секрет, проба по именам пропустила бы.
    """
    address = f"sales@{contour.tenant_id.hex[:12]}.seed.local"
    mailbox_id = _register_mailbox(owner, contour.tenant_id, address=address)
    _advance_cursor(owner, contour.tenant_id, mailbox_id, folder="INBOX", updated_at=LATEST)

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/settings/mail")
    assert answer.status_code == 200

    serialized = json.dumps(answer.json(), ensure_ascii=False)
    for forbidden in (
        "imap_host",
        "smtp_host",
        "username",
        "password_file",
        IMAP_HOST,
        SMTP_HOST,
        MAIL_USERNAME,
        PASSWORD_FILE,
        "31143",
    ):
        assert forbidden not in serialized, f"в ответе утёк {forbidden!r}"


async def test_noise_rules_are_tenant_scoped_and_ordered(
    client, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Узел 4: правила ЭТОГО тенанта в порядке проверки; чужие и выключенные — нет."""
    base = datetime(2026, 8, 1, 10, 0, tzinfo=UTC)
    _add_rule(
        owner,
        contour.tenant_id,
        rule_kind="header",
        header_name="auto-submitted",
        match_kind="not_equals_or_absent",
        value="no",
        note="Автоответчики",
        created_at=base,
    )
    _add_rule(
        owner,
        contour.tenant_id,
        rule_kind="header",
        header_name="list-id",
        match_kind="present",
        value="",
        note=None,
        created_at=base.replace(minute=1),
    )
    _add_rule(
        owner,
        contour.tenant_id,
        rule_kind="from_address",
        header_name=None,
        match_kind="prefix_any",
        value="noreply@,no-reply@",
        note=None,
        created_at=base.replace(minute=2),
    )
    # Выключенное правило классификатор не применяет — и список его не показывает.
    _add_rule(
        owner,
        contour.tenant_id,
        rule_kind="header",
        header_name="x-autoreply",
        match_kind="present",
        value="",
        note="Выключенное",
        enabled=False,
        created_at=base.replace(minute=3),
    )

    # Сосед: голый тенант с одним правилом. Его видимость была бы утечкой RLS.
    neighbour_id = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (neighbour_id, f"n-{neighbour_id.hex[:12]}", "Соседний контур"),
    )
    _add_rule(
        owner,
        neighbour_id,
        rule_kind="header",
        header_name="precedence",
        match_kind="in",
        value="bulk",
        note="Чужое правило",
        created_at=base,
    )
    try:
        assert (await login(client, contour.manager)).status_code == 204
        answer = await client.get("/api/settings/mail")
        assert answer.status_code == 200

        rules = answer.json()["noise_rules"]
        # Порядок — created_at, id: тот же, каким ingest читает правила из БД.
        assert [rule["name"] for rule in rules] == [
            "Автоответчики",  # note заполнена — имя из неё
            "list-id",  # note пуста, header-правило — имя из header_name
            "noreply@,no-reply@",  # note пуста, адресное — имя из value
        ]
        assert [rule["kind_label"] for rule in rules] == [
            "заголовок",
            "список рассылки",
            "адрес",
        ]
        assert [rule["pattern"] for rule in rules] == [
            "auto-submitted",
            "list-id",
            "noreply@,no-reply@",
        ]
        assert all("Чужое правило" != rule["name"] for rule in rules)
        assert all("Выключенное" != rule["name"] for rule in rules)
    finally:
        owner.execute("delete from app.noise_rule where tenant_id = %s", (neighbour_id,))
        owner.execute("delete from app.tenant where id = %s", (neighbour_id,))
