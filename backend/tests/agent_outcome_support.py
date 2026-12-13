"""Единственный читатель закрытого словаря ``outcome`` — все семь его домов.

**Домов семь, и число получено ЗАМЕРОМ, а не памятью.** План ``06-23`` назвал
шесть и потребовал пересчитать ``grep``'ом; седьмой дом — ``Literal`` поля
``outcome`` команды ``agent.propose`` — найден пересчётом и в список плана не
входил. Ровно так же в фазе 5 у словаря ПРИЧИН остановки домов оказалось шесть
вместо четырёх, и оба лишних были куплены находкой, а не догадкой.

======================================  ====================================
дом                                     почему он отдельный
======================================  ====================================
``CHECK`` колонки ``agent_run.outcome``  строка с чужим исходом не вставится
``Outcome`` (StrEnum) в ``loop.py``      исход выбирает питон, словарь ему нужен
``AGENT_OUTCOMES`` в ``copy.ts``         человек читает слова, а не ключи
``05-UI-SPEC`` § Данные (подмножество)   документ приёмки фазы 5
``06-UI-SPEC`` § Данные (полный набор)   документ приёмки фазы 6
сводка ходов (три поверхности)           литерал в SQL ссылкой на ``Outcome``
                                         не является и разойдётся молча
``Literal`` поля ``agent.propose``       модель команды принимает ДВА из трёх
======================================  ====================================

**Зачем этот файл вообще существует.** У словаря ПРИЧИН остановки (``blocker``)
гейт по шести домам построен планом ``06-06``; у словаря ИСХОДОВ не было ни
одного — всю фазу. Расхождение накопилось молча и дожило до ПРИНЯТОГО
UI-контракта: ``06-UI-SPEC:374`` объявлял ``acted | gated | escalated |
nothing_to_do``, где ``proposed`` пропал, ``acted`` не существует нигде в
дереве, а ``gated`` — ключ словаря ПРИЧИН, который ровно эта фаза отделяла от
``not_confident`` отдельной задачей. Поймал это не прибор, а человек при разборе
остановленной задачи. Второй раз так не повезёт.

**База читается ИЗ БАЗЫ, а не из текста ревизии.** ``0014:237`` объявила ``CHECK``
инлайном внутри ``create table``, имени ему не дала — имя дал Postgres, — и
следующая ревизия переставит его так же, как ``0015``/``0018`` переставили
``CHECK`` причин остановки. Читатель, прибитый к имени файла ревизии, с этого дня
читал бы УСТАРЕВШИЙ набор и был бы зелен на нём. Поиск идёт по КОЛОНКЕ через
``pg_constraint.conkey``: на вопрос «какая ревизия действует» отвечает
применённая схема, а не догадка о порядке имён файлов. Тот же приём и та же
причина, что у словаря порогов политики (``test_agent_policy_dictionary``).

**Исключение ``ALREADY_RAN`` — ЧАСТЬ гейта, а не оговорка к нему.** Перечисление
``Outcome`` имеет ЧЕТЫРЕ члена при ТРЁХ ключах базы: ``already_ran`` — свойство
ДОСТАВКИ, а не хода, строки он не пишет, и в ``CHECK`` его нет НАМЕРЕННО. Список
не-ключей читается ИЗ ОБЪЯВЛЕНИЯ (:data:`~corecrm.app.agent.loop._RUN_OUTCOMES`),
а не зашит сюда: гейт, у которого исключение вписано в тест, чинят дописыванием
``already_ran`` в ограничение базы — то есть заводят исход, которого не бывает.

**Подмножество — законная форма дома, лишний ключ — нет.** Два дома объявляют
ДВА ключа из трёх (``05-UI-SPEC`` и ``Literal`` команды ``agent.propose``), и
сужение у обоих одно и то же: ``nothing_to_do`` строк ленты не порождает вовсе
(P5-08). Поэтому у них проверяется включение, а не равенство, — и вдобавок
взаимное согласие: сужают они по ОДНОМУ правилу и обязаны сужать одинаково.

**Защита от вакуумности — не украшение.** Читатель, вернувший пустое множество,
сделал бы гейт зелёным молча: пустое множество равно пустому, включается в любое
и вычитается из любого без остатка. Поэтому каждый читатель, не нашедший своего
объявления, поднимает ``AssertionError`` с текстом, который говорит, что делать.
Тот же приём и та же причина, что у ``test_the_parser_is_not_blind`` в
``tests/boundary/test_agent_action_labels.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final, Literal, get_args, get_origin

import psycopg
from psycopg.rows import TupleRow

from corecrm.app.agent.loop import _RUN_OUTCOMES, Outcome
from corecrm.app.commands.agent_propose import AgentPropose
from corecrm.app.queries.agent_runs import AgentRunSummary
from tests.boundary.test_agent_action_labels import object_pairs

__all__ = [
    "AGENT_RUNS_SOURCE",
    "COPY_DECLARATION",
    "COPY_TS",
    "OPENAPI_JSON",
    "OUTCOME_COLUMN",
    "OUTCOME_TABLE",
    "SUBSET_RULE",
    "SUMMARY_FRAME",
    "SUMMARY_SCHEMA",
    "UI_SPEC_05",
    "UI_SPEC_06",
    "command_outcomes",
    "copy_outcomes",
    "database_outcomes",
    "declared_non_keys",
    "declared_outcome_keys",
    "openapi_summary_outcomes",
    "spec_outcomes",
    "spec_row_outcomes",
    "spec_row_text",
    "summary_model_outcomes",
    "summary_sql_outcomes",
]

#: ``parents[1]`` — ``backend/``: файл лежит в ``backend/tests``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[1]

#: ``parents[2]`` — корень репозитория.
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Таблица и колонка, чей ``CHECK`` и есть словарь. Имя колонки едет в запрос
#: каталога: поиск идёт ПО КОЛОНКЕ, а не по имени ограничения, которого нет.
OUTCOME_TABLE: Final = "app.agent_run"
OUTCOME_COLUMN: Final = "outcome"

#: Словарь строк интерфейса. Живёт у потребителя контракта — там же, где
#: ``openapi.json``, и по той же причине.
COPY_TS: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

#: Имя объявления в ``copy.ts``.
COPY_DECLARATION: Final = "AGENT_OUTCOMES"

#: Контракт API, порождённый бэкендом и лежащий у фронтенда. Третья поверхность
#: дома «сводка ходов»: поля модели попадают сюда, а отсюда — в
#: ``frontend/src/lib/api-types.d.ts``, по которому фронтенд типизирован.
OPENAPI_JSON: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "openapi.json"

#: Имя схемы сводки в контракте.
SUMMARY_SCHEMA: Final = "AgentRunSummary"

#: Модуль сводки ходов — первая поверхность шестого дома: три литерала в SQL.
AGENT_RUNS_SOURCE: Final[Path] = (
    BACKEND_ROOT / "src" / "corecrm" / "app" / "queries" / "agent_runs.py"
)

#: Документ приёмки фазы 5 — дом-ПОДМНОЖЕСТВО (``proposed`` · ``escalated``).
UI_SPEC_05: Final[Path] = (
    REPO_ROOT / ".planning" / "phases" / "05-read-only-shadow" / "05-UI-SPEC.md"
)

#: Документ приёмки фазы 6 — дом полного набора из трёх.
UI_SPEC_06: Final[Path] = (
    REPO_ROOT / ".planning" / "phases" / "06-agent-write-rights" / "06-UI-SPEC.md"
)

#: Правило, которым сужение ОБЪЯВЛЕНО. Оба дома-подмножества сужают по нему и
#: только по нему: исход «предложений нет» строк ленты не порождает вовсе,
#: поэтому поверхности ЛЕНТЫ его и не знают. Ключ, пропавший из дома-подмножества
#: по любой другой причине, законным не становится — он просто перестаёт быть
#: виден этому гейту, и цену этого сужения платит взаимная сверка двух
#: подмножеств между собой (:func:`command_outcomes` против :func:`spec_outcomes`).
SUBSET_RULE: Final = "P5-08"

#: Поля сводки, которые исходами НЕ являются: ``runs`` — сумма трёх чисел,
#: ``since`` — левая граница окна. Вычитаются ПОИМЁННО, а не отбором по типу:
#: отбор «все целые» отдал бы ``runs`` за четвёртый исход, а отбор «всё, что
#: похоже на ключ» сделал бы читателя слепым к пропаже поля — то есть выключил
#: бы дом ровно в том направлении, ради которого он и заведён.
SUMMARY_FRAME: Final[frozenset[str]] = frozenset({"runs", "since"})

#: Как чинить. Читатель, который говорит «не нашёл», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "приведите семь домов к одному набору: CHECK колонки app.agent_run.outcome, "
    "Outcome в app/agent/loop.py, AGENT_OUTCOMES в frontend/src/lib/copy.ts, "
    "таблицы § Данные обоих UI-SPEC, сводку ходов "
    "(app/queries/agent_runs.py + openapi.json) и Literal поля outcome команды "
    "agent.propose"
)


def declared_outcome_keys() -> frozenset[str]:
    """Исходы, которыми ход может быть ЗАКРЫТ, — ключи словаря базы.

    Читается ``_RUN_OUTCOMES``, а не всё перечисление: у ``Outcome`` ЧЕТЫРЕ
    члена при трёх ключах, и разделение объявлено в самом модуле петли.
    """
    keys = frozenset(str(member) for member in _RUN_OUTCOMES)
    assert keys, (
        "_RUN_OUTCOMES в app/agent/loop.py пуст: словарь исходов перестал быть "
        f"объявленным, и гейт, вернувший пустое множество, выключился бы молча. {FIX}"
    )
    return keys


def declared_non_keys() -> frozenset[str]:
    """Члены ``Outcome``, ключами словаря базы НЕ являющиеся.

    Список читается ИЗ ОБЪЯВЛЕНИЯ — как разность перечисления и
    ``_RUN_OUTCOMES``, — и это несущее свойство гейта, а не оговорка к нему.
    Зашитое в тест исключение чинят дописыванием ``already_ran`` в ограничение
    базы: тогда появился бы исход, которого не бывает, а гейт при этом
    зеленел бы.

    Пустое множество здесь ЗАКОННО: оно означало бы, что каждый член
    перечисления закрывает ход. Проверять его на непустоту значило бы
    запретить это состояние навсегда.
    """
    return frozenset(str(member) for member in Outcome) - declared_outcome_keys()


def database_outcomes(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Значения, которые ``CHECK`` ДЕЙСТВУЮЩЕЙ схемы разрешает колонке.

    Поиск идёт по КОЛОНКЕ (``pg_constraint.conkey`` против ``pg_attribute``), а
    не по имени ограничения: ревизия ``0014`` объявила его инлайном и имени не
    дала. Читается определение из каталога, а не текст ревизии, — «действующее»
    здесь свойство применённой базы, и вопроса «какая ревизия последняя» не
    возникает вовсе.
    """
    rows = conn.execute(
        """
        select pg_get_constraintdef(c.oid)
          from pg_constraint c
          join pg_attribute a
            on a.attrelid = c.conrelid and a.attname = %s
         where c.conrelid = %s::regclass
           and c.contype = 'c'
           and a.attnum = any (c.conkey)
        """,
        (OUTCOME_COLUMN, OUTCOME_TABLE),
    ).fetchall()
    assert rows, (
        f"у {OUTCOME_TABLE} нет CHECK на колонке {OUTCOME_COLUMN}: словарь исходов "
        f"перестал быть закрытым в базе, и гейт, вернувший пустое множество, "
        f"сделал бы сверку зелёной молча. {FIX}"
    )
    return frozenset(re.findall(r"'([a-z_]+)'", " ".join(str(row[0]) for row in rows)))


