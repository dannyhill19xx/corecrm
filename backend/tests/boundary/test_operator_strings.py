"""Строки оператора фазы 12 — в любой консоли (план ``12-15``, задача 3).

UI-SPEC фазы 12: P12-21 (каждая строка оператора кодируется в cp1251, значения оператора
экранируются ``backslashreplace``), P12-28 (сырой текст исключения на экран не выходит
НИКОГДА), § Copywriting (без точки в конце), § Density 11 (шесть проб CLI под cp1251 и UTF-8).
Урок ``D-10-24``: ``×`` в выводе ронял прогон на консоли cp1251.

**O1 — перепись (быстрая).** Строка оператора — строковый литерал с кириллицей (константа
модуля, часть f-строки, литерал функции-сборщика), кроме докстрок: в шести местах — правила
темы, эхо, загрузчик и строки слоя, файл и проход ``tenant configure`` и глаголы
``tenant configure``/``channel set`` в ``cli.py``. Каждая кодируется в cp1251, не содержит
``×``, ``≥``, ``≤``, ``→``, не кончается точкой и не несёт английских слов исключений.
Признак «кириллица» выбран намеренно: технические строки (SQL, ключи, форматы) оператору не
печатаются, а строка оператора по правилам фаз 1–11 — русская. Узел «перепись дотянулась»
держит число и каждое место поимённо; канарейка — подсаженный модуль с тремя нарушениями.

**O2 — шесть проб (§ Density 11), подпроцессом ``python -m corecrm.cli``**, каждая под
``PYTHONIOENCODING=cp1251`` и под ``PYTHONUTF8=1``; вывод читается БАЙТАМИ и декодируется
кодировкой ребёнка — строгим декодером: байт, которого кодировка не знает, сам по себе красный.
Строки оператора — всё, кроме строк журнала процесса (JSON ``structlog``: stderr ребёнка не
терминал); сырой текст причины P12-28 оставляет журналу, и (е) сканирует строки оператора.
(б) и (в) отказывают до базы и идут в быстрой полосе; (а), (г), (д) и (е) ходят в базу
(контур проверяется до первой команды) — testcontainers, маркер ``slow``.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.commands import load_all
from corecrm.app.commands.agent_policy_set import unrecoverable_commands
from corecrm.app.operator_text import OPERATOR_ENCODING
from corecrm.app.tenants.configure import CONFIGURE_PARTS
from corecrm.app.tenants.configure_file import Installed, validate_config
from corecrm.app.theme.rules import logo_missing
from corecrm.app.tool_registry import model_facing_commands
from tests.integration import test_auth
from tests.unit import test_image_header as logos
from tests.unit.test_consumer_layer_start import clean_env
from tests.unit.test_layer_loader import TOOLS, Layer, install

app_role_url = test_auth.app_role_url

BACKEND: Final = Path(__file__).resolve().parents[2]
SRC: Final = BACKEND / "src" / "corecrm"
RUNBOOK: Final = BACKEND.parent / "docs" / "RUNBOOK.md"

#: Модули, где живут строки оператора фазы 12, — целиком.
MODULES: Final[tuple[str, ...]] = (
    "app/theme/rules.py",
    "app/operator_text.py",
    "app/layer.py",
    "app/tenants/configure_file.py",
    "app/tenants/configure.py",
)

#: ``cli.py`` — только глаголы фазы: функции по имени и константы с префиксами
#: :data:`CLI_CONSTANTS`. Класс ``_DriverToJournal`` переехал в ``corecrm/logging.py`` (план
#: ``12.1-01``, ``D-12-25``); строк оператора в нём не было — только докстрока. Строки экрана
#: одноразового запуска (``RUN_JOURNAL_*``) и три строки «база недоступна» (``_DATABASE_DOWN_*``)
#: того же плана — под теми же правилами.
CLI: Final = "cli.py"
CLI_SCOPES: Final[frozenset[str]] = frozenset({"_cmd_tenant_configure", "_cmd_channel_set"})
CLI_CONSTANTS: Final[tuple[str, ...]] = ("_CONFIGURE", "RUN_JOURNAL", "_DATABASE_DOWN")

#: Знаков, которых в cp1251 нет (замер UI-SPEC P12-21), в строках оператора нет вовсе.
ABSENT_IN_CP1251: Final[tuple[str, ...]] = ("×", "≥", "≤", "→")

#: Английские слова исключений (P12-28, § Density 11 (е)).
ENGLISH: Final[tuple[str, ...]] = ("Expected", "Errno", "No such file", "codec", "Traceback")

#: Перепись дотянулась: строк не меньше, чем названо планом.
CENSUS_FLOOR: Final = 40

#: Места переписи, где строк оператора нет — с доводом. Список краснеет и в обратную сторону:
#: место, в котором строка появилась, обязано выйти отсюда (форма ``READER_FREE_DIRECTORIES``).
STRINGLESS: Final[dict[str, str]] = {
    "app/operator_text.py": (
        "дом приёма эха (echoed): строк оператора нет — только кодировка и экранирование"
    ),
}

_CYRILLIC: Final = re.compile(r"[А-Яа-яЁё]")

PREFIX: Final = "tenant configure: "
TIMEOUT_SECONDS: Final = 120

#: Две консоли пробы: кодировка ребёнка -> окружение, которое её ставит (``D-12-01``:
#: значение ПРИСВАИВАЕТСЯ, а не ``setdefault``).
CONSOLES: Final[tuple[str, ...]] = ("cp1251", "utf-8")


# ---------------------------------------------------------------------------
# O1 — перепись строк оператора
# ---------------------------------------------------------------------------


def _docstrings(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def _template(node: ast.AST) -> str:
    """Текст литерала; у f-строки подстановка — ``{}``, текст — её постоянные части."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) else "{}" for part in node.values
        )
    return ""


