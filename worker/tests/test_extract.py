"""retrieve-then-extract: адрес известен ПО ПОСТРОЕНИЮ, и это доказано подменой.

**Что проверяется здесь и что — в бэкенде.** Здесь проверяется ФОРМА прохода и
формы объектов: откуда берётся ``span_id``, что происходит с незаземлённым
значением, во что превращаются русские формы суммы и даты, в каком порядке
поверхность ставит контекст. Сквозной исход («документ загрузили — на полке три
строки») живёт в ``backend/tests/integration/test_agent_document_extraction.py``,
а запрет спрашивать источник у модели — в
``backend/tests/boundary/test_no_citation_is_asked_of_the_model.py``.

**Обстановка берётся из ЗОЛОТОГО НАБОРА, а не из выдуманных строк.**
``backend/tests/eval/golden_pages/markup/*.toml`` несёт и текст страницы, и
разметку трёх полей — то есть и фрагмент, и эталон. Строки, набранные здесь
руками, мерили бы моё представление о русском договоре.

ГРАНИЦА НАБОРА НАЗВАНА ЧИСЛОМ, А НЕ ОБОЙДЕНА
---------------------------------------------

План называет ЧЕТЫРЕ формы суммы. Золотой набор несёт ДВЕ из них
(``640 000,00`` с разделителями разрядов и ``640000`` слитно, плюс расшифровку
прописью БЕЗ цифр); формы ``1 000 000-00`` в нём нет ни на одной из 54 страниц —
замерено разбором всех файлов разметки. Это не повод писать страницу руками:
``08-RESEARCH § Assumptions Log, A2`` прямо говорит, что перечень форм пришёл из
общего знания домена, а не из замера нашего корпуса. Поэтому формы набора
проверяются НА НАБОРЕ, а форма вне набора — отдельным узлом, который называет
своё происхождение вслух.

**Живой модели ни один узел здесь не требует.** ``stream_fn`` подменяется
заглушкой, возвращающей заранее заданный ответ, — и ровно это делает главное
утверждение плана проверяемым без контура (прецедент ``07-12``: контейнеров по
имени ``corecrm`` на машине ноль).
"""

from __future__ import annotations

import ast
import json
import pathlib
import tomllib
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient

from corecrm_worker.admission import AGENT_RUN, ASK, Admission, SlotLedger
from corecrm_worker.config import ACTIVE_CHUNKER_VERSION
from corecrm_worker.corpus import DOCUMENT_KIND, TENANT_SCOPE, DocumentSpan, document_spans
from corecrm_worker.extract import (
    FIELD_DESCRIPTIONS,
    FIELD_KEYS,
    FIELD_KINDS,
    FIELD_QUERIES,
    TOP_K,
    Outcome,
    Result,
    extract_with_provenance,
)
from corecrm_worker.http import EXTRACT_PATH, build_app

REPO: Final = pathlib.Path(__file__).resolve().parents[2]
GOLDEN: Final = REPO / "backend" / "tests" / "eval" / "golden_pages"
MARKUP: Final = GOLDEN / "markup"
MEASUREMENT: Final = REPO / "backend" / "tests" / "eval" / "parse_measurement.toml"
MODULE: Final = REPO / "worker" / "src" / "corecrm_worker" / "extract.py"

TENANT: Final = "11111111-1111-4111-8111-111111111111"
CLIENT: Final = "22222222-2222-4222-8222-222222222222"
INTERACTION: Final = "33333333-3333-4333-8333-333333333333"

#: Ключ продукта → ключ РАЗМЕТКИ золотого набора.
#:
#: Два словаря имён существуют потому, что набор собран планом ``08-01``, а
#: реестр полей — планом ``08-08``, и переименовывать разметку задним числом
#: значило бы переписать эталон под реализацию. Перевод живёт ЗДЕСЬ, в приборе,
#: и никуда больше не уезжает: в продукте ключ ровно один.
MARKUP_KEY: Final[Mapping[str, str]] = {
    "contract_amount": "amount",
    "contract_deadline": "term",
    "contract_parties": "parties",
}


# ---------------------------------------------------------------------------
# Обстановка из золотого набора
# ---------------------------------------------------------------------------
def _markup(page_id: str) -> dict[str, Any]:
    return tomllib.loads((MARKUP / f"{page_id}.toml").read_text("utf-8"))


def _pages_with_fields() -> list[str]:
    """Идентификаторы страниц набора, у которых размечены поля."""
    found = []
    for path in sorted(MARKUP.glob("*.toml")):
        if "fields" in tomllib.loads(path.read_text("utf-8")):
            found.append(path.stem)
    return found


