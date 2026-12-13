"""OPS-06: подпись, единица и слово состояния не могут разойтись с реестром МОЛЧА.

Звенья 1–4 цепочки критерия 4 (``11-UI-SPEC`` § Цепочка звеньев критерия 4).
Строка вкладки «Здоровье» печатает подпись компонента (``HEALTH_COMPONENTS``),
единицу «сделано за сутки» (``HEALTH_UNITS``) и слово состояния
(``HEALTH_STATES``). Ключ без подписи не даёт ни ошибки, ни машинного имени —
строка становится беднее либо исчезает, и экран выглядит исправным. Это
дословно дефект фазы 6, где подписей не хватало ОДИННАДЦАТИ.

ГДЕ ГЕЙТ СПРАШИВАЕТ ПРАВДУ — ДВА ИСТОЧНИКА, И ОБА ЧИТАЮТСЯ ТЕКСТОМ
------------------------------------------------------------------

**Первый — ``frontend/src/lib/copy.ts``.** Три словаря читаются КАК ТЕКСТ
регулярным выражением по объявлению, и берутся КЛЮЧИ, а не значения: предмет
гейта — множество ключей, а непустоту значений держит предпосылка фронтенда
(``copy.test.ts``, план ``11-01``). Приём и функции разбора взяты у
``test_channel_dictionary.py``, а не переписаны своими словами. Правда о составе
живёт на СЕРВЕРЕ — в реестре :data:`~corecrm.app.health.HEALTH_COMPONENTS` и в
типе :data:`~corecrm.app.health.HealthState`, — и гейт импортирует ИХ: гейт на
стороне фронтенда читал бы копию списка и был бы зелёным на устаревшей копии.

**Второй — ``worker/src/corecrm_worker/events.py``** (P11-20). Имя
durable-консюмера индексации ``indexer`` объявлено в ЧУЖОМ пакете, а бэкенд
этот пакет не импортирует. Значит запись реестра про индексацию неизбежно
СОДЕРЖИТ копию имени, а копия, не сверяемая с оригиналом, есть второй дом.
Файл читается текстом тем же приёмом, каким читается ``copy.ts``, и его
отсутствие КРАСНИТ узел, а не пропускает его: гейт, не нашедший файла и
промолчавший, неотличим от гейта, нашедшего совпадение. Тем же сканом
читаются объявления ``DURABLE_NAME`` бэкенда: ключ потребителя очереди и есть
имя его консюмера, и у трёх соседних ключей довод тот же.

**Оба адреса стоят под узлом**
(:func:`test_the_gate_declares_where_it_asks_the_truth`): проза выпадает молча
вместе с первым рефакторингом докстроки, и следующий читатель «починит» гейт
чтением не того файла — например, импортом копии имени вместо оригинала.

КРАСНЫЙ В ОБЕ СТОРОНЫ — ДВА УЗЛА НА СЛОВАРЬ, А НЕ ОДИН
------------------------------------------------------

Сверка идёт на ТОЧНОЕ равенство множеств, и каждая его половина — свой узел
(параметр — имя словаря), потому что чинятся они в разных домах:

* ключ сервера без записи в словаре — строка теряет подпись, единицу или
  слово; чинится в ``copy.ts``;
* запись словаря без ключа сервера — словарь пережил сужение продукта молча
  либо подпись выдумана; чинится в реестре (или удалением записи).

Одно сообщение на два случая отправило бы читателя перебирать — довод
``test_report_activity_kinds.py`` дословно.

**Цена отсутствия гейта измерена, 2026-11-04.** Ключ ``tgsend`` переименован в
``tgsender`` в ОБОИХ словарях компонентов ``copy.ts`` разом: фронтендовая
половина (``copy.test.ts``, 237 узлов) и все гейты бэкенда, читающие
``copy.ts`` (``tests/boundary -m "not db"``, 481 узел), остались зелёными.
Экран при этом печатал бы строку сервера ``tgsend`` без подписи, а подпись
``tgsender`` не досталась бы ни одной строке.

УЗЛЫ ФОРМЫ РЕЕСТРА — С ``registry`` В ИМЕНИ
------------------------------------------

Одиннадцать записей, уникальные ключи, подкоманды нет ровно у одной записи —
той, что поднимается точкой входа образа ``worker``; сервис назван у каждой;
порог молчания положителен у каждой и переживает самую долгую законную паузу
своего писателя. Плюс канарейка чистоты: модуль правил, дотянувшийся до
адаптера или базы, перестаёт быть правилом. Что реестр поднимается
поставкой, держит соседний гейт ``test_background_passes_run.py``.

ЧЕГО ЭТОТ ГЕЙТ НЕ ДОКАЗЫВАЕТ
----------------------------

Он не доказывает, что строка напечатается: это узлы Экрана 41 (план
``11-12``). Он не находит durable-консюмера, объявленного не константой
``DURABLE_NAME`` (литералом в вызове ``pull_subscribe``): соглашение дерева —
константа, и скан читает ровно её.
"""

