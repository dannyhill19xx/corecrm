"""Разбор документа: страницы, фрагменты со СТРАНИЦЕЙ и событие ПОСЛЕ них.

Полоса про один процесс и четыре его свойства, и каждое проверяется отдельно,
потому что из другого не выводится:

* **координата.** У каждого фрагмента документа есть номер страницы, и ровно
  одна страница содержит его ``char_from``. Это и есть то, чем Экран 29 найдёт
  место цитаты КООРДИНАТОЙ, а не поиском по тексту (``P8-14``: повторяющаяся
  строка подсветилась бы первым вхождением);
* **идемпотентность.** Повторная доставка события — норма JetStream, а не
  отказ: ни страниц, ни фрагментов от неё не прибавляется;
* **порядок.** ``interaction.created`` уезжает в ``app.outbox`` ПОСЛЕ
  фрагментов и в ТОЙ ЖЕ транзакции. Опубликуй раньше — и индексатор воркера
  соберёт корпус БЕЗ страниц документа, а настоящий не соберёт никогда, потому
  что второго события не будет. Молча;
* **пробуждение агента.** С этого плана каждый разобранный документ будит
  фонового агента: у него тот же фильтр. Названо здесь, а не обнаружено через
  две волны.

**Разбор подменён двойником, и подменён ЧЕСТНО.** Настоящий разбор живёт в
процессе воркера (``D-16``: два пакета не ставятся в одно окружение), и позвать
его отсюда нечем. Двойник отдаёт текст ИЗ РАЗМЕТКИ золотого набора — то есть
ровно то, что исправный разбор обязан отдать, и то, с чем сверяются метрики
``08-02``. Придуманные здесь страницы мерили бы составителя; настоящий разбор
проверяет ``worker/tests/test_parse_surface.py``.
"""

from __future__ import annotations

import json
import tomllib
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters import agent_consumer, doc_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.doc_consumer import DocOutcome, DocTrigger, ParseDeps
from corecrm.adapters.document_worker import (
    PARSE_TIMEOUT_SECONDS,
    DocumentParseFailed,
    ParsedDocument,
    ParsedPage,
    ParseReport,
)
from corecrm.app.commands.document_attach import AttachDocument
from corecrm.app.documents.intake import PAGE_SEPARATOR, document_id
from corecrm.app.documents.report import (
    PAGE_WITHOUT_TEXT_CHARS_MAX,
    PARSE_STATES,
    STATE_CLEAN,
    STATE_FAILED,
    STATE_PARTIAL,
    ParsedPageFacts,
    parse_report,
    parse_state_of,
)
from corecrm.app.mail.ingest import INTERACTION_CREATED
from tests.integration import test_agent_shadow, test_auth, test_bus, test_document_intake

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
store_root = test_document_intake.store_root
client = test_document_intake.client
stage = test_document_intake.stage
attach = test_document_intake.attach
rows_of = test_document_intake.rows_of

#: Золотой набор плана ``08-01``. Берётся многостраничный договор с текстовым
#: слоем: одностраничный не проверил бы ни смещений, ни согласия координат.
GOLDEN: Final[Path] = Path(__file__).resolve().parents[1] / "eval" / "golden_pages"
GOLDEN_PDF: Final[Path] = GOLDEN / "files" / "contract-nested-01.pdf"

#: Замер ``08-02`` — единственный дом порога страницы без текста.
MEASUREMENT: Final[Path] = Path(__file__).resolve().parents[1] / "eval" / "parse_measurement.toml"

#: Корень продукта: гейт единственного дома порога читает его целиком.
SOURCE_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"

PIPELINE: Final = "pdfplumber-0.2.0"

#: Хвост, делающий ВТОРОЙ документ вторым: тот же файл второй раз — это
#: `D-09`, то есть отказ 409, а не второй документ. Комментарий PDF законен
#: и опознание формата по сигнатуре не задевает.
SECOND_COPY_MARK: Final[bytes] = b"%% vtoraya kopiya nabora"


