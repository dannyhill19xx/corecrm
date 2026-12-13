"""DEAL-01/04, чтение доски: запрос состояния и ручка ``GET /api/deals``.

Файл держит две половины одного плана (``10-09``): запрос
:func:`corecrm.app.queries.deals.board` и ручку чтения ``api/deals.py``. Узлы
ручки названы с префиксом ``api`` — по нему их выбирает ``-k api``.

**«Есть ли за окном ещё» — от ЛИШНЕЙ строки, и это утверждается ДВАЖДЫ.** Узел
на поведение («при ``window + 1`` сделках ``has_more`` истинно, при ``window``
— ложно») зелен и у запроса, который считает остаток ``COUNT(*)`` и сравнивает
с окном. Поэтому второй узел спрашивает САМ ЗАПРОС: сколько строк он попросил
у базы. Прибор — обёртка над ``UnitOfWork``, записывающая параметры
``execute``; ``limit`` обязан равняться ``window + 1``. Третий узел — по СХЕМЕ
ответа: числа остатка нет ни в одном поле, и это сверка состава моделей, а не
память.

**Скоуп проверяется на контуре «три из восьми», и ТРЕМЯ узлами, а не одним.**
У доски три половины одного ответа — счёт, сумма, окно карточек, — и колонка,
у которой счёт 3, а сумма посчитана по восьми, врёт ровно там, где человек
читает деньги. Три узла с РАЗНЫМИ сообщениями нужны затем, чтобы проба срывом
(``join public.client`` → ``left join``) покрасила каждую половину своим
текстом, а не остановилась на первом ``assert``.

**Все живые узлы идут через настоящий PostgreSQL.** Скоуп даёт RESTRICTIVE-
политика ``visibility`` ревизии ``0005`` на ``public.client``; порядок и
окно — индекс ``deal_board_idx`` ревизии ``0036``; дни на стадии считает
``now()::date`` базы. Тест на моках подтвердил бы только то, что мы правильно
записали собственные ожидания.
"""

from __future__ import annotations

import inspect
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import BAD_CURSOR_DETAIL, FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.queries import deals as subject
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.deals import (
    DEFAULT_WINDOW,
    BoardColumn,
    BoardView,
    ClientRef,
    CurrencyTotal,
    DealCard,
    StageRef,
    board,
)
from corecrm.app.queries.pipeline import pipeline_stages
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_rls,
    test_stage_commands,
)

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

database = test_rls.database
pipelines = test_stage_commands.pipelines
seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Четыре стадии в порядке позиций, имена нарочно не алфавитные (как в
#: ``test_pipeline_query``): порядок колонок обязан идти по позиции.
FOUR: Final[tuple[str, ...]] = ("Переговоры", "Договор", "Согласование", "Первый контакт")

#: Сколько сделок видит менеджер и сколько есть всего. СТРОГО меньше — на
#: контуре, где спрашивающий видит всё, узлы скоупа зелены и без скоупа.
MINE: Final = 3
THEIRS: Final = 5

#: Известная сумма — та же, что у канарейки единицы ``10-03``/``10-06``: с
#: копейками, чтобы домножение на 100 дало число, которое ВЫГЛЯДИТ суммой.
KNOWN_AMOUNT: Final = Decimal("450000.50")

#: Имена, запрещённые в моделях ответа гейтом ``test_openapi_contract.py``.
FORBIDDEN_NAMES: Final = frozenset({"total", "total_count", "count", "results_count"})


# ---------------------------------------------------------------------------
# Помощники: сделка мимо шины, чтение глазами человека, запись параметров
# ---------------------------------------------------------------------------


def a_deal(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    amount: Decimal | None = None,
    currency: str | None = None,
    entered_at: datetime | None = None,
    title: str | None = None,
) -> uuid.UUID:
    """Сделка, положенная МИМО шины: проверяется чтение, а не создание."""
    deal_id = uuid.uuid4()
    conn.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency,"
        "  stage_entered_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            deal_id,
            contour.tenant_id,
            client_id,
            pipeline_id,
            stage_id,
            title or f"Сделка {deal_id.hex[:6]}",
            amount,
            currency,
            entered_at or datetime.now(UTC),
        ),
    )
    return deal_id


