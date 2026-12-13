"""Звено 14: фрагмент документа со страницей ``NULL`` невозможен.

**Почему это рубеж, а не деталь вставки.** ``content_span.page`` — колонка,
заведённая ревизией ``0003`` ПРЯМО ПОД ДОКУМЕНТЫ (её комментарий говорит это
дословно) и до этого плана не читаемая никем. Критерий 2 фазы звучит «ASK по
документу ведёт на конкретную СТРАНИЦУ и фрагмент», и держится он ровно на этой
колонке: фрагмент, записанный без неё, **не падает**. Он ложится в индекс,
находится по вопросу, показывается человеку — и ведёт «в документ», а не на
страницу. Симптом читается как «ссылка неточная», то есть как качество, а не как
поломка.

ДВЕ ПОЛОВИНЫ, И НИ ОДНА НЕ ЗАМЕНЯЕТ ВТОРУЮ
-------------------------------------------

(а) **Продуктовая цепочка КЛАДЁТ страницу.** Измеряется ЖИВЫМ прогоном через
записывающую транзакцию: узел, читающий только текст SQL, остался бы зелен у
цепочки, которая колонку объявила и значения в неё не подала.

(б) **Значение не ``None``.** Колонка ``nullable``, и ``None`` в кортеже прошёл
бы и вставку, и разбор SQL, и первую половину этого гейта. Именно так выглядит
самый вероятный дефект: страница потеряна где-то между разбором и записью, а
структура вставки цела.

Позиция ``page`` в кортеже читается **ПО ИМЕНИ КОЛОНКИ** — функцией
:func:`~tests.boundary.test_span_source_kind.placeholder_index`, той же, которой
соседний гейт читает позицию ``source_kind``. Чтение по НОМЕРУ позиции сломалось
бы на первой же вставленной колонке и покрасило бы не по своему предмету.

**Номер колонки и номер параметра — РАЗНЫЕ числа, и эта разница найдена здесь.**
Часть значений документной вставки литералы (``'document'``, ``'observed'``,
``now()``), и в кортеж параметров они не попадают: ``page`` стоит десятой
колонкой и восьмым параметром. До этого плана разница была невидима по удаче —
единственный литерал почтовой вставки стоит ПРАВЕЕ ``source_kind``. Первая же
вставка с литералом слева показала бы значение соседней колонки, и показала бы
молча.

ГРАНИЦА ГЕЙТА, ОБЪЯВЛЕННАЯ УЗЛОМ, А НЕ ПРОЗОЙ
----------------------------------------------

Гейт смотрит на ПРОДУКТОВУЮ вставку документной цепочки и **не смотрит на сид**.
Сид (``corecrm/seed/noise.py``) пишет свои спаны своей вставкой и своим
вычисленным ``source_kind`` — это записанная слепая зона, а не забытая проверка:
сид кладёт готовые данные для первого прогона критерия 2 и продуктовой цепочкой
не является. Раздел проверяется
:func:`test_the_gate_declares_the_boundary_of_its_own_proof`: объявление,
оставшееся прозой, выпадает молча вместе с первым рефакторингом докстроки.

Гейт НЕ доказывает, что страница доедет до экрана: это цепочка выдачи
(``SpanQuote`` → ``HistorySource`` → ``SourceRef``), и её предмет — план
``08-06``. Здесь проверяется только то, что координата ЗАПИСАНА.
"""

from __future__ import annotations

import ast
import uuid
from typing import Any, Final

import pytest

from tests.boundary.test_span_source_kind import (
    SPAN_TABLE,
    column_index,
    placeholder_index,
    span_insert_source_kind,
)

TENANT: Final = uuid.UUID(int=0x7E)
CLIENT: Final = uuid.UUID(int=0xC1)
INTERACTION: Final = uuid.UUID(int=0x1A)
DOCUMENT: Final = uuid.UUID(int=0xD0)

#: Две страницы, а не одна: у одностраничного документа смещения нулевые, и
#: гейт остался бы зелен у цепочки, которая пишет страницу константой.
PAGES: Final = (
    (1, "1. Стороны договора\n\nООО «Северный Стандарт» и ООО «Инженерные Сети»."),
    (7, "5. РЕКВИЗИТЫ\n\nОбщая сумма договора 1 250 000 рублей, включая НДС."),
)

REPORT: Final[dict[str, Any]] = {
    "pages_total": 2,
    "pages_with_text": 2,
    "pages_without_text": 0,
    "tables_found": 0,
    "pipeline_version": "engine-0.2.0",
    "approximate_pages": False,
}


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


