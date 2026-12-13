"""Критерий 9 § Phase 12.1 (`D-10-38`, `D-12.1-33`): том — его писателю, файл — его читателю.

Узел ``slow`` меряет то, что объявление поставки (``tests/boundary/test_volume_writers.py``)
только обещает, — в собранном образе и на настоящем томе Docker:

* свежий именованный том после одноразового сервиса ``volumes`` (тот же сервис ``compose.yaml``,
  под своим проектом :data:`PROJECT`) принадлежит пользователю образа бэкенда, и тот пишет в
  него (``test -w`` от uid образа) — до правки свежий том ``0:0 755`` и ``test -w`` — код 1;
* ФАЙЛ, положенный хранилищем продукта (``FileDocumentStore.staging`` + ``put``) от uid
  бэкенда, читает воркер — образ воркера своим пользователем (uid 10002) и, отдельно, чужой
  uid с ЧУЖОЙ группой: замер ``12.1-21`` — пользователи обоих образов случайно делят gid 999
  (системная группа, выданная ``useradd --system`` первой), и режим ``0640`` прошёл бы первую
  проверку совпадением, а не решением. До правки хранилище клало ``0600`` (``mkstemp``), и
  воркер получал ``Permission denied`` (`D-12.1-33`);
* файл, оставленный прежним выпуском режимом ``0600``, после ``volumes`` читаем тоже: иначе
  обновление лечило бы только новые байты;
* повтор ``volumes`` идемпотентен; проба срывом ``chown root:root`` корня тома после отдачи
  красит проверку записи ровно этим томом, а повтор ``volumes`` возвращает его.

Процессы ``worker`` и ``llm`` не стартуют: образ воркера — только ``docker run --rm
--entrypoint sh`` (его пользователь и его ``sh``), и образ ``corecrm-worker:local`` узел не
пересобирает. Образ бэкенда — свой тег :data:`GATE_TAG` из дерева (``--target runtime``):
сценарий отдачи едет в нём. Проект узла снимается ``down -v`` до и после каждого узла, тег —
в ``finally``. После модуля — ``docker builder prune -af`` (правило машины, не узла). Нет
Docker — пропуск строкой причины.

Сценарии в контейнере — ASCII (кириллица в аргументе docker на Windows доезжает
перекодированной, ``bin/corecrm``); python идёт через stdin, а не ``-c``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from tests.boundary.test_volume_writers import INIT_SERVICE, Mount, mounts

pytestmark = pytest.mark.slow

# backend/tests/integration/test_volume_ownership.py -> корень репозитория
REPO: Final = Path(__file__).resolve().parents[3]
COMPOSE_FILE: Final = REPO / "compose.yaml"
BACKEND_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.backend"
WORKER_DOCKERFILE: Final = REPO / "deploy" / "Dockerfile.worker"

#: Проект compose узла: свои тома и свой сервис ``volumes``, не контур разработки.
PROJECT: Final = "corecrm-voltest"

#: Образ бэкенда узла — свой тег, не ``:local`` (`D-12-35`).
GATE_TAG: Final = "corecrm-gate-volumes:12.1-21"

#: Образ читателя: только его ``sh`` и его ``USER``; процесс воркера не стартует.
WORKER_IMAGE: Final = "corecrm-worker:local"

#: Настройка образа процессов бэкенда в ``compose.yaml`` (якорь ``x-backend-image``).
SETTING: Final = "CORECRM_BACKEND_IMAGE"

#: Группа, которой нет ни в одном образе поставки: читатель с ней не делит группу с писателем.
FOREIGN_GID: Final = "54321"

#: Пользователь образа — число из строки ``useradd`` Dockerfile, а не память о нём.
_UID: Final = re.compile(r"useradd\b[^\n]*--uid\s+(\d+)")

BUILD_TIMEOUT_SECONDS: Final = 1200
RUN_TIMEOUT_SECONDS: Final = 180


def _uid(dockerfile: Path) -> str:
    found = _UID.search(dockerfile.read_text("utf-8"))
    assert found is not None, f"{dockerfile.name} не заводит пользователя useradd --uid"
    return found.group(1)


def _run(
    argv: list[str], *, timeout: int = RUN_TIMEOUT_SECONDS, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    # Аргументы — константы модуля, пути дерева и tmp, а не внешний ввод.
    return subprocess.run(
        argv,
        cwd=REPO,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _tail(result: subprocess.CompletedProcess[str], lines: int = 25) -> str:
    return "\n".join((result.stdout + result.stderr).strip().splitlines()[-lines:])


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker не найден в PATH — состояние машины, а не дефект поставки"
    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"демон Docker не отвечает: {exc}"
    if info.returncode != 0:
        return f"демон Docker не запущен: {info.stderr.strip() or info.stdout.strip()}"
    return None


def given_volumes() -> list[Mount]:
    """Тома, которые отдаёт сервис ``volumes``, — ИЗ ``compose.yaml``, а не списком узла."""
    found = mounts(COMPOSE_FILE.read_text("utf-8"), INIT_SERVICE)
    assert found, f"сервис {INIT_SERVICE!r} не монтирует ни одного тома — отдавать нечего"
    return found


def project_volume(mount: Mount) -> str:
    return f"{PROJECT}_{mount.volume}"


# ---------------------------------------------------------------------------
# Фикстуры
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def env_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Пустой ``.env``: ответ compose не зависит от ``.env`` машины разработчика."""
    path = tmp_path_factory.mktemp("voltest") / "empty.env"
    path.write_text("", encoding="utf-8")
    return path


