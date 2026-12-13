"""Falsifiable-узлы ревизии ``0036``: сделка и ФОРМА её дома.

Предмет узлов — **форма схемы и её границы**, а не продажный процесс: ни одной
команды и ни одного экрана здесь нет. Маркера ``slow`` у узлов формы тоже нет —
они обязаны краснеть в момент правки миграции, а не через полчаса (то же
решение и тот же довод, что у ``test_pipeline_schema.py`` ревизии ``0035``).

Что именно ловится, по одному симптому на узел:

* **Единица суммы перестала быть объявленной.** Комментарий колонки
  ``app.deal.amount`` обязан нести слова «В РУБЛЯХ» и цену ошибки «100 раз»:
  комментарий «сумма в рублях» без цены читается как стилевая пометка и
  снимается первым же рефакторингом (``10-PATTERNS § 2.7е``). Что число
  переживает круг «записал — прочитал» — узел ``test_deal_references.py``.
* **``client_id`` получил ``update`` молча.** Множество обновляемых колонок
  сверяется РАВЕНСТВОМ, а не вхождением: «содержит» зелено и в тот день, когда
  следующая ревизия добавит ``client_id``, — то есть ровно в день, когда узел
  нужен. Право на эту колонку ВЫДАЛА ревизия ``0039`` планом ``10-17`` вместе
  с командой ``client.merge`` и с названным единственным писателем — и тем же
  коммитом расширила ``DEAL_UPDATABLE`` ниже ровно на одно имя. Узел остался
  узлом равенства: сработав один раз, он не перестаёт ловить следующую
  молчаливую выдачу.
* **``stage_entered_at`` стал ``null``-able.** Из ``not null`` следует, что
  ``days_on_stage`` в ответе НИКОГДА не ``null``, и ветка контракта «``null``
  ⇒ сегмента нет» сервером не производится; узел фронтенда на эту ветку обязан
  подаваться синтетическим значением. Узел держит и колонку, и комментарий,
  который это следствие называет.
* **У сделки завели ``metadata jsonb``.** Решение 10 владельца действует на
  всю фазу, а не на одну таблицу; довод — ``test_pipeline_schema.py``.
* **Политика потеряла ``WITH CHECK``.** Проверяется ПОДМЕНОЙ на
  ``with check (true)``, а не удалением (замер плана ``06-04``).
* **Композитная ссылка на стадию потеряла ``pipeline_id``.** Тогда сделка
  воронки A может стоять на стадии воронки B, и RLS такую строку ПОКАЖЕТ —
  предикат смотрит на ``tenant_id``. Здесь читается объявление ключа; что он
  держит — канарейки ``test_deal_references.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Final

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.app.deals.deal import CURRENCY_PATTERN, DEAL_TITLE_MAX
from corecrm.cli import _alembic_config, schema_head, schema_revision
from tests.conftest import APP_ROLE, set_role_password
from tests.task_stage_support import forget_task_stages

pytestmark = [pytest.mark.db]

DEAL: Final = "app.deal"

#: Таблицы, которые узлы этого файла заполняют, — в порядке чистки (обратном
#: порядку внешних ключей). Клиент и человек — ниже сделки: сделка ссылается на
#: обоих композитными ключами.
CLEANUP_TABLES: Final[tuple[str, ...]] = (
    "app.deal",
    "app.stage",
    "app.pipeline",
    "public.client",
    "app.app_user",
)

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER: Final = "zz_audit"

#: Ревизия, стоящая ПЕРЕД ``0036``. Узел отката откатывается ровно до неё.
BEFORE_DEAL: Final = "0035_pipeline_and_stages"

#: Колонки, которые прикладная роль имеет право править. Объявлены ЗДЕСЬ и в
#: ревизии; расхождение двух домов и есть то, что ловит узел равенства.
#:
#: ``client_id`` ВОШЁЛ В СПИСОК планом ``10-17`` (ревизия ``0039``) — тем же
#: коммитом, что грант, ровно как было объявлено здесь заранее. Довод прежней
#: редакции («перевесить сделку на другого клиента — не правка поля, а операция
#: объединения», ``10-PATTERNS § 2.7г``) не отменён, а ИСПОЛНЕН: право выдано
#: КОЛОНОЧНО и ровно под одну операцию, и писатель у него ровно один —
#: ``client.merge`` (``app/clients/merge.py``, ``EDGE_TABLES``). Комментарий у
#: гранта в ревизии ``0039`` называет его полным предложением.
#:
#: Узел равенства ниже сломался ровно в тот день, ради которого он написан, и
#: починил его тот же коммит, что грант. Правильная правка здесь — ОДНО имя;
#: правка, заменяющая равенство на вхождение, снимает прибор.
#:
#: ``pipeline_id`` не входит тоже: перенос сделки в другую воронку — не правка
#: поля, и такой команды у фазы нет.
DEAL_UPDATABLE: Final[frozenset[str]] = frozenset(
    {"title", "amount", "currency", "stage_id", "stage_entered_at", "updated_at", "client_id"}
)

#: Пять ``CHECK``-ограничений поимённо. Имена читают команды (конфликт по
#: ИМЕНИ констрейнта — приём ``custom_field_create.py:186-189``).
CHECKS: Final[frozenset[str]] = frozenset(
    {
        "deal_amount_has_currency_ck",
        "deal_currency_form_ck",
        "deal_title_not_blank_ck",
        "deal_title_length_ck",
        "deal_amount_not_negative_ck",
    }
)

#: Три композитные ссылки: имя → (цель, колонки-источник, колонки-цель) в том
#: виде, как их печатает ``pg_get_constraintdef``.
#:
#: Цель клиента — ``client`` БЕЗ схемы, и это замер, а не описка: ``public``
#: стоит в ``search_path``, и каталог печатает ``REFERENCES client(tenant_id,
#: id)``; ``app.pipeline`` и ``app.stage`` он печатает со схемой. Та же причина
#: читать КАТАЛОГ, а не текст ревизии, что у ``"position"`` в
#: ``test_pipeline_schema.py``: две записи одного и того же различаются, и та,
#: что в базе, — единственная действующая.
FOREIGN_KEYS: Final[dict[str, tuple[str, str, str]]] = {
    "deal_client_same_tenant_fk": ("client", "(tenant_id, client_id)", "(tenant_id, id)"),
    "deal_pipeline_same_tenant_fk": ("app.pipeline", "(tenant_id, pipeline_id)", "(tenant_id, id)"),
    "deal_stage_same_pipeline_fk": (
        "app.stage",
        "(tenant_id, stage_id, pipeline_id)",
        "(tenant_id, id, pipeline_id)",
    ),
}

#: Индексы: имя → кусок определения, обязанный присутствовать ДОСЛОВНО.
TENANT_LEADING_INDEXES: Final[dict[str, str]] = {
    "deal_tenant_id_uq": "(tenant_id, id)",
    "deal_board_idx": "(tenant_id, pipeline_id, stage_id, stage_entered_at DESC, id DESC)",
}

#: Таблица, у которой ``jsonb`` ЕСТЬ законно, — свидетель для читателя.
JSONB_WITNESS: Final[tuple[str, str]] = ("app", "custom_field_def")


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_pipeline_schema.app_conn``."""
    password = f"deal{uuid.uuid4().hex[:16]}"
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
            (tenant_id, f"d-{tenant_id.hex[:12]}", "Узел сделки"),
        )
    yield pair
    for table in CLEANUP_TABLES:
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def client_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    """Карточка клиента тенанта — вместе с ответственным, которого требует ключ."""
    user_id, client_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Менеджер"),
    )
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, "ООО «Ветропарк»", "Ветропарк", user_id),
    )
    return client_id