class Recording:
    """Обёртка над ``UnitOfWork``: запоминает, что и с чем исполнялось."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: list[tuple[str, Any]] = []

    async def execute(self, sql: Any, params: Any = None) -> Any:
        self.calls.append((str(sql), params))
        return await self.inner.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


async def read_as(
    database: Database, person: Person, contour: Contour, **kw: Any
) -> BoardView | None:
    """Доска глазами ``person`` — в транзакции ЕГО актора."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await board(uow, **kw)


async def read_recorded(
    database: Database, person: Person, contour: Contour, **kw: Any
) -> tuple[BoardView | None, Recording]:
    """То же, но с записью обращений к базе."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        tape = Recording(uow)
        return await board(tape, **kw), tape  # type: ignore[arg-type]


def a_board(
    owner: psycopg.Connection[TupleRow], contour: Contour, names: tuple[str, ...] = FOUR
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Воронка с живыми стадиями, заведённая мимо шины."""
    pipeline_id = seed_pipeline(owner, contour)
    return pipeline_id, seed_stages(owner, contour, pipeline_id, names)


def column_of(view: BoardView, stage_id: uuid.UUID) -> BoardColumn:
    (found,) = [column for column in view.stages if column.stage.id == stage_id]
    return found


# ---------------------------------------------------------------------------
# Форма модуля и моделей: ни одного числа остатка, тенанта в where нет
# ---------------------------------------------------------------------------


def test_the_response_models_carry_no_number_of_the_remainder() -> None:
    """T-10-09-02: числа остатка за окном нет НИ В ОДНОМ поле — по схеме, не по памяти.

    У колонки ровно два целых поля, и оба — счёт НАБЛЮДЁННОГО (P10-05, P10-08):
    ``deal_count`` и ``without_amount``. «Есть ли ещё» — ``bool``. Появление
    третьего числа в колонке — это и есть «показано 12 из 40».
    """
    assert set(BoardColumn.model_fields) == {
        "stage",
        "deal_count",
        "totals",
        "without_amount",
        "items",
        "has_more",
        "next_cursor",
    }
    assert BoardColumn.model_fields["has_more"].annotation is bool
    integers = {name for name, field in BoardColumn.model_fields.items() if field.annotation is int}
    assert integers == {"deal_count", "without_amount"}, integers
    assert set(BoardView.model_fields) == {"pipeline_id", "stages", "pipeline_version"}
    assert set(CurrencyTotal.model_fields) == {"currency", "amount"}
    for model in (BoardView, BoardColumn, DealCard, CurrencyTotal, ClientRef, StageRef):
        assert not FORBIDDEN_NAMES & set(model.model_fields), model.__name__


def test_the_card_of_the_board_carries_no_provenance_mark() -> None:
    """P10-13: на карточке доски нет ни ``agent_fact``, ни ``can_revert_stage``.

    Провенанс на каждой карточке повторился бы двести раз и обесценил бы себя;
    оба поля живут в блоке на карточке клиента (план ``10-10``).
    """
    assert set(DealCard.model_fields) == {
        "id",
        "title",
        "client",
        "stage",
        "amount",
        "currency",
        "days_on_stage",
        "stage_changed_at",
        "origin_event_id",
    }
    assert set(ClientRef.model_fields) == {"id", "name"}
    assert set(StageRef.model_fields) == {"id", "name", "position"}


def test_days_on_stage_is_never_null_by_declaration() -> None:
    """``stage_entered_at not null`` (``0036``) ⇒ ``days_on_stage: int``, не ``int | None``.

    Ветка контракта «``null`` ⇒ сегмента нет» сервером не производится; узел
    фронтенда на неё обязан подаваться синтетическим значением — и это
    записано комментарием у поля.
    """
    assert DealCard.model_fields["days_on_stage"].annotation is int
    assert DealCard.model_fields["stage_changed_at"].annotation is datetime
    source = inspect.getsource(subject)
    assert "0036" in source and "синтетическ" in source


def _sql_literals() -> list[str]:
    """Запросы модуля — по ЗНАЧЕНИЯМ, а не по AST: порядок подставлен f-строкой из константы."""
    return [
        value
        for name, value in vars(subject).items()
        if not name.startswith("__")
        and isinstance(value, str)
        and re.search(r"\bselect\b", value, re.IGNORECASE)
    ]


