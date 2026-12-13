"""AUDIT-01 и AUDIT-02: аудит — побочный эффект слоя команд, а не отчёт о себе.

Две строки требования **AUDIT-01** — ``test_action_is_recorded`` и
``test_before_image`` — стоят здесь, рядом со своим механизмом, а не в
``test_revert.py``: они утверждают свойства ЖУРНАЛА, а не отката. Третья строка
AUDIT-01 («откат попадает в аудит и сам обратим») живёт в ``test_revert.py``,
потому что там есть откат.

Три строки требования AUDIT-02 из ``01-VALIDATION.md`` и один смоук:

* ``test_raw_sql_is_still_captured`` — прямой UPDATE мимо шины всё равно в
  ``change_log``, с ``action_id IS NULL``;
* ``test_app_role_cannot_forge_audit`` — прикладная роль не может ни вписать,
  ни переписать, ни стереть строку журнала;
* ``test_every_audited_table_has_trigger`` — узел живёт в
  ``tests/boundary/test_db_guards.py``; здесь проверяется, что словарь
  ``NOT_AUDITED`` приведён в соответствие ревизией ``0004``;
* ``test_bus_writes_action_log`` — смоук: успешная команда даёт связанную пару
  «действие → before-образы».

**Почему всё на живой БД.** До этого плана SQL из исследования ни разу не
исполнялся: он был написан при планировании и проверен глазами. Ровно те
свойства, ради которых слой 2 существует, живут в базе и нигде больше — триггер,
права, ``SECURITY DEFINER``, транзакционный GUC. Тест на моках подтвердил бы
только то, что мы правильно записали собственные ожидания.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import psycopg
import pytest
from httpx import AsyncClient
from psycopg import sql
from psycopg.rows import TupleRow

from tests.boundary import test_db_guards
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Таблицы, получившие триггер ревизией 0004. Список продублирован здесь
#: намеренно: он же перечислен в самой ревизии, и расхождение двух списков —
#: это ровно та дыра в покрытии, которую guard-тест обязан заметить.
AUDITED_BY_0004 = (
    "public.client",
    "public.contact",
    "public.note",
    "app.app_user",
    "app.role",
    "app.role_capability",
)

#: Записи, добавленные в ``NOT_AUDITED`` этой же ревизией — навсегда.
EXEMPTED_BY_0004 = ("app.action_log", "app.outbox", "audit.change_log")

#: Колонки провенанса ревизии ``0016``: имя → валидная для типа проба.
#: Значение обязано быть валидным для типа — отказ, пришедший от приведения
#: типа, доказывал бы только то, что ``'подмена'`` не uuid.
PROVENANCE_PROBES: dict[str, str] = {
    "run_id": "gen_random_uuid()",
    "policy_revision": "-1",
}

#: Колонки ``app.action_log``, которые шина имеет право дописать в уже
#: заведённую строку. Ровно три — утверждение ревизии ``0004``, а не свойство
#: сегодняшнего состава колонок: ``outcome`` и ``finished_at`` дописывает шаг 8
#: шины, ``undone_by`` — откат.
JOURNAL_EDITABLE = ("outcome", "finished_at", "undone_by")

#: Проба по ТИПУ колонки — чтобы узел ниже перечислял состав таблицы запросом, а
#: не списком, который надо помнить. Ключи — ``data_type`` из
#: ``information_schema``; колонка типа, которого здесь нет, краснеет отдельным
#: assert'ом, а не молча выпадает из проверки.
PROBE_BY_TYPE: dict[str, str] = {
    "uuid": "gen_random_uuid()",
    "text": "'подмена'",
    "jsonb": "'{\"подмена\": true}'::jsonb",
    "integer": "-1",
    "bigint": "-1",
    "timestamp with time zone": "'1999-01-01 00:00:00+00'::timestamptz",
}


@dataclass(frozen=True)
class Tenant:
    """Минимальный контур для проверок журнала: тенант, человек, клиент."""

    tenant_id: uuid.UUID
    user_id: uuid.UUID
    client_id: uuid.UUID


def _seed(conn: psycopg.Connection[TupleRow], label: str) -> Tenant:
    tenant_id, user_id, client_id = (uuid.uuid4() for _ in range(3))
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", f"Тенант {label}"),
    )
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", f"Человек {label}"),
    )
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, f"ООО «{label}»", label, user_id),
    )
    return Tenant(tenant_id, user_id, client_id)


def _drop(conn: psycopg.Connection[TupleRow], tenant: Tenant) -> None:
    test_bus.wipe_domain(conn, tenant.tenant_id)
    conn.execute("delete from app.app_user where tenant_id = %s", (tenant.tenant_id,))
    conn.execute("delete from app.tenant where id = %s", (tenant.tenant_id,))


@pytest.fixture
def two_tenants(migrated_db: str) -> Iterator[tuple[Tenant, Tenant]]:
    """Два независимых контура — чтобы граница журнала была видна, а не заявлена."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        first, second = _seed(conn, "Первый"), _seed(conn, "Второй")
    yield first, second
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for tenant in (first, second):
            conn.execute("delete from audit.change_log where tenant_id = %s", (tenant.tenant_id,))
            _drop(conn, tenant)


