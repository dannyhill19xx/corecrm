"""CHAN-02: ingest почты не создаёт дублей и не теряет писем — против настоящего Dovecot.

Головной файл фазы про идемпотентность канала. Все узлы выписаны в Wave 0, до
реализации: семантика UIDVALIDITY, повторного прохода и обрыва между письмами —
ровно то, что моками не проверяется, поэтому каждый сценарий идёт против живого
IMAP-сервера (фикстура ``dovecot_imap``) и настоящей БД.

Сюда же входит половина двусторонности CHAN-03 — Sent-скан: письмо, отправленное
МИМО CRM, обязано стать исходящим взаимодействием, иначе «двусторонне» означало
бы «только через нашу кнопку».

Швы Wave 0 выправлены планом 03-06 (запись в его SUMMARY): проход идёт
продуктовой командой ``corecrm ingest --once`` (:func:`_ingest_pass`), конфиг
ящика заводит фикстура :func:`mailbox_user` строкой ``app.mailbox`` с паролем
файлом — тем же способом, что в поставке. Обработчик одного письма — настоящий
``ingest.process_one``; СМЫСЛ шести узлов не менялся.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

ingest = pytest.importorskip(
    "corecrm.app.mail.ingest",
    reason="активируется планом 03-06: модуля corecrm.app.mail.ingest ещё нет",
)
imap_tools = pytest.importorskip(
    "imap_tools",
    reason="активируется планом 03-05: зависимость imap-tools ещё не введена",
)

from corecrm.cli import main as cli_main  # noqa: E402
from corecrm.settings import get_settings  # noqa: E402
from tests.integration import test_auth, test_bus  # noqa: E402
from tests.integration.conftest import DovecotImap  # noqa: E402

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Адрес, для которого в БД уже есть identity: письма с него обязаны попадать
#: в историю клиента без триажа (точный exact match — locked decision фазы).
KNOWN_ADDR = "m.sokolova@vetropark.ru"

#: Адрес подключённого ящика CRM.
CRM_ADDR = "sales@corecrm.test"

#: Даты — литералами, не от часов: контур детерминирован (DATA-02), и сдвиги
#: ниже — арифметика от одной точки, а не «сейчас».
BASE_DT = datetime(2026, 8, 7, 14, 32, tzinfo=UTC)


def _letter(
    *,
    msgid: str | None,
    subject: str,
    body: str,
    sent_at: datetime,
    from_addr: str = KNOWN_ADDR,
    to_addr: str = CRM_ADDR,
) -> bytes:
    """Обычное письмо. Message-ID может отсутствовать намеренно (fallback-ключ)."""
    msg = EmailMessage()
    if msgid is not None:
        msg["Message-ID"] = msgid
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = format_datetime(sent_at)
    msg.set_content(body)
    return bytes(msg)


#: Письмо-враг, собранное сырыми байтами: заголовки писем приходят из-за границы
#: доверия (threat model плана), и корпус обязан включать враждебные формы, а не
#: только те, которые ``EmailMessage`` согласен собрать. Здесь: НЕТ Message-ID
#: (внешний ключ — только fallback), битый encoded-word в теме, лишний повтор
#: заголовка Subject. Парсер обязан не упасть и не потерять письмо.
HOSTILE_RAW = (
    b"From: " + KNOWN_ADDR.encode("ascii") + b"\r\n"
    b"To: " + CRM_ADDR.encode("ascii") + b"\r\n"
    b"Subject: =?utf-8?B?ne-base64!!?= Re[5]:\r\n"
    b"Subject: =?koi8-r?Q?=D7=D4=CF=D2=CF=CA?=\r\n"
    b"Date: Fri, 07 Aug 2026 14:35:00 +0000\r\n"
    b"\r\n"
    b"vrazhdebnoe telo bez zagolovka charset\r\n"
)

#: Корпус узлов «повтор/ресинк/перезапуск»: три вежливых письма и одно враждебное.
#: Количество — несущая величина: «без потерь» проверяется равенством счётчиков
#: именно этому числу.
CORPUS: tuple[bytes, ...] = (
    _letter(
        msgid="<letter-one@example.test>",
        subject="Сроки приёмки этапа 2",
        body="Добрый день! Подтверждаем срок поставки.",
        sent_at=BASE_DT,
    ),
    _letter(
        msgid="<letter-two@example.test>",
        subject="Re: Сроки приёмки этапа 2",
        body="Уточнение: приёмка сдвигается на две недели.",
        sent_at=BASE_DT + timedelta(minutes=7),
    ),
    _letter(
        msgid=None,  # без Message-ID: дедуп держится только на fallback-ключе
        subject="Счёт на оплату",
        body="Во вложении счёт по договору 14-2026.",
        sent_at=BASE_DT + timedelta(minutes=11),
    ),
    HOSTILE_RAW,
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def mailbox_user(
    domain: Contour, dovecot_imap: DovecotImap, migrated_db: str, tmp_path: Path
) -> str:
    """Свой login-пользователь на каждый узел + строка ``app.mailbox`` под него.

    Изоляцию даёт не новый контейнер (Dovecot один на сессию), а собственный
    maildir: passdb static пускает любого пользователя с ``USER_PASSWORD``.

    Конфиг ящика заводится ролью-владельцем — это путь онбординга: у приложения
    на ``app.mailbox`` только select (ревизия 0013). Пароль — ФАЙЛОМ, как в
    поставке (паттерн /run/secrets): значение в БД не живёт по построению.
    SMTP-поля — координаты того же контура (их читает план 03-10, ingest — нет).
    """
    user = f"inbox-{domain.tenant_id.hex[:12]}"
    secret = tmp_path / "mail_password"
    secret.write_text(dovecot_imap.password, encoding="utf-8")
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _register_mailbox(conn, domain, dovecot_imap, user, password_file=secret)
    return user


def _register_mailbox(
    conn: psycopg.Connection[TupleRow],
    domain: Contour,
    dovecot: DovecotImap,
    user: str,
    *,
    password_file: Path | None = None,
) -> None:
    """Строка ``app.mailbox`` под пользователя — то, что читает mailbox_list().

    Помощник вынесен из фикстуры, потому что узлы СОСЕДНИХ файлов (CLIENT-05 в
    test_contacts_surface) зовут ``_ingest_pass`` со своим пользователем — и им
    нужен тот же конфиг ящика, одним определением, а не копией. Без файла
    пароля помощник кладёт его во временный каталог сам.
    """
    if password_file is None:
        import tempfile

        password_file = Path(tempfile.mkdtemp(prefix="corecrm-mail-")) / "mail_password"
        password_file.write_text(dovecot.password, encoding="utf-8")
    conn.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        "  smtp_port, address, username, password_file, folders)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, 1025, %s, %s, %s, %s)"
        " on conflict (tenant_id, address) do nothing",
        (
            uuid.uuid4(),
            domain.tenant_id,
            dovecot.host,
            dovecot.port,
            dovecot.host,
            CRM_ADDR,
            user,
            str(password_file),
            ["INBOX", "Sent"],
        ),
    )


def _append_all(
    dovecot: DovecotImap, user: str, letters: tuple[bytes, ...], *, folder: str = "INBOX"
) -> None:
    """APPEND писем с детерминированным INTERNALDATE (Pitfall 12: dt обязателен).

    Папка создаётся при отсутствии: у свежего maildir'а есть только INBOX, а
    ``Sent`` в узле двусторонности изображает ящик, которым уже пользовались.
    """
    with imap_tools.MailBoxUnencrypted(dovecot.host, dovecot.port).login(
        user, dovecot.password
    ) as mb:
        if folder != "INBOX" and not mb.folder.exists(folder):
            mb.folder.create(folder)
        for offset, raw in enumerate(letters):
            mb.append(raw, folder, dt=BASE_DT + timedelta(minutes=offset))


def _ingest_pass(
    dsn: str, domain: Contour, dovecot: DovecotImap, user: str, *, expected: int = 0
) -> None:
    """Один полный проход ingest по ящику тенанта — продуктовой командой.

    Шов Wave 0 выправлен планом 03-06: вместо предположения ``ingest.run_once``
    зовётся настоящий вход ``corecrm ingest --once`` (тот же argv-путь, что в
    поставке), DSN приезжает окружением — тем же способом, что фикстура
    ``client`` в test_auth. Смысл сохранён: «один проход» означает «все новые
    письма всех папок ящика обработаны, курсор продвинут». Координаты ящика
    (host/port/логин) процесс берёт из ``app.mailbox`` — их завела фикстура
    ``mailbox_user``, поэтому аргументы domain/dovecot/user здесь не читаются,
    но остаются в сигнатуре: узлы зовут проход одинаково с Wave 0.

    ``expected`` — код прохода, которого узел ждёт: с плана ``11-24`` отказ ящика
    удержан его границей, и проход с ним возвращает 1, а не роняет процесс.
    """
    del domain, dovecot, user  # координаты уже в app.mailbox (фикстура mailbox_user)
    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = dsn
    get_settings.cache_clear()
    try:
        code = cli_main(["ingest", "--once"])
        assert code == expected, f"ingest --once вернул {code}, ожидался {expected}"
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()


def _seed_identity(
    conn: psycopg.Connection[TupleRow], domain: Contour, address: str = KNOWN_ADDR
) -> tuple[uuid.UUID, uuid.UUID]:
    """Клиент → лицо → identity(kind='email'): адрес известен CRM заранее."""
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
        (uuid.uuid4(), domain.tenant_id, contact_id, address),
    )
    return client_id, contact_id


def _counts(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Счётчики, по которым читаются «дубль» и «потеря»."""
    return {
        table: test_bus.count(conn, table, tenant_id)
        for table in ("public.interaction", "public.history_event", "app.mail_message")
    }


