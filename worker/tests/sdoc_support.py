"""Прибор замера S-doc: движковый разбор золотого набора, числами по классам.

Модуль — ИСПОЛНИТЕЛЬ замера; утверждения о нём живут в
``test_parse_quality.py`` и ``test_engine_losses.py``. Разделение не
косметическое: прибор зовут ДВА модуля узлов, и общая копия формул в каждом из
них означала бы два дома одного числа.

**Один дом у формул, один у набора, один у порогов — и все три в бэкенде.**
Формулы (`backend/tests/eval/metrics.py`), набор
(`backend/tests/eval/golden_pages/`) и пороги
(`backend/tests/eval/parse_thresholds.toml`) положены туда планом `08-01`.
Прогон живёт в воркере, потому что `backend/.venv` не содержит ни движка, ни
``pypdf``: воркер есть единственный процесс продукта, который импортирует
движок. Поэтому чужие модули подгружаются ЯВНЫМ
``importlib.util.spec_from_file_location`` с громким отказом, если файла нет.
Это некрасиво и это честно: альтернатива — копия формул в двух деревьях, то
есть два дома у одного прибора.

**Нарезка бэкенда импортируется через ``sys.path``, и это ровно тот же довод.**
``corecrm.app.chunking`` — чистый модуль домена и прикладного слоя (stdlib,
ноль инфраструктуры), и сравнивать нашу нарезку с движковой ОБЯЗАНО тем самым
кодом, который поедет в продукт. Копия ``chunk_record`` в тестах воркера
сравнивала бы нас с нашей же копией.

**ОБЪЯВЛЕННЫЕ ПРАВИЛА ПРИБОРА.** Ни одно из них не выводится из данных, каждое
— решение, и каждое названо здесь, потому что неназванное правило позволяет
метрике расти от правки правила:

* ``MARKUP_CELL_SEPARATOR`` — разметка сериализует ячейки строки таблицы через
  ``" | "``. Это НОТАЦИЯ разметки, а не глифы страницы: ни один текстовый
  экстрактор в мире вертикальной черты не выдаст. Прибор снимает её с ЭТАЛОННОЙ
  стороны перед сравнением. Иначе покрытие текста меряло бы нашу нотацию, а
  всякий табличный блок числился бы пропавшим у любого разбора.
* ``COLUMN_GAP`` — единственный столбцовый разделитель, который текстовый
  экстрактор способен выдать, это пробельный провал. Сетка «разбора»
  собирается из строк выдачи разбиением по двум и более пробелам; строка без
  провала становится ОДНОЙ ячейкой. Правило применяется ко ВСЕМ строкам
  страницы: сузить его до «строк таблицы» можно либо разметкой (то есть мерить
  с ответом в руках), либо эвристикой (то есть написать свой парсер таблиц,
  запрещённый `D-07`).
* ``LOCATOR_WORDS`` — блок ищется в выдаче по первым шести словам. Полное
  совпадение блока текстом было бы совпадением метрики покрытия с метрикой
  порядка; шесть слов достаточно, чтобы отличить блок от соседа на странице
  договора, и коротко настолько, чтобы пережить перенос строки внутри блока.
* Фрагмент для метрики (г) — это то, что данная НАРЕЗКА отдаёт как единицу:
  для движкового ``extract`` это СТРОКА выдачи, для нарезок — их части. Номер
  раздела снимается с фрагмента движковым ``clause_numbers_in``. Вывести номер
  из соседней строки означало бы измерить свой домысел, а не разбор.
* ``TOP_K`` — три, тем же числом, которым движок меряет свой recall@3.

**Границы замера.** Набор синтетический и собран нами (`A2`): другие шрифты,
другой генератор PDF, растр из браузера вместо настоящего МФУ. Всякий вывод
отсюда верен ровно про наш набор.
"""

from __future__ import annotations

import bisect
import importlib.util
import re
import sys
import tomllib
import types
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

# ---------------------------------------------------------------------------
# Адреса. Одна константа корня, всё остальное — от неё.
# ---------------------------------------------------------------------------
REPO: Final = Path(__file__).resolve().parents[2]
EVAL_ROOT: Final = REPO / "backend" / "tests" / "eval"
GOLDEN_SET_DIR: Final = EVAL_ROOT / "golden_pages"
MANIFEST_PATH: Final = GOLDEN_SET_DIR / "manifest.toml"
METRICS_PATH: Final = EVAL_ROOT / "metrics.py"
THRESHOLDS_PATH: Final = EVAL_ROOT / "parse_thresholds.toml"
MEASUREMENT_PATH: Final = EVAL_ROOT / "parse_measurement.toml"
REDDEN_PATH: Final = EVAL_ROOT / "test_metrics_can_redden.py"
BACKEND_SRC: Final = REPO / "backend" / "src"
WORKER_MANIFEST: Final = REPO / "worker" / "pyproject.toml"

#: Модули S-doc в воркере — предмет узла «единственный дом порога». Названы
#: ПОИМЁННО, а не собраны маской: маска молча перестала бы видеть модуль,
#: переименованный без правки узла, и гейт остался бы зелёным на непросмотренном
#: файле. Список расширяется диффом — каждый новый модуль S-doc дописывается сюда
#: тем же планом, который его заводит.
SDOC_MODULES: Final = (
    Path(__file__).resolve(),
    Path(__file__).resolve().parent / "test_parse_quality.py",
    Path(__file__).resolve().parent / "test_engine_losses.py",
)

# ---------------------------------------------------------------------------
# Объявленные правила прибора
# ---------------------------------------------------------------------------
MARKUP_CELL_SEPARATOR: Final = " | "
COLUMN_GAP: Final = re.compile(r" {2,}")
LOCATOR_WORDS: Final = 6
TOP_K: Final = 3
PSEUDO_PAGE_CLASSES: Final = frozenset({"docx"})

