"""REPORT-02, срез «Активность»: два уровня, две суммы и ручка ``GET /api/reports/activity``.

**Уровни не смешиваются в один список, и это не вкус.** Смешанный столбец
(«Почта · Переписка · Заметка») складывал бы целое со своей частью: письмо
ОДНОВРЕМЕННО является перепиской и приехало почтой, и в одном списке эти две
строки посчитали бы его дважды. Сумма такого списка не равна ничему, и это
невидимо — поэтому оба инварианта здесь УЗЛЫ, а не абзацы.

**Инвариант 1 проверяется НЕЗАВИСИМЫМ запросом.** Сумма четырёх строк, сверенная
с суммой тех же четырёх строк, равна себе всегда; узел считает число записей
периода вторым оператором, в транзакции того же спрашивающего, и сверяет с ним.

**Инвариант 2 верен ПО ПОСТРОЕНИЮ и именно поэтому проверяется**
(``public.interaction.channel`` объявлен ``not null`` ревизией ``0003``): «по
построению» без узла неотличимо от «мы так думали» — урок ``05-18`` дословно.
Ломается он не изменением типа колонки, а разрывом адреса: запись ленты вида
``interaction`` обязана нести ``source_id``, и держит это обязательство чужой
гейт (``tests/boundary/test_feed_source_address.py``), а не наша память.

**ЗАМЕР, из-за которого узлы скоупа здесь названы иначе, чем у «Воронки».**
``public.history_event`` несёт СОБСТВЕННУЮ RESTRICTIVE-политику ``visibility``
(ревизия ``0005`` — таблица стоит в ``VISIBILITY_TABLES``), и ``public.interaction``
тоже. Значит ``join public.client`` в этом срезе — ВТОРОЙ рубеж, а не
единственный, и проба срывом «``join`` → ``left join``» на нём НЕ краснеет
числами: их отсекла политика этажом ниже. У «Воронки» иначе — ``app.deal``
политики видимости не имеет вовсе, и там та же проба красит четыре узла. Разница
записана, потому что узел «менеджеру 3, администратору 8» здесь зелен и БЕЗ
соединения, и читать его как доказательство скоупа было бы ошибкой. Красит эту
пробу рубеж формы — ``test_report_slices_are_scoped.py``, узел
``test_no_slice_is_scoped_by_an_outer_join``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.reports import INVERTED_WINDOW_DETAIL
from corecrm.app.commands.base import FEED_SOURCE_KINDS
from corecrm.app.queries.reports import (
    CORRESPONDENCE_KIND,
    SLICES,
    ActivityChannelRow,
    ActivityKindRow,
    ActivitySlice,
    Slice,
    Window,
    activity,
    report_window,
)
from tests.integration import test_agent_metrics, test_agent_shadow, test_auth, test_bus, test_rls
from tests.integration.test_report_funnel import Recording

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

database = test_rls.database
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько записей ленты видит менеджер и сколько их есть. СТРОГО меньше: на
#: контуре, где спрашивающий видит всё, инварианты сходятся и у среза, который
#: не скоупит ничего.
MINE: Final = 3
THEIRS: Final = 5

#: Каналы переписки, которыми считается нижний уровень. Три разных намеренно:
#: сумма двух строк совпала бы со строкой «Переписка» и при потерянной третьей.
CHANNELS: Final[tuple[str, ...]] = ("email", "telegram", "call")

#: Имена, запрещённые в схемах ответа (``test_openapi_contract.py``).
FORBIDDEN_NAMES: Final = frozenset({"total", "total_count", "count", "results_count"})


# ---------------------------------------------------------------------------
# Помощники: записи ленты и переписка МИМО шины
# ---------------------------------------------------------------------------


def a_record(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    kind: str,
    days_ago: int = 1,
    source_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Строка ленты заданного вида, положенная МИМО шины.

    Проверяется ЧТЕНИЕ среза, а не запись ленты: у записи через шину вид
    источника выбирает объявление команды, и узел про состав строк среза
    превратился бы в узел про реестр команд.
    """
    event_id = uuid.uuid4()
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  record_class, title, payload)"
        " values (%s, %s, %s, %s, %s, %s, 'human', 'observed', %s, %s)",
        (
            event_id,
            contour.tenant_id,
            client_id,
            datetime.now(UTC) - timedelta(days=days_ago),
            kind,
            source_id,
            f"Запись {kind}",
            Json({}),
        ),
    )
    return event_id


