"""Критерий 4 фазы 12: изменение публичной поверхности скелета видно диффом, а не у заказчика.

Слой заказчика собирается против КОНКРЕТНОЙ серии скелета (пин ``corecrm==0.N.*``,
шаблон ``customer-layer-template``). Серия — обещание «поверхность та же»: команды,
их права и обратимость, форма аргументов, события в NATS и их ключи, точки
расширения, группы ``entry_points``, схема файла конфигурации тенанта. Обещание без
сверки — проза: ломающее изменение под той же версией обнаружил бы заказчик, на
обновлении патча, которое его пин принимает молча.

Поэтому поверхность записана файлом ``backend/src/corecrm/public_surface.json``. Он
едет в колесе — заказчик видит контракт своей версии, — и строится ОДНИМ правилом:
генератором ``backend/scripts/export_public_surface.py``, который этот модуль грузит
``importlib``-ом по пути (форма ``test_tool_schema_fixture.py``; второго объявления
правила сборки нет).

## Четыре утверждения «дифф ⇒ поднята версия» — без git

Механизм обязан работать в архиве исходников и у заказчика, где истории коммитов
нет. Поэтому версия и история лежат В САМОМ файле, а узлы сверяют их между собой:

* **PS1** — живая поверхность == записанной ``surface`` (иначе перегенерировать);
* **PS2** — ``history[corecrm_version]`` == дайджест записанной ``surface``;
* **PS3** — ``corecrm_version`` == ``corecrm.__version__``;
* **PS4** — версии истории — ``major.minor.patch``, текущая — новейшая; внутри серии
  ``major.minor`` дайджест ОДИН (патч поверхность не меняет), смена дайджеста —
  только новым минором.

Генератор дописывает ``history[__version__]`` и ОТКАЗЫВАЕТСЯ переписать уже
записанную версию другим дайджестом: «поверхность изменилась — поднимите версию».
Подделка старой записи руками видна в диффе ревью.

* **PS12** (WR-D05 ревью фазы 12) — выпущенное закреплено ВНЕ файла: ``RELEASED``
  генератора. Каждый выпуск оттуда стоит в истории тем же дайджестом, версия истории,
  уступившая место текущей, стоит там же. Без этого удалённый файл (или обрезанная
  история) начинал историю заново, и PS1–PS4, сверяющие файл только с собой и с живым
  кодом, оставались зелёными при переписанной выпущенной версии.

## Форма схемы, а не её текст

``schema_sha256`` команды — sha256 канонического JSON ``model_json_schema()`` с
рекурсивно снятыми аннотациями ``description``/``title``/``examples``. Правка
русского описания поля версии не требует: описания стережёт
``test_openapi_contract``. Снятие идёт по СТРУКТУРЕ схемы, а не по имени ключа:
поле команды, которое называется ``title``, — часть формы, и канарейка это держит.

## События — объявлением и переписью

Payload событий — словари-литералы в местах вызова, а не модели. Поэтому генератор
читает объявление ``corecrm.app.outbox.PUBLIC_EVENTS``, а PS5 разбором синтаксиса
утверждает, что КАЖДЫЙ вызов ``publish(`` в ``backend/src`` подаёт объявленный
субъект с объявленным набором ключей, а релей кладёт событие в NATS под
объявленным форматом субъекта.

## Слой заказчика — не поверхность скелета (``D-12-16``)

Команды слоя вычитаются по ПРОИСХОЖДЕНИЮ (``layer_registry().origin``), как в блоке
инструментов и в гейте полноты прав. PS7 ставит образец слоя настоящим
``.dist-info`` и строит поверхность в ребёнке: слой рядом не сдвигает контракт
скелета ни на байт.

## Python-API, которым пишется слой (``D-12-29``), и контракт за ``ctx.uow`` (``D-12-31``)

Слой пишется ИМПОРТАМИ скелета. Имена, которые он вправе импортировать, объявлены
одним домом — ``corecrm.app.layer.LAYER_API``, — и форма каждого печатается в раздел
``layer_api``: сигнатура, поля, члены, значение псевдонима. **PS8** держит, что раздел
равен списку и что список покрывает образец слоя и шапку узлов загрузчика. **PS9** —
перепись: каждое имя скелета в напечатанных аннотациях либо стоит в списке, либо
названо границей (:data:`LAYER_API_OPAQUE` — форма не обещана, довод обязателен).

За ``ctx.uow.execute(...)`` слой опирается ещё на два контракта, которых в списке нет:
схему таблиц скелета и форму курсора драйвера. Решение владельца ``2026-11-09`` (вариант
а) — раздел ``schema``: голова миграций колеса (**PS10**: равна ``schema_head()`` — тому
же читателю, что у ``migrate --check``) и объявленное требование к драйверу из
метаданных ``corecrm`` (**PS11**). Следствие правила PS4: выпуск с новой миграцией — не
меньше минора, патч миграцию не несёт.
"""

from __future__ import annotations

import ast
import builtins
import collections.abc
import copy
import functools
import importlib
import importlib.metadata
import importlib.util
import json
import re
import sys
import typing
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, Final, NamedTuple

import corecrm
from tests.boundary.test_tool_schema_fixture import _parity_failures
from tests.unit.test_layer_loader import (
    HEADER,
    SAMPLE_DIR,
    Layer,
    install,
    run_python,
    sample_files,
)

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]
GENERATOR: Final = BACKEND_ROOT / "scripts" / "export_public_surface.py"
SURFACE_FILE: Final = BACKEND_ROOT / "src" / "corecrm" / "public_surface.json"

#: Корень переписи писателей событий — весь пакет продукта.
SOURCE: Final = BACKEND_ROOT / "src" / "corecrm"

#: Релей outbox → NATS: единственный, кто кладёт событие в JetStream.
RELAY: Final = SOURCE / "adapters" / "nats_relay.py"

#: Команда перегенерации — в тексте отказа, а не в чьей-то памяти: тест, который
#: говорит «разошлось», но не говорит «сделай так», чинят удалением.
REGENERATE: Final = "cd backend && uv run python scripts/export_public_surface.py"

#: Как поднимать версию — тоже в тексте отказа.
BUMP: Final = (
    "поверхность меняется только вместе с версией: поднимите corecrm.__version__ "
    "(backend/src/corecrm/__init__.py; смена поверхности — новый МИНОР, пин шаблона "
    "customer-layer-template — та же серия) и перегенерируйте"
)

#: Метка события команды шины в переписи: субъект — ``meta.name``, имя команды.
COMMAND_EVENT: Final = "<команда шины>"

