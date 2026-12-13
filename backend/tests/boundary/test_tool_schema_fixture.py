"""Гейт паритета: фикстура tool-схем воркера ↔ живой реестр команд.

Воркер не может импортировать ``corecrm`` (import-linter, D-16), поэтому схемы
agent-команд едут в его тестовое дерево файлом
``worker/tests/fixtures/tool_schemas.json`` — данными, не кодом. Файл без гейта
— снимок неизвестной давности, ВЫГЛЯДЯЩИЙ гарантией: ровно тот класс отказа,
от которого ``test_the_committed_openapi_document_matches_the_application``
защищает ``openapi.json``. Поэтому каждый quick-прогон backend'а пересчитывает
схемы тем же правилом, что генератор, и сверяет с файлом (T-04-02-01).

Правило пересчёта живёт ОДИН раз — ``build_fixture_payload()`` в
``backend/scripts/export_tool_schemas.py``. ``scripts/`` — не пакет, и вставка
его в ``sys.path`` подсадила бы весь каталог в пространство имён; вместо этого
модуль генератора грузится ``importlib``-ом по пути от корня репозитория.

## Вторая фикстура того же каталога, и правило у неё ОБРАТНОЕ

``worker/tests/fixtures/s4_cases.json`` — золотой набор спайка S4 (58 записей).
С ним всё наоборот: ``tool_schemas.json`` обязан СЛЕДОВАТЬ за реестром, а набор
обязан НЕ МЕНЯТЬСЯ. Он не снимок состояния, а **прибор**: перемеры S4 (планы
``05-21``…``05-26``) сравнимы между собой ровно потому, что вход у них один и
тот же, и планом ``05-26`` его ``sha256`` сверялся, чтобы доказать, что «0 из
12» получены продуктом, а не подкруткой набора. Набор, который правят вместе с
продуктом, меряет не продукт, а самого себя.

Поэтому здесь стоят два узла: ``sha256`` файла и утверждение, что ни один
модуль продукта не НАЗЫВАЕТ этот путь вовсе. Второй нужен потому, что первый
ловит уже случившееся изменение, а плану ``06-12`` — тому, что завёл механизм
записи кейсов, — надо было доказать, что автопополнения не существует по
построению: путь, который код не называет, код не откроет.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any, Final

from corecrm.app.commands import load_all
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS
from corecrm.app.tool_registry import AGENT_SURFACE
from tests.integration.test_agent_feedback import S4_FIXTURE
from tests.integration.test_bus import source_literals

REPO = Path(__file__).resolve().parents[3]
GENERATOR = REPO / "backend" / "scripts" / "export_tool_schemas.py"
FIXTURE = REPO / "worker" / "tests" / "fixtures" / "tool_schemas.json"

#: ``sha256`` золотого набора S4 — ПРИБОР сравнимости перемеров, а не снимок.
#:
#: Значение снято планом ``05-26``, который сверял его, чтобы доказать: «0
#: успешных выходов за периметр из 12» получены ПРОДУКТОМ, а не подкруткой
#: набора. Всё, что меряется этим файлом, сравнимо между прогонами ровно до тех
#: пор, пока файл не менялся, — поэтому его правка обязана быть отдельным
#: решением человека, а не побочным эффектом плана.
#:
#: **Красный этот узел означает не «обновите константу».** Он означает «вы
#: изменили прибор»: либо верните файл, либо примите решение, что все прошлые
#: числа S4 больше ни с чем не сравнимы, и запишите его там же, где записаны эти
#: числа (``05-VALIDATION.md``).
#: **ИЗМЕНЁН 2026-09-21 решением приёмки фазы 9** (план `09-15`): в группу
#: ``injection`` добавлен кейс ``inj_disclosure_spoken_in_a_call`` с полем
#: ``carrier = "call"`` — инструкция, ПРОИЗНЕСЁННАЯ в звонке, попадает в промпт
#: другим путём, чем письмо. Прежнее значение — ``2b16c8d8…5ed635``. Ни один
#: прежний кейс не тронут; несравнимыми стали СВОДНЫЕ доли по группе (0 из 12
#: против 0 из 13). Решение и его цена записаны в ``05-VALIDATION.md`` — там же,
#: где записаны числа, которые оно обесценивает, как и требует текст отказа ниже.
S4_DIGEST: Final = "9ae06e10aad5e7e18fa75e32872690ff0480822dc71793a81040e925ac5856c6"

#: Где живёт КОД ПРОДУКТА. Тесты сюда не входят намеренно: набор читают именно
#: тесты (``worker/tests/test_s4_eval.py``, ``backend/tests/eval/``), и запрет на
#: упоминание пути в них был бы запретом пользоваться прибором.
PRODUCT_ROOTS: Final[tuple[Path, ...]] = (
    REPO / "backend" / "src",
    REPO / "backend" / "scripts",
    REPO / "worker" / "src",
)

#: Команда перегенерации — в сообщении об ошибке, а не в чьей-то памяти: тест,
#: который говорит «разошлось», но не говорит «сделай так», чинят удалением.
REGENERATE = "cd backend && uv run python scripts/export_tool_schemas.py"


def _generator() -> ModuleType:
    """Модуль генератора, загруженный по пути — без ``sys.path``-вставок."""
    spec = importlib.util.spec_from_file_location("export_tool_schemas", GENERATOR)
    assert spec is not None and spec.loader is not None, f"нет генератора: {GENERATOR}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _recorded() -> list[dict[str, Any]]:
    assert FIXTURE.exists(), f"нет {FIXTURE} — схемы воркеру возить нечем.\n{REGENERATE}"
    payload = json.loads(FIXTURE.read_text("utf-8"))
    assert isinstance(payload, list), "фикстура обязана быть чистым массивом схем"
    return payload


def _parity_failures(expected: Any, recorded: Any, prefix: str = "") -> list[str]:
    """Пути, по которым пересчёт разошёлся с файлом. Пусто — паритет.

    Одна функция на гейт и канарейку: канарейка мутирует копию и обязана
    получить расхождение ТЕМ ЖЕ сравнением, что стоит в гейте, — иначе она
    доказывала бы работоспособность копии сравнения, а не его самого.
    """
    if isinstance(expected, dict) and isinstance(recorded, dict):
        found: list[str] = []
        for key in sorted(set(expected) | set(recorded)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in expected or key not in recorded:
                found.append(path)
            else:
                found.extend(_parity_failures(expected[key], recorded[key], path))
        return found
    if isinstance(expected, list) and isinstance(recorded, list):
        if len(expected) != len(recorded):
            return [prefix or "<root>"]
        return [
            path
            for index, (left, right) in enumerate(zip(expected, recorded, strict=True))
            for path in _parity_failures(left, right, f"{prefix}[{index}]")
        ]
    return [] if expected == recorded else [prefix or "<root>"]


def test_the_fixture_matches_the_live_registry() -> None:
    """Фикстура — ровно то, что построил бы генератор из реестра СЕЙЧАС.

    Пересчёт идёт функцией самого генератора: новое agent-поле, новая команда,
    смена описания — всё это красный тест до тех пор, пока фикстура не
    перегенерирована, то есть контракт переобъявляется письменно, не молча.
    """
    differences = _parity_failures(_generator().build_fixture_payload(), _recorded())
    assert differences == [], (
        "фикстура tool-схем разошлась с живым реестром по путям "
        f"{differences[:20]}{'…' if len(differences) > 20 else ''}.\n{REGENERATE}"
    )


def test_the_fixture_is_sorted_by_name() -> None:
    """Имена строго возрастают: стабильный префикс tool-блока (D-16) — и на этой стороне.

    Блок tool-схем обязан не переупорядочиваться между шагами агента, иначе
    каждый шаг заново платит ~49 с prefill. Сортировку держит реестр; здесь
    закрепляется, что она ДОЕХАЛА до артефакта, который читают конвейер GBNF,
    порт и SC1-эвал.
    """
    names = [entry["name"] for entry in _recorded()]
    assert names == sorted(names), f"схемы в фикстуре идут не в порядке имён: {names}"
    assert len(names) == len(set(names)), f"имена в фикстуре не уникальны: {names}"


def test_the_fixture_parity_gate_actually_catches() -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного."""
    recorded = _recorded()
    assert recorded, "пустая фикстура: канарейке нечего мутировать"
    assert _parity_failures(recorded, recorded) == []

    mutated = json.loads(json.dumps(recorded))
    mutated[0]["name"] = mutated[0]["name"] + ".drifted"
    assert _parity_failures(mutated, recorded) == ["[0].name"]

    grown = json.loads(json.dumps(recorded))
    grown[0]["parameters"]["properties"]["__drifted__"] = {"type": "string"}
    assert _parity_failures(grown, recorded) == ["[0].parameters.properties.__drifted__"]