def golden_pages_of(pdf: Path) -> tuple[tuple[int, str], ...]:
    """Страницы файла набора — ИЗ ЕГО РАЗМЕТКИ, а не из выдумки узла.

    Разметка порождена тем же прогоном, что и сам PDF (``build_golden_pages.py``),
    и именно с ней сверяются четыре метрики разбора. То есть это ровно тот
    текст, который исправный разбор обязан вернуть.
    """
    manifest = tomllib.loads((GOLDEN / "manifest.toml").read_text("utf-8"))
    pages: list[tuple[int, str]] = []
    for entry in manifest["page"]:
        if Path(entry["file"]).name != pdf.name:
            continue
        markup = tomllib.loads((GOLDEN / entry["markup"]).read_text("utf-8"))
        pages.append((int(entry["page"]), str(markup["text"])))
    return tuple(sorted(pages))


class FakeParser:
    """Двойник канала разбора: отдаёт объявленные страницы либо объявленный отказ.

    Двойник, а не мок: узел объявляет ВХОД разбора, а не последовательность
    вызовов. Проверять «сколько раз позвали» здесь нечего — предмет полосы в
    том, что записано, а не в том, как звали.
    """

    def __init__(
        self,
        pages: Sequence[tuple[int, str]] = (),
        *,
        pages_total: int | None = None,
        refuse: str | None = None,
        approximate: bool = False,
    ) -> None:
        self.pages = tuple(pages)
        self.pages_total = len(self.pages) if pages_total is None else pages_total
        self.refuse = refuse
        self.approximate = approximate
        self.calls = 0

    async def parse(self, *, tenant_id: uuid.UUID, content_hash: str) -> ParsedDocument:
        self.calls += 1
        if self.refuse is not None:
            raise DocumentParseFailed(self.refuse, "двойник разбора объявил отказ")
        return ParsedDocument(
            pages=tuple(
                ParsedPage(page=page, text=text, approx=self.approximate)
                for page, text in self.pages
            ),
            report=ParseReport(
                pages_total=self.pages_total,
                pages_with_text=len(self.pages),
                pages_without_text=max(0, self.pages_total - len(self.pages)),
                tables_found=0,
                pipeline_version=PIPELINE,
                approximate_pages=self.approximate,
                pages_ocr=0,
            ),
        )


def deps_with(db: Database, parser: Any) -> ParseDeps:
    """Зависимости разбора с ТОЙ ЖЕ транзакцией, что открывает процесс.

    ``cli._ingest_uow``, а не своя сборка актора: видимость расширяется до
    тенанта ровно в одном месте бэкенда (``D-19``), и узел, открывший
    транзакцию по-своему, проверял бы не тот путь, которым ходит поставка.
    Именно эта разница и покраснела на первом прогоне полосы:
    ``new row violates row-level security policy "visibility" for table
    "content_span"`` — системный актор без строки ``app_user`` не проходит
    RESTRICTIVE-политику ревизии ``0008``.
    """

    def session(tenant_id: uuid.UUID) -> Any:
        return cli._ingest_uow(db, tenant_id)

    return ParseDeps(session=session, parser=parser)


async def attached(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    name: str,
    *,
    client_id: uuid.UUID | None = None,
    payload: bytes | None = None,
) -> tuple[DocTrigger, uuid.UUID, str]:
    """Загрузить документ ПРОДУКТОВОЙ цепочкой и собрать повод для разбора.

    Продуктовой, а не своими вставками (``D-03``): цепочка, повторённая руками,
    осталась бы зелёной и на сломанном приёме, а повод разбора собирается из
    ``action_id`` — то есть из того самого журнала, который эта цепочка пишет.

    ``client_id`` и ``payload`` — для узлов, которым нужен ВТОРОЙ документ в том
    же контуре. Оба обязательны именно парой: карточка одна (у ``seed_client``
    фиксированный ИНН, и второй вызов упёрся бы в ``client_tenant_inn_uq``), а
    байты обязаны отличаться — тот же файл второй раз это ``D-09``, то есть
    отказ 409, а не второй документ.
    """
    await login(http, contour_.admin)
    if client_id is None:
        client_id = seed_client(conn, contour_)
    staged = (await stage(http, name, payload or GOLDEN_PDF.read_bytes())).json()
    response = await attach(http, staged, client_id)
    assert response.status_code == 200, response.text
    action_id = int(response.json()["action_id"])
    trigger = DocTrigger(tenant_id=contour_.tenant_id, client_id=client_id, action_id=action_id)
    return trigger, client_id, staged["content_hash"]