def copy_outcomes() -> dict[str, str]:
    """Ключ исхода → русское слово, прочитанные из ``copy.ts`` ТЕКСТОМ.

    Импортировать TypeScript из pytest нечем, поэтому дом читается исходником —
    тем же парсером, которым читаются подписи действий и пороги политики.
    Второй парсер того же файла и был бы вторым способом разойтись.
    """
    return object_pairs(COPY_TS.read_text(encoding="utf-8"), COPY_DECLARATION)


#: Строка таблицы § Данные, чья первая колонка — имя поля ``outcome``.
_SPEC_ROW: Final = re.compile(rf"^\|\s*`{OUTCOME_COLUMN}`\s*\|(?P<rest>.*)$", re.M)

#: Разделитель ячеек markdown-таблицы. Экранированная труба (``\|``) —
#: РАЗДЕЛИТЕЛЬ ОБЪЕДИНЕНИЯ ТИПОВ внутри ячейки, а не граница ячейки: именно так
#: записан тип ``'proposed' \| 'escalated'``. Наивное деление по ``|`` разорвало
#: бы вторую колонку на три и отдало бы один ключ вместо трёх.
_CELL: Final = re.compile(r"(?<!\\)\|")

#: Ключ словаря в одинарных кавычках.
_KEY: Final = re.compile(r"'([a-z_]+)'")