def pipeline_with_stage(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, name: str = "Продажи"
) -> tuple[uuid.UUID, uuid.UUID]:
    """Воронка с одной стадией. Возвращает ``(pipeline_id, stage_id)``."""
    pipeline_id, stage_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into app.pipeline (id, tenant_id, name) values (%s, %s, %s)",
        (pipeline_id, tenant_id, name),
    )
    conn.execute(
        "insert into app.stage (id, tenant_id, pipeline_id, name, position)"
        " values (%s, %s, %s, %s, 1)",
        (stage_id, tenant_id, pipeline_id, "Переговоры"),
    )
    return (pipeline_id, stage_id)


def deal_insert(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    *,
    title: str = "Поставка щитов",
    amount: Decimal | None = None,
    currency: str | None = None,
) -> uuid.UUID:
    deal_id = uuid.uuid4()
    conn.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency,"
        "  stage_entered_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, now())",
        (deal_id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency),
    )
    return deal_id


def _rls_flags(conn: psycopg.Connection[TupleRow], qualified: str) -> tuple[bool, bool]:
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select c.relrowsecurity, c.relforcerowsecurity"
        "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = %s and c.relname = %s",
        (schema, table),
    ).fetchone()
    assert row is not None, f"ревизия 0036 не создала {qualified}"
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
    """Колонки с ``UPDATE`` — из ``column_privileges``, довод в ``test_pipeline_schema``."""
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
# Единица суммы: объявлена там, где её видно
# ---------------------------------------------------------------------------