def operator_strings(tree: ast.AST) -> list[tuple[int, str]]:
    """Строки оператора узла дерева: литералы с кириллицей, кроме докстрок."""
    skip = _docstrings(tree)
    parts = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if id(node) in skip or id(node) in parts:
            continue
        text = _template(node)
        if text and _CYRILLIC.search(text):
            found.append((getattr(node, "lineno", 0), text))
    return found


def violations(text: str) -> list[str]:
    """Чем строка нарушает правила строк оператора фазы 12 — пусто, если ничем."""
    found: list[str] = []
    try:
        text.encode(OPERATOR_ENCODING)
    except UnicodeEncodeError:
        found.append("не кодируется в cp1251")
    found += [f"знак {sign}" for sign in ABSENT_IN_CP1251 if sign in text]
    if text.rstrip().endswith("."):
        found.append("точка в конце")
    found += [f"английское «{word}»" for word in ENGLISH if word in text]
    return found


def census(src: Path = SRC) -> dict[str, list[tuple[int, str]]]:
    """Строки оператора по месту: шесть мест, ``cli.py`` — только глаголы фазы."""
    found: dict[str, list[tuple[int, str]]] = {}
    for relative in MODULES:
        path = src / relative
        assert path.is_file(), f"места переписи нет: {path} — перепись ослепла бы"
        found[relative] = operator_strings(ast.parse(path.read_text(encoding="utf-8")))
    tree = ast.parse((src / CLI).read_text(encoding="utf-8"))
    scopes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in CLI_SCOPES
    ]
    assert {node.name for node in scopes} == CLI_SCOPES, {node.name for node in scopes}
    constants = [
        node
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id.startswith(CLI_CONSTANTS)
    ]
    found[CLI] = [item for node in [*scopes, *constants] for item in operator_strings(node)]
    return found


def _report(found: dict[str, list[tuple[int, str]]]) -> list[str]:
    return [
        f"{place}:{line}: {', '.join(problems)} — {text[:80]!r}"
        for place, strings in found.items()
        for line, text in strings
        if (problems := violations(text))
    ]


def test_o1_every_operator_string_of_the_phase_encodes_in_cp1251_and_keeps_the_rules() -> None:
    """O1. Каждая строка оператора: cp1251, без ``× ≥ ≤ →``, без точки, без английских слов."""
    broken = _report(census())
    assert broken == [], "строки оператора нарушают правила фазы 12:\n" + "\n".join(broken)


def test_o1_the_census_reached_every_place_and_at_least_forty_strings() -> None:
    """Перепись дотянулась: каждое место дало строки, всего не меньше :data:`CENSUS_FLOOR`."""
    found = census()
    empty = sorted(
        place for place, strings in found.items() if not strings and place not in STRINGLESS
    )
    assert empty == [], f"перепись не нашла ни одной строки в местах {empty} — признак ослеп"
    stale = sorted(place for place in STRINGLESS if found.get(place))
    assert stale == [], f"места объявлены без строк, а строки в них есть: {stale}"
    total = sum(len(strings) for strings in found.values())
    assert total >= CENSUS_FLOOR, f"строк оператора {total}, ждали не меньше {CENSUS_FLOOR}"


