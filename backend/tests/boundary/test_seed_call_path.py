"""Звонки в сиде кладёт ПРОДУКТОВАЯ цепочка, а не вставка мимо неё.

ЗАМЕР, С КОТОРОГО НАЧАЛСЯ ЭТОТ ГЕЙТ (снят 2026-09-21, план ``09-21``)
---------------------------------------------------------------------

Сид не производит звонков ВОВСЕ, и это число, а не впечатление::

    $ grep -rc "write_calls"       backend/src/corecrm/seed/    -> 0
    $ grep -rc "record_call_event" backend/src/corecrm/seed/    -> 0
    $ grep -c  "call_material"     backend/src/corecrm/seed/generator.py -> 0

Ни на одном профиле не кладётся ни строки ``app.call``, ни одной расшифровки,
ни одного фрагмента ``source_kind = 'call'``. Контур, поднятый ``bin/corecrm up
&& bin/corecrm seed --profile large``, содержит ноль звонков — ровно тот же
класс отказа, который замер ``D35`` назвал у почты («единственным вызывающим
``mailseed`` был тест»), только на шаг раньше: у звонков не было и материала.

**Цена молчания названа числами там же.** Числа § Density Acceptance фазы 9
сняты на обстановке, ДОСАЖЕННОЙ SQL'ем прямо в контур: 40 клиентов × 12 звонков
плюс один звонок с расшифровкой в 600 реплик. На свежем контуре
``frontend/e2e/telephony.spec.ts`` честно говорит «в контуре нет ни одной
карточки со звонками» — то есть приёмка мерит не продукт, а память исполнителя о
посадке.

ПОЧЕМУ ГЕЙТ, А НЕ ДОВЕРИЕ К СКВОЗНОМУ УЗЛУ
-------------------------------------------

Сквозные узлы сида (``tests/seed/``) доказывают, что путь РАБОТАЕТ, и стоят
секунд на живой базе. Этот гейт доказывает другое и за миллисекунды: что путь
ЕСТЬ и что он ОДИН. Различие несущее — ровно оно и было дефектом у соседних
каналов: вставка мимо цепочки удобнее ровно до первого расхождения, после
которого она маскирует дефект. Параллельный путь не проверяет ни смещения спанов
(``ord_base``/``char_base`` реплик расшифровки), ни идемпотентность по
``(tenant_id, call_id)``, ни форму строки ленты, ни дописывание итога разговора
вторым событием пары — то есть контур выглядел бы рабочим при сломанной цепочке.
Симптом, по которому такую регрессию опознают через полгода, известен заранее:
**«ASK не знает того, что человек видит в карточке»**, и ни одна его половина не
сопровождается ошибкой.

ОБЕ ПОЛОВИНЫ ОБЯЗАТЕЛЬНЫ
-------------------------

«Не вставляет» без второй половины зелено у прохода, который не делает ВООБЩЕ
ничего. Поэтому рядом стоит «зовёт цепочку по имени» и «у прохода есть
вызывающий»: три утверждения, и ни одно не следует из двух других.

ТРЕТЬЕГО УЗЛА ПОЧТОВОГО ОБРАЗЦА ЗДЕСЬ НЕТ, И ЭТО РЕШЕНИЕ
---------------------------------------------------------

У почты есть узел «обёртка контура маршрутизирует глагол» (``bin/corecrm
mailseed``). Для звонков он не применим: они едут ВНУТРИ ``corecrm seed``,
отдельного глагола у них нет, и узел на несуществующем глаголе был бы либо
красным навсегда, либо зелёным ни о чём.

ЗАГЛУШКА, КОТОРАЯ ОБЯЗАНА БЫТЬ ОБЪЯВЛЕННОЙ, А НЕ ОБНАРУЖЕННОЙ
--------------------------------------------------------------

БАЙТОВ записи сид не кладёт: путь байтов с машины АТС отложен (``D-09-17`` /
``D-09-18``). Значит у сидового звонка есть адрес записи и нет самой записи, и
«Скачать запись» отвечает 404. Это допустимо ровно как ЯВНАЯ заглушка — и
утверждаются ОБЕ половины объявления: заглушка, объявленная только в коде, не
видна администратору поднятого контура; объявленная только в выводе — не видна
читателю кода. По правилу проекта «тихих» заглушек нет.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

import pytest

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SRC_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"
SEED_ROOT: Final[Path] = SRC_ROOT / "seed"
LOADER: Final[Path] = SEED_ROOT / "loader.py"

#: Провенанс звонка. Признак нарочно НЕ сужен до одной таблицы: ``app.call``,
#: ``app.call_transcript`` и ``app.call_reply`` — три половины одного провенанса,
#: и вставка в любую из них мимо цепочки есть один и тот же дефект.
FORBIDDEN_INSERT: Final = re.compile(r"insert\s+into\s+app\.call", re.IGNORECASE)

#: Любая вставка. Ищется ТОЛЬКО внутри прохода звонков: ``insert into
#: public.content_span`` в том же файле законен и несёт корпус активной версии
#: (план ``02-13``), и запрет по имени таблицы отменил бы его целиком.
ANY_INSERT: Final = re.compile(r"insert\s+into", re.IGNORECASE)

#: Имя прохода. Переименование обязано краснеть здесь, а не молча выключать
#: гейт: узел, не нашедший свой дом, ничего не проверяет (случай №4 каталога
#: фазы 6).
PASS_NAME: Final = "write_calls"

#: Что проход обязан звать. Продуктовая цепочка — одна функция, и её имя здесь
#: литерой.
CHAIN_CALL: Final = "record_call_event"

#: Канарейка прибора вызывающих: имя, у которого продуктового вызывающего нет и
#: сегодня. :func:`~corecrm.seed.loader.tables_referencing_tenant` зовут только
#: узлы (проверено разбором дерева ``src/corecrm`` 2026-09-21: ноль вызовов).
#: Живёт в ТОМ ЖЕ файле, что и проход, и это важно — прибор дом прохода не
#: исключает и исключать не может: ``write_calls`` зовёт ``load()``, сосед по
#: файлу.
INTERNAL_ONLY: Final = "tables_referencing_tenant"

#: Слова, которыми объявляется отсутствие байтов. Два, а не одно: «байты» без
#: «404» не называет СЛЕДСТВИЯ, а «404» без «байтов» не называет ПРИЧИНЫ.
BYTES_MARKERS: Final[tuple[str, ...]] = ("байт", "404")


def _sources() -> list[Path]:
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

    **Разбор здесь несущий, а не аккуратность.** Запрет объяснён комментариями в
    самом ``loader.py``, и объяснён теми же словами, которые запрещает:
    «провенанс пишет цепочка, а не ``insert into app.call``». Поиск по тексту
    покраснел бы на ПОЯСНЕНИИ, и лечится такая краснота вычёркиванием
    пояснения — то есть ровно наоборот. Литерал видит рантайм; комментарий не
    видит никто, кроме читателя.
    """
    tree = ast.parse(path.read_text("utf-8"))
    return [text for text in _strings_of(tree) if pattern.search(text)]