def test_the_unit_of_the_amount_is_declared_by_the_column_comment(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Комментарий ``app.deal.amount`` несёт единицу И цену ошибки.

    Единица без цены — стилевая пометка, и она снимается первым же
    рефакторингом; цена — «ошибка в 100 раз даёт исправную подпись» — и есть
    то, ради чего комментарий читают (``10-UI-SPEC § Задача Б``).
    """
    comment = _column_comment(owner, DEAL, "amount")
    assert comment, "у app.deal.amount нет комментария: единица суммы не объявлена"
    assert "В РУБЛЯХ" in comment, f"комментарий не называет единицу: {comment}"
    assert "numeric(14,2)" in comment, f"комментарий не называет тип хранения: {comment}"
    assert "100 раз" in comment, f"комментарий не называет цену ошибки: {comment}"


def test_the_amount_column_is_numeric_fourteen_two(owner: psycopg.Connection[TupleRow]) -> None:
    """Тип по каталогу, а не по тексту ревизии: ``numeric(14,2)`` буквально."""
    row = owner.execute(
        "select data_type, numeric_precision, numeric_scale from information_schema.columns"
        " where table_schema = 'app' and table_name = 'deal' and column_name = 'amount'"
    ).fetchone()
    assert row is not None, "у app.deal нет колонки amount"
    assert (str(row[0]), int(row[1]), int(row[2])) == ("numeric", 14, 2), row


def test_the_stage_entered_at_is_not_null_and_the_consequence_is_written(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``stage_entered_at not null`` ⇒ ``days_on_stage`` никогда не ``null``.

    Обе половины: колонка не принимает ``null`` (каталог) и комментарий
    называет следствие для контракта — ветка «``null`` ⇒ сегмента нет» сервером
    не производится, и узел фронтенда на неё обязан подаваться синтетическим
    значением. Следствие, обнаруженное фронтендом, а не записанное здесь,
    выглядело бы как узел, зелёный по построению.
    """
    assert _is_nullable(owner, DEAL, "stage_entered_at") is False, (
        "stage_entered_at принимает null: days_on_stage стал бы null у живой сделки"
    )
    comment = _column_comment(owner, DEAL, "stage_entered_at")
    assert "days_on_stage" in comment, f"комментарий не называет следствие: {comment}"
    assert "not null" in comment.lower(), f"комментарий не называет объявление: {comment}"


# ---------------------------------------------------------------------------
# Форма: RLS, FORCE, политика обеими половинами, аудит
# ---------------------------------------------------------------------------


def test_the_deal_carries_rls_and_force(owner: psycopg.Connection[TupleRow]) -> None:
    enabled, forced = _rls_flags(owner, DEAL)
    assert enabled is True, "RLS на app.deal не включена"
    assert forced is True, "на app.deal нет FORCE — владелец обходит политику"


def test_the_deal_carries_a_policy_with_using_and_with_check(
    owner: psycopg.Connection[TupleRow],
) -> None:
    using, with_check = _policy(owner, DEAL)
    assert using is not None, "политика app.deal без USING"
    assert with_check is not None, "политика app.deal без WITH CHECK: USING не покрывает INSERT"
    assert "app.tenant_id" in str(using), f"предикат не про tenant-GUC: {using}"


def test_the_deal_carries_the_audit_trigger(owner: psycopg.Connection[TupleRow]) -> None:
    """Без ``zz_audit`` откат ``deal.create`` не нашёл бы образа для DELETE."""
    assert AUDIT_TRIGGER in _triggers(owner, DEAL), (
        "на app.deal нет триггера аудита: обратимость deal.create стала бы обещанием"
    )


def test_the_with_check_half_is_proven_by_substitution(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """``WITH CHECK`` доказывается ПОДМЕНОЙ на ``with check (true)``.

    Замер плана ``06-04``: при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` Postgres
    переиспользует ``USING`` как проверку вставки, и узел, удаляющий половину,
    не краснеет ничем. Три половины обязательны: отказ при исправной политике,
    ПРОХОД при подменённой, возврат отказа после восстановления. ``finally``
    несущий: узел, упавший при подменённой политике, оставил бы границу
    тенанта открытой всем последующим узлам сессии.
    """
    tenant_a, tenant_b = two_tenants
    client_b = client_of(owner, tenant_b)
    pipeline_b, stage_b = pipeline_with_stage(owner, tenant_b)

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        deal_insert(app_conn, tenant_b, client_b, pipeline_b, stage_b)
    app_conn.rollback()

    substituted = False
    try:
        owner.execute("drop policy tenant_isolation on app.deal")
        owner.execute(
            f"create policy tenant_isolation on app.deal as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (true)"
        )
        substituted = True

        _set_tenant(app_conn, tenant_a)
        planted = deal_insert(app_conn, tenant_b, client_b, pipeline_b, stage_b)
        app_conn.commit()
        assert planted is not None, "подмена не дала записать в чужой тенант — проба слепа"
    finally:
        app_conn.rollback()
        if substituted:
            owner.execute("drop policy tenant_isolation on app.deal")
        owner.execute(
            f"create policy tenant_isolation on app.deal as permissive for all to {APP_ROLE}"
            " using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            " with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        owner.execute("delete from app.deal where tenant_id = %s", (tenant_b,))

    _set_tenant(app_conn, tenant_a)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        deal_insert(app_conn, tenant_b, client_b, pipeline_b, stage_b)
    app_conn.rollback()


# ---------------------------------------------------------------------------
# Права: что выдано и чего НЕ выдано
# ---------------------------------------------------------------------------


def test_the_app_role_has_select_insert_and_delete(owner: psycopg.Connection[TupleRow]) -> None:
    """``delete`` ВЫДАН — под названную операцию, и это отличие от стадии.

    ``deal.create`` объявляется ``REVERSIBLE``, и обратный дифф к ``op = 'I'``
    есть DELETE строки целиком (форма ``0022``: ``task.create``). У стадии
    ``delete`` не выдан, потому что её убирание — архивация; у сделки такого
    состояния нет, и без права откат создания был бы обещанием.
    """
    grants = _table_grants(owner, DEAL)
    assert {"SELECT", "INSERT", "DELETE"} <= grants, (
        f"на app.deal не выданы select/insert/delete: {sorted(grants)}"
    )


def test_the_updatable_columns_of_the_deal_are_exactly_the_declared_ones(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``update`` сужен колонками, и множество сверяется РАВЕНСТВОМ.

    «Содержит» было бы зелено и на строчном гранте, и в тот день, когда
    следующая ревизия добавит ``client_id`` молча, — то есть ровно в день,
    когда узел нужен. **День настал и узел покраснел:** право на ``client_id``
    выдала ``0039`` (план ``10-17``, ``client.merge``), и тот же коммит расширил
    ``DEAL_UPDATABLE`` ровно на одно имя. Вывод красного — в ``10-17-SUMMARY.md``.
    """
    got = _updatable_columns(owner, DEAL)
    assert got == set(DEAL_UPDATABLE), (
        f"право update на app.deal разошлось с объявленным: {sorted(got)} против "
        f"{sorted(DEAL_UPDATABLE)}"
    )
    assert "client_id" in got, (
        "право update (client_id) на app.deal исчезло: без него обход EDGE_TABLES "
        "команды client.merge упадёт на сделке, оставив объединение наполовину "
        "сделанным (ревизия 0039)"
    )
    assert "pipeline_id" not in got, "перенос сделки в другую воронку правкой поля не является"
    assert "tenant_id" not in got, "перенос строки в чужой тенант — тем более"
    assert "UPDATE" not in _table_grants(owner, DEAL), (
        "update выдан строкой: строчный грант раздаёт право на все колонки, включая client_id"
    )


# ---------------------------------------------------------------------------
# Решение 10 владельца: мешка нет — и на всей фазе
# ---------------------------------------------------------------------------


def test_the_deal_carries_no_jsonb_column(owner: psycopg.Connection[TupleRow]) -> None:
    """У ``app.deal`` НОЛЬ колонок ``jsonb``; ``origin_event_id`` — колонка, не мешок."""
    assert _jsonb_columns(owner, "app", "deal") == set(), (
        "у сделки появилась колонка jsonb: гейт test_design_no_score.py содержимого "
        'мешка не читает, и {"probability": 0.7} внутри прошёл бы зелёным'
    )


def test_the_jsonb_reader_is_not_blind(owner: psycopg.Connection[TupleRow]) -> None:
    """Канарейка читателя: у свидетеля ``jsonb`` ЕСТЬ, у сделки колонки ЕСТЬ.

    Без второй половины «ноль колонок jsonb» зелено на таблице, которой нет, —
    и ровно такое красное было предъявлено этому же узлу ДО ревизии.
    """
    schema, table = JSONB_WITNESS
    assert _jsonb_columns(owner, schema, table), "читатель не нашёл jsonb там, где он есть"
    columns = owner.execute(
        "select count(*) from information_schema.columns"
        " where table_schema = 'app' and table_name = 'deal'"
    ).fetchone()
    assert columns is not None and int(columns[0]) > 0, "у app.deal ноль колонок: читатель слеп"


# ---------------------------------------------------------------------------
# Ограничения и ссылки: объявление по каталогу
# ---------------------------------------------------------------------------


def test_the_five_checks_are_present_by_name(owner: psycopg.Connection[TupleRow]) -> None:
    checks = {name for name, (kind, _) in _constraints(owner, DEAL).items() if kind == "c"}
    assert CHECKS <= checks, f"нет CHECK'ов: {sorted(CHECKS - checks)}"


def test_the_checks_carry_the_same_rules_as_the_pure_module(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Два дома одного правила — ``deal.py`` и ``0036`` — сверяются по каталогу.

    Число предела и образец валюты обязаны совпадать буквально: приложение
    отказывает раньше и понятнее, база — вообще всегда, и расхождение делает
    одну из двух половин ложью.
    """
    constraints = _constraints(owner, DEAL)
    _, length = constraints["deal_title_length_ck"]
    assert str(DEAL_TITLE_MAX) in length, f"предел имени в базе не {DEAL_TITLE_MAX}: {length}"
    _, currency = constraints["deal_currency_form_ck"]
    assert CURRENCY_PATTERN in currency, f"образец валюты в базе иной: {currency}"
    _, has_currency = constraints["deal_amount_has_currency_ck"]
    assert "currency IS NOT NULL" in has_currency, has_currency
    _, not_negative = constraints["deal_amount_not_negative_ck"]
    assert "amount >= (0)" in not_negative or "amount >= 0" in not_negative, not_negative


@pytest.mark.parametrize("name", sorted(FOREIGN_KEYS))
def test_the_reference_is_composite_and_leads_with_the_tenant(
    owner: psycopg.Connection[TupleRow], name: str
) -> None:
    """Три ссылки — композитные, ``tenant_id`` первой колонкой.

    Ссылка по одному ``client_id`` допустила бы строку с чужим клиентом, и RLS
    её ПОКАЗАЛА БЫ; ссылка ``(tenant_id, stage_id)`` без ``pipeline_id``
    допустила бы стадию чужой воронки того же тенанта. Читается объявление;
    что оно держит — ``test_deal_references.py``.
    """
    constraints = _constraints(owner, DEAL)
    assert name in constraints, f"ревизия 0036 не объявила {name}"
    kind, definition = constraints[name]
    assert kind == "f", f"{name} не внешний ключ: {kind!r}"
    target, source_columns, target_columns = FOREIGN_KEYS[name]
    assert f"FOREIGN KEY {source_columns} REFERENCES {target}{target_columns}" in definition, (
        f"{name} объявлен не теми колонками: {definition}"
    )


@pytest.mark.parametrize("name", sorted(TENANT_LEADING_INDEXES))
def test_the_index_leads_with_the_tenant(owner: psycopg.Connection[TupleRow], name: str) -> None:
    """Уникальность per-tenant и индекс доски — ``tenant_id`` первым.

    Индекс доски повторяет объявленный порядок колонки (свежие сверху): индекс
    делает порядок дешёвым, ``ORDER BY`` запроса — гарантированным.
    """
    row = owner.execute(
        "select indexdef from pg_indexes where schemaname = 'app' and indexname = %s",
        (name,),
    ).fetchone()
    assert row is not None, f"ревизия 0036 не создала индекс {name}"
    definition = str(row[0])
    assert TENANT_LEADING_INDEXES[name] in definition, (
        f"индекс {name} потерял «{TENANT_LEADING_INDEXES[name]}»: {definition}"
    )


def test_the_per_tenant_uniqueness_is_unique(owner: psycopg.Connection[TupleRow]) -> None:
    row = owner.execute(
        "select indexdef from pg_indexes"
        " where schemaname = 'app' and indexname = 'deal_tenant_id_uq'"
    ).fetchone()
    assert row is not None
    assert "UNIQUE" in str(row[0]).upper(), f"deal_tenant_id_uq не уникален: {row[0]}"


def test_a_deal_of_another_tenant_is_invisible_to_the_app_role(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Половина ``USING``: под GUC тенанта A сделок тенанта B нет.

    Пробу кладёт владелец (RLS его не держит), поэтому отдельно утверждается,
    что она В БАЗЕ ЕСТЬ: без этого узел был бы зелёным на пустой таблице.
    """
    tenant_a, tenant_b = two_tenants
    client_b = client_of(owner, tenant_b)
    pipeline_b, stage_b = pipeline_with_stage(owner, tenant_b)
    deal_insert(owner, tenant_b, client_b, pipeline_b, stage_b)

    planted = owner.execute(
        "select count(*) from app.deal where tenant_id = %s", (tenant_b,)
    ).fetchone()
    assert planted is not None and int(planted[0]) == 1, "проба не легла — узел был бы вакуумным"

    _set_tenant(app_conn, tenant_a)
    try:
        visible = app_conn.execute("select count(*) from app.deal").fetchone()
        assert visible is not None
        assert int(visible[0]) == 0, "сделки тенанта B видны под GUC тенанта A"
    finally:
        app_conn.rollback()


# ---------------------------------------------------------------------------
# Откат: ревизия, оставляющая объект, откатом не является
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_the_revision_rolls_back_to_the_state_of_0035(migrated_db: str) -> None:
    """Контур, откатанный до ``0035``, — контур, где сделки не существует.

    Проверяется ЗАПРОСОМ к каталогу, а не отсутствием исключения на
    ``downgrade``. Все утверждения стоят ПОСЛЕ последнего ``upgrade``.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_DEAL)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled_tables = {
                str(row[0])
                for row in connection.execute(
                    "select c.relname from pg_class c"
                    "  join pg_namespace n on n.oid = c.relnamespace"
                    " where c.relkind = 'r' and n.nspname = 'app' and c.relname = 'deal'"
                )
            }
            rolled_grants = {
                str(row[0])
                for row in connection.execute(
                    "select privilege_type from information_schema.role_table_grants"
                    " where grantee = %s and table_schema = 'app' and table_name = 'deal'",
                    (APP_ROLE,),
                )
            }
            rolled_constraints = connection.execute(
                "select count(*) from pg_constraint where conname = any(%s)",
                (sorted(CHECKS | set(FOREIGN_KEYS)),),
            ).fetchone()
            stage_uq_survives = connection.execute(
                "select count(*) from pg_indexes where indexname = 'stage_tenant_id_pipeline_uq'"
            ).fetchone()
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_tables == set(), f"откат 0036 оставил таблицу: {sorted(rolled_tables)}"
    assert rolled_grants == set(), f"откат 0036 оставил права: {sorted(rolled_grants)}"
    assert rolled_constraints is not None and int(rolled_constraints[0]) == 0, (
        "откат 0036 оставил констрейнты сделки"
    )
    assert stage_uq_survives is not None and int(stage_uq_survives[0]) == 1, (
        "откат 0036 унёс stage_tenant_id_pipeline_uq ревизии 0035 — чужой объект"
    )

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = connection.execute(
            "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where c.relkind = 'r' and n.nspname = 'app' and c.relname = 'deal'"
        ).fetchone()
        rows = connection.execute("select count(*) from app.deal").fetchone()
    assert restored is not None and int(restored[0]) == 1, "повторный upgrade не вернул app.deal"
    assert rows is not None and int(rows[0]) == 0, (
        "ревизия вставила строки в app.deal: это второй путь записи мимо шины и action_log"
    )


# ---------------------------------------------------------------------------
# Права двух команд: ВТОРАЯ половина — та, что доезжает до заведённых контуров
# ---------------------------------------------------------------------------

#: Два права плана ``10-06`` и одно плана ``10-10``. Локальная константа, а не
#: импорт из ревизии: узел проверяет, что ревизия выдаёт ИМЕННО ЭТИ права, и
#: импорт сделал бы его зелёным на любом составе.
DEAL_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {"deal:create", "deal:update", "deal:move_stage"}
)

#: Единственное право АГЕНТА на сделку — перенос (план ``10-10``, DEAL-05).
#: Тоже локально и по той же причине.
AGENT_DEAL_CAPABILITIES: Final[frozenset[str]] = frozenset({"deal:move_stage"})

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0036``: ревизия ``0037``
#: (план ``10-15``) выдаёт ``client:import`` ``admin`` и ``head`` — и ТОЛЬКО им.
#: Свой узел — ``test_import_batch_schema.py``; этот лишь учитывает, чтобы
#: по-прежнему пинать МНОЖЕСТВО, а не «стало больше».
IMPORT_CAPABILITIES_OF_0037: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"client:import"}),
    "head": frozenset({"client:import"}),
    "manager": frozenset(),
}

