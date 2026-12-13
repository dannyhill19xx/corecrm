"""Продуктовый путь документа: адрес источника, страница, исходник и откат.

Модуль существует потому, что **сид доказывает не ту половину**. Цепочку ВЫДАЧИ
(``?span=`` → страница и цитата) закрыл план ``08-06``, и закрыл на сидовых
данных — правильно: ``seed/loader.py`` пишет ``public.history_event`` СВОЕЙ
вставкой, с ``source_id``, то есть в той форме, в которой строка ленты
существует у письма. Именно поэтому весь набор выдачи был зелёным всё время,
пока жил ``D-08-08``: зелёными были ДАННЫЕ, а не путь. Узел, который «для
простоты» берёт документ из сида, доказывает выдачу и не доказывает ЗАПИСЬ — ту
самую половину, которая была сломана.

Здесь всё наоборот: документ едет ПРОДУКТОВОЙ цепочкой целиком —
``POST /api/documents/staging`` → ``POST /api/commands/document.attach`` →
разбор консюмером — и только потом спрашивается ``?span=``.

РАЗЛИЧИТЕЛЬ ПИСАТЕЛЯ — КОЛОНКА ``tool``
----------------------------------------

Строку ленты ищет один вспомогательный :func:`feed_row_of_action`, и условий у
него два: ``tool is not null`` И ``action_id`` равен целому числу, которое
вернул ЭТОТ САМЫЙ ``POST``. Сидовая вставка называет тринадцать колонок, и
``action_id`` с ``tool`` среди них нет; все три канальных писателя кладут в
``tool`` литеральный ``null``. Значит ``tool is not null`` тождественно «эту
строку написала шина».

Свойство «сид не может встать на это место» вынесено в ОТДЕЛЬНЫЙ утверждающий
узел — ``test_the_same_lookup_finds_nothing_for_a_seed_document_and_so_the_seed_cannot_stand_in``,
— а не оставлено в докстроке: расширь кто-нибудь помощник так, что сидовая строка
проходит, — красное придёт немедленно, а не через две волны. Сам различитель
пиннится статическим узлом ``test_span_page.py``.

ОТКАТ: ССЫЛКА В УДАЛЁННОЕ ХУЖЕ МЁРТВОЙ ССЫЛКИ
----------------------------------------------

``document.attach`` — ``REVERSIBLE``, и откат снимает и ``app.document``, и
``public.interaction``. Строку ленты снять нельзя (лента append-only), внешнего
ключа у ``content_span`` ни на одну из двух таблиц нет, а ``source_id`` остаётся
в записи навсегда — триггер ревизии ``0003`` держит его в защищённом образе. То
есть ``attach → разбор → revert → ?span=`` отдавал бы ЖИВУЮ цитату из документа,
который человек удалил. До починки это было невозможно СТРУКТУРНО (``NULL`` не
соединяется), и ровно поэтому узел про откат написан ПОСЛЕ починки: до неё он
был бы зелёным по неверной причине.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.app.documents.intake import DOCUMENT_CHANNEL, document_id, document_interaction_id
from corecrm.app.documents.storage import path_for
from corecrm.app.queries import history_feed
from tests.integration import (
    test_auth,
    test_bus,
    test_document_intake,
    test_document_parse,
    test_history_feed,
)

Contour = test_auth.Contour
Seeded = test_history_feed.Seeded

app_role_url = test_auth.app_role_url
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
store_root = test_document_intake.store_root
client = test_document_intake.client
stage = test_document_intake.stage
attach = test_document_intake.attach
rows_of = test_document_intake.rows_of
database = test_document_parse.database
seeded = test_history_feed.seeded

FakeParser = test_document_parse.FakeParser
deps_with = test_document_parse.deps_with
attached = test_document_parse.attached
golden_pages_of = test_document_parse.golden_pages_of
GOLDEN_PDF: Final[Path] = test_document_parse.GOLDEN_PDF

#: Живые узлы помечаются ПООТДЕЛЬНО, а не модулем: статические разборы
#: исходника предмета БД не имеют, и модульная метка выкинула бы их из быстрой
#: полосы — то есть из единственного прогона, который видит каждый коммит.
_DB = [pytest.mark.slow, pytest.mark.db]


def feed_row_of_action(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, action_id: int
) -> tuple[Any, ...] | None:
    """Строка ленты, которую написала ШИНА по этому действию.

    Два условия, и оба несущие:

    * ``action_id = %s`` — то самое число, которое вернул ``POST`` команды. Ни
      сид, ни канальный писатель журнальных действий не имеют вовсе;
    * ``tool is not null`` — колонка, в которую шина кладёт имя команды. Сидовая
      вставка её не называет, канальные писатели кладут литеральный ``null``.

    Расширять помощник нельзя: на нём стоит отрицательный контроль, и ослабь
    его кто-нибудь — сидовая строка встанет на место продуктовой, а узел
    останется зелёным.
    """
    rows = rows_of(
        conn,
        "select id, source_id, source_kind, title, tool, undone_by_action_id"
        "  from public.history_event"
        " where tenant_id = %s and action_id = %s and tool is not null",
        tenant_id,
        action_id,
    )
    if not rows:
        return None
    assert len(rows) == 1, f"шина написала больше одной строки ленты на действие: {rows}"
    return rows[0]


def a_deep_span_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, interaction_id: uuid.UUID
) -> tuple[uuid.UUID, int, str]:
    """Фрагмент этого документа ГЛУБЖЕ первой страницы: ``(id, page, quote)``.

    Не первый попавшийся: страница 1 совпала бы со значением по умолчанию любой
    реализации, которая «что-нибудь подставила», — и узел на равенстве остался
    бы зелёным.
    """
    rows = rows_of(
        conn,
        "select id, page, quote from public.content_span"
        " where tenant_id = %s and source_kind = %s and source_id = %s and page > 1"
        " order by ord limit 1",
        tenant_id,
        DOCUMENT_CHANNEL,
        interaction_id,
    )
    assert rows, "у разобранного документа нет фрагмента глубже первой страницы"
    return uuid.UUID(str(rows[0][0])), int(rows[0][1]), str(rows[0][2])


async def a_parsed_document(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    database_: Any,
    name: str = "Договор №14.pdf",
) -> tuple[int, uuid.UUID, uuid.UUID]:
    """Загрузить и разобрать документ ПРОДУКТОВОЙ цепочкой.

    Возвращает ``(action_id, client_id, content_hash-производный document_id)``.
    Никаких своих вставок: повод разбора собирается из ``action_id``, то есть из
    того самого журнала, который пишет шина.
    """
    trigger, client_id, content_hash = await attached(http, conn, contour_, name)
    outcome = await doc_consumer.parse_one(
        trigger, deps_with(database_, FakeParser(golden_pages_of(GOLDEN_PDF)))
    )
    assert outcome is DocOutcome.RECORDED
    return trigger.action_id, client_id, document_id(contour_.tenant_id, content_hash)


async def feed(http: AsyncClient, client_id: uuid.UUID, **params: Any) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ---------------------------------------------------------------------------
# D-08-08: документ, загруженный ЧЕРЕЗ ПРОДУКТ, разрешает свою страницу
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_document_attached_through_the_product_resolves_its_page_by_span(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """Критерий 2 на ПРОДУКТОВОМ пути: страница и цитата, а не ``span: null``.

    Утверждается ЦЕЛАЯ цепочка записи: шина написала строку ленты С адресом,
    адрес равен идентификатору взаимодействия документа, и соединение
    ``e.source_id = s.source_id`` сработало — ответ несёт ``event_id``, число
    ``page`` и непустую ``quote``.

    Страница сверяется с ЗАПИСАННОЙ, а не проверяется на непустоту: реализация,
    подставляющая единицу, прошла бы проверку «не пусто» и увела бы человека на
    первую страницу сорокастраничного договора.
    """
    action_id, client_id, _document = await a_parsed_document(client, owner, domain, database)

    row = feed_row_of_action(owner, domain.tenant_id, action_id)
    assert row is not None, (
        "шина не написала строку ленты по этому действию — либо не написала вовсе, "
        "либо написала без `tool`, и тогда продуктовый путь неотличим от сидового"
    )
    source_id = row[1]
    assert source_id is not None, (
        "строка ленты написана БЕЗ адреса источника: это D-08-08 дословно — "
        "соединение ленты с взаимодействием документа не сработает никогда"
    )
    interactions = rows_of(
        owner,
        "select id from public.interaction where tenant_id = %s and channel = %s",
        domain.tenant_id,
        DOCUMENT_CHANNEL,
    )
    assert [uuid.UUID(str(source_id))] == [uuid.UUID(str(item[0])) for item in interactions], (
        "адрес в ленте не равен идентификатору взаимодействия документа"
    )

    span_id, page, quote = a_deep_span_of(owner, domain.tenant_id, uuid.UUID(str(source_id)))

    await login(client, domain.admin)
    answer = await feed(client, client_id, span=str(span_id))

    assert answer["span"] is not None, (
        "фрагмент документа, загруженного через продукт, не разрешился — "
        "страница выбрана и доехала до типов браузера, показывать её нечем (D-08-08)"
    )
    assert answer["span"]["event_id"] == str(row[0])
    assert answer["span"]["page"] == page, (
        f"страница разошлась с записанной: ответ {answer['span'].get('page')!r}, в базе {page!r}"
    )
    assert answer["span"]["quote"] == quote
    assert answer["span"]["quote"].strip() != ""


@pytest.mark.slow
@pytest.mark.db
async def test_the_same_lookup_finds_nothing_for_a_seed_document_and_so_the_seed_cannot_stand_in(
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Сид на место продуктового узла встать НЕ МОЖЕТ — и это утверждается узлом.

    До плана ``08-07`` все живые узлы страницы стояли на сиде, и стояли
    правильно: цепочку выдачи иначе было не проверить. Но сид пишет
    ``history_event`` своей вставкой, то есть данными правильной ФОРМЫ, — и
    поэтому не замечает дефекта ЗАПИСИ. Регрессия «продуктовый узел незаметно
    переехал на сид» не краснеет ничем, если это свойство живёт в докстроке.

    Проверяются обе половины: сидовые строки ленты у документа ЕСТЬ (иначе узел
    был бы вакуумным) и НИ ОДНА из них не проходит условие помощника.
    """
    documents = [row.id for row in seeded.interactions if row.channel == DOCUMENT_CHANNEL]
    assert documents, "у клиента сида нет ни одного документа — обстановка пуста"

    present = rows_of(
        owner,
        "select id, action_id, tool from public.history_event where source_id = any(%s)",
        documents,
    )
    assert present, "у сидового документа нет строки ленты — узел проверял бы пустоту"

    written_by_the_bus = [row for row in present if row[2] is not None]
    assert written_by_the_bus == [], (
        f"сидовая строка ленты прошла условие помощника: {written_by_the_bus}. "
        "Помощник перестал различать писателя, и продуктовый узел теперь может быть "
        "удовлетворён сидом — то есть доказывать выдачу вместо записи"
    )
    assert [row[1] for row in present] == [None] * len(present), (
        "у сидовой строки ленты появился action_id — второе условие помощника тоже ослабло"
    )