# ---------------------------------------------------------------------------
# Письмо известного адреса становится историей клиента
# ---------------------------------------------------------------------------


def test_letter_reaches_history(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Один проход — ровно один interaction и ровно одна строка ленты.

    «Ровно один», а не «хотя бы один»: лишняя строка в бессрочной ленте — тот же
    класс дефекта, что потерянная (см. test_note_produces_exactly_one_feed_row).
    """
    client_id, _ = _seed_identity(owner, domain)
    _append_all(dovecot_imap, mailbox_user, CORPUS[:1])

    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    interactions = owner.execute(
        "select channel, direction, client_id from public.interaction where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert interactions == [("email", "in", client_id)], interactions

    events = owner.execute(
        "select source_kind, group_id from public.history_event"
        " where tenant_id = %s and client_id = %s",
        (domain.tenant_id, client_id),
    ).fetchall()
    assert len(events) == 1, events
    assert events[0][0] == "interaction"
    assert events[0][1] is not None, "у письма нет тред-группы: лента рассыплется (CHAN-04)"


# ---------------------------------------------------------------------------
# Повтор, смена UIDVALIDITY, перезапуск — без дублей и без потерь
# ---------------------------------------------------------------------------


def test_second_pass_creates_no_duplicates(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Повторный полный проход по тому же ящику не меняет ни одного счётчика."""
    _seed_identity(owner, domain)
    _append_all(dovecot_imap, mailbox_user, CORPUS)
    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)
    first = _counts(owner, domain.tenant_id)
    assert first["app.mail_message"] == len(CORPUS), first

    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    assert _counts(owner, domain.tenant_id) == first


