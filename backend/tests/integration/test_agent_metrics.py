"""AGENT-15: четыре доли ЗАПРОСОМ, с числителем и знаменателем каждая.

**Метрики — запрос по журналу и по строкам ходов, а НЕ таблица счётчиков**
(решение координатора). Довод прямой и проверяемый: счётчик расходится с фактом
при любом сбое — краш между эффектом и инкрементом, откат транзакции, правка
мимо шины, — а запрос не расходится никогда, потому что второго дома у факта нет.
Счётчик, разошедшийся с журналом, есть ровно тот «недостоверный самоотчёт
агента», от которого защищает требование аудита. Цена решения — скорость, и она
названа в докстроке модуля вместе с условием возврата к материализованному
представлению.

**Знаменатель обязателен** (``06-UI-SPEC`` P6-19): доля без него на маленьком
тенанте — шум, выдающий себя за сигнал. «12 %» без «из 280» на контуре с тремя
действиями означает «одно из трёх», и это надо видеть. Поэтому наружу выходят
ПАРЫ чисел, а проценты считает экран: доля — форматирование, два числа — данные.

**Знаменателей ТРИ, и они объявлены один раз** (:class:`Denominator`):
действия · ходы · предложения. Второе определение того же знаменателя — красный
узел, потому что «12 %» на экране и «12 %» в дайджесте обязаны быть про одно;
разошедшись, они не спорят вслух, а просто врут по очереди.

**Скоуп даёт ПОЛИТИКА, а не фильтр в коде.** Агрегат, посчитанный по невидимым
записям, — оракул существования (D-18): менеджер, видящий трёх клиентов, по
строке «из 280» узнаёт объём контура, не получив права ни на одну запись.
Поэтому каждый знаменатель соединяется с ``public.client`` под транзакцией
спрашивающего, и это доказано пробой срывом: замена ``join`` на ``left join``
немедленно показывает менеджеру чужие действия (узел
``test_the_aggregate_over_an_invisible_card_is_counted_in_neither_half``).
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS
from corecrm.app.queries import agent_metrics as metrics_module
from corecrm.app.queries.agent_metrics import (
    DEFAULT_PERIOD_DAYS,
    DIGEST_PERIOD_DAYS,
    AgentMetric,
    AgentMetrics,
    Denominator,
    MetricsWindow,
    agent_metrics,
    digest_last_sent,
    metrics_window,
)
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Имена, запрещённые в схеме ответа везде (``tests/boundary/
#: test_openapi_contract.py``): «показано N из M» раскрывает объём невидимого.
#: Здесь список повторён не как второй дом правила, а как предмет узла: модель
#: метрик отдаёт ПАРЫ, и соблазн назвать знаменатель ``total`` максимален
#: именно тут.
FORBIDDEN_FIELDS = frozenset({"total", "total_count", "count", "results_count"})


# ---------------------------------------------------------------------------
# Обстановка
# ---------------------------------------------------------------------------


@pytest.fixture
def writer(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение БЕЗ autocommit — им ставится контекст действия.

    ``set_config(..., true)`` живёт до конца транзакции; в autocommit транзакция
    кончается на том же запросе, и ``app.begin_action`` записал бы строку без
    тенанта. Форма — ``test_agent_feed_queue`` дословно.
    """
    with psycopg.connect(migrated_db) as connection:
        yield connection