#: Ещё одно право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0036``: ревизия
#: ``0039`` (план ``10-17``) выдаёт ``client:merge`` ``admin`` и ``head`` — и
#: ТОЛЬКО им, по прецеденту ``client:import``: объединение меняет ГРАФ контура,
#: а не одну карточку. Свой узел — ``test_client_merge.py``; этот лишь
#: учитывает, чтобы по-прежнему пинать МНОЖЕСТВО, а не «стало больше».
#:
#: Строка приехала ТЕМ ЖЕ коммитом, что ревизия: список, стоящий на равенстве,
#: ломается каждым новым правом, и чинит его тот, кто право выдал.
MERGE_CAPABILITIES_OF_0039: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"client:merge"}),
    "head": frozenset({"client:merge"}),
    "manager": frozenset(),
}

#: Третье право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0036``: ревизия
#: ``0040`` (план ``10-18``) выдаёт ``client:dismiss_duplicate`` ВСЕМ ТРЁМ ролям
#: людей — и в этом отличие от двух списков выше. Довод: «отметить пару неверной
#: вправе тот, кто её видит» (состояние 5 Экрана 38); объединение меняет граф
#: контура, отклонение снимает пару с очереди и откатывается одной строкой.
#: Свой узел — ``test_duplicates.py``; этот лишь учитывает, чтобы по-прежнему
#: пинать МНОЖЕСТВО, а не «стало больше».
#:
#: Строка приехала ТЕМ ЖЕ коммитом, что ревизия: список, стоящий на равенстве,
#: ломается каждым новым правом, и чинит его тот, кто право выдал.
DISMISS_CAPABILITIES_OF_0040: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"client:dismiss_duplicate"}),
    "head": frozenset({"client:dismiss_duplicate"}),
    "manager": frozenset({"client:dismiss_duplicate"}),
}