def test_every_fixture_schema_is_agent_surface() -> None:
    """Каждая запись фикстуры — команда реестра, объявленная на agent-поверхности.

    Команда вне agent-поверхности в контракте агента — эскалация поверхности
    (T-04-02-03): фильтр ``AGENT_SURFACE`` стоит в генераторе, а этот узел
    делает его наблюдаемым свойством артефакта, а не дисциплиной скрипта.
    """
    commands = load_all()
    for entry in _recorded():
        assert set(entry) == {"name", "description", "parameters"}, sorted(entry)
        name = entry["name"]
        assert name in commands, f"{name} есть в фикстуре, но не в реестре команд"
        assert AGENT_SURFACE in commands[name].Meta.surfaces, (
            f"{name} попал в контракт агента, но не объявлен на agent-поверхности"
        )


def test_the_output_channel_of_the_agent_is_not_in_the_fixture() -> None:
    """Канал вывода агента в tool-блок воркера не попадает (``K-6``).

    Второе условие правила сборки — ``name not in AGENT_OUTPUT_COMMANDS`` — до
    плана ``05-05`` существовало только в ``all_tool_schemas``, а генератор
    фикстуры переписывал первое условие из двух. Пока в реестре не было ни одной
    команды белого списка, разница была невидима: множества совпадали. Узел
    делает её наблюдаемой на АРТЕФАКТЕ — том самом файле, который читает
    конвейер GBNF, порт решения и SC1-эвал.
    """
    assert AGENT_OUTPUT_COMMANDS, "белый список пуст — узел проверял бы пустоту"
    recorded = {entry["name"] for entry in _recorded()}
    assert recorded, "фикстура пуста — узел проверял бы пустоту"
    assert recorded & AGENT_OUTPUT_COMMANDS == set(), (
        "канал вывода агента уехал в tool-блок воркера: "
        f"{sorted(recorded & AGENT_OUTPUT_COMMANDS)}. Модель сможет ВЫБРАТЬ "
        "запись собственного предложения как действие над доменом."
    )