def _spans_of(page_id: str, *, page: int = 1) -> tuple[DocumentSpan, ...]:
    """Фрагменты страницы набора в порядке чтения.

    Один блок — один фрагмент. Это не воспроизведение нарезки (её предмет —
    ``test_parse_quality``), а обстановка: заземление работает с ТЕКСТОМ
    фрагмента, и блок разметки есть ровно тот текст, который человек увидит по
    ссылке.
    """
    mark = _markup(page_id)
    return tuple(
        DocumentSpan(
            ref_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{page_id}/{block['id']}")),
            page=page,
            quote=str(block["text"]),
            text=str(block["text"]),
        )
        for block in mark["block"]
    )


def _span_of_field(page_id: str, field_key: str) -> DocumentSpan:
    """Фрагмент, в котором разметка набора обещает значение поля."""
    mark = _markup(page_id)
    block_id = mark["fields"][MARKUP_KEY[field_key]]["block"]
    wanted = next(block for block in mark["block"] if block["id"] == block_id)
    return next(span for span in _spans_of(page_id) if span.quote == wanted["text"])


def _golden_value(page_id: str, field_key: str) -> str:
    return str(_markup(page_id)["fields"][MARKUP_KEY[field_key]]["quote"])


def _in_order(*spans: DocumentSpan) -> Callable[[str, int], list[dict[str, Any]]]:
    """Ретривал, ПОРЯДОК которого задаёт узел, а не BM25.

    Порядок здесь — предмет утверждения, а не деталь: он определяет, какой
    фрагмент модель увидит первым, то есть чей адрес станет ответом. Настоящий
    BM25 проверяется на живом store в узле поверхности; здесь нужен порядок,
    который можно назвать.
    """

    def retrieve(_question: str, top_k: int) -> list[dict[str, Any]]:
        return [{"ref_id": span.ref_id} for span in spans[:top_k]]

    return retrieve


def _model_says(answer: str | None) -> Callable[..., Iterator[str]]:
    """Заглушка потока генерации: отвечает заранее заданным значением.

    Форма — та же, что у ``make_stream_fn``: ``(system, context, question,
    max_tokens) -> Iterable[str]``, и отдаёт она ровно то, что отдала бы модель,
    — сырой JSON, который разбирает ``extract_fields`` движка. Подделывать
    РАЗБОР (возвращать готовый словарь) значило бы вынуть из-под узла тот самый
    шов, ради которого движок и вызывается.

    ``None`` — ответ «в этом фрагменте поля нет», то есть штатное ``null``
    контракта извлечения, а не отказ.
    """

    def stream(_system: str, _context: str, _question: str, _max_tokens: int) -> Iterator[str]:
        yield json.dumps({key: answer for key in FIELD_KEYS}, ensure_ascii=False)

    return stream


# ---------------------------------------------------------------------------
# 1. Адрес берётся у скормленного фрагмента, а не ищется
# ---------------------------------------------------------------------------
def test_the_address_is_the_fragment_that_was_fed_and_not_the_first_occurrence() -> None:
    """ПОДМЕНА: два фрагмента с ОДНИМ значением, модели скормлен второй по документу.

    Это главный узел плана, и без такой обстановки он доказывает не то: при
    единственном вхождении значения «взять адрес у попадания» и «найти значение
    в тексте документа» дают ОДИН И ТОТ ЖЕ ответ, и обе реализации зелены.

    Обстановка построена так, что ответы расходятся:

    * фрагмент ``B`` стоит ПЕРВЫМ в порядке документа и несёт ту же сумму —
      поиск по тексту вернул бы его;
    * фрагмент ``A`` стоит первым в порядке РЕЛЕВАНТНОСТИ — его и скормили
      модели, его адрес и обязан приехать.

    Проба срывом (``span_id=hit["ref_id"]`` заменён поиском значения по тексту
    документа) обязана покрасить именно этот узел. Запись прогона — в SUMMARY.
    """
    page_id = "table-pdf-01-p1"
    fed = _span_of_field(page_id, "contract_amount")
    same_value_elsewhere = DocumentSpan(
        ref_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{page_id}/planted")),
        page=1,
        # Та же сумма, ДРУГОЙ фрагмент: в договоре цена повторяется в акте,
        # в спецификации и в графике платежей — это норма жанра, а не редкость.
        quote="Акт сдачи-приёмки на сумму 2 480 000,00 руб. подписан сторонами.",
        text="Акт сдачи-приёмки на сумму 2 480 000,00 руб. подписан сторонами.",
    )

    result = extract_with_provenance(
        # Порядок ДОКУМЕНТА: подсаженный фрагмент первый.
        (same_value_elsewhere, fed),
        "contract_amount",
        # Порядок РЕЛЕВАНТНОСТИ: скормленный фрагмент первый.
        retrieve=_in_order(fed, same_value_elsewhere),
        stream_fn=_model_says("2480000.00"),
    )

    assert result.extracted is not None, result.outcome
    assert result.extracted.span_id == fed.ref_id, (
        "адрес приехал не от того фрагмента, который видела модель: "
        f"{result.extracted.span_id} вместо {fed.ref_id}. Значит он ИЩЕТСЯ, "
        "а не берётся у попадания — и в договоре найдёт первое вхождение"
    )
    assert result.extracted.span_id != same_value_elsewhere.ref_id


