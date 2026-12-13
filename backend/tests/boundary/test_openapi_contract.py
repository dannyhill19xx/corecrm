"""Контракт документа OpenAPI: одна декларация — две совпадающие схемы.

Гарантия 3 из ``Pattern 1``: «схемы поверхностей не расходятся». У команды две
поверхности — человек через HTTP и агент через tool-схему, — и обе обязаны быть
порождены из одной модели. Разъехавшиеся схемы означают, что агент вызывает
команду с аргументами, которых HTTP-контракт не принимает (или наоборот), и
обнаружится это на первом ходу агента в фазе 5, а не здесь.

Второй узел этого файла — ``test_no_total_counters`` — про D-18: счётчик «из N»
раскрывает объём невидимого, и его добавляют по привычке, а не по злому умыслу.
Поэтому это контракт-тест, а не пункт ревью.

Третий — ``test_the_committed_openapi_document_matches_the_application`` — первое
звено цепочки, которая делает сгенерированные TypeScript-типы **проверяемым
свойством**, а не удобством:

1. этот тест не даёт ``frontend/src/lib/openapi.json`` отстать от приложения;
2. ``frontend/src/lib/api-types.test.ts`` не даёт ``api-types.d.ts`` отстать от
   схемы;
3. ``tsc --noEmit`` не даёт коду фронтенда разойтись с типами.

Ровно этого звена не хватало планам ``01-01``, ``01-06`` и ``01-07``, и ровно
поэтому все три откладывали ``openapi-typescript``.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from starlette.routing import BaseRoute, Route

from corecrm.api.app import create_app
from corecrm.app import tool_registry
from corecrm.app.commands import COMMAND_REGISTRY, load_all

#: Документ строится один раз: `create_app()` собирает роутеры, но lifespan не
#: запускается, поэтому БД не нужна.
COMMANDS = dict(load_all())

#: Закоммиченная копия документа. Живёт у ПОТРЕБИТЕЛЯ контракта, а не у
#: производителя: из неё генерируются типы браузера, и держать её в `backend/`
#: означало бы, что фронтенд собирается из файла, которого в его дереве нет.
COMMITTED_DOCUMENT = (
    Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "openapi.json"
)

#: Как перегенерировать документ. Команда записана в сообщении об ошибке, а не в
#: чьей-то памяти: тест, который говорит «расходится», но не говорит «сделай
#: так», чинят удалением.
REGENERATE = (
    'cd backend && uv run python -c "import json, pathlib; '
    "from corecrm.api.app import create_app; "
    "pathlib.Path('../frontend/src/lib/openapi.json').write_text("
    "json.dumps(create_app().openapi(), ensure_ascii=False, indent=2, sort_keys=True) + '\\n',"
    " encoding='utf-8')\""
)

#: Имена полей, которых не должно быть ни в одной модели ответа.
#:
#: Проверяются именно ИМЕНА, а не текст документа: слово «total» встречается в
#: пояснениях к моделям — и это правильно, там объясняется, почему счётчика нет.
#: Гейт, красный на объяснении самого себя, сначала сужают, а потом выключают
#: (Pitfall 5); ровно на этом план `01-07` уже споткнулся.
FORBIDDEN_FIELDS = frozenset({"total", "total_count", "count", "results_count"})


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    return dict(create_app().openapi())


def _body_schema(document: dict[str, Any], name: str) -> dict[str, Any]:
    """Схема тела запроса команды, развёрнутая из ``components``."""
    operation = document["paths"][f"/api/commands/{name}"]["post"]
    reference = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    return dict(document["components"]["schemas"][reference.rsplit("/", maxsplit=1)[-1]])


def test_the_registry_is_not_empty() -> None:
    """Иначе оба теста ниже вечно зелёные и ничего не проверяют."""
    assert COMMANDS, "реестр команд пуст — контракт схем проверять не на чем"
    assert set(COMMANDS) == set(COMMAND_REGISTRY)


def test_every_api_command_has_exactly_one_write_endpoint(document: dict[str, Any]) -> None:
    """Роутер строится ИЗ РЕЕСТРА, а не пишется руками.

    Тест итерирует реестр целиком и никогда не утверждает их число: иначе он
    краснел бы при параллельном мерже планов, регистрирующих свои команды.
    """
    for name, command in sorted(COMMANDS.items()):
        if "api" not in command.Meta.surfaces:
            continue
        path = f"/api/commands/{name}"
        assert path in document["paths"], f"команда {name} объявлена на поверхности api, но URL нет"
        assert set(document["paths"][path]) == {"post"}, (
            f"{path}: у команды обязан быть ровно один метод — POST"
        )


def _differing_paths(left: Any, right: Any, prefix: str = "") -> list[str]:
    """Пути, по которым две схемы расходятся. Пусто — схемы совпадают."""
    if isinstance(left, dict) and isinstance(right, dict):
        found: list[str] = []
        for key in sorted(set(left) | set(right)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in left or key not in right:
                found.append(path)
            else:
                found.extend(_differing_paths(left[key], right[key], path))
        return found
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return [prefix]
        return [
            path
            for index, (item, other) in enumerate(zip(left, right, strict=True))
            for path in _differing_paths(item, other, f"{prefix}[{index}]")
        ]
    return [] if left == right else [prefix]


def test_command_schemas_match_tool_schemas(document: dict[str, Any]) -> None:
    """JSON Schema HTTP-контракта совпадает с JSON Schema tool-схемы.

    Источник у обеих один — ``Command.model_json_schema()``. Тест существует не
    затем, чтобы поймать опечатку, а затем, чтобы поймать РУЧНОЙ DTO: как только
    кто-нибудь опишет тело запроса отдельной моделью «чтобы было удобнее», две
    поверхности разойдутся молча.

    **Единственное допустимое расхождение — ключ ``default``**, и утверждается
    это именно так: расходиться разрешено не «где-нибудь», а ровно по путям,
    оканчивающимся на ``.default``. FastAPI не выносит умолчания полей в схему
    тела запроса (умолчание применяет модель, а не вызывающий, и «можно не
    присылать» уже записано в ``required``), а ``model_json_schema()`` их
    оставляет. Как только FastAPI начнёт терять что-нибудь ещё — имя поля, тип,
    ``additionalProperties`` — тест покраснеет с точным путём.

    **Вложенные модели сверяются ОТДЕЛЬНО, и это расширение плана ``06-14``.**
    До ``digest.send`` (первой команды с полем-моделью) вложенных определений в
    реестре не было вовсе, поэтому сравнивать было нечего. Теперь они есть, и
    живут в двух РАЗНЫХ местах: ``model_json_schema()`` кладёт их в ``$defs``,
    FastAPI — в ``components/schemas`` документа. Ссылка на них при этом одна и
    та же (``ref_template`` совпадает с адресом компонентов), то есть свойства
    команды сходятся дословно, а ``$defs`` присутствует ровно в одной из схем.

    Выбросить ``$defs`` из сравнения значило бы ОСЛАБИТЬ гейт: ручной DTO,
    подсунутый вложенной моделью, прошёл бы незамеченным. Поэтому вместо
    исключения — сверка: каждое определение из ``$defs`` сравнивается с
    одноимённым компонентом документа. Гейт стал строже, а не мягче.
    """
    components = dict(document.get("components", {}).get("schemas", {}))

    for name, command in sorted(COMMANDS.items()):
        if "api" not in command.Meta.surfaces:
            continue
        http_schema = _body_schema(document, name)
        tool_schema = command.model_json_schema(ref_template="#/components/schemas/{model}")

        # Вложенные определения — из компонентов документа против `$defs`
        # модели. Отсутствие компонента здесь и есть тот самый ручной DTO:
        # ссылка ведёт в никуда, а браузер получает схему без определения.
        for nested, definition in sorted(dict(tool_schema.pop("$defs", {})).items()):
            assert nested in components, (
                f"вложенная модель {nested} команды {name} не попала в components/schemas: "
                f"ссылка ведёт в никуда"
            )
            differing = [
                path
                for path in _differing_paths(components[nested], definition)
                if not path.endswith(".default")
            ]
            assert differing == [], (
                f"вложенная модель {nested} команды {name} разошлась по путям {differing}.\n"
                f"  HTTP: {components[nested]}\n  tool: {definition}"
            )

        unexpected = [
            path
            for path in _differing_paths(http_schema, tool_schema)
            if not path.endswith(".default")
        ]
        assert unexpected == [], (
            f"схемы команды {name} разошлись по путям {unexpected}.\n"
            f"  HTTP: {http_schema}\n  tool: {tool_schema}"
        )


def test_the_schema_comparison_actually_catches_a_difference() -> None:
    """Канарейка: сравнение, не замечающее подмены, неотличимо от выключенного."""
    original = {"properties": {"client_id": {"type": "string"}}, "required": ["client_id"]}
    renamed = {"properties": {"client": {"type": "string"}}, "required": ["client_id"]}
    assert _differing_paths(original, original) == []
    assert _differing_paths(original, renamed) == [
        "properties.client",
        "properties.client_id",
    ]


def _in_dispatch_order(routes: list[BaseRoute]) -> list[Route]:
    """Развернуть обёртки подключённых роутеров в плоский список в порядке разбора."""
    flat: list[Route] = []
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            flat.extend(_in_dispatch_order(included.routes))
        elif isinstance(route, Route):
            flat.append(route)
    return flat


def _property_names(node: Any, path: str = "") -> list[tuple[str, str]]:
    """Все имена свойств документа вместе с путём до них."""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if key == "properties" and isinstance(value, dict):
                found.extend((f"{here}.{name}", str(name)) for name in value)
            found.extend(_property_names(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_property_names(item, f"{path}[{index}]"))
    return found


def _patterns(node: Any, path: str = "") -> list[tuple[str, str]]:
    """Все значения ключа ``pattern`` документа вместе с путём до них."""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}"
            if key == "pattern" and isinstance(value, str):
                found.append((here, value))
            found.extend(_patterns(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_patterns(item, f"{path}[{index}]"))
    return found


def _union_keywords_beside_properties(node: Any, path: str = "") -> list[str]:
    """Пути узлов, несущих ``properties`` на одном уровне с ``anyOf``/``oneOf``.

    Одна функция на гейт и канарейку: канарейка проверяет ТОТ ЖЕ код, что стоит
    в гейте, — иначе она доказывала бы работоспособность копии. ``anyOf``
    ВНУТРИ схемы свойства (nullable-поле pydantic) узла с ``properties`` не
    несёт и сюда не попадает.
    """
    found: list[str] = []
    if isinstance(node, dict):
        if "properties" in node and ("anyOf" in node or "oneOf" in node):
            found.append(path or "<root>")
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            found.extend(_union_keywords_beside_properties(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_union_keywords_beside_properties(item, f"{path}[{index}]"))
    return found


def _union_keywords_anywhere(node: Any, path: str = "") -> list[str]:
    """Пути ВСЕХ узлов контракта, несущих ``anyOf``/``oneOf``, на любой глубине.

    Более широкий обходчик, чем :func:`_union_keywords_beside_properties`: тот
    ловит union РЯДОМ с ``properties`` (вырождение грамматики в «любой JSON»,
    Pitfall 4), этот — union ГДЕ УГОДНО, включая nullable-союз ВНУТРИ схемы
    свойства. Второй гейт понадобился, потому что живой прогон 04-06 измерил
    отказ этажом выше грамматики: шаблон GGUF на строке 94 делает
    ``ty in ["number","integer"]`` над отсутствующим верхнеуровневым ``type``
    союза и роняет ВЕСЬ tool-блок — ``POST /apply-template`` отвечает 400
    ``Cannot perform operation on null values``, ровно 4 команды из 8.

    Одна функция на гейт и канарейку: канарейка зовёт ЭТОТ код, а не его копию.
    """
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if key in ("anyOf", "oneOf"):
                found.append(here)
            found.extend(_union_keywords_anywhere(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_union_keywords_anywhere(item, f"{path}[{index}]"))
    return found


def _null_types_anywhere(node: Any, path: str = "") -> list[str]:
    """Пути всех узлов контракта, объявляющих тип ``null``.

    Ловятся ОБЕ формы записи: скалярная (``"type": "null"``, которую порождает
    pydantic внутри nullable-союза) и списочная (``"type": ["string", "null"]``,
    которую написали бы руками). Для шаблона GGUF обе одинаково невыразимы, и
    гейт, знающий только первую, был бы гейтом на одну конкретную библиотеку,
    а не на форму контракта.
    """
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if key == "type" and (value == "null" or (isinstance(value, list) and "null" in value)):
                found.append(here)
            found.extend(_null_types_anywhere(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_null_types_anywhere(item, f"{path}[{index}]"))
    return found


def test_no_total_counters(document: dict[str, Any]) -> None:
    """D-18. Ни одна модель документа не несёт счётчика «всего».

    «Показано 12 из 40» раскрывает объём невидимого: менеджер узнаёт, что в
    контуре сорок клиентов, видя двенадцать. Запрет распространяется на **все**
    поверхности (§ Экран 8, правило 1), поэтому проверяется весь документ, а не
    отдельные модели: счётчик добавляют по привычке, а не по решению, и
    следующая страница списка приедет с ним, если её никто не остановит.

    Сканируются имена свойств. Текст пояснений намеренно не сканируется: в
    пояснениях слово «total» стоит там, где объясняется, почему счётчика нет.
    """
    offenders = sorted(
        f"{path} ({name})"
        for path, name in _property_names(document)
        if name.lower() in FORBIDDEN_FIELDS
    )
    assert offenders == [], (
        "в документе OpenAPI появился счётчик:\n  "
        + "\n  ".join(offenders)
        + "\n\nD-18 запрещает «показано N из M» на всех поверхностях. "
        "«Есть ли ещё» определяется лишней строкой (LIMIT n+1), а не подсчётом."
    )


def test_no_schema_name_carries_the_address_of_its_module(document: dict[str, Any]) -> None:
    """Два одноимённых класса в одном документе переименовывают ЧУЖИЕ схемы.

    **Гейт заведён замером, а не из осторожности** (план ``10-13``,
    2026-09-27). Новый модуль срезов объявил ``Denominator`` — класс с таким
    именем в дереве уже был (``queries/agent_metrics.py``), — и pydantic перешёл
    на имена с адресом модуля:
    ``corecrm__app__queries__agent_metrics__Denominator``. После этого FastAPI
    перестал склеивать схемы валидации и сериализации и расщепил РОДИТЕЛЕЙ:
    ``AgentMetric`` превратился в ``AgentMetric-Input`` и
    ``AgentMetric-Output``. То есть правка в одном модуле переименовала схемы
    чужого экрана, и ``api-types.d.ts`` у него молча перестал совпадать.

    Симптом при этом указывал не туда, куда чинить: покраснел
    :func:`test_command_schemas_match_tool_schemas` сообщением «вложенная
    модель ``AgentMetric`` команды ``digest.send`` не попала в
    components/schemas», хотя ни ``AgentMetric``, ни ``digest.send`` никто не
    трогал. Этот узел называет ПРИЧИНУ: имя схемы с адресом модуля внутри — и
    есть коллизия имён классов.

    Суффиксы ``-Input``/``-Output`` проверяются тем же узлом и по тому же
    доводу: они — второе наблюдаемое следствие той же коллизии, и появление
    любого из двух признаков означает, что имена схем документа больше не
    совпадают с именами моделей.
    """
    names = sorted(document.get("components", {}).get("schemas", {}))
    assert names, "в документе нет ни одной схемы — прибор смотрит не туда"
    offenders = [name for name in names if "__" in name or name.endswith(("-Input", "-Output"))]
    assert offenders == [], (
        "имена схем документа разошлись с именами моделей:\n  "
        + "\n  ".join(offenders)
        + "\n\nПричина — ДВА класса с одним именем в дереве ответов. "
        "Переименуйте новый (тот, что приехал последним), а не старый: "
        "имя старого уже уехало в api-types.d.ts и в код экрана."
    )


#: Поля, по которым интерфейс собирает строку охвата «Переписка и заметки:
#: 1 248 событий с марта 2023» (`ASK-05`, `D-19`, `D-47`, `D-56`, `D-48`).
#:
#: Проверяются вместе и в одной модели намеренно: `event_count` без `oldest_at`
#: даёт «1 248 событий с », а `oldest_at` без `event_count` — строку, у которой
#: нет числа. Пара, разъехавшаяся по двум ответам, была бы двумя источниками
#: одной строки, то есть ровно тем, чего у неё быть не должно.
COVERAGE_PAIR = ("event_count", "oldest_at")


def test_the_coverage_pair_is_a_required_key_with_a_nullable_value(
    document: dict[str, Any],
) -> None:
    """У строки охвата один производитель, и он доехал до контракта ЦЕЛИКОМ.

    ``oldest_at`` обязан быть в ``required`` со значением, допускающим ``null``,
    а не необязательным полем. Разница наблюдаемая: строка охвата существует
    ВСЕГДА (`UI-SPEC` § Экран ASK, строка C), и отсутствующий ключ оставил бы её
    пустой на экране вместо текста «Переписки и заметок пока нет». Пустой корпус
    сообщается значениями — ``0`` и ``null`` вместе, — а не отсутствием ключей.

    Гейт стоит здесь, а не в интеграционном узле, потому что проверяется
    КОНТРАКТ: типы браузера порождаются из этого документа, и необязательный
    ключ уехал бы в `api-types.d.ts` как `oldest_at?:` — то есть панель ASK
    получила бы ветку «поля нет», которой сервер не порождает никогда.
    """
    scale = document["components"]["schemas"]["HistoryScale"]
    for field in COVERAGE_PAIR:
        assert field in scale["properties"], f"{field} не доехал до контракта"
        assert field in scale["required"], (
            f"{field} объявлен необязательным: контракт обещает случай «ключа нет», "
            "которого сервер не порождает"
        )
    assert scale["properties"]["oldest_at"]["anyOf"] == [
        {"format": "date-time", "type": "string"},
        {"type": "null"},
    ], scale["properties"]["oldest_at"]


def test_no_response_model_declares_a_key_the_server_always_sends_as_optional(
    document: dict[str, Any],
) -> None:
    """Форма ленты не обещает браузеру ключей, которых сервер не пропускает.

    Все поля страницы, окна и исходника сервер отдаёт всегда — включая пустые.
    Необязательное поле в схеме означало бы ветку «ключа нет» на клиенте, и эта
    ветка либо не выполнится никогда (мёртвый код), либо выполнится в тот день,
    когда сервер и правда перестанет присылать ключ, — и тогда её никто не
    напишет заново.
    """
    for name in (
        "HistoryPage",
        "FeedItem",
        "HistorySource",
        "SpanQuote",
        "HistoryMonth",
        "SearchResults",
        "HistoryMatchPage",
        "HistoryMatch",
        # Ход агента присоединён к правилу планом 05-05. Четыре поля провенанса
        # факта собираются в два приёма (обоснование из ленты, цитата батчем), и
        # умолчание в модели сделало бы их необязательными в схеме — то есть
        # интерфейс получил бы ветку «ключа нет» ровно там, где сервер всегда
        # присылает null у неразрешившегося фрагмента.
        "AgentRunView",
        "AgentFact",
        "AgentAction",
        "AgentArg",
        # Ответ о версии присоединён к правилу планом 02-17. Он шлёт каждый свой
        # ключ всегда — включая пустые, — и до этого плана два поля
        # (`schema_version`, `engine`) объявлялись необязательными просто потому,
        # что писались с умолчанием. Ветка «ключа нет» на клиенте от этого была
        # мёртвой ровно до того дня, когда перестанет быть.
        "SystemVersion",
    ):
        schema = document["components"]["schemas"][name]
        optional = sorted(set(schema["properties"]) - set(schema["required"]))
        assert optional == [], f"{name}: необязательные ключи {optional}"


def test_the_search_answers_with_two_groups_in_one_body(document: dict[str, Any]) -> None:
    """У поиска одна поверхность и две группы в ней (D-69).

    Второй эндпоинт под вторую группу означал бы второй способ спросить то же
    самое, и первым, что разошлось бы, стала бы форма пустого ответа. Поэтому
    утверждается ОБА: что группы две и что путь один.

    Отдельно утверждается, что строка выдачи не несёт скора: ``ts_rank``
    участвует в порядке и в курсоре, но наружу не выходит ни числом, ни
    признаком (D-56, D-71).
    """
    results = document["components"]["schemas"]["SearchResults"]
    assert sorted(results["properties"]) == ["clients", "history"], results["properties"]

    paths = [path for path in document["paths"] if path.startswith("/api/search")]
    assert paths == ["/api/search"], paths

    row = document["components"]["schemas"]["HistoryMatch"]["properties"]
    assert "rank" not in row and "score" not in row, sorted(row)


#: Имя поля, считающего КЛИЕНТОВ. Правка ``P2-5`` спецификации фазы 2 удалила
#: строку «Клиентов с индексом» с экрана «О системе» как агрегатную утечку
#: против ``D-18``: `/system` защищён только входом, не ролью, и менеджер,
#: видящий двух клиентов, узнавал бы из неё, что клиентов существует минимум
#: три. Заменена на «Индекс обновлён» — метрику, не считающую ни одной сущности.
#:
#: Образец требует РАЗДЕЛИТЕЛЯ после слова, поэтому
#: ``interactions_without_client`` (клиента у такой записи нет по определению)
#: под него не попадает, а ``clients_with_index`` попадает.
CLIENT_COUNTER = re.compile(
    r"clients?_(count|total|indexed|with|having)|(count|number|total)_of_clients",
    re.IGNORECASE,
)


def test_no_schema_in_the_document_counts_clients(document: dict[str, Any]) -> None:
    """``D-18`` через агрегат — запрет на весь документ, а не на один ответ.

    Гейт ``test_no_total_counters`` ловит «показано N из M»; этот ловит другую
    половину той же утечки — счётчик СУЩНОСТЕЙ-КЛИЕНТОВ, у которого второго
    числа рядом нет вовсе. Он и опаснее: выглядит безобидной операционной
    метрикой, а сообщает о существовании записей, которых спрашивающий не видит.
    Проверяется весь документ по той же причине, что и там: такое поле
    добавляют по привычке, а не по решению.
    """
    offenders = sorted(
        f"{path} ({name})"
        for path, name in _property_names(document)
        if CLIENT_COUNTER.search(name)
    )
    assert offenders == [], (
        "в документе OpenAPI появилось поле, считающее клиентов:\n  "
        + "\n  ".join(offenders)
        + "\n\nПравка P2-5 удалила такую строку с экрана «О системе» как утечку "
        "против D-18: агрегат по клиентам сообщает, сколько их существует."
    )


def test_the_version_answer_reports_the_index_without_counting_clients(
    document: dict[str, Any],
) -> None:
    """``D-32``/``D-10``: числа состояния индекса доехали до контракта — оба.

    Пара проверяется ВМЕСТЕ и в одной модели намеренно, как пара охвата выше:
    ``chunk_count`` без числа пропущенных — это ровно тот молчаливый пропуск,
    который ``D-10`` и запрещает. Человек, получивший отказ, обязан иметь
    возможность узнать, что часть корпуса не индексировалась вовсе.

    Обе — ``integer | null``, и ``null`` здесь несущий: он означает «сборки ещё
    не было», а не «ноль пропущенных» (ревизия ``0011``).
    """
    version = document["components"]["schemas"]["SystemVersion"]
    for field in ("chunk_count", "interactions_without_client"):
        assert field in version["properties"], f"{field} не доехал до контракта"
        assert field in version["required"], (
            f"{field} объявлен необязательным: контракт обещает случай «ключа нет», "
            "которого сервер не порождает"
        )
        assert version["properties"][field]["anyOf"] == [
            {"type": "integer"},
            {"type": "null"},
        ], version["properties"][field]


def test_the_client_counter_gate_actually_catches() -> None:
    """Канарейка: образец, ничего не ловящий, неотличим от выключенного."""
    assert CLIENT_COUNTER.search("clients_with_index")
    assert CLIENT_COUNTER.search("client_count")
    assert CLIENT_COUNTER.search("number_of_clients")
    assert not CLIENT_COUNTER.search("interactions_without_client")
    assert not CLIENT_COUNTER.search("chunk_count")


def test_the_counter_gate_actually_catches() -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного."""
    clean = {"components": {"schemas": {"Page": {"properties": {"items": {}, "next": {}}}}}}
    dirty = {"components": {"schemas": {"Page": {"properties": {"items": {}, "total": {}}}}}}

    assert [name for _, name in _property_names(clean) if name in FORBIDDEN_FIELDS] == []
    assert [name for _, name in _property_names(dirty) if name in FORBIDDEN_FIELDS] == ["total"]


