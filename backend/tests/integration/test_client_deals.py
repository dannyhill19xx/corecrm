"""DEAL-03/04/05, блок «Сделки» на карточке клиента: три поля, которые МОЛЧАТ.

Звенья 6 и 7 цепочки критерия 3 (``10-UI-SPEC § Цепочка``) молчат одинаково —
исправным с виду экраном: непереданное поле в браузере есть ``undefined``,
строка обоснования просто не рисуется, кнопка отката просто не появляется, и
не краснеет НИЧЕГО. Здесь стоит первая половина лечения — поведение запроса;
вторая («поле объявлено КОНТРАКТОМ») живёт в
``tests/boundary/test_deal_block_contract.py`` и спрашивает ``openapi.json``,
потому что «поле есть в запросе» и «поле есть в контракте» — разные
утверждения (довод ``test_document_field_labels.py`` дословно).

**``agent_fact`` покрыт ДВУМЯ узлами, а не одним.** «Заполнен при агентском
переносе» зелено у запроса, который заполняет его ВСЕГДА; «пуст при
человеческом» зелено у запроса, который не заполняет его НИКОГДА. Обе половины
утверждения — разные узлы, и контур у них один: две сделки одного клиента,
одну двигает человек по HTTP, другую агент через шину.

**``can_revert_stage`` покрыт ТРЕМЯ узлами по числу условий** (записи о
переносе нет · запись откатана · у спрашивающего нет права отката). Один узел
на три условия зелен, когда работают два из трёх, и чинятся они по-разному:
первое — запросом, второе — журналом, третье — набором прав актора.

**Порядок блока — тот же, что у колонки доски, и это утверждается РАВЕНСТВОМ
последовательностей**, а не двумя независимыми «отсортировано». Константа
одна (``BOARD_ORDER``), и её единственность держит канарейка
``test_deal_board_cost.py``; здесь измеряется результат.

Узлы ручки названы с префиксом ``api`` — по нему их выбирает ``-k api``
(форма ``test_deal_board.py``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.queries import deals as subject
from corecrm.app.queries.deals import ClientDeal, board, client_deals
from corecrm.app.queries.history_feed import AgentFact
from corecrm.domain.ids import ClientId
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_deal_board,
    test_deal_move_stage,
    test_rls,
    test_stage_commands,
    test_tasks,
)

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

database = test_rls.database
pipelines = test_stage_commands.pipelines
seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
agent_user = test_agent_shadow.agent_user
a_deal = test_deal_board.a_deal
a_span_of = test_tasks.a_span_of
shadow_off = test_tasks.shadow_off
move_deal = test_deal_move_stage.move_deal
agent_moves = test_deal_move_stage.agent_moves
let_the_agent_move_deals = test_deal_move_stage.let_the_agent_move_deals

__all__ = ["pipelines"]

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право отката — то же, что у команды ``action.revert``. Литерал здесь один и
#: тот же на узлы и на продукт: два литерала разошлись бы молча.
REVERT: Final = "action:revert"

#: Стадии контура. Имена нарочно не алфавитные — порядок блока идёт по ДАТЕ
#: перехода, и алфавит не должен случайно с ним совпасть.
STAGES: Final[tuple[str, ...]] = ("Переговоры", "Договор", "Согласование", "Первый контакт")

#: Известная сумма — та же, что у канарейки единицы ``10-03``/``10-06``.
KNOWN_AMOUNT: Final = Decimal("450000.50")


# ---------------------------------------------------------------------------
# Помощники
# ---------------------------------------------------------------------------


def a_board(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Воронка с живыми стадиями, заведённая мимо шины."""
    pipeline_id = seed_pipeline(owner, contour)
    return pipeline_id, seed_stages(owner, contour, pipeline_id, STAGES)


async def read_as(
    database: Database,
    person: Person,
    contour: Contour,
    client_id: uuid.UUID,
    *caps: str,
) -> list[ClientDeal] | None:
    """Блок глазами ``person`` — в транзакции ЕГО актора и с ЕГО правами."""
    actor = human_actor_with_caps(person.user_id, contour.tenant_id, *caps)
    async with database.unit_of_work(actor) as uow:
        return await client_deals(uow, ClientId(client_id), asker=actor)


def feed_row_exists(
    owner: psycopg.Connection[TupleRow], contour: Contour, event_id: uuid.UUID
) -> bool:
    """Есть ли такая строка ленты у этого тенанта. Адрес обязан РАЗРЕШАТЬСЯ."""
    return (
        owner.execute(
            "select 1 from public.history_event where tenant_id = %s and id = %s",
            (contour.tenant_id, event_id),
        ).fetchone()
        is not None
    )


def deal_of(found: list[ClientDeal], deal_id: uuid.UUID) -> ClientDeal:
    (one,) = [row for row in found if row.id == deal_id]
    return one