def test_the_module_assigns_the_address_from_the_hit_and_the_source_says_so() -> None:
    """Присвоение адреса из ``hit`` утверждается РАЗБОРОМ, а не поведением.

    Узел выше зелен и у реализации, которая ищет значение по тексту и случайно
    находит правильный фрагмент первым. Разбор исходника отвечает на другой
    вопрос — КАКОЙ строкой адрес получен, — и покраснеет он в тот же день, когда
    строку заменят поиском.
    """
    tree = ast.parse(MODULE.read_text("utf-8"))
    sources: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id != "Extracted":
                continue
            for keyword in node.keywords:
                if keyword.arg == "span_id":
                    sources.append(ast.unparse(keyword.value))
    assert sources == ["span.ref_id"], (
        f"адрес извлечённого значения присваивается не от попадания: {sources}. "
        "Пустой список означает, что присвоения нет вовсе — гейт, ловящий только "
        "запрещённое, зелен и на дереве, где извлечения нет"
    )


def test_the_module_never_reads_the_whole_document_into_one_prompt() -> None:
    """Модель видит ТЕКСТ ОДНОГО фрагмента — утверждается разбором вызова.

    Без этого узла форма «retrieve-then-extract» держалась бы на прочтении:
    склейка фрагментов вторым аргументом ``extract_fields`` вернула бы ту же
    пару «значение и адрес», но адрес перестал бы что-либо значить.
    """
    tree = ast.parse(MODULE.read_text("utf-8"))
    fed: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "extract_fields":
            fed.append(ast.unparse(node.args[1]))
    assert fed == ["span.quote"], (
        f"модели скармливают не цитату одного фрагмента: {fed}. Склеенный текст "
        "сделал бы адрес попадания произвольным"
    )


# ---------------------------------------------------------------------------
# 2. Значение без заземления не возвращается ВООБЩЕ
# ---------------------------------------------------------------------------
def test_a_value_the_fragment_does_not_confirm_returns_none_and_not_an_empty_address() -> None:
    """Третьего исхода нет: либо пара, либо ``None`` с причиной.

    Утверждаются ОБЕ половины. Узел на «значение не записано» был бы зелен и у
    реализации, отдающей ``Extracted(value, span_id="")`` — то есть ровно у той,
    ради запрета которой ``D-18`` и написан.
    """
    page_id = "table-pdf-01-p1"
    span = _span_of_field(page_id, "contract_amount")

    result = extract_with_provenance(
        (span,),
        "contract_amount",
        retrieve=_in_order(span),
        # Сумма, которой в этом фрагменте нет: модель «вспомнила» её из соседнего
        # контекста — ровно тот класс промаха, который ловит заземление.
        stream_fn=_model_says("9999999.00"),
    )

    assert result.extracted is None
    assert result.outcome is Outcome.NOT_GROUNDED


def test_the_pair_and_the_outcome_cannot_disagree() -> None:
    """Исход и содержимое — одно утверждение, и расхождение невыразимо.

    Проверка стоит в конструкторе :class:`Result`, а не у вызывающего: «значение
    с причиной not_grounded» разошлось бы с фактом МОЛЧА.
    """
    with pytest.raises(ValueError, match="разошёлся с содержимым"):
        Result(None, Outcome.GROUNDED)


# ---------------------------------------------------------------------------
# 3. Формы русской суммы, даты и стороны — НА НАБОРЕ
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("page_id", _pages_with_fields())
def test_every_amount_of_the_golden_set_is_grounded_in_its_own_fragment(page_id: str) -> None:
    """Сумма каждой размеченной страницы заземляется о СВОЙ фрагмент.

    Обстановка — все тридцать страниц набора, у которых поля размечены. Модель
    отвечает каноничной формой (цифры без пробелов), фрагмент несёт форму с
    разделителями разрядов: сравнение проходит ровно потому, что нормализация
    применяется к ОБЕИМ сторонам.
    """
    span = _span_of_field(page_id, "contract_amount")
    golden = _golden_value(page_id, "contract_amount")
    canonical = format(Decimal(golden.replace(" ", "").replace(" ", "").replace(",", ".")), "f")

    result = extract_with_provenance(
        _spans_of(page_id),
        "contract_amount",
        retrieve=_in_order(span),
        stream_fn=_model_says(canonical),
    )

    assert result.extracted is not None, f"{page_id}: {result.outcome}"
    assert result.extracted.value == canonical
    assert result.extracted.span_id == span.ref_id


