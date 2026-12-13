"""Сделки в сиде кладёт ПРОДУКТОВАЯ цепочка, а не вставка мимо неё.

ЗАМЕР, С КОТОРОГО НАЧАЛСЯ ЭТОТ ГЕЙТ (снят 2026-09-28, план ``10-26``)
----------------------------------------------------------------------

Сид не производит сделок ВОВСЕ, и это число, а не впечатление::

    $ grep -rc "deal"          backend/src/corecrm/seed/            -> 0
    $ grep -rc "CreateDeal"    backend/src/corecrm/                 -> 1 (сама команда)
    $ grep -c  "deal_material" backend/src/corecrm/seed/generator.py -> 0

Ни на одном профиле не кладётся ни строки ``app.deal``, ни строки ``app.stage``,
ни строки ``app.pipeline``. Контур, поднятый ``bin/corecrm up && bin/corecrm
seed --profile large``, содержит ноль сделок и ПУСТУЮ доску — то есть первый
критерий фазы («пользователь видит доску стадий») на свежем контуре не
наблюдается вообще.

**Цена молчания названа числами планом ``10-09``.** Замер стоимости доски
пришлось снимать на контуре, СОБРАННОМ ВРУЧНУЮ: 500 вызовов ``deal.create`` по
HTTP (~28 с на укладку) плюс раскладка по стадиям ОДНИМ ``UPDATE`` владельца,
потому что ``deal.move_stage`` требует наблюдённого фрагмента на каждую сделку.
Собственный SUMMARY того плана записал причину дословно: «сид сделок не кладёт
(``10-26``)». То есть приёмка плотности мерила не продукт, а память исполнителя
о посадке — ровно тот класс дефекта, который гейт звонков (``09-21``) закрыл у
телефонии.

ПОЧЕМУ ГЕЙТ, А НЕ ДОВЕРИЕ К СКВОЗНОМУ УЗЛУ
-------------------------------------------

Сквозные узлы сида (``tests/integration/test_seed_deals.py``) доказывают, что
путь РАБОТАЕТ, и стоят секунд на живой базе. Этот гейт доказывает другое и за
миллисекунды: что путь ЕСТЬ и что он ОДИН. Различие несущее: вставка мимо
цепочки удобнее ровно до первого расхождения, после которого она маскирует
дефект. Параллельный путь не проверяет ни выбора ПЕРВОЙ ЖИВОЙ стадии
(``deal_create._FIRST_STAGE_SQL``), ни отказа ``SAME_STAGE``, ни принадлежности
фрагмента наблюдённой истории ЭТОГО клиента (``deal_move_stage._SPAN_SQL``), ни
формы строки ленты, ни строки ``action_log``, из которой берётся кнопка
«Откатить». Симптом, по которому такую регрессию опознают через полгода,
известен заранее: **«откат переноса на сидовом контуре не работает, а на
заведённом руками работает»**, и ни одна его половина не сопровождается ошибкой.

ТРИ ПОЛОВИНЫ, И НИ ОДНА НЕ СЛЕДУЕТ ИЗ ДВУХ ДРУГИХ
--------------------------------------------------

«Не вставляет» зелено у прохода, который не делает ВООБЩЕ ничего — а до этого
плана сид именно таким и был. «Зовёт по имени» зелено у прохода, который
написан и никем не запущен (болезнь ``D35``: у ``mailseed.append_mail`` не было
ни одного продуктового вызывающего, кроме теста). «Есть вызывающий» зелено у
прохода, который зовут, а он вставляет строки сам. Поэтому утверждений три.

ЧЕТВЁРТОЕ УТВЕРЖДЕНИЕ — ПРО СТАДИИ, И ОНО ОТДЕЛЬНОЕ
----------------------------------------------------

Дефолтные стадии заводит ``corecrm pipeline init`` (``10-05``) — ТА ЖЕ
подкоманда, которой воронку заводят у заказчика. Второй состав дефолтных стадий
разошёлся бы с первым, и разошёлся бы МОЛЧА: у заказчика доска называлась бы
одними словами, а на сидовом контуре другими, и ни один прогон от этого не
покраснел бы. Поэтому здесь два узла: сид зовёт ``init_pipeline`` по имени, и в
``seed/**`` нет ни одного ЛИТЕРАЛА названия дефолтной стадии.

ПРО ГРАНИЦУ «ПОЗВАЛИ / ОБЪЯВИЛИ»
---------------------------------

Признак вызова — узел :class:`ast.Call`, а не подстрока. ``def seed_deals(``
подстрокой ``seed_deals(`` находится наравне с настоящим вызовом, а имя в
докстроке вызовом не является вовсе. Прибор вызывающих объявлен ЛОКАЛЬНО и дом
прохода НЕ исключает — ``seed_deals`` живёт в ``cli.py`` и зовут его оттуда же.
Разницу держит признак ``ast.Call``, и это утверждают ДВЕ канарейки: заведомо
ненулевое число вызовов на известной функции и заведомо нулевое на функции,
которая в продукте не зовётся ни разу.
"""

