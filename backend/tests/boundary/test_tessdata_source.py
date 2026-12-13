"""D-11-50 (критерий 18 § Phase 12.1): набор OCR едет в образ воркера без хопа ``github.com``.

До плана ``12.1-03`` ``rus.traineddata`` качался в стадии ``build`` с адреса
``github.com/<организация>/tessdata_best/raw/<тег>/…``, который лишь перенаправляет (302) на
``raw.githubusercontent.com``. 2026-11-08 этот хоп трижды подряд ответил ``504 Gateway
Time-out``, и сборка воркера упала целиком (замер ``11-29``), хотя файл по адресу содержимого
отдавался, а его sha256 закреплён — то есть хоп ничего не проверял и только мог уронить.

ПРАВИЛО (узел читает ``deploy/Dockerfile.worker``, комментарии выброшены)
-------------------------------------------------------------------------

1. Файл получает ОДНА стадия ``tessdata`` на той же базе, что прочие стадии воркера (новых
   базовых образов поставка не получает), и пакетов она не ставит: загрузка — стандартной
   библиотекой Python. Поэтому с локальным файлом стадии сеть не нужна вовсе, и сборка
   ``--network=none`` (медленный узел) это доказывает.
2. Путей получения два: локальный файл ``deploy/tessdata/rus.traineddata`` (зеркало оператора,
   закрытый контур), если он лежит в контексте; иначе адрес ``ARG TESSDATA_RUS_URL``, по
   умолчанию — прямой адрес содержимого ``raw.githubusercontent.com``.
3. ``sha256sum -c`` с пином ``ARG TESSDATA_RUS_SHA256`` стоит ПОСЛЕ обоих путей и ВНЕ ветвления:
   файл из каталога оператора сверяется тем же пином, что скачанный (T-12.1-03-01).
4. Финальная стадия берёт файл ``COPY --from=tessdata``; больше ни одна стадия набор данных не
   получает и не сверяет.
5. Ни в одной исполняемой инструкции нет ``github.com/``.

Каталог ``deploy/tessdata/`` входит в контекст сборки (``.dockerignore`` его не отрезает) и не
входит в git (``.gitignore`` закрывает ``*.traineddata``: 15 МБ двоичного файла — не исходник).

Медленный узел ``tests/integration/test_tessdata_stage.py`` собирает стадию: при недоступном
``github.com``, без сети с локальным файлом и с неверным пином.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

import pytest

from tests.conftest import BACKEND_ROOT

REPO_ROOT: Final = BACKEND_ROOT.parent
DOCKERFILE: Final = REPO_ROOT / "deploy" / "Dockerfile.worker"
LOCAL_DIR: Final = REPO_ROOT / "deploy" / "tessdata"
DOCKERIGNORE: Final = REPO_ROOT / ".dockerignore"
GITIGNORE: Final = REPO_ROOT / ".gitignore"

#: Стадия, которая одна получает набор данных.
STAGE: Final = "tessdata"

#: Тег набора и его sha256: ИЗМЕРЕНЫ планом ``08-05`` (15 301 764 байта) — не переписаны.
PINNED_TAG: Final = "4.1.0"
PINNED_SHA256: Final = "b617eb6830ffabaaa795dd87ea7fd251adfe9cf0efe05eb9a2e8128b7728d6b6"

#: Адрес по умолчанию — прямой адрес СОДЕРЖИМОГО, без перенаправляющего хопа.
CONTENT_URL: Final = (
    "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/"
    "${TESSDATA_BEST_TAG}/rus.traineddata"
)

#: Куда стадия кладёт файл и откуда его берёт финальная стадия.
TARGET: Final = "/opt/tessdata/rus.traineddata"

#: Каталог оператора в контексте сборки и его место в стадии.
LOCAL_IN_CONTEXT: Final = "deploy/tessdata/"
LOCAL_IN_STAGE: Final = "/tmp/tessdata-local/"
LOCAL_FILE_IN_STAGE: Final = LOCAL_IN_STAGE + "rus.traineddata"
LOCAL_COPY: Final = f"COPY {LOCAL_IN_CONTEXT} {LOCAL_IN_STAGE}"

#: Файл в контексте, который не должен быть отрезан ``.dockerignore``.
LOCAL_FILE_IN_CONTEXT: Final = LOCAL_IN_CONTEXT + "rus.traineddata"

#: Строка ``.gitignore``: файл оператора в git не едет.
GITIGNORE_LINE: Final = "deploy/tessdata/*.traineddata"

#: Единственная сверка — после обоих путей.
CHECK: Final = f'echo "${{TESSDATA_RUS_SHA256}}  {TARGET}" | sha256sum -c -'

#: Единственная передача файла в финальную стадию.
FINAL_COPY: Final = f"COPY --from={STAGE} {TARGET} {TARGET}"

#: Загрузка — стандартной библиотекой Python; адрес — из аргумента сборки.
DOWNLOADER: Final = "urllib.request"
URL_ARG_USE: Final = '"${TESSDATA_RUS_URL}"'

#: Хоп, уронивший сборку (``D-11-50``).
FORBIDDEN_HOP: Final = "github.com/"

#: Чем стадия НЕ пользуется: пакетов она не ставит, иначе без сети не собралась бы.
PACKAGE_TOOLS: Final = ("apt-get", "apk ", "curl", "wget", "pip install", "uv pip", "uv sync")

#: Объявления стадии — ровно эти, значение к значению.
EXPECTED_ARGS: Final = {
    "TESSDATA_BEST_TAG": PINNED_TAG,
    "TESSDATA_RUS_SHA256": PINNED_SHA256,
    "TESSDATA_RUS_URL": CONTENT_URL,
}

_FROM: Final = re.compile(r"FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+([\w.-]+))?\s*$", re.IGNORECASE)
_ARG: Final = re.compile(r"ARG\s+(\w+)(?:=(.*))?$")
_IF: Final = re.compile(r"\bif\b")
_FI: Final = re.compile(r"\bfi\b")


@dataclass(frozen=True)
class Stage:
    """Стадия Dockerfile: имя (или номер), база и исполняемые инструкции по порядку."""

    name: str
    base: str
    instructions: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.instructions)


def instructions(text: str) -> list[str]:
    """Инструкции Dockerfile: комментарии выброшены, продолжения строк склеены.

    Комментарий внутри продолжения Docker тоже выбрасывает, поэтому абзац-довод между строками
    одной ``RUN`` в инструкцию не попадает. Узел смотрит только на то, что исполнит Docker.
    """
    found: list[str] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1].rstrip() + " "
            continue
        found.append(pending + line)
        pending = ""
    if pending.strip():
        found.append(pending.strip())
    return found


def stages(text: str) -> list[Stage]:
    """Стадии по порядку; безымянная называется своим номером (``#0``, ``#1``…)."""
    result: list[Stage] = []
    current: tuple[str, str, list[str]] | None = None
    for instruction in instructions(text):
        header = _FROM.match(instruction)
        if header:
            if current is not None:
                result.append(Stage(current[0], current[1], tuple(current[2])))
            name = (header.group(2) or f"#{len(result)}").lower()
            current = (name, header.group(1), [])
            continue
        if current is not None:
            current[2].append(instruction)
    if current is not None:
        result.append(Stage(current[0], current[1], tuple(current[2])))
    return result


def _args(stage: Stage) -> dict[str, str | None]:
    declared: dict[str, str | None] = {}
    for instruction in stage.instructions:
        match = _ARG.match(instruction)
        if match:
            declared[match.group(1)] = match.group(2)
    return declared


def tessdata_source_problems(text: str) -> list[str]:
    """Нарушения правила источника ``rus.traineddata``; пустой список — правило держится."""
    problems: list[str] = []
    found = stages(text)

    # 5. Хоп github.com — в любой стадии, и называется первым: это и есть D-11-50.
    for stage in found:
        for instruction in stage.instructions:
            if FORBIDDEN_HOP in instruction:
                problems.append(
                    f"стадия {stage.name}: «{instruction[:160]}» — адрес через {FORBIDDEN_HOP} "
                    "лишь перенаправляет на raw.githubusercontent.com, и 504 этого хопа валит "
                    "сборку воркера целиком (D-11-50)"
                )

    named = [stage for stage in found if stage.name == STAGE]
    if len(named) != 1:
        problems.append(
            f"стадий «AS {STAGE}» {len(named)}, ожидалась одна: набор данных получают "
            f"{[stage.name for stage in found if 'traineddata' in stage.text]}"
        )
        return problems
    (source,) = named
    others = [stage for stage in found if stage.name != STAGE]

    # 1. База — та же, что у прочих стадий; пакетов стадия не ставит.
    bases = {stage.base for stage in others}
    if source.base not in bases:
        problems.append(
            f"стадия {STAGE} стоит на {source.base}, а прочие — на {sorted(bases)}: в поставку "
            "приехал бы новый базовый образ (docs/BOM.md: «новых базовых образов не добавляет»)"
        )
    for tool in PACKAGE_TOOLS:
        if tool in source.text:
            problems.append(
                f"стадия {STAGE} зовёт «{tool.strip()}»: с локальным файлом ей сеть не нужна, "
                f"и загрузка идёт стандартной библиотекой Python ({DOWNLOADER})"
            )

    # Объявления: тег, пин и адрес содержимого — значение к значению.
    declared = _args(source)
    for name, expected in EXPECTED_ARGS.items():
        if declared.get(name) != expected:
            problems.append(
                f"стадия {STAGE}: ARG {name}={declared.get(name)!r}, ожидалось {expected!r}"
            )

    # 2. Два пути получения.
    if LOCAL_COPY not in source.instructions:
        problems.append(
            f"стадия {STAGE} не копирует каталог оператора: нет «{LOCAL_COPY}» — локальному "
            "файлу (зеркало, закрытый контур) не из чего приехать"
        )
    body = source.text
    check_at = body.find(CHECK)
    if check_at < 0 or body.count("sha256sum -c") != 1:
        problems.append(
            f"стадия {STAGE}: сверок «sha256sum -c» {body.count('sha256sum -c')}, ожидалась одна "
            f"ровно в форме «{CHECK}»"
        )
        return problems
    paths = {
        "локальный файл": body.find(LOCAL_FILE_IN_STAGE),
        f"загрузка {DOWNLOADER}": body.find(DOWNLOADER),
        f"адрес {URL_ARG_USE}": body.find(URL_ARG_USE),
    }
    for label, at in paths.items():
        if at < 0:
            problems.append(f"стадия {STAGE}: нет пути получения «{label}»")
        elif at > check_at:
            problems.append(
                f"стадия {STAGE}: «{label}» стоит ПОСЛЕ sha256sum -c — этот путь кладёт файл "
                "без сверки"
            )
    # 3. Сверка вне ветвления: до неё каждое if закрыто своим fi.
    before = body[:check_at]
    opened, closed = len(_IF.findall(before)), len(_FI.findall(before))
    if opened != closed:
        problems.append(
            f"стадия {STAGE}: sha256sum -c стоит внутри ветвления (if {opened}, fi {closed} до "
            "неё) — сверку проходит лишь один из двух путей получения"
        )

    # 4. Финальная стадия берёт файл из стадии tessdata, и никто больше его не получает.
    final = found[-1]
    copies = [
        (stage.name, instruction)
        for stage in found
        for instruction in stage.instructions
        if instruction.startswith(f"COPY --from={STAGE}")
    ]
    if copies != [(final.name, FINAL_COPY)]:
        problems.append(
            f"передача набора данных: {copies}, ожидалась ровно «{FINAL_COPY}» в финальной "
            f"стадии {final.name}"
        )
    for stage in others:
        for instruction in stage.instructions:
            if "traineddata" in instruction and instruction != FINAL_COPY:
                problems.append(
                    f"стадия {stage.name}: «{instruction[:160]}» — набор данных получает не "
                    f"стадия {STAGE}"
                )
            if "TESSDATA_RUS_SHA256" in instruction:
                problems.append(
                    f"стадия {stage.name}: пин набора объявлен вне стадии {STAGE}: "
                    f"«{instruction[:160]}»"
                )
    return problems


def _ignore_pattern(pattern: str) -> re.Pattern[str]:
    """Строка ``.dockerignore`` → регулярное выражение по правилам Docker (``**``, ``*``, ``?``)."""
    body = pattern.strip().lstrip("/").rstrip("/")
    parts: list[str] = []
    index = 0
    while index < len(body):
        if body.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif body.startswith("**", index):
            parts.append(".*")
            index += 2
        elif body[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif body[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(body[index]))
            index += 1
    return re.compile("".join(parts) + r"\Z")


def excluded_by(path: str, dockerignore: str) -> str | None:
    """Строка ``.dockerignore``, которая отрезает ``path`` от контекста; ``None`` — путь входит.

    Как у Docker: строка совпадает с путём или с любым его каталогом, решает ПОСЛЕДНЯЯ
    совпавшая строка, ``!`` возвращает путь в контекст.
    """
    pieces = path.split("/")
    prefixes = ["/".join(pieces[: depth + 1]) for depth in range(len(pieces))]
    verdict: str | None = None
    for raw in dockerignore.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = _ignore_pattern(line.lstrip("!"))
        if any(pattern.match(prefix) for prefix in prefixes):
            verdict = None if negated else line
    return verdict


def local_directory_problems(dockerignore: str, gitignore: str) -> list[str]:
    """Каталог оператора: входит в контекст сборки, файл набора не входит в git."""
    problems: list[str] = []
    cut = excluded_by(LOCAL_FILE_IN_CONTEXT, dockerignore)
    if cut is not None:
        problems.append(
            f".dockerignore: строка «{cut}» отрезает {LOCAL_FILE_IN_CONTEXT} от контекста "
            "сборки — локальный файл оператора в стадию не приедет, и сборка пойдёт в сеть"
        )
    lines = [line.strip() for line in gitignore.splitlines()]
    if GITIGNORE_LINE not in lines:
        problems.append(
            f".gitignore: нет строки «{GITIGNORE_LINE}» — 15 МБ двоичного файла оператора "
            "уехали бы в историю репозитория"
        )
    for name in ("README.md", ".gitkeep"):
        if not (LOCAL_DIR / name).is_file():
            problems.append(f"нет {LOCAL_DIR.relative_to(REPO_ROOT).as_posix()}/{name}")
    return problems


# ---------------------------------------------------------------------------
# Узлы на дереве
# ---------------------------------------------------------------------------
def test_the_worker_takes_tessdata_from_one_stage_with_one_check() -> None:
    """S1. ``deploy/Dockerfile.worker``: одна стадия, два пути, одна сверка после обоих."""
    problems = tessdata_source_problems(DOCKERFILE.read_text("utf-8"))
    assert not problems, "источник rus.traineddata (D-11-50):\n  " + "\n  ".join(problems)


def test_the_operator_directory_enters_the_context_and_not_git() -> None:
    """S2. ``deploy/tessdata/`` — в контексте сборки, ``*.traineddata`` — вне git."""
    problems = local_directory_problems(
        DOCKERIGNORE.read_text("utf-8"), GITIGNORE.read_text("utf-8")
    )
    assert not problems, "каталог оператора tessdata:\n  " + "\n  ".join(problems)


# ---------------------------------------------------------------------------
# Канарейки: каждая поломка дерева по одному условию названа
# ---------------------------------------------------------------------------
#: Прежний адрес — тот, что уронил сборку 2026-11-08.
OLD_URL: Final = (
    "https://github.com/tesseract-ocr/tessdata_best/raw/${TESSDATA_BEST_TAG}/rus.traineddata"
)

#: (имя, что заменить в дереве, на что, слово, которое обязано быть в нарушении).
BREAKAGES: Final = (
    ("прежний хоп github.com", CONTENT_URL, OLD_URL, FORBIDDEN_HOP),
    ("пин сдвинут", PINNED_SHA256, PINNED_SHA256[:-1] + "7", "TESSDATA_RUS_SHA256"),
    ("каталог оператора не копируется", LOCAL_COPY, "", "каталог оператора"),
    (
        "финальная стадия берёт из build",
        FINAL_COPY,
        f"COPY --from=build {TARGET} {TARGET}",
        "передача",
    ),
    (
        "загрузка curl",
        'python -c "import socket, sys; from urllib.request',
        'curl -fsSL -o /opt/tessdata/x; python -c "import socket, sys; from urllib.request',
        "curl",
    ),
    (
        "загрузка не стандартной библиотекой",
        "from urllib.request import urlretrieve",
        "from urllib.nothing import urlretrieve",
        DOWNLOADER,
    ),
)


def stage_lines(lines: list[str], name: str) -> range:
    """Номера строк стадии ``name`` в файле: от её ``FROM`` до следующей ``FROM``.

    Канарейки правят только свою стадию: другая стадия того же файла вправе завести свою
    ``sha256sum -c`` (колёса, план ``12.1-04``), и узел про набор OCR от этого не краснеет.
    """
    header = re.compile(rf"FROM\s+\S+\s+AS\s+{re.escape(name)}\s*$", re.IGNORECASE)
    start = next(index for index, line in enumerate(lines) if header.match(line.strip()))
    following = range(start + 1, len(lines))
    end = next(
        (index for index in following if lines[index].lstrip().upper().startswith("FROM ")),
        len(lines),
    )
    return range(start, end)


@pytest.mark.parametrize(
    ("label", "old", "new", "word"), BREAKAGES, ids=[item[0] for item in BREAKAGES]
)
def test_each_breakage_of_the_source_rule_is_named(
    label: str, old: str, new: str, word: str
) -> None:
    """S3. Поломка по одному условию — узел её называет (замена обязана найтись в дереве)."""
    text = DOCKERFILE.read_text("utf-8")
    assert text.count(old) == 1, f"канарейка «{label}»: «{old}» в дереве {text.count(old)} раз"
    problems = tessdata_source_problems(text.replace(old, new))
    assert any(word in problem for problem in problems), (label, problems)


def test_the_check_inside_one_branch_is_named() -> None:
    """S4. Сверка, перенесённая внутрь ветки загрузки, — названа: локальный путь шёл бы без неё."""
    text = DOCKERFILE.read_text("utf-8")
    lines = text.splitlines(keepends=True)
    code = [
        index for index in stage_lines(lines, STAGE) if not lines[index].lstrip().startswith("#")
    ]
    checks = [index for index in code if "sha256sum -c" in lines[index]]
    fis = [index for index in code if re.search(r"^\s*fi;", lines[index])]
    assert len(checks) == 1 and len(fis) == 1 and fis[0] < checks[0], (checks, fis)
    # Строка fi уходит после сверки — сверка оказывается внутри ветки else.
    moved = lines[: fis[0]] + lines[fis[0] + 1 : checks[0] + 1] + [lines[fis[0]]]
    moved += lines[checks[0] + 1 :]
    problems = tessdata_source_problems("".join(moved))
    assert any("внутри ветвления" in problem for problem in problems), problems


def test_a_second_download_outside_the_stage_is_named() -> None:
    """S5. Прежний блок, оставленный в стадии ``build`` рядом с новой стадией, — назван."""
    lines = DOCKERFILE.read_text("utf-8").splitlines(keepends=True)
    build = stage_lines(lines, "build")
    old_block = [
        "ARG TESSDATA_RUS_SHA256=" + PINNED_SHA256 + "\n",
        "RUN curl -fsSL -o /opt/tessdata/rus.traineddata https://example.invalid/rus.traineddata\n",
    ]
    # Прежний блок — в стадии build, сразу за её FROM.
    changed = lines[: build.start + 1] + old_block + lines[build.start + 1 :]
    problems = tessdata_source_problems("".join(changed))
    assert any("стадия build" in problem and "traineddata" in problem for problem in problems), (
        problems
    )
    assert any("пин набора объявлен вне" in problem for problem in problems), problems


def test_the_old_form_is_named_by_its_line() -> None:
    """S6. Форма до плана (загрузка в ``build`` через ``github.com/…/raw``) — строка названа."""
    old = (
        "FROM python:3.13-slim AS build\n"
        "ARG TESSDATA_BEST_TAG=4.1.0\n"
        f"ARG TESSDATA_RUS_SHA256={PINNED_SHA256}\n"
        "RUN set -eu; \\\n"
        "    mkdir -p /opt/tessdata; \\\n"
        "    curl -fsSL -o /opt/tessdata/rus.traineddata \\\n"
        f'      "{OLD_URL}"; \\\n'
        f'    echo "${{TESSDATA_RUS_SHA256}}  {TARGET}" | sha256sum -c -\n'
        "FROM python:3.13-slim AS runtime\n"
        f"COPY --from=build {TARGET} {TARGET}\n"
    )
    problems = tessdata_source_problems(old)
    assert any(
        problem.startswith("стадия build:") and FORBIDDEN_HOP in problem for problem in problems
    ), problems
    assert any(f"стадий «AS {STAGE}» 0" in problem for problem in problems), problems


def test_the_instruction_reader_drops_comments_and_joins_continuations() -> None:
    """S7. Чтение Dockerfile: комментарий внутри продолжения не попадает в инструкцию."""
    text = (
        "# заголовок github.com/x\n"
        "FROM python:3.13-slim AS tessdata\n"
        "RUN set -eu; \\\n"
        "    # довод: github.com/ здесь только словами\n"
        "    true\n"
        "FROM python:3.13-slim\n"
        "COPY a b\n"
    )
    found = stages(text)
    assert [(stage.name, stage.base) for stage in found] == [
        ("tessdata", "python:3.13-slim"),
        ("#1", "python:3.13-slim"),
    ]
    assert found[0].instructions == ("RUN set -eu; true",)
    assert not any(FORBIDDEN_HOP in instruction for instruction in instructions(text))


@pytest.mark.parametrize(
    ("dockerignore", "cut"),
    [
        ("deploy/\n", "deploy/"),
        ("**/*.traineddata\n", "**/*.traineddata"),
        ("deploy/tessdata\n", "deploy/tessdata"),
        ("deploy/\n!deploy/tessdata/\n", None),
        ("models/\n**/build/\ndocs/\n*.log\n", None),
    ],
)
def test_the_context_reader_follows_docker_rules(dockerignore: str, cut: str | None) -> None:
    """S8. Чтение ``.dockerignore``: каталог, шаблон ``**`` и возврат ``!`` — как у Docker."""
    assert excluded_by(LOCAL_FILE_IN_CONTEXT, dockerignore) == cut
