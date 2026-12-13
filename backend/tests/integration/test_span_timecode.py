"""Звенья 2–5 критерия 3: ВРЕМЕННОЙ АДРЕС доезжает от колонки до типов браузера.

Колонки ``content_span.ts_from``/``ts_to`` существуют с ревизии ``0003`` и до
плана ``09-08`` были пусты у всех источников; писатель расшифровки заполнил их
первым. Критерий 3 фазы звучит «ответ ASK по звонку ведёт на МОМЕНТ разговора, а
не „в звонок“», и первая его половина — ВЫДАЧА: число обязано приехать в ответ
сервера.

ФАЙЛ-БЛИЗНЕЦ, А НЕ НОВАЯ ФОРМА
-------------------------------

Всё здесь построено дословно по ``test_span_page.py`` фазы 8 — тот же способ
обстановки, те же две поверхности, тот же статический узел сверх них. Разбор
проекций (:func:`~tests.integration.test_span_page._span_projections`)
**импортируется**, а не пишется заново: две функции, ищущие проекции в одном и
том же файле, разъехались бы молча, и разошлись бы ровно в день появления
ТРЕТЬЕЙ выборки — в единственный день, ради которого статический узел и заведён.

ЗВЕНО 2 — ЭТО ДВА МЕСТА, И ОДНО ИЗ НИХ МОЛЧИТ
----------------------------------------------

``app/queries/history_feed.py`` содержит ДВА ``from public.content_span s``
(измерено грепом, а не предположено):

* ``_SPAN_SQL`` — одиночный фрагмент по ``?span=`` (панель ASK, приход по
  ссылке);
* ``_FACT_SPANS_SQL`` — батч цитат для фактов хода агента (строка обоснования в
  ленте и блок факта у задачи «На сегодня»).

Правка ОДНОГО даёт таймкод в списке источников и **не даёт** в строке факта
агента, причём обе поверхности выглядят исправными. Это измерено, а не
предположено: план ``08-06`` снял поле ``page`` из ``_FACT_SPANS_SQL`` при целом
``_SPAN_SQL`` и получил 2 красных при ЗЕЛЁНОМ узле ``?span=``.

ЧЕГО ЭТОТ МОДУЛЬ НЕ ДОКАЗЫВАЕТ
-------------------------------

Он не доказывает, что таймкод нарисован на экране: звенья 6, 8, 9, 10 и 12 живут
во фронтенде и закрываются планом ``09-12``. Он не доказывает и ЕДИНИЦУ: узел на
известном значении (724.0 с → «на 12:04») стоит в
``tests/integration/test_telephony_schema.py`` вместе со второй половиной
блокирующей задачи Б — там же, где живёт утверждение про комментарий колонки.
Здесь доказывается только то, что ЧИСЛО едет обеими выборками и объявлено обеими
моделями.

Он не доказывает и того, что конвейер звонка КЛАДЁТ адрес: это гейт
``tests/boundary/test_call_span_address.py`` (звено 13). Обстановка этого модуля
кладёт фрагмент своей вставкой намеренно — предмет узлов здесь ВЫДАЧА, и
обстановка, собранная живым конвейером, стоила бы слот распознавания ради
проверки проекции.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.queries import history_feed
from corecrm.app.queries.history_feed import AgentFact, SpanQuote
from corecrm.seed.generator import SpanRow
from tests.integration import test_auth, test_bus, test_history_feed, test_span_page

Contour = test_auth.Contour
Seeded = test_history_feed.Seeded
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_history_feed.owner
seeded = test_history_feed.seeded

_feed = test_span_page._feed
_facts_of = test_span_page._facts_of
_a_turn_quoting = test_span_page._a_turn_quoting
_span_projections = test_span_page._span_projections

#: Адрес фрагмента обстановки, секунды от начала записи. Число ПРОИЗВОЛЬНОЕ и
#: намеренно не равно контрольным 724.0: известное значение принадлежит узлу
#: единицы (``test_telephony_schema.py``), и второй его дом здесь сделал бы две
#: копии одного замера. Здесь проверяется ТРАКТ, а не единица, поэтому значение
#: обязано быть лишь узнаваемым — и дробным, чтобы округление по дороге было
#: видно.
CALL_TS_FROM = 41.25
CALL_TS_TO = 48.5


def _a_call_span(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    source_id: uuid.UUID,
    ord: int = 7,
) -> uuid.UUID:
    """Фрагмент со ЗВУКОВЫМ источником: ``source_kind='call'`` и адрес во времени.

    Кладётся своей вставкой, а не конвейером распознавания, и это записанная
    граница, а не срезанный угол: предмет узлов — ВЫБОРКА, которая читает
    ``s.ts_from`` и ничего не знает о том, кто его записал. Обстановка, собранная
    живым распознаванием, стоила бы слот модели ради проверки проекции.

    ``subject_id`` — карточка клиента, а не контактное лицо: RESTRICTIVE-политика
    ``content_span`` спрашивает ``app.can_see('client', subject_id, …)``, и
    фрагмент с пустым субъектом был бы невидим прикладной роли — то есть все узлы
    получили бы «ссылка не резолвится» вместо «ссылка ведёт в цитату».

    ``source_id`` берётся у СУЩЕСТВУЮЩЕЙ записи ленты этой карточки: фрагмент
    резолвится НЕ сам по себе, а через запись ленты (``_SPAN_SQL`` и
    ``_FACT_SPANS_SQL`` одинаково), и фрагмент с выдуманным источником не нашёл
    бы записи — узел был бы красен по причине, к таймкоду отношения не имеющей.
    """
    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, ts_from, ts_to, quote, text, created_at)"
        " values (%s, %s, 'call', %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s, %s, now())",
        (
            span_id,
            contour.tenant_id,
            source_id,
            ord,
            "2",
            client_id,
            0,
            48,
            CALL_TS_FROM,
            CALL_TS_TO,
            "Приёмку по договору закрываем тридцатого апреля.",
            "клиент Приёмку по договору закрываем тридцатого апреля.",
        ),
    )
    return span_id


def _a_letter_span(seeded: Seeded) -> SpanRow:
    """Фрагмент письма: у него временного адреса не бывает, и это НЕ дефект."""
    letters = {row.id for row in seeded.interactions if row.channel == "email"}
    assert letters, "у клиента сида нет ни одного письма"
    fragments = [row for row in seeded.spans if row.source_id in letters]
    assert fragments, "у письма сида нет ни одного фрагмента"
    return fragments[0]


def _a_letter_source(seeded: Seeded) -> uuid.UUID:
    """Адрес записи-источника, через которую резолвится фрагмент обстановки."""
    return _a_letter_span(seeded).source_id


# ---------------------------------------------------------------------------
# Звено 2, поверхность ПЕРВАЯ: одиночный фрагмент по `?span=`
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_span_of_a_call_answers_with_its_timecode(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """``?span=`` фрагмента звонка отдаёт ЧИСЛО секунд, а не «в звонок».

    Утверждается РАВЕНСТВО записанному числу, а не «не пусто»: реализация,
    подставившая ноль, прошла бы проверку на наличие ключа и увела бы человека в
    начало четырнадцатиминутной записи.

    Дробная часть в обстановке не украшение: значение, округлённое до целого
    где-то по дороге, при проверке «не пусто» выглядело бы исправным.
    """
    await login(client, domain.admin)
    span_id = _a_call_span(
        owner, domain, client_id=seeded.client_id, source_id=_a_letter_source(seeded)
    )

    page = await _feed(client, seeded.client_id, span=str(span_id))

    assert page["span"] is not None, "фрагмент звонка не разрешился вовсе"
    assert page["span"]["ts_from"] == CALL_TS_FROM, (
        f"временной адрес фрагмента разошёлся с записанным: ответ "
        f"{page['span'].get('ts_from')!r}, в базе {CALL_TS_FROM!r}"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_span_of_a_letter_answers_with_an_explicit_null_timecode(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """У письма момента разговора не бывает — и ключ всё равно ЕСТЬ, со ``null``.

    Ключ обязан присутствовать: умолчание сделало бы его НЕОБЯЗАТЕЛЬНЫМ в схеме
    OpenAPI, то есть контракт пообещал бы браузеру случай «ключа нет», которого
    сервер не порождает никогда (дословный довод ``AgentFact``). А ``null``
    осмыслен: сегмент не рисуется, а не рисуется «на —».
    """
    await login(client, domain.admin)
    fragment = _a_letter_span(seeded)

    page = await _feed(client, seeded.client_id, span=str(fragment.id))

    assert page["span"] is not None, "фрагмент письма не разрешился вовсе"
    assert "ts_from" in page["span"], "ключа времени нет — поле уехало необязательным"
    assert page["span"]["ts_from"] is None, page["span"]["ts_from"]


# ---------------------------------------------------------------------------
# Звено 2, поверхность ВТОРАЯ: батч цитат фактов агента. МОЛЧИТ без узла
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_fact_of_a_turn_quoting_a_call_carries_its_timecode(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Строка факта агента называет момент — ВТОРОЙ запрос, ВТОРАЯ поверхность.

    Узел существует отдельно от предыдущего намеренно: ``_FACT_SPANS_SQL`` —
    другой SQL, и правка ``_SPAN_SQL`` его не задевает. План, закрывший одну
    выборку, оставил бы список источников с таймкодом, а обоснование агента —
    без него, и оба экрана выглядели бы исправными.
    """
    span_id = _a_call_span(
        owner, domain, client_id=seeded.client_id, source_id=_a_letter_source(seeded)
    )
    _a_turn_quoting(owner, domain, client_id=seeded.client_id, span_id=span_id)
    await login(client, domain.admin)

    page = await _feed(client, seeded.client_id)

    facts = _facts_of(page)
    mine = [fact for fact in facts if fact["span_id"] == str(span_id)]
    assert mine, "факт, сославшийся на звонок, не нашёлся в ленте"
    assert mine[0]["ts_from"] == CALL_TS_FROM, (
        f"временной адрес факта разошёлся с записанным: ответ "
        f"{mine[0].get('ts_from')!r}, в базе {CALL_TS_FROM!r}"
    )
    # И цитата разрешилась: таймкод без цитаты означал бы, что батч отработал
    # вхолостую и число приехало откуда-то ещё.
    assert mine[0]["quote"], "цитата факта пуста — батч не разрешил фрагмент"


