"""OPS-07 — контур не поднимается **молча** на неподходящем железе.

Проверяется не функция, а команда: ``corecrm preflight`` как отдельный процесс,
с кодом возврата и с тем, что он напечатал. Именно так её вызывает
``deploy/entrypoint.sh`` — до ``uvicorn``, чтобы ненулевой код останавливал
контейнер, а не чтобы приложение поднялось и умерло часом позже.

Слово «молча» в требовании несёт вес. Мало упасть: в сообщении обязаны быть
**фактическое число, требуемое число и обоснование порога** — иначе администратор
получит «preflight failed» и пойдёт разбираться руками.

Профиль железа поставки (``deploy/hardware-profile.toml``) проверяется отдельно:
он часть поставки, и разбираться он обязан не только тестовым TOML.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

# backend/tests/integration/test_preflight.py -> корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[3]
DELIVERED_PROFILE = REPO_ROOT / "deploy" / "hardware-profile.toml"
ENTRYPOINT = REPO_ROOT / "deploy" / "entrypoint.sh"

GIB = 1024**3
TIMEOUT_SECONDS = 120


def _preflight(
    profile: Path, *, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Запустить ``corecrm preflight`` процессом — так же, как это делает образ."""
    import os

    env = dict(os.environ)
    # Без этого консоль Windows отдаёт вывод в однобайтовой кодовой странице, и
    # утверждения про русский текст проверяли бы мохибейк, а не сообщение. Это
    # правка ЧТЕНИЯ в тесте, не поведения продукта: в поставке stdout — UTF-8.
    # ПРИСВАИВАНИЕ, а не `setdefault` (D-10-24, план 12-01): под
    # `PYTHONIOENCODING=cp1251` оператора `setdefault` оставлял его значение,
    # ребёнок писал cp1251, а читался `encoding="utf-8"` — три узла модуля
    # краснели ТОЛЬКО в этой консоли. Пробе кодировки значение даёт `env_extra`.
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-m", "corecrm.cli", "preflight", "--profile", str(profile)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )


def _fake_memory_sources(tmp_path: Path, *, total_gib: int) -> dict[str, str]:
    """Подставить источники числа памяти.

    Нужно потому, что на Windows не существует ни ``/sys/fs/cgroup/memory.max``,
    ни ``/proc/meminfo``: без подстановки строка OPS-07 проверялась бы только
    внутри контейнера — то есть реже всего и позже всего. Подставляется
    **источник числа**, а не вердикт: порог по-прежнему из профиля, сравнение
    то же. На Linux эти же тесты идут по тому же пути.
    """
    cgroup = tmp_path / "memory.max"
    cgroup.write_text("max\n", encoding="utf-8")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal:       {total_gib * 1024 * 1024} kB\n", encoding="utf-8")
    return {
        "CORECRM_CGROUP_MEMORY_MAX": str(cgroup),
        "CORECRM_PROC_MEMINFO": str(meminfo),
    }