def test_no_query_of_the_module_filters_by_tenant_in_where() -> None:
    """Тенант ставит RLS; второй предикат — второе место, где изоляция расходится."""
    literals = _sql_literals()
    assert literals, "в модуле не нашлось ни одного запроса — прибор смотрит не туда"
    offenders = []
    for text in literals:
        for clause in text.lower().split(" where ")[1:]:
            head = clause.split(" group by ")[0].split(" order by ")[0].split(" limit ")[0]
            # CTE закрывается скобкой на своей строке: `on c.tenant_id = …` СЛЕДУЮЩЕГО
            # CTE — связь строк одного тенанта, а не фильтр по спрашивающему.
            head = head.split("\n)")[0]
            if "tenant_id" in head:
                offenders.append(head.strip()[:80])
    assert offenders == [], f"тенант в where: {offenders}"


def test_the_scope_is_written_once_and_the_window_orders_by_the_declared_key() -> None:
    """Скоуп — ОДИН ``public.client`` В КАЖДОМ запросе; порядок — ``BOARD_ORDER``.

    Два места скоупа в одном запросе — это два места, где он может разойтись,
    и разойдутся они в пользу утечки. Проверка идёт ПО КАЖДОМУ запросу, а не
    по их склейке: с появлением второго читателя (блок Экрана 35, план
    ``10-11``) счёт по всему модулю стал бы утверждением про сумму двух
    независимых вещей — и запрос, потерявший скоуп целиком, прошёл бы, пока
    соседний написал его дважды.

    **Формы скоупа две, и различие несущее.** У доски — ``join``: карточка,
    которой не видно, просто не даёт сделок. У блока — ``from``: там пустой
    результат обязан отличаться от «карточки нет вовсе», иначе граница не
    сможет ответить ``404`` на невидимую и ``200`` с пустым списком на
    карточку без сделок. ``left join`` запрещён обоим — он вернул бы строку
    сделки без карточки, то есть мимо рубежа видимости.

    Порядок объявлен один раз константой и тем же выражением стоит в
    агрегате: сортировка внутри ``jsonb_agg`` обязана повторять сортировку
    окна.
    """
    literals = _sql_literals()
    assert len(literals) >= 2, f"запросов в модуле {len(literals)} — прибор смотрит не туда"
    for text in literals:
        touches = text.count("join public.client") + text.count("from public.client")
        assert touches == 1, f"скоуп написан {touches} раз(а) в одном запросе: {text[:120]}"
        assert "left join public.client" not in text

    sql = "\n".join(literals)
    # ДВА соединения и одно ``from``, и число сверяется ЧИСЛОМ, а не ``>= 1``.
    # Доска (``10-09``) и её выгрузка (``10-12``) скоупятся соединением —
    # карточка, которой не видно, просто не даёт сделок. Блок Экрана 35
    # (``10-11``) — через ``from``, потому что там пустой результат обязан
    # отличаться от «карточки нет вовсе». Четвёртое обращение, появившееся
    # молча, — это четвёртое место, где скоуп может разойтись.
    assert sql.count("join public.client") == 2, "у доски и у её выгрузки скоуп — соединение"
    assert sql.count("from public.client") == 1, "у блока скоуп обязан стоять в from"
    assert subject.BOARD_ORDER == "stage_entered_at desc, id desc"
    assert "nulls" not in subject.BOARD_ORDER, "колонка not null: nulls last отвязал бы индекс"
    assert sql.count(subject.BOARD_ORDER) >= 3, (
        "порядок окна, порядок агрегата и порядок выгрузки не совпадают"
    )
    assert "offset" not in sql.lower()


def test_the_docstring_carries_the_three_sections() -> None:
    """Три раздела с адресами: законность счёта, объявленный порядок, один запрос."""
    doc = subject.__doc__ or ""
    assert "queries/clients.py" in doc and "P10-05" in doc, "счёт стадии не объявлен законным"
    assert "10-12" in doc, "порядок не связан с выгрузкой"
    assert "agent_metrics.py" in doc and "пять" in doc, "довод «один запрос» не назван"


# ---------------------------------------------------------------------------
# Окно: лишняя строка, курсор без пропусков, один оператор
# ---------------------------------------------------------------------------