#: Писатели, которых перепись обязана найти (довод «перепись дотянулась»): файл от
#: ``src/corecrm`` и субъект → сколько вызовов не меньше. План ``12-18`` называл пять
#: мест ``interaction.created`` — дерево несёт шесть: расшифровка звонка
#: (``stt_consumer.py``) пишет то же событие, что разбор документа.
#:
#: Второй писатель СОБЫТИЯ КОМАНДЫ — возврат зависшей расшифровки (план ``12.1-15``,
#: критерий 15, ``D-09-29``): звонок, возвращённый в очередь по моменту заявки, получает
#: копию события присоединения той же транзакцией — иначе консюмеру расшифровки нечего
#: читать, и звонок стоит «В очереди» навсегда. Форма — ``per_command_payload``, субъект —
#: имя команды (``meta.name``), ``action_id`` — исходное присоединение из журнала.
KNOWN_WRITERS: Final[Mapping[tuple[str, str], int]] = {
    ("app/bus.py", COMMAND_EVENT): 1,
    ("app/telephony/recording.py", COMMAND_EVENT): 1,
    ("app/mail/ingest.py", "interaction.created"): 2,
    ("app/messenger/ingest.py", "interaction.created"): 1,
    ("app/telephony/ingest.py", "interaction.created"): 1,
    ("adapters/doc_consumer.py", "interaction.created"): 1,
    ("adapters/stt_consumer.py", "interaction.created"): 1,
    ("cli.py", "task.overdue"): 1,
}


@functools.cache
def _generator() -> ModuleType:
    """Модуль генератора, загруженный по пути — без ``sys.path``-вставок."""
    assert GENERATOR.is_file(), f"нет генератора поверхности: {GENERATOR}"
    spec = importlib.util.spec_from_file_location("export_public_surface", GENERATOR)
    assert spec is not None and spec.loader is not None, f"нет генератора: {GENERATOR}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _recorded() -> dict[str, Any]:
    assert SURFACE_FILE.is_file(), (
        f"нет {SURFACE_FILE} — контракт скелета не записан, и изменение поверхности "
        f"уехало бы к заказчику незамеченным.\n{REGENERATE}"
    )
    payload: dict[str, Any] = json.loads(SURFACE_FILE.read_text("utf-8"))
    assert set(payload) == {"corecrm_version", "history", "surface"}, sorted(payload)
    return payload


def _live_surface() -> dict[str, Any]:
    surface: dict[str, Any] = _generator().build_surface()
    return surface


# ---------------------------------------------------------------------------
# PS1–PS4 — четыре утверждения «дифф ⇒ поднята версия»
# ---------------------------------------------------------------------------


def test_ps1_the_golden_file_holds_the_live_surface() -> None:
    """PS1. Записанная поверхность — ровно то, что построил бы генератор СЕЙЧАС."""
    differences = _parity_failures(_live_surface(), _recorded()["surface"])
    assert differences == [], (
        "публичная поверхность скелета разошлась с золотым файлом по путям "
        f"{differences[:20]}{'…' if len(differences) > 20 else ''}.\n{BUMP}:\n{REGENERATE}"
    )


def test_ps2_the_history_holds_the_digest_of_the_recorded_surface() -> None:
    """PS2. Ручная правка ``surface`` без генератора видна: дайджест истории не тот."""
    recorded = _recorded()
    version = recorded["corecrm_version"]
    digest = _generator().surface_digest(recorded["surface"])
    assert recorded["history"].get(version) == digest, (
        f"история версии {version} хранит {recorded['history'].get(version)!r}, а записанная "
        f"поверхность даёт {digest!r}: файл правили мимо генератора.\n{REGENERATE}"
    )


def test_ps3_the_file_names_the_package_version() -> None:
    """PS3. Версия файла — версия пакета, прочитанная атрибутом дома."""
    recorded = _recorded()
    assert recorded["corecrm_version"] == corecrm.__version__, (
        f"файл поверхности записан для {recorded['corecrm_version']}, а пакет — "
        f"{corecrm.__version__}: версию подняли, а поверхность не перегенерировали.\n{REGENERATE}"
    )


def test_ps4_the_history_grows_and_moves_the_surface_only_with_a_minor() -> None:
    """PS4. Версии растут; внутри серии дайджест один; смена — только новым минором."""
    recorded = _recorded()
    problems = _generator().history_problems(recorded["history"], recorded["corecrm_version"])
    assert problems == [], "история поверхности нарушает правило версий:\n  " + "\n  ".join(
        problems
    )


def test_the_golden_file_is_in_the_generator_form() -> None:
    """Файл — байт-в-байт форма генератора: ключи по порядку, отступ 2, LF, перевод строки в конце.

    Иначе следующая перегенерация принесла бы в дифф ревью перестановки, за которыми
    не видно смены поверхности.
    """
    recorded = _recorded()
    assert SURFACE_FILE.read_bytes() == _generator().serialize(recorded).encode("utf-8"), (
        f"файл поверхности записан не генератором (порядок ключей, отступы или CRLF).\n{REGENERATE}"
    )


def test_ps4_canary_the_history_rule_actually_catches() -> None:
    """Канарейка PS4 — одна функция правила на генератор и гейт."""
    problems = _generator().history_problems
    a, b = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    assert problems({"0.2.0": a}, "0.2.0") == []
    assert problems({"0.2.0": a, "0.2.1": a}, "0.2.1") == [], "патч без смены поверхности законен"
    assert problems({"0.2.0": a, "0.3.0": b}, "0.3.0") == [], "смена поверхности минором законна"
    assert problems({"0.2.0": a, "0.3.0": a}, "0.3.0") == [], "минор без смены поверхности законен"
    assert problems({"0.2.0": a, "0.10.0": b}, "0.10.0") == [], "сравнение — числами, не строкой"

    (series,) = problems({"0.2.0": a, "0.2.1": b}, "0.2.1")
    assert "внутри серии 0.2" in series and "0.3.0" in series, series
    (older,) = problems({"0.3.0": a, "0.2.5": a}, "0.2.5")
    assert "0.3.0" in older and "растёт" in older, older
    (absent,) = problems({"0.2.0": a}, "0.2.1")
    assert "0.2.1" in absent, absent
    (shape,) = problems({"0.2": a, "0.2.0": a}, "0.2.0")
    assert "major.minor.patch" in shape, shape


# ---------------------------------------------------------------------------
# PS12 — выпущенное закреплено ВНЕ золотого файла (WR-D05 ревью фазы 12)
# ---------------------------------------------------------------------------


def _drifted(surface: dict[str, Any]) -> dict[str, Any]:
    """Та же поверхность со сменённым правом первой команды — «другая поверхность»."""
    drifted = copy.deepcopy(surface)
    name = sorted(drifted["commands"])[0]
    drifted["commands"][name]["capability"] += ".drifted"
    return drifted


def test_ps12_the_generator_refuses_to_restart_the_history_from_a_deleted_file() -> None:
    """PS12. Сценарий ревью: ``OVERWRITE_REFUSED`` → файл удалён → генератор запущен заново.

    До правки ``existing is None`` давал историю ``{текущая: новый дайджест}``: выпуск
    ``0.2.0`` пропадал, ``0.3.0`` записывался с другой поверхностью, и PS1–PS4 были зелены
    (``history_problems({'0.3.1': …}, '0.3.1') == []``). Два колеса ``corecrm-0.3.0`` с разной
    поверхностью, а пин ``0.3.*`` (колесо узнаётся по имени, ``D-12-09``) берёт любое.
    """
    generator = _generator()
    recorded = _recorded()
    drifted = _drifted(recorded["surface"])
    for version in sorted(recorded["history"]):
        try:
            generator.record(None, drifted, version)
        except generator.SurfaceRefused as refused:
            lines = " ".join(refused.lines)
            assert "0.2.0" in lines, refused.lines
        else:
            raise AssertionError(
                f"генератор начал историю заново с версии {version} поверх удалённого файла"
            )