async def a_client_with_two_moved_deals(
    http: AsyncClient,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    agent_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, dict[str, uuid.UUID]]:
    """Карточка, две сделки: первую двигает ЧЕЛОВЕК, вторую — АГЕНТ.

    Оба переноса идут продуктовым путём — HTTP и шина соответственно: перенос,
    положенный ``INSERT``'ом, не пишет ни журнала, ни строки ленты, то есть
    мерил бы не тот предмет.
    """
    pipeline_id, stages = a_board(owner, contour)
    card = a_client_of(owner, contour, contour.admin.user_id, short_name="Блок")
    by_human = a_deal(
        owner,
        contour,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages["Переговоры"],
        title="Поставка щитов",
        amount=KNOWN_AMOUNT,
        currency="RUB",
    )
    by_agent = a_deal(
        owner,
        contour,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages["Переговоры"],
        title="Вторая очередь",
    )
    span = a_span_of(owner, contour, card)
    shadow_off(monkeypatch)
    let_the_agent_move_deals(owner, contour)

    await login(http, contour.admin)
    human = await move_deal(http, card, by_human, stages["Договор"], span_id=span)
    assert human.status_code == 200, human.text
    await agent_moves(database, contour, agent_id, card, by_agent, stages["Согласование"], span)
    return card, by_human, by_agent, stages


# ---------------------------------------------------------------------------
# Форма модели: одиннадцать полей, и три из них — молчавшие
# ---------------------------------------------------------------------------


def test_the_row_of_the_block_carries_the_three_fields_that_used_to_be_silent() -> None:
    """Состав полей строки блока — решение, а не случайность.

    Три поля названы ПОИМЁННО: без ``agent_fact`` пропадает обоснование хода,
    без ``can_revert_stage`` — кнопка отката, без ``stage_changed_event_id`` —
    строка «Показать в истории». Ни одно из трёх исчезновений не краснеет само.
    """
    assert set(ClientDeal.model_fields) == {
        "id",
        "title",
        "stage",
        "amount",
        "currency",
        "days_on_stage",
        "stage_changed_at",
        "stage_changed_event_id",
        "origin_event_id",
        "agent_fact",
        "can_revert_stage",
    }
    assert ClientDeal.model_fields["can_revert_stage"].annotation is bool, (
        "can_revert_stage стал трёхзначным: «не знаю» на этом поле означает "
        "«кнопки нет», и различать эти два состояния экрану нечем"
    )
    assert not any(field.is_required() is False for field in ClientDeal.model_fields.values()), (
        "у поля строки блока появилось умолчание: ключ стал НЕОБЯЗАТЕЛЬНЫМ в "
        "схеме, то есть контракт пообещал браузеру случай «ключа нет»"
    )


def test_the_fact_of_the_block_is_the_existing_type_and_not_a_third_one() -> None:
    """Тип факта ПЕРЕИСПОЛЬЗОВАН: второго «похожего на факт» не заводится.

    Форма ``AgentFactRow`` во фронтенде читает ``AgentFact`` схемы API как
    есть; третий тип означал бы второй способ показать один и тот же путь к
    первоисточнику.
    """
    annotation = ClientDeal.model_fields["agent_fact"].annotation
    assert annotation is not None
    assert AgentFact in getattr(annotation, "__args__", ()), annotation


# ---------------------------------------------------------------------------
# Пустота, порядок, скоуп
# ---------------------------------------------------------------------------