async def test_has_more_comes_from_the_extra_row_and_the_query_asks_for_window_plus_one(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-09-02: ``has_more`` — от лишней строки, и запрос ПРОСИТ ``window + 1``.

    Первая половина зелена и у ``COUNT(*)``; вторая — нет: она смотрит на
    параметр ``limit``, ушедший в базу.
    """
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Окно")
    for _ in range(3):
        a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)

    exact, tape = await read_recorded(database, pipelines.admin, pipelines, window=3)
    assert exact is not None
    column = column_of(exact, stage_id)
    assert len(column.items) == 3 and column.has_more is False and column.next_cursor is None
    (call,) = tape.calls
    assert call[1]["limit"] == 4, "запрос не просит лишнюю строку — «есть ли ещё» узнаётся иначе"

    a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)
    more = await read_as(database, pipelines.admin, pipelines, window=3)
    assert more is not None
    column = column_of(more, stage_id)
    assert len(column.items) == 3, "лишняя строка утекла в окно"
    assert column.has_more is True and column.next_cursor is not None
    assert column.deal_count == 4


async def test_the_board_is_one_statement(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-09-05: счёт, суммы и окно — одним оператором, одним «сейчас».

    Два запроса дали бы два снимка: на границе секунды колонка показала бы счёт
    14 и тринадцать карточек, и объяснить это было бы нечем.
    """
    a_board(owner, pipelines)
    _view, tape = await read_recorded(database, pipelines.admin, pipelines)
    assert len(tape.calls) == 1, [call[0][:60] for call in tape.calls]


async def test_the_cursor_walks_the_column_without_gaps_or_repeats(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Курсор ведёт на следующую страницу; объединение страниц — вся колонка, без повторов."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Курсор")
    laid = {
        a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)
        for _ in range(7)
    }

    seen: list[uuid.UUID] = []
    cursor: str | None = None
    pages = 0
    while True:
        view = await read_as(database, pipelines.admin, pipelines, window=3, cursor=cursor)
        assert view is not None
        column = column_of(view, stage_id)
        seen.extend(card.id for card in column.items)
        pages += 1
        if not column.has_more:
            break
        cursor = column.next_cursor
    assert pages == 3
    assert len(seen) == len(set(seen)) == 7, "повторы или пропуски между страницами"
    assert set(seen) == laid