# ---------------------------------------------------------------------------
# Порог и вывод состояния — без базы, в быстрой полосе
# ---------------------------------------------------------------------------


def test_the_page_threshold_is_the_measured_one_and_has_exactly_one_home() -> None:
    """Порог равен замеру и объявлен в продукте РОВНО один раз.

    Замер (``08-02``) — источник; продукт обязан повторить его значение, потому
    что читать файл эвала из поставки нельзя. Но повторить РОВНО ОДИН раз:
    второй литерал 122 в дереве означал бы вторую политику включения OCR, и
    разошлись бы они молча — обе остались бы синтаксически верны.
    """
    measured = tomllib.loads(MEASUREMENT.read_text("utf-8"))
    assert PAGE_WITHOUT_TEXT_CHARS_MAX == measured["page_without_text_chars_max"], (
        f"порог продукта {PAGE_WITHOUT_TEXT_CHARS_MAX} разошёлся с замером "
        f"{measured['page_without_text_chars_max']}: число, не сверенное с замером, — вкус"
    )

    needle = f"= {PAGE_WITHOUT_TEXT_CHARS_MAX}"
    homes = [
        path.relative_to(SOURCE_ROOT).as_posix()
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
        if needle in path.read_text(encoding="utf-8")
    ]
    assert homes == ["app/documents/report.py"], (
        f"порог страницы без текста объявлен не в одном месте: {homes}"
    )


@pytest.mark.parametrize(
    ("pages", "total", "expected"),
    [
        (((1, 900), (2, 900)), 2, STATE_CLEAN),
        (((1, 900),), 3, STATE_PARTIAL),
        (((1, 900), (2, 40)), 2, STATE_PARTIAL),
        ((), 8, STATE_FAILED),
        (((1, 40),), 1, STATE_FAILED),
    ],
)
def test_the_state_is_derived_from_the_report_by_the_single_threshold(
    pages: tuple[tuple[int, int], ...], total: int, expected: str
) -> None:
    """Состояние ВЫВОДИТСЯ, а не хранится вторым полем (``D-05``).

    Пятая пара — несущая: страница С текстовым слоем из сорока знаков
    (колонтитул плюс печать) до выдачи доезжает, и текстом не является. Считать
    её текстовой значило бы объявить документ разобранным чисто и оставить
    человека без половины договора.
    """
    report = parse_report(
        pages_total=total,
        pages=tuple(ParsedPageFacts(page=page, chars=chars) for page, chars in pages),
        tables_found=0,
        pipeline_version=PIPELINE,
        approximate_pages=False,
        pages_ocr=0,
    )
    assert parse_state_of(report) == expected, report
    assert expected in PARSE_STATES


def test_the_declared_states_agree_with_the_column_and_the_agreement_can_redden() -> None:
    """Сверка перечня с ``CHECK`` ревизии живая, а не декоративная.

    Канарейка на ПОДСАЖЕННОМ входе: правило сверки обязано находить и лишнее, и
    недостающее. Без неё сверка была бы зелена и на правиле, которое не
    сравнивает ничего.
    """
    from corecrm.app.documents.report import _agreed, _states_the_column_accepts

    column = _states_the_column_accepts()
    assert set(column) == set(PARSE_STATES), (column, PARSE_STATES)
    assert _agreed(PARSE_STATES, column) == PARSE_STATES

    with pytest.raises(RuntimeError, match="лишние"):
        _agreed((*PARSE_STATES, "recognised"), column)
    with pytest.raises(RuntimeError, match="недостающие"):
        _agreed(PARSE_STATES[:-1], column)


# ---------------------------------------------------------------------------
# Консюмер: фильтр, ack_wait и пробуждение агента — объявлениями
# ---------------------------------------------------------------------------