from __future__ import annotations

import ast
import inspect
import re
from datetime import timedelta
from pathlib import Path
from typing import Final, get_args

import pytest

from corecrm.adapters import agent_consumer, doc_consumer, imap_client, stt_consumer
from corecrm.app import health
from corecrm.app.health import (
    HEALTH_COMPONENTS,
    HEALTH_STATE_KEYS,
    Component,
    HealthState,
    Section,
)
from corecrm.app.messenger.channels import CHANNELS
from corecrm.cli import _IMPORT_PARSE_RETRY_SECONDS, _SWEEP_SECONDS
from tests.boundary.test_channel_dictionary import (
    COPY_TS,
    copy_source,
    declaration_body,
    needs_frontend,
)

#: Корень репозитория — тем же выражением, что у ``test_forbidden_licenses.py``.
REPO: Final[Path] = Path(__file__).resolve().parents[3]

#: Оригинал имени ``indexer``: ЧУЖОЙ пакет, читается только текстом (P11-20).
WORKER_EVENTS: Final[Path] = REPO / "worker" / "src" / "corecrm_worker" / "events.py"

#: Деревья, в которых объявляются durable-консюмеры стрима ``CORECRM``.
DURABLE_TREES: Final[tuple[Path, ...]] = (
    REPO / "backend" / "src" / "corecrm",
    REPO / "worker" / "src" / "corecrm_worker",
)

#: Сервис ``compose.yaml``, поднимающий индексацию. Запись ищется по ПОЛЮ, а не
#: по ключу: узел, искавший запись по ключу ``indexer``, при переименовании
#: ключа не нашёл бы ничего и сверять было бы нечего.
WORKER_SERVICE: Final = "worker"

#: Имена словарей. Константами, а не литералами в узлах: переименование
#: обязано ломать ОДНО место, иначе половина узлов останется зелёной на
#: промахнувшемся парсере.
COMPONENTS_DICT: Final = "HEALTH_COMPONENTS"
UNITS_DICT: Final = "HEALTH_UNITS"
STATES_DICT: Final = "HEALTH_STATES"

#: Ключ строки, у которой записи реестра нет по объявлению (P11-07).
ENGINE_KEY: Final = "engine"

#: Ключи реестра и состояния — правда СЕРВЕРА, импортом.
REGISTRY_KEYS: Final[frozenset[str]] = frozenset(c.key for c in HEALTH_COMPONENTS)
STATE_KEYS: Final[frozenset[str]] = frozenset(HEALTH_STATE_KEYS)

#: Словарь → (множество сервера, где оно живёт). Адрес печатается в отказе:
#: тест, который говорит «расходится», но не говорит «где», чинят удалением.
SERVER_SIDE: Final[dict[str, tuple[frozenset[str], str]]] = {
    COMPONENTS_DICT: (REGISTRY_KEYS, "HEALTH_COMPONENTS в backend/src/corecrm/app/health.py"),
    UNITS_DICT: (REGISTRY_KEYS, "HEALTH_COMPONENTS в backend/src/corecrm/app/health.py"),
    STATES_DICT: (STATE_KEYS, "HealthState в backend/src/corecrm/app/health.py"),
}