def _start_action(conn: psycopg.Connection[TupleRow], tenant: Tenant, command: str) -> int:
    """Завести действие так, как это делает шина: через ``app.begin_action``.

    Соединение НЕ autocommit намеренно: ``set_config(..., is_local => true)``
    действует до конца транзакции, а в autocommit транзакция заканчивается на
    том же запросе — GUC не дожил бы до вызова функции.
    """
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', 'human', true),"
        "       set_config('app.actor_id', %s, true)",
        (str(tenant.tenant_id), str(tenant.user_id)),
    )
    row = conn.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", "client", str(tenant.client_id), "reversible", None),
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# AUDIT-02, строка 1: прямой SQL мимо шины
# ---------------------------------------------------------------------------


async def test_raw_sql_is_still_captured(
    two_tenants: tuple[Tenant, Tenant], migrated_db: str
) -> None:
    """UPDATE, выполненный МИМО шины, всё равно оставляет before-образ.

    Это и есть смысл слоя 2, и это то, чего не сделает ни один ORM-слой:
    декоратор питоновского хендлера корректен ровно до первого куска кода,
    который забыл его вызвать, а скрипт починки данных, миграция и ``psql`` его
    не вызывают никогда.

    ``action_id IS NULL`` — не пропуск, а метка происхождения: по ней в ленте
    видно, что изменение пришло не через слой команд.
    """
    first, _ = two_tenants

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "update public.client set short_name = %s, legal_address = %s where id = %s",
            ("Изменено напрямую", "г. Ниоткуда, д. 1", first.client_id),
        )
        row = conn.execute(
            "select action_id, op, row_id, changed_cols, before, after, txid"
            "  from audit.change_log"
            " where tenant_id = %s and table_name = 'public.client' and op = 'U'",
            (first.tenant_id,),
        ).fetchone()

    assert row is not None, "правка мимо шины не оставила следа — слой 2 не работает"
    assert row[0] is None, f"у правки мимо шины появился action_id: {row[0]}"
    assert row[1] == "U"
    assert row[2] == first.client_id
    assert sorted(row[3]) == ["legal_address", "short_name"], row[3]
    assert row[4] == {"short_name": "Первый", "legal_address": None}, row[4]
    assert row[5] == {
        "short_name": "Изменено напрямую",
        "legal_address": "г. Ниоткуда, д. 1",
    }, row[5]
    assert row[6] is not None, "не записан идентификатор транзакции"


# ---------------------------------------------------------------------------
# AUDIT-02, строка 2: приложение не может подделать собственный след
# ---------------------------------------------------------------------------


