"""Falsifiable-узлы ревизии ``0037``: предпросмотр импорта и ФОРМА его дома.

Предмет узлов — **форма схемы и её границы**, а не импорт: ни одной команды и
ни одного экрана здесь нет (команды — план ``10-16``, экран — ``10-23``).
Маркера ``slow`` у узлов формы нет — они обязаны краснеть в момент правки
миграции, а не через полчаса (то же решение, что у ``test_deal_schema.py``).

**Аналога у этой конструкции в дереве НЕТ, и узлы это знают.** ``10-PATTERNS
§ 4.1``: отложенная строка со сроком собрана из трёх половин — доменная таблица
по форме ``app.email_draft``, колонка ``expires_at`` по форме ``app.session``,
сметание по форме ``retention.py``. Каждая половина здесь утверждается порознь,
потому что ни один существующий узел не утверждает целого.

Что именно ловится, по одному симптому на узел:

* **Мешок ``jsonb`` расползся.** Решение 10 владельца («только названные
  колонки») действует на всю фазу; ``matched`` и ``errors`` — ЗАКОННОЕ
  исключение с письменной причиной (строки файла заказчика произвольны по
  составу). Узел сверяет ИМЕНА колонок ``jsonb``, а не их число: счёт «ровно
  два» зелен и у таблицы, где ``errors`` переименовали в ``metadata``, а
  ``matched`` сняли. Второй узел требует, чтобы абзац законности стоял ПЕРВЫМ
  в докстроке ревизии: ``jsonb`` без объяснения прочтут как отмену решения.
* **Истечение стало фильтром.** ``expires_at`` обязана быть ``not null``, а её
  комментарий — называть истечение ОБЪЯВЛЕННЫМ состоянием экрана (P10-17,
  состояние 8 Экрана 37): экран, который говорит «предпросмотр устарел», и
  экран, который просто пуст, — разные продукты.
* **Сводка разошлась со строками.** ``will_create + will_match + will_skip =
  row_count`` — инвариант ``10-UI-SPEC § Данные``; первый держатель — чистая
  ``summarise`` (``10-08``), второй — сама строка, и узел утверждает, что база
  ОТКАЗЫВАЕТ несходящейся строке.
* **Состояний стало пять.** ``CHECK`` закрытого перечня читается из каталога
  и пробуется пятым значением.
* **``delete`` выдан молча.** Право есть — под НАЗВАННУЮ операцию (сметание
  срока), и владелец операции назван комментарием таблицы.
* **Политика потеряла ``WITH CHECK``.** Проверяется ПОДМЕНОЙ на ``with check
  (true)``, а не удалением (замер плана ``06-04``).
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.cli import _alembic_config, schema_head, schema_revision
from tests.conftest import APP_ROLE, set_role_password
from tests.task_stage_support import forget_task_stages

pytestmark = [pytest.mark.db]

BATCH: Final = "app.import_batch"

#: Файл ревизии. Читается узлом о ПОРЯДКЕ абзацев докстроки.
REVISION_FILE: Final[Path] = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0037_import_batch.py"
)

#: Таблицы, которые узлы этого файла заполняют, — в порядке чистки.
CLEANUP_TABLES: Final[tuple[str, ...]] = ("app.import_batch", "app.app_user")

AUDIT_TRIGGER: Final = "zz_audit"

#: Ревизия, стоящая ПЕРЕД ``0037``. Узел отката откатывается ровно до неё.
BEFORE_BATCH: Final = "0036_deal"

#: Колонки, которые прикладная роль имеет право править. Объявлены ЗДЕСЬ и в
#: ревизии; расхождение двух домов и есть то, что ловит узел равенства.
#: ``expires_at`` НЕ входит: срок ставится при создании и не продлевается —
#: продление сделало бы «предпросмотр хранится 24 часа» неправдой. ``created_by``,
#: ``file_*``, ``content_hash`` не входят: файл — тот, что загрузили.
BATCH_UPDATABLE: Final[frozenset[str]] = frozenset(
    {
        "state",
        "parse_error",
        "row_count",
        "will_create",
        "will_match",
        "will_skip",
        "matched",
        "errors",
        "applied_at",
        "updated_at",
    }
)

#: Закрытый перечень состояний. ``parsing`` существует потому, что разбор идёт
#: ФОНОМ (решение 11 владельца: 13,2 с на 50 000 строк) и экран показывает
#: «Загружается» (состояние 3 Экрана 37).
STATES: Final[frozenset[str]] = frozenset({"parsing", "ready", "failed", "applied"})

#: Два мешка, и ровно эти. Узел сверяет ИМЕНА.
JSONB_COLUMNS: Final[frozenset[str]] = frozenset({"matched", "errors"})

#: Таблица, у которой ``jsonb`` ЕСТЬ законно, — свидетель для читателя.
JSONB_WITNESS: Final[tuple[str, str]] = ("app", "custom_field_def")

#: Индексы: имя → кусок определения, обязанный присутствовать ДОСЛОВНО.
TENANT_LEADING_INDEXES: Final[dict[str, str]] = {
    "import_batch_tenant_id_uq": "(tenant_id, id)",
    "import_batch_expiry_idx": "(tenant_id, expires_at)",
}

#: Слова, которыми комментарий ``expires_at`` обязан назвать состояние.
EXPIRY_MARKERS: Final[tuple[str, ...]] = ("объявленн", "фильтр")

#: Слова, которыми комментарий таблицы обязан назвать владельца ``delete``.
DELETE_OWNER_MARKERS: Final[tuple[str, ...]] = ("delete", "смета")


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_deal_schema.app_conn``."""
    password = f"imp{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def two_tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта. Убирает за собой всё, что узлы в них положили."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"i-{tenant_id.hex[:12]}", "Узел предпросмотра"),
        )
    yield pair
    for table in CLEANUP_TABLES:
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def user_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    """Человек тенанта — автор предпросмотра, которого требует ключ ``created_by``."""
    user_id = uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Менеджер"),
    )
    return user_id