def test_uidvalidity_change_no_dup_no_loss(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Смена UIDVALIDITY: курсор сброшен, всё перечитано — дублей нет, потерь нет.

    Узел выписан против настоящего Dovecot: ``bump_uidvalidity(user)`` меняет
    UIDVALIDITY ящика через ``doveadm mailbox update`` (механизм выправлен
    планом 03-06 — в образе нет find/rm; смысл рычага тот же), и следующая
    сессия видит новый UIDVALIDITY — состояние, которое мок изобразить
    не может. Дедуп
    держится на ``app.mail_message (tenant_id, external_key)``; в корпусе есть
    письмо БЕЗ Message-ID — fallback-ключ обязан быть стабильным между
    проходами, иначе ресинк удвоит именно его.
    """
    _seed_identity(owner, domain)
    _append_all(dovecot_imap, mailbox_user, CORPUS)
    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)
    before = _counts(owner, domain.tenant_id)

    dovecot_imap.bump_uidvalidity(mailbox_user)
    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    after = _counts(owner, domain.tenant_id)
    assert after == before, "ресинк изменил счётчики: дубль или потеря"
    assert after["app.mail_message"] == len(CORPUS), "потеря: перечитано меньше, чем APPEND'ов"


def test_restart_resumes_from_cursor(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Обрыв после первого письма: второй запуск дочитывает остальные.

    Сумма двух запусков — ровно корпус: ни дублей (первое письмо не
    перечитывается в лишнюю строку), ни потерь (обрыв не съел хвост).

    С плана ``11-24`` (``D-11-05``) обрыв на письме больше не роняет процесс:
    ядовитое письмо в ``process_one`` — ровно тот отказ, который граница ящика
    обязана удержать (решение 1 плана). Проход возвращает 1, отказ ложится
    строкой журнала контура ящика, а курсор стоит там же, где стоял бы после
    падения, — после первого письма. Предмет узла — продолжение с курсора — не
    изменился.
    """
    _seed_identity(owner, domain)
    _append_all(dovecot_imap, mailbox_user, CORPUS)

    # Шов Wave 0 совпал с реализацией: ``ingest.process_one`` — настоящий
    # обработчик одного письма (03-RESEARCH § Pattern 2: каждое письмо — своя
    # транзакция, курсор продвигается после, поэтому обрыв — строго МЕЖДУ
    # письмами, первое уже зафиксировано). Цикл в cli.py зовёт его атрибутом
    # модуля — monkeypatch честно попадает в продуктовый путь.
    original = ingest.process_one
    calls = 0

    def sabotage(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("подсаженный обрыв после первого письма")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "process_one", sabotage)
        _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user, expected=1)

    partial = _counts(owner, domain.tenant_id)
    assert partial["app.mail_message"] == 1, partial
    journal = owner.execute(
        "select component, code from app.contour_error where tenant_id = %s order by id",
        (domain.tenant_id,),
    ).fetchall()
    assert [(str(row[0]), str(row[1])) for row in journal] == [("ingest", "unexpected")], (
        f"обрыв на письме удержан границей ящика без строки журнала: {journal}"
    )

    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    final = _counts(owner, domain.tenant_id)
    assert final["app.mail_message"] == len(CORPUS), "потеря: второй запуск не дочитал"
    assert final["public.interaction"] == len(CORPUS), "дубль или потеря во взаимодействиях"


