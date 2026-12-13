"""CLIENT-05: карточка показывает лиц с ролями и идентичностями; письмо знает лицо.

Модель «клиент — компания, у неё лица с ролями» заведена в схеме с фазы 1
(D-06), но до этой фазы в неё никто не писал. Email её оживляет: identity
привязывает адрес к лицу, interaction несёт ``contact_id``, и UI треда может
показать, КТО ИМЕННО писал, — без этого лента компании из трёх собеседников
нечитаема.

Гейт активации здесь runtime, а не importorskip: ``ContactView`` существует с
фазы 1, и его импорт проходит уже сейчас — узел ждёт не модуль, а ПОЛЕ
``identities``, которое приезжает планом 03-13.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.queries.client_card import ContactView
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain

pytestmark = [pytest.mark.slow, pytest.mark.db]

CONTACT_NAME = "Марина Соколова"
CONTACT_ROLE = "директор по закупкам"
CONTACT_EMAIL = "m.sokolova@vetropark.ru"
CONTACT_PHONE = "+7 921 555-14-32"


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _seed_contact_with_identities(
    conn: psycopg.Connection[TupleRow], domain: Contour
) -> tuple[uuid.UUID, uuid.UUID]:
    client_id = test_bus.seed_client(conn, domain)
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, CONTACT_NAME, CONTACT_ROLE),
    )
    for kind, value in (("email", CONTACT_EMAIL), ("phone", CONTACT_PHONE)):
        conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, %s, %s)",
            (uuid.uuid4(), domain.tenant_id, contact_id, kind, value),
        )
    return client_id, contact_id


# ---------------------------------------------------------------------------
# Карточка: лица с ролями и идентичностями
# ---------------------------------------------------------------------------


async def test_card_lists_contacts_with_roles_and_identities(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Правая полка карточки: лицо, его роль и список identity-значений."""
    if "identities" not in ContactView.model_fields:
        pytest.skip("identities в ContactView приезжают планом 03-13")

    client_id, _ = _seed_contact_with_identities(owner, domain)
    await login(client, domain.admin)

    response = await client.get(f"/api/clients/{client_id}")
    assert response.status_code == 200, response.text
    contacts = response.json()["contacts"]
    assert len(contacts) == 1, contacts

    person = contacts[0]
    assert person["full_name"] == CONTACT_NAME
    assert person["role_title"] == CONTACT_ROLE
    # «Список identity-значений» — формулировка требования; и адрес, и телефон
    # обязаны быть видны: полка отвечает на вопрос «как связаться с этим лицом».
    assert CONTACT_EMAIL in person["identities"], person
    assert CONTACT_PHONE in person["identities"], person


# ---------------------------------------------------------------------------
# Письмо известного адреса несёт contact_id нужного лица
# ---------------------------------------------------------------------------


def test_interaction_carries_contact_id(
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: object,
) -> None:
    """Interaction письма привязан к ЛИЦУ, а не только к компании.

    Гейт этого узла — ingest (план 03-06): без него письмо в БД не появится.
    Помощники берутся у файла-головы CHAN-02 — одно определение шва, а не копия.
    """
    mail = pytest.importorskip(
        "tests.integration.test_mail_ingest",
        reason="активируется планом 03-06: модуля corecrm.app.mail.ingest ещё нет",
    )
    client_id, contact_id = mail._seed_identity(owner, domain)
    user = f"card-{domain.tenant_id.hex[:12]}"
    # Конфиг ящика — тем же помощником головы: план 03-06 выправил шов, и
    # координаты ingest берёт из app.mailbox, а не из аргументов прохода.
    mail._register_mailbox(owner, domain, dovecot_imap, user)
    mail._append_all(dovecot_imap, user, mail.CORPUS[:1])

    mail._ingest_pass(app_role_url, domain, dovecot_imap, user)

    rows = owner.execute(
        "select client_id, contact_id from public.interaction where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert rows == [(client_id, contact_id)], (
        rows,
        "письмо знает компанию, но не лицо — UI треда не покажет, кто писал",
    )