from __future__ import annotations

import ast
import re
from collections import deque
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.commands import load_all
from corecrm.app.commands.base import COMMAND_REGISTRY

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SRC_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"
SEED_ROOT: Final[Path] = SRC_ROOT / "seed"
CLI: Final[Path] = SRC_ROOT / "cli.py"

#: Провенанс сделки. Признак нарочно НЕ сужен до одной таблицы: ``app.deal``,
#: ``app.stage`` и ``app.pipeline`` — три половины одного провенанса доски, и
#: вставка в любую из них мимо цепочки есть один и тот же дефект.
FORBIDDEN_INSERT: Final = re.compile(r"insert\s+into\s+app\.(deal|stage|pipeline)", re.IGNORECASE)

#: Любая вставка. Ищется ТОЛЬКО внутри прохода сделок: ``insert into
#: app.pipeline`` в ``cli.py`` законен и лежит в ``init_pipeline`` — это
#: ОБЪЯВЛЕННОЕ исключение плана ``10-05`` (команды ``pipeline.create`` не
#: существует), и запрет по имени таблицы отменил бы его целиком.
ANY_INSERT: Final = re.compile(r"insert\s+into", re.IGNORECASE)

#: Имя прохода. Переименование обязано краснеть здесь, а не молча выключать
#: гейт: узел, не нашедший свой дом, ничего не проверяет (случай №4 каталога
#: фазы 6).
PASS_NAME: Final = "seed_deals"

#: Дом вызывающего. Проход, не достижимый отсюда, в поднятом контуре не
#: исполняется никогда.
ENTRY_NAME: Final = "_cmd_seed"

#: Что проход обязан звать — ИМЕНАМИ КОМАНД, а не именами классов Python.
#: Имя класса переименовывается рефакторингом, имя команды — нет: оно едет в
#: ``app.action_log.command``, в ключ идемпотентности и в tool-схему. Классы
#: берутся из реестра по этим именам ниже, поэтому переименование класса гейт
#: переживает, а подмена команды — нет.
CHAIN_COMMANDS: Final[tuple[str, ...]] = ("deal.create", "deal.move_stage")

#: Подкоманда, которой заводятся стадии. Своего списка названий у сида нет —
#: разбор в докстроке модуля.
PIPELINE_CALL: Final = "init_pipeline"

#: Канарейка прибора вызывающих: имя, у которого продуктового вызывающего нет и
#: сегодня. :func:`~corecrm.seed.loader.tables_referencing_tenant` зовут только
#: узлы — тот же житель, что у гейта звонков, и по той же причине: он лежит в
#: ``seed/``, то есть внутри сканируемого дерева, и его ноль не может быть
#: следствием того, что прибор смотрит не туда.
INTERNAL_ONLY: Final = "tables_referencing_tenant"

#: Вторая канарейка того же прибора: имя с заведомо НЕНУЛЕВЫМ числом вызовов.
#: ``profile_named`` зовёт ``cli._cmd_seed``, и зовёт настоящим вызовом. Без
#: этой половины прибор, всегда возвращающий ноль, делал бы узел «нет
#: вызывающего» зелёным по построению.
KNOWN_CALLED: Final = "profile_named"


def _seed_sources() -> list[Path]:
    return sorted(path for path in SEED_ROOT.rglob("*.py") if "__pycache__" not in path.parts)


