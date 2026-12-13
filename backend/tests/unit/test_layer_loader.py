"""Критерий 3 фазы 12 (PLAT-06): слой заказчика подхватывается или отказывает на старте.

Слой приходит точками входа (``entry_points``) — без правки скелета.

**Главный риск — не код загрузчика, а общий процесс pytest** (``12-PATTERNS.md``
«Главный риск»). ``COMMAND_REGISTRY``, ``bus._HANDLERS`` и роутер, собранный при
импорте ``api``, — глобальные объекты процесса. Образец слоя, зарегистрированный
здесь без снимка, перекрасил бы ``test_openapi_contract``, ``test_tool_schema_fixture``
и ``test_agent_action_labels`` в зависимости от порядка модулей. Поэтому:

* отказ старта проверяется ПОДПРОЦЕССОМ на настоящем ``.dist-info`` во временном
  каталоге: отказ на старте — это код выхода процесса и строка stderr, а не
  исключение внутри pytest;
* единственный узел, грузящий образец в этом процессе, — форма со снимком ОБОИХ
  словарей (``test_agent_shadow.canary_irreversible_command``) плюс реестров слоя,
  и сторож в конце модуля утверждает, что имён образца в реестре не осталось.

Узлы S1–S3 — места для подписей слоя в ``CommandMeta``, порт канонизатора и
сам образец (``tests/fixtures/sample_layer``); образец импортируется здесь только
модулем ``canonicalize.py``, который реестра не касается.

**Прибор подпроцесса.** Во временном каталоге — пакет модуля слоя и
``<дистрибутив>-<версия>.dist-info`` с ``METADATA``, ``entry_points.txt`` и ``RECORD``
(``RECORD`` нужен: по нему загрузчик перечисляет ВСЕ модули дистрибутива для запрета
импортов, а не только модуль точки входа). Ребёнок — интерпретатор проекта с
``PYTHONPATH=<каталог>``: ``importlib.metadata`` находит ``.dist-info`` на ``sys.path``
ровно так, как находит его в ``site-packages`` установки. ``PYTHONIOENCODING``
ПРИСВАИВАЕТСЯ (``D-12-01``), вывод читается ``encoding="utf-8"``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import subprocess
import sys
import typing
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.commands import load_all
from corecrm.app.commands.base import COMMAND_REGISTRY
from corecrm.app.layer import LAYER_TOOL_LIMIT

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
BACKEND_ROOT: Final = REPO_ROOT / "backend"

#: Образец слоя в дереве тестов — источник файлов пакета, который прибор кладёт
#: во временный каталог как установленный дистрибутив.
SAMPLE_DIR: Final = BACKEND_ROOT / "tests" / "fixtures" / "sample_layer"

#: Имя пакета образца в узлах со снимком (точка без дистрибутива).
SAMPLE_PACKAGE: Final = "tests.fixtures.sample_layer"

#: Имя дистрибутива и версия образца во временном каталоге.
DIST: Final = "sample-layer"
VERSION: Final = "0.1"

TOOLS: Final = "core_crm.tools"
CANONICALIZE: Final = "core_crm.identity_canonicalize"

#: Точки входа образца — ровно то, что объявил бы ``pyproject.toml`` слоя.
SAMPLE_POINTS: Final[Mapping[str, Mapping[str, str]]] = {
    TOOLS: {"sample": "sample_layer.tools"},
    CANONICALIZE: {"sample.phone_ru": "sample_layer.canonicalize:phone_ru"},
}

#: Строка отказа старта — последняя строка трейсбэка ребёнка.
REFUSAL: Final = "corecrm.app.layer.LayerContractError: "

#: Ребёнок, который делает ровно то, что делает старт процесса: собирает реестр.
LOAD_ALL: Final = "from corecrm.app.commands import load_all\nload_all()\n"

TIMEOUT_SECONDS: Final = 120


def test_command_meta_declares_layer_labels_and_the_skeleton_leaves_them_none() -> None:
    """S1. У ``CommandMeta`` есть места для подписей слоя; у каждой команды скелета они пусты.

    Подписи скелета живут в ``copy.ts`` под ``test_agent_action_labels.py``; подпись,
    объявленная командой скелета, была бы вторым домом того же слова.
    """
    from corecrm.app.commands.base import CommandMeta

    assert CommandMeta.action_label is None
    assert CommandMeta.feed_label is None

    declared = sorted(
        name
        for name, command in load_all().items()
        if command.Meta.action_label is not None or command.Meta.feed_label is not None
    )
    assert declared == [], (
        f"команды скелета объявили подписи слоя: {declared}. Подписи скелета живут в "
        "frontend/src/lib/copy.ts (AGENT_ACTIONS, FEED_TOOLS) под test_agent_action_labels"
    )


def test_the_canonicalizer_port_is_a_synchronous_protocol_in_all() -> None:
    """S2. ``IdentityCanonicalizer`` — синхронный ``Protocol`` ``(kind, value) -> str``.

    Имя стоит в ``__all__`` портов по алфавиту; довод синхронности — в докстроке порта.
    """
    from corecrm.app import ports
    from corecrm.app.ports import IdentityCanonicalizer

    assert typing.is_protocol(IdentityCanonicalizer)
    call = IdentityCanonicalizer.__call__
    assert not inspect.iscoroutinefunction(call), (
        "канонизация — чистое преобразование строки, не ввод-вывод: порт синхронный"
    )
    parameters = list(inspect.signature(call).parameters)
    assert parameters == ["self", "kind", "value"], parameters
    assert typing.get_type_hints(call) == {"kind": str, "value": str, "return": str}

    assert "IdentityCanonicalizer" in ports.__all__
    assert ports.__all__ == sorted(ports.__all__), "__all__ портов — по алфавиту"


def test_the_sample_canonicalizer_reduces_both_phone_spellings_to_one_key() -> None:
    """S3, телефон: две записи одного номера дают один ключ."""
    from tests.fixtures.sample_layer.canonicalize import phone_ru

    assert phone_ru("phone", "+7 (999) 123-45-67") == "79991234567"
    assert phone_ru("phone", "8 999 123 45 67") == "79991234567"
    assert phone_ru("phone", "999 123-45-67") == "79991234567"


def test_the_sample_canonicalizer_lowers_an_email() -> None:
    """S3, почта: ``strip().lower()`` — та же форма, что у трёх писателей скелета."""
    from tests.fixtures.sample_layer.canonicalize import phone_ru

    assert phone_ru("email", "  Ivan.Petrov@Example.TEST ") == "ivan.petrov@example.test"


def test_the_sample_canonicalizer_drops_the_at_sign_of_an_account_and_keeps_other_kinds() -> None:
    """S3, аккаунт мессенджера (``messenger/ingest.py``, вид ``account``) и прочие виды."""
    from tests.fixtures.sample_layer.canonicalize import phone_ru

    assert phone_ru("account", "@Ivan_Petrov") == "ivan_petrov"
    assert phone_ru("account", "ivan_petrov") == "ivan_petrov"
    assert phone_ru("other", "  As Written  ") == "  As Written  "


# ---------------------------------------------------------------------------
# Прибор: установленный слой во временном каталоге и ребёнок-интерпретатор
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Layer:
    """Дистрибутив слоя, каким его кладёт установщик: файлы пакета и ``.dist-info``."""

    files: Mapping[str, str]
    points: Mapping[str, Mapping[str, str]] = field(default_factory=lambda: dict(SAMPLE_POINTS))
    dist: str = DIST
    version: str = VERSION


def sample_files() -> dict[str, str]:
    """Файлы образца из дерева тестов — под именем пакета ``sample_layer``."""
    return {
        f"sample_layer/{path.name}": path.read_text(encoding="utf-8")
        for path in sorted(SAMPLE_DIR.glob("*.py"))
    }


def install(root: Path, layer: Layer) -> None:
    """Положить дистрибутив в ``root`` так, как его кладёт установщик: пакет + ``.dist-info``."""
    for relative, text in layer.files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    info = root / f"{layer.dist.replace('-', '_')}-{layer.version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {layer.dist}\nVersion: {layer.version}\n",
        encoding="utf-8",
        newline="\n",
    )
    sections = [
        f"[{group}]\n" + "".join(f"{name} = {value}\n" for name, value in names.items())
        for group, names in layer.points.items()
    ]
    (info / "entry_points.txt").write_text("\n".join(sections), encoding="utf-8", newline="\n")
    record = [f"{relative},," for relative in layer.files]
    record += [f"{info.name}/{name},," for name in ("METADATA", "entry_points.txt", "RECORD")]
    (info / "RECORD").write_text("\n".join(record) + "\n", encoding="utf-8", newline="\n")


def run_python(
    root: Path, code: str, *, path: tuple[Path, ...] = ()
) -> subprocess.CompletedProcess[str]:
    """Ребёнок ``python -c code``, видящий ``root`` (и ``path``) на ``sys.path``."""
    return run_child(root, ["-c", code], path=path)


def run_child(
    root: Path, argv: list[str], *, path: tuple[Path, ...] = (), cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Ребёнок-интерпретатор проекта, видящий ``root`` на ``sys.path``.

    ``PYTHONIOENCODING`` ПРИСВАИВАЕТСЯ, а не ``setdefault`` (``D-12-01``): под
    ``PYTHONIOENCODING=cp1251`` оператора ребёнок писал бы cp1251, а читался бы
    ``utf-8``. Это правка ЧТЕНИЯ в тесте, не поведения продукта. Базы ребёнку не
    нужны: ``CORECRM_DATABASE_URL`` и ``TEST_DATABASE_URL`` снимаются, чтобы
    ``corecrm version`` и гейты в ребёнке не ходили в базу разработки.
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (str(root), *(str(item) for item in path), os.environ.get("PYTHONPATH", ""))
        if part
    )
    env.pop("CORECRM_DATABASE_URL", None)
    env.pop("TEST_DATABASE_URL", None)
    return subprocess.run(
        [sys.executable, *argv],
        cwd=cwd or root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )


def started_with(root: Path, layer: Layer) -> subprocess.CompletedProcess[str]:
    """Поставить слой и стартовать процесс так, как стартует любой процесс скелета."""
    install(root, layer)
    return run_python(root, LOAD_ALL)


def refusal_of(result: subprocess.CompletedProcess[str]) -> str:
    """Строка отказа старта. Ненулевой код И строка ``LayerContractError`` — оба обязательны.

    Строка обязана пережить консоль оператора cp1251 (P12-21): отказ, который на
    русской Windows печатается escape-последовательностями, читают невнимательно.
    """
    assert result.returncode != 0, (
        f"процесс поднялся со сломанным слоем: код {result.returncode}\n"
        f"stderr:\n{result.stderr[-2000:]}"
    )
    lines = [line for line in result.stderr.splitlines() if line.startswith(REFUSAL)]
    assert lines, f"отказ не назван строкой {REFUSAL!r}:\n{result.stderr[-3000:]}"
    refusal = lines[-1][len(REFUSAL) :]
    refusal.encode("cp1251")
    return refusal


def layer_with(*commands: str, extra: Mapping[str, str] | None = None) -> Layer:
    """Слой с модулем ``sample_layer/tools.py`` из перечисленных команд и одной точкой."""
    files = {"sample_layer/__init__.py": "", "sample_layer/tools.py": HEADER + "".join(commands)}
    files.update(extra or {})
    return Layer(files=files, points={TOOLS: {"sample": "sample_layer.tools"}})


#: Шапка модуля команд слоя — то, что импортирует настоящий инструмент слоя.
HEADER: Final = (
    "from __future__ import annotations\n\n"
    "from typing import Any, Union\n"
    "from uuid import UUID\n\n"
    "from pydantic import Field\n\n"
    "from corecrm.app.bus import CommandContext, handles\n"
    "from corecrm.app.commands.base import (\n"
    "    Command,\n    CommandMeta,\n    FeedFacts,\n    Reversibility,\n    Subject,\n"
    "    register,\n)\n"
)


def command(
    name: str,
    *,
    capability: str = "sample:check",
    reversibility: str = "REVERSIBLE",
    surfaces: tuple[str, ...] = ("agent", "api"),
    action: str | None = "Проверить порог",
    feed: str | None = "проверка порога",
    fields: tuple[str, ...] = ("client_id: UUID",),
) -> str:
    """Текст одной команды слоя с обработчиком. Нарушение называется аргументом."""
    cls = "Tool" + "".join(part.title() for part in re.split(r"[._]", name))
    meta = [
        f"name = {name!r}",
        f"surfaces = frozenset({list(surfaces)!r})",
        f"capability = {capability!r}",
        'subject = Subject("client", "client_id")',
        f"reversibility = Reversibility.{reversibility}",
        "authorize = None",
    ]
    if action is not None:
        meta.append(f"action_label = {action!r}")
    if feed is not None:
        meta.append(f"feed_label = {feed!r}")
    body = "\n".join(f"    {line}" for line in fields)
    declared = "\n".join(f"        {line}" for line in meta)
    return (
        f"\n\n@register\nclass {cls}(Command):\n"
        f'    """Образец команды слоя."""\n\n{body}\n\n'
        f"    class Meta(CommandMeta):\n{declared}\n\n\n"
        f"@handles({cls})\n"
        f"async def _run_{cls.lower()}(command: Any, ctx: CommandContext) -> FeedFacts:\n"
        '    await ctx.uow.execute("select 1")\n'
        '    return FeedFacts(title="образец")\n'
    )


# ---------------------------------------------------------------------------
# L1 — норма: образец как дистрибутив
# ---------------------------------------------------------------------------


def test_l1_the_installed_sample_is_picked_up_once_with_its_origin(tmp_path: Path) -> None:
    """L1. Установленный образец подхватывается; повторный ``load_all()`` не регистрирует заново.

    Происхождение команды — имя и версия ДИСТРИБУТИВА; по нему гейты скелета
    отличают свои команды от команд слоя (UI-SPEC P12-19, «по происхождению»).
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_python(
        tmp_path,
        "import json\n"
        "from corecrm.app import layer\n"
        "from corecrm.app.commands import load_all\n"
        "first = len(load_all())\n"
        "second = len(load_all())\n"
        "print(json.dumps({\n"
        "    'origin': {name: list(where) for name, where in layer.LAYER_ORIGIN.items()},\n"
        "    'first': first,\n"
        "    'second': second,\n"
        "    'canonicalizers': sorted(layer.CANONICALIZERS),\n"
        "    'key': layer.CANONICALIZERS['sample.phone_ru']('phone', '8 999 123 45 67'),\n"
        "}))\n",
    )
    assert result.returncode == 0, result.stderr[-3000:]
    loaded = json.loads(result.stdout.strip().splitlines()[-1])
    assert loaded["origin"] == {"sample.check_limit": [DIST, VERSION]}
    assert loaded["first"] == loaded["second"], "повторный load_all() изменил реестр"
    assert loaded["canonicalizers"] == ["sample.phone_ru"]
    assert loaded["key"] == "79991234567"


