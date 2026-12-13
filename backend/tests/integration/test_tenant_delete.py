"""Удаление контура — операция владельца базы (критерий 10 § Phase 12.1, план ``12.1-10``).

Схемная половина (надгробие, охраны «только дописывать», обезличивание, права на реестр) —
план ``12.1-09``, узлы ``test_tenant_tombstone.py``. Здесь — сама операция
``corecrm tenant delete --slug X --confirm X`` и её байты (``D-11-27``).

Форма главного узла сохранена из решения «на усмотрение исполнителя» (``12.1-CONTEXT``):
**два контура с ОДНИМ файлом — удаление A не трогает файл B.** До ``12.1-07`` адрес байтов
был одним хэшем, и два контура делили один файл тома: удаление A сносило бы документ B. С
раскладкой по тенантам у каждого своя копия, и узел держит, что удаление снимает ровно
каталог A.

Предметы, и ни один не выводится из другого:

1. **Строки и байты A сняты, B цел.** Строк A нет ни в одной таблице с колонкой тенанта,
   кроме двух журналов; каталога A в томе нет; файл B того же хэша лежит и читается.
2. **След и обезличивание.** Строка реестра A — надгробие; журнал A обезличен (``params``
   пусты, ключей нет, образы до/после пусты), а удаление оставило строку ``tenant.delete``
   системного актора с исходом ``ok``. Триггеры аудита НЕ гасились: на каждую снятую строку
   аудируемой таблицы — образ ``D`` с номером этого действия, и образ самого надгробия тоже.
3. **Отказы до записи:** ``--confirm`` не равен ``--slug`` (до базы), контура нет, роль под RLS.
4. **Повтор на надгробии** базу не трогает и доделывает байты.
5. **Отказ файловой системы** — код 78 строкой ПОСЛЕ коммита базы; повтор доделывает.

Узлы — только testcontainers (``slow``): они кладут и снимают контуры. Глагол против базы
разработки не запускается (Pitfall 4 исследования: сидовые узлы против 15432 стирают ``demo``).
"""

from __future__ import annotations

import hashlib
import importlib
import os
import stat
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.app.documents.storage import path_for
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.settings import get_settings
from tests.integration import test_auth, test_tenant_create, test_tenant_tombstone

app_role_url = test_auth.app_role_url
laid = test_tenant_create.laid
owner = test_tenant_create.owner

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Модуль операции — импортом во время узла: до него узлы краснеют своим отказом, а не
#: ошибкой сборки модуля.
DELETION_MODULE: Final = "corecrm.app.tenants.deletion"

#: Отказ конфигурации (``cli._EX_CONFIG``) — литералом: узел читает поведение.
EX_CONFIG: Final = 78

#: Актор следа удаления — контракт RESEARCH Q3, литералом, а не импортом из продукта.
DELETE_ACTOR: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://contour/delete-actor")

#: Два журнала, которые удаление НЕ снимает: они переживают запись, которую описывают (D-15).
JOURNALS: Final = frozenset({"app.action_log", "audit.change_log"})

#: Один файл, два контура: те же байты — тот же хэш, у каждого контура своя копия.
CONTENT: Final = "один файл, два контура — договор поставки".encode()
DIGEST: Final = hashlib.sha256(CONTENT).hexdigest()

#: Отказ ``tenant create`` на надгробии — та же строка, что держит узел ``12.1-09``.
CREATE_REFUSED: Final = test_tenant_tombstone.CREATE_REFUSED

#: DSN, который никуда не ведёт: порт 1 закрыт. Отказ «до базы» доказывается тем, что строка
#: отказа — своя, а не «база недоступна».
UNREACHABLE_DSN: Final = "postgresql://corecrm_owner:wrong@127.0.0.1:1/corecrm"