def spec_row_text(path: Path) -> str:
    """Строка таблицы § Данные, объявляющая поле ``outcome``, — целиком.

    Одна точка чтения на оба читателя строки: и тот, что берёт колонку типа, и
    канареечный. Два поиска одной строки были бы вторым способом промахнуться.
    """
    row = _SPEC_ROW.search(path.read_text(encoding="utf-8"))
    assert row is not None, (
        f"в {path.name} нет строки таблицы с полем `{OUTCOME_COLUMN}`: документ приёмки "
        f"перестал объявлять словарь исходов, и дом выключился бы молча. {FIX}"
    )
    return row.group("rest")


def spec_row_outcomes(path: Path) -> frozenset[str]:
    """Ключи, найденные во ВСЕЙ строке ``outcome`` документа. Канареечный читатель.

    Существует ровно затем, чтобы :func:`spec_outcomes` было с чем сравнивать:
    ДОВОД в третьей колонке ``06-UI-SPEC`` перечисляет отменённый набор
    ``'acted' | 'gated' | 'escalated' | 'nothing_to_do'`` — в тех же одинарных
    кавычках. Читатель, берущий строку целиком, вернул бы пять ключей вместо
    трёх и покраснел бы на ВЕРНОМ документе, а чинили бы его правкой документа.
    """
    return frozenset(_KEY.findall(spec_row_text(path)))