def test_ps12_a_truncated_or_rewritten_release_is_refused_by_the_generator() -> None:
    """PS12. Обрезанная история и выпуск, переписанный другим дайджестом, — отказ генератора."""
    generator = _generator()
    recorded = _recorded()
    version = recorded["corecrm_version"]
    digest = generator.surface_digest(recorded["surface"])
    truncated = {**recorded, "history": {version: digest}}
    others = sorted(set(recorded["history"]) - {version})
    assert others, f"в истории одна версия — узлу нечего обрезать: {recorded['history']}"
    try:
        generator.record(truncated, recorded["surface"], version)
    except generator.SurfaceRefused as refused:
        assert all(any(other in line for line in refused.lines) for other in others), refused.lines
    else:
        raise AssertionError(f"генератор принял историю без выпусков {others}")


def test_ps12_canary_the_release_rule_names_each_breach() -> None:
    """Канарейка PS12 — одна функция правила на генератор и гейт, три нарушения своими словами."""
    problems = _generator().released_problems
    a, b = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    assert problems({"0.2.0": a, "0.3.0": b}, "0.3.0", {"0.2.0": a}) == []
    assert problems({"0.2.0": a}, "0.2.0", {}) == [], "текущая версия выпуском быть не обязана"

    (lost,) = problems({"0.3.0": b}, "0.3.0", {"0.2.0": a})
    assert "0.2.0" in lost and "не начинают заново" in lost, lost
    (rewritten,) = problems({"0.2.0": b, "0.3.0": b}, "0.3.0", {"0.2.0": a})
    assert "0.2.0" in rewritten and "не перезаписывают" in rewritten, rewritten
    (unpinned,) = problems({"0.2.0": a, "0.3.0": b, "0.4.0": b}, "0.4.0", {"0.2.0": a})
    assert "0.3.0" in unpinned and "закрепите" in unpinned, unpinned


def test_ps12_the_golden_history_holds_every_pinned_release_byte_for_byte() -> None:
    """PS12. История файла содержит каждый выпуск из ``RELEASED`` генератора тем же
    дайджестом; версия истории, уступившая место текущей, закреплена там же."""
    generator = _generator()
    recorded = _recorded()
    assert generator.RELEASED, "в генераторе не закреплён ни один выпуск"
    problems = generator.released_problems(recorded["history"], recorded["corecrm_version"])
    assert problems == [], "история поверхности расходится с выпущенным:\n  " + "\n  ".join(
        problems
    )


# ---------------------------------------------------------------------------
# PS5 — перепись писателей событий
# ---------------------------------------------------------------------------


class Writer(NamedTuple):
    """Вызов ``publish(`` транзакционного outbox: где, какой субъект, какие ключи payload."""

    path: str
    line: int
    subject: str | None
    keys: frozenset[str] | None
    problem: str | None


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """Строковые константы уровня модуля: ``NAME = "…"`` и ``NAME: Final = "…"``."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            found[target.id] = value.value
    return found


def _imported_names(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """Имя → (модуль, имя в модуле) для ``from X import Y`` в любом месте файла."""
    found: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                found[alias.asname or alias.name] = (node.module, alias.name)
    return found


def _is_outbox_publish(call: ast.Call, imports: Mapping[str, tuple[str, str]]) -> bool:
    """Вызов ``publish`` ИЗ ``corecrm.app.outbox`` — а не ``js.publish`` клиента NATS."""
    func = call.func
    if isinstance(func, ast.Name):
        return imports.get(func.id) == ("corecrm.app.outbox", "publish")
    if isinstance(func, ast.Attribute) and func.attr == "publish":
        return isinstance(func.value, ast.Name) and imports.get(func.value.id) == (
            "corecrm.app",
            "outbox",
        )
    return False


def _resolve(
    node: ast.expr, constants: Mapping[str, str], imports: Mapping[str, tuple[str, str]]
) -> str | None:
    """Строка за выражением: литерал, константа модуля или имя, импортированное из модуля."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in constants:
            return constants[node.id]
        if node.id in imports:
            module, name = imports[node.id]
            try:
                value = getattr(importlib.import_module(module), name, None)
            except ImportError:
                return None
            return value if isinstance(value, str) else None
    return None


def outbox_writers(root: Path) -> list[Writer]:
    """Все вызовы ``publish(`` outbox в дереве ``root`` — разбором синтаксиса."""
    writers: list[Writer] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        constants, imports = _module_constants(tree), _imported_names(tree)
        relative = path.relative_to(root).as_posix()
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not _is_outbox_publish(call, imports):
                continue
            arguments = {keyword.arg: keyword.value for keyword in call.keywords}
            subject_node, payload_node = arguments.get("subject"), arguments.get("payload")
            subject: str | None = None
            if (
                isinstance(subject_node, ast.Attribute)
                and subject_node.attr == "name"
                and isinstance(subject_node.value, ast.Name)
                and subject_node.value.id == "meta"
            ):
                subject = COMMAND_EVENT
            elif subject_node is not None:
                subject = _resolve(subject_node, constants, imports)
            if subject is None:
                writers.append(
                    Writer(
                        relative, call.lineno, None, None, "субъект — не строка, видимая переписи"
                    )
                )
                continue
            if not isinstance(payload_node, ast.Dict) or any(
                key is None for key in payload_node.keys
            ):
                writers.append(
                    Writer(relative, call.lineno, subject, None, "payload — не словарь-литерал")
                )
                continue
            keys = [_resolve(key, constants, imports) for key in payload_node.keys if key]
            if any(key is None for key in keys):
                writers.append(
                    Writer(
                        relative, call.lineno, subject, None, "ключ payload — не строка переписи"
                    )
                )
                continue
            writers.append(
                Writer(
                    relative,
                    call.lineno,
                    subject,
                    frozenset(k for k in keys if k is not None),
                    None,
                )
            )
    return sorted(writers, key=lambda writer: (writer.path, writer.line))


def _declared_keys(keys: Iterable[str]) -> frozenset[str]:
    """Ключи объявления без пометки ``?``: писатель скелета кладёт и необязательные."""
    return frozenset(key.removesuffix("?") for key in keys)


def publish_problems(writers: Iterable[Writer], declared: Mapping[str, Any]) -> list[str]:
    """Писатели, чей субъект не объявлен или чей набор ключей не равен объявленному."""
    named: Mapping[str, Iterable[str]] = declared["named"]
    per_command = _declared_keys(declared["per_command_payload"])
    problems: list[str] = []
    for writer in writers:
        where = f"{writer.path}:{writer.line}"
        if writer.problem is not None:
            problems.append(f"{where}: {writer.problem}")
            continue
        assert writer.subject is not None and writer.keys is not None
        if writer.subject == COMMAND_EVENT:
            expected = per_command
        elif writer.subject in named:
            expected = _declared_keys(named[writer.subject])
        else:
            problems.append(f"{where}: субъект «{writer.subject}» не объявлен в PUBLIC_EVENTS")
            continue
        if writer.keys != expected:
            problems.append(
                f"{where}: ключи payload «{writer.subject}» {sorted(writer.keys)} "
                f"≠ объявленным {sorted(expected)}"
            )
    return problems