async def test_a_page_after_the_cursor_returns_one_column_only(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Показать ещё» тянет ОДНУ стадию: курсор адресует колонку, а не доску.

    Общий курсор на доску означал бы, что окно одной колонки двигает окна
    всех.
    """
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[1]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Одна")
    for _ in range(4):
        a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)
    first = await read_as(database, pipelines.admin, pipelines, window=3)
    assert first is not None and len(first.stages) == 4
    cursor = column_of(first, stage_id).next_cursor
    assert cursor is not None

    rest = await read_as(database, pipelines.admin, pipelines, window=3, cursor=cursor)
    assert rest is not None
    assert [column.stage.id for column in rest.stages] == [stage_id]
    assert len(rest.stages[0].items) == 1 and rest.stages[0].has_more is False

    narrowed = await read_as(database, pipelines.admin, pipelines, stage=stage_id)
    assert narrowed is not None and [column.stage.id for column in narrowed.stages] == [stage_id]

    with pytest.raises(InvalidCursor):
        await read_as(database, pipelines.admin, pipelines, cursor=cursor, stage=stages[FOUR[0]])


async def test_a_forged_cursor_raises_the_type_the_boundary_translates(
    database: Database, pipelines: Contour
) -> None:
    """Подделка — ``InvalidCursor`` (тот же тип, что у списка клиентов), не ``500``."""
    with pytest.raises(InvalidCursor):
        await read_as(database, pipelines.admin, pipelines, cursor="не-курсор")
    with pytest.raises(InvalidCursor):
        await read_as(database, pipelines.admin, pipelines, cursor="YXxifGM")


# ---------------------------------------------------------------------------
# Суммы по валютам, «без суммы», дни, порядок, рубли
# ---------------------------------------------------------------------------


async def test_totals_are_per_currency_and_the_deals_without_amount_are_counted_apart(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P10-08: две валюты — два элемента, конвертации нет; трое без суммы — 3."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Валюты")
    kw: dict[str, Any] = {"client_id": card, "pipeline_id": pipeline_id, "stage_id": stage_id}
    a_deal(owner, pipelines, amount=Decimal("100.10"), currency="RUB", **kw)
    a_deal(owner, pipelines, amount=Decimal("200.20"), currency="RUB", **kw)
    a_deal(owner, pipelines, amount=Decimal("7.00"), currency="USD", **kw)
    for _ in range(3):
        a_deal(owner, pipelines, **kw)

    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None
    column = column_of(view, stage_id)
    assert column.deal_count == 6
    assert column.without_amount == 3
    assert [(total.currency, total.amount) for total in column.totals] == [
        ("RUB", Decimal("300.30")),
        ("USD", Decimal("7.00")),
    ]
    assert all(isinstance(total.amount, Decimal) for total in column.totals)


async def test_an_empty_stage_stays_in_the_answer_with_an_empty_sum_segment(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пустая колонка — ответ, а не отсутствие данных: ``[]`` для сумм, нули для счётов."""
    pipeline_id, stages = a_board(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Пусто")
    a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stages[FOUR[0]])

    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None
    assert [column.stage.name for column in view.stages] == list(FOUR)
    assert [column.stage.position for column in view.stages] == [1, 2, 3, 4]
    empty = column_of(view, stages[FOUR[3]])
    assert (empty.deal_count, empty.without_amount, empty.totals, empty.items) == (0, 0, [], [])
    assert empty.has_more is False and empty.next_cursor is None


async def test_a_facet_narrowed_to_nothing_keeps_every_column(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 12 Экрана 34: фасет до нуля оставляет все колонки на месте."""
    pipeline_id, stages = a_board(owner, pipelines)
    mine = a_client_of(owner, pipelines, pipelines.manager.user_id, short_name="Моя")
    a_deal(owner, pipelines, client_id=mine, pipeline_id=pipeline_id, stage_id=stages[FOUR[0]])

    nobody = uuid.uuid4()
    view = await read_as(database, pipelines.admin, pipelines, responsible=nobody)
    assert view is not None
    assert [column.stage.name for column in view.stages] == list(FOUR)
    assert all(column.deal_count == 0 and column.items == [] for column in view.stages)

    narrowed = await read_as(
        database, pipelines.admin, pipelines, responsible=pipelines.manager.user_id
    )
    assert narrowed is not None
    assert column_of(narrowed, stages[FOUR[0]]).deal_count == 1


async def test_days_on_stage_is_computed_by_the_database_and_today_is_zero(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«На стадии с сегодня» — НОЛЬ полных суток; три дня назад — три. Считает база."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Дни")
    kw: dict[str, Any] = {"client_id": card, "pipeline_id": pipeline_id, "stage_id": stage_id}
    today = a_deal(owner, pipelines, entered_at=datetime.now(UTC), **kw)
    old = a_deal(owner, pipelines, entered_at=datetime.now(UTC) - timedelta(days=3), **kw)

    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None
    by_id = {card.id: card for card in column_of(view, stage_id).items}
    assert by_id[today].days_on_stage == 0
    assert by_id[old].days_on_stage == 3
    assert by_id[old].stage_changed_at < by_id[today].stage_changed_at


async def test_the_order_is_newest_stage_entry_first_with_id_as_the_tie_break(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Открытый вопрос 9: свежие сверху, при равном времени — ``id desc``. Не по сумме."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Порядок")
    kw: dict[str, Any] = {"client_id": card, "pipeline_id": pipeline_id, "stage_id": stage_id}
    base = datetime.now(UTC) - timedelta(days=10)
    # Самая крупная сумма — у самой старой: сортировка по сумме подняла бы её наверх.
    oldest = a_deal(owner, pipelines, entered_at=base, amount=Decimal("9999"), currency="RUB", **kw)
    middle = a_deal(owner, pipelines, entered_at=base + timedelta(days=1), **kw)
    tie_a = a_deal(owner, pipelines, entered_at=base + timedelta(days=2), **kw)
    tie_b = a_deal(owner, pipelines, entered_at=base + timedelta(days=2), **kw)

    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None
    ids = [card.id for card in column_of(view, stage_id).items]
    assert ids[2:] == [middle, oldest]
    assert set(ids[:2]) == {tie_a, tie_b} and ids[0] > ids[1], "тай-брейк не по id desc"


async def test_the_amount_leaves_in_rubles_unconverted(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Единица хранения — рубли (``0036``); карточка доски не пересчитывает.

    Проба срывом: ``amount * 100`` в запросе — узел краснеет числом, которое
    выглядит суммой (``45000050.00``).
    """
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Рубли")
    deal_id = a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        amount=KNOWN_AMOUNT,
        currency="RUB",
    )
    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None
    (found,) = column_of(view, stage_id).items
    assert found.id == deal_id
    assert found.amount == KNOWN_AMOUNT, f"единица суммы сместилась: {found.amount}"
    assert found.currency == "RUB"
    assert found.client == ClientRef(id=card, name="Рубли")
    assert found.stage == StageRef(id=stage_id, name=FOUR[0], position=1)
    assert found.origin_event_id is None


async def test_the_version_is_the_same_string_the_pipeline_query_gives(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``pipeline_version`` у доски и у состава — ОДНА строка: доска сверяет её с Экраном 36."""
    pipeline_id, _stages = a_board(owner, pipelines)
    view = await read_as(database, pipelines.admin, pipelines)
    assert view is not None and view.pipeline_id == pipeline_id
    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    async with database.unit_of_work(actor) as uow:
        composition = await pipeline_stages(uow)
    assert composition is not None
    assert view.pipeline_version == composition.pipeline_version


async def test_a_contour_without_a_pipeline_answers_none(
    database: Database, pipelines: Contour
) -> None:
    """Отсутствие воронки — состояние контура, а не запись: ``None``."""
    assert await read_as(database, pipelines.admin, pipelines) is None


# ---------------------------------------------------------------------------
# Скоуп — ТРИ половины, три узла, три разных сообщения (T-10-09-01)
# ---------------------------------------------------------------------------


def _three_of_eight(
    owner: psycopg.Connection[TupleRow], pipelines: Contour
) -> tuple[uuid.UUID, set[uuid.UUID]]:
    """Три сделки менеджера и пять чужих на одной стадии, все с суммой 100 RUB."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    mine: set[uuid.UUID] = set()
    for index in range(MINE):
        card = a_client_of(owner, pipelines, pipelines.manager.user_id, short_name=f"Моя {index}")
        mine.add(
            a_deal(
                owner,
                pipelines,
                client_id=card,
                pipeline_id=pipeline_id,
                stage_id=stage_id,
                amount=Decimal("100"),
                currency="RUB",
            )
        )
    for index in range(THEIRS):
        card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name=f"Чужая {index}")
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stage_id,
            amount=Decimal("100"),
            currency="RUB",
        )
    return stage_id, mine


