"""Извлечённое поле: ограничение схемы, рубеж видимости и D-21 НА ПРОДУКТЕ.

Три предмета, и разводить их по трём модулям было бы хуже: все три говорят об
ОДНОЙ строке ``app.document_field`` — о том, что её нельзя записать без ссылки,
что её не видно тому, кто не видит клиента, и что она не становится источником
ответа ASK.

## Вторая половина D-18 — здесь

Первую (валидатор модели, уезжающий в OpenAPI и в tool-схему) утверждает
``tests/unit/test_document_set_field.py``. Вторая — ``span_id not null`` в
СХЕМЕ, и она ловит всех, включая прямой SQL, миграцию данных и чужой
инструмент. Обе половины утверждаются раздельно, потому что одна без другой
оставляет дыру ровно с одной стороны.

## Узел D-21 стоит на ПРОДУКТЕ, а не на модуле

«Grounding не берёт derived» проверяется тем же вызовом, каким корпус строит
воркер (``corpus_for``), и обе половины утверждаются в одном узле: отсутствие
derived И присутствие observed. Узел, утверждающий только отсутствие, зелен и
на пустом корпусе — то есть доказывал бы отсутствие ДАННЫХ, а не работу фильтра.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.documents import fields as registry
from corecrm.app.documents.intake import document_id, document_interaction_id
from corecrm.domain.spans import span_id
from tests.integration import (
    test_auth,
    test_bus,
    test_document_feed_row,
    test_document_intake,
    test_document_parse,
)

pytestmark = [pytest.mark.slow, pytest.mark.db]

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
store_root = test_document_intake.store_root
client = test_document_intake.client
database = test_document_parse.database

attached = test_document_parse.attached
deps_with = test_document_parse.deps_with
FakeParser = test_document_parse.FakeParser
golden_pages_of = test_document_parse.golden_pages_of
GOLDEN_PDF = test_document_parse.GOLDEN_PDF
a_deep_span_of = test_document_feed_row.a_deep_span_of

#: Таблица под гейтом. Имя объявлено один раз: строка, размазанная по узлам,
#: переживает переименование таблицы и начинает проверять несуществующее.
TABLE: Final = ("app", "document_field")

#: Исходник воркера, из которого читается ПРОДУКТОВЫЙ запрос корпуса. Воркер —
#: второй uv-проект, и ``backend/.venv`` его не содержит: импорта нет, есть
#: разбор текста. Довод — докстрока :func:`_spans_query_of_the_worker`.
CORPUS_MODULE: Final[Path] = (
    Path(__file__).resolve().parents[3] / "worker" / "src" / "corecrm_worker" / "corpus.py"
)

#: Имя файла обстановки. Объявлено один раз: узел сверяет с ним ``source_title``,
#: и второй литерал разошёлся бы с первым молча.
DOCUMENT_NAME: Final = "Договор оказания услуг № 17.pdf"

#: Маркерная сумма узла D-21. Число, которого нет ни в одном фрагменте золотого
#: набора: совпади оно с настоящим текстом документа — и «значение не попало в
#: корпус» стало бы недоказуемым.
MARKER_AMOUNT: Final = "48731600"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        yield connection


def _columns(conn: psycopg.Connection[TupleRow]) -> dict[str, tuple[Any, ...]]:
    rows = conn.execute(
        "select column_name, is_nullable, data_type from information_schema.columns"
        " where table_schema = %s and table_name = %s",
        TABLE,
    ).fetchall()
    return {str(row[0]): tuple(row[1:]) for row in rows}


# ---------------------------------------------------------------------------
# D-18, вторая половина: ограничение схемы
# ---------------------------------------------------------------------------


def test_the_source_of_the_value_is_not_null_in_the_schema_itself(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """``span_id not null`` — D-18, выраженный ОГРАНИЧЕНИЕМ, а не соглашением.

    Валидатор модели ловит раньше и объясняет человеку; ограничение ловит ВСЕХ,
    включая прямой SQL. Проверяется каталог, а не текст ревизии: ревизия могла
    быть написана и не применена.
    """
    columns = _columns(conn)
    assert columns, f"таблицы {TABLE[0]}.{TABLE[1]} нет в каталоге — ревизия 0030 не применена"
    assert columns["span_id"][0] == "NO", (
        "span_id стал nullable: значение без ссылки на источник теперь можно "
        "записать прямым SQL, и вторая половина D-18 перестала действовать"
    )
    # `page` — тоже not null: строка провенанса без номера страницы вернула бы
    # ответ «в документ» вместо ответа «на страницу», то есть отменила бы
    # критерий 2 фазы для извлечённого поля.
    assert columns["page"][0] == "NO"
    assert columns["value_text"][0] == "NO"


def test_the_row_has_no_foreign_key_to_the_span_and_this_is_declared(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Внешнего ключа на ``public.content_span`` НЕТ — состояние 4 Экрана 30.

    Фрагмент-источник мог исчезнуть при переиндексации: строка обязана остаться,
    адрес прежним, а промах по нему давать ``SPAN_NOT_FOUND``. Внешний ключ
    сделал бы это состояние невыразимым — либо запретил бы удалять спаны, либо
    каскадом унёс бы записанный агентом факт.
    """
    # Имя собирается из каталога, а НЕ из `regclass::text`: последний опускает
    # схему, лежащую в `search_path`, и `public.content_span` печатается просто
    # как `content_span` — то есть узел, сравнивающий с полным именем, зелен по
    # неверной причине.
    referenced = {
        f"{row[0]}.{row[1]}"
        for row in conn.execute(
            """
            select n.nspname, c.relname
              from pg_constraint k
              join pg_class c on c.oid = k.confrelid
              join pg_namespace n on n.oid = c.relnamespace
             where k.conrelid = %s::regclass and k.contype = 'f'
            """,
            (f"{TABLE[0]}.{TABLE[1]}",),
        )
    }
    assert "public.content_span" not in referenced, (
        "у строки поля появился внешний ключ на фрагмент: исчезнувший при "
        "переиндексации спан теперь уносит записанный факт либо запрещает "
        "перенарезку (состояние 4 Экрана 30)"
    )
    # Половина-предпосылка: ключи ВООБЩЕ есть, иначе узел зелен у таблицы без
    # единого ключа — то есть у таблицы, потерявшей и связь с документом.
    assert {"app.document", "public.client", "app.tenant"} <= referenced