def batch_insert(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    created_by: uuid.UUID,
    *,
    state: str = "ready",
    row_count: int = 3,
    will_create: int = 2,
    will_match: int = 1,
    will_skip: int = 0,
    expires_at: datetime | None = None,
    applied_at: datetime | None = None,
) -> uuid.UUID:
    """Строка предпросмотра — с расходящейся сводкой, если её попросить."""
    batch_id = uuid.uuid4()
    conn.execute(
        "insert into app.import_batch"
        " (id, tenant_id, created_by, file_name, file_size_bytes, file_format,"
        "  content_hash, row_count, will_create, will_match, will_skip, state,"
        "  expires_at, applied_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            batch_id,
            tenant_id,
            created_by,
            "клиенты.csv",
            1024,
            "csv",
            uuid.uuid4().hex,
            row_count,
            will_create,
            will_match,
            will_skip,
            state,
            expires_at or datetime.now(UTC) + timedelta(hours=1),
            applied_at,
        ),
    )
    return batch_id


def _rls_flags(conn: psycopg.Connection[TupleRow], qualified: str) -> tuple[bool, bool]:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select c.relrowsecurity, c.relforcerowsecurity"
        "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = %s and c.relname = %s",
        (schema, table),
    ).fetchone()
    assert row is not None, f"ревизия 0037 не создала {qualified}"
    return (bool(row[0]), bool(row[1]))


def _policy(conn: psycopg.Connection[TupleRow], qualified: str) -> tuple[str | None, str | None]:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select qual, with_check from pg_policies"
        " where schemaname = %s and tablename = %s and policyname = 'tenant_isolation'",
        (schema, table),
    ).fetchone()
    assert row is not None, f"у {qualified} нет политики tenant_isolation"
    return (row[0], row[1])


def _table_grants(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = %s and table_name = %s and grantee = %s",
            (schema, table, APP_ROLE),
        )
    }


def _updatable_columns(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = %s and table_name = %s and grantee = %s"
            "   and privilege_type = 'UPDATE'",
            (schema, table, APP_ROLE),
        )
    }


def _jsonb_columns(conn: psycopg.Connection[TupleRow], schema: str, table: str) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = %s and table_name = %s and data_type = 'jsonb'",
            (schema, table),
        )
    }


def _triggers(conn: psycopg.Connection[TupleRow], qualified: str) -> set[str]:
    schema, _, table = qualified.partition(".")
    return {
        str(row[0])
        for row in conn.execute(
            "select t.tgname from pg_trigger t"
            "  join pg_class c on c.oid = t.tgrelid"
            "  join pg_namespace n on n.oid = c.relnamespace"
            " where not t.tgisinternal and n.nspname = %s and c.relname = %s",
            (schema, table),
        )
    }


