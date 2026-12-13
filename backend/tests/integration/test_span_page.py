"""Звенья 2–6 критерия 2: страница доезжает от колонки до типов браузера.

Колонка ``content_span.page`` заведена ревизией ``0003`` прямо под документы,
пишется сидом с фазы 2 и продуктовой цепочкой разбора с плана ``08-04`` — и до
этого плана **не читалась никем**. Критерий 2 фазы звучит «ответ ASK по документу
ведёт на конкретную СТРАНИЦУ и фрагмент, а не „в документ“», и первая его
половина — ВЫДАЧА: страница обязана приехать в ответ сервера.

ЗВЕНО 2 — ЭТО ДВА МЕСТА, И ОДНО ИЗ НИХ МОЛЧИТ
----------------------------------------------

``app/queries/history_feed.py`` содержит ДВА ``from public.content_span s``:

* ``_SPAN_SQL`` — одиночный фрагмент по ``?span=`` (панель ASK, приход по
  ссылке);
* ``_FACT_SPANS_SQL`` — батч цитат для фактов хода агента (строка обоснования в
  ленте и блок факта у задачи «На сегодня»).

Правка ОДНОГО даёт страницу в списке источников и **не даёт** в строке факта
агента, причём обе поверхности выглядят исправными. Это дословный класс
«Ловушки 7» фазы 7, только про другую колонку. Поэтому здесь две поверхности
утверждаются РАЗНЫМИ узлами на живом HTTP, а сверх них стоит статический узел
:func:`test_every_projection_of_a_span_names_the_page`, который переживёт
появление ТРЕТЬЕЙ выборки.

ЧЕГО ЭТОТ МОДУЛЬ НЕ ДОКАЗЫВАЕТ
-------------------------------

Он не доказывает, что страница нарисована на экране: звенья 7–11 живут во
фронтенде и закрыты узлами ``ProvenanceLine.test.tsx`` и
``AskSourceList.test.tsx`` того же плана. Согласие трёх домов контракта
(модель ↔ ``openapi.json`` ↔ ``api-types.d.ts``) — предмет
``tests/boundary/test_api_contract_chain.py``, и ``SpanQuote`` с ``AgentFact``
внесены под тот гейт ТЕМ ЖЕ коммитом, что и поле.

**Живые узлы этого модуля стоят на СИДЕ, и с плана** ``08-07`` **это уже не
граница, а разделение предметов.** Пока шина не писала ``source_id``, документ,
приехавший ``document.attach``, не резолвился вовсе — соединение
``e.source_id = s.source_id`` не срабатывало никогда (``D-08-08``), и цепочка
ВЫДАЧИ доказывалась на данных нужной формы отдельно от дефекта формы. Дефект
починен планом ``08-07``, и рубеж переписан из объявления дефекта в объявление
починки: :func:`test_the_bus_writes_the_source_id_and_so_a_product_document_resolves_its_page`.

Сид остаётся здесь по другому доводу: он даёт фрагмент документа ГЛУБЖЕ первой
страницы и фрагмент письма БЕЗ страницы в одной обстановке — то есть материал,
на котором проверяется выдача, а не запись. Продуктовый путь (загрузка → разбор
→ ``?span=``) живёт своим модулем ``test_document_feed_row.py``, и узел там
устроен так, что сидовая строка его удовлетворить НЕ МОЖЕТ.

ЗВЕНО 4 ЗАКРЫТО НЕ ТАМ, ГДЕ ЕГО ИСКАЛИ, И ЭТО ЗАПИСАНО УЗЛОМ
-------------------------------------------------------------

``08-UI-SPEC`` § Цепочка звеньев адресует звено 4 (``page`` приезжает в источник
ASK) классу :class:`~corecrm.app.ask.events.SourceRef` и функции ``sources_of()``.
В дереве этого звена там нет и быть не может: ``SourceRef`` несёт ТОЛЬКО
``marker`` и ``span_id``, а цитату, дату, версию нарезки — и теперь страницу —
панель ASK читает **лентой**, тем же запросом ``?span=``, что и человек,
пришедший по ссылке. Так прямо сказано в докстроке самого ``SourceRef`` (план
``02-15``), и довод там не про удобство: второй путь чтения содержимого
переписки имел бы собственную модель прав. ``sources_of()`` вдобавок физически
нечего положить в такое поле — она получает от воркера список ``ref_id`` и
только его, а страницу воркер не знает и знать не должен (``corpus.py::_SPANS``
её не читает: страница живёт в Postgres и резолвится выдачей, а не памятью
воркера).

Расхождение записано УЗЛОМ, а не прозой:
:func:`test_the_fourth_link_is_closed_by_the_feed_and_not_by_the_source_ref`.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from corecrm.app import bus
from corecrm.app.ask.events import SourceRef
from corecrm.app.commands.base import FeedFacts
from corecrm.app.queries import history_feed
from corecrm.app.queries.history_feed import AgentFact, SpanQuote
from corecrm.seed import loader
from corecrm.seed.generator import SpanRow
from tests.integration import test_auth, test_bus, test_history_feed

Contour = test_auth.Contour
Seeded = test_history_feed.Seeded
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_history_feed.owner
seeded = test_history_feed.seeded


# ---------------------------------------------------------------------------
# Обстановка: фрагмент документа и фрагмент письма из ОДНОГО набора сида
# ---------------------------------------------------------------------------


def _a_document_span(seeded: Seeded) -> SpanRow:
    """Фрагмент документа со страницей — из сида, а не сочинённый.

    ``seed/noise.py::documents`` кладёт ``interaction(channel='document')`` с
    четырьмя абзацами и ``first_page=1``, то есть страницами 1…4. Данные под
    первый прогон критерия 2 существуют ДО всякого настоящего разбора, и это
    несущее свойство плана: цепочка выдачи доказывается отдельно от конвейера.
    """
    documents = {row.id for row in seeded.interactions if row.channel == "document"}
    assert documents, "у клиента сида нет ни одного документа — обстановка пуста"
    fragments = [row for row in seeded.spans if row.source_id in documents]
    assert fragments, "у документа сида нет ни одного фрагмента"
    # Не первый попавшийся: страница 1 совпала бы со значением по умолчанию
    # любой реализации, которая «что-нибудь подставила».
    deep = [row for row in fragments if row.page is not None and row.page > 1]
    assert deep, "у документа сида нет фрагмента глубже первой страницы"
    return deep[0]


def _a_letter_span(seeded: Seeded) -> SpanRow:
    """Фрагмент письма: у него страницы не бывает, и это НЕ дефект."""
    letters = {row.id for row in seeded.interactions if row.channel == "email"}
    assert letters, "у клиента сида нет ни одного письма"
    fragments = [row for row in seeded.spans if row.source_id in letters]
    assert fragments, "у письма сида нет ни одного фрагмента"
    return fragments[0]


async def _feed(http: AsyncClient, client_id: uuid.UUID, **params: Any) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _a_turn_quoting(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    span_id: uuid.UUID,
) -> uuid.UUID:
    """Ход агента, чьё обоснование ссылается на ЭТОТ фрагмент.

    Цитаты фактов наполняются ВТОРЫМ запросом (``_FACT_SPANS_SQL``), а не тем,
    который отдаёт одиночный фрагмент. Без живого хода в ленте второй запрос не
    выполняется вовсе: :func:`_with_quotes` уходит сразу, если на странице нет
    ни одного факта, — то есть узел без этой обстановки был бы зелен на
    невыполненном запросе.
    """
    event_id = uuid.uuid4()
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body, tool, payload)"
        " values (%s, %s, %s, now(), 'agent_run', null, 'agent', %s, 'derived', %s,"
        "         null, 'agent.propose', %s)",
        (
            event_id,
            contour.tenant_id,
            client_id,
            contour.manager.user_id,
            "Предложение по документу",
            Json(
                {
                    "run_id": str(uuid.uuid4()),
                    "outcome": "proposed",
                    "facts": [{"span_id": str(span_id), "claim": "Срок приёмки назван в договоре"}],
                }
            ),
        ),
    )
    return event_id


def _facts_of(page: dict[str, Any]) -> list[dict[str, Any]]:
    turns = [item for item in page["items"] if item["source_kind"] == "agent_run"]
    assert turns, "в ленте нет ни одного хода агента — батч цитат не выполнялся"
    facts = [fact for turn in turns for fact in (turn["agent_run"] or {}).get("facts", [])]
    assert facts, "у хода агента нет ни одного факта"
    return facts


# ---------------------------------------------------------------------------
# Звено 2, поверхность ПЕРВАЯ: одиночный фрагмент по `?span=`
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_span_of_a_document_answers_with_its_page(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """``?span=`` документного фрагмента отдаёт НОМЕР страницы, а не «документ».

    Утверждается РАВЕНСТВО конкретному числу сида, а не «не пусто»: реализация,
    подставляющая единицу, прошла бы проверку на непустоту и увела бы человека
    на первую страницу сорокастраничного договора.
    """
    await login(client, domain.admin)
    fragment = _a_document_span(seeded)

    page = await _feed(client, seeded.client_id, span=str(fragment.id))

    assert page["span"] is not None, "фрагмент документа не разрешился вовсе"
    assert page["span"]["page"] == fragment.page, (
        f"страница фрагмента разошлась с записанной: ответ {page['span'].get('page')!r}, "
        f"в базе {fragment.page!r}"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_span_of_a_letter_answers_with_an_explicit_null_page(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """У письма страницы не бывает — и ключ всё равно ЕСТЬ, со значением ``null``.

    Ключ обязан присутствовать: умолчание сделало бы его НЕОБЯЗАТЕЛЬНЫМ в схеме
    OpenAPI, то есть контракт пообещал бы браузеру случай «ключа нет», которого
    сервер не порождает никогда (дословный довод ``AgentFact``). А ``null``
    осмыслен: сегмент не рисуется, а не рисуется «страница —».
    """
    await login(client, domain.admin)
    fragment = _a_letter_span(seeded)

    page = await _feed(client, seeded.client_id, span=str(fragment.id))

    assert page["span"] is not None, "фрагмент письма не разрешился вовсе"
    assert "page" in page["span"], "ключа страницы нет — поле уехало необязательным"
    assert page["span"]["page"] is None, page["span"]["page"]


# ---------------------------------------------------------------------------
# Звено 2, поверхность ВТОРАЯ: батч цитат фактов агента. МОЛЧИТ без узла
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_fact_of_a_turn_quoting_a_document_carries_its_page(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Строка факта агента называет страницу — ВТОРОЙ запрос, ВТОРАЯ поверхность.

    Узел существует отдельно от предыдущего намеренно: ``_FACT_SPANS_SQL`` —
    другой SQL, и правка ``_SPAN_SQL`` его не задевает. План, закрывший одну
    выборку, оставил бы список источников со страницей, а обоснование агента —
    без неё, и оба экрана выглядели бы исправными.
    """
    fragment = _a_document_span(seeded)
    _a_turn_quoting(owner, domain, client_id=seeded.client_id, span_id=fragment.id)
    await login(client, domain.admin)

    page = await _feed(client, seeded.client_id)

    facts = _facts_of(page)
    mine = [fact for fact in facts if fact["span_id"] == str(fragment.id)]
    assert mine, "факт, сославшийся на документ, не нашёлся в ленте"
    assert mine[0]["page"] == fragment.page, (
        f"страница факта разошлась с записанной: ответ {mine[0].get('page')!r}, "
        f"в базе {fragment.page!r}"
    )
    # И цитата разрешилась: страница без цитаты означала бы, что батч отработал
    # вхолостую и число приехало откуда-то ещё.
    assert mine[0]["quote"], "цитата факта пуста — батч не разрешил фрагмент"


