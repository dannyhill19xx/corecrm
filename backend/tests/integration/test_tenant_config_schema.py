"""Критерии 2 и 19: хранилище конфигурации тенанта — ревизия ``0045_tenant_config``.

План ``12-07``. Три предмета ревизии, и ни один не выводится из другого.

1. **``app.tenant_config``** — одна строка на контур: класс по 41-ФЗ, четыре значения
   акцента, метаданные логотипа, включённые инструменты слоя, канонизация
   идентичности. Под ``zz_audit``: образ строки и есть история темы и класса.
2. **``app.tenant_logo``** — байты логотипа с адресом по содержимому
   ``(tenant_id, sha256)``. Неизменяемые (прикладной роли ``select, insert``), не
   больше 262 144 байт, без аудита с доводом.
3. **Колоночные гранты 41-ФЗ** на ``app.messenger_channel``: прикладная роль может
   объявить ``forbidden_by_law`` — и ничего больше; ``enabled`` и ``token_file`` ей
   по-прежнему не выданы.

Плюс три права администратору (``tenant:theme``, ``tenant:legal_class``,
``tenant:layer``) и полный откат.

**Под какой ролью идут узлы.** Всё, что утверждает «видит» или «может записать»,
читается и пишется ПРИКЛАДНОЙ ролью под тенантом сессии. Владелец тестового
кластера — суперпользователь с ``rolbypassrls`` (``D-10-36``): те же утверждения его
соединением были бы зелены при снятой политике. Владелец только кладёт строки
соседа, считает и убирает за узлами.

**Модуль — только на testcontainers** (``slow``): узлы отката опускают общую базу
сессии, и на кластере контура разработки их не гоняют.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final, LiteralString

import psycopg
import pytest
from alembic import command
from psycopg import sql
from psycopg.rows import TupleRow

from corecrm.cli import _alembic_config, schema_head, schema_revision
from tests.integration import test_auth
from tests.integration.test_migrations import _rollback_states
from tests.task_stage_support import forget_task_stages

app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Роль приложения — та же, что у всех ревизий.
APP_ROLE: Final = "corecrm_app"

#: Три таблицы предмета. Литералами: узел читает базу, а не декларацию ревизии.
CONFIG: Final = "app.tenant_config"
LOGO: Final = "app.tenant_logo"
CHANNEL: Final = "app.messenger_channel"

#: Ревизия предмета и ревизия ПЕРЕД ней — полными идентификаторами: ``"0044"``
#: alembic не узнал бы.
CONFIG_REVISION: Final = "0045_tenant_config"
BEFORE_CONFIG: Final = "0044_contour_journal"

#: Три права ревизии — только администратору. Три, а не одно: у темы, класса и
#: слоя разная обратимость (довод ``app/defaults.py``).
CAPABILITIES: Final[tuple[str, ...]] = ("tenant:theme", "tenant:legal_class", "tenant:layer")

#: Предел байтов логотипа (P12-14, решение B2).
LOGO_LIMIT: Final = 262_144

#: Колонки строки конфигурации: имя → (тип, ``NOT NULL``). ``null`` у каждого поля
#: предмета — «не объявлено», и это разные ответы с ``false``/пустым набором.
CONFIG_COLUMNS: Final[dict[str, tuple[str, bool]]] = {
    "tenant_id": ("uuid", True),
    "regulated_41fz": ("boolean", False),
    "accent_light": ("text", False),
    "accent_foreground_light": ("text", False),
    "accent_dark": ("text", False),
    "accent_foreground_dark": ("text", False),
    "logo_sha256": ("text", False),
    "logo_mime": ("text", False),
    "logo_width": ("integer", False),
    "logo_height": ("integer", False),
    "layer_tools": ("ARRAY", True),
    "identity_canonicalize": ("text", False),
    "updated_at": ("timestamp with time zone", True),
}

#: Колонки таблицы байтов. Все ``NOT NULL``: строка логотипа без любой из них —
#: не логотип.
LOGO_COLUMNS: Final[dict[str, tuple[str, bool]]] = {
    "tenant_id": ("uuid", True),
    "sha256": ("text", True),
    "mime": ("text", True),
    "width": ("integer", True),
    "height": ("integer", True),
    "bytes": ("bytea", True),
    "created_at": ("timestamp with time zone", True),
}

#: Что прикладная роль правит в строке конфигурации — всё, КРОМЕ ключа. ``update``
#: ключа увёл бы строку в чужой контур мимо всех проверок команды.
CONFIG_UPDATABLE: Final = frozenset(CONFIG_COLUMNS) - {"tenant_id"}

#: Колоночные права роли на канал, стоявшие ДО ревизии: две отметки-наблюдения
#: (``0026``, ``0041``). Откат ``0045`` их НЕ трогает.
CHANNEL_OBSERVATIONS: Final = frozenset({"UPDATE on last_seen_at", "UPDATE on last_success_at"})

#: Что ревизия добавляет на канал — ровно запрет по праву: вставка строки с тремя
#: колонками и правка одной (``on conflict do update`` нужны обе половины).
CHANNEL_LAW: Final = frozenset(
    {
        "INSERT on tenant_id",
        "INSERT on channel",
        "INSERT on forbidden_by_law",
        "UPDATE on forbidden_by_law",
    }
)

#: Законный акцент: четыре ``#rrggbb`` строчными, текст на акценте — серый.
ACCENT: Final[Mapping[str, str]] = {
    "accent_light": "#00a27c",
    "accent_foreground_light": "#ffffff",
    "accent_dark": "#7aa5ff",
    "accent_foreground_dark": "#111111",
}

#: Байты законного логотипа. База структуру PNG не разбирает (это делает правило
#: темы, план ``12-08``) — ей важны адрес, размер, тип и стороны.
PNG_BYTES: Final = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# ---------------------------------------------------------------------------
# Общие приборы
# ---------------------------------------------------------------------------


def _new_tenant(conn: psycopg.Connection[TupleRow], label: str) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"c-{tenant_id.hex[:12]}", f"Контур конфигурации {label}"),
    )
    return tenant_id


def _drop_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Убрать контур узла. Конфигурация — раньше байтов: она ссылается на них."""
    # Узел отката поднимает базу через 0055, а она засевает этапы задач и этому контуру.
    forget_task_stages(conn, tenant_id)
    for statement in (
        "delete from app.tenant_config where tenant_id = %s",
        "delete from app.tenant_logo where tenant_id = %s",
        "delete from app.messenger_channel where tenant_id = %s",
        "delete from app.role_capability where tenant_id = %s",
        "delete from app.role where tenant_id = %s",
        "delete from app.tenant where id = %s",
    ):
        conn.execute(statement, (tenant_id,))