def _write_profile(path: Path, *, required: int, minimum: int, gguf: str) -> Path:
    path.write_text(
        "[memory]\n"
        f"required_bytes = {required}\n"
        f"minimum_bytes = {minimum}\n"
        'rationale = "ОБОСНОВАНИЕ-ПОСТАВКИ, которое обязано дойти до администратора"\n'
        'minimum_rationale = "ОБОСНОВАНИЕ-ПОЛА, которое обязано дойти до администратора"\n'
        "\n[model]\n"
        f'gguf_path = "{gguf}"\n'
        'expected_sha256 = ""\n',
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# Строка карты валидации: OPS-07 / при недостатке памяти старт прерывается
# ---------------------------------------------------------------------------
def test_refuses_to_start(tmp_path: Path) -> None:
    """Памяти меньше порога — ненулевой код и сообщение, по которому всё понятно."""
    # Порог заведомо недостижим на любой машине: гейт обязан сработать где угодно.
    absurd = 1024 * GIB
    profile = _write_profile(
        tmp_path / "hw.toml",
        required=absurd,
        minimum=absurd,
        gguf=(tmp_path / "no-such-model.gguf").as_posix(),
    )

    result = _preflight(profile, env_extra=_fake_memory_sources(tmp_path, total_gib=8))
    output = result.stdout + result.stderr

    assert result.returncode != 0, (
        "preflight завершился кодом 0 при нехватке памяти — значит entrypoint "
        f"пропустит контейнер к uvicorn.\n{output}"
    )
    assert "1024.00 GiB" in output, f"требуемое число не названо:\n{output}"
    assert "8.00 GiB" in output, f"фактическое число не названо:\n{output}"
    assert "ОБОСНОВАНИЕ" in output, (
        f"обоснование порога не дошло до администратора — он получил «preflight "
        f"failed» и пошёл разбираться руками:\n{output}"
    )
    assert "доступно" in output, f"фактическое число не названо:\n{output}"
    assert "НЕ поднимается" in output, f"отказ не объявлен вслух:\n{output}"


def test_passes_and_names_the_source_of_the_number(tmp_path: Path) -> None:
    """Порог достижим — код 0, и число памяти приходит с источником.

    Источник обязателен: в контейнере физический total врёт, и цифра без
    происхождения не восстанавливается при разборе инцидента (Pitfall 8).
    """
    profile = _write_profile(
        tmp_path / "hw.toml",
        required=16 * GIB,
        minimum=1,  # достижимо на любой машине
        gguf=(tmp_path / "no-such-model.gguf").as_posix(),
    )

    result = _preflight(profile, env_extra=_fake_memory_sources(tmp_path, total_gib=8))
    output = result.stdout + result.stderr

    assert result.returncode == 0, f"preflight упал там, где не должен:\n{output}"
    assert "build profile:" in output, f"профиль сборки не напечатан:\n{output}"
    assert "модель не установлена" in output, (
        f"отсутствие модели не объявлено — это тихая заглушка (T-01-05-05):\n{output}"
    )
    assert "MemTotal" in output, f"источник числа памяти не назван:\n{output}"
    # Требование поставки прозвучало, хотя порог для старта был другим.
    assert "16.00 GiB" in output, f"требование поставки не объявлено:\n{output}"
    assert "не запустится" in output, (
        f"на 8 GiB контур встал, но не сказал, что модель здесь не пойдёт:\n{output}"
    )


def test_the_gate_runs_on_the_real_host_and_names_its_source() -> None:
    """`corecrm preflight` на ЭТОЙ машине с профилем поставки завершается кодом 0.

    Без подстановок: та самая команда, которую наберёт администратор. На Linux
    источник числа называется по имени файла, на Windows объявляется его
    неприменимость. Молчания не допускается ни в одном из случаев.
    """
    result = _preflight(DELIVERED_PROFILE)
    output = result.stdout + result.stderr

    assert result.returncode == 0, f"preflight отказал на машине разработчика:\n{output}"
    assert ("MemTotal" in output) or ("cgroup" in output) or ("измерить нечем" in output), (
        f"источник числа памяти не назван ни в каком виде:\n{output}"
    )


def test_unreadable_profile_is_a_refusal_not_a_pass(tmp_path: Path) -> None:
    """Профиля железа нет — это отказ, а не «проверка пройдена».

    Отсутствие порога означает, что проверять не с чем. Стартовать в этом случае
    значило бы сделать гейт декоративным: достаточно было бы удалить один файл.
    """
    result = _preflight(tmp_path / "no-such-profile.toml")
    output = result.stdout + result.stderr
    assert result.returncode != 0, f"отсутствие профиля пропустило контур:\n{output}"
    assert "профиль железа не прочитан" in output


# ---------------------------------------------------------------------------
# Профиль поставки — не тестовый, а тот, что уезжает заказчику
# ---------------------------------------------------------------------------
def test_delivered_profile_has_provenance_for_every_number() -> None:
    """Каждое число профиля железа объяснено, а не просто записано."""
    data = tomllib.loads(DELIVERED_PROFILE.read_text("utf-8"))

    assert data["memory"]["rationale"].strip(), "порог поставки без обоснования"
    assert data["memory"]["minimum_rationale"].strip(), "пол без обоснования"
    assert data["provenance"], "раздела [provenance] нет — числа нечем подпереть"

    provenance = data["provenance"]
    for key in ("memory.required_bytes", "memory.minimum_bytes"):
        assert key in provenance, f"у {key} нет строки провенанса"
        assert ("measured" in provenance[key]) or ("declared" in provenance[key]), (
            f"провенанс {key} не помечен ни measured, ни declared: {provenance[key]!r}"
        )

    # Спайк, на который опирается порог, обязан существовать на диске.
    spike = REPO_ROOT / ".planning" / "phases" / "01-foundation" / data["provenance"]["spike"]
    assert spike.is_file(), f"провенанс ссылается на несуществующий {spike}"

    # 16 GiB — требование C-5. Если кто-то опустит порог, это должно быть решением.
    assert data["memory"]["required_bytes"] == 16 * GIB, (
        "порог поставки разошёлся с требованием C-5 (≥16 ГБ) из PROJECT.md"
    )
    assert data["memory"]["minimum_bytes"] < data["memory"]["required_bytes"]


def test_delivered_profile_is_readable_by_the_gate(tmp_path: Path) -> None:
    """Профиль поставки разбирается тем же кодом, что и тестовый.

    Иначе можно было бы получить зелёные тесты на синтетическом TOML и падение
    на том файле, который реально уезжает в образ.
    """
    result = _preflight(DELIVERED_PROFILE)
    output = result.stdout + result.stderr
    assert "preflight: memory" in output, f"профиль поставки не разобрался:\n{output}"
    assert "preflight: delivery_memory" in output, f"требование поставки не объявлено:\n{output}"


def test_entrypoint_runs_the_gate_before_uvicorn() -> None:
    """Гейт стоит в entrypoint ДО передачи управления серверу.

    Проверяется порядок в файле: `corecrm preflight` обязан встретиться раньше
    `exec "$@"`. Внутри приложения гейт был бы бесполезен ровно там, где нужен.
    """
    text = ENTRYPOINT.read_text("utf-8")
    assert "corecrm preflight" in text, "гейт из entrypoint исчез"
    gate = text.index("corecrm preflight")
    handover = text.index('exec "$@"')
    assert gate < handover, (
        "corecrm preflight стоит ПОСЛЕ exec — до него управление уже не вернётся"
    )


@pytest.mark.slow
def test_container_below_the_floor_does_not_come_up() -> None:
    """Контейнер с лимитом памяти ниже порога не поднимается.

    Это та же проверка, что и ``test_refuses_to_start``, но на настоящем лимите
    cgroup, а не на подставленном файле: она доказывает, что число приходит
    именно из cgroup, а не из памяти хоста (Pitfall 8).

    Образ собирается ЗДЕСЬ и под собственным тегом, а не берётся готовым по
    `corecrm-backend:local`. Причина конкретная: тег в `compose.yaml` фиксирован,
    и любой параллельный процесс на том же демоне (соседний агент, сборка из
    другого worktree, CI-раннер) перезаписывает его своим содержимым. Тест,
    полагающийся на общий изменяемый тег, проверяет не свой код, а чужой —
    и падает по причине, к продукту отношения не имеющей. При тёплом кеше
    сборка стоит секунды.
    """
    import shutil

    if shutil.which("docker") is None:
        pytest.skip("docker не найден в PATH — состояние машины, не дефект")

    def _docker(*args: str, timeout: int = 900) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    if _docker("info", "--format", "{{.ServerVersion}}", timeout=120).returncode != 0:
        pytest.skip("демон Docker не запущен — состояние машины, не дефект")

    tag = "corecrm-preflight-test:local"
    build = _docker(
        "build",
        "--target",
        "runtime",
        "-f",
        str(REPO_ROOT / "deploy" / "Dockerfile.backend"),
        "-t",
        tag,
        ".",
    )
    assert build.returncode == 0, (
        f"сборка образа для гейта завершилась кодом {build.returncode}\n"
        f"stdout:\n{build.stdout}\nstderr:\n{build.stderr}"
    )

    result = _docker(
        "run",
        "--rm",
        "-m",
        "512m",
        "--memory-swap",
        "512m",
        "--entrypoint",
        "/usr/local/bin/corecrm-entrypoint",
        tag,
        "corecrm",
        "preflight",
    )
    output = result.stdout + result.stderr

    assert result.returncode != 0, (
        f"контейнер на 512 МБ прошёл гейт — значит порог не проверяется:\n{output}"
    )
    assert "0.50 GiB" in output, f"фактический лимит cgroup не назван:\n{output}"
    assert "cgroup" in output, f"число взято не из cgroup — это Pitfall 8 в чистом виде:\n{output}"
    assert "1.00 GiB" in output, f"требуемое число не названо:\n{output}"
