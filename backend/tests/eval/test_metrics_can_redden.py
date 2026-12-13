"""Прибор фазы 8 и его собственная проверка — в одном файле, и это решение.

Здесь живут узлы двух родов, и оба про ПРИБОР, а не про разбор документов:

* **Узлы порогов.** Пять чисел объявлены ДО первого прогона, лежат отдельным
  файлом с датой объявления, и второго дома у них нет. Порог, назначенный после
  того, как число увидели, меряет автора, а не разбор (`08-VALIDATION.md`,
  прескриптивная врезка).
* **Канарейки формул.** «Гейт, зелёный без своей проверки, гейтом не является»
  (правило дома, `P8-23`). Метрика, которая не краснеет ни на чём, метрикой не
  является — поэтому у каждой из четырёх формул здесь названа обстановка, в
  которой она обязана упасть ниже единицы, и обстановка названа В ИМЕНИ узла.

**Маркера `eval` на этих узлах НЕТ, и это тоже решение.** Полоса `eval`
исключена из умолчания (`addopts = "-ra -m 'not eval'"`), потому что ей нужна
поднятая модель. Здесь модели не нужно ничего: формулы — чистые функции, а
пороги — разбор файла. Узел, живущий в выключенной полосе, не исполняется
никогда, поэтому прибор проверяется в БЫСТРОЙ полосе.
"""

from __future__ import annotations

import ast
import datetime as dt
import pathlib
import subprocess
import tomllib
from typing import Final

REPO: Final = pathlib.Path(__file__).resolve().parents[3]
EVAL_ROOT: Final = pathlib.Path(__file__).resolve().parent
THRESHOLDS_PATH: Final = EVAL_ROOT / "parse_thresholds.toml"

#: Пять чисел на четыре метрики, потому что целостность таблицы есть ДВЕ
#: величины (`D-04б`): топология и содержание ломаются раздельно, и порог у
#: каждой свой. Список закрытый и проверяется РАВЕНСТВОМ множеств.
THRESHOLD_KEYS: Final = (
    "text_coverage",
    "table_integrity_top",
    "table_integrity_con",
    "reading_order",
    "section_hierarchy",
)

#: Имена формул `metrics.py`. Живут здесь константой, а не импортом из модуля:
#: гейт обязан работать и на дереве, где `metrics.py` ещё не написан, иначе он
#: молчит ровно в тот момент, когда полезнее всего (образец —
#: `tests/boundary/test_span_source_kind.py`, разбор исходников вместо импорта).
METRIC_FUNCTIONS: Final = (
    "text_coverage",
    "table_integrity",
    "reading_order",
    "section_hierarchy",
)

#: Заголовок раздела докстроки, в котором каждая формула называет, чего она НЕ
#: ловит. Живёт константой, потому что утверждается узлом: граница прибора,
#: объявленная только прозой, исчезает при первой же правке докстроки.
BOUNDARY_HEADING: Final = "Чего не ловит:"

#: Концы шкалы, а не пороги. Каждая метрика — доля в `[0, 1]`: единица значит
#: «совпало полностью», ноль — «не совпало ничего. Сравнение с концом шкалы есть
#: утверждение о ФОРМУЛЕ («здесь обязано быть ровно совпадение»), а не
#: требование к качеству разбора. Порог — это любая другая граница, и у неё дом
#: ровно один: `parse_thresholds.toml`.
SCALE_ENDPOINTS: Final = (0.0, 1.0)

#: Порог — это ГРАНИЦА, то есть сравнение на порядок. Равенство с точным
#: ожидаемым значением (`доля == 0.75` на четырёх фрагментах, из которых один
#: неверен) — утверждение о формуле, и его гейт не трогает. Граница объявлена
#: узлом `test_the_scanner_declares_its_own_boundary`, а не только этой строкой.
ORDERING_OPS: Final = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


