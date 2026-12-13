"""Прибор фазы 9 ДО первого числа: пороги, их единственный дом, их история.

Здесь нет ни одной дорожки и ни одного распознанного слова. Узлы этого модуля
про ПРИБОР, а не про распознавание, и родов у них четыре:

* **Узлы порогов.** Шесть чисел объявлены ДО первого прогона, лежат отдельным
  файлом с датой объявления, и второго дома у них нет. Порог, назначенный после
  того, как число увидели, меряет автора, а не распознавание.
* **Узлы истории.** «Объявлен до» — это утверждение о ПОРЯДКЕ КОММИТОВ, и
  проверяется оно `git log`, а не памятью и не `git diff`: сравнение без ссылки
  пусто в тот же миг, как правку закоммитили.
* **Узлы полосы.** Маркер `stt` и третий шаг `bin/corecrm-eval` — две половины
  одного механизма, живущие в разных файлах. Расхождение между ними молчит:
  исключённый маркер, который не зовёт никто, выглядит как исполненная работа.
* **Узлы рантайма и весов.** Установка распознавателя не сдвинула рантайм
  эмбеддера; веса лежат в контуре той ревизией, которую пиннит профиль железа; а
  отсутствие каталога весов означает ОТКАЗ, а не тихую загрузку 851 МиБ по сети
  из закрытого контура.

**Модуль живёт в дереве ВОРКЕРА, а файл порогов — в дереве бэкенда, и это не
непоследовательность.** Читать пороги будут узлы воркера (замер `09-03`,
выбор ветки `09-04`), а `backend/.venv` в этой фазе не при чём; дом порога при
этом остаётся тем же, что у фазы 8 (`backend/tests/eval/`), потому что второй
каталог порогов — это второй ответ на вопрос «где лежат требования».

**Маркера `stt` на узлах прибора НЕТ, и это решение.** Полоса `stt` исключена из
умолчания (`addopts = "-ra -m 'not sc1 and not sdoc and not stt'"`), потому что
ей нужны веса и минуты. Прибору не нужно ни весов, ни минут: разбор файла и
разбор исходников. Узел, живущий в выключенной полосе, не исполняется никогда,
поэтому прибор проверяется в ОБЫЧНОМ прогоне воркера.

**Исключений ровно два, и оба названы:** маркер `stt` несут
:func:`test_the_weights_the_lane_needs_are_in_the_contour` («мерить есть чем») и
:func:`test_the_weights_are_the_revision_the_profile_pinned` (2.08 ГиБ чтения с
диска — не бюджет быстрого прогона). Первый существует ещё и затем, чтобы полоса
не была ЗЕЛЁНЫМ НУЛЁМ УЗЛОВ: полоса без единого узла неотличима от непрогона, и
третий шаг `bin/corecrm-eval` свидетельствовал бы ни о чём.
"""

from __future__ import annotations

import ast
import datetime as dt
import subprocess
import tomllib
from pathlib import Path
from typing import Final

import pytest

from tests.stt_profile_support import delivered_stt_files, stt_pins_by_name

#: Корень репозитория. ОДНА константа: `worker/tests/x.py` → `worker/tests` →
#: `worker` → корень. Форма списана с `worker/tests/test_parse_branch.py`
#: дословно, вместе с доводом: второй способ добраться до корня разошёлся бы с
#: первым при первом же переносе файла.
REPO: Final = Path(__file__).resolve().parents[2]

#: Путь файла порогов ОТ КОРНЯ РЕПОЗИТОРИЯ — той же строкой, которую получает
#: `git log`. Две записи одного пути (одна для чтения, другая для истории)
#: разошлись бы молча, и узел истории стерёг бы не тот файл.
THRESHOLDS_RELATIVE: Final = "backend/tests/eval/stt_thresholds.toml"
THRESHOLDS_PATH: Final = REPO / THRESHOLDS_RELATIVE

#: Шесть чисел требования. Список закрытый и проверяется РАВЕНСТВОМ множеств:
#: перечисление без равенства зелено и на файле, куда дописали седьмое число.
THRESHOLD_KEYS: Final = (
    "rtfx_min",
    "wer_delta_upsample_max",
    "tone_must_beat_rnnt_by",
    "unreliable_separation_min",
    "silence_max_chars",
    "preemption_delay_seconds_max",
)

#: Два ключа объявления: КОГДА объявлено и ЧТО это было до первого прогона.
DECLARATION_KEYS: Final = ("declared_at", "declared_before_first_run")

#: Стемы имён ВЕЛИЧИН распознавания — закрытый список, и он живёт в узле, а не
#: импортируется: гейт обязан работать и на дереве, где кода замера ещё нет
#: вовсе (а его и нет — замер приезжает планом `09-03`). Гейт, который молчит до
#: появления своего предмета, молчит ровно в тот момент, когда полезнее всего.
#:
#: Сверка идёт ПО ТОКЕНАМ имени, а не вхождением подстроки, и это не стиль:
#: подстрока `wer` есть в слове `answer`, которым это дерево полно, и гейт на
#: подстроке был бы красным о чужую переменную.
#:
#: **Два стема добавлены планом `09-04`, и оба — про числа, которые этот план
#: завёл в реестре воркера.** `logprob` стережёт РАЗВИЛКУ: замер `09-03`
#: записал `unreliable_logprob_floor = "null"`, и всякое сравнение величины
#: logprob с числовым литералом в объявленных деревьях означает, что порог
#: всё-таки назначили — то есть ровно то, что `D-09-08` запрещает. `max_speech`
#: стережёт потолок VAD-сегмента: он ВЫВЕДЕН замером (8.5332 = 2.0 × 4.2666), и
#: круглое число, вписанное рядом, отменило бы вывод.
#:
#: Оба стема добавлены ВМЕСТЕ с самими числами, а не после: гейт, отстающий от
#: предмета на один план, молчит ровно в тот момент, когда предмет заводят.
STT_METRIC_STEMS: Final = (
    "rtfx",
    "wer",
    "silence_chars",
    "separation",
    "preemption_delay",
    "logprob",
    "max_speech",
)

#: Деревья, которые разбираются. Три, и каждое названо поимённо: маска молча
#: перестала бы видеть каталог, добавленный без правки узла.
SCANNED_ROOTS: Final = (
    REPO / "worker" / "tests",
    REPO / "worker" / "src",
    REPO / "backend" / "tests" / "eval",
)

#: Чужие деревья внутри разбираемых.
PRUNED_DIRS: Final = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})

#: Порог — это ГРАНИЦА, то есть сравнение НА ПОРЯДОК. Равенство точному
#: ожидаемому значению — утверждение о формуле, и его гейт не трогает.
ORDERING_OPS: Final = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