def _pass_node(source: str) -> ast.FunctionDef:
    tree = ast.parse(source)
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == PASS_NAME
    ]
    assert len(found) == 1, (
        f"в {LOADER.name} ровно один проход звонков ожидался, найдено {len(found)}: "
        f"гейт читает дом по имени, и переименование обязано краснеть здесь, а не "
        f"молча выключать проверку"
    )
    return found[0]


def _called_names(node: ast.AST) -> set[str]:
    """Имена ВЫЗЫВАЕМЫХ в поддереве: голым именем либо атрибутом.

    Строже соседнего гейта мессенджера (тот берёт все :class:`ast.Name`): там
    имя, упомянутое в аннотации или в присваивании, сходило бы за вызов. Здесь
    признак — узел :class:`ast.Call`.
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
    ``def write_calls(`` подстрокой ``write_calls(`` находится наравне с
    настоящим вызовом. Признак — узел :class:`ast.Call`, у которого вызываемое
    зовётся ``name``.

    **Дом прохода НЕ исключается, и это отличие от почтового образца, а не
    недосмотр.** Там глагол живёт в ``mailseed.py``, а зовёт его ``cli.py``, и
    исключение дома отсекало ровно самовызовы. Здесь ``write_calls`` живёт в
    ``loader.py`` и зовёт его ``load()`` — сосед по файлу; исключение дома
    сделало бы узел красным навсегда. Разницу между «позвали» и «объявили»
    держит не исключение файла, а признак :class:`ast.Call`, и это утверждает
    канарейка на :data:`INTERNAL_ONLY`.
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


def _module_strings(tree: ast.Module) -> dict[str, str]:
    """Модульные константы-строки по имени. Нужны :func:`_announced` — разбор там."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        elif isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        else:
            continue
        if value is None:
            continue
        text = "".join(_strings_of(value))
        for target in targets:
            if isinstance(target, ast.Name) and text:
                found[target.id] = text
    return found