def test_the_consumer_filters_the_subject_the_bus_actually_publishes() -> None:
    """Фильтр выведен ИЗ ИМЕНИ КОМАНДЫ, а не повторён литералом.

    Строку ``app.outbox`` пишет шина, и subject'ом она ставит ``meta.name``.
    Литерал здесь совпадал бы с именем ровно до первого переименования команды,
    после чего очередь стала бы пустой — а пустая очередь неотличима от
    отсутствия документов.
    """
    assert doc_consumer.FILTER_SUBJECT == f"corecrm.*.events.{AttachDocument.Meta.name}"
    assert doc_consumer.DURABLE_NAME == "docparse"
    assert doc_consumer.DURABLE_NAME != agent_consumer.DURABLE_NAME, (
        "два консюмера с одним durable-именем делят ОДНУ позицию чтения: "
        "половина событий досталась бы одному, половина другому"
    )
    assert doc_consumer.FETCH_BATCH == 1


def test_the_ack_wait_covers_the_whole_parse_and_says_so_by_arithmetic() -> None:
    """``ack_wait`` больше таймаута клиента — узел импортирует ОБЕ величины.

    Переотправка, пришедшая посреди живого разбора, упёрлась бы в заявку
    ``parse_state`` и подтвердила бы сообщение за оригинал; краш оригинала
    после этого потерял бы документ в состоянии ``parsing`` навсегда.
    """
    assert doc_consumer.ACK_WAIT_SECONDS > PARSE_TIMEOUT_SECONDS, (
        f"ack_wait {doc_consumer.ACK_WAIT_SECONDS} с при таймауте клиента "
        f"{PARSE_TIMEOUT_SECONDS} с: сервер перевыдаст событие раньше, чем "
        f"клиент перестанет ждать"
    )


def test_a_parsed_document_publishes_the_subject_the_agent_listens_to() -> None:
    """**Названо здесь, а не обнаружено через две волны.**

    Консюмер агента фильтрует ``corecrm.*.events.interaction.created``, и разбор
    публикует ровно его. Значит с волны 4 каждый разобранный документ будит
    агента, у которого извлечения полей из документа ещё нет (план ``08-10``).
    Утверждение стоит узлом, потому что оно — СЛЕДСТВИЕ двух независимых
    объявлений, и ни одно из них про другое не знает.
    """
    assert agent_consumer.FILTER_SUBJECT == f"corecrm.*.events.{INTERACTION_CREATED}"
    source = (
        Path(__file__).resolve().parents[2] / "src" / "corecrm" / "adapters" / "doc_consumer.py"
    ).read_text("utf-8")
    assert "subject=INTERACTION_CREATED" in source, (
        "разбор перестал публиковать interaction.created — значит индекс "
        "документа не собирается вовсе"
    )
    assert "БУДИТ" in source, (
        "из докстроки консюмера исчезло объявление о том, что разбор будит "
        "агента: следствие, не названное вслух, находят через две волны"
    )


# ---------------------------------------------------------------------------
# Порядок внутри одной транзакции — записанными вызовами
# ---------------------------------------------------------------------------


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


class RecordingUoW:
    """Транзакция, записывающая ПОРЯДОК своих операторов.

    Порядок внутри одной транзакции в базе не наблюдаем: обе строки
    зафиксированы одним коммитом, и отличить «спан раньше события» от
    обратного нечем. Наблюдаем он только здесь — и поэтому предмет узла
    вынесен сюда, а не в запрос к базе.
    """

    def __init__(self, claimed: tuple[Any, ...]) -> None:
        self.calls: list[str] = []
        self.__claimed = claimed

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append(flat)
        if flat.startswith("update app.document"):
            return _Cursor(self.__claimed)
        if flat.startswith("select coalesce(max(ord)"):
            return _Cursor((0,))
        return _Cursor(None)

    def first(self, needle: str) -> int:
        for index, call in enumerate(self.calls):
            if needle in call:
                return index
        raise AssertionError(f"оператор {needle!r} не звался вовсе: {self.calls}")