def _strings_of(node: ast.AST) -> list[str]:
    """Все строковые литералы поддерева — включая вложенные функции."""
    return [
        item.value
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


def _literals_matching(path: Path, pattern: re.Pattern[str]) -> list[str]:
    """Строковые литералы файла под признаком — РАЗБОРОМ, а не поиском по тексту.

    **Разбор здесь несущий, а не аккуратность.** Запрет объяснён комментариями
    в самом ``cli.py`` и в этом файле, и объяснён теми же словами, которые
    запрещает. Поиск по тексту покраснел бы на ПОЯСНЕНИИ, и лечится такая
    краснота вычёркиванием пояснения — то есть ровно наоборот. Литерал видит
    рантайм; комментарий не видит никто, кроме читателя.
    """
    tree = ast.parse(path.read_text("utf-8"))
    return [text for text in _strings_of(tree) if pattern.search(text)]


def _function_node(source: str, name: str, *, home: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(source)
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
    ]
    assert len(found) == 1, (
        f"в {home} ровно одна функция {name!r} ожидалась, найдено {len(found)}: "
        f"гейт читает дом по имени, и переименование обязано краснеть здесь, а не "
        f"молча выключать проверку"
    )
    return found[0]


def _pass_node() -> ast.FunctionDef | ast.AsyncFunctionDef:
    return _function_node(CLI.read_text("utf-8"), PASS_NAME, home=CLI.name)


def _called_names(node: ast.AST) -> set[str]:
    """Имена ВЫЗЫВАЕМЫХ в поддереве: голым именем либо атрибутом.

    Признак — узел :class:`ast.Call`: имя, упомянутое в аннотации, в импорте
    или в присваивании, вызовом не является.
    """
    names: set[str] = set()
    for item in ast.walk(node):
        if not isinstance(item, ast.Call):
            continue
        if isinstance(item.func, ast.Name):
            names.add(item.func.id)
        elif isinstance(item.func, ast.Attribute):
            names.add(item.func.attr)
    return names


def _product_callers(name: str) -> dict[str, int]:
    """Файлы ПРОДУКТА, которые зовут ``name``, и число вызовов в каждом.

    Разбором, а не поиском подстроки: имя в докстроке вызовом не является, а
    ``def seed_deals(`` подстрокой ``seed_deals(`` находится наравне с
    настоящим вызовом.

    **Дом прохода НЕ исключается, и это отличие от почтового образца, а не
    недосмотр.** Там глагол живёт в ``mailseed.py``, а зовёт его ``cli.py``, и
    исключение дома отсекало ровно самовызовы. Здесь ``seed_deals`` живёт в
    ``cli.py`` и зовут его оттуда же; исключение дома сделало бы узел красным
    навсегда. Разницу между «позвали» и «объявили» держит не исключение файла, а
    признак :class:`ast.Call`, и это утверждают ОБЕ канарейки —
    :data:`INTERNAL_ONLY` (ноль) и :data:`KNOWN_CALLED` (не ноль).
    """
    found: dict[str, int] = {}
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        calls = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == name)
                or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
            )
        )
        if calls:
            found[str(path.relative_to(SRC_ROOT))] = calls
    return found


def _call_graph(source: str) -> dict[str, set[str]]:
    """Граф «функция модуля → имена, которые она ЗОВЁТ».

    Считается по ОДНОМУ файлу, и это решение: достижимость проверяется внутри
    ``cli.py``, где живут и точка входа, и проход. Межмодульный граф потребовал
    бы разрешения имён через импорты — то есть половины интерпретатора ради
    утверждения, которое здесь выражается одним файлом.
    """
    tree = ast.parse(source)
    graph: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            graph[node.name] = _called_names(node)
    return graph


def _reachable_from(graph: dict[str, set[str]], start: str) -> set[str]:
    """Что достижимо из ``start`` по графу вызовов. Обход в ширину, циклы учтены."""
    seen: set[str] = set()
    queue: deque[str] = deque([start])
    while queue:
        current = queue.popleft()
        for called in graph.get(current, set()):
            if called not in seen:
                seen.add(called)
                queue.append(called)
    return seen