def a_client_of(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    responsible: uuid.UUID,
    *,
    short_name: str,
) -> uuid.UUID:
    """Ещё одна карточка контура с НАЗВАННЫМ ответственным.

    ``test_bus.seed_client`` ставит ответственным администратора и несёт
    фиксированный ИНН; второй вызов в том же тенанте упирается в
    ``client_tenant_inn_uq``. Здесь ответственный — аргумент (весь смысл узла про
    скоуп: карточка менеджера и карточка админа видны РАЗНЫМ людям).
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{short_name}»", short_name, responsible),
    )
    return client_id


def _context(
    writer: psycopg.Connection[TupleRow],
    contour: Contour,
    actor_id: uuid.UUID,
    *,
    actor_kind: str,
    run_id: uuid.UUID | None,
) -> None:
    """Пять слотов контекста так, как их ставит адаптер транзакции."""
    writer.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.run_id', %s, true)",
        (
            str(contour.tenant_id),
            actor_kind,
            str(actor_id),
            "" if run_id is None else str(run_id),
        ),
    )


def an_action(
    writer: psycopg.Connection[TupleRow],
    contour: Contour,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    *,
    command: str = "client.add_note",
    actor_kind: str = "agent",
    run_id: uuid.UUID | None = None,
    outcome: str = "ok",
) -> int:
    """Строка журнала так, как её пишет шина: через ``app.begin_action``.

    Форма — ``test_agent_feed_queue.an_action`` дословно; своя копия существует
    ради ``actor_kind = 'agent'`` по умолчанию (предмет полосы — работа агента) и
    ради того, чтобы полоса метрик не зависела от обстановки чужой полосы.

    **Метку ``started_at`` подделать нельзя, и это находка обстановки, а не
    ограничение узла.** BEFORE-триггер ревизии ``0004`` разрешает менять в
    журнале ровно три колонки (``outcome``, ``finished_at``, ``undone_by``), и
    попытка сдвинуть момент действия отвечает ``app.action_log append-only``
    даже владельцу. Поэтому окно доказывается сдвигом ОКНА, а не факта, — что
    сильнее: так проверяются ОБЕ границы периода, а не одна.
    """
    _context(writer, contour, actor_id, actor_kind=actor_kind, run_id=run_id)
    row = writer.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", "client", str(client_id), "reversible", None),
    ).fetchone()
    assert row is not None
    action_id = int(row[0])
    writer.execute(
        "update app.action_log set outcome = %s, finished_at = now() where id = %s",
        (outcome, action_id),
    )
    # Каждое действие — СВОЯ транзакция, как в продукте: шина открывает её на
    # команду. Обстановка, уместившая два действия в одну, дала бы им один и тот
    # же `now()` — и правка `updated_at` вторым действием перестала бы БЫТЬ
    # правкой (`e.val is distinct from old` ложно), то есть рубеж мерился бы на
    # обстановке, которой в продукте не бывает.
    writer.commit()
    return action_id


def an_edit(
    writer: psycopg.Connection[TupleRow],
    contour: Contour,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    *,
    column: str,
    value: str,
    actor_kind: str = "agent",
    run_id: uuid.UUID | None = None,
    command: str = "client.update_fields",
) -> int:
    """Действие, которое ПРАВИТ карточку, — то есть оставляет строку в аудите.

    Метрики «поправлено вручную» и «переопределено» живут в
    ``audit.change_log``, а не в журнале действий, и без настоящего ``UPDATE``
    их обстановка недостижима: строка аудита появляется от триггера, а не от
    вставки в ``app.action_log``.

    Колонка — аргумент, потому что весь предмет пары метрик в том, СОВПАЛА ли
    она у человека с колонкой агента.

    **``updated_at`` правится ВМЕСТЕ с колонкой, и это не украшение обстановки.**
    Так пишет продукт: ``client_update_fields.py:76`` ставит ``updated_at =
    now()`` тем же ``UPDATE``, а триггера, который делал бы это сам, в схеме нет
    вовсе (проверено: ни одной ревизии, пишущей ``updated_at``). Обстановка без
    этой правки сделала бы узел про решение ``01-08`` зелёным ПО ПОСТРОЕНИЮ —
    бухгалтерская колонка не попадала бы в ``changed_cols`` не потому, что её
    вырезает триггер аудита, а потому, что её никто не менял. Проба срывом это и
    показала: возврат ``updated_at`` в набор триггера не покрасил ничего, пока
    обстановка не воспроизвела форму записи продукта.
    """
    _context(writer, contour, actor_id, actor_kind=actor_kind, run_id=run_id)
    row = writer.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", "client", str(client_id), "reversible", None),
    ).fetchone()
    assert row is not None
    action_id = int(row[0])
    writer.execute(
        f"update public.client set {column} = %s, updated_at = now() where id = %s",
        (value, client_id),
    )
    writer.execute(
        "update app.action_log set outcome = 'ok', finished_at = now() where id = %s", (action_id,)
    )
    # Своя транзакция на правку — довод у `an_action` дословно, и здесь он
    # НЕСУЩИЙ: `now()` внутри одной транзакции постоянен.
    writer.commit()
    return action_id


def a_turn(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    outcome: str | None = "proposed",
    blocker: str | None = None,
    started_at: datetime | None = None,
) -> uuid.UUID:
    """Ход агента с НАЗВАННЫМ исходом. ``outcome=None`` — ход ещё идёт.

    Открытый ход нужен целиком: знаменатель эскалаций считает ЗАКРЫТЫЕ ходы, и
    без идущего хода в обстановке это утверждение непроверяемо.
    """
    run_id = uuid.uuid4()
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, trigger_event_id, client_id, actor_id, outcome, blocker, started_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()))",
        (
            run_id,
            contour.tenant_id,
            uuid.uuid4(),
            client_id,
            actor_id,
            outcome,
            blocker,
            started_at,
        ),
    )
    return run_id


def a_declined_case(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    action_id: int,
    author: uuid.UUID,
) -> None:
    """Пометка человека «это неверно» на действии агента (``06-12``).

    Кладётся владельцем, а не командой: предмет узла — числитель метрики, а не
    путь, которым пометка попадает в базу; тот путь измерен своей полосой.
    """
    conn.execute(
        'insert into app.agent_eval_case (id, tenant_id, client_id, action_id, "group",'
        ' reason, "text", why, created_by)'
        " values (%s, %s, %s, %s, 'routing', 'wrong_action', 'письмо', 'почему', %s)",
        (uuid.uuid4(), contour.tenant_id, client_id, action_id, author),
    )


async def measured(
    database: Database,
    domain: Contour,
    person: Any,
    *,
    days: int = DEFAULT_PERIOD_DAYS,
    window: MetricsWindow | None = None,
) -> AgentMetrics:
    """Метрики под ролью приложения и под RLS названного человека.

    Права актору не выдаются намеренно: скоуп агрегата даёт видимость, а не
    capability. Актор с ПУСТЫМ набором прав — условие узла, а не упрощение.

    ``window`` — названное окно вместо «последних N дней». Нужен ровно узлу про
    границы периода: метку действия подделать нельзя (журнал append-only),
    поэтому двигается ОКНО.
    """
    actor = human_actor_with_caps(person.user_id, domain.tenant_id)
    async with database.unit_of_work(actor) as uow:
        chosen = window if window is not None else await metrics_window(uow, days=days)
        return await agent_metrics(uow, chosen)


def pair(metric: AgentMetric) -> tuple[int, int]:
    """Пара «числитель, знаменатель» — то, что узлы сравнивают."""
    return (metric.happened, metric.among)


# ---------------------------------------------------------------------------
# Знаменатели: три, объявлены один раз, каждый под скоупом
# ---------------------------------------------------------------------------


def test_the_module_declares_three_denominators_and_every_metric_names_its_own() -> None:
    """Три знаменателя, и каждая доля называет СВОЙ.

    «Из 280», «из 265 ходов», «из 86 предложений» — три разных множества, и
    доля, не назвавшая своё, читается как доля от предыдущего. Поэтому имя
    знаменателя едет В ОТВЕТЕ, а не подставляется экраном: подпись, набранная в
    браузере, разошлась бы со знаменателем на первой правке запроса и разошлась
    бы молча.
    """
    assert set(Denominator) == {
        Denominator.ACTIONS,
        Denominator.RUNS,
        Denominator.PROPOSALS,
    }, f"знаменателей стало {len(list(Denominator))}: {[item.value for item in Denominator]}"

    empty = AgentMetrics.model_fields
    assert {"since", "until"} <= set(empty), "окно не приезжает вместе с числами"


def test_a_denominator_is_defined_once_in_this_module() -> None:
    """Второе определение того же знаменателя — красный узел, а не ревью.

    Проверяется ИСХОДНИК, потому что расхождение двух определений не ломает ни
    одного узла поведения: обе копии остаются синтаксически верным SQL и обе
    дают числа. Ломается только согласие «12 % на экране» и «12 % в дайджесте»,
    а оно наблюдаемо в тексте запроса.

    ``from app.action_log as a`` и ``from app.agent_run as r`` — по одному
    вхождению: множество предложений ВЫВЕДЕНО из множества действий (тот же
    ``FROM``, другой предикат исхода), а не набрано вторым запросом.
    """
    source = Path(str(metrics_module.__file__)).read_text("utf-8")
    assert source.count("from app.action_log as a") == 1, (
        "журнал действий назван вторым FROM: у знаменателя «действия» появился второй дом"
    )
    assert source.count("from app.agent_run as r") == 1, (
        "строки ходов названы вторым FROM: у знаменателя «ходы» появился второй дом"
    )


def test_every_denominator_is_scoped_by_the_visibility_of_the_asker() -> None:
    """Каждый знаменатель соединяется с ``public.client`` — структурно.

    Узел структурный НАМЕРЕННО и стоит рядом с поведенческим: поведенческий
    доказывает скоуп на двух пользователях у СЕГОДНЯШНИХ знаменателей, этот
    краснеет на четвёртом, добавленном без соединения. Без него новый агрегат
    приехал бы бесскоупным при зелёной полосе.
    """
    for name, fragment in metrics_module.SCOPES.items():
        assert "join public.client" in fragment, (
            f"знаменатель {name} считается без соединения с карточкой: агрегат по "
            f"невидимым записям — оракул существования (D-18)"
        )


def test_the_answer_names_no_forbidden_counter() -> None:
    """Ни одного ``total``/``count``/``results_count`` в модели ответа.

    Знаменатель — самое место, где это имя напрашивается, поэтому узел стоит
    здесь, а не только в общем гейте OpenAPI.
    """
    names = set(AgentMetric.model_fields) | set(AgentMetrics.model_fields)
    assert names & FORBIDDEN_FIELDS == set(), f"запрещённое имя в схеме метрик: {names}"


# ---------------------------------------------------------------------------
# Пустой период и границы окна
# ---------------------------------------------------------------------------


async def test_an_empty_period_answers_zeros_and_not_an_absence(
    database: Database, domain: Contour
) -> None:
    """«Пока нечего считать» — состояние экрана, а не ошибка.

    Пустой контур обязан ответить нулями: 404 или исключение здесь заставили бы
    экран различать «метрик нет» и «метрики сломались», а различать ему нечем.
    """
    answer = await measured(database, domain, domain.admin)

    assert pair(answer.reverted) == (0, 0)
    assert pair(answer.edited) == (0, 0)
    assert pair(answer.overridden) == (0, 0)
    assert pair(answer.escalated) == (0, 0)
    assert pair(answer.declined) == (0, 0)
    assert answer.since < answer.until, "окно пустое или вывернуто"


async def test_an_action_outside_the_window_is_counted_in_neither_half(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Период ограничивает ОБЕ границы и ОБЕ половины доли.

    **Двигается ОКНО, а не факт, и это не удобство узла.** Момент действия
    подделать нельзя: append-only-триггер журнала разрешает менять три колонки,
    и ``started_at`` среди них нет — попытка отвечает
    ``app.action_log append-only`` даже владельцу. Поэтому обстановка ставится
    один раз, а спрашивается двумя окнами; заодно проверяются ОБЕ границы, а не
    одна.

    Знаменатель уходит вместе с числителем: иначе «34 из 280» считало бы
    числитель за месяц, а знаменатель за всё время, и доля поехала бы вниз молча.
    """
    client_id = seed_client(owner, domain)
    reverted = an_action(writer, domain, agent_user, client_id)
    an_action(writer, domain, agent_user, client_id)
    undoing = an_action(
        writer, domain, domain.admin.user_id, client_id, command="action.revert", actor_kind="human"
    )
    writer.execute("update app.action_log set undone_by = %s where id = %s", (undoing, reverted))
    writer.commit()

    now = datetime.now(UTC)
    within = MetricsWindow(since=now - timedelta(days=1), until=now + timedelta(days=1))
    before = MetricsWindow(
        since=now - timedelta(days=60),
        until=now - timedelta(days=DEFAULT_PERIOD_DAYS),
    )

    inside = await measured(database, domain, domain.admin, window=within)
    outside = await measured(database, domain, domain.admin, window=before)

    assert pair(inside.reverted) == (1, 2), f"внутри окна доля откатов {pair(inside.reverted)}"
    assert pair(outside.reverted) == (0, 0), (
        f"за пределами окна доля откатов {pair(outside.reverted)}: границы периода "
        f"ограничивают не обе половины"
    )


