"""D-17, ВТОРАЯ ПОЛОВИНА: узел-ОБЪЯВЛЕНИЕ дефекта, а не его починка.

Модуль существует потому, что **перепрогон разбора нечем построить честно**, и
причина измерена, а не выведена. Форма взята у ``08-06`` дословно: тот объявил
``D-08-08`` узлом, который ``08-07`` затем переписал, — красное лучше тишины, а
объявленный дефект дешевле обнаруженного через две волны.

ЧТО ТРЕБУЕТ ПЛАН И ЧЕГО ЕМУ НЕ ХВАТАЕТ
---------------------------------------

``08-09`` требует: «Перепрогон разбора кладёт спаны РЯДОМ: ссылка, выданная до
него, продолжает разрешаться, **а корпус не удваивается**». Половины две, и
судьба у них разная.

**Первая половина достижима.** Заявка разбора предикатом ``parse_state =
'parsing'`` второго разбора не пропускает, а вставка страницы — голый INSERT
против первичного ключа ``(document_id, page)``; обе правки живут в
``app/documents/intake.py``, то есть внутри плана. Ревизия ``0028`` вдобавок уже
выдала ``update (char_from, text) on app.document_page`` СЛОВАМИ «перепрогон
разбора переписывает ТЕКСТ страницы под тем же ключом» — механизм провизионирован
заранее, а не отсутствует.

**Вторая половина НЕДОСТИЖИМА в объёме плана, и это дефект планирования.**
``D-17`` говорит прямо: «Документ и его спаны несут **версию конвейера разбора**
(не только ``chunker_version``)». Ревизия ``0028`` реализовала половину —
``app.document.pipeline_version`` есть, а **у спана такой колонки нет**. Корпус
(``worker/src/corecrm_worker/corpus.py::_SPANS``) фильтрует по
``chunker_version`` и ``record_class``; нарезчик перепрогоном не меняется, значит
ОБА поколения спанов проходят фильтр, и корпус клиента удваивается. ASK начал бы
цитировать одно место дважды, и выглядело бы это как две независимые находки.

Починка требует ревизии ``0031`` (различитель поколения) и правки
``worker/.../corpus.py`` — **ни один из двух файлов в ``files_modified`` плана
``08-09`` не значится**. Отгрузить глагол перепрогона без второй половины значило
бы ввести удвоение корпуса СВОИМИ РУКАМИ: сегодня его нет, потому что второго
разбора не бывает вовсе.

**Поэтому глагол ``corecrm docparse --reparse`` этим планом НЕ отгружается.**
Вместо него — эти узлы: они меряют все три предпосылки, и каждый обязан
покраснеть в тот день, когда предпосылка исчезнет.

ЧЕГО ЭТОТ МОДУЛЬ НЕ ДОКАЗЫВАЕТ
------------------------------

Он не доказывает, что перепрогон работает: перепрогона нет. Он доказывает, что
его сегодня НЕЛЬЗЯ построить, не нарушив либо ``D-17``, либо границу плана, — и
называет, чего для этого не хватает, числом и именем колонки.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.documents import intake
from corecrm.app.documents.intake import document_id
from corecrm.app.documents.report import STATE_CLEAN, parse_report
from corecrm.domain.spans import span_id
from tests.conftest import APP_ROLE
from tests.integration import (
    test_auth,
    test_bus,
    test_document_fields,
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
corpus_of = test_document_fields._corpus_of
spans_query_of_the_worker = test_document_fields._spans_query_of_the_worker

#: Колонки ``public.content_span``, которые МОГЛИ БЫ различить поколение разбора.
#: Ни одной из них сегодня нет, и это утверждение узла, а не список пожеланий.
GENERATION_COLUMNS: Final = frozenset(
    {"pipeline_version", "parse_version", "generation", "superseded_at", "superseded_by"}
)


async def a_parsed_document(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    database_: Any,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Загрузить и разобрать документ ПРОДУКТОВОЙ цепочкой.

    Возвращает ``(client_id, interaction_id, document_id)``.
    """
    trigger, client_id, content_hash = await attached(http, conn, contour_, "Договор №31.pdf")
    outcome = await doc_consumer.parse_one(
        trigger, deps_with(database_, FakeParser(golden_pages_of(GOLDEN_PDF)))
    )
    assert outcome is DocOutcome.RECORDED
    target = document_id(contour_.tenant_id, content_hash)
    row = rows_of(conn, "select interaction_id from app.document where id = %s", target)
    assert row, "разобранного документа нет в базе"
    return client_id, uuid.UUID(str(row[0][0])), target