#: Ключ плоского объектного литерала — закавыченный или нет. Значение не
#: читается: у ``HEALTH_UNITS`` оно — имя набора форм, а не строка, и парсер
#: значений отдал бы этот словарь пустым.
_TS_KEY = re.compile(r"^\s*(?:'(?P<quoted>[^']+)'|(?P<bare>[A-Za-z_]\w*))\s*:", re.M)

#: Объявление имени durable-консюмера: ``DURABLE_NAME: Final = "indexer"``.
_DURABLE_DECLARATION = re.compile(r'^DURABLE_NAME\b[^=\n]*=\s*"(?P<name>[^"]+)"', re.M)

#: Исходник реестра. Узлы чистоты и правила движка читают ЕГО текст, а не
#: докстроку теста о нём.
HEALTH_SOURCE: Final[Path] = Path(inspect.getfile(health))

#: Первая редакция реестра, снятая с дерева 2026-09-29. Сам список ключей здесь
#: НЕ повторяется: его дом — реестр, а третий дом одного списка был бы ровно
#: тем дефектом, который ловит двусторонний гейт словарей.
REGISTRY_SIZE: Final = 11

#: Что модулю правил разрешено импортировать. Список РАЗРЕШЁННОГО, а не
#: запрещённого: запрет на ``psycopg`` пропустил бы ``corecrm.adapters.db``,
#: запрет на адаптеры — ``corecrm.app.queries``. Правило без запроса и без
#: поверхности нуждается ровно в stdlib.
ALLOWED_IMPORTS: Final[frozenset[str]] = frozenset(
    {"__future__", "dataclasses", "datetime", "typing"}
)

#: Самая долгая ЗАКОННАЯ пауза между двумя успехами компонента — величина,
#: объявленная его писателем. Порог короче неё назвал бы исправный компонент
#: молчащим на каждом цикле. Константа писателя ИМПОРТИРУЕТСЯ: число,
#: переписанное в комментарий реестра, было бы вторым домом, расходящимся
#: молча.
WRITER_GAPS: Final[dict[str, tuple[str, timedelta]]] = {
    "agent": (
        "agent_consumer.ACK_WAIT_SECONDS — потолок одного хода с ожиданием слота",
        timedelta(seconds=agent_consumer.ACK_WAIT_SECONDS),
    ),
    "docparse": (
        "doc_consumer.ACK_WAIT_SECONDS — потолок разбора одного документа",
        timedelta(seconds=doc_consumer.ACK_WAIT_SECONDS),
    ),
    "stttranscribe": (
        "stt_consumer.ACK_WAIT_SECONDS — потолок расшифровки одного звонка",
        timedelta(seconds=stt_consumer.ACK_WAIT_SECONDS),
    ),
    "ingest": (
        "imap_client.IDLE_TIMEOUT — столько исправный пустой ящик ждёт в IDLE",
        timedelta(seconds=imap_client.IDLE_TIMEOUT),
    ),
    "sweep": (
        "cli._SWEEP_SECONDS — интервал между проходами сметания",
        timedelta(seconds=_SWEEP_SECONDS),
    ),
    "importparse": (
        "cli._IMPORT_PARSE_RETRY_SECONDS — срок, после которого взятый файл считается потерянным",
        timedelta(seconds=_IMPORT_PARSE_RETRY_SECONDS),
    ),
}

#: Компоненты, у писателя которых ОБЪЯВЛЕННОЙ паузы нет, — с доводом на каждый.
#: Список существует затем, чтобы новая запись реестра встретила решение, а не
#: пустое место: компонент, не попавший ни сюда, ни в :data:`WRITER_GAPS`,
#: краснеет.
NO_DECLARED_GAP: Final[dict[str, str]] = {
    "indexer": (
        "durable-консюмер чужого пакета: потолок пересборки воркер не объявляет "
        "константой, а бэкенд его пакет не импортирует"
    ),
    "tgingest": (
        "один long-poll на канал за проход; срок ответа задаёт платформа, а не "
        "объявленная константа процесса"
    ),
    "tgsend": (
        "цикл claim-эффект с паузой в секунды: пауза на три порядка мельче "
        "порога, и сверять её с ним значило бы сверять шум"
    ),
    "relay": (
        "опрос outbox раз в секунды: тот же довод, что у отправки, — пауза несопоставима с порогом"
    ),
    "ari": (
        "паузы у приёмника НЕТ вовсе: открытая сессия без звонков не освежает "
        "отметку ничем (D-11-04), поэтому порог взят выходными (трое суток), а не паузой"
    ),
}