async def test_app_role_cannot_forge_audit(
    two_tenants: tuple[Tenant, Tenant], migrated_db: str, app_role_url: str
) -> None:
    """Шесть попыток подделки, и каждая обязана быть отклонена ИМЕННО ТЕМ рубежом.

    Ожидаемый ``SQLSTATE`` проверяется поимённо, а не «упало — и хорошо». Разница
    существенная: ``INSERT`` в журнал, отклонённый нарушением ``NOT NULL``, дал
    бы зелёный тест при полностью выданных правах, и подделка стала бы вопросом
    правильно заполненной строки.

    Первые четыре упираются в ПРАВА (``42501``): у ``corecrm_app`` отозваны
    INSERT/UPDATE/DELETE на ``audit.change_log`` и не выдан DELETE на
    ``app.action_log``. Две последние — в BEFORE-ТРИГГЕР (``restrict_violation``):
    UPDATE на журнал прикладной роли выдан, без него шина не допишет исход, и
    поэтому неизменяемость колонок держится не грантом, а триггером.
    """
    first, _ = two_tenants

    with psycopg.connect(migrated_db) as seeding:
        action_id = _start_action(seeding, first, "client.update_fields")
        seeding.commit()

    #: (что пробуем, запрос, параметры). Все четыре обязаны упереться в права.
    denied_by_privileges: list[tuple[str, str, tuple[object, ...]]] = [
        (
            "вписать чужой before-образ",
            "insert into audit.change_log (tenant_id, table_name, pk, op, before, after)"
            " values (%s, 'public.client', '{}'::jsonb, 'U', '{}'::jsonb, '{}'::jsonb)",
            (str(first.tenant_id),),
        ),
        (
            "переписать существующий образ",
            'update audit.change_log set after = \'{"short_name": "подмена"}\'::jsonb'
            " where tenant_id = %s",
            (str(first.tenant_id),),
        ),
        (
            "стереть образ",
            "delete from audit.change_log where tenant_id = %s",
            (str(first.tenant_id),),
        ),
        (
            "стереть строку журнала действий",
            "delete from app.action_log where id = %s",
            (action_id,),
        ),
    ]

    with psycopg.connect(app_role_url) as app:
        app.execute(
            "select set_config('app.tenant_id', %s, true),"
            "       set_config('app.actor_id', %s, true)",
            (str(first.tenant_id), str(first.user_id)),
        )
        for what, statement, parameters in denied_by_privileges:
            app.execute("savepoint forgery")
            with pytest.raises(psycopg.errors.InsufficientPrivilege) as denied:
                app.execute(statement, parameters)
            assert denied.value.sqlstate == "42501", (
                f"попытка «{what}» отклонена не правами, а {denied.value.sqlstate}: "
                f"{denied.value!r}"
            )
            app.execute("rollback to savepoint forgery")

        # Отдельно — правка неизменяемых колонок журнала: UPDATE прикладной роли
        # ВЫДАН (без него шина не допишет исход), поэтому здесь работает уже не
        # грант, а триггер.
        for column, value in (("command", "подменённая"), ("actor_id", str(uuid.uuid4()))):
            app.execute("savepoint immutable")
            with pytest.raises(psycopg.errors.RestrictViolation):
                app.execute(
                    f"update app.action_log set {column} = %s where id = %s",
                    (value, action_id),
                )
            app.execute("rollback to savepoint immutable")

        # И разрешённая половина: без неё тест доказывал бы, что журнал вообще
        # не пишется, а шина обязана уметь дописать исход своего действия.
        app.execute(
            "update app.action_log set outcome = 'ok', finished_at = now() where id = %s",
            (action_id,),
        )
        app.commit()

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "select command, outcome from app.action_log where id = %s", (action_id,)
        ).fetchone()
    assert row is not None, "строка журнала исчезла"
    assert row[0] == "client.update_fields", "команда в журнале подменена"
    assert row[1] == "ok"


# ---------------------------------------------------------------------------
# AUDIT-06: провенанс хода неизменяем ровно так же, как всё остальное
# ---------------------------------------------------------------------------


async def test_the_provenance_columns_are_append_only(
    two_tenants: tuple[Tenant, Tenant], migrated_db: str, app_role_url: str
) -> None:
    """``run_id`` и ``policy_revision`` нельзя переписать после вставки.

    **Ловушка ревизии 0016, ради которой этот узел и существует.** Защищённый
    набор ``app.action_log_is_append_only()`` — это не «все колонки, кроме
    трёх», а ЯВНЫЙ перечень внутри двух ``row(...)``. Колонка, не попавшая в
    перечень, не сравнивается вовсе, и триггер её правку пропускает молча.
    Провенанс — основание отката уровня «ход целиком»: колонка, которую можно
    переписать, делает откат отменой не тех действий.

    Проба идёт валидным для типа значением: отказ по приведению типа доказал бы
    только то, что ``'подмена'`` — не uuid.
    """
    first, _ = two_tenants

    with psycopg.connect(migrated_db) as seeding:
        action_id = _start_action(seeding, first, "client.update_fields")
        seeding.commit()

    with psycopg.connect(app_role_url) as app:
        app.execute(
            "select set_config('app.tenant_id', %s, true),"
            "       set_config('app.actor_id', %s, true)",
            (str(first.tenant_id), str(first.user_id)),
        )
        for column, probe in PROVENANCE_PROBES.items():
            app.execute("savepoint provenance")
            with pytest.raises(psycopg.errors.RestrictViolation) as denied:
                app.execute(
                    sql.SQL("update app.action_log set {} = {} where id = %s").format(
                        sql.Identifier(column), sql.SQL(probe)
                    ),
                    (action_id,),
                )
            assert denied.value.sqlstate == "23001", (
                f"правка {column} отклонена не триггером, а {denied.value.sqlstate}: "
                f"{denied.value!r}"
            )
            app.execute("rollback to savepoint provenance")
        app.commit()

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "select run_id, policy_revision from app.action_log where id = %s", (action_id,)
        ).fetchone()
    assert row == (None, None), f"проба всё-таки записалась: {row}"