def test_o1_the_census_catches_a_planted_module(tmp_path: Path) -> None:
    """Канарейка: подсаженная константа ``"ширина 112 × 24."`` — три нарушения одним адресом."""
    for relative in (*MODULES, CLI):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((SRC / relative).read_text(encoding="utf-8"), encoding="utf-8")
    before = set(_report(census(tmp_path)))
    planted = tmp_path / "app" / "operator_text.py"
    planted.write_text(
        planted.read_text(encoding="utf-8") + '\nX: Final = "ширина 112 × 24."\n',
        encoding="utf-8",
    )
    broken = sorted(set(_report(census(tmp_path))) - before)
    assert len(broken) == 1, broken
    assert broken[0].startswith("app/operator_text.py:"), broken
    assert "не кодируется в cp1251, знак ×, точка в конце" in broken[0], broken


# ---------------------------------------------------------------------------
# O2 — шесть проб CLI под cp1251 и под UTF-8
# ---------------------------------------------------------------------------


def _child(root: Path, argv: list[str], console: str) -> tuple[int, list[str], str]:
    """``python -m corecrm.cli …`` под консолью ``console``: код, строки оператора, журнал.

    Вывод — БАЙТАМИ, декодер — строгий, кодировкой ребёнка: байт, которого консоль не знает,
    роняет узел здесь же, а не превращается в «?» (правка ЧТЕНИЯ в тесте, не поведения
    продукта — форма ``test_preflight.py``).
    """
    env = clean_env("")
    if console == "cp1251":
        env["PYTHONIOENCODING"] = "cp1251"
        env.pop("PYTHONUTF8", None)
    else:
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "corecrm.cli", *argv],
        cwd=root,
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )
    out = result.stdout.decode(console)
    err = result.stderr.decode(console)
    shown = [line for line in (out + err).splitlines() if line and not line.startswith("{")]
    return result.returncode, shown, err


def _both(root: Path, argv: list[str]) -> tuple[int, list[str]]:
    """Проба под двумя консолями: коды и строки оператора совпадают после декодирования."""
    seen = {console: _child(root, argv, console) for console in CONSOLES}
    print(*(f"[{c}] code {seen[c][0]}: {seen[c][1]!a}" for c in CONSOLES), sep="\n")
    (code, shown, _), (other_code, other, _) = seen["cp1251"], seen["utf-8"]
    assert (code, shown) == (other_code, other), f"cp1251 и UTF-8 разошлись: {seen}"
    for line in shown:
        assert "UnicodeEncodeError" not in line and "Traceback" not in line, shown
    return code, shown


def _file(directory: Path, text: str | bytes, name: str = "tenant.toml") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8", newline="\n")
    return path


#: Никуда не ведущий DSN: пробы (б) и (в) отказывают до базы и этим доказывают это.
NOWHERE: Final = "postgresql://nobody:nothing@127.0.0.1:1/nothing"

#: Тема с ``×`` в цвете — проба (а).
CROSS_THEME: Final = (
    'regulated_41fz = false\n[theme.light]\naccent = "#ff×000"\naccent_foreground = "#ffffff"\n'
    '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n'
)


def _argv(dsn: str, slug: str, path: Path) -> list[str]:
    return ["--database-url", dsn, "tenant", "configure", "--slug", slug, "--from", str(path)]


def test_o2_b_a_syntax_error_on_line_three_is_one_line_in_both_consoles(tmp_path: Path) -> None:
    """(б) Ошибка синтаксиса на третьей строке — ОДНА строка «строка 3, знак …»."""
    path = _file(tmp_path / "layer", "regulated_41fz = false\n[theme]\nlogo = \n")
    code, shown = _both(tmp_path, _argv(NOWHERE, "nobody", path))
    assert code == 78
    assert shown == [
        f"{PREFIX}контур «nobody», файл {path}",
        f"{PREFIX}файл «{path}» не разбирается как TOML: строка 3, знак 8 — остальные поля "
        "не проверялись",
    ], shown


def test_o2_c_a_file_saved_in_cp1251_is_not_utf8_in_both_consoles(tmp_path: Path) -> None:
    """(в) Файл, сохранённый в cp1251, — «не в кодировке UTF-8»."""
    path = _file(tmp_path / "layer", "regulated_41fz = true\n# заказчик\n".encode("cp1251"))
    code, shown = _both(tmp_path, _argv(NOWHERE, "nobody", path))
    assert code == 78
    assert shown == [
        f"{PREFIX}контур «nobody», файл {path}",
        f"{PREFIX}файл «{path}» не в кодировке UTF-8 — пересохраните его в UTF-8",
    ], shown


#: Модуль слоя, падающий при импорте: зависимость слоя, которой в образе нет (WR-D01 б).
MISSING_MODULE: Final = "wr_d03_absent_dependency"


