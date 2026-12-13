"""Гейт: цепочка приезжает в запрос СПИСКОМ, и ни один зовущий не остался со скаляром.

``tests/boundary/test_merge_chain_scope.py`` разносит по спискам ЧИТАТЕЛЕЙ
истории — то есть отвечает на вопрос «этот запрос обязан спрашивать цепочку?».
Ни одного утверждения о ЗОВУЩИХ там нет, и полный прогон фазы 10 показал цену
этого пробела числом: **девять узлов** упали на
``psycopg.errors.InvalidTextRepresentation: malformed array literal`` и
``ProgrammingError: query parameter missing: client_ids``, потому что четыре
места продолжали подавать в чейн-скоупный запрос ОДИН идентификатор после того,
как предикат стал ``= any(%s::uuid[])``.

Правку callee и правку зовущего разделяет один прогон, и именно он в фазе не
случился: все девять узлов помечены ``slow`` и вычеркнуты из ``--quick``.
Гейт существует затем, чтобы расхождение ловилось ЧТЕНИЕМ ДЕРЕВА, а не прогоном
полосы, которая идёт сорок минут.

ЧТО ИМЕННО УТВЕРЖДАЕТСЯ, В ДВУХ ЧАСТЯХ
---------------------------------------

**Половина первая — у скоупа ОДНО имя.** Каждый запрос дерева, чей предикат
карточки сравнивает ``client_id``/``subject_id`` с массивом, обязан звать этот
массив ``client_ids`` (именованная форма) либо не именовать его вовсе
(позиционная). Второе имя — ``client_id`` рядом с ``client_ids`` — это ровно та
опечатка, которой упал ``test_tenant_isolation_seed``: словарь с ключом
``client_id`` отвергается драйвером, и отказ приезжает из чужого кадра стека.

**Половина вторая — у каждого зовущего СПИСОК.** Место, исполняющее такой
запрос, обязано подать на место скоупа выражение, которое списком ЯВЛЯЕТСЯ по
синтаксису: литерал списка, ``list(...)``, ``sorted(...)``, включение, либо имя,
которому в этой же функции присвоено одно из перечисленного. ``str(client_id)``
на этом месте — не «цепочка из одного звена», а отказ базы.

ПОЧЕМУ ГЕЙТ, А НЕ ТИП
----------------------

Тип закрыл бы только продуктовый путь: ``corpus_for(client_ids: Sequence[Any])``
у воркера уже объявлен, и ни один из четырёх сломавшихся зовущих через него не
шёл. Все четверо — узлы, которые берут ПРОДУКТОВЫЙ ТЕКСТ запроса разбором
исходника (воркер рядом с бэкендом не ставится, ``D-16``) и связывают параметры
руками. Там типа нет вовсе и быть не может: между текстом запроса и кортежем
параметров нет ни одной сигнатуры.

Вдобавок ``str`` сам по себе есть ``Sequence[str]``, поэтому аннотация
``Sequence[Any]`` скаляр-строку не отвергает даже там, где сигнатура есть, —
``mypy --strict`` на ``client_ids=str(client_id)`` молчит. То есть «тип, который
не может быть скаляром» в этом месте недостижим без своего класса-обёртки, а
обёртка не помогла бы ровно тем четверым, ради которых гейт и пишется.

РАЗРЕШЕНИЕ ЗАПРОСА У ЗОВУЩЕГО — ЧЕТЫРЕ ФОРМЫ, И ВСЕ ЧЕТЫРЕ В ДЕРЕВЕ ЕСТЬ
-------------------------------------------------------------------------

1. **Имя константы** (``uow.execute(_SPAN_SQL, …)``) — продуктовый путь.
2. **Имя через модуль** (``ask_store._HAS_ACTIVE_SPANS``) — узлы, которым
   продуктовый запрос доступен импортом.
3. **Вызов, называющий константу** — узлы, которым он доступен только разбором
   исходника: ``worker_sql("_SPANS")`` называет её строкой прямо в аргументе, а
   ``corpus_query()`` и ``_spans_query_of_the_worker()`` называют её внутри
   своего тела (регулярным выражением по исходнику воркера). Обе подформы
   разрешаются одинаково: имя чейн-константы, встреченное в вызове или в теле
   вызываемой функции того же модуля, делает вызов чейн-запросом.
4. **Локальное имя** (``query = corpus_query()``, ``sql = worker_sql("_SPANS")``
   строкой выше ``execute``) — разрешается присваиванием в той же функции.

Формы 3 и 4 — не догадка про стиль, а единственный способ увидеть те самые
четыре места: продуктовой константы в их кадре нет, а два из них вдобавок
исполняют запрос по локальному имени. Замер: без формы 4 гейт находит ДВА
сломавшихся места из четырёх и молчит о ``_collect_corpus`` и
``corpus_quotes``.
"""