# ---------------------------------------------------------------------------
# Разбор: ищем второй дом порога
# ---------------------------------------------------------------------------
def _is_metric_call(node: ast.AST) -> bool:
    """Вызов одной из четырёх формул — по имени или через модуль."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in METRIC_FUNCTIONS
    if isinstance(func, ast.Attribute):
        return func.attr in METRIC_FUNCTIONS
    return False


def _names_bound_to_metric_results(tree: ast.AST) -> set[str]:
    """Имена, которым присвоен результат формулы.

    Оценка НАМЕРЕННО грубая — по всему модулю, без учёта областей видимости.
    Грубость здесь работает на строгость: лишнее имя в множестве делает гейт
    подозрительнее, а не слепее.
    """
    bound: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        value = node.value
        if value is None:
            continue
        if not any(_is_metric_call(inner) for inner in ast.walk(value)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            for sub in ast.walk(target):
                if isinstance(sub, ast.Name):
                    bound.add(sub.id)
    return bound


def _is_metric_value(node: ast.AST, bound: set[str]) -> bool:
    if _is_metric_call(node):
        return True
    if isinstance(node, ast.Name):
        return node.id in bound
    if isinstance(node, ast.Subscript):  # `table_integrity(...)[0]`, `pair[1]`
        return _is_metric_value(node.value, bound)
    return False


def _threshold_literal(node: ast.AST) -> float | None:
    """Числовой литерал, который является ПОРОГОМ, а не концом шкалы."""
    if not isinstance(node, ast.Constant):
        return None
    if isinstance(node.value, bool) or not isinstance(node.value, int | float):
        return None
    number = float(node.value)
    return None if number in SCALE_ENDPOINTS else number


def find_threshold_comparisons(source: str, filename: str) -> list[str]:
    """Сравнения результата формулы с пороговым литералом — «путь:строка: текст».

    Разбор `ast`, а не регулярка: имя функции в тексте докстроки не есть её
    вызов. Гейт, краснеющий о собственное пояснение, в этом проекте наступал —
    `Pitfall 5` фазы 7, четыре срабатывания за один план, — и каждый раз
    заканчивался ослаблением проверки.
    """
    tree = ast.parse(source, filename=filename)
    bound = _names_bound_to_metric_results(tree)
    hits: list[str] = []
    lines = source.splitlines()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for op, left, right in zip(node.ops, operands[:-1], operands[1:], strict=True):
            if not isinstance(op, ORDERING_OPS):
                continue
            for first, second in ((left, right), (right, left)):
                if _is_metric_value(first, bound) and _threshold_literal(second) is not None:
                    text = lines[node.lineno - 1].strip() if node.lineno <= len(lines) else ""
                    hits.append(f"{filename}:{node.lineno}: {text[:80]}")
                    break
    return hits


def scan_eval_tree() -> list[str]:
    """Весь каталог `tests/eval/` — Python-файлы, кроме кэша интерпретатора."""
    hits: list[str] = []
    for path in sorted(EVAL_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        hits.extend(
            find_threshold_comparisons(
                path.read_text("utf-8"), str(path.relative_to(REPO)).replace("\\", "/")
            )
        )
    return hits


def _commits_touching(relative_path: str) -> list[str]:
    """`git log --oneline -- <path>` — строки, по одной на коммит."""
    completed = subprocess.run(
        ["git", "log", "--oneline", "--", relative_path],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Пороги: пять чисел, дата объявления, единственный дом
# ---------------------------------------------------------------------------
def test_the_five_thresholds_are_declared_by_name_and_live_between_zero_and_one() -> None:
    """Пять порогов ПОИМЁННО, каждый — доля в `[0.0, 1.0]`.

    Поимённо, а не циклом по ключам файла: цикл без имён зелен и на файле, где
    порог переименовали, — он утверждает форму, а не состав.
    """
    declared = tomllib.loads(THRESHOLDS_PATH.read_text("utf-8"))

    assert isinstance(declared["text_coverage"], float)
    assert 0.0 <= declared["text_coverage"] <= 1.0, declared["text_coverage"]
    assert isinstance(declared["table_integrity_top"], float)
    assert 0.0 <= declared["table_integrity_top"] <= 1.0, declared["table_integrity_top"]
    assert isinstance(declared["table_integrity_con"], float)
    assert 0.0 <= declared["table_integrity_con"] <= 1.0, declared["table_integrity_con"]
    assert isinstance(declared["reading_order"], float)
    assert 0.0 <= declared["reading_order"] <= 1.0, declared["reading_order"]
    assert isinstance(declared["section_hierarchy"], float)
    assert 0.0 <= declared["section_hierarchy"] <= 1.0, declared["section_hierarchy"]

    numbers = {key for key, value in declared.items() if isinstance(value, float)}
    assert numbers == set(THRESHOLD_KEYS), numbers


def test_the_thresholds_say_when_they_were_declared_and_that_it_was_before_the_first_run() -> None:
    """`declared_at` разбирается как дата, `declared_before_first_run` — правда.

    Без даты утверждение «порог объявлен до числа» опирается на память. С датой
    оно опирается на файл, а неизменность файла стережёт отдельный узел ниже.
    """
    declared = tomllib.loads(THRESHOLDS_PATH.read_text("utf-8"))
    assert declared["declared_before_first_run"] is True
    parsed = dt.date.fromisoformat(str(declared["declared_at"]))
    assert parsed <= dt.date.today(), parsed


def test_no_threshold_has_a_second_home_anywhere_in_the_eval_tree() -> None:
    """Порог приходит из файла или не приходит вовсе.

    Разбор всего `tests/eval/`: ни одного сравнения результата формулы
    `metrics.py` с пороговым числовым литералом. Число, вписанное в узел,
    сделало бы `parse_thresholds.toml` украшением.
    """
    hits = scan_eval_tree()
    assert hits == [], "порог живёт вторым домом:\n  " + "\n  ".join(hits)


def test_the_scanner_finds_a_planted_threshold_comparison() -> None:
    """Канарейка единственного дома. Случай №4 каталога проб.

    Без неё узел выше зелен на дереве, где сравнений нет ВОВСЕ, — то есть
    зелен по причине, не имеющей отношения к его предмету.
    """
    planted = "def check(page, parsed):\n    assert text_coverage(page, parsed) >= 0.9\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits
    assert "0.9" in hits[0] or "text_coverage" in hits[0], hits


def test_the_scanner_finds_a_threshold_routed_through_a_variable() -> None:
    """Вторая половина канарейки: порог, пропущенный через имя, тоже находится.

    Гейт, который ловит только `f(...) >= 0.9`, обходится одной строкой
    присваивания — и тогда он охраняет стиль записи, а не факт.
    """
    planted = (
        "def check(page, parsed):\n"
        "    top, con = table_integrity(page, parsed)\n"
        "    assert top > 0.87\n"
    )
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits


def test_the_scanner_declares_its_own_boundary() -> None:
    """Что гейт НЕ ловит, сказано узлом, а не только прозой.

    Три обстановки, каждая законна:

    * имя формулы в докстроке или комментарии — это пояснение, а не вызов;
    * сравнение с концом шкалы (`== 1.0`, `< 1.0`) — утверждение о формуле;
    * равенство точному ожидаемому значению — тоже утверждение о формуле.

    Гейт, краснеющий на любой из трёх, будет ослаблен в первый же неудобный
    день, и вместе с ним ослабнет настоящая проверка.
    """
    prose = (
        "def check(page, parsed):\n"
        '    """Здесь мог бы стоять text_coverage(page, parsed) >= 0.9."""\n'
        "    # и здесь тоже: reading_order(a, b) > 0.8\n"
        "    score = text_coverage(page, parsed)\n"
        "    assert score < 1.0\n"
        "    top, con = table_integrity(page, parsed)\n"
        "    assert con == 1.0\n"
        "    assert section_hierarchy(a, b) == 0.75\n"
    )
    assert find_threshold_comparisons(prose, "prose.py") == []


def test_the_thresholds_file_was_touched_exactly_once() -> None:
    """Неизменность порога — историей коммитов, а не памятью.

    `git log --oneline -- parse_thresholds.toml` обязан давать РОВНО один
    коммит. Правка любого из пяти чисел после того, как число разбора увидели,
    добавит второй — и узел покраснеет.

    **Почему не `git diff`.** Сравнение без ссылки пусто в тот же миг, как
    правку закоммитили: оно охраняет ровно ту минуту, когда охранять нечего.

    **Граница узла, и она объявлена здесь.** Он ловит ПРАВКУ, а не подмену
    истории: переписанная история (`rebase`, `amend`, `reset`) вернёт счёт к
    единице, и это не его предмет. Пробу, показывающую его красноту, ставят на
    отдельной ветке — см. `08-01-SUMMARY.md`.
    """
    commits = _commits_touching("backend/tests/eval/parse_thresholds.toml")
    assert len(commits) == 1, (
        "порог правили после объявления — коммитов не один:\n  " + "\n  ".join(commits)
    )


def test_the_commit_counter_can_actually_count_past_one(tmp_path: pathlib.Path) -> None:
    """Канарейка счётчика коммитов: механизм умеет вернуть два.

    Без неё узел выше зелен и в том случае, когда `git log` молча отдаёт пустой
    вывод (нет репозитория, неверный путь, сломанный вызов) — а «ноль» и «один»
    он бы тогда не различал вовсе.
    """
    run = lambda *args: subprocess.run(  # noqa: E731 - короче любой обёртки
        ["git", *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    run("init", "-q")
    run("config", "user.email", "probe@example.invalid")
    run("config", "user.name", "probe")
    target = tmp_path / "thresholds.toml"

    target.write_text("text_coverage = 0.95\n", encoding="utf-8")
    run("add", "thresholds.toml")
    run("commit", "-q", "-m", "declare")

    target.write_text("text_coverage = 0.10\n", encoding="utf-8")
    run("add", "thresholds.toml")
    run("commit", "-q", "-m", "lower the bar after seeing the number")

    counted = subprocess.run(
        ["git", "log", "--oneline", "--", "thresholds.toml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert len([line for line in counted.stdout.splitlines() if line.strip()]) == 2


# ---------------------------------------------------------------------------
# Канарейки формул: у каждой названа обстановка, в которой она обязана упасть
# ---------------------------------------------------------------------------
#: Страница набора в двух видах: эталонная и та, из которой разбор выбросил
#: абзац. Обстановка одна на несколько узлов, поэтому объявлена рядом, а не
#: переписана в каждом.
_PAGE = (
    "4.1. Исполнитель выполняет работы в срок, согласованный сторонами.\n"
    "4.2. Заказчик принимает работы по акту.\n"
    "4.3. Оплата производится в течение десяти банковских дней.\n"
)
_PAGE_WITHOUT_A_PARAGRAPH = (
    "4.1. Исполнитель выполняет работы в срок, согласованный сторонами.\n"
    "4.3. Оплата производится в течение десяти банковских дней.\n"
)

#: Сетка договорной таблицы: три строки, два столбца.
_GRID = (
    ("Этап 1", "1 000 000,00"),
    ("Этап 2", "2 500 000,00"),
    ("Этап 3", "400 000,00"),
)
#: ТА ЖЕ сетка, разъехавшаяся на одну строку: второй столбец сполз вниз.
#: Значения все на месте, места у них другие — это провал ТОПОЛОГИИ при
#: здоровом СОДЕРЖАНИИ, и сводное число его спрятало бы.
_GRID_SHIFTED_BY_ONE_ROW = (
    ("Этап 1", ""),
    ("Этап 2", "1 000 000,00"),
    ("Этап 3", "2 500 000,00"),
    ("", "400 000,00"),
)


def test_text_coverage_is_one_on_the_same_page_and_falls_when_a_paragraph_is_dropped() -> None:
    """(а) Покрытие текста: обстановка — выброшенный разбором абзац."""
    from tests.eval.metrics import text_coverage

    intact = text_coverage(_PAGE, _PAGE)
    assert intact == 1.0, intact

    lost = text_coverage(_PAGE, _PAGE_WITHOUT_A_PARAGRAPH)
    assert lost < 1.0, lost
    assert lost > 0.0, lost


def test_text_coverage_applies_the_one_declared_whitespace_normalisation_to_both_sides() -> None:
    """Нормализация — ЧАСТЬ ПРИБОРА, и она одна.

    Неназванная нормализация позволяет метрике расти от правки нормализатора:
    достаточно начать схлопывать что-нибудь ещё, и число поедет вверх, ничего
    не сказав о разборе. Поэтому объявленная нормализация ровно одна — любая
    последовательность пробельных символов становится одним пробелом, края
    обрезаются, — и она применяется к ОБОИМ аргументам.
    """
    from tests.eval.metrics import text_coverage

    ragged = "  4.1.\tИсполнитель\n\n   выполняет   работы.  "
    tidy = "4.1. Исполнитель выполняет работы."
    score = text_coverage(tidy, ragged)
    assert score == 1.0, score


def test_table_integrity_separates_topology_from_content() -> None:
    """(б) НЕСУЩАЯ канарейка фазы: две величины, а не одна.

    Сетка, сдвинутая на одну строку, обязана дать `Con == 1.0` при `Top < 1.0`.
    Обе половины в ОДНОМ узле, потому что утверждение здесь одно: сводное число
    спрятало бы провал топологии за здоровым содержанием. Проба срывом на сам
    прибор — вернуть из `table_integrity` среднее из двух чисел: этот узел
    обязан покраснеть, и если он зелен, метрика меряет не то, ради чего `D-04б`
    потребовал двух величин.
    """
    from tests.eval.metrics import table_integrity

    top_intact, con_intact = table_integrity(_GRID, _GRID)
    assert top_intact == 1.0, top_intact
    assert con_intact == 1.0, con_intact

    top, con = table_integrity(_GRID, _GRID_SHIFTED_BY_ONE_ROW)
    assert con == 1.0, con
    assert top < 1.0, top
    assert top > 0.0, top


def test_table_integrity_content_falls_when_a_cell_value_is_lost() -> None:
    """Вторая обстановка таблицы: значение ячейки пропало.

    Без неё `Con` доказан только сверху (`== 1.0`) и был бы зелен у формулы,
    которая всегда возвращает единицу.
    """
    from tests.eval.metrics import table_integrity

    mangled = (("Этап 1", "1 000 000,00"), ("Этап 2", ""), ("Этап 3", "400 000,00"))
    top, con = table_integrity(_GRID, mangled)
    assert con < 1.0, con
    assert top < 1.0, top


def test_reading_order_falls_when_two_blocks_swap_places() -> None:
    """(в) Порядок чтения: обстановка — переставленные блоки (две колонки)."""
    from tests.eval.metrics import reading_order

    expected = ("b1", "b2", "b3", "b4")
    assert reading_order(expected, expected) == 1.0

    swapped = ("b1", "b3", "b2", "b4")
    score = reading_order(expected, swapped)
    assert score < 1.0, score


def test_reading_order_falls_when_a_block_disappears_entirely() -> None:
    """Второе утверждение, и оно отдельное: блок пропал ЦЕЛИКОМ.

    Ровно то, чего не умеет Kendall τ: коэффициент ранговой корреляции требует
    совпадения МНОЖЕСТВА блоков, а страница без текстового слоя не попадает в
    выдачу `extract_pdf` вовсе (Ловушка 1). NED переживает и вставки, и
    удаления, поэтому формула — NED, а не τ.
    """
    from tests.eval.metrics import reading_order

    expected = ("b1", "b2", "b3", "b4")
    lost = ("b1", "b2", "b4")
    score = reading_order(expected, lost)
    assert score < 1.0, score
    assert score > 0.0, score


def test_reading_order_is_blind_to_what_is_inside_the_blocks() -> None:
    """Объявленная слепая зона порядка чтения, и она утверждается узлом.

    Метрика сравнивает ПОСЛЕДОВАТЕЛЬНОСТЬ идентификаторов, а не тексты: блок с
    искажённым содержимым, стоящий на своём месте, даёт единицу. Это не дефект
    формулы — это разделение труда с покрытием текста, и оно обязано быть
    видимым, иначе зелёный порядок чтения прочтут как «страница разобрана».
    """
    from tests.eval.metrics import reading_order

    assert reading_order(("b1", "b2"), ("b1", "b2")) == 1.0


def test_section_hierarchy_falls_when_a_fragment_gets_the_neighbouring_number() -> None:
    """(г) Иерархия разделов: обстановка — номер соседнего раздела у фрагмента.

    Четыре фрагмента, у одного номер соседнего раздела ⇒ ровно три четверти.
    Число точное, а не граница: это утверждение о ФОРМУЛЕ («доля фрагментов с
    верным номером»), а не порог качества разбора. Порог живёт в
    `parse_thresholds.toml` и больше нигде.
    """
    from tests.eval.metrics import section_hierarchy

    expected = {"f1": "4.1", "f2": "4.2", "f3": "4.2.1", "f4": "5"}
    assert section_hierarchy(expected, expected) == 1.0

    drifted = {"f1": "4.1", "f2": "4.2", "f3": "4.2.2", "f4": "5"}
    assert section_hierarchy(expected, drifted) == 0.75


def test_section_hierarchy_counts_a_fragment_without_a_number_as_wrong() -> None:
    """Вторая обстановка: фрагмент, у которого номера раздела не оказалось.

    Разбор, потерявший заголовок раздела, отдаёт фрагмент без номера. Считать
    это «не ошибкой» значило бы поощрять молчание: метрика выросла бы ровно от
    того, что разбор перестал отвечать.
    """
    from tests.eval.metrics import section_hierarchy

    expected = {"f1": "4.1", "f2": "4.2"}
    assert section_hierarchy(expected, {"f1": "4.1"}) == 0.5
    assert section_hierarchy(expected, {"f1": "4.1", "f2": None}) == 0.5


def test_every_formula_names_in_its_docstring_what_it_does_not_catch() -> None:
    """Граница прибора объявлена прозой — и вот узел на неё.

    Докстрока, называющая только предмет метрики, читается как «метрика ловит
    всё»; именно так сводное число и попадает в отчёт. Поэтому у каждой из
    четырёх формул в докстроке обязан стоять раздел с тем, чего она НЕ ловит, —
    и его снятие красит этот узел.
    """
    import tests.eval.metrics as metrics

    missing = []
    for name in METRIC_FUNCTIONS:
        doc = getattr(metrics, name).__doc__ or ""
        if BOUNDARY_HEADING not in doc:
            missing.append(name)
    assert missing == [], f"формулы без объявленной границы: {missing}"


def test_the_instrument_imports_nothing_outside_the_standard_library() -> None:
    """Новых зависимостей у прибора ноль, и это утверждается разбором.

    `python-Levenshtein`, `rapidfuzz` и родня не ставятся: расстояние
    редактирования — тридцать строк, а лишний пакет в поставке продукта,
    который тиражируется, стоит дороже этих строк.
    """
    import tests.eval.metrics as metrics

    source = pathlib.Path(metrics.__file__).read_text("utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])

    allowed = {"__future__", "collections", "typing", "itertools"}
    assert imported <= allowed, f"прибор притащил зависимость: {sorted(imported - allowed)}"