#: Три права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0036``: ревизия
#: ``0043`` (план ``11-06``) выдаёт ``tenant:create``, ``user:create`` и
#: ``pipeline:create`` ТОЛЬКО ``admin`` — это три шага онбординга контура, и
#: каждое админское по своему доводу (``app/defaults.py``). Свой узел —
#: ``test_tenant_create_command.py``; этот лишь учитывает, чтобы по-прежнему
#: пинать МНОЖЕСТВО, а не «стало больше».
#:
#: Строка приехала ТЕМ ЖЕ коммитом, что ревизия: список, стоящий на равенстве,
#: ломается каждым новым правом, и чинит его тот, кто право выдал.
CONTOUR_CAPABILITIES_OF_0043: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"tenant:create", "user:create", "pipeline:create"}),
    "head": frozenset(),
    "manager": frozenset(),
}

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0043``: ревизия ``0044``
#: (план ``11-09``) выдаёт ``contour:read`` ТОЛЬКО ``admin`` — состояние контура
#: есть сведение администратора (довод — ``app/defaults.py``). Свой узел —
#: ``test_contour_journal.py``; этот лишь учитывает. Строка приехала ТЕМ ЖЕ
#: коммитом, что ревизия.
CONTOUR_READ_OF_0044: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"contour:read"}),
    "head": frozenset(),
    "manager": frozenset(),
}

