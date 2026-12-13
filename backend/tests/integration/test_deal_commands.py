"""DEAL-01/03/04, команды сделки: ``deal.create`` и ``deal.update``.

**Все узлы идут через настоящее ASGI-приложение и настоящий PostgreSQL** — по
той же причине, что ``test_stage_commands.py``: свойства, ради которых команды
так устроены, лежат в базе (первая живая стадия по ``position``, before-образы
``audit.change_log``, сквозная идемпотентность шины по ``Idempotency-Key``,
единица суммы в ``numeric(14,2)``). Тест на моках подтвердил бы только то, что
мы правильно записали собственные ожидания.

**Единица суммы проверяется ЧЕРЕЗ КОМАНДУ, а не только вставкой владельца.**
``10-03`` держит её тремя узлами на схеме; здесь добавляется четвёртый — на
пути, по которому сумму на самом деле подаёт человек. Проба срывом та же:
домножить на 100 в обработчике — узел обязан покраснеть ``45000050.00 ==
450000.50``. Второго пересчёта команда не вводит и первого не обходит.

**Откат — существующим ``action.revert`` через шину**, а не обратной командой:
«две правки складываются в ноль» зелено и у команды, пишущей мимо аудита, а
предмет узла — обратный дифф из ``audit.change_log``. Субъект обеих команд —
КЛИЕНТ, поэтому путь ``action.revert`` открыт (в отличие от стадий, где откат
пришлось звать напрямую).

Фикстуры контура берутся ИМПОРТОМ у ``test_stage_commands`` — ``pipelines``
убирает за собой сделки, стадии и воронки в нужном порядке.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.commands import load_all
from corecrm.app.commands.deal_create import NO_LIVE_PIPELINE, NO_LIVE_STAGE
from corecrm.app.commands.deal_update import DEAL_UNKNOWN
from corecrm.app.deals.deal import AMOUNT_WITHOUT_CURRENCY
from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import Role, capability
from tests.integration import test_auth, test_bus
from tests.integration.test_deal_schema import client_of
from tests.integration.test_stage_commands import (
    action_rows,
    pipelines,
    seed_pipeline,
    seed_stages,
)

Contour = test_auth.Contour
login = test_auth.login
app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send
seed_client = test_bus.seed_client

__all__ = ["pipelines"]

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Две команды этого плана — по имени реестра.
DEAL_COMMANDS: frozenset[str] = frozenset({"deal.create", "deal.update"})

#: Три стадии с плотными позициями 1..3. Первая по позиции будет АРХИВИРОВАНА
#: в узле «первая живая»: тот случай, на котором «первая по списку» и «первая
#: живая по позиции» расходятся.
THREE_STAGES: tuple[str, ...] = ("Первый контакт", "Переговоры", "Договор")

#: Известная сумма — та же, что у канарейки единицы ``10-03``: с копейками,
#: чтобы домножение на 100 дало число, которое ВЫГЛЯДИТ суммой.
KNOWN_AMOUNT = Decimal("450000.50")


# ---------------------------------------------------------------------------
# Помощники: воронка, сделка, чтение
# ---------------------------------------------------------------------------


def seed_funnel(
    owner: psycopg.Connection[TupleRow], contour: Contour, names: tuple[str, ...] = THREE_STAGES
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Воронка тенанта с плотными стадиями, заведённая МИМО шины."""
    pipeline_id = seed_pipeline(owner, contour)
    return pipeline_id, seed_stages(owner, contour, pipeline_id, names)


async def create_deal(
    http: AsyncClient,
    client_id: uuid.UUID,
    title: str = "Поставка щитов",
    *,
    deal_id: uuid.UUID | None = None,
    key: str | None = None,
    **fields: Any,
) -> Any:
    """Завести сделку через единственный путь записи. Ключ идемпотентности обязателен."""
    payload: dict[str, Any] = {
        "deal_id": str(deal_id or uuid.uuid4()),
        "client_id": str(client_id),
        "title": title,
        **fields,
    }
    return await send(http, "deal.create", payload, key=key or f"deal-create-{uuid.uuid4()}")