def _imported_modules(source: str) -> set[str]:
    """Полные имена модулей, которые исходник импортирует, — РАЗБОРОМ."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def _docstring_nodes(tree: ast.Module) -> set[int]:
    """``id`` узлов-докстрок модуля, классов и функций — их кириллица законна."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            found.add(id(body[0].value))
    return found


def _by_key() -> dict[str, Component]:
    return {component.key: component for component in HEALTH_COMPONENTS}


def test_the_registry_carries_eleven_records_of_two_declared_sections() -> None:
    """Число записей — первая редакция реестра; раздел — один из двух объявленных."""
    assert len(HEALTH_COMPONENTS) == REGISTRY_SIZE, (
        f"в реестре {len(HEALTH_COMPONENTS)} записей, а не {REGISTRY_SIZE}. Состав "
        f"меняется ОДНИМ коммитом вместе со словарями copy.ts и этим числом: "
        f"разнесённые, половины краснят гейт словарей в промежутке"
    )
    sections = frozenset(get_args(Section))
    stray = sorted(
        f"{component.key}: {component.section!r}"
        for component in HEALTH_COMPONENTS
        if component.section not in sections
    )
    assert not stray, f"запись вне объявленных разделов {sorted(sections)}: {stray}"


def test_registry_keys_are_unique() -> None:
    """Ключ — адрес подписи, единицы и строки экрана. Два одинаковых — одна строка дважды."""
    keys = [component.key for component in HEALTH_COMPONENTS]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    assert not repeated, f"ключи реестра повторяются: {repeated}"


def test_registry_has_no_command_at_exactly_one_record_raised_by_its_image() -> None:
    """Подкоманды ``corecrm`` нет ровно у одной записи — у индексации.

    Индексацию поднимает сервис ``worker``, у которого секции ``command:`` нет:
    процесс стартует точкой входа образа. Вторая запись без подкоманды значила
    бы второй процесс, о котором поставка говорит только образом, — и гейт
    ``compose.yaml`` сверял бы его по отсутствию строки.
    """
    without = sorted(component.key for component in HEALTH_COMPONENTS if component.command is None)
    assert without == ["indexer"], (
        f"подкоманды нет у {without}, а не ровно у ['indexer']. Запись без "
        f"подкоманды обязана быть ОБЪЯВЛЕНА в переписи гейта compose.yaml поимённо"
    )


def test_registry_names_a_service_for_every_record() -> None:
    """Сервис — поле, по которому гейт поставки сверяет запись. Пустое — сверять нечего."""
    blank = sorted(
        component.key for component in HEALTH_COMPONENTS if not component.service.strip()
    )
    assert not blank, f"записи реестра без сервиса compose.yaml: {blank}"
    blank_commands = sorted(
        component.key
        for component in HEALTH_COMPONENTS
        if component.command is not None and not component.command.strip()
    )
    assert not blank_commands, (
        f"подкоманда объявлена ПУСТОЙ строкой: {blank_commands}. Отсутствие "
        f"подкоманды пишется None, а не пустотой: пустота совпала бы с чем угодно"
    )


def test_registry_threshold_is_positive_on_every_record() -> None:
    """Нулевой порог делает молчащим всё, отрицательный — ничего."""
    bad = sorted(
        f"{component.key}: {component.silent_after}"
        for component in HEALTH_COMPONENTS
        if component.silent_after <= timedelta(0)
    )
    assert not bad, f"порог молчания не положителен: {bad}"