def a_correspondence(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    channel: str,
    days_ago: int = 1,
) -> uuid.UUID:
    """Переписка: строка ``public.interaction`` И запись ленты с её АДРЕСОМ.

    Обе половины обязательны. Нижний уровень среза соединяется с перепиской по
    ``source_id``, и запись без адреса выпала бы из него, оставшись в строке
    «Переписка» верхнего, — то есть ровно тот дефект, который ловит инвариант 2.
    """
    interaction_id = uuid.uuid4()
    occurred = datetime.now(UTC) - timedelta(days=days_ago)
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, body, record_class)"
        " values (%s, %s, %s, %s, 'in', %s, %s, 'observed')",
        (interaction_id, contour.tenant_id, client_id, channel, occurred, f"Тело {channel}"),
    )
    a_record(
        conn,
        contour,
        client_id=client_id,
        kind=CORRESPONDENCE_KIND,
        days_ago=days_ago,
        source_id=interaction_id,
    )
    return interaction_id


async def read_as(
    database: Database, person: Person, contour: Contour, window: Window | None = None
) -> ActivitySlice:
    """Срез глазами ``person`` — в транзакции ЕГО актора."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        asked = window if window is not None else await report_window(uow)
        return await activity(uow, asked)


async def records_seen_by(
    database: Database, person: Person, contour: Contour, window: Window
) -> int:
    """Сколько записей периода видит человек — НЕЗАВИСИМЫМ запросом.

    Второй оператор, а не сумма строк среза: сумма самой себя равна себе
    всегда, и узел на ней был бы тавтологией с видом проверки.
    """
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        cursor = await uow.execute(
            "select count(*) from public.history_event as e"
            " where e.occurred_at >= %(since)s::date"
            "   and e.occurred_at < (%(until)s::date + 1)",
            {"since": window.since, "until": window.until},
        )
        row = await cursor.fetchone()
        assert row is not None
        return int(row[0])


def a_wide_window() -> Window:
    """Период, накрывающий всё, что кладут узлы: три года назад — завтра."""
    today = date.today()
    return Window(since=today - timedelta(days=3 * 365), until=today + timedelta(days=1))


def kind_of(answer: ActivitySlice, kind: str) -> ActivityKindRow:
    (found,) = [row for row in answer.kinds if row.kind == kind]
    return found


def _three_of_eight(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> tuple[uuid.UUID, uuid.UUID]:
    """Контур, где менеджер видит СТРОГО меньше, чем есть.

    На его карточке — по одной записи каждого вида; на чужой — пять записей
    переписки. Числа подобраны так, что утечка меняет И сумму верхнего уровня,
    И состав нижнего.
    """
    mine = a_client_of(owner, contour, contour.manager.user_id, short_name="Моя")
    theirs = a_client_of(owner, contour, contour.admin.user_id, short_name="Чужая")
    for kind in sorted(FEED_SOURCE_KINDS - {CORRESPONDENCE_KIND}):
        a_record(owner, contour, client_id=mine, kind=kind)
    a_correspondence(owner, contour, client_id=mine, channel="email")
    for index in range(THEIRS):
        a_correspondence(owner, contour, client_id=theirs, channel=CHANNELS[index % 3])
    # Переписка ВНЕ периода. Без неё инвариант 2 не увидел бы собственного
    # дефекта: нижний уровень, посчитанный по таблице переписки мимо общего
    # скоупа, на контуре, где всё лежит внутри окна, сошёлся бы со строкой
    # «Переписка» и промолчал. Замер 2026-09-27 — проба срывом без этой строки
    # красит ДРУГОЙ узел (пустой период), то есть указывает не туда, куда чинить.
    a_correspondence(owner, contour, client_id=theirs, channel="email", days_ago=1500)
    return mine, theirs


# ---------------------------------------------------------------------------
# Форма моделей: два уровня, и запрещённых имён нет ни в одном
# ---------------------------------------------------------------------------


def test_the_slice_answers_with_two_levels_and_not_one_list() -> None:
    """Уровни — РАЗНЫЕ поля ответа. Один список сложил бы целое со своей частью."""
    assert set(ActivitySlice.model_fields) == {"kinds", "channels", "period"}
    assert set(ActivityKindRow.model_fields) == {"kind", "records"}
    assert set(ActivityChannelRow.model_fields) == {"channel", "records"}
    for model in (ActivitySlice, ActivityKindRow, ActivityChannelRow):
        assert not FORBIDDEN_NAMES & set(model.model_fields), model.__name__


def test_the_kind_of_correspondence_is_asked_of_the_server_and_not_assumed() -> None:
    """``CORRESPONDENCE_KIND`` — ЧЛЕН закрытого множества сервера, а не литерал рядом.

    Вид, выпавший из ``FEED_SOURCE_KINDS``, оставил бы нижний уровень пустым, а
    верхний — без строки: оба конца сломались бы молча и в разных местах.
    """
    assert CORRESPONDENCE_KIND in FEED_SOURCE_KINDS


def test_the_map_of_slices_knows_the_activity_and_scopes_it() -> None:
    """Срез приехал В КАРТУ тем же коммитом: рубеж скоупа читает её, а не память."""
    assert Slice.ACTIVITY in SLICES
    assert "join public.client" in SLICES[Slice.ACTIVITY]


# ---------------------------------------------------------------------------
# Строки: четыре вида ВСЕГДА, порядок объявлен
# ---------------------------------------------------------------------------


async def test_every_kind_is_a_row_even_with_a_zero(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Отсутствующая строка читалась бы как отсутствующий ВИД записи.

    Та же логика, что у пустой стадии среза «Воронка»: различие «за период
    такого не было» и «такого не бывает» обязано жить в ответе.
    """
    card = a_client_of(owner, domain, domain.admin.user_id, short_name="Пустая")
    a_record(owner, domain, client_id=card, kind="note")

    answer = await read_as(database, domain.admin, domain, a_wide_window())
    assert {row.kind for row in answer.kinds} == FEED_SOURCE_KINDS
    assert kind_of(answer, "note").records == 1
    assert kind_of(answer, "action").records == 0, "вид без записей обязан остаться СТРОКОЙ"