#: Метрики, определённые на КАЖДОЙ странице набора.
METRICS_ALWAYS_DEFINED: Final = ("text_coverage", "reading_order", "section_hierarchy")
#: Метрики, определённые только там, где разметка объявила сетку.
METRICS_TABLE: Final = ("table_integrity_top", "table_integrity_con")

#: Три ветки разбора, объявленные планом ДО замера. `08-05` читает ключ
#: ``branch``, и значение обязано быть одним из этих трёх.
BRANCHES: Final = ("engine", "pdfplumber", "docling")

#: Формат, который `D-13` объявил ОБЯЗАТЕЛЬНЫМ. Ветка разбора выводится по
#: нему и только по нему — см. довод в :func:`derive_branch`.
MANDATORY_FORMAT: Final = "pdf"

#: Классы трудности, у которых текстового слоя нет ПО ПОСТРОЕНИЮ набора: обе
#: страницы там — растр 300 DPI, напечатанный генератором `08-01`.
CLASSES_WITHOUT_A_TEXT_LAYER: Final = frozenset({"scan_no_text_layer", "stamp_over_text"})

#: Во сколько раз порог «страница без текстового слоя» ниже САМОЙ ТОНКОЙ
#: страницы набора, у которой слой есть.
#:
#: Число выводится из гистограммы, а не назначается круглым, и делает это
#: :func:`page_without_text_chars_max`. Но гистограмма нашего набора БИМОДАЛЬНА
#: — ноль против сотен, — поэтому она доказывает только то, что порог лежит в
#: зазоре, и НЕ выбирает число внутри него. Выбор внутри зазора есть
#: объявленный запас, и вот он: двукратный. Довод — Open Question 3: страница
#: с колонтитулом и печатью даёт десятки символов и распознанной не является, а
#: такой страницы в наборе НЕТ (узел
#: `test_the_set_declares_the_blind_spot_the_threshold_is_chosen_against`
#: краснеет в день, когда она появится). Двукратный запас оставляет место
#: странице вдвое тоньше самой тонкой из измеренных и при этом не дотягивает до
#: неё саму — то есть не жертвует ни одной измеренной страницей ради
#: неизмеренной.
PAGE_THRESHOLD_SAFETY_FACTOR: Final = 2

#: Вопросы для замера попадания в top-k. Один на вид размеченного поля, с
#: подстановкой стороны договора: вопрос без имени клиента на корпусе из
#: тридцати однотипных договоров неразрешим по построению, и мерил бы он не
#: нарезку, а неразличимость документов.
FIELD_QUESTIONS: Final[dict[str, str]] = {
    "amount": "Какова цена работ по договору с {party} и сколько составляет НДС?",
    "term": "В какой срок должны быть выполнены работы по договору с {party}?",
    "parties": "Кто является заказчиком и исполнителем по договору с {party}?",
}

_SOURCE_NAMESPACE: Final = uuid.UUID("6f2a1d3c-8b45-4f7e-9c21-0d5b7e8a4c19")
_OCCURRED_AT: Final = datetime(2026, 9, 12, tzinfo=UTC)


def _refuse(message: str) -> Any:
    raise AssertionError(
        f"{message}\n"
        "Прибор S-doc не чинит окружение и не подставляет запасной путь: "
        "замер на подменённом наборе хуже отсутствия замера."
    )