def _class_of(command_name: str) -> str:
    """Имя класса Python по ИМЕНИ КОМАНДЫ — через реестр, а не литералом.

    Гейт утверждает вызывающего по имени КОМАНДЫ (``deal.create``), а в коде
    прохода стоит имя класса (``CreateDeal``). Связь между ними держит реестр,
    и держит её ОН, а не второй литерал в этом файле: переименование класса
    гейт переживает, подмена команды — нет.
    """
    # Реестр наполняется ИМПОРТОМ модулей команд, и без `load_all` он пуст:
    # гейт краснел бы на «команды нет», сообщая о том, чего не проверял.
    load_all()
    command = COMMAND_REGISTRY.get(command_name)
    assert command is not None, (
        f"команды {command_name!r} нет в реестре: гейт утверждал бы вызов команды, "
        f"которой не существует"
    )
    return command.__name__


# ---------------------------------------------------------------------------
# Половина 1: проход ЗОВЁТ продуктовые команды
# ---------------------------------------------------------------------------


def test_the_deal_pass_calls_the_product_commands_by_name() -> None:
    """Проход собирает ``deal.create`` и ``deal.move_stage`` и отправляет их шиной.

    Гейт «не вставляет» без этого зелен и у прохода, который не делает вообще
    ничего, — то есть у контура, в котором сделок по-прежнему ноль.
    """
    called = _called_names(_pass_node())
    missing = [name for name in CHAIN_COMMANDS if _class_of(name) not in called]
    assert not missing, (
        f"проход сделок не собирает команды {missing}: «положено цепочкой» стало бы "
        f"утверждением о коде, которого нет"
    )
    assert "execute" in called, (
        "проход собирает команды и не отправляет их: объект команды без `bus.execute` "
        "не пишет ни строки домена, ни строки журнала, ни строки ленты"
    )


def test_the_deal_pass_seeds_the_stages_through_the_same_subcommand() -> None:
    """Стадии заводит ``pipeline init``, а не свой список.

    Второй состав дефолтных стадий разошёлся бы с первым МОЛЧА: у заказчика
    доска называлась бы одними словами, на сидовом контуре — другими.
    """
    assert PIPELINE_CALL in _called_names(_pass_node()), (
        f"проход сделок не зовёт {PIPELINE_CALL}: стадии пришли бы вторым составом, "
        f"а второй состав расходится с первым молча"
    )


def _names_a_stage(text: str) -> bool:
    """Называет ли литерал дефолтную стадию — ПО ГРАНИЦЕ СЛОВА, а не подстрокой.

    **Признак уточнён ЗАМЕРОМ, и замер был красным раньше кода.** Первая
    редакция искала подстроку и покраснела на ДВУХ строках, лежавших в
    ``generator.py`` задолго до этого плана::

        'Договорились, тогда созвонимся в пятницу.'
        '». Договорились вернуться к вопросу после демонстрации.'

    Это реплики синтетической переписки, и стадию «Договор» они не называют —
    подстрокой в них попадает морфологический родственник. Узел, оставленный в
    той редакции, был бы красен по причине, которой в плане нет, и «чинился» бы
    вычёркиванием чужих реплик — то есть ровно наоборот.

    Граница слова выражена просмотрами вперёд и назад, а не ``\\b``: ``\\b``
    зависит от того, какой символ стоит с краю самого НАЗВАНИЯ, и на стадии,
    заканчивающейся не буквой, молча перестал бы работать. Обе стороны
    утверждает канарейка ниже.
    """
    from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES

    return any(
        re.search(rf"(?<!\w){re.escape(stage_name)}(?!\w)", text)
        for stage_name in DEFAULT_STAGE_NAMES
    )


def test_no_file_of_the_seed_names_a_default_stage() -> None:
    """В ``seed/**`` нет ни одного ЛИТЕРАЛА названия дефолтной стадии.

    Узел-греп, и он второй половиной предыдущего: «зовёт ``pipeline init``»
    зелено и у прохода, который ПОВЕРХ вызова раскладывает сделки по своему
    списку имён. Названия берутся из продукта
    (:data:`~corecrm.app.deals.stages.DEFAULT_STAGE_NAMES`), а не из второго
    литерала здесь.
    """
    offenders = [
        (path.relative_to(BACKEND_ROOT).as_posix(), text)
        for path in _seed_sources()
        for text in _strings_of(ast.parse(path.read_text("utf-8")))
        if _names_a_stage(text)
    ]
    assert offenders == [], (
        f"в пакете сида лежат названия дефолтных стадий литералом: {offenders}. "
        f"Состав воронки правит администратор (`stage.create`/`stage.reorder`/"
        f"`stage.archive`), и второй источник правды о нём разошёлся бы с первым в "
        f"первый же день правки"
    )