def test_the_slitno_form_of_the_golden_set_is_the_same_amount_as_the_grouped_one() -> None:
    """``640000`` и ``640 000,00`` — одна сумма, и обе лежат в ОДНОМ фрагменте.

    Форма учётной системы стоит в том же предложении набора («в учётной системе
    сумма хранится как 640000»), и заземление обязано принять обе: иначе
    зелёным оставалось бы только то написание, которое выбрал генератор набора.
    """
    page_id = "nested-sections-02-p1"
    span = _span_of_field(page_id, "contract_amount")
    assert "640000" in span.quote and "640 000,00" in span.quote, span.quote

    for named in ("640000", "640 000,00", "640000.00"):
        result = extract_with_provenance(
            (span,),
            "contract_amount",
            retrieve=_in_order(span),
            stream_fn=_model_says(named),
        )
        assert result.extracted is not None, f"{named}: {result.outcome}"
        assert Decimal(result.extracted.value) == Decimal("640000")


def test_the_amount_form_the_golden_set_does_not_carry_is_declared_not_invented() -> None:
    """``1 000 000-00`` — форма, которой в наборе НЕТ, и это сказано вслух.

    Замерено разбором всех 54 файлов разметки: дефисного разделителя копеек там
    не встречается ни разу. План называет эту форму среди четырёх
    (``08-RESEARCH § Ловушка 8``), а ``§ Assumptions Log, A2`` признаёт, что
    перечень форм пришёл из общего знания домена, а не из замера нашего корпуса.

    Поэтому узел проверяет НОРМАЛИЗАТОР на строке, происхождение которой названо,
    и НЕ выдаёт её за обстановку набора. Разница существенна: страница,
    дописанная сюда руками, молча стала бы вторым золотым набором.
    """
    planted = DocumentSpan(
        ref_id=str(uuid.uuid4()),
        page=1,
        quote="Цена работ составляет 1 000 000-00 руб., НДС не облагается.",
        text="Цена работ составляет 1 000 000-00 руб., НДС не облагается.",
    )
    assert not any(
        "-00" in tomllib.loads(path.read_text("utf-8")).get("text", "")
        for path in MARKUP.glob("*.toml")
    ), "форма с дефисом появилась в наборе — узел обязан переехать на набор"

    result = extract_with_provenance(
        (planted,),
        "contract_amount",
        retrieve=_in_order(planted),
        stream_fn=_model_says("1000000.00"),
    )
    assert result.extracted is not None, result.outcome
    assert Decimal(result.extracted.value) == Decimal("1000000")


@pytest.mark.parametrize(
    "page_id",
    [
        page
        for page in _pages_with_fields()
        if _markup(page)["fields"]["term"]["term_kind"] == "absolute"
    ],
)
def test_every_absolute_date_of_the_golden_set_is_grounded(page_id: str) -> None:
    """Все три формы даты набора заземляются.

    ``ДД.ММ.ГГГГ`` · «ДД» месяц ГГГГ г. · ДД месяц ГГГГ года — три написания
    одного и того же срока, и побайтовое сравнение приняло бы одно из трёх.
    """
    span = _span_of_field(page_id, "contract_deadline")
    result = extract_with_provenance(
        _spans_of(page_id),
        "contract_deadline",
        retrieve=_in_order(span),
        stream_fn=_model_says(_iso_of(_golden_value(page_id, "contract_deadline"))),
    )
    assert result.extracted is not None, f"{page_id}: {result.outcome}"
    assert result.extracted.value == _iso_of(_golden_value(page_id, "contract_deadline"))


def test_the_golden_set_really_carries_three_different_date_forms() -> None:
    """Обстановка узла выше — ТРИ формы, а не одна, повторённая десять раз.

    Без этого счёта параметризация выглядела бы богатой и мерила бы одно
    написание: набор порождён генератором, и он вправе выбрать одну форму.
    """
    forms = set()
    for page_id in _pages_with_fields():
        mark = _markup(page_id)["fields"]["term"]
        if mark["term_kind"] != "absolute":
            continue
        quote = str(mark["quote"])
        if "«" in quote:
            forms.add("quoted")
        elif "." in quote:
            forms.add("dotted")
        else:
            forms.add("words")
    assert forms == {"dotted", "quoted", "words"}, forms


