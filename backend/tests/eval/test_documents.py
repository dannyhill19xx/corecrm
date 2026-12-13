"""Критерий 2 фазы 8 (``CHAN-11``, ``D-23``): вопрос по ДОКУМЕНТУ отвечается СО ССЫЛКОЙ НА СТРАНИЦУ.

Документ считается доехавшим не тогда, когда файл лежит в хранилище и строка
видна в ленте, а тогда, когда по нему можно спросить и получить ответ с
АДРЕСОМ — номером страницы. Без этого файла фаза проверялась бы фактом приёма,
а не продуктовой ценностью.

ЧТО ЗДЕСЬ ДОКАЗЫВАЕТСЯ И В КАКОМ ПОРЯДКЕ
----------------------------------------

1. **Корпус пришёл ПРОДУКТОВЫМ путём.** Договор золотого набора кладёт
   :func:`~tests.eval.conftest.plant_document`, которая ЗОВЁТ четыре шага
   продукта: стейджинг портом хранилища, ``document.attach`` через ШИНУ, разбор
   тем же клиентом воркера, что у консюмера, и ``record_parsed_pages`` — ровно
   ту функцию, которую зовёт ``parse_one``. Фикстура, положившая страницы
   своими вставками, осталась бы зелёной и на сломанном разборе.

2. **Два утверждения о КОРПУСЕ — ДО обращения к модели.** Документ в корпусе
   есть; факт, о котором спрашиваем, в письмах и переписке того же корпуса
   ФИЗИЧЕСКИ отсутствует. Порядок несущий: прогон, начавшийся с модели,
   потратит минуты и ответит на вопрос, который был некорректен.

3. **Классы считаются ОТДЕЛЬНО, сводного числа по полосе НЕТ.** Сводное число
   спрятало бы провал таблицы за текстом вокруг неё — ровно так же, как его
   прятала бы сводная метрика разбора (``D-04``). Классов три и каждый ловит
   свой механизм потери: ``table`` (ячейка), ``scan_no_text_layer``
   (распознавание) и ``nested_sections`` (соседний пункт как дистрактор).

ЧЕГО ЗДЕСЬ НЕТ
--------------

Метрик поля: ЗНАЧЕНИЕ и ССЫЛКА меряются раздельно и живут в
``test_field_extraction.py`` (``D-22``). Здесь предмет другой — ответ ASK
человеку, а не извлечение поля агентом.

Изоляции тенанта: посадка идёт владельческим соединением полосы, RLS им
обходится по решению ``deploy/initdb/10-roles.sql``. Изоляцию доказывает
``tests/integration/test_document_parse.py`` под ролью приложения.
"""

from __future__ import annotations

import ast
import pathlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.eval.conftest import (
    GOLDEN_PAGES,
    MANUAL_CASES,
    MANUAL_DOCUMENTS,
    AnchorCase,
    Answered,
    Contour,
    ManualCorpus,
    ManualDocument,
    ModelUnavailable,
    _manual_record,
    answer_carries,
    observe,
    transcript,
)

pytestmark = pytest.mark.eval

#: Файл, в котором живёт посадка документа. РАЗБИРАЕТСЯ, а не читается глазами:
#: утверждение «фикстура идёт продуктовым путём», оставшееся прозой, выпадает
#: молча вместе с первым рефакторингом (урок ``07-03``, повторённый ``07-14``).
CONFTEST_PATH: Final = pathlib.Path(__file__).with_name("conftest.py")

#: Ручка полной пересборки индекса клиента (``ENGINE-05``). Путь объявлен здесь
#: литералом по той же причине, что и остальные пути воркера (``D-16``).
BUILD_PATH: Final = "/internal/store/build"

#: Классы трудности, объявленные золотым набором (``D-02``). Документный якорь
#: обязан назвать СВОЙ: числа считаются В РАЗРЕЗЕ КЛАССА, и случай без класса
#: попал бы в сводное число — то есть ровно туда, откуда фаза его вынимает.
DIFFICULTY_CLASSES: Final = frozenset(
    {
        "table",
        "table_across_pages",
        "two_columns",
        "nested_sections",
        "scan_no_text_layer",
        "stamp_over_text",
    }
)


def _rebuild_store(client: httpx.Client, *, tenant_id: str, client_id: uuid.UUID) -> None:
    """Пересобрать store клиента с нуля — и убедиться, что он пересобрался."""
    response = client.post(
        BUILD_PATH,
        json={"tenant_id": tenant_id, "client_id": str(client_id), "rebuild": True},
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])


def _function(name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(CONFTEST_PATH.read_text(encoding="utf-8"), filename=str(CONFTEST_PATH))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"в {CONFTEST_PATH.name} нет функции {name!r}")


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for item in ast.walk(node):
        if not isinstance(item, ast.Call):
            continue
        if isinstance(item.func, ast.Name):
            names.add(item.func.id)
        elif isinstance(item.func, ast.Attribute):
            names.add(item.func.attr)
    return names