#: Префикс ссылки на схему компонентов.
_SCHEMA_REF = "#/components/schemas/"


def _schema_refs(node: Any) -> set[str]:
    """Имена ``components.schemas``, на которые ссылается узел документа (``$ref``)."""
    if isinstance(node, dict):
        found: set[str] = set()
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str) and value.startswith(_SCHEMA_REF):
                found.add(value.removeprefix(_SCHEMA_REF))
            else:
                found |= _schema_refs(value)
        return found
    if isinstance(node, list):
        return set().union(*(_schema_refs(item) for item in node))
    return set()


def _reachable(start: set[str], schemas: dict[str, Any]) -> set[str]:
    """Замыкание по ``$ref``: схемы, достижимые из ``start`` через другие схемы."""
    seen: set[str] = set()
    pending = list(start)
    while pending:
        name = pending.pop()
        if name in seen or name not in schemas:
            continue
        seen.add(name)
        pending.extend(_schema_refs(schemas[name]) - seen)
    return seen


def skeleton_document(document: dict[str, Any], layer_commands: Iterable[str]) -> dict[str, Any]:
    """Документ приложения без маршрутов команд СЛОЯ и схем, достижимых только из них.

    Закоммиченный ``openapi.json`` — контракт СКЕЛЕТА: из него строятся типы браузера
    скелета. Сборка заказчика монтирует api-команды слоя по построению (роутер строится из
    реестра — ``POST /api/commands/<имя>`` и схема тела), и без вычета гейт краснел бы у
    заказчика на контракте, которого тот не менял (``D-12-16``, замер ``12-11``). Вычет — по
    ПРОИСХОЖДЕНИЮ (``layer_registry().origin``), как у блока инструментов и гейта полноты
    прав; схема, на которую ссылается и скелет, остаётся. Документ приложения не мутируется.
    """
    removed = {f"/api/commands/{name}" for name in layer_commands}
    if not removed & set(document["paths"]):
        return document
    paths = {path: item for path, item in document["paths"].items() if path not in removed}
    schemas = dict(document.get("components", {}).get("schemas", {}))
    rest = {key: value for key, value in document.items() if key not in {"paths", "components"}}
    components_rest = {
        key: value for key, value in document.get("components", {}).items() if key != "schemas"
    }
    kept = _reachable(_schema_refs([paths, rest, components_rest]), schemas)
    brought = _reachable(
        _schema_refs([item for path, item in document["paths"].items() if path in removed]),
        schemas,
    )
    skeleton = copy.deepcopy(document)
    skeleton["paths"] = copy.deepcopy(paths)
    for name in brought - kept:
        del skeleton["components"]["schemas"][name]
    return skeleton