def test_a_term_that_is_a_rule_and_not_a_date_gives_the_declared_outcome() -> None:
    """«не позднее 30 (тридцати) календарных дней» — ОБЪЯВЛЕННЫЙ исход, не ошибка.

    Ловушка 8, следствие 3: срок в договоре бывает производным, и абсолютной
    даты в источнике нет вовсе. Свернуть это в «не подтвердилось» значило бы
    послать человека искать дату, которой там не написано.
    """
    page_id = "table-pdf-01-p1"
    assert _markup(page_id)["fields"]["term"]["term_kind"] == "derived"
    span = _span_of_field(page_id, "contract_deadline")

    result = extract_with_provenance(
        (span,),
        "contract_deadline",
        retrieve=_in_order(span),
        # Модель честно возвращает null: даты в источнике нет.
        stream_fn=_model_says(None),
    )
    assert result.extracted is None
    assert result.outcome is Outcome.NO_ABSOLUTE_DATE

    # И то же самое, когда модель ВЫЧИСЛИЛА дату из правила: она не подтверждается
    # текстом фрагмента, потому что текст её не содержит.
    guessed = extract_with_provenance(
        (span,),
        "contract_deadline",
        retrieve=_in_order(span),
        stream_fn=_model_says("2026-04-14"),
    )
    assert guessed.extracted is None
    assert guessed.outcome is Outcome.NO_ABSOLUTE_DATE


@pytest.mark.parametrize("page_id", _pages_with_fields())
def test_every_party_of_the_golden_set_is_grounded_in_its_own_fragment(page_id: str) -> None:
    """Наименование стороны заземляется о фрагмент, где оно НАЗВАНО.

    Псевдонимы сторон («Заказчик») определяются один раз и употребляются везде
    (Ловушка 8, следствие 4) — поэтому адресом обязан стать фрагмент с полным
    наименованием, а не первый, где встретилось слово «Заказчик».
    """
    span = _span_of_field(page_id, "contract_parties")
    golden = _golden_value(page_id, "contract_parties")

    result = extract_with_provenance(
        _spans_of(page_id),
        "contract_parties",
        retrieve=_in_order(span),
        stream_fn=_model_says(golden),
    )
    assert result.extracted is not None, f"{page_id}: {result.outcome}"
    assert result.extracted.value == golden
    assert result.extracted.span_id == span.ref_id


def test_the_party_survives_a_change_of_quote_marks_and_of_case() -> None:
    """``ООО "Приморская Энергосеть"`` и ``ООО «Приморская Энергосеть»`` — одна организация.

    Побайтовое сравнение ответило бы «не подтверждается» на разницу кавычек,
    которую человек не видит вовсе, — то есть измеряло бы клавиатуру.
    """
    page_id = "table-pdf-01-p1"
    span = _span_of_field(page_id, "contract_parties")
    golden = _golden_value(page_id, "contract_parties")

    for named in (golden.replace("«", '"').replace("»", '"'), golden.upper(), f"  {golden}  "):
        result = extract_with_provenance(
            (span,),
            "contract_parties",
            retrieve=_in_order(span),
            stream_fn=_model_says(named),
        )
        assert result.extracted is not None, f"{named!r}: {result.outcome}"


def test_a_model_that_names_nothing_at_all_is_not_the_same_as_a_model_that_missed() -> None:
    """Три причины отказа различимы, иначе «не записано» лечится наугад (``T-08-10-05``)."""
    span = _span_of_field("table-pdf-01-p1", "contract_amount")
    silent = extract_with_provenance(
        (span,), "contract_amount", retrieve=_in_order(span), stream_fn=_model_says(None)
    )
    assert silent.outcome is Outcome.NOTHING_NAMED
    assert silent.extracted is None


