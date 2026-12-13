"""REPORT-03, срез «Нагрузка»: скоуп ОБЕИХ половин и порядок, который не рейтинг.

**Скоупятся И люди, И их числа, и это ДВЕ разные половины с двумя разными
механизмами.** Людей отбирает поддерево спрашивающего (``app.user_subtree``,
ревизия ``0005``); их числа — соединение с видимой карточкой
(``join public.client`` под RESTRICTIVE-политикой ``visibility``). Половины
независимы: срез, скоупнувший людей и не скоупнувший числа, показал бы
менеджеру правильный список имён с чужими числами напротив, и выглядело бы это
исправно. Поэтому проб срывом здесь ДВЕ, и краснеют они РАЗНЫМИ узлами.

**Числа скоупятся своим механизмом, потому что своего у них нет.** ``app.deal``
и ``app.task`` политики видимости не имеют вовсе (``VISIBILITY_TABLES`` ревизии
``0005`` их не называет) — в отличие от ``public.history_event`` среза
«Активность». Значит ``join public.client`` здесь ЕДИНСТВЕННЫЙ рубеж, и проба
срывом на нём краснеет числами, а не только формой.

**Порядок — по фамилии, и узел стоит на РАЗЛИЧАЮЩЕМ наборе.** На наборе, где
сортировка по фамилии и сортировка по числу клиентов совпадают, узел зелен по
совпадению и об этом не скажет. Здесь у человека с фамилией раньше по алфавиту
чисел МЕНЬШЕ — рейтинг дал бы обратный порядок.

**Состояние 4 Экрана 40 проверяется отдельно:** спрашивающий, видящий только
себя, получает ОДНУ строку и ни слова о том, сколько строк он не видит.
Счётчик «показано 1 из 3» — оракул существования (``D-18``): он раскрывает
объём контура, не дав права ни на одну запись.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.app.queries import reports as subject
from corecrm.app.queries.reports import (
    SLICES,
    LoadRow,
    LoadSlice,
    Slice,
    UserRef,
    load,
)
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_rls,
    test_stage_commands,
)
from tests.task_stage_support import task_stages_of, top_of

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

#: Контур, из которого после теста убраны сделки, стадии и воронки. Нужен ровно
#: одному узлу — тому, что кладёт сделку: ``domain`` разбирает клиентов, а
#: композитная ссылка ``deal_client_same_tenant_fk`` держит их до сделки.
pipelines = test_stage_commands.pipelines
seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages

database = test_rls.database
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Двое подчинённых с РУССКИМИ именами. Фамилия — последнее слово, и порядок по
#: ней (Ильин, Ковалёва) ОБРАТЕН порядку по числу клиентов: у Ильина их меньше.
#: Набор, на котором рейтинг и алфавит совпали бы, сделал бы узел порядка
#: зелёным по совпадению.
ILYIN: Final = "Пётр Ильин"
KOVALEVA: Final = "Анна Ковалёва"

#: Сколько карточек у каждого. Числа разные намеренно: одинаковые сделали бы
#: пробу срывом на скоупе чисел слепой.
ILYIN_CARDS: Final = 1
KOVALEVA_CARDS: Final = 3

#: Имена, запрещённые в схемах ответа (``test_openapi_contract.py``).
FORBIDDEN_NAMES: Final = frozenset({"total", "total_count", "count", "results_count"})


# ---------------------------------------------------------------------------
# Помощники: люди поддерева, сделки и задачи МИМО шины
# ---------------------------------------------------------------------------


def a_person_under(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    manager_id: uuid.UUID,
    *,
    display_name: str,
) -> uuid.UUID:
    """Ещё один человек контура, подчинённый названному руководителю.

    Замыкание ``app.user_subtree`` пересчитывает триггер ``zz_user_subtree_rebuild``
    ревизии ``0005`` — здесь оно не трогается руками намеренно: второй способ
    наполнить замыкание разошёлся бы с первым на первой же правке.
    """
    user_id = uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, manager_id, role_id)"
        " values (%s, %s, %s, %s, %s,"
        "         (select id from app.role where tenant_id = %s and code = 'manager'))",
        (
            user_id,
            contour.tenant_id,
            f"{user_id.hex[:8]}@example.test",
            display_name,
            manager_id,
            contour.tenant_id,
        ),
    )
    return user_id


def a_deal_on(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
) -> uuid.UUID:
    """Сделка на карточке, положенная МИМО шины."""
    deal_id = uuid.uuid4()
    conn.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, stage_entered_at)"
        " values (%s, %s, %s, %s, %s, %s, now())",
        (deal_id, contour.tenant_id, client_id, pipeline_id, stage_id, f"Сделка {deal_id.hex[:6]}"),
    )
    return deal_id


def a_task_for(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    assignee: uuid.UUID,
    overdue: bool = False,
    closed: bool = False,
) -> uuid.UUID:
    """Задача с исполнителем и сроком, положенная МИМО шины.

    С ревизии ``0055`` задача стоит на этапе доски: закрытая — на финальном, открытая — на
    первом рабочем, в начале этапа (ранг тем же правилом, что у команд). Иначе рубеж
    ``task_stage_fits`` отверг бы вставку «закрыта на рабочем этапе».
    """
    task_id = uuid.uuid4()
    now = datetime.now(UTC)
    stage_id = task_stages_of(conn, contour.tenant_id).for_task(closed=closed)
    conn.execute(
        "insert into app.task"
        " (id, tenant_id, client_id, title, due_at, assignee_user_id, closed_at, stage_id, rank)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            task_id,
            contour.tenant_id,
            client_id,
            f"Задача {task_id.hex[:6]}",
            now - timedelta(days=2) if overdue else now + timedelta(days=2),
            assignee,
            now if closed else None,
            stage_id,
            top_of(conn, contour.tenant_id, stage_id),
        ),
    )
    return task_id


async def read_as(database: Database, person: Person, contour: Contour) -> LoadSlice:
    """Срез глазами ``person`` — в транзакции ЕГО актора."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await load(uow)