def test_the_committed_openapi_document_matches_the_application(
    document: dict[str, Any],
) -> None:
    """Закоммиченная схема — та же, что отдаёт приложение.

    Без этого узла ``frontend/src/lib/openapi.json`` был бы снимком неизвестной
    давности, из которого генерируются типы браузера: артефакт, ВЫГЛЯДЯЩИЙ
    гарантией. Ровно этот класс отказа заставлял планы `01-01`, `01-06` и `01-07`
    откладывать `openapi-typescript` — и он снимается не установкой генератора, а
    этой проверкой.

    **Сверка — с документом СКЕЛЕТА** (``D-12-16``, план ``12-18``): маршруты команд
    установленного слоя заказчика и схемы только их вычитаются по происхождению
    (:func:`skeleton_document`). В дереве разработки слоя нет, и вычет пуст. Узел
    ``tests/unit/test_layer_loader.py::test_g5_…`` гонит этот модуль в pytest-ребёнке с
    образцом слоя на ``.dist-info``. ``REGENERATE`` пишет документ процесса — в сборке со
    слоем его не запускают: файл принадлежит скелету.
    """
    from corecrm.app.layer import layer_registry

    assert COMMITTED_DOCUMENT.exists(), (
        f"нет {COMMITTED_DOCUMENT}: типы браузера порождать не из чего.\n{REGENERATE}"
    )
    committed = json.loads(COMMITTED_DOCUMENT.read_text("utf-8"))
    differences = _differing_paths(committed, skeleton_document(document, layer_registry().origin))
    assert differences == [], (
        "закоммиченная схема разошлась с приложением по путям "
        f"{differences[:20]}{'…' if len(differences) > 20 else ''}.\n{REGENERATE}"
    )


