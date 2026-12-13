"""OPS-02 (часть a) — профиль сборки выбирается сам и виден в трёх местах.

Требование переписано владельцем 2026-08-07: жёсткого отказа сборки без AVX-512
больше нет, есть два профиля с автовыбором. Обязательным стало другое — **молча
деградировать нельзя**. Поэтому проверяется не «сборка упала», а «выбор сделан
верно и виден».

Три места видимости, все обязательны:

1. ``/etc/corecrm/build-profile`` в образе — отметка поставки;
2. ``GET /api/system/version`` → поле ``build_profile``;
3. строка баннера ``build profile: …``, которую печатает ``corecrm preflight``
   до старта uvicorn (``deploy/entrypoint.sh``).

Ветка ``avx2`` проверяется на машине с AVX-512 и наоборот — через объявленный
тестовый шов ``CORECRM_FAKE_CPU_FLAGS`` стадии ``cpucheck``. Шов виден в самой
отметке полем ``flags_source``, поэтому подставленные флаги не могут выдать себя
за измеренные; это утверждение проверяется здесь же.

Демон Docker может быть не запущен — это состояние машины, а не дефект.
Тест даёт ``skip`` с названной причиной, а не падает.
"""

from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

import corecrm.api.system as system_module
from corecrm.api.app import app
from corecrm.preflight import BUILD_PROFILE_STAMP_ENV, read_build_profile

# backend/tests/integration/test_build_profile.py -> корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = REPO_ROOT / "deploy" / "Dockerfile.backend"

BUILD_TIMEOUT_SECONDS = 600
RUN_TIMEOUT_SECONDS = 120

#: Образ модели. Тег тот же, что в compose.yaml: сверяется профиль ПОСТАВКИ,
#: а не образа, собранного тестом под себя.
LLM_IMAGE = "corecrm-llm:local"

#: Адрес ``llama-server`` внутри сети контура. Пусто => контур с моделью не
#: поднят, и сверять профиль не с чем.
LLM_URL_ENV = "CORECRM_LLM_URL"

#: Адрес API уже поднятого контура. Порт переопределяем: 8000 на машине
#: администратора бывает занят (та же причина, что у ``CORECRM_API_PORT``).
API_URL_ENV = "CORECRM_API_URL"

#: Реальная строка `flags` из /proc/cpuinfo сокращена до значимого: проверка про
#: наличие одного слова, а не про полный набор возможностей процессора.
FLAGS_WITH_AVX512 = "flags : fpu vme de pse tsc msr avx avx2 avx512f avx512dq avx512bw"
FLAGS_WITHOUT_AVX512 = "flags : fpu vme de pse tsc msr avx avx2 fma f16c"


