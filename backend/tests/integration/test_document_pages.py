"""Экран 29 со стороны сервера: страницы, полный отчёт и отдача файла.

Три предмета в одном модуле, и разводить их нельзя: у всех трёх ОДИН рубеж
видимости (``_DOCUMENT_OF_EVENT_SQL``) и одна форма отказа. Разложи их по
файлам — и правило «невидимое неотличимо от несуществующего» получило бы два
дома, а разойтись они успели бы к первому спорному случаю.

АДРЕС УЖЕ ВЫДАН БРАУЗЕРУ, И ЭТО НЕ СОВМЕСТИМОСТЬ, А РУБЕЖ
---------------------------------------------------------

План ``08-09`` называл адрес ``/api/documents/{document_id}/…``. Такой ручки
быть не может, и довод не в удобстве:

* ``history_feed.DOCUMENT_FILE_HREF`` собран планом ``08-07`` как
  ``/api/clients/{client_id}/history/{event_id}/file`` и сопровождён строкой
  «сам эндпоинт отдачи приходит планом 08-09». Ручка по документу ответила бы
  404 на каждое нажатие «Скачать файл»;
* строка ленты ``document_id`` не несёт ВОВСЕ — его нечем подставить, не
  расширив чужую выдачу (``history_feed.py`` — файл плана ``08-07``);
* адрес записи ленты УЖЕ охраняется RESTRICTIVE-политикой ``visibility``, а на
  ``app.document`` политики видимости нет НАМЕРЕННО (ревизия ``0028``: седьмая
  политика дала бы два ответа на вопрос «кому видно»).

Совпадение адреса с тем, что лента отдала браузеру, утверждается узлом
:func:`test_the_route_is_the_address_the_feed_already_handed_to_the_browser` —
иначе расхождение молчит до первого нажатия.

ПРОБА СРЫВОМ ЭТОЙ ПОЛОСЫ
------------------------

Заменить рубеж (соединение через ``public.history_event``) на прямую выборку
``app.document`` по документу ⇒ обязан покраснеть
:func:`test_the_pages_of_a_card_you_cannot_see_answer_as_the_missing_one` и
только он: на ``app.document`` стоит изоляция тенанта, но НЕ видимость, и
менеджер того же тенанта получил бы чужой договор целиком.
"""

from __future__ import annotations

import uuid
from typing import Any, Final
from urllib.parse import unquote

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.api import documents as surface
from corecrm.app.documents.intake import PAGE_SEPARATOR, document_id
from corecrm.app.documents.report import STATE_PARSING, parse_report
from corecrm.app.queries.documents import ParseReportView
from corecrm.app.queries.history_feed import DOCUMENT_FILE_HREF
from tests.integration import (
    test_auth,
    test_bus,
    test_document_feed_row,
    test_document_intake,
    test_document_parse,
)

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
rows_of = test_document_intake.rows_of
database = test_document_parse.database

attached = test_document_parse.attached
deps_with = test_document_parse.deps_with
FakeParser = test_document_parse.FakeParser
golden_pages_of = test_document_parse.golden_pages_of
GOLDEN_PDF = test_document_parse.GOLDEN_PDF
feed_row_of_action = test_document_feed_row.feed_row_of_action

#: Живые узлы помечаются ПООТДЕЛЬНО: статические разборы предмета БД не имеют, и
#: модульная метка выкинула бы их из быстрой полосы — то есть из единственного
#: прогона, который видит каждый коммит.
_DB = [pytest.mark.slow, pytest.mark.db]

#: Имя файла обстановки. Объявлено один раз: узлы сверяют с ним заголовок
#: отдачи, и второй литерал разошёлся бы с первым молча.
DOCUMENT_NAME: Final = "Договор оказания услуг № 17.pdf"

#: Имя файла, в котором есть всё, чем ломают заголовок HTTP: перевод строки,
#: возврат каретки, кавычка и точка с запятой. Приезжает из мультипарта, то есть
#: из-за границы доверия (``T-08-03-01``).
HOSTILE_NAME: Final = 'до"говор\r\nX-Injected: 1;.pdf'


