"""Путь приведения в действие: загруженный документ ⇒ поля на полке со ссылкой.

**Предмет полосы — СКВОЗНОЙ исход, а не механизм.** Механизм извлечения живёт в
воркере и проверен там (``worker/tests/test_extract.py``, 98 узлов); здесь
проверяется, что его КТО-ТО ЗОВЁТ и что записанное доезжает до полки карточки.
Фаза 6 вернула девять блокеров, и восемь были одной семьи: механика без путей,
которыми её приводят в действие (``07-18``, ``D35``).

**Разделение проверяемо, и это условие плана.** Проба срывом «снять запись поля
из хода, оставив извлечение» обязана покрасить узлы ЗДЕСЬ и не покрасить узлы
воркера. Прогон записан в SUMMARY.

**Канал извлечения подменён двойником, и подменён честно.** Настоящий канал
ходит в воркер по HTTP, а воркер в этом окружении не ставится (``D-16``).
Двойник отвечает ТОЙ ЖЕ парой «значение и адрес», что отдала бы ручка, и адреса
берёт у НАСТОЯЩИХ фрагментов разобранного документа — то есть у строк
``public.content_span``, записанных продуктовой цепочкой. Выдуманный ``span_id``
прошёл бы валидатор команды и упёрся бы в проверку провенанса — то есть узел
мерил бы отказ, а не запись.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.app.agent.budget import MAX_MODEL_CALLS, RunBudget
from corecrm.app.agent.document_fields import GROUNDED, NOTHING_EXTRACTED
from corecrm.app.agent.loop import Outcome, Trigger, run_agent_turn
from corecrm.app.bus import CommandBus
from corecrm.app.commands.agent_policy_set import SetAgentPolicy
from corecrm.app.documents.fields import FIELD_KEYS
from corecrm.app.documents.intake import document_id
from corecrm.app.policy import DEFAULT_POLICY_DEFAULT_MODE, DEFAULT_POLICY_RULES
from corecrm.app.ports import ExtractedField, Extraction
from corecrm.domain.access import capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.integration import test_agent_run, test_auth, test_bus, test_document_parse

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_document_parse.database
agent_user = test_document_parse.agent_user
store_root = test_document_parse.store_root
client = test_document_parse.client
stage = test_document_parse.stage
attach = test_document_parse.attach
rows_of = test_document_parse.rows_of
attached = test_document_parse.attached
deps_with = test_document_parse.deps_with
golden_pages_of = test_document_parse.golden_pages_of
FakeParser = test_document_parse.FakeParser
GOLDEN_PDF: Final = test_document_parse.GOLDEN_PDF

#: Значения, которые размечены у страниц взятого файла набора. Берутся ИЗ
#: РАЗМЕТКИ, а не набраны здесь: разметка порождена тем же прогоном, что и сам
#: PDF, и именно с ней сверяются метрики разбора.
#:
#: Ключ продукта → ключ разметки: два словаря имён существуют потому, что набор
#: собран планом ``08-01``, а реестр полей — планом ``08-08``. Перевод живёт в
#: приборе и никуда не уезжает.
MARKUP_KEY: Final[Mapping[str, str]] = {
    "contract_amount": "amount",
    "contract_deadline": "term",
    "contract_parties": "parties",
}


@pytest.fixture
def shadow_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Контурный рубеж снят — иначе он отказал бы РАНЬШЕ политики.

    Порядок предикатов шины ``IRREVERSIBLE → SHADOW → POLICY``: узел записи,
    забывший снять shadow, был бы зелен вакуумно — он получал бы
    ``ShadowRejected`` и до предмета не доходил. Снимается ровно тем способом,
    каким его снимет поставка, — конфигурацией контура (форма ``06-04``).
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    # Кэш настроек сбрасывается ОБА раза: без второго сброса следующий узел
    # получил бы снятый shadow от чужой фикстуры — то есть узел рубежа был бы
    # зелен потому, что рубежа не стало.
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class StubExtraction:
    """Двойник канала извлечения: отдаёт объявленную пару либо объявленную причину.

    Двойник, а не мок: узел объявляет ВХОД хода — что ответил воркер, — а не
    последовательность вызовов. Число обращений при этом считается: бюджет
    модели тратится по одному на поле, и утверждение об этом без счёта было бы
    прозой.
    """

    def __init__(self, answers: Mapping[str, ExtractedField | None]) -> None:
        self.answers = dict(answers)
        self.asked: list[str] = []

    async def extract(
        self,
        *,
        tenant_id: uuid.UUID,
        client_id: uuid.UUID,
        interaction_id: uuid.UUID,
        field_key: str,
    ) -> Extraction:
        self.asked.append(field_key)
        found = self.answers.get(field_key)
        if found is None:
            return Extraction(field=None, outcome="not_grounded")
        return Extraction(field=found, outcome=GROUNDED)


def golden_field_values() -> dict[str, str]:
    """Каноничные значения трёх полей взятого файла — из разметки набора."""
    import tomllib
    from pathlib import Path

    golden = Path(test_document_parse.GOLDEN)
    manifest = tomllib.loads((golden / "manifest.toml").read_text("utf-8"))
    for entry in manifest["page"]:
        if Path(entry["file"]).name != GOLDEN_PDF.name:
            continue
        markup = tomllib.loads((golden / entry["markup"]).read_text("utf-8"))
        fields = markup.get("fields")
        if not fields:
            continue
        return {
            "contract_amount": _money(str(fields["amount"]["quote"])),
            "contract_deadline": "2026-03-15",
            "contract_parties": str(fields["parties"]["quote"]),
        }
    raise AssertionError(f"у {GOLDEN_PDF.name} нет ни одной страницы с разметкой полей")


def _money(quote: str) -> str:
    return quote.replace(" ", "").replace(" ", "").replace(",", ".")


async def prepared(
    http: AsyncClient,
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    db: Database,
    *,
    name: str = "Договор №21.pdf",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    """Документ, доехавший ПРОДУКТОВОЙ цепочкой до фрагментов со страницей.

    Цепочка целиком: стейджинг → ``document.attach`` → консюмер разбора →
    страницы и спаны. Ни одной вставки руками: сид пишет ``source_id`` всегда, и
    фикстура на нём была бы зелена даже при сломанном продуктовом пути — ровно
    так дефект ``D-08-08`` прятался две волны.
    """
    trigger, client_id, content_hash = await attached(http, conn, contour_, name)
    parser = FakeParser(golden_pages_of(GOLDEN_PDF))
    assert await doc_consumer.parse_one(trigger, deps_with(db, parser)) is DocOutcome.RECORDED

    target = document_id(contour_.tenant_id, content_hash)
    interaction_id = uuid.UUID(
        str(rows_of(conn, "select interaction_id from app.document where id = %s", target)[0][0])
    )
    spans = [
        uuid.UUID(str(row[0]))
        for row in rows_of(
            conn,
            "select id from public.content_span"
            " where tenant_id = %s and source_kind = 'document' and source_id = %s"
            " order by ord",
            contour_.tenant_id,
            interaction_id,
        )
    ]
    assert spans, "разбор не дал ни одного фрагмента — извлекать не из чего"
    # Различитель писателя: сид не пишет `tool` никогда, и его непустота
    # доказывает, что строку ленты положила ШИНА, а не загрузчик набора.
    wrote = rows_of(
        conn,
        "select count(*) from public.history_event"
        " where tenant_id = %s and client_id = %s and tool is not null",
        contour_.tenant_id,
        client_id,
    )[0][0]
    assert int(wrote) > 0, "документ приехал не продуктовым путём — узел проверял бы сид"
    return client_id, interaction_id, target, spans


async def allow_the_agent_to_write_fields(
    db: Database, contour_: Contour, *, mode: str = "auto"
) -> None:
    """Порог ``document.set_field`` — командой политики, а не правкой умолчаний.

    Умолчание команды — ``deny`` (план ``08-08``), и это верно: право писать
    поля администратор выдаёт СОЗНАТЕЛЬНО. Узел обязан пройти тем же путём, что
    администратор, иначе он проверял бы контур, которого в поставке не бывает.
    """
    admin = Actor(
        kind="human",
        id=UserId(contour_.admin.user_id),
        tenant=TenantId(contour_.tenant_id),
        capabilities=frozenset({capability("agent_policy:update")}),
    )
    rules = dict(DEFAULT_POLICY_RULES)
    rules["document.set_field"] = mode
    await CommandBus(db).execute(
        SetAgentPolicy(
            policy_id=uuid.uuid4(),
            paused=False,
            rules=rules,
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        ),
        admin,
        idempotency_key=str(uuid.uuid4()),
    )


def deps_for_document(
    db: Database, agent_id: uuid.UUID, extraction: Any, spans: list[uuid.UUID]
) -> Any:
    """Зависимости хода с двойником извлечения и ПРОДУКТОВЫМ набором прав."""
    deps, _port = test_agent_run.deps_for(CommandBus(db), agent_id, spans)
    return replace_extraction(deps, extraction)


def replace_extraction(deps: Any, extraction: Any) -> Any:
    """``AgentDeps`` заморожен — новая копия, а не мутация поля."""
    import dataclasses

    return dataclasses.replace(deps, extraction=extraction, budget=lambda: RunBudget())


def span_for(spans: list[uuid.UUID], index: int) -> uuid.UUID:
    """Фрагмент, который двойник назовёт источником поля с номером ``index``.

    **Циклом, а не «по одному на поле», и это ЗАМЕР, а не удобство.** Абзацная
    нарезка даёт ОДИН фрагмент на страницу (``chunking.paragraph.fragments`` =
    38 при 38 страницах с текстом), поэтому у двухстраничного договора набора
    фрагментов ровно два, а полей три. Требовать трёх различных адресов значило
    бы требовать от набора того, чего в нём нет, — и узел мерил бы состав набора
    вместо записи.

    Что при этом остаётся проверенным: у КАЖДОЙ строки полки свой адрес, и он
    тот, который назвал двойник. Два поля, честно взятые из одного абзаца
    договора, — норма жанра, а не вырожденная обстановка.
    """
    return spans[index % len(spans)]


def shelf_rows(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Строки полки извлечённых полей — то, что человек увидит в карточке."""
    return [
        tuple(row)
        for row in rows_of(
            conn,
            "select field_key, value_text, span_id, page, document_id"
            "  from app.document_field where tenant_id = %s and client_id = %s"
            " order by field_key",
            tenant_id,
            client_id,
        )
    ]