# ---------------------------------------------------------------------------
# Чтение файла порогов — с ГРОМКИМ отказом
# ---------------------------------------------------------------------------
def declared() -> dict[str, object]:
    """Разобранный файл порогов. Отсутствие файла — отказ, а не пустой словарь.

    Молчаливое умолчание здесь означало бы узлы, зелёные на дереве БЕЗ порогов,
    то есть ровно тот «зелёный на непрогоне», против которого написан весь
    модуль.
    """
    if not THRESHOLDS_PATH.is_file():
        raise AssertionError(
            f"файла порогов нет: {THRESHOLDS_PATH}\n"
            "Он кладётся ОДНИМ коммитом планом 09-01 и больше не правится. "
            "Без него ни один узел этого модуля не утверждает ничего."
        )
    return tomllib.loads(THRESHOLDS_PATH.read_text("utf-8"))


# ---------------------------------------------------------------------------
# Разбор: ищем второй дом порога
# ---------------------------------------------------------------------------
def _is_metric_name(name: str) -> bool:
    """Имя величины распознавания — по ТОКЕНАМ, с поимённым исключением ключей.

    Ключи самого файла порогов исключены поимённо: `rtfx_min` — это ОБЪЯВЛЕННЫЙ
    порог, и сравнение объявленного порога с чем угодно есть утверждение о
    файле, а не второй дом измеренной величины. Без исключения узел красил бы
    собственную проверку типов.
    """
    low = name.lower()
    if low in THRESHOLD_KEYS or low in DECLARATION_KEYS:
        return False
    for stem in STT_METRIC_STEMS:
        if (
            low == stem
            or low.startswith(f"{stem}_")
            or low.endswith(f"_{stem}")
            or f"_{stem}_" in low
        ):
            return True
    return False


def _is_metric_value(node: ast.AST, bound: frozenset[str]) -> bool:
    """Выражение, значение которого есть ВЕЛИЧИНА распознавания.

    Четыре формы, и четвёртая — та, в которой второй дом появился бы на самом
    деле: `measured["rtfx"]`. Замер `09-03` порождает машиночитаемый файл, и
    сравнение его ключа с литералом выглядит как чтение данных, а не как
    вписанный порог.
    """
    if isinstance(node, ast.Name):
        return node.id in bound or _is_metric_name(node.id)
    if isinstance(node, ast.Attribute):
        return _is_metric_name(node.attr) or _is_metric_value(node.value, bound)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and _is_metric_name(func.id):
            return True
        if isinstance(func, ast.Attribute) and _is_metric_name(func.attr):
            return True
        return False
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            if _is_metric_name(key.value):
                return True
        return _is_metric_value(node.value, bound)
    return False


def _names_bound_to_metric_values(tree: ast.AST) -> frozenset[str]:
    """Имена, которым присвоена величина распознавания.

    Оценка НАМЕРЕННО грубая — по всему модулю, без учёта областей видимости.
    Грубость работает на строгость: лишнее имя делает гейт подозрительнее, а не
    слепее. Гейт, ловящий только `measured["rtfx"] >= 2.0`, обходится одной
    строкой присваивания — и тогда он охраняет стиль записи, а не факт.
    """
    bound: set[str] = set()
    empty: frozenset[str] = frozenset()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        value = node.value
        if value is None:
            continue
        if not any(_is_metric_value(inner, empty) for inner in ast.walk(value)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            for sub in ast.walk(target):
                if isinstance(sub, ast.Name):
                    bound.add(sub.id)
    return frozenset(bound)


def _numeric_literal(node: ast.AST) -> float | None:
    """Числовой литерал справа или слева от сравнения.

    **Исключения нуля здесь НЕТ, и это отличие от гейта фазы 8 названо, а не
    унаследовано молча.** Там ноль и единица были концами шкалы долей, и
    сравнение с ними было утверждением о формуле. Здесь главный порог фазы —
    `silence_max_chars` — И ЕСТЬ НОЛЬ: символов на чистой тишине разрешено
    ровно ноль. Исключив ноль, гейт перестал бы видеть ровно то число, ради
    которого фаза меряет тишину.

    Цена исключения названа: проверка вида `assert rtfx > 0` («величина
    положительна») здесь незаконна и обязана быть записана иначе — равенством,
    `is not None` или сравнением с прочитанным порогом.

    **ОТРИЦАТЕЛЬНЫЙ ЛИТЕРАЛ РАЗБИРАЕТСЯ ОТДЕЛЬНО, и это находка плана `09-04`, а
    не аккуратность.** В `ast` `-0.5126` — это не `Constant`, а `UnaryOp(USub,
    Constant)`, и гейт, смотревший только на `Constant`, был слеп к знаку минус
    ЦЕЛИКОМ. Для порогов фазы это ничего не значило (все шесть неотрицательны),
    а для величины, которую фаза 9 завела следующей, значит всё: **logprob
    отрицателен всегда**, и всякий назначенный ему порог был бы записан именно
    отрицательным литералом. То есть гейт молчал бы ровно о том числе, ради
    запрета которого стем `logprob` и добавлен (`D-09-08`).

    Найдено канарейкой `test_the_scanner_finds_a_planted_logprob_comparison`:
    она была красной с находками `[]` до этой правки.
    """
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        inner = _numeric_literal(node.operand)
        if inner is None:
            return None
        return -inner if isinstance(node.op, ast.USub) else inner
    if not isinstance(node, ast.Constant):
        return None
    if isinstance(node.value, bool) or not isinstance(node.value, int | float):
        return None
    return float(node.value)


def find_threshold_comparisons(source: str, filename: str) -> list[str]:
    """Сравнения величины распознавания с числовым литералом — «путь:строка: текст».

    Разбор `ast`, а не регулярка: имя величины в тексте докстроки не есть её
    сравнение. Гейт, краснеющий о собственное пояснение, в этом дереве
    наступал — `Pitfall 5` фазы 7, четыре срабатывания за один план, — и каждый
    раз заканчивался ослаблением проверки.
    """
    tree = ast.parse(source, filename=filename)
    bound = _names_bound_to_metric_values(tree)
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
                if _is_metric_value(first, bound) and _numeric_literal(second) is not None:
                    text = lines[node.lineno - 1].strip() if node.lineno <= len(lines) else ""
                    hits.append(f"{filename}:{node.lineno}: {text[:80]}")
                    break
    return hits


def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if not (set(path.parts) & PRUNED_DIRS))