# ---------------------------------------------------------------------------
# Половина 2: проход НЕ вставляет сам
# ---------------------------------------------------------------------------


def test_no_file_of_the_seed_inserts_a_deal_row() -> None:
    """Провенанс сделки в ``seed/`` не вставляет никто.

    Скан по ВСЕМУ дереву пакета, а не по одному файлу: вставка, переехавшая в
    ``generator.py`` или в ``profiles.py``, была бы тем же дефектом в другом
    файле.
    """
    offenders = [
        path.relative_to(BACKEND_ROOT).as_posix()
        for path in _seed_sources()
        if _literals_matching(path, FORBIDDEN_INSERT)
    ]
    assert offenders == [], (
        f"вставка провенанса сделки мимо цепочки: {offenders}. Сделку заводит ровно "
        f"одна команда — `deal.create`, — и параллельный путь не проверяет ни выбора "
        f"первой живой стадии, ни строки `action_log`, из которой берётся кнопка "
        f"«Откатить»"
    )


def test_the_deal_pass_contains_no_insert_at_all() -> None:
    """Внутри прохода сделок нет ни одной вставки.

    Признак сужен до ПРОХОДА, а не до имени таблицы: ``insert into app.pipeline``
    в ``cli.init_pipeline`` законен (объявленное исключение ``10-05``: команды
    ``pipeline.create`` не существует), и запрет по имени таблицы отменил бы его.
    """
    offenders = [text for text in _strings_of(_pass_node()) if ANY_INSERT.search(text)]
    assert offenders == [], (
        f"проход сделок вставляет строки сам: {offenders}. Он имеет право только звать "
        f"команды, заводить воронку подкомандой и приводить метки времени к опорному "
        f"«сейчас»"
    )


def test_the_constants_the_deal_pass_uses_insert_nothing_either() -> None:
    """Константы, которыми пользуется проход, тоже не вставляют.

    Без этой половины предыдущий узел обходится переносом текста вставки в
    модульную константу: тело функции остаётся чистым, а вставка происходит.
    """
    source = CLI.read_text("utf-8")
    tree = ast.parse(source)
    used = {item.id for item in ast.walk(_pass_node()) if isinstance(item, ast.Name)}
    assigned = {
        target.id: node
        for node in tree.body
        if isinstance(node, ast.AnnAssign | ast.Assign)
        for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
        if isinstance(target, ast.Name)
    }
    reachable = {name: assigned[name] for name in used if name in assigned}
    assert reachable, "проход не пользуется ни одной модульной константой — прибор смотрит не туда"
    offenders = [
        (name, text)
        for name, node in reachable.items()
        for text in _strings_of(node)
        if ANY_INSERT.search(text)
    ]
    assert offenders == [], f"константа прохода несёт вставку: {offenders}"


# ---------------------------------------------------------------------------
# Половина 3: у прохода есть продуктовый вызывающий, и ведёт он В ТОЧКУ ВХОДА
# ---------------------------------------------------------------------------


def test_the_deal_pass_has_a_product_caller() -> None:
    """У прохода есть вызывающий В ПРОДУКТЕ, а не только в узлах.

    Это ровно болезнь ``D35``: ``mailseed.append_mail`` работал безупречно и не
    вызывался ниоткуда, кроме теста, — письма сида в контуре не появлялись
    НИКОГДА, а прогон был зелен.
    """
    callers = _product_callers(PASS_NAME)
    assert callers, (
        f"у `{PASS_NAME}` нет ни одного вызывающего в продукте: сделки в поднятом контуре "
        f"не появятся никогда, а приёмка плотности снова будет мерить контур, собранный "
        f"руками (`10-09`: 500 `deal.create` по HTTP и раскладка `UPDATE`'ом владельца)"
    )