async def test_the_editable_set_of_the_journal_did_not_change(
    two_tenants: tuple[Tenant, Tenant], migrated_db: str, app_role_url: str
) -> None:
    """Дописать в строку журнала можно ровно три колонки — и никакие другие.

    Узел перечисляет не пару подозрительных колонок, а ВЕСЬ состав таблицы,
    вычитанный из ``information_schema``: колонка, добавленная следующей
    ревизией и забытая в ``row(...)`` триггера, обязана краснеть здесь сама, без
    правки теста. Это и есть «набор не расширен».

    Вторая половина — «набор не сужен»: три разрешённые колонки обязаны
    дописываться, иначе шина не закроет собственное действие, а откат не
    пометит отменённое. Узел, проверяющий только запреты, зелен и на журнале,
    в который вообще ничего нельзя дописать.

    ``id`` исключён из цикла и проверен отдельно НАМЕРЕННО: ``generated always
    as identity`` отклоняет правку раньше триггеров, на разборе запроса, и
    ловить её как ``restrict_violation`` значило бы назвать один рубеж другим.
    """
    first, _ = two_tenants

    with psycopg.connect(migrated_db) as seeding:
        action_id = _start_action(seeding, first, "client.update_fields")
        undoing_id = _start_action(seeding, first, "action.revert")
        seeding.commit()

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        columns = {
            str(row[0]): str(row[1])
            for row in conn.execute(
                "select column_name, data_type from information_schema.columns"
                " where table_schema = 'app' and table_name = 'action_log'"
                " order by ordinal_position"
            )
        }

    missing = sorted(set(JOURNAL_EDITABLE) - set(columns))
    assert missing == [], f"разрешённый набор ссылается на несуществующие колонки: {missing}"

    protected = [name for name in columns if name not in JOURNAL_EDITABLE and name != "id"]
    # Защита от вакуумности: пустой список дал бы зелёный цикл без единой пробы.
    assert len(protected) >= 12, f"состав журнала подозрительно мал: {protected}"

    untyped = sorted(name for name in protected if columns[name] not in PROBE_BY_TYPE)
    assert untyped == [], (
        "нет пробы для типа колонки — проверка молча пропустила бы её: "
        f"{[(name, columns[name]) for name in untyped]}"
    )

    with psycopg.connect(app_role_url) as app:
        app.execute(
            "select set_config('app.tenant_id', %s, true),"
            "       set_config('app.actor_id', %s, true)",
            (str(first.tenant_id), str(first.user_id)),
        )
        for name in protected:
            app.execute("savepoint protected")
            with pytest.raises(psycopg.errors.RestrictViolation) as denied:
                app.execute(
                    sql.SQL("update app.action_log set {} = {} where id = %s").format(
                        sql.Identifier(name), sql.SQL(PROBE_BY_TYPE[columns[name]])
                    ),
                    (action_id,),
                )
            assert denied.value.sqlstate == "23001", (
                f"правка {name} отклонена не триггером, а {denied.value.sqlstate}"
            )
            app.execute("rollback to savepoint protected")

        app.execute("savepoint identity")
        with pytest.raises(psycopg.errors.GeneratedAlways):
            app.execute("update app.action_log set id = -1 where id = %s", (action_id,))
        app.execute("rollback to savepoint identity")

        # Разрешённая половина — все три колонки сразу, одним запросом: так же,
        # как их дописывают шина и откат.
        app.execute(
            "update app.action_log set outcome = 'ok', finished_at = now(), undone_by = %s"
            " where id = %s",
            (undoing_id, action_id),
        )
        app.commit()

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "select outcome, finished_at, undone_by from app.action_log where id = %s",
            (action_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "ok", "исход не дописался — разрешённый набор сужен"
    assert row[1] is not None, "finished_at не дописался — разрешённый набор сужен"
    assert row[2] == undoing_id, "undone_by не дописался — разрешённый набор сужен"


async def test_the_journal_does_not_cross_the_tenant_border(
    two_tenants: tuple[Tenant, Tenant], migrated_db: str, app_role_url: str
) -> None:
    """Тенант-изоляция доходит и до журнала.

    У прикладной роли есть ``SELECT`` на ``audit.change_log`` — он нужен ленте.
    Без политики этот же ``SELECT`` показал бы before-образы соседнего контура:
    журнал знает о записях больше, чем любая доменная таблица, потому что
    хранит их прежние значения.
    """
    first, second = two_tenants

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for tenant in (first, second):
            conn.execute(
                "update public.client set short_name = %s where id = %s",
                (f"Правка {tenant.tenant_id.hex[:6]}", tenant.client_id),
            )

    with psycopg.connect(app_role_url) as app:
        app.execute("select set_config('app.tenant_id', %s, true)", (str(first.tenant_id),))
        seen = app.execute("select distinct tenant_id from audit.change_log").fetchall()
        journal = app.execute("select distinct tenant_id from app.action_log").fetchall()
        app.commit()

    assert {row[0] for row in seen} == {first.tenant_id}, (
        f"журнал изменений пересёк границу тенанта: {seen}"
    )
    assert all(row[0] == first.tenant_id for row in journal), journal


# ---------------------------------------------------------------------------
# AUDIT-02, строка 3: словарь исключений приведён в соответствие ревизией
# ---------------------------------------------------------------------------


def test_the_audit_coverage_dictionary_matches_this_revision(
    guard_conn: psycopg.Connection[TupleRow],
) -> None:
    """Шесть таблиц получили триггер и ушли из ``NOT_AUDITED``, три пришли навсегда.

    Сам гейт покрытия — ``test_db_guards.py::test_every_audited_table_has_trigger``
    (строка AUDIT-02 в карте требований), и он вместе со своей канарейкой
    ``test_audit_gate_actually_catches`` зелёный. Здесь проверяется вторая
    половина обязательства ревизии: словарь не сгнил. Белого списка
    ``AUDITED`` не существует — форма покрытия инвертирована планом 01-02.
    """
    audited = test_db_guards._audited_tables(guard_conn)
    missing = sorted(set(AUDITED_BY_0004) - audited)
    assert missing == [], f"ревизия 0004 не повесила триггер на: {missing}"

    stale = sorted(set(AUDITED_BY_0004) & set(test_db_guards.NOT_AUDITED))
    assert stale == [], f"таблицы получили триггер, но остались в NOT_AUDITED: {stale}"

    for name in EXEMPTED_BY_0004:
        assert name in test_db_guards.NOT_AUDITED, f"{name} не объявлена исключением"
        assert test_db_guards.NOT_AUDITED[name].strip(), f"{name} объявлена без причины"

    assert test_db_guards.audit_gaps(guard_conn) == {}, "покрытие аудитом неполно"


guard_conn = test_db_guards.guard_conn


# ---------------------------------------------------------------------------
# Смоук: связка «действие → before-образы» работает через настоящую шину
# ---------------------------------------------------------------------------


async def test_bus_writes_action_log(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Успешная команда даёт одну строку журнала и связанные с ней before-образы.

    Смоук стоит здесь, а не откладывается до плана ``01-14``, ровно затем, чтобы
    обратная связь про связку слоёв 1 и 2 пришла в этой волне: без неё
    ``action_id`` в ``change_log`` мог бы оказаться пустым, и обнаружилось бы это
    на первом же откате — то есть через шесть планов.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"legal_address": "г. Москва, ул. Тестовая, 1"}},
    )
    assert response.status_code == 200, response.text

    actions = owner.execute(
        "select id, command, actor_id, subject_kind, subject_id, outcome, reversibility"
        "  from app.action_log where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(actions) == 1, actions
    action_id, command, actor_id, subject_kind, subject_id, outcome, reversibility = actions[0]
    assert command == "client.update_fields"
    assert actor_id == domain.admin.user_id
    assert subject_kind == "client"
    assert subject_id == client_id
    assert outcome == "ok"
    assert reversibility == "reversible"

    changes = owner.execute(
        "select action_id, table_name, row_id, changed_cols from audit.change_log"
        " where tenant_id = %s and op = 'U'",
        (domain.tenant_id,),
    ).fetchall()
    assert len(changes) == 1, changes
    assert changes[0][0] == action_id, "before-образ не связан с действием"
    assert changes[0][1] == "public.client"
    assert changes[0][2] == client_id
    assert list(changes[0][3]) == ["legal_address"]


# ---------------------------------------------------------------------------
# AUDIT-01, строки 1 и 2: кто/что/когда/над чем/чем — и ровно изменённое
# ---------------------------------------------------------------------------


async def test_action_is_recorded(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка AUDIT-01: правка карточки даёт ОДНУ строку с полной атрибуцией.

    «Кто, что, когда, над какой записью, каким инструментом» — это не пять
    отдельных пожеланий, а пять колонок, которые обязаны быть непустыми
    **одновременно**. Проверка «строка появилась» была бы зелёной и на строке, у
    которой нет актора: журнал с пустым `actor_id` отвечает на вопрос «что
    произошло» и не отвечает на вопрос, ради которого он существует.

    Шестая колонка — ``reversibility``: без неё интерфейс не может решить,
    рисовать ли «Откатить», и класс обратимости пришлось бы выводить из имени
    команды, то есть заводить второй источник правды о ней.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"short_name": "Северный"}},
    )
    assert response.status_code == 200, response.text

    rows = owner.execute(
        "select actor_kind, actor_id, command, started_at, finished_at,"
        "       subject_kind, subject_id, outcome, reversibility"
        "  from app.action_log where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(rows) == 1, rows
    (
        actor_kind,
        actor_id,
        command,
        started_at,
        finished_at,
        subject_kind,
        subject_id,
        outcome,
        reversibility,
    ) = rows[0]

    assert actor_kind == "human", "кто: вид актора"
    assert actor_id == domain.admin.user_id, "кто: конкретный человек"
    assert command == "client.update_fields", "чем: имя команды, оно же имя инструмента"
    assert started_at is not None and finished_at is not None, "когда: обе границы"
    assert finished_at >= started_at, (started_at, finished_at)
    assert (subject_kind, subject_id) == ("client", client_id), "над какой записью"
    assert outcome == "ok", "что: исход"
    assert reversibility == "reversible", "класс обратимости — из декларации команды"


async def test_before_image(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка AUDIT-01: в образе лежат ровно изменённые поля, а не вся строка.

    Утверждение проверяется двумя способами, потому что одного мало.

    **Качественно:** ``changed_cols`` совпадает с набором присланных ключей, а
    ключи ``before``/``after`` — с ним же плюс бухгалтерская ``updated_at``.
    Последняя обязана быть в образах и обязана НЕ быть в ``changed_cols``: первое
    нужно, чтобы откат восстановил строку целиком, второе — чтобы обнаружение
    конфликта не срабатывало на каждой правке (план ``01-08``).

    **Количественно:** образ правки одного поля меньше 512 байт. Порог — не
    эстетика: при стратегии «пишем строку целиком» карточка клиента даёт около
    2 КБ на каждую правку, и на бессрочном журнале (D-15) разница между 300 байт
    и 2 КБ — это разница в размере базы у заказчика через три года.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    sent = {"short_name": "Северный", "kpp": "770701001"}
    response = await send(
        client, "client.update_fields", {"client_id": str(client_id), "fields": sent}
    )
    assert response.status_code == 200, response.text

    row = owner.execute(
        "select changed_cols, before, after, length(before::text)"
        "  from audit.change_log"
        " where tenant_id = %s and table_name = 'public.client' and op = 'U'",
        (domain.tenant_id,),
    ).fetchone()
    assert row is not None, "правка не оставила before-образа"
    changed_cols, before, after, _ = row

    assert sorted(changed_cols) == sorted(sent), changed_cols
    assert sorted(before) == sorted([*sent, "updated_at"]), before
    assert sorted(after) == sorted(before), after
    assert before["short_name"] == "Северный Стандарт"
    assert after["short_name"] == "Северный"
    assert before["kpp"] is None
    assert after["kpp"] == "770701001"

    single = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"legal_address": "г. Москва, ул. Тестовая, 1"}},
    )
    assert single.status_code == 200, single.text

    sizes = owner.execute(
        "select length(before::text) from audit.change_log"
        " where tenant_id = %s and table_name = 'public.client' and op = 'U'"
        " order by id desc limit 1",
        (domain.tenant_id,),
    ).fetchone()
    assert sizes is not None
    assert sizes[0] < 512, f"образ правки одного поля занял {sizes[0]} байт"