def test_wr_d03_a_broken_layer_is_refused_with_its_cause_in_the_journal(tmp_path: Path) -> None:
    """WR-D03. Слой, чей модуль падает при импорте: строка оператора не обещает причину
    «исключением выше» (этот глагол исключений не печатает), а указывает, где она; сама
    причина — с типом и модулем — в строке журнала ``tenant.configure.refused``."""
    root = tmp_path / "site"
    install(
        root,
        Layer(
            files={
                "sample_layer/__init__.py": "",
                "sample_layer/tools.py": f"import {MISSING_MODULE}  # noqa: F401\n",
            },
            points={TOOLS: {"sample": "sample_layer.tools"}},
        ),
    )
    path = _file(tmp_path / "layer", "regulated_41fz = false\n")
    env = clean_env(str(root))
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-m", "corecrm.cli", *_argv(NOWHERE, "nobody", path)],
        cwd=tmp_path,
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )
    out, err = result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    shown = [line for line in (out + err).splitlines() if line and not line.startswith("{")]
    print("stdout:", out, "stderr:", err, sep="\n")
    assert result.returncode == 78, err[-3000:]
    assert shown[0] == f"{PREFIX}контур «nobody», файл {path}", shown
    (refusal,) = shown[1:]
    assert "«sample»" in refusal and "ModuleNotFoundError" in refusal, refusal
    assert "исключением выше" not in refusal, (
        f"строка обещает причину «исключением выше», а глагол исключений не печатает: {refusal}"
    )
    assert "tenant.configure.refused" in refusal and "corecrm version" in refusal, refusal
    assert MISSING_MODULE not in refusal and "No module named" not in refusal, refusal
    refused = [
        json.loads(line)
        for line in err.splitlines()
        if line.startswith("{") and '"tenant.configure.refused"' in line
    ]
    assert len(refused) == 1, err[-3000:]
    assert refused[0].get("cause") == (
        f"ModuleNotFoundError: No module named '{MISSING_MODULE}'"
    ), refused[0]


@pytest.mark.slow
@pytest.mark.db
def test_o2_a_a_cross_in_a_colour_is_escaped_not_a_unicode_error(
    tmp_path: Path, app_role_url: str
) -> None:
    """(а) Цвет ``"#ff×000"`` — строка с ``\\xd7`` и код 78, а не ``UnicodeEncodeError``."""
    slug = f"n-{uuid.uuid4().hex[:12]}"
    code, shown = _both(tmp_path, _argv(app_role_url, slug, _file(tmp_path / "a", CROSS_THEME)))
    assert code == 78
    assert (
        f"{PREFIX}theme.light.accent: цвет пишется решёткой и шестью шестнадцатеричными "
        "знаками, например #2d5bd1 — в файле «#ff\\xd7000»"
    ) in shown, shown


@pytest.mark.slow
@pytest.mark.db
def test_o2_d_an_unknown_slug_is_the_contour_line(tmp_path: Path, app_role_url: str) -> None:
    """(г) ``--slug`` несуществующего контура — «контура «…» нет»."""
    slug = f"n-{uuid.uuid4().hex[:12]}"
    path = _file(tmp_path / "d", "regulated_41fz = false\n")
    code, shown = _both(tmp_path, _argv(app_role_url, slug, path))
    assert code == 78
    assert shown[1:] == [
        f"{PREFIX}контура «{slug}» нет — проверьте машинное имя",
        f"{PREFIX}ничего не применено — ошибок в файле: 1",
    ], shown


@pytest.mark.slow
@pytest.mark.db
def test_o2_e_a_layer_section_without_a_layer_says_there_is_nothing_to_enable(
    tmp_path: Path, app_role_url: str
) -> None:
    """(д) ``[layer]`` в установке без слоя — «слой заказчика не установлен — включать нечего»."""
    slug = f"n-{uuid.uuid4().hex[:12]}"
    path = _file(
        tmp_path / "e", 'regulated_41fz = false\n[layer]\ntools = ["sample.check_limit"]\n'
    )
    code, shown = _both(tmp_path, _argv(app_role_url, slug, path))
    assert code == 78
    assert f"{PREFIX}layer: слой заказчика не установлен — включать нечего" in shown, shown


#: Отказы пунктов 5–7 § Density одним файлом: строка вместо булева, контраст, слияние с
#: поверхностью, не серый текст на акценте, SVG под видом PNG.
DENSITY_FILE: Final = (
    'regulated_41fz = "true"\n[theme]\nlogo = "logo.png"\n'
    '[theme.light]\naccent = "#4c7dff"\naccent_foreground = "#fffff0"\n'
    '[theme.dark]\naccent = "#1f3a93"\naccent_foreground = "#ffffff"\n'
)