def test_one_value_per_field_per_client(conn: psycopg.Connection[TupleRow]) -> None:
    """Уникальность ``(tenant_id, client_id, field_key)`` — D-72 в схеме.

    Она же conflict-target обработчика: без неё ``on conflict`` упал бы в
    рантайме, а полка показала бы одну «Сумму договора» трижды.
    """
    indexes = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes where schemaname = %s and tablename = %s",
            TABLE,
        )
    }
    definition = indexes.get("document_field_tenant_client_key_uq")
    assert definition is not None, f"уникального индекса нет; есть {sorted(indexes)}"
    assert "UNIQUE" in definition
    assert "tenant_id, client_id, field_key" in definition


def test_the_application_role_may_replace_a_value_but_not_move_the_field(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """``update`` КОЛОНОЧНЫЙ: тождество строки переписать нельзя.

    Строчный ``update`` дал бы возможность перевесить поле на другого клиента
    или подменить его ключ — превратить «Срок исполнения» в «Сумму договора»,
    оставив ту же строку журнала. Список покрывает обоих писателей: ``on
    conflict do update`` обработчика и generic-откат, переписывающий РОВНО
    изменившиеся колонки.

    **``client_id`` в списке ЕСТЬ, и это ревизия ``0039`` (план ``10-17``), а не
    возврат к строчному гранту.** ``app.document_field`` объявлено РЕБРОМ
    карточки (``EDGE_TABLES``, ``app/clients/merge.py``), и без права перевесить
    ссылку обход рёбер команды ``client.merge`` упал бы на извлечённом поле,
    оставив объединение наполовину сделанным. Запрет, ради которого узел писан,
    при этом НЕ ослаблен: писатель у права ровно один — команда объединения, —
    ``field_key`` и ``tenant_id`` по-прежнему невыразимы к правке, а грант
    остался колоночным. Узел покраснел в тот день, ради которого написан, и
    продвинут ровно на одно имя; замена равенства на вхождение сняла бы прибор.
    Тот же разбор дословно — у ``DEAL_UPDATABLE`` (``test_deal_schema.py``) и у
    ``DOCUMENT_UPDATABLE`` (``test_migrations.py``).
    """
    updatable = {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = %s and table_name = %s"
            "   and privilege_type = 'UPDATE' and grantee = 'corecrm_app'",
            TABLE,
        )
    }
    assert updatable == {"document_id", "value_text", "span_id", "page", "client_id"}, (
        f"состав переписываемых колонок изменился: {sorted(updatable)}. "
        "tenant_id и field_key суть тождество строки; client_id записуем ОДНОЙ "
        "командой client.merge (ревизия 0039), и правкой поля он не является"
    )