async def test_the_rows_come_in_the_declared_order(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Порядок объявлен — по убыванию числа, тай-брейк ключом.

    Порядок, о котором не сказано, читается как рейтинг; порядок, объявленный и
    проверенный, читается как порядок.
    """
    card = a_client_of(owner, domain, domain.admin.user_id, short_name="Порядок")
    for _ in range(3):
        a_record(owner, domain, client_id=card, kind="action")
    a_record(owner, domain, client_id=card, kind="agent_run")

    answer = await read_as(database, domain.admin, domain, a_wide_window())
    assert [row.records for row in answer.kinds] == sorted(
        (row.records for row in answer.kinds), reverse=True
    )
    assert answer.kinds[0].kind == "action"
    # Тай-брейк: два нуля идут ключом, а не как придётся.
    zeros = [row.kind for row in answer.kinds if row.records == 0]
    assert zeros == sorted(zeros)


# ---------------------------------------------------------------------------
# Два инварианта — УЗЛЫ
# ---------------------------------------------------------------------------


async def test_the_four_rows_sum_to_the_records_the_asker_sees(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Инвариант 1 на контуре, где видно СТРОГО меньше, чем есть.

    Срез, у которого сумма не сходится, прячет записи, и на экране это выглядит
    как более спокойный период.
    """
    _three_of_eight(owner, domain)
    window = a_wide_window()

    for person, expected in ((domain.manager, MINE + 1), (domain.admin, MINE + 1 + THEIRS)):
        answer = await read_as(database, person, domain, window)
        independently = await records_seen_by(database, person, domain, window)
        assert independently == expected, "сломана фикстура контура, а не инвариант"
        assert sum(row.records for row in answer.kinds) == independently, (
            f"сумма четырёх строк {sum(row.records for row in answer.kinds)} не равна "
            f"числу видимых записей периода {independently}: срез прячет записи, и "
            f"период выглядит спокойнее, чем был"
        )


async def test_the_channels_sum_to_the_row_of_correspondence(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Инвариант 2. Верен по построению — и именно поэтому под узлом (урок ``05-18``)."""
    _three_of_eight(owner, domain)
    window = a_wide_window()

    answer = await read_as(database, domain.admin, domain, window)
    assert (
        sum(row.records for row in answer.channels) == kind_of(answer, CORRESPONDENCE_KIND).records
    ), (
        f"сумма нижнего уровня {sum(row.records for row in answer.channels)} не равна "
        f"строке «Переписка» {kind_of(answer, CORRESPONDENCE_KIND).records}: часть "
        f"переписки потеряла адрес, и её канал не назван ничем"
    )
    assert {row.channel for row in answer.channels} == set(CHANNELS)


async def test_both_levels_are_counted_by_one_statement(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Один оператор, а не два.

    Два дали бы два снимка ленты, и инвариант 2 не сошёлся бы на границе
    периода: запись, приехавшая между ними, попала бы в один уровень и не попала
    в другой.
    """
    card = a_client_of(owner, domain, domain.admin.user_id, short_name="Один")
    a_correspondence(owner, domain, client_id=card, channel="email")

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id)
    async with database.unit_of_work(actor) as uow:
        recording = Recording(uow)
        await activity(recording, a_wide_window())  # type: ignore[arg-type]
    assert len(recording.calls) == 1, (
        f"срез сходил в базу {len(recording.calls)} раза: два снимка ленты дают "
        "два разных «сейчас», и сумма нижнего уровня перестаёт равняться строке «Переписка»"
    )


# ---------------------------------------------------------------------------
# Скоуп. ЗАМЕР про второй рубеж — в докстроке модуля
# ---------------------------------------------------------------------------


async def test_the_rows_count_only_what_the_asker_sees(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Менеджеру 4 записи, администратору 9 — и ни одного чужого канала.

    Узел утверждает СВОЙСТВО, а не доказывает механизм: у этой таблицы рубежей
    два (см. докстроку модуля), и он зелен, пока работает хотя бы один.
    """
    _three_of_eight(owner, domain)
    window = a_wide_window()

    boss = await read_as(database, domain.admin, domain, window)
    hand = await read_as(database, domain.manager, domain, window)
    assert kind_of(boss, CORRESPONDENCE_KIND).records == 1 + THEIRS
    assert kind_of(hand, CORRESPONDENCE_KIND).records == 1, (
        f"строка «Переписка» считает чужие записи: менеджеру видно "
        f"{kind_of(hand, CORRESPONDENCE_KIND).records} из {1 + THEIRS} — это объём контура (D-18)"
    )
    assert [row.channel for row in hand.channels] == ["email"], (
        f"нижний уровень называет каналы чужой переписки: {[r.channel for r in hand.channels]}"
    )


# ---------------------------------------------------------------------------
# Ручка
# ---------------------------------------------------------------------------


async def test_api_answers_the_slice_of_the_query_without_reshaping(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ — модель запроса: множества имён совпадают, обе границы периода в ответе."""
    card = a_client_of(owner, domain, domain.admin.user_id, short_name="Ручка")
    a_correspondence(owner, domain, client_id=card, channel="telegram")
    await login(client, domain.admin)

    answer = await client.get("/api/reports/activity")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == set(ActivitySlice.model_fields)
    assert set(body["period"]) == {"since", "until"}
    assert {row["kind"] for row in body["kinds"]} == FEED_SOURCE_KINDS
    assert all(set(row) == set(ActivityKindRow.model_fields) for row in body["kinds"])
    assert body["channels"] == [{"channel": "telegram", "records": 1}]


async def test_api_takes_the_period_it_is_given(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Названные границы едут в ответе: срез без них несравним со вторым таким же."""
    await login(client, domain.admin)
    answer = await client.get(
        "/api/reports/activity", params={"since": "2025-03-01", "until": "2025-03-31"}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["period"] == {"since": "2025-03-01", "until": "2025-03-31"}


async def test_api_an_empty_period_is_rows_of_zeros_and_not_a_refusal(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 2 Экрана 40 — это ``200`` с нулями, а не ``404``.

    «За период ничего не было» рисует экран, и рисует он это по нулям в ответе:
    отказ на границе унёс бы различие между «пусто» и «сломалось».
    """
    await login(client, domain.admin)
    answer = await client.get(
        "/api/reports/activity", params={"since": "2020-01-01", "until": "2020-01-31"}
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert [row["records"] for row in body["kinds"]] == [0, 0, 0, 0]
    assert body["channels"] == []


async def test_api_a_broken_date_is_422_and_not_500(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 5 Экрана 40: экран печатает существующий ``FIELD_ERROR_DATE``."""
    await login(client, domain.admin)
    answer = await client.get("/api/reports/activity", params={"until": "позавчера"})
    assert answer.status_code == 422, answer.text


async def test_api_refuses_without_the_right(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой, та же, что у «Воронки»."""
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)
    answer = await client.get("/api/reports/activity")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_api_an_inverted_period_is_refused_by_every_handle(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``IN-02``: перевёрнутый диапазон — ``400`` СЛОВОМ, а не ``200`` из нулей.

    До правки такой запрос отвечал ``200`` со строками-нулями и полем
    ``period``, которое экран печатает как «01.10.2026 — 01.09.2026», то есть
    утверждает период, которого не бывает. Диапазон проверял ФРОНТЕНД
    (``ReportsLayout``), сервер — нет: правило жило в одном месте из двух и
    правилом ПРОДУКТА не являлось.

    Узел спрашивает ВСЕ ручки, принимающие период, и выгрузку в их числе — она
    ходит мимо экрана, и именно на ней отсутствие серверной проверки видно без
    всяких гипотез.

    **Ручек ДВЕ, а не четыре** (правка 2026-09-28): «Воронка» стала снимком и
    периода не принимает ни чтением, ни выгрузкой, поэтому перевёрнутого
    диапазона у неё не бывает. Состав перечня утверждается против ПОДПИСЕЙ
    ручек соседним узлом (``test_report_funnel.py``), а не против памяти: ручка
    с периодом, не доехавшая сюда, краснеет там.

    Отказ ОТЛИЧАЕТСЯ от пустого периода, и это вторая половина: «за период
    ничего не было» остаётся ``200`` с нулями (соседний узел), иначе состояние
    2 Экрана 40 стало бы недостижимым.

    Проба срывом: снять проверку из ``report_window`` — краснеет каждая из
    обеих ручек ответом ``200``.
    """
    await login(client, domain.admin)
    inverted = {"since": "2026-10-01", "until": "2026-09-01"}

    # Исходы СОБИРАЮТСЯ, а не проверяются по одному: отказ, названный разными
    # словами на двух ручках, обязан быть виден целиком, а не по первому.
    paths = (
        "/api/reports/activity",
        "/api/reports/activity/export",
    )
    answers = {path: await client.get(path, params=inverted) for path in paths}
    not_refused = {
        path: answer.status_code for path, answer in answers.items() if answer.status_code != 400
    }
    assert not not_refused, (
        f"перевёрнутый диапазон принят: {not_refused}. Ручка, ответившая 200, печатает "
        f"«01.10.2026 — 01.09.2026» периодом, которого не бывает; выгрузка при этом "
        f"ходит МИМО экрана, где единственная проверка и жила"
    )
    wrong_words = {
        path: answer.json()["detail"]
        for path, answer in answers.items()
        if answer.json()["detail"] != INVERTED_WINDOW_DETAIL
    }
    assert not wrong_words, f"отказ назван разными словами на разных ручках: {wrong_words}"

    # Границы спрашивающего обратно не печатаются: он их и набрал.
    assert "2026-10-01" not in INVERTED_WINDOW_DETAIL