def test_the_skeleton_document_drops_only_what_the_layer_brought() -> None:
    """Канарейка вычета слоя (``D-12-16``): уходят маршрут команды слоя и схемы ТОЛЬКО его.

    Схема, на которую ссылаются и маршрут слоя, и маршрут скелета, остаётся — иначе вычет
    срезал бы контракт скелета. Вложенная схема, достижимая только через схему слоя, уходит
    вместе с ней. Без команд слоя документ не меняется вовсе.
    """

    def ref(name: str) -> dict[str, str]:
        return {"$ref": f"#/components/schemas/{name}"}

    def body(name: str) -> dict[str, Any]:
        return {"post": {"requestBody": {"content": {"application/json": {"schema": ref(name)}}}}}

    document: dict[str, Any] = {
        "info": {"version": "x"},
        "paths": {
            "/api/commands/client.create": body("CreateClient"),
            "/api/commands/sample.check_limit": body("CheckLimit"),
        },
        "components": {
            "schemas": {
                "CreateClient": {"properties": {"error": ref("Shared")}},
                "CheckLimit": {"properties": {"inner": ref("Inner"), "error": ref("Shared")}},
                "Inner": {"type": "object"},
                "Shared": {"type": "object"},
            }
        },
    }
    before = json.dumps(document, sort_keys=True)

    skeleton = skeleton_document(document, ["sample.check_limit"])
    assert sorted(skeleton["paths"]) == ["/api/commands/client.create"]
    assert sorted(skeleton["components"]["schemas"]) == ["CreateClient", "Shared"]
    assert skeleton["info"] == document["info"]
    assert json.dumps(document, sort_keys=True) == before, "вычет изменил документ приложения"
    assert skeleton_document(document, []) == document