#: Три права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0044``: ревизия ``0045``
#: (план ``12-07``, ``CONFIG_CAPABILITIES``) выдаёт ``tenant:theme``,
#: ``tenant:legal_class`` и ``tenant:layer`` ТОЛЬКО ``admin`` — конфигурация
#: контура есть решение администратора (довод — ``app/defaults.py``). Свои узлы —
#: ``test_tenant_config_schema.py``, ``test_tenant_theme.py``, ``test_legal_class.py``;
#: этот лишь учитывает. Строки не было в коммите ревизии: узел медленный, быстрая
#: полоса его не видит, и красным он найден полной полосой плана ``12-19``.
CONFIG_CAPABILITIES_OF_0045: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"tenant:theme", "tenant:legal_class", "tenant:layer"}),
    "head": frozenset(),
    "manager": frozenset(),
}

#: Право, которое ``upgrade(head)`` довыдаёт ПОВЕРХ ``0045`` ТОЛЬКО ``admin``: ревизия ``0048``
#: (план ``12.1-12``) — ``tenant:telephony``, настройка телефонии контура. Свои узлы —
#: ``test_tenant_set_telephony.py``; этот лишь учитывает. Строка приехала ТЕМ ЖЕ коммитом,
#: что ревизия: узел медленный, и полоса плана ``12-19`` уже однажды нашла его красным.
TELEPHONY_CAPABILITY_OF_0048: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset({"tenant:telephony"}),
    "head": frozenset(),
    "manager": frozenset(),
}