def deals_of(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, str, Decimal | None, str | None]]:
    """Сделки тенанта: ``(id, pipeline_id, stage_id, title, amount, currency)``."""
    return [
        (row[0], row[1], row[2], str(row[3]), row[4], row[5])
        for row in owner.execute(
            "select id, pipeline_id, stage_id, title, amount, currency"
            "  from app.deal where tenant_id = %s order by created_at, id",
            (contour.tenant_id,),
        )
    ]


def feed_rows(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[str, str, dict[str, Any], int]]:
    """Строки ленты клиента тенанта: ``(tool, body, payload, action_id)``."""
    return [
        (str(row[0]), str(row[1]), dict(row[2]), int(row[3]))
        for row in owner.execute(
            "select tool, body, payload, action_id from public.history_event"
            " where tenant_id = %s order by created_at, id",
            (contour.tenant_id,),
        )
    ]


def images_of(owner: psycopg.Connection[TupleRow], contour: Contour) -> list[tuple[str, int]]:
    """Образы ``audit.change_log`` по ``app.deal``, ПРИВЯЗАННЫЕ к действиям."""
    return [
        (str(row[0]), int(row[1]))
        for row in owner.execute(
            "select op, action_id from audit.change_log"
            " where table_name = 'app.deal' and tenant_id = %s and action_id is not null"
            " order by id",
            (contour.tenant_id,),
        )
    ]


# ---------------------------------------------------------------------------
# Декларация deal.create — поверхность одна, и это утверждается по реестру
# ---------------------------------------------------------------------------


def test_deal_create_has_exactly_the_api_surface_and_declares_its_class() -> None:
    """``surfaces == {"api"}`` РОВНО; класс, субъект и идемпотентность объявлены.

    Множество берётся ИЗ РЕЕСТРА (``load_all``), а не из списка в тесте. Ровно
    ``{"api"}``, а не «``agent`` не входит»: поверхность, приехавшая третьей,
    не должна проходить молча. Это половина рубежа P10-12 со стороны команды;
    вторая половина — гейт ``tests/boundary/test_deal_has_no_agent_creation.py``,
    красный в обе стороны, и права (``test_the_agent_role_carries_neither_deal_
    capability_by_declaration``).
    """
    registry = load_all()
    assert "deal.create" in registry, "deal.create не зарегистрирована"
    meta = registry["deal.create"].Meta
    assert meta.surfaces == frozenset({"api"}), meta.surfaces
    assert str(meta.reversibility) == "reversible"
    assert meta.subject.kind == "client", "строку ленты шина пишет только субъекту-клиенту"
    assert meta.subject.field == "client_id"
    assert meta.idempotency == "required"
    assert meta.capability == "deal:create"


def test_deal_create_takes_no_stage_id_by_schema() -> None:
    """Стадия новой сделки — утверждение о продукте, а не о вызывающем.

    Поля ``stage_id`` в схеме НЕТ: сделка встаёт на первую живую стадию, и
    подаваемая стадия дала бы два места, где решается, куда она встаёт.
    """
    fields = set(load_all()["deal.create"].model_fields)
    assert fields == {"deal_id", "client_id", "title", "amount", "currency"}, fields


# ---------------------------------------------------------------------------
# deal.create — первая живая стадия, строка ленты, образ аудита
# ---------------------------------------------------------------------------