# ---------------------------------------------------------------------------
# Ingest не трогает состояние ящика пользователя
# ---------------------------------------------------------------------------


def test_ingest_does_not_mark_seen(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """После прохода флаги писем в ящике не изменились (Pitfall 2).

    Дефолт ``fetch(mark_seen=True)`` imap-tools ставит ``\\Seen`` — то есть
    воркер CRM молча меняет состояние ЧУЖОГО ящика. Наблюдение — header-only
    fetch, который сам флагов не ставит.
    """
    _seed_identity(owner, domain)
    _append_all(dovecot_imap, mailbox_user, CORPUS[:2])

    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    with imap_tools.MailBoxUnencrypted(dovecot_imap.host, dovecot_imap.port).login(
        mailbox_user, dovecot_imap.password
    ) as mb:
        flags = [msg.flags for msg in mb.fetch(headers_only=True, mark_seen=False)]
    assert len(flags) == 2, flags
    for letter_flags in flags:
        assert not any("seen" in flag.lower() for flag in letter_flags), (
            f"ingest пометил письмо прочитанным: {flags}"
        )


# ---------------------------------------------------------------------------
# Двусторонность CHAN-03, честная половина: письмо, отправленное МИМО CRM
# ---------------------------------------------------------------------------


def test_sent_folder_becomes_outgoing(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
) -> None:
    """Письмо из папки Sent становится interaction c direction='out'.

    Отправлено почтовым клиентом, не командой CRM, — и всё равно попало в
    историю: «двусторонне» в CHAN-03 означает канал, а не кнопку.
    """
    client_id, _ = _seed_identity(owner, domain)
    outgoing = _letter(
        msgid="<sent-outside-crm@example.test>",
        subject="Договор на подпись",
        body="Направляем договор, просим подписать до пятницы.",
        sent_at=BASE_DT + timedelta(hours=1),
        from_addr=CRM_ADDR,
        to_addr=KNOWN_ADDR,
    )
    _append_all(dovecot_imap, mailbox_user, (outgoing,), folder="Sent")

    _ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    interactions = owner.execute(
        "select channel, direction, client_id from public.interaction where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert interactions == [("email", "out", client_id)], interactions
