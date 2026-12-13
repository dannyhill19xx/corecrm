"""`tenant configure` не монтирует в `api` корень установки и каталог с `.secrets` (`IN-D04`).

План ``12.1-24``, ревью фазы 12, область D. Обёртка монтирует КАТАЛОГ файла конфигурации в
контейнер ``api`` (``/etc/corecrm/configure``, только чтение): рядом с файлом может лежать
логотип, который файл называет путём. Оператор, держащий ``tenant.toml`` в корне установки,
отдавал бы туда и ``.secrets/db_owner_password`` (владелец, ``BYPASSRLS``) — а в этом
контейнере ``installed_now()`` импортирует и исполняет модули слоя заказчика, то есть ровно в
том контейнере, который T-01-10-02 держит без секрета владельца.

Исход — вариант «отказ» (план ``12.1-24``): монтировать только файл и логотип нельзя —
логотип назван путём внутри файла, и его каталог обёртке до разбора неизвестен. Отказ —
строкой оператора и кодом 78 ДО любого вызова ``docker run``. Сверх буквы ревью (правило 2):
предок корня установки — тот же случай, ``.secrets`` лежит в нём на уровень глубже.

Узел исполняет НАСТОЯЩУЮ обёртку прибором ``test_one_shot_journal_wrapper`` (копия в чужом
каталоге установки, ``docker`` — записывающий сценарий): ни одного настоящего контейнера.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_one_shot_journal_wrapper import (
    _host,
    _install,
    _pairs,
    _runs,
    _verb_run,
    run_wrapper,
)

#: Каталог файла внутри контейнера — тот же литерал, что у обёртки.
CONFIGURE_MOUNT: Final = "/etc/corecrm/configure"

#: Строка отказа — её начало; полный текст держит обёртка.
REFUSAL: Final = "положите файл конфигурации в отдельный каталог"

#: Код отказа конфигурации — тот же, что у подкоманды (``EX_CONFIG``).
EX_CONFIG: Final = 78


def _configure(tmp_path: Path, root: Path, config: Path) -> tuple[int, str, list[list[str]]]:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("regulated_41fz = false\n", encoding="utf-8")
    result, calls = run_wrapper(
        tmp_path, root, ["tenant", "configure", "--slug", "nobody", "--from", str(config)]
    )
    return result.returncode, result.stderr, calls


def _where(case: str, tmp_path: Path, root: Path) -> Path:
    if case == "install-root":
        return root / "tenant.toml"
    if case == "beside-secrets":
        (tmp_path / "ops" / ".secrets").mkdir(parents=True)
        return tmp_path / "ops" / "tenant.toml"
    if case == "above-install-root":
        return tmp_path / "tenant.toml"
    raise AssertionError(case)


@pytest.mark.parametrize("case", ["install-root", "beside-secrets", "above-install-root"])
def test_a_config_directory_that_would_expose_secrets_is_refused(tmp_path: Path, case: str) -> None:
    root = _install(tmp_path)
    (root / ".secrets").mkdir()
    code, shown, calls = _configure(tmp_path, root, _where(case, tmp_path, root))
    assert code == EX_CONFIG, f"{case}: код {code}\n{shown[-1500:]}"
    assert REFUSAL in shown, f"{case}: строки отказа нет:\n{shown[-1500:]}"
    assert ".secrets" in shown, shown[-1500:]
    assert not _runs(calls), f"{case}: отказ после docker run: {_runs(calls)}"


def test_a_config_in_its_own_directory_is_mounted_read_only(tmp_path: Path) -> None:
    """Обратная сторона: отдельный каталог монтируется, как прежде, только на чтение."""
    root = _install(tmp_path)
    (root / ".secrets").mkdir()
    config = tmp_path / "layer" / "tenant.toml"
    code, shown, calls = _configure(tmp_path, root, config)
    assert code == 0, shown[-1500:]
    run = _verb_run(calls, "tenant configure")
    assert f"{_host(config.parent)}:{CONFIGURE_MOUNT}:ro" in _pairs(run, "-v"), run