# ---------------------------------------------------------------------------
# L2–L14, L17, L18 — отказы старта, каждый своим узлом
# ---------------------------------------------------------------------------


def test_l2_points_of_two_distributions_refuse_the_start(tmp_path: Path) -> None:
    """L2. Точки входа двух дистрибутивов — отказ: в установке не больше одного слоя (A4)."""
    install(tmp_path, Layer(files=sample_files()))
    install(
        tmp_path,
        Layer(
            files={"other_layer/__init__.py": "", "other_layer/tools.py": HEADER},
            points={TOOLS: {"other": "other_layer.tools"}},
            dist="other-layer",
        ),
    )
    refusal = refusal_of(run_python(tmp_path, LOAD_ALL))
    assert "other-layer" in refusal and DIST in refusal, refusal
    assert "ровно один слой" in refusal, refusal


def test_l3_a_tool_without_an_action_label_refuses_the_start(tmp_path: Path) -> None:
    """L3. Команда слоя без подписи действия не регистрируется (UI-SPEC P12-19)."""
    refusal = refusal_of(started_with(tmp_path, layer_with(command("sample.check", action=None))))
    assert "sample.check" in refusal and "Meta.action_label" in refusal, refusal


def test_l4_a_tool_without_a_feed_label_refuses_the_start(tmp_path: Path) -> None:
    """L4. Команда слоя без подписи строки ленты не регистрируется (UI-SPEC P12-19)."""
    refusal = refusal_of(started_with(tmp_path, layer_with(command("sample.check", feed=None))))
    assert "sample.check" in refusal and "Meta.feed_label" in refusal, refusal