async def test_the_count_counts_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Счёт: менеджеру 3, администратору 8."""
    stage_id, _mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert column_of(boss, stage_id).deal_count == MINE + THEIRS, (
        "администратор не видит все восемь — сломана фикстура контура, а не скоуп"
    )
    assert column_of(hand, stage_id).deal_count == MINE, (
        f"СЧЁТ считает чужие карточки: менеджеру видно {column_of(hand, stage_id).deal_count} "
        f"из {MINE + THEIRS} — это объём контура (D-18)"
    )


async def test_the_sum_sums_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сумма: менеджеру 300, администратору 800 — счёт 3 при сумме по восьми врёт в деньгах."""
    stage_id, _mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert [total.amount for total in column_of(boss, stage_id).totals] == [Decimal("800")]
    (total,) = column_of(hand, stage_id).totals
    assert total.amount == Decimal("300"), (
        f"СУММА сложена по чужим карточкам: менеджеру видно {total.amount} вместо 300 — "
        "деньги контура в шапке колонки (D-18)"
    )
    assert column_of(hand, stage_id).without_amount == 0


async def test_the_window_shows_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Окно карточек: у менеджера ровно его три, ни одной чужой."""
    stage_id, mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert len(column_of(boss, stage_id).items) == MINE + THEIRS
    shown = {card.id for card in column_of(hand, stage_id).items}
    assert shown == mine, f"ОКНО показывает чужие карточки: {shown - mine}"


# ---------------------------------------------------------------------------
# Ручка чтения — узлы с префиксом ``api``
# ---------------------------------------------------------------------------


def test_api_router_declares_only_reads_and_says_why() -> None:
    """Роутер содержит ТОЛЬКО ``GET``; причина названа с адресом ``api/commands.py``."""
    from corecrm.api import deals as surface

    methods = {
        method for route in surface.router.routes for method in getattr(route, "methods", set())
    }
    assert methods == {"GET"}, methods
    assert "api/commands.py" in (surface.__doc__ or "")


def test_api_authorizes_before_touching_the_domain() -> None:
    """``_authorize`` — первая строка тела ручки, до ``get_database``."""
    from corecrm.api import deals as surface

    source = inspect.getsource(surface.deals_board)
    assert source.index("_authorize(") < source.index("get_database()")


def test_api_the_cursor_is_declared_to_address_a_column() -> None:
    """Решение «курсор адресует колонку» записано у ПАРАМЕТРА, а не только в плане.

    Следующий читатель, увидев один курсор на доску, решит, что это
    упрощение, и «починит».
    """
    from corecrm.api import deals as surface

    source = inspect.getsource(surface)
    assert re.search(r"#:.*колонк", source), "у параметра курсора нет комментария про колонку"


async def test_api_answers_the_view_of_the_query_without_reshaping(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ — модель запроса: множества имён совпадают; сумма — JSON-число в рублях."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Ручка")
    a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        amount=KNOWN_AMOUNT,
        currency="RUB",
    )
    await login(client, pipelines.admin)

    answer = await client.get("/api/deals")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == set(BoardView.model_fields)
    assert body["pipeline_id"] == str(pipeline_id)
    assert [column["stage"]["name"] for column in body["stages"]] == list(FOUR)
    assert all(set(column) == set(BoardColumn.model_fields) for column in body["stages"])
    (found,) = body["stages"][0]["items"]
    assert set(found) == set(DealCard.model_fields)
    assert found["amount"] == 450000.5 and isinstance(found["amount"], float)
    assert body["stages"][0]["totals"] == [{"currency": "RUB", "amount": 450000.5}]
    assert found["days_on_stage"] == 0


async def test_api_refuses_without_the_right(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой."""
    a_board(owner, pipelines)
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (pipelines.tenant_id,),
    )
    await login(client, pipelines.manager)
    answer = await client.get("/api/deals")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_api_a_forged_cursor_is_400_not_500(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-09-03: курсор — из-за границы доверия; ``500`` на подделке — отказ по воле клиента."""
    a_board(owner, pipelines)
    await login(client, pipelines.admin)
    answer = await client.get("/api/deals", params={"cursor": "подделка"})
    assert answer.status_code == 400, answer.text
    assert answer.json()["detail"] == BAD_CURSOR_DETAIL


async def test_api_a_stage_parameter_narrows_the_answer_to_one_column(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Показать ещё» тянет одну стадию — курсор и ``stage`` адресуют колонку."""
    pipeline_id, stages = a_board(owner, pipelines)
    stage_id = stages[FOUR[2]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Стадия")
    for _ in range(DEFAULT_WINDOW + 1):
        a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)
    await login(client, pipelines.admin)

    whole = await client.get("/api/deals")
    column = whole.json()["stages"][2]
    assert len(column["items"]) == DEFAULT_WINDOW and column["has_more"] is True
    more = await client.get(
        "/api/deals", params={"stage": str(stage_id), "cursor": column["next_cursor"]}
    )
    assert more.status_code == 200, more.text
    assert [column["stage"]["id"] for column in more.json()["stages"]] == [str(stage_id)]
    assert len(more.json()["stages"][0]["items"]) == 1
    assert more.json()["stages"][0]["has_more"] is False


async def test_api_answers_404_when_the_contour_has_no_pipeline(
    client: AsyncClient, pipelines: Contour
) -> None:
    """Воронки нет — тот же ``404``, что на всё остальное: одна форма отказа."""
    await login(client, pipelines.admin)
    answer = await client.get("/api/deals")
    assert answer.status_code == 404, answer.text
    assert answer.json()["detail"] == NOT_FOUND_DETAIL