@pytest.mark.slow
@pytest.mark.db
async def test_the_fact_of_a_turn_quoting_a_letter_carries_an_explicit_null_timecode(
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
    assert "ts_from" in mine[0], "ключа времени нет — поле уехало необязательным"
    assert mine[0]["ts_from"] is None, mine[0]["ts_from"]


# ---------------------------------------------------------------------------
# Рубеж видимости: откатанная запись не отдаёт цитату И НА ЗВОНКЕ
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_call_fragment_of_an_undone_record_does_not_resolve(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Цитата из ОТКАТАННОЙ записи не резолвится — и звонок это НАСЛЕДУЕТ.

    Предикат ``e.undone_by_action_id is null`` стоит в обеих выборках с фазы 2, и
    звонок получает поведение бесплатно ровно потому, что идёт ТЕМ ЖЕ домом.
    «Бесплатно» здесь — вывод, а не наблюдение, и узел превращает его в
    наблюдение: ссылка в удалённое содержимое хуже мёртвой ссылки, и проверять
    это на письме, а на звонке подразумевать, значит проверить дом, а не жильца.

    Промах отдаёт обычную первую страницу, а не 404 (``D-18``): «фрагмента не
    было» и «фрагмент принадлежит невидимой записи» обязаны быть неотличимы.
    """
    source_id = _a_letter_source(seeded)
    span_id = _a_call_span(owner, domain, client_id=seeded.client_id, source_id=source_id)
    await login(client, domain.admin)

    before = await _feed(client, seeded.client_id, span=str(span_id))
    assert before["span"] is not None, "обстановка пуста: фрагмент не резолвился и ДО отката"

    owner.execute(
        "update public.history_event set undone_by_action_id = %s"
        " where tenant_id = %s and source_id = %s",
        (777, domain.tenant_id, source_id),
    )

    after = await _feed(client, seeded.client_id, span=str(span_id))
    assert after["span"] is None, (
        "фрагмент откатанной записи звонка всё ещё отдаёт цитату: ссылка ведёт в содержимое, "
        "которое человек отменил"
    )
    assert after["target_index"] is None, "промах выдал себя позицией цели"


# ---------------------------------------------------------------------------
# Звено 2, статическая половина: ТРЕТЬЯ выборка не появится молча
# ---------------------------------------------------------------------------

_SOURCE = Path(history_feed.__file__)


def test_every_projection_of_a_span_names_the_timecode() -> None:
    """Временной адрес выбирается в КАЖДОЙ выборке фрагмента, а не в одной из двух.

    Два живых узла выше доказывают ДВЕ существующие поверхности. Этот доказывает
    то, чего они доказать не могут: третья выборка фрагмента, заведённая
    следующим планом и забывшая ``ts_from``, покраснеет здесь, а не у человека на
    экране. Число выборок утверждается тоже — иначе разбор, разошедшийся с формой
    файла, нашёл бы ноль совпадений, и узел стал бы зелёным на пустом множестве.

    Число ИЗМЕРЕНО, а не взято у планирования:
    ``grep -n "from public.content_span" app/queries/history_feed.py`` → две
    строки (1495 и 1535). Соседний узел ``test_span_page.py`` утверждает то же
    число про страницу — и это не дублирование: разойдись они, стало бы видно,
    что одна из двух колонок уехала из одной из двух выборок.
    """
    projections = _span_projections(_SOURCE.read_text(encoding="utf-8"))
    assert len(projections) == 2, (
        f"выборок фрагмента стало {len(projections)}, а не две — разбор разошёлся с файлом "
        f"или появилась третья: {_SOURCE.name}"
    )
    for body in projections:
        assert "'ts_from'" in body, (
            "выборка фрагмента не берёт временной адрес: "
            f"…{' '.join(body.split())[-160:]} — звено 2 МОЛЧИТ при промахе"
        )


# ---------------------------------------------------------------------------
# Звено 3: поле в ОБЕИХ моделях ответа
# ---------------------------------------------------------------------------


def test_both_answer_models_declare_the_timecode_without_a_default() -> None:
    """``SpanQuote`` и ``AgentFact`` несут ``ts_from`` и НЕ дают ему умолчания.

    Умолчание сделало бы ключ необязательным в схеме OpenAPI — то есть контракт
    пообещал бы браузеру случай «ключа нет», которого сервер не порождает
    никогда. Это тот же гейт, что стережёт ``newer_cursor`` страницы ленты и
    ``page`` фрагмента, и здесь он проверяется на обеих точках сразу.
    """
    for model in (SpanQuote, AgentFact):
        field = model.model_fields.get("ts_from")
        assert field is not None, f"{model.__name__} не объявил временной адрес — звено 3 оборвано"
        assert field.is_required(), (
            f"{model.__name__}.ts_from получил умолчание: ключ станет необязательным в схеме"
        )


def test_the_name_of_the_address_is_one_along_the_whole_path() -> None:
    """Имя адреса — ``ts_from`` и в колонке, и в поле ответа. Второго имени нет.

    Второе имя у одного адреса — это и есть способ, которым единица теряется по
    дороге: переименование на границе делает пересчёт незаметным, потому что
    сравнивать становится нечего. Дом закрыт ``09-CONTEXT`` (редакция
    2026-09-20): существующие ``public.content_span.ts_from``/``ts_to`` ревизии
    ``0003``, второй пары колонок фаза не заводит.

    Узел утверждает ОТСУТСТВИЕ соперника поимённо: ``ms_from`` — то самое имя,
    которое прежняя редакция контракта интерфейса предлагала как развилку.
    """
    source = _SOURCE.read_text(encoding="utf-8")
    assert "ms_from" not in source, (
        "в выдаче появилось второе имя временного адреса (`ms_from`): развилка закрыта "
        "09-CONTEXT, и переоткрывать её правкой выдачи нельзя"
    )
    for model in (SpanQuote, AgentFact):
        assert "ms_from" not in model.model_fields, model.__name__


def test_the_projection_reader_is_shared_with_the_page_gate() -> None:
    """Разбор проекций ОДИН на два предмета — и это утверждается тождеством.

    Копия разбора здесь была бы третьей формой чтения одного и того же файла:
    две разъезжаются молча, три — молча и по-разному. Узел пиннит, что функция
    именно та же самая, а не «такая же».
    """
    assert _span_projections is test_span_page._span_projections


# ---------------------------------------------------------------------------
# Канарейка обстановки: фрагмент звонка виден прикладной роли
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_planted_call_fragment_is_visible_at_all(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    seeded: Seeded,
) -> None:
    """Обстановка НЕ пуста: подсаженный фрагмент отдаёт свою цитату и координаты.

    Без этой канарейки узлы выше были бы красны одинаково и от отсутствия поля, и
    от невидимого фрагмента (пустой ``subject_id``, чужой тенант, запись без
    ленты) — то есть чинили бы не то, что сломано.
    """
    await login(client, domain.admin)
    span_id = _a_call_span(
        owner, domain, client_id=seeded.client_id, source_id=_a_letter_source(seeded)
    )

    page = await _feed(client, seeded.client_id, span=str(span_id))

    span: dict[str, Any] = page["span"]
    assert span is not None, "подсаженный фрагмент звонка невидим прикладной роли"
    assert span["quote"].startswith("Приёмку по договору"), span["quote"]
    assert span["char_from"] == 0 and span["char_to"] == 48, span
    assert span["page"] is None, "у фрагмента звонка появилась страница"
