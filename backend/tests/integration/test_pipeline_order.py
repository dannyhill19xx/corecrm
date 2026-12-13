"""Канарейка ловушки 8: обмен СОСЕДНИХ позиций — операция, которую делает экран.

Кнопки «Выше»/«Ниже» Экрана 36 порождают ровно транспозицию соседей, и одним
``UPDATE`` она проходит через состояние, где позиции совпадают. Обычный
``unique`` на этом ломается — то есть сломался бы на ПЕРВОМ нажатии, а не
когда-нибудь.

**Три замера этого файла, снятые на PostgreSQL 18.4, и каждый меняет решение:**

1. ``deferrable initially immediate`` пропускает обмен ОДНИМ оператором **без
   всякого** ``set constraints``: у отложенного уникального констрейнта проверка
   и так уходит на конец ОПЕРАТОРА, а не идёт построчно. То есть команде
   перестановки (план ``10-04``) рычаг не нужен — пока она обходится одним
   оператором.
2. Тот же обмен ДВУМЯ отдельными ``UPDATE`` в одной транзакции **падает**, и
   вот здесь ``set constraints … deferred`` становится единственным средством.
   Оба измерения — про ОДИН и тот же констрейнт; значит выбор
   ``initially immediate`` плюс явный рычаг ничего не стоит и ничего не теряет.
3. **Поправка к ``10-RESEARCH § Ловушка 8``.** Исследование предупреждало, что
   узел, написанный на обмене КРАЙНИХ стадий, будет зелёным и потому
   бесполезным. Замер этого не подтверждает: на обычном ``unique`` одним
   оператором падает ЛЮБАЯ транспозиция — и соседей, и крайних. Узел на крайних
   покраснел бы так же. Обмен соседей проверяется здесь не потому, что он
   единственный красящий, а потому, что он единственный, который умеет экран.

Узлы идут БЕЗ маркера ``slow``: они обязаны краснеть в момент правки ревизии.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.integration import test_pipeline_schema as schema

pytestmark = [pytest.mark.db]

# Фикстуры приезжают ИМПОРТОМ, а не копией: два описания одного контура
# разошлись бы молча, и узел порядка мерил бы схему, которой нет в узлах формы.
owner = schema.owner
app_conn = schema.app_conn
two_tenants = schema.two_tenants

#: Имя отложенного констрейнта — то же объявление, что читают узлы формы.
POSITION_CONSTRAINT = schema.POSITION_CONSTRAINT

#: Четыре стадии с плотными позициями 1..4. Имена РАЗНЫЕ: частичная
#: уникальность ``lower(name)`` среди живых иначе покрасила бы узел порядка
#: чужой причиной, и «обмен не прошёл» читалось бы как ловушка 8.
FOUR_STAGES: tuple[tuple[str, int], ...] = (
    ("Первый контакт", 1),
    ("Переговоры", 2),
    ("Согласование", 3),
    ("Договор", 4),
)


@pytest.fixture
def owner_tx(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Владелец схем БЕЗ autocommit: узлу подмены нужен savepoint вокруг DDL.

    DDL в PostgreSQL транзакционен, поэтому подмена констрейнта на обычный и
    возврат к отложенному укладываются в один ``rollback to savepoint`` — и
    ничего не утекает в следующий узел даже при падении посередине.
    """
    with psycopg.connect(migrated_db) as conn:
        yield conn
        conn.rollback()


def _four_stages(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, pipeline_id: uuid.UUID
) -> dict[str, uuid.UUID]:
    """Четыре стадии с позициями 1..4. Возвращает «название → идентификатор»."""
    return {
        name: schema._stage_insert(conn, tenant_id, pipeline_id, name=name, position=position)
        for name, position in FOUR_STAGES
    }


def _positions(conn: psycopg.Connection[TupleRow], pipeline_id: uuid.UUID) -> list[tuple[str, int]]:
    """Текущий порядок стадий воронки — «(название, позиция)» по возрастанию."""
    return [
        (str(row[0]), int(row[1]))
        for row in conn.execute(
            "select name, position from app.stage where pipeline_id = %s order by position",
            (pipeline_id,),
        )
    ]


def _swap_in_one_statement(
    conn: psycopg.Connection[TupleRow], pairs: Sequence[tuple[uuid.UUID, int]]
) -> None:
    """Полный новый набор пар одним ``UPDATE … from (values …)``.

    Ровно та форма, которую отдаёт чистая :func:`corecrm.app.deals.stages.reorder`
    и которую исполнит команда перестановки: одна операция, один обратный дифф.
    """
    values = ", ".join(["(%s::uuid, %s::int)"] * len(pairs))
    arguments: list[object] = []
    for stage_id, position in pairs:
        arguments.extend((stage_id, position))
    conn.execute(
        f"update app.stage as t set position = v.position"
        f"  from (values {values}) as v(id, position)"
        f" where t.id = v.id",
        arguments,
    )