# ---------------------------------------------------------------------------
# T-08-07-06: «исходника нет», а не «исходник пуст»
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_source_of_a_product_document_says_there_is_no_body_not_an_empty_one(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """«Показать исходник» у документа отдаёт ``raw_body`` ``null``, а не ``""``.

    ``intake.py`` кладёт в ``interaction.body`` документа литерал ``''``
    НАМЕРЕННО: текст живёт постранично в ``app.document_page``. До починки этот
    запрос его не видел вовсе (соединение не срабатывало), а после — увидел бы и
    отдал как есть. Цена видна на экране: ``SourceViewer`` ветвится строгим
    ``rawBody === null`` и при пустой строке рисует пустой блок исходника, то
    есть сервер начинает УТВЕРЖДАТЬ, что исходник договора пуст.

    Заглушка в базе проверяется ЗДЕСЬ ЖЕ: без этого узел был бы зелён и у
    реализации, которая просто ничего не соединила, — то есть у дефекта.
    """
    action_id, client_id, _document = await a_parsed_document(client, owner, domain, database)
    row = feed_row_of_action(owner, domain.tenant_id, action_id)
    assert row is not None

    stored = rows_of(
        owner,
        "select body, subject from public.interaction where id = %s",
        row[1],
    )
    assert stored[0][0] == "", (
        "в interaction.body документа больше не пустая строка — предмет узла исчез, "
        "и RECORD_BODY_SQL проверять стало нечего"
    )

    await login(client, domain.admin)
    response = await client.get(f"/api/clients/{client_id}/history/{row[0]}")
    assert response.status_code == 200, response.text
    source = response.json()

    assert source["raw_body"] is None, (
        f"сервер отдал raw_body {source['raw_body']!r}: «текста нет» и «текст пуст» — "
        "разные факты, и интерфейс выбирает по ним разные состояния"
    )
    assert source["subject"] == stored[0][1] == "Договор №14.pdf", (
        "тема записи не равна имени файла — соединение с взаимодействием не сработало, "
        "и raw_body мог оказаться null по НЕВЕРНОЙ причине"
    )


# ---------------------------------------------------------------------------
# T-08-07-05: откатанный документ цитату не отдаёт
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_reverted_document_stops_resolving_its_span(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
) -> None:
    """``attach → разбор → revert → ?span=`` отдаёт ``span: null``.

    Узел написан ПОСЛЕ починки намеренно: до неё он был бы зелёным по неверной
    причине — ``span: null`` приходил не из-за отката, а из-за отсутствия
    адреса. Зелёный по неверной причине узел — это то же, что его отсутствие.

    Живая цитата из документа, который человек удалил, при ценности «ответ со
    ссылкой на источник» хуже мёртвой ссылки: она утверждает, что содержимое
    есть. Строку ленты стереть нельзя, ``source_id`` в ней тоже не стирается —
    значит фильтровать обязана ВЫДАЧА.
    """
    action_id, client_id, target = await a_parsed_document(client, owner, domain, database)
    row = feed_row_of_action(owner, domain.tenant_id, action_id)
    assert row is not None
    span_id, page, _quote = a_deep_span_of(owner, domain.tenant_id, uuid.UUID(str(row[1])))

    await login(client, domain.admin)
    # До отката ссылка ЖИВАЯ — иначе узел зелен на том, что фрагмент не
    # разрешался никогда.
    before = await feed(client, client_id, span=str(span_id))
    assert before["span"] is not None and before["span"]["page"] == page

    # `force` ОБЯЗАТЕЛЕН, и это находка узла, а не удобство: разбор пишет в ту же
    # строку `app.document` (`parse_state`, `parse_report`, `pipeline_version`),
    # то есть у РАЗОБРАННОГО документа поверх действия всегда лежит чужая правка.
    # Без флага откат отвечает 400 и перечнем конфликтов — ровно тем экраном,
    # который человек увидит первым. Второй вызов с флагом — это его «да, всё
    # равно», и узел проходит тем же путём, что человек.
    reverted = await client.post(
        "/api/commands/action.revert",
        json={"action_id": action_id, "subject_id": str(client_id), "force": True},
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert reverted.status_code == 200, reverted.text

    # Компенсация сняла доменные строки, а строка ленты осталась с адресом:
    # именно поэтому фильтр обязан стоять в выдаче, а не «само рассосётся».
    assert rows_of(owner, "select id from app.document where id = %s", target) == []
    marked = rows_of(
        owner,
        "select source_id, undone_by_action_id from public.history_event where id = %s",
        row[0],
    )
    assert marked[0][0] is not None, "адрес источника стёрт — лента перестала быть append-only"
    assert marked[0][1] is not None, "запись не помечена откатанной"
    assert rows_of(owner, "select id from public.content_span where id = %s", span_id) != [], (
        "фрагмент удалён вместе с документом — тогда узел проверяет не фильтр выдачи"
    )

    after = await feed(client, client_id, span=str(span_id))
    assert after["span"] is None, (
        f"откатанный документ продолжает отдавать цитату: {after['span']!r}. "
        "Ссылка ведёт в содержимое, которое человек удалил (T-08-07-05)"
    )


def test_the_interaction_id_is_taken_from_the_recorder_and_not_recomputed() -> None:
    """Адрес берётся ИЗ ВОЗВРАЩЁННОГО приёмом, а не пересчитывается обработчиком.

    ``document_interaction_id()`` — производная функция, и на ветке конфликта
    приём ПОДМЕНЯЕТ её результат прочитанным из базы: строка, положенная до
    введения производного ключа, лежит с другим идентификатором. Пересчёт дал бы
    адрес, которого в таблице нет, — то есть строку ленты с ``source_id``, не
    соединяющимся ни с чем. Это хуже прежнего ``NULL``: ``NULL`` хотя бы честно
    не соединяется.

    Разбором исходника, а не живым прогоном: ветка конфликта требует строки,
    положенной ДО правки ключа, и воспроизводить её пришлось бы своей вставкой —
    то есть проверять не продукт.
    """
    from corecrm.app.commands import document_attach

    source = Path(document_attach.__file__).read_text(encoding="utf-8")
    assert "source_id=recorded.interaction_id" in source, (
        "обработчик подаёт в ленту не тот адрес, который вернул приём"
    )
    # ВЫЗОВЫ разбираются `ast`, а не грепаются: имя функции законно стоит в
    # комментарии рядом — там объясняется, ПОЧЕМУ её здесь не зовут, — и грепом
    # узел покраснел бы на собственном объяснении.
    called = {
        node.func.id
        for node in ast.walk(ast.parse(source, filename=document_attach.__file__))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "document_interaction_id" not in called, (
        "обработчик ПЕРЕСЧИТЫВАЕТ производный идентификатор: на ветке конфликта "
        "он даст адрес, которого в таблице нет"
    )
    # И сама производная функция на месте — узел выше не должен зеленеть оттого,
    # что её переименовали.
    assert callable(document_interaction_id)


# ---------------------------------------------------------------------------
# Задача 2: поля документа в строке ленты — ровно то, что нужно показать
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_feed_row_of_a_document_carries_its_state_two_numbers_and_a_file(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
    store_root: Path,
) -> None:
    """Строка ленты документа несёт состояние, два числа и адрес файла.

    Числа берутся ИЗ ОТЧЁТА по ключам и сверяются с тем, что записал разбор, а
    не проверяются на непустоту: реализация, подставившая длину списка страниц
    в оба поля, прошла бы проверку «не пусто» и сказала бы человеку, что
    текстового слоя нет нигде.

    Адрес файла проверяется ФОРМОЙ: в нём нет ни пути в хранилище, ни голого
    хэша содержимого. Хэш — это оракул «есть ли у вас ЭТОТ файл» (``T-08-07-01``),
    а путь был бы вторым домом правила, по которому он считается.
    """
    action_id, client_id, target = await a_parsed_document(client, owner, domain, database)
    row = feed_row_of_action(owner, domain.tenant_id, action_id)
    assert row is not None
    stored = rows_of(
        owner,
        "select parse_state, parse_report, content_hash from app.document where id = %s",
        target,
    )
    parse_state, report, content_hash = stored[0]

    await login(client, domain.admin)
    page = await feed(client, client_id)
    mine = [item for item in page["items"] if item["id"] == str(row[0])]
    assert mine, "строки документа нет в ленте вовсе"
    item = mine[0]

    assert item["parse_state"] == parse_state
    assert item["pages_total"] == report["pages_total"]
    assert item["pages_without_text"] == report["pages_without_text"]
    assert item["file_href"], "адреса файла нет, хотя байты лежат в хранилище"
    assert content_hash not in item["file_href"], (
        f"хэш содержимого попал в адрес файла: {item['file_href']}. Угадываемый адрес "
        f"по хэшу — оракул «есть ли у вас ЭТОТ файл» (T-08-07-01)"
    )
    assert str(store_root) not in item["file_href"]
    assert str(row[0]) in item["file_href"], (
        "адрес не адресуется записью ленты — значит он не наследует проверку "
        "видимости карточки, а заводит свою"
    )
    # И хэш не приехал наружу ОТДЕЛЬНЫМ полем: он нужен серверу, чтобы спросить
    # хранилище, и наружу не уезжает ни в каком виде.
    assert content_hash not in str(item), item


@pytest.mark.slow
@pytest.mark.db
async def test_the_new_fields_are_null_on_a_letter_and_on_a_session(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """У письма и у переписки все четыре поля документа — ``null``.

    Узел существует затем, чтобы новое поле не начало означать что-то у ЧУЖИХ
    записей: соединение с ``app.document``, написанное без охраны, дало бы
    первому попавшемуся документу карточки состояние разбора у каждой строки
    ленты — и выглядело бы это правдоподобно.
    """
    await login(client, domain.admin)
    page = await feed(client, seeded.client_id)

    others = [
        item
        for item in page["items"]
        if item["channel"] != DOCUMENT_CHANNEL and item["source_kind"] != "agent_run"
    ]
    assert others, "в ленте сида нет ни одной записи, кроме документов — узел вакуумен"
    for item in others:
        assert item["parse_state"] is None, item
        assert item["pages_total"] is None, item
        assert item["pages_without_text"] is None, item
        assert item["file_href"] is None, item


@pytest.mark.slow
@pytest.mark.db
async def test_the_file_href_is_null_when_the_bytes_are_gone(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Any,
    store_root: Path,
) -> None:
    """Байтов в хранилище нет ⇒ адреса нет ⇒ кнопки не будет.

    Правило «нет обработчика, нет и кнопки» дословно: адрес, который ответит
    404 при нажатии, обещает человеку действие, которого продукт выполнить не
    может. Обстановка НЕ выдумана — осиротеть файл может штатно (``D-08-05``:
    чистки нет, хранилище контура переживает переносы и восстановления).

    Узел утверждает ``null`` ИМЕННО у этой строки и непустой адрес до удаления:
    без второй половины он был бы зелен и у реализации, которая адреса не даёт
    никогда.
    """
    action_id, client_id, target = await a_parsed_document(client, owner, domain, database)
    row = feed_row_of_action(owner, domain.tenant_id, action_id)
    assert row is not None
    content_hash = rows_of(owner, "select content_hash from app.document where id = %s", target)[0][
        0
    ]

    await login(client, domain.admin)
    before = await feed(client, client_id)
    assert [item["file_href"] for item in before["items"] if item["id"] == str(row[0])] != [None]

    (store_root / path_for(domain.tenant_id, str(content_hash))).unlink()

    after = await feed(client, client_id)
    mine = [item for item in after["items"] if item["id"] == str(row[0])]
    assert mine and mine[0]["file_href"] is None, (
        f"адрес файла выдан при отсутствующих байтах: {mine}. Кнопка «Скачать файл» "
        f"ответит 404, то есть пообещает действие, которого нет"
    )
    # Остальные поля строки при этом целы: пропажа байтов — не пропажа записи.
    assert mine[0]["parse_state"] is not None
    assert mine[0]["pages_total"] is not None


def test_the_feed_reads_the_parse_report_only_by_keys() -> None:
    """Лента не тянет отчёт целиком: каждое вхождение ``parse_report`` — с ключом.

    Открытый вопрос 14 ``08-UI-SPEC`` говорит «лента не тянула полный отчёт», и
    цена видна только под нагрузкой: сто документов на странице × полный jsonb.
    Два скаляра этой цены не стоят, а полный отчёт приезжает при раскрытии
    (план ``08-09``).

    **Читать отчёт по ключам ЗАКОННО, и это разрешение, а не послабление.**
    ``pages_total`` и ``pages_without_text`` не существуют колонками нигде: они
    вычисляются в ``parse_report()`` и живут ТОЛЬКО ключами jsonb, а заводить им
    колонки запрещает правило самой ревизии ``0028`` — «в Postgres лежит только
    то, что участвует в предикате». Узел, требующий отсутствия слова
    ``parse_report`` в тексте запроса, покраснел бы на единственной возможной
    реализации своего же требования и подталкивал бы спрятать чтение за вьюху —
    то есть к игре с узлом, а не к соблюдению правила.

    Проба срывом: подменить два извлечения на ``d.parse_report as parse_report``.
    """
    source = Path(history_feed.__file__).read_text(encoding="utf-8")
    query = source[source.index("_ITEM_COLUMNS") : source.index("async def history_feed")]

    occurrences = [
        line.strip()
        for line in query.splitlines()
        if "parse_report" in line and not line.lstrip().startswith(("#", "*"))
    ]
    assert occurrences, "выборки parse_report нет вовсе — строке ленты показывать нечего"
    for line in occurrences:
        assert "parse_report ->>" in line, (
            f"отчёт разбора читается БЕЗ ключа: {line!r}. Полный jsonb на каждой строке "
            f"страницы — цена, которую видно только под нагрузкой"
        )
    assert "d.*" not in query, "запрос ленты выбирает из app.document всё подряд"
    # И читаются РОВНО два ключа: третий приехал бы без довода, а отчёт целиком
    # приезжает при раскрытии, а не здесь.
    assert len(occurrences) == 2, occurrences