def test_the_lookup_route_wins_over_the_card_route() -> None:
    """``/api/clients/lookup`` объявлен РАНЬШЕ ``/api/clients/{client_id}``.

    Оба шаблона совпадают с одним и тем же адресом, а Starlette выбирает первый
    подошедший. При обратном порядке пикер поля-ссылки получал бы 422 на каждый
    запрос — то есть поверхность, закрытая D-18, оказалась бы недоступной, и
    заметили бы это только в фазе `01-13`.

    Порядок ``include_router`` — ровно та вещь, которую переставляют, наводя
    порядок в импортах, поэтому он закреплён тестом, а не комментарием.

    FastAPI 0.141 группирует подключённые роутеры в обёртки (`_IncludedRouter`),
    поэтому порядок разворачивается рекурсивно: относительный порядок групп и
    маршрутов внутри группы и есть порядок разбора.
    """
    paths = [route.path for route in _in_dispatch_order(create_app().router.routes)]
    assert "/api/clients/lookup" in paths, "маршрут пикера ссылок не объявлен вовсе"
    assert "/api/clients/{client_id}" in paths

    assert paths.index("/api/clients/lookup") < paths.index("/api/clients/{client_id}"), (
        "роутер поиска подключён позже роутера клиентов: /api/clients/lookup попадёт в "
        f"разбор идентификатора карточки. Порядок: {paths}"
    )

    # Фасет спасён другим способом — двумя сегментами, — и это тоже утверждается:
    # иначе однажды его «упростят» до одного, и он попадёт туда же.
    assert "/api/clients/facets/responsible" in paths
    assert "/api/clients/facets/responsible".count("/") > "/api/clients/{client_id}".count("/")