def _public_events() -> Mapping[str, Any]:
    from corecrm.app.outbox import PUBLIC_EVENTS

    return PUBLIC_EVENTS


def test_ps5_every_publish_call_writes_a_declared_event() -> None:
    """PS5. Каждый ``publish(`` подаёт объявленный субъект с объявленным набором ключей."""
    problems = publish_problems(outbox_writers(SOURCE), _public_events())
    assert problems == [], (
        "писатели событий outbox расходятся с объявлением "
        "corecrm.app.outbox.PUBLIC_EVENTS — событие в NATS часть поверхности скелета:\n  "
        + "\n  ".join(problems)
    )


def test_ps5_the_publish_census_reached_every_known_writer() -> None:
    """PS5. Перепись дотянулась: шина и возврат зависшей расшифровки (событие команды), шесть
    мест ``interaction.created``, ``task.overdue``."""
    found = Counter((writer.path, writer.subject or "") for writer in outbox_writers(SOURCE))
    missing = {
        place: count for place, count in KNOWN_WRITERS.items() if found.get(place, 0) < count
    }
    assert not missing, f"перепись не нашла известных писателей: {missing}; нашла {dict(found)}"


def test_ps5_every_declared_event_has_a_publish_call() -> None:
    """PS5. Объявление без писателя — призрак: контракт обещал бы событие, которого нет."""
    declared = _public_events()
    written = {writer.subject for writer in outbox_writers(SOURCE)}
    ghosts = sorted(set(declared["named"]) - written)
    assert not ghosts, f"PUBLIC_EVENTS объявляет события, которых никто не пишет: {ghosts}"
    assert COMMAND_EVENT in written, "событие команды шины не найдено переписью"


def relay_subject_templates(path: Path) -> list[str]:
    """Шаблоны субъекта NATS в вызовах ``<клиент>.publish(f"…")``: ``{имя}`` — подстановка."""
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    templates: list[str] = []
    for call in ast.walk(tree):
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "publish"
            and call.args
            and isinstance(call.args[0], ast.JoinedStr)
        ):
            continue
        parts: list[str] = []
        for value in call.args[0].values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            elif isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name):
                parts.append("{" + value.value.id + "}")
            else:
                parts.append("{?}")
        templates.append("".join(parts))
    return templates


def test_ps5_the_relay_publishes_under_the_declared_subject_format() -> None:
    """PS5. Релей кладёт событие в JetStream ровно под объявленным форматом субъекта."""
    declared = _public_events()["subject"]
    templates = relay_subject_templates(RELAY)
    assert templates == [declared], (
        f"релей {RELAY.name} публикует под {templates}, а поверхность объявляет {declared!r}"
    )


def test_ps5_canary_the_publish_census_actually_catches(tmp_path: Path) -> None:
    """Канарейка PS5: неверный субъект, ключ, payload и субъект-переменная — каждый назван."""
    (tmp_path / "writer.py").write_text(
        "from typing import Final\n"
        "from corecrm.app.outbox import publish\n"
        'DONE: Final = "thing.done"\n'
        'KEY = "thing_id"\n'
        "async def good(uow, meta):\n"
        "    await publish(uow, tenant=1, subject=DONE, payload={KEY: 1})\n"
        '    await publish(uow, tenant=1, subject=meta.name, payload={"action_id": 1})\n'
        "async def bad(uow, local):\n"
        '    await publish(uow, tenant=1, subject="thing.ghost", payload={KEY: 1})\n'
        '    await publish(uow, tenant=1, subject=DONE, payload={KEY: 1, "extra": 2})\n'
        "    await publish(uow, tenant=1, subject=DONE, payload={**local})\n"
        "    await publish(uow, tenant=1, subject=local, payload={KEY: 1})\n"
        "async def not_outbox(js):\n"
        '    await js.publish(f"x.{local}", b"")\n',
        encoding="utf-8",
    )
    declared = {"per_command_payload": ["action_id"], "named": {"thing.done": ["thing_id?"]}}
    writers = outbox_writers(tmp_path)
    assert len(writers) == 6, writers
    problems = publish_problems(writers, declared)
    assert [problem.split(": ", 1)[0] for problem in problems] == [
        "writer.py:9",
        "writer.py:10",
        "writer.py:11",
        "writer.py:12",
    ], problems
    assert "не объявлен" in problems[0] and "extra" in problems[1], problems
    assert "словарь-литерал" in problems[2] and "субъект" in problems[3], problems
    assert relay_subject_templates(tmp_path / "writer.py") == ["x.{local}"]


# ---------------------------------------------------------------------------
# PS6 — канарейки в памяти, без правки дерева
# ---------------------------------------------------------------------------


def test_ps6_canary_a_changed_capability_is_named_by_its_path() -> None:
    """Канарейка PS1: сменённое право одной команды гейт называет адресом пути."""
    live = _live_surface()
    assert _parity_failures(live, live) == []
    name = sorted(live["commands"])[0]
    mutated = copy.deepcopy(live)
    mutated["commands"][name]["capability"] += ".drifted"
    assert _parity_failures(mutated, live) == [f"commands.{name}.capability"]


def test_ps6_canary_a_russian_description_does_not_move_the_shape() -> None:
    """Канарейка формы: описание и заголовки не в счёт; тип, поле и поле ``title`` — в счёт."""
    generator = _generator()
    schema = {
        "title": "Пример",
        "description": "Команда-пример.",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "description": "Заголовок задачи", "type": "string"},
            "due": {"anyOf": [{"type": "string", "format": "date"}, {"type": "null"}]},
        },
        "required": ["title", "due"],
        "$defs": {"Mode": {"title": "Mode", "description": "Режим.", "enum": ["a", "b"]}},
    }
    digest = generator.shape_digest(schema)

    reworded = copy.deepcopy(schema)
    reworded["description"] = "Другое описание по-русски."
    reworded["properties"]["title"]["description"] = "Иначе сказано"
    reworded["$defs"]["Mode"]["description"] = "Иначе."
    reworded["required"] = ["due", "title"]
    assert generator.shape_digest(reworded) == digest, (
        "описание или порядок required сдвинули форму"
    )

    retyped = copy.deepcopy(schema)
    retyped["properties"]["title"]["type"] = "integer"
    assert generator.shape_digest(retyped) != digest, "смена типа поля не видна форме"

    shaped = generator.schema_shape(schema)
    assert "title" in shaped["properties"], "поле с именем title снято как аннотация"
    assert set(shaped) == {"type", "properties", "required", "$defs"}, sorted(shaped)

    enum_grown = copy.deepcopy(schema)
    enum_grown["$defs"]["Mode"]["enum"].append("c")
    assert generator.shape_digest(enum_grown) != digest, (
        "новое значение перечисления не видно форме"
    )


