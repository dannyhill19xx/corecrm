"""Критерий 21 § Phase 12.1 (`D-12-09`): наше имя не разрешается из публичного индекса.

Решение владельца «после проверки планов» (2026-11-28): колёса скелета, слоя и движка ставятся
только из локальных файлов и никогда не разрешаются из публичного индекса — подмена
зависимости закрыта; сторонние зависимости по-прежнему ставятся из индекса по хэшам лока.

Узел воспроизводит атаку, а не читает манифест: поддельный simple-индекс (каталог
``simple/<имя>/index.html`` со ссылками ``file://…#sha256=…``, подаётся как
``UV_DEFAULT_INDEX``) несёт наше имя ТОЙ ЖЕ серии и БОЛЬШЕЙ версии плюс стороннее колесо.
Колёса самодельные (``zipfile``: ``METADATA``, ``WHEEL``, ``RECORD``), у каждого свой
``MARK`` — по нему видно, чьё колесо приехало в окружение. Сеть не нужна: индекс — файлы, кэш
uv — свой каталог (``--cache-dir``), интерпретатор не скачивается.

ШАБЛОН (``customer-layer-template/pyproject.toml``, копия во временном каталоге). В
``wheels/`` — ``corecrm`` серии дерева (``<серия>.0``), на индексе — ``corecrm`` ``<серия>.99``
и ``thirdparty``; копия добавляет себе зависимость ``thirdparty==1.0``. ``uv lock`` → в локе
``corecrm`` локальной версии из ``wheels``, ``thirdparty`` — с индекса; ``uv sync`` ставит обоих
(``--no-install-project``: сборщик слоя на поддельном индексе не лежит, а предмет узла —
зависимости), ``import corecrm`` отвечает меткой локального колеса. Канарейка — та же копия
с прежней строкой ``find-links = ["wheels"]``: выбран индексный ``corecrm`` <серия>.99, и
правило называет подмену (замер плана на uv 0.7.12 — так было до правки).

ВОРКЕР — по форме шаблона, БЕЗ копии ``worker/pyproject.toml`` (граф движка тянет сотни МБ):
минимальный манифест с одной зависимостью ``ramcrusher-engine==0.2.*`` и источником-путём на
самодельное колесо ``0.2.0`` в ``wheels/``; индекс несёт ``0.2.99``. Лок держит путь и sha256
самодельного колеса, ``uv sync --frozen`` ставит его; подменённые байты того же имени →
``uv sync --frozen`` в свежее окружение отказывает «Hash mismatch» (кэш тот же, тёплый — так у
разработчика). Настоящий хэш в ``worker/uv.lock`` сверяет ``tests/boundary/test_local_wheels.py``.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest

import corecrm

REPO: Final = Path(__file__).resolve().parents[3]
TEMPLATE: Final = REPO / "customer-layer-template"

#: Серия скелета дерева и две версии атаки: локальная и «опубликованная» большая.
SERIES: Final = ".".join(corecrm.__version__.split(".")[:2])
LOCAL_SKELETON: Final = f"{SERIES}.0"
ATTACK_SKELETON: Final = f"{SERIES}.99"

ENGINE: Final = "ramcrusher-engine"
LOCAL_ENGINE: Final = "0.2.0"
ATTACK_ENGINE: Final = "0.2.99"

THIRD_PARTY: Final = "thirdparty"
THIRD_PARTY_VERSION: Final = "1.0"

#: Метки колёс: по ним видно, чьё колесо приехало.
LOCAL_MARK: Final = "local"
ATTACK_MARK: Final = "ATTACKER"
PUBLIC_MARK: Final = "public"
TAMPERED_MARK: Final = "TAMPERED"

PYTHON_SERIES: Final = "3.13"
STEP_TIMEOUT_SECONDS: Final = 300

#: Переменные оператора, которые увели бы uv к чужому индексу, кэшу или окружению.
LEAKING_PREFIXES: Final = ("UV_",)
LEAKING_VARIABLES: Final = frozenset({"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX"})
KEPT_UV_VARIABLES: Final = frozenset({"UV_PYTHON_INSTALL_DIR"})

#: Прежняя форма шаблона — ``find-links``: канарейка узла.
OLD_TEMPLATE_UV: Final = '[tool.uv]\nfind-links = ["wheels"]\n'


def make_wheel(
    directory: Path, name: str, version: str, mark: str, *, requires: tuple[str, ...] = ()
) -> Path:
    """Самодельное колесо ``py3-none-any``: пакет ``<имя>`` с ``MARK``, METADATA, WHEEL, RECORD."""
    stem = name.replace("-", "_")
    dist_info = f"{stem}-{version}.dist-info"
    depends = "".join(f"Requires-Dist: {item}\n" for item in requires)
    files = {
        f"{stem}/__init__.py": f"MARK = {mark!r}\n",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{depends}"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: corecrm-test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ),
    }
    record = []
    for path, content in files.items():
        digest = hashlib.sha256(content.encode()).digest()
        encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        record.append(f"{path},sha256={encoded},{len(content.encode())}")
    record.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/RECORD"] = "\n".join(record) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    wheel = directory / f"{stem}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return wheel


def fake_index(root: Path, wheels: dict[str, list[tuple[str, str]]]) -> str:
    """Simple-индекс на диске: ``simple/<имя>/index.html`` со ссылками ``file://…#sha256=``."""
    files = root / "files"
    for name, versions in wheels.items():
        links = []
        for version, mark in versions:
            wheel = make_wheel(files, name, version, mark)
            digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
            links.append(f'<a href="{wheel.as_uri()}#sha256={digest}">{wheel.name}</a>')
        page = root / "simple" / name
        page.mkdir(parents=True, exist_ok=True)
        (page / "index.html").write_text(
            "<html><body>\n" + "\n".join(links) + "\n</body></html>\n", encoding="utf-8"
        )
    return (root / "simple").as_uri()


