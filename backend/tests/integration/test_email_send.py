"""CHAN-03: исходящее письмо — команда через шину, вторая половина двусторонности.

Отправка из CRM — обычная команда: аудит, идемпотентность и запись в ленту
приезжают от шины бесплатно. Узлы проверяют три несущих свойства:

* успешная отправка = interaction c direction='out' + строка в ленте клиента;
* Sent-скан НЕ удваивает письмо, отправленное самим CRM (дедуп по Message-ID) —
  это стык двух писателей одного факта, самое дублеопасное место канала;
* отказ SMTP = отказ команды ДО любой записи: «отправлено» в истории обязано
  означать «ушло», иначе лента врёт.

Сигнатуры Wave 0 были сосредоточены в двух местах и выправлены планом 03-10,
не меняя смысла узлов: конфиг ящика — :func:`_configure_mailbox` (форма строки
совпала с ревизией 0013), полезная нагрузка команды — в :func:`_send_email`
(поле адресата называется ``to_addr``, как в декларации команды).
"""

from __future__ import annotations

import socket
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

pytest.importorskip(
    "corecrm.app.commands.email_send",
    reason="активируется планом 03-10: команды email.send ещё нет",
)

from tests.conftest import resolve_service
from tests.integration import test_auth, test_bus
from tests.integration.conftest import DovecotImap, _split_host_port, _wait_for_banner

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Адрес SMTP-sink, вид ``host:port``: внешний контур (mailpit dev-оверлея)
#: задаётся этой переменной; без неё узлы поднимают mailpit testcontainers'ом —
#: тот же двухрежимный образец, что у ``dovecot_imap``/``nats_js``.
SMTP_URL_ENV = "CORECRM_TEST_SMTP"

#: Тот же образ, что в compose.dev.yaml (03-05): sink один и тот же в обоих
#: режимах, расхождение поведения sink'ов исключено по построению.
MAILPIT_IMAGE = "axllent/mailpit:v1.31"

#: SMTP-порт mailpit (дефолт апстрима).
MAILPIT_SMTP_PORT = 1025


def smtp_absent_reason() -> str:
    """Причина пропуска «SMTP-sink поднять нечем» — форма dovecot_absent_reason."""
    return (
        f"SMTP-sink не поднят: {SMTP_URL_ENV} не задан, а testcontainers недоступен "
        f"(dev-группа не установлена или демон Docker не запущен). Поднять dev-оверлей "
        f"с mailpit (compose.dev.yaml), затем задать {SMTP_URL_ENV} как host:port SMTP — "
        f"либо запустить Docker, дающий testcontainers"
    )


@pytest.fixture(scope="session")
def smtp_sink() -> Iterator[tuple[str, int]]:
    """SMTP-sink фазы 3: внешний контур ИЛИ testcontainers-mailpit.

    Session scope — контейнер один на прогон, как у Dovecot: sink без
    состояния, изоляция узлам не нужна (никто не читает его ящик — узлы
    проверяют БД и Sent-папку Dovecot, sink только принимает диалог).
    Готовность — по SMTP-баннеру ``220`` (RFC 5321 § 4.2): открытый порт
    без баннера — это ещё не слушающий процесс (форма ``_wait_for_banner``).
    """
    mode, address = resolve_service(SMTP_URL_ENV)
    if mode == "live":
        assert address is not None
        yield _split_host_port(address, SMTP_URL_ENV)
        return

    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:  # pragma: no cover - dev-зависимость обязана быть
        pytest.skip(smtp_absent_reason())

    # Без выключенного reverse-DNS mailpit держит SMTP-приветствие ~10 с на
    # КАЖДОЕ соединение (замерено на этом контуре): PTR-запрос на адрес
    # docker-прокси уходит во внешний DNS и ждёт таймаута. Баннер-проба с
    # 2-секундным окном не дождалась бы его никогда, а каждый submit платил
    # бы те же 10 с. rDNS sink'у не нужен вовсе — он никого не аутентифицирует.
    container = (
        DockerContainer(MAILPIT_IMAGE)
        .with_env("MP_SMTP_DISABLE_RDNS", "true")
        .with_exposed_ports(MAILPIT_SMTP_PORT)
    )
    try:
        container.start()
    except Exception:
        # Демон Docker не запущен либо образ недоступен — второй режим
        # отсутствия, той же формы, что у dovecot_imap.
        pytest.skip(smtp_absent_reason())
    try:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(MAILPIT_SMTP_PORT))
        _wait_for_banner(host, port, b"220")
        yield (host, port)
    finally:
        container.stop()


KNOWN_ADDR = "m.sokolova@vetropark.ru"
CRM_ADDR = "sales@corecrm.test"