def test_command_schemas_match_tool_schemas_including_custom_fields() -> None:
    """Расширение гарантии 3 на команды с кастомными полями (план 01-13).

    ``tool_schema_of`` — проекция реестра команд, а не второе ядро: параметры
    инструмента порождены тем же ``model_json_schema()``, что HTTP-контракт.
    Отличаться разрешено ровно одному свойству — ``fields``: у HTTP-поверхности
    это «словарь ключ → значение», у агентской — объявленный объект, собранный
    из определений кастомных полей. Это и есть смысл D-11: агент получает
    закрытый перечень ключей, человек — свободный словарь, который сервер
    проверит теми же определениями.

    Без ``defs`` (кастомных полей у тенанта нет) схемы обязаны совпадать по
    набору свойств целиком — иначе проекция начала бы дописывать инструменту
    поля, которых HTTP-контракт не принимает.

    **Ровно одно исключение, и оно ОБЪЯВЛЕНО** (план ``12.2-07``):
    ``Meta.agent_omitted`` — поля, которых у агента нет (место карточки задачи
    выбирает человек). Набор свойств инструмента — свойства модели МИНУС это
    множество, не больше и не меньше: проекция, потерявшая лишнее свойство,
    покраснеет здесь так же, как дописавшая.
    """
    for name, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        parameters = tool_registry.tool_schema_of(command)["parameters"]
        model = command.model_json_schema()
        expected = set(model["properties"]) - command.Meta.agent_omitted
        assert set(parameters["properties"]) == expected, (
            f"схема инструмента {name} расходится с моделью команды по набору свойств "
            f"сверх объявленного agent_omitted {sorted(command.Meta.agent_omitted)}"
        )
        assert parameters.get("additionalProperties") is False, (
            f"инструмент {name} принимает незаявленные поля"
        )


def test_no_pcre_shortcuts_anywhere_in_the_tool_contract() -> None:
    """Ни один ``pattern`` во всём контракте инструментов не несёт PCRE-шортката.

    Гейт стоит здесь, а не только в ``test_custom_fields.py``, потому что
    ``pattern`` может приехать не от кастомного поля, а от валидатора **любого**
    поля любой команды: ``Field(pattern=r"^\\d+$")`` пишется рефлекторно и
    транслируется в GBNF молча выброшенной конструкцией (``CLAUDE.md § What NOT
    to Use``, llama.cpp issue #22314). Ловится сборкой, а не ревью, ровно
    поэтому.

    **Что этим НЕ проверено:** что llama.cpp принимает получившуюся грамматику.
    Движка в фазе 1 нет. Спайк S1 фазы 5 обязан прогнать
    ``llama-gbnf-validator`` по выводу ``all_tool_schemas`` — здесь закрыта
    только та часть, которая проверяема без движка.
    """
    # Список живёт в продукте (план 12-11): его читает и загрузчик слоя заказчика,
    # отказывающий схеме инструмента слоя на старте. Копия здесь была бы вторым домом.
    shortcuts = tool_registry.PCRE_SHORTCUTS
    offenders: list[str] = []

    for name, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        schema = tool_registry.tool_schema_of(command)
        for path, pattern in _patterns(schema):
            if any(shortcut in pattern for shortcut in shortcuts):
                offenders.append(f"{name}{path}: {pattern}")

    assert offenders == [], (
        "PCRE-шорткаты не поддерживаются трансляцией JSON Schema → GBNF в "
        f"llama.cpp и выбрасываются МОЛЧА: {offenders}. Пишите классы символов "
        "явно: [0-9] вместо \\d."
    )