def spec_outcomes(path: Path) -> frozenset[str]:
    """Ключи, объявленные ТИПОМ поля ``outcome`` в документе приёмки.

    Берётся ВТОРАЯ колонка строки — та, что несёт тип. Довод из третьей колонки
    в разбор не попадает: см. :func:`spec_row_outcomes`.
    """
    cells = _CELL.split(spec_row_text(path))
    assert cells, f"строка `{OUTCOME_COLUMN}` в {path.name} не имеет колонок. {FIX}"
    keys = frozenset(_KEY.findall(cells[0]))
    assert keys, (
        f"колонка типа строки `{OUTCOME_COLUMN}` в {path.name} не содержит ни одного "
        f"ключа в одинарных кавычках: либо тип переписан, либо колонки съехали. {FIX}"
    )
    return keys


#: Счётчик исхода в сводке: ``count(*) filter (where r.outcome = 'ключ')``.
#: Форма прибита намеренно: литерал, набранный иначе, читателем НЕ увидится, и
#: непустота результата это поймает — см. защиту от вакуумности ниже.
_SUMMARY_COUNTER: Final = re.compile(
    r"count\(\*\)\s*filter\s*\(\s*where\s+r\.outcome\s*=\s*'([a-z_]+)'\s*\)"
)


def summary_sql_outcomes() -> frozenset[str]:
    """Исходы, пересчитанные СВОДКОЙ, — литералы прямо в тексте SQL.

    **Это самостоятельный дом, а не следствие перечисления.** Литерал
    ``'nothing_to_do'`` внутри ``count(*) filter (…)`` ссылкой на
    :class:`~corecrm.app.agent.loop.Outcome` не является: он не типизирован, не
    импортирован и разойдётся с перечислением молча — счётчик просто начнёт
    считать ноль, а экран покажет «Ходов 128 · … · Без предложения 0».
    """
    keys = frozenset(_SUMMARY_COUNTER.findall(AGENT_RUNS_SOURCE.read_text(encoding="utf-8")))
    assert keys, (
        f"в {AGENT_RUNS_SOURCE.name} нет ни одного счётчика вида "
        f"count(*) filter (where r.outcome = 'ключ'): либо запрос сводки переписан, "
        f"либо литералы перестали быть литералами. Читатель, вернувший пустое "
        f"множество, выключил бы дом сводки молча"
    )
    return keys


