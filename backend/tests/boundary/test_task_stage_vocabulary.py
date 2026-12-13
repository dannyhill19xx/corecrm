"""Слово «этап» — у задачи, «стадия» — у сделки: серверная половина единого списка (P12.2-20).

``12.2-UI-SPEC § Русский язык`` пункт 2: у фазы ОДИН список запрещённых слов, общий для секции
«Фаза 12.2» в ``copy.ts`` и для этого узла. Он применяется к строкам задач и этапов задач:
«стади» там нет — этап задачи не стадия сделки, а «канбан», «таск», «колонка», «статус»,
«приоритет», «лимит» и прочие — вокабуляр чужих трекеров, который интерфейс фазы не говорит.
Обратная половина — строки стадий сделок не говорят «этап» (их держит список фазы 10 с
«этап», ``copy.test.ts``): два предмета — два слова, оба под узлом.

**Что читается.** Строковые константы ``Final`` уровня модуля (разбор ``ast``, без исполнения
и без импорта — форма ``test_operator_strings.py``) с кириллицей: это тексты, которые доезжают
до экрана, журнала и CLI. SQL-литералы и докстроки не читаются — первые латиницей, вторые
объясняют, ПОЧЕМУ слово не говорится, и узел, красный на объяснении самого себя, сначала
сужают, а потом выключают.

**Перепись модулей — закрытая, а не «что найдётся».** Сторона этапов — ``app/tasks/stages.py``
и модули команд ``task_stage.*``; сторона стадий — ``app/deals/stages.py`` и модули команд
``stage.*``. Глоб, нашедший меньше модулей, чем объявлено, краснеет: узел, читающий ноль
файлов, зелен на любом дереве. Модули ``task.move_stage`` и ``task.reorder`` встали в
:data:`TASK_STAGE_MODULES` правками, которые их завели (план ``12.2-06``), — каждый своим глобом в
:data:`TASK_STAGE_GLOBS`.

**Сверка литерала с клиентским** (план ``12.2-04``, форма ``test_design_no_score.py``):
:func:`test_the_banned_pattern_is_the_client_literal` читает объявление
``PHASE12_2_FORBIDDEN`` в ``frontend/src/lib/copy.test.ts`` ТЕКСТОМ и требует тело выражения,
равное :data:`BANNED_PATTERN`, и флаги ``iu``. Слово, добавленное в один дом и забытое во
втором, красит этот узел в любом порядке правки. Там же — пара отказа и тела диалога:
:data:`LAST_WORKING_STAGE` сервера РАВЕН ``TASK_STAGE_REMOVE_LAST_BODY`` клиента (отказ
объявлен строкой диалога Экрана 43, а не погашенной кнопкой).

**Проба срывом** (записана в ``12.2-03-SUMMARY.md``): текст ``NAME_EMPTY`` стадий,
подставленный в ``TASK_STAGE_NAME_EMPTY`` (то есть общий валидатор без набора предложений),
краснит :func:`test_no_task_stage_string_says_a_banned_word` и называет константу.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

#: ``backend/src/corecrm/app`` — файл лежит в ``backend/tests/boundary``.
APP: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app"

#: ``frontend/src/lib`` — дом клиентского литерала (``copy.test.ts``) и строки диалога
#: (``copy.ts``). Владелец обоих — фронтенд (план ``12.2-04``), читатель — этот узел.
FRONTEND_LIB: Final[Path] = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib"

#: Объявление клиентского литерала: имя и форма ``/…/iu`` одной строкой — контракт с этим
#: узлом. Тело выражения — первая группа, флаги — вторая.
CLIENT_LITERAL: Final = re.compile(
    r"^const PHASE12_2_FORBIDDEN =\s*/(?P<body>[^\n]+)/(?P<flags>[a-z]*)\s*$", re.MULTILINE
)

#: Объявление тела диалога «последний рабочий этап» в ``copy.ts``: строка в одинарных кавычках.
CLIENT_LAST_BODY: Final = re.compile(
    r"^export const TASK_STAGE_REMOVE_LAST_BODY =\s*'(?P<text>[^'\n]*)'", re.MULTILINE
)

#: Единый список запрещённых слов фазы — ОДНИМ литералом, дословно ``12.2-UI-SPEC`` § Русский
#: язык п. 2 (в клиенте — ``/…/iu``). Регистр снимает флаг, а не перечисление: «Стадия» и
#: «СТАДИЯ» — одно слово. Просмотр назад — начало слова: «борд» внутри «абордажа» не «борд».
#: Одна физическая строка намеренно (длина строки — ``noqa``): план ``12.2-04`` сверяет этот
#: литерал с клиентским текстом, и склейка двух литералов была бы вторым видом того же факта.
BANNED_PATTERN: Final = r"(?<![а-яёa-z])(стади|канбан|борд|таск|тикет|спринт|бэклог|wip|свимлейн|колонк|статус|приоритет|лимит|пайплайн)"  # noqa: E501
BANNED: Final = re.compile(BANNED_PATTERN, re.IGNORECASE)

#: Слово сделок не говорит слово задач: у стадии нет «этапа».
STAGE_OF_A_TASK: Final = re.compile("этап", re.IGNORECASE)

_CYRILLIC: Final = re.compile(r"[а-яё]", re.IGNORECASE)

#: Сторона этапов задач — модуль правил, пять команд состава (план ``12.2-03``), перенос задачи
#: между этапами и порядок внутри этапа (план ``12.2-06``): их отказы и заголовки говорят «этап».
TASK_STAGE_MODULES: Final[tuple[str, ...]] = (
    "tasks/stages.py",
    "commands/task_move_stage.py",
    "commands/task_reorder.py",
    "commands/task_stage_archive.py",
    "commands/task_stage_create.py",
    "commands/task_stage_init.py",
    "commands/task_stage_rename.py",
    "commands/task_stage_reorder.py",
)

#: Глобы стороны этапов задач. Перенос и порядок названы файлами: «task_*.py» захватил бы
#: ``task.create`` и ``task.close`` — команды задачи, а не этапа, — и перепись читала бы чужие
#: тексты.
TASK_STAGE_GLOBS: Final[tuple[str, ...]] = (
    "task_stage_*.py",
    "task_move_stage.py",
    "task_reorder.py",
)

#: Сторона стадий сделок — модуль правил и три команды состава воронки (план ``10-04``).
DEAL_STAGE_MODULES: Final[tuple[str, ...]] = (
    "deals/stages.py",
    "commands/stage_archive.py",
    "commands/stage_create.py",
    "commands/stage_reorder.py",
)


def final_strings(path: Path) -> dict[str, str]:
    """Строковые константы ``Final`` уровня модуля с кириллицей: имя → текст.

    f-строка читается постоянными частями, подстановка — ``{}``: число предела в тексте
    отказа — данные, а не слово.
    """
    found: dict[str, str] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)):
            continue
        annotation = ast.unparse(node.annotation)
        if not (annotation == "Final" or annotation.startswith("Final[")):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            text = value.value
        elif isinstance(value, ast.JoinedStr):
            text = "".join(
                part.value if isinstance(part, ast.Constant) else "{}" for part in value.values
            )
        else:
            continue
        if _CYRILLIC.search(text):
            found[node.target.id] = text
    return found


def _census(declared: tuple[str, ...], *globs: str) -> list[Path]:
    """Объявленные модули — и сверка с глобами каталога команд: новый модуль не пройдёт молча."""
    on_disk = {f"commands/{path.name}" for glob in globs for path in (APP / "commands").glob(glob)}
    commands = {module for module in declared if module.startswith("commands/")}
    assert on_disk == commands, (
        f"перепись модулей разошлась с деревом: объявлены {sorted(commands)}, на диске "
        f"{sorted(on_disk)} — новый модуль встаёт в перепись правкой, которая его заводит"
    )
    paths = [APP / module for module in declared]
    missing = [str(path) for path in paths if not path.is_file()]
    assert not missing, f"модулей переписи нет: {missing}"
    return paths


def test_the_banned_pattern_is_one_literal_and_bites() -> None:
    """Выражение ловит каждое слово списка с начала слова и в любом регистре — и не больше.

    Канарейка обеих сторон: узел, чьё выражение ничего не ловит, зелен на любом тексте.
    """
    for word in (
        "Стадия",
        "канбан",
        "Борд",
        "таски",
        "тикет",
        "спринт",
        "бэклог",
        "WIP",
        "свимлейн",
        "колонка",
        "Статус",
        "приоритет",
        "лимит",
        "пайплайн",
    ):
        assert BANNED.search(f"слово {word} в тексте"), word
    for lawful in ("Этап задачи изменён", "доска", "абордаж", "Финальный этап"):
        assert not BANNED.search(lawful), lawful


def test_the_banned_pattern_is_the_client_literal() -> None:
    """Один список на двух сторонах: тело клиентского выражения РАВНО серверному литералу.

    Равенство ТЕКСТА, а не множеств слов: перестановка, лишняя группа или другой просмотр
    назад — уже другое правило, и узел, сравнивающий только слова, остался бы зелёным.
    Флаги — ``iu``: без ``i`` «Стадия» с заглавной прошла бы клиентский узел, без ``u``
    класс ``[а-яё]`` в JavaScript читается не по символам.
    """
    source = (FRONTEND_LIB / "copy.test.ts").read_text(encoding="utf-8")
    found = CLIENT_LITERAL.findall(source)
    assert len(found) == 1, (
        "в copy.test.ts нет ровно одного объявления `const PHASE12_2_FORBIDDEN = /…/iu` "
        f"одной строкой (найдено {len(found)}): узел не может сверить единый список фазы"
    )
    body, flags = found[0]
    assert body == BANNED_PATTERN, (
        "единый список запрещённых слов разошёлся между сторонами (12.2-UI-SPEC § Русский "
        f"язык п. 2):\n  клиент: {body}\n  сервер: {BANNED_PATTERN}\nправится ОДНИМ коммитом "
        "в обоих домах"
    )
    assert flags == "iu", f"флаги клиентского выражения — {flags!r}, ожидались 'iu'"


def test_the_last_working_stage_refusal_is_the_dialog_body() -> None:
    """``LAST_WORKING_STAGE`` сервера дословно равен ``TASK_STAGE_REMOVE_LAST_BODY`` клиента.

    Отказ команды и тело диалога говорят об одном правиле (B2: рабочих этапов не меньше
    одного) — две формулировки разошлись бы на первой правке молча: диалог обещал бы одно,
    а строка ``role="alert"`` после гонки двух администраторов печатала бы другое.
    Константа сервера читается тем же разбором ``ast``, что и остальная перепись.
    """
    server = final_strings(APP / "tasks" / "stages.py").get("LAST_WORKING_STAGE")
    assert server, "в app/tasks/stages.py нет строковой константы Final LAST_WORKING_STAGE"
    found = CLIENT_LAST_BODY.findall((FRONTEND_LIB / "copy.ts").read_text(encoding="utf-8"))
    assert len(found) == 1, (
        "в copy.ts нет ровно одного объявления TASK_STAGE_REMOVE_LAST_BODY строкой в "
        f"одинарных кавычках (найдено {len(found)})"
    )
    assert found[0] == server, (
        f"отказ сервера и тело диалога разошлись:\n  сервер: {server}\n  клиент: {found[0]}"
    )


def test_the_census_reads_every_declared_module_and_finds_texts() -> None:
    """Перепись не слепа: каждая сторона читает свои модули, и текстов в них не ноль."""
    task_side = _census(TASK_STAGE_MODULES, *TASK_STAGE_GLOBS)
    deal_side = _census(DEAL_STAGE_MODULES, "stage_*.py")
    assert sum(len(final_strings(path)) for path in task_side) >= 15
    assert sum(len(final_strings(path)) for path in deal_side) >= 10


def test_no_task_stage_string_says_a_banned_word() -> None:
    """Ни одна строковая константа этапов задач не совпадает с единым списком фазы."""
    offenders = [
        f"{path.relative_to(APP).as_posix()}: {name} = {text!r}"
        for path in _census(TASK_STAGE_MODULES, *TASK_STAGE_GLOBS)
        for name, text in final_strings(path).items()
        if BANNED.search(text)
    ]
    assert offenders == [], (
        "строка этапов задач говорит словом из единого списка фазы (12.2-UI-SPEC § Русский "
        "язык п. 2) — у задачи «этап», а не «стадия», и не словарь чужих трекеров:\n  "
        + "\n  ".join(offenders)
    )


def test_no_deal_stage_string_says_stage_of_a_task() -> None:
    """Обратная половина: строки стадий сделок не говорят «этап» (Экран 36 не тронут)."""
    offenders = [
        f"{path.relative_to(APP).as_posix()}: {name} = {text!r}"
        for path in _census(DEAL_STAGE_MODULES, "stage_*.py")
        for name, text in final_strings(path).items()
        if STAGE_OF_A_TASK.search(text)
    ]
    assert offenders == [], "строка стадий сделок говорит «этап» — слово задач:\n  " + "\n  ".join(
        offenders
    )
