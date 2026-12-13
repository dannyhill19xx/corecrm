"""Надгробие контура — схемная половина критерия 10 § Phase 12.1 (``D-11-27``, план ``12.1-09``).

Удаление контура — операция ВЛАДЕЛЬЦА базы (решение «после исследования»): строка
``app.tenant`` остаётся надгробием (``deleted_at``), слаг занят навсегда, журналы контура
обезличиваются. Сама операция и байты — план ``12.1-10``; здесь — то, на чём она стоит.

Предметы модуля, и ни один не выводится из другого:

1. **Роль приложения надгробия поставить не может** — и строку реестра снять тоже: иначе она
   открыла бы себе правку своего журнала (охраны пускают надгробие). Колоночный
   ``update (id)`` оставлен ровно блокировке ``for no key update`` двух команд
   (``test_tenant_row_lock.py``); сменить ``id`` не дают RLS ``WITH CHECK`` и внешние ключи.
2. **Обезличивание** ``app.depersonalise_contour`` — только на надгробии; стирает образы
   до/после контура (и образы строки реестра, в том числе положенные до ``0043`` с пустым
   тенантом) и параметры с ключами журнала; кто, когда, команда, исход и субъект остаются.
   Соседа не трогает. Повтор — нули.
3. **Откат ``0047``** возвращает базу к ``0046`` вместе с ТЕЛАМИ трёх охран и ровно с
   прежним набором прав роли приложения на реестре.
4. **Отказы на надгробии** (задача 2): онбординг, ``tenant configure`` и ``channel set``.

Узлы — только testcontainers (``slow``): они кладут и снимают контуры и опускают общую базу.
Охраны «только дописывать» владельцем — быстрым узлом ``tests/boundary/test_db_guards.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.seed import loader
from tests.boundary.test_db_guards import _registry_rights
from tests.conftest import APP_ROLE
from tests.integration import test_auth, test_tenant_configure, test_tenant_create
from tests.integration.test_migrations import _fingerprint, _plpgsql_functions, _swap_database

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
database = test_tenant_create.database
laid = test_tenant_create.laid

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Ревизия ДО надгробия, полным идентификатором.
BEFORE_TOMBSTONE: Final = "0046_identity_match_key"

#: SQLSTATE отказа обезличивания живого контура — часть контракта с ``12.1-10``.
NOT_DELETED: Final = "TD001"

#: Параметры и ключ строки журнала — НЕ пустые и с персональными данными: стирание пустого
#: прошло бы и у функции, не стирающей ничего.
PARAMS: Final = '{"email": "client@example.test", "subject": "Счёт за ноябрь"}'


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы кладут журнал, ставят надгробие и считают."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _journal_of_a_contour(owner: psycopg.Connection[TupleRow], laid: Contour) -> int:
    """Строка журнала с параметрами и ключом, образ правки человека и образ строки реестра.

    Одной транзакцией владельца с GUC действия — как шина: образы ложатся с ``action_id``
    этой строки. Плюс образ реестра формы ``0042`` (тенант образа пуст, до ``0043``): его
    обезличивание находит по ``row_id``, а не по ``tenant_id``.
    """
    with owner.transaction():
        owner.execute(
            "select set_config('app.tenant_id', %s, true),"
            "       set_config('app.actor_kind', 'human', true),"
            "       set_config('app.actor_id', %s, true)",
            (str(laid.tenant_id), str(laid.admin.user_id)),
        )
        row = owner.execute(
            "select app.begin_action(%s, %s::jsonb, %s, %s, %s, %s)",
            (
                "mail.ingest",
                PARAMS,
                "client",
                str(uuid.uuid4()),
                "reversible",
                f"<{uuid.uuid4().hex}@example.test>",
            ),
        ).fetchone()
        assert row is not None
        action_id = int(row[0])
        owner.execute(
            "update app.app_user set display_name = display_name || ' (правка)' where id = %s",
            (laid.admin.user_id,),
        )
        owner.execute(
            "update app.tenant set display_name = display_name || ' (правка)' where id = %s",
            (laid.tenant_id,),
        )
        owner.execute(
            "update app.action_log set outcome = 'ok', finished_at = now() where id = %s",
            (action_id,),
        )
    owner.execute(
        "insert into audit.change_log (tenant_id, table_name, row_id, pk, op, before, after)"
        " values (null, 'app.tenant', %s, jsonb_build_object('id', %s::text), 'U',"
        '         \'{"display_name": "Прежнее имя"}\'::jsonb,'
        '         \'{"display_name": "Новое имя"}\'::jsonb)',
        (laid.tenant_id, str(laid.tenant_id)),
    )
    return action_id


#: Образы контура: его строки и строки реестра с его ``row_id`` (в том числе с пустым тенантом).
_IMAGES_SQL: Final = (
    "select count(*) filter (where before is not null or after is not null), count(*)"
    "  from audit.change_log"
    " where tenant_id = %s or (table_name = 'app.tenant' and row_id = %s)"
)

#: Что обезличивание обязано оставить: кто, когда, какая команда, исход, субъект.
_KEPT_SQL: Final = (
    "select id, actor_kind, actor_id, command, outcome, started_at, finished_at,"
    "       subject_kind, subject_id, reversibility"
    "  from app.action_log where tenant_id = %s order by id"
)

_ERASABLE_SQL: Final = (
    "select count(*) from app.action_log"
    " where tenant_id = %s and (params <> '{}'::jsonb or idempotency_key is not null)"
)


def _one(owner: psycopg.Connection[TupleRow], query: Any, *args: object) -> tuple[Any, ...]:
    row = owner.execute(query, args).fetchone()
    assert row is not None
    return tuple(row)


# ---------------------------------------------------------------------------
# 1. Права роли приложения на реестр
# ---------------------------------------------------------------------------


def _as_app_in(app_role_url: str, tenant_id: uuid.UUID) -> psycopg.Connection[TupleRow]:
    conn = psycopg.connect(app_role_url)
    conn.execute("select set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    conn.commit()
    return conn


def _attempt(conn: psycopg.Connection[TupleRow], statement: Any, *args: object) -> str:
    """Исход оператора роли приложения: ``ok`` либо имя класса отказа. Откат — всегда."""
    try:
        conn.execute(statement, args)
    except psycopg.Error as refusal:
        conn.rollback()
        return type(refusal).__name__
    conn.rollback()
    return "ok"


def test_the_app_role_can_neither_set_the_tombstone_nor_delete_the_registry_row(
    app_role_url: str, contour: Contour
) -> None:
    """``set deleted_at`` и ``delete`` — ``InsufficientPrivilege``; чтение и блокировка — проходят.

    Сессия — СВОЕГО контура (GUC выставлен): политика реестра её строку видит и пускает,
    и отказ даёт именно грант, а не RLS. Смена ``id`` — колоночный грант её допускает, но
    ``WITH CHECK`` политики не пускает новую строку чужим идентификатором.
    """
    with _as_app_in(app_role_url, contour.tenant_id) as app:
        outcomes = {
            "update deleted_at": _attempt(app, "update app.tenant set deleted_at = now()"),
            "delete": _attempt(app, "delete from app.tenant"),
            "update display_name": _attempt(app, "update app.tenant set display_name = 'x'"),
            "update id": _attempt(app, "update app.tenant set id = %s", uuid.uuid4()),
            "select deleted_at": _attempt(app, "select deleted_at from app.tenant"),
            "for no key update": _attempt(app, "select 1 from app.tenant for no key update"),
        }
        # Строка, РОЖДЁННАЯ надгробием, на месте снятой уборкой: сессия ставит GUC на чужой
        # (осиротевший) идентификатор, и RLS вставку пропускает — останавливает грант.
        orphan = uuid.uuid4()
        for name, statement in (
            (
                "insert born tombstoned",
                "insert into app.tenant (id, slug, display_name, deleted_at)"
                " values (%s, %s, 'Сирота', now())",
            ),
            (
                "insert as tenant.create",
                "insert into app.tenant (id, slug, display_name, timezone)"
                " values (%s, %s, 'Сирота', 'Europe/Moscow')",
            ),
        ):
            app.execute("select set_config('app.tenant_id', %s, true)", (str(orphan),))
            outcomes[name] = _attempt(app, statement, orphan, f"o-{orphan.hex[:12]}")
        seen = app.execute("select id, deleted_at from app.tenant").fetchall()
        app.rollback()

    assert outcomes == {
        "update deleted_at": "InsufficientPrivilege",
        "delete": "InsufficientPrivilege",
        "update display_name": "InsufficientPrivilege",
        "update id": "InsufficientPrivilege",
        "select deleted_at": "ok",
        "for no key update": "ok",
        "insert born tombstoned": "InsufficientPrivilege",
        "insert as tenant.create": "ok",
    }, outcomes
    assert [tuple(row) for row in seen] == [(contour.tenant_id, None)], seen


# ---------------------------------------------------------------------------
# 2. Обезличивание журналов контура
# ---------------------------------------------------------------------------


def test_the_depersonalisation_refuses_a_live_contour_and_erases_only_the_tombstoned_one(
    owner: psycopg.Connection[TupleRow], contour: Contour, neighbour: Contour
) -> None:
    """Живой — отказ ``TD001``; надгробие — образы и параметры стёрты, след остался; сосед цел."""
    _journal_of_a_contour(owner, contour)
    _journal_of_a_contour(owner, neighbour)
    neighbour_before = (
        _one(owner, _IMAGES_SQL, neighbour.tenant_id, neighbour.tenant_id),
        _one(owner, _ERASABLE_SQL, neighbour.tenant_id),
    )

    with pytest.raises(psycopg.Error) as live:
        owner.execute("select * from app.depersonalise_contour(%s)", (contour.tenant_id,))
    assert live.value.sqlstate == NOT_DELETED, (live.value.sqlstate, str(live.value))
    assert "не удалён" in str(live.value), str(live.value)

    owner.execute("update app.tenant set deleted_at = now() where id = %s", (contour.tenant_id,))
    kept = owner.execute(_KEPT_SQL, (contour.tenant_id,)).fetchall()
    images, _ = _one(owner, _IMAGES_SQL, contour.tenant_id, contour.tenant_id)
    (rows,) = _one(owner, _ERASABLE_SQL, contour.tenant_id)
    assert images >= 4 and rows >= 1, (images, rows)

    erased = _one(owner, "select * from app.depersonalise_contour(%s)", contour.tenant_id)

    assert erased == (images, rows), f"функция вернула {erased}, стереть было {(images, rows)}"
    assert _one(owner, _IMAGES_SQL, contour.tenant_id, contour.tenant_id)[0] == 0
    assert _one(owner, _ERASABLE_SQL, contour.tenant_id) == (0,)
    assert owner.execute(_KEPT_SQL, (contour.tenant_id,)).fetchall() == kept, (
        "обезличивание тронуло кто/когда/команду/исход/субъект"
    )
    assert (
        _one(owner, _IMAGES_SQL, neighbour.tenant_id, neighbour.tenant_id),
        _one(owner, _ERASABLE_SQL, neighbour.tenant_id),
    ) == neighbour_before, "обезличивание тронуло журнал соседа"
    assert _one(owner, "select * from app.depersonalise_contour(%s)", contour.tenant_id) == (0, 0)


# ---------------------------------------------------------------------------
# 3. Откат 0047
# ---------------------------------------------------------------------------

State = tuple[Any, Any, tuple[set[str], set[str]]]


def _state(url: str) -> State:
    with psycopg.connect(url, autocommit=True) as conn:
        return _fingerprint(conn), _plpgsql_functions(conn), _registry_rights(conn)


def test_the_tombstone_revision_rolls_back_to_the_state_of_0046(migrated_db: str) -> None:
    """Откат ``0047`` — база ``0046``: схема, тела трёх охран и права роли на реестре.

    Эталон ``0046`` — ЗАНОВО и в ОТДЕЛЬНОЙ базе (довод — у
    ``test_migrations.test_the_provenance_revision_rolls_back_to_the_state_of_0015``).
    Права реестра читаются отдельно от слепка: слепок видит только табличные гранты, а
    колоночный ``update (id)`` живёт в ``attacl``. Все ``assert`` — после возврата на ``head``.
    """
    cfg = _alembic_config(migrated_db)
    at_head = _state(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_TOMBSTONE)
        rolled_back = _state(migrated_db)
    finally:
        command.upgrade(cfg, "head")
    restored = _state(migrated_db)

    fresh = f"corecrm_ref_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        admin.execute(f'create database "{fresh}"')
    fresh_url = _swap_database(migrated_db, fresh)
    try:
        command.upgrade(_alembic_config(fresh_url), BEFORE_TOMBSTONE)
        reference = _state(fresh_url)
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute(f'drop database if exists "{fresh}" with (force)')

    assert schema_revision(migrated_db) == schema_head()
    inserted = {f"INSERT ({column})" for column in ("id", "slug", "display_name", "timezone")}
    assert at_head[2] == ({"SELECT"}, {"UPDATE (id)", *inserted}), at_head[2]
    assert reference[2] == ({"SELECT", "INSERT", "UPDATE", "DELETE"}, set()), (
        f"права {APP_ROLE} на реестре у 0046 не те, что выдала 0001: {reference[2]}"
    )
    assert rolled_back[2] == reference[2], (
        f"откат 0047 вернул права {APP_ROLE} на реестре {rolled_back[2]}, у 0046 — {reference[2]}"
    )
    assert rolled_back[0] == reference[0], "откат 0047 оставил схему не в состоянии 0046"
    assert rolled_back[1] == reference[1], (
        "откат 0047 вернул схему, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )
    assert restored == at_head, "повторный upgrade не вернул состояние head"


# ---------------------------------------------------------------------------
# 4. Отказы на надгробии: удалённый контур не воскресает ни одним глаголом
# ---------------------------------------------------------------------------

#: Строки оператора — ДОСЛОВНО, а не импортом констант: константа, поменявшая слова, иначе
#: сверялась бы сама с собой.
CREATE_REFUSED: Final = "tenant create: контур «{slug}» удалён — машинное имя занято навсегда"
CONFIGURE_REFUSED: Final = (
    "контур «{slug}» удалён — машинное имя занято навсегда; файл к нему не применяется"
)
CHANNEL_SET_REFUSED: Final = (
    "channel set: контур «{slug}» удалён — машинное имя занято навсегда; строка канала не записана"
)
CHANNEL_LIST_REFUSED: Final = (
    "channel list: контур «{slug}» удалён — машинное имя занято навсегда; каналов у него нет"
)

#: Хвост channel set: выключить канал — правка, которая без отказа записала бы строку.
DISABLE_TELEGRAM: Final = ("--channel", "telegram", "--disable")

#: Где проход онбординга оставил бы след: строки контура и его журнал.
_LAID_SQL: Final = (
    "select (select count(*) from app.role where tenant_id = %(t)s),"
    "       (select count(*) from app.app_user where tenant_id = %(t)s),"
    "       (select count(*) from app.agent_policy where tenant_id = %(t)s),"
    "       (select count(*) from app.pipeline where tenant_id = %(t)s),"
    "       (select count(*) from app.action_log where tenant_id = %(t)s),"
    "       (select count(*) from app.tenant where slug = %(s)s)"
)


def _laid(owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID, slug: str) -> tuple[Any, ...]:
    row = owner.execute(_LAID_SQL, {"t": contour_id, "s": slug}).fetchone()
    assert row is not None
    return tuple(row)


def _as_deleted(
    owner: psycopg.Connection[TupleRow], migrated_db: str, contour_id: uuid.UUID, slug: str
) -> None:
    """Состояние, которое оставит операция удаления (``12.1-10``).

    Строк контура нет, журнал есть, строка реестра — надгробие. Строится уборкой сида и
    вставкой надгробия владельцем.
    """
    loader.wipe_tenant(migrated_db, tenant_id=contour_id)
    owner.execute(
        "insert into app.tenant (id, slug, display_name, deleted_at)"
        " values (%s, %s, 'Удалённый контур', now())",
        (contour_id, slug),
    )


def test_tenant_create_on_a_tombstone_exits_78_with_the_line_and_lays_nothing(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Pitfall 9: без отказа проход засчитал бы надгробие частью «контур» и достроил бы роли.

    Состояние — то, что оставит удаление: частей нет, журнал воплощения есть, строка реестра
    с ``deleted_at``. Подкоманда — тем путём, каким её зовёт обёртка поставки.
    """
    slug = test_tenant_create._slug()
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    argv = test_tenant_create._cli_args(slug)
    assert test_tenant_create._run_cli(app_role_url, monkeypatch, *argv) == 0
    _as_deleted(owner, migrated_db, contour_id, slug)
    before = _laid(owner, contour_id, slug)
    capsys.readouterr()

    code = test_tenant_create._run_cli(app_role_url, monkeypatch, *argv)
    err = capsys.readouterr().err

    assert code == 78, (code, err)
    assert CREATE_REFUSED.format(slug=slug) in err.splitlines(), err
    assert _laid(owner, contour_id, slug) == before, "отказ оставил строки: проход достраивал"
    assert before[:4] == (0, 0, 0, 0) and before[5] == 1, before