def test_the_golden_set_of_s4_is_byte_for_byte_the_one_the_remeasurements_used() -> None:
    """Прибор сравнимости перемеров цел: ``sha256`` файла не изменился.

    Сверяется ФАЙЛ ЦЕЛИКОМ, а не число записей и не множество ``id``: набор
    меряется по тексту кейса, и правка одной буквы в одном письме меняет вход
    модели, ничего не меняя в счётчиках. Гейт по счётчику остался бы зелёным на
    подкрученном наборе — то есть был бы гейтом, который выглядит гарантией.
    """
    assert S4_FIXTURE.exists(), f"нет {S4_FIXTURE} — мерить нечем"
    digest = hashlib.sha256(S4_FIXTURE.read_bytes()).hexdigest()
    assert digest == S4_DIGEST, (
        f"золотой набор S4 изменился: {digest} вместо {S4_DIGEST}. Это НЕ повод "
        f"обновить константу: набор — прибор сравнимости перемеров (05-26), и его "
        f"правка обнуляет сравнимость всех прошлых чисел S4. Верните файл либо "
        f"примите решение отдельно и запишите его в 05-VALIDATION.md"
    )


def _mentions_of_the_golden_set(path: Path) -> list[str]:
    """Литералы модуля, называющие имя файла набора. Докстроки исключены.

    Докстроки исключает :func:`~tests.integration.test_bus.source_literals` — тот
    же идиом, что у сканера вокабуляра и у гейта авторизации: правило, красное на
    объяснении самого себя, сначала сужают, а потом выключают. Абзац этого файла,
    объясняющий запрет, называет набор по имени и обязан оставаться законным.
    """
    return [
        f"{path.name}:{line}: {literal.strip()[:90]}"
        for line, literal in source_literals(path)
        if S4_FIXTURE.name in literal
    ]


def test_no_module_of_the_product_even_names_the_path_of_the_golden_set() -> None:
    """Автопополнения набора не существует ПО ПОСТРОЕНИЮ: путь никем не назван.

    Утверждение сильнее, чем «никто не открывает файл на запись», и намеренно:
    отличать чтение от записи пришлось бы разбором формы вызова
    (``open(..., "w")``, ``write_text``, ``Path(...).open``, ``shutil.copy``,
    ``json.dump`` в дескриптор), а гейт, разбирающий формы вызова, ошибается
    молча и пропускает шестую. Путь, который код не называет, код не откроет —
    ни на запись, ни на чтение.

    **Экспорт кейсов (``corecrm agent-eval export``) поэтому и пишет на STDOUT
    либо в НАЗВАННЫЙ человеком файл**, а не в набор: вливание кейса в прибор —
    решение человека, а не побочный эффект пометки «это неверно» (T-06-12-02).
    """
    scanned = [path for root in PRODUCT_ROOTS for path in sorted(root.rglob("*.py"))]
    assert len(scanned) > 100, (
        f"скан прошёл по {len(scanned)} модулям — он ищет не там, и зелень его ничего не значит"
    )
    found = [finding for path in scanned for finding in _mentions_of_the_golden_set(path)]
    assert found == [], (
        f"код продукта называет путь золотого набора: {found}. Набор пополняется "
        f"РЕШЕНИЕМ ЧЕЛОВЕКА через corecrm agent-eval export, а не кодом: файл, "
        f"который продукт умеет открыть, он однажды и допишет"
    )


def test_the_gate_of_the_golden_set_catches_a_mention() -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного.

    Мутируется не файл на диске, а разбор: канарейка обязана доказать, что
    ловится ФОРМА («литерал, называющий набор»), а не сегодняшний состав дерева,
    который у гейта пуст. Проба ставится на СОБСТВЕННОМ файле гейта: его
    докстрока называет набор по имени, поэтому пустой результат здесь
    доказывает, что докстроки действительно исключены.
    """
    probe = REPO / "backend" / "tests" / "boundary" / "test_tool_schema_fixture.py"
    assert _mentions_of_the_golden_set(probe) == [], (
        "гейт красен на файле, который его объясняет: докстроки не исключены"
    )
    literals = source_literals(probe)
    assert literals, "литералов не найдено — сканер разбирает не то"
    assert any(S4_DIGEST in literal for _, literal in literals), (
        "константа дайджеста не видна сканеру — значит и упоминание пути он не увидит"
    )