@pytest.mark.slow
@pytest.mark.db
def test_o2_f_no_english_exception_word_reaches_the_operator_in_any_probe(
    tmp_path: Path, app_role_url: str
) -> None:
    """(е) Во всех строках оператора проб (а)–(д) и отказов пунктов 5–7 — ни одного слова
    ``Expected``, ``Errno``, ``No such file``, ``codec``, ``Traceback``."""
    slug = f"n-{uuid.uuid4().hex[:12]}"
    density = _file(tmp_path / "density", DENSITY_FILE)
    (tmp_path / "density" / "logo.png").write_bytes(logos.SVG_XML)
    runs = {
        "а": _argv(app_role_url, slug, _file(tmp_path / "a", CROSS_THEME)),
        "б": _argv(NOWHERE, slug, _file(tmp_path / "b", "regulated_41fz = false\n[x]\ny = \n")),
        "в": _argv(NOWHERE, slug, _file(tmp_path / "c", "# заказчик\n".encode("cp1251"))),
        "г": _argv(app_role_url, slug, _file(tmp_path / "d", "regulated_41fz = false\n")),
        "д": _argv(
            app_role_url,
            slug,
            _file(tmp_path / "e", 'regulated_41fz = false\n[layer]\ntools = ["a.b"]\n'),
        ),
        "5-7": _argv(app_role_url, slug, density),
        "нет файла": _argv(NOWHERE, slug, tmp_path / "missing" / "tenant.toml"),
    }
    lines: list[str] = []
    for argv in runs.values():
        code, shown = _both(tmp_path, argv)
        assert code == 78, shown
        lines += shown
    assert len(lines) >= 2 * len(runs), lines
    found = [(word, line) for line in lines for word in ENGLISH if word in line]
    assert found == [], found
    assert any("SVG не принимается" in line for line in lines), lines
    assert any("текст на акценте задаётся оттенком серого" in line for line in lines), lines


# ---------------------------------------------------------------------------
# Раздел RUNBOOK «Конфигурация контура файлом»
# ---------------------------------------------------------------------------

RUNBOOK_SECTION: Final = "## Конфигурация контура файлом"


def _section() -> str:
    lines = RUNBOOK.read_text(encoding="utf-8").splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == RUNBOOK_SECTION]
    assert len(starts) == 1, f"раздела «{RUNBOOK_SECTION[3:]}» в RUNBOOK нет ({len(starts)})"
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


#: Заглушки имён слоя в примере RUNBOOK и имена образца, которыми их заменяет узел — ту же
#: правку делает оператор именами своего слоя (``IN-D05``, план ``12.1-24``).
LAYER_PLACEHOLDERS: Final = {
    '"<пространство>.<инструмент>"': '"sample.check_limit"',
    '"<пространство>.<реализация>"': '"sample.phone_ru"',
}


def with_sample_layer(example: str) -> str:
    """Пример файла RUNBOOK с заглушками слоя, заменёнными именами образца — по одной каждой."""
    for placeholder, name in LAYER_PLACEHOLDERS.items():
        assert example.count(placeholder) == 1, f"заглушки {placeholder} в примере не одна"
        example = example.replace(placeholder, name)
    return example


def test_the_runbook_section_names_the_parts_in_order_and_its_example_file_is_valid() -> None:
    """Раздел называет части в порядке прохода, код 78 и «уже было так»; пример файла в нём
    разбирается и проходит проверку — кроме логотипа, которого рядом с документом нет."""
    section = _section()
    positions = [section.find(part.title) for part in CONFIGURE_PARTS]
    assert all(position >= 0 for position in positions), (
        positions,
        [p.title for p in CONFIGURE_PARTS],
    )
    assert positions == sorted(positions), "части названы не в порядке прохода"
    for word in ("78", "уже было так", "bin/corecrm tenant configure", "0046"):
        assert word in section, f"раздел не называет «{word}»"
    blocks = re.findall(r"```toml\n(.*?)```", section, flags=re.DOTALL)
    assert len(blocks) == 1, "в разделе нет примера файла (ровно одного блока toml)"
    load_all()
    installed = Installed(
        layer=True,
        layer_tools=frozenset({"sample.check_limit"}),
        canonicalizers=frozenset({"sample.phone_ru"}),
        agent_tools={name: command.Meta for name, command in model_facing_commands()},
        unrecoverable=unrecoverable_commands(),
    )
    example = with_sample_layer(blocks[0])
    _, errors = validate_config(tomllib.loads(example), RUNBOOK.parent, installed=installed)
    assert errors == [logo_missing("brand/logo.png")], errors