def _announced(source: str) -> list[str]:
    """Строки, которые сид ПЕЧАТАЕТ: аргументы вызовов ``announce``.

    Части f-строк берутся тоже: строка вывода почти всегда несёт число, и
    признак, не заглядывающий в :class:`ast.JoinedStr`, не увидел бы ни одной
    настоящей строки вывода загрузчика.

    **Аргумент-ИМЯ раскрывается модульной константой, и без этого прибор слеп к
    рядовому случаю.** Текст, у которого один дом (константа) и один
    вызывающий (``announce(ТЕКСТ)``), — это ровно та форма, к которой
    принуждает правило «значение живёт одним домом»; прибор, видящий только
    литерал прямо в скобках, объявил бы её отсутствием объявления и толкал бы
    автора размазать текст по вызову.
    """
    tree = ast.parse(source)
    constants = _module_strings(tree)
    lines: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.id if isinstance(node.func, ast.Name) else None
        if called != "announce":
            continue
        for argument in node.args:
            if isinstance(argument, ast.Name):
                lines.append(constants.get(argument.id, ""))
            else:
                lines.append("".join(_strings_of(argument)))
    return lines


# ---------------------------------------------------------------------------
# Запрещённое
# ---------------------------------------------------------------------------


def test_no_file_of_the_seed_inserts_a_call_provenance_row() -> None:
    """Провенанс звонка в ``seed/`` не вставляет никто.

    Скан по ВСЕМУ дереву пакета, а не по одному загрузчику: вставка, переехавшая
    в ``generator.py`` или в ``mailseed.py``, была бы тем же дефектом в другом
    файле.
    """
    offenders = [
        path.relative_to(BACKEND_ROOT).as_posix()
        for path in _sources()
        if _literals_matching(path, FORBIDDEN_INSERT)
    ]
    assert offenders == [], (
        f"вставка провенанса звонка мимо цепочки: {offenders}. Провенанс пишет ровно "
        f"один дом — `app.telephony.ingest.record_call_event` и писатели состояний "
        f"рядом с ним; параллельный путь не проверяет ни идемпотентности по "
        f"`(tenant_id, call_id)`, ни дописывания итога вторым событием пары, ни формы "
        f"строки ленты"
    )


def test_the_call_pass_contains_no_insert_at_all() -> None:
    """Внутри прохода звонков нет ни одной вставки — ни в провенанс, ни во фрагменты.

    Признак сужен до ПРОХОДА, а не до имени таблицы: ``insert into
    public.content_span`` в том же файле законен и несёт корпус активной версии,
    и запрет по имени таблицы отменил бы его.
    """
    node = _pass_node(LOADER.read_text("utf-8"))
    offenders = [text for text in _strings_of(node) if ANY_INSERT.search(text)]
    assert offenders == [], (
        f"проход звонков вставляет строки сам: {offenders}. Он имеет право только звать "
        f"цепочку, доводить состояния писателями продукта и приводить метки времени к "
        f"моменту события"
    )


def test_the_constants_the_call_pass_uses_insert_nothing_either() -> None:
    """Константы, которыми пользуется проход, тоже не вставляют.

    Без этой половины предыдущий узел обходится переносом текста вставки в
    модульную константу: тело функции остаётся чистым, а вставка происходит.
    """
    source = LOADER.read_text("utf-8")
    tree = ast.parse(source)
    used = {item.id for item in ast.walk(_pass_node(source)) if isinstance(item, ast.Name)}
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
# Обязательное: вторая половина, без которой запрет зелен у пустого прохода
# ---------------------------------------------------------------------------


def test_the_call_pass_calls_the_product_chain_by_name() -> None:
    """Проход ЗОВЁТ цепочку приёма событий АТС.

    Гейт «не вставляет» без этого зелен и у прохода, который не делает вообще
    ничего, — то есть у контура, в котором звонков по-прежнему ноль.
    """
    node = _pass_node(LOADER.read_text("utf-8"))
    assert CHAIN_CALL in _called_names(node), (
        f"проход звонков не зовёт {CHAIN_CALL}: «положено цепочкой» стало бы утверждением "
        f"о коде, которого нет"
    )


def test_the_call_pass_has_a_product_caller() -> None:
    """У прохода есть вызывающий В ПРОДУКТЕ, а не только в узлах.

    Это ровно болезнь ``D35``: ``mailseed.append_mail`` работал безупречно и не
    вызывался ниоткуда, кроме теста, — письма сида в контуре не появлялись
    НИКОГДА, а прогон был зелен. Проход звонков, написанный и не позванный из
    ``load()``, повторил бы её дословно.
    """
    callers = _product_callers(PASS_NAME)
    assert callers, (
        f"у `{PASS_NAME}` нет ни одного вызывающего в продукте: звонки в поднятом контуре "
        f"не появятся никогда, а приёмка плотности снова будет мерить память исполнителя о "
        f"посадке обстановки SQL'ем"
    )