# ---------------------------------------------------------------------------
# Предпосылка 1: второго разбора сегодня не бывает ВОВСЕ
# ---------------------------------------------------------------------------


def test_the_claim_of_a_parse_is_predicated_on_the_state_and_so_a_second_one_cannot_claim() -> None:
    """Заявка разбора требует ``parse_state = 'parsing'`` — разбор одноразовый.

    Первая половина дефекта, и она ЧИНИТСЯ в объёме плана: предикат живёт в
    ``intake.py``. Узел пиннит его текстом, а не исходом: исход «вернулось
    ``None``» одинаков и у предиката состояния, и у любой другой причины.
    """
    claim = intake._CLAIM_PARSE_SQL
    assert "where id = %s and parse_state = %s" in claim, (
        f"заявка разбора изменила форму: {claim!r}. Ключ идемпотентности разбора — "
        "этот предикат, и перепрогон обязан считаться с ним, а не обходить его"
    )
    insert = intake._INSERT_PAGE_SQL
    assert "on conflict" not in insert.lower(), (
        f"вставка страницы перестала быть голой: {insert!r}. Если это сделано ради "
        "перепрогона — узел-объявление пора переписывать, а не ослаблять"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_parse_of_the_same_document_records_nothing_at_all(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """ЗАМЕР той же предпосылки на ПРОДУКТЕ: второй разбор не пишет ничего.

    Не пересказ предиката, а его следствие: ни страницы, ни спана, ни события.
    Именно поэтому удвоения корпуса сегодня НЕТ — не потому, что фильтр умеет
    различать поколения, а потому что второго поколения не возникает.
    """
    _client_id, interaction_id, target = await a_parsed_document(client, owner, domain, database)
    before = rows_of(
        owner, "select count(*) from public.content_span where source_id = %s", interaction_id
    )[0][0]
    pages_before = rows_of(
        owner, "select count(*) from app.document_page where document_id = %s", target
    )[0][0]
    assert before > 0 and pages_before > 0, "разбор ничего не записал — обстановка пуста"

    report = parse_report(
        pages_total=2,
        pages=(),
        tables_found=0,
        pipeline_version="pdfplumber-9.9.9",
        approximate_pages=False,
        pages_ocr=0,
    )
    async with deps_with(database, FakeParser(())).session(domain.tenant_id) as uow:
        again = await intake.record_parsed_pages(
            uow,
            tenant_id=domain.tenant_id,
            document_id=target,
            pages=((1, "Текст второго поколения."),),
            report=report,
            parse_state=STATE_CLEAN,
        )
    assert again is None, (
        "второй разбор ЗАЯВИЛСЯ: предикат состояния перестал быть ключом идемпотентности, "
        "и повторная доставка JetStream теперь удваивает страницы и спаны"
    )
    after = rows_of(
        owner, "select count(*) from public.content_span where source_id = %s", interaction_id
    )[0][0]
    assert after == before, f"спанов стало {after} против {before}"


# ---------------------------------------------------------------------------
# ДЕФЕКТ: у спана нет различителя поколения разбора (D-17, половина вторая)
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_no_column_of_a_span_says_which_parse_generation_produced_it(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``D-17`` требует версию конвейера У СПАНА. Её НЕТ. Это и есть дефект.

    Дословно: «Документ и его спаны несут версию конвейера разбора (не только
    ``chunker_version``)». Ревизия ``0028`` положила её на ``app.document`` и не
    положила на ``public.content_span`` — половина решения, о которой никто не
    покраснел, потому что второго разбора не бывает.

    Узел читает КАТАЛОГ, а не текст ревизии: ревизия могла быть написана и не
    применена. Он обязан покраснеть в день, когда различитель появится, — тогда
    объявление дефекта пора заменить починкой.
    """
    columns = {
        str(row[0])
        for row in owner.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'content_span'"
        )
    }
    assert columns, "таблицы public.content_span нет в каталоге"
    assert "chunker_version" in columns, (
        "у спана исчезла версия НАРЕЗКИ — сломан не перепрогон, а провенанс целиком"
    )
    present = columns & GENERATION_COLUMNS
    assert present == frozenset(), (
        f"у спана появился различитель поколения разбора: {sorted(present)}. "
        "Вторая половина D-17 реализована — этот узел-объявление пора заменить "
        "узлами перепрогона, а корпус научить спрашивать активную версию"
    )


def test_the_corpus_asks_the_chunker_version_and_knows_nothing_about_the_parse_pipeline() -> None:
    """Вторая половина того же дефекта — на стороне ЧИТАТЕЛЯ корпуса.

    Запрос читается ИЗ ИСХОДНИКА воркера (импорт невозможен: второй uv-проект), и
    это тот же приём, которым ``08-08`` доказал ``D-21`` на продукте. Копия
    запроса в тесте доказывала бы исправность копии.

    Утверждается ровно одно: в фильтре нет НИЧЕГО про конвейер разбора. Значит
    два поколения спанов одного документа для корпуса неразличимы.
    """
    sql = spans_query_of_the_worker()
    assert "chunker_version" in sql, "корпус перестал фильтровать по версии нарезки"
    assert "record_class" in sql, "корпус перестал фильтровать по классу записи (D-21)"
    for absent in ("pipeline_version", "app.document", "parse_"):
        assert absent not in sql, (
            f"корпус научился спрашивать {absent!r}: {sql!r}. Вторая половина D-17 "
            "реализована — узел-объявление пора заменить узлом «корпус не удвоился»"
        )


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_generation_of_spans_would_double_the_corpus_measured_not_argued(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], database: Any
) -> None:
    """ЗАМЕР ЦЕНЫ: поколение, положенное РЯДОМ, попадает в корпус целиком.

    Второе поколение ставится руками — ровно так, как его положил бы перепрогон:
    тот же ``source_id``, тот же ``chunker_version`` (нарезчик перепрогоном не
    меняется), тот же ``record_class``, ``ord`` со сдвигом (``_SPAN_TAIL_SQL``
    даёт ``max(ord) + 1``). Ни одного отличия, за которое корпус мог бы
    зацепиться, — и узел показывает это ЧИСЛОМ, а не доводом.

    Именно поэтому глагол перепрогона этим планом не отгружается: он ввёл бы
    ровно это удвоение, а ASK начал бы цитировать одно место дважды — и выглядело
    бы это как две независимые находки.
    """
    client_id, interaction_id, _document = await a_parsed_document(client, owner, domain, database)
    first = corpus_of(owner, domain.tenant_id, client_id)
    document_rows = [row for row in first if str(row[1]) == "document"]
    assert document_rows, "фрагментов документа в корпусе нет — замер был бы пустым"

    tail = rows_of(
        owner,
        "select coalesce(max(ord), -1) + 1 from public.content_span"
        " where source_id = %s and chunker_version = %s",
        interaction_id,
        ACTIVE_CHUNKER_VERSION,
    )[0][0]
    for offset, row in enumerate(document_rows):
        ord_ = int(tail) + offset
        owner.execute(
            "insert into public.content_span"
            " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
            "  record_class, page, quote, text)"
            " values (%s, %s, 'document', %s, %s, %s, %s, 'observed', 1, %s, %s)",
            (
                span_id(interaction_id, ord_, ACTIVE_CHUNKER_VERSION),
                domain.tenant_id,
                interaction_id,
                ord_,
                ACTIVE_CHUNKER_VERSION,
                client_id,
                str(row[2]),
                str(row[3]),
            ),
        )

    second = corpus_of(owner, domain.tenant_id, client_id)
    doubled = [row for row in second if str(row[1]) == "document"]
    assert len(doubled) == 2 * len(document_rows), (
        f"корпус НЕ удвоился: было {len(document_rows)} фрагментов документа, стало "
        f"{len(doubled)}. Значит различитель поколения появился — узел-объявление "
        "пора заменить узлом «корпус берёт ОДНУ версию»"
    )
    texts = [str(row[3]) for row in doubled]
    assert len(set(texts)) == len(document_rows), (
        "тексты двух поколений разошлись — обстановка не воспроизводит перепрогон"
    )


# ---------------------------------------------------------------------------
# Что у перепрогона УЖЕ готово: гранты и отсутствие уникальности
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_the_schema_is_already_provisioned_for_a_reparse_and_the_missing_piece_is_named(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Что у перепрогона ЕСТЬ — чтобы следующий план не строил заново.

    Три предпосылки, все три уже в схеме:

    * на ``public.content_span`` НЕТ уникальности по ``(source_id, ord)`` —
      требование ревизии ``0003``, записанное в ней словами;
    * роли приложения выдан ``update (char_from, text) on app.document_page`` —
      ревизия ``0028``, словами «перепрогон разбора переписывает ТЕКСТ страницы
      под тем же ключом»;
    * ``update`` на ``public.content_span`` НЕ выдан, и это рубеж: попытка
      «обновить спан на месте» упирается в права, а не в дисциплину.

    Не хватает ровно одного — различителя поколения у спана (узел выше).
    """
    unique = [
        str(row[0])
        for row in owner.execute(
            "select indexdef from pg_indexes"
            " where schemaname = 'public' and tablename = 'content_span'"
        )
        if "UNIQUE" in str(row[0]) and "source_id" in str(row[0]) and "ord" in str(row[0])
    ]
    assert unique == [], (
        f"на content_span появилась уникальность по (source_id, ord): {unique}. "
        "Перепрогон перестал быть выразимым вовсе — все выданные ссылки умрут"
    )

    # ГРАНТОПОЛУЧАТЕЛЬ НАЗВАН ЯВНО, и это не формальность: владелец таблицы имеет
    # все привилегии на неё по построению, и запрос без `grantee` покрасил бы узел
    # на собственном UPDATE владельца — что и случилось на первой редакции.
    columns = {
        (str(row[0]), str(row[1]))
        for row in owner.execute(
            "select table_name, column_name from information_schema.column_privileges"
            " where table_schema = 'app' and table_name = 'document_page'"
            "   and privilege_type = 'UPDATE' and grantee = %s",
            (APP_ROLE,),
        )
    }
    assert {("document_page", "char_from"), ("document_page", "text")} <= columns, (
        f"колоночный грант UPDATE на страницы исчез: {sorted(columns)}. Ревизия 0028 "
        "выдала его ПОД ПЕРЕПРОГОН — без него страницы пришлось бы удалять и "
        "вставлять заново, то есть терять их на время транзакции"
    )
    span_update = [
        str(row[1])
        for row in owner.execute(
            "select table_name, privilege_type from information_schema.table_privileges"
            " where table_schema = 'public' and table_name = 'content_span'"
            "   and privilege_type = 'UPDATE' and grantee = %s",
            (APP_ROLE,),
        )
    ]
    assert span_update == [], (
        f"на content_span выдан UPDATE: {span_update}. Спан append-only — правка текста "
        "фрагмента означала бы, что выданная цитата задним числом стала другой"
    )


def test_the_declaration_says_out_loud_what_is_missing() -> None:
    """Приём ``07-03``: то, что модуль НЕ доказывает, читается узлом, а не глазом.

    Докстрока модуля обязана называть недостающее ИМЕНЕМ и ФАЙЛАМИ. Проза,
    оставленная без узла, выпадает вместе с первым рефакторингом — и следующий
    план прочитает зелёную полосу как «перепрогон готов».
    """
    text = __doc__ or ""
    for required in ("D-17", "corpus.py", "files_modified", "0031"):
        assert required in text, (
            f"объявление дефекта перестало называть {required!r}: следующий план "
            "прочитает эти узлы как доказательство того, что перепрогон работает"
        )
    assert re.search(r"НЕ отгружается", text), (
        "из объявления исчезла главная строка — что глагол перепрогона планом не сдан"
    )
