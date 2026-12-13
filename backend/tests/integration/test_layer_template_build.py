"""Критерий 1 фазы 12 (PLAT-06), медленная половина: слой заказчика ставится против КОЛЕСА.

Статическая половина (`tests/boundary/test_delivery_boundary.py`) доказывает, что в
образце слоя нет копии скелета и что пин равен серии. Она не доказывает главного:
что образец вообще СОБИРАЕТСЯ против колеса и что скелет в нём исполняется из
колеса. Этот модуль делает то, что сделает заказчик, — в чистом окружении:

* T1 — ``uv build --wheel`` из ``backend/`` с ограничениями сборки
  (``--build-constraints build-constraints.txt --require-hashes``, ``IN-D06``) даёт
  ровно одно колесо версии ``corecrm.__version__`` (имя сверяется с домом версии, не
  с литералом);
* T2 — шаги README шаблона (план 12.1-04, критерий 21 § Phase 12.1, ``D-12-09``):
  колесо кладётся в ``wheels/`` копии образца, рядом — его сумма, записанная
  ``sha256sum`` (так её пишет поставка, RUNBOOK «Слой заказчика в контуре»);
  ``sh verify-wheels.sh wheels`` — код 0; ``uv lock`` — ``corecrm`` в локе из
  ``wheels`` версии колеса, сторонние — с индекса; ``uv venv`` + ``uv pip install .``
  ИЗ КАТАЛОГА СЛОЯ, без источника колеса в командной строке: ``corecrm`` берётся из
  плоского индекса ``local`` самого образца. Замер 12.1-04: ``uv pip install .`` чтит
  ``[[tool.uv.index]]`` и ``[tool.uv.sources]`` проекта — с поддельным индексом,
  несущим ``corecrm`` 0.4.99, поставился локальный 0.4.0 (прежняя форма поставила
  0.4.99). Подменённое колесо того же имени роняет гейт на сверке, а не на импорте
  (узел ``test_t6``);
* T3 — ``corecrm`` и ``customer_layer`` импортируются из ``site-packages`` чистого
  окружения, а не из дерева исходников;
* T4 — ``schema_head()`` из колеса равен голове дерева, и
  ``delivery_root()`` указывает в ``site-packages/corecrm/_delivery`` (план 12-04:
  миграции едут в колесе, `Pitfall 1`);
* T5 — ``corecrm.__version__`` в окружении равен версии из имени колеса.

**Окружение ребёнка очищено** (:data:`LEAKING_VARIABLES`): ``VIRTUAL_ENV`` и
``PYTHONPATH`` увели бы ``import corecrm`` в дерево, ``CORECRM_MIGRATIONS_PATH`` —
резолвер поставки в чужой каталог, а ``UV_FIND_LINKS``/индексы оператора дали бы
установке колесо из чужого источника — зелёный за чужую причину.

**``--refresh-package corecrm`` несущий, и сверка его не заменяет.** Замер плана 12-05
(uv 0.7.12): колесо с ТЕМ ЖЕ именем файла и другим содержимым ставится из кэша uv —
подсаженный в архив файл в окружение не приехал; с флагом — приехал. Замер 12.1-04
повторил это для плоского индекса: после подмены байтов (и честной новой суммы)
``uv sync`` поставил ПРЕЖНЕЕ содержимое из кэша, с флагом — новое. Сверка проверяет
файл в ``wheels/``, а не то, что uv достанет из кэша. Имя колеса не меняется от правки
кода (``corecrm-0.4.0-…``), так что без флага гейт мог бы проверять прошлое колесо.

Модуль медленный (маркер ``slow``): сборка, venv и установка — десятки секунд и
~54 МБ во временном каталоге, который удаляется после модуля. Отсутствие ``uv`` —
красный с текстом, а не пропуск: гейт, который молча не запускается, зелен по
построению.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

import corecrm
from corecrm.cli import schema_head

pytestmark = [pytest.mark.slow]

REPO: Final = Path(__file__).resolve().parents[3]
BACKEND_ROOT: Final = REPO / "backend"
SKELETON_SOURCES: Final = BACKEND_ROOT / "src"
TEMPLATE: Final = REPO / "customer-layer-template"

#: Сборка колеса скелета — с ограничениями сборки (``IN-D06``), как в образе и в RUNBOOK.
BUILD_CONSTRAINTS: Final = ("--build-constraints", "build-constraints.txt", "--require-hashes")

#: Сверка шаблона — ``sh verify-wheels.sh wheels`` из каталога слоя (README шаблона).
VERIFY: Final = ("sh", "verify-wheels.sh", "wheels")
VERIFIED: Final = "verify-wheels: OK"

#: Потолок одного шага. Замер исследования: сборка 2,3 с, venv + установка 29 с
#: с тёплым кэшем uv; холодный кэш качает ~54 МБ зависимостей.
STEP_TIMEOUT_SECONDS: Final = 900

#: Python серии, которую объявляют оба манифеста (``requires-python``).
PYTHON_SERIES: Final = "3.13"

#: Переменные оператора, с которыми проверка шла бы мимо предмета (докстрока модуля).
LEAKING_VARIABLES: Final = frozenset(
    {
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "PYTHONHOME",
        "CORECRM_MIGRATIONS_PATH",
        "UV_PROJECT_ENVIRONMENT",
        "UV_FIND_LINKS",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "UV_DEFAULT_INDEX",
    }
)


@dataclass(frozen=True)
class Step:
    """Один подпроцесс гейта: что запускали, чем кончилось, сколько длилось."""

    name: str
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    seconds: float

    def explain(self) -> str:
        return (
            f"{self.name}: код {self.returncode} за {self.seconds:.1f} с\n"
            f"команда: {' '.join(self.args)}\n"
            f"stdout:\n{self.stdout[-3000:]}\nstderr:\n{self.stderr[-3000:]}"
        )


@dataclass(frozen=True)
class LayerInstall:
    """Итог сборки и установки — общий для всех узлов модуля."""

    root: Path
    venv_dir: Path
    python: Path
    build: Step
    wheels: tuple[Path, ...]
    verify: Step | None
    lock: Step | None
    venv: Step | None
    install: Step | None


def _child_env() -> dict[str, str]:
    """Окружение ребёнка: без переменных-утечек, вывод ребёнка-Python — UTF-8.

    ``PYTHONIOENCODING`` задаётся ПРИСВАИВАНИЕМ (`D-12-01`): ``setdefault`` оставил
    бы кодировку оператора, а чтение ниже идёт как ``utf-8``.
    """
    env = {key: value for key, value in os.environ.items() if key.upper() not in LEAKING_VARIABLES}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run(name: str, args: list[str], *, cwd: Path) -> Step:
    started = time.perf_counter()
    result = subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=STEP_TIMEOUT_SECONDS,
        env=_child_env(),
        check=False,
    )
    return Step(
        name=name,
        args=tuple(args),
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        seconds=time.perf_counter() - started,
    )


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _size_mb(root: Path) -> float:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for filename in filenames:
            path = Path(dirpath) / filename
            if not path.is_symlink():
                total += path.stat().st_size
    return total / (1024 * 1024)


def layer_with_wheel(layer: Path, wheel: Path) -> Path:
    """Копия образца, колесо скелета в ``wheels/`` и сумма рядом — как их кладёт поставка.

    Копия БЕЗ чужих колёс и сумм: в ``wheels/`` рабочего дерева может лежать колесо,
    положенное руками, — гейт ставит только что собранное. Сумма пишется ``sha256sum``
    в каталоге колеса — командой RUNBOOK, а не вычислением гейта.
    """
    shutil.copytree(
        TEMPLATE,
        layer,
        ignore=shutil.ignore_patterns(
            "*.whl", "*.sha256", "dist", ".venv", "uv.lock", "__pycache__"
        ),
    )
    shutil.copy2(wheel, layer / "wheels" / wheel.name)
    summed = _run(
        "sha256sum (поставка)",
        ["sh", "-c", 'cd wheels && sha256sum "$1" > "$1.sha256"', "sh", wheel.name],
        cwd=layer,
    )
    assert summed.returncode == 0, summed.explain()
    return layer


@pytest.fixture(scope="module")
def layer_install(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LayerInstall]:
    """Колесо скелета → чистое venv → образец слоя против колеса. Каталог удаляется."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail(
            "uv не найден в PATH: гейт критерия 1 собирает колесо и окружение именно им "
            "(тот же uv, что у образа). Это красный, а не пропуск.",
            pytrace=False,
        )

    root = tmp_path_factory.mktemp("layer-template").resolve()
    venv_dir = root / "venv"
    python = _venv_python(venv_dir)
    try:
        build = _run(
            "uv build --wheel",
            [uv, "build", "--wheel", *BUILD_CONSTRAINTS, "--out-dir", str(root / "dist")],
            cwd=BACKEND_ROOT,
        )
        wheels = tuple(sorted((root / "dist").glob("*.whl")))
        verify: Step | None = None
        lock: Step | None = None
        venv: Step | None = None
        install: Step | None = None
        if build.returncode == 0 and len(wheels) == 1:
            layer = layer_with_wheel(root / "layer", wheels[0])
            verify = _run("sh verify-wheels.sh wheels", list(VERIFY), cwd=layer)
            if verify.returncode == 0:
                lock = _run("uv lock (layer)", [uv, "lock", "--python", PYTHON_SERIES], cwd=layer)
            venv = _run(
                "uv venv",
                [uv, "venv", str(venv_dir), "--python", PYTHON_SERIES],
                cwd=root,
            )
            if venv.returncode == 0 and verify.returncode == 0:
                # Без источника в командной строке: колесо обязан найти плоский индекс
                # `local` образца (`[[tool.uv.index]]` + `[tool.uv.sources]`).
                install = _run(
                    "uv pip install (layer)",
                    [
                        uv,
                        "pip",
                        "install",
                        "--python",
                        str(python),
                        "--refresh-package",
                        "corecrm",
                        ".",
                    ],
                    cwd=layer,
                )

        # Только ASCII: печать может уйти мимо перехвата (`-s`) в консоль cp1251.
        print(f"[layer-template] uv build --wheel: {build.seconds:.1f} s")
        if lock is not None:
            print(f"[layer-template] uv lock (layer): {lock.seconds:.1f} s")
        if venv is not None:
            print(f"[layer-template] uv venv: {venv.seconds:.1f} s")
        if install is not None:
            print(f"[layer-template] uv pip install (layer): {install.seconds:.1f} s")
        if venv_dir.is_dir():
            print(f"[layer-template] clean venv size: {_size_mb(venv_dir):.1f} MB")

        yield LayerInstall(
            root=root,
            venv_dir=venv_dir,
            python=python,
            build=build,
            wheels=wheels,
            verify=verify,
            lock=lock,
            venv=venv,
            install=install,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _installed(layer: LayerInstall) -> LayerInstall:
    """Узлы T3–T5 имеют смысл только на поставленном слое; иначе — громкий отказ."""
    assert layer.install is not None and layer.install.returncode == 0, (
        "слой не поставлен — см. узлы T1/T2 этого модуля"
    )
    return layer


def _in_venv(layer: LayerInstall, code: str) -> dict[str, str]:
    """Выполнить ``code`` интерпретатором чистого окружения ВНЕ репозитория; JSON из stdout."""
    step = _run("python (clean venv)", [str(layer.python), "-c", code], cwd=layer.root)
    assert step.returncode == 0, step.explain()
    payload: dict[str, str] = json.loads(step.stdout.strip().splitlines()[-1])
    return payload


def test_t1_the_skeleton_builds_exactly_one_wheel_of_its_version(
    layer_install: LayerInstall,
) -> None:
    """T1: одно колесо, имя — из дома версии ``corecrm.__version__``."""
    assert layer_install.build.returncode == 0, layer_install.build.explain()
    names = [wheel.name for wheel in layer_install.wheels]
    assert names == [f"corecrm-{corecrm.__version__}-py3-none-any.whl"], names


def test_t2_the_template_installs_into_a_clean_venv_against_the_wheel(
    layer_install: LayerInstall,
) -> None:
    """T2: сверка суммы — код 0; лок берёт ``corecrm`` из ``wheels``; установка — код 0."""
    assert layer_install.verify is not None, "колесо не собрано — сверка не запускалась (см. T1)"
    assert layer_install.verify.returncode == 0, layer_install.verify.explain()
    assert VERIFIED in layer_install.verify.stdout, layer_install.verify.explain()

    assert layer_install.lock is not None and layer_install.lock.returncode == 0, (
        layer_install.lock.explain() if layer_install.lock else "uv lock не запускался"
    )
    lock = tomllib.loads((layer_install.root / "layer" / "uv.lock").read_text("utf-8"))
    (skeleton,) = [package for package in lock["package"] if package["name"] == "corecrm"]
    assert skeleton["source"] == {"registry": "wheels"}, (
        f"corecrm в локе слоя из {skeleton['source']}, а не из плоского индекса wheels/ (D-12-09)"
    )
    assert skeleton["version"] == corecrm.__version__, skeleton["version"]
    third_party = [
        package["source"]
        for package in lock["package"]
        if package["name"] in {"fastapi", "psycopg", "alembic"}
    ]
    assert len(third_party) == 3 and all(
        source.get("registry", "").startswith("https://") for source in third_party
    ), f"сторонние зависимости обязаны идти с индекса по локу: {third_party}"

    assert layer_install.venv is not None, "колесо не собрано — venv не создавался (см. T1)"
    assert layer_install.venv.returncode == 0, layer_install.venv.explain()
    assert layer_install.install is not None, "установка не запускалась"
    assert layer_install.install.returncode == 0, layer_install.install.explain()


def test_t3_the_skeleton_and_the_layer_import_from_site_packages(
    layer_install: LayerInstall,
) -> None:
    """T3: ``corecrm`` и ``customer_layer`` — из ``site-packages`` чистого venv, не из дерева."""
    layer = _installed(layer_install)
    found = _in_venv(
        layer,
        "import corecrm, customer_layer, json, pathlib; print(json.dumps({"
        "'corecrm': str(pathlib.Path(corecrm.__file__).resolve()), "
        "'layer': str(pathlib.Path(customer_layer.__file__).resolve())}))",
    )
    venv = layer.venv_dir.resolve()
    for name, location in found.items():
        path = Path(location)
        assert path.is_relative_to(venv), f"{name} импортирован не из чистого venv: {path}"
        assert "site-packages" in path.parts, f"{name} не из site-packages: {path}"
        assert not path.is_relative_to(REPO), (
            f"{name} исполняется из репозитория, а не из колеса: {path}"
        )


def test_t4_the_wheel_answers_the_schema_head_from_its_own_delivery_files(
    layer_install: LayerInstall,
) -> None:
    """T4: ``schema_head()`` колеса = голова дерева; ``delivery_root()`` — внутри колеса."""
    layer = _installed(layer_install)
    found = _in_venv(
        layer,
        "import json; from corecrm.cli import schema_head; "
        "from corecrm.delivery import delivery_root; "
        "print(json.dumps({'head': schema_head(), 'delivery': str(delivery_root().resolve())}))",
    )
    assert found["head"] == schema_head(), (
        f"голова схемы из колеса {found['head']!r} != голова дерева {schema_head()!r}"
    )
    delivery = Path(found["delivery"])
    assert delivery.is_relative_to(layer.venv_dir.resolve()), (
        f"файлы поставки найдены не в колесе: {delivery}"
    )
    assert delivery.parts[-3:] == ("site-packages", "corecrm", "_delivery"), delivery


def test_t5_the_installed_version_is_the_version_in_the_wheel_name(
    layer_install: LayerInstall,
) -> None:
    """T5: ``corecrm.__version__`` в чистом venv = версия из имени собранного колеса."""
    layer = _installed(layer_install)
    assert len(layer.wheels) == 1, [wheel.name for wheel in layer.wheels]
    wheel_version = layer.wheels[0].name.split("-")[1]
    found = _in_venv(layer, "import corecrm, json; print(json.dumps({'v': corecrm.__version__}))")
    assert found["v"] == wheel_version, (found["v"], wheel_version)


def test_t6_a_same_name_skeleton_wheel_with_other_bytes_stops_at_the_check(
    layer_install: LayerInstall, tmp_path: Path
) -> None:
    """T6: колесо скелета того же имени с другими байтами — отказ СВЕРКИ с именем файла.

    Сумма — честная сумма собранного колеса (как из поставки), колесо в ``wheels/`` —
    с одним изменённым байтом. Гейт обязан упасть на ``verify-wheels.sh``, до ``uv``.
    """
    assert layer_install.build.returncode == 0 and len(layer_install.wheels) == 1, (
        "колесо не собрано — см. T1"
    )
    wheel = layer_install.wheels[0]
    layer = layer_with_wheel(tmp_path / "layer", wheel)
    planted = layer / "wheels" / wheel.name
    payload = bytearray(planted.read_bytes())
    payload[len(payload) // 2] ^= 0xFF
    planted.write_bytes(bytes(payload))
    refused = _run("sh verify-wheels.sh wheels (подмена)", list(VERIFY), cwd=layer)
    assert refused.returncode != 0, refused.explain()
    assert wheel.name in refused.stderr and VERIFIED not in refused.stdout, refused.explain()