# ---------------------------------------------------------------------------
# 4. Узел-свидетель Ловушки 9: модель называет пункт — и он никуда не едет
# ---------------------------------------------------------------------------
def test_a_model_that_names_a_clause_number_does_not_move_the_address() -> None:
    """Буквальное воспроизведение измеренного дефекта движка (2026-08-03).

    Обстановка: модель возвращает значение И «пункт 2», а взято значение из
    фрагмента, чей номер пункта — 4. Замер движка говорит, что именно так эта
    модель и промахивается: «their wording came from clauses 4, 10, 5 and 9 —
    every citation wrong».

    Утверждаются ДВЕ вещи. Первая: записанный адрес принадлежит СКОРМЛЕННОМУ
    фрагменту. Вторая: строка «пункт 2» не попала никуда — ни в значение, ни в
    адрес. Первая без второй оставила бы номер пункта в значении, и человек
    прочитал бы его как часть суммы.
    """
    page_id = "table-pdf-01-p1"
    span = _span_of_field(page_id, "contract_amount")
    assert span.quote.startswith("Цена работ"), span.quote

    result = extract_with_provenance(
        _spans_of(page_id),
        "contract_amount",
        retrieve=_in_order(span),
        stream_fn=_model_says("2480000.00 (пункт 2)"),
    )

    assert result.extracted is not None, result.outcome
    assert result.extracted.span_id == span.ref_id
    assert "пункт" not in result.extracted.value
    assert "2)" not in result.extracted.value
    assert result.extracted.value == "2480000.00"


# ---------------------------------------------------------------------------
# 5. Числа и перечни, объявленные дважды
# ---------------------------------------------------------------------------
def test_the_top_k_of_the_module_is_the_one_the_measurement_was_taken_with() -> None:
    """``TOP_K`` равен тому, которым снят замер ``08-02``, а не круглому числу.

    Число, выбранное здесь иначе, сделало бы измеренную долю попадания
    (``chunking.*.top_k_hit_document_scope``) утверждением про другой прибор.
    """
    chunking = tomllib.loads(MEASUREMENT.read_text("utf-8"))["chunking"]
    assert chunking["paragraph"]["top_k"] == TOP_K
    assert chunking["clausal"]["top_k"] == TOP_K


def test_the_measured_share_is_explained_by_the_pages_without_a_text_layer() -> None:
    """0.7333 меряет отсутствие текстового слоя у «до»-конвейера, а не retrieval.

    Разведка прочитала это число как «примерно каждая четвёртая обстановка
    законно не даёт попадания». Счёт говорит другое, и счёт воспроизводится
    здесь: полей размечено 90, из них 24 приходятся на восемь страниц классов
    ``scan_no_text_layer``/``stamp_over_text``, у которых ИСТОЧНИК СТРАНИЦЫ того
    замера (движковый ``extract``) не отдаёт текста вовсе. 66/90 = 0.7333
    ровно — и это не совпадение, а объяснение.

    Узел существует затем, чтобы число не читали как свойство нарезки: обе
    нарезки дали ОДНУ И ТУ ЖЕ долю, что для двух разных нарезок само по себе
    было бы удивительно.
    """
    chunking = tomllib.loads(MEASUREMENT.read_text("utf-8"))["chunking"]
    asked = chunking["paragraph"]["top_k_asked_document_scope"]
    share = chunking["paragraph"]["top_k_hit_document_scope"]

    blind = [
        page_id
        for page_id in _pages_with_fields()
        if _markup(page_id)["difficulty"] in {"scan_no_text_layer", "stamp_over_text"}
    ]
    assert asked == len(_pages_with_fields()) * len(FIELD_KEYS) == 90
    assert len(blind) * len(FIELD_KEYS) == 24
    assert round((asked - len(blind) * len(FIELD_KEYS)) / asked, 4) == share
    assert chunking["clausal"]["top_k_hit_document_scope"] == share, (
        "две нарезки разошлись — значит число всё-таки про нарезку, и объяснение выше неверно"
    )


def test_the_three_dictionaries_of_the_module_cover_exactly_the_declared_keys() -> None:
    """Запрос, описание и вид значения есть у КАЖДОГО ключа и только у него.

    Ключ без запроса дал бы ``KeyError`` на первом же ходе агента; ключ без вида
    значения — заземление, которого нет.
    """
    assert set(FIELD_QUERIES) == set(FIELD_KEYS)
    assert set(FIELD_DESCRIPTIONS) == set(FIELD_KEYS)
    assert set(FIELD_KINDS) == set(FIELD_KEYS)
    assert set(FIELD_KINDS.values()) == {"money", "date", "text"}


def test_the_module_reaches_the_engine_only_through_the_contract() -> None:
    """Ни одного ``from service...``: движок зовётся через контракт воркера.

    Тот же довод, что у ``test_engine_contract``: вторая точка импорта делает
    контракт-тест неспособным ответить на вопрос «движок ещё той же формы?».
    """
    source = MODULE.read_text("utf-8")
    # Разбор, а не поиск подстроки: имя ``service/structure.py`` стоит в
    # докстроке модуля ЦИТАТОЙ замера, и узел на подстроке покраснел бы о
    # собственное пояснение (Pitfall 5, наступавший в этом проекте четырежды за
    # один план).
    tree = ast.parse(source)
    modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    stray = sorted(
        module
        for module in modules
        if module.split(".")[0] in {"service", "llama_cpp", "fastembed", "ramcrusher"}
    )
    assert stray == [], f"модуль ходит в движок мимо контракта: {stray}"
    assert "corecrm_worker.engine_contract" in modules, (
        "модуль перестал ходить в движок вовсе — узел, ловящий только "
        "запрещённое, зелен и на дереве, где извлечения нет"
    )


