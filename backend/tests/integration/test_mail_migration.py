"""Falsifiable-узлы ревизии 0013: триггер, definer-обходы, RLS новых таблиц, trgm.

Каждый узел ловит конкретный симптом из Pitfalls исследования фазы
(``03-RESEARCH.md``), а не «миграция применилась»:

* Pitfall 9 — pg_trgm на musl-локали (``C.UTF-8``, alpine-образ) может не
  считать кириллицу «словом»: триграммы русских имён пусты, similarity = 0,
  подсказки триажа мертвы при зелёной схеме. Узел дешёвый и прямой.
* Pitfall 6 — кросс-тенантный релей ролью приложения видит ноль строк
  ``app.outbox`` и «работает» с пустым результатом: published_at пуст,
  JetStream пуст, ни одной ошибки. Узлы доказывают ОБЕ стороны двери:
  definer-функции видят всё, прямой SELECT без tenant-GUC — ничего.

Контейнеров почты здесь нет — только Postgres: предмет узлов — схема и её
границы, а не IMAP. Поэтому маркера ``slow`` нет: узлы обязаны краснеть в
момент правки миграции, а не через полчаса.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import HUMAN_ROLES, capability
from corecrm.seed.generator import build
from corecrm.seed.profiles import profile_named
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.db]

#: Пять таблиц ревизии 0013 — в одном месте, потому что их перебирают два
#: контекста (изоляция и уборка), и разошедшиеся копии списка проверяли бы
#: разные множества.
MAIL_TABLES = (
    "app.triage_item",
    "app.mail_message",
    "app.mail_cursor",
    "app.noise_rule",
    "app.mailbox",
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Та же форма, что у ``dialogue_app_conn``.

    Владельцем эти узлы доказываются вакуумно: суперпользователя FORCE ROW LEVEL
    SECURITY не останавливает, и «RLS держит» показала бы себя зелёной даже со
    снятой политикой. Не autocommit: узлам нужен ``set_config(..., true)``,
    который живёт ровно до конца транзакции.
    """
    password = f"mail{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def two_tenants(
    owner: psycopg.Connection[TupleRow],
) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта. Убирает за собой всё, что узлы в них положили."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"m-{tenant_id.hex[:12]}", "Почтовый узел"),
        )
    yield pair
    for table in (*MAIL_TABLES, "app.outbox"):
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _insert_outbox_row(app_conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Строка очереди ролью приложения под её tenant-GUC. Возвращает id."""
    _set_tenant(app_conn, tenant_id)
    row = app_conn.execute(
        "insert into app.outbox (tenant_id, subject, payload)"
        " values (%s, 'mail.probe', '{}'::jsonb) returning id",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    app_conn.commit()
    return int(row[0])


def _mailbox_row(tenant_id: uuid.UUID, *, enabled: bool = True) -> tuple[object, ...]:
    """Параметры INSERT одной строки ``app.mailbox``. Секрет — только путём."""
    box_id = uuid.uuid4()
    return (
        box_id,
        tenant_id,
        "imap.contour.test",
        31143,
        "unencrypted",
        "smtp.contour.test",
        587,
        f"box-{box_id.hex[:8]}@contour.test",
        f"box-{box_id.hex[:8]}",
        "/run/secrets/mailbox_password",
        enabled,
    )


_MAILBOX_INSERT = (
    "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
    " smtp_host, smtp_port, address, username, password_file, enabled)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def test_trgm_works_on_cyrillic(app_conn: psycopg.Connection[TupleRow]) -> None:
    """Pitfall 9: триграммы кириллицы не пусты в ЭТОМ кластере.

    Кластер инициализирован ``--locale=C.UTF-8`` на musl (alpine); если локаль
    не считает кириллицу «словом», similarity русских имён — ноль, и подсказки
    триажа мертвы при зелёной схеме. Русский FTS работает с фазы 2, но FTS и
    pg_trgm классифицируют символы разными путями — поэтому узел, а не вера.

    Вторая половина — ранжирование: похожая строка обязана быть БЛИЖЕ чужой,
    иначе «похоже на клиента X» сортирует кандидатов случайно.
    """
    row = app_conn.execute(
        "select similarity('иванов', 'иванов и') > 0,"
        "       similarity('иванов', 'иванов и') > similarity('иванов', 'петров')"
    ).fetchone()
    assert row is not None
    assert row[0] is True, "similarity кириллицы = 0 — триграммы пусты (musl-локаль, Pitfall 9)"
    assert row[1] is True, "похожая строка не ближе чужой — ранжирование кандидатов мертво"


def test_outbox_claim_sees_all_tenants(
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Pitfall 6, обе стороны двери: definer видит всё, прямой SELECT — ничего.

    Симптом, который ловится: релей «работает», published_at пуст. Без обхода
    роль приложения вне tenant-GUC видит ноль строк ``app.outbox`` — и это
    ПРАВИЛЬНОЕ поведение RLS, которое узел утверждает второй половиной:
    definer-функция — единственная дверь, а не одна из.
    """
    tenant_a, tenant_b = two_tenants
    id_a = _insert_outbox_row(app_conn, tenant_a)
    id_b = _insert_outbox_row(app_conn, tenant_b)

    # Свежая транзакция без tenant-GUC: прямой путь обязан быть пуст.
    bare = app_conn.execute("select count(*) from app.outbox").fetchone()
    assert bare is not None
    assert bare[0] == 0, "RLS пропустила строки очереди без tenant-GUC — дыра, а не удобство"

    claimed = {
        int(row[0]): row[1]
        for row in app_conn.execute("select id, tenant_id from app.outbox_claim(10000)").fetchall()
    }
    assert id_a in claimed and id_b in claimed, (
        f"outbox_claim не видит строки обоих тенантов: {sorted(claimed)}"
    )
    assert {claimed[id_a], claimed[id_b]} == {tenant_a, tenant_b}
    app_conn.rollback()


def test_outbox_mark_published_marks(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Цикл релея: claim → mark → повторный claim той же строки пуст.

    Ровно тот путь, на котором Pitfall 6 проявлялся бы тихо: пометить чужую
    строку ролью приложения нельзя вовсе (UPDATE на app.outbox не выдан),
    значит published_at ставится только через объявленную дверь.
    """
    tenant_a, _ = two_tenants
    row_id = _insert_outbox_row(app_conn, tenant_a)

    claimed = {
        int(row[0]) for row in app_conn.execute("select id from app.outbox_claim(10000)").fetchall()
    }
    assert row_id in claimed

    app_conn.execute("select app.outbox_mark_published(%s::bigint[])", ([row_id],))
    app_conn.commit()

    again = {
        int(row[0]) for row in app_conn.execute("select id from app.outbox_claim(10000)").fetchall()
    }
    assert row_id not in again, "помеченная строка снова выдана — релей публиковал бы дубли"
    app_conn.rollback()

    stamped = owner.execute(
        "select published_at is not null from app.outbox where id = %s", (row_id,)
    ).fetchone()
    assert stamped is not None
    assert stamped[0] is True, "published_at пуст после mark — симптом Pitfall 6 как он есть"


def test_mailbox_list_crosses_tenants(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Ingest — такой же кросс-тенантный процесс, как релей, и та же дисциплина.

    Три утверждения: ящики ОБОИХ тенантов видны без tenant-GUC; выключенный
    ящик НЕ выдан (контракт «вернуть включённые»); прямой SELECT из
    ``app.mailbox`` без GUC пуст — дверь одна.
    """
    tenant_a, tenant_b = two_tenants
    box_a = _mailbox_row(tenant_a)
    box_b = _mailbox_row(tenant_b)
    box_off = _mailbox_row(tenant_b, enabled=False)
    for box in (box_a, box_b, box_off):
        owner.execute(_MAILBOX_INSERT, box)

    bare = app_conn.execute("select count(*) from app.mailbox").fetchone()
    assert bare is not None
    assert bare[0] == 0, "RLS пропустила конфиг ящиков без tenant-GUC"

    listed = {
        row[0]: row[1]
        for row in app_conn.execute("select id, tenant_id from app.mailbox_list()").fetchall()
    }
    assert box_a[0] in listed and box_b[0] in listed, "mailbox_list не видит оба тенанта"
    assert {listed[box_a[0]], listed[box_b[0]]} == {tenant_a, tenant_b}
    assert box_off[0] not in listed, "выключенный ящик выдан ingest'у — enabled не фильтруется"
    app_conn.rollback()


def test_rls_isolates_new_tables(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Под GUC тенанта A строки тенанта B невидимы — по одной пробе на таблицу.

    Пробы кладутся владельцем (суперпользователь, RLS его не держит), поэтому
    отдельно утверждается, что они В БАЗЕ ЕСТЬ: без этого узел был бы зелёным
    и на пустых таблицах.
    """
    tenant_a, tenant_b = two_tenants

    box = _mailbox_row(tenant_b)
    owner.execute(_MAILBOX_INSERT, box)
    owner.execute(
        "insert into app.mail_cursor (tenant_id, mailbox_id, folder, uidvalidity)"
        " values (%s, %s, 'INBOX', 1)",
        (tenant_b, box[0]),
    )
    rule_id = uuid.uuid4()
    owner.execute(
        "insert into app.noise_rule (id, tenant_id, rule_kind, match_kind, value)"
        " values (%s, %s, 'from_address', 'prefix', 'noreply@')",
        (rule_id, tenant_b),
    )
    message_id = uuid.uuid4()
    owner.execute(
        "insert into app.mail_message (id, tenant_id, mailbox_id, folder, uid,"
        " external_key, from_addr, body_text, classification, group_id)"
        " values (%s, %s, %s, 'INBOX', 1, %s, 'кто-то@чужой.test', 'тело', 'triage', %s)",
        (message_id, tenant_b, box[0], f"<probe-{message_id.hex}@t>", uuid.uuid4()),
    )
    owner.execute(
        "insert into app.triage_item (id, tenant_id, mail_message_id, status)"
        " values (%s, %s, %s, 'open')",
        (uuid.uuid4(), tenant_b, message_id),
    )

    for table in MAIL_TABLES:
        planted = owner.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_b,)
        ).fetchone()
        assert planted is not None
        assert planted[0] >= 1, f"проба в {table} не легла — узел был бы вакуумным"

        _set_tenant(app_conn, tenant_a)
        visible = app_conn.execute(f"select count(*) from {table}").fetchone()
        assert visible is not None
        assert visible[0] == 0, f"{table}: строки тенанта B видны под GUC тенанта A"
        app_conn.rollback()


def test_new_capabilities_granted(owner: psycopg.Connection[TupleRow]) -> None:
    """У роли manager тенанта сида есть ``email:send`` и ``triage:resolve``.

    Сид берёт права из ЕДИНСТВЕННОГО источника — ``DEFAULT_ROLES``
    (``generator.py`` строит role_capabilities как
    ``sorted(DEFAULT_ROLES[code].capabilities)``, онбординг контура читает его
    же), поэтому узел утверждает обе половины пути: источник даёт права всем
    трём ролям (large/isolation-профили пересобирать незачем — множество прав
    от профиля не зависит), а датасет малого профиля — того, что реально
    грузится в контур, — доносит их до строк тенанта. Владелец-параметр нужен
    ровно затем, чтобы узел жил в интеграционном файле рядом с остальными
    узлами ревизии и бегал с ними одной командой.
    """
    wanted = {capability("email:send"), capability("triage:resolve")}
    # Перебор идёт по ролям ЛЮДЕЙ, а не по всем: с ревизии 0014 в словаре есть
    # роль ``agent``, и требовать от неё «отправить письмо» значило бы требовать
    # ровно ту write-capability, отсутствие которой и есть граница прав фазы 5.
    # Права почты — работа человека; агенту их не выдаёт никто.
    for role in HUMAN_ROLES:
        missing = wanted - capabilities_of(role)
        assert not missing, f"у роли {role.value} нет прав фазы почты: {sorted(missing)}"

    dataset = build(profile=profile_named("small"))
    human_codes = {role.value for role in HUMAN_ROLES}
    for role_row in dataset.roles:
        if role_row.code not in human_codes:
            continue
        granted = {rc.capability for rc in dataset.role_capabilities if rc.role_id == role_row.id}
        assert {"email:send", "triage:resolve"} <= granted, (
            f"сид не выдал права фазы почты роли {role_row.code} тенанта {dataset.tenant.id}"
        )