async def test_the_event_reaches_the_outbox_only_after_the_spans() -> None:
    """Порядок в ОДНОЙ транзакции: заявка → страницы → фрагменты → событие.

    Опубликуй событие раньше фрагментов — и индексатор воркера соберёт корпус
    БЕЗ страниц документа, а настоящий не соберёт никогда: второго события не
    будет. Отказ тихий — индекс есть, документа в нём нет.
    """
    tenant_id, client_id = uuid.uuid4(), uuid.uuid4()
    interaction_id = uuid.uuid4()
    uow = RecordingUoW((str(client_id), str(interaction_id), "договор.pdf"))

    @asynccontextmanager
    async def session(_tenant: uuid.UUID) -> AsyncIterator[Any]:
        yield uow

    parser = FakeParser(golden_pages_of(GOLDEN_PDF))
    trigger = DocTrigger(tenant_id=tenant_id, client_id=client_id, action_id=1)

    # Параметры действия читаются ПЕРВОЙ транзакцией; здесь её подменяем той же
    # записывающей, поэтому `content_hash` отдаём готовым.
    async def content_hash_of(_uow: Any, _trigger: DocTrigger) -> str:
        return "0" * 64

    original = doc_consumer._content_hash_of
    doc_consumer._content_hash_of = content_hash_of  # type: ignore[assignment]
    try:
        outcome = await doc_consumer.parse_one(trigger, ParseDeps(session=session, parser=parser))
    finally:
        doc_consumer._content_hash_of = original  # type: ignore[assignment]

    assert outcome is DocOutcome.RECORDED, uow.calls
    spans_at = uow.first("insert into public.content_span")
    pages_at = uow.first("insert into app.document_page")
    outbox_at = uow.first("insert into app.outbox")
    claim_at = uow.first("update app.document")

    assert claim_at < pages_at < spans_at < outbox_at, {
        "заявка": claim_at,
        "страницы": pages_at,
        "фрагменты": spans_at,
        "событие": outbox_at,
        "операторы": uow.calls,
    }


# ---------------------------------------------------------------------------
# Живой контур
# ---------------------------------------------------------------------------

_DB = [pytest.mark.slow, pytest.mark.db]