#: Права, которые ``upgrade(head)`` довыдаёт ПОВЕРХ ``0048``: ревизия ``0055`` (план ``12.2-01``)
#: — ``task:move`` трём ролям людей и агенту, ``task_stage:*`` ТОЛЬКО ``admin``, доска задач.
#: Свои узлы — ``test_upgrade_procedure.py`` и план ``12.2-02``; этот лишь учитывает. Строка
#: приехала планом ревизии, найдена его же проверкой до закрытия.
TASK_BOARD_CAPABILITIES_OF_0055: Final[dict[str, frozenset[str]]] = {
    "admin": frozenset(
        {
            "task:move",
            "task_stage:create",
            "task_stage:rename",
            "task_stage:reorder",
            "task_stage:archive",
        }
    ),
    "head": frozenset({"task:move"}),
    "manager": frozenset({"task:move"}),
}
AGENT_TASK_MOVE_OF_0055: Final[frozenset[str]] = frozenset({"task:move"})

#: Роли, которым права ВЫДАЮТСЯ, и роль, которой — НЕТ.
HUMAN_ROLE_CODES: Final[tuple[str, ...]] = ("admin", "head", "manager")
ALL_ROLE_CODES: Final[tuple[str, ...]] = (*HUMAN_ROLE_CODES, "agent")


