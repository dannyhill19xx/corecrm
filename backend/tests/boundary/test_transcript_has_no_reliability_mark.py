"""Пометки достоверности у расшифровки нет — ни в выдаче, ни в API, ни на экране.

**ЭТОТ ФАЙЛ И ЕСТЬ РЕШЕНИЕ, а не строка в документе.** Требование «ненадёжный
фрагмент помечается» (``09-UI-SPEC`` P9-13/P9-14) снято владельцем 2026-09-20
по ДВУМ замерам, а не по одному:

===============================  ==========  ============
признак                          AUC         разделимость
===============================  ==========  ============
``logprob``                      0.5018      **0.5018**
``non_blank_frame_share``        0.4139      **0.5861**
``segment_seconds``              0.4505      **0.5495**
===============================  ==========  ============

при требовании ``unreliable_separation_min = 0.90``. Числа лежат в
``backend/tests/eval/stt_measurement.toml`` (``[logprob]`` и
``[unreliable_signals]``), решение — там же, ключом ``decision``.

**Довод построения, снимающий главный страх.** «Галлюцинация на тишине» —
несущая опасность фазы — снята ВЫШЕ ПО ТЕЧЕНИЮ: детектор речи на тишине
сегментов не порождает вовсе, и это подтверждено на ОБОИХ признаках нулём
сегментов, а также прогоном БЕЗ детектора (ноль токенов). Помечать оказалось
нечего, а не нечем.

**Зачем гейт, если требование убрано текстом.** Требование, снятое правкой
документа, возвращается тихо: поле появляется в ответе на одну правку раньше,
чем строка, которая его рисует, и первую правку никто не замечает — дословно
довод соседнего гейта ``test_design_no_score.py``. Поэтому отсутствие записано
УЗЛОМ, и вернуть признак теперь можно только вместе с новым замером и правкой
этого файла.

**Что гейт стережёт и чего НЕ стережёт.**

* Стережёт **производителя**: поле у выдачи расшифровки воркера, имя в
  продуктовом коде бэкенда, поле схемы OpenAPI, слово на экране.
* НЕ стережёт **колонки** ``app.call_reply.unreliable`` и
  ``app.call_transcript.unreliable_count``: они лежат в применённой ревизии
  ``0031``, то есть в истории. Гейт, красный об уже применённую миграцию, красен
  навсегда — такой выключают. **Сами колонки сняты ревизией ``0033`` (план
  ``09-08``), и их отсутствие держит ДРУГОЙ узел** —
  ``tests/integration/test_telephony_schema.py::
  test_no_column_of_the_transcript_marks_a_fragment_as_doubtful``: он читает
  каталог поднятой базы, а не текст миграции, и потому не краснеет об историю.
  Здесь по-прежнему ловится появление ПИСАТЕЛЯ, и это две разные половины.
* НЕ стережёт **имена величин замера** (``unreliable_logprob_floor`` и
  соседей): они измерены, верны про свои признаки и живут в дереве ТЕСТОВ,
  которое здесь не разбирается. Их дом назван явно ниже.

**Разбор структуры, а не поиск подстроки** — то же правило и тот же довод, что у
соседнего гейта: гейт, красный на собственном объяснении, сначала сужают, потом
выключают. У кода читаются ИМЕНА (``ast``), у спецификации — текст ВНЕ
объявленного блока снятия, у экрана — исходники без каталога тестов.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.api.app import create_app
from tests.boundary.test_design_no_score import _names_of_the_document

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Выдача расшифровки — единственный дом распознавания. Читается ТЕКСТОМ, а не
#: импортом: колесо воркера рядом с бэкендом не ставится (``D-16``), и тот же
#: приём применяет ``test_worker_path_parity.py``.
WORKER_STT: Final[Path] = REPO_ROOT / "worker" / "src" / "corecrm_worker" / "stt.py"

#: Продуктовый код бэкенда. Миграции НЕ входят: см. заголовок.
BACKEND_SOURCES: Final[Path] = BACKEND_ROOT / "src" / "corecrm"

#: Исходники ЭКРАНА — продуктовые, без узлов.
#:
#: **Узлы исключены, и это решение, а не послабление.** Предмет гейта — экран, а
#: экран есть продуктовый код; узел, называющий запрещённое слово, суть сторож,
#: а не нарушение. Цена исключения названа: пометка, написанная ТОЛЬКО в узле,
#: гейтом не поймается — но такая пометка ничего не рисует, потому что
#: производителя ей взять неоткуда, а производителя ловят три соседних узла.
#:
#: Найдено первым же прогоном: `DocumentPages.test.tsx` объясняет, что в jsdom
#: «размеры прокрутки недостоверны», и слово это к достоверности расшифровки
#: отношения не имеет вовсе.
FRONTEND_SOURCES: Final[Path] = REPO_ROOT / "frontend" / "src"
FRONTEND_EXCLUDED_DIRS: Final = ("test",)
FRONTEND_EXCLUDED_SUFFIXES: Final = (".test.ts", ".test.tsx", ".d.ts")

#: Спецификация экранов фазы.
UI_SPEC: Final[Path] = REPO_ROOT / ".planning" / "phases" / "09-telephony" / "09-UI-SPEC.md"

#: Границы блоков, в которых спецификации РАЗРЕШЕНО называть снятое требование.
#: Без блока запись о снятии была бы невозможна: гейт краснел бы о неё саму.
#: Без границ — блок стал бы дырой, в которую требование вернули бы целиком.
#:
#: **Блоков НЕСКОЛЬКО, и это не послабление.** Требование жило в спецификации в
#: двадцати с лишним местах — правило, контракт, тексты, каркас, доступность,
#: приёмка, два открытых вопроса. Снятие обязано быть названо ТАМ, где оно
#: случилось: запись о снятии, собранная в одно место, оставляет двадцать
#: молчащих дыр, каждая из которых читается как «забыли дописать». Каждый блок
#: обязан нести все три числа — то есть цена лишнего блока та же, что цена
#: первого: без чисел он не проходит.
SPEC_REMOVED_OPEN: Final = "<!-- ТРЕБОВАНИЕ СНЯТО: начало -->"
SPEC_REMOVED_CLOSE: Final = "<!-- ТРЕБОВАНИЕ СНЯТО: конец -->"

#: Три измеренные разделимости — они обязаны быть названы в блоке снятия
#: ЧИСЛАМИ. Требование, снятое без чисел, через полгода читается как каприз.
SPEC_REQUIRED_NUMBERS: Final = ("0.5018", "0.5861", "0.5495", "0.90")

#: Имена пометки достоверности — закрытый список, объявленный ЗДЕСЬ.
#:
#: **Почему не слит с ``CONFIDENCE_SIGNALS`` соседнего гейта.** Тот запрещает
#: ЧИСЛО («уверенность не выражается величиной»), и запрет этот бессрочный. Здесь
#: запрещена БУЛЕВА ПОМЕТКА, и запрещена она по ЗАМЕРУ — то есть отменяема новым
#: замером. Слить два списка значило бы связать бессрочный запрет с отменяемым:
#: первый же пересмотр второго открыл бы первый.
#:
#: Список ловит имя и очевидные переименования. Он не ловит переименования
#: изобретательные — и не претендует: его дело сделать возврат ГРОМКИМ, а не
#: невозможным.
RELIABILITY_MARKS: Final = (
    "unreliable",
    "unreliability",
    "reliability",
    "trustworthiness",
    "untrustworthy",
    "doubtful",
    "dubious",
    "garbled",
    "misrecognized",
    "misrecognised",
    "lowquality",
    "low_quality",
)

#: Те же имена, какими их увидел бы ЧЕЛОВЕК на экране. Отдельный список, потому
#: что экран говорит по-русски, а поле — по-английски, и один список не покрыл бы
#: обе поверхности.
RELIABILITY_WORDS_ON_SCREEN: Final = (
    "ненадёжн",
    "ненадежн",
    "недостоверн",
    "сомнительн",
    "распознано плохо",
)

FIX: Final = (
    "требование «ненадёжный фрагмент помечается» СНЯТО владельцем 2026-09-20 по "
    "двум замерам: разделимость 0.5018 (logprob), 0.5861 и 0.5495 (признаки A8) "
    "при требовании 0.90. Вернуть пометку можно только вместе с НОВЫМ замером, "
    "который её подтвердит, и правкой этого гейта. Числа и решение — "
    "backend/tests/eval/stt_measurement.toml, раздел [unreliable_signals]"
)


def _python_names(source: str, filename: str) -> list[str]:
    """Имена, объявленные и употреблённые в модуле: поля, атрибуты, ключи, строки.

    Докстроки и комментарии в разбор не попадают — ровно затем, чтобы модуль,
    ОБЪЯСНЯЮЩИЙ отсутствие пометки, не был принят за её введение. Строковые
    константы читаются: имя колонки в SQL — это строка, и писатель, вставляющий
    в `unreliable`, иначе прошёл бы мимо.
    """
    tree = ast.parse(source, filename=filename)
    # `clean=False` НЕСУЩЕЕ: с умолчанием `ast.get_docstring` отдаёт строку,
    # прогнанную через `inspect.cleandoc`, а `ast.Constant.value` — сырую. Два
    # разных текста одной докстроки не совпадут ни разу, и всякий модуль,
    # ОБЪЯСНЯЮЩИЙ отсутствие пометки, был бы принят за её введение. Найдено
    # первым же прогоном: докстрока `Reply` покраснела о собственный довод.
    docstrings = {
        ast.get_docstring(node, clean=False)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
    }
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.append(node.id)
        elif isinstance(node, ast.Attribute):
            found.append(node.attr)
        elif isinstance(node, ast.arg):
            found.append(node.arg)
        elif isinstance(node, ast.keyword) and node.arg:
            found.append(node.arg)
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            found.append(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value not in docstrings:
                found.append(node.value)
    return found


def _offenders(names: list[str], where: str) -> list[tuple[str, str]]:
    return [
        (where, name) for name in names if any(mark in name.lower() for mark in RELIABILITY_MARKS)
    ]


def _names_of_the_worker_transcript() -> list[str]:
    """Имена из единственного дома распознавания — разбором, а не подстрокой."""
    assert WORKER_STT.is_file(), f"выдачи расшифровки нет: {WORKER_STT}"
    return _python_names(WORKER_STT.read_text("utf-8"), WORKER_STT.name)


def _names_of_the_backend() -> list[tuple[str, str]]:
    """Пары «файл → имя» по всему продуктовому коду бэкенда."""
    found: list[tuple[str, str]] = []
    for path in sorted(BACKEND_SOURCES.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        where = path.relative_to(REPO_ROOT).as_posix()
        found.extend((where, name) for name in _python_names(path.read_text("utf-8"), path.name))
    return found


def _lines_of_the_screen() -> list[tuple[str, str]]:
    """Пары «файл → строка» из исходников экрана, кроме каталога сторожей."""
    found: list[tuple[str, str]] = []
    for pattern in ("*.ts", "*.tsx"):
        for path in sorted(FRONTEND_SOURCES.rglob(pattern)):
            parts = path.relative_to(FRONTEND_SOURCES).parts
            if parts and parts[0] in FRONTEND_EXCLUDED_DIRS:
                continue
            if path.name.endswith(FRONTEND_EXCLUDED_SUFFIXES):
                continue
            where = path.relative_to(REPO_ROOT).as_posix()
            found.extend((where, line) for line in path.read_text("utf-8").splitlines())
    return found


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    """Документ приложения, а не закоммиченная копия: предмет — САМ API."""
    return dict(create_app().openapi())


# ---------------------------------------------------------------------------
# 1. Спецификация больше НЕ ТРЕБУЕТ пометки
# ---------------------------------------------------------------------------
def test_the_screen_specification_no_longer_asks_for_a_reliability_mark() -> None:
    """В ``09-UI-SPEC`` пометки нет нигде, кроме объявленного блока снятия.

    Половина решения, которую видит человек. Вторая половина — узлы ниже, и они
    про КОД: документ, поправленный без гейта, возвращается тихо, а гейт без
    документа оставляет следующего читателя гадать, почему поля нет.

    Блок снятия объявлен маркерами и обязан существовать: запись о снятии,
    которую можно удалить, ничем не отличается от отсутствия записи.
    """
    assert UI_SPEC.is_file(), f"спецификации экранов нет: {UI_SPEC}"
    text = UI_SPEC.read_text("utf-8")

    assert text.count(SPEC_REMOVED_OPEN) == text.count(SPEC_REMOVED_CLOSE), (
        f"маркеры блоков снятия не парны: открывающих {text.count(SPEC_REMOVED_OPEN)}, "
        f"закрывающих {text.count(SPEC_REMOVED_CLOSE)}"
    )
    assert text.count(SPEC_REMOVED_OPEN) >= 1, (
        f"в спецификации нет ни одного блока снятия требования ({SPEC_REMOVED_OPEN}): {FIX}"
    )

    outside_parts: list[str] = []
    rest = text
    blocks: list[str] = []
    while SPEC_REMOVED_OPEN in rest:
        head, rest = rest.split(SPEC_REMOVED_OPEN, 1)
        block, rest = rest.split(SPEC_REMOVED_CLOSE, 1)
        outside_parts.append(head)
        blocks.append(block)
    outside_parts.append(rest)

    for index, block in enumerate(blocks):
        for number in SPEC_REQUIRED_NUMBERS:
            assert number in block, (
                f"блок снятия №{index + 1} не называет число {number}: требование, "
                "снятое без чисел, через полгода читается как каприз"
            )

    outside = "".join(outside_parts).lower()
    offenders = sorted(
        {mark for mark in (*RELIABILITY_MARKS, *RELIABILITY_WORDS_ON_SCREEN) if mark in outside}
    )
    assert offenders == [], f"спецификация всё ещё требует пометки {offenders}: {FIX}"


# ---------------------------------------------------------------------------
# 2. Ни один читатель не ослеп — канарейка ТРЁХ разборов
# ---------------------------------------------------------------------------
def test_every_reader_of_this_gate_actually_read_something(document: dict[str, Any]) -> None:
    """Пустой разбор зелен по причине, не имеющей отношения к предмету.

    Четыре читателя, и у каждого проверено НЕПУСТОЕ и УЗНАВАЕМОЕ: имя, которое в
    его поверхности обязано быть. Иначе гейт остался бы зелёным на дереве, где
    путь разъехался и обход прошёл по пустоте, — случай №4 каталога проб.
    """
    worker = _names_of_the_worker_transcript()
    assert len(worker) > 100, f"из выдачи расшифровки прочитано {len(worker)} имён"
    assert "transcribe_track" in worker and "Reply" in worker, sorted(set(worker))[:20]

    backend = _names_of_the_backend()
    assert len(backend) > 5000, f"из кода бэкенда прочитано {len(backend)} имён"

    screen = _lines_of_the_screen()
    assert len(screen) > 1000, f"из исходников экрана прочитано {len(screen)} строк"

    fields = _names_of_the_document(document)
    assert len(fields) > 100, f"из схемы OpenAPI прочитано {len(fields)} имён"

    planted = _offenders(["unreliable", "text", "side"], "planted.py")
    assert planted == [("planted.py", "unreliable")], planted


# ---------------------------------------------------------------------------
# 3. Производителя пометки нет ни на одной из четырёх поверхностей
# ---------------------------------------------------------------------------
def test_the_transcript_the_worker_produces_carries_no_reliability_mark() -> None:
    """У выдачи расшифровки нет поля пометки — и это утверждение о КОДЕ.

    Поле, заведённое и всегда ложное, читается как «проверено и надёжно», то
    есть утверждает ровно то, чего ДВА замера не подтвердили.

    **Проба срывом:** добавить ``unreliable: bool = False`` в ``Reply`` — узел
    краснеет; убрать — зеленеет. Записана в SUMMARY плана ``09-04``.
    """
    offenders = _offenders(_names_of_the_worker_transcript(), WORKER_STT.name)
    assert offenders == [], f"{offenders}: {FIX}"


def test_no_product_code_of_the_backend_writes_a_reliability_mark() -> None:
    """Ни один модуль бэкенда не называет пометку — ни полем, ни строкой SQL.

    Строки читаются намеренно: имя колонки в запросе — это строка, и писатель,
    вставляющий в ``app.call_reply.unreliable``, прошёл бы мимо разбора имён.
    Колонки при этом существуют (ревизия ``0031``) и остаются сиротами — гейт
    ловит появление ПИСАТЕЛЯ, а не наличие колонки.
    """
    offenders = [
        (where, name)
        for where, name in _names_of_the_backend()
        if any(mark in name.lower() for mark in RELIABILITY_MARKS)
    ]
    assert offenders == [], f"{offenders}: {FIX}"


def test_no_field_of_the_api_carries_a_reliability_mark(document: dict[str, Any]) -> None:
    """Ни одно поле схемы и ни один параметр не назван пометкой достоверности."""
    offenders = [
        (where, name)
        for where, name in _names_of_the_document(document)
        if any(mark in name.lower() for mark in RELIABILITY_MARKS)
    ]
    assert offenders == [], f"{offenders}: {FIX}"


def test_no_screen_source_says_the_fragment_is_unreliable() -> None:
    """На экране нет ни поля пометки, ни слова о ненадёжности фрагмента.

    Два списка, потому что поверхности две: поле пишут по-английски, человеку
    говорят по-русски. Список из одного языка оставил бы вторую половину без
    сторожа — ровно тот дефект, который соседний гейт называет «наполовину
    выключенным запретом».
    """
    marks = (*RELIABILITY_MARKS, *RELIABILITY_WORDS_ON_SCREEN)
    offenders = [
        (where, line.strip()[:80])
        for where, line in _lines_of_the_screen()
        if any(mark in line.lower() for mark in marks)
    ]
    assert offenders == [], f"{offenders}: {FIX}"


# ---------------------------------------------------------------------------
# 4. Дом чисел назван — иначе «порога нет» прочтут как «ещё не нашли»
# ---------------------------------------------------------------------------
def test_the_measurement_says_the_mark_is_not_required_and_not_merely_absent() -> None:
    """Замер говорит ОБА: порога нет И признака больше не требуется.

    Без второй половины следующий читатель решит, что порог просто ещё не нашли,
    и заведёт третий замер — тот самый перебор на одном наборе, который находит
    шум. Поэтому решение лежит РЯДОМ С ЧИСЛАМИ, а не только в SUMMARY плана.

    Три ключа ``*_floor = "null"`` при этом НЕ тронуты и не удалены: они
    измерены и остаются верными про свои признаки.
    """
    import tomllib

    path = BACKEND_ROOT / "tests" / "eval" / "stt_measurement.toml"
    assert path.is_file(), f"замера нет: {path}"
    document = tomllib.loads(path.read_text("utf-8"))

    for key in (
        "unreliable_logprob_floor",
        "unreliable_non_blank_frame_share_floor",
        "unreliable_segment_seconds_floor",
    ):
        assert document[key] == "null", (key, document[key])

    signals = document["unreliable_signals"]
    decision = str(signals["decision"])
    assert signals["mark_required"] is False, signals["mark_required"]
    assert str(signals["decided_at"]).strip(), signals
    assert "снят" in decision.lower(), decision
    for number in ("0.5018", "0.5861", "0.5495", "0.90"):
        assert number in decision or number in str(signals.get("evidence", "")), (number, decision)


def test_the_marks_of_this_gate_are_declared_once_and_not_borrowed() -> None:
    """Список имён объявлен ЗДЕСЬ и не слит с бессрочным запретом на число.

    Канарейка границы: запрет на ЧИСЛО (``CONFIDENCE_SIGNALS``) бессрочен, запрет
    на ПОМЕТКУ отменяем новым замером. Слитые в один список, они отменялись бы
    вместе — и первый же пересмотр второго открыл бы первый.
    """
    from tests.boundary.test_design_no_score import _forbidden_names

    numbers = _forbidden_names()
    assert numbers, "соседний гейт перестал читать свой список"
    assert not (set(RELIABILITY_MARKS) & numbers), (
        f"списки пересеклись: {sorted(set(RELIABILITY_MARKS) & numbers)}. Запрет на "
        "число и запрет на пометку имеют разный срок жизни и разные основания"
    )
    assert not any(re.search(r"\s", mark) for mark in RELIABILITY_MARKS), RELIABILITY_MARKS