from __future__ import annotations

import ast
import pathlib
import re
from typing import Final

_ROOT: Final = pathlib.Path(__file__).resolve().parents[2].parent

#: Деревья, которые гейт разбирает целиком. Тесты входят наравне с исходниками,
#: и это несущее решение: все четыре сломавшихся зовущих лежали в тестах, а гейт,
#: смотрящий только в ``src``, был бы зелен ровно в том прогоне, который упал.
_TREES: Final[tuple[pathlib.Path, ...]] = (
    _ROOT / "backend" / "src" / "corecrm",
    _ROOT / "backend" / "tests",
    _ROOT / "worker" / "src" / "corecrm_worker",
    _ROOT / "worker" / "tests",
)

#: Единственное имя скоупа цепочки. Объявлено здесь, а не выведено из дерева:
#: выведенное совпало бы с деревом ВСЕГДА, в том числе в день, когда рядом
#: появилось второе имя.
SCOPE_NAME: Final = "client_ids"

#: Предикат карточки, сравнивающий её с МАССИВОМ. Две формы, обе в дереве:
#: ``= any(...)`` у точечных разрешений и у корпуса, ``unnest(...) as scope`` у
#: ленты — там латераль по звеньям, и замер её выбрал (``D-10-25``).
_CHAIN_PREDICATES: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\b(?:client_id|subject_id)\s*=\s*any\(\s*%(?:\((?P<named>\w+)\))?s::uuid\[\]"),
    re.compile(r"unnest\(\s*%(?:\((?P<named>\w+)\))?s::uuid\[\]\s*\)\s*as\s+scope\b"),
)

#: Выражения, которые списком ЯВЛЯЮТСЯ. ``tuple`` здесь нет намеренно: psycopg
#: адаптирует кортеж в составной тип (``record``), а не в массив, поэтому
#: ``(str(x),)`` на месте скоупа — такой же отказ, как сама строка, только
#: сообщение у него другое.
_LIST_CALLS: Final[frozenset[str]] = frozenset({"list", "sorted"})