# ---------------------------------------------------------------------------
# Вспомогательное
# ---------------------------------------------------------------------------
def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    # Аргументы собираются из констант модуля, а не из внешнего ввода.
    return subprocess.run(
        argv,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker не найден в PATH — стадию cpucheck собирать нечем (состояние машины)"
    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"демон Docker не отвечает: {exc}"
    if info.returncode != 0:
        return (
            "демон Docker не запущен — это состояние машины, а не дефект сборки. "
            f"Ответ docker info: {info.stderr.strip() or info.stdout.strip()}"
        )
    return None


def parse_stamp(text: str) -> dict[str, str]:
    """Разбор отметки в пары ключ=значение (та же форма, что читает preflight)."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def _build_cpucheck(tag: str, fake_flags: str) -> str:
    """Собрать ТОЛЬКО стадию cpucheck и вернуть содержимое отметки."""
    build = _run(
        [
            "docker",
            "build",
            "--target",
            "cpucheck",
            "--build-arg",
            f"CORECRM_FAKE_CPU_FLAGS={fake_flags}",
            "-f",
            str(DOCKERFILE),
            "-t",
            tag,
            ".",
        ],
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    assert build.returncode == 0, (
        f"сборка стадии cpucheck завершилась кодом {build.returncode}\n"
        f"stdout:\n{build.stdout}\nstderr:\n{build.stderr}"
    )
    show = _run(
        ["docker", "run", "--rm", tag, "cat", "/build-profile"], timeout=RUN_TIMEOUT_SECONDS
    )
    assert show.returncode == 0, f"чтение отметки из образа: {show.stderr.strip()}"
    return show.stdout


async def _api_build_profile() -> str:
    """Значение поля ``build_profile`` из ``GET /api/system/version``.

    Транспорт ASGI: lifespan не запускается, пул БД остаётся закрытым, и
    ``schema_version`` честно приходит ``null``. Проверяется профиль, а не БД.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/system/version")
    assert response.status_code == 200, response.text
    value: str = response.json()["build_profile"]
    return value


def _preflight_output() -> str:
    """stdout+stderr команды ``corecrm preflight`` в текущем окружении."""
    result = _run([sys.executable, "-m", "corecrm.cli", "preflight"], timeout=RUN_TIMEOUT_SECONDS)
    return result.stdout + result.stderr


def _contour_api_base() -> str:
    """Адрес API поднятого контура — с теми же переопределениями, что у compose."""
    explicit = os.environ.get(API_URL_ENV, "").strip()
    if explicit:
        return explicit.rstrip("/")
    port = os.environ.get("CORECRM_API_PORT", "8000")
    return f"http://127.0.0.1:{port}"


def _llm_image_stamp() -> tuple[str | None, str]:
    """Отметка профиля, которую несёт образ ``llm``: ``(текст, чем взято)``.

    Сначала — из ЗАПУЩЕННОГО контейнера контура: это то, что реально работает.
    Если контейнер не запущен (весов нет, идёт рестарт), берётся тот же файл из
    самого образа. Разница между этими двумя источниками невозможна по
    построению — образ один, — а вот пропустить сверку из-за перезапускающегося
    контейнера было бы дырой ровно в том месте, ради которого узел существует.

    ``None`` в первом элементе означает «спросить не у кого» — и второй элемент
    называет, что именно не получилось.
    """
    running = _run(
        ["docker", "compose", "exec", "-T", "llm", "cat", "/etc/corecrm/build-profile"],
        timeout=RUN_TIMEOUT_SECONDS,
    )
    if running.returncode == 0 and running.stdout.strip():
        return running.stdout, "запущенный контейнер сервиса llm"

    from_image = _run(
        ["docker", "run", "--rm", "--entrypoint", "cat", LLM_IMAGE, "/etc/corecrm/build-profile"],
        timeout=RUN_TIMEOUT_SECONDS,
    )
    if from_image.returncode == 0 and from_image.stdout.strip():
        return from_image.stdout, f"образ {LLM_IMAGE}"

    return None, (
        "ни запущенный сервис llm, ни образ "
        f"{LLM_IMAGE} не отдали отметку профиля.\n"
        f"docker compose exec: {running.stderr.strip() or running.stdout.strip()}\n"
        f"docker run: {from_image.stderr.strip() or from_image.stdout.strip()}"
    )


# ---------------------------------------------------------------------------
# Читатель отметки — без Docker, быстрый прогон
# ---------------------------------------------------------------------------
def test_missing_stamp_is_unknown_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отметки нет — это ``unknown`` с причиной, а не пустая строка."""
    monkeypatch.setenv(BUILD_PROFILE_STAMP_ENV, str(tmp_path / "no-such-file"))
    profile = read_build_profile()
    assert profile.name == "unknown"
    assert profile.banner == "build profile: unknown (no build stamp)"
    assert profile.degraded is True


def test_corrupt_stamp_does_not_leak_into_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Испорченная отметка становится ``unknown``, а не проезжает как есть.

    Значение из отметки попадает в публичный ответ о версии. Пропустить туда
    произвольную строку значило бы отдать наружу то, что положил в образ кто
    угодно; ``unknown`` с причиной делает порчу видимой.
    """
    stamp = tmp_path / "build-profile"
    stamp.write_text("profile=sse2\nforced=0\n", encoding="utf-8")
    monkeypatch.setenv(BUILD_PROFILE_STAMP_ENV, str(stamp))
    profile = read_build_profile()
    assert profile.name == "unknown"
    assert "sse2" in profile.reason


def test_avx512_banner_has_no_parenthetical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``build profile: avx512`` — и ничего больше: добавить к имени нечего."""
    stamp = tmp_path / "build-profile"
    stamp.write_text(
        "profile=avx512\nforced=0\nflags_source=/proc/cpuinfo\nreason=\n", encoding="utf-8"
    )
    monkeypatch.setenv(BUILD_PROFILE_STAMP_ENV, str(stamp))
    profile = read_build_profile()
    assert profile.banner == "build profile: avx512"
    assert profile.degraded is False


def test_no_avx512_build_gate_remains() -> None:
    """Отказа сборки по признаку AVX-512 в Dockerfile нет — требование изменено.

    Проверяется буквой критерия приёмки: ``exit 1`` в файле отсутствует. Ошибка
    конфигурации (недопустимое значение ``CORECRM_FORCE_BUILD_PROFILE``)
    завершается кодом 78 (EX_CONFIG) — это неверный аргумент сборки, а не гейт.
    """
    text = DOCKERFILE.read_text("utf-8")
    assert "exit 1" not in text, (
        "в deploy/Dockerfile.backend снова появился `exit 1`. Жёсткий гейт по "
        "AVX-512 отменён владельцем 2026-08-07: сборка обязана выбирать профиль, "
        "а не падать."
    )
    assert "AS cpucheck" in text, "стадия cpucheck пропала — профиль выбирать некому"


def test_version_answer_does_not_learn_about_the_model_path() -> None:
    """Ответ о версии не узнаёт ни про веса, ни про адрес модели (T-02-04-05).

    Правило ``system.py:7-9`` («ни DSN, ни имён ролей, ни путей») записано в
    докстроке модуля и до фазы 2 держалось само собой: раскрывать было нечего.
    С появлением сервиса ``llm`` появились и путь к GGUF, и адрес
    ``llama-server`` — то есть впервые появилось что нарушать. Проверка стоит
    здесь, а не в плане, который будет расширять ответ (02-16): правило обязано
    существовать РАНЬШЕ первой попытки добавить поле.

    Ответ доступен любому, кто дотянулся до порта. Путь к весам и внутренний
    адрес модели — это карта контура, отданная бесплатно.
    """
    source_file = inspect.getsourcefile(system_module)
    assert source_file is not None, "у corecrm.api.system нет файла исходника"
    text = Path(source_file).read_text("utf-8")

    forbidden = re.findall(r"(?i)(/models\b|\.gguf|CORECRM_LLM_URL|CORECRM_LLM_MODEL_PATH)", text)
    assert not forbidden, (
        "в corecrm/api/system.py появились путь к весам или адрес модели: "
        f"{sorted(set(forbidden))}. Ответ о версии отдаёт имя профиля и версии, "
        "и ничего про топологию контура (T-02-04-05)."
    )


def test_derived_profile_name_cannot_drift_from_the_stamp() -> None:
    """`build-profile.name` — производная от отметки, а не второй источник.

    Файл существует ради ``Settings.build_profile()`` из плана 01-01, который
    читает путь целиком. Если кто-то заменит вывод ``sed`` на литерал, значение
    в баннере приложения разойдётся с ответом о версии — то есть вернётся ровно
    та тихая деградация, которую запрещает OPS-02.
    """
    text = DOCKERFILE.read_text("utf-8")
    assert "sed -n 's/^profile=//p' /etc/corecrm/build-profile" in text, (
        "производный файл профиля перестал выводиться из отметки одной командой"
    )
    assert "ENV CORECRM_BUILD_PROFILE_PATH=/etc/corecrm/build-profile.name" in text, (
        "Settings.build_profile() снова смотрит мимо производного файла"
    )


# ---------------------------------------------------------------------------
# Критерий 1 фазы 12 — образ ставит колесо, а не дерево (план 12-06)
# ---------------------------------------------------------------------------
def dockerfile_stages(text: str) -> dict[str, str]:
    """Инструкции Dockerfile по стадиям: комментарии выброшены, продолжения склеены.

    Стадия — от ``FROM … AS <имя>`` до следующего ``FROM``. Комментарии
    выбрасываются намеренно: абзац-довод над инструкцией вправе назвать
    отвергнутый кандидат словами, а узел смотрит только на то, что исполнит
    Docker. Строка, оканчивающаяся ``\\``, склеивается со следующей — одна
    инструкция ``RUN`` читается одной строкой.
    """
    stages: dict[str, list[str]] = {}
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = re.match(r"FROM\s+\S+\s+AS\s+([\w-]+)$", line, re.IGNORECASE)
        if header:
            current = stages.setdefault(header.group(1), [])
            continue
        if current is not None:
            current.append(line)
    return {name: "\n".join(lines).replace("\\\n", " ") for name, lines in stages.items()}


def wheel_install_problems(text: str) -> list[str]:
    """Чем рецепт образа отступает от «образ ставит колесо `corecrm`» (пусто — ничем)."""
    stages = dockerfile_stages(text)
    build, runtime = stages.get("build"), stages.get("runtime")
    if build is None or runtime is None:
        return [f"нет стадии build или runtime — читать нечего: {sorted(stages)}"]
    problems: list[str] = []
    if not re.search(r"\buv build --wheel\b", build):
        problems.append("стадия build не собирает колесо corecrm (`uv build --wheel`)")
    if not re.search(r"\buv pip install\b[^\n]*--no-deps[^\n]*\.whl", build):
        problems.append("стадия build не ставит колесо `uv pip install … --no-deps <колесо>`")
    for sync in re.findall(r"\buv sync\b[^\n&]*", build):
        if "--no-install-project" not in sync:
            problems.append(
                f"`{sync.strip()}` ставит проект в venv редактируемым — "
                "поверх колеса или вместо него"
            )
    for line in re.findall(r"^COPY\b[^\n]*", runtime, re.MULTILINE):
        words = line.split()[1:]
        if any(word.startswith("--from=") for word in words):
            continue
        sources = [word for word in words if not word.startswith("--")][:-1]
        if any(source.startswith("backend/") for source in sources):
            problems.append(f"стадия runtime копирует дерево бэкенда мимо колеса: `{line}`")
    if "COPY --from=build /app/backend/.venv /app/backend/.venv" not in runtime:
        problems.append("стадия runtime не берёт venv стадии build — колесу не на чем приехать")
    return problems


def test_the_image_installs_the_wheel_and_carries_no_source_tree() -> None:
    """Образ ``corecrm-backend`` ставит колесо ``corecrm``, а не дерево исходников.

    Решение владельца «базовый образ ставит колесо» (``12-CONTEXT.md``, план
    ``12-06``): то, что пиннит слой заказчика, и есть то, что исполняется в
    контуре. До плана стадия build ставила проект редактируемым, а runtime
    копировал исходники и миграции рядом с venv по тому же пути посимвольно —
    исполнялось дерево, а не артефакт поставки, и образ слоя ``FROM
    corecrm-backend`` унаследовал бы именно его. Узел держит четыре свойства:

    * build собирает колесо и ставит его ``--no-deps``: зависимости уже стоят
      из лока шагом ``--no-install-project``, второе разрешение могло бы уйти
      мимо лока;
    * ни один ``uv sync`` не ставит проект: без ``--no-install-project`` он
      вернул бы в venv editable-запись, указывающую в дерево;
    * runtime не копирует ничего из ``backend/``: миграции и ``alembic.ini``
      едут внутри колеса (``force-include`` → ``corecrm/_delivery``), путь к ним
      вычисляет ``corecrm.delivery``;
    * runtime берёт venv стадии build — единственный путь колеса в образ.

    Что колесо в собранном образе действительно исполняется из
    ``site-packages``, доказывает ручной шаг плана 12-06 (``docker run …
    corecrm.__file__``); этот узел текстовый и стоит в быстрой полосе.
    """
    problems = wheel_install_problems(DOCKERFILE.read_text("utf-8"))
    assert problems == [], (
        "deploy/Dockerfile.backend не ставит колесо corecrm (решение владельца «базовый "
        "образ ставит колесо», план 12-06):\n  - " + "\n  - ".join(problems)
    )


#: Прежняя форма рецепта (до плана 12-06), сокращённая до значимых строк.
_EDITABLE_FORM = """\
FROM python:3.13-slim AS build
RUN uv sync --frozen --no-dev --extra seed --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --extra seed
FROM python:3.13-slim AS runtime
COPY --from=build /app/backend/.venv /app/backend/.venv
COPY backend/pyproject.toml backend/README.md backend/alembic.ini ./
COPY backend/src ./src
COPY backend/migrations ./migrations
COPY deploy/entrypoint.sh /usr/local/bin/corecrm-entrypoint
"""

#: Форма колеса; в комментарии runtime отвергнутый кандидат назван словами.
_WHEEL_FORM = """\
FROM python:3.13-slim AS build
RUN uv sync --frozen --no-dev --extra seed --no-install-project
COPY backend/src ./src
RUN uv build --wheel --out-dir /tmp/dist \\
 && uv pip install --python /app/backend/.venv/bin/python --no-deps /tmp/dist/corecrm-*.whl
FROM python:3.13-slim AS runtime
# прежде здесь стояло: COPY backend/src ./src
COPY --from=build /app/backend/.venv /app/backend/.venv
COPY deploy/entrypoint.sh /usr/local/bin/corecrm-entrypoint
"""


def test_the_wheel_install_check_actually_catches_the_editable_form() -> None:
    """Канарейка: прежняя форма даёт все отказы поимённо, форма колеса — ни одного.

    Без неё зелёный узел выше мог бы значить «разбор стадий ничего не нашёл»:
    например, заголовок ``FROM … AS`` не распознан, и обе стадии пусты.
    """
    problems = wheel_install_problems(_EDITABLE_FORM)
    assert len(problems) == 6, problems
    assert any("uv build --wheel" in problem for problem in problems), problems
    assert any("--no-deps" in problem for problem in problems), problems
    assert any("редактируемым" in problem for problem in problems), problems
    copied = [problem for problem in problems if "мимо колеса" in problem]
    assert len(copied) == 3, copied
    assert wheel_install_problems(_WHEEL_FORM) == []
    assert wheel_install_problems("FROM python:3.13-slim\nRUN true\n") != []


# ---------------------------------------------------------------------------
# OPS-02 — строка карты валидации из 01-VALIDATION.md
# ---------------------------------------------------------------------------
@pytest.mark.slow
async def test_profile_matches_cpu_and_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPS-02: профиль выбран по флагам CPU и совпадает во всех трёх местах."""
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    assert DOCKERFILE.is_file(), f"нет {DOCKERFILE}"

    branches = (
        (FLAGS_WITH_AVX512, "avx512", ""),
        (FLAGS_WITHOUT_AVX512, "avx2", "host cpu lacks avx512f"),
    )

    for flags, expected_profile, expected_reason in branches:
        stamp_text = _build_cpucheck(f"corecrm-cpucheck-test:{expected_profile}", flags)
        fields = parse_stamp(stamp_text)

        # --- место 1: отметка в образе ---
        assert fields.get("profile") == expected_profile, (
            f"флаги {flags!r} дали профиль {fields.get('profile')!r}, "
            f"ожидался {expected_profile!r}. Отметка целиком:\n{stamp_text}"
        )
        assert fields.get("reason", "") == expected_reason, stamp_text
        assert fields.get("forced") == "0", "автовыбор не должен помечаться как forced"
        assert "test seam" in fields.get("flags_source", ""), (
            "тестовый шов не отмечен в flags_source — подставленные флаги смогли бы "
            f"выдать себя за измеренные. Отметка:\n{stamp_text}"
        )

        # Дальше поставка читает ЭТУ ЖЕ отметку тем же кодом.
        stamp_file = tmp_path / f"build-profile-{expected_profile}"
        stamp_file.write_text(stamp_text, encoding="utf-8")
        monkeypatch.setenv(BUILD_PROFILE_STAMP_ENV, str(stamp_file))

        expected_banner = f"build profile: {expected_profile}" + (
            f" ({expected_reason})" if expected_reason else ""
        )

        # --- место 2: ответ о версии ---
        api_value = await _api_build_profile()
        assert api_value == expected_profile, (
            f"GET /api/system/version отдал {api_value!r}, а в отметке образа "
            f"{expected_profile!r} — это и есть тихая деградация, запрещённая OPS-02"
        )

        # --- место 3: строка баннера старта ---
        assert read_build_profile().banner == expected_banner
        output = _preflight_output()
        assert expected_banner in output, (
            "баннер `corecrm preflight` не содержит строку профиля.\n" + output
        )
        if expected_profile != "avx512":
            assert "warning" in output, (
                "деградация до avx2 обязана логироваться уровнем warning с причиной "
                f"(T-01-05-01).\n{output}"
            )
            assert expected_reason in output, f"причина деградации не названа.\n{output}"


# ---------------------------------------------------------------------------
# OPS-02 P2 (D-17) — профиль сборки ОДИН на оба образа поставки
# ---------------------------------------------------------------------------
@pytest.mark.slow
async def test_llm_profile_matches_stamp() -> None:
    """Образ ``llm`` и ответ ``GET /api/system/version`` называют один профиль.

    Смысл узла — не «профиль правильный» (это проверяет
    ``test_profile_matches_cpu_and_is_visible``), а «профиль ОДИН». С фазы 2 в
    поставке два образа, которые собирались под возможности процессора:
    ``corecrm-backend`` и ``corecrm-llm``. Если второй начнёт выбирать профиль
    сам, а не читать отметку первого (``COPY --from=cpucheck`` в
    ``deploy/Dockerfile.llama``), поставка получит два ответа на один вопрос —
    и узнает об этом на чужой машине, где ответы разойдутся.

    Требует поднятого контура: сравнивается то, что реально работает, а не то,
    что написано в файлах. Адреса нет — честный ``skip`` с причиной.
    """
    url = os.environ.get(LLM_URL_ENV, "").strip()
    if not url:
        pytest.skip(
            f"{LLM_URL_ENV} не задан — контур с моделью не поднят, сверять профиль не с чем. "
            "Поднять: bin/corecrm up; затем прогонять с "
            f"{LLM_URL_ENV}=http://llm:8081 (значение важно только как признак "
            "«контур поднят»: сам адрес живёт внутри сети контура)"
        )

    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)

    stamp_text, source = _llm_image_stamp()
    if stamp_text is None:
        pytest.skip(f"профиль образа llm прочитать нечем — {source}")

    llm_profile = parse_stamp(stamp_text).get("profile", "")
    assert llm_profile in ("avx512", "avx2"), (
        f"образ llm ({source}) сообщает профиль {llm_profile!r}, "
        f"а их два: avx512|avx2. Отметка целиком:\n{stamp_text}"
    )

    base = _contour_api_base()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{base}/api/system/version")
    except httpx.HTTPError as exc:
        pytest.skip(
            f"API поднятого контура не отвечает по {base}: {exc}. "
            f"Порт переопределяется {API_URL_ENV} или CORECRM_API_PORT"
        )

    assert response.status_code == 200, response.text
    api_profile = response.json()["build_profile"]

    assert api_profile == llm_profile, (
        f"профиль образа llm ({source}) — {llm_profile!r}, "
        f"а GET {base}/api/system/version отдаёт {api_profile!r}. "
        "Это два ответа на один вопрос в одной поставке: образ llama.cpp обязан "
        "ЧИТАТЬ отметку /etc/corecrm/build-profile, а не выбирать профиль заново "
        "(D-17, deploy/Dockerfile.llama)."
    )