def scan_declared_trees() -> tuple[list[str], int]:
    """Разбор трёх объявленных деревьев: находки и ЧИСЛО разобранных файлов.

    Число возвращается вторым значением намеренно: «находок нет» и «разбирать
    было нечего» — разные исходы, и узел обязан их различать. Гейт, обошедший
    ноль файлов, зелен по причине, не имеющей отношения к его предмету.
    """
    hits: list[str] = []
    seen = 0
    for root in SCANNED_ROOTS:
        for path in _python_files(root):
            seen += 1
            where = path.relative_to(REPO).as_posix()
            hits.extend(find_threshold_comparisons(path.read_text("utf-8"), where))
    return hits, seen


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
# Пороги: шесть чисел, два ключа объявления, типы ПОИМЁННО
# ---------------------------------------------------------------------------
def test_the_six_thresholds_are_declared_by_name_and_typed_one_by_one() -> None:
    """Шесть чисел ПОИМЁННО, с типом каждого.

    Поимённо, а не циклом по ключам файла: цикл без имён зелен и на файле, где
    порог переименовали, — он утверждает форму, а не состав.

    Тип проверяется потому, что он несёт смысл: пять величин — доли и секунды
    (`float`), шестая — СЧЁТ СИМВОЛОВ (`int`). `silence_max_chars = 0.0` читался
    бы как «ноль целых», и следующий читатель законно спросил бы, что такое
    полсимвола.
    """
    numbers = declared()

    assert isinstance(numbers["rtfx_min"], float), numbers["rtfx_min"]
    assert isinstance(numbers["wer_delta_upsample_max"], float)
    assert isinstance(numbers["tone_must_beat_rnnt_by"], float)
    assert isinstance(numbers["unreliable_separation_min"], float)
    assert isinstance(numbers["preemption_delay_seconds_max"], float)

    chars = numbers["silence_max_chars"]
    assert isinstance(chars, int) and not isinstance(chars, bool), chars

    declared_numbers = {
        key
        for key, value in numbers.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }
    assert declared_numbers == set(THRESHOLD_KEYS), declared_numbers


def test_the_thresholds_say_when_they_were_declared_and_that_it_was_before_the_first_run() -> None:
    """`declared_at` разбирается как дата, `declared_before_first_run` — правда.

    Без даты утверждение «порог объявлен до числа» опирается на память. С датой
    оно опирается на файл, а неизменность файла стережёт отдельный узел ниже.
    """
    numbers = declared()
    assert numbers["declared_before_first_run"] is True
    parsed = dt.date.fromisoformat(str(numbers["declared_at"]))
    assert parsed <= dt.date.today(), parsed


def test_the_thresholds_file_declares_nothing_but_the_eight_keys() -> None:
    """Состав файла — ровно восемь ключей, ни одним больше.

    Лишний ключ здесь — это либо замер, заехавший в файл требования (и тогда
    порядок «сначала порог» сломан), либо число без узла-читателя (и тогда оно
    неотличимо от забытого).
    """
    assert set(declared()) == set(THRESHOLD_KEYS) | set(DECLARATION_KEYS), sorted(declared())


# ---------------------------------------------------------------------------
# Единственный дом: разбор трёх деревьев
# ---------------------------------------------------------------------------
def test_no_stt_threshold_has_a_second_home_in_any_declared_tree() -> None:
    """Порог приходит из файла или не приходит вовсе.

    Разбор `worker/tests/`, `worker/src/` и `backend/tests/eval/`: ни одного
    сравнения величины распознавания с числовым литералом. Число, вписанное в
    узел, сделало бы `stt_thresholds.toml` украшением.
    """
    hits, _ = scan_declared_trees()
    assert hits == [], "порог распознавания живёт вторым домом:\n  " + "\n  ".join(hits)


def test_the_scan_actually_read_the_three_trees() -> None:
    """«Находок нет» отличается от «разбирать было нечего».

    Без этого узла предыдущий зелен и на дереве, где путь разъехался и обход
    прошёл по пустоте, — то есть зелен по причине, не имеющей отношения к его
    предмету (случай №4 каталога проб).
    """
    for root in SCANNED_ROOTS:
        assert root.is_dir(), f"разбираемое дерево не найдено: {root}"
    _, seen = scan_declared_trees()
    assert seen >= len(SCANNED_ROOTS), seen


def test_the_scanner_finds_a_planted_threshold_comparison() -> None:
    """Канарейка единственного дома. Случай №4 каталога проб.

    Без неё узел выше зелен на дереве, где сравнений нет ВОВСЕ, — то есть зелен
    по причине, не имеющей отношения к его предмету.
    """
    planted = "def check(measured):\n    assert measured['rtfx'] >= 2.0\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits
    assert "2.0" in hits[0], hits


def test_the_scanner_finds_a_threshold_routed_through_a_variable() -> None:
    """Вторая половина канарейки: порог, пропущенный через имя, тоже находится.

    Гейт, который ловит только `measured['rtfx'] >= 2.0`, обходится одной
    строкой присваивания — и тогда он охраняет стиль записи, а не факт.
    """
    planted = "def check(measured):\n    value = measured['rtfx']\n    assert value > 2.0\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits


def test_the_scanner_finds_the_zero_that_guards_silence() -> None:
    """Третья половина канарейки, и она про ГЛАВНОЕ число фазы.

    `silence_max_chars` объявлен НУЛЁМ. Гейт фазы 8 исключал ноль как конец
    шкалы долей; унаследуй это правило здесь — и вписанный литералом порог
    тишины стал бы невидим ровно в том месте, ради которого фаза тишину и
    меряет.
    """
    planted = "def check(silence_chars):\n    assert silence_chars <= 0\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits


def test_the_scanner_declares_its_own_boundary() -> None:
    """Что гейт НЕ ловит, сказано узлом, а не только прозой.

    Три обстановки, каждая законна:

    * имя величины в докстроке или комментарии — пояснение, а не сравнение;
    * сравнение с ИМЕНЕМ, прочитанным из файла порогов, — это и есть
      единственный разрешённый способ сравнивать;
    * сравнение ключа САМОГО файла порогов (`rtfx_min`) с числом — утверждение
      о файле, а не второй дом измеренной величины; иначе гейт красил бы
      собственную проверку типов.

    Гейт, краснеющий на любой из трёх, будет ослаблен в первый же неудобный
    день, и вместе с ним ослабнет настоящая проверка.
    """
    legitimate = (
        "def check(measured, thresholds):\n"
        '    """Здесь мог бы стоять measured[\'rtfx\'] >= 2.0."""\n'
        "    # и здесь тоже: wer_delta > 0.05\n"
        "    assert measured['rtfx'] >= thresholds['rtfx_min']\n"
        "    assert thresholds['rtfx_min'] > 0.0\n"
        "    assert measured['wer_delta'] == 0.05\n"
    )
    assert find_threshold_comparisons(legitimate, "legitimate.py") == []


def test_the_scanner_is_not_fooled_by_the_word_answer() -> None:
    """`answer` содержит `wer`, и гейт обязан это пережить.

    Сверка по токенам, а не вхождением подстроки. Без узла правило живёт в
    комментарии, а комментарий не краснеет.
    """
    innocent = (
        "def check(answer, lower_bound):\n    assert answer > 0.5\n    assert lower_bound < 1.0\n"
    )
    assert find_threshold_comparisons(innocent, "innocent.py") == []