# ---------------------------------------------------------------------------
# Замер 1: отложенная уникальность пропускает обмен соседей одним оператором
# ---------------------------------------------------------------------------


def test_swapping_two_adjacent_positions_passes_in_one_transaction(
    app_conn: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Обмен ВТОРОЙ и ТРЕТЬЕЙ проходит одной транзакцией и одним оператором.

    Никакого ``set constraints`` перед ним нет НАМЕРЕННО: замер показал, что у
    отложенного уникального констрейнта проверка уходит на конец ОПЕРАТОРА и
    без явного рычага. Узел, который сначала откладывает констрейнт, проверял бы
    рычаг, а не констрейнт, — и остался бы зелёным на ``initially deferred``,
    который отложил бы проверку у всех писателей сразу.

    Идёт под РОЛЬЮ ПРИЛОЖЕНИЯ: перестановку делает команда, а не владелец, и
    колоночный грант ``update (…position…)`` — часть проверяемого.
    """
    tenant_a, _ = two_tenants
    schema._set_tenant(app_conn, tenant_a)
    try:
        pipeline_id = schema._pipeline_insert(app_conn, tenant_a)
        stages = _four_stages(app_conn, tenant_a, pipeline_id)
        assert _positions(app_conn, pipeline_id) == [
            ("Первый контакт", 1),
            ("Переговоры", 2),
            ("Согласование", 3),
            ("Договор", 4),
        ], "проба собрана не в состоянии 1..4 — узел мерил бы не ту операцию"

        _swap_in_one_statement(
            app_conn,
            (
                (stages["Первый контакт"], 1),
                (stages["Согласование"], 2),
                (stages["Переговоры"], 3),
                (stages["Договор"], 4),
            ),
        )
        assert _positions(app_conn, pipeline_id) == [
            ("Первый контакт", 1),
            ("Согласование", 2),
            ("Переговоры", 3),
            ("Договор", 4),
        ], "обмен соседних позиций прошёл, но порядок получился не тот"
    finally:
        app_conn.rollback()


# ---------------------------------------------------------------------------
# Замер 2: та же операция на констрейнте БЕЗ deferrable — падает
# ---------------------------------------------------------------------------


def test_the_same_swap_fails_on_a_constraint_without_deferrable(
    owner_tx: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Узел-предпосылка: без ``deferrable`` тот же обмен падает ``UniqueViolation``.

    Без этой половины предыдущий узел зелен НИ О ЧЁМ: «обмен прошёл» верно и на
    схеме, где уникальности позиции нет вовсе, — а тогда порядок перестал бы
    быть тотальным, и доска получила бы две колонки на одной позиции.

    **Подмена идёт ``drop`` + ``add``, а не ``alter constraint … not
    deferrable``, и это ЗАМЕР, а не вкус.** PostgreSQL 18.4 отвечает на второе
    дословно: ``constraint "stage_tenant_pipeline_position_uq" of relation
    "stage" is not a foreign key constraint`` — имя таблицы БЕЗ схемы. Форма
    ``ALTER CONSTRAINT`` уникальностям недоступна.

    Всё живёт внутри savepoint: DDL в PostgreSQL транзакционен, поэтому возврат
    к отложенному констрейнту не зависит от того, чем кончился узел.
    """
    tenant_a, _ = two_tenants
    pipeline_id = schema._pipeline_insert(owner_tx, tenant_a)
    stages = _four_stages(owner_tx, tenant_a, pipeline_id)
    swap = (
        (stages["Первый контакт"], 1),
        (stages["Согласование"], 2),
        (stages["Переговоры"], 3),
        (stages["Договор"], 4),
    )

    owner_tx.execute("savepoint without_deferrable")
    try:
        owner_tx.execute(f"alter table app.stage drop constraint {POSITION_CONSTRAINT}")
        owner_tx.execute(
            f"alter table app.stage add constraint {POSITION_CONSTRAINT}"
            f" unique (tenant_id, pipeline_id, position)"
        )
        plain = owner_tx.execute(
            "select condeferrable from pg_constraint where conname = %s", (POSITION_CONSTRAINT,)
        ).fetchone()
        assert plain is not None and bool(plain[0]) is False, (
            "подмена не состоялась — узел мерил бы отложенный констрейнт под другим именем"
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            _swap_in_one_statement(owner_tx, swap)
    finally:
        owner_tx.execute("rollback to savepoint without_deferrable")

    restored = owner_tx.execute(
        "select condeferrable, condeferred from pg_constraint where conname = %s",
        (POSITION_CONSTRAINT,),
    ).fetchone()
    assert restored is not None and (bool(restored[0]), bool(restored[1])) == (True, False), (
        "возврат к отложенному констрейнту не состоялся — следующий узел мерил бы чужую схему"
    )

    _swap_in_one_statement(owner_tx, swap)
    assert _positions(owner_tx, pipeline_id) == [
        ("Первый контакт", 1),
        ("Согласование", 2),
        ("Переговоры", 3),
        ("Договор", 4),
    ], "после возврата констрейнта тот же обмен обязан проходить"
    owner_tx.rollback()


def test_the_plain_constraint_breaks_on_any_transposition_not_only_adjacent(
    owner_tx: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Поправка к ``10-RESEARCH § Ловушка 8``, снятая замером.

    Исследование назвало признаком беды «узел на обмен написан на непустом
    списке и ЗЕЛЁНЫЙ — потому что обмен идёт крайних, а не соседних». На
    PostgreSQL 18.4 одним оператором это не воспроизводится: обычный ``unique``
    падает и на крайних тоже — построчная проверка натыкается на занятую
    позицию, какой бы ни была перестановка.

    Узел стоит здесь именно потому, что утверждение исследования оказалось
    неверным: следующий читатель обязан увидеть замер раньше, чем поверит
    прозе. Обмен соседей остаётся предметом канарейки по ДРУГОЙ причине — он
    единственный, который порождает экран.
    """
    tenant_a, _ = two_tenants
    pipeline_id = schema._pipeline_insert(owner_tx, tenant_a)
    stages = _four_stages(owner_tx, tenant_a, pipeline_id)

    owner_tx.execute("savepoint without_deferrable")
    try:
        owner_tx.execute(f"alter table app.stage drop constraint {POSITION_CONSTRAINT}")
        owner_tx.execute(
            f"alter table app.stage add constraint {POSITION_CONSTRAINT}"
            f" unique (tenant_id, pipeline_id, position)"
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            _swap_in_one_statement(
                owner_tx,
                (
                    (stages["Договор"], 1),
                    (stages["Переговоры"], 2),
                    (stages["Согласование"], 3),
                    (stages["Первый контакт"], 4),
                ),
            )
    finally:
        owner_tx.execute("rollback to savepoint without_deferrable")
    owner_tx.rollback()


# ---------------------------------------------------------------------------
# Замер 3: где рычаг `set constraints ... deferred` действительно нужен
# ---------------------------------------------------------------------------


def test_a_two_statement_swap_needs_the_deferred_lever(
    app_conn: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Два отдельных ``UPDATE`` падают без рычага и проходят с ним.

    Это и есть ответ на вопрос «зачем ``initially immediate``, если один
    оператор и так проходит»: рычаг существует ровно для той формы записи,
    которая разбивает перестановку на несколько операторов, и включает его
    только тот, кому он нужен. ``initially deferred`` отложил бы проверку у
    ВСЕХ писателей — то есть у всех вынес бы отказ на ``COMMIT``, далеко от
    оператора, который его вызвал.

    Обе половины обязательны: без первой узел был бы зелёным у констрейнта,
    который не проверяет ничего; без второй — у схемы, где рычаг не работает.
    """
    tenant_a, _ = two_tenants

    schema._set_tenant(app_conn, tenant_a)
    try:
        pipeline_id = schema._pipeline_insert(app_conn, tenant_a)
        stages = _four_stages(app_conn, tenant_a, pipeline_id)
        with pytest.raises(psycopg.errors.UniqueViolation):
            app_conn.execute(
                "update app.stage set position = 3 where id = %s", (stages["Переговоры"],)
            )
            app_conn.execute(
                "update app.stage set position = 2 where id = %s", (stages["Согласование"],)
            )
    finally:
        app_conn.rollback()

    schema._set_tenant(app_conn, tenant_a)
    try:
        pipeline_id = schema._pipeline_insert(app_conn, tenant_a)
        stages = _four_stages(app_conn, tenant_a, pipeline_id)
        app_conn.execute(f"set constraints app.{POSITION_CONSTRAINT} deferred")
        app_conn.execute("update app.stage set position = 3 where id = %s", (stages["Переговоры"],))
        app_conn.execute(
            "update app.stage set position = 2 where id = %s", (stages["Согласование"],)
        )
        assert _positions(app_conn, pipeline_id) == [
            ("Первый контакт", 1),
            ("Согласование", 2),
            ("Переговоры", 3),
            ("Договор", 4),
        ], "рычаг отложил проверку, но порядок получился не тот"
    finally:
        app_conn.rollback()