def test_ps6_canary_the_generator_refuses_to_rewrite_a_recorded_version() -> None:
    """Канарейка генератора: новая поверхность при той же версии — отказ, а не перезапись.

    История синтетическая: текущая версия «выпущена» с живой поверхностью — ``released``
    подаётся параметром, чтобы правило выпущенного (PS12) сверяло её, а не настоящую.
    """
    generator = _generator()
    live = _live_surface()
    version = corecrm.__version__
    released = {version: generator.surface_digest(live)}
    existing = generator.record(None, live, version, released=released)
    assert existing["history"] == {version: generator.surface_digest(live)}
    assert generator.record(existing, live, version, released=released) == existing, (
        "повтор не идемпотентен"
    )

    name = sorted(live["commands"])[0]
    mutated = copy.deepcopy(live)
    mutated["commands"][name]["capability"] += ".drifted"
    try:
        generator.record(existing, mutated, version, released=released)
    except generator.SurfaceRefused as refused:
        assert any("поверхность изменилась — поднимите версию" in line for line in refused.lines), (
            refused.lines
        )
    else:
        raise AssertionError("генератор переписал историю версии другим дайджестом")

    major, minor, _ = (int(part) for part in version.split(".")[:3])
    bumped = f"{major}.{minor + 1}.0"
    grown = generator.record(existing, mutated, bumped, released=released)
    assert grown["corecrm_version"] == bumped
    assert set(grown["history"]) == {version, bumped}
    assert grown["history"][version] == existing["history"][version], "старая запись переписана"


# ---------------------------------------------------------------------------
# PS7 — слой в процессе не сдвигает поверхность скелета (D-12-16)
# ---------------------------------------------------------------------------


def test_ps7_a_layer_in_the_process_does_not_move_the_skeleton_surface(tmp_path: Path) -> None:
    """PS7. Образец слоя на ``.dist-info`` в ребёнке: поверхность — та же, команд слоя в ней нет.

    Сравнение — с поверхностью этого процесса (слоя нет), а не с файлом: PS1 уже держит
    «живая == файл», и вместе они дают «слой рядом не меняет файл скелета».
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_python(
        tmp_path,
        "import importlib.util, json\n"
        "from corecrm.app.commands import load_all\n"
        "spec = importlib.util.spec_from_file_location(\n"
        f"    'export_public_surface', {str(GENERATOR)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "surface = module.build_surface()\n"
        "print(json.dumps({\n"
        "    'digest': module.surface_digest(surface),\n"
        "    'layer_in_whole': 'sample.check_limit' in load_all(),\n"
        "    'layer_in_surface': sorted(\n"
        "        n for n in surface['commands'] if n.startswith('sample.')),\n"
        "}))\n",
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["layer_in_whole"], f"образец не загрузился — узел ничего не доказывает: {seen}"
    assert seen["layer_in_surface"] == [], f"команды слоя в поверхности скелета: {seen}"
    expected = _generator().surface_digest(_live_surface())
    assert seen["digest"] == expected, f"слой рядом сдвинул поверхность скелета: {seen}"


# ---------------------------------------------------------------------------
# PS8–PS9 — Python-API слоя в поверхности (D-12-29)
# ---------------------------------------------------------------------------

#: Имена, которые разрешены в напечатанных аннотациях без классификации: встроенные,
#: ``typing``, ``collections.abc`` и ``uuid``. Их форму держит Python, а не скелет.
STDLIB_NAMES: Final[frozenset[str]] = frozenset(
    {
        *dir(builtins),
        *typing.__all__,
        *collections.abc.__all__,
        "UUID",
        "collections",
        "typing",
        "uuid",
    }
)

#: ГРАНИЦА Python-API слоя: типы, которые слой видит только ИМЕНЕМ аннотации. Импорт их
#: не разрешён, форма не обещана: смену ТИПА такого поля текст аннотации покажет, смену
#: ВНУТРИ такого типа — нет. Довод обязателен: имя без довода — дыра в переписи.
LAYER_API_OPAQUE: Final[Mapping[str, str]] = {
    "Actor": "поле CommandContext.actor — кто действует; слой получает его готовым и не строит",
    "ActionId": "поле CommandContext.action_id — номер действия журнала, слою для сведения",
    "MailGateway": "поле CommandContext.mail — порт почты команды скелета email.send",
    "DocumentStore": "поле CommandContext.documents — порт хранилища документов скелета",
    "ImportRowReader": "поле CommandContext.imports — порт чтения файла импорта скелета",
    "PasswordHasher": "поле CommandContext.passwords — порт хеша пароля скелета",
    "Authorize": (
        "CommandMeta.authorize — слой пишет authorize = None: хук требует AuthorizationRequest, "
        "которого в списке нет, и право команды слоя сводится к capability"
    ),
    "FeedSpec": (
        "CommandMeta.feed — печатается repr умолчания; своего вида строки ленты слой не объявляет"
    ),
}


def _skeleton_imports(text: str) -> set[tuple[str, str]]:
    """``(модуль, имя)`` каждого ``from corecrm… import имя`` текста модуля."""
    found: set[tuple[str, str]] = set()
    for node in ast.walk(ast.parse(text)):
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module
            and (node.module == "corecrm" or node.module.startswith("corecrm."))
        ):
            found |= {(node.module, alias.name) for alias in node.names}
    return found


def _annotated(form: Mapping[str, Any]) -> Iterator[tuple[str, str, bool]]:
    """``(где, текст, это подпись)`` каждой напечатанной аннотации, подписи и псевдонима формы."""
    kind = form["kind"]
    if kind == "function":
        yield "signature", form["signature"], True
    elif kind == "protocol":
        for method, signature in sorted(form["methods"].items()):
            yield f"methods.{method}", signature, True
        for attribute in form.get("attributes", ()):
            yield f"attributes.{attribute['name']}", attribute["annotation"], False
    elif kind == "type_alias":
        yield "value", form["value"], False
    elif kind == "dataclass":
        for field in form["fields"]:
            yield f"fields.{field['name']}", field["annotation"], False
    elif kind == "pydantic":
        for field in form["fields"]:
            yield f"fields.{field['name']}", field["annotation"], False
        for name, annotation in sorted(form["class_vars"].items()):
            yield f"class_vars.{name}", annotation, False
    elif kind == "class":
        for attribute in form["attributes"]:
            yield f"attributes.{attribute['name']}", attribute["annotation"], False
    elif kind not in {"enum", "exception"}:
        raise AssertionError(f"перепись не знает вида формы {kind!r}: научите её, а не пропускайте")


def _signature_node(signature: str) -> ast.FunctionDef:
    """Подпись формы как объявление функции: ``[T: X](a: T, /) -> T`` → ``def _[T: X](…)``."""
    node = ast.parse(f"def _{signature.removeprefix('async ')}: ...\n").body[0]
    assert isinstance(node, ast.FunctionDef), signature
    return node


def annotation_names(layer_api: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    """Имя → пути, где оно стоит в напечатанных аннотациях, подписях и значениях псевдонимов.

    Имя — корень ``ast.Name`` выражения (у ``uuid.UUID`` это ``uuid``); строки
    ``Literal[...]`` именами не считаются. Параметры типа своей формы (``CommandT``)
    вычитаются. Одна функция на узел PS9 и его канарейку.
    """
    found: dict[str, list[str]] = {}
    for module, forms in sorted(layer_api.items()):
        for name, form in sorted(forms.items()):
            for where, text, is_signature in _annotated(form):
                expressions: list[ast.expr | None]
                if is_signature:
                    node = _signature_node(text)
                    own = {parameter.name for parameter in node.type_params}
                    arguments = node.args
                    parameters = [
                        *arguments.posonlyargs,
                        *arguments.args,
                        *arguments.kwonlyargs,
                        *(item for item in (arguments.vararg, arguments.kwarg) if item),
                    ]
                    expressions = [
                        *(parameter.annotation for parameter in parameters),
                        node.returns,
                        *(getattr(parameter, "bound", None) for parameter in node.type_params),
                    ]
                else:
                    own = set()
                    expressions = [ast.parse(text, mode="eval").body]
                for expression in expressions:
                    if expression is None:
                        continue
                    for sub in ast.walk(expression):
                        if isinstance(sub, ast.Name) and sub.id not in own:
                            found.setdefault(sub.id, []).append(f"{module}.{name}.{where}")
    return found


def unclassified_names(layer_api: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    """Имена аннотаций вне списка, вне стандартной библиотеки и вне названной границы."""
    listed = {name for forms in layer_api.values() for name in forms}
    allowed = listed | STDLIB_NAMES | set(LAYER_API_OPAQUE)
    return {
        name: paths for name, paths in annotation_names(layer_api).items() if name not in allowed
    }


def test_ps8_the_surface_prints_the_layer_api_list_which_covers_the_sample() -> None:
    """PS8. Раздел ``layer_api`` — ровно список ``LAYER_API``; список покрывает образец слоя.

    Покрытие: каждое ``from corecrm… import имя`` образца ``tests/fixtures/sample_layer`` и
    шапки ``HEADER`` узлов загрузчика, плюс ``UnitOfWork`` (то, что даёт ``ctx.uow``) и
    ``IdentityCanonicalizer`` (порт точки ``identity.canonicalize``).
    """
    from corecrm.app.layer import LAYER_API

    live = _live_surface()["layer_api"]
    listed = {module: sorted(names) for module, names in LAYER_API.items()}
    printed = {module: sorted(forms) for module, forms in live.items()}
    assert printed == listed, f"раздел layer_api {printed} != список LAYER_API {listed}"

    counted = Counter(name for names in LAYER_API.values() for name in names)
    twice = sorted(name for name, count in counted.items() if count > 1)
    assert not twice, f"имя стоит в списке под двумя модулями — путь импорта один: {twice}"

    needed = {
        *(
            pair
            for path in sorted(SAMPLE_DIR.glob("*.py"))
            for pair in _skeleton_imports(path.read_text("utf-8"))
        ),
        *_skeleton_imports(HEADER),
        ("corecrm.app.ports", "UnitOfWork"),
        ("corecrm.app.ports", "IdentityCanonicalizer"),
    }
    pairs = {(module, name) for module, names in LAYER_API.items() for name in names}
    assert needed <= pairs, f"список не покрывает то, чем пишется слой: {sorted(needed - pairs)}"

    shapeless = sorted(
        f"{module}.{name}"
        for module, forms in live.items()
        for name, form in forms.items()
        if not form.get("kind")
    )
    assert not shapeless, f"у имён нет вида формы: {shapeless}"


def test_ps9_every_skeleton_name_in_the_printed_shapes_is_listed_or_a_named_boundary() -> None:
    """PS9. Перепись: имя скелета в напечатанной форме либо в списке, либо граница с доводом.

    Новое имя без классификации — красный: иначе форма, обещанная серией, ссылалась бы на
    тип, чью смену серия пропустила бы молча. Довод границы пустым не бывает; имя границы,
    которого в формах больше нет, — призрак.
    """
    empty = sorted(name for name, reason in LAYER_API_OPAQUE.items() if not reason.strip())
    assert not empty, f"граница Python-API слоя без довода: {empty}"

    live = _live_surface()["layer_api"]
    unclassified = unclassified_names(live)
    assert unclassified == {}, (
        "в формах Python-API слоя стоят имена скелета вне списка и вне границы: "
        f"{unclassified}. Добавьте имя в corecrm.app.layer.LAYER_API (форма обещана) или в "
        "LAYER_API_OPAQUE с доводом (форма не обещана)"
    )
    ghosts = sorted(set(LAYER_API_OPAQUE) - set(annotation_names(live)))
    assert not ghosts, f"граница называет имена, которых в формах нет: {ghosts}"


def test_layer_api_canary_an_unknown_name_or_module_is_refused() -> None:
    """Канарейка (к1): имя или модуль, которых нет, — отказ генератора, а не пустая форма."""
    generator = _generator()
    for api, named in (
        ({"corecrm.app.bus": ("NoSuchName",)}, "corecrm.app.bus.NoSuchName"),
        ({"corecrm.app.no_such_module": ("Command",)}, "corecrm.app.no_such_module.Command"),
    ):
        try:
            generator.layer_api_surface(api)
        except generator.SurfaceRefused as refused:
            assert any(named in line for line in refused.lines), refused.lines
            assert any("LAYER_API" in line for line in refused.lines), refused.lines
        else:
            raise AssertionError(f"генератор напечатал форму несуществующего {named}")


#: Синтетика канарейки формы: dataclass, функция с параметром типа, async-метод протокола,
#: псевдоним ``type``. Подстановки двигают ровно одно имя.
SHAPE_MODULE: Final = '''"""{doc}"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