@pytest.mark.slow
@pytest.mark.db
async def test_the_fact_of_a_turn_quoting_a_letter_carries_an_explicit_null_page(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Та же вторая поверхность на письме: ключ есть, значение ``null``."""
    fragment = _a_letter_span(seeded)
    _a_turn_quoting(owner, domain, client_id=seeded.client_id, span_id=fragment.id)
    await login(client, domain.admin)

    page = await _feed(client, seeded.client_id)

    facts = _facts_of(page)
    mine = [fact for fact in facts if fact["span_id"] == str(fragment.id)]
    assert mine, "факт, сославшийся на письмо, не нашёлся в ленте"
    assert "page" in mine[0], "ключа страницы нет — поле уехало необязательным"
    assert mine[0]["page"] is None, mine[0]["page"]


# ---------------------------------------------------------------------------
# Звено 2, статическая половина: ТРЕТЬЯ выборка не появится молча
# ---------------------------------------------------------------------------

_SOURCE = Path(history_feed.__file__)

#: Таблица фрагментов в тексте запроса. Каждое вхождение — отдельная выборка, и
#: у каждой обязана быть своя страница.
_TABLE = "from public.content_span"

#: Начало проекции. Берётся ПОСЛЕДНЕЕ вхождение ЛЕВЕЕ таблицы, а не первое:
#: выше по файлу лежат проекции других запросов (ход агента, реплики сессии), и
#: ленивое совпадение через них перепрыгнуло бы, отдав чужой текст за свой —
#: узел был бы зелен на проекции, к фрагменту отношения не имеющей.
_PROJECTION = "jsonb_build_object("


def _span_projections(source: str) -> list[str]:
    """Тексты проекций ВСЕХ выборок фрагмента — по одной на вхождение таблицы."""
    found: list[str] = []
    for match in re.finditer(re.escape(_TABLE), source):
        head = source[: match.start()]
        opened = head.rfind(_PROJECTION)
        assert opened != -1, "выборка фрагмента без jsonb_build_object — разбор разошёлся с файлом"
        found.append(head[opened + len(_PROJECTION) :])
    return found


def test_every_projection_of_a_span_names_the_page() -> None:
    """Страница выбирается в КАЖДОЙ выборке фрагмента, а не в одной из двух.

    Два живых узла выше доказывают ДВЕ существующие поверхности. Этот доказывает
    то, чего они доказать не могут: третья выборка фрагмента, заведённая
    следующим планом и забывшая ``page``, покраснеет здесь, а не у человека на
    экране. Число выборок утверждается тоже — иначе разбор, разошедшийся с
    формой файла, нашёл бы ноль совпадений, и узел стал бы зелёным на пустом
    множестве.
    """
    projections = _span_projections(_SOURCE.read_text(encoding="utf-8"))
    assert len(projections) == 2, (
        f"выборок фрагмента стало {len(projections)}, а не две — разбор разошёлся с файлом "
        f"или появилась третья: {_SOURCE.name}"
    )
    for body in projections:
        assert "'page'" in body, (
            "выборка фрагмента не берёт страницу: "
            f"…{' '.join(body.split())[-160:]} — звено 2 МОЛЧИТ при промахе"
        )


def test_the_reader_of_projections_reads_the_nearest_one() -> None:
    """Канарейка разбора: без неё узел выше зелен на чужой проекции.

    Подставная обстановка содержит ПОСТОРОННЮЮ проекцию со словом ``'page'``
    выше по тексту и свою — без него. Разбор, хватающий первое совпадение слева,
    вернул бы чужой текст, и узел выше зеленел бы у выборки, страницу не
    берущей, — то есть молчал бы ровно там, ради чего заведён.
    """
    contrived = (
        "X = jsonb_build_object('page', 1, 'quote', q) from app.somewhere_else\n"
        "Y = jsonb_build_object('quote', s.quote) \n from public.content_span s\n"
    )
    bodies = _span_projections(contrived)
    assert len(bodies) == 1
    assert "'page'" not in bodies[0], "разбор перепрыгнул через чужую проекцию и взял её текст"


# ---------------------------------------------------------------------------
# Звенья 3 и 4: поле в моделях, и объявление о том, где звено 4 НЕ живёт
# ---------------------------------------------------------------------------


def test_both_answer_models_declare_the_page_without_a_default() -> None:
    """``SpanQuote`` и ``AgentFact`` несут ``page`` и НЕ дают ему умолчания.

    Умолчание сделало бы ключ необязательным в схеме OpenAPI — то есть контракт
    пообещал бы браузеру случай «ключа нет», которого сервер не порождает
    никогда. Это тот же гейт, что стережёт ``newer_cursor`` страницы ленты, и
    здесь он проверяется на обеих новых точках сразу.
    """
    for model in (SpanQuote, AgentFact):
        field = model.model_fields.get("page")
        assert field is not None, f"{model.__name__} не объявил страницу — звено 3 оборвано"
        assert field.is_required(), (
            f"{model.__name__}.page получил умолчание: ключ станет необязательным в схеме"
        )


def test_the_fourth_link_is_closed_by_the_feed_and_not_by_the_source_ref() -> None:
    """Звено 4 закрыто ЛЕНТОЙ, а ``SourceRef`` остаётся из двух полей.

    ``08-UI-SPEC`` адресует звено 4 классу ``SourceRef`` и функции
    ``sources_of()``. В дереве этого звена там нет: событие ``sources`` несёт
    номер маркера и адрес, а провенанс панель читает запросом ``?span=`` — под
    теми же политиками видимости, что и человек, пришедший по ссылке. Положить
    страницу в ``SourceRef`` было бы нечем: ``sources_of()`` получает от воркера
    список ``ref_id`` и только его, а страницу воркер не знает по решению этого
    же плана.

    Узел утверждает состав ПОИМЁННО, а не «не больше двух»: поле, добавленное
    сюда в обход ленты, обязано покраснеть и заставить перечитать довод, а не
    уехать пустым.
    """
    assert set(SourceRef.model_fields) == {"marker", "span_id"}, (
        "состав SourceRef изменился: провенанс источника ASK живёт в ленте, "
        "второй путь чтения имел бы собственную модель прав"
    )
    doc = SourceRef.__doc__ or ""
    assert "резолвит панель тем же запросом ленты" in doc, (
        "из докстроки SourceRef пропало объявление о том, ГДЕ резолвится провенанс"
    )


# ---------------------------------------------------------------------------
# Рубеж починки: адрес источника пишет ШИНА, и фрагмент разрешается через ленту
# ---------------------------------------------------------------------------


def test_the_bus_writes_the_source_id_and_so_a_product_document_resolves_its_page() -> None:
    """Адрес источника доезжает до ленты ОТ ШИНЫ — и потому продуктовый документ
    разрешает свою страницу.

    **Узел переписан, а не удалён** (план ``08-07``). До починки он утверждал
    ДЕФЕКТ: ``source_id`` не было ни в :class:`FeedFacts`, ни в ``bus._FEED_SQL``,
    и ``?span=`` на фрагменте загруженного через продукт договора отдавал
    ``span: null`` при выбранной, объявленной и доехавшей до браузера странице.
    Теперь он утверждает ПОЧИНКУ, и три его утверждения — про форму контракта,
    четвёртое — про то, чем продуктовый путь отличим от сидового.

    **Что именно теперь доказано и каким узлом.** Форму доказывает этот узел;
    живой путь — ``test_document_feed_row.py`` (загрузка HTTP → команда →
    разбор → ``?span=`` со страницей и цитатой). Разделение не косметическое:
    форма контракта проверяется без базы и краснеет на любом прогоне, живой путь
    стоит слот контура.

    **Почему живой узел нельзя поставить на СИД.** ``seed/loader.py`` пишет
    ``history_event`` СВОЕЙ вставкой, с ``source_id``, — то есть данными
    правильной формы. Именно поэтому весь набор выдачи был зелёным всё время,
    пока дефект жил: зелёными были ДАННЫЕ, а не путь. Узел, который «для
    простоты» берёт документ из сида, доказывает выдачу и не доказывает запись —
    ровно ту половину, которая была сломана.

    Различитель писателя — колонка ``tool``: сидовая вставка называет тринадцать
    колонок, и ``action_id`` с ``tool`` среди них нет; все три канальных писателя
    кладут в ``tool`` литеральный ``null``. Значит ``tool is not null``
    тождественно «эту строку написала шина», и на этом стоит отрицательный
    контроль живого узла. Утверждение 4 пиннит различитель: без него
    анти-сидовая гарантия была бы свойством СЕГОДНЯШНЕГО сида, а не наблюдаемым
    инвариантом.
    """
    assert set(FeedFacts.__dataclass_fields__) == {"title", "body", "payload", "source_id"}, (
        "состав FeedFacts изменился. Множеством, а не подмножеством: подмножество "
        "приняло бы и пятое поле, приехавшее без довода"
    )
    assert "source_id" in bus._FEED_SQL, (
        "шина перестала писать source_id — соединение ленты с взаимодействием у документа "
        "снова не срабатывает, и ?span= отдаёт null МОЛЧА (D-08-08)"
    )
    # И обе выборки фрагмента действительно держатся за это соединение: без него
    # утверждение выше было бы про колонку, ни на что не влияющую.
    source = _SOURCE.read_text(encoding="utf-8")
    assert source.count("and e.source_id = s.source_id") == 2, (
        "выборки фрагмента разрешают адрес не через запись ленты — разрешение фрагмента "
        "поехало МИМО ленты, а не через неё"
    )
    # Различитель писателя: шина кладёт имя команды в `tool`, сид не называет эту
    # колонку вовсе.
    assert "tool" in bus._FEED_SQL
    assert "tool" not in loader._INSERTS["public.history_event"], (
        "сидовая вставка стала называть `tool` — отрицательный контроль продуктового "
        "узла перестал различать писателя, и сид смог бы встать на его место"
    )