def test_the_deal_pass_is_reachable_from_the_seed_entry_point() -> None:
    """Проход достижим ИЗ ``_cmd_seed`` по графу вызовов ``cli.py``.

    Сильнее предыдущего узла ровно на одно: вызывающий, который сам никем не
    зовётся, — это тот же ``append_mail``, только на этаж выше. Достижимость
    считается обходом в ширину, поэтому цепочка из двух и более звеньев
    («точка входа → синхронный погонщик → проход») засчитывается, а отдельно
    стоящая ветка — нет.
    """
    graph = _call_graph(CLI.read_text("utf-8"))
    assert ENTRY_NAME in graph, (
        f"в `cli.py` нет функции {ENTRY_NAME!r}: прибор достижимости смотрит не туда"
    )
    assert PASS_NAME in _reachable_from(graph, ENTRY_NAME), (
        f"`{PASS_NAME}` не достижим из `{ENTRY_NAME}`: проход написан и не исполняется "
        f"ни при одном запуске `corecrm seed`"
    )


# ---------------------------------------------------------------------------
# Канарейки: приборы обязаны НАХОДИТЬ подсаженное и МОЛЧАТЬ там, где пусто
# ---------------------------------------------------------------------------


def test_the_prober_of_callers_is_silent_where_there_is_no_caller() -> None:
    """Канарейка прибора вызывающих: на имени без вызывающего он возвращает ПУСТО.

    Без неё узел выше зелен у прибора, который считает что угодно — например
    ОПРЕДЕЛЕНИЯ вместо вызовов.
    """
    assert _product_callers(INTERNAL_ONLY) == {}, (
        f"прибор нашёл продуктовых вызывающих у `{INTERNAL_ONLY}`, которых быть не должно: "
        f"он считает не вызовы, а определения"
    )


def test_the_prober_of_callers_finds_a_name_that_is_certainly_called() -> None:
    """Вторая канарейка того же прибора: на заведомо звомом имени он НЕ молчит.

    Прибор, всегда возвращающий пусто, прошёл бы канарейку выше и сделал бы
    ``test_the_deal_pass_has_a_product_caller`` красным навсегда, а прибор,
    всегда возвращающий что-то, — зелёным по построению. Нужны обе половины.
    """
    assert _product_callers(KNOWN_CALLED), (
        f"прибор не нашёл ни одного вызывающего у `{KNOWN_CALLED}`, которого зовёт "
        f"`cli._cmd_seed`: он не считает вызовы вовсе"
    )


def test_the_reachability_prober_says_no_on_a_leaf() -> None:
    """Канарейка достижимости: из функции, которая никого не зовёт, не достижим никто."""
    graph = _call_graph("def leaf() -> None:\n    return None\n")
    assert _reachable_from(graph, "leaf") == set(), (
        "прибор достижимости нашёл вызовы у функции без вызовов — он возвращает "
        "не обход, а весь граф"
    )


def test_the_reachability_prober_walks_more_than_one_hop() -> None:
    """Вторая канарейка достижимости: цепочка из двух звеньев засчитывается.

    Прибор, смотрящий только на прямые вызовы, сделал бы узел выше красным у
    верной раскладки «точка входа → погонщик → проход» — и его «починили» бы
    склейкой двух функций в одну.
    """
    graph = _call_graph(
        "def top() -> None:\n    middle()\n\n\ndef middle() -> None:\n    bottom()\n\n\n"
        "def bottom() -> None:\n    return None\n"
    )
    assert _reachable_from(graph, "top") == {"middle", "bottom"}


def test_the_stage_name_prober_is_red_on_the_name_and_silent_on_its_relative() -> None:
    """Канарейка признака названий стадий — ОБЕ стороны, и обе куплены красным.

    Первая: имя стадии, стоящее в строке само по себе, находится. Вторая:
    морфологический родственник («Договорились») — не находка. Прибор без
    первой половины зелен по построению; без второй — красен на синтетической
    переписке, которая лежит в ``generator.py`` с фазы 2.
    """
    from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES

    planted = DEFAULT_STAGE_NAMES[3]
    assert _names_a_stage(f'["{planted}", "Своя стадия"]'), (
        f"признак не нашёл название {planted!r}, стоящее литералом, — «чисто» означало "
        f"бы «не смотрит»"
    )
    assert not _names_a_stage("Договорились, тогда созвонимся в пятницу."), (
        "признак нашёл стадию в слове «Договорились» — он ловит морфологию, а не "
        "название, и краснел бы на чужих репликах синтетической переписки"
    )