def test_registry_threshold_outlasts_the_longest_quiet_gap_its_writer_declares() -> None:
    """Порог — свойство ЗАПИСИ, и у отличающихся значений довод держит узел.

    Порог короче законной паузы писателя называет исправный компонент молчащим
    на каждом цикле: ящик в IDLE, звонок, честно ждущий расшифровки за чужой
    работой. Это ровно то прочтение, которое ``CHAN-12`` запрещает.
    """
    registry = _by_key()
    declared = set(WRITER_GAPS) | set(NO_DECLARED_GAP)
    undecided = sorted(set(registry) - declared)
    assert not undecided, (
        f"записи реестра без решения о паузе писателя: {undecided}. Впишите каждую "
        f"либо в WRITER_GAPS (константа писателя), либо в NO_DECLARED_GAP (довод)"
    )
    ghosts = sorted(declared - set(registry))
    assert not ghosts, f"в списках пауз ключи, которых в реестре нет: {ghosts}"
    both = sorted(set(WRITER_GAPS) & set(NO_DECLARED_GAP))
    assert not both, f"ключ назван в обоих списках пауз: {both}"

    short = sorted(
        f"{key}: порог {registry[key].silent_after} не длиннее паузы {gap} ({reason})"
        for key, (reason, gap) in WRITER_GAPS.items()
        if registry[key].silent_after <= gap
    )
    assert not short, (
        f"порог молчания не переживает законную паузу писателя: {short}. Исправный "
        f"компонент читался бы на экране молчащим"
    )


def test_registry_channel_is_a_key_of_the_channel_registry() -> None:
    """Ключ канала уезжает в ``channelLabel()``; неизвестный вырождается в пустоту."""
    stray = sorted(
        f"{component.key}: {component.channel!r}"
        for component in HEALTH_COMPONENTS
        if component.channel is not None and component.channel not in CHANNELS
    )
    assert not stray, f"канал записи реестра не известен реестру каналов: {stray}"


def test_registry_states_are_five_and_declared_once() -> None:
    """Пять состояний, шестого не бывает; кортеж порождён из типа, а не набран вторым списком."""
    assert HEALTH_STATE_KEYS == get_args(HealthState)
    assert len(HEALTH_STATE_KEYS) == 5, (
        f"состояний {len(HEALTH_STATE_KEYS)}, а не пять: {HEALTH_STATE_KEYS}"
    )


def test_the_registry_module_is_pure_and_holds_no_russian_string_value() -> None:
    """Канарейка чистоты — РАЗБОРОМ исходника, а не доверием к докстроке.

    Кириллица разрешена в докстроках и комментариях — это язык дерева. В
    ЗНАЧЕНИЯХ её быть не может: русская строка здесь вывела бы подпись экрана
    из-под её владельца (``frontend/src/lib/copy.ts``).
    """
    source = HEALTH_SOURCE.read_text(encoding="utf-8")
    foreign = sorted(_imported_modules(source) - ALLOWED_IMPORTS)
    assert not foreign, (
        f"модуль правил импортирует {foreign}: правило без запроса и без "
        f"поверхности нуждается ровно в {sorted(ALLOWED_IMPORTS)}"
    )

    tree = ast.parse(source)
    docstrings = _docstring_nodes(tree)
    russian = sorted(
        f"строка {node.lineno}: {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and any("а" <= char.lower() <= "я" or char in "ёЁ" for char in node.value)
    )
    assert not russian, f"русские строковые значения в модуле правил: {russian}"


def test_the_registry_has_no_engine_record_and_says_why_in_the_module() -> None:
    """Правило «у движка ключа нет» — в МОДУЛЕ, а не только в контракте (P11-07).

    Движок поднимается сервисом ``llm``, который ``corecrm`` не зовёт. Запись о
    нём провалила бы гейт поставки в первый же прогон, а молчаливое отсутствие
    читалось бы как пропуск. Поэтому узел требует ОБА: записи нет, и исходник
    реестра называет сервис и файл поставки.
    """
    assert "engine" not in _by_key(), "в реестре запись engine: P11-07 её запрещает"
    llm_records = sorted(c.key for c in HEALTH_COMPONENTS if c.service == "llm")
    assert not llm_records, f"запись реестра поднимается сервисом llm: {llm_records}"

    source = HEALTH_SOURCE.read_text(encoding="utf-8")
    for needle in ("`llm`", "compose.yaml"):
        assert needle in source, (
            f"исходник реестра не называет {needle}: правило «у движка ключа нет» "
            f"выпало бы вместе с первым рефакторингом прозы"
        )


# ---------------------------------------------------------------------------
# Гейт словарей: реестр и тип состояний ↔ три словаря copy.ts, в обе стороны
# ---------------------------------------------------------------------------