# ---------------------------------------------------------------------------
# 6. Поверхность: контекст ДО запросов, громкий отказ, слот допуска
# ---------------------------------------------------------------------------
class _FakeConn:
    """Соединение-подделка: пишет запросы, отдаёт заготовленные строки.

    Форма — ``test_corpus._FakeConn`` дословно, и оговорка та же: про политики
    она не знает ничего, поэтому утверждений вида «чужого не видно» здесь нет.
    Живая RLS — предмет узла бэкенда.
    """

    def __init__(self, *, spans: Sequence[tuple[Any, ...]], survives: bool = True) -> None:
        self.spans = list(spans)
        self.survives = survives
        self.calls: list[tuple[str, Any]] = []
        self.guc: dict[str, str] = {}
        self._rows: list[tuple[Any, ...]] = []
        self._one: tuple[Any, ...] | None = None

    def execute(self, query: str, params: Any = None, /) -> _FakeConn:
        normalized = " ".join(query.split())
        self.calls.append((normalized, params))
        if normalized.startswith("select set_config('app.tenant_id'"):
            self.guc["app.tenant_id"] = str(params[0])
        elif normalized.startswith("select set_config('app.visibility_scope'"):
            self.guc["app.visibility_scope"] = str(params[0])
        elif normalized.startswith("select current_setting"):
            self._one = (
                (self.guc.get("app.tenant_id", ""), self.guc.get("app.visibility_scope", ""))
                if self.survives
                else ("", "")
            )
        elif "from public.content_span" in normalized:
            self._rows = list(self.spans)
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._one


def test_the_reader_puts_both_settings_before_it_asks_for_a_single_span() -> None:
    """Порядок: контекст → живость контура → режим видимости → обратное чтение → запрос.

    Порядок и есть предмет: запрос, выполненный до постановки, отдаёт ПУСТО при
    полностью зелёном прогоне — политика ``0008`` спросит ``app.can_see`` с
    актором, которого у воркера нет.
    """
    conn = _FakeConn(spans=[(uuid.uuid4(), 3, "Цена работ", "Цена работ")])
    spans = document_spans(conn, tenant_id=TENANT, client_id=CLIENT, source_id=INTERACTION)

    order = [call[0].split(" from ")[0][:40] for call in conn.calls]
    assert order[0].startswith("select set_config('app.tenant_id'")
    # Живость контура — вторым запросом, сразу за тенантом (ревизия 0054, D-12.1-21).
    assert order[1].startswith("select app.assert_contour_alive")
    assert order[2].startswith("select set_config('app.visibility_scope'")
    assert order[3].startswith("select current_setting")
    assert "from public.content_span" in conn.calls[4][0]
    assert conn.guc["app.visibility_scope"] == TENANT_SCOPE
    assert spans[0].page == 3


def test_the_reader_asks_for_the_document_and_only_for_it() -> None:
    """Четыре предиката запроса — в тексте, а не в ответе.

    Узел на результате подделке не по силам и мерил бы подделку. Предикат,
    вычеркнутый из текста, здесь виден; ``source_id`` среди них несущий — без
    него поле «Сумма договора» заземлилось бы о сумму из письма.
    """
    conn = _FakeConn(spans=[])
    document_spans(conn, tenant_id=TENANT, client_id=CLIENT, source_id=INTERACTION)
    query, params = conn.calls[4]

    assert "s.source_id = %s" in query
    assert f"s.source_kind = '{DOCUMENT_KIND}'" in query
    assert "s.record_class = 'observed'" in query
    assert "s.page is not null" in query
    assert params == (TENANT, CLIENT, INTERACTION, ACTIVE_CHUNKER_VERSION)


def test_the_reader_refuses_loudly_when_the_context_did_not_survive() -> None:
    """Тихий отказ здесь выглядит как «документ разобран, а фрагментов нет».

    То есть как пустая полка при зелёном прогоне — худший из отказов. Поэтому
    обратное чтение стоит МЕЖДУ постановкой и запросом, а не после.
    """
    conn = _FakeConn(spans=[(uuid.uuid4(), 1, "q", "t")], survives=False)
    with pytest.raises(RuntimeError, match="контекст чтения корпуса не пережил"):
        document_spans(conn, tenant_id=TENANT, client_id=CLIENT, source_id=INTERACTION)
    assert not any("from public.content_span" in call[0] for call in conn.calls), (
        "запрос выполнен ПОСЛЕ несостоявшегося контекста — отказ опоздал"
    )