def test_the_scanner_catches_a_planted_deal_insert(tmp_path: Path) -> None:
    """Подсаженная вставка сделки находится. Без канарейки «чисто» = «не смотрит»."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        'SQL = "insert into app.deal (id, tenant_id) values (%s, %s)"\n', encoding="utf-8"
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT), (
        "прибор не нашёл подсаженную вставку сделки — «чисто» означало бы «не смотрит»"
    )


def test_the_scanner_does_not_catch_the_same_words_in_a_comment(tmp_path: Path) -> None:
    """Те же слова В КОММЕНТАРИИ — не находка, и это вторая половина канарейки.

    Признак-подстрока по исходнику не различает код и пояснение, а пояснение
    здесь законно и обильно: ровно этот запрет объяснён комментариями в
    ``cli.py``.
    """
    planted = tmp_path / "commented.py"
    planted.write_text(
        "# нельзя писать insert into app.deal — пишет команда `deal.create`\nVALUE = 1\n",
        encoding="utf-8",
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT) == [], (
        "разбор нашёл вставку в комментарии — гейт краснел бы на пояснении, и лечилось "
        "бы это вычёркиванием пояснения"
    )


def test_the_deal_pass_prober_refuses_a_tree_without_the_pass() -> None:
    """Прибор, не нашедший свой дом, ОТКАЗЫВАЕТ, а не зеленеет.

    Случай №4 каталога фазы 6 в чистом виде: переименовали проход — гейт молча
    перестал что-либо проверять.
    """
    with pytest.raises(AssertionError):
        _function_node("def something_else() -> None:\n    return None\n", PASS_NAME, home="x.py")


def test_the_query_the_seed_guard_shares_with_the_command_is_public() -> None:
    """``IN-04``: общий запрос перестал быть приватным именем.

    Рубеж сида сделок (``cli.seed_deals``) спрашивает воронку ТЕМ ЖЕ запросом,
    каким её спросит ``deal.create``, — и довод у него верен: второй запрос того
    же вопроса разошёлся бы с первым молча. Неверным было ИМЯ: ведущее
    подчёркивание означает «не для вызывающих», и вызывающий, импортировавший
    приватное имя, остаётся без предупреждения в день, когда его переименуют.

    Узел утверждает ТРИ вещи, и третья — несущая: имя публично, объявлено в
    ``__all__`` И ОБА читателя берут его ОТТУДА, а не набирают свой запрос.
    Без третьей половины узел зелен у дерева, в котором сид завёл себе копию.

    Проба срывом: вернуть имя ``_PIPELINE_SQL`` — краснеет первая половина;
    набрать в ``cli.py`` свой ``select id from app.pipeline`` — третья.
    """
    from corecrm.app.commands import deal_create

    assert hasattr(deal_create, "PIPELINE_OF_TENANT_SQL"), (
        "общий запрос снова приватный: импорт из чужого модуля по имени с "
        "подчёркиванием не предупредит вызывающего о переименовании"
    )
    assert "PIPELINE_OF_TENANT_SQL" in deal_create.__all__, (
        "имя публично, но не объявлено: `__all__` и есть список того, что модуль отдаёт"
    )

    cli_source = CLI.read_text(encoding="utf-8")
    assert "PIPELINE_OF_TENANT_SQL" in cli_source, "рубеж сида не берёт общий запрос"
    body = "\n".join(line for line in cli_source.splitlines() if not line.lstrip().startswith("#"))
    assert "select id from app.pipeline" not in body, (
        "в `cli.py` набран СВОЙ запрос воронки: рубеж проверяет не то, что сделает "
        "команда. `insert into app.pipeline` при этом законен и живёт в `init_pipeline` "
        "(объявленное исключение плана 10-05) — признак смотрит на ЧТЕНИЕ"
    )