def row_of(answer: LoadSlice, user_id: uuid.UUID) -> LoadRow:
    (found,) = [row for row in answer.rows if row.user.user_id == user_id]
    return found


def _two_under_the_admin(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> tuple[uuid.UUID, uuid.UUID]:
    """Ильин и Ковалёва под администратором; у Ковалёвой карточек больше.

    Менеджер фикстуры остаётся ровесником обоих (подчинён тому же
    администратору), и поддерево у него пустое кроме него самого — это и есть
    контур состояния 4.
    """
    ilyin = a_person_under(owner, contour, contour.admin.user_id, display_name=ILYIN)
    kovaleva = a_person_under(owner, contour, contour.admin.user_id, display_name=KOVALEVA)
    for index in range(ILYIN_CARDS):
        a_client_of(owner, contour, ilyin, short_name=f"Ильин {index}")
    for index in range(KOVALEVA_CARDS):
        a_client_of(owner, contour, kovaleva, short_name=f"Ковалёва {index}")
    return ilyin, kovaleva


# ---------------------------------------------------------------------------
# Форма моделей и карты
# ---------------------------------------------------------------------------


def test_the_row_counts_the_observed_and_says_nothing_about_a_rating() -> None:
    """Четыре числа — счёт НАБЛЮДЁННОГО, и ни одного балла.

    «Загруженность», «нагрузка в баллах», «вес» — это оценка, выведенная из
    четырёх чисел, и её не существует ни полем, ни порядком (критерий 1).
    """
    assert set(LoadRow.model_fields) == {"user", "clients", "deals", "tasks", "overdue"}
    assert set(LoadSlice.model_fields) == {"rows", "observed_at"}
    assert set(UserRef.model_fields) == {"user_id", "display_name"}
    for model in (LoadSlice, LoadRow, UserRef):
        assert not FORBIDDEN_NAMES & set(model.model_fields), model.__name__


def test_the_map_of_slices_knows_the_load_and_scopes_its_numbers() -> None:
    """Срез приехал В КАРТУ тем же коммитом; скоуп чисел — соединение с карточкой."""
    assert Slice.LOAD in SLICES
    assert "join public.client" in SLICES[Slice.LOAD]
    assert "left join public.client" not in SLICES[Slice.LOAD]


def test_every_fragment_of_the_map_is_actually_in_the_query() -> None:
    """Карта, разошедшаяся с запросом, проверяет САМУ СЕБЯ.

    Рубеж формы (``test_report_slices_are_scoped.py``) читает карту, а не текст
    запроса: фрагмент, оставшийся в карте после того, как из запроса его убрали,
    оставил бы рубеж зелёным на объявлении, которого уже нет. У «Нагрузки» это
    не теоретическая опасность — соединений у неё ТРИ, и любое может уехать
    поодиночке.
    """
    query = subject._LOAD_SQL
    missing = [
        name
        for name, fragment in (
            ("карточки", subject._CARD_SCOPE),
            ("сделки", subject._DEAL_SCOPE),
            ("задачи", subject._TASK_SCOPE),
        )
        if fragment not in query or fragment not in SLICES[Slice.LOAD]
    ]
    assert missing == [], (
        f"скоупящий фрагмент объявлен, но в запросе (или в карте) его нет: {missing}. "
        "Рубеж формы читает карту и остался бы зелёным на объявлении, которого "
        "запрос уже не исполняет"
    )


# ---------------------------------------------------------------------------
# Числа строки
# ---------------------------------------------------------------------------


async def test_the_four_numbers_count_what_is_on_the_person(
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Клиенты, сделки, открытые задачи и просроченные среди них.

    ``overdue`` — ПОДМНОЖЕСТВО ``tasks``, а не отдельная полоса: закрытая
    задача не является нагрузкой ни в одном из двух чисел.
    """
    domain = pipelines
    ilyin, _kovaleva = _two_under_the_admin(owner, domain)
    pipeline_id = seed_pipeline(owner, domain)
    stages = seed_stages(owner, domain, pipeline_id, ("Переговоры",))
    card = a_client_of(owner, domain, ilyin, short_name="Ильин сделки")
    a_deal_on(owner, domain, client_id=card, pipeline_id=pipeline_id, stage_id=stages["Переговоры"])
    a_task_for(owner, domain, client_id=card, assignee=ilyin)
    a_task_for(owner, domain, client_id=card, assignee=ilyin, overdue=True)
    a_task_for(owner, domain, client_id=card, assignee=ilyin, closed=True)

    row = row_of(await read_as(database, domain.admin, domain), ilyin)
    assert row.clients == ILYIN_CARDS + 1
    assert row.deals == 1
    assert row.tasks == 2, "закрытая задача осталась в нагрузке"
    assert row.overdue == 1


async def test_a_person_without_a_single_card_is_still_a_row(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Человек без карточек — строка с нулями, а не отсутствие человека.

    Отсутствующая строка читалась бы как «такого человека нет», и руководитель
    не увидел бы того, у кого нагрузки нет вовсе, — то есть ровно того, кого
    ищет.
    """
    empty = a_person_under(owner, domain, domain.admin.user_id, display_name="Иван Пустой")
    row = row_of(await read_as(database, domain.admin, domain), empty)
    assert (row.clients, row.deals, row.tasks, row.overdue) == (0, 0, 0, 0)


# ---------------------------------------------------------------------------
# Скоуп: две половины — два узла
# ---------------------------------------------------------------------------


async def test_the_asker_who_sees_only_himself_gets_one_row(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 4 Экрана 40: одна строка и НИ СЛОВА о невидимых.

    Поддерево — это половина «люди». Менеджер фикстуры никому не руководит,
    значит видит только себя.
    """
    _two_under_the_admin(owner, domain)

    answer = await read_as(database, domain.manager, domain)
    assert [row.user.user_id for row in answer.rows] == [domain.manager.user_id], (
        f"срез называет людей вне поддерева спрашивающего: "
        f"{[row.user.display_name for row in answer.rows]} — это оргструктура контура (D-18)"
    )
    # Ни одного поля, по которому читается «показано 1 из 4».
    assert set(LoadSlice.model_fields) == {"rows", "observed_at"}


async def test_the_numbers_count_only_cards_the_asker_sees(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Вторая половина: ЧИСЛА считаются по видимым карточкам, а не по всем.

    Узел отдельный от соседнего намеренно. Срез, скоупнувший людей и не
    скоупнувший числа, показал бы правильный список имён с ЧУЖИМИ числами
    напротив — и выглядел бы исправно.

    **Предмет узла — ЗАДАЧА, и это ЗАМЕР, а не выбор поудобнее.** Из четырёх
    чисел строки утечь способно ровно одно. ``clients`` читает
    ``public.client`` напрямую, и невидимую карточку отсекает политика — снятие
    соединения ничего не меняет. ``deals`` группируется по ответственному ИЗ
    СТРОКИ КАРТОЧКИ: при внешнем соединении ключ группы становится ``NULL``, и
    сделка не доезжает до чьей-либо строки вовсе. А ``tasks`` группируется по
    ИСПОЛНИТЕЛЮ из самой задачи — ключ есть и без карточки, поэтому задача на
    невидимой карточке ляжет в строку человека и назовёт число, которого он не
    видит. Узел на ``clients`` был бы зелен и у среза, который не скоупит ничего.

    Контур: у менеджера две свои карточки с задачей на каждой, и ТРЕТЬЯ задача —
    на карточке администратора, которой менеджер не видит. Администратор видит
    все три, менеджер обязан увидеть две.
    """
    ilyin, kovaleva = _two_under_the_admin(owner, domain)
    for index in range(2):
        card = a_client_of(owner, domain, domain.manager.user_id, short_name=f"Менеджер {index}")
        a_task_for(owner, domain, client_id=card, assignee=domain.manager.user_id)
    foreign = a_client_of(owner, domain, domain.admin.user_id, short_name="Админская")
    a_task_for(owner, domain, client_id=foreign, assignee=domain.manager.user_id)

    boss = await read_as(database, domain.admin, domain)
    hand = await read_as(database, domain.manager, domain)

    assert row_of(boss, ilyin).clients == ILYIN_CARDS
    assert row_of(boss, kovaleva).clients == KOVALEVA_CARDS
    assert row_of(boss, domain.manager.user_id).tasks == 3, (
        "администратор не видит все три задачи — сломана фикстура контура, а не скоуп"
    )
    assert row_of(hand, domain.manager.user_id).tasks == 2, (
        f"числа строки посчитаны по невидимым карточкам: менеджеру насчитано "
        f"{row_of(hand, domain.manager.user_id).tasks} задачи вместо 2 — строка называет "
        f"работу по карточке, которой он не видит (D-18)"
    )
    assert row_of(hand, domain.manager.user_id).clients == 2


# ---------------------------------------------------------------------------
# Порядок
# ---------------------------------------------------------------------------


async def test_the_rows_are_ordered_by_surname_and_not_by_the_numbers(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Порядок по фамилии на РАЗЛИЧАЮЩЕМ наборе.

    У Ильина карточек меньше, чем у Ковалёвой. Рейтинг поставил бы Ковалёву
    первой; алфавит по фамилии — Ильина. Совпади они, узел был бы зелен по
    совпадению и об этом не сказал бы.
    """
    ilyin, kovaleva = _two_under_the_admin(owner, domain)
    answer = await read_as(database, domain.admin, domain)

    named = [row for row in answer.rows if row.user.user_id in {ilyin, kovaleva}]
    assert [row.user.display_name for row in named] == [ILYIN, KOVALEVA], (
        f"порядок строк не по фамилии: {[row.user.display_name for row in named]}. "
        "Порядок, объявленный рейтингом, есть балл, выведенный порядком (P5-16)"
    )
    assert [row.clients for row in named] == [ILYIN_CARDS, KOVALEVA_CARDS], (
        "набор перестал различать алфавит и рейтинг — узел стал зелен по совпадению"
    )


# ---------------------------------------------------------------------------
# Ручка
# ---------------------------------------------------------------------------


async def test_api_answers_the_slice_of_the_query_without_reshaping(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ — модель запроса, и день наблюдения в нём назван."""
    ilyin, _kovaleva = _two_under_the_admin(owner, domain)
    await login(client, domain.admin)

    answer = await client.get("/api/reports/load")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == set(LoadSlice.model_fields)
    assert all(set(row) == set(LoadRow.model_fields) for row in body["rows"])
    assert all(set(row["user"]) == set(UserRef.model_fields) for row in body["rows"])
    assert body["observed_at"], "срез без названного дня несравним со вторым таким же"
    (mine,) = [row for row in body["rows"] if row["user"]["user_id"] == str(ilyin)]
    assert mine["clients"] == ILYIN_CARDS


async def test_api_refuses_without_the_right(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — ``403`` существующей формой, та же, что у двух других срезов."""
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)
    answer = await client.get("/api/reports/load")
    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_api_takes_no_period_and_says_which_day_it_answered_about(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Период ручка НЕ принимает, и это решение записано в докстроке.

    «12 клиентов» — то, что на человеке СЕЙЧАС, а не то, что пришло за месяц.
    Границы периода над снимком были бы подписью, которой числа не подчиняются.
    """
    await login(client, domain.admin)
    answer = await client.get("/api/reports/load", params={"since": "2025-03-01"})
    assert answer.status_code == 200, answer.text
    assert "period" not in answer.json()