@pytest.mark.parametrize(
    ("first", "second", "attribute"),
    [
        (("Проверить порог", "проверка порога"), ("Проверить порог", "сверка"), "action_label"),
        (("Проверить порог", "проверка порога"), ("Сверить", "проверка порога"), "feed_label"),
        (("Проверить порог", "проверка"), ("проверить  ПОРОГ", "сверка"), "action_label"),
    ],
    ids=["action", "feed", "case-and-spaces"],
)
def test_l4b_two_tools_with_one_label_refuse_the_start(
    tmp_path: Path, first: tuple[str, str], second: tuple[str, str], attribute: str
) -> None:
    """L4b (WR-F02). Два инструмента слоя с одной подписью — отказ, строка называет оба.

    Подпись — единственное имя инструмента на экране политики агента (UI-SPEC P12-19):
    две одинаковые строки с двумя группами порогов администратор не различит, и «Делает
    сам» достался бы не тому инструменту. Регистр и пробелы различием не считаются.
    """
    layer = layer_with(
        command("sample.check", action=first[0], feed=first[1]),
        command("sample.verify", action=second[0], feed=second[1]),
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "sample.verify" in refusal, refusal
    assert f"Meta.{attribute}" in refusal, refusal


def test_l5_an_irreversible_agent_tool_refuses_the_start(tmp_path: Path) -> None:
    """L5. Необратимый инструмент агента — отказ загрузки (решение владельца)."""
    layer = layer_with(command("sample.check", reversibility="IRREVERSIBLE"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "irreversible" in refusal, refusal


def test_l6_a_compensatable_agent_tool_without_a_compensation_refuses_the_start(
    tmp_path: Path,
) -> None:
    """L6. ``compensatable`` без ``@compensates`` необратим фактически — то же правило."""
    layer = layer_with(command("sample.check", reversibility="COMPENSATABLE"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "unrecoverable_commands" in refusal, refusal


def test_l7_a_union_in_the_tool_schema_refuses_the_start(tmp_path: Path) -> None:
    """L7. Союз в схеме инструмента роняет весь блок у включивших — отказ на старте."""
    layer = layer_with(
        command("sample.check", fields=("client_id: UUID", "value: Union[int, str]"))
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "anyOf" in refusal, refusal


def test_l8_a_pcre_shortcut_in_the_tool_schema_refuses_the_start(tmp_path: Path) -> None:
    """L8. PCRE-шорткат в ``pattern`` выбрасывается трансляцией в GBNF молча — отказ."""
    layer = layer_with(
        command(
            "sample.check",
            fields=("client_id: UUID", 'code: str = Field(pattern=r"^\\d+$")'),
        )
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "PCRE" in refusal and "\\d" in refusal, refusal


def test_l9_one_tool_over_the_limit_refuses_the_start(tmp_path: Path) -> None:
    """L9. Предел + 1 инструментов агента — отказ на старте (B4).

    Число берётся у ``LAYER_TOOL_LIMIT``, а не литералом: план ``12.2-07`` сдвинул предел
    13 → 12, и прежний литерал «четырнадцать» перестал быть краем — узел оставался зелёным,
    утверждая «13 в отказе» только потому, что 13 стоит в имени ``sample.tool_13``.
    """
    over = LAYER_TOOL_LIMIT + 1
    # Подписи у каждого свои: одна на всех — отказ раньше предела (L4b, WR-F02).
    tools = [
        command(
            f"sample.tool_{index:02d}",
            action=f"Проверить порог {index}",
            feed=f"проверка порога {index}",
        )
        for index in range(1, over + 1)
    ]
    refusal = refusal_of(started_with(tmp_path, layer_with(*tools)))
    assert f"{over} инструментов агента" in refusal, refusal
    assert f"при пределе {LAYER_TOOL_LIMIT}" in refusal, refusal
    assert f"sample.tool_{over:02d}" in refusal, refusal


def test_l10_a_tool_in_a_skeleton_namespace_refuses_the_start(tmp_path: Path) -> None:
    """L10. Имя ``client.*`` — пространство скелета: слой его не дополняет и не подменяет."""
    refusal = refusal_of(started_with(tmp_path, layer_with(command("client.sample_x"))))
    assert "client.sample_x" in refusal and "«client»" in refusal, refusal


def test_l11_two_namespaces_in_one_layer_refuse_the_start(tmp_path: Path) -> None:
    """L11. Два разных префикса у одного слоя — отказ: пространство имён у слоя одно."""
    layer = layer_with(command("sample.check"), command("other.check", capability="other:check"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample" in refusal and "other" in refusal and "одно пространство" in refusal, refusal


def test_l12_a_layer_module_importing_the_driver_refuses_the_start(tmp_path: Path) -> None:
    """L12. ``import psycopg`` в модуле слоя, который точка входа НЕ импортирует, — отказ.

    Ловит только скан ``dist.files``: модуль ``storage.py`` никто не импортирует,
    значит в ``sys.modules`` его нет, и скан одного модуля точки входа его не увидел бы.
    """
    layer = layer_with(
        command("sample.check"),
        extra={"sample_layer/storage.py": '"""Своё соединение."""\n\nimport psycopg\n'},
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample_layer/storage.py:3" in refusal and "psycopg" in refusal, refusal


def test_l13_a_name_taken_by_the_skeleton_refuses_the_start(tmp_path: Path) -> None:
    """L13. Имя, занятое скелетом, — ``register`` отказывает «Имя команды … уже занято»."""
    result = started_with(tmp_path, layer_with(command("client.create")))
    refusal = refusal_of(result)
    assert "sample" in refusal, refusal
    assert "Имя команды 'client.create' уже занято" in result.stderr, result.stderr[-3000:]


def test_l14_a_canonicalizer_that_is_not_callable_refuses_the_start(tmp_path: Path) -> None:
    """L14. Реализация ``identity.canonicalize``, которую нельзя вызвать, — отказ."""
    layer = Layer(
        files={
            "sample_layer/__init__.py": "",
            "sample_layer/canonicalize.py": 'PHONE_RU = "не функция"\n',
        },
        points={CANONICALIZE: {"sample.phone_ru": "sample_layer.canonicalize:PHONE_RU"}},
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.phone_ru" in refusal and "IdentityCanonicalizer" in refusal, refusal


def test_l17_a_tool_borrowing_a_skeleton_capability_refuses_the_start(tmp_path: Path) -> None:
    """L17. Право скелета ``client:create`` у инструмента слоя — отказ (T-12-11-06).

    Иначе включение слоя тенанту отперло бы агенту команды скелета, уже стоящие в
    блоке инструментов, чей единственный замок — право.
    """
    layer = layer_with(command("sample.check", capability="client:create"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "client:create" in refusal, refusal
    assert "«sample:" in refusal, refusal


def test_l17b_an_own_prefix_that_equals_a_skeleton_capability_refuses_the_start(
    tmp_path: Path,
) -> None:
    """L17b. Пространство ``note`` командам скелета не занято, но право ``note:create`` — скелета.

    Проба второй половины правила: префикс свой, а право совпадает с правом роли
    скелета (``DEFAULT_ROLES``). Без неё слой, назвавший себя по объекту права
    скелета, отпер бы его агенту.
    """
    layer = layer_with(command("note.check", capability="note:create"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "note.check" in refusal and "note:create" in refusal, refusal
    assert "правом скелета" in refusal, refusal


def test_l18_a_capability_of_another_namespace_refuses_the_start(tmp_path: Path) -> None:
    """L18. Право ``other:check`` при пространстве ``sample`` — отказ."""
    layer = layer_with(command("sample.check", capability="other:check"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "other:check" in refusal, refusal


# ---------------------------------------------------------------------------
# L21–L24 — импорт скелета вне Python-API слоя (D-12-29)
# ---------------------------------------------------------------------------

#: Дом списка, который строка отказа обязана назвать: автор слоя ищет его по имени.
LAYER_API_HOME: Final = "corecrm.app.layer.LAYER_API"


def test_l21_a_skeleton_name_outside_the_layer_api_refuses_the_start(tmp_path: Path) -> None:
    """L21. ``from corecrm.app.bus import CommandBus`` в модуле, не импортируемом точкой, — отказ.

    Имя вне списка скелет меняет без смены серии: слой сломался бы на обновлении, которое
    его пин принимает молча. Модуль ``helpers.py`` никто не импортирует, поэтому его видит
    только скан ``dist.files`` — тот же обход, что у запрещённых импортов (L12).
    """
    layer = layer_with(
        command("sample.check"),
        extra={
            "sample_layer/helpers.py": '"""Помощник."""\n\nfrom corecrm.app.bus import CommandBus\n'
        },
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample_layer/helpers.py:3" in refusal, refusal
    assert "corecrm.app.bus.CommandBus" in refusal, refusal
    assert LAYER_API_HOME in refusal and "public_surface.json" in refusal, refusal


@pytest.mark.parametrize(
    ("statement", "shown"),
    [
        ("import corecrm.app.bus", "модуль corecrm.app.bus целиком"),
        ("from corecrm.app import bus", "corecrm.app.bus"),
        ("from corecrm.app.bus import *", "corecrm.app.bus (*)"),
    ],
    ids=["whole-module", "module-as-name", "star"],
)
def test_l22_a_whole_skeleton_module_or_a_star_refuses_the_start(
    tmp_path: Path, statement: str, shown: str
) -> None:
    """L22. Модуль скелета целиком или ``*`` — отказ: список открывает ИМЕНА, а не модули.

    Модуль целиком отдал бы слою каждое имя модуля, в том числе те, что скелет меняет
    без смены серии; ``*`` — то же самое без записи в тексте слоя.
    """
    layer = layer_with(
        command("sample.check"),
        extra={"sample_layer/helpers.py": f'"""Помощник."""\n\n{statement}\n'},
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample_layer/helpers.py:3" in refusal, refusal
    assert shown in refusal and LAYER_API_HOME in refusal, refusal


def test_l23_a_listed_name_by_its_re_export_path_refuses_and_names_its_home(
    tmp_path: Path,
) -> None:
    """L23. ``from corecrm.app.commands import Command`` — путь реэкспорта: отказ с домом имени.

    Одна запись списка — один путь импорта: реэкспорт пакета команд скелет вправе убрать,
    а имя по своему дому остаётся обещанным. Строка отказа говорит, откуда его брать.
    """
    layer = layer_with(
        command("sample.check"),
        extra={
            "sample_layer/helpers.py": (
                '"""Помощник."""\n\nfrom corecrm.app.commands import Command\n'
            )
        },
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample_layer/helpers.py:3" in refusal, refusal
    assert "corecrm.app.commands.Command" in refusal, refusal
    assert "импортируйте из corecrm.app.commands.base" in refusal, refusal


def test_l24_a_forbidden_import_is_refused_first_by_its_own_line(tmp_path: Path) -> None:
    """L24. ``import corecrm.adapters.db.uow`` — отказ строкой ЗАПРЕЩЁННОГО, а не строкой списка.

    Порядок проверок — часть контракта: «у слоя нет своего соединения» говорит автору
    больше, чем «имени нет в списке», поэтому запрещённые импорты проверяются первыми.
    """
    layer = layer_with(
        command("sample.check"),
        extra={"sample_layer/helpers.py": '"""Помощник."""\n\nimport corecrm.adapters.db.uow\n'},
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample_layer/helpers.py:3" in refusal and "corecrm.adapters" in refusal, refusal
    assert "у слоя нет своего соединения" in refusal, refusal
    assert LAYER_API_HOME not in refusal, refusal


# ---------------------------------------------------------------------------
# L25–L27 — команда, зарегистрированная при загрузке ЛЮБОЙ точки, — команда слоя (CR-B01)
# ---------------------------------------------------------------------------

#: Реализация точки ``identity.canonicalize`` образца — без импортов.
CANONICALIZER_SOURCE: Final = "def phone_ru(kind: str, value: str) -> str:\n    return value\n"

#: Импорт модуля команд из другого модуля пакета — «общий помощник» (форма находки CR-B01).
IMPORTS_TOOLS: Final = "from sample_layer import tools  # noqa: F401\n\n\n"

#: Три раскладки, в которых модуль команд грузится ВНЕ точки ``core_crm.tools``: точки
#: группы ``core_crm.identity_canonicalize`` по ключу сортировки идут раньше.
CROSS_GROUP_LAYOUTS: Final = (
    "canonicalizer-imports-tools",
    "package-imports-tools",
    "command-in-canonicalizer",
)


def cross_group_layer(layout: str, *commands: str) -> Layer:
    """Слой, чей модуль команд импортируется при загрузке точки канонизатора."""
    tools = HEADER + "".join(commands)
    both = {
        TOOLS: {"sample": "sample_layer.tools"},
        CANONICALIZE: {"sample.phone_ru": "sample_layer.canonicalize:phone_ru"},
    }
    if layout == "canonicalizer-imports-tools":
        files = {
            "sample_layer/__init__.py": "",
            "sample_layer/tools.py": tools,
            "sample_layer/canonicalize.py": IMPORTS_TOOLS + CANONICALIZER_SOURCE,
        }
        return Layer(files=files, points=both)
    if layout == "package-imports-tools":
        files = {
            "sample_layer/__init__.py": IMPORTS_TOOLS,
            "sample_layer/tools.py": tools,
            "sample_layer/canonicalize.py": CANONICALIZER_SOURCE,
        }
        return Layer(files=files, points=both)
    files = {
        "sample_layer/__init__.py": "",
        "sample_layer/canonicalize.py": tools + "\n\n" + CANONICALIZER_SOURCE,
    }
    return Layer(files=files, points={CANONICALIZE: both[CANONICALIZE]})


@pytest.mark.parametrize("layout", CROSS_GROUP_LAYOUTS)
def test_l25_a_command_loaded_by_a_canonicalizer_point_passes_every_check(
    tmp_path: Path, layout: str
) -> None:
    """L25 (CR-B01). Команда, зарегистрированная при импорте точки канонизатора, — проверяется.

    Ключ сортировки точек — ``(группа, имя, значение)``, и ``core_crm.identity_canonicalize``
    идёт раньше ``core_crm.tools``. Атрибуция «по точке» видела бы пустую разницу реестра у
    точки инструментов, и команда, объявившая право скелета ``client:create``, прошла бы
    мимо всех проверок загрузчика — в каждый блок тенанта как команда СКЕЛЕТА.
    """
    layer = cross_group_layer(layout, command("sample.check", capability="client:create"))
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "sample.check" in refusal and "client:create" in refusal, refusal


def test_l26_a_command_loaded_by_a_canonicalizer_point_is_a_layer_command(
    tmp_path: Path,
) -> None:
    """L26 (CR-B01). Годная команда, пришедшая с точкой канонизатора, — команда СЛОЯ.

    По происхождению: дистрибутив и версия, инструмент слоя (включается по тенанту), в блоке
    скелета её нет. Без атрибуции «по всей загрузке» происхождения у неё не было бы, и она
    стояла бы в блоке КАЖДОГО тенанта, не включаемая и не выключаемая (A4).
    """
    install(tmp_path, cross_group_layer("canonicalizer-imports-tools", command("sample.check")))
    result = run_python(
        tmp_path,
        "import json\n"
        "from corecrm.app.commands import load_all\n"
        "from corecrm.app.layer import layer_registry, layer_tools\n"
        "from corecrm.app.tool_registry import skeleton_model_facing_commands\n"
        "load_all()\n"
        "print(json.dumps({\n"
        "    'origin': {k: list(v) for k, v in layer_registry().origin.items()},\n"
        "    'tools': list(layer_tools()),\n"
        "    'skeleton': 'sample.check' in {n for n, _ in skeleton_model_facing_commands()},\n"
        "}))\n",
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["origin"] == {"sample.check": [DIST, VERSION]}, seen
    assert seen["tools"] == ["sample.check"], seen
    assert seen["skeleton"] is False, seen


def test_l27_the_reviewers_layout_refuses_the_start(tmp_path: Path) -> None:
    """L27 (CR-B01, раскладка ревью дословно). ``canon.py`` импортирует ``tools.py``.

    Команда ``client.wipe_everything`` — пространство скелета, право скелета, без подписей,
    необратимая — до правки поднимала процесс без отказа и вставала в блок каждого тенанта.
    """
    wipe = (
        "from __future__ import annotations\n"
        "from typing import Any\n"
        "from uuid import UUID\n"
        "from corecrm.app.bus import CommandContext, handles\n"
        "from corecrm.app.commands.base import (\n"
        "    Command, CommandMeta, FeedFacts, Reversibility, Subject, register,\n"
        ")\n\n\n"
        "@register\n"
        "class Wipe(Command):\n"
        '    """probe"""\n\n'
        "    client_id: UUID\n\n"
        "    class Meta(CommandMeta):\n"
        '        name = "client.wipe_everything"\n'
        '        surfaces = frozenset(["agent", "api"])\n'
        '        capability = "client:create"\n'
        '        subject = Subject("client", "client_id")\n'
        "        reversibility = Reversibility.IRREVERSIBLE\n"
        "        authorize = None\n\n\n"
        "@handles(Wipe)\n"
        "async def _run(command: Any, ctx: CommandContext) -> FeedFacts:\n"
        '    return FeedFacts(title="x")\n'
    )
    layer = Layer(
        files={
            "xlayer/__init__.py": "",
            "xlayer/tools.py": wipe,
            "xlayer/canon.py": (
                "from xlayer import tools  # noqa: F401  shared helper import\n\n\n"
                "def phone(kind: str, value: str) -> str:\n    return value\n"
            ),
        },
        points={TOOLS: {"x": "xlayer.tools"}, CANONICALIZE: {"x.phone": "xlayer.canon:phone"}},
        dist="xlayer",
    )
    refusal = refusal_of(started_with(tmp_path, layer))
    assert "client.wipe_everything" in refusal, refusal


# ---------------------------------------------------------------------------
# Дерево разработки, L20 — единственный вход читателей в свежем процессе
# ---------------------------------------------------------------------------


def test_the_development_tree_has_no_layer() -> None:
    """В дереве разработки точек входа слоя нет, и реестры слоя после ``load_all()`` пусты."""
    from importlib.metadata import entry_points

    from corecrm.app import layer

    assert list(entry_points(group=TOOLS)) == []
    assert list(entry_points(group=CANONICALIZE)) == []
    load_all()
    assert layer.LAYER_ORIGIN == {}
    assert layer.CANONICALIZERS == {}
    assert layer.layer_identity() is None


def test_l20_a_fresh_process_sees_the_layer_through_the_single_entry_once(tmp_path: Path) -> None:
    """L20. Процесс, никогда не звавший ``load_all()``, видит слой через ``layer_registry()``.

    Ровно так живут ``_agent_serve`` до первого хода, ``corecrm ingest`` и ``tenant
    configure``: шину они не трогают, а реестры слоя им нужны. Второй вызов
    ``load_all()`` не зовёт: подмена записывающей обёрткой считает ВНЕШНИЕ вызовы
    (вложенные — проверки загрузчика, зовущие реестр всей установки, — не в счёт).

    ПЕРВЫМ ребёнок трогает не ``layer_registry()``, а читателей поверх него —
    ``tool_labels_catalog()`` и ``layer_identity()``. Читатель внутри ``app/layer.py``,
    взявший словарь мимо входа, гейту L19 не виден по построению (модуль слоя — дом
    имён), и ловит его только свежий процесс.
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_python(
        tmp_path,
        "import json\n"
        "import corecrm.app.commands as commands\n"
        "real = commands.load_all\n"
        "state = {'depth': 0, 'outer': 0}\n"
        "def recording():\n"
        "    if state['depth'] == 0:\n"
        "        state['outer'] += 1\n"
        "    state['depth'] += 1\n"
        "    try:\n"
        "        return real()\n"
        "    finally:\n"
        "        state['depth'] -= 1\n"
        "commands.load_all = recording\n"
        "from corecrm.app.layer import layer_identity, layer_registry, tool_labels_catalog\n"
        "labels = tool_labels_catalog()\n"
        "identity = layer_identity()\n"
        "first = layer_registry()\n"
        "second = layer_registry()\n"
        "print(json.dumps({\n"
        "    'labels': labels,\n"
        "    'named': None if identity is None else [identity.name, identity.version],\n"
        "    'origin': sorted(first.origin),\n"
        "    'canonicalizers': sorted(first.canonicalizers),\n"
        "    'identity': None if first.identity is None\n"
        "    else [first.identity.name, first.identity.version],\n"
        "    'same': first is second,\n"
        "    'outer': state['outer'],\n"
        "}))\n",
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["labels"] == {
        "sample.check_limit": {"action": "Проверить лимит клиента", "feed": "проверка лимита"}
    }, f"каталог подписей, тронутый ПЕРВЫМ, не увидел слоя: {seen}"
    assert seen["named"] == [DIST, VERSION], seen
    assert seen["origin"] == ["sample.check_limit"], seen
    assert seen["canonicalizers"] == ["sample.phone_ru"], seen
    assert seen["identity"] == [DIST, VERSION], seen
    assert seen["outer"] == 1, f"load_all() позван {seen['outer']} раз за четыре чтения: {seen}"
    assert seen["same"], "второе чтение собрало реестр заново, а не взяло запомненный"


# ---------------------------------------------------------------------------
# G1–G3 — гейты скелета по происхождению и `corecrm version` (задача 3)
# ---------------------------------------------------------------------------


def test_g1_the_skeleton_labels_gate_stays_green_with_a_layer_installed(tmp_path: Path) -> None:
    """G1. Гейт подписей скелета сверяет ``copy.ts`` только с командами СКЕЛЕТА.

    В сборке заказчика рядом стоит слой, и его инструмент виден
    ``model_facing_commands()`` (вся установка). Подписи слоя в ``copy.ts`` нет и быть не
    может — имя заказчика в скелете есть падающий тест, — поэтому гейт, читающий всю
    установку, покраснел бы в сборке заказчика на верном коде. Различие — по
    происхождению (UI-SPEC P12-19), не по списку имён.
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_python(
        tmp_path,
        "import json\n"
        "from corecrm.app.tool_registry import model_facing_commands\n"
        "from tests.boundary.test_agent_action_labels import COPY_TS, object_keys,"
        " registry_commands\n"
        "labels = object_keys(COPY_TS.read_text(encoding='utf-8'), 'AGENT_ACTIONS')\n"
        "skeleton = registry_commands()\n"
        "whole = {name for name, _ in model_facing_commands()}\n"
        "print(json.dumps({\n"
        "    'missing': sorted(skeleton - labels),\n"
        "    'extra': sorted(labels - skeleton),\n"
        "    'in_whole': 'sample.check_limit' in whole,\n"
        "    'in_skeleton': 'sample.check_limit' in skeleton,\n"
        "}))\n",
        path=(BACKEND_ROOT,),
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["in_whole"], f"образец не загрузился — узел ничего не доказывает: {seen}"
    assert not seen["in_skeleton"], f"гейт скелета видит команду слоя: {seen}"
    assert seen["missing"] == [] and seen["extra"] == [], seen


#: Гейты словарей подписей скелета: ``copy.ts`` против команд скелета. Оба модуля
#: обязаны быть зелёными в процессе с установленным слоем (must-have плана 12-11).
LABEL_GATES: Final = (
    "tests/boundary/test_agent_action_labels.py",
    "tests/boundary/test_agent_surface_copy.py",
)


def test_g1_both_skeleton_label_gates_pass_whole_with_a_layer_installed(tmp_path: Path) -> None:
    """G1, целиком: оба модуля гейтов подписей скелета зелены в pytest-ребёнке со слоем.

    Замер плана ``12-11`` до правки: с образцом слоя в процессе краснели узел
    ``AGENT_ACTIONS`` и ЧЕТЫРЕ узла ``test_agent_surface_copy.py`` (подпись первой кнопки,
    строки политики, дефолтный набор, ``FEED_TOOLS``) — все они читали всю установку.
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_child(
        tmp_path,
        ["-m", "pytest", *LABEL_GATES, "-q", "-p", "no:cacheprovider", "-p", "no:randomly"],
        cwd=BACKEND_ROOT,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-4000:]
    assert " passed" in result.stdout and "failed" not in result.stdout, result.stdout[-2000:]


#: Гейт полноты прав скелета (``D-12-16``, план ``12-14``): право команды слоя людям — строки
#: ``app.role_capability`` (по умолчанию нет), агенту — конфигурация тенанта, а не роль.
CAPABILITY_GATE: Final = "tests/boundary/test_capability_completeness.py"


def test_g4_the_capability_completeness_gate_passes_whole_with_a_layer_installed(
    tmp_path: Path,
) -> None:
    """G4 (``D-12-16``): гейт полноты прав зелен в pytest-ребёнке с установленным слоем.

    Замер ``12-11``: со слоем в процессе краснел ``test_every_required_capability_is_granted
    _to_some_role`` — ``sample:check`` не выдано ни одной роли ``DEFAULT_ROLES``, и это верно
    по построению. Право инструмента слоя агенту выдаёт включение по тенанту
    (``agent_capabilities_for``), а не роль; гейт скелета различает команды по
    ПРОИСХОЖДЕНИЮ, как блок инструментов.
    """
    install(tmp_path, Layer(files=sample_files()))
    result = run_child(
        tmp_path,
        ["-m", "pytest", CAPABILITY_GATE, "-q", "-p", "no:cacheprovider", "-p", "no:randomly"],
        cwd=BACKEND_ROOT,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-4000:]
    assert " passed" in result.stdout and "failed" not in result.stdout, result.stdout[-2000:]


#: Гейт контракта OpenAPI скелета (``D-12-16``, половина ``12-18``): закоммиченный
#: ``openapi.json`` описывает СКЕЛЕТ — из него строятся типы браузера, — а маршрут api-команды
#: слоя (``POST /api/commands/sample.check_limit``) и её схема в документ сборки заказчика
#: монтируются по построению.
OPENAPI_GATE: Final = "tests/boundary/test_openapi_contract.py"


def test_g5_the_committed_openapi_gate_passes_whole_with_a_layer_installed(
    tmp_path: Path,
) -> None:
    """G5 (``D-12-16``): гейт контракта OpenAPI зелен целиком в pytest-ребёнке со слоем.

    Замер ``12-11``: со слоем в процессе краснел
    ``test_the_committed_openapi_document_matches_the_application`` — у ``sample.check_limit``
    поверхность ``api``, и документ приложения несёт её маршрут и схему тела. Сборка заказчика
    краснила бы контракт, которого не меняла. Гейт сверяет файл с документом приложения МИНУС
    маршруты команд слоя и схемы, достижимые только из них (по ``layer_registry().origin``), —
    тот же вычет по происхождению, что у G4.
    """
    install(tmp_path, Layer(files=sample_files()))
    mounted = run_python(
        tmp_path,
        "from corecrm.api.app import create_app\n"
        "print('/api/commands/sample.check_limit' in create_app().openapi()['paths'])\n",
    )
    assert mounted.returncode == 0, mounted.stderr[-3000:]
    assert mounted.stdout.strip().splitlines()[-1] == "True", (
        f"маршрут команды слоя не смонтирован — узел ничего не доказывает: {mounted.stdout[-500:]}"
    )
    result = run_child(
        tmp_path,
        ["-m", "pytest", OPENAPI_GATE, "-q", "-p", "no:cacheprovider", "-p", "no:randomly"],
        cwd=BACKEND_ROOT,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-4000:]
    assert " passed" in result.stdout and "failed" not in result.stdout, result.stdout[-2000:]


def test_g2_the_worker_fixture_does_not_move_with_a_layer_installed(tmp_path: Path) -> None:
    """G2. Генератор фикстуры воркера в процессе со слоем отдаёт закоммиченную фикстуру.

    Фикстура — блок СКЕЛЕТА; сборка заказчика со слоем обязана выдать её байт-в-байт,
    иначе ``test_tool_schema_fixture`` покраснел бы у заказчика, а воркер получил бы
    чужой инструмент в своём дереве тестов.
    """
    install(tmp_path, Layer(files=sample_files()))
    script = BACKEND_ROOT / "scripts" / "export_tool_schemas.py"
    result = run_python(
        tmp_path,
        "import importlib.util, json\n"
        "from corecrm.app.tool_registry import model_facing_commands\n"
        f"spec = importlib.util.spec_from_file_location('export_tool_schemas', {str(script)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "payload = module.build_fixture_payload()\n"
        "committed = json.loads(module.FIXTURE.read_text(encoding='utf-8'))\n"
        "print(json.dumps({\n"
        "    'equal': payload == committed,\n"
        "    'names': [schema['name'] for schema in payload],\n"
        "    'in_whole': 'sample.check_limit' in {name for name, _ in model_facing_commands()},\n"
        "}))\n",
    )
    assert result.returncode == 0, result.stderr[-3000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["in_whole"], f"образец не загрузился — узел ничего не доказывает: {seen}"
    assert "sample.check_limit" not in seen["names"], seen
    assert seen["equal"], f"фикстура воркера сдвинулась от слоя рядом: {seen['names']}"


def _version_line(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Строка события ``version`` из stderr ребёнка (``structlog`` пишет JSON в stderr)."""
    assert result.returncode == 0, result.stderr[-3000:]
    for line in reversed(result.stderr.splitlines()):
        if line.startswith("{") and '"event": "version"' in line:
            parsed: dict[str, Any] = json.loads(line)
            return parsed
    raise AssertionError(f"строки version нет:\n{result.stderr[-3000:]}")


def test_g3_corecrm_version_says_layer_null_without_a_layer(tmp_path: Path) -> None:
    """G3. ``corecrm version`` без слоя печатает поле ``layer`` со значением ``null`` — не молчит.

    Поверхность оператора, а не экрана (UI-SPEC § Достройка D): слой называет оператору
    ``corecrm version``, а не анонимная ручка.
    """
    version = _version_line(run_child(tmp_path, ["-m", "corecrm.cli", "version"]))
    assert "layer" in version, version
    assert version["layer"] is None, version


def test_g3_corecrm_version_names_the_installed_layer(tmp_path: Path) -> None:
    """G3. С установленным образцом ``corecrm version`` называет дистрибутив и его версию."""
    install(tmp_path, Layer(files=sample_files()))
    version = _version_line(run_child(tmp_path, ["-m", "corecrm.cli", "version"]))
    assert version.get("layer") == {"name": DIST, "version": VERSION}, version


# ---------------------------------------------------------------------------
# L15 — образец в ЭТОМ процессе, только формой со снимком; L16 — сторож модуля
# ---------------------------------------------------------------------------


@contextmanager
def layer_snapshot() -> Iterator[None]:
    """Реестры процесса, переживающие блок неизменными: форма ``canary_irreversible_command``.

    Снимаются ОБА словаря команд (``COMMAND_REGISTRY`` и ``bus._HANDLERS``), реестр
    компенсаций, оба реестра слоя и память загрузчика о загруженных точках; модули
    образца, импортированные в блоке, выгружаются — иначе следующий узел со снимком
    импортировал бы их из кэша и ничего не зарегистрировал. ``reset_layer_registry()``
    — на входе И на выходе: ``layer_registry()`` запоминает снимок, и читатель,
    позванный раньше в этом же процессе, заморозил бы пустой реестр (замечание
    проверки планов фазы 12, п. 1).
    """
    from corecrm.app import bus as bus_module
    from corecrm.app import layer
    from corecrm.app.commands import action_revert

    load_all()
    layer.reset_layer_registry()
    registry = dict(COMMAND_REGISTRY)
    handlers = dict(bus_module._HANDLERS)
    compensations = dict(action_revert._COMPENSATIONS)
    origin = dict(layer.LAYER_ORIGIN)
    canonicalizers = dict(layer.CANONICALIZERS)
    points = dict(layer._POINTS)
    modules = set(sys.modules)
    try:
        yield
    finally:
        COMMAND_REGISTRY.clear()
        COMMAND_REGISTRY.update(registry)
        bus_module._HANDLERS.clear()
        bus_module._HANDLERS.update(handlers)
        action_revert._COMPENSATIONS.clear()
        action_revert._COMPENSATIONS.update(compensations)
        layer.LAYER_ORIGIN.clear()
        layer.LAYER_ORIGIN.update(origin)
        layer.CANONICALIZERS.clear()
        layer.CANONICALIZERS.update(canonicalizers)
        layer._POINTS.clear()
        layer._POINTS.update(points)
        for name in set(sys.modules) - modules:
            if name == SAMPLE_PACKAGE or name.startswith(f"{SAMPLE_PACKAGE}."):
                del sys.modules[name]
        layer.reset_layer_registry()


class _NoCustomFields:
    """Транзакция: «кастомных полей у тенанта нет», «слоя контуру не включено» — узел о блоке."""

    async def execute(self, query: str, params: Any = None, /) -> _NoCustomFields:
        return self

    async def fetchall(self) -> list[Any]:
        return []

    async def fetchone(self) -> None:
        return None


def test_l15_the_tool_block_of_a_tenant_holds_no_layer_tool(tmp_path: Path) -> None:
    """L15. Образец, загруженный в этом процессе, в блок инструментов тенанта НЕ входит.

    Включение по тенанту — план ``12-14``; до него слой default-off (A4), и блок
    тенанта без слоя байт-в-байт прежний. ``model_facing_commands()`` при этом видит
    команду слоя — она остаётся на всю установку (синхронные читатели), и различие
    держит ПРОИСХОЖДЕНИЕ, а не список имён.
    """
    from importlib.metadata import EntryPoint

    from corecrm.app import layer
    from corecrm.app.tool_registry import (
        all_tool_schemas,
        model_facing_commands,
        skeleton_model_facing_commands,
    )

    with layer_snapshot():
        layer.load_layer([EntryPoint("sample", f"{SAMPLE_PACKAGE}.tools", TOOLS)])
        registry = layer.layer_registry()
        assert registry.origin == {"sample.check_limit": (SAMPLE_PACKAGE, "")}
        assert registry.labels["sample.check_limit"] == {
            "action": "Проверить лимит клиента",
            "feed": "проверка лимита",
        }
        assert "sample.check_limit" in {name for name, _ in model_facing_commands()}
        assert "sample.check_limit" not in {name for name, _ in skeleton_model_facing_commands()}
        block = asyncio.run(all_tool_schemas(_NoCustomFields()))
        assert "sample.check_limit" not in {schema["name"] for schema in block}

    assert not [name for name in COMMAND_REGISTRY if name.startswith("sample.")]


def test_l16_no_sample_name_outlives_the_module() -> None:
    """L16. Сторож модуля — ПОСЛЕДНИЙ узел файла: имён образца в процессе не осталось.

    Смотрит оба словаря команд и реестры слоя: снимок, забывший ``bus._HANDLERS``,
    оставил бы обработчик образца, и шина нашла бы его по имени.
    """
    from corecrm.app import bus as bus_module
    from corecrm.app import layer

    leaked = sorted(
        {name for name in COMMAND_REGISTRY if name.startswith("sample.")}
        | {name for name in bus_module._HANDLERS if name.startswith("sample.")}
        | {name for name in layer.LAYER_ORIGIN if name.startswith("sample.")}
        | {name for name in layer.CANONICALIZERS if name.startswith("sample.")}
    )
    assert leaked == [], (
        f"образец слоя пережил модуль: {leaked}. Узел, грузящий образец в общем процессе "
        "pytest, обязан снимать и восстанавливать оба словаря команд и реестры слоя"
    )