def _text_of(node: ast.AST) -> str | None:
    """Текст строковой константы или f-строки; ``None`` — не строка.

    У f-строки склеиваются ТОЛЬКО постоянные куски: подстановки дерева
    (``{OBSERVED}``, ``{DOCUMENT_KIND}``) плейсхолдеров не содержат, и их
    пропуск не сдвигает ни одного ``%s``.
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    return None


def _chain_slot(sql: str) -> tuple[str, str | int] | None:
    """Где в этом запросе живёт скоуп цепочки: имя или позиция.

    Позиция считается числом ``%s`` ДО предиката, а не порядком в сигнатуре: так
    перестановка параметров становится наблюдаемой, а не молча принятой.
    """
    for pattern in _CHAIN_PREDICATES:
        found = pattern.search(sql)
        if found is None:
            continue
        named = found.group("named")
        if named:
            return ("named", named)
        return ("positional", sql.count("%s", 0, found.start()))
    return None


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """Строковые константы уровня модуля: имя в текст."""
    constants: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets: list[ast.expr] = [node.target]
            value = node.value
        elif isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        else:
            continue
        if value is None:
            continue
        text = _text_of(value)
        if text is None:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                constants[target.id] = text
    return constants


def _sources() -> dict[pathlib.Path, ast.Module]:
    """Разобранные файлы всех четырёх деревьев."""
    parsed: dict[pathlib.Path, ast.Module] = {}
    for tree in _TREES:
        for path in sorted(tree.rglob("*.py")):
            parsed[path] = ast.parse(path.read_text(encoding="utf-8"))
    return parsed


def _chain_queries() -> dict[str, tuple[str, str | int]]:
    """Имя чейн-запроса в его слот скоупа, по всему дереву."""
    queries: dict[str, tuple[str, str | int]] = {}
    for module in _sources().values():
        for name, sql in _module_constants(module).items():
            slot = _chain_slot(sql)
            if slot is not None:
                queries[name] = slot
    return queries


def _named_in(node: ast.AST, names: frozenset[str]) -> bool:
    """Встречается ли внутри узла имя из набора — идентификатором или строкой."""
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and inner.id in names:
            return True
        if isinstance(inner, ast.Attribute) and inner.attr in names:
            return True
        if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
            if any(name in inner.value for name in names):
                return True
    return False


def _assigned_in(name: str, scope: ast.AST | None) -> ast.expr | None:
    """Выражение, присвоенное этому имени В ЭТОЙ ЖЕ функции; ``None`` — нет такого.

    Локальная переменная — четвёртая форма, и без неё гейт молчал бы о ДВУХ из
    четырёх сломавшихся мест: и ``_collect_corpus`` (``query = corpus_query()``),
    и ``corpus_quotes`` (``sql = worker_sql("_SPANS")``) исполняют запрос по
    имени, а не выражением.
    """
    if scope is None:
        return None
    for inner in ast.walk(scope):
        if isinstance(inner, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in inner.targets
        ):
            return inner.value
        if (
            isinstance(inner, ast.AnnAssign)
            and isinstance(inner.target, ast.Name)
            and inner.target.id == name
        ):
            return inner.value
    return None


def _resolve_query(
    node: ast.expr,
    known: frozenset[str],
    functions: dict[str, ast.AST],
    scope: ast.AST | None,
) -> str | None:
    """Имя чейн-запроса, который исполняет это выражение, либо ``None``.

    Четыре формы разобраны в докстроке модуля. Вызов разрешается своим
    аргументом (``worker_sql("_SPANS")``) либо телом вызываемой функции того же
    модуля (``corpus_query()``) — иначе узлы, берущие запрос разбором исходника
    воркера, гейту не видны вовсе; локальное имя — присваиванием в той же
    функции.
    """
    if isinstance(node, ast.Name) and node.id in known:
        return node.id
    if isinstance(node, ast.Attribute) and node.attr in known:
        return node.attr
    if isinstance(node, ast.Call):
        for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
            text = _text_of(argument)
            if text is not None and text in known:
                return text
        callee = node.func
        name = (
            callee.id
            if isinstance(callee, ast.Name)
            else callee.attr
            if isinstance(callee, ast.Attribute)
            else None
        )
        body = None if name is None else functions.get(name)
        if body is not None:
            for candidate in sorted(known):
                if _named_in(body, frozenset({candidate})):
                    return candidate
        return None
    if isinstance(node, ast.Name):
        assigned = _assigned_in(node.id, scope)
        if assigned is not None:
            return _resolve_query(assigned, known, functions, None)
    return None


def _is_a_list(node: ast.expr, scope: ast.AST | None) -> bool:
    """Списком ли ЯВЛЯЕТСЯ это выражение.

    Имя разрешается присваиваниями В ТОЙ ЖЕ функции — одного уровня хватает и
    больше не нужно: продуктовые места пишут ``scope = list(await
    merge_chain(...))`` строкой выше вызова, а цепочка длиннее одного шага
    означала бы, что скоуп собирается не там, где исполняется запрос.
    """
    if isinstance(node, ast.List | ast.ListComp):
        return True
    if isinstance(node, ast.Call):
        callee = node.func
        if isinstance(callee, ast.Name) and callee.id in _LIST_CALLS:
            return True
        if isinstance(callee, ast.Attribute) and callee.attr in _LIST_CALLS:
            return True
        return False
    if isinstance(node, ast.Await):
        return False
    if isinstance(node, ast.Name) and scope is not None:
        for inner in ast.walk(scope):
            assigned: ast.expr | None = None
            if isinstance(inner, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == node.id for target in inner.targets
            ):
                assigned = inner.value
            elif (
                isinstance(inner, ast.AnnAssign)
                and isinstance(inner.target, ast.Name)
                and inner.target.id == node.id
            ):
                assigned = inner.value
            if assigned is not None and _is_a_list(assigned, None):
                return True
    return False


def _executions(module: ast.Module) -> list[tuple[ast.Call, ast.AST | None]]:
    """Вызовы ``…execute(запрос, параметры)`` и функция, внутри которой они стоят."""
    found: list[tuple[ast.Call, ast.AST | None]] = []

    def walk(node: ast.AST, enclosing: ast.AST | None) -> None:
        for child in ast.iter_child_nodes(node):
            inner = (
                child if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else enclosing
            )
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "execute"
                and len(child.args) >= 2
            ):
                found.append((child, enclosing))
            walk(child, inner)

    walk(module, None)
    return found


def test_the_scope_of_the_chain_carries_exactly_one_name_across_the_tree() -> None:
    """Второе имя рядом с ``client_ids`` — это опечатка, отказывающая у драйвера.

    Проба срывом: переименовать плейсхолдер в ``ask/store.py`` в
    ``%(client_id)s`` — гейт краснеет именем константы и именем плейсхолдера.
    """
    wrong = sorted(
        f"{name}: %({slot[1]})s"
        for name, slot in _chain_queries().items()
        if slot[0] == "named" and slot[1] != SCOPE_NAME
    )
    assert not wrong, (
        f"скоуп цепочки назван не {SCOPE_NAME!r}: {wrong}. Второе имя у одного предмета "
        f"означает, что половина зовущих подаёт словарь с одним ключом, половина — с другим, "
        f"и отказ приезжает из кадра драйвера, а не из места ошибки"
    )


def test_the_gate_still_finds_the_queries_it_is_written_about() -> None:
    """Канарейка: гейт, который ничего не нашёл, неотличим от гейта без предмета.

    Смени продукт форму предиката (скажем, на ``= any(%s::text[])``) — и
    соседний узел стал бы вечно-зелёным молча. Число здесь НЕ равенство: новые
    чейн-запросы появляются планами, и гейт не обязан пересматриваться от
    каждого. Он обязан краснеть, когда их не осталось ВОВСЕ.
    """
    queries = _chain_queries()
    assert len(queries) >= 8, (
        f"чейн-запросов в дереве найдено {len(queries)}: {sorted(queries)}. Признак "
        f"предиката перестал находить продуктовые запросы, то есть соседний узел "
        f"больше ничего не стережёт"
    )
    assert "_SPANS" in queries, (
        "корпус воркера (_SPANS) среди чейн-запросов не найден — а именно на нём "
        "упали восемь из девяти узлов полного прогона фазы 10"
    )


def test_every_caller_of_a_chain_query_binds_a_list_and_not_a_scalar() -> None:
    """Скоуп у зовущего — СПИСОК по синтаксису, а не «цепочка из одного звена».

    Проба срывом: вернуть ``(str(tenant_id), str(client_id), ...)`` в
    ``test_document_fields._corpus_of`` — гейт краснеет адресом строки и текстом
    выражения, а не сообщением базы из чужого кадра стека.
    """
    queries = _chain_queries()
    known = frozenset(queries)
    offenders: list[str] = []

    for path, module in _sources().items():
        functions: dict[str, ast.AST] = {
            node.name: node
            for node in ast.walk(module)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        for call, enclosing in _executions(module):
            name = _resolve_query(call.args[0], known, functions, enclosing)
            if name is None:
                continue
            kind, slot = queries[name]
            where = f"{path.relative_to(_ROOT).as_posix()}:{call.lineno}"
            params = call.args[1]
            if kind == "named":
                if not isinstance(params, ast.Dict):
                    continue
                keys = [_text_of(key) for key in params.keys if key is not None]
                if slot not in keys:
                    offenders.append(
                        f"{where}: {name} ждёт %({slot})s, "
                        f"а подано {sorted(key for key in keys if key)}"
                    )
                    continue
                bound = [
                    value
                    for key, value in zip(params.keys, params.values, strict=True)
                    if key is not None and _text_of(key) == slot
                ]
                if not _is_a_list(bound[0], enclosing):
                    offenders.append(f"{where}: {name}[{slot}] = {ast.unparse(bound[0])}")
            else:
                if not isinstance(params, ast.Tuple | ast.List):
                    continue
                index = int(slot)
                if index >= len(params.elts):
                    offenders.append(
                        f"{where}: {name} ждёт скоуп параметром №{index + 1}, "
                        f"а параметров подано {len(params.elts)}"
                    )
                    continue
                if not _is_a_list(params.elts[index], enclosing):
                    offenders.append(
                        f"{where}: {name}[{index}] = {ast.unparse(params.elts[index])}"
                    )

    assert not offenders, (
        f"скоуп цепочки подан НЕ списком: {offenders}. Предикат карточки сравнивает "
        f"её с массивом, и одиночный идентификатор на этом месте не «цепочка из одного "
        f"звена», а отказ базы malformed array literal"
    )