class RecordingUoW:
    """Транзакция, записывающая свои операторы вместе с параметрами.

    Тот же приём, что в ``test_span_source_kind.py`` и
    ``tests/unit/test_messenger_contract.py``: живой прогон цепочки без базы.
    Копия класса, а не импорт: тот отвечает за мессенджерную цепочку и знает её
    запросы, а знание чужой цепочки внутри общего двойника было бы ровно тем,
    от чего эти двойники и отделены.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split())
        self.calls.append((flat, tuple(params or ())))
        low = flat.lower()
        if low.startswith("update app.document"):
            return _Cursor((str(CLIENT), str(INTERACTION), "договор-поставки.pdf"))
        if low.startswith("select coalesce(max(ord)"):
            return _Cursor((0,))
        return _Cursor(None)

    def span_inserts(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [(sql, params) for sql, params in self.calls if SPAN_TABLE in sql.lower()]


async def written_pages() -> list[Any]:
    """Что цепочка документа кладёт в колонку ``page`` — ЖИВЫМ прогоном.

    Импорт ЛЕНИВЫЙ: модуля цепочки может ещё не быть, и в этот момент гейт
    обязан краснеть ОДНИМ узлом, а не отказом сборки всего файла. Иначе прогон
    на пустом дереве не показывает, какие узлы гейта зелены БЕЗ реализации, — а
    это ровно то, ради чего гейт заводится первым (урок ``07-04``).
    """
    from corecrm.app.documents.intake import record_parsed_pages

    uow = RecordingUoW()
    await record_parsed_pages(
        uow,  # type: ignore[arg-type]
        tenant_id=TENANT,
        document_id=DOCUMENT,
        pages=PAGES,
        report=REPORT,
        parse_state="clean",
    )
    return [params[placeholder_index(sql, "page")] for sql, params in uow.span_inserts()]


# ---------------------------------------------------------------------------
# Звено 14
# ---------------------------------------------------------------------------


async def test_a_document_span_without_a_page_is_impossible() -> None:
    """Обе половины разом: страница КЛАДЁТСЯ и она не ``None``.

    Проба срывом: снять ``page`` из кортежа значений — узел краснеет, а
    ``test_span_source_kind.py`` остаётся ЗЕЛЁНЫМ. Это и есть мера того, что
    звенья разные: вид источника и координата ломаются по отдельности.
    """
    pages = await written_pages()
    assert pages, "документная цепочка не записала ни одного фрагмента"
    assert None not in pages, (
        f"фрагмент документа записан со страницей NULL: {pages}. Колонка "
        f"nullable, вставка не упадёт, и ссылка поведёт «в документ» вместо "
        f"страницы — то есть дефект прочтётся как качество, а не как поломка"
    )
    assert all(isinstance(page, int) for page in pages), pages


async def test_every_page_of_the_document_reaches_its_own_spans() -> None:
    """Номера страниц — НАСТОЯЩИЕ, а не константа и не порядковый номер спана.

    Вторая страница набора имеет номер 7, а не 2: цепочка, пишущая порядковый
    номер вместо номера страницы, прошла бы узел выше целиком.
    """
    pages = await written_pages()
    assert set(pages) == {page for page, _ in PAGES}, (
        f"записаны страницы {sorted(set(pages))}, а разбор отдал "
        f"{sorted(page for page, _ in PAGES)}"
    )


async def test_the_page_is_read_by_column_name_and_not_by_position() -> None:
    """Гейт читает кортеж ПО ИМЕНИ — и это проверяется на самой вставке.

    Чтение по номеру сломалось бы на первой же добавленной колонке и покрасило
    бы не по своему предмету: узел сказал бы «страницы нет» там, где съехал
    порядок.
    """
    inserts = RecordingUoW()
    await written_pages()
    from corecrm.app.documents import intake

    sql = " ".join(intake._INSERT_SPAN_SQL.split())
    assert column_index(sql, "page") != column_index(sql, "ord"), sql
    assert column_index(sql, "page") != column_index(sql, "char_from"), sql
    # Номер колонки и номер параметра РАСХОДЯТСЯ — ровно потому, что слева от
    # `page` стоят два литерала. Узел утверждает расхождение числом: совпади
    # они, читать кортеж по номеру колонки было бы безопасно, и правило «по
    # имени» выглядело бы избыточным ровно до первой правки вставки.
    assert placeholder_index(sql, "page") == column_index(sql, "page") - 2, sql
    assert span_insert_source_kind(sql) == "document", (
        "вид источника документной вставки перестал быть литералом 'document' — "
        "тогда её не увидит и гейт объявленного множества"
    )
    assert inserts.calls == [], "фикстура прогона протекла в соседний узел"


# ---------------------------------------------------------------------------
# Канарейки: гейт, зелёный на пустом дереве, — не гейт
# ---------------------------------------------------------------------------


def test_the_parser_finds_a_planted_page_and_ignores_the_same_text_in_prose() -> None:
    """Обе половины: слепой разбор (находит ноль) и жадный (находит докстроку).

    Без канарейки гейт был бы зелен на дереве, где документных вставок нет
    вовсе, и покраснел бы впервые через три плана — не у того, кто сломал.
    """
    planted = (
        "insert into public.content_span (id, source_kind, ord, page, quote)"
        " values (%s, 'document', %s, %s, %s)"
    )
    assert column_index(planted, "page") == 3
    assert placeholder_index(planted, "page") == 2, (
        "слева от page в подсаженной вставке один литерал — значит номер "
        "параметра обязан быть на единицу меньше номера колонки"
    )
    assert span_insert_source_kind(planted) == "document"
    with pytest.raises(ValueError, match="литерал"):
        placeholder_index(planted, "source_kind")

    prose = ast.parse(
        '"""insert into public.content_span (id, source_kind, page)'
        ' values (%s, \'document\', %s) — так делать нельзя."""\n'
    )
    from tests.boundary.test_span_source_kind import _sql_constants

    assert [sql for sql in _sql_constants(prose) if span_insert_source_kind(sql)] == []

    without_page = "insert into public.content_span (id, source_kind) values (%s, 'document')"
    with pytest.raises(ValueError):
        column_index(without_page, "page")
    with pytest.raises(ValueError):
        placeholder_index(without_page, "page")


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Четыре утверждения раздела границы стоят под узлом, а не в прозе."""
    doc = __doc__ or ""
    _, _, halves = doc.partition("ДВЕ ПОЛОВИНЫ")
    assert "ЖИВЫМ прогоном" in halves, "довод про живой прогон исчез"
    assert "nullable" in halves, "довод про None в кортеже исчез"
    assert "ПО ИМЕНИ КОЛОНКИ" in halves, "правило чтения позиции исчезло"

    _, _, boundary = doc.partition("ГРАНИЦА ГЕЙТА")
    assert "не смотрит на сид" in boundary, "слепая зона названа не была"
    assert "08-06" in boundary, "чужой предмет (цепочка выдачи) назван не был"