def summary_model_outcomes() -> frozenset[str]:
    """Поля модели сводки, являющиеся исходами.

    Рамка сводки (:data:`SUMMARY_FRAME`) вычитается поимённо: ``runs`` — сумма
    трёх чисел, ``since`` — граница окна, исходами они не являются. Отбор по
    типу отдал бы ``runs`` за четвёртый исход.
    """
    fields = frozenset(AgentRunSummary.model_fields) - SUMMARY_FRAME
    assert fields, (
        f"у модели {SUMMARY_SCHEMA} не осталось ни одного поля-исхода после вычитания "
        f"рамки {sorted(SUMMARY_FRAME)}: либо модель переписана, либо рамка разрослась. {FIX}"
    )
    return fields


def openapi_summary_outcomes() -> frozenset[str]:
    """Поля схемы сводки в порождённом контракте API.

    Третья поверхность дома сводки. Она отдельная, потому что порождается
    ОТДЕЛЬНЫМ действием: правишь модель — перегенерируй ``openapi.json`` и
    ``api-types.d.ts``. Быстрой полосе это звено невидимо, покраснеет позже и не
    у того, кто его сломал.
    """
    schemas = json.loads(OPENAPI_JSON.read_text(encoding="utf-8"))["components"]["schemas"]
    assert SUMMARY_SCHEMA in schemas, (
        f"в {OPENAPI_JSON.name} нет схемы {SUMMARY_SCHEMA}: контракт API разошёлся с "
        f"моделью сводки — перегенерируйте openapi.json и api-types.d.ts. {FIX}"
    )
    fields = frozenset(schemas[SUMMARY_SCHEMA]["properties"]) - SUMMARY_FRAME
    assert fields, (
        f"у схемы {SUMMARY_SCHEMA} в контракте не осталось ни одного поля-исхода: "
        f"читатель, вернувший пустое множество, выключил бы третью поверхность молча. {FIX}"
    )
    return fields


def command_outcomes() -> frozenset[str]:
    """Исходы, которые ПРИНИМАЕТ модель команды ``agent.propose``.

    Седьмой дом, найденный пересчётом ``grep``'ом (планом ``06-23`` он назван не
    был). Читается АННОТАЦИЯ поля, а не текст файла: аннотация есть само
    объявление, поэтому опечатка в литерале приезжает сюда как опечатка, а не
    теряется в регексе.

    Дом-ПОДМНОЖЕСТВО: команда пишет строку ЛЕНТЫ, а исход ``nothing_to_do``
    строк ленты не порождает вовсе (:data:`SUBSET_RULE`). Сужение то же самое,
    что у ``05-UI-SPEC``, и оба подмножества сверяются между собой.
    """
    annotation: Any = AgentPropose.model_fields[OUTCOME_COLUMN].annotation
    keys: set[str] = set()
    if get_origin(annotation) is Literal:
        keys |= {str(value) for value in get_args(annotation)}
    for member in get_args(annotation):
        if get_origin(member) is Literal:
            keys |= {str(value) for value in get_args(member)}
    assert keys, (
        f"поле {OUTCOME_COLUMN} команды agent.propose перестало быть Literal: словарь "
        f"исходов на входе команды больше не закрыт, и дом выключился бы молча. {FIX}"
    )
    return frozenset(keys)