@pytest.fixture
def pair(migrated_db: str) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два контура: первый — тот, чьей сессией смотрят и пишут; второй — сосед."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        mine = _new_tenant(conn, "A")
        neighbour = _new_tenant(conn, "B")
    yield mine, neighbour
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _drop_tenant(conn, mine)
        _drop_tenant(conn, neighbour)


@contextmanager
def as_tenant(url: str, tenant_id: uuid.UUID) -> Iterator[psycopg.Connection[TupleRow]]:
    """Транзакция ПРИКЛАДНОЙ роли с тенантом сессии — той же формы, что ``uow.py``.

    Контекст ставится ``set_config(..., true)`` и живёт ровно эту транзакцию; она
    коммитится на выходе и откатывается на исключении.
    """
    with psycopg.connect(url) as conn:
        with conn.transaction():
            conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            yield conn


def _insert(conn: psycopg.Connection[TupleRow], table: str, values: Mapping[str, object]) -> None:
    """Вставка строки по словарю колонок — имена через ``sql.Identifier``, значения параметрами."""
    schema, _, name = table.partition(".")
    columns = list(values)
    conn.execute(
        sql.SQL("insert into {} ({}) values ({})").format(
            sql.Identifier(schema, name),
            sql.SQL(", ").join(sql.Identifier(column) for column in columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        ),
        [values[column] for column in columns],
    )


def _logo(
    tenant_id: uuid.UUID,
    payload: bytes = PNG_BYTES,
    *,
    mime: str = "image/png",
    width: int = 112,
    height: int = 24,
    sha256: str | None = None,
) -> dict[str, object]:
    """Строка ``app.tenant_logo``: адрес по умолчанию — настоящий хэш байтов."""
    return {
        "tenant_id": tenant_id,
        "sha256": hashlib.sha256(payload).hexdigest() if sha256 is None else sha256,
        "mime": mime,
        "width": width,
        "height": height,
        "bytes": payload,
    }


def _logo_meta(logo: Mapping[str, object]) -> dict[str, object]:
    """Метаданные логотипа в строке конфигурации — те же, что у строки байтов."""
    return {
        "logo_sha256": logo["sha256"],
        "logo_mime": logo["mime"],
        "logo_width": logo["width"],
        "logo_height": logo["height"],
    }


def _owner_count(
    conn: psycopg.Connection[TupleRow], table: LiteralString, tenant: uuid.UUID
) -> int:
    """Строк контура в таблице — счёт ВЛАДЕЛЬЦА, мимо RLS."""
    row = conn.execute(
        sql.SQL("select count(*) from {} where tenant_id = %s").format(
            sql.Identifier(*table.split("."))
        ),
        (tenant,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _table_grants(conn: psycopg.Connection[TupleRow], table: str) -> frozenset[str]:
    """Табличные гранты прикладной роли на таблицу."""
    schema, _, name = table.partition(".")
    return frozenset(
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = %s and table_name = %s and grantee = %s",
            (schema, name, APP_ROLE),
        )
    )


def _column_grants(conn: psycopg.Connection[TupleRow], table: str) -> frozenset[str]:
    """Колоночные гранты прикладной роли — из ``pg_attribute.attacl``.

    Не из ``information_schema.column_privileges``: то представление разворачивает
    ТАБЛИЧНЫЙ грант в строку на каждую колонку, и табличный ``select`` выглядел бы
    как тринадцать колоночных (приём ``test_upgrade_procedure._column_rights``).
    """
    schema, _, name = table.partition(".")
    return frozenset(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select acl.privilege_type, a.attname
              from pg_attribute as a
              join pg_class as c on c.oid = a.attrelid
              join pg_namespace as n on n.oid = c.relnamespace
              cross join lateral aclexplode(a.attacl) as acl
              join pg_roles as r on r.oid = acl.grantee
             where n.nspname = %s and c.relname = %s and r.rolname = %s
               and a.attnum > 0 and not a.attisdropped
            """,
            (schema, name, APP_ROLE),
        )
    )


def _rls_refusal(error: psycopg.Error) -> bool:
    """Отказ ПОЛИТИКИ, а не отсутствия гранта: оба приходят ``42501``."""
    return "row-level security" in (error.diag.message_primary or "")


# ---------------------------------------------------------------------------
# S1: обе таблицы есть и закрыты политикой
# ---------------------------------------------------------------------------


def _columns(conn: psycopg.Connection[TupleRow], table: str) -> dict[str, tuple[str, bool]]:
    schema, _, name = table.partition(".")
    return {
        str(row[0]): (str(row[1]), row[2] == "NO")
        for row in conn.execute(
            "select column_name, data_type, is_nullable from information_schema.columns"
            " where table_schema = %s and table_name = %s",
            (schema, name),
        )
    }


def _primary_key(conn: psycopg.Connection[TupleRow], table: str) -> list[str]:
    row = conn.execute(
        """
        select array_agg(a.attname order by k.ord)
          from pg_constraint as c
          cross join lateral unnest(c.conkey) with ordinality as k(attnum, ord)
          join pg_attribute as a on a.attrelid = c.conrelid and a.attnum = k.attnum
         where c.conrelid = %s::regclass and c.contype = 'p'
        """,
        (table,),
    ).fetchone()
    assert row is not None
    return list(row[0] or [])


def _references(conn: psycopg.Connection[TupleRow], table: str) -> set[str]:
    """Таблицы, на которые ссылаются внешние ключи ``table``."""
    return {
        str(row[0])
        for row in conn.execute(
            "select confrelid::regclass::text from pg_constraint"
            " where conrelid = %s::regclass and contype = 'f'",
            (table,),
        )
    }


def _user_triggers(conn: psycopg.Connection[TupleRow], table: str) -> list[str]:
    """Пользовательские триггеры таблицы — по имени, без ``regclass``: таблицы может не быть."""
    schema, _, name = table.partition(".")
    return [
        str(row[0])
        for row in conn.execute(
            "select t.tgname from pg_trigger as t"
            "  join pg_class as c on c.oid = t.tgrelid"
            "  join pg_namespace as n on n.oid = c.relnamespace"
            " where n.nspname = %s and c.relname = %s and not t.tgisinternal order by 1",
            (schema, name),
        )
    ]


def test_both_tables_exist_and_are_closed_by_a_policy(db: psycopg.Connection[TupleRow]) -> None:
    """``app.tenant_config`` и ``app.tenant_logo`` есть и закрыты политикой — читается каталогом.

    **Красное предъявлено ПЕРВЫМ**: до ревизии ``0045`` узел падает на первом же
    утверждении («таблицы нет»). Дальше каждое утверждение называет своё свойство:
    RLS и FORCE, одна политика ``for all`` прикладной роли с ``using`` И ``with
    check`` по GUC тенанта, колонки, первичный ключ, внешние ключи, триггеры.
    """
    for table in (CONFIG, LOGO):
        schema, _, name = table.partition(".")
        rel = db.execute(
            "select c.relrowsecurity, c.relforcerowsecurity"
            "  from pg_class as c join pg_namespace as n on n.oid = c.relnamespace"
            " where n.nspname = %s and c.relname = %s and c.relkind = 'r'",
            (schema, name),
        ).fetchone()
        assert rel is not None, f"таблицы {table} нет: конфигурации контура негде лечь"
        assert rel[0] is True, f"{table}: RLS не включена"
        assert rel[1] is True, f"{table}: нет FORCE — владелец обходит политику"

        policies = db.execute(
            "select p.polname, p.polcmd, p.polpermissive,"
            "       array(select rolname from pg_roles where oid = any(p.polroles) order by 1),"
            "       pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid)"
            "  from pg_policy as p where p.polrelid = %s::regclass",
            (table,),
        ).fetchall()
        assert len(policies) == 1, f"{table}: политик {len(policies)}, ожидалась одна"
        policy_name, cmd, permissive, roles, qual, check = policies[0]
        assert policy_name == "tenant_isolation", f"{table}: политика {policy_name!r}"
        assert cmd == "*", f"{table}: политика не for all: {cmd!r}"
        assert permissive is True
        assert list(roles) == [APP_ROLE], f"{table}: политика выдана не прикладной роли: {roles}"
        for label, expression in (("using", qual), ("with check", check)):
            assert expression is not None, f"{table}: у политики нет {label}"
            assert "app.tenant_id" in str(expression) and "tenant_id" in str(expression), (
                f"{table}: {label} политики не по GUC тенанта: {expression}"
            )

    assert _columns(db, CONFIG) == CONFIG_COLUMNS, f"колонки конфигурации: {_columns(db, CONFIG)}"
    assert _columns(db, LOGO) == LOGO_COLUMNS, f"колонки логотипа: {_columns(db, LOGO)}"

    assert _primary_key(db, CONFIG) == ["tenant_id"], "строка конфигурации — одна на контур"
    assert _primary_key(db, LOGO) == ["tenant_id", "sha256"], (
        "адрес логотипа — по содержимому внутри контура: (tenant_id, sha256)"
    )

    # Ссылка на реестр — то, по чему перепись уборки сида находит таблицу
    # (`test_the_wipe_covers_every_table_that_points_at_the_tenant`).
    assert _references(db, CONFIG) == {"app.tenant", LOGO}, (
        f"внешние ключи конфигурации: {_references(db, CONFIG)}. Ожидались реестр и байты "
        "логотипа: строка, называющая логотип, байтов которого нет, не выразима"
    )
    assert _references(db, LOGO) == {"app.tenant"}, (
        f"внешние ключи логотипа: {_references(db, LOGO)}"
    )

    assert _user_triggers(db, CONFIG) == ["zz_audit"], (
        f"на конфигурации триггеры {_user_triggers(db, CONFIG)}: без zz_audit у смены темы и "
        "класса нет before-образа"
    )
    assert _user_triggers(db, LOGO) == [], (
        f"на байтах логотипа триггеры {_user_triggers(db, LOGO)}: аудит удвоил бы журнал байтами"
    )


# ---------------------------------------------------------------------------
# S2: сосед не видит и не пишет — механизмом, а не предикатом
# ---------------------------------------------------------------------------


def test_a_neighbour_sees_neither_the_config_nor_the_logo(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Строки контура ``B`` не видны сессии ``A`` — ни счётом, ни адресом, ни правкой.

    В тексте запросов предиката по тенанту НЕТ: изоляцию делает RLS. Вторая
    половина — хозяин свои строки ВИДИТ: пустота у обоих была бы политикой, не
    пускающей никого, а не изоляцией.
    """
    mine, neighbour = pair
    logo = _logo(neighbour)
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        _insert(owner, LOGO, logo)
        _insert(owner, CONFIG, {"tenant_id": neighbour, **ACCENT, **_logo_meta(logo)})

    with as_tenant(app_role_url, mine) as conn:
        configs = conn.execute("select tenant_id from app.tenant_config").fetchall()
        logos = conn.execute("select tenant_id from app.tenant_logo").fetchall()
        by_address = conn.execute(
            "select 1 from app.tenant_logo where tenant_id = %s and sha256 = %s",
            (neighbour, logo["sha256"]),
        ).fetchall()
        touched = conn.execute("update app.tenant_config set accent_light = '#000000'").rowcount
    assert configs == [] and logos == [], (
        f"сессия A видит конфигурацию {configs} и логотипы {logos} соседа"
    )
    assert by_address == [], "логотип соседа нашёлся адресом (tenant_id, sha256)"
    assert touched == 0, f"правка без предиката из сессии A тронула {touched} строк соседа"

    with as_tenant(app_role_url, neighbour) as conn:
        own_config = conn.execute("select accent_light from app.tenant_config").fetchall()
        own_logos = conn.execute("select sha256 from app.tenant_logo").fetchall()
    assert own_config == [(ACCENT["accent_light"],)], (
        f"хозяин видит свою конфигурацию как {own_config}: правка соседа дошла, либо политика "
        "не пускает и хозяина"
    )
    assert own_logos == [(logo["sha256"],)], f"хозяин видит свои логотипы как {own_logos}"


def test_a_neighbour_cannot_write_into_another_contour(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Вставка строки конфигурации и логотипа с тенантом соседа отвергается ПОЛИТИКОЙ.

    Это половина ``with check``. Замер ``06-04``: простое удаление ``with check`` у
    политики ``for all`` ХОЛОСТО — Postgres переиспользует ``using`` как проверку
    вставки; краснит только подмена на ``with check (true)``. Отказ сверяется по
    тексту сервера: ``42501`` приходит и от недостающего гранта, а узел утверждает
    именно политику.
    """
    mine, neighbour = pair
    for table, values in (
        (CONFIG, {"tenant_id": neighbour, "regulated_41fz": True}),
        (LOGO, _logo(neighbour)),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as caught:
            with as_tenant(app_role_url, mine) as conn:
                _insert(conn, table, values)
        assert _rls_refusal(caught.value), (
            f"{table}: вставка в чужой контур отвергнута не политикой: {caught.value}"
        )

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert _owner_count(owner, "app.tenant_config", neighbour) == 0, "конфигурация легла соседу"
        assert _owner_count(owner, "app.tenant_logo", neighbour) == 0, "логотип лёг соседу"


# ---------------------------------------------------------------------------
# S3: CHECK-и — второй рубеж за правилами темы (P12-08)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Refusal:
    """Запись, которую база обязана отвергнуть, и констрейнт, которым она это делает.

    Констрейнт назван ИМЕНЕМ: в половине случаев значение нарушает сразу и «своё»
    правило, и соседнее (три акцента из четырёх — это ещё и неполный набор), и
    узел, ловящий любой ``CheckViolation``, был бы зелён за чужую причину.
    """

    label: str
    constraint: str
    logo: Mapping[str, object] | None = None
    config: Mapping[str, object] | None = None
    error: type[psycopg.Error] = psycopg.errors.CheckViolation


def _accent(**override: str | None) -> dict[str, object]:
    return {**ACCENT, **override}


def _refusals(tenant: uuid.UUID) -> list[Refusal]:
    good = _logo(tenant)
    return [
        Refusal(
            "верхний регистр",
            "tenant_config_accent_form_ck",
            config=_accent(accent_light="#FFFFFF"),
        ),
        Refusal("три знака", "tenant_config_accent_form_ck", config=_accent(accent_dark="#fff")),
        Refusal(
            "функция цвета",
            "tenant_config_accent_form_ck",
            config=_accent(accent_light="rgb(0, 162, 124)"),
        ),
        Refusal(
            "три акцента из четырёх",
            "tenant_config_accent_whole_ck",
            config=_accent(accent_foreground_dark=None),
        ),
        Refusal(
            "текст на акценте не серый",
            "tenant_config_accent_grey_ck",
            config=_accent(accent_foreground_light="#fffff0"),
        ),
        Refusal(
            "логотип на байт больше предела",
            "tenant_logo_size_ck",
            logo=_logo(tenant, PNG_BYTES + b"\x00" * (LOGO_LIMIT + 1 - len(PNG_BYTES))),
        ),
        Refusal("SVG в байтах", "tenant_logo_mime_ck", logo=_logo(tenant, mime="image/svg+xml")),
        Refusal(
            "адрес не равен хэшу байтов",
            "tenant_logo_address_ck",
            logo=_logo(tenant, sha256=hashlib.sha256(b"other").hexdigest()),
        ),
        Refusal("нулевая высота", "tenant_logo_dimensions_ck", logo=_logo(tenant, height=0)),
        Refusal(
            "SVG в конфигурации",
            "tenant_config_logo_mime_ck",
            logo=good,
            config={**_logo_meta(good), "logo_mime": "image/svg+xml"},
        ),
        Refusal(
            "три поля логотипа из четырёх",
            "tenant_config_logo_whole_ck",
            logo=good,
            config={**_logo_meta(good), "logo_height": None},
        ),
        Refusal(
            "логотип без байтов",
            "tenant_config_logo_fk",
            config=_logo_meta(good),
            error=psycopg.errors.ForeignKeyViolation,
        ),
    ]


#: Ярлыки отказов — параметры узла. Список строится от тенанта узла, поэтому
#: параметризуется ИНДЕКС, а сам отказ собирается внутри.
REFUSAL_LABELS: Final[tuple[str, ...]] = tuple(item.label for item in _refusals(uuid.UUID(int=0)))


@pytest.mark.parametrize("label", REFUSAL_LABELS)
def test_the_schema_refuses_a_malformed_theme(
    app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID], label: str
) -> None:
    """Каждое нарушение формы темы отвергается БАЗОЙ — прикладной ролью, своим констрейнтом.

    Правило темы (план ``12-08``) проверяет то же раньше, на записи; CHECK — второй
    рубеж на случай ручной правки базы (P12-08): значение акцента уходит в
    CSS-переменную на каждом экране, и невалидное гасит первичную кнопку целиком.
    """
    mine, _ = pair
    refusal = next(item for item in _refusals(mine) if item.label == label)
    with pytest.raises(refusal.error) as caught:
        with as_tenant(app_role_url, mine) as conn:
            if refusal.logo is not None:
                _insert(conn, LOGO, refusal.logo)
            if refusal.config is not None:
                _insert(conn, CONFIG, {"tenant_id": mine, **refusal.config})
    assert caught.value.diag.constraint_name == refusal.constraint, (
        f"«{label}» отвергнуто констрейнтом {caught.value.diag.constraint_name!r}, а ожидался "
        f"{refusal.constraint!r}: узел был бы зелён за чужую причину"
    )


def test_the_schema_accepts_a_whole_theme_and_a_logo_at_the_limit(
    app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Половина приёма: законный набор и логотип РОВНО в предел ложатся.

    Половина отказа без половины приёма зелена у таблицы, куда не пишется ничего.
    Логотип — ровно 262 144 байт: граница включительна. Пустая строка (только
    класс) тоже законна: «все четыре или ни одного».
    """
    mine, neighbour = pair
    at_limit = _logo(mine, PNG_BYTES + b"\x00" * (LOGO_LIMIT - len(PNG_BYTES)), mime="image/webp")
    with as_tenant(app_role_url, mine) as conn:
        _insert(conn, LOGO, at_limit)
        _insert(conn, CONFIG, {"tenant_id": mine, **ACCENT, **_logo_meta(at_limit)})
        row = conn.execute(
            "select accent_light, accent_foreground_dark, logo_mime, layer_tools,"
            "       regulated_41fz, identity_canonicalize from app.tenant_config"
        ).fetchone()
        size = conn.execute("select octet_length(bytes) from app.tenant_logo").fetchone()
    assert row == ("#00a27c", "#111111", "image/webp", [], None, None), row
    assert size == (LOGO_LIMIT,), f"логотип в предел лёг размером {size}"

    with as_tenant(app_role_url, neighbour) as conn:
        _insert(conn, CONFIG, {"tenant_id": neighbour, "regulated_41fz": False})
        bare = conn.execute("select regulated_41fz, accent_light from app.tenant_config").fetchone()
    assert bare == (False, None), f"строка только с классом: {bare}"


# ---------------------------------------------------------------------------
# S4: гранты — точно
# ---------------------------------------------------------------------------


def test_the_app_role_holds_exactly_the_declared_grants(db: psycopg.Connection[TupleRow]) -> None:
    """Прикладной роли — ровно объявленное, и ни грантом больше.

    Конфигурация: ``select, insert`` строкой, ``update`` — по колонкам конфигурации,
    без ключа; ``delete`` нет («нет строки» — тоже ответ, и снимать его некому).
    Логотип: ``select, insert``, без ``update``/``delete`` — байты под адресом их хэша
    неизменны по построению, а старые нужны откату темы.
    """
    assert _table_grants(db, CONFIG) == {"SELECT", "INSERT"}, (
        f"табличные гранты на {CONFIG}: {sorted(_table_grants(db, CONFIG))}"
    )
    assert _column_grants(db, CONFIG) == {f"UPDATE on {name}" for name in CONFIG_UPDATABLE}, (
        f"колоночные гранты на {CONFIG}: {sorted(_column_grants(db, CONFIG))}. update ключа "
        "увёл бы строку в чужой контур"
    )
    assert _table_grants(db, LOGO) == {"SELECT", "INSERT"}, (
        f"табличные гранты на {LOGO}: {sorted(_table_grants(db, LOGO))}"
    )
    assert _column_grants(db, LOGO) == set(), (
        f"колоночные гранты на {LOGO}: {sorted(_column_grants(db, LOGO))}"
    )


# ---------------------------------------------------------------------------
# S5: 41-ФЗ — роль объявляет запрет по праву и ничего больше
# ---------------------------------------------------------------------------

#: Запрет по праву — ровно та форма, которой его поставит команда ``12-10``.
DECLARE_LAW: Final = (
    "insert into app.messenger_channel (tenant_id, channel, forbidden_by_law)"
    " values (%s, %s, %s)"
    " on conflict (tenant_id, channel) do update set forbidden_by_law = excluded.forbidden_by_law"
)


def test_the_app_role_may_declare_the_law_and_nothing_else_on_a_channel(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``forbidden_by_law`` пишется прикладной ролью; ``enabled`` и ``token_file`` — нет.

    Дважды одно и то же значение, затем обратное: вторая запись идёт веткой
    ``do update``, и ей нужна вторая половина гранта. Свежая строка — ``enabled =
    false``: запрет по праву не включает канал. Отказ на ``enabled``/``token_file``
    — ``permission denied``, а не политика: путь к секрету и включение канала
    остаются владельцу (довод ``0026``).
    """
    mine, _ = pair
    with as_tenant(app_role_url, mine) as conn:
        conn.execute(DECLARE_LAW, (mine, "telegram", True))
        conn.execute(DECLARE_LAW, (mine, "telegram", False))
        conn.execute(DECLARE_LAW, (mine, "telegram", True))
        conn.execute(DECLARE_LAW, (mine, "whatsapp", True))
    with psycopg.connect(migrated_db, autocommit=True) as owner:
        rows = owner.execute(
            "select channel, enabled, token_file, forbidden_by_law from app.messenger_channel"
            " where tenant_id = %s order by channel",
            (mine,),
        ).fetchall()
    assert rows == [("telegram", False, None, True), ("whatsapp", False, None, True)], (
        f"строки канала после объявления запрета: {rows}"
    )

    forbidden: list[tuple[str, LiteralString, tuple[object, ...]]] = [
        (
            "вставка с enabled",
            "insert into app.messenger_channel (tenant_id, channel, forbidden_by_law, enabled)"
            " values (%s, %s, %s, %s)",
            (mine, "whatsapp", True, True),
        ),
        (
            "вставка с token_file",
            "insert into app.messenger_channel (tenant_id, channel, forbidden_by_law, token_file)"
            " values (%s, %s, %s, %s)",
            (mine, "whatsapp", True, "/run/secrets/telegram"),
        ),
        (
            "ветка do update включает канал",
            "insert into app.messenger_channel (tenant_id, channel, forbidden_by_law)"
            " values (%s, %s, %s)"
            " on conflict (tenant_id, channel) do update set enabled = true",
            (mine, "telegram", True),
        ),
        (
            "правка пути к секрету",
            "update app.messenger_channel set token_file = %s where channel = %s",
            ("/run/secrets/other", "telegram"),
        ),
    ]
    for label, statement, params in forbidden:
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as caught:
            with as_tenant(app_role_url, mine) as conn:
                conn.execute(statement, params)
        assert not _rls_refusal(caught.value), (
            f"«{label}» отвергнуто политикой, а не отсутствием гранта: {caught.value}"
        )

    with psycopg.connect(migrated_db, autocommit=True) as owner:
        assert _table_grants(owner, CHANNEL) == {"SELECT"}, (
            f"табличные гранты на {CHANNEL}: {sorted(_table_grants(owner, CHANNEL))}. Строчный "
            "insert или update дал бы процессу право включить себе канал"
        )
        assert _column_grants(owner, CHANNEL) == CHANNEL_OBSERVATIONS | CHANNEL_LAW, (
            f"колоночные гранты на {CHANNEL}: {sorted(_column_grants(owner, CHANNEL))}"
        )
        after = owner.execute(
            "select channel, enabled, token_file from app.messenger_channel"
            " where tenant_id = %s order by channel",
            (mine,),
        ).fetchall()
    assert after == [("telegram", False, None), ("whatsapp", False, None)], (
        f"канал после отказов: {after}"
    )


# ---------------------------------------------------------------------------
# S6: zz_audit — образ строки конфигурации ложится в её контур
# ---------------------------------------------------------------------------


def test_the_audit_trigger_writes_the_image_into_its_own_contour(
    migrated_db: str, app_role_url: str, pair: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Вставка и правка строки конфигурации оставляют образы с тенантом СТРОКИ.

    Читает прикладная роль под своим тенантом — то есть ровно так, как журнал
    увидит лента и откат. ``row_id`` — тенант: ключ одноколоночный. Сосед образов
    не видит; на байты логотипа образов нет вовсе.
    """
    mine, neighbour = pair
    logo = _logo(mine)
    with as_tenant(app_role_url, mine) as conn:
        _insert(conn, LOGO, logo)
        _insert(conn, CONFIG, {"tenant_id": mine, **ACCENT, **_logo_meta(logo)})
    with as_tenant(app_role_url, mine) as conn:
        conn.execute("update app.tenant_config set accent_light = '#0b7a5e'")
    with as_tenant(app_role_url, mine) as conn:
        images = conn.execute(
            "select op, tenant_id, row_id, after ->> 'accent_light'"
            "  from audit.change_log where table_name = 'app.tenant_config' order by id"
        ).fetchall()
        logo_images = conn.execute(
            "select count(*) from audit.change_log where table_name = 'app.tenant_logo'"
        ).fetchone()
    assert images == [("I", mine, mine, "#00a27c"), ("U", mine, mine, "#0b7a5e")], (
        f"образы конфигурации под сессией контура: {images}"
    )
    assert logo_images == (0,), f"на байты логотипа легли образы: {logo_images}"

    with as_tenant(app_role_url, neighbour) as conn:
        foreign = conn.execute(
            "select count(*) from audit.change_log"
            " where table_name = 'app.tenant_config' and row_id = %s",
            (mine,),
        ).fetchone()
    assert foreign == (0,), f"сосед видит образы конфигурации чужого контура: {foreign}"


# ---------------------------------------------------------------------------
# S7–S8: откат
# ---------------------------------------------------------------------------


def _a_contour_with_four_roles(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Контур в состоянии «до ``0045``»: четыре роли, у каждой маркер, трёх прав нет.

    Строится РУКАМИ владельцем: сид прочитал бы уже исправленный ``DEFAULT_ROLES`` и
    дал бы зелёный узел при ревизии, не довыдающей ничего.
    """
    tenant_id = _new_tenant(conn, "до 0045")
    for code in ("admin", "head", "manager", "agent"):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, f"Роль {code}"),
        )
        conn.execute(
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (tenant_id, role_id, "client:read"),
        )
    return tenant_id


def _catalogue(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, object]:
    """Шесть показаний: таблицы, политики, табличные гранты, гранты канала, триггеры, права."""
    tables = sorted(
        f"app.{row[0]}"
        for row in conn.execute(
            "select c.relname from pg_class as c join pg_namespace as n on n.oid = c.relnamespace"
            " where n.nspname = 'app' and c.relname in ('tenant_config', 'tenant_logo')"
            "   and c.relkind = 'r'"
        )
    )
    policies = sorted(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            "select p.polname, c.relname"
            "  from pg_policy as p join pg_class as c on c.oid = p.polrelid"
            " where c.relname in ('tenant_config', 'tenant_logo')"
        )
    )
    grants = sorted(
        f"{privilege} on {table}"
        for table in (CONFIG, LOGO)
        for privilege in _table_grants(conn, table) | _column_grants(conn, table)
    )
    holders = {
        capability: [
            str(row[0])
            for row in conn.execute(
                "select r.code from app.role_capability as rc"
                "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
                " where rc.tenant_id = %s and rc.capability = %s order by 1",
                (tenant_id, capability),
            )
        ]
        for capability in CAPABILITIES
    }
    return {
        "tables": tables,
        "policies": policies,
        "grants": grants,
        "channel": sorted(_column_grants(conn, CHANNEL)),
        "triggers": _user_triggers(conn, CONFIG),
        "holders": holders,
    }


def test_the_rollback_removes_both_tables_the_law_grants_the_trigger_and_the_rights(
    migrated_db: str,
) -> None:
    """``downgrade`` до ``0044`` снимает всё по шести каталогам; ``upgrade`` довыдаёт три права.

    Контур заводится при ``0044`` — то есть ДО ревизии, — поэтому права ему может
    выдать только ревизия (вторая половина; первая — ``_ADMIN``, её держит гейт
    полноты). Ровно у ``admin``. Колоночные гранты канала откат снимает ТОЛЬКО свои:
    ``last_seen_at`` и ``last_success_at`` обязаны пережить его (строчный ``revoke``
    сломал бы приём, не оставив следа — довод ``0041``).

    Все ``assert`` — ПОСЛЕ последнего ``upgrade``: узел, упавший посередине цепочки,
    оставил бы недомигрированную базу всем следующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    tenant_id: uuid.UUID | None = None
    try:
        command.downgrade(cfg, BEFORE_CONFIG)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            tenant_id = _a_contour_with_four_roles(conn)
            before = _catalogue(conn, tenant_id)
        command.upgrade(cfg, CONFIG_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            after = _catalogue(conn, tenant_id)
        command.downgrade(cfg, BEFORE_CONFIG)
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            rolled = _catalogue(conn, tenant_id)
    finally:
        command.upgrade(cfg, "head")
        if tenant_id is not None:
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                _drop_tenant(conn, tenant_id)

    assert schema_revision(migrated_db) == schema_head()
    assert before == {
        "tables": [],
        "policies": [],
        "grants": [],
        "channel": sorted(CHANNEL_OBSERVATIONS),
        "triggers": [],
        "holders": {capability: [] for capability in CAPABILITIES},
    }, f"контур собран не в состоянии «до 0045»: {before}"
    assert after["tables"] == [CONFIG, LOGO], f"после 0045: {after}"
    assert after["policies"] == [
        "tenant_isolation on tenant_config",
        "tenant_isolation on tenant_logo",
    ], f"после 0045 политики: {after['policies']}"
    assert after["channel"] == sorted(CHANNEL_OBSERVATIONS | CHANNEL_LAW), (
        f"после 0045 гранты канала: {after['channel']}"
    )
    assert after["triggers"] == ["zz_audit"], f"после 0045 триггеры: {after['triggers']}"
    assert after["holders"] == {capability: ["admin"] for capability in CAPABILITIES}, (
        f"ревизия 0045 довыдала права {after['holders']}: тема, класс и слой — настройка "
        "контура, и заведённый контур получает их только отсюда и только администратору"
    )
    assert rolled == before, (
        f"откат 0045 оставил след: {rolled}. Ревизия, чей downgrade оставляет таблицу, "
        f"политику, грант, триггер или право, объявляет откат существующим и им не является"
    )


def test_the_rollback_returns_the_schema_of_0044(migrated_db: str) -> None:
    """Откат ``0045`` возвращает схему к ``0044`` — слепком против эталона в ОТДЕЛЬНОЙ базе."""
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_CONFIG)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head != reference, "слепок head равен эталону 0044 — узел сравнивал бы одинаковое"
    assert rolled_back == reference, "downgrade 0045 оставил схему не в состоянии 0044"
    assert restored == at_head, "повторный upgrade не вернул состояние head"