def object_keys(source: str, name: str) -> frozenset[str] | None:
    """Ключи плоского словаря ``export const {name} = { … }`` либо ``None``.

    ``None`` и «словарь пуст» — разные ответы намеренно: это различие
    проверяет :func:`test_the_parser_is_not_blind`. Парсер, промахнувшийся мимо
    переименованного объявления, сделал бы узел «лишних записей нет» зелёным на
    ПУСТОМ множестве, то есть выключил бы его молча.
    """
    body = declaration_body(source, name)
    if body is None:
        return None
    return frozenset(
        match.group("quoted") or match.group("bare") for match in _TS_KEY.finditer(body)
    )


def durable_names(text: str) -> list[str]:
    """Имена durable-консюмеров, объявленные константой ``DURABLE_NAME`` в тексте."""
    return [match.group("name") for match in _DURABLE_DECLARATION.finditer(text)]


def durable_names_of_the_tree() -> dict[str, str]:
    """Имя консюмера → файл, где оно объявлено, по обоим пакетам — ТЕКСТОМ.

    Ключ словаря — имя: два файла, объявившие одно имя, — это два консюмера,
    делящих одну позицию чтения, и узел обязан это увидеть, а не схлопнуть.
    """
    found: dict[str, str] = {}
    repeated: list[str] = []
    for tree in DURABLE_TREES:
        for path in sorted(tree.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            for name in durable_names(path.read_text(encoding="utf-8")):
                where = path.relative_to(REPO).as_posix()
                if name in found:
                    repeated.append(f"{name}: {found[name]} и {where}")
                found[name] = where
    assert not repeated, f"одно имя durable-консюмера объявлено дважды: {repeated}"
    return found


def _dictionary_keys(name: str) -> frozenset[str]:
    keys = object_keys(copy_source(), name)
    assert keys, (
        f"{name} в {COPY_TS} не найден либо прочитан пустым — сверка ниже стала "
        f"бы вычитанием из пустого. Объявление переименовано или перестало быть "
        f"плоским литералом"
    )
    return keys


@needs_frontend
@pytest.mark.parametrize("dictionary", sorted(SERVER_SIDE))
def test_every_server_key_has_an_entry_in_the_dictionary(dictionary: str) -> None:
    """Половина 1: у каждого ключа сервера есть запись словаря. Прибавится ключ — красный.

    Чинится в ``copy.ts``: строка без подписи теряет название, без единицы —
    существительное («14 за сутки»), без слова — состояние.
    """
    server, home = SERVER_SIDE[dictionary]
    missing = sorted(server - _dictionary_keys(dictionary))
    assert not missing, (
        f"ключ без записи в {dictionary}: {missing}. Ключи сервера — {home}. "
        f"Чините в frontend/src/lib/copy.ts: добавьте запись каждому ключу"
    )


@needs_frontend
@pytest.mark.parametrize("dictionary", sorted(SERVER_SIDE))
def test_no_entry_of_the_dictionary_outlives_a_server_key(dictionary: str) -> None:
    """Половина 2: у каждой записи словаря есть ключ сервера. Лишняя — тоже красный.

    Чинится в реестре: словарь пережил сужение продукта молча, либо запись
    выдумана, и экран обещает строку, которой сервер не пришлёт никогда.
    """
    server, home = SERVER_SIDE[dictionary]
    extra = sorted(_dictionary_keys(dictionary) - server)
    assert not extra, (
        f"запись {dictionary} без ключа сервера: {extra}. Чините в {home}: либо "
        f"ключ сняли и словарь не заметил, либо запись лишняя и удаляется из copy.ts"
    )


@needs_frontend
def test_the_parser_is_not_blind() -> None:
    """Канарейка: парсер отличает «словарь пуст» от «объявление не найдено».

    У ``HEALTH_UNITS`` значения — имена наборов форм, а не строки, и парсер
    пар ``ключ: 'строка'`` из ``test_channel_dictionary.py`` отдал бы его
    ПУСТЫМ. Поэтому здесь читаются ключи, и канарейка утверждает это прямо.
    """
    source = copy_source()
    for name in SERVER_SIDE:
        assert object_keys(source, name), f"{name} прочитан пустым или не найден"
    assert object_keys(source, f"{COMPONENTS_DICT}_RENAMED") is None, (
        "парсер нашёл словарь под несуществующим именем — он читает не объявление"
    )


@needs_frontend
def test_no_dictionary_carries_an_engine_key() -> None:
    """Строки движка нет ни в одном словаре — исключение P11-07 ПРОВЕРЯЕТСЯ.

    Молчаливая дыра была бы дырой ровно там, где гейт считает себя полным:
    двенадцатая подпись без записи реестра краснила бы половину 2, а запись
    реестра о движке — гейт поставки. Поэтому отсутствие утверждается отдельно,
    с адресом дома названия строки движка.
    """
    for name in SERVER_SIDE:
        assert ENGINE_KEY not in _dictionary_keys(name), (
            f"в {name} есть ключ {ENGINE_KEY!r}. У строки движка ключа реестра НЕТ "
            f"(P11-07): название печатает HEALTH_SECTION_ENGINE, единицу — ANSWER_FORMS"
        )
    assert ENGINE_KEY not in REGISTRY_KEYS


def test_the_indexer_key_is_the_durable_name_declared_by_the_worker_package() -> None:
    """P11-20: запись индексации несёт имя из ЧУЖОГО пакета — и сверяется с ним ТЕКСТОМ.

    Запись ищется по полю ``service``, а не по ключу. Файла нет — красный, а не
    пропуск: гейт, промолчавший без оригинала, неотличим от нашедшего совпадение.
    """
    assert WORKER_EVENTS.is_file(), (
        f"{WORKER_EVENTS} не найден: оригинал имени durable-консюмера индексации "
        f"сверять не с чем. Файл переехал — поправьте WORKER_EVENTS, а не снимайте узел"
    )
    declared = durable_names(WORKER_EVENTS.read_text(encoding="utf-8"))
    assert len(declared) == 1, (
        f"в {WORKER_EVENTS.name} объявлений DURABLE_NAME {len(declared)}, а не одно: {declared}"
    )
    records = [c for c in HEALTH_COMPONENTS if c.service == WORKER_SERVICE]
    assert len(records) == 1, (
        f"сервис {WORKER_SERVICE!r} поднимает {len(records)} записей реестра, а не одну"
    )
    assert records[0].key == declared[0], (
        f"ключ записи реестра, поднимаемой сервисом {WORKER_SERVICE!r}, — "
        f"{records[0].key!r}, а пакет воркера объявляет durable {declared[0]!r}. Копия "
        f"имени разошлась с оригиналом: чините ключ в backend/src/corecrm/app/health.py "
        f"(и в словарях copy.ts) либо имя в worker/src/corecrm_worker/events.py"
    )


def test_every_queue_key_is_a_durable_consumer_of_the_tree() -> None:
    """Раздел «Очереди» — ровно durable-консюмеры дерева, в обе стороны.

    Консюмер без записи — очередь, мёртвость которой экран не покажет никогда;
    запись без консюмера — строка очереди, которой нет.
    """
    tree = durable_names_of_the_tree()
    queues = frozenset(c.key for c in HEALTH_COMPONENTS if c.section == "queue")
    without_record = sorted(f"{name} ({tree[name]})" for name in set(tree) - queues)
    assert not without_record, (
        f"durable-консюмеры без записи реестра: {without_record}. Чините в "
        f"backend/src/corecrm/app/health.py — запись раздела queue"
    )
    without_consumer = sorted(queues - set(tree))
    assert not without_consumer, (
        f"записи раздела queue без durable-консюмера в дереве: {without_consumer}. "
        f"Ключ очереди — имя её консюмера; чините ключ либо снимайте запись"
    )


def test_the_gate_declares_where_it_asks_the_truth() -> None:
    """Оба источника правды названы в докстроке — и узел это ТРЕБУЕТ.

    Проза выпадает молча вместе с первым рефакторингом, и следующий читатель
    «починит» гейт чтением не того файла. Поэтому проверяются три вещи:
    докстрока называет оба адреса; константы путей ведут ровно туда; и сам
    модуль чужой пакет НЕ импортирует — иначе сверка с оригиналом выродилась
    бы в сверку копии с копией.
    """
    doc = __doc__ or ""
    for address in ("frontend/src/lib/copy.ts", "worker/src/corecrm_worker/events.py"):
        assert address in doc, f"докстрока гейта не называет источник правды {address}"

    assert COPY_TS.relative_to(REPO).as_posix() == "frontend/src/lib/copy.ts"
    assert WORKER_EVENTS.relative_to(REPO).as_posix() == "worker/src/corecrm_worker/events.py"

    own = _imported_modules(Path(__file__).read_text(encoding="utf-8"))
    foreign = sorted(name for name in own if name.split(".")[0] == "corecrm_worker")
    assert not foreign, (
        f"гейт импортирует чужой пакет {foreign}: имя indexer сверялось бы с копией, "
        f"а не с оригиналом (P11-20)"
    )
    # Разбором, а не подстрокой: подстроку удовлетворила бы докстрока узла
    # (замер `CR-01`, записанный в `test_delivery_contract.py`).
    reader = ast.parse(
        inspect.getsource(test_the_indexer_key_is_the_durable_name_declared_by_the_worker_package)
    )
    reads_the_file = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "read_text"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "WORKER_EVENTS"
        for node in ast.walk(reader)
    )
    assert reads_the_file, "узел indexer перестал читать файл пакета воркера текстом"