def _constraints(conn: psycopg.Connection[TupleRow], qualified: str) -> dict[str, tuple[str, str]]:
    """Констрейнты таблицы: имя → (тип, определение как печатает каталог)."""
    schema, _, table = qualified.partition(".")
    return {
        str(row[0]): (str(row[1]), str(row[2]))
        for row in conn.execute(
            "select con.conname, con.contype, pg_get_constraintdef(con.oid)"
            "  from pg_constraint con"
            "  join pg_class c on c.oid = con.conrelid"
            "  join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = %s and c.relname = %s",
            (schema, table),
        )
    }


def _table_comment(conn: psycopg.Connection[TupleRow], qualified: str) -> str:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select obj_description(c.oid, 'pg_class')"
        "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = %s and c.relname = %s",
        (schema, table),
    ).fetchone()
    assert row is not None, f"ревизия 0037 не создала {qualified}"
    return str(row[0] or "")


def _column_comment(conn: psycopg.Connection[TupleRow], qualified: str, column: str) -> str:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select col_description(c.oid, a.attnum)"
        "  from pg_class c"
        "  join pg_namespace n on n.oid = c.relnamespace"
        "  join pg_attribute a on a.attrelid = c.oid"
        " where n.nspname = %s and c.relname = %s and a.attname = %s",
        (schema, table, column),
    ).fetchone()
    assert row is not None, f"у {qualified} нет колонки {column}"
    return str(row[0] or "")


def _is_nullable(conn: psycopg.Connection[TupleRow], qualified: str, column: str) -> bool:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select is_nullable from information_schema.columns"
        " where table_schema = %s and table_name = %s and column_name = %s",
        (schema, table, column),
    ).fetchone()
    assert row is not None, f"у {qualified} нет колонки {column}"
    return str(row[0]) == "YES"


# ---------------------------------------------------------------------------
# Три половины формы: RLS + FORCE, политика обеими половинами, аудит
# ---------------------------------------------------------------------------


def test_the_batch_carries_rls_and_force(owner: psycopg.Connection[TupleRow]) -> None:
    """``enable`` и ``force`` — обе половины; без ``force`` владелец обходит политику."""
    assert _rls_flags(owner, BATCH) == (True, True), f"у {BATCH} RLS не enable+force"


def test_the_batch_carries_a_policy_with_using_and_with_check(
    owner: psycopg.Connection[TupleRow],
) -> None:
    qual, with_check = _policy(owner, BATCH)
    assert qual and "tenant_id" in qual, f"USING не смотрит на tenant_id: {qual}"
    assert with_check and "tenant_id" in with_check, (
        f"WITH CHECK не смотрит на tenant_id: {with_check}"
    )


def test_the_batch_carries_the_audit_trigger(owner: psycopg.Connection[TupleRow]) -> None:
    """Без ``zz_audit`` generic-откат не нашёл бы ни одного образа строки."""
    assert AUDIT_TRIGGER in _triggers(owner, BATCH), f"у {BATCH} нет триггера {AUDIT_TRIGGER}"