SUBJECT = "Допсоглашение по срокам"
BODY = "Направляем допсоглашение о переносе приёмки. Просим согласовать."


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _closed_port() -> int:
    """Порт, на котором гарантированно никто не слушает: занять и отпустить."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _configure_mailbox(
    conn: psycopg.Connection[TupleRow],
    domain: Contour,
    *,
    dovecot: DovecotImap,
    user: str,
    smtp_host: str,
    smtp_port: int,
    tmp_path: Path,
) -> None:
    """Подключить ящик тенанта конфигом (строка в БД; UI-мастера нет — locked).

    ШОВ WAVE 0: форма строки — набросок ``app.mailbox`` из 03-RESEARCH
    § Миграция; пароль — ссылкой на файл, НЕ значением (anti-pattern «пароль
    ящика в БД»).
    """
    password_file = tmp_path / "mailbox-password"
    password_file.write_text(dovecot.password, encoding="utf-8")
    conn.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, %s, %s, %s, %s, %s, true)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            dovecot.host,
            dovecot.port,
            smtp_host,
            smtp_port,
            CRM_ADDR,
            user,
            str(password_file),
            ["INBOX", "Sent"],
        ),
    )


def _seed_recipient(
    conn: psycopg.Connection[TupleRow], domain: Contour
) -> tuple[uuid.UUID, uuid.UUID]:
    """Клиент и лицо с identity(kind='email') — адресат исходящего."""
    client_id = test_bus.seed_client(conn, domain)
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
        " values (%s, %s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, "Марина Соколова", "директор по закупкам"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'email', %s)",
        (uuid.uuid4(), domain.tenant_id, contact_id, KNOWN_ADDR),
    )
    return client_id, contact_id


async def _send_email(http: AsyncClient, client_id: uuid.UUID) -> Any:
    """Полезная нагрузка ``email.send`` — поля декларации команды (шов выправлен 03-10)."""
    return await send(
        http,
        "email.send",
        {
            "client_id": str(client_id),
            "to_addr": KNOWN_ADDR,
            "subject": SUBJECT,
            "body": BODY,
        },
        key=f"email-{uuid.uuid4()}",
    )


def _interactions(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "select channel, direction, client_id from public.interaction"
            " where tenant_id = %s order by created_at",
            (tenant_id,),
        )
    ]


# ---------------------------------------------------------------------------
# Успешная отправка: interaction out + строка в ленте
# ---------------------------------------------------------------------------


async def test_send_writes_out_interaction(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: DovecotImap,
    smtp_sink: tuple[str, int],
    tmp_path: Path,
) -> None:
    """``email.send`` создаёт исходящее взаимодействие и строку в ленте клиента."""
    smtp_host, smtp_port = smtp_sink
    client_id, _ = _seed_recipient(owner, domain)
    _configure_mailbox(
        owner,
        domain,
        dovecot=dovecot_imap,
        user=f"crm-{domain.tenant_id.hex[:12]}",
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        tmp_path=tmp_path,
    )
    await login(client, domain.admin)

    sent = await _send_email(client, client_id)
    assert sent.status_code == 200, sent.text
    assert sent.json()["outcome"] == "ok"

    assert _interactions(owner, domain.tenant_id) == [("email", "out", client_id)]

    response = await client.get(f"/api/clients/{client_id}/history")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 1, items
    assert items[0]["source_kind"] == "interaction"


async def test_sent_scan_does_not_duplicate_crm_send(
    client: AsyncClient,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: DovecotImap,
    smtp_sink: tuple[str, int],
    tmp_path: Path,
) -> None:
    """Sent-скан после ``email.send`` не удваивает письмо (дедуп по Message-ID).

    Команда кладёт письмо в Sent сама (APPEND до commit — 03-RESEARCH
    § Pattern 4); следом тот же ящик проходит ingest. Два писателя одного
    факта — ровно тот стык, где дубль появился бы первым.
    """
    smtp_host, smtp_port = smtp_sink
    # Тот же шов ingest, что у test_mail_ingest, — одно определение на файл-голову,
    # а не вторая копия, которая разошлась бы с первой молча.
    mail_ingest = pytest.importorskip(
        "tests.integration.test_mail_ingest",
        reason="активируется планом 03-06: модуля corecrm.app.mail.ingest ещё нет",
    )
    client_id, _ = _seed_recipient(owner, domain)
    user = f"crm-{domain.tenant_id.hex[:12]}"
    _configure_mailbox(
        owner,
        domain,
        dovecot=dovecot_imap,
        user=user,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        tmp_path=tmp_path,
    )
    await login(client, domain.admin)

    assert (await _send_email(client, client_id)).status_code == 200
    before = _interactions(owner, domain.tenant_id)
    assert len(before) == 1, before

    # ``corecrm ingest --once`` внутри зовёт ``asyncio.run()``; этот узел async
    # и держит цикл событий в своём потоке — проход уходит в отдельный поток
    # (та же форма, что ``_ingest_unknown`` в test_triage, прецедент 03-09).
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(mail_ingest._ingest_pass, app_role_url, domain, dovecot_imap, user).result()

    after = _interactions(owner, domain.tenant_id)
    assert after == before, "Sent-скан удвоил письмо, отправленное самим CRM"


# ---------------------------------------------------------------------------
# Отказ SMTP: команда отклонена, не записано ничего
# ---------------------------------------------------------------------------


async def test_smtp_refusal_writes_nothing(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: DovecotImap,
    tmp_path: Path,
) -> None:
    """SMTP-хост недоступен → отказ команды, ни interaction, ни строки ленты.

    Порядок side effects выбран так, что «записано, но не отправлено»
    невозможно по построению (Pattern 4): отказ SMTP случается ДО любой записи.
    Обратное — письмо в истории, которого адресат не получал, — сделало бы
    ленту недостоверной, а недостоверная лента хуже пустой.
    """
    client_id, _ = _seed_recipient(owner, domain)
    _configure_mailbox(
        owner,
        domain,
        dovecot=dovecot_imap,
        user=f"crm-{domain.tenant_id.hex[:12]}",
        smtp_host="127.0.0.1",
        smtp_port=_closed_port(),
        tmp_path=tmp_path,
    )
    await login(client, domain.admin)

    refused = await _send_email(client, client_id)
    assert refused.status_code == 400, refused.text

    assert test_bus.count(owner, "public.interaction", domain.tenant_id) == 0
    assert test_bus.count(owner, "public.history_event", domain.tenant_id) == 0
