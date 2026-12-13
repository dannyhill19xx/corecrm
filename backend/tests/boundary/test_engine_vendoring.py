"""ENGINE-03: скелет зависит от движка версионным колесом, а не копией исходников.

Копия исходников `ramcrusher-engine` внутри дерева кладёт чужой код в поставку
заказчика: он перестаёт обновляться, расходится с апстримом и делает
неотличимыми «мы починили у себя» и «починено в движке». Прямой порт механики из
legal-appliance, где эта граница уже стоила денег.

Требование распадается на безусловную и условную половины, и это не послабление:

* **безусловная** — вендоренной копии в дереве нет — работает уже сейчас, когда
  движок ещё не подключён;
* **условная** — объявленная зависимость пиннится как ``==0.N.*`` — пропускается
  ровно до того момента, когда зависимость появится в `pyproject.toml`.

Пиннинг минорной серии, а не диапазона: движок 0.1.x не имеет seam'а под
constrained decoding, а агент фазы 5 без него не собирается. «Свежая версия
приехала сама» — это отказ, который обнаружится на агенте, а не на обновлении.
"""

from __future__ import annotations

import importlib.util
import os
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

#: Манифесты, в которых движок МОЖЕТ быть объявлен. Их два, и это следствие
#: топологии D-16, а не дублирование: колесо движка не устанавливается рядом с
#: бэкендом (конфликт пинов `httpx` и `fastapi`, воспроизведён отказом
#: резолвера — `worker/README.md`), поэтому объявление живёт в манифесте
#: ВОРКЕРА. Читать только `backend/pyproject.toml`, как было до плана 02-11,
#: означало бы вечный `skip` при подключённом движке: требование считалось бы
#: незакрытым, а гейт пиннинга не сработал бы ни разу (Pitfall 11).
MANIFESTS = (REPO / "backend" / "pyproject.toml", REPO / "worker" / "pyproject.toml")

#: Пакеты движка, как они называются в его собственном дереве.
ENGINE_PACKAGES = ("service", "ramcrusher", "calc")

#: Дистрибутивное имя зависимости.
ENGINE_DISTRIBUTION = "ramcrusher-engine"

#: Имя пакета, под которым зависимость встаёт в окружение.
ENGINE_IMPORT_NAME = "ramcrusher_engine"

#: Чужие деревья: зависимости и служебные каталоги. Вендоринг живёт не здесь —
#: он живёт в исходниках, поэтому обход по ним только тратит время.
PRUNED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".idea",
        ".vscode",
    }
)


def vendored_engine_directories(root: Path) -> list[str]:
    """Каталоги-пакеты движка внутри ``root``, минуя чужие деревья.

    Вынесено отдельной функцией ради канареечного теста: гейт, проверяющий сам
    себя на подсаженной копии, не зависит от дисциплины исполнителя.
    """
    offenders: list[str] = []
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in PRUNED_DIRS]
        for directory in dirnames:
            if directory not in ENGINE_PACKAGES:
                continue
            candidate = Path(dirpath) / directory
            if (candidate / "__init__.py").exists():
                offenders.append(str(candidate.relative_to(root)))
    return sorted(offenders)


def test_no_vendored_engine_sources_in_the_tree() -> None:
    """Безусловная половина ENGINE-03: копии исходников движка в дереве нет."""
    offenders = vendored_engine_directories(REPO)
    assert offenders == [], f"исходники движка внутри скелета: {offenders}"


def test_no_module_named_like_the_engine_resolves_inside_the_repo() -> None:
    """Ловит вендоринг через ``sys.path`` и случайный локальный пакет с тем же именем.

    Каталог без ``__init__.py`` предыдущий тест не поймает — Python увидит его
    как namespace-пакет. Поэтому здесь проверяется и ``origin``, и список
    каталогов поиска подпакетов.
    """
    for name in (*ENGINE_PACKAGES, ENGINE_IMPORT_NAME):
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        if spec is None:
            continue

        locations = [Path(spec.origin).resolve()] if spec.origin else []
        locations += [Path(entry).resolve() for entry in (spec.submodule_search_locations or [])]

        inside = [
            str(location)
            for location in locations
            # `.venv` — это установленная зависимость, а не вендоринг: колесо
            # физически лежит внутри репозитория, и это законно.
            if location.is_relative_to(REPO) and ".venv" not in location.parts
        ]
        assert not inside, f"{name} резолвится внутри репозитория: {inside}"


def _declared_engine_requirements() -> list[str]:
    """Строки требований, объявляющие движок, из ОБОИХ манифестов продукта.

    Секции обходятся все: ``[project] dependencies``, ``[dependency-groups]`` и
    ``[project.optional-dependencies]``. Объявление, спрятанное в экстру, — это
    то же объявление; гейт, смотрящий на одну секцию, обходится переносом
    строки на соседнюю.
    """
    declared: list[str] = []
    for manifest in MANIFESTS:
        if not manifest.exists():
            continue
        config = tomllib.loads(manifest.read_text("utf-8"))
        declared += list(config.get("project", {}).get("dependencies", []))
        for extra in config.get("project", {}).get("optional-dependencies", {}).values():
            declared += [item for item in extra if isinstance(item, str)]
        for group in config.get("dependency-groups", {}).values():
            declared += [item for item in group if isinstance(item, str)]
    return [item for item in declared if item.replace("_", "-").startswith(ENGINE_DISTRIBUTION)]