# ---------------------------------------------------------------------------
# История: один коммит
# ---------------------------------------------------------------------------
def test_the_thresholds_file_was_touched_exactly_once() -> None:
    """Неизменность порога — историей коммитов, а не памятью.

    `git log --oneline -- stt_thresholds.toml` обязан давать РОВНО один коммит.
    Правка любого из шести чисел после того, как число распознавания увидели,
    добавит второй — и узел покраснеет.

    **Почему не `git diff`.** Сравнение без ссылки пусто в тот же миг, как
    правку закоммитили: оно охраняет ровно ту минуту, когда охранять нечего.

    **Граница узла, и она объявлена здесь.** Он ловит ПРАВКУ, а не подмену
    истории: переписанная история (`rebase`, `amend`, `reset`) вернёт счёт к
    единице, и это не его предмет. Проба, показывающая его красноту, записана
    в `09-01-SUMMARY.md` номером коммита и его откатом.
    """
    commits = _commits_touching(THRESHOLDS_RELATIVE)
    assert len(commits) == 1, (
        "порог правили после объявления — коммитов не один:\n  " + "\n  ".join(commits)
    )


def test_the_commit_counter_can_actually_count_past_one(tmp_path: Path) -> None:
    """Канарейка счётчика коммитов: механизм умеет вернуть два.

    Без неё узел выше зелен и в том случае, когда `git log` молча отдаёт пустой
    вывод (нет репозитория, неверный путь, сломанный вызов) — а «ноль» и «один»
    он бы тогда не различал вовсе.
    """

    def run(*args: str) -> None:
        subprocess.run(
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
    target = tmp_path / "stt_thresholds.toml"

    target.write_text("rtfx_min = 2.0\n", encoding="utf-8")
    run("add", "stt_thresholds.toml")
    run("commit", "-q", "-m", "declare")

    target.write_text("rtfx_min = 0.5\n", encoding="utf-8")
    run("add", "stt_thresholds.toml")
    run("commit", "-q", "-m", "lower the bar after seeing the number")

    counted = subprocess.run(
        ["git", "log", "--oneline", "--", "stt_thresholds.toml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert len([line for line in counted.stdout.splitlines() if line.strip()]) == 2, counted.stdout


# ---------------------------------------------------------------------------
# Полоса: маркер И третий шаг входа — обе половины, сверенные ТЕКСТОМ
# ---------------------------------------------------------------------------
def _entry_worker_lane_markers(entry: str) -> list[str]:
    """Маркеры, которыми `bin/corecrm-eval` зовёт сьют ВОРКЕРА.

    Разбор построчный и с двумя условиями сразу: строка обязана звать pytest И
    обязана делать это в дереве воркера. Без второго условия сюда попал бы
    `-m eval` первого шага, и сверка с `addopts` ВОРКЕРА стала бы сверкой с
    чужим манифестом.

    Комментарии отбрасываются: шапка того же файла называет `-m stt`, объясняя,
    зачем шаг нужен, и гейт, считающий пояснение вызовом, покраснел бы о
    собственную прозу (`Pitfall 5` фазы 7).
    """
    markers: list[str] = []
    for line in entry.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "uv run pytest" not in stripped:
            continue
        if "$REPO_ROOT/worker" not in stripped:
            continue
        tokens = stripped.split()
        for index, token in enumerate(tokens):
            if token == "-m" and index + 1 < len(tokens):
                markers.append(tokens[index + 1])
    return markers


def _addopts_excluded_markers(addopts: str) -> set[str]:
    """Маркеры, исключённые выражением `-m 'not a and not b'` в `addopts`."""
    needle = " -m "
    at = addopts.find(needle)
    if at < 0:
        return set()
    rest = addopts[at + len(needle) :].strip()
    if not rest or rest[0] not in "'\"":
        return set()
    quote = rest[0]
    closing = rest.find(quote, 1)
    if closing < 0:
        return set()
    expression = rest[1:closing]
    return {
        part.split()[1]
        for part in expression.split(" and ")
        if part.strip().startswith("not ") and len(part.split()) > 1
    }


def _worker_pytest_config() -> dict[str, object]:
    manifest = REPO / "worker" / "pyproject.toml"
    assert manifest.is_file(), manifest
    config = tomllib.loads(manifest.read_text("utf-8"))
    return dict(config["tool"]["pytest"]["ini_options"])


def test_the_lane_marker_the_entry_runs_is_the_one_addopts_excludes() -> None:
    """Маркер шага входа = маркер, исключённый в `addopts`. Сверка ТЕКСТОМ.

    **Зачем узел, а не внимательность.** Маркер без полосы — прибор, который не
    запускают; полоса без маркера — минуты на каждом полном прогоне. Обе
    половины правятся в разных файлах и разными людьми, и расхождение молчит:
    исключённый маркер, который не зовёт никто, выглядит ровно как исполненная
    работа.

    Образец — `backend/tests/unit/test_harness.py::
    test_the_lane_entry_asserts_that_the_acceptance_gate_ran`, включая правило
    «защита от вакуумности»: вход без единого вызова pytest означает не
    «правило выполнено», а «файл выпотрошен».
    """
    entry = REPO / "bin" / "corecrm-eval"
    assert entry.is_file(), f"вход полосы исчез из дерева: {entry}"

    called = _entry_worker_lane_markers(entry.read_text("utf-8"))
    assert called, (
        f"в {entry.name} нет ни одного вызова pytest в дереве воркера — "
        "вход перестал запускать полосы воркера, и утверждать по нему нечего"
    )

    options = _worker_pytest_config()
    excluded = _addopts_excluded_markers(str(options["addopts"]))
    assert "stt" in excluded, (
        f"addopts воркера не исключает `stt`: {options['addopts']!r}. Полоса "
        "без исключения — это минуты весов на каждом `pytest -q`"
    )
    assert "stt" in called, (
        f"{entry.name} не зовёт `-m stt` в дереве воркера: маркер исключён, а "
        "полоса не объявлена — прибор, который не запускают"
    )
    assert set(called) <= excluded, (
        f"вход зовёт маркеры {sorted(set(called) - excluded)}, которых нет в "
        "исключениях addopts: такой шаг гоняет узлы, уже прошедшие в обычном "
        "прогоне, и ничего нового не свидетельствует"
    )

    declared_markers = " ".join(str(item) for item in options["markers"])
    assert "stt:" in declared_markers, (
        "маркер `stt` не объявлен в markers: pytest примет его молча, а "
        "человек не узнает, что полоса значит"
    )


def test_the_marker_scanner_actually_reads_a_planted_step() -> None:
    """Канарейка сверки: разбор вынимает маркер из строки шага.

    Без неё узел выше зелен и в том случае, когда разбор сломан и возвращает
    пустой список по любой причине, — «ничего не нашёл» и «нечего находить» он
    бы тогда не различал.
    """
    planted = (
        "# комментарий зовёт uv run pytest -m fake в $REPO_ROOT/worker и не считается\n"
        'step "полоса"\n'
        '(cd "$REPO_ROOT/worker" && uv run pytest -m stt -q -rs) || fail "x"\n'
        "uv run pytest -m eval -q -rs\n"
    )
    assert _entry_worker_lane_markers(planted) == ["stt"], _entry_worker_lane_markers(planted)
    assert _addopts_excluded_markers("-ra -m 'not sc1 and not sdoc and not stt'") == {
        "sc1",
        "sdoc",
        "stt",
    }


def test_the_entry_sets_the_promotion_switch_the_worker_conftest_owns() -> None:
    """Имя переключателя во входе = имя, объявленное конфтестом воркера.

    Два объявления одного имени разошлись бы молча, и выключенным оказался бы
    тот, про который забыли. Поэтому имя объявлено в конфтесте ОДИН раз, а
    здесь сверяется с текстом входа.

    Граница названа отдельно: бэкендовый `CORECRM_EVAL_REQUIRE_LIVE` на сьют
    воркера не распространяется вовсе, и узел утверждает, что вход выставляет
    для воркера ИМЕННО воркерское имя, а не соседнее.
    """
    from tests.conftest import STT_REQUIRE_WEIGHTS_ENV

    entry = (REPO / "bin" / "corecrm-eval").read_text("utf-8")
    running = [
        line.strip()
        for line in entry.splitlines()
        if not line.strip().startswith("#")
        and "uv run pytest -m stt" in line
        and "$REPO_ROOT/worker" in line
    ]
    assert len(running) == 1, (
        f"строк, зовущих полосу stt в дереве воркера, не одна: {running}. Две "
        "команды с разными префиксами — это два режима под одним именем шага"
    )
    assert f"{STT_REQUIRE_WEIGHTS_ENV}=1" in running[0], (
        f"третий шаг не выставляет {STT_REQUIRE_WEIGHTS_ENV}=1 префиксом: "
        "полоса на машине без весов даст пропуск и exit 0, то есть «полоса "
        f"прошла» и «полосы не было» станут неразличимы. Строка: {running[0]!r}"
    )


def test_the_worker_skip_switch_is_not_the_backend_one() -> None:
    """Переключатель воркера — СВОЙ, и его двухрежимность проверяется функцией.

    Имя не равно бэкендовому намеренно: один выключатель на два дерева, про
    одно из которых он ничего не знает, оказался бы выключен именно там, где про
    него забыли. Проверяются ОБА исхода чистой функции — иначе «переключатель
    есть» было бы утверждением о константе, а не о механизме.
    """
    from tests.conftest import STT_REQUIRE_WEIGHTS_ENV, weights_required

    assert STT_REQUIRE_WEIGHTS_ENV != "CORECRM_EVAL_REQUIRE_LIVE"
    assert weights_required({STT_REQUIRE_WEIGHTS_ENV: "1"}) is True
    assert weights_required({STT_REQUIRE_WEIGHTS_ENV: "0"}) is False
    assert weights_required({STT_REQUIRE_WEIGHTS_ENV: ""}) is False
    assert weights_required({}) is False


def test_the_absence_of_weights_is_named_and_never_silent() -> None:
    """Причина пропуска называет, ЧЕГО нет, КУДА положить и ЧТО именно.

    Пропуск, не назвавший причину, в отчёте неотличим от пройденного узла. Два
    режима отсутствия проверяются порознь, потому что «переменная не задана» и
    «каталога нет» чинятся разными действиями, и причина, одинаковая для обоих,
    отправила бы читателя не туда.
    """
    from tests.conftest import MODELS_DIR_ENV, STT_WEIGHT_DIRS, stt_weights_absence

    unset = stt_weights_absence({})
    assert unset is not None and MODELS_DIR_ENV in unset, unset

    nowhere = stt_weights_absence({MODELS_DIR_ENV: str(REPO / "такого-каталога-нет")})
    assert nowhere is not None and "не существует" in nowhere, nowhere

    for name in STT_WEIGHT_DIRS:
        assert name in unset, f"причина не называет каталог {name}: {unset}"


@pytest.mark.stt
def test_the_weights_the_lane_needs_are_in_the_contour(stt_weights: Path) -> None:
    """ПЕРВОЕ утверждение полосы: мерить есть чем.

    Узел несёт маркер `stt` — единственный в этом модуле, — и несёт его по
    доводу, а не по привычке: полоса без единого узла зелена нулём, то есть
    неотличима от непрогона, и третий шаг `bin/corecrm-eval` свидетельствовал бы
    ни о чём. Веса нужны ему по-настоящему: он их находит и читает размер.

    Обе ветки лежат на диске ОДНОВРЕМЕННО, и это не расточительство: цена ветки
    fallback обязана быть названа ЧИСЛОМ (`09-03` меряет RTFx обеих), а не
    памятью о `STACK.md`.
    """
    from tests.conftest import STT_WEIGHT_DIRS

    for name in STT_WEIGHT_DIRS:
        directory = stt_weights / name
        assert directory.is_dir(), f"каталог весов не найден: {directory}"
        weights = [item for item in directory.rglob("*.onnx") if item.is_file()]
        assert weights, f"в {directory} нет ни одного файла .onnx — каталог есть, весов нет"
        for item in weights:
            assert item.stat().st_size > 0, f"пустой файл весов: {item}"


# ---------------------------------------------------------------------------
# Рантайм: установка не сдвинула чужой рантайм, и оффлайн — не обещание
# ---------------------------------------------------------------------------
#: Версия рантайма ONNX, на которой стоит ЭМБЕДДЕР (приехала с `fastembed`).
#: Пиннится литералом, потому что узел утверждает ИМЕННО неподвижность: диапазон
#: здесь означал бы «сдвинулся, но в пределах приличий», а приличия — не предмет.
EMBEDDER_ONNXRUNTIME: Final = "1.28.0"

#: Объявление распознавателя в манифесте воркера — ДОСЛОВНО, вместе с обеими
#: экстрами. Экстра, потерянная при правке, даёт `ImportError` в проде и ничего
#: в сьюте: `onnxruntime` уже стоит транзитивно и без `[cpu]`.
RECOGNISER_REQUIREMENT: Final = "onnx-asr[cpu,hub]==0.12.*"


def test_the_manifest_declares_the_recogniser_with_both_extras() -> None:
    """`onnx-asr[cpu,hub]==0.12.*` объявлен СВОЕЙ строкой манифеста воркера.

    Пакет, который импортируют и не объявляют, — это зависимость от чужого
    решения (дословный довод `fastembed`, `pypdf` и `pypdfium2` в этом же
    манифесте). Экстры названы поимённо: `cpu` — провайдер рантайма, `hub` —
    разрешение имени модели в набор файлов.
    """
    declared_requirements = _worker_project_dependencies()
    assert RECOGNISER_REQUIREMENT in declared_requirements, (
        f"в worker/pyproject.toml нет строки {RECOGNISER_REQUIREMENT!r}; "
        f"объявлено: {[item for item in declared_requirements if 'onnx' in item]}"
    )


def _worker_project_dependencies() -> list[str]:
    manifest = REPO / "worker" / "pyproject.toml"
    config = tomllib.loads(manifest.read_text("utf-8"))
    return [str(item) for item in config["project"]["dependencies"]]


def test_the_onnx_runtime_did_not_move_when_the_recogniser_arrived() -> None:
    """Распознаватель и эмбеддер делят ОДИН `onnxruntime`, и он не сдвинулся.

    **Зачем узел, а не запись в SUMMARY.** Ограничение `onnx-asr` —
    `onnxruntime!=1.24.1,!=1.25.*,!=1.26.0,>=1.18.1` — оставляет резолверу
    свободу, и молчаливый апгрейд рантайма сломал бы ЭМБЕДДЕР ради
    распознавателя. Такой отказ виден не как «онникс обновился», а как «поиск
    стал хуже», то есть не расследуется вовсе.

    Проверка идёт по УСТАНОВЛЕННОМУ окружению, а не по локу: лок говорит, что
    резолвер решил, а импорт — что процесс получил.
    """
    import onnx_asr
    import onnxruntime

    assert onnxruntime.__version__ == EMBEDDER_ONNXRUNTIME, (
        f"onnxruntime сдвинулся на {onnxruntime.__version__} при ожидаемом "
        f"{EMBEDDER_ONNXRUNTIME}: эмбеддер и распознаватель делят рантайм, и "
        "сдвиг ломает первый ради второго"
    )
    assert onnx_asr.__version__.startswith("0.12."), onnx_asr.__version__


def test_building_a_model_without_weights_refuses_loudly_instead_of_downloading(
    tmp_path: Path,
) -> None:
    """Каталог есть, весов нет — ГРОМКИЙ отказ с именем недостающего файла.

    Это исполнение `T-09-01-01`: «тихая загрузка у заказчика» читается как
    «долго стартует» и не расследуется никогда, а 851 МиБ по сети из закрытого
    контура не приедут вовсе — приедет таймаут без объяснения.

    Узел утверждает ТИП ошибки и ТЕКСТ: факт отказа сам по себе доказывает
    меньше, потому что отказать можно и по причине, не имеющей отношения к
    весам.
    """
    import onnx_asr

    empty = tmp_path / "gigaam-v3-onnx"
    empty.mkdir()

    with pytest.raises(FileNotFoundError) as refusal:
        onnx_asr.load_model("gigaam-v3-e2e-rnnt", empty)

    assert type(refusal.value).__name__ == "ModelFileNotFoundError", type(refusal.value)
    message = str(refusal.value)
    assert "v3_e2e_rnnt_encoder.onnx" in message, message
    assert str(empty) in message, message


def test_a_missing_weights_directory_is_what_would_send_the_loader_online() -> None:
    """НАХОДКА, которую нельзя оставить только в SUMMARY: оффлайн держит КАТАЛОГ.

    `onnx_asr.load_model` НЕ имеет параметра `offline` — проверено сигнатурой.
    Решение принимает `Resolver`: `offline = local_dir.exists()`. То есть
    существующий каталог означает «работать локально», а НЕСУЩЕСТВУЮЩИЙ —
    «скачать с Hugging Face».

    Следствие для контура названо здесь, а не в чужой голове: оффлайн держится
    не флагом в коде, а тем, что том с весами СМОНТИРОВАН. Опечатка в пути даёт
    не отказ, а загрузку — и узел утверждает именно это свойство, чтобы
    следующий план не принял его за невозможное.

    Сети узел не трогает: `Resolver` ничего не качает на конструировании.
    """
    import inspect

    from onnx_asr import loader
    from onnx_asr.resolver import Resolver

    assert "offline" not in inspect.signature(loader.load_model).parameters, (
        "у load_model появился параметр offline — следствие этого узла устарело, "
        "и оффлайн стоит держать флагом, а не существованием каталога"
    )

    class _Probe:
        @staticmethod
        def _get_model_files(quantization: str | None = None) -> dict[str, str]:
            return {"model": "не-важно.onnx"}

    existing = REPO  # любой существующий каталог
    missing = REPO / "такого-каталога-нет-09-01"
    assert not missing.exists(), missing

    assert Resolver(_Probe, "gigaam-v3-e2e-rnnt", existing).offline is True
    assert Resolver(_Probe, "gigaam-v3-e2e-rnnt", missing).offline is False, (
        "несуществующий каталог больше не означает «идти в сеть» — поведение "
        "изменилось, и вывод узла надо переписать по новому замеру"
    )


# ---------------------------------------------------------------------------
# Профиль железа: ревизия весов и слагаемое памяти
# ---------------------------------------------------------------------------
def _hardware_profile() -> dict[str, object]:
    path = REPO / "deploy" / "hardware-profile.toml"
    assert path.is_file(), path
    return tomllib.loads(path.read_text("utf-8"))


def test_the_hardware_profile_carries_the_stt_term_with_its_provenance() -> None:
    """Слагаемое STT названо в профиле, и у него есть провенанс.

    Профиль — единственное место, где числа железа лежат рядом с тем, откуда
    они взяты. Слагаемое без пометки `measured`/`declared` через полгода
    неотличимо от догадки, а тир LLM уже занимает ~8.8 ГиБ из порога 16: именно
    поэтому слагаемое обязано лежать ЗДЕСЬ, а не обнаружиться на первом звонке.
    """
    profile = _hardware_profile()

    peak = profile["memory"]["stt_peak_working_set_bytes"]  # type: ignore[index]
    assert isinstance(peak, int) and not isinstance(peak, bool), peak
    assert str(profile["memory"]["stt_rationale"]).strip(), "слагаемое без обоснования"  # type: ignore[index]

    provenance = profile["provenance"]
    assert isinstance(provenance, dict)
    for key in (
        "memory.stt_peak_working_set_bytes",
        "stt.rnnt_fp32_bytes",
        "stt.ctc_fp32_bytes",
        "stt.on_disk_total_bytes",
        "stt.sha256",
    ):
        assert key in provenance, f"у {key} нет строки провенанса"
        assert ("measured" in provenance[key]) or ("declared" in provenance[key]), provenance[key]


def test_the_profile_pins_both_branches_and_says_only_one_lives_in_memory() -> None:
    """Обе ветки припинены; про память сказано ПРЯМО, что живёт одна.

    Без этой строки следующий читатель сложит 851.1 и 844.9 МиБ и объявит фазу
    невлезающей. Утверждение проверяется текстом обоснования, а не памятью о
    том, что «мы же написали».
    """
    profile = _hardware_profile()
    stt = profile["stt"]
    assert isinstance(stt, dict)

    for key in ("rnnt_fp32_bytes", "ctc_fp32_bytes", "rnnt_int8_bytes", "ctc_int8_bytes"):
        value = stt[key]
        assert isinstance(value, int) and value > 1_000_000, (key, value)

    sums = stt_pins_by_name(profile)
    assert len(sums) >= 11, sorted(sums)
    for name, digest in sums.items():
        assert len(str(digest)) == 64, (name, digest)

    rationale = str(profile["memory"]["stt_rationale"])  # type: ignore[index]
    assert "В ПАМЯТИ" in rationale and "ОДНА" in rationale, rationale


@pytest.mark.stt
def test_the_weights_are_the_revision_the_profile_pinned(stt_weights: Path) -> None:
    """Каждый файл весов совпадает с `sha256`, записанным в профиль железа.

    Исполнение `T-09-01-02`: подменённая модель распознавания меняет СОДЕРЖАНИЕ
    истории клиента, и заметить это по поведению нельзя — транскрипт выглядит
    транскриптом. Прецедент прямо в профиле: sha256 GGUF в манифесте весов
    (`[weights.gguf]`) закрывает ту же угрозу у весов языковой модели.

    Пины — в двух разделах с одним домом у каждой суммы (план ``12.1-20``): файлы ветки
    поставки — по пути в манифесте весов, ветки замера — по имени в `[stt.sha256]`.

    Узел стоит в полосе `stt`, а не в быстром прогоне, и это решение: он читает
    2.08 ГиБ с диска. Сверка принадлежит УСТАНОВКЕ весов, а не старту процесса —
    ровно тот же довод, по которому профиль не сверяет сумму GGUF на каждом
    старте.
    """
    import hashlib

    profile = _hardware_profile()
    stt = profile["stt"]
    assert isinstance(stt, dict)
    measured = stt["sha256"]
    assert isinstance(measured, dict)
    delivered = delivered_stt_files(profile)

    pinned: dict[Path, str] = {stt_weights / path: digest for path, digest in delivered.items()}
    directories = sorted({path.parent for path in pinned})
    found_names: set[str] = set()
    for directory in directories:
        for item in sorted(directory.rglob("*")):
            if item.is_file() and item.name in measured:
                pinned[item] = str(measured[item.name])
                found_names.add(item.name)

    missing = sorted(set(measured) - found_names) + sorted(
        str(path) for path in pinned if not path.is_file()
    )
    assert not missing, f"профиль пиннит файлы, которых в контуре нет: {missing}"

    for path, expected in sorted(pinned.items()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert digest == expected, (
            f"{path.name}: на диске {digest}, профиль пиннит {expected} — веса "
            "подменены либо профиль устарел; и то и другое чинится не здесь"
        )


# ---------------------------------------------------------------------------
# Четыре величины полосы STT в реестре чисел воркера (план 09-04)
# ---------------------------------------------------------------------------
#
# **Почему они здесь, а не в `stt_thresholds.toml`.** Файл порогов несёт
# ТРЕБОВАНИЯ, объявленные до первого прогона, и его история — ровно один коммит.
# Эти четыре — СЛЕДСТВИЯ замера: два прочитаны из него прямо
# (`vad_max_speech_duration_s`, `unreliable_logprob_floor`), два равны тому, с
# чем замер прогонялся (`threads_intra_op`, `threads_inter_op`). Число,
# выводимое замером, не может жить в файле, у которого история один коммит, —
# это сказано в шапке самого файла порогов.
#
# **Почему они в реестре ВОРКЕРА, а не рядом с местом употребления.** Реестр,
# разложенный по местам употребления, невозможно сверить ни со спецификацией, ни
# с замером: узел, который это делает, обязан знать, ЧТО перечислять.

#: Имена, которые план `09-04` завёл в реестре. Список закрытый: перечисление
#: без проверки зелено и на реестре, из которого имя убрали.
STT_REGISTRY_NAMES: Final = (
    "STT_INTRA_OP_THREADS",
    "STT_INTER_OP_THREADS",
    "STT_VAD_MAX_SPEECH_SECONDS",
    "UNRELIABLE_LOGPROB_FLOOR",
)

#: Замер `09-03` — дом всех четырёх. Путь ОТ КОРНЯ, той же строкой, что у
#: продуктового модуля: два написания одного пути разошлись бы молча.
MEASUREMENT_RELATIVE: Final = "backend/tests/eval/stt_measurement.toml"
MEASUREMENT_PATH: Final = REPO / MEASUREMENT_RELATIVE


def measured() -> dict[str, object]:
    """Разобранный замер. Отсутствие файла — ОТКАЗ, а не пустой словарь.

    Тот же довод и та же форма, что у :func:`declared`: узел, зелёный на дереве
    без замера, утверждает не «сошлось», а «сверять было нечего».
    """
    if not MEASUREMENT_PATH.is_file():
        raise AssertionError(
            f"замера нет: {MEASUREMENT_PATH}\n"
            "Он порождается прогоном tests/test_stt_measure.py (план 09-03)."
        )
    return tomllib.loads(MEASUREMENT_PATH.read_text("utf-8"))


def test_the_four_numbers_of_the_stt_lane_live_in_the_registry_of_the_worker() -> None:
    """Четыре величины полосы объявлены В РЕЕСТРЕ и попали в `PHASE_NUMBERS`.

    Проверяются ОБА места, потому что они разные по роду: имя модуля — это то,
    чем пользуется продукт, а `PHASE_NUMBERS` — это то, что перечисляет реестр
    целиком (отчёт эвала, ответ о версии, узлы). Величина, объявленная и не
    попавшая в карту, невидима ровно для тех, кто сверяет реестр.
    """
    from corecrm_worker import numbers

    for name in STT_REGISTRY_NAMES:
        assert hasattr(numbers, name), (
            f"в реестре воркера нет {name}: величина полосы stt, объявленная по "
            "месту употребления, не сверяется с замером ничем"
        )
        assert name in numbers.PHASE_NUMBERS, (
            f"{name} объявлен и не попал в PHASE_NUMBERS — карта реестра перестала "
            "быть картой реестра"
        )
        assert getattr(numbers, name) == numbers.PHASE_NUMBERS[name], (
            f"{name}: объявление и карта разошлись — карта повторяет число, "
            "вместо того чтобы читать живой объект"
        )


def test_the_vad_ceiling_and_the_unreliable_floor_are_the_measured_ones() -> None:
    """Потолок сегмента и порог ненадёжного — ЧИСЛА ЗАМЕРА, а не круглые числа.

    **Потолок — ДИАПАЗОН, а не равенство, и это правка по находке.**
    `vad_max_speech_duration_s` ВЫВЕДЕН: порог вытеснения 2.0 с, умноженный на
    самый медленный из трёх прогонов по секундам РЕЧИ (4.2666), даёт 8.5332.
    Умолчание пакета (20 с) дало бы 4.7 с ожидания вместо объявленных двух.

    Равенство здесь было бы узлом, краснеющим НЕ НА ДЕФЕКТЕ: числитель этого
    потолка — секунды, а `D-09-07` измерил разброс МЕЖДУ прогонами в **22 %**
    при разбросе ВНУТРИ прогона меньше 1 %. Замер порождается прогоном и
    переписывается целиком; значит следующий же прогон полосы сдвинул бы правую
    часть равенства, и красным оказался бы продукт, в котором ничего не менялось.

    Замер называет своё число ПОТОЛКОМ дословно — «взять его или меньше, никогда
    больше», — и узел утверждает ровно это. Нижний конец диапазона — сам бюджет
    задержки (`preemption_delay_seconds_max`, 2.0 с), прочитанный из файла
    порогов: сегмент короче бюджета режет реплики чаще, а запаса по вытеснению
    уже не покупает. Оба конца ЧИТАЮТСЯ, ни один не набран литералом.

    **Порог ненадёжного.** Его НЕТ. В TOML нет значения `null`, поэтому замер
    пишет СТРОКУ «null» и рядом ключ `*_reason`; в реестре это `None`. Узел
    сверяет обе стороны: строку в замере и `None` в реестре. Число, назначенное
    здесь, красит узел и отправляет читателя в `D-09-08`.
    """
    from corecrm_worker import numbers

    document = measured()

    ceiling = float(str(document["vad_max_speech_duration_s"]))
    floor = float(str(declared()["preemption_delay_seconds_max"]))
    assert numbers.STT_VAD_MAX_SPEECH_SECONDS <= ceiling, (
        f"потолок сегмента в реестре {numbers.STT_VAD_MAX_SPEECH_SECONDS} БОЛЬШЕ "
        f"выведенного замером {ceiling}: задержка вытеснения превысит объявленные "
        f"{floor} с, и «вопрос человека вытесняет распознавание» станет неправдой"
    )
    assert numbers.STT_VAD_MAX_SPEECH_SECONDS >= floor, (
        f"потолок сегмента {numbers.STT_VAD_MAX_SPEECH_SECONDS} меньше самого "
        f"бюджета задержки ({floor} с): сегмент короче бюджета режет реплики чаще, "
        "а запаса по вытеснению уже не покупает"
    )

    assert document["unreliable_logprob_floor"] == "null", (
        "замер перестал говорить «числа не существует»: развилка изменилась, и "
        "решать её заново — не дело этого узла"
    )
    assert numbers.UNRELIABLE_LOGPROB_FLOOR is None, (
        f"порогу ненадёжного назначено {numbers.UNRELIABLE_LOGPROB_FLOOR!r} при "
        "замере «null»: разделимость 0.5018 при требовании 0.90 — см. D-09-08"
    )
    assert str(document["unreliable_logprob_floor_reason"]).strip(), (
        "у несуществующего числа пропал довод: пустой ключ читается как «забыли "
        "посчитать», а это находка, а не пропуск"
    )


def test_the_lane_threads_are_the_ones_the_measurement_ran_with() -> None:
    """Потоки продукта равны потокам, на которых сняты секунды замера.

    Это не украшение. Все числа RTFx и весь бюджет слота (105.4 с на
    14-минутный звонок) сняты при `intra_op_num_threads = 1`. Продукт, поднявший
    потоки, получил бы ДРУГИЕ секунды — и планирование очереди (`D-08-07`)
    опиралось бы на замер, которого больше нет.

    Обратное тоже верно и тоже важно: умолчание `onnxruntime` — ноль, то есть
    «по числу ядер». Один одновременный звонок при четырёх потоках занимает
    машину целиком, и `llama-server` рядом получает 1/N процессора.
    """
    from corecrm_worker import numbers

    section = measured()["rtfx"]
    assert isinstance(section, dict)
    assert numbers.STT_INTRA_OP_THREADS == section["threads_intra_op"], (
        f"продукт грузит {numbers.STT_INTRA_OP_THREADS} intra-потоков, а секунды "
        f"замера сняты на {section['threads_intra_op']}"
    )
    assert numbers.STT_INTER_OP_THREADS == section["threads_inter_op"], (
        f"продукт грузит {numbers.STT_INTER_OP_THREADS} inter-потоков, а секунды "
        f"замера сняты на {section['threads_inter_op']}"
    )


def test_the_scanner_finds_a_planted_logprob_comparison() -> None:
    """Канарейка НОВОГО стема: назначенный порог ненадёжного находится гейтом.

    Ровно та обстановка, которую запрещает `D-09-08`: кто-то берёт `p05` речевой
    выборки (−0.5126) за порог и пишет сравнение по месту. Без этого узла стем
    `logprob` добавлен и недоказан — то есть добавлен на веру.
    """
    planted = "def mark(segment):\n    return mean_logprob(segment) < -0.5126\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits
    assert "0.5126" in hits[0], hits


def test_the_scanner_finds_a_planted_segment_ceiling_comparison() -> None:
    """Канарейка второго нового стема: потолок сегмента, вписанный числом.

    Круглое «двадцать секунд» (умолчание пакета) или круглое «восемь» вместо
    выведенных 8.5332 — это отмена вывода, сделанная одной строкой. Гейт обязан
    её видеть.
    """
    planted = "def ok(max_speech_duration_s):\n    return max_speech_duration_s <= 20.0\n"
    hits = find_threshold_comparisons(planted, "planted.py")
    assert len(hits) == 1, hits


def test_the_product_and_the_fixture_name_the_same_models_dir_variable() -> None:
    """Каталог весов у продукта и у фикстуры назван ОДНОЙ переменной.

    Два имени одного каталога разошлись бы молча: узлы полосы нашли бы веса по
    своей переменной, продукт не нашёл бы их по своей, и «полоса зелёная» не
    означало бы «контур поднимется». Объявлений физически два (одно в дереве
    тестов, одно в продукте — импортировать друг друга им незачем), и согласие
    держит этот узел, а не договорённость.
    """
    from corecrm_worker import stt
    from tests.conftest import MODELS_DIR_ENV

    assert stt.MODELS_DIR_ENV == MODELS_DIR_ENV, (
        f"продукт читает {stt.MODELS_DIR_ENV!r}, а полоса ищет веса в {MODELS_DIR_ENV!r}"
    )
