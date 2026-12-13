"""Обёртка монтирует каталог журнала каждому одноразовому глаголу (критерий 23 § Phase 12.1).

План ``12.1-01``, задача 3 (``D-12-24``). Процесс в контейнере пишет журнал запуска файлом в
``/var/log/corecrm/runs`` (``cli.main``), но каталог хоста ему подаёт только обёртка: монтажом и
двумя переменными у КАЖДОГО одноразового ``dc run --rm … corecrm <глагол>`` —
``CORECRM_RUN_JOURNAL_DIR`` (путь в контейнере) и ``CORECRM_RUN_JOURNAL_SHOWN`` (путь на хосте,
его печатает строка «подробности»). Каталог по умолчанию — ``<корень установки>/journal``,
переопределяется ``CORECRM_RUN_JOURNAL_DIR`` окружения или ``.env``. Отдаётся пользователю
образа той же ``give_to_image_user``, что каталог снимка, — режимом ``journal`` (непустой
каталог не отказ).

**Узел исполняет НАСТОЯЩУЮ обёртку** (копия в чужом каталоге установки, форма
``test_backend_image.run_wrapper``): ``docker`` подменён сценарием, пишущим каждый вызов в
журнал, ``compose config`` отвечает образцом с томом ``documents``. Строки глаголов — те же
ключи, что таблица A6 (:data:`ONE_SHOT_DB_VERBS`): глагол, получивший строку там, обязан
получить её и здесь, иначе ``KeyError`` — красный узел.

Долгоживущие сервисы журнал в файл не пишут: ни один сервис ``compose.yaml`` не объявляет
``CORECRM_RUN_JOURNAL_*``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_delivery_contract import without_comments
from tests.one_shot_screen_support import ONE_SHOT_DB_VERBS

REPO: Final = Path(__file__).resolve().parents[3]
WRAPPER: Final = REPO / "bin" / "corecrm"
COMPOSE: Final = REPO / "compose.yaml"

#: Каталог журнала ВНУТРИ контейнера — тот же литерал, что у обёртки.
MOUNT: Final = "/var/log/corecrm/runs"

TIMEOUT_SECONDS: Final = 60

#: Подменённый ``docker``: каждый вызов — строкой в журнал (аргументы через U+001F), первым
#: полем — значение ``MSYS_NO_PATHCONV`` в его окружении. ``compose config`` отвечает образцом
#: с томом поставки ``documents`` (его спрашивают ``backup`` и ``restore``) и образом скелета у
#: ``migrate`` (``up`` сверяет серию слоя до сборки); ``config --services`` — два сервиса; проверка
#: весов (``up`` зовёт её перед подъёмом, план ``12.1-20``) — «все веса на месте»; остальное — 0.
FAKE_DOCKER: Final = """#!/bin/sh
{ printf 'msys=%s\\037' "${MSYS_NO_PATHCONV-}"
  for argument in "$@"; do printf '%s\\037' "$argument"; done; printf '\\n'; } >>"$FAKE_DOCKER_LOG"
if [ "$1" = compose ] && [ "$2" = config ] && [ "${3-}" = --environment ] \\
    && [ -n "${FAKE_REAL_DOCKER-}" ]; then
    exec "$FAKE_REAL_DOCKER" "$@"
elif [ "$1" = compose ] && [ "$2" = config ] && [ "${3-}" = --services ]; then
    printf 'db\\nmigrate\\n'
elif [ "$1" = compose ] && [ "$2" = config ]; then
    printf 'name: corecrm\\nservices:\\n  migrate:\\n    image: corecrm-backend:local\\n'
    printf 'volumes:\\n  documents:\\n    name: corecrm_documents\\n'