def test_the_declared_stub_of_the_missing_bytes_is_announced_in_both_homes() -> None:
    """Отсутствие БАЙТОВ записи объявлено ДВАЖДЫ — в докстроке прохода и в выводе сида.

    Утверждаются обе половины, и ни одна не следует из другой: заглушка,
    объявленная только в коде, не видна администратору поднятого контура;
    объявленная только в выводе — не видна читателю кода. Тихой она быть не
    имеет права: «Скачать запись» у сидового звонка отвечает 404, и это
    ОБЪЯВЛЕННОЕ состояние (``D-09-17``/``D-09-18``), а не дефект.
    """
    source = LOADER.read_text("utf-8")
    docstring = ast.get_docstring(_pass_node(source)) or ""
    missing_in_code = [word for word in BYTES_MARKERS if word not in docstring.lower()]
    assert not missing_in_code, (
        f"докстрока прохода не объявляет отсутствия байтов записи: не хватает "
        f"{missing_in_code}. Читатель кода узнал бы про 404 у «Скачать запись» от "
        f"заказчика, а не от автора"
    )

    printed = " ".join(_announced(source)).lower()
    missing_in_output = [word for word in BYTES_MARKERS if word not in printed]
    assert not missing_in_output, (
        f"вывод сида не объявляет отсутствия байтов записи: не хватает "
        f"{missing_in_output}. Администратор свежего контура прочитал бы про заглушку "
        f"только в исходнике, которого у него нет"
    )


# ---------------------------------------------------------------------------
# Канарейки: приборы обязаны НАХОДИТЬ подсаженное и МОЛЧАТЬ там, где пусто
# ---------------------------------------------------------------------------


def test_the_prober_of_callers_is_silent_where_there_is_no_caller() -> None:
    """Канарейка прибора вызывающих: на имени без вызывающего он возвращает ПУСТО.

    Без неё узел выше зелен у прибора, который считает что угодно — например
    ОПРЕДЕЛЕНИЯ вместо вызовов. Прибор дом прохода не исключает (разбор — в его
    докстроке), поэтому канарейка обязана жить в ТОМ ЖЕ файле: ``def
    tables_referencing_tenant(`` в ``loader.py`` есть, вызовов в продукте нет ни
    одного.
    """
    assert _product_callers(INTERNAL_ONLY) == {}, (
        f"прибор нашёл продуктовых вызывающих у `{INTERNAL_ONLY}`, которых быть не должно: "
        f"он считает не вызовы, а определения"
    )


def test_the_scanner_catches_a_planted_call_provenance_insert(tmp_path: Path) -> None:
    """Подсаженная вставка провенанса находится. Без канарейки «чисто» = «не смотрит»."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        'SQL = "insert into app.call (id, tenant_id) values (%s, %s)"\n', encoding="utf-8"
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT), (
        "прибор не нашёл подсаженную вставку провенанса звонка — «чисто» означало бы «не смотрит»"
    )


def test_the_scanner_does_not_catch_the_same_words_in_a_comment(tmp_path: Path) -> None:
    """Те же слова В КОММЕНТАРИИ — не находка, и это вторая половина канарейки.

    Признак-подстрока по исходнику не различает код и пояснение, а пояснение
    здесь законно и обильно: ровно этот запрет объяснён комментариями в
    ``loader.py``. Поэтому литералы берутся РАЗБОРОМ, и узел утверждает именно
    это различие.
    """
    planted = tmp_path / "commented.py"
    planted.write_text(
        "# нельзя писать insert into app.call — пишет цепочка приёма\nVALUE = 1\n",
        encoding="utf-8",
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT) == [], (
        "разбор нашёл вставку в комментарии — гейт краснел бы на пояснении, и лечилось "
        "бы это вычёркиванием пояснения"
    )


def test_the_call_pass_prober_refuses_a_tree_without_the_pass() -> None:
    """Прибор, не нашедший свой дом, ОТКАЗЫВАЕТ, а не зеленеет.

    Случай №4 каталога фазы 6 в чистом виде: переименовали проход — гейт молча
    перестал что-либо проверять.

    ``tmp_path`` в сигнатуре больше нет. Он стоял «ради единой формы трёх проб»
    и держался наполнительным `assert tmp_path.exists()` — утверждением, которое
    не может быть ложным. В файле, весь смысл которого есть ловля утверждений ни
    о чём, такое читается как пример того, против чего файл написан; единая
    форма достигается дешевле — отсутствием неиспользуемого параметра.
    """
    with pytest.raises(AssertionError):
        _pass_node("def something_else() -> None:\n    return None\n")