def test_the_registry_of_definitions_is_not_duplicated_by_a_check(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """``CHECK``'а на ``field_key`` нет — и это утверждение, а не пропуск.

    Закрытый перечень живёт в ``app/documents/fields.py`` и уезжает в схему
    команды типом, то есть в tool-схему агента ``enum``'ом. ``CHECK`` был бы
    ТРЕТЬИМ домом того же множества и потребовал бы ревизии на каждое поле слоя
    заказчика — то есть сделал бы расширяемость, объявленную P8-27, невозможной
    без миграции.
    """
    checks = [
        str(row[0])
        for row in conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint"
            " where conrelid = %s::regclass and contype = 'c'",
            (f"{TABLE[0]}.{TABLE[1]}",),
        )
    ]
    assert not any("field_key" in text for text in checks), (
        f"на field_key появился CHECK: {checks}. Дом перечня один, и он в питоне"
    )
    # Предпосылка: перечень вообще непуст — иначе узел выше говорит о пустоте.
    assert registry.FIELD_KEYS


def test_the_audit_trigger_stands_on_the_table(conn: psycopg.Connection[TupleRow]) -> None:
    """Без образа ``op = 'I'`` команда объявляла бы себя ``REVERSIBLE`` и не откатывалась."""
    triggers = {
        str(row[0])
        for row in conn.execute(
            "select tgname from pg_trigger where tgrelid = %s::regclass and not tgisinternal",
            (f"{TABLE[0]}.{TABLE[1]}",),
        )
    }
    assert "zz_audit" in triggers, f"триггера аудита нет; есть {sorted(triggers)}"


def test_the_grant_of_the_right_is_asserted_where_the_revision_lives() -> None:
    """Обе половины выдачи ``document:update`` утверждаются НЕ ЗДЕСЬ, и это сказано.

    Права — ДАННЫЕ, и узел на данных этой базы измерял бы не ревизию, а то, что
    в ней осталось от предыдущих прогонов. Поэтому обе половины стоят там, где
    у них есть обстановка:

    * декларация (``DEFAULT_ROLES``) — ``tests/boundary/test_capability_completeness.py``;
    * миграция данных для СУЩЕСТВУЮЩИХ контуров —
      ``test_migrations.test_the_document_field_revision_backfills_existing_contours``,
      который строит контур «до ``0030``» руками и сверяет три состояния.

    Узел существует ради самого объявления: адрес, оставшийся прозой, выпадает
    вместе с первым рефакторингом докстроки.
    """
    from tests.integration import test_migrations

    assert test_migrations.DOCUMENT_FIELD_RIGHT == "document:update"
    assert set(test_migrations.DOCUMENT_FIELD_ROLES) == {"admin", "head", "manager", "agent"}, (
        "состав ролей, получающих право, изменился: агент обязан его иметь — "
        "без него ход откажет за отсутствием ПРАВА, а не за порогом ПОЛИТИКИ, "
        "и рубеж DEFAULT_POLICY_RULES станет недоказуемым срывом"
    )


# ---------------------------------------------------------------------------
# Живая полоса: обстановка строится ПРОДУКТОВОЙ цепочкой
# ---------------------------------------------------------------------------