async def test_a_deal_lands_on_the_first_living_stage_even_when_the_first_by_position_is_archived(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Стадия — наименьшая ``position`` среди ЖИВЫХ, прочитанная из базы.

    Первая по позиции архивирована, поэтому «первая живая» — вторая. Узел на
    воронке без архивированной стадии был бы зелен и у реализации, берущей
    ``position = 1`` или первое имя из ``DEFAULT_STAGE_NAMES``.
    """
    pipeline_id, stages = seed_funnel(owner, pipelines)
    owner.execute(
        "update app.stage set archived_at = now() where id = %s", (stages["Первый контакт"],)
    )
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    deal_id = uuid.uuid4()
    created = await create_deal(client, client_id, "  Поставка щитов ", deal_id=deal_id)
    assert created.status_code == 200, created.text
    assert created.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before + 1

    assert deals_of(owner, pipelines) == [
        (deal_id, pipeline_id, stages["Переговоры"], "Поставка щитов", None, None)
    ], "сделка обязана встать на первую ЖИВУЮ стадию с обрезанным именем"

    entered = owner.execute(
        "select stage_entered_at, origin_event_id from app.deal where id = %s", (deal_id,)
    ).fetchone()
    assert entered is not None and entered[0] is not None, "stage_entered_at не проставлен"
    assert entered[1] is None, "origin_event_id в этой фазе не пишет никто (D-10-06)"

    # Строка ленты — у КЛИЕНТА, её пишет шина из FeedFacts. payload называет
    # адреса, а не имена: стадии переименовываемы, лента бессрочна.
    rows = feed_rows(owner, pipelines)
    assert len(rows) == 1, rows
    tool, body, payload, action_id = rows[0]
    assert tool == "deal.create"
    assert body == "Поставка щитов"
    assert payload == {"deal_id": str(deal_id), "stage_id": str(stages["Переговоры"])}
    assert action_id == created.json()["action_id"]

    assert images_of(owner, pipelines) == [("I", created.json()["action_id"])]


async def test_a_repeated_idempotency_key_creates_one_deal(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Двойной клик по «Создать сделку» — одна сделка и одна строка журнала.

    Предмет — сквозная идемпотентность ШИНЫ по ``Idempotency-Key``, а не
    чистота обработчика: повторяется HTTP-подача, а не вызов функции.
    """
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    deal_id, key = uuid.uuid4(), f"deal-create-{uuid.uuid4()}"
    first = await create_deal(client, client_id, deal_id=deal_id, key=key)
    second = await create_deal(client, client_id, deal_id=deal_id, key=key)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["action_id"] == second.json()["action_id"]

    assert len(deals_of(owner, pipelines)) == 1, "повтор ключа дал вторую сделку"
    assert action_rows(owner, pipelines) == before + 1
    assert len(feed_rows(owner, pipelines)) == 1


async def test_an_amount_without_a_currency_is_refused_by_the_field_not_by_the_database(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """422 с именем поля ``currency``, а не ``CheckViolation`` из базы.

    Человек, заполняющий Sheet «Новая сделка», обязан узнать, КАКОЕ поле не
    заполнено. Отказ приходит валидатором модели — до транзакции, поэтому ни
    сделки, ни строки журнала после него нет.
    """
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    refused = await create_deal(client, client_id, amount="450000.50")
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert any("currency" in str(item.get("loc", ())) for item in detail), detail
    assert AMOUNT_WITHOUT_CURRENCY in str(detail), detail

    assert deals_of(owner, pipelines) == []
    assert action_rows(owner, pipelines) == before, "отказ валидатора не оставляет журнала"


async def test_the_amount_arrives_in_rubles_and_is_stored_unchanged_through_the_command(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Единица суммы ЧЕРЕЗ КОМАНДУ: ``450000.50`` в теле — ``450000.50`` в столбце.

    Четвёртый узел единицы (``10-03`` держит три на схеме). Проба срывом —
    домножение на 100 в обработчике: узел обязан покраснеть числом, которое
    выглядит суммой (``45000050.00``), а не ошибкой драйвера.
    """
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    created = await create_deal(client, client_id, amount=str(KNOWN_AMOUNT), currency="RUB")
    assert created.status_code == 200, created.text
    (deal,) = deals_of(owner, pipelines)
    assert deal[4] == KNOWN_AMOUNT, f"единица суммы сместилась: {deal[4]} против {KNOWN_AMOUNT}"
    assert deal[5] == "RUB"


async def test_a_blank_title_is_refused_by_the_model_with_the_field_named(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``validate_title`` стоит валидатором модели: 422 и имя поля ``title``."""
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    blank = await create_deal(client, client_id, "   ")
    assert blank.status_code == 422, blank.text
    assert any("title" in str(item.get("loc", ())) for item in blank.json()["detail"])
    assert deals_of(owner, pipelines) == []


async def test_a_client_of_another_tenant_answers_with_the_same_words_as_a_missing_one(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Отказ не является оракулом: «чужой» и «нет» — один статус и одно тело.

    Чужой клиент заводится в свежем тенанте владельцем (RLS его от прикладной
    роли скроет), и оба ответа сравниваются ДРУГ С ДРУГОМ, а не с литералом: у
    литерала нет свойства «неразличимы», у пары есть.
    """
    seed_funnel(owner, pipelines)
    await login(client, pipelines.admin)

    foreign_tenant = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (foreign_tenant, f"d-{foreign_tenant.hex[:12]}", "Чужой контур"),
    )
    try:
        foreign_client = client_of(owner, foreign_tenant)
        alien = await create_deal(client, foreign_client)
        missing = await create_deal(client, uuid.uuid4())
    finally:
        for table in ("public.client", "app.app_user"):
            owner.execute(f"delete from {table} where tenant_id = %s", (foreign_tenant,))
        owner.execute("delete from app.tenant where id = %s", (foreign_tenant,))

    assert alien.status_code == 404, alien.text
    assert missing.status_code == 404, missing.text
    assert alien.json() == missing.json(), "два отказа различимы — это оракул существования"
    assert deals_of(owner, pipelines) == []


async def test_a_deal_needs_a_living_pipeline_with_a_living_stage_and_says_which_is_missing(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Порядок проверок: клиент → воронка жива → живая стадия есть. Два разных слова."""
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    no_pipeline = await create_deal(client, client_id)
    assert no_pipeline.status_code == 400, no_pipeline.text
    assert no_pipeline.json()["detail"] == NO_LIVE_PIPELINE

    pipeline_id, stages = seed_funnel(owner, pipelines, ("Единственная",))
    owner.execute(
        "update app.stage set archived_at = now() where id = %s", (stages["Единственная"],)
    )
    no_stage = await create_deal(client, client_id)
    assert no_stage.status_code == 400, no_stage.text
    assert no_stage.json()["detail"] == NO_LIVE_STAGE

    owner.execute("update app.pipeline set archived_at = now() where id = %s", (pipeline_id,))
    archived = await create_deal(client, client_id)
    assert archived.status_code == 400, archived.text
    assert archived.json()["detail"] == NO_LIVE_PIPELINE
    assert deals_of(owner, pipelines) == []


async def test_reverting_the_creation_removes_the_deal_by_the_generic_mechanism(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат создания — ``action.revert`` через шину; обратное к ``I`` есть DELETE.

    Компенсации у команды нет и не нужно: грант ``delete`` выдан ревизией
    ``0036`` ровно под этот путь.
    """
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)

    created = await create_deal(client, client_id)
    assert created.status_code == 200, created.text
    assert len(deals_of(owner, pipelines)) == 1

    reverted = await send(
        client,
        "action.revert",
        {"action_id": created.json()["action_id"], "subject_id": str(client_id)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()["outcome"] == "ok"
    assert deals_of(owner, pipelines) == [], "откат создания оставил сделку"
    assert [op for op, _ in images_of(owner, pipelines)] == ["I", "D"]


# ---------------------------------------------------------------------------
# deal.update — три поля, и ни стадии, ни клиента-приёмника среди них
# ---------------------------------------------------------------------------


async def update_deal(
    http: AsyncClient, client_id: uuid.UUID, deal_id: uuid.UUID, **fields: Any
) -> Any:
    """Поправить сделку. Подаются ТОЛЬКО названные поля — в этом предмет узлов."""
    return await send(
        http,
        "deal.update",
        {"deal_id": str(deal_id), "client_id": str(client_id), **fields},
        key=f"deal-update-{uuid.uuid4()}",
    )


async def a_deal(
    http: AsyncClient, owner: psycopg.Connection[TupleRow], contour: Contour, **fields: Any
) -> tuple[uuid.UUID, uuid.UUID, dict[str, uuid.UUID]]:
    """Воронка, клиент, сделка через команду. Возвращает ``(client_id, deal_id, stages)``."""
    _, stages = seed_funnel(owner, contour)
    client_id = seed_client(owner, contour)
    await login(http, contour.admin)
    deal_id = uuid.uuid4()
    created = await create_deal(http, client_id, deal_id=deal_id, **fields)
    assert created.status_code == 200, created.text
    return client_id, deal_id, stages


def test_deal_update_has_exactly_five_fields_and_neither_the_stage_nor_a_client_receiver() -> None:
    """Состав полей — и есть решение: правка не двигает стадию и не перевешивает сделку.

    Для стадии — отдельная команда с отдельным правом (``deal.move_stage``,
    ``10-10``); для клиента команды нет вовсе — только ``client.merge``
    (``10-17``, ревизия ``0038``). ``client_id`` здесь — АДРЕС сделки (субъект
    ленты), а не приёмник: ровно пять полей, и ``stage_id`` среди них нет.
    """
    registry = load_all()
    assert "deal.update" in registry, "deal.update не зарегистрирована"
    command = registry["deal.update"]
    assert set(command.model_fields) == {"deal_id", "client_id", "title", "amount", "currency"}
    meta = command.Meta
    assert meta.surfaces == frozenset({"api"}), meta.surfaces
    assert str(meta.reversibility) == "reversible"
    assert meta.subject.kind == "client" and meta.subject.field == "client_id"
    assert meta.idempotency == "required"
    assert meta.capability == "deal:update", "право — своё, не deal:create и не deal:move_stage"


async def test_an_update_of_the_title_writes_one_feed_row_naming_the_changed_fields(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Правка имени: одна строка журнала, одна строка ленты, ``changed == ["title"]``.

    Значений в ``payload`` нет — блок «было → стало» строится из
    ``audit.change_log``, и второй дом тех же значений разошёлся бы с первым.
    """
    client_id, deal_id, _ = await a_deal(
        client, owner, pipelines, amount=str(KNOWN_AMOUNT), currency="RUB"
    )
    before = action_rows(owner, pipelines)

    updated = await update_deal(client, client_id, deal_id, title="  Поставка щитов, этап 2 ")
    assert updated.status_code == 200, updated.text
    assert updated.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before + 1

    (deal,) = deals_of(owner, pipelines)
    assert deal[3:] == ("Поставка щитов, этап 2", KNOWN_AMOUNT, "RUB")

    rows = feed_rows(owner, pipelines)
    assert len(rows) == 2, rows
    tool, body, payload, action_id = rows[-1]
    assert tool == "deal.update"
    assert body == "Поставка щитов, этап 2"
    assert payload == {"deal_id": str(deal_id), "changed": ["title"]}
    assert action_id == updated.json()["action_id"]
    assert [op for op, _ in images_of(owner, pipelines)] == ["I", "U"]


async def test_a_field_that_is_not_given_is_not_touched(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Не подали» ⇒ сумма и валюта не менялись — первая половина различия."""
    client_id, deal_id, _ = await a_deal(
        client, owner, pipelines, amount=str(KNOWN_AMOUNT), currency="RUB"
    )
    updated = await update_deal(client, client_id, deal_id, title="Иное имя")
    assert updated.status_code == 200, updated.text
    (deal,) = deals_of(owner, pipelines)
    assert deal[4:] == (KNOWN_AMOUNT, "RUB"), "неподанное поле тронуто"


async def test_a_null_amount_clears_the_amount_and_leaves_the_currency(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Подали ``null``» ⇒ сумму сняли; валюта ОСТАЁТСЯ — решение, принятое явно.

    Валюта сделки — свойство переговоров, а не суммы: Sheet «Новая сделка»
    позволяет выбрать валюту до суммы, и снятие суммы не должно молча уносить
    выбор. Сегмент денег на карточке исчезает по ``amount is null``
    (``10-UI-SPEC § Деньги``), валюта без суммы — законное состояние базы.
    """
    client_id, deal_id, _ = await a_deal(
        client, owner, pipelines, amount=str(KNOWN_AMOUNT), currency="RUB"
    )
    cleared = await update_deal(client, client_id, deal_id, amount=None)
    assert cleared.status_code == 200, cleared.text
    (deal,) = deals_of(owner, pipelines)
    assert deal[4:] == (None, "RUB"), "снятие суммы обязано оставить валюту"
    assert feed_rows(owner, pipelines)[-1][2]["changed"] == ["amount"]


async def test_the_pair_rule_is_checked_on_the_resulting_pair_not_on_the_submitted_one(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сумма к сделке С валютой — законна; сумма к сделке БЕЗ валюты — отказ.

    Оба случая подают ОДНО И ТО ЖЕ тело (только ``amount``); различается
    сделка. Проверка на поданной паре отвергла бы первый случай, проверка в базе
    ответила бы на второй ``CheckViolation``.
    """
    seed_funnel(owner, pipelines)
    client_id = seed_client(owner, pipelines)
    await login(client, pipelines.admin)
    with_currency, without = uuid.uuid4(), uuid.uuid4()
    priced = await create_deal(client, client_id, deal_id=with_currency, currency="RUB")
    assert priced.status_code == 200, priced.text
    bare = await create_deal(client, client_id, deal_id=without)
    assert bare.status_code == 200, bare.text

    legal = await update_deal(client, client_id, with_currency, amount="1000.00")
    assert legal.status_code == 200, legal.text

    refused = await update_deal(client, client_id, without, amount="1000.00")
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == AMOUNT_WITHOUT_CURRENCY

    deals = {deal[0]: deal[4:] for deal in deals_of(owner, pipelines)}
    assert deals == {with_currency: (Decimal("1000.00"), "RUB"), without: (None, None)}


async def test_a_repeated_submission_of_the_same_values_writes_no_feed_row(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пустой дифф — не действие: строки ленты нет, образа аудита нет.

    Решение принято явно (докстрока ``deal_update.py``): строка «Сделка
    поправлена» без единого изменившегося поля засоряла бы бессрочную историю
    (T-10-06-05). Список изменившихся полей берётся из результата ``UPDATE``,
    и у поданного тем же значением поля он пуст. Строка ЖУРНАЛА при этом есть —
    попытка была, и след её полный.
    """
    client_id, deal_id, _ = await a_deal(client, owner, pipelines, title="Поставка щитов")
    before_actions = action_rows(owner, pipelines)
    before_feed = feed_rows(owner, pipelines)
    before_images = images_of(owner, pipelines)

    same = await update_deal(client, client_id, deal_id, title="Поставка щитов")
    assert same.status_code == 200, same.text
    assert same.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before_actions + 1, "попытка обязана оставить журнал"
    assert feed_rows(owner, pipelines) == before_feed, "пустой дифф написал строку ленты"
    assert images_of(owner, pipelines) == before_images, "пустой дифф оставил образ аудита"


async def test_reverting_an_update_restores_the_changed_columns_and_leaves_the_stage_alone(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат правки — обратный дифф ИМЕННО изменившихся колонок; ``stage_id`` не трогается.

    Стадия сдвинута владельцем МЕЖДУ созданием и правкой (как это сделал бы
    ``deal.move_stage``): откат правки, вернувший стадию к моменту создания,
    откатил бы чужое действие.
    """
    client_id, deal_id, stages = await a_deal(
        client, owner, pipelines, amount=str(KNOWN_AMOUNT), currency="RUB"
    )
    owner.execute("update app.deal set stage_id = %s where id = %s", (stages["Договор"], deal_id))

    updated = await update_deal(client, client_id, deal_id, title="Иное имя", amount="1.00")
    assert updated.status_code == 200, updated.text
    (changed,) = deals_of(owner, pipelines)
    assert changed[2:] == (stages["Договор"], "Иное имя", Decimal("1.00"), "RUB")

    reverted = await send(
        client,
        "action.revert",
        {"action_id": updated.json()["action_id"], "subject_id": str(client_id)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()["outcome"] == "ok"
    (restored,) = deals_of(owner, pipelines)
    assert restored[2:] == (stages["Договор"], "Поставка щитов", KNOWN_AMOUNT, "RUB"), (
        "откат обязан вернуть имя и сумму и НЕ трогать стадию"
    )


async def test_a_deal_of_another_client_answers_with_the_same_words_as_a_missing_one(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сделка под ЧУЖИМ адресом клиента и несуществующая — один статус, одно тело."""
    client_id, deal_id, _ = await a_deal(client, owner, pipelines)
    # Второй клиент того же тенанта — ВИДИМЫЙ админу (тот же ответственный) и
    # без ИНН: `seed_client` упёрся бы в `client_tenant_inn_uq`, а `client_of`
    # завёл бы карточку под чужим ответственным, которую RLS скрыла бы, — и
    # узел мерил бы видимость клиента, а не адрес сделки.
    other_client = uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (
            other_client,
            pipelines.tenant_id,
            "ООО «Ветропарк»",
            "Ветропарк",
            pipelines.admin.user_id,
        ),
    )

    misaddressed = await update_deal(client, other_client, deal_id, title="Иное имя")
    missing = await update_deal(client, client_id, uuid.uuid4(), title="Иное имя")
    assert misaddressed.status_code == 400, misaddressed.text
    assert missing.status_code == 400, missing.text
    assert misaddressed.json() == missing.json()
    assert misaddressed.json()["detail"] == DEAL_UNKNOWN
    assert deals_of(owner, pipelines)[0][3] == "Поставка щитов", "чужой адрес поправил сделку"


async def test_update_refuses_a_blank_title_and_a_malformed_currency_by_the_model(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Те же чистые правила стоят валидаторами: 422 с именем поля, до транзакции."""
    client_id, deal_id, _ = await a_deal(client, owner, pipelines)
    before = action_rows(owner, pipelines)

    blank = await update_deal(client, client_id, deal_id, title="   ")
    assert blank.status_code == 422, blank.text
    assert any("title" in str(item.get("loc", ())) for item in blank.json()["detail"])

    malformed = await update_deal(client, client_id, deal_id, currency="rub")
    assert malformed.status_code == 422, malformed.text
    assert any("currency" in str(item.get("loc", ())) for item in malformed.json()["detail"])
    assert action_rows(owner, pipelines) == before


# ---------------------------------------------------------------------------
# Права — по декларации: три роли людей, ни одного у агента
# ---------------------------------------------------------------------------


def test_the_agent_role_carries_neither_deal_capability_by_declaration() -> None:
    """``deal:create`` и ``deal:update`` — у ADMIN, HEAD, MANAGER; у AGENT — ни одного.

    Дефолт контракта — те же роли, что видят карточку (``10-UI-SPEC``, открытый
    вопрос 7). Агенту право заводить сделку нечем применить (поверхности
    ``agent`` у ``deal.create`` нет), а право править сумму ему не выдаётся
    решением: P10-12.
    """
    both = {capability("deal:create"), capability("deal:update")}
    for role in (Role.ADMIN, Role.HEAD, Role.MANAGER):
        assert both <= capabilities_of(role), f"{role}: нет прав на сделку"
    assert not (both & capabilities_of(Role.AGENT)), "агент получил право на сделку"
