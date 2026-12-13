"""REPORT-01, срез «Воронка»: запрос среза и ручка ``GET /api/reports/funnel``.

Файл держит обе половины плана ``10-13``: запрос
:func:`corecrm.app.queries.reports.funnel` и ручку чтения ``api/reports.py``.
Узлы ручки названы с префиксом ``api`` — по нему их выбирает ``-k api``.

**Скоуп проверяется ЧЕТЫРЬМЯ узлами, а не одним, и это не избыточность.** У
строки среза четыре числа, посчитанные по одному и тому же множеству сделок:
счёт, сумма и ОБЕ половины доли тишины. Проба срывом (``join public.client`` →
``left join``) обязана покрасить каждое СВОИМ сообщением: узел, остановившийся
на первом ``assert``, не сказал бы, какая из половин утекла, — а доля,
скоупнувшая только числитель, отвечала бы «0 из 280» и сообщала бы объём
контура другой строкой (``agent_metrics.py``, дословно).

**«Нет активности» и «стоит на стадии» — РАЗНЫЕ величины, и узел на это
отдельный.** Сделка, стоящая на стадии 87 дней, может иметь письмо вчера:
``longest_days`` у неё 87, а в числитель тишины она не попадает. Срез,
считающий тишину по ``stage_entered_at``, ответил бы на другой вопрос, чем
подписан, и на экране это выглядело бы исправно.

**Живые узлы идут через настоящий PostgreSQL.** Скоуп даёт RESTRICTIVE-политика
``visibility`` ревизии ``0005`` на ``public.client`` и на ``public.history_event``;
дни считает ``now()::date`` базы; медиану — ``percentile_cont`` базы. Тест на
моках подтвердил бы только то, что мы правильно записали собственные ожидания.
"""

from __future__ import annotations

import inspect
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.queries import reports as subject
from corecrm.app.queries.deals import CurrencyTotal
from corecrm.app.queries.reports import (
    DEFAULT_PERIOD_DAYS,
    STALE_AFTER_DAYS,
    FunnelRow,
    FunnelSlice,
    Ratio,
    SliceDenominator,
    Window,
    funnel,
    report_window,
)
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

#: Четыре стадии в порядке позиций, имена нарочно не алфавитные: порядок строк
#: среза обязан идти по позиции, а не по имени.
FOUR: Final[tuple[str, ...]] = ("Переговоры", "Договор", "Согласование", "Первый контакт")

#: Сколько сделок видит менеджер и сколько есть всего. СТРОГО меньше — на
#: контуре, где спрашивающий видит всё, узлы скоупа зелены и без скоупа.
MINE: Final = 3
THEIRS: Final = 5

#: Имена, запрещённые в моделях ответа гейтом ``test_openapi_contract.py``.
FORBIDDEN_NAMES: Final = frozenset({"total", "total_count", "count", "results_count"})


# ---------------------------------------------------------------------------
# Помощники: сделка и запись ленты МИМО шины, чтение глазами человека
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
    days_on_stage: int = 0,
    born_days_ago: int = 0,
) -> uuid.UUID:
    """Сделка, положенная МИМО шины: проверяется чтение, а не создание.

    ``born_days_ago`` — своя колонка, а не производная от ``days_on_stage``:
    период среза отбирает сделки по РОЖДЕНИЮ, а дни на стадии считаются от
    последнего перехода, и узлы обязаны двигать их независимо.
    """
    deal_id = uuid.uuid4()
    now = datetime.now(UTC)
    conn.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency,"
        "  stage_entered_at, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            deal_id,
            contour.tenant_id,
            client_id,
            pipeline_id,
            stage_id,
            f"Сделка {deal_id.hex[:6]}",
            amount,
            currency,
            now - timedelta(days=days_on_stage),
            now - timedelta(days=born_days_ago),
        ),
    )
    return deal_id


def an_activity(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    days_ago: int,
) -> uuid.UUID:
    """Запись ленты клиента — то, по чему срез считает АКТИВНОСТЬ."""
    event_id = uuid.uuid4()
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, actor_kind,"
        "  record_class, title, payload)"
        " values (%s, %s, %s, %s, 'interaction', 'human', 'observed', %s, %s)",
        (
            event_id,
            contour.tenant_id,
            client_id,
            datetime.now(UTC) - timedelta(days=days_ago),
            "Письмо",
            Json({}),
        ),
    )
    return event_id