@pytest.mark.slow
@pytest.mark.db
async def test_a_parsed_document_lands_as_pages_and_spans_that_carry_their_page(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Критерий 2 половиной: фрагменты документа лежат в индексе СО страницей.

    И второе утверждение того же узла — СОГЛАСИЕ координат: для каждого
    фрагмента существует ровно одна страница, чей диапазон содержит его
    ``char_from``, и её номер равен ``span.page``. Это и есть то, чем Экран 29
    найдёт место цитаты координатой, а не поиском по тексту.
    """
    trigger, _client_id, content_hash = await attached(client, owner, domain, "Договор №14.pdf")
    pages = golden_pages_of(GOLDEN_PDF)
    parser = FakeParser(pages)

    outcome = await doc_consumer.parse_one(trigger, deps_with(database, parser))
    assert outcome is DocOutcome.RECORDED

    target = document_id(domain.tenant_id, content_hash)
    stored_pages = rows_of(
        owner,
        "select page, char_from, length(text) from app.document_page"
        " where document_id = %s order by page",
        target,
    )
    assert [row[0] for row in stored_pages] == [page for page, _ in pages]
    assert stored_pages[0][1] == 0, "первая страница начинается в нуле склеенного тела"
    for index in range(1, len(stored_pages)):
        expected = stored_pages[index - 1][1] + stored_pages[index - 1][2] + len(PAGE_SEPARATOR)
        assert stored_pages[index][1] == expected, (
            f"смещение страницы {stored_pages[index][0]} съехало: "
            f"{stored_pages[index][1]} против {expected}"
        )

    spans = rows_of(
        owner,
        "select id, source_kind, record_class, page, char_from, ord from public.content_span"
        " where tenant_id = %s and source_kind = 'document' order by ord",
        domain.tenant_id,
    )
    assert spans, "фрагментов документа нет вовсе — индекс соберётся пустым"
    assert {row[1] for row in spans} == {"document"}
    assert {row[2] for row in spans} == {"observed"}
    assert all(row[3] is not None for row in spans), "фрагмент документа без страницы"
    assert len({row[0] for row in spans}) == len(spans), "ключи фрагментов повторились"
    assert [row[5] for row in spans] == list(range(len(spans))), "нумерация ord с дырами"

    # Согласие координат — ЗАПРОСОМ, а не глазами.
    mismatched = rows_of(
        owner,
        "select s.id, s.page, s.char_from from public.content_span s"
        " where s.tenant_id = %s and s.source_kind = 'document'"
        "   and not exists ("
        "     select 1 from app.document_page p"
        "      where p.document_id = %s and p.page = s.page"
        "        and s.char_from >= p.char_from"
        "        and s.char_from < p.char_from + length(p.text))",
        domain.tenant_id,
        target,
    )
    assert mismatched == [], (
        f"фрагменты, чья координата не попала в объявленную ими страницу: {mismatched}"
    )

    document = rows_of(
        owner,
        "select parse_state, pipeline_version, parse_report from app.document where id = %s",
        target,
    )
    assert document[0][0] == STATE_CLEAN, document
    assert document[0][1] == PIPELINE
    report = document[0][2]
    assert isinstance(report, dict) and report["pages_total"] == len(pages)


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_delivery_changes_neither_the_pages_nor_the_spans(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Повторная доставка — норма JetStream, а не отказ: ключ держит предикат.

    Считаются ОБА множества, а не одно: страницы конфликтуют по первичному
    ключу и упали бы громко, а фрагменты получили бы новые ``ord`` от хвоста и
    удвоились бы ТИХО.
    """
    trigger, _client_id, content_hash = await attached(client, owner, domain, "Договор №15.pdf")
    parser = FakeParser(golden_pages_of(GOLDEN_PDF))
    target = document_id(domain.tenant_id, content_hash)

    assert await doc_consumer.parse_one(trigger, deps_with(database, parser)) is DocOutcome.RECORDED

    def counts() -> tuple[int, int, int]:
        pages = rows_of(
            owner, "select count(*) from app.document_page where document_id = %s", target
        )
        spans = rows_of(
            owner,
            "select count(*) from public.content_span where tenant_id = %s"
            " and source_kind = 'document'",
            domain.tenant_id,
        )
        events = rows_of(
            owner,
            "select count(*) from app.outbox where tenant_id = %s and subject = %s",
            domain.tenant_id,
            INTERACTION_CREATED,
        )
        return int(pages[0][0]), int(spans[0][0]), int(events[0][0])

    before = counts()
    assert before[0] > 0 and before[1] > 0 and before[2] == 1

    second = await doc_consumer.parse_one(trigger, deps_with(database, parser))

    assert second is DocOutcome.ALREADY_PARSED
    assert counts() == before, f"повторная доставка изменила счёт: было {before}, стало {counts()}"


@pytest.mark.slow
@pytest.mark.db
async def test_a_document_whose_pages_lack_text_is_partial_and_says_it_in_numbers(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Деградация разбора — ЗАПИСАННЫЙ факт с числами, а не догадка (``D-05``).

    Скан без текстового слоя отказом НЕ является: он приходит сюда состоянием
    ``failed`` с числами потерь, и это результат разбора, а не его ошибка.
    """
    trigger, _client_id, content_hash = await attached(client, owner, domain, "Скан №1.pdf")
    pages = golden_pages_of(GOLDEN_PDF)
    # Половина страниц файла до выдачи не доехала — ровно Ловушка 1.
    parser = FakeParser(pages[: len(pages) // 2], pages_total=len(pages))

    assert await doc_consumer.parse_one(trigger, deps_with(database, parser)) is DocOutcome.RECORDED

    target = document_id(domain.tenant_id, content_hash)
    state, report = rows_of(
        owner, "select parse_state, parse_report from app.document where id = %s", target
    )[0]
    assert state == STATE_PARTIAL, state
    assert report["pages_total"] == len(pages)
    assert report["pages_with_text"] == len(pages) // 2
    assert report["pages_without_text"] == len(pages) - len(pages) // 2


@pytest.mark.slow
@pytest.mark.db
async def test_a_document_with_no_text_at_all_is_failed_and_not_an_error(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    trigger, _client_id, content_hash = await attached(client, owner, domain, "Скан №2.pdf")
    parser = FakeParser((), pages_total=8)

    assert await doc_consumer.parse_one(trigger, deps_with(database, parser)) is DocOutcome.RECORDED

    target = document_id(domain.tenant_id, content_hash)
    state, report = rows_of(
        owner, "select parse_state, parse_report from app.document where id = %s", target
    )[0]
    assert state == STATE_FAILED
    assert report["pages_without_text"] == 8


@pytest.mark.slow
@pytest.mark.db
async def test_a_terminal_refusal_marks_the_document_and_a_retryable_one_does_not(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Два класса отказа, и разделены они по цене ошибки.

    ``format-unsupported`` — файл не изменится, повторять нечего: документ
    получает ``failed``. ``document-not-stored`` — так выглядит том хранилища,
    смонтированный НЕ обоим процессам: пометь его ``failed``, и на неправильно
    собранном контуре каждый документ навсегда стал бы битым. Второй остаётся
    ``parsing`` и возвращается перевыдачей.
    """
    trigger, _client_id, content_hash = await attached(client, owner, domain, "Архив.pdf")
    target = document_id(domain.tenant_id, content_hash)

    outcome = await doc_consumer.parse_one(
        trigger, deps_with(database, FakeParser(refuse="format-unsupported"))
    )
    assert outcome is DocOutcome.FAILED
    state, report = rows_of(
        owner, "select parse_state, parse_report from app.document where id = %s", target
    )[0]
    assert state == STATE_FAILED
    assert report["refusal"] == "format-unsupported"
    assert report["pipeline_version"] is None, "конвейер не отработал — версии быть не может"

    # Второй документ ТОЙ ЖЕ карточки и с ДРУГИМИ байтами: карточка одна (ИНН
    # у seed_client фиксирован), а тот же файл второй раз — это D-09, не разбор.
    other, _client, other_hash = await attached(
        client,
        owner,
        domain,
        "Другой.pdf",
        client_id=trigger.client_id,
        payload=GOLDEN_PDF.read_bytes() + SECOND_COPY_MARK,
    )
    with pytest.raises(DocumentParseFailed):
        await doc_consumer.parse_one(
            other, deps_with(database, FakeParser(refuse="document-not-stored"))
        )
    stayed = rows_of(
        owner,
        "select parse_state from app.document where id = %s",
        document_id(domain.tenant_id, other_hash),
    )
    assert stayed[0][0] == "parsing", (
        "повторяемый отказ пометил документ битым: на контуре с неправильно "
        "смонтированным томом это сделало бы битыми ВСЕ документы"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_operations_log_carries_the_five_numbers_on_every_parse(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    capture_logs: list[dict[str, Any]],
) -> None:
    """Третий дом отчёта — ПУТЬ, и он не молчит на исправном документе.

    Лог, пишущий только про поломки, не даёт базы для сравнения в тот день,
    когда документ вдруг перестал разбираться: «раньше было так же» проверить
    нечем. Поэтому строка одна и та же по составу, меняются только числа.
    """
    trigger, _client_id, _hash = await attached(client, owner, domain, "Договор №16.pdf")
    parser = FakeParser(golden_pages_of(GOLDEN_PDF))

    assert await doc_consumer.parse_one(trigger, deps_with(database, parser)) is DocOutcome.RECORDED

    lines = [line for line in capture_logs if line.get("event") == "documents.parse.done"]
    assert len(lines) == 1, capture_logs
    line = lines[0]
    for name in (
        "pages_total",
        "pages_without_text",
        "pages_with_text",
        "pipeline_version",
        "parse_state",
    ):
        assert name in line, f"строка лога эксплуатации потеряла величину {name}: {line}"
    assert line["parse_state"] == STATE_CLEAN
    assert line["pipeline_version"] == PIPELINE


@pytest.fixture
def capture_logs(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    """Перехватить структурные строки консюмера.

    Подменяется ЛОГГЕР МОДУЛЯ, а не глобальная конфигурация ``structlog``:
    второе задело бы соседние узлы, идущие в том же процессе.
    """
    captured: list[dict[str, Any]] = []

    class Spy:
        def info(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

        def warning(self, event: str, **fields: Any) -> None:
            captured.append({"event": event, **fields})

    monkeypatch.setattr(doc_consumer, "log", Spy())
    yield captured


@pytest.mark.slow
@pytest.mark.db
async def test_the_document_event_carries_what_both_consumers_read(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Payload события читают ДВОЕ, и оба ключа проверяются содержимым.

    Индексатор воркера берёт ``client_id``; консюмер агента — происхождение и
    глубину. Ключ, потерянный при рефакторинге публикации, обязан красить узел,
    а не «остаться в коде».
    """
    trigger, client_id, _hash = await attached(client, owner, domain, "Договор №17.pdf")
    parser = FakeParser(golden_pages_of(GOLDEN_PDF))
    await doc_consumer.parse_one(trigger, deps_with(database, parser))

    events = rows_of(
        owner,
        "select payload from app.outbox where tenant_id = %s and subject = %s",
        domain.tenant_id,
        INTERACTION_CREATED,
    )
    assert len(events) == 1, events
    payload = events[0][0]
    if isinstance(payload, str):
        payload = json.loads(payload)
    assert payload["client_id"] == str(client_id)
    assert payload["actor_kind"] == "system"
    assert payload["depth"] == 0
    assert uuid.UUID(payload["interaction_id"])


# ---------------------------------------------------------------------------
# Пробуждение агента: НАЗВАНО, а не найдено через две волны
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_parsed_document_wakes_a_turn_that_ends_on_a_declared_outcome(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Ход на ДОКУМЕНТЕ завершается штатно и не оставляет незакрытой строки.

    **Почему узел стоит здесь, а не в фазе 6.** До этого плана поводом хода было
    только письмо либо реплика канала: у обоих непустое ``body``. У документа
    ``body`` ПУСТО — его строка взаимодействия несёт имя файла в ``subject``, —
    и ``_gather`` отказывает ходу ровно на пустом тексте
    (``«текст триггерного взаимодействия пуст»``). Ход, падающий с ошибкой на
    документе, был бы регрессом фазы 6, найденным через две волны.

    Утверждается СВОЙСТВО, а не конкретный исход: ход закрыт одним из
    объявленных исходов, строка ``app.agent_run`` ровно одна и у неё есть
    ``outcome``, а домен ход не сдвинул. Требовать именно ``nothing_to_do``
    значило бы требовать от модели определённого ответа — двойник его и дал бы,
    и узел мерил бы двойника.
    """
    from corecrm.app.agent.loop import NO_ACTION, Outcome, Trigger, run_agent_turn
    from corecrm.app.bus import CommandBus
    from tests.integration import test_agent_run

    trigger, _client_id, content_hash = await attached(client, owner, domain, "Договор №18.pdf")
    parser = FakeParser(golden_pages_of(GOLDEN_PDF))
    assert await doc_consumer.parse_one(trigger, deps_with(database, parser)) is DocOutcome.RECORDED

    target = document_id(domain.tenant_id, content_hash)
    interaction_id = uuid.UUID(
        str(rows_of(owner, "select interaction_id from app.document where id = %s", target)[0][0])
    )
    refs = [
        uuid.UUID(str(row[0]))
        for row in rows_of(
            owner,
            "select id from public.content_span where tenant_id = %s"
            " and source_kind = 'document' order by ord limit 3",
            domain.tenant_id,
        )
    ]
    assert refs, "разбор не дал ни одного фрагмента — будить агента нечем"

    # Окно фактов — НАСТОЯЩИЕ фрагменты разобранного документа: двойник отдаёт
    # их адреса, цитаты петля резолвит своей транзакцией, как в бою.
    deps, _port = test_agent_run.deps_for(
        CommandBus(database),
        agent_user,
        refs,
        decision=test_agent_run.StubDecision(name=NO_ACTION, arguments={}),
    )
    before = rows_of(
        owner,
        "select count(*) from public.interaction where tenant_id = %s",
        domain.tenant_id,
    )[0][0]

    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=trigger.client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        deps,
    )

    assert outcome in (Outcome.PROPOSED, Outcome.ESCALATED, Outcome.NOTHING_TO_DO), outcome
    runs = rows_of(
        owner,
        "select outcome, blocker from app.agent_run where tenant_id = %s",
        domain.tenant_id,
    )
    assert len(runs) == 1, f"ход на документе оставил {len(runs)} строк вместо одной: {runs}"
    assert runs[0][0] is not None, (
        f"строка хода осталась НЕЗАКРЫТОЙ (blocker={runs[0][1]!r}): такой ход подберёт "
        f"watchdog через пять минут и закроет эскалацией — то есть регресс фазы 6 "
        f"выглядел бы деградацией качества, а не поломкой"
    )
    after = rows_of(
        owner,
        "select count(*) from public.interaction where tenant_id = %s",
        domain.tenant_id,
    )[0][0]
    assert after == before, "ход на документе сдвинул домен"