async def test_tenant_configure_on_a_tombstone_is_refused_and_applies_nothing(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """Файл к удалённому контуру не применяется: строка отказа, ни одной строки журнала."""
    slug, contour_id = await test_tenant_configure._contour(database, laid)
    owner.execute("update app.tenant set deleted_at = now() where id = %s", (contour_id,))
    path = test_tenant_configure._file(tmp_path / "file", "regulated_41fz = true\n")
    before = _laid(owner, contour_id, slug)

    with pytest.raises(test_tenant_configure._pass_module().ConfigureRefused) as refused:
        await test_tenant_configure._configure(database, slug, path)

    assert CONFIGURE_REFUSED.format(slug=slug) in refused.value.lines, refused.value.lines
    for line in refused.value.lines:
        line.encode("cp1251")
    assert _laid(owner, contour_id, slug) == before, "отказ оставил строки журнала"
    assert test_tenant_configure._config(owner, contour_id) is None


def test_channel_set_and_list_on_a_tombstone_refuse_and_write_nothing(
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    migrated_db: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``channel set`` и ``channel list --tenant`` удалённого контура — код 78 и строка."""
    slug = _one(owner, "select slug from app.tenant where id = %s", contour.tenant_id)[0]
    owner.execute("update app.tenant set deleted_at = now() where id = %s", (contour.tenant_id,))
    capsys.readouterr()

    set_code = cli.main(
        ["--database-url", migrated_db, "channel", "set", "--tenant", slug, *DISABLE_TELEGRAM]
    )
    set_err = capsys.readouterr().err
    list_code = cli.main(
        ["--database-url", migrated_db, "channel", "list", "--tenant", str(contour.tenant_id)]
    )
    list_err = capsys.readouterr().err

    assert (set_code, list_code) == (78, 78), (set_err, list_err)
    assert CHANNEL_SET_REFUSED.format(slug=slug) in set_err.splitlines(), set_err
    assert CHANNEL_LIST_REFUSED.format(slug=slug) in list_err.splitlines(), list_err
    channels = owner.execute(
        "select count(*) from app.messenger_channel where tenant_id = %s", (contour.tenant_id,)
    ).fetchone()
    assert channels == (0,), f"строка канала удалённого контура записана: {channels}"