type Alias = {alias}


@dataclass(frozen=True, slots=True)
class Record:
    """{doc}"""

    name: str
    size: int = 0{extra_field}


def act[T: Record](record: T, /, *, strict: bool = False{extra_parameter}) -> T:
    """{doc}"""
    return record


class Port(Protocol):
    """{doc}"""

    {run} run(self, value: str) -> str:
        """{doc}"""
        ...
'''

#: Имена синтетики, чьи формы сравнивает канарейка.
SHAPE_NAMES: Final = ("Alias", "Record", "act", "Port")


def _synthetic_shapes(root: Path, index: int, **changes: str) -> dict[str, Any]:
    values = {
        "doc": "Синтетика формы.",
        "alias": "list[int]",
        "extra_field": "",
        "extra_parameter": "",
        "run": "async def",
        **changes,
    }
    path = root / f"shape_probe_{index}.py"
    path.write_text(SHAPE_MODULE.format(**values), encoding="utf-8")
    name = f"_public_surface_shape_probe_{index}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        generator = _generator()
        return {symbol: generator.shape_of(getattr(module, symbol)) for symbol in SHAPE_NAMES}
    finally:
        del sys.modules[name]


def test_layer_api_canary_the_shape_moves_with_the_contract_not_with_the_prose(
    tmp_path: Path,
) -> None:
    """Канарейка (к2): поле, параметр, ``async`` и псевдоним двигают форму; докстрока — нет."""
    base = _synthetic_shapes(tmp_path, 0)
    assert base["Alias"] == {"kind": "type_alias", "value": "list[int]"}, base["Alias"]
    assert base["act"] == {
        "kind": "function",
        "signature": "[T: Record](record: T, /, *, strict: bool = False) -> T",
    }, base["act"]
    assert base["Port"] == {
        "kind": "protocol",
        "methods": {"run": "async (value: str) -> str"},
    }, base["Port"]
    assert base["Record"]["kind"] == "dataclass" and base["Record"]["frozen"] is True
    assert [field["name"] for field in base["Record"]["fields"]] == ["name", "size"]

    assert _synthetic_shapes(tmp_path, 1, doc="Другая докстрока.") == base, (
        "правка докстроки сдвинула форму"
    )
    moved = {
        "Record": _synthetic_shapes(tmp_path, 2, extra_field="\n    extra: str = ''"),
        "act": _synthetic_shapes(tmp_path, 3, extra_parameter=", limit: int = 1"),
        "Port": _synthetic_shapes(tmp_path, 4, run="def"),
        "Alias": _synthetic_shapes(tmp_path, 5, alias="list[str]"),
    }
    for symbol, shapes in moved.items():
        assert shapes[symbol] != base[symbol], f"смена {symbol} не видна форме: {shapes[symbol]}"
        others = {name: shape for name, shape in shapes.items() if name != symbol}
        assert others == {name: shape for name, shape in base.items() if name != symbol}, symbol


#: Синтетика канарейки WR-D06: исключение, его наследник и простой класс — виды
#: ``exception`` и ``class``, у которых форма печатала только базы и аннотации.
CLASS_MODULE: Final = '''"""{doc}"""