def _spans_query_of_the_worker() -> str:
    """``_SPANS`` — ИЗ ИСХОДНИКА воркера, а не копией в этом файле.

    Копия была бы вторым домом запроса, и проба срывом «снять фильтр
    ``record_class`` из ``corpus.py``» оставила бы узел зелёным — то есть узел
    доказывал бы исправность собственной копии. Воркер импортировать нельзя
    (второй uv-проект, ``backend/.venv`` его не содержит), поэтому текст
    читается разбором ИСХОДНИКА, а единственная подстановка берётся оттуда же.

    Обе половины извлечения — предпосылки, а не украшение: пустой или урезанный
    текст сделал бы живой узел зелёным по неверной причине.
    """
    source = CORPUS_MODULE.read_text(encoding="utf-8")
    literal = re.search(r'_SPANS:[^=]*=\s*f"""(?P<sql>.*?)"""', source, flags=re.S)
    assert literal is not None, f"в {CORPUS_MODULE} не найдено объявление _SPANS"
    observed = re.search(r'^OBSERVED:\s*Final\s*=\s*"(?P<value>[^"]+)"', source, flags=re.M)
    assert observed is not None, f"в {CORPUS_MODULE} не найдено объявление OBSERVED"
    sql = literal.group("sql").replace("{OBSERVED}", observed.group("value"))
    assert "public.content_span" in sql and sql.count("%s") == 3, (
        f"извлечённый запрос не похож на выборку корпуса: {sql!r}"
    )
    return sql


def _corpus_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Корпус клиента — ТЕМ ЖЕ запросом, которым его собирает ``corpus_for``.

    **Скоуп едет СПИСКОМ, а не одним идентификатором** (``D-10-25`` исход 1):
    продуктовый предикат — ``s.subject_id = any(%s::uuid[])``, и одиночная
    строка на этом месте отвергается базой (``malformed array literal``), а не
    читается как цепочка из одного звена. Обстановка этого файла объединений не
    строит, поэтому звено здесь одно — но ЗВЕНО СПИСКА: форму параметра
    задаёт запрос, а не длина цепочки конкретного узла.
    """
    return [
        tuple(row)
        for row in conn.execute(
            _spans_query_of_the_worker(),
            (str(tenant_id), [str(client_id)], ACTIVE_CHUNKER_VERSION),
        )
    ]


async def _write_field(
    http: AsyncClient,
    client_id: uuid.UUID,
    document: uuid.UUID,
    span: uuid.UUID,
    *,
    key: str = "contract_amount",
    value: str = "2400000",
) -> Any:
    """Записать поле ровно так, как его запишет ход агента и человек из API."""
    return await http.post(
        "/api/commands/document.set_field",
        json={
            "client_id": str(client_id),
            "document_id": str(document),
            "field_key": key,
            "value": value,
            "span_id": str(span),
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )


async def _rail(http: AsyncClient, client_id: uuid.UUID) -> Any:
    return await http.get(f"/api/clients/{client_id}/document-fields")


async def _a_document_with_a_deep_span(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    database_: Any,
    *,
    name: str = DOCUMENT_NAME,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, int, str]:
    """Загрузить и разобрать документ ПРОДУКТОВОЙ цепочкой.

    Возвращает ``(client_id, document_id, span_id, page, quote)``. Фрагмент
    берётся ГЛУБЖЕ первой страницы: единица совпала бы со значением по
    умолчанию любой реализации, которая «что-нибудь подставила».
    """
    trigger, client_id, content_hash = await attached(http, conn, contour_, name)
    outcome = await doc_consumer.parse_one(
        trigger, deps_with(database_, FakeParser(golden_pages_of(GOLDEN_PDF)))
    )
    assert outcome is DocOutcome.RECORDED
    document = document_id(contour_.tenant_id, content_hash)
    interaction = document_interaction_id(contour_.tenant_id, content_hash)
    span, page, quote = a_deep_span_of(conn, contour_.tenant_id, interaction)
    return client_id, document, span, page, quote


# ---------------------------------------------------------------------------
# Полка: порядок, подпись с сервера, показ по типу
# ---------------------------------------------------------------------------


async def test_the_rail_carries_the_label_and_the_display_form_from_the_server(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """Подпись и показ приезжают С СЕРВЕРА: браузеру форматировать нечего.

    Значение сверяется с ФОРМАТОМ, а не с сохранённым: ответ «2400000» прошёл
    бы проверку «непусто» и оставил бы полку с числом, которое человек читает
    по цифрам.
    """
    client_id, document, span, page, _quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    assert (await _write_field(client, client_id, document, span)).status_code == 200

    await login(client, domain.admin)
    response = await _rail(client, client_id)
    assert response.status_code == 200, response.text
    rows = response.json()
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["label"] == registry.definition_of("contract_amount").label
    assert row["value"] == registry.format_value("contract_amount", "2400000")
    assert row["value"] != "2400000", (
        "значение приехало в форме ХРАНЕНИЯ: показ не собран, и человек читает сумму по цифрам"
    )
    assert row["span_id"] == str(span)
    assert row["page"] == page
    assert row["source_title"] == DOCUMENT_NAME


async def test_the_order_of_the_rail_is_the_order_of_the_registry_and_not_of_writing(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """Порядок УТВЕРЖДАЕТСЯ, а не состав: поля пишутся в ОБРАТНОМ порядке реестра.

    Узел на составе зелен и у выдачи, которая отдаёт строки «как ответила БД», —
    а порядок на полке обязан быть воспроизводимым и совпадать с порядком тех же
    полей в остальной карточке.
    """
    client_id, document, span, _page, _quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    written = [
        ("contract_parties", "ООО «Ветропарк» — ООО «Северэнергомонтаж»"),
        ("contract_deadline", "2025-12-31"),
        ("contract_amount", "2400000"),
    ]
    for key, value in written:
        answer = await _write_field(client, client_id, document, span, key=key, value=value)
        assert answer.status_code == 200, answer.text
    assert [key for key, _ in written] != list(registry.FIELD_KEYS), (
        "поля записаны в порядке реестра — узел мерил бы собственную фикстуру"
    )

    await login(client, domain.admin)
    rows = (await _rail(client, client_id)).json()
    assert [row["field_key"] for row in rows] == list(registry.FIELD_KEYS), (
        f"полка отдала строки в порядке {[row['field_key'] for row in rows]}, реестр "
        f"говорит {list(registry.FIELD_KEYS)}"
    )


async def test_a_second_write_of_one_key_replaces_the_value_and_does_not_add_a_row(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """У клиента ОДНО значение поля (D-72): вторая запись заменяет первую."""
    client_id, document, span, _page, _quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    assert (await _write_field(client, client_id, document, span)).status_code == 200
    second = await _write_field(client, client_id, document, span, value="3100000")
    assert second.status_code == 200, second.text

    stored = [
        tuple(row)
        for row in owner.execute(
            "select field_key, value_text from app.document_field where client_id = %s",
            (client_id,),
        )
    ]
    assert stored == [("contract_amount", "3100000")], stored


async def test_a_client_without_extracted_fields_answers_an_empty_list_and_not_a_refusal(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пустой список — ОТВЕТ, а не отсутствие ответа: блока на экране просто нет."""
    await login(client, domain.admin)
    card = seed_client(owner, domain)
    response = await _rail(client, card)
    assert response.status_code == 200, response.text
    assert response.json() == []