async def test_a_client_without_deals_answers_with_an_empty_list(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Блока нет вовсе (D-72) ⇒ ПУСТОЙ список, а не объект с нулями.

    И это не то же самое, что ``None``: карточка есть, сделок нет. Различие
    «сделок нет» / «карточки нет» держит сам тип ответа.
    """
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Без сделок")
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found == [], found


async def test_an_invisible_card_answers_exactly_as_a_missing_one(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Отказ не оракул: чужая карточка и несуществующая дают ОДИН ответ."""
    pipeline_id, stages = a_board(owner, pipelines)
    theirs = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Чужая")
    a_deal(
        owner,
        pipelines,
        client_id=theirs,
        pipeline_id=pipeline_id,
        stage_id=stages["Договор"],
    )
    invisible = await read_as(database, pipelines.manager, pipelines, theirs)
    missing = await read_as(database, pipelines.manager, pipelines, uuid.uuid4())
    assert invisible is None and missing is None, (invisible, missing)


async def test_three_deals_come_in_the_declared_order_of_the_column(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Порядок блока РАВЕН порядку колонки — сравнением последовательностей.

    Две независимые проверки «отсортировано» зелены и у продукта с двумя
    разными сортировками; равенство последовательностей — нет.
    """
    pipeline_id, stages = a_board(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Три сделки")
    now = datetime.now(UTC)
    made = [
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stages["Договор"],
            entered_at=now - timedelta(days=days),
            title=f"Сделка {days}",
        )
        for days in (1, 30, 7)
    ]
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found is not None and len(found) == 3, found

    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    async with database.unit_of_work(actor) as uow:
        view = await board(uow, stage=stages["Договор"])
    assert view is not None
    (column,) = [one for one in view.stages if one.stage.id == stages["Договор"]]

    assert [row.id for row in found] == [card.id for card in column.items], (
        "блок и колонка разошлись порядком — две сортировки одного списка"
    )
    assert [row.id for row in found] == [made[0], made[2], made[1]], [row.title for row in found]


# ---------------------------------------------------------------------------
# Звено 6: `agent_fact` — ОБЕ половины утверждения
# ---------------------------------------------------------------------------


async def test_the_fact_is_there_when_the_last_move_was_made_by_the_agent(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Первая половина: у агентского переноса обоснование ЕСТЬ, с цитатой и адресом.

    Провенанс разрешается ЧУЖИМ читателем (``history_feed.span_provenance``):
    правило «фрагмент разрешается только в истории своего клиента» живёт в
    одном месте, и второй его дом разошёлся бы с первым молча.
    """
    card, _, by_agent, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found is not None
    row = deal_of(found, by_agent)
    # Обе половины пробы срывом (``10-UI-SPEC § Цепочка``) — в ОДНОМ сообщении:
    # снятый из мэппера ``agent_fact`` обязан покрасить этот узел И оставить
    # строку сделки осмысленной. Второе без первого — тихая потеря обоснования,
    # первое без второго — рассыпавшийся экран; текст отказа показывает оба.
    assert row.agent_fact is not None, (
        "перенос сделал агент, а обоснования в строке нет. Строка при этом "
        f"осталась осмысленной: {row.title} · {row.stage.name} · "
        f"на стадии {row.days_on_stage} дней"
    )
    fact = row.agent_fact
    assert fact.quote is not None and fact.quote.strip(), fact
    assert fact.where is not None and fact.when is not None, fact


async def test_the_fact_is_absent_when_the_last_move_was_made_by_a_human(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая половина: у человеческого переноса обоснования НЕТ.

    Без этого узла запрос, заполняющий ``agent_fact`` ВСЕГДА, зелен: пометка
    «двигал агент» встала бы на каждую строку блока и обесценила бы себя.
    """
    card, by_human, _, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found is not None
    assert deal_of(found, by_human).agent_fact is None, (
        "перенос сделал человек, а строка несёт обоснование хода агента"
    )


async def test_a_deal_never_moved_carries_neither_a_fact_nor_an_address(
    database: Database, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сделка, ни разу не переносившаяся: ``null`` — строки «Показать в истории» НЕТ ВОВСЕ."""
    pipeline_id, stages = a_board(owner, pipelines)
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Новая")
    fresh = a_deal(
        owner,
        pipelines,
        client_id=card,
        pipeline_id=pipeline_id,
        stage_id=stages["Первый контакт"],
    )
    found = await read_as(database, pipelines.admin, pipelines, card, REVERT)
    assert found is not None
    row = deal_of(found, fresh)
    assert row.stage_changed_event_id is None, row
    assert row.agent_fact is None, row
    assert row.can_revert_stage is False, "откатывать нечего — записи о переносе нет"


async def test_the_event_address_resolves_to_an_existing_feed_row(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Адрес записи о переходе РАЗРЕШАЕТСЯ — узел на разрешение, а не на «не null».

    «Поле непусто» зелено и у запроса, который кладёт туда идентификатор чужой
    строки: «Показать в истории» увело бы в никуда, и экран остался бы
    исправным на вид.
    """
    card, by_human, by_agent, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found is not None
    for deal_id in (by_human, by_agent):
        address = deal_of(found, deal_id).stage_changed_event_id
        assert address is not None, deal_id
        assert feed_row_exists(owner, pipelines, address), (
            f"адрес {address} не ведёт ни в одну строку ленты этого тенанта"
        )


# ---------------------------------------------------------------------------
# Звено 7: `can_revert_stage` — ТРИ условия, ТРИ узла
# ---------------------------------------------------------------------------


async def test_revert_is_offered_when_the_move_is_there_and_the_right_is_there(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Положительный случай: иначе три отрицательных зелены у поля, всегда ложного."""
    card, by_human, by_agent, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    found = await read_as(database, pipelines.admin, pipelines, card, REVERT)
    assert found is not None
    assert deal_of(found, by_human).can_revert_stage is True
    assert deal_of(found, by_agent).can_revert_stage is True


async def test_revert_is_not_offered_without_the_right_to_revert(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Условие 3: права нет ⇒ кнопки нет. Чинится набором прав, а не запросом."""
    card, by_human, _, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    found = await read_as(database, pipelines.admin, pipelines, card)
    assert found is not None
    assert deal_of(found, by_human).can_revert_stage is False, (
        "кнопка «Откатить» предложена тому, кому откат запрещён: нажатие "
        "закончится отказом, а неработающей кнопки не бывает"
    )


async def test_revert_is_not_offered_after_the_move_was_already_reverted(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Условие 2: перенос откатан ⇒ кнопки нет, а ФАКТ остаётся (состояние 3).

    Откат идёт существующим ``action.revert`` через шину — тем же путём, что
    откат любого человеческого действия (звено 8, ``10-10``).
    """
    card, _, by_agent, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    move_action_id = int(
        owner.execute(
            "select action_id from public.history_event"
            " where tenant_id = %s and tool = 'deal.move_stage'"
            "   and payload ->> 'deal_id' = %s",
            (pipelines.tenant_id, str(by_agent)),
        ).fetchone()[0]
    )
    await login(client, pipelines.admin)
    undone = await send(
        client,
        "action.revert",
        {"action_id": move_action_id, "subject_id": str(card)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert undone.status_code == 200, undone.text

    found = await read_as(database, pipelines.admin, pipelines, card, REVERT)
    assert found is not None
    row = deal_of(found, by_agent)
    assert row.can_revert_stage is False, "откатанное предлагается откатить второй раз"
    assert row.agent_fact is not None, "после отката обоснование хода исчезло со строки"


# ---------------------------------------------------------------------------
# Ручка
# ---------------------------------------------------------------------------


async def test_api_the_block_answers_two_hundred_with_the_three_fields(
    client: AsyncClient,
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``GET /api/clients/{id}/deals`` отдаёт список, и три поля в нём ЕСТЬ."""
    card, by_human, by_agent, _ = await a_client_with_two_moved_deals(
        client, database, owner, pipelines, agent_user, monkeypatch
    )
    await login(client, pipelines.admin)
    answer = await client.get(f"/api/clients/{card}/deals")
    assert answer.status_code == 200, answer.text
    rows: list[dict[str, Any]] = answer.json()
    assert len(rows) == 2, rows
    for row in rows:
        assert set(row) >= {"agent_fact", "can_revert_stage", "stage_changed_event_id"}, row
    by_id = {row["id"]: row for row in rows}
    assert by_id[str(by_agent)]["agent_fact"] is not None
    assert by_id[str(by_human)]["agent_fact"] is None


async def test_api_an_invisible_card_and_a_missing_one_answer_the_same_bytes(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Один ``NOT_FOUND_DETAIL`` на «нет карточки» и «карточка не видна»."""
    pipeline_id, stages = a_board(owner, pipelines)
    theirs = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Не моя")
    a_deal(
        owner,
        pipelines,
        client_id=theirs,
        pipeline_id=pipeline_id,
        stage_id=stages["Договор"],
    )
    await login(client, pipelines.manager)
    invisible = await client.get(f"/api/clients/{theirs}/deals")
    missing = await client.get(f"/api/clients/{uuid.uuid4()}/deals")
    assert invisible.status_code == missing.status_code == 404
    assert invisible.json() == missing.json() == {"detail": NOT_FOUND_DETAIL}


async def test_api_without_the_right_to_read_clients_the_block_is_refused(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — существующий отказ ``403``, и проверка идёт ДО обращения к домену."""
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Право")
    owner.execute(
        "delete from app.role_capability using app.role"
        " where app.role.id = app.role_capability.role_id"
        "   and app.role_capability.tenant_id = %s and app.role.code = 'admin'"
        "   and app.role_capability.capability = 'client:read'",
        (pipelines.tenant_id,),
    )
    await login(client, pipelines.admin)
    refused = await client.get(f"/api/clients/{card}/deals")
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"detail": FORBIDDEN_DETAIL}


# ---------------------------------------------------------------------------
# Форма запроса: порядок — из объявленной константы, тенант ставит RLS
# ---------------------------------------------------------------------------


def test_the_block_orders_by_the_declared_constant_and_not_by_its_own_copy() -> None:
    """Третий потребитель ``BOARD_ORDER`` — блок. Своей сортировки у него нет.

    Канарейка единственности живёт в ``test_deal_board_cost.py`` и РАСШИРЕНА на
    этот потребитель; здесь утверждается, что порядок пришёл из константы, а не
    написан рядом второй раз.
    """
    source = subject.__doc__ or ""
    assert "Экран 35" in source or "блок" in source.lower(), (
        "докстрока модуля не называет второго читателя"
    )
    text = subject._CLIENT_DEALS_SQL
    assert subject.BOARD_ORDER in text, "порядок блока написан мимо объявленной константы"