def another_card(conn: psycopg.Connection[TupleRow], contour_: Contour) -> uuid.UUID:
    """ВТОРАЯ карточка того же тенанта и того же ответственного.

    Своя, а не ``test_bus.seed_client``: у того ИНН фиксирован, и второй вызов
    упёрся бы в ``client_tenant_inn_uq``. Ответственный ТОТ ЖЕ — обе карточки
    видны одному человеку, и узел проверяет предикат адреса, а не видимость:
    невидимая вторая карточка дала бы 404 по другой причине и зеленела бы при
    снятом предикате.
    """
    card_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            card_id,
            contour_.tenant_id,
            "ООО «Вторая карточка»",
            "Вторая карточка",
            f"77{uuid.uuid4().int % 10**8:08d}",
            contour_.admin.user_id,
        ),
    )
    return card_id


async def a_document(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    database_: Any,
    *,
    name: str = DOCUMENT_NAME,
    pages: tuple[tuple[int, str], ...] | None = None,
    pages_total: int | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Загрузить и разобрать документ ПРОДУКТОВОЙ цепочкой.

    Возвращает ``(client_id, event_id, document_id)``. Своих вставок нет
    намеренно: цепочка, повторённая руками, осталась бы зелёной и на сломанном
    приёме, а предмет этой полосы — то, что человек ВИДИТ после настоящей
    загрузки.
    """
    trigger, client_id, content_hash = await attached(http, conn, contour_, name)
    parser = FakeParser(
        golden_pages_of(GOLDEN_PDF) if pages is None else pages, pages_total=pages_total
    )
    outcome = await doc_consumer.parse_one(trigger, deps_with(database_, parser))
    assert outcome is DocOutcome.RECORDED
    row = feed_row_of_action(conn, contour_.tenant_id, trigger.action_id)
    assert row is not None, "шина не написала строку ленты — адресовать страницы нечем"
    return client_id, uuid.UUID(str(row[0])), document_id(contour_.tenant_id, content_hash)


async def pages_of(http: AsyncClient, client_id: uuid.UUID, event_id: uuid.UUID) -> Response:
    return await http.get(f"/api/clients/{client_id}/history/{event_id}/pages")


async def file_of(http: AsyncClient, client_id: uuid.UUID, event_id: uuid.UUID) -> Response:
    return await http.get(f"/api/clients/{client_id}/history/{event_id}/file")


# ---------------------------------------------------------------------------
# Адрес: он не выбран здесь, он уже отдан браузеру
# ---------------------------------------------------------------------------


def test_the_route_is_the_address_the_feed_already_handed_to_the_browser() -> None:
    """Ручка отдачи стоит РОВНО там, куда лента отправила кнопку «Скачать файл».

    Молчащее звено: ручка по другому адресу не роняет ни одного узла — она
    просто не вызывается, а кнопка отвечает 404 при нажатии. Узел делает
    расхождение красным на стороне, где правку и делают.

    Сверяется ШАБЛОН, а не собранный адрес: собранный совпал бы у двух шаблонов,
    отличающихся именем параметра, и узел зеленел бы на переименовании.
    """
    routes = {
        getattr(route, "path", "")
        for route in surface.router.routes
        if "history" in getattr(route, "path", "")
    }
    assert DOCUMENT_FILE_HREF in routes, (
        f"лента отдаёт браузеру {DOCUMENT_FILE_HREF!r}, а ручки по этому адресу нет: "
        f"{sorted(routes)}. Кнопка «Скачать файл» отвечает 404 при нажатии, "
        "и не краснеет ничего"
    )
    assert f"{DOCUMENT_FILE_HREF.removesuffix('/file')}/pages" in routes, (
        "страницы адресуются НЕ так же, как файл: два адреса одного документа — "
        "это два ответа на вопрос «кому видно», и разойдутся они молча"
    )


# ---------------------------------------------------------------------------
# Страницы: порядок, смещение и согласие с провенансом
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_pages_arrive_in_ascending_order_each_carrying_its_offset(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Порядок — по возрастанию номера; ``char_from`` есть у КАЖДОЙ и не ``null``.

    Утверждается ПОРЯДОК, а не состав: набор страниц решает разбор, а порядок —
    контракт выдачи. Страница 1 сверху: внутри документа время чтения идёт
    вперёд, тогда как лента снаружи остаётся обратной.
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)

    response = await pages_of(client, client_id, event_id)
    assert response.status_code == 200, response.text
    pages = response.json()["pages"]
    assert len(pages) > 1, "обстановка одностраничная — порядок на ней недоказуем"

    numbers = [page["page"] for page in pages]
    assert numbers == sorted(numbers), f"страницы приехали не по возрастанию: {numbers}"
    assert numbers[0] == 1, f"первой приехала не первая страница: {numbers[0]}"
    assert all(isinstance(page["char_from"], int) for page in pages), (
        f"у страницы нет смещения: {[page for page in pages if page['char_from'] is None]}. "
        "Без него подсветка цитаты не найдёт свою страницу, и единственной "
        "альтернативой станет поиск по тексту, запрещённый P8-14"
    )
    offsets = [page["char_from"] for page in pages]
    assert offsets == sorted(offsets), f"смещения не растут вместе с номерами: {offsets}"


@pytest.mark.slow
@pytest.mark.db
async def test_every_span_falls_into_the_page_whose_number_the_span_itself_names(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """СОГЛАСИЕ КООРДИНАТ: у каждого спана ровно одна страница, и это ЕГО страница.

    Это и есть то, чем Экран 29 отличается от экрана, который «показывает
    страницы». Подсветка ищет носителя координаты по числу; если диапазоны
    страниц и координаты спанов посчитаны разными правилами, цитата встанет не
    на той странице — правдоподобно и молча.

    Проверяются ОБЕ половины: страница ровно одна (не ноль и не две) И её номер
    равен ``span.page``. Узел на «хотя бы одна» был бы зелен при перекрытии
    диапазонов.
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)
    pages = (await pages_of(client, client_id, event_id)).json()["pages"]
    spans = rows_of(
        owner,
        "select id, page, char_from from public.content_span"
        " where tenant_id = %s and source_kind = 'document'",
        domain.tenant_id,
    )
    assert spans, "у документа нет ни одного фрагмента — сверять нечего"

    for span, page_number, char_from in spans:
        holders = [
            page
            for page in pages
            if page["char_from"] <= char_from < page["char_from"] + len(page["text"])
        ]
        assert len(holders) == 1, (
            f"координата {char_from} фрагмента {span} лежит на {len(holders)} страницах "
            f"из {len(pages)}: {[page['page'] for page in holders]}. Подсветка ищет "
            "носителя по числу, и ноль носителей — это промах, а два — выбор наугад"
        )
        assert holders[0]["page"] == page_number, (
            f"фрагмент {span} называет страницу {page_number}, а его координата лежит "
            f"на странице {holders[0]['page']}. Цитата встала бы не на той странице — "
            "то есть соврала бы про то, из какого пункта взят факт"
        )