# ---------------------------------------------------------------------------
# Быстрая задача 261108-u11: у прохода-опроса единица — ПРОГОН, а не запись
# ---------------------------------------------------------------------------

#: Значение записи словаря ``ключ: ИМЯ_НАБОРА,`` — имя набора форм, а не строка.
_TS_FORM_SET = re.compile(r"^\s*(?P<key>[A-Za-z_]\w*)\s*:\s*(?P<set>[A-Z][A-Z0-9_]*)\s*,", re.M)

#: Набор форм прохода и набор форм канала. Константами: переименование набора
#: обязано ломать ОДНО место.
PASS_FORMS_NAME: Final = "PASS_FORMS"
RECORD_FORMS_NAME: Final = "RECORD_FORMS"


def unit_sets(source: str) -> dict[str, str]:
    """``ключ реестра → имя набора форм`` словаря ``HEALTH_UNITS``."""
    body = declaration_body(source, UNITS_DICT)
    assert body is not None, f"{UNITS_DICT} в {COPY_TS} не найден"
    return {match.group("key"): match.group("set") for match in _TS_FORM_SET.finditer(body)}


@needs_frontend
def test_a_poll_pass_counts_in_runs_and_never_in_the_unit_of_its_channel() -> None:
    """Число строки прохода-ОПРОСА — его прогоны; записи — у строки КАНАЛА.

    Находка UI-ревью фазы 11: «Приём почты · … · 0 записей за сутки» дословно
    повторял строку «Почта» — проход считал записи своего канала тем же словом.
    Выбран один смысл (быстрая задача ``261108-u11``): у прохода, чья отметка —
    опрос, единица — ПРОГОН (``PASS_FORMS``), и прогонов продукт не записывает,
    поэтому сервер отдаёт ``null``, а строка числа не печатает. Узел держит
    выбор с обеих сторон: словарь не вернёт проходу единицу канала молча, а
    ``queries/health.py`` не вернёт ему число записей (узел
    ``test_a_poll_pass_carries_no_number_and_leaves_the_records_to_its_channel``).
    """
    units = unit_sets(copy_source())
    assert set(units) == REGISTRY_KEYS, (
        f"парсер наборов форм прочитал {sorted(units)} — не весь словарь; узел ниже был бы "
        f"зелёным на неполном множестве"
    )
    polls = sorted(
        c.key
        for c in HEALTH_COMPONENTS
        if c.section == "pass" and c.success_source is not None and c.success_source.marks == "poll"
    )
    assert polls, "предпосылка: у реестра есть проходы-опросы"
    wrong = {key: units[key] for key in polls if units[key] != PASS_FORMS_NAME}
    assert not wrong, (
        f"проход-опрос считает не прогонами: {wrong}. «{RECORD_FORMS_NAME}» — единица КАНАЛА, "
        f"и строка прохода повторила бы строку канала двумя разделами выше"
    )