def test_the_with_check_half_is_proven_by_substitution(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """``WITH CHECK`` доказывается ПОДМЕНОЙ на ``with check (true)``.

    Замер плана ``06-04``: при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` Postgres
    переиспользует ``USING`` как проверку вставки, и узел, удаляющий половину,
    не краснеет ничем. Три половины обязательны: отказ при исправной политике,
    ПРОХОД при подменённой, возврат отказа после восстановления.
    """
    tenant_a, tenant_b = two_tenants
    author_b = user_of(owner, tenant_b)

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        batch_insert(app_conn, tenant_b, author_b)
    app_conn.rollback()

    substituted = False
    try:
        owner.execute("drop policy tenant_isolation on app.import_batch")
        owner.execute(
            "create policy tenant_isolation on app.import_batch"
            f" as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (true)"
        )
        substituted = True

        _set_tenant(app_conn, tenant_a)
        planted = batch_insert(app_conn, tenant_b, author_b)
        app_conn.commit()
        assert planted is not None, "подмена не дала записать в чужой тенант — проба слепа"
    finally:
        app_conn.rollback()
        if substituted:
            owner.execute("drop policy tenant_isolation on app.import_batch")
        owner.execute(
            "create policy tenant_isolation on app.import_batch"
            f" as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        owner.execute("delete from app.import_batch where tenant_id = %s", (tenant_b,))

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        batch_insert(app_conn, tenant_b, author_b)
    app_conn.rollback()


def test_a_batch_of_another_tenant_is_invisible_to_the_app_role(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Сессия тенанта A не видит предпросмотров тенанта B — и видит свои."""
    tenant_a, tenant_b = two_tenants
    mine = batch_insert(owner, tenant_a, user_of(owner, tenant_a))
    batch_insert(owner, tenant_b, user_of(owner, tenant_b))

    _set_tenant(app_conn, tenant_a)
    seen = {row[0] for row in app_conn.execute("select id from app.import_batch")}
    app_conn.rollback()
    assert seen == {mine}, f"сессия тенанта A видит не только свои предпросмотры: {seen}"


# ---------------------------------------------------------------------------
# Права: что выдано и чего НЕ выдано
# ---------------------------------------------------------------------------


def test_the_app_role_has_select_insert_and_delete_under_a_named_operation(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``delete`` ВЫДАН — под НАЗВАННУЮ операцию, и владелец назван комментарием.

    Форма ``0022:98-106``: ``delete`` выдаётся только под названную операцию.
    Здесь операция — сметание просроченных предпросмотров, и комментарий таблицы
    обязан её назвать: право без названного владельца читается как право на всё.
    """
    grants = _table_grants(owner, BATCH)
    assert {"SELECT", "INSERT", "DELETE"} <= grants, (
        f"на {BATCH} не выданы select/insert/delete: {sorted(grants)}"
    )
    comment = _table_comment(owner, BATCH).lower()
    missing = [word for word in DELETE_OWNER_MARKERS if word not in comment]
    assert not missing, (
        f"комментарий таблицы не называет владельца delete (не хватает {missing}): "
        f"право выдано под сметание срока, и это обязано быть сказано там, где право читают"
    )


def test_the_updatable_columns_of_the_batch_are_exactly_the_declared_ones(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``update`` сужен колонками, и множество сверяется РАВЕНСТВОМ.

    ``expires_at`` в списке НЕТ: срок не продлевается, иначе «предпросмотр
    хранится 24 часа» на экране стало бы неправдой. ``created_by`` и
    ``content_hash`` — тоже: файл тот, что загрузили, и автор тот, кто загрузил.
    """
    got = _updatable_columns(owner, BATCH)
    assert got == set(BATCH_UPDATABLE), (
        f"право update на {BATCH} разошлось с объявленным: {sorted(got)} против "
        f"{sorted(BATCH_UPDATABLE)}"
    )
    assert "expires_at" not in got, "срок предпросмотра не продлевается правкой поля"
    assert "tenant_id" not in got, "перенос строки в чужой тенант — тем более"
    assert "UPDATE" not in _table_grants(owner, BATCH), (
        "update выдан строкой: строчный грант раздаёт право на все колонки, включая expires_at"
    )


# ---------------------------------------------------------------------------
# Решение 10 владельца: два мешка ЗАКОННЫ, и законность объявлена
# ---------------------------------------------------------------------------


def test_the_jsonb_columns_are_exactly_matched_and_errors(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Колонок ``jsonb`` ровно две, и их имена — ``matched`` и ``errors``.

    Узел на ИМЕНАХ, а не на счёте: «ровно два» зелено и у таблицы, где
    ``errors`` переименовали в ``metadata``, а ``matched`` сняли. Третий мешок
    краснит его именем.
    """
    got = _jsonb_columns(owner, "app", "import_batch")
    assert got == set(JSONB_COLUMNS), (
        f"колонки jsonb у {BATCH} разошлись с объявленными: {sorted(got)} против "
        f"{sorted(JSONB_COLUMNS)}. Решение 10 владельца делает исключение для строк "
        f"файла заказчика (произвольны по составу) — и только для них"
    )


def test_the_jsonb_reader_is_not_blind(owner: psycopg.Connection[TupleRow]) -> None:
    """Канарейка читателя: у свидетеля ``jsonb`` ЕСТЬ, у предпросмотра колонки ЕСТЬ."""
    schema, table = JSONB_WITNESS
    assert _jsonb_columns(owner, schema, table), "читатель не нашёл jsonb там, где он есть"
    columns = owner.execute(
        "select count(*) from information_schema.columns"
        " where table_schema = 'app' and table_name = 'import_batch'"
    ).fetchone()
    assert columns is not None and int(columns[0]) > 0, f"у {BATCH} ноль колонок: читатель слеп"


def test_the_legality_of_the_two_jsonb_opens_the_docstring_of_the_revision() -> None:
    """Абзац о законности двух ``jsonb`` стоит ПЕРВЫМ разделом докстроки ревизии.

    Решение 10 владельца сформулировано жёстко, и ревизия с ``jsonb`` без
    объяснения будет прочитана как его нарушение — сначала ревьюером, потом
    следующим планом. Разбором: первый заголовок ``## `` после титульной строки
    обязан говорить о ``jsonb``.
    """
    assert REVISION_FILE.is_file(), f"ревизии {REVISION_FILE.name} нет"
    module = ast.parse(REVISION_FILE.read_text("utf-8"))
    docstring = ast.get_docstring(module) or ""
    headings = [line for line in docstring.splitlines() if line.startswith("## ")]
    assert headings, "в докстроке ревизии нет ни одного раздела `## `"
    assert "jsonb" in headings[0].lower(), (
        f"первый раздел докстроки ревизии — {headings[0]!r}, а не о законности двух jsonb: "
        f"следующий читатель прочтёт мешок как отмену решения 10"
    )


# ---------------------------------------------------------------------------
# Срок: объявленное состояние, не фильтр
# ---------------------------------------------------------------------------


def test_expires_at_is_not_null_and_the_comment_names_the_declared_state(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``expires_at not null``; комментарий называет истечение ОБЪЯВЛЕННЫМ состоянием.

    Строка без срока была бы бессрочным предпросмотром — тем, чего решение 7
    владельца не допускает. А комментарий держит второе: запрос ОТДАЁТ
    ``expires_at``, а не фильтрует просроченное (P10-17).
    """
    assert not _is_nullable(owner, BATCH, "expires_at"), "expires_at стала null-able"
    comment = _column_comment(owner, BATCH, "expires_at").lower()
    missing = [word for word in EXPIRY_MARKERS if word not in comment]
    assert not missing, (
        f"комментарий expires_at не называет истечение объявленным состоянием (не хватает "
        f"{missing}): экран «предпросмотр устарел» и пустой экран — разные продукты"
    )


# ---------------------------------------------------------------------------
# Состояние: закрытый перечень, и он закрыт базой
# ---------------------------------------------------------------------------


def test_the_state_check_holds_exactly_four_values(owner: psycopg.Connection[TupleRow]) -> None:
    """``CHECK`` состояния содержит ровно четыре значения — прочитано из каталога."""
    constraints = _constraints(owner, BATCH)
    assert "import_batch_state_ck" in constraints, f"нет CHECK состояния: {sorted(constraints)}"
    kind, definition = constraints["import_batch_state_ck"]
    assert kind == "c", definition
    found = {name for name in STATES if f"'{name}'" in definition}
    assert found == STATES, f"CHECK состояния перечисляет не те значения: {definition}"
    quoted = definition.count("'") // 2
    assert quoted == len(STATES), (
        f"в CHECK состояния {quoted} значений, а не {len(STATES)}: {definition}"
    )
    comment = _column_comment(owner, BATCH, "state").lower()
    assert "фон" in comment, (
        "комментарий state не объясняет, зачем существует parsing: разбор идёт ФОНОМ "
        "(решение 11 владельца), и экран показывает «Загружается»"
    )


def test_a_fifth_state_is_refused_by_the_base(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Проба: пятое значение отвергается — ``CHECK`` не декоративен."""
    tenant_a, _ = two_tenants
    author = user_of(owner, tenant_a)
    with pytest.raises(psycopg.errors.CheckViolation):
        batch_insert(owner, tenant_a, author, state="queued")


# ---------------------------------------------------------------------------
# Сводка: второй держатель инварианта — сама строка
# ---------------------------------------------------------------------------


def test_the_summary_invariant_is_held_by_the_row(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``will_create + will_match + will_skip = row_count`` — база ОТКАЗЫВАЕТ иначе.

    Первый держатель инварианта — чистая ``summarise`` (``10-08``); второй —
    строка. Сводка, не сходящаяся с файлом, скрывает потерянные строки, и на
    экране это невидимо (``10-UI-SPEC § Данные``).
    """
    tenant_a, _ = two_tenants
    author = user_of(owner, tenant_a)
    batch_insert(owner, tenant_a, author, row_count=3, will_create=2, will_match=1, will_skip=0)
    with pytest.raises(psycopg.errors.CheckViolation):
        batch_insert(owner, tenant_a, author, row_count=3, will_create=2, will_match=1, will_skip=1)


def test_applied_at_and_the_applied_state_come_together(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``applied`` без ``applied_at`` и ``applied_at`` без ``applied`` — обе невыразимы."""
    tenant_a, _ = two_tenants
    author = user_of(owner, tenant_a)
    batch_insert(owner, tenant_a, author, state="applied", applied_at=datetime.now(UTC))
    with pytest.raises(psycopg.errors.CheckViolation):
        batch_insert(owner, tenant_a, author, state="applied", applied_at=None)
    with pytest.raises(psycopg.errors.CheckViolation):
        batch_insert(owner, tenant_a, author, state="ready", applied_at=datetime.now(UTC))


# ---------------------------------------------------------------------------
# Индексы и ссылки
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(TENANT_LEADING_INDEXES))
def test_the_index_leads_with_the_tenant(owner: psycopg.Connection[TupleRow], name: str) -> None:
    row = owner.execute(
        "select indexdef from pg_indexes where schemaname = 'app' and indexname = %s", (name,)
    ).fetchone()
    assert row is not None, f"ревизия 0037 не создала индекс {name}"
    assert TENANT_LEADING_INDEXES[name] in str(row[0]), f"{name}: {row[0]}"


def test_the_per_tenant_uniqueness_is_unique(owner: psycopg.Connection[TupleRow]) -> None:
    row = owner.execute(
        "select indexdef from pg_indexes where indexname = 'import_batch_tenant_id_uq'"
    ).fetchone()
    assert row is not None and "UNIQUE" in str(row[0]), row


def test_the_author_reference_is_composite_and_leads_with_the_tenant(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``created_by`` ссылается на человека ТОГО ЖЕ тенанта — композитно, как у черновика."""
    constraints = _constraints(owner, BATCH)
    assert "import_batch_author_same_tenant_fk" in constraints, sorted(constraints)
    kind, definition = constraints["import_batch_author_same_tenant_fk"]
    assert kind == "f" and "(tenant_id, created_by)" in definition, definition
    assert "app.app_user(tenant_id, id)" in definition, definition


# ---------------------------------------------------------------------------
# Откат: полон
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_the_revision_rolls_back_to_the_state_of_0036(migrated_db: str) -> None:
    """Контур, откатанный до ``0036``, — контур, где предпросмотра не существует.

    Проверяется ЗАПРОСОМ к каталогу, а не отсутствием исключения на
    ``downgrade``. Все утверждения стоят ПОСЛЕ последнего ``upgrade``.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_BATCH)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled_tables = {
                str(row[0])
                for row in connection.execute(
                    "select c.relname from pg_class c"
                    "  join pg_namespace n on n.oid = c.relnamespace"
                    " where c.relkind = 'r' and n.nspname = 'app' and c.relname = 'import_batch'"
                )
            }
            rolled_grants = {
                str(row[0])
                for row in connection.execute(
                    "select privilege_type from information_schema.role_table_grants"
                    " where grantee = %s and table_schema = 'app' and table_name = 'import_batch'",
                    (APP_ROLE,),
                )
            }
            deal_survives = connection.execute(
                "select count(*) from pg_indexes where indexname = 'deal_tenant_id_uq'"
            ).fetchone()
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_tables == set(), f"откат 0037 оставил таблицу: {sorted(rolled_tables)}"
    assert rolled_grants == set(), f"откат 0037 оставил права: {sorted(rolled_grants)}"
    assert deal_survives is not None and int(deal_survives[0]) == 1, (
        "откат 0037 унёс deal_tenant_id_uq ревизии 0036 — чужой объект"
    )

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = connection.execute(
            "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where c.relkind = 'r' and n.nspname = 'app' and c.relname = 'import_batch'"
        ).fetchone()
        rows: Any = connection.execute("select count(*) from app.import_batch").fetchone()
    assert restored is not None and int(restored[0]) == 1, "повторный upgrade не вернул таблицу"
    assert rows is not None and int(rows[0]) == 0, (
        "ревизия вставила строки в app.import_batch: это второй путь записи мимо шины и action_log"
    )


# ---------------------------------------------------------------------------
# Право client:import — ВТОРАЯ половина, та, что доезжает до заведённых контуров
# ---------------------------------------------------------------------------

#: Право импорта. Локальная константа, а не импорт из ревизии: узел проверяет,
#: что ревизия выдаёт ИМЕННО ЭТО право, и импорт сделал бы его зелёным на любом
#: составе.
IMPORT_CAPABILITY: Final = "client:import"

#: Роли, которым право ВЫДАЁТСЯ, и роли, которым — НЕТ. Массовая заливка меняет
#: состав контура, а не одну карточку: ``manager`` и ``agent`` не получают.
GRANTED_ROLE_CODES: Final[tuple[str, ...]] = ("admin", "head")
DENIED_ROLE_CODES: Final[tuple[str, ...]] = ("manager", "agent")
ALL_ROLE_CODES: Final[tuple[str, ...]] = (*GRANTED_ROLE_CODES, *DENIED_ROLE_CODES)

#: Права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0037``, потому что узел
#: backfill поднимает контур до ``head``, а не до ``0037``. Перечислены поимённо
#: ровно затем, чтобы узел по-прежнему пинал МНОЖЕСТВО: следующая ревизия с
#: правом покраснит его ИМЕНЕМ права, и это его назначение — ослабить равенство
#: до ``>=`` значило бы разрешить праву появиться молча.
#:
#: * ``client:merge`` — ревизия ``0039`` (план ``10-17``), ``admin`` и ``head``:
#:   объединение меняет ГРАФ контура, и менеджеру не выдано;
#: * ``client:dismiss_duplicate`` — ревизия ``0040`` (план ``10-18``), ВСЕМ трём
#:   ролям людей: отклонить пару кандидатов — суждение о ДВУХ карточках, а не о
#:   составе контура, и оно шире ``client:merge`` намеренно.
#:
#: * ``tenant:create`` / ``user:create`` / ``pipeline:create`` — ревизия ``0043``
#:   (план ``11-06``), ТОЛЬКО ``admin``: три шага онбординга контура, каждое
#:   админское по своему доводу (``app/defaults.py``).
#:
#: Свои узлы у этих прав — ``test_client_merge.py``,
#: ``test_duplicate_dismissal.py`` и ``test_tenant_create_command.py``; этот их не
#: проверяет, а лишь учитывает.
MERGE_CAPABILITIES_OF_0039: Final[frozenset[str]] = frozenset({"client:merge"})
DISMISS_CAPABILITIES_OF_0040: Final[frozenset[str]] = frozenset({"client:dismiss_duplicate"})
CONTOUR_CAPABILITIES_OF_0043: Final[frozenset[str]] = frozenset(
    {"tenant:create", "user:create", "pipeline:create"}
)
#: ``contour:read`` — ревизия ``0044`` (план ``11-09``), ТОЛЬКО ``admin``: состояние
#: контура — сведение администратора. Свой узел — ``test_contour_journal.py``.
CONTOUR_READ_OF_0044: Final[frozenset[str]] = frozenset({"contour:read"})
#: ``tenant:theme`` / ``tenant:legal_class`` / ``tenant:layer`` — ревизия ``0045``
#: (план ``12-07``, ``CONFIG_CAPABILITIES``), ТОЛЬКО ``admin``: конфигурация
#: контура. Свои узлы — ``test_tenant_config_schema.py``, ``test_tenant_theme.py``,
#: ``test_legal_class.py``. Строки не было в коммите ревизии: узел медленный, и
#: красным он найден полной полосой плана ``12-19``.
CONFIG_CAPABILITIES_OF_0045: Final[frozenset[str]] = frozenset(
    {"tenant:theme", "tenant:legal_class", "tenant:layer"}
)
#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0045`` ТОЛЬКО ``admin``: ревизия ``0048``
#: (план ``12.1-12``) — ``tenant:telephony``, настройка телефонии контура. Свои узлы —
#: ``test_tenant_set_telephony.py``; этот лишь учитывает. Строка приехала ТЕМ ЖЕ коммитом,
#: что ревизия: узел медленный, и полоса плана ``12-19`` уже однажды нашла его красным.
TELEPHONY_CAPABILITY_OF_0048: Final[frozenset[str]] = frozenset({"tenant:telephony"})
#: ``task:move`` — ревизия ``0055`` (план ``12.2-01``), трём ролям людей И агенту: перенос задачи
#: по этапам доски. ``task_stage:*`` — та же ревизия, ТОЛЬКО ``admin``: настройка этапов. Свои
#: узлы — ``test_upgrade_procedure.py`` и план ``12.2-02``; этот лишь учитывает.
TASK_MOVE_OF_0055: Final[frozenset[str]] = frozenset({"task:move"})
TASK_STAGE_CAPABILITIES_OF_0055: Final[frozenset[str]] = frozenset(
    {"task_stage:create", "task_stage:rename", "task_stage:reorder", "task_stage:archive"}
)

#: Что приезжает до ``head`` каждой роли СВЕРХ ``client:import``.
BEYOND_0037: Final[dict[str, frozenset[str]]] = {
    "admin": MERGE_CAPABILITIES_OF_0039
    | DISMISS_CAPABILITIES_OF_0040
    | CONTOUR_CAPABILITIES_OF_0043
    | CONTOUR_READ_OF_0044
    | CONFIG_CAPABILITIES_OF_0045
    | TELEPHONY_CAPABILITY_OF_0048
    | TASK_MOVE_OF_0055
    | TASK_STAGE_CAPABILITIES_OF_0055,
    "head": MERGE_CAPABILITIES_OF_0039 | DISMISS_CAPABILITIES_OF_0040 | TASK_MOVE_OF_0055,
    "manager": DISMISS_CAPABILITIES_OF_0040 | TASK_MOVE_OF_0055,
    "agent": TASK_MOVE_OF_0055,
}


def _capabilities_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, code: str
) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "select rc.capability"
            "  from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = %s",
            (tenant_id, code),
        )
    }


def _a_contour_before_the_batch(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ``0036``: четыре роли и ни одного ``client:import``.

    Роли и права вставляются РУКАМИ, а не сидом: сид читает ``DEFAULT_ROLES``,
    то есть уже исправленный код, — и узел проверял бы код вместо миграции
    (форма ``test_deal_schema._a_contour_before_the_deal``).
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур до предпросмотра"),
    )
    for code, display, marker in (
        ("admin", "Админ", "stage:create"),
        ("head", "Руководитель", "user:read"),
        ("manager", "Менеджер", "client:read"),
        ("agent", "Автономный агент", "agent_run:record"),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        conn.execute(
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (tenant_id, role_id, marker),
        )
    return tenant_id


@pytest.mark.slow
def test_the_revision_backfills_the_import_right_of_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0037`` довыдаёт ``client:import`` админу и руководителю — и снимает откатом.

    **Права — ДАННЫЕ и КОД одновременно (Pitfall 8), и половины проверяются
    порознь.** Узел на декларации живёт в ``test_import_match.py`` и в
    ``tests/boundary/test_capability_completeness.py``; этот читает
    ``app.role_capability`` поднятой базы. Проба срывом — снять цикл ``_grant``
    из ``upgrade``: обязан покраснеть этот узел, и ТОЛЬКО он.

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade``.

    **Цепочка идёт до ``head``, и с ревизии ``0039`` ``head`` выдаёт больше, чем
    ``0037``.** Ожидание ПРОДВИНУТО, а не ослаблено: права ревизий ``0039`` и
    ``0040`` перечислены поимённо в :data:`BEYOND_0037`, равенство осталось
    равенством, и лишнее право по-прежнему роняет узел ИМЕНЕМ.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_BATCH)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_before_the_batch(connection)
            before = {c: _capabilities_of(connection, tenant_id, c) for c in ALL_ROLE_CODES}
        command.upgrade(cfg, "head")
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {c: _capabilities_of(connection, tenant_id, c) for c in ALL_ROLE_CODES}
        command.downgrade(cfg, BEFORE_BATCH)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled = {c: _capabilities_of(connection, tenant_id, c) for c in ALL_ROLE_CODES}
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    for code in GRANTED_ROLE_CODES:
        assert IMPORT_CAPABILITY not in before[code], (
            f"контур собран не в состоянии «до 0037»: {code} {sorted(before[code])}"
        )
        assert after[code] == before[code] | {IMPORT_CAPABILITY} | BEYOND_0037[code], (
            f"ревизия 0037 не довыдала {code} право {IMPORT_CAPABILITY}: {sorted(after[code])}"
        )
        assert rolled[code] == before[code], (
            f"откат 0037 не снял {IMPORT_CAPABILITY} у {code}:"
            f" {sorted(rolled[code] - before[code])}"
        )
    for code in DENIED_ROLE_CODES:
        assert after[code] == before[code] | BEYOND_0037[code], (
            f"ревизия 0037 выдала {code} лишнее: "
            f"{sorted(after[code] - before[code] - BEYOND_0037[code])}. Массовая "
            f"заливка меняет состав контура, а не одну карточку; {code} её не заводит. "
            f"Сверх неё до head приезжают только {sorted(BEYOND_0037[code])}"
        )
