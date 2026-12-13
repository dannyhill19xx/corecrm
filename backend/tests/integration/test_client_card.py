"""CLIENT-01: карточка отдаёт реквизиты, лица, ответственного и кастомные поля.

Строка карты `01-VALIDATION.md`: «Карточка отдаёт реквизиты, лица,
ответственного, кастомные поля одним запросом» → `pytest
tests/integration/test_client_card.py -x`.

**«Одним запросом» проверяется счётчиком, а не глазами.** Карточка, собранная
четырьмя обращениями, выглядит и работает одинаково с карточкой, собранной
одним, — ровно до трёхлетней истории и двухсот клиентов. Поэтому тест
подставляет обёртку над транзакцией, считающую вызовы, и утверждает `== 1`.
Обёртка удовлетворяет тому же порту `corecrm.app.ports.UnitOfWork`, что и
соединение psycopg, — то есть проверяется тот же путь, которым ходит продукт.

Все обращения идут **ролью приложения** `corecrm_app`, а данные заводятся через
`unit_of_work`, то есть по пути продукта: в режиме testcontainers владелец
является суперпользователем и RLS обходит, поэтому проверка изоляции его
соединением была бы вакуумной.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, LiteralString

import psycopg
import pytest

from corecrm.adapters.db.uow import Database
from corecrm.app.queries.client_card import client_card
from corecrm.domain.actor import Actor
from corecrm.domain.client import INVALID_TAX_ID, TAX_ID_CONSTRAINT, is_tax_id_conflict
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.slow, pytest.mark.db]

LEGAL_NAME = (
    "Общество с ограниченной ответственностью «Производственное объединение Северный Стандарт»"
)


class CountingUnitOfWork:
    """Обёртка над транзакцией, считающая запросы. Удовлетворяет порту `UnitOfWork`.

    Существует ради одного утверждения: карточка собирается **одним**
    обращением к базе. Считать запросы на стороне соединения psycopg было бы
    сложнее и хрупче — там же живёт постановка тенант-контекста, которую
    карточка не совершает.
    """

    def __init__(self, connection: psycopg.AsyncConnection[Any]) -> None:
        self._connection = connection
        self.calls: list[str] = []

    async def execute(
        self,
        query: LiteralString,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
        /,
    ) -> Any:
        self.calls.append(query)
        return await self._connection.execute(query, params)


@dataclass(frozen=True, slots=True)
class Fixture:
    """Один тенант с клиентом, ответственным и тремя контактными лицами."""

    actor: Actor
    client_id: ClientId
    other_tenant_actor: Actor
    other_tenant_client_id: ClientId


def _with_credentials(url: str, user: str, password: str) -> str:
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"


@pytest.fixture
def app_role_url(migrated_db: str) -> str:
    """DSN роли приложения.

    Пароль ставится в **функциональной** фикстуре, а не сессионной: несколько
    тестовых модулей задают его независимо, и сессионная область означала бы,
    что порядок файлов в прогоне влияет на то, какой пароль действует.
    """
    password = f"card{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return _with_credentials(migrated_db, APP_ROLE, password)


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=2)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


def _actor() -> Actor:
    return Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset({"client:read"}),
    )


async def _seed_tenant(database: Database, actor: Actor, *, with_contacts: bool) -> ClientId:
    client_id = ClientId(uuid.uuid4())
    async with database.unit_of_work(actor) as connection:
        await connection.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(actor.tenant), f"t-{actor.tenant.hex[:12]}", "Тенант карточки"),
        )
        await connection.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (
                str(actor.id),
                str(actor.tenant),
                f"u-{actor.id.hex[:12]}@example.test",
                "Анна Ковалёва",
            ),
        )
        await connection.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, inn, kpp,"
            " ogrn, legal_address, responsible_user_id, extensions, last_activity_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())",
            (
                str(client_id),
                str(actor.tenant),
                LEGAL_NAME,
                "Северный Стандарт",
                "8270044290",
                "289143955",
                "1087073414801",
                "127015, Москва, ул. Новодмитровская, д. 2, корп. 1, офис 412",
                str(actor.id),
                '{"contract_type": "Рамочный", "stage_budget": 4850000}',
            ),
        )
        if with_contacts:
            for full_name, role_title in (
                ("Марина Соколова", "руководитель проекта"),
                ("Игорь Лаптев", "технический директор"),
                ("Ольга Черных", "бухгалтерия"),
            ):
                await connection.execute(
                    "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
                    " values (%s, %s, %s, %s, %s)",
                    (str(uuid.uuid4()), str(actor.tenant), str(client_id), full_name, role_title),
                )
    return client_id


@pytest.fixture
async def seeded(database: Database, migrated_db: str) -> AsyncIterator[Fixture]:
    mine, theirs = _actor(), _actor()
    my_client = await _seed_tenant(database, mine, with_contacts=True)
    their_client = await _seed_tenant(database, theirs, with_contacts=False)
    try:
        yield Fixture(
            actor=mine,
            client_id=my_client,
            other_tenant_actor=theirs,
            other_tenant_client_id=their_client,
        )
    finally:
        for actor in (mine, theirs):
            async with database.unit_of_work(actor) as connection:
                await connection.execute("delete from public.contact")
                await connection.execute("delete from public.client")
                await connection.execute("delete from app.app_user")
            with psycopg.connect(migrated_db, autocommit=True) as registry:
                # Строку реестра снимает ВЛАДЕЛЕЦ: с ревизии 0047 у роли приложения нет
                # `delete` на app.tenant (надгробие и снятие контура — операция владельца).
                registry.execute("delete from app.tenant where id = %s", (str(actor.tenant),))


# ---------------------------------------------------------------------------


async def test_the_card_carries_requisites_contacts_responsible_and_extensions(
    database: Database, seeded: Fixture
) -> None:
    """Строка CLIENT-01: всё, что показывает правая полка карточки, приходит разом."""
    async with database.unit_of_work(seeded.actor) as connection:
        card = await client_card(connection, seeded.client_id)

    assert card is not None
    assert card.legal_name == LEGAL_NAME
    assert card.short_name == "Северный Стандарт"
    assert (card.inn, card.kpp, card.ogrn) == ("8270044290", "289143955", "1087073414801")
    assert card.legal_address is not None and "Новодмитровская" in card.legal_address

    assert card.responsible.display_name == "Анна Ковалёва"
    assert card.responsible.user_id == seeded.actor.id

    assert [contact.full_name for contact in card.contacts] == [
        "Игорь Лаптев",
        "Марина Соколова",
        "Ольга Черных",
    ]
    assert [contact.role_title for contact in card.contacts] == [
        "технический директор",
        "руководитель проекта",
        "бухгалтерия",
    ]

    # `extensions` отдаётся уже сейчас, хотя определения полей приезжают планом
    # 01-13: форма ответа карточки не должна меняться между волнами.
    assert card.extensions == {"contract_type": "Рамочный", "stage_budget": 4850000}


async def test_the_card_is_assembled_in_exactly_one_query(
    database: Database, seeded: Fixture
) -> None:
    """Критерий приёмки: одно обращение к БД, а не четыре.

    Считается не «сколько строк SQL написано», а сколько раз обращались к
    транзакции: джойн, спрятанный в цикл по контактным лицам, дал бы N+1 и был
    бы неотличим на шести элементах.
    """
    async with database.unit_of_work(seeded.actor) as connection:
        counting = CountingUnitOfWork(connection)
        card = await client_card(counting, seeded.client_id)

    assert card is not None
    assert len(counting.calls) == 1, (
        f"карточка собрана {len(counting.calls)} запросами: {counting.calls}"
    )


async def test_a_client_without_contacts_returns_an_empty_list_not_null(
    database: Database, seeded: Fixture
) -> None:
    """Отсутствие лиц — пустой список, а не `null`.

    `null` заставил бы каждый потребитель писать защиту, и первый забывший
    получил бы пустой экран вместо секции «Контактных лиц нет».
    """
    async with database.unit_of_work(seeded.other_tenant_actor) as connection:
        card = await client_card(connection, seeded.other_tenant_client_id)

    assert card is not None
    assert card.contacts == []


async def test_a_missing_id_yields_nothing(database: Database, seeded: Fixture) -> None:
    """Несуществующий идентификатор — `None`, а не исключение и не пустая карточка."""
    async with database.unit_of_work(seeded.actor) as connection:
        card = await client_card(connection, ClientId(uuid.uuid4()))
    assert card is None


async def test_a_card_of_another_tenant_is_indistinguishable_from_a_missing_one(
    database: Database, seeded: Fixture
) -> None:
    """D-18: чужая запись не «закрыта», её не существует.

    Ответ обязан совпадать с ответом на несуществующий идентификатор — иначе
    различие само сообщает, что запись есть.
    """
    async with database.unit_of_work(seeded.actor) as connection:
        foreign = await client_card(connection, seeded.other_tenant_client_id)
        missing = await client_card(connection, ClientId(uuid.uuid4()))

    assert foreign is None
    assert foreign == missing


async def test_the_inn_uniqueness_violation_is_neutral(database: Database, seeded: Fixture) -> None:
    """T-01-07-01 / Pitfall 6: конфликт ИНН не называет владельца значения.

    Провоцируется **настоящее** нарушение в базе, а не синтезированное
    исключение: имя ограничения — единственное, по чему обработчик отличает
    «занятый ИНН» от любого другого конфликта, и опечатка в нём выявляется
    только так.
    """
    async with database.unit_of_work(seeded.actor) as connection:
        with pytest.raises(psycopg.errors.UniqueViolation) as conflict:
            await connection.execute(
                "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
                " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
                (
                    str(uuid.uuid4()),
                    str(seeded.actor.tenant),
                    "ООО «Дубль по ИНН»",
                    "Дубль",
                    "8270044290",
                    str(seeded.actor.id),
                ),
            )

    constraint = conflict.value.diag.constraint_name
    assert constraint == TAX_ID_CONSTRAINT
    assert is_tax_id_conflict(constraint) is True
    # Тот же текст, что при неверной контрольной сумме — см.
    # tests/unit/test_ru_identifiers.py::test_a_bad_checksum_and_a_taken_inn_produce_the_same_text
    assert INVALID_TAX_ID == "Проверьте ИНН — значение не подходит."
