"""PLAT-01: кастомное поле доходит до карточки, API и контракта агента.

Три узла карты валидации (`01-VALIDATION.md`) живут здесь и названы дословно:
``test_field_reaches_tool_schema``, ``test_enum_schema``,
``test_visible_immediately``. Ими закрывается D-11 — способ проверить PLAT-01 в
фазе, где агента ещё нет: потребителя схемы не существует, но генератор схемы
существует, и он либо порождает нужную форму, либо нет.

**Почему генератор — не заглушка.** Заглушка выдаёт себя за работающий путь.
Здесь путь работает целиком: определение заводится командой через шину, попадает
в БД под RLS, читается запросом и превращается в JSON Schema, которую фаза 5
скормит GBNF. Отсутствует только последний потребитель, и его отсутствие
объявлено, а не спрятано.

**Часть узлов не ходит в БД вовсе** — генератор чистый, и проверять форму схемы
на живом PostgreSQL значило бы платить контейнером за арифметику. Узлы,
помеченные ``slow``/``db``, проверяют то, что без базы не проверяется: RLS,
аудит, право, немедленную видимость через HTTP.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient

from corecrm.app.custom_fields import (
    JSON_SCHEMA_BY_TYPE,
    CustomFieldDef,
    extensions_schema,
    validate_extensions,
)
from corecrm.domain.client import ClientInvariantError
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send


# ---------------------------------------------------------------------------
# Чистая половина: генератор схемы. Базы не требует.
# ---------------------------------------------------------------------------


def define(**overrides: Any) -> CustomFieldDef:
    """Определение поля с разумными умолчаниями. Только для тестов."""
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "entity": "client",
        "key": "stage_budget",
        "label": "Бюджет этапа",
        "field_type": "number",
        "required": False,
        "options": {},
        "default_value": None,
        "position": 0,
        "agent_writable": True,
        "archived_at": None,
    }
    base.update(overrides)
    return CustomFieldDef(**base)


def test_there_are_exactly_five_types() -> None:
    """Пять типов и ровно пять (D-09).

    Заголовок D-09 говорит «четыре», список перечисляет пять и объясняет
    каждый. Шестой тип, приехавший «заодно», означал бы, что схема агента
    получила конструкцию, которую GBNF в фазе 4 видит впервые.
    """
    assert set(JSON_SCHEMA_BY_TYPE) == {"string", "number", "date", "enum", "reference"}


def test_no_pcre_shortcuts_in_generated_patterns() -> None:
    """Ни один сгенерированный ``pattern`` не содержит ``\\d``, ``\\w``, ``\\s``.

    JSON Schema → GBNF в llama.cpp **не поддерживает** PCRE-шорткаты и молча
    пропускает неподдержанное (`CLAUDE.md § What NOT to Use`, issue #22314).
    То есть схема с ``^\\d{4}-\\d{2}-\\d{2}$`` сгенерируется без ошибок, ход
    агента упадёт в фазе 4, и причина будет в решении, принятом здесь.

    Проверяются **все** типы, а не только дата: `reference` тоже несёт
    ``pattern``, и следующий, кто его перепишет «покороче», наступит туда же.
    """
    defs = [
        define(key="a_string", field_type="string", options={"max_length": 120}, position=0),
        define(key="b_number", field_type="number", position=1),
        define(key="c_date", field_type="date", position=2),
        define(key="d_enum", field_type="enum", options={"values": ["Один", "Два"]}, position=3),
        define(
            key="e_reference",
            field_type="reference",
            options={"target_entity": "client"},
            agent_writable=True,
            position=4,
        ),
    ]
    schema = extensions_schema(defs, for_agent=False)

    patterns = [
        (key, str(prop["pattern"]))
        for key, prop in schema["properties"].items()
        if "pattern" in prop
    ]
    assert patterns, "ни одного pattern не сгенерировано — проверять нечего"

    offenders = [
        f"{key}: {pattern}"
        for key, pattern in patterns
        if any(shortcut in pattern for shortcut in ("\\d", "\\w", "\\s", "\\b"))
    ]
    assert offenders == [], (
        "PCRE-шорткаты в JSON Schema молча выбрасываются трансляцией в GBNF "
        f"(llama.cpp), и tool-call ломается без ошибки при генерации: {offenders}"
    )


def test_the_date_pattern_is_written_with_explicit_character_classes() -> None:
    """Дата — ``^[0-9]{4}-[0-9]{2}-[0-9]{2}$``, дословно."""
    schema = JSON_SCHEMA_BY_TYPE["date"]({})
    assert schema == {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}


def test_enum_keeps_the_order_the_administrator_gave() -> None:
    """Порядок значений не пересортировывается по алфавиту.

    «Фикс» < «Абонемент» по алфавиту, но администратор перечислил их иначе, и
    список значений — это его решение, а не наше представление о порядке.
    """
    values = ["Фикс", "Time&Material", "Абонемент"]
    field = define(key="contract_type", field_type="enum", options={"values": values})
    schema = extensions_schema([field], for_agent=True)
    assert schema["properties"]["contract_type"]["enum"] == values


def test_the_property_order_is_stable_and_follows_position_then_key() -> None:
    """Порядок свойств стабилен — это требование `CLAUDE.md § 1`, а не эстетика.

    Блок tool-схем обязан быть **стабильным префиксом**: переупорядочивание
    между шагами обнуляет KV-кэш, и каждый шаг агента снова платит ~49 с
    prefill. Порядок задан парой ``(position, key)``, а не порядком строк из
    базы и не порядком вставки.
    """
    defs = [
        define(key="zulu", position=1),
        define(key="alpha", position=1),
        define(key="omega", position=0),
    ]
    forward = list(extensions_schema(defs, for_agent=True)["properties"])
    backward = list(extensions_schema(list(reversed(defs)), for_agent=True)["properties"])

    assert forward == ["omega", "alpha", "zulu"]
    assert forward == backward, "порядок свойств зависит от порядка входа — префикс нестабилен"


def test_an_archived_field_disappears_from_the_schema() -> None:
    """Архивированное поле уходит из схемы. Значения при этом остаются в данных."""
    alive = define(key="alive", position=0)
    archived = define(key="archived", position=1, archived_at="2026-08-08T00:00:00+00:00")

    schema = extensions_schema([alive, archived], for_agent=False)
    assert set(schema["properties"]) == {"alive"}


def test_a_reference_is_not_written_by_the_agent_but_is_present_for_the_api() -> None:
    """`reference` по умолчанию агенту не отдаётся, а API его показывает.

    Ссылка тянет права видимости (D-09/D-17), и отдавать модели сырой UUID —
    приглашение к галлюцинации идентификаторов. Флаг оставлен: фаза 5 решит,
    вводить ли двухшаговый «найти → выбрать».
    """
    field = define(
        key="acceptance_owner",
        field_type="reference",
        options={"target_entity": "client"},
        agent_writable=False,
    )
    assert "acceptance_owner" in extensions_schema([field], for_agent=False)["properties"]
    assert "acceptance_owner" not in extensions_schema([field], for_agent=True)["properties"]


def test_the_schema_forbids_properties_it_did_not_declare() -> None:
    """``additionalProperties: false`` — рубеж против массового присвоения."""
    schema = extensions_schema([define()], for_agent=True)
    assert schema["additionalProperties"] is False


def test_unknown_extension_key_is_rejected() -> None:
    """Неизвестный ключ ОТВЕРГАЕТСЯ, а не игнорируется (T-01-13-01).

    Молча выброшенный ключ означает, что вызывающий считает поле сохранённым, а
    его нет. Молча принятый — что в карточку попали данные, которые никто не
    сможет ни показать, ни провалидировать, ни найти.
    """
    defs = [define(key="stage_budget")]
    with pytest.raises(ClientInvariantError) as rejected:
        validate_extensions({"stage_budget": 10, "чужое": "значение"}, defs)
    assert rejected.value.field == "чужое"


def test_validation_follows_the_registered_schema_per_type() -> None:
    """Значение проверяется по типу, объявленному администратором."""
    defs = [
        define(key="stage_budget", field_type="number", position=0),
        define(key="stage_due_date", field_type="date", position=1),
        define(
            key="contract_type",
            field_type="enum",
            options={"values": ["Фикс", "Абонемент"]},
            position=2,
        ),
        define(key="terms_note", field_type="string", options={"max_length": 5}, position=3),
    ]

    clean = validate_extensions(
        {
            "stage_budget": 100.5,
            "stage_due_date": "2026-08-08",
            "contract_type": "Фикс",
            "terms_note": "мало",
        },
        defs,
    )
    assert clean["stage_budget"] == 100.5

    for values, field in (
        ({"stage_budget": "сто"}, "stage_budget"),
        ({"stage_due_date": "08.08.2026"}, "stage_due_date"),
        ({"contract_type": "Другое"}, "contract_type"),
        ({"terms_note": "слишком длинное"}, "terms_note"),
    ):
        with pytest.raises(ClientInvariantError) as rejected:
            validate_extensions(values, defs)
        assert rejected.value.field == field


def test_an_archived_field_cannot_be_written_but_its_value_survives() -> None:
    """Архивированное поле — не путь записи, но и не потеря данных."""
    archived = define(key="legacy", archived_at="2026-08-08T00:00:00+00:00")
    with pytest.raises(ClientInvariantError):
        validate_extensions({"legacy": 1}, [archived])


def test_null_clears_a_value_rather_than_failing_validation() -> None:
    """`null` — это «значения нет», а не «значение неверного типа»."""
    assert validate_extensions({"stage_budget": None}, [define()]) == {"stage_budget": None}


# ---------------------------------------------------------------------------
# Половина, которой нужна живая БД.
# ---------------------------------------------------------------------------


@pytest.fixture
def fields(domain: Contour, migrated_db: str) -> Iterator[Contour]:
    """Контур, из которого после теста убраны определения полей.

    Обязательна по той же причине, по которой существует ``wipe_domain``:
    ``app.custom_field_def`` ссылается на ``app.tenant``, а фикстура ``contour``
    в конце удаляет тенант. Зависимость от ``domain`` задаёт порядок разбора —
    определения исчезают раньше клиентов, клиенты раньше людей, люди раньше
    тенанта. **То же обязательство переходит любому плану, который заведёт
    таблицу со ссылкой на тенант** (для сида оно уже закодировано в
    ``loader.WIPE_ORDER`` и проверяется по ``pg_constraint``).
    """
    yield domain
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("delete from app.custom_field_def where tenant_id = %s", (domain.tenant_id,))


async def create_field(http: AsyncClient, **payload: Any) -> Any:
    """Завести поле через единственный путь записи."""
    body: dict[str, Any] = {
        "field_id": str(uuid.uuid4()),
        "entity": "client",
        "required": False,
        "options": {},
        "position": 0,
        **payload,
    }
    return await send(http, "custom_field.create", body)


@pytest.mark.slow
@pytest.mark.db
async def test_field_reaches_tool_schema(client: AsyncClient, fields: Contour) -> None:
    """Строка PLAT-01 (D-11): новое поле появляется в сгенерированной tool-схеме.

    Дословно узел исследования: поле заводится командой, и свойство немедленно
    присутствует в схеме инструмента ``client.update_fields`` — с типом и
    русским ``title``.
    """
    await login(client, fields.admin)
    created = await create_field(
        client, key="stage_budget", label="Бюджет этапа", field_type="number"
    )
    assert created.status_code == 200, created.text

    tools = await client.get("/api/meta/tools")
    assert tools.status_code == 200, tools.text

    schema = next(tool for tool in tools.json()["tools"] if tool["name"] == "client.update_fields")
    props = schema["parameters"]["properties"]["fields"]["properties"]
    assert props["stage_budget"] == {"type": "number", "title": "Бюджет этапа"}


@pytest.mark.slow
@pytest.mark.db
async def test_enum_schema(client: AsyncClient, fields: Contour) -> None:
    """Строка PLAT-01: enum-поле даёт закрытый ``enum``, порядок сохранён."""
    await login(client, fields.admin)
    values = ["Фикс", "Time&Material", "Абонемент"]
    created = await create_field(
        client,
        key="contract_type",
        label="Тип договора",
        field_type="enum",
        options={"values": values},
    )
    assert created.status_code == 200, created.text

    tools = await client.get("/api/meta/tools")
    schema = next(tool for tool in tools.json()["tools"] if tool["name"] == "client.update_fields")
    props = schema["parameters"]["properties"]["fields"]["properties"]
    assert props["contract_type"]["type"] == "string"
    assert props["contract_type"]["enum"] == values


@pytest.mark.slow
@pytest.mark.db
async def test_visible_immediately(
    client: AsyncClient, fields: Contour, owner: psycopg.Connection[psycopg.rows.TupleRow]
) -> None:
    """Строка PLAT-01 (D-10): поле из API сразу видно в карточке и в ``/api/meta/fields``.

    «Сразу» проверяется буквально: тот же процесс, та же сессия, без
    перезапуска и без сброса кэша руками.
    """
    client_id = test_bus.seed_client(owner, fields)

    await login(client, fields.admin)
    before = await client.get("/api/meta/fields?entity=client")
    assert before.status_code == 200, before.text
    assert before.json()["fields"] == []

    created = await create_field(
        client, key="contract_type", label="Тип договора", field_type="string"
    )
    assert created.status_code == 200, created.text

    after = await client.get("/api/meta/fields?entity=client")
    assert [field["key"] for field in after.json()["fields"]] == ["contract_type"]
    assert after.json()["fields"][0]["label"] == "Тип договора"

    written = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"contract_type": "Фикс"}},
    )
    assert written.status_code == 200, written.text

    card = await client.get(f"/api/clients/{client_id}")
    assert card.json()["extensions"] == {"contract_type": "Фикс"}


@pytest.mark.slow
@pytest.mark.db
async def test_a_field_definition_is_audited_and_archived_not_deleted(
    client: AsyncClient, fields: Contour, owner: psycopg.Connection[psycopg.rows.TupleRow]
) -> None:
    """Архивация вместо удаления: строка остаётся, before-образы не сиротеют (D-15)."""
    field_id = str(uuid.uuid4())
    await login(client, fields.admin)
    created = await send(
        client,
        "custom_field.create",
        {
            "field_id": field_id,
            "entity": "client",
            "key": "terms_note",
            "label": "Комментарий к условиям",
            "field_type": "string",
            "required": False,
            "options": {},
            "position": 0,
        },
    )
    assert created.status_code == 200, created.text

    archived = await send(client, "custom_field.archive", {"field_id": field_id})
    assert archived.status_code == 200, archived.text

    row = owner.execute(
        "select archived_at from app.custom_field_def where id = %s", (field_id,)
    ).fetchone()
    assert row is not None, "определение удалено физически — before-образы осиротели"
    assert row[0] is not None

    images = owner.execute(
        "select op, changed_cols from audit.change_log"
        " where table_name = 'app.custom_field_def' and tenant_id = %s order by id",
        (fields.tenant_id,),
    ).fetchall()
    assert [str(image[0]) for image in images] == ["I", "U"]
    assert "archived_at" in list(images[1][1])

    listed = await client.get("/api/meta/fields?entity=client")
    assert listed.json()["fields"] == []


@pytest.mark.slow
@pytest.mark.db
async def test_a_cyrillic_key_is_rejected_and_a_cyrillic_label_is_not(
    client: AsyncClient, fields: Contour
) -> None:
    """Ключ — латиница, название — по-русски. Обе половины проверяются вместе."""
    await login(client, fields.admin)

    rejected = await create_field(
        client, key="тип_договора", label="Тип договора", field_type="string"
    )
    assert rejected.status_code == 422, rejected.text

    accepted = await create_field(
        client, key="contract_type", label="Тип договора", field_type="string"
    )
    assert accepted.status_code == 200, accepted.text


@pytest.mark.slow
@pytest.mark.db
async def test_the_write_surface_rejects_an_unknown_extension_key(
    client: AsyncClient, fields: Contour, owner: psycopg.Connection[psycopg.rows.TupleRow]
) -> None:
    """T-01-13-01 на настоящей поверхности записи, а не только в чистой функции."""
    client_id = test_bus.seed_client(owner, fields)
    await login(client, fields.admin)

    refused = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"stage_budget": 1}},
    )
    assert refused.status_code == 400, refused.text

    stored = owner.execute(
        "select extensions from public.client where id = %s", (client_id,)
    ).fetchone()
    assert stored is not None and stored[0] == {}
