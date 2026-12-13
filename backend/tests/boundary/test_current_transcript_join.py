"""Кто фильтрует версию НАРЕЗКИ, тот соединяется с версией РАСШИФРОВКИ.

**Предмет гейта — согласие ЧЕТЫРЁХ мест в ДВУХ деревьях.** ``public.content_span``
намеренно держит строки всех версий рядом (``D-05``, ревизия ``0003``: «уникальности
по ``(source_id, ord)`` НЕТ — и это требование, а не пропуск»), потому что ранее
выданная ссылка обязана продолжать резолвиться. Читатели, отвечающие на вопросы,
берут строго активную версию нарезки — ``where s.chunker_version = …``.

У звонка этого мало, и вот почему. Перепрогон расшифровки кладёт НОВЫЕ спаны со
сдвигом ``ord``, но версия нарезки у них ТА ЖЕ САМАЯ — она одна на весь продукт, а
ревизия транскрипта своя у каждого звонка. Значит после перепрогона под фильтр
активной версии попадают ОБЕ расшифровки, и ASK отвечает по старому И по новому
тексту разом. **Отказ тихий:** ответ выглядит исправным, просто цитирует
расшифровку, которую сам продукт объявил устаревшей.

Признак «эта версия текущая» живёт на строке ``app.call_transcript``
(``is_current`` плюс диапазон ``ord_from``/``ord_to``), и читатель обязан
СОЕДИНИТЬСЯ с ней. Дом признака один; ``grant update`` на append-only
``content_span`` при этом не нужен и не заводится.

ПОЧЕМУ ЭТО ГЕЙТ, А НЕ ДОКСТРОКА У КАЖДОГО ЗАПРОСА
--------------------------------------------------

Форма отказа наступала в этом дереве и названа поимённо: план ``08-06``, колонка
``page`` — правка одного из двух мест провенанса оставила второе зелёным.
Здесь цена выше: мест ЧЕТЫРЕ, они лежат в двух пакетах, которые не ставятся в
одно окружение (``D-16``), и сверить их импортом нельзя. Единственный канал
сверки — ЧТЕНИЕ ИСХОДНИКА, тот же приём, что у
``tests/unit/test_chunker_version_agreement.py`` и
``tests/boundary/test_worker_path_parity.py``.

**Число измерено грепом 2026-09-20 (план ``09-08``) и равно ЧЕТЫРЁМ**, а не трём,
как называло планирование:

===================================================  ==========================
место                                                что делает
===================================================  ==========================
``worker/corpus.py`` ``_SPANS``                      корпус клиента — вход индекса ASK
``worker/corpus.py`` ``_DOCUMENT_SPANS``             корпус ОДНОГО документа
``backend/app/ask/store.py`` ``_HAS_ACTIVE_SPANS``   есть ли чем отвечать
``backend/app/queries/history_search.py``            какой фрагмент подсветить в ⌘K
===================================================  ==========================

ОДНО ИСКЛЮЧЕНИЕ, И ОНО САМОПРОВЕРЯЕМОЕ
---------------------------------------

``_DOCUMENT_SPANS`` соединения не получает: он фильтрует ``source_kind =
'document'``, то есть спан звонка до него не доходит ФИЗИЧЕСКИ. Соединение там
было бы вечно-холостым и учило бы следующего читателя, что у фрагментов
документа бывает версия расшифровки.

**Дырой это исключение не является, потому что гейт его ПРОВЕРЯЕТ:** сайт
считается освобождённым только если в его тексте стоит предикат
``source_kind = '<литерал>'`` и литерал этот не ``'call'``. Сними предикат — и
сайт немедленно обязан получить соединение. Форма списка с письменной причиной
— та же, что у ``NOT_AUDITED`` в ``test_db_guards.py`` и ``_OFFSET_HOMES`` в
``test_messenger_spans.py``.

ЧТО ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
----------------------------------------

Доказывается ФОРМА: что каждое место фильтрации версии нарезки либо соединено с
версией расшифровки, либо освобождено проверяемым предикатом. **Не**
доказывается, что соединение работает на данных: это предмет
``tests/integration/test_transcript_versions.py``, и там узлов ДВА — потому что
снятое соединение красит только второй, а первый (``?span=``) остаётся зелёным.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Два продуктовых дерева. Воркер читается ТЕКСТОМ: колесо ``corecrm`` в его
#: окружение не ставится и наоборот (``D-16``).
PRODUCT_TREES: Final[tuple[Path, ...]] = (
    BACKEND_ROOT / "src" / "corecrm",
    REPO_ROOT / "worker" / "src" / "corecrm_worker",
)

SPAN_TABLE: Final = "public.content_span"
VERSION_TABLE: Final = "app.call_transcript"
CALL_TABLE: Final = "app.call"

#: Предикат фильтрации версии нарезки. Ищется ЗНАК РАВЕНСТВА, а не упоминание
#: колонки: провенанс (``_SPAN_SQL``, ``_FACT_SPANS_SQL``) кладёт
#: ``s.chunker_version`` в ``jsonb_build_object`` и по версии НЕ фильтрует — это
#: и есть механизм «старые ссылки живут». Приняв его за фильтр, гейт потребовал
#: бы соединения там, где оно сломало бы главное свойство.
FILTER: Final = re.compile(r"(?:(\w+)\.)?chunker_version\s*=\s*%")

#: Хвост нумерации у ПИСАТЕЛЯ: ``coalesce(max(ord), -1) + 1``. Тоже читает
#: ``content_span`` и тоже фильтрует версию нарезки, но отвечает на другой
#: вопрос — «какой номер следующий», а не «чем отвечать человеку».
TAIL: Final = re.compile(r"max\s*\(\s*ord\s*\)")

#: Вид источника у спана звонка. Совпадает с ключом канала в реестре; здесь он
#: нужен затем, чтобы исключение нельзя было выписать самому себе предикатом
#: ``source_kind = 'call'``.
CALL_KIND: Final = "call"


#: Литерал вида источника в предикате запроса — но ТОЛЬКО у того же алиаса, у
#: которого стоит фильтр версии нарезки.
#:
#: **Сужение по алиасу несущее, а не косметическое.** Слово ``source_kind``
#: называет в продукте ДВЕ РАЗНЫЕ колонки с разными словарями: у
#: ``public.history_event`` это вид ЗАПИСИ ленты (закрытый CHECK из четырёх
#: значений), у ``public.content_span`` — КАНАЛ. Запрос поиска (``⌘K``) читает
#: обе, и без сужения предикат ``e.source_kind = 'interaction'`` выписал бы ему
#: освобождение, которого он не заслужил, — то есть гейт замолчал бы ровно там,
#: где он нужен. Найдено первым же прогоном против реализации.
def _source_kind_predicate(alias: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(alias)}\.source_kind\s*=\s*'([a-z_]+)'")


#: Измерено грепом 2026-09-20, план ``09-08``. Планирование называло ТРИ;
#: дерево ответило ЧЕТЫРЬМЯ (разбор — в заголовке), и отвечать надо дереву.
#:
#: Число здесь затем, чтобы ПЯТОЕ место краснело в день своего появления, а не
#: через три плана: новый читатель фрагментов обязан узнать про соединение от
#: узла, а не от заказчика.
FILTER_SITES_MEASURED: Final = 4

#: Из них соединены с версией расшифровки.
JOIN_SITES_MEASURED: Final = 3

#: Виды источника, до которых спан звонка не доходит физически, — и письменная
#: причина у каждого. Список закрытый и поимённый: открытый («всё, что чем-то
#: сужено») узаконивал бы сам себя.
EXEMPT_BY_SOURCE_KIND: Final[dict[str, str]] = {
    "document": (
        "корпус извлечения полей ОДНОГО документа (worker/corpus.py::_DOCUMENT_SPANS): "
        "предикат source_kind = 'document' не пускает спан звонка физически, и "
        "соединение было бы вечно-холостым"
    ),
}

FIX: Final = (
    "место, читающее фрагменты строго активной версии НАРЕЗКИ, обязано соединиться с "
    "версией РАСШИФРОВКИ (app.call_transcript: is_current плюс диапазон ord_from/ord_to) — "
    "иначе после перепрогона в выдачу попадают ОБЕ расшифровки звонка разом, и ответ "
    "выглядит исправным. Разбор — в заголовке этого файла и в "
    "backend/src/corecrm/app/telephony/transcript.py"
)


def _module_constants(tree: ast.AST) -> dict[str, str]:
    """Строковые константы верхнего уровня модуля: ``ИМЯ`` → значение.

    Нужны затем, чтобы подставить их в f-строки запросов. Резолвятся ТОЛЬКО
    свои, из того же файла: тащить сюда чужие значения значило бы завести
    второй дом чужой константы — ровно то, что этот гейт и стережёт в другом
    месте.
    """
    found: dict[str, str] = {}
    for node in ast.iter_child_nodes(tree):
        target: ast.expr | None = None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if (
            isinstance(target, ast.Name)
            and isinstance(getattr(node, "value", None), ast.Constant)
            and isinstance(node.value.value, str)  # type: ignore[union-attr]
        ):
            found[target.id] = str(node.value.value)  # type: ignore[union-attr]
    return found


def _sql_constants(tree: ast.AST) -> Iterator[str]:
    """Строковые константы модуля, КРОМЕ голых строк-выражений.

    Голая строка — это докстрока либо пояснение между объявлениями. Гейт,
    красный на собственном объяснении, живёт недолго: его сужают, потом
    выключают. Форма и довод взяты у ``test_span_source_kind.py`` дословно.
    """
    module_constants = _module_constants(tree)
    bare: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            bare.add(id(node.value))
        # Куски f-строки — НЕ самостоятельные запросы. Без этого исключения
        # один ``_SPANS`` считался бы дважды: и целиком, и своей первой
        # половиной. Найдено первым прогоном: гейт насчитал шесть мест вместо
        # четырёх, и лишние два были половинами двух f-строк.
        if isinstance(node, ast.JoinedStr):
            bare.update(id(piece) for piece in node.values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in bare:
            yield node.value
        if isinstance(node, ast.JoinedStr):
            # f-строка склеивается ВМЕСТЕ С ПОДСТАНОВКАМИ, и это не удобство:
            # ``_DOCUMENT_SPANS`` воркера сужен предикатом
            # ``s.source_kind = '{DOCUMENT_KIND}'``, и без подстановки на месте
            # литерала остались бы две кавычки подряд — то есть единственное
            # освобождение гейта стало бы ненаходимым, а сам запрос — «местом
            # без соединения». Найдено вторым прогоном против реализации.
            yield "".join(
                str(piece.value)
                if isinstance(piece, ast.Constant)
                else module_constants.get(
                    piece.value.id if isinstance(piece.value, ast.Name) else "", ""
                )
                for piece in node.values
            )


def _flat(sql: str) -> str:
    return " ".join(sql.split()).lower()


def filter_sites() -> list[tuple[str, str]]:
    """Пары «файл → запрос», читающие фрагменты строго активной версии нарезки.

    Три условия, и каждое отсекает свой класс ложных срабатываний:

    * запрос упоминает ``public.content_span`` — иначе в выборку попал бы
      ``app.index_state``, который тоже несёт колонку ``chunker_version``;
    * в нём стоит предикат ``chunker_version = %`` — иначе попали бы ВСТАВКИ
      (колонка в списке колонок) и провенанс (колонка в ``jsonb_build_object``);
    * в нём НЕТ ``max(ord)`` — это хвост нумерации у писателя, он отвечает на
      другой вопрос и соединения не требует.
    """
    found: list[tuple[str, str]] = []
    for root in PRODUCT_TREES:
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            where = path.relative_to(REPO_ROOT).as_posix()
            for sql in _sql_constants(tree):
                flat = _flat(sql)
                if SPAN_TABLE not in flat or not FILTER.search(flat) or TAIL.search(flat):
                    continue
                found.append((where, flat))
    return found


def joins_the_current_version(sql: str) -> bool:
    """Соединён ли запрос с ТЕКУЩЕЙ версией расшифровки.

    Признаков три, и все три обязательны. Соединение без ``is_current`` берёт
    любую версию; соединение без диапазона ``ord`` берёт все спаны звонка
    независимо от версии; отсутствие ``app.call`` означает, что звено
    «взаимодействие → звонок» не построено и соединение холостое.
    """
    return (
        VERSION_TABLE in sql
        and CALL_TABLE in sql
        and "is_current" in sql
        and "ord_from" in sql
        and "ord_to" in sql
    )


def exempt_kind(sql: str) -> str | None:
    """Вид источника, которым запрос СУЖЕН так, что звонок до него не доходит.

    Ищется предикат у ТОГО ЖЕ алиаса, у которого стоит фильтр версии нарезки
    (разбор — у :func:`_source_kind_predicate`). Запрос без алиаса освобождения
    получить не может вовсе: сузить безымянную таблицу нечем.
    """
    match = FILTER.search(sql)
    alias = None if match is None else match.group(1)
    if not alias:
        return None
    for kind in _source_kind_predicate(alias).findall(sql):
        if kind != CALL_KIND:
            return str(kind)
    return None


# ---------------------------------------------------------------------------
# 1. Канарейка разбора: гейт читает КОД, а не прозу
# ---------------------------------------------------------------------------
def test_the_parser_finds_a_planted_filter_and_ignores_the_prose_about_it() -> None:
    """Подсаженный фильтр находится, тот же текст докстрокой — нет.

    Без этой канарейки гейт был бы зелен на дереве, где запросов нет вовсе, и
    покраснел бы впервые через три плана — у того, кто ничего не ломал.
    Проверяются ОБЕ половины: слепой разбор (находит ноль) и жадный (находит
    собственное объяснение) одинаково бесполезны.
    """
    planted = ast.parse(
        "SQL = ('select s.id from public.content_span s'"
        "       ' where s.chunker_version = %(v)s')\n"
    )
    assert [
        sql
        for sql in _sql_constants(planted)
        if SPAN_TABLE in _flat(sql) and FILTER.search(_flat(sql))
    ]

    prose = ast.parse(
        '"""select s.id from public.content_span s where s.chunker_version = %(v)s"""\n'
    )
    assert [
        sql
        for sql in _sql_constants(prose)
        if SPAN_TABLE in _flat(sql) and FILTER.search(_flat(sql))
    ] == []

    tail = _flat(
        "select coalesce(max(ord), -1) + 1 from public.content_span"
        " where source_id = %s and chunker_version = %s"
    )
    assert TAIL.search(tail), "хвост нумерации писателя принят за читателя выдачи"

    provenance = _flat(
        "select jsonb_build_object('chunker_version', s.chunker_version)"
        " from public.content_span s where s.id = %(span_id)s::uuid"
    )
    assert not FILTER.search(provenance), (
        "провенанс принят за фильтр: он по версии НЕ фильтрует, и это механизм "
        "«старые ссылки живут», а не пропуск"
    )

    # f-строка считается ОДИН раз и вместе с подстановкой. Обе половины этого
    # утверждения приехали красными на живом дереве: без первой гейт насчитал
    # шесть мест вместо четырёх, без второй потерял своё единственное
    # освобождение.
    interpolated = ast.parse(
        'KIND = "document"\n'
        'SQL = f"select s.id from public.content_span s'
        " where s.source_kind = '{KIND}' and s.chunker_version = %s\"\n"
    )
    queries = [
        sql
        for sql in _sql_constants(interpolated)
        if SPAN_TABLE in _flat(sql) and FILTER.search(_flat(sql))
    ]
    assert len(queries) == 1, queries
    assert exempt_kind(_flat(queries[0])) == "document", queries


def test_the_join_detector_is_not_satisfied_by_half_a_join() -> None:
    """Половина соединения соединением не является — ни одна из трёх.

    Узел, принимающий ``join app.call_transcript`` без ``is_current``, зелен на
    запросе, который берёт ЛЮБУЮ версию — то есть ровно на том дефекте, ради
    которого гейт написан.
    """
    whole = _flat(
        "select s.id from public.content_span s"
        " left join app.call c on c.interaction_id = s.source_id"
        " left join app.call_transcript t on t.call_uuid = c.id and t.is_current"
        " where s.chunker_version = %s and (c.id is null or s.ord between t.ord_from and t.ord_to)"
    )
    assert joins_the_current_version(whole)

    for missing in ("is_current", "ord_from", "app.call_transcript"):
        assert not joins_the_current_version(whole.replace(missing, "xxx")), missing

    narrowed = _flat(
        "select s.id from public.content_span s where s.source_kind = 'document'"
        " and s.chunker_version = %s"
    )
    assert exempt_kind(narrowed) == "document"

    self_written = _flat(
        "select s.id from public.content_span s where s.source_kind = 'call'"
        " and s.chunker_version = %s"
    )
    assert exempt_kind(self_written) is None, (
        "сайт выписал бы себе освобождение предикатом про сам звонок"
    )

    # Вторая колонка того же имени: у `public.history_event` `source_kind` —
    # вид ЗАПИСИ ленты, а не канал. Предикат по ней освобождения не даёт.
    foreign_column = _flat(
        "select s.id from public.content_span s join public.history_event e on true"
        " where e.source_kind = 'interaction' and s.chunker_version = %s"
    )
    assert exempt_kind(foreign_column) is None, (
        "предикат по ДРУГОЙ колонке с тем же именем выписал освобождение: "
        "у history_event.source_kind свой словарь из четырёх значений"
    )


# ---------------------------------------------------------------------------
# 2. Перепись мест — и она РАВЕНСТВО, а не «хотя бы»
# ---------------------------------------------------------------------------
def test_the_number_of_places_that_filter_the_chunker_version_is_the_measured_one() -> None:
    """Мест фильтрации ровно столько, сколько измерено грепом.

    Равенство, а не включение, и красное в обе стороны:

    * ПЯТОЕ место — это новый читатель фрагментов, который про соединение не
      знает. Он обязан узнать здесь, а не у заказчика;
    * исчезнувшее место — это выпавший фильтр версии НАРЕЗКИ, и он тише:
      в индекс поедут спаны всех версий сразу, а прогон останется зелёным.
    """
    sites = filter_sites()
    assert len(sites) == FILTER_SITES_MEASURED, {
        "найдено": len(sites),
        "измерено": FILTER_SITES_MEASURED,
        "места": sorted({where for where, _ in sites}),
    }


def test_every_place_that_filters_the_version_either_joins_it_or_declares_why_not() -> None:
    """Каждое место — соединено ЛИБО освобождено проверяемым предикатом.

    **Число соединений сверяется с числом мест, а не проверяется по одному.**
    Правка одного места и неправка второго — наступавший в этом дереве отказ
    (``08-06``, колонка ``page``), и ловится он только счётом.
    """
    sites = filter_sites()
    joined = [(where, sql) for where, sql in sites if joins_the_current_version(sql)]
    exempt = [
        (where, exempt_kind(sql)) for where, sql in sites if not joins_the_current_version(sql)
    ]

    undeclared = [(where, kind) for where, kind in exempt if kind not in EXEMPT_BY_SOURCE_KIND]
    assert undeclared == [], f"{undeclared}: {FIX}"

    assert len(joined) == JOIN_SITES_MEASURED, {
        "соединено": sorted(where for where, _ in joined),
        "освобождено": sorted(f"{where} ({kind})" for where, kind in exempt),
    }
    assert len(joined) + len(exempt) == len(sites) == FILTER_SITES_MEASURED


def test_the_exemption_list_names_a_reason_for_every_entry() -> None:
    """Освобождение без письменной причины через полгода читается как недосмотр.

    И вторая половина: причина обязана называть ИМЕННО тот вид источника,
    которым сужен запрос, — иначе список превращается в общее разрешение.
    """
    assert EXEMPT_BY_SOURCE_KIND, "список освобождений пуст — сверять нечего"
    for kind, reason in EXEMPT_BY_SOURCE_KIND.items():
        assert kind in reason, (kind, reason)
        assert len(reason) > 80, (kind, reason)
        assert CALL_KIND not in kind