def _load_module(path: Path, name: str) -> types.ModuleType:
    """Загрузить чужой модуль ПО ПУТИ, с громким отказом, если его нет."""
    if not path.exists():
        _refuse(f"не найден модуль прибора: {path}")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover — недостижимо для .py
        _refuse(f"не удалось собрать спецификацию модуля: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_metrics: types.ModuleType | None = None


def metrics() -> types.ModuleType:
    """Формулы `D-04` из ``backend/tests/eval/metrics.py`` — единственный дом."""
    global _metrics
    if _metrics is None:
        _metrics = _load_module(METRICS_PATH, "sdoc_metrics")
    return _metrics


def threshold_scanner() -> Callable[[str, str], list[str]]:
    """Сканер порогов-литералов плана `08-01`, вызванный, а не переписанный."""
    module = _load_module(REDDEN_PATH, "sdoc_redden")
    return module.find_threshold_comparisons


def thresholds() -> dict[str, float]:
    """Пять порогов из их единственного дома. Своих чисел прибор не держит."""
    if not THRESHOLDS_PATH.exists():
        _refuse(f"не найден файл порогов: {THRESHOLDS_PATH}")
    declared = tomllib.loads(THRESHOLDS_PATH.read_text("utf-8"))
    return {key: value for key, value in declared.items() if isinstance(value, float)}


def engine_requirement() -> str:
    """Строка требования движка из манифеста воркера — версия прибора в записи."""
    config = tomllib.loads(WORKER_MANIFEST.read_text("utf-8"))
    for item in config["project"]["dependencies"]:
        if item.replace("_", "-").startswith("ramcrusher-engine"):
            return item
    return _refuse("движок не объявлен в worker/pyproject.toml")


# ---------------------------------------------------------------------------
# Движок и нарезки
# ---------------------------------------------------------------------------
def _engine() -> tuple[Any, Any, Any]:
    from service.documents import extract, ingest_document
    from service.structure import clause_numbers_in

    return extract, ingest_document, clause_numbers_in


def _chunk_record() -> Any:
    if str(BACKEND_SRC) not in sys.path:
        sys.path.insert(0, str(BACKEND_SRC))
    from corecrm.app.chunking import chunk_record

    return chunk_record


def _retriever() -> tuple[Any, Any]:
    from ramcrusher.retriever import BM25Retriever, make_stemmer

    return BM25Retriever, make_stemmer


# ---------------------------------------------------------------------------
# Набор
# ---------------------------------------------------------------------------
_manifest: list[dict[str, Any]] | None = None
_markup_cache: dict[str, dict[str, Any]] = {}
_extract_cache: dict[str, list[dict[str, Any]]] = {}
_ingest_cache: dict[str, list[dict[str, Any]]] = {}


def manifest_entries() -> list[dict[str, Any]]:
    """Записи манифеста золотого набора: одна на страницу."""
    global _manifest
    if _manifest is None:
        if not MANIFEST_PATH.exists():
            _refuse(f"не найден манифест золотого набора: {MANIFEST_PATH}")
        _manifest = list(tomllib.loads(MANIFEST_PATH.read_text("utf-8"))["page"])
    return _manifest


def pairs_of_the_manifest() -> set[tuple[str, str]]:
    """Множество пар (формат, класс трудности), объявленных набором."""
    return {(entry["format"], entry["difficulty"]) for entry in manifest_entries()}


def markup(entry: dict[str, Any]) -> dict[str, Any]:
    """Разметка страницы — эталон, сделанный человеком, а не тем же парсером."""
    if entry["id"] not in _markup_cache:
        path = GOLDEN_SET_DIR / entry["markup"]
        if not path.exists():
            _refuse(f"страница {entry['id']} без разметки: {path}")
        _markup_cache[entry["id"]] = tomllib.loads(path.read_text("utf-8"))
    return _markup_cache[entry["id"]]


def extracted(file: str) -> list[dict[str, Any]]:
    """Выдача движкового ``extract`` по файлу набора, один раз на файл."""
    if file not in _extract_cache:
        extract, _, _ = _engine()
        _extract_cache[file] = extract(str(GOLDEN_SET_DIR / file))
    return _extract_cache[file]


def page_text(entry: dict[str, Any]) -> str:
    """Текст страницы, каким его отдал движок. Пусто — значит страницы нет.

    У DOCX страницы ПСЕВДО: ``_pseudo_pages`` режет текст по три тысячи
    символов и ставит ``approx: True``. Поэтому метрики DOCX считаются по
    документу целиком: иначе прибор померял бы нарезку по символам, а не
    разбор.
    """
    produced = extracted(entry["file"])
    if entry["format"] in PSEUDO_PAGE_CLASSES:
        return "\n".join(page["text"] for page in produced)
    for page in produced:
        if page["page"] == entry["page"]:
            return page["text"]
    return ""


def expected_text(raw: str) -> str:
    """Эталонная сторона: нотация разметки снята, пробелы нормализованы.

    ``" | "`` — сериализация ячеек В РАЗМЕТКЕ, а не глифы страницы. Оставить её
    значило бы засчитать нашу же нотацию в потери разбора.
    """
    return metrics().normalise_whitespace(raw.replace(MARKUP_CELL_SEPARATOR, " "))


def locator(raw: str) -> str:
    """Первые ``LOCATOR_WORDS`` слов блока — то, чем блок ищется в выдаче."""
    return " ".join(expected_text(raw).split()[:LOCATOR_WORDS])


def locate(fragments: Sequence[str], needle: str) -> int | None:
    """Номер фрагмента, В КОТОРОМ НАЧИНАЕТСЯ ``needle``; ``None`` — не найден.

    Поиск идёт по СКЛЕЙКЕ нормализованных фрагментов, а позиция переводится в
    номер фрагмента по смещениям. Так локатор, разорванный переносом строки
    между двумя фрагментами, находится — и находится в ПЕРВОМ из них, а не в
    предыдущем. Поиск по одному фрагменту зараз этого не умеет, а поиск по окну
    «фрагмент плюс следующий» приписал бы блок предыдущему фрагменту и тихо
    испортил бы и порядок чтения, и номер раздела.
    """
    if not needle:
        return None
    normalise = metrics().normalise_whitespace
    normalised = [normalise(fragment) for fragment in fragments]
    starts: list[int] = []
    offset = 0
    for fragment in normalised:
        starts.append(offset)
        offset += len(fragment) + 1
    position = " ".join(normalised).find(needle)
    if position < 0:
        return None
    return bisect.bisect_right(starts, position) - 1


def grid_of(text: str) -> list[list[str]]:
    """Сетка, которую разбор СДЕЛАЛ ДОСТУПНОЙ: строки выдачи по ``COLUMN_GAP``.

    Строка без пробельного провала становится одной ячейкой — это и есть
    честный ответ «ячеек нет». Сетка приводится к прямоугольнику добиванием
    пустыми: пустая ячейка в счёт содержания не идёт (см. ``metrics.py``).
    """
    rows: list[list[str]] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        cells = [cell.strip() for cell in COLUMN_GAP.split(line) if cell.strip()]
        rows.append(cells or [line.strip()])
    width = max((len(row) for row in rows), default=0)
    return [row + [""] * (width - len(row)) for row in rows]


# ---------------------------------------------------------------------------
# Три нарезки, которые меряются одними формулами
# ---------------------------------------------------------------------------
def engine_lines(entry: dict[str, Any]) -> list[str]:
    """Единица движкового ``extract`` — СТРОКА выдачи. Мельче движок не режет."""
    return [line for line in page_text(entry).split("\n") if line.strip()]


# ---------------------------------------------------------------------------
# ПРОДУКТОВЫЙ конвейер: то же, чем контур читает документ на самом деле
# ---------------------------------------------------------------------------
_pipeline_cache: dict[str, Any] = {}


def pipeline_document(file: str) -> Any:
    """Выдача ПРОДУКТОВОГО разбора по файлу набора, один раз на файл.

    Зовётся ``corecrm_worker.parse.parse_document`` — та самая функция, которую
    исполняет воркер на контуре, а не её пересказ. Прибор, меряющий копию
    конвейера, меряет копию.

    Дорого: страница без текстового слоя идёт в распознавание (2.36 с/страница,
    замер ``08-05``), поэтому кэш по файлу обязателен — иначе шесть узлов
    заплатили бы за одно и то же шесть раз.
    """
    if file not in _pipeline_cache:
        from corecrm_worker.parse import parse_document

        _pipeline_cache[file] = parse_document(GOLDEN_SET_DIR / file)
    return _pipeline_cache[file]


def pipeline_page(entry: dict[str, Any]) -> Any:
    """Страница продуктовой выдачи, либо ``None``, если её там нет."""
    parsed = pipeline_document(entry["file"])
    for page in parsed.pages:
        if page.page == entry["page"]:
            return page
    return None


def pipeline_page_text(entry: dict[str, Any]) -> str:
    """Текст страницы, каким его отдал ПРОДУКТ. Пусто — значит страницы нет.

    У DOCX страницы ПСЕВДО, и правило то же, что у движковой половины прибора:
    метрики считаются по документу целиком, иначе прибор померял бы нарезку по
    символам, а не разбор.
    """
    if entry["format"] in PSEUDO_PAGE_CLASSES:
        return "\n".join(page.text for page in pipeline_document(entry["file"]).pages)
    page = pipeline_page(entry)
    return "" if page is None else str(page.text)


def pipeline_lines(entry: dict[str, Any]) -> list[str]:
    """Единица продуктовой выдачи — та же СТРОКА: нарезка живёт не здесь."""
    return [line for line in pipeline_page_text(entry).split("\n") if line.strip()]


def pipeline_grid(entry: dict[str, Any]) -> list[list[str]] | None:
    """Сетка таблицы, которую отдал ПРОДУКТ. ``None`` — сетки нет вовсе.

    **Берётся ПЕРВАЯ сетка страницы, и это объявленное правило.** Разметка
    объявляет на странице одну таблицу; выбор среди нескольких по «похожести на
    эталон» был бы выбором с ответом в руках, то есть подгонкой метрики.
    Узел ``test_the_pipeline_returns_at_most_one_grid_per_page`` краснеет в
    день, когда правило начнёт выбирать.

    Сетка приводится к прямоугольнику добиванием пустыми — тем же способом, что
    :func:`grid_of`: пустая ячейка в счёт содержания не идёт (``metrics.py``).
    """
    page = pipeline_page(entry)
    if page is None or not page.tables:
        return None
    rows = [list(row) for row in page.tables[0]]
    if not rows:
        return None
    width = max(len(row) for row in rows)
    return [row + [""] * (width - len(row)) for row in rows]


def clausal_parts(entry: dict[str, Any]) -> list[str]:
    """Клаузальная нарезка движка: ``ingest_document(structure_aware=True)``.

    Берётся ``quote`` (часть БЕЗ якоря), когда он есть: индексируемый ``text``
    начинается опознавательным предложением из другого места документа, и
    номер, снятый с него, принадлежит чужому пункту.
    """
    if entry["file"] not in _ingest_cache:
        _, ingest_document, _ = _engine()
        _ingest_cache[entry["file"]] = ingest_document(
            str(GOLDEN_SET_DIR / entry["file"]), structure_aware=True
        )
    docs = _ingest_cache[entry["file"]]
    if entry["format"] not in PSEUDO_PAGE_CLASSES:
        docs = [doc for doc in docs if doc["page"] == entry["page"]]
    return [doc.get("quote", doc["text"]) for doc in docs]


def paragraph_spans(entry: dict[str, Any]) -> list[Any]:
    """Наша абзацная нарезка: ``chunk_record`` из ``corecrm.app.chunking``."""
    chunk_record = _chunk_record()
    return list(
        chunk_record(
            source_id=uuid.uuid5(_SOURCE_NAMESPACE, entry["id"]),
            raw_body=page_text(entry),
            occurred_at=_OCCURRED_AT,
        )
    )


def paragraph_parts(entry: dict[str, Any]) -> list[str]:
    """Цитаты нашей нарезки — то, что увидит человек по ссылке."""
    return [span.quote for span in paragraph_spans(entry)]


CHUNKINGS: Final[dict[str, Callable[[dict[str, Any]], list[str]]]] = {
    "clausal": clausal_parts,
    "paragraph": paragraph_parts,
}


# ---------------------------------------------------------------------------
# Замер одной страницы
# ---------------------------------------------------------------------------
def measure_page(
    entry: dict[str, Any], fragments: Sequence[str], grid: list[list[str]] | None = None
) -> dict[str, float]:
    """Четыре метрики `D-04` на одной странице против её разметки.

    ``grid`` — сетка, которую разбор отдал ЯВНО. ``None`` означает «явной сетки
    нет», и тогда сетка собирается из текста пробельными провалами
    (:func:`grid_of`) — это и есть честный ответ движкового пути, у которого
    границ ячеек нет вовсе.

    Формулы при этом ОДНИ И ТЕ ЖЕ (``metrics.table_integrity``), и набор один и
    тот же: меняется источник сетки, а не прибор. Иначе сравнение «до/после»
    сравнивало бы два разных прибора и ничего не значило бы.
    """
    formulas = metrics()
    mark = markup(entry)
    joined = "\n".join(fragments)

    result: dict[str, float] = {
        "text_coverage": formulas.text_coverage(expected_text(mark["text"]), joined)
    }
    if "table" in mark:
        top, content = formulas.table_integrity(
            mark["table"]["rows"], grid_of(joined) if grid is None else grid
        )
        result["table_integrity_top"] = top
        result["table_integrity_con"] = content

    _, _, clause_numbers_in = _engine()
    texts = {block["id"]: block["text"] for block in mark.get("block", [])}
    found: list[tuple[int, str]] = []
    produced_sections: dict[str, str | None] = {}
    for block_id in mark["blocks"]:
        index = locate(fragments, locator(texts.get(block_id, "")))
        if index is None:
            produced_sections[block_id] = None
            continue
        found.append((index, block_id))
        numbers = clause_numbers_in(fragments[index])
        produced_sections[block_id] = numbers[0] if numbers else None

    # Сортировка СТРОГО по номеру фрагмента: ключом-парой ничьи внутри одного
    # фрагмента пересортировались бы по строковому идентификатору блока
    # ("b10" < "b2"), и прибор померял бы алфавит вместо порядка чтения.
    ordered = [block_id for _, block_id in sorted(found, key=lambda item: item[0])]
    result["reading_order"] = formulas.reading_order(mark["blocks"], ordered)
    result["section_hierarchy"] = formulas.section_hierarchy(
        {key: (value or None) for key, value in mark.get("sections", {}).items()},
        produced_sections,
    )
    return result


def _mean(values: Iterable[float]) -> float:
    collected = list(values)
    return sum(collected) / len(collected) if collected else 0.0


_pairs: dict[tuple[str, str], dict[str, Any]] | None = None


def measure_pairs() -> dict[tuple[str, str], dict[str, Any]]:
    """Метрики движкового ``extract`` ПО ПАРАМ (формат, класс трудности).

    Сводное число по набору спрятало бы ровно то, ради чего набор разбит на
    шесть классов: разбор ломается на скане и на таблице по разным причинам.
    """
    global _pairs
    if _pairs is None:
        _pairs = _measure_with(engine_lines, page_text, lambda _: None)
    return _pairs


_pipeline_pairs: dict[tuple[str, str], dict[str, Any]] | None = None


def measure_pipeline_pairs() -> dict[tuple[str, str], dict[str, Any]]:
    """Те же метрики ПО ТЕМ ЖЕ ПАРАМ, но на ПРОДУКТОВОМ конвейере.

    **Это «после», а :func:`measure_pairs` — «до».** Прибор один: те же формулы
    (``backend/tests/eval/metrics.py``), тот же набор, та же разметка, те же
    правила нормализации. Отличается ровно одно — кто читает файл: движковый
    ``extract`` или ``corecrm_worker.parse.parse_document``, то есть то самое,
    что этот план и изменил.

    Ветка разбора выводится НЕ отсюда, а из ``measure_pairs``: ключ ``branch``
    отвечает на вопрос «какую ветку понадобилось исполнить», и ответ на него
    даёт состояние ДО правки. Вывести ветку из чисел ПОСЛЕ означало бы получить
    ``engine`` («правки не требуется») ровно потому, что правка уже сделана, —
    и стереть тем самым запись о том, зачем она делалась.
    """
    global _pipeline_pairs
    if _pipeline_pairs is None:
        _pipeline_pairs = _measure_with(pipeline_lines, pipeline_page_text, pipeline_grid)
    return _pipeline_pairs


def _measure_with(
    fragments_of: Callable[[dict[str, Any]], list[str]],
    text_of: Callable[[dict[str, Any]], str],
    grid_of_page: Callable[[dict[str, Any]], list[list[str]] | None],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Свод метрик по парам для ОДНОГО источника страниц.

    Общая реализация у «до» и «после» не ради краткости: две копии свода
    разошлись бы в правиле усреднения или в составе ключей, и таблица «до/после»
    сравнивала бы два разных прибора, оставаясь на вид сравнением.
    """
    buckets: dict[tuple[str, str], list[dict[str, float]]] = defaultdict(list)
    chars: dict[tuple[str, str], list[int]] = defaultdict(list)
    for entry in manifest_entries():
        pair = (entry["format"], entry["difficulty"])
        buckets[pair].append(measure_page(entry, fragments_of(entry), grid_of_page(entry)))
        chars[pair].append(len(text_of(entry)))

    measured: dict[tuple[str, str], dict[str, Any]] = {}
    for pair, rows in buckets.items():
        record: dict[str, Any] = {"pages": len(rows), "has_table": METRICS_TABLE[0] in rows[0]}
        for metric in METRICS_ALWAYS_DEFINED:
            record[metric] = _mean(row[metric] for row in rows)
        if record["has_table"]:
            for metric in METRICS_TABLE:
                record[metric] = _mean(row[metric] for row in rows)
        record["chars_per_page_min"] = min(chars[pair])
        record["chars_per_page_max"] = max(chars[pair])
        measured[pair] = record
    return measured


def synthetic_record(text_coverage: float, table_top: float) -> dict[str, Any]:
    """Запись пары, собранная из двух чисел — вход канарейки правила ветки."""
    return {
        "pages": 1,
        "has_table": True,
        "text_coverage": text_coverage,
        "reading_order": 1.0,
        "section_hierarchy": 1.0,
        "table_integrity_top": table_top,
        "table_integrity_con": table_top,
        "chars_per_page_min": 1,
        "chars_per_page_max": 1,
    }


def meets_every_threshold(record: dict[str, Any], limits: dict[str, float]) -> bool:
    """Пара укладывается во ВСЕ пороги, которые на ней определены."""
    metrics_here = METRICS_ALWAYS_DEFINED + (METRICS_TABLE if record["has_table"] else ())
    return all(record[metric] >= limits[metric] for metric in metrics_here)


def derive_branch(measured: dict[tuple[str, str], dict[str, Any]], limits: dict[str, float]) -> str:
    """Ветка разбора, ВЫВЕДЕННАЯ из чисел. Три исхода, объявленные до замера.

    Смотрятся только пары, у которых текстовый слой ЕСТЬ: страница, которой в
    выдаче нет вовсе, — предмет ветки OCR (`D-06`), а не выбора парсера. Пара
    без единого символа на всех страницах из рассмотрения выпадает, и это
    записано отдельным ключом ``ocr_classes``, а не растворено в ветке.

    **И смотрится только ОБЯЗАТЕЛЬНЫЙ формат.** `D-13` говорит дословно:
    «Форматы v1 — PDF цифровой и PDF-скан, ОБЯЗАТЕЛЬНО; DOCX — если и только
    если он есть в золотом наборе и прошёл метрики D-04». Значит провал DOCX
    решает судьбу DOCX, а не судьбу парсера PDF: иначе формат, который сам
    может выпасть, выбирал бы библиотеку для формата, выпасть не могущего. Это
    не теория — первая редакция правила без этого условия вернула ветку
    ``docling`` (+2–3 ГБ torch, при 1.1 ГБ свободных) на замере, где ВСЕ четыре
    класса PDF с текстовым слоем дали покрытие текста не ниже 0.9995. Вердикт
    DOCX пишется своим ключом ``docx_meets_d13`` и читается планом `08-03`.
    """
    alive = {
        pair: record
        for pair, record in measured.items()
        if record["chars_per_page_max"] > 0 and pair[0] == MANDATORY_FORMAT
    }
    if not alive:
        return "docling"
    text_alive = all(
        record["text_coverage"] >= limits["text_coverage"] for record in alive.values()
    )
    tables = [record for record in alive.values() if record["has_table"]]
    tables_alive = all(
        record["table_integrity_top"] >= limits["table_integrity_top"]
        and record["table_integrity_con"] >= limits["table_integrity_con"]
        for record in tables
    )
    if not text_alive:
        return "docling"
    return "engine" if tables_alive else "pdfplumber"


# ---------------------------------------------------------------------------
# Сравнение двух нарезок (Open Question 1)
# ---------------------------------------------------------------------------
def _party_of(entry: dict[str, Any]) -> str:
    """Имя стороны договора — параметр вопроса к корпусу."""
    fields = markup(entry).get("fields", {})
    if "parties" in fields:
        return str(fields["parties"]["quote"])
    for other in manifest_entries():
        if other["file"] != entry["file"]:
            continue
        other_fields = markup(other).get("fields", {})
        if "parties" in other_fields:
            return str(other_fields["parties"]["quote"])
    return "договору"


class _Chunk:
    """Минимальная форма, которую принимает ``BM25Retriever.index``."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


def top_k_hit_rate(build: Callable[[dict[str, Any]], list[str]], scope: str) -> tuple[int, int]:
    """Доля вопросов, у которых РАЗМЕЧЕННЫЙ фрагмент попал в top-k.

    ``scope="document"`` индексирует один документ, ``scope="corpus"`` — весь
    золотой набор. Обе величины записываются: документная показывает, доехал ли
    фрагмент до промпта вообще, корпусная — различает ли нарезка тридцать
    однотипных договоров. Документная на наших коротких страницах вырождается
    (top-3 из двух-четырёх частей есть «всё»), и это сказано числом, а не
    спрятано.
    """
    retriever_class, make_stemmer = _retriever()
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in manifest_entries():
        groups["ALL" if scope == "corpus" else entry["file"]].append(entry)

    indexed: dict[str, Any] = {}
    for key, entries in groups.items():
        fragments: list[str] = []
        for entry in entries:
            fragments += build(entry)
        if not fragments:
            indexed[key] = None
            continue
        retriever = retriever_class(stemmer=make_stemmer())
        retriever.index([_Chunk(fragment) for fragment in fragments])
        indexed[key] = retriever

    normalise = metrics().normalise_whitespace
    hits = asked = 0
    for entry in manifest_entries():
        retriever = indexed["ALL" if scope == "corpus" else entry["file"]]
        for kind, field in markup(entry).get("fields", {}).items():
            question = FIELD_QUESTIONS.get(kind)
            if question is None:
                continue
            asked += 1
            if retriever is None:
                continue
            wanted = expected_text(field["quote"])
            top = retriever.search(question.format(party=_party_of(entry)), k=TOP_K)
            if any(wanted in normalise(chunk.text) for chunk in top):
                hits += 1
    return hits, asked


def byte_substring_share(build: Callable[[dict[str, Any]], list[str]]) -> tuple[int, int]:
    """Доля частей, чья цитата является ПОБАЙТОВОЙ подстрокой страницы.

    Инвариант ``Span`` требует ``raw[char_from:char_to] == quote``: без него
    подсветка врёт. Клаузальные части собираются склейкой через пробел, и
    поэтому подстроками не являются — это и есть цена, которую надо назвать
    числом рядом с выигрышем.
    """
    inside = total = 0
    for entry in manifest_entries():
        page = page_text(entry)
        for fragment in build(entry):
            total += 1
            inside += fragment in page
    return inside, total


def anchored_byte_substring_share() -> tuple[int, int]:
    """То же, но ТОЛЬКО по частям, которые клаузальный сплит реально породил.

    Знаменатель важнее числа: ``ingest_document(structure_aware=True)``
    откатывается к символьному окну на всякой странице, которая коротка или не
    пронумерована, и такие части подстроками ЯВЛЯЮТСЯ. Считать их вместе с
    клаузальными значит развести цену водой — общая доля выглядит высокой ровно
    потому, что клаузальный путь сработал редко.
    """
    inside = total = 0
    for entry in manifest_entries():
        page = page_text(entry)
        if entry["file"] not in _ingest_cache:
            clausal_parts(entry)
        docs = _ingest_cache[entry["file"]]
        if entry["format"] not in PSEUDO_PAGE_CLASSES:
            docs = [doc for doc in docs if doc["page"] == entry["page"]]
        for doc in docs:
            if "quote" not in doc:
                continue
            total += 1
            inside += doc["quote"] in page
    return inside, total


_chunkings: dict[str, dict[str, Any]] | None = None


def measure_chunkings() -> dict[str, dict[str, Any]]:
    """Две нарезки — одними формулами, на одном наборе, плюс попадание в top-k."""
    global _chunkings
    if _chunkings is not None:
        return _chunkings

    compared: dict[str, dict[str, Any]] = {}
    for name, build in CHUNKINGS.items():
        rows = [measure_page(entry, build(entry)) for entry in manifest_entries()]
        record: dict[str, Any] = {
            "source": (
                "service.documents.ingest_document(structure_aware=True)"
                if name == "clausal"
                else "corecrm.app.chunking.chunk_record"
            ),
            "fragments": sum(len(build(entry)) for entry in manifest_entries()),
        }
        for metric in METRICS_ALWAYS_DEFINED:
            record[metric] = _mean(row[metric] for row in rows)
        for metric in METRICS_TABLE:
            values = [row[metric] for row in rows if metric in row]
            record[metric] = _mean(values)
        for scope in ("document", "corpus"):
            hits, asked = top_k_hit_rate(build, scope)
            record[f"top_k_hit_{scope}_scope"] = hits / asked if asked else 0.0
            record[f"top_k_asked_{scope}_scope"] = asked
        inside, total = byte_substring_share(build)
        record["quote_is_a_byte_substring_of_the_page"] = inside / total if total else 0.0
        compared[name] = record

    anchored_inside, anchored_total = anchored_byte_substring_share()
    compared["clausal"]["anchored_parts"] = anchored_total
    compared["clausal"]["anchored_quote_is_a_byte_substring"] = (
        anchored_inside / anchored_total if anchored_total else 0.0
    )

    compared["clausal"]["pages_where_the_clausal_split_fired"] = sum(
        1
        for entry in manifest_entries()
        if any(
            "quote" in doc
            for doc in (
                _ingest_cache.get(entry["file"], [])
                if entry["format"] in PSEUDO_PAGE_CLASSES
                else [
                    doc
                    for doc in _ingest_cache.get(entry["file"], [])
                    if doc["page"] == entry["page"]
                ]
            )
        )
    )
    compared["paragraph"]["top_k"] = TOP_K
    compared["clausal"]["top_k"] = TOP_K
    _chunkings = compared
    return compared


# ---------------------------------------------------------------------------
# Две молчаливые потери и порог страницы
# ---------------------------------------------------------------------------
def pages_in_file(file: str) -> int:
    """Сколько страниц В ФАЙЛЕ, а не в выдаче разбора.

    Для PDF число берётся у ``pypdf`` — то есть у ТОГО ЖЕ пакета, которым
    читает движок, но по другому пути: ``PdfReader(path).pages`` не зависит от
    ``extract_text()`` и поэтому считает страницу без текстового слоя наравне с
    остальными. У DOCX физических страниц не существует до вёрстки, поэтому
    «страницами» считаются записи манифеста: сверять псевдостраницы с числом,
    которого в файле нет, значило бы мерить ``PSEUDO_PAGE_CHARS``.
    """
    if file.lower().endswith(".pdf"):
        from pypdf import PdfReader

        return len(PdfReader(str(GOLDEN_SET_DIR / file)).pages)
    return sum(1 for entry in manifest_entries() if entry["file"] == file)


_losses: list[dict[str, Any]] | None = None


def page_loss() -> list[dict[str, Any]]:
    """Ловушка 1 числом: страниц в файле против страниц в выдаче, по каждому файлу.

    Вызов ``extract`` здесь НЕ обёрнут в ``try``, и это утверждение, а не
    небрежность: если движок когда-нибудь начнёт бросать на странице без
    текстового слоя, прибор упадёт вместе с ним — и это будет верным сигналом
    «потеря перестала быть молчаливой», а не зелёным узлом о молчании.
    """
    global _losses
    if _losses is not None:
        return _losses
    rows: list[dict[str, Any]] = []
    for file in sorted({entry["file"] for entry in manifest_entries()}):
        total = pages_in_file(file)
        produced = len(extracted(file))
        rows.append(
            {
                "file": file,
                "pages_in_file": total,
                "pages_in_output": produced,
                "dropped": total - produced,
            }
        )
    _losses = rows
    return rows


def docx_cells_unique_to_the_grid(entry: dict[str, Any]) -> list[str]:
    """Значения сетки, которых НЕТ в тексте внетабличных блоков страницы.

    Утверждать «ни одно значение сетки не дошло» по всем ячейкам нельзя:
    ячейка «1» есть и номер пункта договора, и она в выдаче законно. Значит
    предметом утверждения обязаны быть значения, которые могли попасть в выдачу
    ТОЛЬКО из таблицы. Иначе узел красен на исправном движке либо зелен от
    совпадения цифр — оба исхода делают его бесполезным.
    """
    mark = markup(entry)
    grid = mark.get("table", {}).get("rows", [])
    outside = " ".join(
        block["text"] for block in mark.get("block", []) if block.get("kind") != "table"
    )
    unique: list[str] = []
    for row in grid:
        for cell in row:
            value = cell.strip()
            if value and value not in outside and value not in unique:
                unique.append(value)
    return unique


def docx_table_cells_reaching_the_output() -> int:
    """Сколько значений сетки DOCX дошло до выдачи. Ожидание — ноль."""
    reached = 0
    for entry in manifest_entries():
        if entry["format"] != "docx":
            continue
        output = page_text(entry)
        reached += sum(1 for cell in docx_cells_unique_to_the_grid(entry) if cell in output)
    return reached


def chars_histogram() -> dict[str, list[int]]:
    """Символов на страницу, РАЗДЕЛЬНО для классов со слоем и без.

    Раздельно — потому что вопрос стоит не «сколько символов бывает», а «есть
    ли зазор между двумя распределениями». Сводный список зазора не показывает.
    """
    buckets: dict[str, list[int]] = {"with_text_layer": [], "without_text_layer": []}
    for entry in manifest_entries():
        key = (
            "without_text_layer"
            if entry["difficulty"] in CLASSES_WITHOUT_A_TEXT_LAYER
            else "with_text_layer"
        )
        buckets[key].append(len(page_text(entry)))
    return {key: sorted(values) for key, values in buckets.items()}


def page_without_text_chars_max() -> int:
    """Порог «страница без текстового слоя», В СИМВОЛАХ, выведенный из набора.

    Правило: САМАЯ ТОНКАЯ страница со слоем, делённая на объявленный запас
    (:data:`PAGE_THRESHOLD_SAFETY_FACTOR`), с округлением вниз. Число не
    круглое по построению — оно наследует разряды измеренной страницы, а не
    вкус автора.

    Записывается в ``parse_measurement.toml`` затем, чтобы порог можно было
    пересмотреть ПО ЗАПИСАННЫМ ДАННЫМ, а не перепрогоном (Open Question 3).
    """
    histogram = chars_histogram()
    thinnest = min(histogram["with_text_layer"])
    return thinnest // PAGE_THRESHOLD_SAFETY_FACTOR


# ---------------------------------------------------------------------------
# Машиночитаемая запись
# ---------------------------------------------------------------------------
_HEADER: Final = """\
# РЕЗУЛЬТАТ ЗАМЕРА разбора на золотом наборе (планы 08-02 и 08-05).
#
# ПОРОЖДЁН ПРОГОНОМ, а не набран руками: файл переписывается целиком каждым
# прогоном `worker/tests/test_parse_quality.py` и `test_engine_losses.py`.
# Правка руками будет затёрта следующим прогоном — и это решение: замер,
# который можно поправить в редакторе, перестаёт быть замером.
#
# ДВА РАЗДЕЛА С МЕТРИКАМИ, И ЭТО «ДО» И «ПОСЛЕ» ОДНОГО ПРИБОРА:
#
#   [pair]     — ПРОДУКТОВЫЙ конвейер (`corecrm_worker.parse.parse_document`),
#                то есть то, что контур достигает СЕЙЧАС. Его читают гейт
#                принимаемых форматов (08-03) и списки прибора.
#   [baseline] — движковый `extract`, то есть состояние ДО ветки плана 08-05.
#                Из него и только из него выводится ключ `branch`: вопрос
#                «какую ветку понадобилось исполнить» отвечается состоянием ДО
#                правки, иначе исполненная правка стёрла бы запись о поводе.
#
# Формулы, набор, разметка и нормализация у обоих разделов ОДНИ И ТЕ ЖЕ.
# Отличается ровно одно — кто читает файл.
#
# ЭТО НЕ ПОРОГИ. Пороги объявлены планом 08-01 ДО первого прогона и живут в
# `parse_thresholds.toml`; их история — ровно один коммит. Здесь лежит то, что
# ПОЛУЧИЛОСЬ. Число ниже порога — вход в решение D-06 (ветка OCR) или D-13
# (резать форматы), а не повод двигать порог.
#
# ЧИТАЮТ ЭТОТ ФАЙЛ: план 08-03 (гейт принимаемых форматов) и план 08-05
# (исполнение ветки — ключ `branch`, порог OCR — `page_without_text_chars_max`).
#
# ГРАНИЦА: набор СИНТЕТИЧЕСКИЙ и собран нами (08-RESEARCH § Assumptions Log,
# A2). У заказчика формы договоров другие — другие шрифты, другой генератор
# PDF, сканы с настоящего МФУ, а не растр из браузера. Всякое число ниже верно
# про наш набор и ни про какой другой; в частности, покрытие 1.0000 на классе
# `scan_no_text_layer` есть свойство ЧИСТОГО растра, а не обещание про качество
# распознавания вообще.
"""


def _toml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.4f}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_scalar(item) for item in value) + "]"
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _render(document: dict[str, Any], prefix: str = "") -> list[str]:
    lines: list[str] = []
    scalars = {key: value for key, value in document.items() if not isinstance(value, dict)}
    tables = {key: value for key, value in document.items() if isinstance(value, dict)}
    for key, value in scalars.items():
        lines.append(f"{key} = {_toml_scalar(value)}")
    for key, value in tables.items():
        path = f"{prefix}{key}"
        nested = _render(value, prefix=f"{path}.")
        if any(line and not line.startswith("[") for line in nested):
            lines += ["", f"[{path}]", *nested]
        else:
            lines += nested
    return lines


def write_measurement(sections: dict[str, Any]) -> dict[str, Any]:
    """Слить ``sections`` в запись замера и переписать файл целиком.

    Слияние, а не перезапись: два модуля узлов пишут РАЗНЫЕ разделы одного
    файла, и прогон одного из них не имеет права стереть разделы другого.
    """
    document: dict[str, Any] = {}
    if MEASUREMENT_PATH.exists():
        document = tomllib.loads(MEASUREMENT_PATH.read_text("utf-8"))
    document.update(sections)
    body = "\n".join(line for line in _render(document)).strip()
    MEASUREMENT_PATH.write_text(_HEADER + "\n" + body + "\n", encoding="utf-8")
    return document


def measured_at() -> str:
    """Дата прогона — ДАТА, а не отметка времени.

    Замер детерминирован, и повторный прогон в тот же день обязан давать
    побайтово тот же файл: иначе каждый прогон плодил бы дифф, а дифф, который
    всегда непуст, перестаёт что-либо означать.
    """
    return datetime.now(UTC).strftime("%Y-%m-%d")