async def read_as(database: Database, person: Person, contour: Contour) -> FunnelSlice | None:
    """Срез глазами ``person`` — в транзакции ЕГО актора.

    **Окна не принимает, и принимать его не от чего** (правка 2026-09-28): срез
    стал снимком. Прежняя форма помощника брала окно необязательным аргументом,
    и ВСЕ узлы скоупа подавали ему :func:`a_wide_window` — три года. Довод был
    верен («сделка, выпавшая по границе периода, сделала бы их зелёными не по
    той причине») и ровно поэтому оставлял умолчательное окно без единого
    наблюдателя: шесть строк нулей эталонного контура не покрасили ничего.
    """
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await funnel(uow)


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


def a_funnel(
    owner: psycopg.Connection[TupleRow], contour: Contour, names: tuple[str, ...] = FOUR
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Воронка с живыми стадиями, заведённая мимо шины."""
    pipeline_id = seed_pipeline(owner, contour)
    return pipeline_id, seed_stages(owner, contour, pipeline_id, names)


def row_of(slice_: FunnelSlice, stage_id: uuid.UUID) -> FunnelRow:
    (found,) = [row for row in slice_.rows if row.stage.id == stage_id]
    return found


async def base_today(uow: Any) -> date:
    """Сегодняшняя дата ПО ЧАСАМ БАЗЫ — тем же источником, которым её считает срез.

    Существует потому, что часы процесса и часы базы расходятся: замер
    2026-09-27 (см. :func:`test_both_bounds_are_computed_by_the_base`).
    """
    cursor = await uow.execute("select now()::date")
    row = await cursor.fetchone()
    assert row is not None
    return date(row[0].year, row[0].month, row[0].day)


# ---------------------------------------------------------------------------
# Форма модуля и моделей: порог один, доля двумя числами, запрещённых имён нет
# ---------------------------------------------------------------------------


def test_the_threshold_is_declared_once_and_rides_in_the_answer() -> None:
    """``STALE_AFTER_DAYS`` — число сервера, и оно едет полем ответа (P10-25).

    Литерал на экране — второе место жительства числа (правило ``05-14``).
    Подпись «без активности дольше 30 дней» обязана печататься ИЗ ответа.
    """
    assert STALE_AFTER_DAYS == 30
    assert "stale_after_days" in FunnelSlice.model_fields
    assert FunnelSlice.model_fields["stale_after_days"].annotation is int

    source = inspect.getsource(subject)
    #: Порог уходит в базу ПАРАМЕТРОМ: литерала в тексте запроса нет.
    literals = [value for value in _sql_literals() if str(STALE_AFTER_DAYS) in value]
    assert literals == [], f"порог набран литералом в запросе: {literals}"
    assert "05-14" in source, "дом числа не связан с правилом, по которому он один"


def test_the_ratio_is_two_numbers_and_carries_the_name_of_its_denominator() -> None:
    """Доля — пара ``happened``/``among`` плюс имя знаменателя (P6-19).

    Процент, посчитанный здесь, увёз бы знаменатель с собой; «3 из 14» — нет.
    """
    assert set(Ratio.model_fields) == {"happened", "among", "denominator"}
    assert Ratio.model_fields["happened"].annotation is int
    assert Ratio.model_fields["among"].annotation is int
    assert Ratio.model_fields["denominator"].annotation is SliceDenominator


def test_no_response_model_of_the_slice_bears_a_forbidden_name() -> None:
    """D-18: ни ``total``, ни ``count`` в схемах ответа — по составу моделей."""
    for model in (FunnelSlice, FunnelRow, Ratio, Window):
        assert not FORBIDDEN_NAMES & set(model.model_fields), model.__name__


def test_the_row_carries_the_observed_and_says_nothing_about_the_future() -> None:
    """Состав строки — ровно то, что печатает Экран 40, и ни одного предсказания.

    Слова «средний» нет ни в имени поля, ни в тексте модуля: среднее по
    хвостатому распределению врёт, а медиана — нет.
    """
    assert set(FunnelRow.model_fields) == {
        "stage",
        "deal_count",
        "totals",
        "median_days",
        "longest_days",
        "stale",
    }
    assert set(FunnelSlice.model_fields) == {"rows", "observed_at", "stale_after_days"}
    assert set(Window.model_fields) == {"since", "until"}
    source = inspect.getsource(subject).lower()
    for forbidden in ("средн", "прогноз", "вероятн", "forecast", "weighted", "score"):
        assert forbidden not in source, forbidden


def _sql_literals() -> list[str]:
    """Запросы модуля — по ЗНАЧЕНИЯМ, а не по AST: скоуп подставлен f-строкой."""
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
            # Условие отбора кончается там, где начинается следующий уровень
            # запроса: `on c.tenant_id = d.tenant_id` СОСЕДНЕГО соединения —
            # связь строк одного тенанта, а не фильтр по спрашивающему.
            head = re.split(r"\b(?:from|join)\b", head.split("\n)")[0])[0]
            if "tenant_id" in head:
                offenders.append(head.strip()[:80])
    assert offenders == [], f"тенант в where: {offenders}"


def test_no_scope_of_the_module_is_written_by_hand_twice_or_is_an_outer_join() -> None:
    """Скоуп НЕ НАБИРАЕТСЯ руками дважды, и ни один не внешний.

    Два НАБРАННЫХ места скоупа — два места, где он может разойтись, и
    разойдутся они в пользу утечки. ``left join`` вернул бы строку без карточки,
    то есть мимо рубежа видимости.

    **Форма узла уточнена планом ``10-14``, и уточнение — не послабление.**
    Прежняя формулировка требовала РОВНО ОДНОГО ``join public.client`` на
    запрос, и верна она была ровно для среза «Воронка», где числа считаются по
    одной таблице. У «Нагрузки» их четыре по трём таблицам — сделки, задачи и
    сами карточки, — и трёх соединений там не избежать: одно соединение на три
    источника невыразимо. Поэтому проверяется теперь ПРОИСХОЖДЕНИЕ каждого
    соединения: всякое вхождение обязано приходить из объявленного фрагмента
    (:data:`_VISIBLE_SCOPE`, :data:`_ACTIVITY_SCOPE`, :data:`_DEAL_SCOPE`,
    :data:`_TASK_SCOPE`, :data:`_CARD_SCOPE`), и соединение, набранное в тексте
    запроса руками, краснит узел так же, как красило бы второе вхождение
    раньше. Сами фрагменты при этом стоят в карте :data:`SLICES` и живут под
    рубежом формы ``tests/boundary/test_report_slices_are_scoped.py``.
    """
    fragments = [
        subject._VISIBLE_SCOPE,
        subject._ACTIVITY_SCOPE,
        subject._DEAL_SCOPE,
        subject._TASK_SCOPE,
        subject._CARD_SCOPE,
    ]
    assert all("join public.client" in fragment for fragment in fragments), (
        "объявленный фрагмент скоупа перестал содержать соединение — прибор ниже "
        "стал бы считать чужие вхождения своими"
    )

    scoped = [value for value in _sql_literals() if "public.client" in value]
    assert scoped, "скоупа не нашлось ни в одном запросе — прибор смотрит не туда"
    for text in scoped:
        assert "left join public.client" not in text, (
            "скоуп снят внешним соединением: строка без карточки едет мимо рубежа видимости"
        )
        declared = sum(text.count(fragment) for fragment in fragments)
        assert text.count("join public.client") == declared, (
            f"соединений с карточкой {text.count('join public.client')}, а из "
            f"объявленных фрагментов приходит {declared}: остальные набраны в тексте "
            "запроса руками — это второе место, где скоуп может разойтись"
        )


def test_the_docstring_names_the_condition_of_the_return_to_a_view() -> None:
    """«Запрос, а не вьюха» записано ВМЕСТЕ с условием возврата, числом.

    Решение без условия возврата через два плана читается как вкус и
    пересматривается как вкус (``agent_metrics.py``, строки 12–19).
    """
    doc = subject.__doc__ or ""
    assert "Materialized view" in doc or "материализ" in doc.lower()
    assert re.search(r"\d", doc), "условие возврата не названо числом"
    assert "agent_metrics" in doc, "решение не связано с тем, у которого оно взято"


def test_the_docstring_separates_activity_from_the_stage() -> None:
    """Различие «нет активности» против «стоит на стадии» ЗАПИСАНО, а не подразумевается."""
    doc = subject.__doc__ or ""
    assert "stage_entered_at" in doc
    assert "ленты" in doc or "лента" in doc


# ---------------------------------------------------------------------------
# Строки среза: каждая живая стадия, включая пустую
# ---------------------------------------------------------------------------


async def test_every_live_stage_is_a_row_including_the_empty_one(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 3 Экрана 40: пустая стадия остаётся СТРОКОЙ с нулями.

    Отсутствующая строка читалась бы как отсутствующая стадия — то есть срез
    соврал бы про состав воронки, ничем не покраснев.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Живая")
    a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages[FOUR[0]],
        amount=Decimal("100"),
        currency="RUB",
    )

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    assert [row.stage.name for row in found.rows] == list(FOUR), "порядок строк не по позиции"

    empty = row_of(found, stages[FOUR[2]])
    assert empty.deal_count == 0
    assert empty.totals == []
    assert empty.median_days is None
    assert empty.longest_days is None
    assert empty.stale == Ratio(happened=0, among=0, denominator=SliceDenominator.DEALS)


async def test_a_funnel_without_a_single_deal_answers_rows_of_zeros(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояния 2 и 3 РАЗЛИЧИМЫ в ответе, а не решаются экраном.

    «Сделок нет вовсе» и «на этой стадии ничего нет» — разные утверждения. Срез,
    выбрасывающий пустые стадии, схлопнул бы их в один пустой список, и экран
    решил бы различие сам — то есть завёл бы второе место, где оно решается.

    Прежняя редакция узла добивалась состояния 2 окном в 2020 год; после того
    как срез стал снимком, окна нет, и пустое состояние достигается ровно тем,
    чем оно бывает в продукте, — воронкой без сделок.
    """
    a_funnel(owner, pipelines)

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    assert [row.stage.name for row in found.rows] == list(FOUR)
    assert [row.deal_count for row in found.rows] == [0, 0, 0, 0]


async def test_the_slice_is_not_empty_when_every_deal_is_older_than_any_default_window(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """УЗЕЛ, КОТОРОГО ФАЗЕ НЕ ХВАТИЛО: контур из СТАРЫХ сделок непуст.

    **Предмет — умолчание, а не скоуп и не арифметика.** Сделки контура здесь
    рождены 400 дней назад, то есть старше любого правдоподобного окна по
    умолчанию. Срез, отбирающий сделки по дате рождения, отвечает на таком
    контуре строками нулей — и отвечает ИСПРАВНО с точки зрения всех прочих
    узлов: счёт, сумма, медиана и доля сходятся сами с собой на пустом
    множестве.

    **Так оно и случилось.** Верификация фазы 10 (2026-09-28) сняла с живого
    контура в 560 сделок шесть строк нулей на умолчательном окне и те же 560 на
    окне с 2020 года. Ни один узел фазы этого увидеть не мог: все они ходили
    через ``a_wide_window()`` — три года, — а свидетельство приёмки ``DATA-05``
    (``uat-evidence/10-27-export-funnel.csv``) состояло из этих самых нулей и
    было принято.

    **Проба срывом названа и прогнана:** вернуть в ``_VISIBLE_SCOPE`` предикат
    ``d.created_at >= %(since)s::date`` (и окно в ручку) — узел краснеет
    СТРОКАМИ НУЛЕЙ, то есть предметом, а не расхождением на единицу. Замер
    2026-09-28: ``[0, 0, 0, 0]`` при двух положенных сделках.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Старая")
    for name in FOUR[:2]:
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stages[name],
            amount=Decimal("100"),
            currency="RUB",
            days_on_stage=120,
            born_days_ago=400,
        )

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    counted = [row.deal_count for row in found.rows]
    assert sum(counted) == 2, (
        f"срез умолчанием отдал строки {counted} на контуре, где лежат две сделки: "
        "предикат отбирает сделки по дате рождения, и контур старше окна выпадает целиком"
    )


async def test_a_contour_without_a_pipeline_answers_none(
    database: Database, pipelines: Contour
) -> None:
    """Отсутствие воронки — состояние контура, а не запись: ``None``."""
    assert await read_as(database, pipelines.admin, pipelines) is None


# ---------------------------------------------------------------------------
# Числа строки: медиана, максимум, тишина
# ---------------------------------------------------------------------------


async def test_the_median_and_the_longest_are_statistics_of_the_observed(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Известный набор дней: 4, 12, 21 ⇒ медиана 12, дольше всех 21.

    Считает БАЗА (``percentile_cont``), а не процесс: выборка дней всех сделок
    стадии ради медианы — тот же «полный список ради счёта», от которого
    отказалась доска.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Набор")
    for days in (4, 12, 21):
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stage_id,
            days_on_stage=days,
        )

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    row = row_of(found, stage_id)
    assert row.deal_count == 3
    assert row.median_days == 12
    assert row.longest_days == 21


async def test_the_totals_are_summed_per_currency_and_never_converted(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Суммы — ПО ВАЛЮТАМ (P10-08): курса продукт не наблюдал."""
    pipeline_id, stages = a_funnel(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Валюты")
    money = ((Decimal("100"), "RUB"), (Decimal("50"), "RUB"), (Decimal("7"), "EUR"))
    for amount, currency in money:
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stage_id,
            amount=amount,
            currency=currency,
        )
    a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stage_id)

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    row = row_of(found, stage_id)
    assert row.totals == [
        CurrencyTotal(currency="EUR", amount=Decimal("7")),
        CurrencyTotal(currency="RUB", amount=Decimal("150")),
    ]
    assert row.deal_count == 4, "сделка без суммы из счёта стадии не выпадает"


async def test_the_silence_is_counted_by_the_feed_and_not_by_the_stage(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-13-05: сделка стоит на стадии 87 дней, а письмо у неё вчера.

    Срез, считающий тишину по ``stage_entered_at``, назвал бы её молчащей — то
    есть ответил бы на другой вопрос, чем подписан, и выглядел бы исправно.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    stage_id = stages[FOUR[0]]
    talking = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Говорит")
    silent = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Молчит")
    a_deal(
        owner,
        pipelines,
        client_id=talking,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        days_on_stage=87,
    )
    an_activity(owner, pipelines, client_id=talking, days_ago=1)
    a_deal(
        owner,
        pipelines,
        client_id=silent,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        days_on_stage=2,
    )
    an_activity(owner, pipelines, client_id=silent, days_ago=STALE_AFTER_DAYS + 1)

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    row = row_of(found, stage_id)
    assert row.longest_days == 87, "дольше всех считается по стадии"
    assert row.stale == Ratio(happened=1, among=2, denominator=SliceDenominator.DEALS), (
        "тишина посчитана по стадии, а не по ленте: сделка с письмом вчера объявлена молчащей"
    )


async def test_the_threshold_is_the_boundary_and_the_boundary_is_checked(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Дольше 30 дней» — строго дольше. Правило без проверенной точки объявлено прозой."""
    pipeline_id, stages = a_funnel(owner, pipelines)
    stage_id = stages[FOUR[0]]
    edge = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Ровно")
    over = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Дольше")
    a_deal(owner, pipelines, client_id=edge, pipeline_id=pipeline_id, stage_id=stage_id)
    an_activity(owner, pipelines, client_id=edge, days_ago=STALE_AFTER_DAYS)
    a_deal(owner, pipelines, client_id=over, pipeline_id=pipeline_id, stage_id=stage_id)
    an_activity(owner, pipelines, client_id=over, days_ago=STALE_AFTER_DAYS + 1)

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    assert row_of(found, stage_id).stale == Ratio(
        happened=1, among=2, denominator=SliceDenominator.DEALS
    )


async def test_the_slice_is_one_statement_and_not_five(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пять запросов дали бы пять разных «сейчас» и пять разных снимков ленты."""
    pipeline_id, stages = a_funnel(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Один")
    a_deal(owner, pipelines, client_id=card, pipeline_id=pipeline_id, stage_id=stages[FOUR[0]])

    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    async with database.unit_of_work(actor) as uow:
        tape = Recording(uow)
        await funnel(tape)  # type: ignore[arg-type]
    assert len(tape.calls) == 1, f"срез спросил базу {len(tape.calls)} раз(а)"


# ---------------------------------------------------------------------------
# День снимка — часами БАЗЫ; окно периода осталось у СОСЕДНЕГО среза
# ---------------------------------------------------------------------------


async def test_the_day_of_the_snapshot_is_the_day_of_the_base(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Снимок без названного дня несравним со вторым таким же.

    День считает БАЗА тем же оператором, что и строки: часы процесса и часы
    базы расходятся (замер 2026-09-27 в
    :func:`test_both_bounds_are_computed_by_the_base`), и второй источник
    времени разошёлся бы с первым ровно на границе суток.
    """
    a_funnel(owner, pipelines)
    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None

    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    async with database.unit_of_work(actor) as uow:
        today = await base_today(uow)
    assert found.observed_at == today


async def test_both_bounds_are_computed_by_the_base(database: Database, pipelines: Contour) -> None:
    """Умолчание — ``DEFAULT_PERIOD_DAYS`` назад по часам БАЗЫ, обе границы явно.

    Метки записей приезжают часами базы, и второй источник времени разошёлся бы
    с ними ровно на границе периода.

    **Сверка идёт с датой БАЗЫ, а не с ``date.today()``, и это ЗАМЕР, а не
    осторожность.** Первая редакция узла сравнивала с датой процесса и
    покраснела на ровном месте: 2026-09-27 по локальным часам машины база
    ответила 2026-09-26. Узел, сверяющий границу с часами процесса, сам был бы
    тем вторым источником времени, запрет на который он проверяет, — и краснел
    бы у правильного продукта примерно раз в сутки.
    """
    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    async with database.unit_of_work(actor) as uow:
        window = await report_window(uow)
        asked = await report_window(uow, since=date(2025, 3, 1), until=date(2025, 3, 31))
        today = await base_today(uow)

    assert (window.until - window.since).days == DEFAULT_PERIOD_DAYS
    assert window.until == today
    assert asked == Window(since=date(2025, 3, 1), until=date(2025, 3, 31))


def test_the_default_period_is_a_constant_and_not_a_literal() -> None:
    """Умолчание объявлено рядом с порогом, а не набрано в сигнатуре."""
    assert DEFAULT_PERIOD_DAYS == 30
    signature = inspect.signature(subject.report_window)
    assert signature.parameters["days"].default is DEFAULT_PERIOD_DAYS


async def test_a_deal_standing_longer_than_any_window_stays_in_the_slice(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сделка, стоящая на стадии 200 дней, — это и есть предмет ``REPORT-01``.

    «Сколько висит» и «где нет активности» есть вопрос именно про неё. Узел
    двигает ОБЕ даты независимо (рождение и переход), потому что срез, который
    вернул бы себе окно по любой из них, выбросил бы её и ответил спокойнее,
    чем есть.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    stage_id = stages[FOUR[0]]
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Висит")
    a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stage_id,
        days_on_stage=200,
        born_days_ago=3,
    )

    found = await read_as(database, pipelines.admin, pipelines)
    assert found is not None
    row = row_of(found, stage_id)
    assert row.deal_count == 1, "сделка, стоящая на стадии дольше окна, выпала из среза"
    assert row.longest_days == 200


# ---------------------------------------------------------------------------
# Скоуп — ЧЕТЫРЕ половины, четыре узла, четыре разных сообщения (T-10-13-01)
# ---------------------------------------------------------------------------


def _three_of_eight(
    owner: psycopg.Connection[TupleRow], pipelines: Contour
) -> tuple[uuid.UUID, set[uuid.UUID]]:
    """Три сделки менеджера и пять чужих на одной стадии, все с суммой 100 RUB.

    Чужие МОЛЧАТ (записей ленты у их карточек нет вовсе, а родились они 200
    дней назад), свои — говорят вчера. Значит обе половины доли тишины у
    менеджера нулевые, и утечка видна В КАЖДОЙ из них отдельно.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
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
                born_days_ago=200,
            )
        )
        an_activity(owner, pipelines, client_id=card, days_ago=1)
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
            born_days_ago=200,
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
    assert row_of(boss, stage_id).deal_count == MINE + THEIRS, (
        "администратор не видит все восемь — сломана фикстура контура, а не скоуп"
    )
    assert row_of(hand, stage_id).deal_count == MINE, (
        f"СЧЁТ считает чужие сделки: менеджеру видно "
        f"{row_of(hand, stage_id).deal_count} из {MINE + THEIRS} — это объём контура (D-18)"
    )


async def test_the_sum_sums_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сумма: менеджеру 300, администратору 800 — счёт 3 при сумме по восьми врёт в деньгах."""
    stage_id, _mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert [total.amount for total in row_of(boss, stage_id).totals] == [Decimal("800")]
    (total,) = row_of(hand, stage_id).totals
    assert total.amount == Decimal("300"), (
        f"СУММА сложена по чужим карточкам: менеджеру видно {total.amount} вместо 300 — "
        "деньги контура в строке среза (D-18)"
    )


async def test_the_numerator_of_the_silence_counts_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ЧИСЛИТЕЛЬ доли: менеджеру 0 молчащих, администратору 5."""
    stage_id, _mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert row_of(boss, stage_id).stale.happened == THEIRS
    assert row_of(hand, stage_id).stale.happened == 0, (
        f"ЧИСЛИТЕЛЬ доли тишины считает чужие сделки: менеджеру видно "
        f"{row_of(hand, stage_id).stale.happened} молчащих вместо нуля (D-18)"
    )


async def test_the_denominator_of_the_silence_counts_only_what_the_asker_sees(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ЗНАМЕНАТЕЛЬ доли: менеджеру 3, администратору 8.

    Доля, скоупнувшая только числитель, отвечала бы «0 из 8» и сообщала бы
    объём контура другой строкой.
    """
    stage_id, _mine = _three_of_eight(owner, pipelines)
    boss = await read_as(database, pipelines.admin, pipelines)
    hand = await read_as(database, pipelines.manager, pipelines)
    assert boss is not None and hand is not None
    assert row_of(boss, stage_id).stale.among == MINE + THEIRS
    assert row_of(hand, stage_id).stale.among == MINE, (
        f"ЗНАМЕНАТЕЛЬ доли тишины считает чужие сделки: «из "
        f"{row_of(hand, stage_id).stale.among}» вместо «из {MINE}» — объём контура (D-18)"
    )


# ---------------------------------------------------------------------------
# Ручка чтения — узлы с префиксом ``api``
# ---------------------------------------------------------------------------


def test_api_router_declares_only_reads() -> None:
    """Роутер отчётов содержит ТОЛЬКО ``GET``: срез ничего не меняет."""
    from corecrm.api import reports as surface

    methods = {
        method for route in surface.router.routes for method in getattr(route, "methods", set())
    }
    assert methods == {"GET"}, methods


def test_api_authorizes_before_touching_the_domain() -> None:
    """``_authorize`` — первая строка тела ручки, до ``get_database``."""
    from corecrm.api import reports as surface

    source = inspect.getsource(surface.report_funnel)
    assert source.index("_authorize(") < source.index("get_database()")


def test_api_takes_no_period_for_the_funnel_and_no_preset_for_anyone() -> None:
    """Ручка «Воронки» периода НЕ принимает; пресетов нет ни у одной.

    **Первая половина — предмет пробела верификации.** Параметры
    ``since``/``until`` у этой ручки отбирали сделки по дате рождения, и
    умолчание в 30 дней давало шесть строк нулей на контуре в 560 сделок.
    Состав параметров утверждается РАВЕНСТВОМ: параметр, приписанный обратно,
    красит узел раньше, чем успеет доехать до экрана.

    **Вторая половина осталась прежней и адресована соседу.** Пресет («за
    неделю», «за месяц») — это ДВЕ ДАТЫ, которые считает экран; на сервере он
    стал бы вторым местом, где решается, что такое «месяц», и разошёлся бы с
    первым молча. Ручка «Активности» период принимает и поэтому проверяется
    здесь же: решение про пресеты живёт в модуле, а не в одной из ручек.
    """
    from corecrm.api import reports as surface

    source = inspect.getsource(surface)
    assert "пресет" in source.lower(), "решение про пресеты не записано"
    assert set(inspect.signature(surface.report_funnel).parameters) == {"profile"}, (
        "у ручки «Воронки» снова есть период: срез отвечает на снимочный вопрос, "
        "и окно по дате сделки делает его пустым на любом контуре старше окна"
    )
    assert set(inspect.signature(surface.report_funnel_export).parameters) == {"profile"}
    assert set(inspect.signature(surface.report_activity).parameters) == {
        "profile",
        "since",
        "until",
    }, "у «Активности» период пропал, а её требование (REPORT-02) просит именно период"


async def test_api_answers_the_slice_of_the_query_without_reshaping(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ — модель запроса: множества имён совпадают; обе границы периода в ответе."""
    pipeline_id, stages = a_funnel(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Ручка")
    a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages[FOUR[0]],
        amount=Decimal("450000.50"),
        currency="RUB",
        days_on_stage=12,
    )
    await login(client, pipelines.admin)

    answer = await client.get("/api/reports/funnel")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == set(FunnelSlice.model_fields)
    # День снимка назван. С `date.today()` сверки нет намеренно: часы процесса
    # базе не указ, и узел, сверяющий день с ними, краснел бы раз в сутки.
    assert date.fromisoformat(body["observed_at"])
    assert body["stale_after_days"] == STALE_AFTER_DAYS
    assert [row["stage"]["name"] for row in body["rows"]] == list(FOUR)
    assert all(set(row) == set(FunnelRow.model_fields) for row in body["rows"])
    first = body["rows"][0]
    assert first["deal_count"] == 1
    assert first["median_days"] == 12 and first["longest_days"] == 12
    assert first["totals"] == [{"currency": "RUB", "amount": 450000.5}]
    assert first["stale"] == {"happened": 0, "among": 1, "denominator": "deals"}


async def test_api_answers_a_contour_of_old_deals_without_a_single_zero_row(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ТОТ ЖЕ предмет, что у узла запроса, но снятый РУЧКОЙ, как его снимал экран.

    Верификация мерила именно ручку, вызванную БЕЗ параметров, — ровно так её
    зовёт продукт (``FunnelSlice.tsx`` держал ``useState<ReportPeriod>({})``).
    Узел запроса и узел ручки различаются тем, что может сломаться между ними:
    параметр, приписанный ручке обратно, покрасит этот, а не тот.
    """
    pipeline_id, stages = a_funnel(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Давняя")
    a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages[FOUR[0]],
        days_on_stage=300,
        born_days_ago=400,
    )
    await login(client, pipelines.admin)

    body = (await client.get("/api/reports/funnel")).json()
    counted = [row["deal_count"] for row in body["rows"]]
    assert sum(counted) == 1, (
        f"ручка без параметров отдала строки {counted} на контуре, где лежит одна "
        "сделка возрастом 400 дней: умолчание среза снова отсекает по дате"
    )


async def test_api_refuses_without_the_right(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой."""
    a_funnel(owner, pipelines)
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (pipelines.tenant_id,),
    )
    await login(client, pipelines.manager)
    answer = await client.get("/api/reports/funnel")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_api_answers_404_when_the_contour_has_no_pipeline(
    client: AsyncClient, pipelines: Contour
) -> None:
    """Воронки нет — тот же ``404``, что на всё остальное: одна форма отказа."""
    await login(client, pipelines.admin)
    answer = await client.get("/api/reports/funnel")
    assert answer.status_code == 404, answer.text
    assert answer.json()["detail"] == NOT_FOUND_DETAIL


async def test_api_an_empty_funnel_is_not_an_empty_list(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояния 2 и 3 различимы и на рубеже API, а не только в запросе."""
    a_funnel(owner, pipelines)
    await login(client, pipelines.admin)

    answer = await client.get("/api/reports/funnel")
    assert answer.status_code == 200, answer.text
    rows = answer.json()["rows"]
    assert [row["stage"]["name"] for row in rows] == list(FOUR)
    assert [row["deal_count"] for row in rows] == [0, 0, 0, 0]