def test_engine_if_declared_is_pinned_to_a_minor_series() -> None:
    """Условная половина: если движок объявлен, он пиннится как ``==0.N.*``.

    С планом ``02-11`` эта половина перестала пропускаться: движок подключён и
    объявлен в ``worker/pyproject.toml``. ``pytest.skip`` оставлен намеренно —
    он описывает состояние «движка ещё нет», в котором репозиторий уже не
    находится, но которое обязано оставаться выразимым: гейт, падающий на
    отсутствии зависимости, заставлял бы объявить её раньше времени.
    """
    declared = _declared_engine_requirements()
    if not declared:  # pragma: no cover — состояние фазы 1, пройдено планом 02-11
        pytest.skip("движок ещё не подключён — это состояние фазы 1, а не дефект")
    assert all("==0." in item and item.rstrip().endswith(".*") for item in declared), (
        f"движок должен пиннится как ==0.N.*, объявлено: {declared}"
    )


def test_the_pinning_gate_reads_the_manifest_the_engine_actually_lives_in() -> None:
    """Канарейка обхода манифестов: гейт пиннинга обязан ВИДЕТЬ объявление.

    Без этого узла «пиннинг проверен» неотличимо от «проверять было нечего»:
    ровно в этом состоянии ENGINE-03 простоял всю фазу 1 и простоял бы фазу 2,
    если бы функция продолжила читать только манифест бэкенда (Pitfall 11).
    Пропуск по пустому списку — законное состояние ТОЛЬКО до подключения движка,
    и здесь фиксируется, что оно уже пройдено.

    Переобъявлено фазой 4: движок 0.2.x — серия с агентским seam'ом
    (constrained decoding), первая, которую принимает агент фазы 5. Смена
    серии — решение, видное диффом ЭТОГО узла, а не молчаливый дрейф.
    """
    declared = _declared_engine_requirements()
    assert declared, (
        "ни один манифест не объявляет движок — гейт пиннинга снова вакуумен. "
        f"Просмотрены: {[str(path.relative_to(REPO)) for path in MANIFESTS]}"
    )
    assert any("0.2." in item for item in declared), (
        f"движок объявлен, но не в серии 0.2.x: {declared}"
    )


def test_vendoring_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: тот же обход на подсаженной копии обязан покраснеть.

    Без неё «копий нет» неотличимо от «обход ничего не смотрит» — ровно та же
    причина, по которой у сканера вокабуляра есть ``test_scanner_actually_catches``.
    """
    assert vendored_engine_directories(tmp_path) == [], "пустое дерево не может быть грязным"

    vendored = tmp_path / "backend" / "service"
    vendored.mkdir(parents=True)
    (vendored / "__init__.py").write_text("# копия исходников движка\n", encoding="utf-8")

    assert vendored_engine_directories(tmp_path) == [str(Path("backend") / "service")]

    # Каталог внутри чужого дерева вендорингом не является: колесо в .venv лежит
    # физически внутри репозитория и это законно.
    legitimate = tmp_path / ".venv" / "Lib" / "site-packages" / "service"
    legitimate.mkdir(parents=True)
    (legitimate / "__init__.py").write_text("", encoding="utf-8")
    assert vendored_engine_directories(tmp_path) == [str(Path("backend") / "service")]

    # `worker/` — второе дерево продукта (план 02-11), и обход обязан заходить
    # и туда. Именно там движок теперь и установлен, значит именно там копия
    # исходников выглядела бы правдоподобнее всего. Ветка добавлена в ту же
    # канарейку, а не отдельным узлом: «обход видит оба дерева» — одно
    # утверждение, и разваливать его на два значило бы позволить половине
    # исчезнуть незамеченной.
    in_the_worker = tmp_path / "worker" / "service"
    in_the_worker.mkdir(parents=True)
    (in_the_worker / "__init__.py").write_text("# копия исходников движка\n", encoding="utf-8")
    assert vendored_engine_directories(tmp_path) == [
        str(Path("backend") / "service"),
        str(Path("worker") / "service"),
    ]

    # А установленное колесо внутри окружения ВОРКЕРА — по-прежнему законно:
    # именно ради этой ветки README воркера требует называть окружение `.venv`.
    installed = tmp_path / "worker" / ".venv" / "Lib" / "site-packages" / "ramcrusher"
    installed.mkdir(parents=True)
    (installed / "__init__.py").write_text("", encoding="utf-8")
    assert vendored_engine_directories(tmp_path) == [
        str(Path("backend") / "service"),
        str(Path("worker") / "service"),
    ]