def _capabilities_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, code: str
) -> set[str]:
    """Права роли ``code`` у тенанта — прочитанные из ``app.role_capability``."""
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


def _a_contour_before_the_deal(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ``0035``: четыре роли и ни одного ``deal:*``.

    Роли и права вставляются РУКАМИ, а не сидом: сид читает ``DEFAULT_ROLES``,
    то есть уже исправленный код, — и узел проверял бы код вместо миграции
    (форма ``test_pipeline_schema._a_contour_before_the_pipeline``).
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур до сделки"),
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
def test_the_revision_backfills_the_deal_rights_of_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0036`` довыдаёт ``deal:*`` трём ролям людей — и снимает откатом.

    **Права — ДАННЫЕ и КОД одновременно (Pitfall 8), и половины проверяются
    порознь.** Узел на декларации живёт в
    ``tests/boundary/test_capability_completeness.py`` и ЭТОТ его не дублирует:
    там читается код, здесь — ``app.role_capability`` поднятой базы. Проба
    срывом — снять цикл ``_grant`` из ``upgrade``: обязан покраснеть этот узел,
    и ТОЛЬКО он (декларация цела).

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade``.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_DEAL)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_before_the_deal(connection)
            before = {c: _capabilities_of(connection, tenant_id, c) for c in ALL_ROLE_CODES}
        command.upgrade(cfg, "head")
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {c: _capabilities_of(connection, tenant_id, c) for c in ALL_ROLE_CODES}
        command.downgrade(cfg, BEFORE_DEAL)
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
    for code in HUMAN_ROLE_CODES:
        assert not (DEAL_CAPABILITIES & before[code]), (
            f"контур собран не в состоянии «до 0036»: {code} {sorted(before[code])}"
        )
        assert (
            after[code]
            == before[code]
            | DEAL_CAPABILITIES
            | IMPORT_CAPABILITIES_OF_0037[code]
            | MERGE_CAPABILITIES_OF_0039[code]
            | DISMISS_CAPABILITIES_OF_0040[code]
            | CONTOUR_CAPABILITIES_OF_0043[code]
            | CONTOUR_READ_OF_0044[code]
            | CONFIG_CAPABILITIES_OF_0045[code]
            | TELEPHONY_CAPABILITY_OF_0048[code]
            | TASK_BOARD_CAPABILITIES_OF_0055[code]
        ), (
            f"ревизия 0036 (плюс 0037, 0039, 0040, 0043, 0044, 0045, 0048 и 0055 до head) "
            f"не довыдала {code} "
            f"права сделки: {sorted(after[code])}"
        )
        assert rolled[code] == before[code], (
            f"откат 0036 не снял права сделки у {code}: {sorted(rolled[code] - before[code])}. "
            f"Ревизия, чей downgrade оставляет право, объявляет откат существующим и им не является"
        )
    assert after["agent"] == before["agent"] | AGENT_DEAL_CAPABILITIES | AGENT_TASK_MOVE_OF_0055, (
        f"ревизия 0036 выдала агенту не то: {sorted(after['agent'] - before['agent'])} "
        f"против {sorted(AGENT_DEAL_CAPABILITIES)}. Агенту положен РОВНО перенос "
        f"(deal.move_stage, DEAL-05): у создания и правки сделки нет агентской "
        f"поверхности (P10-12), и право на них выглядело бы разрешением на то, чего "
        f"команда ему не предлагает; а без права на перенос строка политики "
        f"deal.move_stage: deny была бы недоказуема срывом"
    )
    assert rolled["agent"] == before["agent"], (
        f"откат 0036 не снял право агента: {sorted(rolled['agent'] - before['agent'])}"
    )