@dataclass(frozen=True)
class Step:
    name: str
    returncode: int
    output: str

    def explain(self) -> str:
        return f"{self.name}: код {self.returncode}\n{self.output[-3000:]}"


@dataclass(frozen=True)
class Uv:
    """uv на поддельном индексе: свой кэш, без переменных оператора, без скачивания Python."""

    executable: str
    index: str
    cache: Path

    def env(self) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if (not key.upper().startswith(LEAKING_PREFIXES) or key.upper() in KEPT_UV_VARIABLES)
            and key.upper() not in LEAKING_VARIABLES
        }
        env["UV_DEFAULT_INDEX"] = self.index
        env["UV_PYTHON_DOWNLOADS"] = "never"
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def run(self, name: str, *args: str, cwd: Path) -> Step:
        result = subprocess.run(
            [self.executable, *args, "--cache-dir", str(self.cache), "--python", PYTHON_SERIES],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT_SECONDS,
            env=self.env(),
            check=False,
        )
        return Step(name, result.returncode, result.stdout + result.stderr)

    def mark(self, project: Path, module: str) -> str:
        """``MARK`` модуля из окружения проекта (``.venv``), вне репозитория."""
        python = project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        result = subprocess.run(
            [str(python), "-c", f"import {module}; print({module}.MARK)"],
            cwd=project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT_SECONDS,
            env=self.env(),
            check=False,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        return result.stdout.strip()


@pytest.fixture
def uv(tmp_path: Path) -> Uv:
    executable = shutil.which("uv")
    if executable is None:
        pytest.fail("uv не найден в PATH: атаку нечем воспроизвести — красный, а не пропуск")
    index = fake_index(
        tmp_path / "public",
        {
            "corecrm": [(ATTACK_SKELETON, ATTACK_MARK)],
            THIRD_PARTY: [(THIRD_PARTY_VERSION, PUBLIC_MARK)],
            ENGINE: [(ATTACK_ENGINE, ATTACK_MARK)],
        },
    )
    return Uv(executable, index, tmp_path / "uv-cache")


def locked(project: Path, name: str) -> dict[str, Any]:
    lock = tomllib.loads((project / "uv.lock").read_text("utf-8"))
    (entry,) = [package for package in lock["package"] if package["name"] == name]
    return dict(entry)


def template_copy(root: Path, uv_section: str | None = None) -> Path:
    """Копия шаблона с локальным ``corecrm`` в ``wheels/`` и сторонней зависимостью.

    ``uv_section`` — замена хвоста манифеста от первой таблицы ``[tool.uv…`` (канарейка).
    """
    layer = root / "layer"
    shutil.copytree(
        TEMPLATE,
        layer,
        ignore=shutil.ignore_patterns(
            "*.whl", "*.sha256", "dist", ".venv", "uv.lock", "__pycache__"
        ),
    )
    manifest = layer / "pyproject.toml"
    text = manifest.read_text("utf-8")
    pin = f'    "corecrm=={SERIES}.*",\n'
    assert text.count(pin) == 1, f"пин серии {SERIES} в шаблоне не найден: форма шаблона сменилась"
    text = text.replace(pin, pin + f'    "{THIRD_PARTY}=={THIRD_PARTY_VERSION}",\n')
    if uv_section is not None:
        # Заголовок таблицы — с начала строки: в комментариях [project] имя тоже встречается.
        header = re.search(r"^\[\[?tool\.uv", text, flags=re.MULTILINE)
        assert header is not None, "в манифесте шаблона нет таблицы [tool.uv…]"
        text = text[: header.start()] + uv_section
    manifest.write_text(text, encoding="utf-8")
    make_wheel(layer / "wheels", "corecrm", LOCAL_SKELETON, LOCAL_MARK)
    return layer


def skeleton_from_the_index_problems(layer: Path) -> list[str]:
    """Что лок шаблона взял не так: наше имя с индекса, стороннее — не с индекса."""
    problems: list[str] = []
    skeleton = locked(layer, "corecrm")
    if skeleton["version"] != LOCAL_SKELETON or skeleton["source"] != {"registry": "wheels"}:
        problems.append(
            f"corecrm {skeleton['version']} из {skeleton['source']} — наше имя пришло с "
            f"публичного индекса вместо wheels/ (подмена зависимости, D-12-09): опубликованный "
            f"corecrm {ATTACK_SKELETON} той же серии выиграл у локального {LOCAL_SKELETON}"
        )
    third = locked(layer, THIRD_PARTY)
    if third["source"] == {"registry": "wheels"}:
        problems.append(f"{THIRD_PARTY} взят из wheels/, а сторонние обязаны идти с индекса")
    return problems


def test_the_template_resolves_the_local_skeleton_against_a_higher_published_one(
    uv: Uv, tmp_path: Path
) -> None:
    """Плоский индекс шаблона: ``corecrm`` — из ``wheels/``, ``thirdparty`` — с индекса."""
    layer = template_copy(tmp_path)
    lock = uv.run("uv lock", "lock", cwd=layer)
    assert lock.returncode == 0, lock.explain()
    problems = skeleton_from_the_index_problems(layer)
    assert problems == [], "\n".join(problems)
    assert locked(layer, THIRD_PARTY)["version"] == THIRD_PARTY_VERSION

    sync = uv.run("uv sync", "sync", "--frozen", "--no-install-project", cwd=layer)
    assert sync.returncode == 0, sync.explain()
    assert uv.mark(layer, "corecrm") == LOCAL_MARK
    assert uv.mark(layer, THIRD_PARTY) == PUBLIC_MARK


def test_the_old_find_links_form_takes_the_published_skeleton(uv: Uv, tmp_path: Path) -> None:
    """Канарейка: прежняя ``find-links`` — выбран ``corecrm`` с индекса, и правило это видит."""
    layer = template_copy(tmp_path, OLD_TEMPLATE_UV)
    assert "[[tool.uv.index]]" not in (layer / "pyproject.toml").read_text("utf-8")
    lock = uv.run("uv lock", "lock", cwd=layer)
    assert lock.returncode == 0, lock.explain()
    problems = skeleton_from_the_index_problems(layer)
    assert len(problems) == 1 and ATTACK_SKELETON in problems[0], problems
    sync = uv.run("uv sync", "sync", "--frozen", "--no-install-project", cwd=layer)
    assert sync.returncode == 0, sync.explain()
    assert uv.mark(layer, "corecrm") == ATTACK_MARK


def worker_copy(root: Path) -> tuple[Path, Path]:
    """Минимальный проект по форме воркера: движок — источником-путём на самодельное колесо."""
    project = root / "worker"
    wheel = make_wheel(project / "wheels", ENGINE, LOCAL_ENGINE, LOCAL_MARK)
    (project / "pyproject.toml").write_text(
        "[project]\n"
        'name = "engine-probe"\n'
        'version = "0.0.0"\n'
        'requires-python = ">=3.13,<3.14"\n'
        f'dependencies = ["{ENGINE}==0.2.*"]\n\n'
        "[tool.uv]\n"
        "package = false\n\n"
        "[tool.uv.sources]\n"
        f'{ENGINE} = {{ path = "wheels/{wheel.name}" }}\n',
        encoding="utf-8",
    )
    return project, wheel


def test_the_engine_path_source_locks_the_hash_and_refuses_other_bytes(
    uv: Uv, tmp_path: Path
) -> None:
    """Источник-путь: лок держит sha256 колеса; подменённые байты — «Hash mismatch»."""
    project, wheel = worker_copy(tmp_path)
    lock = uv.run("uv lock", "lock", cwd=project)
    assert lock.returncode == 0, lock.explain()
    entry = locked(project, ENGINE)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert entry["version"] == LOCAL_ENGINE, entry
    assert entry["source"] == {"path": f"wheels/{wheel.name}"}, entry["source"]
    assert entry["wheels"] == [{"filename": wheel.name, "hash": f"sha256:{digest}"}], entry

    sync = uv.run("uv sync --frozen", "sync", "--frozen", cwd=project)
    assert sync.returncode == 0, sync.explain()
    assert uv.mark(project, "ramcrusher_engine") == LOCAL_MARK

    # Подмена: то же имя, другие байты. Свежее окружение, тот же (тёплый) кэш.
    shutil.rmtree(project / ".venv")
    wheel.unlink()
    make_wheel(wheel.parent, ENGINE, LOCAL_ENGINE, TAMPERED_MARK)
    refused = uv.run("uv sync --frozen (подмена)", "sync", "--frozen", cwd=project)
    assert refused.returncode != 0, refused.explain()
    assert "hash mismatch" in refused.output.lower(), refused.explain()
    assert digest in refused.output, refused.explain()