def test_the_pcre_gate_actually_catches() -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного."""
    dirty = {"properties": {"when": {"type": "string", "pattern": r"^\d{4}$"}}}
    clean = {"properties": {"when": {"type": "string", "pattern": "^[0-9]{4}$"}}}

    assert [pattern for _, pattern in _patterns(dirty) if "\\d" in pattern] == [r"^\d{4}$"]
    assert [pattern for _, pattern in _patterns(clean) if "\\d" in pattern] == []


def test_no_union_keywords_beside_properties_anywhere_in_the_tool_contract() -> None:
    """Ни один узел контракта инструментов не несёт ``anyOf``/``oneOf`` рядом с ``properties``.

    Второй запрет плоскости (D-10), рядом с PCRE-гейтом и той же формы: конвертер
    JSON Schema → GBNF в llama.cpp @ e3546c794 при соседстве ``properties`` с
    ``anyOf``/``oneOf`` молча ВЫБРАСЫВАЕТ ``properties`` — грамматика вырождается
    в «любой JSON», и ``llama-gbnf-validator`` пропускает её зелёной (доказано
    живым прогоном конвертера, research фазы 4, Pitfall 4). Ловится схемой,
    не грамматикой: на стороне грамматики ловить уже нечего.

    Nullable-поля — НЕ ложные срабатывания: pydantic кладёт ``anyOf`` ВНУТРЬ
    схемы свойства (без ``properties`` рядом), такой узел законен и гейт его
    пропускает — это утверждает канарейка ниже.
    """
    offenders: list[str] = []

    for name, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        schema = tool_registry.tool_schema_of(command)
        offenders.extend(f"{name}: {path}" for path in _union_keywords_beside_properties(schema))

    assert offenders == [], (
        "properties соседствует с anyOf/oneOf — конвертер JSON Schema → GBNF "
        "@ e3546c794 молча ВЫБРАСЫВАЕТ properties у такого узла, грамматика "
        "вырождается в «любой JSON», и валидатор этого НЕ ловит (Pitfall 4):\n  "
        + "\n  ".join(offenders)
        + "\n\nУберите union-ключи с уровня properties: nullable выражается "
        "anyOf ВНУТРИ схемы свойства, варианты формы — отдельными командами."
    )


def test_the_union_gate_actually_catches() -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного.

    Отравленная схема прогоняется через ТУ ЖЕ функцию-обходчик, что стоит в
    гейте, — канарейка проверяет работающий код, а не его копию.
    """
    poisoned = {
        "name": "client.update_fields",
        "parameters": {
            "type": "object",
            "properties": {"kind": {"type": "string"}},
            "anyOf": [{"required": ["kind"]}],
        },
    }
    assert _union_keywords_beside_properties(poisoned) == ["parameters"]

    with_oneof = {"parameters": {"properties": {"kind": {}}, "oneOf": [{}]}}
    assert _union_keywords_beside_properties(with_oneof) == ["parameters"]

    # Nullable-поле: anyOf ВНУТРИ схемы свойства, properties рядом нет — законно.
    nullable = {
        "parameters": {
            "type": "object",
            "properties": {"valid_to": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
        }
    }
    assert _union_keywords_beside_properties(nullable) == []


#: ДЕСЯТЬ пар «команда → свойство», уплощённых планом 04-07, и ограничения,
#: которые ОБЯЗАНЫ пережить уплощение. Таблица заморожена ЛИТЕРАЛОМ: переименование
#: поля краснеет здесь поимённо, а появление НОВОГО nullable-союза ловят два гейта
#: выше. Верификация фазы говорила о девяти свойствах — пересчёт по фикстуре и по
#: ``commands/*.py`` даёт десять: пропущено было ``client.create.responsible_user_id``.
FLATTENED_NULLABLE_OPTIONALS = (
    ("client.create", "inn", {}),
    ("client.create", "kpp", {}),
    ("client.create", "ogrn", {}),
    ("client.create", "legal_address", {}),
    ("client.create", "responsible_user_id", {"format": "uuid"}),
    ("email.send", "in_reply_to_interaction_id", {"format": "uuid"}),
    ("triage.attach", "contact_id", {"format": "uuid"}),
    ("triage.attach", "new_contact_full_name", {"maxLength": 500, "minLength": 1}),
    ("triage.attach", "new_contact_role_title", {"maxLength": 500}),
    ("triage.new_client", "contact_role_title", {"maxLength": 500}),
)


def test_no_union_keywords_anywhere_in_the_tool_contract() -> None:
    """Ни один узел контракта инструментов не несёт ``anyOf``/``oneOf`` НИГДЕ.

    Третий запрет плоскости, и он строже двух предыдущих. Соседство union с
    ``properties`` (гейт выше) убивает грамматику молча; union ВНУТРИ схемы
    свойства убивает промпт громко: ``POST /apply-template`` с tool-блоком
    отвечает **400** ``Cannot perform operation on null values`` — шаблон GGUF
    на строке 94 делает ``ty in ["number","integer"]`` над отсутствующим
    верхнеуровневым ``type`` союза. Измерено живым сервером (план 04-06,
    расщепление ровно 4/4: команды без союза — 200, команды с союзом — 400),
    то есть половина agent-команд домена была недостижима моделью.

    Опциональность выражается ``required`` — конвенция OpenAI, которую шаблон и
    ждёт (решение владельца 2026-09-04, путь «а»). Тип значения держит
    pydantic-модель команды: второй рубеж, как у ``_grammar_safe`` из 04-05.
    """
    offenders: list[str] = []

    for name, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        schema = tool_registry.tool_schema_of(command)
        offenders.extend(f"{name}: {path}" for path in _union_keywords_anywhere(schema))

    assert offenders == [], (
        "anyOf/oneOf в контракте инструментов: chat-шаблон GGUF роняет ВЕСЬ "
        "tool-блок на союзе без верхнеуровневого type (400 Cannot perform "
        "operation on null values, измерено 04-06 — 4 команды из 8 стали "
        "недостижимы):\n  " + "\n  ".join(offenders) + "\n\nnullable-опционал "
        "выражается отсутствием поля в required, а не союзом с null: "
        "_flatten_nullable в corecrm.app.tool_registry схлопывает такую форму. "
        "Вариант формы — отдельная команда, а не союз."
    )


def test_the_anywhere_union_gate_actually_catches() -> None:
    """Канарейка: обходчик находит союз ВНУТРИ схемы свойства, а санитайзер
    отказывается схлопывать форму, которой не знает.

    Первая половина узла прогоняет отравленную схему через ТУ ЖЕ функцию, что
    стоит в гейте. Вторая — контракт отказа ``_flatten_nullable``: неизвестный
    союз обязан упасть ``ValueError`` с именем команды и путём, а не быть
    пропущен молча. Молчаливый пропуск — тот самый класс отказа llama.cpp
    («неподдержанное молча пропускается», CLAUDE.md § What NOT to Use), от
    которого этот план и защищает.
    """
    nullable = {
        "parameters": {
            "type": "object",
            "properties": {"valid_to": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
        }
    }
    assert _union_keywords_anywhere(nullable) == ["parameters.properties.valid_to.anyOf"]
    assert _union_keywords_anywhere({"parameters": {"properties": {"kind": {}}}}) == []

    three_members = {
        "properties": {
            "weird": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]}
        }
    }
    with pytest.raises(ValueError, match=r"client\.create.*properties\.weird\.anyOf"):
        tool_registry._flatten_nullable(three_members, where="client.create")

    with pytest.raises(ValueError, match="oneOf"):
        tool_registry._flatten_nullable(
            {"properties": {"weird": {"oneOf": [{"type": "string"}, {"type": "null"}]}}},
            where="client.create",
        )

    with pytest.raises(ValueError, match="anyOf"):
        tool_registry._flatten_nullable(
            {"properties": {"weird": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}},
            where="client.create",
        )