async def test_the_rail_of_a_client_you_cannot_see_is_empty(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """Обе стороны рубежа видимости, и обстановка ВНУТРИТЕНАНТНАЯ.

    Кросс-тенантная проба здесь ХОЛОСТА: её удержала бы ``tenant_isolation``, и
    узел был бы зелен при снятом рубеже видимости. Поэтому карточка принадлежит
    администратору, а спрашивает менеджер — тот же тенант, другая видимость.

    Рубеж при этом решает БАЗА: соединение с ``public.client`` попадает под
    RESTRICTIVE-политику ``visibility``. Собственного фильтра в Python рядом
    нет, и проверяется это мутацией ОБСТАНОВКИ, а не чтением кода.
    """
    client_id, document, span, _page, _quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    assert (await _write_field(client, client_id, document, span)).status_code == 200

    await login(client, domain.admin)
    mine = (await _rail(client, client_id)).json()
    assert len(mine) == 1, (
        f"видящий карточку не получил её полей: {mine}. Рубеж, закрытый в обе стороны, "
        "это не рубеж, а стена"
    )

    await login(client, domain.manager)
    theirs = await _rail(client, client_id)
    assert theirs.status_code == 200, theirs.text
    assert theirs.json() == [], (
        f"менеджер увидел поля карточки, которой не видит: {theirs.json()}. Чужая "
        "карточка обязана отвечать как несуществующая (D-18)"
    )


async def test_a_vanished_span_leaves_the_row_and_does_not_break_the_query(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """Состояние 4 Экрана 30: фрагмент исчез — строка осталась, адрес прежний.

    «Строки нет» и «строка есть, ссылка мимо» — РАЗНЫЕ исходы, и путать их
    нельзя: первое говорит «поле не извлекали», второе — «извлекали, а источник
    переиндексировали». Промах по адресу отдаёт существующую строку-метку
    ``SPAN_NOT_FOUND``, и это предмет фазы 2, а не этого запроса.
    """
    client_id, document, span, page, _quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    assert (await _write_field(client, client_id, document, span)).status_code == 200
    owner.execute("delete from public.content_span where id = %s", (span,))

    await login(client, domain.admin)
    response = await _rail(client, client_id)
    assert response.status_code == 200, response.text
    rows = response.json()
    assert len(rows) == 1, (
        f"исчезнувший фрагмент унёс строку полки: {rows}. Это другой исход — человек "
        "прочитал бы его как «поле не извлекали»"
    )
    assert rows[0]["span_id"] == str(span), "адрес изменился вслед за пропажей фрагмента"
    assert rows[0]["page"] == page, (
        "страница пропала вместе со спаном: значит она читалась У НЕГО, а не хранилась "
        "снимком, и провенанс строки перестал быть осмысленным"
    )


# ---------------------------------------------------------------------------
# D-21: вывод модели не становится источником ответа
# ---------------------------------------------------------------------------


async def test_the_extracted_field_never_becomes_a_source_of_an_answer(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """D-21 на ПРОДУКТЕ, обеими половинами и двумя независимыми гарантиями.

    Гарантий действительно ДВЕ, и сказать это надо вслух, потому что проба
    срывом бьёт только по второй:

    * **A — структурная.** Команда пишет строку в ``app.document_field``, а не
      фрагмент: значение не становится спаном ВОВСЕ. Утверждается счётом строк
      ``public.content_span`` с маркером значения.
    * **B — фильтр grounding.** Даже если запись класса ``derived`` окажется
      фрагментом (а именно это делает фаза 5, когда у агента появляется право
      записи), корпус её не возьмёт: ``corpus.py::_SPANS`` фильтрует
      ``record_class = 'observed'``. Утверждается подсадкой ``derived``-спана с
      ТЕМ ЖЕ значением — мимо писателя, ровно по образцу
      ``test_index_corpus._insert_derived_span``, и по тому же доводу: без
      подсадки узел доказывал бы отсутствие ДАННЫХ, а не работу фильтра.

    Вторая половина узла — ПРИСУТСТВИЕ: фрагмент документа, на который поле
    ссылается, в корпусе есть. Узел, утверждающий только отсутствие, зелен и на
    пустом корпусе.
    """
    client_id, document, span, _page, quote = await _a_document_with_a_deep_span(
        client, owner, domain, database
    )
    written = await _write_field(client, client_id, document, span, value=MARKER_AMOUNT)
    assert written.status_code == 200, written.text

    became_a_span = owner.execute(
        "select count(*) from public.content_span"
        " where tenant_id = %s and (quote like %s or text like %s)",
        (domain.tenant_id, f"%{MARKER_AMOUNT}%", f"%{MARKER_AMOUNT}%"),
    ).fetchone()
    assert became_a_span is not None and int(became_a_span[0]) == 0, (
        "записанное поле стало фрагментом: вывод модели попал в то же пространство, "
        "из которого собирается ответ ASK"
    )

    planted = span_id(document, 900, ACTIVE_CHUNKER_VERSION)
    marked = f"Извлечено из договора: {MARKER_AMOUNT}"
    owner.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, quote, text)"
        " values (%s, %s, 'document', %s, 900, %s, %s, 'derived', %s, %s)",
        (
            planted,
            domain.tenant_id,
            document,
            ACTIVE_CHUNKER_VERSION,
            client_id,
            marked,
            marked,
        ),
    )

    corpus = _corpus_of(owner, domain.tenant_id, client_id)
    assert corpus, "корпус клиента пуст — узел утверждал бы отсутствие на пустоте"
    assert not any(MARKER_AMOUNT in str(row) for row in corpus), (
        "вывод модели попал в корпус: grounding перестал фильтровать record_class, и "
        "извлечённое поле теперь цитируется как первоисточник (D-21)"
    )
    assert any(quote == str(row[2]) for row in corpus), (
        "фрагмента документа в корпусе НЕТ: источником ответа не стало ничего, и "
        "первая половина узла доказывала бы пустоту"
    )
