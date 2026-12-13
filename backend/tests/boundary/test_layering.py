"""PLAT-04: направление импортов проверяется машиной, а не ревью.

Здесь два теста, и второй важнее первого.

Первый гоняет `lint-imports` и требует нулевого кода возврата — это и есть
требование PLAT-04.

Второй утверждает состав самих контрактов. Причина: **контракт легче ослабить,
чем соблюсти**. Разработчик, которому мешает запрет, с гораздо большей
вероятностью допишет модуль в `exhaustive_ignores` или вычеркнет `psycopg` из
списка запретов, чем разберёт протёкший импорт. Первый тест на такое ослабление
останется зелёным — граница исчезнет молча. Поэтому ослабление обязано краснеть
так же, как нарушение (угроза T-01-02-02).

Асимметрия проверок намеренная:

* ``exhaustive_ignores`` сверяется **на точное равенство** — каждая новая запись
  выводит подпакет из-под контракта слоёв, то есть является ослаблением;
* ``forbidden_modules`` сверяется **на включение** — удаление имени ослабляет
  границу и краснеет, добавление нового запрета усиливает её и проходит.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Final

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = BACKEND_ROOT / "pyproject.toml"

ROOT_PACKAGE = "corecrm"

#: Слои сверху вниз. Порядок — часть контракта: он и задаёт направление импортов.
EXPECTED_LAYERS = ("api", "adapters", "app", "domain")

#: Прямые модули пакета, выведенные из-под контракта слоёв. Список закрытый.
#:
#: `cli`, `preflight`, `seed` — точки входа: они по определению видят все слои.
#: `settings`, `logging` — конфигурация процесса: её читает и точка входа, и
#: адаптер, поэтому уровня в стопке у неё нет. Обе пары исключений объявлены в
#: `pyproject.toml` вместе с объяснением; здесь они заморожены, чтобы список не
#: рос по одному модулю за раз.
#:
#: `delivery` (план `12-04`) — резолвер файлов поставки вне стопки слоёв: его
#: читают `cli` и `app.documents.report`. Это конфигурация установки того же
#: рода, что `settings` (окружение и раскладка файлов колеса), и только stdlib.
#: Добавлен одной правкой с `exhaustive_ignores` в `pyproject.toml`.
EXPECTED_EXHAUSTIVE_IGNORES = frozenset(
    {"cli", "preflight", "seed", "settings", "logging", "delivery"}
)

#: Инфраструктура, которую домен и приложение не импортируют. `llama_cpp`,
#: `service`, `ramcrusher` стоят здесь **до** появления движка: запрет,
#: добавленный до появления соблазна, стоит одну строку, добавленный после —
#: разбор импортов.
EXPECTED_FORBIDDEN_FOR_DOMAIN_AND_APP = frozenset(
    {
        "fastapi",
        "starlette",
        "uvicorn",
        "psycopg",
        "psycopg_pool",
        "sqlalchemy",
        "alembic",
        "nats",
        "grpc",
        "llama_cpp",
        "service",
        "ramcrusher",
        "httpx",
        "requests",
    }
)

#: Домен не знает даже про pydantic: модель предметной области переживает смену
#: библиотеки валидации, а не наоборот.
EXPECTED_FORBIDDEN_FOR_DOMAIN = frozenset(
    {"pydantic", "corecrm.app", "corecrm.adapters", "corecrm.api"}
)

EXPECTED_CONTRACT_COUNT = 5


def _config() -> dict[str, object]:
    return tomllib.loads(PYPROJECT.read_text("utf-8"))["tool"]["importlinter"]  # type: ignore[index,no-any-return]


def _contracts() -> list[dict[str, object]]:
    return _config()["contracts"]  # type: ignore[index,return-value]


def _relative(name: str) -> str:
    """Привести `corecrm.api` и `api` к одной форме.

    import-linter принимает обе записи: полные имена — когда `containers` не
    задан, относительные — когда задан. Тест обязан проверять смысл контракта, а
    не выбранную форму записи.
    """
    prefix = f"{ROOT_PACKAGE}."
    return name[len(prefix) :] if name.startswith(prefix) else name


def _contract_by_type(contract_type: str, **match: object) -> dict[str, object]:
    found = [
        contract
        for contract in _contracts()
        if contract.get("type") == contract_type
        and all(contract.get(key) == value for key, value in match.items())
    ]
    assert len(found) == 1, f"ожидался ровно один контракт {contract_type} {match}, найдено {found}"
    return found[0]


def _lint_imports_executable() -> Path:
    """Путь к `lint-imports` рядом с текущим интерпретатором.

    Ищем в каталоге `sys.executable` (`.venv/Scripts` на Windows, `.venv/bin` на
    Linux), а не в PATH: тест обязан гонять тот же import-linter, что и быстрый
    прогон, а не случайный из другого окружения.
    """
    found = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    assert found is not None, (
        "lint-imports не найден рядом с интерпретатором "
        f"{sys.executable} — контракты PLAT-04 не исполняются"
    )
    return Path(found)


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def test_import_contracts_hold() -> None:
    """PLAT-04. Ненулевой код возврата — нарушенное направление импортов."""
    result = subprocess.run(
        [str(_lint_imports_executable())],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        check=False,
        # Имена контрактов кириллические; на Windows кодовая страница консоли не
        # UTF-8, и без явного указания вывод пришёл бы мохибейком именно в тот
        # момент, когда он нужен — в сообщении о падении.
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    )
    report = _decode(result.stdout) + _decode(result.stderr)
    assert result.returncode == 0, f"lint-imports вернул {result.returncode}:\n{report}"


def test_contract_set_is_not_silently_weakened() -> None:
    """Ослабление контракта краснеет так же, как его нарушение (T-01-02-02)."""
    contracts = _contracts()
    names = [contract.get("name") for contract in contracts]
    assert len(contracts) == EXPECTED_CONTRACT_COUNT, (
        f"контрактов должно быть {EXPECTED_CONTRACT_COUNT}, объявлено {len(contracts)}: {names}"
    )

    assert _config().get("root_package") == ROOT_PACKAGE
    # Без этого флага import-linter отказывается строить граф с внешними
    # запретами — то есть половина контрактов не исполнялась бы.
    assert _config().get("include_external_packages") is True, (
        "include_external_packages выключен — внешние запреты не исполняются"
    )

    layers = _contract_by_type("layers")
    assert tuple(_relative(layer) for layer in layers["layers"]) == EXPECTED_LAYERS  # type: ignore[union-attr]
    assert layers.get("exhaustive") is True, (
        "exhaustive выключен — новый подпакет corecrm пройдёт мимо контракта слоёв"
    )
    ignores = {_relative(name) for name in layers.get("exhaustive_ignores", [])}  # type: ignore[union-attr]
    assert ignores == set(EXPECTED_EXHAUSTIVE_IGNORES), (
        "состав exhaustive_ignores изменился: "
        f"лишние {sorted(ignores - EXPECTED_EXHAUSTIVE_IGNORES)}, "
        f"пропавшие {sorted(EXPECTED_EXHAUSTIVE_IGNORES - ignores)}"
    )

    infrastructure = _contract_by_type(
        "forbidden", source_modules=["corecrm.domain", "corecrm.app"]
    )
    declared = set(infrastructure["forbidden_modules"])  # type: ignore[arg-type]
    missing = EXPECTED_FORBIDDEN_FOR_DOMAIN_AND_APP - declared
    assert not missing, f"из запретов домена и приложения вычеркнуто: {sorted(missing)}"

    domain_only = _contract_by_type("forbidden", source_modules=["corecrm.domain"])
    missing_domain = EXPECTED_FORBIDDEN_FOR_DOMAIN - set(domain_only["forbidden_modules"])  # type: ignore[arg-type]
    assert not missing_domain, f"из запретов домена вычеркнуто: {sorted(missing_domain)}"

    write_path = _contract_by_type("forbidden", source_modules=["corecrm.api"])
    assert "corecrm.adapters.db.repositories" in write_path["forbidden_modules"]  # type: ignore[operator]

    independence = _contract_by_type("independence")
    assert set(independence["modules"]) == {"corecrm.preflight", "corecrm.seed"}  # type: ignore[arg-type]


#: Каталоги исходников, в которых ищется расширение видимости до всего тенанта.
_SOURCE_ROOT = BACKEND_ROOT / "src" / "corecrm"

#: Единственное место, где слово ``tenant`` в этом смысле разрешено, — объявление
#: самого слота. Файл называется поимённо: белый список из одного пути дешевле,
#: чем разбор того, что именно нашлось.
_VISIBILITY_SCOPE_DECLARATION = "adapters/db/uow.py"


#: Кому разрешено ставить ``visibility_scope="tenant"`` и сколько раз.
#:
#: История границы: фаза 1 запрещала расширение видимости ВООБЩЕ («слот D-19
#: не ставится никогда»), фаза 2 запрет не тронула (воркер индексации живёт
#: отдельным пакетом и ставит GUC своим соединением), фаза 3 переобъявила его
#: планом 03-06: ingest — прямое назначение D-19, он разбирает входящее ДО
#: того, как стало ясно, чьё оно. Расширение сосредоточено в ОДНОЙ функции
#: ``cli._ingest_uow`` — второе вхождение в том же файле красит гейт так же,
#: как вхождение в любом другом.
#:
#: Второй носитель приехал планом 05-04 и тем же путём — письменно, а не
#: молчанием. Шина открывает транзакцию актора-агента в scope ``tenant``
#: (D-19 называет агента прямо): учётка агента ``manager_id=None``, поддерева
#: у неё нет, и в scope ``user`` предикат ``app.can_see`` отдал бы ноль — агент
#: не увидел бы ни одного факта и не смог бы записать собственное предложение.
#: Как и у первого носителя, расширение сосредоточено в ОДНОЙ функции
#: (``CommandBus._uow``), и по той же причине: три места вызова были бы формально
#: разрешены счётом, а по существу — тремя местами, где правило можно изменить.
_TENANT_SCOPE_CALL_SITES: Final[dict[str, int]] = {"cli.py": 1, "app/bus.py": 1}


def test_no_call_widens_visibility_to_the_whole_tenant() -> None:
    """D-19: слот ``app.visibility_scope = 'tenant'`` ставится ровно объявленными.

    Переобъявлено планом 03-06 (прежняя редакция — «в фазе 1 не ставится
    НИКОГДА» — исполнила назначение: первый законный носитель D-19 пришёл к
    красному гейту и переписал его письменно, а не унаследовал молчание).
    Слот отменяет всю модель видимости целиком, и поставить его можно из
    любого места, где открывается транзакция, — поэтому гейт остался
    механическим: перечень носителей И точное число вхождений у каждого;
    лишнее вхождение в разрешённом файле — то же нарушение, что в любом
    другом.

    Переобъявлено ВТОРОЙ раз планом 05-04, и абзац выше не переписан
    намеренно: история границы — часть её ценности, и читатель обязан видеть,
    что расширение накапливалось по одному носителю с доводом на каждого, а не
    было разрешено однажды и навсегда. Второй носитель — ``CommandBus._uow``:
    транзакция актора-агента, D-19 называет агента прямым текстом.

    Объявление самого слота исключено поимённо — правило, красное на
    объявлении того, что оно охраняет, сначала сужают, а потом выключают
    (Pitfall 5).
    """
    found: dict[str, int] = {}
    offenders: list[str] = []
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        relative = path.relative_to(_SOURCE_ROOT).as_posix()
        if relative == _VISIBILITY_SCOPE_DECLARATION:
            continue
        for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
            code = line.split("#", maxsplit=1)[0]
            if 'visibility_scope="tenant"' in code or "visibility_scope='tenant'" in code:
                found[relative] = found.get(relative, 0) + 1
                if relative not in _TENANT_SCOPE_CALL_SITES:
                    offenders.append(f"{relative}:{number}: {line.strip()}")

    assert offenders == [], (
        "видимость расширена до всего тенанта вне объявленных носителей:\n  "
        + "\n  ".join(offenders)
        + "\n\nНоситель добавляется в _TENANT_SCOPE_CALL_SITES письменно, с причиной."
    )
    assert found == _TENANT_SCOPE_CALL_SITES, (
        f"число вхождений разошлось с объявленным: {found} != {_TENANT_SCOPE_CALL_SITES}. "
        "Расширение видимости живёт в одной функции на носителя (cli._ingest_uow, "
        "CommandBus._uow) — второе место в том же файле означает тот же дефект."
    )


def test_the_visibility_scope_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: гейт, не проверяющий себя, неотличим от выключенного."""
    probe = tmp_path / "probe.py"
    probe.write_text('database.unit_of_work(actor, visibility_scope="tenant")\n', "utf-8")
    hits = [
        line
        for line in probe.read_text("utf-8").splitlines()
        if 'visibility_scope="tenant"' in line.split("#", maxsplit=1)[0]
    ]
    assert len(hits) == 1, "образец гейта перестал совпадать с расширением видимости"