from __future__ import annotations


class Refused(Exception):
    """{doc}"""
{refused_body}

class Narrower(Refused):
    """{doc}"""


class Meta:
    """{doc}"""

    name: str = "x"
{meta_body}'''

#: Имена синтетики WR-D06.
CLASS_NAMES: Final = ("Refused", "Narrower", "Meta")

#: Конструктор отказа, который слой зовёт ``raise Refused("…")``: сменился — слой ломается.
REFUSED_INIT: Final = (
    "\n    def __init__(self, message: str, *, code: str) -> None:\n"
    "        super().__init__(message)\n"
    "        self.code = code\n"
)


def _class_shapes(root: Path, index: int, **changes: str) -> dict[str, Any]:
    values = {"doc": "Синтетика формы.", "refused_body": "", "meta_body": "", **changes}
    path = root / f"class_probe_{index}.py"
    path.write_text(CLASS_MODULE.format(**values), encoding="utf-8")
    # Одно имя модуля на все пробы: база наследника печатается с модулем, и разные имена
    # сдвинули бы форму сами. Модуль снимается из sys.modules после каждой пробы.
    name = "_public_surface_class_probe"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        generator = _generator()
        return {symbol: generator.shape_of(getattr(module, symbol)) for symbol in CLASS_NAMES}
    finally:
        del sys.modules[name]


def test_layer_api_canary_a_constructor_or_a_method_moves_the_class_shape(tmp_path: Path) -> None:
    """Канарейка WR-D06: конструктор исключения (свой и унаследованный) и публичный метод
    или конструктор простого класса двигают форму; докстрока — нет.

    До правки ``shape_of`` исключения печатал только базы: ``raise CommandRejected("…")``
    слоя ломался ``TypeError`` на патче, который его пин принимает, а дайджест не менялся.
    """
    base = _class_shapes(tmp_path, 0)
    assert base["Refused"]["kind"] == "exception" and base["Meta"]["kind"] == "class", base
    assert _class_shapes(tmp_path, 1, doc="Другая докстрока.") == base, (
        "правка докстроки сдвинула форму"
    )

    init = _class_shapes(tmp_path, 2, refused_body=REFUSED_INIT)
    for symbol in ("Refused", "Narrower"):
        assert init[symbol] != base[symbol], f"конструктор не виден форме {symbol}: {init[symbol]}"
    assert init["Meta"] == base["Meta"], "конструктор исключения сдвинул чужую форму"
    assert init["Refused"].get("init") == "(message: str, *, code: str) -> None", init

    method = _class_shapes(
        tmp_path, 3, meta_body="\n    def label(self) -> str:\n        return self.name\n"
    )
    assert method["Meta"] != base["Meta"], f"публичный метод не виден форме: {method['Meta']}"
    assert {k: v for k, v in method.items() if k != "Meta"} == {
        k: v for k, v in base.items() if k != "Meta"
    }
    private = _class_shapes(
        tmp_path, 4, meta_body="\n    def _hidden(self) -> str:\n        return self.name\n"
    )
    assert private == base, "закрытый метод сдвинул форму"

    constructor = _class_shapes(
        tmp_path, 5, meta_body="\n    def __init__(self) -> None:\n        raise TypeError\n"
    )
    assert constructor["Meta"] != base["Meta"], "конструктор класса не виден форме"


def test_layer_api_canary_the_census_names_an_unclassified_annotation() -> None:
    """Канарейка (к3): аннотация ``RecordClass`` вне списка и границы названа переписью.

    Параметр типа своей формы (``T``) именем скелета не считается, граница подписи —
    тоже читается: ``Unknown`` в ограничении параметра типа и ``Other`` в возврате названы.
    """
    synthetic = {
        "corecrm.app.commands.base": {
            "FeedFacts": {
                "kind": "dataclass",
                "frozen": True,
                "fields": [
                    {"name": "title", "annotation": "str", "kw_only": False},
                    {
                        "name": "record_class",
                        "annotation": "RecordClass | None",
                        "kw_only": False,
                        "default": "None",
                    },
                ],
            },
            "act": {"kind": "function", "signature": "async [T: Unknown](x: T, /) -> Other"},
        }
    }
    found = unclassified_names(synthetic)
    assert sorted(found) == ["Other", "RecordClass", "Unknown"], found
    assert found["RecordClass"] == ["corecrm.app.commands.base.FeedFacts.fields.record_class"]


# ---------------------------------------------------------------------------
# PS10–PS11 — контракт за ctx.uow: голова схемы и требование к драйверу (D-12-31)
# ---------------------------------------------------------------------------

#: Драйвер базы: форма курсора ``fetchone()`` за портом ``UnitOfWork.execute -> Any`` — его.
DRIVER: Final = "psycopg"


def _declared_driver() -> list[str]:
    """Строки требования ``psycopg`` в метаданных установленного ``corecrm`` — дом колеса."""
    return [
        requirement
        for requirement in importlib.metadata.requires("corecrm") or []
        if re.split(r"[\s\[<>=!~;(]", requirement, maxsplit=1)[0] == DRIVER
    ]


def test_ps10_the_golden_file_names_the_schema_head_of_the_delivered_migrations() -> None:
    """PS10. Голова схемы в файле — голова миграций колеса (``schema_head()`` у ``migrate``).

    Слой читает таблицы скелета через ``ctx.uow.execute``: миграция, переименовавшая
    колонку, ломает слой, и серия обязана это показать. Выпуск с новой миграцией — новый
    минор (правило PS4), патч миграцию не несёт.
    """
    from corecrm.cli import schema_head

    recorded = _recorded()["surface"].get("schema", {})
    head = schema_head()
    assert recorded.get("head") == head, (
        f"файл поверхности называет голову схемы {recorded.get('head')!r}, а миграции колеса — "
        f"{head!r}: новая миграция — смена поверхности.\n{BUMP}:\n{REGENERATE}"
    )


def test_ps11_the_golden_file_names_the_declared_driver_requirement() -> None:
    """PS11. Требование к драйверу в файле — строка ``psycopg`` метаданных ``corecrm``.

    Форма курсора (``fetchone()``) принадлежит драйверу, порт объявляет её ``-> Any``:
    смена серии драйвера — смена поверхности.
    """
    declared = _declared_driver()
    assert len(declared) == 1, f"в метаданных corecrm не одна строка {DRIVER}: {declared}"
    recorded = _recorded()["surface"].get("schema", {})
    assert recorded.get("driver") == declared[0], (
        f"файл поверхности называет драйвер {recorded.get('driver')!r}, а метаданные corecrm — "
        f"{declared[0]!r}.\n{BUMP}:\n{REGENERATE}"
    )


# ---------------------------------------------------------------------------
# PS13 — дайджест не зависит от процесса: множества по порядку, адреса — отказ (IN-D02)
# ---------------------------------------------------------------------------
#
# Ревью фазы 12, область D, план ``12.1-24``. Умолчания, конфигурация модели и значения
# перечислений печатались ``repr()``. ``repr`` множества из нескольких элементов зависит от
# ``PYTHONHASHSEED``, а объект без своего ``__repr__`` печатает адрес ``0x…``: PS1 мигал бы
# между прогонами, а генератор отказывал бы ``OVERWRITE_REFUSED`` случайно. Сегодня в
# поверхности только пустой ``frozenset()`` — дефект латентный, поэтому узлы — канарейки на
# синтетическом модуле, а дайджест ТЕКУЩЕЙ поверхности до и после правки сверен числом
# (SUMMARY плана).

#: Шесть имён: у двух зёрен хэша ниже порядок их ``repr`` разный (проверяется узлом).
SIX_SURFACES: Final = ("api", "agent", "mail", "call", "task", "deal")

#: Зёрна ``PYTHONHASHSEED``, при которых сырой ``repr`` обоих множеств различается
#: (замер на 3.13: ``{'agent', 'api'}`` / ``{'api', 'agent'}``). Узел сам проверяет это
#: предусловие — иначе канарейка ослепла бы при смене версии Python.
HASH_SEEDS: Final = ("1", "2")

#: Синтетический модуль: множество в каждом месте, где генератор печатал ``repr``.
SET_PROBE_MODULE: Final = """\
from __future__ import annotations

import dataclasses
import enum
from typing import ClassVar

from pydantic import BaseModel


class Meta:
    surfaces: ClassVar[frozenset[str]] = frozenset({"api", "agent"})
    six: ClassVar[frozenset[str]] = frozenset({SIX_NAMES})


@dataclasses.dataclass(frozen=True)
class Slot:
    kinds: frozenset[str] = frozenset({SIX_NAMES})


class Model(BaseModel):
    kinds: frozenset[str] = frozenset({SIX_NAMES})


class Kinds(enum.Enum):
    ALL = frozenset({SIX_NAMES})


def route(
    kinds: frozenset[str] = frozenset({SIX_NAMES}),
    names: tuple[set[str], ...] = ({SIX_NAMES},),
) -> None:
    return None


class _Plain:
    pass


class Opaque:
    marker: ClassVar[object] = _Plain()
"""

#: Символы модуля, форма которых несёт множество.
SET_SYMBOLS: Final = ("Meta", "Slot", "Model", "Kinds", "route")


def _set_probe(root: Path) -> Path:
    path = root / "set_probe.py"
    six = ", ".join(repr(name) for name in SIX_SURFACES)
    path.write_text(SET_PROBE_MODULE.replace("SIX_NAMES", six), encoding="utf-8")
    return path


def _shapes_under_seed(root: Path, seed: str) -> dict[str, Any]:
    """Формы символов пробы в ребёнке с ``PYTHONHASHSEED=seed`` и сырой ``repr`` предусловия."""
    import os
    import subprocess

    code = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location(\n"
        f"    'export_public_surface', {str(GENERATOR)!r})\n"
        "generator = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(generator)\n"
        "import set_probe\n"
        f"names = {SET_SYMBOLS!r}\n"
        "shapes = {name: generator.shape_of(getattr(set_probe, name)) for name in names}\n"
        "raw = [repr(set_probe.Meta.surfaces), repr(set_probe.Meta.six)]\n"
        "print(json.dumps({'shapes': shapes, 'raw': raw}, ensure_ascii=True, sort_keys=True))\n"
    )
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(root), str(BACKEND_ROOT), os.environ.get("PYTHONPATH", "")) if part
    )
    env.pop("CORECRM_DATABASE_URL", None)
    env.pop("TEST_DATABASE_URL", None)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return seen


def test_ps13_a_set_prints_one_text_under_any_hash_seed(tmp_path: Path) -> None:
    """PS13. Множество в умолчании атрибута, поля dataclass и pydantic, в значении перечисления
    и в умолчании параметра функции — один текст при двух ``PYTHONHASHSEED``.
    """
    _set_probe(tmp_path)
    first, second = (_shapes_under_seed(tmp_path, seed) for seed in HASH_SEEDS)
    for raw_first, raw_second in zip(first["raw"], second["raw"], strict=True):
        assert raw_first != raw_second, (
            f"зёрна {HASH_SEEDS} дают один порядок сырого repr ({raw_first}) — канарейка слепа; "
            "подберите зёрна заново"
        )
    for symbol in SET_SYMBOLS:
        assert first["shapes"][symbol] == second["shapes"][symbol], (
            f"форма {symbol} зависит от PYTHONHASHSEED:\n{first['shapes'][symbol]}\n"
            f"{second['shapes'][symbol]}"
        )
    sorted_six = "frozenset({" + ", ".join(repr(name) for name in sorted(SIX_SURFACES)) + "})"
    printed = json.dumps(first["shapes"], ensure_ascii=False)
    assert "frozenset({'agent', 'api'})" in printed, printed
    assert printed.count(sorted_six) == 5, (
        f"множество напечатано не по порядку хотя бы в одном из пяти мест: {printed}"
    )


def test_ps13_an_object_without_its_own_repr_is_refused(tmp_path: Path) -> None:
    """PS13. ``repr`` с адресом ``0x…`` — отказ генератора, а не дайджест, мигающий от процесса."""
    path = _set_probe(tmp_path)
    name = "_public_surface_set_probe"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        generator = _generator()
        try:
            shape = generator.shape_of(module.Opaque)
        except generator.SurfaceRefused as refused:
            assert "0x" in str(refused), str(refused)
        else:
            raise AssertionError(f"объект без своего __repr__ напечатан адресом: {shape}")
    finally:
        del sys.modules[name]


def test_ps13_an_empty_set_prints_as_before() -> None:
    """PS13, обратная сторона: пустое множество — сегодняшняя форма ``frozenset()``.

    Единственное множество текущей поверхности — пустой ``frozenset()``; его текст не
    сдвинулся, иначе правка генератора сдвинула бы записанный дайджест.
    """
    printed = json.dumps(_live_surface(), ensure_ascii=False)
    assert "frozenset()" in printed, "пустого frozenset() в поверхности больше нет — узел устарел"
    assert " at 0x" not in printed, "в поверхности адрес объекта"
