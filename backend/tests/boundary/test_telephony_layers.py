"""CHAN-08: протокол АТС объявлен зависимостью И заперт в ``adapters``.

**Гейт существует потому, что запрета не было вовсе, а выглядело это как
порядок.** ``websockets`` приезжает в дерево ТРАНЗИТИВНО — его тянет
``uvicorn[standard]`` (17.0.1, ``backend/uv.lock``), — и в ``[project]
dependencies`` не объявлен. Контракт ``import-linter`` «Домен и приложение не
импортируют инфраструктуру» его поэтому не запрещает, и первый же
``import websockets`` в ``app/telephony/`` прошёл бы МОЛЧА: протокол оказался бы
в слое, который обязан быть прогоняем без сети, и узнали бы об этом на первом
прогоне без АТС под рукой.

Лечится это ровно тем приёмом, который дерево уже применило к
``imap_tools``/``aiosmtplib`` планом ``03-05``: строка в ``dependencies`` И
строка в ``forbidden_modules``, одним коммитом. **Обе половины несущие и ни одна
не выводится из другой:** объявление без запрета оставляет дверь открытой, а
запрет без объявления делает контракт ЛОЖНЫМ — нельзя запрещать то, чего
формально нет в дереве, и первый же честный читатель снимет такую строку как
мусор.

ЗАЧЕМ ВТОРАЯ ФОРМА ЗАПРЕТА, ЕСЛИ ЕСТЬ ЛИНТЕР
--------------------------------------------

``lint-imports`` запускается ОТДЕЛЬНОЙ командой (``tests/boundary/
test_layering.py::test_import_contracts_hold`` зовёт подпроцесс). Полоса, в
которой этой команды нет — а таких полос в дереве больше одной, — оставила бы
запрет невыполняемым: красный контракт никто бы не увидел до полного прогона.
Прецедент и довод дословно: планы ``03-03``/``03-06``/``03-10`` держат запреты
почты ДВУМЯ формами по той же причине.

ПЕРЕПИСЬ ИМПОРТОВ, А НЕ ГРЕП — И ЭТО НЕ ПРИДИРКА
------------------------------------------------

Наивный ``grep`` по строке ``import websockets`` КРАСНЕЕТ НА ВЕРНОМ ДЕРЕВЕ:
докстрока ``corecrm/app/telephony/__init__.py`` содержит эту строку буквально —
она объясняет, почему импорта там нет («первый же ``import websockets`` в этом
пакете прошёл бы МОЛЧА»). Гейт, красный на верном дереве, чинят удалением
объяснения, то есть ровно тем действием, ради предотвращения которого
объяснение и написано. Поэтому здесь читается синтаксическое дерево (:mod:`ast`),
а не текст файла: предмет утверждения — ИМПОРТ, а не упоминание.

СПИСОК ЗАПРЕТОВ ЧИТАЕТСЯ ИЗ ``pyproject``, А НЕ ПОВТОРЯЕТСЯ ЗДЕСЬ
----------------------------------------------------------------

Копия списка была бы вторым домом контракта и разошлась бы с первым молча.
Гейт берёт ``forbidden_modules`` контракта 2 и утверждает, что НИ ОДНОГО из них
``corecrm.app`` и ``corecrm.domain`` не импортируют. Обратная сторона такой
производности — вычеркнутое из ``pyproject`` имя перестало бы проверяться и
здесь; ровно поэтому ``websockets`` назван ОТДЕЛЬНО и поимённо: его присутствие
в обоих списках — предмет этого плана, а не следствие чужого.
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/boundary``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
PYPROJECT: Final[Path] = BACKEND_ROOT / "pyproject.toml"
SOURCE_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"

#: Протокол АТС. Назван поимённо, а не выведен из списка: строка в
#: ``forbidden_modules`` — предмет плана ``09-07``, и её исчезновение обязано
#: краснеть ЗДЕСЬ, а не молча выключить производную проверку ниже.
PBX_PROTOCOL: Final = "websockets"

#: Слои, которым протокол недоступен. Те же два, что названы источником
#: контракта 2 ``import-linter``.
CLOSED_LAYERS: Final[tuple[str, ...]] = ("app", "domain")

#: Слой, в котором протоколу место. Не проверяется на НАЛИЧИЕ импорта: адаптер
#: имеет право протокол не импортировать (``imap_tools`` живёт ровно в одном
#: модуле из тринадцати). Назван, чтобы читатель не искал третий смысл.
OPEN_LAYER: Final = "adapters"

#: Источник контракта, у которого спрашивается список запретов. Пара, а не одно
#: имя: контракт 3 («Домен — только stdlib») запрещает ДРУГОЕ и другому.
CONTRACT_SOURCE_MODULES: Final[tuple[str, ...]] = ("corecrm.domain", "corecrm.app")

#: Как чинить. Гейт, который говорит «нарушено», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "протокол АТС живёт в corecrm/adapters/ari_client.py; чистая логика телефонии — "
    "в corecrm/app/telephony/. Обе строки pyproject.toml (dependencies и "
    "forbidden_modules) ставятся ОДНОЙ правкой: объявление без запрета оставляет "
    "дверь открытой, запрет без объявления делает контракт ложным"
)


def _pyproject() -> dict[str, object]:
    return tomllib.loads(PYPROJECT.read_text("utf-8"))


def declared_dependencies() -> tuple[str, ...]:
    """Строки ``[project] dependencies`` как они записаны, без разбора версий."""
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    return tuple(str(item) for item in project["dependencies"])


def forbidden_for_the_closed_layers() -> tuple[str, ...]:
    """``forbidden_modules`` контракта «Домен и приложение не импортируют инфраструктуру»."""
    contracts = _pyproject()["tool"]["importlinter"]["contracts"]  # type: ignore[index]
    found = [
        contract
        for contract in contracts
        if contract.get("type") == "forbidden"
        and tuple(contract.get("source_modules", ())) == CONTRACT_SOURCE_MODULES
    ]
    assert len(found) == 1, (
        f"ожидался ровно один контракт forbidden с источником {CONTRACT_SOURCE_MODULES}, "
        f"найдено {len(found)}"
    )
    return tuple(str(name) for name in found[0]["forbidden_modules"])


def _imported_roots(source: Path) -> frozenset[str]:
    """Корневые имена всех импортов модуля — из СИНТАКСИСА, не из текста.

    ``import a.b`` и ``from a.b import c`` дают одинаковый корень ``a``:
    предмет запрета — пакет, а не форма записи. Относительные импорты
    (``from . import x``) корня не имеют и отбрасываются — они по определению
    внутри ``corecrm``.
    """
    tree = ast.parse(source.read_text("utf-8"), filename=str(source))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".", 1)[0])
    return frozenset(roots)


def imports_of(layer: str) -> Mapping[str, frozenset[str]]:
    """Модуль слоя → корневые имена того, что он импортирует."""
    root = SOURCE_ROOT / layer
    return {
        str(path.relative_to(SOURCE_ROOT)).replace("\\", "/"): _imported_roots(path)
        for path in sorted(root.rglob("*.py"))
    }


# ---------------------------------------------------------------------------
# Правила гейта — функциями, чтобы канарейка срывала их ДАННЫМИ, а не правкой
# ---------------------------------------------------------------------------


def _violations_of_the_declaration(dependencies: Iterable[str], package: str) -> list[str]:
    """Пакет объявлен строкой ``dependencies``.

    Сверка по началу строки, а не по равенству: строка несёт пин
    (``websockets==17.*``), и равенство проверяло бы версию заодно — то есть
    краснело бы на законном подъёме мажора, называя не ту причину.
    """
    for line in dependencies:
        name = line.split("==")[0].split(">=")[0].split("[")[0].strip()
        if name == package:
            return []
    return [
        f"{package} не объявлен в [project] dependencies: незаявленная зависимость, "
        f"которую импортируют, — это зависимость от ЧУЖОГО решения (её версию выбирает "
        f"тот, кто тянет её транзитивно), и запрещать её слоям формально не за что"
    ]


def _violations_of_the_ban(forbidden: Iterable[str], package: str) -> list[str]:
    """Пакет стоит в ``forbidden_modules`` контракта 2."""
    if package in tuple(forbidden):
        return []
    return [
        f"{package} не стоит в forbidden_modules контракта «Домен и приложение не "
        f"импортируют инфраструктуру»: первый же его импорт в app/ пройдёт МОЛЧА"
    ]


def _violations_of_the_closed_layers(
    forbidden: Iterable[str],
    layers: Mapping[str, Mapping[str, frozenset[str]]],
) -> list[str]:
    """Ни один модуль закрытых слоёв не импортирует запрещённого пакета."""
    banned = {name for name in forbidden if not name.startswith("corecrm")}
    found: list[str] = []
    for layer, modules in sorted(layers.items()):
        for module, roots in sorted(modules.items()):
            for leaked in sorted(roots & banned):
                found.append(f"{module}: слой {layer} импортирует {leaked}")
    return found


# ---------------------------------------------------------------------------
# Гейт на настоящем дереве
# ---------------------------------------------------------------------------


def test_the_gate_watches_something() -> None:
    """Пустой список запретов или пустой слой сделали бы модуль вакуумно зелёным."""
    assert forbidden_for_the_closed_layers(), "forbidden_modules пуст — сверять нечего"
    assert declared_dependencies(), "dependencies пуст — читается не тот pyproject"
    for layer in CLOSED_LAYERS:
        assert imports_of(layer), f"в слое {layer} не найдено ни одного модуля"
    assert (SOURCE_ROOT / OPEN_LAYER).is_dir(), (
        f"каталога {OPEN_LAYER} нет — протоколу негде жить, и запрет был бы запретом всего"
    )


def test_the_pbx_protocol_is_declared_as_a_dependency() -> None:
    """Первая половина: ``websockets`` объявлен, а не приезжает транзитивно.

    Это ОБЪЯВЛЕНИЕ уже стоящего, а не установка: пакет лежит в ``uv.lock``
    версией 17.0.1, приехав с ``uvicorn[standard]``. Дифф лока обязан показать
    неизменную версию — это проверяется плана́ми, а не узлом: узел, читающий
    лок, краснел бы на любом законном обновлении соседа.
    """
    found = _violations_of_the_declaration(declared_dependencies(), PBX_PROTOCOL)
    assert found == [], f"{found}. {FIX}"


def test_the_pbx_protocol_is_forbidden_to_the_app_and_domain_layers() -> None:
    """Вторая половина: запрет объявлен там, где его исполняет линтер."""
    found = _violations_of_the_ban(forbidden_for_the_closed_layers(), PBX_PROTOCOL)
    assert found == [], f"{found}. {FIX}"


def test_no_module_of_the_closed_layers_imports_any_forbidden_package() -> None:
    """Дублёр линтера: запрет исполняется и в полосе, где ``lint-imports`` не зовут."""
    layers = {layer: imports_of(layer) for layer in CLOSED_LAYERS}
    found = _violations_of_the_closed_layers(forbidden_for_the_closed_layers(), layers)
    assert found == [], f"{found}. {FIX}"


def test_the_telephony_package_is_runnable_without_a_pbx() -> None:
    """Сужение предыдущего узла до предмета плана, и оно НЕ избыточно.

    Предыдущий узел производен от ``pyproject``: вычеркни строку — и он
    замолчит, оставшись зелёным. Этот спрашивает ПАКЕТ ТЕЛЕФОНИИ поимённо и
    краснеет от импорта протокола независимо от того, что написано в контракте.
    """
    telephony = {
        module: roots
        for module, roots in imports_of("app").items()
        if module.startswith("app/telephony/")
    }
    assert telephony, "пакета app/telephony нет — узел проверял бы пустоту"
    leaked = sorted(module for module, roots in telephony.items() if PBX_PROTOCOL in roots)
    assert leaked == [], (
        f"{leaked} импортируют {PBX_PROTOCOL}: слой приложения обязан быть прогоняем "
        f"без сети, а протокол АТС — жить в adapters. {FIX}"
    )


def test_the_fetch_rules_of_the_recording_live_in_the_app_layer_without_the_network() -> None:
    """Правила забора записи (план ``12.1-14``) — в ``app/telephony/fetch.py``, и сети в них нет.

    Имена записей, стороны плеч, расписание опроса и решение «присоединить / ждать / сдаться»
    обязаны прогоняться без АТС. Протокол — HTTP GET хранимой записи — живёт в
    ``adapters/ari_http.py``: ни сокета АТС, ни ``httpx`` модуль правил не импортирует.
    """
    rules = imports_of("app").get("app/telephony/fetch.py")
    assert rules is not None, (
        "правил забора нет в app/telephony/fetch.py — узел проверял бы пустоту"
    )
    network = sorted(rules & {PBX_PROTOCOL, "httpx"})
    assert network == [], f"правила забора импортируют сеть {network}. {FIX}"


# ---------------------------------------------------------------------------
# Три пробы срывом — по одной на каждый предмет гейта
# ---------------------------------------------------------------------------


def test_a_missing_declaration_reddens_the_gate() -> None:
    """Проба 1: пакета нет в ``dependencies`` — запрет стал бы ложным."""
    found = _violations_of_the_declaration(("fastapi==0.141.*", "httpx==0.28.*"), PBX_PROTOCOL)
    assert found and "dependencies" in found[0], found


def test_a_missing_ban_reddens_the_gate() -> None:
    """Проба 2: пакета нет в ``forbidden_modules`` — дверь открыта."""
    found = _violations_of_the_ban(("httpx", "imap_tools", "aiosmtplib"), PBX_PROTOCOL)
    assert found and "МОЛЧА" in found[0], found


def test_the_protocol_placed_in_the_app_layer_reddens_the_gate() -> None:
    """Проба 3: тот самый импорт, который до этого плана проходил молча.

    Обстановка подменяется ДАННЫМИ — переписью импортов, а не правкой
    ``app/telephony/ingest.py``: проба, требующая правки исходника, не
    воспроизводится в прогоне и поэтому частью гейта не является. Правкой
    исходника ставится ДРУГАЯ проба — на ``lint-imports``, и её вывод
    записывается в SUMMARY плана.
    """
    found = _violations_of_the_closed_layers(
        (PBX_PROTOCOL, "httpx"),
        {"app": {"app/telephony/ingest.py": frozenset({"json", PBX_PROTOCOL})}},
    )
    assert found, "импорт протокола в слое приложения прошёл мимо гейта"
    assert "app/telephony/ingest.py" in found[0] and PBX_PROTOCOL in found[0], found


def test_the_gate_stays_green_on_the_tree_as_it_stands() -> None:
    """Обратная сторона трёх проб: нетронутое дерево проходит все три правила.

    Гейт, красный на всём подряд, выключают первым же планом, которому он
    помешал. Утверждается, что краснота проб получена ПОДМЕНОЙ, а не сама собой.
    """
    dependencies = declared_dependencies()
    forbidden = forbidden_for_the_closed_layers()
    layers = {layer: imports_of(layer) for layer in CLOSED_LAYERS}
    assert _violations_of_the_declaration(dependencies, PBX_PROTOCOL) == []
    assert _violations_of_the_ban(forbidden, PBX_PROTOCOL) == []
    assert _violations_of_the_closed_layers(forbidden, layers) == []