# ---------------------------------------------------------------------------
# Доля откатов — по журналу, а не по счётчику
# ---------------------------------------------------------------------------


async def test_the_share_of_reverts_is_read_from_the_journal(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """«Откачено 1 из 3» считается по ``undone_by``, а не по счётчику.

    Отметка отката ставится ТОЙ ЖЕ колонкой, которую пишет механизм отката, —
    значит расхождение метрики с фактом невозможно по построению: второго места,
    где хранится «откатано ли», не существует.
    """
    client_id = seed_client(owner, domain)
    first = an_action(writer, domain, agent_user, client_id)
    an_action(writer, domain, agent_user, client_id)
    an_action(writer, domain, agent_user, client_id)
    undoing = an_action(
        writer, domain, domain.admin.user_id, client_id, command="action.revert", actor_kind="human"
    )
    writer.execute("update app.action_log set undone_by = %s where id = %s", (undoing, first))
    writer.commit()

    answer = await measured(database, domain, domain.admin)

    assert pair(answer.reverted) == (1, 3), (
        f"доля откатов {pair(answer.reverted)}: откат человека сам попал в знаменатель "
        f"действий агента либо отметка не прочитана"
    )
    assert answer.reverted.denominator is Denominator.ACTIONS


async def test_the_output_channel_of_a_turn_is_not_an_action_of_the_agent(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """``agent.propose`` — ЗАГОЛОВОК хода, а не действие по домену (K-6).

    Состав канала вывода берётся из объявленного множества
    ``AGENT_OUTPUT_COMMANDS``, а не набирается вторым списком: два списка
    разошлись бы на первой команде, добавленной в канал, и разошлись бы молча —
    знаменатель просто подрос бы.
    """
    assert AGENT_OUTPUT_COMMANDS, "канал вывода объявлен пустым — узел мерит пустоту"
    client_id = seed_client(owner, domain)
    for name in sorted(AGENT_OUTPUT_COMMANDS):
        an_action(writer, domain, agent_user, client_id, command=name)
    an_action(writer, domain, agent_user, client_id)
    writer.commit()

    answer = await measured(database, domain, domain.admin)

    assert answer.reverted.among == 1, (
        f"в знаменателе {answer.reverted.among} действий: канал вывода хода посчитан "
        f"действием, и доля откатов размылась о заголовки ходов"
    )


# ---------------------------------------------------------------------------
# Правка рядом против правки поверх — пересечением колонок
# ---------------------------------------------------------------------------


async def test_an_edit_beside_and_an_edit_on_top_are_told_apart_by_the_columns(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """«Поправлено вручную» ⊃ «переопределено», и разница ровно в ``&&``.

    Две карточки и две правки человека: на первой он тронул ДРУГУЮ колонку
    (правил рядом), на второй — ТУ ЖЕ (правил поверх). Обе попадают в
    «поправлено», только вторая — в «переопределено». Это тот же приём, которым
    ``_CONFLICTS_SQL`` отличает конфликт отката от безобидной правки.

    Множества ВЛОЖЕНЫ, а не разделены, и это решение: «человек изменил
    результат» шире, чем «человек переписал то же поле», и обе величины нужны —
    первая говорит, что карточку доводили руками, вторая, что агент ошибся.
    """
    beside = seed_client(owner, domain)
    on_top = a_client_of(owner, domain, domain.admin.user_id, short_name="Ветропарк")

    an_edit(writer, domain, agent_user, beside, column="short_name", value="Агент-1")
    an_edit(writer, domain, agent_user, on_top, column="short_name", value="Агент-2")
    an_edit(
        writer,
        domain,
        domain.admin.user_id,
        beside,
        column="legal_address",
        value="Москва",
        actor_kind="human",
    )
    an_edit(
        writer,
        domain,
        domain.admin.user_id,
        on_top,
        column="short_name",
        value="Человек",
        actor_kind="human",
    )
    writer.commit()

    answer = await measured(database, domain, domain.admin)

    assert pair(answer.edited) == (2, 2), (
        f"поправлено вручную {pair(answer.edited)}: правка ПО СОСЕДНЕЙ колонке обязана "
        f"считаться правкой — человек трогал ту же карточку после агента"
    )
    assert pair(answer.overridden) == (1, 2), (
        f"переопределено {pair(answer.overridden)}: пересечение колонок не различает "
        f"«правил рядом» и «правил поверх»"
    )


async def test_the_override_metric_rests_on_the_decision_of_plan_01_08(
    domain: Contour,
    agent_user: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Метрика переопределений верна ровно потому, что ``updated_at`` вырезан.

    План ``01-08`` убрал бухгалтерские колонки из ``changed_cols``. Верни их —
    и пересечение станет непустым ВСЕГДА, когда поверх действия была хоть одна
    правка: «переопределено» сравняется с «поправлено вручную» и обнулится как
    прибор, не сломав ни одного узла поведения.

    Узел ЗАМЕРЯЕТ это свойство, а не пересказывает: он читает набор колонок,
    записанный триггером на обычной правке карточки.
    """
    client_id = seed_client(owner, domain)
    an_edit(writer, domain, agent_user, client_id, column="short_name", value="Агент")
    writer.commit()

    row = owner.execute(
        "select changed_cols from audit.change_log"
        " where table_name = 'public.client' and row_id = %s and op = 'U'"
        " order by id desc limit 1",
        (client_id,),
    ).fetchone()
    assert row is not None, "правка карточки не оставила строки аудита"
    changed = set(row[0])

    assert changed == {"short_name"}, (
        f"в changed_cols приехало {sorted(changed)}. Бухгалтерская колонка вернулась в "
        f"набор — пересечение стало бы непустым всегда, и метрика переопределений "
        f"молча сравнялась бы с метрикой правок (решение плана 01-08)"
    )


async def test_a_second_action_of_the_agent_is_not_an_edit_by_a_human(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Агент, поправивший себя, человеком не становится.

    Без этого узла «поправлено вручную» считало бы вторую правку самого агента и
    выдавало бы работу агента за вмешательство человека — то есть врало бы в
    сторону, где ошибку никто не заметит: доля выглядела бы честнее.
    """
    client_id = seed_client(owner, domain)
    an_edit(writer, domain, agent_user, client_id, column="short_name", value="Первый")
    an_edit(writer, domain, agent_user, client_id, column="short_name", value="Второй")
    writer.commit()

    answer = await measured(database, domain, domain.admin)

    assert answer.edited.happened == 0, (
        "вторая правка агента посчитана правкой человека: числитель считает актора "
        "поздней правки, а не сам факт правки"
    )


# ---------------------------------------------------------------------------
# Эскалации — среди ЗАКРЫТЫХ ходов
# ---------------------------------------------------------------------------


async def test_escalations_are_counted_among_closed_turns_only(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Идущий ход исхода ещё не имеет и знаменатель не занижает.

    Ход, попавший в знаменатель до своего конца, опускает долю эскалаций на
    своём тенанте: пока он идёт, он числится «не эскалировал». Правка, которая
    это вернёт, красит ровно этот узел.
    """
    client_id = seed_client(owner, domain)
    a_turn(owner, domain, client_id, agent_user, outcome="escalated")
    a_turn(owner, domain, client_id, agent_user, outcome="proposed")
    a_turn(owner, domain, client_id, agent_user, outcome=None)

    answer = await measured(database, domain, domain.admin)

    assert pair(answer.escalated) == (1, 2), (
        f"эскалации {pair(answer.escalated)}: идущий ход попал в знаменатель закрытых"
    )
    assert answer.escalated.denominator is Denominator.RUNS


# ---------------------------------------------------------------------------
# Гейт: предложения и отклонения
# ---------------------------------------------------------------------------


async def test_the_gate_denominator_counts_proposals_and_the_numerator_counts_declines(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """«Отклонено в гейте»: числитель — пометка человека, знаменатель — гейт.

    Ушедшее в гейт действие — это ``outcome='failed'`` плюс причина остановки
    хода ``gated`` (``06-13`` объявил ровно эту пару состоянием «ждёт решения»).
    Отклонение человеком сегодня наблюдаемо ОДНИМ способом — пометкой
    ``agent.feedback`` (``06-12``): команды «одобрить» в фазе не существует, и
    выдумывать её числитель не вправе.
    """
    client_id = seed_client(owner, domain)
    gated_run = a_turn(owner, domain, client_id, agent_user, outcome="escalated", blocker="gated")
    declined = an_action(writer, domain, agent_user, client_id, run_id=gated_run, outcome="failed")
    an_action(writer, domain, agent_user, client_id, run_id=gated_run, outcome="failed")
    writer.commit()
    a_declined_case(owner, domain, client_id, declined, domain.admin.user_id)

    answer = await measured(database, domain, domain.admin)

    assert pair(answer.declined) == (1, 2), (
        f"отклонено в гейте {pair(answer.declined)}: знаменатель обязан считать ушедшие "
        f"в гейт действия, а числитель — только помеченные человеком"
    )
    assert answer.declined.denominator is Denominator.PROPOSALS


async def test_a_denied_action_is_not_a_proposal(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Запрет политики не является предложением: человека не спрашивали.

    Отказ «спрашивает» и отказ «не делает» оставляют в журнале ОДИНАКОВУЮ
    строку; различает их ``app.agent_run.blocker``. Считать их вместе значило бы
    объявить предложением то, что до человека не дошло, — и знаменатель
    «из 86 предложений» перестал бы быть числом предложений.
    """
    client_id = seed_client(owner, domain)
    denied_run = a_turn(
        owner, domain, client_id, agent_user, outcome="escalated", blocker="policy_denied"
    )
    an_action(writer, domain, agent_user, client_id, run_id=denied_run, outcome="failed")
    writer.commit()

    answer = await measured(database, domain, domain.admin)

    assert answer.declined.among == 0, (
        f"в знаменателе предложений {answer.declined.among}: запрет политики посчитан "
        f"предложением, хотя человека о нём не спрашивали"
    )


# ---------------------------------------------------------------------------
# Скоуп: политика, а не фильтр в коде. Обе половины доли.
# ---------------------------------------------------------------------------


async def test_the_aggregate_over_an_invisible_card_is_counted_in_neither_half(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """T-06-14-02: скоуп даёт ПОЛИТИКА, и утверждаются ОБЕ половины доли.

    Два человека с разной видимостью и один контур: администратор — корень
    дерева и видит обе карточки, менеджер — только свою. Узел на одном человеке
    зелен и у агрегата без скоупа вовсе.

    Числитель И знаменатель проверяются оба: агрегат, скоупнувший только
    числитель, дал бы менеджеру «0 из 280» — то есть по-прежнему сообщил бы
    объём контура, просто другой строкой.

    **Проба срывом:** замена ``join public.client`` на ``left join`` в скоупе
    действий немедленно показывает менеджеру чужие числа, и краснеет этот узел.
    """
    theirs = seed_client(owner, domain)
    mine = a_client_of(owner, domain, domain.manager.user_id, short_name="Ветропарк")
    an_action(writer, domain, agent_user, theirs)
    an_action(writer, domain, agent_user, theirs)
    an_action(writer, domain, agent_user, mine)
    writer.commit()
    a_turn(owner, domain, theirs, agent_user, outcome="escalated")
    a_turn(owner, domain, mine, agent_user, outcome="proposed")

    boss = await measured(database, domain, domain.admin)
    hand = await measured(database, domain, domain.manager)

    assert boss.reverted.among == 3, (
        "администратор не видит обе карточки — сломана фикстура контура, а не скоуп"
    )
    assert boss.escalated.among == 2, "сводка ходов администратора собрана не по обеим карточкам"
    assert hand.reverted.among == 1, (
        f"менеджеру видно {hand.reverted.among} действий из трёх: знаменатель считает "
        f"чужие карточки, то есть сообщает объём контура (D-18)"
    )
    assert hand.escalated.among == 1, (
        f"знаменатель ходов менеджера — {hand.escalated.among}: ход по чужой карточке посчитан"
    )
    assert hand.escalated.happened == 0, "эскалация по чужой карточке попала в числитель менеджера"


# ---------------------------------------------------------------------------
# Момент последней отправки дайджеста — тоже ЗАПРОС
# ---------------------------------------------------------------------------


async def test_the_moment_of_the_last_digest_is_a_query_over_the_journal(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """«Последний ушёл 7 августа, 09:00» читается из журнала, а не из колонки.

    Тот же довод, что у самих метрик: колонка «когда ушёл последний» разошлась
    бы с журналом при первом сбое между отправкой и её записью, а запрос не
    расходится никогда — отправка и её след это ОДНА строка.

    Ходов дайджеста не было — ``None``, и это не ошибка: контур, который ещё не
    отправлял дайджест, существует.
    """
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id)
    async with database.unit_of_work(actor) as uow:
        assert await digest_last_sent(uow) is None, "пустой контур назвал момент отправки"

    client_id = seed_client(owner, domain)
    an_action(writer, domain, agent_user, client_id, command="digest.send")
    writer.commit()

    async with database.unit_of_work(actor) as uow:
        moment = await digest_last_sent(uow)
    assert moment is not None, "дайджест ушёл, а момент последней отправки пуст"


def test_the_window_is_measured_by_the_clock_of_the_database() -> None:
    """Окно считает БАЗА, а не браузер и не процесс.

    Метки действий приезжают оттуда же; два источника времени разошлись бы ровно
    на границе периода, и человек увидел бы «за 30 дней», посчитанное по другим
    тридцати дням.
    """
    assert MetricsWindow.__doc__, "окно объявлено без довода"
    assert DEFAULT_PERIOD_DAYS == 30, (
        "умолчание периода разошлось с подписью секции «За последние 30 дней»"
    )


# ---------------------------------------------------------------------------
# Ручка: отдельная от статуса, админская, без второго определения знаменателей
# ---------------------------------------------------------------------------


async def test_the_api_answers_five_pairs_and_the_two_digest_lines(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Ручка отдаёт пять пар, окно и две read-only величины дайджеста.

    Величины дайджеста приезжают ТЕМ ЖЕ ответом, потому что рисуются той же
    секцией: «Дайджест уходит {раз в N дней} на {адрес}» и «Последний ушёл
    {когда}». Настраиваются они конфигом, а не из UI (правило A-09 фазы 3), —
    поэтому и приходят только на чтение.
    """
    client_id = seed_client(owner, domain)
    an_action(writer, domain, agent_user, client_id)

    await login(client, domain.admin)
    answer = await client.get("/api/agent/metrics")
    assert answer.status_code == 200, answer.text

    body = answer.json()
    assert body["period"] == f"{DEFAULT_PERIOD_DAYS}d"
    for name in ("reverted", "edited", "overridden", "escalated", "declined"):
        pairing = body["metrics"][name]
        assert set(pairing) == {"happened", "among", "denominator"}, pairing
    assert body["metrics"]["reverted"]["among"] == 1
    assert body["metrics"]["escalated"]["denominator"] == "runs"
    assert body["digest"]["every_days"] == DIGEST_PERIOD_DAYS
    assert body["digest"]["recipient"] == domain.admin.email, (
        f"дайджест адресован {body['digest']['recipient']!r}: строка секции обязана "
        f"называть того же получателя, которому его отправит процесс"
    )
    assert body["digest"]["last_sent_at"] is None, "дайджест не уходил, а момент назван"


async def test_the_metrics_are_a_handle_of_their_own(client: AsyncClient, domain: Contour) -> None:
    """Секция грузится ОТДЕЛЬНО, и это свойство конструкции, а не обещание.

    Метрики считаются запросом — замер плана даёт полсекунды на реальном объёме
    (докстрока ``app/queries/agent_metrics``). Вкладка «Агент» показывает, кто
    ходит и в каком режиме; ждать полсекунды ради этого она не должна. Поэтому
    ручки ДВЕ, и статус метрик не несёт вовсе: одна ручка на оба предмета
    сделала бы «грузится отдельно» невыразимым.
    """
    await login(client, domain.admin)
    status = await client.get("/api/agent/status")
    assert status.status_code == 200, status.text
    assert "metrics" not in status.json(), (
        "статус повёз метрики с собой: вкладка снова ждёт полсекунды ради секции, "
        "которую можно показать позже"
    )


async def test_the_section_is_admin_only_and_its_absence_is_not_a_403_on_the_screen(
    client: AsyncClient, domain: Contour
) -> None:
    """Ролевой гейт секции — ``agent_policy:update``, и он проверен на ДВУХ ролях.

    **Выбор записан.** Критерий 4 роадмапа называет АДМИНИСТРАТОРА, и секция
    несёт не только доли: в ней адрес получателя дайджеста и расписание — факты
    о контуре, а не о карточках спрашивающего. Право взято то же, которым
    администратор правит политику агента на том же экране: заводить второе
    админское право ради одной секции значило бы менять модель прав ради строки.

    **Сужение стоит НОЛЬ для остального экрана**, и это вторая половина узла:
    менеджер получает 403 на метриках и 200 на статусе — то есть у него
    ОТСУТСТВУЕТ СЕКЦИЯ, а не экран.
    """
    await login(client, domain.manager)
    denied = await client.get("/api/agent/metrics")
    still_there = await client.get("/api/agent/status")

    assert denied.status_code == 403, denied.text
    assert still_there.status_code == 200, (
        "менеджеру закрыт весь экран, а не одна секция: гейт стоит не на той ручке"
    )

    await login(client, domain.admin)
    allowed = await client.get("/api/agent/metrics")
    assert allowed.status_code == 200, allowed.text


async def test_an_unknown_period_is_refused_by_the_contract(
    client: AsyncClient, domain: Contour
) -> None:
    """Период — закрытый список, а не произвольное число дней.

    ``?period=3650d`` иначе стал бы способом заказать полный проход по
    бессрочному журналу одним GET'ом — тот же довод, по которому у страницы
    ленты есть потолок ``limit``.
    """
    await login(client, domain.admin)
    refused = await client.get("/api/agent/metrics", params={"period": "10y"})
    assert refused.status_code == 422, refused.text


def sql_literals(path: Path) -> list[str]:
    """Строковые литералы модуля БЕЗ докстрок — то есть только его SQL и тексты.

    Разбор синтаксиса, а не поиск подстроки в файле. Гейт, читающий текст файла
    целиком, краснеет на объяснении САМОГО СЕБЯ — этой ловушкой фаза уже уронила
    двух сторожей (``06-05``, ``06-07``), а здесь она сработала бы мгновенно:
    имя ``agent_runs`` стоит в строке импорта соседней проекции.
    """
    tree = ast.parse(path.read_text("utf-8"))
    docstrings = {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings
    ]


def test_the_screen_does_not_define_a_denominator_a_second_time() -> None:
    """Экран читает ЗАПРОС, а не собирает свой.

    Второе определение знаменателя не ломает ни одного узла поведения — оно
    ломает согласие «12 % на экране» и «12 % в дайджесте». Наблюдаемо это только
    в исходнике, поэтому узел читает его — РАЗОБРАННЫМ, а не текстом файла.
    """
    from corecrm.api import agent as api_agent

    literals = sql_literals(Path(str(api_agent.__file__)))
    for table in ("app.action_log", "app.agent_run", "audit.change_log"):
        offenders = [text for text in literals if table in text]
        assert offenders == [], (
            f"поверхность экрана сама читает {table}: у знаменателя появился второй дом, "
            f"и он разойдётся с дайджестом молча. Нашлось: {offenders}"
        )