def _deletion() -> ModuleType:
    return importlib.import_module(DELETION_MODULE)


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Корень тома байтов процесса — пустой каталог узла; журнал запуска выключен."""
    folder = tmp_path / "documents"
    folder.mkdir()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(folder))
    monkeypatch.delenv("CORECRM_RUN_JOURNAL_DIR", raising=False)
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "2")
    get_settings.cache_clear()
    try:
        yield folder
    finally:
        get_settings.cache_clear()


def _create(app_role_url: str, monkeypatch: pytest.MonkeyPatch, laid: list[uuid.UUID]) -> str:
    """Контур продуктовым путём ``tenant create`` (шестью частями, журнал и образы — настоящие)."""
    slug = test_tenant_create._slug()
    laid.append(contour_id_for(slug))
    argv = test_tenant_create._cli_args(slug)
    assert test_tenant_create._run_cli(app_role_url, monkeypatch, *argv) == 0
    return slug


def _lay_document_and_history(
    owner: psycopg.Connection[TupleRow], root: Path, tenant_id: uuid.UUID
) -> Path:
    """Документ с байтами ``CONTENT`` и строка ленты — владельцем, внешние ключи погашены.

    Предмет узла — что удаление снимает, а не цепочка команд, которая эти строки заводит
    (её держат узлы документов и ленты). Лента — append-only: её ``DELETE`` охрана пускает
    только при надгробии (``12.1-09``), и строка здесь затем, чтобы узел этот путь прошёл.
    """
    with owner.transaction():
        owner.execute("set local session_replication_role = replica")
        owner.execute(
            "insert into app.document (id, tenant_id, client_id, interaction_id, content_hash,"
            " filename, mime, size_bytes) values (%s, %s, %s, %s, %s, 'договор.txt',"
            " 'text/plain', %s)",
            (uuid.uuid4(), tenant_id, uuid.uuid4(), uuid.uuid4(), DIGEST, len(CONTENT)),
        )
        owner.execute(
            "insert into public.history_event (id, tenant_id, client_id, occurred_at,"
            " source_kind, actor_kind, record_class, title)"
            " values (%s, %s, %s, now(), 'note', 'human', 'observed', 'Звонок клиента')",
            (uuid.uuid4(), tenant_id, uuid.uuid4()),
        )
    target = root / path_for(tenant_id, DIGEST)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(CONTENT)
    return target


def _delete(url: str, *argv: str) -> int:
    """``corecrm tenant delete …`` в процессе узла — тем путём, каким его зовёт обёртка."""
    get_settings.cache_clear()
    try:
        return int(cli.main(["--database-url", url, "tenant", "delete", *argv]))
    except SystemExit as stop:  # argparse: подкоманды нет — узел краснеет кодом, а не падает
        return int(stop.code) if isinstance(stop.code, int) else 1
    finally:
        get_settings.cache_clear()


def _one(conn: psycopg.Connection[TupleRow], query: Any, *args: object) -> tuple[Any, ...]:
    row = conn.execute(query, args).fetchone()
    assert row is not None
    return tuple(row)


_TENANT_TABLES_SQL: Final = (
    "select c.table_schema || '.' || c.table_name"
    "  from information_schema.columns c"
    "  join information_schema.tables t using (table_schema, table_name)"
    " where c.column_name = 'tenant_id' and t.table_type = 'BASE TABLE'"
    "   and c.table_schema in ('app', 'public', 'audit')"
    " order by 1"
)


def _tenant_tables(conn: psycopg.Connection[TupleRow]) -> tuple[str, ...]:
    """Все таблицы с колонкой тенанта — из каталога, а не из памяти."""
    return tuple(str(row[0]) for row in conn.execute(_TENANT_TABLES_SQL).fetchall())


def _rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Строк контура в каждой таблице с колонкой тенанта, кроме двух журналов."""
    counts: dict[str, int] = {}
    for table in _tenant_tables(conn):
        if table in JOURNALS:
            continue
        schema, name = table.split(".")
        query = sql.SQL("select count(*) from {} where tenant_id = %s").format(
            sql.Identifier(schema, name)
        )
        counts[table] = int(_one(conn, query, tenant_id)[0])
    return counts


def _audited(conn: psycopg.Connection[TupleRow]) -> set[str]:
    """Таблицы под ``zz_audit`` — по каталогу триггеров."""
    rows = conn.execute(
        "select n.nspname || '.' || c.relname from pg_trigger g"
        "  join pg_class c on c.oid = g.tgrelid join pg_namespace n on n.oid = c.relnamespace"
        " where g.tgname = 'zz_audit'"
    ).fetchall()
    return {str(row[0]) for row in rows}


#: Журналы контура: строки действий (все и несущие данные) и образы строк (все и с содержимым).
#: Образы — строки контура И строки реестра с его ``row_id`` (образы ``0042`` несут пустой тенант).
_JOURNAL_SQL: Final = (
    "select (select count(*) from app.action_log where tenant_id = %(t)s),"
    "       (select count(*) from app.action_log where tenant_id = %(t)s"
    "           and (params <> '{}'::jsonb or idempotency_key is not null)),"
    "       (select count(*) from audit.change_log"
    "         where tenant_id = %(t)s or (table_name = 'app.tenant' and row_id = %(t)s)),"
    "       (select count(*) from audit.change_log"
    "         where (tenant_id = %(t)s or (table_name = 'app.tenant' and row_id = %(t)s))"
    "           and (before is not null or after is not null))"
)