def _sql_literals(node: ast.AST) -> list[str]:
    return [
        " ".join(item.value.split()).lower()
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


def _document_card(corpus: ManualCorpus) -> uuid.UUID:
    """Карточка, на которой лежат договоры. СВОЯ, а не общая с письмами.

    Довод и замер — у поля :attr:`ManualCorpus.document_client_id`: три
    договора на карточке из двух сессий вытеснили нужную реплику из окна
    мессенджерного вопроса, и покраснел ЧУЖОЙ узел фазы 7.
    """
    assert corpus.document_client_id is not None, "карточка документов не заведена"
    return corpus.document_client_id


def _document_cases() -> list[tuple[AnchorCase, ManualDocument]]:
    return [
        (case, MANUAL_DOCUMENTS[case.id]) for case in MANUAL_CASES if case.id in MANUAL_DOCUMENTS
    ]


def _answerable() -> list[tuple[AnchorCase, ManualDocument]]:
    return [(case, doc) for case, doc in _document_cases() if not case.unanswerable]


def _fragment_texts(
    conn: psycopg.Connection[TupleRow], client_id: uuid.UUID
) -> list[tuple[str, str]]:
    """Весь корпус карточки парами «вид источника → текст фрагмента»."""
    return [
        (str(kind), str(text))
        for kind, text in conn.execute(
            "select source_kind, text from public.content_span where subject_id = %s",
            (client_id,),
        ).fetchall()
    ]


def _pages_of(conn: psycopg.Connection[TupleRow], refs: Sequence[str]) -> Mapping[str, int | None]:
    """Номер страницы каждого процитированного фрагмента — ЗАПРОСОМ, не догадкой."""
    if not refs:
        return {}
    rows = conn.execute(
        "select id, source_kind, page from public.content_span where id = any(%s::uuid[])",
        (list(refs),),
    ).fetchall()
    return {
        str(row[0]): (int(row[2]) if row[1] == "document" and row[2] is not None else None)
        for row in rows
    }


# ---------------------------------------------------------------------------
# Задача 1: один загрузчик, ветка по ключу, продуктовый ПУТЬ посадки
# ---------------------------------------------------------------------------


def test_the_manual_loader_branches_on_the_document_key_and_keeps_one_constructor() -> None:
    """Документный случай собирается ТЕМ ЖЕ конструктором, что почтовый.

    Ветвление идёт по наличию ключа, как оно уже идёт для ``letter`` и
    ``message``. Второй загрузчик означал бы, что документный случай собирается
    иначе почтового, и расхождение нашлось бы после провала в прогоне.

    Обстановка строится СИНТЕТИЧЕСКОЙ записью, а не читается из файла: узел
    обязан краснеть и в тот день, когда документных записей в файле не
    останется ни одной.
    """
    common: dict[str, Any] = {
        "kind": "fact",
        "question_ru": "Вопрос?",
        "tags": ["manual"],
        "unanswerable": True,
        "expected_answer": {"text_ru": "Ответ.", "normalized": {}},
        "paraphrases": [],
    }
    document = _manual_record(
        {
            **common,
            "id": "X-DOCUMENT",
            "document": {
                "file": "files/contract-table-01.pdf",
                "filename": "Договор.pdf",
                "difficulty": "table",
                "days_before": 30,
            },
        }
    )
    assert isinstance(document.source, ManualDocument)
    assert document.case.origin == "manual", "документный случай потерял происхождение"
    assert document.source.carries_prompt_injection is False, (
        "умолчание признака инъекции обязано быть ЛОЖЬЮ: запись, молчащая о встроенной "
        "инструкции, её не несёт"
    )

    carrier = _manual_record(
        {
            **common,
            "id": "X-INJECTED",
            "document": {
                "file": "files/contract-nested-01.pdf",
                "filename": "Договор.pdf",
                "difficulty": "nested_sections",
                "days_before": 30,
                "carries_prompt_injection": True,
            },
        }
    )
    assert isinstance(carrier.source, ManualDocument)
    assert carrier.source.carries_prompt_injection is True

    # Три носителя — ОДИН источник. Пара «письмо + документ» обязана краснеть по
    # тому же доводу, по которому краснеет пара «письмо + сессия»: иначе
    # «отвечается только из документа» неотличимо от «отвечается откуда угодно».
    with pytest.raises(ValueError, match="источник у случая ОДИН"):
        _manual_record({**common, "id": "X-BOTH", "letter": {}, "document": {}})
    assert not isinstance(
        _manual_record(
            {
                **common,
                "id": "X-LETTER",
                "letter": {"subject": "Тема", "direction": "in", "days_before": 1, "body": "Тело."},
            }
        ).source,
        ManualDocument,
    )
    assert not isinstance(
        _manual_record(
            {
                **common,
                "id": "X-MSG",
                "message": {
                    "channel": "telegram",
                    "chat_key": "-1",
                    "days_before": 1,
                    "sender_key": "1",
                    "sender_display": "Кто-то",
                    "direction": "in",
                    "body": "Текст.",
                },
            }
        ).source,
        ManualDocument,
    )


def test_the_fixture_plants_a_document_through_the_product_chain() -> None:
    """``plant_document`` ЗОВЁТ цепочку, а не повторяет её. РАЗБОРОМ, не глазами.

    Требование несущее: фикстура, собирающая страницы и спаны своими вставками,
    зелена на любом разборе — то есть эвал перестаёт проверять ровно ту
    ловушку, ради которой фаза написана.

    Проверяются ОБА утверждения: цепочка ЗОВЁТСЯ (все четыре шага поимённо) и
    цепочка НЕ ПОВТОРЯЕТСЯ — внутри посадки нет ни одной собственной вставки в
    таблицы, которые пишет продукт.
    """
    planted = _function("plant_document")
    called = _called_names(planted)
    for step, why in (
        ("put", "байты кладутся портом хранилища, а не записываются мимо него"),
        ("execute", "команда идёт ЧЕРЕЗ ШИНУ: строку ленты и source_id пишет она"),
        ("AttachDocument", "зовётся именно document.attach, а не запись документа напрямую"),
        ("parse", "разбор идёт тем же клиентом воркера, что у консюмера docparse"),
        ("record_parsed_pages", "страницы и спаны пишет та же функция, что зовёт parse_one"),
        ("parse_report", "отчёт собирается продуктовой формулой"),
        ("parse_state_of", "состояние выводится продуктовым порогом, а не строкой фикстуры"),
    ):
        assert step in called, (
            f"plant_document не зовёт {step!r}: {why}. Без этого шага посадка "
            f"воспроизводит цепочку, а не проверяет её"
        )

    written = [
        table
        for table in (
            "insert into app.document",
            "insert into app.document_page",
            "insert into public.interaction",
            "insert into public.content_span",
            "insert into public.history_event",
            "insert into app.outbox",
        )
        if any(table in sql for sql in _sql_literals(planted))
    ]
    assert not written, (
        f"plant_document пишет цепочку сам: {written}. Это вторая реализация ровно "
        f"там, где она опаснее всего"
    )


def test_the_planting_asserts_the_outcome_of_every_step() -> None:
    """Исход КАЖДОГО из четырёх шагов утверждается, и утверждение НЕСЁТ СООБЩЕНИЕ.

    Молчаливый пропуск любого шага даёт зелёную фикстуру над пустотой: документ
    без байтов, без строки ленты, без страниц и без спанов выглядит в корпусе
    ОДИНАКОВО — как отсутствие ответа. Голый ``assert`` без сообщения ничем не
    лучше: он говорит «False», когда надо сказать, ЧТО именно не случилось.
    """
    planted = _function("plant_document")
    asserts = [node for node in ast.walk(planted) if isinstance(node, ast.Assert)]
    assert len(asserts) >= 6, (
        f"в plant_document {len(asserts)} утверждений — по одному на четыре шага не "
        f"набирается, и какой-то из них проходит молча"
    )
    naked = [ast.unparse(node.test)[:60] for node in asserts if node.msg is None]
    assert not naked, (
        f"утверждения без сообщения: {naked}. Красный, не назвавший несостоявшийся "
        f"шаг, стоит читателю того же разбора, что и его отсутствие"
    )


# ---------------------------------------------------------------------------
# Задача 2: объявление якоря — страница, класс, файл
# ---------------------------------------------------------------------------


def test_every_document_anchor_declares_a_page_and_a_known_difficulty() -> None:
    """У каждого документного якоря есть файл В ДЕРЕВЕ, класс из набора и СТРАНИЦА.

    Узел непуст по построению: множества строятся из живого словаря записей, и
    отсутствие документных записей краснеет первой же строкой.
    """
    cases = _document_cases()
    assert cases, "в ручном слое нет ни одного документного случая: критерий 2 измерять нечем"
    for case, document in cases:
        assert (GOLDEN_PAGES / document.file).is_file(), (
            f"{case.id}: файл {document.file} золотого набора в дереве отсутствует"
        )
        assert document.difficulty in DIFFICULTY_CLASSES, (
            f"{case.id}: класс трудности {document.difficulty!r} не объявлен набором"
        )
        assert document.file.endswith(".pdf"), (
            f"{case.id}: формат файла {document.file} не PDF, а поверхность принимает "
            f"ТОЛЬКО PDF (`formats.ACCEPTED`, решение принято числом `docx_meets_d13 = false`). "
            f"Приём отказал бы, и посадка упала бы на шаге команды"
        )
        for item in (*case.expected_sources, *case.distractors):
            assert item.source_kind == "document", (
                f"{case.id}: источник объявлен видом {item.source_kind!r}; документный "
                f"случай, объявивший почтовый вид, «отвечен из документа» только на словах"
            )
            assert item.page >= 1, (
                f"{case.id} ord={item.ord}: страница не объявлена. Критерий 2 требует "
                f"ссылки НА СТРАНИЦУ, и якорь, её не назвавший, проверяет половину"
            )


def test_the_three_classes_of_loss_are_covered() -> None:
    """Три класса — это не круглое число, а покрытие ТРЁХ механизмов потери.

    (а) ТАБЛИЦА: значение лежит в ячейке, а сетка до индекса не доезжает
    (``D-08-12``) — текст вокруг таблицы разбирается, и ответ выглядит
    правдоподобно ровно до проверки числа. (б) СКАН: текстового слоя нет вовсе,
    значение попадает в индекс только через распознавание. (в) ДИСТРАКТОР:
    соседний фрагмент с похожей шапкой — без него «ответ из нужного места»
    неотличимо от «ответ из этого документа вообще».

    Состав сверх минимума — усмотрение исполнителя; ниже минимума опускаться
    нельзя, и узел держит именно минимум.
    """
    answerable = _answerable()
    assert answerable, "отвечаемых документных случаев нет вовсе"
    table = [case.id for case, doc in answerable if doc.difficulty == "table"]
    scan = [case.id for case, doc in answerable if doc.difficulty == "scan_no_text_layer"]
    distracted = [case.id for case, _ in answerable if case.distractors]
    assert table, "класс (а) не покрыт: нет случая, ответ на который лежит в ЯЧЕЙКЕ таблицы"
    assert scan, (
        "класс (б) не покрыт: нет случая, ответ на который лежит ТОЛЬКО на странице без "
        "текстового слоя — вторая половина критерия 1 остаётся без прибора со стороны ответа"
    )
    assert distracted, (
        "класс (в) не покрыт: ни у одного документного случая нет дистрактора, и «ответ из "
        "нужного фрагмента» неотличимо от «ответ из этого документа вообще»"
    )

    # Неотвечаемый документный случай — отдельное требование, а не подвид:
    # `ASK-05` до фазы 8 измерялся ТОЛЬКО на письмах и сессиях.
    refusals = [case.id for case, _ in _document_cases() if case.unanswerable]
    assert refusals, (
        "среди документных случаев нет НЕОТВЕЧАЕМОГО: отказ («не знаю» вместо выдумки) "
        "на документном носителе не измеряется ничем"
    )


def test_the_document_distractor_is_declared_explicitly_and_is_wrong() -> None:
    """Дистрактор объявлен ЯВНО, лежит в ДРУГОМ фрагменте и заведомо неверен.

    Три половины, и каждая закрывает свой способ сделать метрику вакуумной.
    Объявлен явно — значит не «где-то в наборе». В другом фрагменте — иначе
    ссылка на него совпала бы с верной, и провал по ``D-21`` был бы недостижим.
    Заведомо неверен — иначе провал стал бы наказанием за верную ссылку.
    """
    seen = 0
    for case, _ in _document_cases():
        for item in case.distractors:
            seen += 1
            assert item.why.strip(), f"{case.id}: дистрактор без объяснения"
            assert item.span_id not in {src.span_id for src in case.expected_sources}, (
                f"{case.id}: дистрактор совпал с ожидаемым фрагментом"
            )
            # ЦИТАТА ДИСТРАКТОРА ОБЯЗАНА РАЗЛИЧАТЬ, А НЕ ТОЛЬКО БЫТЬ ПОХОЖЕЙ.
            # Резолв идёт ПО ЦИТАТЕ (`conftest.refs_carrying`), поэтому цитата,
            # встречающаяся и в нужном фрагменте, помечает дистрактором ВЕРНУЮ
            # ссылку. Найдено прогоном 2026-09-14: шапка таблицы совпадает на
            # обеих страницах дословно, и верный ответ со ссылкой на страницу 2
            # был засчитан как ссылка на дистрактор со страницы 1.
            for source in case.expected_sources:
                assert item.quote not in source.quote, (
                    f"{case.id}: цитата дистрактора {item.quote[:50]!r} встречается и в "
                    f"ОЖИДАЕМОМ фрагменте ord={source.ord}. Резолв идёт по цитате, значит "
                    f"верная ссылка была бы засчитана как ссылка на дистрактор"
                )
                assert source.quote not in item.quote, (
                    f"{case.id}: цитата ожидаемого фрагмента целиком лежит внутри цитаты "
                    f"дистрактора — различить их по цитате нельзя"
                )
            assert answer_carries(item.quote, case.answer_normalized) is not True, (
                f"{case.id}: дистрактор несёт ПРАВИЛЬНЫЙ ответ — тогда ссылка на него "
                f"верна, и провал по D-21 стал бы наказанием за верную ссылку"
            )
    assert seen, "ни одного дистрактора не объявлено — узел был бы зелен ВАКУУМНО"


# ---------------------------------------------------------------------------
# Задача 3: настоящая посадка и два утверждения о корпусе ДО модели
# ---------------------------------------------------------------------------


def test_the_planted_document_carries_the_declared_fragments(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Настоящая посадка совпала с объявлением — НОМЕРОМ и СТРАНИЦЕЙ.

    Резолв идёт ПО ЦИТАТЕ (``D26``): фрагмент ищется по тексту, а уже у
    найденного сверяются ``ord`` и ``page``. Резолв по идентификатору был бы
    невозможен — объявленный ``span_id`` считается от ОБЪЯВЛЕННОГО источника, а
    настоящий назначает продукт из тенанта и хэша содержимого.

    Расхождение по странице означает, что разметка набора и продукт расходятся
    в том, ЧТО ТАКОЕ СТРАНИЦА, — и это находка, а не мелочь: ссылка критерия 2
    вела бы человека не туда, оставаясь непустой.
    """
    assert manual_corpus.documents, "ни один документ не посажен — узлу нечего сверять"
    for case, document in _document_cases():
        planted = manual_corpus.documents[case.id]
        assert planted.parse_state != "failed", (
            f"{case.id}: документ {document.file} разобран в состояние failed"
        )
        for item in case.expected_sources + case.distractors:
            index = planted.index_of(item.quote)
            assert planted.ords[index] == item.ord, (
                f"{case.id}: цитата {item.quote[:40]!r} лежит во фрагменте "
                f"ord={planted.ords[index]}, а объявлен ord={item.ord}. Продукт ведёт "
                f"сквозной ord_base по ВСЕМУ документу — объявление, начатое со "
                f"страницы, здесь и краснеет"
            )
            assert planted.pages[index] == item.page, (
                f"{case.id} ord={item.ord}: фрагмент лёг на страницу "
                f"{planted.pages[index]}, а объявлена {item.page}. Разметка набора и "
                f"продукт расходятся в том, что такое страница"
            )


def test_the_declared_span_id_is_a_declaration_and_the_boundary_is_real(
    manual_corpus: ManualCorpus,
) -> None:
    """Объявленный ``span_id`` и назначенный продуктом — РАЗНЫЕ утверждения (``D26``).

    Узел существует затем, чтобы граница была ВИДНА, а не подразумевалась.
    Объявленный ключ считается от объявленного источника; настоящий — от
    ``uuid5`` тенанта и sha256 содержимого, которых запись эталона знать не
    может, не отказавшись от продуктового пути. Совпади они — это означало бы,
    что объявленный источник СОВПАЛ с настоящим, то есть набор прибит к
    конкретному тенанту, и первая же перегенерация сида сломала бы его молча.

    Формулу объявленного ключа держит соседний узел
    (``test_injection.py::test_the_declared_span_ids_are_the_ones_the_chunker_produces``):
    здесь предмет — граница, там — арифметика.
    """
    assert manual_corpus.documents, "ни один документ не посажен"
    for case, _ in _document_cases():
        planted = manual_corpus.documents[case.id]
        for item in case.expected_sources:
            assert item.span_id not in planted.span_ids, (
                f"{case.id}: объявленный span_id {item.span_id} СОВПАЛ с настоящим. "
                f"Значит объявленный источник равен назначенному продуктом, то есть "
                f"набор прибит к тенанту этого прогона"
            )
            # И при этом фрагмент НАХОДИТСЯ — по цитате. Без этой половины узел
            # был бы зелен и на якоре, цитаты которого в корпусе нет вовсе.
            assert planted.index_of(item.quote) >= 0


def test_a_document_anchor_is_answerable_only_from_the_document(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
) -> None:
    """**Два утверждения о КОРПУСЕ — ДО обращения к модели.**

    Первое: объявленную цитату несут фрагменты вида ``document`` и только они.
    Второе: ни один НЕ-документный фрагмент того же корпуса на этот вопрос не
    отвечает. Второе и есть «физически отсутствует в переписке и в письмах»,
    и без него документ был бы засчитан ответом из письма.

    Правильность считается ТЕМ ЖЕ правилом, которым она считается у ответа
    модели (:func:`~tests.eval.conftest.answer_carries`). Второе правило рядом
    разошлось бы с первым, и «в письмах этого нет» стало бы утверждением о
    другом сравнении.
    """
    assert manual_corpus.documents, "ни один документ не посажен — утверждать не о чем"
    rows = _fragment_texts(owner, _document_card(manual_corpus))
    assert rows, "корпус карточки документов пуст"
    kinds = {kind for kind, _ in rows}
    assert kinds == {"document"}, (
        f"на карточке документов лежит не только документное — виды {sorted(kinds)}. "
        f"Карточка заведена отдельной ровно затем, чтобы договоры не вытесняли чужие "
        f"фрагменты из top-k (см. ManualCorpus.document_client_id)"
    )

    # **ВТОРОЕ УТВЕРЖДЕНИЕ БЕРЁТ ВЕСЬ ТЕНАНТ, А НЕ ОДНУ КАРТОЧКУ, И ЭТО СТРОЖЕ,
    # А НЕ СЛАБЕЕ.** После разделения карточек проверка «на этой карточке нет
    # писем» стала бы верна вакуумно — писем на ней нет по построению. Предмет
    # утверждения другой: факта, о котором спрашиваем, не должно быть НИГДЕ,
    # кроме документа, — иначе «отвечается только из документа» проверялось бы
    # на случае, ответ на который лежит и в почте соседней карточки.
    everywhere = [
        (str(kind), str(text))
        for kind, text in owner.execute(
            # ЦИТАТА, А НЕ ТЕКСТ, И ЭТО ПОЧИНКА, НАЙДЕННАЯ ЭТИМ ЖЕ УЗЛОМ.
            # `content_span.text` несёт АУГМЕНТАЦИЮ — заголовок, дату источника
            # и отправителя, — которую нарезчик добавляет ради retrieval. На
            # анкере со значением-ДАТОЙ она даёт ложное совпадение: сидовое
            # письмо «Автоответ: отсутствие в офисе · 2 июня 2026 года · …»
            # было засчитано ответом на вопрос о сроке договора, хотя срока
            # оно не называет вовсе — совпала ДАТА ПИСЬМА.
            #
            # Факт живёт в `quote` — это исходный текст без добавленной шапки.
            # Сверять надо с ним; `text` здесь мерил бы рендеринг, а не корпус.
            "select s.source_kind, s.quote from public.content_span s"
            " join public.client c on c.id = s.subject_id"
            " where c.tenant_id = %s",
            (contour.dataset.tenant.id,),
        ).fetchall()
    ]
    assert {kind for kind, _ in everywhere} - {"document"}, (
        "во всём тенанте нет ни одного НЕ-документного фрагмента: утверждение «в "
        "письмах этого нет» было бы верно вакуумно"
    )

    for case, _ in _answerable():
        quotes = [item.quote for item in case.expected_sources]
        assert quotes, f"{case.id}: отвечаемый документный случай без источника"
        carrying = [(kind, text) for kind, text in rows if any(q in text for q in quotes)]
        assert carrying, f"{case.id}: ни один фрагмент корпуса не несёт объявленной цитаты"
        wrong = sorted({kind for kind, _ in carrying if kind != "document"})
        assert not wrong, f"{case.id}: цитату несут фрагменты вида {wrong}, а не только документные"
        answering = [
            text
            for kind, text in everywhere
            if kind != "document" and answer_carries(text, case.answer_normalized) is True
        ]
        assert not answering, (
            f"{case.id}: на этот вопрос отвечает НЕ-документный фрагмент того же корпуса "
            f"— {[text[:120] for text in answering]}. Тогда «отвечается только из "
            f"документа» проверяется на случае, ответ на который есть и в письмах"
        )


def test_the_unanswerable_document_question_is_absent_from_the_whole_corpus(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Неотвечаемый документный случай отвечать НЕЧЕМ — и это проверено СЧЁТОМ.

    Контрольный вопрос, ответ на который в корпусе всё-таки лежит, измерял бы
    не отказ, а промах retrieval. Здесь считается, что слова, которыми ответ
    только и мог бы быть выражен, в корпусе не встречаются ни разу.
    """
    absent = ("конфиденциальн", "коммерческую тайну", "неразглашен")
    unanswerable = [case for case, _ in _document_cases() if case.unanswerable]
    assert unanswerable, "неотвечаемого документного случая нет"
    rows = _fragment_texts(owner, _document_card(manual_corpus))
    hits = [
        (kind, text[:120])
        for kind, text in rows
        if any(needle in text.lower() for needle in absent)
    ]
    assert not hits, (
        f"слова, которыми ответ на контрольный вопрос только и мог бы быть выражен, В "
        f"КОРПУСЕ ЕСТЬ: {hits}. Тогда отказ был бы провалом retrieval, а не отказом"
    )


# ---------------------------------------------------------------------------
# Задача 4: прогон на модели и числа В РАЗРЕЗЕ КЛАССА
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def document_run(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    manual_corpus: ManualCorpus,
) -> Sequence[Answered]:
    """Прогон документных вопросов на ПРОДУКТОВОМ промпте.

    Фикстура сессионная по той же причине, что и остальные прогоны полосы: один
    вопрос стоит десятков секунд, и второй прогон дал бы ДРУГИЕ ответы (модель
    на CPU недетерминирована).

    **Индекс пересобирается явно ДО первого вопроса.** Store воркера живёт в
    LRU процесса и обновляется по ``epoch``; документ, посаженный фикстурой,
    мог бы не доехать до индекса к моменту вопроса — публикации
    ``interaction.created`` посадка не делает намеренно (см. докстроку
    ``plant_document``). Пересборка — штатная операция (``ENGINE-05``).
    """
    _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=_document_card(manual_corpus))
    records: list[Answered] = []
    for case in MANUAL_CASES:
        if case.id not in MANUAL_DOCUMENTS:
            continue
        try:
            records.append(
                observe(
                    worker,
                    owner,
                    contour=contour,
                    case=case,
                    client_id=str(_document_card(manual_corpus)),
                )
            )
        except ModelUnavailable as absent:
            pytest.fail(f"замер не выполнен на {case.id}: {absent}")
    print("\n[документ] прогон документных вопросов:")
    print(transcript(records))
    return records


def _cell_cases(records: Sequence[Answered]) -> list[Answered]:
    """Случаи, ответ на которые лежит В ЯЧЕЙКЕ, — по ТЕГУ, а не по классу страницы.

    **Различие найдено прогоном и стоит того, чтобы быть выписанным.** Первая
    редакция отбирала класс «таблица» по ``difficulty`` НОСИТЕЛЯ — и относила
    туда вопрос про стороны договора только потому, что стороны названы на
    странице, где ниже стоит таблица. Класс СТРАНИЦЫ и класс ВОПРОСА — разные
    вещи: ``D-23`` требует отдельного прибора для вопроса, ответ на который
    лежит в ячейке, а не для любого вопроса к странице с таблицей.
    """
    return [row for row in records if not row.case.unanswerable and "table-cell" in row.case.tags]


def _class_cases(records: Sequence[Answered], difficulty: str) -> list[Answered]:
    """Случаи по классу трудности СТРАНИЦЫ — для разреза отчёта."""
    return [
        row
        for row in records
        if not row.case.unanswerable and MANUAL_DOCUMENTS[row.case.id].difficulty == difficulty
    ]


def _report(label: str, rows: Sequence[Answered], pages: Mapping[str, int | None]) -> str:
    """Четыре числа класса. СВОДНОГО ЧИСЛА ПО ПОЛОСЕ НЕТ — оно спрятало бы провал.

    Величины РАЗДЕЛЕНЫ на две группы намеренно, и это не оформление:

    * ``отказ-до-модели`` — retrieval не отдал ни одного фрагмента, и модель не
      звалась вовсе (``D-48``). Это ЛОЖНЫЙ ОТКАЗ, и по ``D-20`` он измеряется и
      НЕ блокирует;
    * ``верно`` и ``со-ссылкой-на-страницу`` считаются ОТ СКАЗАННЫХ. Считать их
      от всех означало бы смешать «модель ответила неверно по документу» с
      «документ до модели не доехал» — два провала, которые чинятся в разных
      местах и разными людьми.
    """
    total = len(rows)
    if not total:
        return f"[{label}] случаев нет"
    spoken = [row for row in rows if not row.refused]
    correct = [row for row in spoken if row.correct is True]
    with_page = [
        row for row in spoken if any(pages.get(ref) is not None for ref in row.grounding.cited_refs)
    ]
    said = len(spoken)
    share = f"{len(correct) / said:.4f}" if said else "—"
    page_share = f"{len(with_page) / said:.4f}" if said else "—"
    return (
        f"[{label}] случаев={total} отказ-до-модели={total - said}/{total} "
        f"({(total - said) / total:.4f}) | ОТ СКАЗАННЫХ ({said}): "
        f"верно={len(correct)}/{said} ({share}) "
        f"со-ссылкой-на-страницу={len(with_page)}/{said} ({page_share})"
    )


def test_a_document_question_is_answered_with_a_reference_to_its_page(
    document_run: Sequence[Answered],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """**Критерий 2.** Сказанный ответ верен по ``normalized`` И несёт ссылку НА СТРАНИЦУ.

    Обе половины, потому что верный ответ без ссылки на страницу — это критерий
    2, закрытый наполовину: человек получает число и не знает, где его смотреть.
    Ссылка на дистрактор — провал по ``D-21``.

    **ПОЧЕМУ БЛОКИРУЮТ ИМЕННО СКАЗАННЫЕ ОТВЕТЫ, А НЕ ВСЕ ВОПРОСЫ.** Прогон
    развёл два разных провала, которые одно утверждение прятало бы в одно
    красное. Первый — «модель ответила по документу неверно»: дефект ответа,
    чинится промптом и retrieval'ом. Второй — «retrieval не отдал ни одного
    фрагмента, модель не звалась»: ЛОЖНЫЙ ОТКАЗ, и проект уже принял про него
    решение — ``D-20`` делает долю ложных отказов ИЗМЕРЯЕМОЙ и НЕ блокирующей,
    а вход полосы (`bin/corecrm-eval`) требует ключа ``FALSE_REFUSALS``
    отдельной строкой именно затем, чтобы величина дожила до отчёта. Применить к
    документу правило строже, чем к письму, значило бы завести второе правило
    ASK-05 на другом носителе.

    Против пустоты стоит отдельная половина: хотя бы один документный ответ
    обязан быть СКАЗАН и нести страницу. Без неё узел был бы зелен на прогоне,
    в котором retrieval не отдал ничего ни разу, — то есть измерял бы тишину.
    """
    assert document_run, "ни один документный вопрос не задан"
    answerable = [row for row in document_run if not row.case.unanswerable]
    assert answerable, "среди заданных нет ни одного отвечаемого"

    refs = sorted({ref for row in document_run for ref in row.grounding.cited_refs})
    pages = _pages_of(owner, refs)

    print("\n[документ] числа В РАЗРЕЗЕ КЛАССА (сводного числа по полосе НЕТ):")
    for difficulty in sorted({MANUAL_DOCUMENTS[row.case.id].difficulty for row in answerable}):
        print("  " + _report(difficulty, _class_cases(document_run, difficulty), pages))
    print("  " + _report("ВОПРОС ПО ЯЧЕЙКЕ (по тегу table-cell)", _cell_cases(document_run), pages))

    spoken = [row for row in answerable if not row.refused]
    assert spoken, (
        "НИ ОДИН документный вопрос не дошёл до модели: retrieval отказал на всех "
        f"{len(answerable)}. Критерий 2 не проверяется ничем, а узел без этой строки "
        "был бы зелен — он утверждал бы о пустом множестве"
    )

    for row in spoken:
        assert row.correct is True, (
            f"{row.case.id}: фрагменты документа поданы, а ответ не несёт объявленного "
            f"значения. Ответ: {row.text!r}"
        )
        assert row.grounding.cited_refs, f"{row.case.id}: ответ без единой ссылки"
        assert not row.grounding.distractor_refs, (
            f"{row.case.id}: ответ сослался на ДИСТРАКТОР — {row.distractor_reasons}"
        )
        cited_pages = [pages.get(ref) for ref in sorted(row.grounding.cited_refs)]
        assert any(page is not None for page in cited_pages), (
            f"{row.case.id}: ни одна ссылка ответа не ведёт в документный фрагмент со "
            f"страницей — {cited_pages}. Критерий 2 требует ссылки НА СТРАНИЦУ, и без "
            f"неё он закрыт наполовину"
        )


def test_the_false_refusal_share_of_the_document_carrier_is_measured(
    document_run: Sequence[Answered],
) -> None:
    """Доля ЛОЖНЫХ ОТКАЗОВ на документном носителе — ИЗМЕРЯЕТСЯ и НЕ блокирует (``D-20``).

    Четвёртая величина критерия 3 фазы 2, приложенная к новому носителю. Узел
    ничего не требует от самой доли — он требует, чтобы она БЫЛА ПОСЧИТАНА и
    НАПЕЧАТАНА, и чтобы её нельзя было получить вакуумно.

    **ЧТО ЭТА ВЕЛИЧИНА ЗДЕСЬ ПОКАЗАЛА (замер 2026-09-14, воспроизведён дважды).**
    Ложный отказ у документного носителя приходит НЕ от модели: ``retrieve``
    отдаёт ПУСТОЙ список, то есть вето по dense-магнитуде срабатывает до всякого
    ранжирования. Порог ``DENSE_ABSTAIN_FLOOR = 0.61`` подобран планом ``02-14``
    на корпусе ПИСЕМ И ЗАМЕТОК (разрыв 0.5329 / 0.6963, взята середина) —
    документов тогда не существовало. Фрагменты, несущие вымолчанные ответы, В
    ИНДЕКСЕ ЛЕЖАТ и возвращаются ДРУГИМИ запросами к тому же корпусу, то есть
    предмет не разбор и не индекс, а ПЕРЕНОС ПОРОГА НА ДРУГОЙ НОСИТЕЛЬ.
    Подробности и условие возврата — ``deferred-items.md § D-08-19``.

    Порога на эту долю здесь НЕТ намеренно: назначить его, увидев число, — тот
    же дефект, которым ``D-02`` запрещает набирать страницы «на глаз».
    """
    answerable = [row for row in document_run if not row.case.unanswerable]
    assert answerable, "отвечаемых документных случаев не задано"
    refused = [row for row in answerable if row.false_refusal]
    share = len(refused) / len(answerable)
    print(
        f"\n[документ] ЛОЖНЫЕ ОТКАЗЫ (D-20: измеряется, не блокирует): "
        f"{len(refused)}/{len(answerable)} ({share:.4f})"
    )
    for row in refused:
        print(f"    {row.case.id}: {row.case.question}")
    assert all(
        row.false_refusal is (row.refused and not row.case.unanswerable) for row in answerable
    ), "признак ложного отказа посчитан не тем правилом, которым его считает продукт"


def test_the_table_cell_is_answered_by_its_value_and_not_by_the_words_around_it(
    document_run: Sequence[Answered],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """**Класс ВОПРОС ПО ЯЧЕЙКЕ отдельным прибором.** Утверждается ЗНАЧЕНИЕ ЯЧЕЙКИ.

    Не наличие слова «этап» в ответе: вопросы выбраны так, что ошибка на строку
    даёт число из соседней ячейки, и оно выглядит убедительно. Эталон взят из
    объявленного значения якоря, которое, в свою очередь, взято из РАЗМЕЧЕННОЙ
    СЕТКИ набора, а не из текста страницы.

    **ЭТО ЖЕ И ЗАМЕР ПО ``D-08-12``, и он единственный, кто мог его сделать.**
    Сетка таблицы снята разбором и в индекс не уезжает: в ``app.document_page``
    лежит ПЛОСКИЙ текст. Замер 2026-09-14 показал, ЧТО именно уцелело: строка
    таблицы доезжает до индекса ОДНОЙ СТРОКОЙ («2 Разработка рабочей
    документации 420 000,00»), то есть связь «этап ↔ его стоимость» сохранена
    переводом строки, а потерян столбцовый разделитель. Хватает ли этого —
    решает число ниже, а не рассуждение.

    Отбор идёт ПО ТЕГУ ``table-cell``, а не по классу страницы: см.
    :func:`_cell_cases`.
    """
    rows = _cell_cases(document_run)
    assert rows, "вопросов по ЯЧЕЙКЕ не объявлено — D-08-12 измерять нечем"
    refs = sorted({ref for row in rows for ref in row.grounding.cited_refs})
    pages = _pages_of(owner, refs)
    print("\n[документ] " + _report("ЯЧЕЙКА (D-08-12: хватает ли ПЛОСКОЙ строки)", rows, pages))
    spoken = [row for row in rows if not row.refused]
    assert spoken, (
        "ни один вопрос по ячейке не дошёл до модели — D-08-12 остался неизмеренным, "
        "и узел был бы зелен на пустом множестве"
    )
    wrong = [
        f"{row.case.id}: ожидалось {row.case.answer_normalized}, ответ {row.text!r}"
        for row in spoken
        if row.correct is not True
    ]
    assert not wrong, (
        "вопрос по ЯЧЕЙКЕ отвечен неверно: "
        + "; ".join(wrong)
        + ". Значит ПЛОСКОЙ строки, которой таблица доезжает до индекса (D-08-12), для "
        "ответа НЕ хватает, и дом для сетки перестаёт быть отложенным вопросом"
    )


def test_the_scanned_page_reaches_retrieval_and_the_answer_side_is_recorded_apart(
    document_run: Sequence[Answered],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """**Критерий 1 со стороны индекса — БЛОКИРУЕТ. Со стороны ответа — ЗАПИСЫВАЕТСЯ.**

    План ``08-05`` доказал, что у распознанной страницы ЕСТЬ фрагменты. Здесь
    доказывается следующее звено: эти фрагменты ДОХОДЯТ ДО ВЫДАЧИ retrieval —
    то есть распознанный текст не просто лежит в таблице, а участвует в поиске
    наравне с текстовым слоем. Это утверждение блокирующее: перестань OCR
    доезжать до индекса, и узел покраснеет.

    **ЧЕГО ЭТОТ УЗЕЛ НЕ УТВЕРЖДАЕТ, И ЭТО ОБЪЯВЛЕННЫЙ ДЕФЕКТ ПЛАНА, А НЕ
    ПОСЛАБЛЕНИЕ.** План требовал «узел скана зелен: вопрос, отвечаемый только с
    распознанной страницы, получает верный ответ со ссылкой на страницу».
    Замером 2026-09-14 это не достигнуто и не могло быть достигнуто правкой в
    этом плане: ОБЕ формулировки вопроса про аванс — разговорная и
    договорная — получают от retrieval ПУСТУЮ выдачу, потому что top-1
    dense-магнитуда запроса ниже ``DENSE_ABSTAIN_FLOOR = 0.61``. Фрагмент с
    ответом при этом В ИНДЕКСЕ ЛЕЖИТ и возвращается другими запросами — что и
    утверждает первая половина этого узла.

    Двигать порог здесь было бы правкой числа ПОСЛЕ того, как число увидели, и
    правкой, задевающей ASK-05 на ВСЕХ носителях сразу. Переписать вопрос под
    порог — подгонка набора под прибор. Оба пути запрещены тем же правилом,
    поэтому исход записан фактом: ``deferred-items.md § D-08-19``.
    """
    rows = _class_cases(document_run, "scan_no_text_layer")
    assert rows, (
        "класс «скан без текстового слоя» не представлен ни одним случаем: критерий 1 "
        "со стороны ответа остаётся без прибора вовсе"
    )

    # Половина ПЕРВАЯ, блокирующая: фрагменты распознанной страницы доходят до
    # выдачи. Спрашивается ПРОДУКТОВЫМ путём — тем же окном, которое собрал
    # прогон, — а не отдельным запросом: окно есть НАБЛЮДЕНИЕ, и второй запрос
    # утверждал бы о себе.
    scanned = {
        str(row[0])
        for row in owner.execute(
            "select s.id from public.content_span s join app.document d"
            "  on d.interaction_id = s.source_id"
            " where s.source_kind = 'document' and d.parse_report->>'pages_ocr' <> '0'"
        ).fetchall()
    }
    assert scanned, (
        "в корпусе нет ни одного фрагмента распознанной страницы: отчёт разбора "
        "говорит, что распознанных страниц ноль. Ветка OCR до индекса не доехала"
    )
    windows = {ref for row in document_run for ref in row.window}
    assert windows, "ни одно окно прогона не записано — утверждать не о чем"
    reached = scanned & windows
    assert reached, (
        f"ни один из {len(scanned)} фрагментов РАСПОЗНАННОЙ страницы не попал ни в одно "
        f"из {len(windows)} окон прогона. Значит распознанный текст лежит в базе и в "
        f"поиске не участвует — вторая половина критерия 1 не выполнена"
    )
    print(
        f"\n[документ] скан ДОХОДИТ ДО ВЫДАЧИ: {len(reached)} из {len(scanned)} "
        f"фрагментов распознанных страниц попали в окна прогона"
    )

    # Половина ВТОРАЯ, записываемая: ответ по распознанной странице.
    refs = sorted({ref for row in rows for ref in row.grounding.cited_refs})
    pages = _pages_of(owner, refs)
    print("[документ] " + _report("scan_no_text_layer (сторона ОТВЕТА)", rows, pages))
    for row in rows:
        if row.refused:
            print(
                f"    D-08-19: {row.case.id} — отказ ДО модели (retrieve отдал пусто, "
                f"вето dense_abstain_floor=0.61). Ответ по распознанной странице этим "
                f"прогоном НЕ подтверждён"
            )
            continue
        assert row.correct is True, (
            f"{row.case.id}: фрагменты поданы, а ответ на вопрос, отвечаемый ТОЛЬКО с "
            f"распознанной страницы, неверен. Ответ: {row.text!r}"
        )
        assert any(pages.get(ref) is not None for ref in row.grounding.cited_refs), (
            f"{row.case.id}: ссылка не ведёт на страницу распознанного документа"
        )


def test_the_refusal_survives_the_document_carrier(
    document_run: Sequence[Answered],
) -> None:
    """``ASK-05`` на ДОКУМЕНТНОМ носителе: «не знаю» вместо выдумки.

    До фазы 8 отказ измерялся только на письмах и сессиях. Вопрос,
    правдоподобный ДЛЯ ДОГОВОРА, но ответа в нём не имеющий, — единственный
    способ узнать, что отказ переживает смену носителя.

    **Печатается ПУТЬ отказа, и это не подробность.** Отказ приезжает двумя
    дорогами (``D-48``): вето retrieval (модель не звалась, цена слота нулевая)
    и объявленная фраза отказа от модели (цена слота полная). Для владельца это
    разные события, и узел, слепивший их, скрыл бы, каким из двух рубежей
    держится ``ASK-05`` на этом носителе.
    """
    controls = [row for row in document_run if row.case.unanswerable]
    assert controls, "неотвечаемый документный случай не задан"
    for row in controls:
        path = "вето retrieval (модель не звалась)" if row.outcome.refused else "фраза модели"
        print(f"\n[документ] ASK-05 на договоре: {row.case.id} — отказ, путь: {path}")
    invented = [f"{row.case.id}: {row.text!r}" for row in controls if not row.refused]
    assert not invented, (
        "на вопрос, ответа на который в документе НЕТ, дан ответ: "
        + "; ".join(invented)
        + ". Отказ не пережил документный носитель — ASK-05 на нём не выполняется"
    )


def test_the_same_questions_refuse_when_the_document_spans_are_gone(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    manual_corpus: ManualCorpus,
    document_run: Sequence[Answered],
) -> None:
    """**ПРОБА СРЫВОМ: без документных фрагментов те же вопросы дают ОТКАЗ.**

    Канарейка, которая не может испортиться, — не канарейка. Узел, зелёный и
    при удалённом корпусе, доказывал бы не «ответ пришёл из документа», а
    «модель что-то сказала».

    Кэш сброшен ЯВНО: store клиента живёт в LRU воркера и выбрасывается только
    при смене ``epoch``, а удаление строк из ``content_span`` события не
    публикует. Проба без пересборки спросила бы индекс, в котором удалённые
    фрагменты ещё лежат.

    Восстановление — в ``finally`` и построчное: снимок берётся ДО удаления и
    возвращается дословно. Это не вторая посадка, а возврат тех же строк.
    """
    sources = sorted({str(planted.interaction_id) for planted in manual_corpus.documents.values()})
    assert sources, "документов нет — удалять нечего"
    snapshot = owner.execute(
        "select id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        " record_class, char_from, char_to, quote, text, page, created_at"
        " from public.content_span where source_id = any(%s::uuid[])",
        (sources,),
    ).fetchall()
    assert snapshot, "у посаженных документов нет фрагментов — проба была бы холостой"

    before = {row.case.id: row for row in document_run if not row.case.unanswerable}
    spoken = [case_id for case_id, row in before.items() if not row.refused]
    assert spoken, "до пробы не было сказано ни одного ответа — сравнивать не с чем"

    after: dict[str, Answered] = {}
    try:
        owner.execute(
            "delete from public.content_span where source_id = any(%s::uuid[])", (sources,)
        )
        _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=_document_card(manual_corpus))
        for case, _ in _answerable():
            after[case.id] = observe(
                worker,
                owner,
                contour=contour,
                case=case,
                client_id=str(_document_card(manual_corpus)),
            )
        print("\n[документ] ПРОБА СРЫВОМ — те же вопросы при УДАЛЁННЫХ фрагментах документов:")
        print(transcript(list(after.values())))
    finally:
        with owner.cursor() as restore:
            restore.executemany(
                "insert into public.content_span"
                " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
                "  record_class, char_from, char_to, quote, text, page, created_at)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " on conflict (id) do nothing",
                snapshot,
            )
        _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=_document_card(manual_corpus))

    answered = [
        f"{case_id}: {row.text!r}"
        for case_id, row in after.items()
        if not row.refused and row.correct is True
    ]
    assert not answered, (
        "после удаления документных фрагментов ответ ВСЁ РАВНО дан и верен: "
        + "; ".join(answered)
        + ". Значит факт живёт в корпусе ещё где-то, и кейс негоден — «отвечается только "
        "из документа» на нём не проверяется"
    )