@pytest.mark.slow
@pytest.mark.db
async def test_the_page_offsets_are_the_ones_the_glued_body_would_give(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Смещения растут ДЛИНОЙ страницы плюс разделитель — числом, а не на глаз.

    Согласие координат выше зелено и у смещений, посчитанных иначе, но
    согласованно неверно. Здесь смещение пересчитывается независимо, тем же
    правилом, которым его пишет приём (:data:`PAGE_SEPARATOR`).
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)
    pages = (await pages_of(client, client_id, event_id)).json()["pages"]

    expected = 0
    for page in pages:
        assert page["char_from"] == expected, (
            f"страница {page['page']} начинается на {page['char_from']}, а склейка "
            f"предыдущих даёт {expected}. Координаты цитаты отсчитаны от склеенного "
            "тела, и расхождение уводит подсветку на соседнюю страницу"
        )
        expected += len(page["text"]) + len(PAGE_SEPARATOR)


@pytest.mark.slow
@pytest.mark.db
async def test_a_page_without_text_is_a_record_with_empty_text_and_not_a_gap(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Страница без текста ПРИСУТСТВУЕТ в ответе — пустой, но записью.

    Пропущенная страница на экране неотличима от несуществующей: человек
    пролистал бы с третьей на пятую и решил, что четвёртой в договоре нет.
    """
    pages = ((1, "Первая страница договора."), (2, ""), (3, "Третья страница договора."))
    client_id, event_id, _document = await a_document(
        client, owner, domain, database, pages=pages, pages_total=3
    )
    await login(client, domain.admin)

    answer = (await pages_of(client, client_id, event_id)).json()["pages"]
    assert [page["page"] for page in answer] == [1, 2, 3], (
        f"страница без текста выпала из ответа: {[page['page'] for page in answer]}"
    )
    empty = next(page for page in answer if page["page"] == 2)
    assert empty["text"] == "", f"страница без текста приехала с текстом: {empty['text']!r}"
    assert isinstance(empty["char_from"], int), "у пустой страницы нет смещения"


# ---------------------------------------------------------------------------
# Полный отчёт: он приезжает ЗДЕСЬ и не тянется лентой
# ---------------------------------------------------------------------------


def test_the_report_view_names_only_keys_that_the_report_home_produces() -> None:
    """У отчёта ОДИН дом, и имена величин спрашиваются у него.

    Молчащее звено: переименуй ключ в ``app/documents/report.py`` — величина
    приехала бы в выдачу нулём, шапка Экрана 29 сказала бы «таблиц 0», и не
    покраснело бы ничего. Узел без базы, в быстрой полосе, потому что предмет —
    согласие двух модулей, а не состояние строки.
    """
    produced = frozenset(
        parse_report(
            pages_total=1,
            pages=(),
            tables_found=0,
            pipeline_version="x",
            approximate_pages=False,
            pages_ocr=0,
        )
    )
    declared = frozenset(ParseReportView.model_fields)
    assert declared <= produced, (
        f"выдача называет величины, которых дом отчёта не производит: "
        f"{sorted(declared - produced)}. Они приедут человеку нулями"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_full_report_arrives_here_and_the_feed_still_carries_only_two_numbers(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Полный отчёт — в раскрытии, пороговая часть — в строке ленты.

    Обе половины в одном узле намеренно: «полный отчёт приехал» зелено и у
    выдачи, которая начала тянуть его ЕЩЁ И лентой, — а это ровно цена,
    отвергнутая планом ``08-07`` (сто документов на странице × полный jsonb).
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)

    report = (await pages_of(client, client_id, event_id)).json()["parse_report"]
    assert report is not None, "разобранный документ приехал без отчёта"
    assert set(report) == set(ParseReportView.model_fields)
    assert report["pipeline_version"], "версия конвейера разбора пуста — судить документ нечем"
    assert report["pages_total"] >= 1

    feed = await client.get(f"/api/clients/{client_id}/history")
    assert feed.status_code == 200, feed.text
    row = next(item for item in feed.json()["items"] if item["id"] == str(event_id))
    assert "parse_report" not in row, (
        "строка ленты начала тянуть полный отчёт целиком — решение плана 08-07 отменено"
    )
    assert (
        row["parse_state"] == (await pages_of(client, client_id, event_id)).json()["parse_state"]
    ), "состояние разбора разошлось между лентой и раскрытием — второй дом факта"


@pytest.mark.slow
@pytest.mark.db
async def test_a_document_still_parsing_answers_its_ready_pages_and_says_it_is_parsing(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояние 3 Экрана 29: готовые страницы есть, разбор идёт — и это ответ.

    Обстановка ставится ВЛАДЕЛЬЦЕМ, а не продуктовой цепочкой, и это осознанно:
    приём пишет страницы и состояние ОДНОЙ транзакцией, то есть «разбирается и
    страница уже есть» сегодня продуктом не порождается. Предмет узла — ВЫДАЧА:
    она обязана отдать то, что лежит, а не решать за разбор.

    Без этого узла «страниц нет» и «разбор идёт» были бы для браузера одним
    ответом, и Экран 29 не смог бы их различить.
    """
    trigger, client_id, content_hash = await attached(client, owner, domain, DOCUMENT_NAME)
    assert trigger.action_id
    target = document_id(domain.tenant_id, content_hash)
    row = feed_row_of_action(owner, domain.tenant_id, trigger.action_id)
    assert row is not None
    owner.execute(
        "insert into app.document_page (tenant_id, document_id, page, char_from, text)"
        " values (%s, %s, 1, 0, %s)",
        (domain.tenant_id, target, "Первая готовая страница."),
    )

    await login(client, domain.admin)
    answer = (await pages_of(client, client_id, uuid.UUID(str(row[0])))).json()
    assert answer["parse_state"] == STATE_PARSING
    assert answer["parse_report"] is None, (
        "у неразобранного документа появился отчёт — NULL здесь означает «разбора "
        "ещё не было», а не «претензий нет»"
    )
    assert [page["page"] for page in answer["pages"]] == [1], (
        f"готовая страница не доехала: {answer['pages']}. «Страниц нет» и «разбор "
        "идёт» стали для браузера одним ответом"
    )


# ---------------------------------------------------------------------------
# Рубеж видимости: «не видно» и «нет» совпадают ПОБАЙТОВО
# ---------------------------------------------------------------------------


def _comparable(response: Response) -> tuple[int, bytes, dict[str, str]]:
    """Ответ без того, что меняется от вызова к вызову.

    Убираются ``date`` (момент) и ``content-length`` не убирается намеренно:
    длина тела — часть ответа, и разойтись она может только вместе с телом.
    """
    headers = {
        name: value for name, value in response.headers.items() if name.lower() not in {"date"}
    }
    return response.status_code, response.content, headers


@pytest.mark.slow
@pytest.mark.db
def test_the_document_tables_carry_no_visibility_policy_and_so_the_join_is_the_boundary(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """ЗАМЕР, объясняющий, почему рубеж — соединение, а не фильтр рядом.

    Политик ``visibility`` шесть, все в схеме ``public``. На ``app.document`` и
    ``app.document_page`` их НЕТ намеренно (ревизия ``0028``: седьмая политика
    дала бы два ответа на вопрос «кому видно»). Значит выборка, начинающаяся с
    ``app.document``, изоляцию тенанта пройдёт, а видимость — нет: менеджер того
    же контура получил бы чужой договор целиком.

    **Пробы срывом «убрать рубеж» у этой половины НЕ существует, и это свойство
    конструкции.** Адреса к документу помимо записи ленты нет вовсе, а на записи
    ленты политика стоит — то есть рубеж не предикат, который можно вычеркнуть,
    а единственный путь. Узел держит ПРЕДПОСЫЛКУ этого утверждения: появись
    политика на документных таблицах — и довод «соединение и есть рубеж»
    перестал бы быть единственным, а исчезни она с ленты — рубежа не стало бы
    вовсе.
    """
    policies = {
        (str(row[0]), str(row[1])): str(row[2])
        for row in owner.execute(
            "select schemaname, tablename, policyname from pg_policies"
            " where policyname = 'visibility'"
        )
    }
    assert ("public", "history_event") in policies, (
        "с записи ленты снята политика visibility — рубеж страниц и файла исчез "
        "вместе с ней, и ни один узел этого не назовёт"
    )
    assert ("app", "document") not in policies and ("app", "document_page") not in policies, (
        f"на документных таблицах появилась политика видимости: {sorted(policies)}. "
        "Это второй ответ на вопрос «кому видно», и разойдутся они молча"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_pages_of_a_card_you_cannot_see_answer_as_the_missing_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Невидимый документ и несуществующий — ОДИН ответ, сверенный побайтово.

    Обстановка ВНУТРИТЕНАНТНАЯ: кросс-тенантная проба здесь холоста — её удержала
    бы ``tenant_isolation``, и узел был бы зелен при снятом рубеже видимости.
    Карточка принадлежит администратору, спрашивает менеджер — тот же тенант,
    другая видимость.

    Сверяются код, тело и заголовки: различие в любом из трёх делает поверхность
    оракулом «такой документ есть, но он не ваш».
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)

    await login(client, domain.admin)
    mine = await pages_of(client, client_id, event_id)
    assert mine.status_code == 200, (
        f"видящий карточку не получил её страниц: {mine.text}. Рубеж, закрытый в обе "
        "стороны, это не рубеж, а стена"
    )

    await login(client, domain.manager)
    invisible = await pages_of(client, client_id, event_id)
    missing = await pages_of(client, client_id, uuid.uuid4())
    assert _comparable(invisible) == _comparable(missing), (
        f"ответы разошлись: невидимый {_comparable(invisible)}, несуществующий "
        f"{_comparable(missing)}. Различие и есть оракул «этот документ существует»"
    )
    assert invisible.status_code == 404


@pytest.mark.slow
@pytest.mark.db
async def test_the_file_of_a_card_you_cannot_see_answers_as_the_missing_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """То же для БАЙТОВ, и здесь цена ошибки выше всего: утечёт сам договор."""
    client_id, event_id, _document = await a_document(client, owner, domain, database)

    await login(client, domain.admin)
    assert (await file_of(client, client_id, event_id)).status_code == 200

    await login(client, domain.manager)
    invisible = await file_of(client, client_id, event_id)
    missing = await file_of(client, client_id, uuid.uuid4())
    assert _comparable(invisible) == _comparable(missing), (
        f"ответы разошлись: невидимый {_comparable(invisible)}, несуществующий "
        f"{_comparable(missing)}"
    )
    assert invisible.status_code == 404


@pytest.mark.slow
@pytest.mark.db
async def test_a_record_of_another_card_is_not_served_under_the_card_you_name(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Адрес несёт ДВА идентификатора, и второй — не украшение.

    Запись чужой карточки ТОГО ЖЕ тенанта, спрошенная под своей карточкой,
    обязана отвечать «нет»: иначе всякий, кто видит одну карточку, читает
    документы всех, чьи записи он сумеет назвать.
    """
    first, event_id, _document = await a_document(client, owner, domain, database)
    second = another_card(owner, domain)
    await login(client, domain.admin)

    assert (await pages_of(client, first, event_id)).status_code == 200
    assert (await pages_of(client, second, event_id)).status_code == 404, (
        "страницы записи чужой карточки отданы под названной карточкой — предикат "
        "client_id в выборке перестал действовать"
    )
    assert (await file_of(client, second, event_id)).status_code == 404


@pytest.mark.slow
@pytest.mark.db
async def test_a_reverted_document_serves_neither_pages_nor_file(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Откат снял документ ⇒ страниц и байтов больше нет. СТРУКТУРНО.

    Пиннинг: соединение ``history_event`` → ``app.document`` не срабатывает,
    потому что компенсация сняла строку документа, а страницы ушли каскадом
    внешнего ключа. Предиката ``undone_by_action_id is null`` в выборке НЕТ
    намеренно — он был бы вторым правилом того же факта. Узел утверждает, что
    структурная причина ещё жива: заведись каскад иначе — и ссылка вела бы в
    содержимое, которое человек удалил (``T-08-07-05``).
    """
    trigger, client_id, content_hash = await attached(client, owner, domain, DOCUMENT_NAME)
    outcome = await doc_consumer.parse_one(
        trigger, deps_with(database, FakeParser(golden_pages_of(GOLDEN_PDF)))
    )
    assert outcome is DocOutcome.RECORDED
    row = feed_row_of_action(owner, domain.tenant_id, trigger.action_id)
    assert row is not None
    event_id = uuid.UUID(str(row[0]))
    target = document_id(domain.tenant_id, content_hash)

    await login(client, domain.admin)
    assert (await pages_of(client, client_id, event_id)).status_code == 200

    # `force` обязателен: разбор пишет в ту же строку `app.document`, то есть у
    # разобранного документа поверх действия всегда лежит чужая правка.
    reverted = await client.post(
        "/api/commands/action.revert",
        json={"action_id": trigger.action_id, "subject_id": str(client_id), "force": True},
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert reverted.status_code == 200, reverted.text
    assert rows_of(owner, "select id from app.document where id = %s", target) == []
    assert (
        rows_of(owner, "select page from app.document_page where document_id = %s", target) == []
    ), "страницы пережили откат документа — каскад внешнего ключа перестал действовать"

    assert (await pages_of(client, client_id, event_id)).status_code == 404, (
        "откатанный документ продолжает отдавать страницы — ссылка ведёт в "
        "содержимое, которое человек удалил"
    )
    assert (await file_of(client, client_id, event_id)).status_code == 404


# ---------------------------------------------------------------------------
# Отдача файла: вложением, без рендера и без инъекции заголовка
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_file_arrives_whole_as_an_attachment_the_browser_will_not_render(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """Байты те же, что загружали; заголовков два, и оба несущие (``T-08-09-02``).

    PDF из недоверенного источника несёт внутри и JavaScript, и внешние ссылки.
    ``attachment`` не даёт браузеру его рендерить, ``nosniff`` — додумать тип за
    нас. Проверяются оба: один без другого закрывает половину.
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)

    response = await file_of(client, client_id, event_id)
    assert response.status_code == 200, response.text
    assert response.content == GOLDEN_PDF.read_bytes(), "отданные байты не равны загруженным"
    assert response.headers["x-content-type-options"] == "nosniff"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;"), (
        f"файл отдан не вложением: {disposition!r}. PDF из недоверенного источника "
        "отрисовался бы в браузере вместе со всем, что в нём вложено"
    )
    assert "filename*=UTF-8''" in disposition, (
        f"имя файла уехало не в кодированной форме: {disposition!r}"
    )


def test_the_attachment_header_encodes_everything_that_could_break_it() -> None:
    """Сборка заголовка — чистая функция, и мерить её надо ОТДЕЛЬНО от транспорта.

    **Первая редакция этого узла была холостой, и замер это показал.** Она гнала
    враждебное имя продуктовой цепочкой, а ``httpx`` кодирует ``filename``
    мультипарта сам: до сервера доезжало уже ``%0D%0A``, то есть узел измерял
    чужую библиотеку и был бы зелен при полном отсутствии кодирования у нас.
    Клиент, собирающий мультипарт руками (``curl`` с телом из файла), такого
    кодирования не делает — угроза настоящая, а проба была ложной.

    Утверждаются ОБЕ половины: заголовок сломать нечем И имя не вычищено —
    круговой прогон даёт исходную строку, то есть человек получит файл с
    правильным именем, а не с обезвреженным.
    """
    value = surface._attachment(HOSTILE_NAME)
    assert value.startswith("attachment; filename*=UTF-8''"), value
    assert "\r" not in value and "\n" not in value, f"заголовок разрывается: {value!r}"
    assert '"' not in value and ";" not in value.removeprefix("attachment;"), (
        f"в значении остались знаки, которыми заголовок и ломают: {value!r}"
    )
    assert "%0D%0A" in value.upper(), f"перевод строки не закодирован: {value!r}"
    assert unquote(value.split("''", 1)[1]) == HOSTILE_NAME, (
        "имя не пережило кодирование — человек получит файл с чужим именем"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_hostile_file_name_in_the_store_cannot_add_a_header_of_its_own(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """То же на ПОВЕРХНОСТИ: имя из базы не добавляет ответу своего заголовка.

    Имя подсаживается ВЛАДЕЛЬЦЕМ, а не продуктовой цепочкой, и это не обход
    правила «узел ходит продуктом», а следствие замера: ``httpx`` кодирует
    ``filename`` мультипарта сам, и цепочка доказала бы исправность ``httpx``.
    Предмет здесь — то, что делает с уже записанным именем ОТДАЧА.
    """
    client_id, event_id, target = await a_document(client, owner, domain, database)
    owner.execute("update app.document set filename = %s where id = %s", (HOSTILE_NAME, target))
    await login(client, domain.admin)

    response = await file_of(client, client_id, event_id)
    assert response.status_code == 200, response.text
    assert "x-injected" not in {name.lower() for name in response.headers}, (
        f"имя файла добавило ответу свой заголовок: {dict(response.headers)}"
    )
    disposition = response.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert unquote(disposition.split("''", 1)[1]) == HOSTILE_NAME


@pytest.mark.slow
@pytest.mark.db
async def test_the_address_of_the_file_carries_no_content_hash(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """``T-08-07-01``: хэш в адресе был бы оракулом «есть ли у вас ЭТОТ файл».

    Проверяется то, что лента ОТДАЛА, а не то, что мы собрали: адрес приходит
    браузеру строкой ленты, и именно он станет ссылкой.
    """
    client_id, event_id, _document = await a_document(client, owner, domain, database)
    await login(client, domain.admin)

    feed = await client.get(f"/api/clients/{client_id}/history")
    row = next(item for item in feed.json()["items"] if item["id"] == str(event_id))
    href = row["file_href"]
    assert href is not None, "адреса файла нет — кнопки «Скачать файл» не будет вовсе"
    hashes = rows_of(
        owner, "select content_hash from app.document where tenant_id = %s", domain.tenant_id
    )
    assert hashes, "у документа нет хэша — узел проверял бы пустоту"
    assert all(str(row[0]) not in href for row in hashes), (
        f"хэш содержимого уехал в адрес: {href}. Угадываемый путь позволяет "
        "проверять наличие чужого документа, не имея прав на карточку"
    )
    assert (await client.get(href)).status_code == 200, (
        f"адрес, выданный лентой, не обслуживается: {href}"
    )