def _compose(env_file: Path, *args: str) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-directory",
        str(REPO),
        "--env-file",
        str(env_file),
        "-f",
        str(COMPOSE_FILE),
        "-p",
        PROJECT,
        *args,
    ]


def compose(
    env_file: Path, *args: str, timeout: int = RUN_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    """``docker compose`` проекта узла; образ процессов бэкенда — образ гейта."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("COMPOSE_") and key != SETTING
    }
    env[SETTING] = GATE_TAG
    return subprocess.run(
        _compose(env_file, *args),
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="module")
def gate(env_file: Path) -> Iterator[str]:
    """Образ бэкенда из дерева ``--target runtime`` под тегом узла; в ``finally`` — снят."""
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    try:
        built = _run(
            [
                "docker",
                "build",
                "--progress=plain",
                "--target",
                "runtime",
                "-f",
                str(BACKEND_DOCKERFILE),
                "-t",
                GATE_TAG,
                str(REPO),
            ],
            timeout=BUILD_TIMEOUT_SECONDS,
        )
        assert built.returncode == 0, f"сборка runtime: код {built.returncode}\n{_tail(built)}"
        yield GATE_TAG
    finally:
        compose(env_file, "down", "-v", "--remove-orphans")
        _run(["docker", "image", "rm", "--force", GATE_TAG])


@pytest.fixture
def fresh(gate: str, env_file: Path) -> Iterator[list[Mount]]:
    """Проект узла без контейнеров и томов до и после узла: каждый том — СВЕЖИЙ."""
    volumes = given_volumes()

    def wipe() -> None:
        compose(env_file, "down", "-v", "--remove-orphans")
        for mount in volumes:
            _run(["docker", "volume", "rm", "--force", project_volume(mount)])

    wipe()
    try:
        yield volumes
    finally:
        wipe()


# ---------------------------------------------------------------------------
# Измерения
# ---------------------------------------------------------------------------


def give(env_file: Path, *, how: str = "up") -> subprocess.CompletedProcess[str]:
    """Сервис ``volumes`` проекта узла — тем путём, которым его зовёт поставка.

    ``up`` — путь ``bin/corecrm up`` и зависимостей ``depends_on``; ``run`` — путь, которым его
    поднимает ``docker compose run`` одноразового глагола.
    """
    if how == "up":
        return compose(env_file, "up", "--no-build", "--exit-code-from", INIT_SERVICE, INIT_SERVICE)
    return compose(env_file, "run", "--rm", "-T", INIT_SERVICE)


def _in(
    image: str,
    script: str,
    *,
    volumes: list[Mount],
    read_only: bool = False,
    user: str | None = None,
) -> subprocess.CompletedProcess[str]:
    argv = ["docker", "run", "--rm", "--network", "none"]
    for mount in volumes:
        suffix = ":ro" if read_only else ""
        argv += ["-v", f"{project_volume(mount)}:{mount.target}{suffix}"]
    if user is not None:
        argv += ["--user", user]
    return _run([*argv, "--entrypoint", "sh", image, "-c", script])


def _pairs(text: str) -> dict[str, str]:
    return {
        key: value
        for line in text.splitlines()
        for key, sep, value in [line.strip().partition("=")]
        if sep
    }


def write_problems(volumes: list[Mount]) -> list[str]:
    """Чем каждый отдаваемый том отказывает пользователю образа бэкенда в записи (пусто — ничем)."""
    uid = _uid(BACKEND_DOCKERFILE)
    problems: list[str] = []
    for mount in volumes:
        script = (
            'echo "uid=$(id -u)"; '
            f'echo "owner=$(stat -c %u:%g:%a {mount.target})"; '
            f'if test -w {mount.target}; then echo "w=yes"; else echo "w=no"; fi'
        )
        result = _in(GATE_TAG, script, volumes=[mount])
        assert result.returncode == 0, f"проверка записи {mount.volume}: {_tail(result)}"
        seen = _pairs(result.stdout)
        assert seen.get("uid") == uid, f"проверка шла не от uid образа {uid}: {seen}"
        if seen.get("w") != "yes" or not seen.get("owner", "").startswith(f"{uid}:"):
            problems.append(
                f"том {mount.volume} ({mount.target}): владелец {seen.get('owner')}, "
                f"test -w от uid {uid} — {seen.get('w')}"
            )
    return problems


#: Запись хранилищем продукта от пользователя образа, под umask ``077`` — худший случай
#: процесса: режим файла обязан задаваться явно, а не доставаться от umask.
_STORE_WRITE: Final = """\
import hashlib, os, uuid
from pathlib import Path
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.documents.storage import path_for
os.umask(0o077)
root = Path("{root}")
store = FileDocumentStore(root=root)
tenant = uuid.UUID(int=0x1221)
data = b"criterion 9 of phase 12.1: the worker reads what the store wrote"
digest = hashlib.sha256(data).hexdigest()
with store.staging() as temp:
    temp.write_bytes(data)
    store.put(tenant, temp, digest)
target = root / path_for(tenant, digest)
print("file=" + str(target))
print("sha=" + digest)
print("mode=" + oct(os.stat(target).st_mode & 0o777))
"""

#: Файл прежнего выпуска: ``0600`` (``mkstemp`` хранилища до ``12.1-21``) в каталоге тенанта.
_OLD_FILE: Final = """\
import hashlib, os
from pathlib import Path
data = b"a file laid by a release before 12.1-21"
digest = hashlib.sha256(data).hexdigest()
tenant = "00000000-0000-0000-0000-000000001221"
target = Path("{root}") / tenant / digest[:2] / digest[2:4] / digest
target.parent.mkdir(parents=True)
os.umask(0o077)
fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, data)
os.close(fd)
print("file=" + str(target))
print("sha=" + digest)
print("mode=" + oct(os.stat(target).st_mode & 0o777))
"""

#: Перелив байтов снимка в том — ТЕМ ЖЕ кодом, что ``corecrm restore`` (``_restore_documents``),
#: под umask ``077`` (Pitfall 3 RESEARCH: ``backup`` идёт под ним, и восстановление, однажды
#: пошедшее так же, положило бы ``0600``/``0700``). Файл снимка — ``0600``, как его оставляет
#: ``backup``.
_RESTORE_WRITE: Final = """\
import hashlib, os, uuid
from pathlib import Path
from corecrm import cli
from corecrm.app import backup
from corecrm.app.documents.storage import path_for
os.umask(0o077)
data = b"criterion 9 of phase 12.1: the worker reads what restore poured"
digest = hashlib.sha256(data).hexdigest()
relative = path_for(uuid.UUID(int=0x1221), digest).as_posix()
snapshot = Path("/tmp/snapshot")
source = snapshot / backup.document_file(relative)
source.parent.mkdir(parents=True)
source.write_bytes(data)
stored = backup.StoredFile(relative, len(data), digest)
files = cli._restore_documents(snapshot, Path("{root}"), [stored])
target = Path("{root}") / relative
print("files=" + str(files))
print("file=" + str(target))
print("sha=" + digest)
print("mode=" + oct(os.stat(target).st_mode & 0o777))
print("snapshot_mode=" + oct(os.stat(source).st_mode & 0o777))
"""


def python_in_gate(code: str, mount: Mount) -> dict[str, str]:
    result = _run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "-v",
            f"{project_volume(mount)}:{mount.target}",
            "--entrypoint",
            "python",
            GATE_TAG,
            "-",
        ],
        stdin=code.format(root=mount.target),
    )
    assert result.returncode == 0, (
        f"python в образе бэкенда: код {result.returncode}\n{_tail(result)}"
    )
    return _pairs(result.stdout)


def read_problems(path: str, digest: str, mount: Mount) -> list[str]:
    """Чем файл тома отказывает читателю: образ воркера своим пользователем и чужой uid с
    чужой группой. Пусто — читается обоими и байты те же."""
    worker_uid = _uid(WORKER_DOCKERFILE)
    script = (
        'echo "uid=$(id -u)"; echo "groups=$(id -G)"; '
        f'if test -r {path}; then echo "r=yes"; else echo "r=no"; fi; '
        f'echo "sha=$(sha256sum {path} 2>/dev/null | cut -d" " -f1)"'
    )
    problems: list[str] = []
    #: Читатель — (имя, образ, ``--user``): образ воркера своим пользователем и uid воркера
    #: с группой, которой нет ни у одного пользователя поставки.
    readers = (
        ("воркер", WORKER_IMAGE, None),
        (
            f"uid {worker_uid} с чужой группой {FOREIGN_GID}",
            GATE_TAG,
            f"{worker_uid}:{FOREIGN_GID}",
        ),
    )
    for name, image, user in readers:
        result = _in(image, script, volumes=[mount], read_only=True, user=user)
        assert result.returncode == 0, f"проверка чтения ({name}): {_tail(result)}"
        seen = _pairs(result.stdout)
        assert seen.get("uid") == worker_uid, (
            f"читатель «{name}» исполнен не uid {worker_uid}: {seen}"
        )
        if seen.get("r") != "yes" or seen.get("sha") != digest:
            problems.append(
                f"{name}: test -r {path} — {seen.get('r')}, sha256 {seen.get('sha') or 'нет'}"
                f" (группы {seen.get('groups')})"
            )
    return problems


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


def test_a_fresh_volume_is_given_to_the_writer_and_the_repeat_changes_nothing(
    fresh: list[Mount], env_file: Path
) -> None:
    """Свежий том → ``volumes`` (путь ``up``) → uid образа пишет; повтор (путь ``run``) — код 0,
    владелец и режим те же, строка «kept»."""
    first = give(env_file, how="up")
    assert first.returncode == 0, f"volumes (up): код {first.returncode}\n{_tail(first)}"
    problems = write_problems(fresh)
    assert problems == [], "том не отдан писателю (D-10-38):\n  - " + "\n  - ".join(problems)

    def owners() -> str:
        targets = " ".join(m.target for m in fresh)
        result = _in(GATE_TAG, f"stat -c %u:%g:%a:%n {targets}", volumes=fresh)
        assert result.returncode == 0, _tail(result)
        return result.stdout

    before = owners()
    again = give(env_file, how="run")
    assert again.returncode == 0, f"повтор volumes (run): код {again.returncode}\n{_tail(again)}"
    assert owners() == before, f"повтор поменял владельца или режим:\n{before}\n{owners()}"
    for mount in fresh:
        assert re.search(rf"volumes: {mount.volume} \S+ kept\b", again.stdout + again.stderr), (
            f"повтор не сказал «kept» о томе {mount.volume}:\n{_tail(again)}"
        )
    assert write_problems(fresh) == []


def test_a_file_the_store_writes_is_readable_by_the_worker(
    fresh: list[Mount], env_file: Path
) -> None:
    """`D-12.1-33`: файл, положенный ``FileDocumentStore`` от uid 10001 под umask ``077``,
    читает воркер (uid 10002) — проверкой ФАЙЛА, а не каталога."""
    assert give(env_file).returncode == 0
    documents = next(m for m in fresh if m.volume == "documents")
    written = python_in_gate(_STORE_WRITE, documents)
    problems = read_problems(written["file"], written["sha"], documents)
    assert problems == [], (
        f"хранилище положило {written['file']} режимом {written['mode']}, и читатель его не "
        "открывает (D-12.1-33):\n  - " + "\n  - ".join(problems)
    )


def test_bytes_restored_into_the_volume_are_readable_by_the_worker(
    fresh: list[Mount], env_file: Path
) -> None:
    """Pitfall 3: ``restore`` кладёт файлы тома режимом хранилища явно, не по umask процесса —
    байты снимка ``0600`` после перелива читает воркер (критерий 9, задача 2 плана ``12.1-21``)."""
    assert give(env_file).returncode == 0
    documents = next(m for m in fresh if m.volume == "documents")
    poured = python_in_gate(_RESTORE_WRITE, documents)
    assert poured["files"] == "1" and poured["snapshot_mode"] == "0o600", poured
    problems = read_problems(poured["file"], poured["sha"], documents)
    assert problems == [], (
        f"restore положил {poured['file']} режимом {poured['mode']} (файл снимка "
        f"{poured['snapshot_mode']}), и читатель его не открывает:\n  - " + "\n  - ".join(problems)
    )


def test_a_file_left_unreadable_by_an_earlier_release_is_readable_after_the_init(
    fresh: list[Mount], env_file: Path
) -> None:
    """Файл ``0600`` прежнего выпуска: до повтора ``volumes`` воркер его не читает (так узел
    знает, что меряет), после — читает. Обновление лечит и старые байты, не только новые."""
    assert give(env_file).returncode == 0
    documents = next(m for m in fresh if m.volume == "documents")
    old = python_in_gate(_OLD_FILE, documents)
    assert old["mode"] == "0o600", old
    assert read_problems(old["file"], old["sha"], documents), (
        "файл 0600 читается и без отдачи — узел не меряет то, что заявляет"
    )
    again = give(env_file, how="run")
    assert again.returncode == 0, _tail(again)
    problems = read_problems(old["file"], old["sha"], documents)
    assert problems == [], "файл прежнего выпуска остался нечитаемым:\n  - " + "\n  - ".join(
        problems
    )


def test_probe_a_root_owned_volume_turns_the_write_check_red(
    fresh: list[Mount], env_file: Path
) -> None:
    """Проба срывом: ``chown root:root`` корня тома после отдачи (и без повтора) — проверка
    записи красна ИМЕННО этим томом; повтор ``volumes`` её возвращает."""
    assert give(env_file).returncode == 0
    assert write_problems(fresh) == []
    for mount in fresh:
        broken = _in(GATE_TAG, f"chown root:root {mount.target}", volumes=[mount], user="0:0")
        assert broken.returncode == 0, _tail(broken)
        problems = write_problems(fresh)
        assert len(problems) == 1 and problems[0].startswith(f"том {mount.volume} "), problems
        assert "0:0:" in problems[0], problems
        assert give(env_file, how="run").returncode == 0
        assert write_problems(fresh) == [], f"повтор volumes не вернул том {mount.volume}"