def _client(
    *, spans: Sequence[tuple[Any, ...]], answer: str | None, admission: Admission | None = None
) -> TestClient:
    conn = _FakeConn(spans=spans)

    class _Ctx:
        def __enter__(self) -> _FakeConn:
            return conn

        def __exit__(self, *_: Any) -> bool:
            return False

    return TestClient(
        build_app(
            is_ready=lambda: True,
            open_connection=_Ctx,
            generation_fn=_model_says(answer),
            admission=admission,
        )
    )


def test_the_surface_answers_a_pair_and_never_a_value_alone() -> None:
    """Ручка отдаёт значение, адрес и страницу — либо исход без всех трёх."""
    span_id = uuid.uuid4()
    quote = "Цена работ составляет 2 480 000,00 руб., НДС не облагается."
    with _client(spans=[(span_id, 7, quote, quote)], answer="2480000.00") as client:
        response = client.post(
            EXTRACT_PATH,
            json={
                "tenant_id": TENANT,
                "client_id": CLIENT,
                "interaction_id": INTERACTION,
                "field_key": "contract_amount",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "value": "2480000.00",
        "span_id": str(span_id),
        "page": 7,
        "outcome": Outcome.GROUNDED.value,
    }


def test_the_surface_names_the_reason_when_there_is_no_pair() -> None:
    """Отказ несёт ПРИЧИНУ: «не записано» обязано отличаться от «не пытался»."""
    span_id = uuid.uuid4()
    quote = "Цена работ составляет 2 480 000,00 руб."
    with _client(spans=[(span_id, 1, quote, quote)], answer="9999999.00") as client:
        response = client.post(
            EXTRACT_PATH,
            json={
                "tenant_id": TENANT,
                "client_id": CLIENT,
                "interaction_id": INTERACTION,
                "field_key": "contract_amount",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "value": None,
        "span_id": None,
        "page": None,
        "outcome": Outcome.NOT_GROUNDED.value,
    }


def test_a_field_key_outside_the_declared_set_is_refused_by_form() -> None:
    """Имя вне перечня — отказ формы, а не пустой ответ.

    Пустой был бы неотличим от «в документе этого нет», и ход агента записал бы
    в журнал не ту причину.
    """
    with _client(spans=[], answer=None) as client:
        response = client.post(
            EXTRACT_PATH,
            json={
                "tenant_id": TENANT,
                "client_id": CLIENT,
                "interaction_id": INTERACTION,
                "field_key": "contract_penalty",
            },
        )
    assert response.status_code == 422, response.text


def test_the_extraction_stands_in_the_queue_below_the_human_question() -> None:
    """Слот берётся классом ``agent.run`` (``OPS-08``).

    Извлечение занимает тот же процессор, что вопрос человека. Не встать в
    очередь значило бы съесть время интерактивного ответа ровно тем способом,
    ради запрета которого очередь и написана.
    """
    admission = Admission(ledger=SlotLedger())
    span_id = uuid.uuid4()
    quote = "Цена работ составляет 2 480 000,00 руб."
    with _client(
        spans=[(span_id, 1, quote, quote)], answer="2480000.00", admission=admission
    ) as client:
        client.post(
            EXTRACT_PATH,
            json={
                "tenant_id": TENANT,
                "client_id": CLIENT,
                "interaction_id": INTERACTION,
                "field_key": "contract_amount",
            },
        )
    granted = [grant["cls"] for grant in admission.ledger.snapshot()] if admission.ledger else []
    assert AGENT_RUN in granted, granted
    assert ASK not in granted, (
        "извлечение взяло слот вопроса человека — приоритет объявлен и не применён"
    )


def _iso_of(quote: str) -> str:
    """Эталонная дата разметки в каноничной форме — ДЛЯ ОЖИДАНИЯ узла.

    Своя, крошечная и НАМЕРЕННО не та, что в продукте: прибор, зовущий
    продуктовый нормализатор, сравнивал бы его с самим собой.
    """
    months = (
        "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
    ).split()
    cleaned = quote.replace("«", "").replace("»", "").replace(" г.", "").replace(" года", "")
    if "." in cleaned:
        day, month, year = cleaned.split(".")
        return f"{year}-{int(month):02d}-{int(day):02d}"
    day, month_name, year = cleaned.split()
    return f"{year}-{months.index(month_name) + 1:02d}-{int(day):02d}"