def test_no_null_type_anywhere_in_the_tool_contract() -> None:
    """Ни один узел контракта инструментов не объявляет тип ``null``.

    Второй след того же решения и не дубль гейта выше: союз можно снять,
    оставив ``"type": ["string", "null"]`` — форму, которую шаблон уронит ровно
    так же, а гейт на ``anyOf`` пропустит. Модель обязана видеть «поле
    необязательно» (``required``), а не «null допустим».
    """
    offenders: list[str] = []

    for name, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        schema = tool_registry.tool_schema_of(command)
        offenders.extend(f"{name}: {path}" for path in _null_types_anywhere(schema))

    assert offenders == [], (
        "тип null в контракте инструментов: chat-шаблон GGUF не умеет его "
        "рендерить и роняет весь tool-блок (400, измерено 04-06):\n  "
        + "\n  ".join(offenders)
        + "\n\nОпциональность выражается отсутствием поля в required."
    )


def test_the_null_type_gate_actually_catches() -> None:
    """Канарейка на ТОМ ЖЕ обходчике: обе записи типа null обязаны находиться."""
    scalar = {"properties": {"valid_to": {"anyOf": [{"type": "string"}, {"type": "null"}]}}}
    assert _null_types_anywhere(scalar) == ["properties.valid_to.anyOf[1].type"]

    listed = {"properties": {"valid_to": {"type": ["string", "null"]}}}
    assert _null_types_anywhere(listed) == ["properties.valid_to.type"]

    clean = {"properties": {"valid_to": {"type": "string"}}}
    assert _null_types_anywhere(clean) == []


def test_every_nullable_optional_is_flat_and_optional_through_required() -> None:
    """Десять бывших nullable-опционалов: плоские, без ``null``, с ограничениями.

    Гейт поимённый, а не счётный: число «девять» из верификации фазы было
    ошибкой пересчёта, и таблица, которая считает, повторила бы её. Каждая пара
    названа, и каждое ограничение из не-null ветви союза (``format: uuid`` у
    трёх, ``maxLength: 500`` у трёх, ``minLength: 1`` у одного) обязано доехать
    до плоской схемы: уплощение снимает ВТОРОЕ выражение опциональности, а не
    ослабляет проверку аргумента.
    """
    schemas = {
        command.Meta.name: tool_registry.tool_schema_of(command)["parameters"]
        for _, command in sorted(COMMANDS.items())
        if "agent" in command.Meta.surfaces
    }

    for name, prop_name, constraints in FLATTENED_NULLABLE_OPTIONALS:
        assert name in schemas, f"{name} исчезла с agent-поверхности — таблица устарела"
        parameters = schemas[name]
        properties = parameters["properties"]
        assert prop_name in properties, (
            f"{name}.{prop_name} исчезло из схемы: уплощение обязано СХЛОПЫВАТЬ союз, "
            "а не удалять свойство"
        )
        prop = properties[prop_name]

        assert prop.get("type") == "string", (
            f"{name}.{prop_name}: type обязан быть скалярной строкой, а не {prop.get('type')!r}"
        )
        assert "anyOf" not in prop and "oneOf" not in prop, (
            f"{name}.{prop_name} всё ещё несёт union — шаблон GGUF уронит tool-блок (400)"
        )
        assert prop.get("default", "<absent>") is not None, (
            f"{name}.{prop_name}: default=None остался в схеме, то есть модели по-прежнему "
            "предъявлен null как допустимое значение"
        )
        assert prop_name not in parameters.get("required", []), (
            f"{name}.{prop_name} попало в required: уплощение обязано было СОХРАНИТЬ "
            "опциональность, а не ужесточить контракт"
        )
        for key, expected in constraints.items():
            assert prop.get(key) == expected, (
                f"{name}.{prop_name}: ограничение {key}={expected!r} потеряно при уплощении "
                f"(в схеме {prop.get(key)!r}) — санитайзер выбросил не только союз"
            )


def test_the_tool_contract_order_is_deterministic() -> None:
    """Порядок инструментов и свойств не зависит от порядка обхода реестра.

    ``CLAUDE.md § 1``: блок tool-схем обязан быть **стабильным префиксом** и не
    переупорядочиваться между шагами, иначе каждый шаг агента снова платит ~49 с
    prefill на боксе, где ход и так стоит ~76 с. Утверждается свойство, а не
    конкретный список: список меняется с каждой новой командой.
    """
    names = [
        command.Meta.name
        for _, command in sorted(COMMANDS.items())
        if "agent" in command.Meta.surfaces
    ]
    assert names == sorted(names), "инструменты идут не в порядке имён"

    for _, command in sorted(COMMANDS.items()):
        if "agent" not in command.Meta.surfaces:
            continue
        first = list(tool_registry.tool_schema_of(command)["parameters"]["properties"])
        second = list(tool_registry.tool_schema_of(command)["parameters"]["properties"])
        assert first == second


def test_no_command_accepts_a_field_it_did_not_declare(document: dict[str, Any]) -> None:
    """``additionalProperties: false`` на каждой команде.

    Проверка декларации (план 01-03) закрывает путь «поле объявлено»;
    ``extra="forbid"`` закрывает путь «поле приехало в данных». В документе
    OpenAPI это обязано быть видно, потому что документ — то, что читает агент.
    """
    for name, command in sorted(COMMANDS.items()):
        if "api" not in command.Meta.surfaces:
            continue
        schema = _body_schema(document, name)
        assert schema.get("additionalProperties") is False, (
            f"команда {name} принимает незаявленные поля: {schema.get('additionalProperties')!r}"
        )