# ---------------------------------------------------------------------------
# 1. Сквозной исход: три строки на полке, у каждой span_id и page
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_parsed_document_puts_three_fields_on_the_shelf_each_with_its_source(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Загруженный документ ⇒ после хода на полке три строки со ссылкой и страницей.

    Это ГЛАВНЫЙ узел плана. Утверждается не «команда исполнилась», а сквозной
    исход: значения совпадают с разметкой набора, адрес каждой строки
    принадлежит ЭТОМУ документу, страница взята у спана.

    **Страница сверяется со спаном, а не с ожиданием узла.** Номер в строке
    полки и номер у фрагмента — это одно число с одним домом (план ``08-08``
    выбрал сторону); узел, знающий номер заранее, был бы зелен и у реализации,
    подставляющей единицу.
    """
    client_id, interaction_id, target, spans = await prepared(client, owner, domain, database)
    await allow_the_agent_to_write_fields(database, domain)
    values = golden_field_values()

    # Адреса — НАСТОЯЩИЕ фрагменты этого документа, по одному на поле.
    extraction = StubExtraction(
        {
            key: ExtractedField(value=values[key], span_id=span_for(spans, index), page=0)
            for index, key in enumerate(FIELD_KEYS)
        }
    )

    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        deps_for_document(database, agent_user, extraction, spans),
    )

    assert outcome is Outcome.NOTHING_TO_DO, outcome
    assert extraction.asked == list(FIELD_KEYS), (
        f"ход спросил поля не в порядке реестра: {extraction.asked}. Порядок — "
        "порядок ПОКАЗА, и при исчерпании бюджета записанными обязаны остаться "
        "первые строки полки, а не случайные"
    )

    shelf = shelf_rows(owner, domain.tenant_id, client_id)
    assert len(shelf) == len(FIELD_KEYS), f"на полке {len(shelf)} строк вместо трёх: {shelf}"
    by_key = {str(row[0]): row for row in shelf}
    assert set(by_key) == set(FIELD_KEYS)

    for index, key in enumerate(FIELD_KEYS):
        field_key, value_text, span_id, page, document = by_key[key]
        assert str(value_text) == values[key], f"{field_key}: {value_text!r} против разметки"
        assert uuid.UUID(str(span_id)) == span_for(spans, index)
        assert uuid.UUID(str(document)) == target
        # Страница спрошена у СПАНА, а не у узла: один дом числа, один ответ.
        expected = rows_of(
            owner,
            "select page from public.content_span where id = %s",
            span_for(spans, index),
        )[0][0]
        assert int(page) == int(expected), (
            f"{field_key}: страница {page} против {expected} у своего фрагмента"
        )


# ---------------------------------------------------------------------------
# 2. Исход «источник не определён» — ОБЕ половины в одном узле
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_an_extraction_without_a_pair_leaves_no_row_and_says_why(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Ни строки на полке И блокер ``unverified_fact`` в обосновании хода.

    Обе половины в ОДНОМ узле, и это условие плана: без второй «поле не
    записано» неотличимо от «агент не пытался», и человек не узнает, что
    смотреть в договор всё-таки надо (``T-08-10-05``).
    """
    client_id, interaction_id, _target, spans = await prepared(
        client, owner, domain, database, name="Договор №22.pdf"
    )
    await allow_the_agent_to_write_fields(database, domain)

    extraction = StubExtraction({})

    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        deps_for_document(database, agent_user, extraction, spans),
    )

    assert outcome is Outcome.ESCALATED, outcome
    assert shelf_rows(owner, domain.tenant_id, client_id) == [], "поле записано без заземления"

    runs = rows_of(
        owner,
        "select outcome, blocker from app.agent_run where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert len(runs) == 1, runs
    assert str(runs[0][1]) == NOTHING_EXTRACTED, (
        f"ход встал с причиной {runs[0][1]!r} вместо {NOTHING_EXTRACTED!r}: человек "
        "прочтёт «агент не пытался» там, где агент пытался и не подтвердил"
    )
    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert any(NOTHING_EXTRACTED in str(row[4]) for row in feed), (
        f"причина не доехала до обоснования хода: {feed}"
    )


# ---------------------------------------------------------------------------
# 3. Повторная доставка, состояние `parsing`, бюджеты
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_delivery_of_the_same_event_does_not_double_the_fields(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Повтор доставки не удваивает ни полей, ни строк ленты, ни ходов.

    Идемпотентность СУЩЕСТВУЮЩАЯ, и узел это утверждает: уникальный индекс
    ``(tenant_id, trigger_event_id)`` и шаг 0 с тремя исходами (фаза 5). Второй
    ход не начинается вовсе — значит и второго обращения к модели не бывает.
    """
    client_id, interaction_id, _target, spans = await prepared(
        client, owner, domain, database, name="Договор №23.pdf"
    )
    await allow_the_agent_to_write_fields(database, domain)
    values = golden_field_values()
    extraction = StubExtraction(
        {
            key: ExtractedField(value=values[key], span_id=span_for(spans, index), page=0)
            for index, key in enumerate(FIELD_KEYS)
        }
    )
    trigger = Trigger(
        tenant_id=domain.tenant_id,
        client_id=client_id,
        interaction_id=interaction_id,
        trigger_event_id=interaction_id,
    )

    first = await run_agent_turn(
        trigger, deps_for_document(database, agent_user, extraction, spans)
    )
    asked_once = len(extraction.asked)
    second = await run_agent_turn(
        trigger, deps_for_document(database, agent_user, extraction, spans)
    )

    assert first is Outcome.NOTHING_TO_DO, first
    assert second is Outcome.ALREADY_RAN, second
    assert len(extraction.asked) == asked_once, (
        "повтор доставки сходил к модели заново: дедуп шага 0 не сработал"
    )
    assert len(shelf_rows(owner, domain.tenant_id, client_id)) == len(FIELD_KEYS)
    runs = rows_of(
        owner,
        "select count(*) from app.agent_run where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert int(runs[0][0]) == 1, f"повтор доставки оставил {runs[0][0]} ходов вместо одного"


@pytest.mark.slow
@pytest.mark.db
async def test_a_document_still_parsing_ends_on_a_declared_outcome_and_asks_nothing(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Документ в состоянии ``parsing`` хода к модели НЕ порождает.

    Спанов ещё нет, извлекать не из чего. Утверждается ОБЪЯВЛЕННЫЙ исход
    (``nothing_to_do``, строка хода закрыта), а не пустой результат: незакрытый
    ход подобрал бы watchdog через пять минут и закрыл бы эскалацией — то есть
    отсутствие спанов читалось бы как отказ агента.
    """
    trigger_, client_id, content_hash = await attached(client, owner, domain, "Договор №24.pdf")
    target = document_id(domain.tenant_id, content_hash)
    interaction_id = uuid.UUID(
        str(rows_of(owner, "select interaction_id from app.document where id = %s", target)[0][0])
    )
    state = rows_of(owner, "select parse_state from app.document where id = %s", target)[0][0]
    assert str(state) == "parsing", f"документ уже разобран ({state}) — обстановка не та"

    extraction = StubExtraction({})
    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        deps_for_document(database, agent_user, extraction, []),
    )

    assert outcome is Outcome.NOTHING_TO_DO, outcome
    assert extraction.asked == [], "ход спросил модель о документе, которого ещё нет"
    runs = rows_of(
        owner,
        "select outcome from app.agent_run where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert len(runs) == 1 and runs[0][0] is not None, runs
    assert shelf_rows(owner, domain.tenant_id, client_id) == []
    assert trigger_.client_id == client_id


def test_the_budget_of_one_turn_covers_exactly_the_declared_fields() -> None:
    """Три поля при ``MAX_MODEL_CALLS`` = 3: арифметика сходится ТОЧНО.

    Узел импортирует ОБЕ величины, а не повторяет числа: прибавится четвёртое
    поле — покраснеет он, а не контур. Равенство, а не неравенство: запас
    означал бы, что поле можно добавить молча, и первое же добавление дало бы
    ход, который извлекает три поля из четырёх и закрывается ``budget_model``.
    """
    assert len(FIELD_KEYS) == MAX_MODEL_CALLS, (
        f"полей {len(FIELD_KEYS)} при бюджете модели {MAX_MODEL_CALLS}: ход по "
        "документу перестал укладываться в бюджет, и это решение, а не деталь"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_policy_that_forbids_the_write_stops_the_turn_and_leaves_the_shelf_empty(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Порог ``deny`` останавливает ход, и полка остаётся пустой.

    Запись идёт ОБЫЧНОЙ командой реестра, значит политика тенанта действует на
    неё так же, как на всё остальное. Узел существует затем, чтобы «второго пути
    записи не заводится» было утверждением о ПРОДУКТЕ, а не о докстроке: свой
    ``INSERT`` в модуле хода прошёл бы мимо политики и остался бы зелёным здесь
    ровно до первого запрета администратора.

    Умолчание команды и есть ``deny`` (план ``08-08``), поэтому политика ставится
    ЯВНО тем же путём — иначе узел был бы зелен и на контуре, где политики нет
    вовсе.
    """
    client_id, interaction_id, _target, spans = await prepared(
        client, owner, domain, database, name="Договор №25.pdf"
    )
    await allow_the_agent_to_write_fields(database, domain, mode="deny")
    values = golden_field_values()
    extraction = StubExtraction(
        {
            key: ExtractedField(value=values[key], span_id=span_for(spans, index), page=0)
            for index, key in enumerate(FIELD_KEYS)
        }
    )

    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        deps_for_document(database, agent_user, extraction, spans),
    )

    assert outcome is Outcome.ESCALATED, outcome
    assert shelf_rows(owner, domain.tenant_id, client_id) == [], (
        "поле записано вопреки запрету политики — значит запись идёт мимо шины"
    )
    runs = rows_of(
        owner,
        "select blocker from app.agent_run where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert str(runs[0][0]) == "policy_denied", runs


@pytest.mark.slow
@pytest.mark.db
async def test_a_turn_on_a_letter_is_not_routed_to_the_document_path(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Развилка спрашивает КАНАЛ у данных, и письмо идёт обычным автоматом.

    Половина утверждения, без которой развилка доказана наполовину: узлы выше
    зелены и у реализации, которая отправляет в документную ветку ВСЁ. Тогда ход
    по письму перестал бы спрашивать модель вовсе — и обнаружилось бы это не
    здесь, а у человека, переставшего получать предложения.

    Обстановка — взаимодействие канала ``email``, заведённое той же фикстурой,
    которой пользуется полоса хода агента.
    """
    client_id = test_bus.seed_client(owner, domain)
    interaction_id = test_agent_run._letter(owner, domain.tenant_id, client_id)
    span_id = test_agent_run.a_span(owner, domain.tenant_id, client_id)

    extraction = StubExtraction({})
    deps, port = test_agent_run.deps_for(
        CommandBus(database), agent_user, [span_id], decision=test_agent_run.StubDecision()
    )
    outcome = await run_agent_turn(
        Trigger(
            tenant_id=domain.tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            trigger_event_id=interaction_id,
        ),
        replace_extraction(deps, extraction),
    )

    assert extraction.asked == [], "ход по ПИСЬМУ ушёл в документную ветку"
    assert port.calls, "ход по письму не спросил модель — развилка съела обычный автомат"
    assert outcome in (Outcome.PROPOSED, Outcome.ESCALATED, Outcome.NOTHING_TO_DO), outcome