fi
case " $* " in
*" run "*" weights corecrm weights "*) printf 'skip:\\n' ;;
esac
exit 0
"""


def _real_docker() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI не найден в PATH — состояние машины, не дефект поставки")
    return docker


def _install(tmp_path: Path) -> Path:
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    shutil.copyfile(WRAPPER, root / "bin" / "corecrm")
    return root


def run_wrapper(
    tmp_path: Path,
    root: Path,
    argv: list[str],
    *,
    setting: str | None = None,
    real_compose: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Обёртка установки ``root`` с подменённым ``docker``; вызовы ``docker`` — списками.

    ``real_compose`` — ``compose.yaml`` поставки в установку, и ``compose config --environment``
    отвечает НАСТОЯЩИЙ compose (``D-12.1-13``): обёртка спрашивает значение ``.env`` у него.
    Настоящий ``docker`` только читает конфигурацию — ни одного контейнера.
    """
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    log.unlink(missing_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COMPOSE_", "CORECRM_", "MSYS"))
    }
    env["PATH"] = f"{fake}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DOCKER_LOG"] = str(log)
    env["PYTHONIOENCODING"] = "utf-8"
    if setting is not None:
        env["CORECRM_RUN_JOURNAL_DIR"] = setting
    if real_compose:
        shutil.copyfile(COMPOSE, root / COMPOSE.name)
        env["FAKE_REAL_DOCKER"] = Path(_real_docker()).as_posix()
    result = subprocess.run(
        ["sh", str(root / "bin" / "corecrm"), *argv],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    calls = [
        line.split("\x1f")[:-1]
        for line in (log.read_text("utf-8").splitlines() if log.exists() else [])
    ]
    return result, calls


def _host(path: Path) -> str:
    """Путь каталога так, как его отдаёт ``host_dir`` обёртки (``pwd -W`` в Git Bash)."""
    done = subprocess.run(
        ["sh", "-c", 'cd -- "$1" && { pwd -W 2>/dev/null || pwd; }', "sh", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout.strip()


#: ``bin/corecrm <…>`` каждого глагола таблицы A6 — аргументы, с которыми обёртка доходит до
#: ``dc run`` (файл и каталоги кладёт :func:`_wrapper_argv`).
def _wrapper_argv(verb: str, tmp_path: Path) -> list[str]:
    layer = tmp_path / "layer"
    layer.mkdir(exist_ok=True)
    (layer / "tenant.toml").write_text("regulated_41fz = false\n", encoding="utf-8")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir(exist_ok=True)
    table: dict[str, list[str]] = {
        "seed": ["seed"],
        "channel set": ["channel", "set", "--tenant", "demo", "--channel", "telegram", "--disable"],
        "channel list": ["channel", "list"],
        "mailseed append": ["mailseed", "append"],
        "mailseed list": ["mailseed", "list"],
        "tenant create": ["tenant", "create", "--slug", "nobody"],
        "tenant configure": [
            "tenant",
            "configure",
            "--slug",
            "nobody",
            "--from",
            str(layer / "tenant.toml"),
        ],
        "backup": ["backup", "--out", str(tmp_path / "out")],
        "restore": ["restore", "--from", str(snapshot)],
        "storage relayout": ["storage", "relayout"],
        # План 12.1-16 (D-12.1-17): миграцию одноразовым `migrate` зовёт `up` до переноса.
        "migrate": ["up", "--no-follow"],
        # План 12.1-10: удаление контура — контейнером `migrate` с проектным томом `documents`.
        "tenant delete": ["tenant", "delete", "--slug", "nobody", "--confirm", "nobody"],
    }
    return table[verb]


def _runs(calls: list[list[str]]) -> list[list[str]]:
    """``docker compose run …`` — аргументы после ``run`` (поле ``msys=…`` отброшено)."""
    return [call[3:] for call in calls if call[1:3] == ["compose", "run"]]


def _msys_of_runs(calls: list[list[str]]) -> set[str]:
    """Значения ``MSYS_NO_PATHCONV`` у всех ``docker compose run``."""
    return {call[0] for call in calls if call[1:3] == ["compose", "run"]}


def _verb_run(calls: list[list[str]], verb: str) -> list[str]:
    """Единственный ``run``, исполняющий ``corecrm <глагол>``."""
    words = verb.split()
    found = [
        run
        for run in _runs(calls)
        if any(run[i : i + 1 + len(words)] == ["corecrm", *words] for i in range(len(run)))
    ]
    assert len(found) == 1, f"{verb}: вызовов `corecrm {verb}` {len(found)}: {_runs(calls)}"
    return found[0]


def _pairs(run: list[str], flag: str) -> list[str]:
    return [run[i + 1] for i, value in enumerate(run[:-1]) if value == flag]


@pytest.mark.parametrize("verb", sorted(ONE_SHOT_DB_VERBS))
def test_every_one_shot_verb_mounts_the_journal_and_names_both_paths(
    tmp_path: Path, verb: str
) -> None:
    """Монтаж ``<журнал>:/var/log/corecrm/runs`` и две переменные у ``dc run`` глагола; каталог
    создан и отдан пользователю образа режимом ``journal``."""
    root = _install(tmp_path)
    result, calls = run_wrapper(tmp_path, root, _wrapper_argv(verb, tmp_path))
    assert result.returncode == 0, (verb, result.stderr[-2000:])
    journal = root / "journal"
    assert journal.is_dir(), f"{verb}: каталог журнала не создан"
    host = _host(journal)
    run = _verb_run(calls, verb)
    assert f"{host}:{MOUNT}" in _pairs(run, "-v"), (verb, run)
    assert f"CORECRM_RUN_JOURNAL_DIR={MOUNT}" in _pairs(run, "-e"), (verb, run)
    assert f"CORECRM_RUN_JOURNAL_SHOWN={host}" in _pairs(run, "-e"), (verb, run)
    given = [
        run
        for run in _runs(calls)
        if "--entrypoint" in run and any(value.startswith(f"{host}:") for value in run)
    ]
    assert len(given) == 1, (verb, _runs(calls))
    assert given[0][-1] == "journal", f"{verb}: каталог журнала отдан не режимом journal: {given}"
    assert _msys_of_runs(calls) == {"msys=1"}, f"{verb}: Git Bash переписал бы пути в контейнере"


def test_the_backup_directory_is_still_given_in_the_snapshot_mode(tmp_path: Path) -> None:
    """Каталог снимка — режимом ``snapshot``: пустота по-прежнему требуется (WR-303)."""
    root = _install(tmp_path)
    result, calls = run_wrapper(tmp_path, root, _wrapper_argv("backup", tmp_path))
    assert result.returncode == 0, result.stderr[-2000:]
    modes = [run[-1] for run in _runs(calls) if "--entrypoint" in run]
    assert sorted(modes) == ["journal", "snapshot"], _runs(calls)


@pytest.mark.parametrize("source", ["environment", "env-file"])
def test_the_journal_directory_follows_the_setting(tmp_path: Path, source: str) -> None:
    """``CORECRM_RUN_JOURNAL_DIR`` окружения либо ``.env`` переносит каталог; относительный путь —
    от корня установки; окружение сильнее ``.env``."""
    root = _install(tmp_path)
    setting = None
    if source == "environment":
        (root / ".env").write_text("CORECRM_RUN_JOURNAL_DIR=from-env-file\n", encoding="utf-8")
        setting = "custom-journal"
    else:
        (root / ".env").write_text(
            "OTHER=1\r\nCORECRM_RUN_JOURNAL_DIR=custom-journal\r\n", encoding="utf-8"
        )
    result, calls = run_wrapper(
        tmp_path, root, ["channel", "list"], setting=setting, real_compose=source == "env-file"
    )
    assert result.returncode == 0, result.stderr[-2000:]
    journal = root / "custom-journal"
    assert journal.is_dir(), sorted(path.name for path in root.iterdir())
    assert not (root / "from-env-file").exists()
    run = _verb_run(calls, "channel list")
    assert f"CORECRM_RUN_JOURNAL_SHOWN={_host(journal)}" in _pairs(run, "-e"), run


#: Формы строки ``.env`` и каталог, который из неё читает compose (``D-12.1-13``, план
#: ``12.1-24``). Замер ``12.1-06`` на Compose v5.5.0: compose понимает все пять, а построчное
#: чтение обёрткой (``env_file_value``) — только две первые: ``export`` и отступ уводили журнал
#: в ``./journal`` молча, комментарий после значения давал каталог ``custom-journal # note``.
JOURNAL_DOTENV_FORMS: Final = {
    "plain": "CORECRM_RUN_JOURNAL_DIR=custom-journal\n",
    "double-quoted": 'CORECRM_RUN_JOURNAL_DIR="custom-journal"\n',
    "export": "export CORECRM_RUN_JOURNAL_DIR=custom-journal\n",
    "indented": "  CORECRM_RUN_JOURNAL_DIR=custom-journal\n",
    "comment": "CORECRM_RUN_JOURNAL_DIR=custom-journal # note\n",
}


def _compose_value(root: Path, key: str) -> str:
    """Значение ключа так, как его читает НАСТОЯЩИЙ compose установки ``root``."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("COMPOSE_", "CORECRM_"))
    }
    done = subprocess.run(
        [_real_docker(), "compose", "config", "--environment"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=True,
    )
    values = [
        line[len(key) + 1 :] for line in done.stdout.splitlines() if line.startswith(f"{key}=")
    ]
    assert values, f"compose не назвал {key}:\n{done.stdout[-2000:]}"
    return values[-1]


@pytest.mark.parametrize("form", sorted(JOURNAL_DOTENV_FORMS))
def test_the_journal_directory_in_env_is_read_as_compose_reads_it(
    tmp_path: Path, form: str
) -> None:
    """Каталог журнала из ``.env`` — то значение, которое называет настоящий compose."""
    root = _install(tmp_path)
    (root / ".env").write_text(JOURNAL_DOTENV_FORMS[form], encoding="utf-8", newline="")
    result, calls = run_wrapper(tmp_path, root, ["channel", "list"], real_compose=True)
    assert result.returncode == 0, result.stderr[-2000:]
    expected = _compose_value(root, "CORECRM_RUN_JOURNAL_DIR")
    assert expected == "custom-journal", f"compose читает форму {form!r} иначе: {expected!r}"
    journal = root / expected
    made = sorted(path.name for path in root.iterdir() if path.is_dir())
    assert journal.is_dir(), f"форма {form!r}: журнал не в {expected!r}, каталоги установки {made}"
    run = _verb_run(calls, "channel list")
    assert f"CORECRM_RUN_JOURNAL_SHOWN={_host(journal)}" in _pairs(run, "-e"), run


def test_secret_mounts_go_to_docker_in_the_host_form(tmp_path: Path) -> None:
    """Секреты ``channel``/``mailseed`` — путём ``host_dir``: под ``MSYS_NO_PATHCONV`` путь Git
    Bash (``/e/…``) docker не понял бы, а без него Git Bash переписывал ``:/run/secrets/…`` в
    ``;C:\\Program Files\\Git\\run\\secrets\\…`` (замер 2026-11-28)."""
    root = _install(tmp_path)
    secrets = _host(root) + "/.secrets"
    for verb, name in (("channel list", "telegram_token"), ("mailseed list", "mail_password")):
        result, calls = run_wrapper(tmp_path, root, verb.split())
        assert result.returncode == 0, result.stderr[-2000:]
        run = _verb_run(calls, verb)
        assert f"{secrets}/{name}:/run/secrets/{name}:ro" in _pairs(run, "-v"), run


def test_no_compose_service_declares_the_run_journal() -> None:
    """Долгоживущие сервисы пишут журнал в stderr: ``CORECRM_RUN_JOURNAL_*`` в compose нет."""
    lines = without_comments(COMPOSE.read_text("utf-8").splitlines())
    named = [line.strip() for line in lines if "CORECRM_RUN_JOURNAL" in line]
    assert named == [], named


#: Рабочий каталог ``corecrm seed`` в контейнере — тот, куда пишет пользователь образа.
SEED_WORKDIR: Final = "/tmp"


def test_the_seed_runs_in_a_working_directory_the_image_user_can_write(tmp_path: Path) -> None:
    """``corecrm seed`` пишет манифест якорей по ОТНОСИТЕЛЬНОМУ пути ``artifacts/…``
    (``cli._cmd_seed``) — после загрузки набора. Рабочий каталог образа ``/app/backend`` — код
    за root (критерий 22 § Phase 12.1, план ``12.1-05``): без ``-w`` сид загрузил бы набор и упал
    бы на записи манифеста. Каталог — :data:`SEED_WORKDIR`: пользователь образа в него пишет, а
    путь импорта процесса-скрипта ``corecrm`` его не содержит. Манифест в одноразовом контейнере
    пропадает вместе с ним — как и прежде."""
    root = _install(tmp_path)
    result, calls = run_wrapper(tmp_path, root, _wrapper_argv("seed", tmp_path))
    assert result.returncode == 0, result.stderr[-2000:]
    run = _verb_run(calls, "seed")
    assert _pairs(run, "-w") == [SEED_WORKDIR], (
        f"сид идёт в рабочем каталоге образа (код за root) — манифест не запишется: {run}"
    )