def _journal(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Числа журналов контура: строки, несущие данные, и образы с содержимым."""
    row = conn.execute(_JOURNAL_SQL, {"t": tenant_id}).fetchone()
    assert row is not None
    names = ("actions", "actions_with_data", "images", "images_with_data")
    return {name: int(value) for name, value in zip(names, row, strict=True)}


def _files_of(root: Path, tenant_id: uuid.UUID) -> list[str]:
    folder = root / str(tenant_id)
    return (
        sorted(path.relative_to(root).as_posix() for path in folder.rglob("*") if path.is_file())
        if folder.exists()
        else []
    )


def _tenant_id(owner: psycopg.Connection[TupleRow], slug: str) -> uuid.UUID:
    return uuid.UUID(str(_one(owner, "select id from app.tenant where slug = %s", slug)[0]))


# ---------------------------------------------------------------------------
# 1–2. Два контура, один хэш: строки и байты A сняты, B цел; след и обезличивание
# ---------------------------------------------------------------------------


def test_deleting_a_contour_removes_its_rows_and_bytes_and_spares_the_file_of_the_same_hash(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Главный узел критерия 10: ``tenant delete A`` снимает строки и каталог A, файл B цел."""
    slug_a = _create(app_role_url, monkeypatch, laid)
    slug_b = _create(app_role_url, monkeypatch, laid)
    tenant_a, tenant_b = _tenant_id(owner, slug_a), _tenant_id(owner, slug_b)
    file_a = _lay_document_and_history(owner, root, tenant_a)
    file_b = _lay_document_and_history(owner, root, tenant_b)
    assert file_a != file_b and file_a.read_bytes() == file_b.read_bytes()

    rows_a, rows_b = _rows(owner, tenant_a), _rows(owner, tenant_b)
    journal_a, journal_b = _journal(owner, tenant_a), _journal(owner, tenant_b)
    # Не вакуумно: у A есть строки охраняемых таблиц, данные в журнале и образы с содержимым.
    for table in ("app.document", "public.history_event", "app.agent_policy", "app.app_user"):
        assert rows_a[table] >= 1, (table, rows_a)
    assert journal_a["actions_with_data"] >= 1 and journal_a["images_with_data"] >= 1, journal_a
    capsys.readouterr()

    code = _delete(migrated_db, "--slug", slug_a, "--confirm", slug_a)
    streams = capsys.readouterr()
    assert code == 0, (code, streams.out, streams.err)

    # Байты: каталога A нет, файл B лежит и читается.
    left = _files_of(root, tenant_a)
    assert not left, f"осталось {len(left)} файлов контура A: {left}"
    assert not (root / str(tenant_a)).exists(), "каталог контура A остался"
    assert file_b.read_bytes() == CONTENT, "файл контура B того же хэша тронут"

    # Строки: у A — ни одной ни в одной таблице с колонкой тенанта, кроме журналов.
    after_a = _rows(owner, tenant_a)
    assert {table: n for table, n in after_a.items() if n} == {}, after_a
    deletion = _deletion()
    assert set(deletion.WIPE_ORDER) <= set(after_a), "порядок уборки называет таблицу без тенанта"
    assert _rows(owner, tenant_b) == rows_b, "строки соседа изменились"

    # Надгробие: строка реестра A осталась, слаг тот же, момент удаления стоит.
    registry = _one(owner, "select slug, deleted_at from app.tenant where id = %s", tenant_a)
    assert registry[0] == slug_a and registry[1] is not None, registry

    # След удаления: одна строка системного актора с исходом ok, без данных.
    trace = owner.execute(
        "select id, actor_kind, actor_id, outcome, subject_kind, subject_id, reversibility,"
        "       params, idempotency_key, finished_at is not null"
        "  from app.action_log where tenant_id = %s and command = 'tenant.delete'",
        (tenant_a,),
    ).fetchall()
    assert len(trace) == 1, trace
    action_id, *rest = trace[0]
    assert tuple(rest) == (
        "system",
        DELETE_ACTOR,
        "ok",
        "tenant",
        tenant_a,
        "irreversible",
        {},
        None,
        True,
    ), rest

    # Журнал A обезличен целиком; число его строк — прежнее плюс след удаления.
    after_journal_a = _journal(owner, tenant_a)
    assert after_journal_a["actions"] == journal_a["actions"] + 1, (journal_a, after_journal_a)
    assert after_journal_a["actions_with_data"] == 0, after_journal_a
    assert after_journal_a["images_with_data"] == 0, after_journal_a
    assert _journal(owner, tenant_b) == journal_b, "журнал соседа тронут"
    # Проверка повторного слага (D-11-43) стоит на command + outcome — они остались.
    assert (
        _one(
            owner,
            "select count(*) from app.action_log"
            " where tenant_id = %s and command = 'tenant.create' and outcome = 'ok'",
            tenant_a,
        )[0]
        >= 1
    )

    # Аудит не гасился: на каждую снятую строку аудируемой таблицы — образ D этого действия,
    # и образ надгробия (U реестра) — тоже этого действия.
    audited = _audited(owner)
    images = dict(
        owner.execute(
            "select table_name, count(*) from audit.change_log"
            " where tenant_id = %s and op = 'D' and action_id = %s group by table_name",
            (tenant_a, action_id),
        ).fetchall()
    )
    expected = {table: n for table, n in rows_a.items() if n and table in audited}
    assert expected, "ни одной аудируемой строки у A — узел проверял бы пустоту"
    assert images == expected, (images, expected)
    tombstone = _one(
        owner,
        "select count(*) from audit.change_log"
        " where table_name = 'app.tenant' and row_id = %s and op = 'U' and action_id = %s",
        tenant_a,
        action_id,
    )[0]
    assert tombstone == 1, "образ надгробия не несёт номера действия удаления"

    # Слаг занят навсегда: tenant create на нём отказывает строкой.
    capsys.readouterr()
    argv = test_tenant_create._cli_args(slug_a)
    assert test_tenant_create._run_cli(app_role_url, monkeypatch, *argv) == EX_CONFIG
    assert CREATE_REFUSED.format(slug=slug_a) in capsys.readouterr().err.splitlines()

    for line in streams.out.splitlines():
        line.encode("cp1251")
    assert any(f"«{slug_a}»" in line and str(tenant_a) in line for line in streams.out.splitlines())


# ---------------------------------------------------------------------------
# 3. Отказы до записи
# ---------------------------------------------------------------------------


def test_a_wrong_confirm_an_unknown_slug_or_a_role_under_rls_is_refused_and_touches_nothing(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Опечатка, чужое имя и роль приложения — строкой и кодом 78, контур не тронут."""
    slug = _create(app_role_url, monkeypatch, laid)
    tenant_id = _tenant_id(owner, slug)
    file = _lay_document_and_history(owner, root, tenant_id)
    rows, journal = _rows(owner, tenant_id), _journal(owner, tenant_id)
    deletion = _deletion()
    capsys.readouterr()

    # --confirm ≠ --slug — ДО базы: с недоступной базой строка та же, а не «база недоступна».
    for url in (UNREACHABLE_DSN, migrated_db):
        code = _delete(url, "--slug", slug, "--confirm", slug + "x")
        err = capsys.readouterr().err
        assert code == EX_CONFIG, (url, code, err)
        expected = deletion.PREFIX + deletion.CONFIRM_MISMATCH.format(slug=slug, confirm=slug + "x")
        assert expected in err.splitlines(), (url, err)

    # Контура нет.
    code = _delete(migrated_db, "--slug", "o-nobody-here", "--confirm", "o-nobody-here")
    err = capsys.readouterr().err
    assert code == EX_CONFIG, (code, err)
    assert deletion.PREFIX + deletion.NO_CONTOUR.format(slug="o-nobody-here") in err.splitlines()

    # Роль приложения (не обходит RLS) — операция уровня установки ей не принадлежит.
    code = _delete(app_role_url, "--slug", slug, "--confirm", slug)
    err = capsys.readouterr().err
    assert code == EX_CONFIG, (code, err)
    assert deletion.PREFIX + deletion.NOT_OWNER in err.splitlines(), err

    assert _rows(owner, tenant_id) == rows and _journal(owner, tenant_id) == journal
    assert _one(owner, "select deleted_at from app.tenant where id = %s", tenant_id) == (None,)
    assert file.read_bytes() == CONTENT


# ---------------------------------------------------------------------------
# 4. Повтор на надгробии
# ---------------------------------------------------------------------------


def test_a_repeat_on_the_tombstone_leaves_the_database_and_finishes_the_bytes(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Второй прогон базу не трогает (журнал и образы — те же числа), а подложенный файл снимает."""
    slug = _create(app_role_url, monkeypatch, laid)
    tenant_id = _tenant_id(owner, slug)
    _lay_document_and_history(owner, root, tenant_id)
    assert _delete(migrated_db, "--slug", slug, "--confirm", slug) == 0
    journal = _journal(owner, tenant_id)
    registry = _one(owner, "select deleted_at from app.tenant where id = %s", tenant_id)

    planted = root / path_for(tenant_id, DIGEST)
    planted.parent.mkdir(parents=True)
    planted.write_bytes(CONTENT)
    capsys.readouterr()

    code = _delete(migrated_db, "--slug", slug, "--confirm", slug)
    out = capsys.readouterr().out
    assert code == 0, (code, out)
    assert _journal(owner, tenant_id) == journal, "повтор на надгробии тронул журнал"
    assert _one(owner, "select deleted_at from app.tenant where id = %s", tenant_id) == registry
    left = _files_of(root, tenant_id)
    assert not left, f"осталось {len(left)} файлов контура: {left}"
    deletion = _deletion()
    assert deletion.PREFIX + deletion.BYTES_REMOVED.format(files=1) in out.splitlines(), out


# ---------------------------------------------------------------------------
# 5. Отказ файловой системы — после коммита базы
# ---------------------------------------------------------------------------


def _lock(folder: Path, file: Path) -> None:
    """Сделать файл неснимаемым: на Windows — атрибут «только чтение», на POSIX — каталог 0555."""
    if sys.platform == "win32":
        os.chmod(file, stat.S_IREAD)
    else:
        if os.geteuid() == 0:
            pytest.skip("root снимает файлы и из каталога 0555 — отказ ФС данными не сделать")
        folder.chmod(0o555)


def _unlock(folder: Path, file: Path) -> None:
    if sys.platform == "win32":
        os.chmod(file, stat.S_IREAD | stat.S_IWRITE)
    else:
        folder.chmod(0o755)


def test_a_refusal_of_the_file_system_exits_78_after_the_commit_and_a_repeat_finishes(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Байты не сняты — громко и кодом 78; база при этом уже удалена, повтор доделывает."""
    slug = _create(app_role_url, monkeypatch, laid)
    tenant_id = _tenant_id(owner, slug)
    file = _lay_document_and_history(owner, root, tenant_id)
    deletion = _deletion()
    capsys.readouterr()

    _lock(file.parent, file)
    try:
        code = _delete(migrated_db, "--slug", slug, "--confirm", slug)
        err = capsys.readouterr().err
    finally:
        _unlock(file.parent, file)
    assert code == EX_CONFIG, (code, err)
    assert deletion.PREFIX + deletion.BYTES_REFUSED in err.splitlines(), err
    assert file.exists(), "файл снят, а отказ напечатан"
    # База уже закоммичена: надгробие, строк нет, след удаления с исходом ok.
    assert _one(owner, "select deleted_at is not null from app.tenant where id = %s", tenant_id)[0]
    assert {table: n for table, n in _rows(owner, tenant_id).items() if n} == {}
    assert _one(
        owner,
        "select count(*) from app.action_log"
        " where tenant_id = %s and command = 'tenant.delete' and outcome = 'ok'",
        tenant_id,
    ) == (1,)

    code = _delete(migrated_db, "--slug", slug, "--confirm", slug)
    out = capsys.readouterr().out
    assert code == 0, (code, out)
    left = _files_of(root, tenant_id)
    assert not left, f"осталось {len(left)} файлов контура: {left}"
    assert deletion.PREFIX + deletion.BYTES_REMOVED.format(files=1) in out.splitlines(), out


# ---------------------------------------------------------------------------
# Парсер
# ---------------------------------------------------------------------------


def test_the_delete_parser_points_at_its_handler_and_requires_both_names() -> None:
    """Подкоманда разобрана к своему обработчику; сокращения ключей не принимаются."""
    args = cli.build_parser().parse_args(["tenant", "delete", "--slug", "a", "--confirm", "a"])
    assert args.func.__name__ == "_cmd_tenant_delete", args.func
    for argv in (
        ["tenant", "delete", "--slug", "a"],
        ["tenant", "delete", "--sl", "a", "--confirm", "a"],
    ):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(argv)
