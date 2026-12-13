"""OPS-01 — «одна команда поднимает контур» как проверяемое утверждение.

Смысл этого файла ровно один: превратить обещание из README в предикат. Всё
остальное в фазе 1 проверяется против кода, а здесь проверяется **поставка** —
собранные образы, порядок запуска сервисов, разделение ролей БД.

Два теста:

* ``test_one_command_up`` — `bin/corecrm up` на **чистом томе** доводит контур до
  состояния, в котором `/healthz` отвечает 200, а `/api/system/version` отдаёт
  непустую версию схемы. Это и есть строка OPS-01 из ``01-VALIDATION.md``.
* ``test_api_does_not_start_before_migrations`` — API физически не может стартовать
  на непроапгрейженной схеме (T-01-04-03). Проверяется не «вроде бы успело», а
  сравнением отметок времени: `migrate` завершился раньше, чем `api` запустился.

.. warning::
   Тесты **разрушительны для СВОЕГО контура**: они выполняют
   ``docker compose down -v``, то есть сносят том с данными. Это цена честного
   прогона «с нуля» — иначе зелёный результат означал бы лишь, что контур уже
   был поднят.

   **Чужого контура они не трогают — ни именем проекта, ни портом (план
   ``02-23``).** Прежняя редакция звала ``docker compose`` без ``-p``, то есть
   попадала в ГЛОБАЛЬНЫЙ для демона проект ``corecrm``, и её ``down -v`` сносил
   том у любого, кто в этот момент держал контур поднятым. Цена измерена дважды:
   находка ``02-03`` (браузерный прогон рассыпался на ``connect ECONNREFUSED``,
   контейнеры ``corecrm-*`` исчезли между двумя командами) и находка ``01-16``
   (``Bind for 127.0.0.1:8000 failed: port is already allocated``). Второй
   случай показывает, что имени проекта мало: два проекта с разными именами, но
   одинаковыми хостовыми портами сталкиваются на демоне так же надёжно, как
   один.

   Поэтому у модуля СВОЁ имя проекта и СВОИ хостовые порты — набор C раскладки
   фазы: api **8020**, web **8100** (набор A — умолчания продукта 8000/8080,
   набор B — контур приёмки 8010/8090). Задаются они СВОИМИ именами переменных
   ``CORECRM_DEPLOYTEST_*``; контурные ``CORECRM_API_PORT``/``CORECRM_WEB_PORT``
   модуль ТОЛЬКО ПИШЕТ в окружение дочернего вызова и никогда не читает из
   своего — см. :func:`child_environment`.

Демон Docker может быть не запущен — это **состояние машины, а не дефект**.
В таком случае тест даёт ``skip`` с текстом, называющим причину, а не падает:
красный тест здесь означал бы «поставка сломана», и путать эти два состояния
нельзя.

**Маркер ``slow`` стоит на двух тестах, поднимающих контур, а не на модуле.**
Узлы-охранники ниже — чистые: они читают собственный исходник и собственные
чистые функции, Docker им не нужен. Их место в быстрой полосе, а не в медленной:
вызов, добавленный мимо обёртки, обязан краснеть ДО того, как кто-нибудь
запустит медленный прогон и снесёт чужой том.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

# backend/tests/integration/test_deploy.py -> корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_FILE = REPO_ROOT / "compose.yaml"
WRAPPER = REPO_ROOT / "bin" / "corecrm"
#: Сборочная цель образа скелета в ``compose.yaml`` (CR-D01 ревью фазы 12).
SKELETON_SERVICE = "skeleton"

#: Собственный исходник. Узлы-охранники читают его, а не список известных мест:
#: правило, стерегущее место, ловит только тех, кто пишет туда же.
SELF = Path(__file__).resolve()

#: Холодная сборка образов (npm ci + uv sync) занимает минуты. Верхняя граница
#: щедрая намеренно: тест обязан отличать «медленно» от «зависло».
UP_TIMEOUT_SECONDS = 900
#: Готовность HTTP после того, как compose вернул управление.
READY_TIMEOUT_SECONDS = 180
POLL_INTERVAL_SECONDS = 2.0
COMPOSE_CALL_TIMEOUT_SECONDS = 300

#: Готовность МОДЕЛИ: сервис ``llm`` объявил себя healthy своим healthcheck'ом.
#:
#: Число не меньше окна, объявленного в ``compose.yaml`` (блок ``llm``):
#: ``start_period: 300s`` плюс ``retries: 30`` по ``interval: 10s`` — то есть
#: 600 с, в течение которых контур ЕЩЁ ИМЕЕТ ПРАВО не объявлять отказ. Меньшее
#: значение красило бы узел по СВОЕМУ таймауту раньше, чем контур успеет
#: сказать ``unhealthy``, и красное «машина медленная» стало бы неотличимо от
#: красного «поставка сломана» (T-02-43-07).
MODEL_READY_TIMEOUT_SECONDS = 660

#: Готовность ВОРКЕРА тем же счётом по его собственному healthcheck'у (блок
#: ``worker``): ``start_period: 120s`` плюс ``retries: 12`` по ``interval: 10s``
#: — 240 с, плюс запас на интервал опроса.
WORKER_READY_TIMEOUT_SECONDS = 300

# ---------------------------------------------------------------------------
# Имя проекта и порты: СВОИ, и задаются СВОИМИ именами переменных
# ---------------------------------------------------------------------------

#: Ключ, которым ``docker compose`` читает имя проекта из окружения. Модуль
#: пишет его в дочернее окружение И передаёт флагом ``-p``: первое нужно
#: ``bin/corecrm``, который зовёт compose сам, второе — вызовам этого модуля.
COMPOSE_PROJECT_ENV = "COMPOSE_PROJECT_NAME"

PROJECT_ENV = "CORECRM_DEPLOYTEST_PROJECT"
DEPLOYTEST_API_PORT_ENV = "CORECRM_DEPLOYTEST_API_PORT"
DEPLOYTEST_WEB_PORT_ENV = "CORECRM_DEPLOYTEST_WEB_PORT"

#: Умолчание имени проекта. ЗАВЕДОМО отлично от ``corecrm``: суффикс сообщает,
#: чей это контур, а параллельные исполнители переопределяют переменной.
DEFAULT_PROJECT = "corecrm-deploytest"

#: Набор C раскладки хостовых портов фазы. Числа выбраны потому, что во всём
#: дереве вне ``.planning/`` их сегодня нет ни в одном файле: они не заняты ни
#: продуктом (набор A — 8000/8080), ни контуром приёмки (набор B — 8010/8090,
#: там браузерный сьют дал 51 из 51).
DEFAULT_API_PORT = "8020"
DEFAULT_WEB_PORT = "8100"

#: Имена, которыми ХОСТОВЫЕ порты читает ``compose.yaml`` (строки 122 и 275) и
#: обёртка ``bin/corecrm`` (строки 25–26).
#:
#: **Модуль эти два имени только ПИШЕТ и никогда не читает, и это не стиль.**
#: План ``02-28`` прогоняет модуль в окружении, которое обе переменные уже
#: несёт со значениями поднятого контура приёмки. Читай модуль их отсюда — он
#: унаследовал бы 8010/8090 и столкнулся бы с живым контуром, то есть разведение
#: портов не сняло бы столкновение, а перенесло его на другую дверь.
CONTOUR_API_PORT_ENV = "CORECRM_API_PORT"
CONTOUR_WEB_PORT_ENV = "CORECRM_WEB_PORT"

#: Каталог весов на ХОСТЕ и путь к весам ВНУТРИ контейнера — те же два имени,
#: которыми их читает ``compose.yaml`` (``${CORECRM_MODELS_DIR:-./models}`` у
#: обоих томов и ``${CORECRM_LLM_MODEL_PATH:-…}`` у команды ``llm``).
#:
#: Эти два модуль ЧИТАЕТ, в отличие от контурных портов выше, и причина
#: обратная: значение прогона здесь и есть предмет — по нему узел способности
#: отличает «весов на машине нет» от «поставка сломана». Затирать его было бы
#: ровно наоборот вредно.
MODELS_DIR_ENV = "CORECRM_MODELS_DIR"
LLM_MODEL_PATH_ENV = "CORECRM_LLM_MODEL_PATH"

#: Умолчания тех же двух ключей, списанные с ``compose.yaml``.
DEFAULT_MODELS_DIR = "./models"
DEFAULT_MODEL_PATH = "/models/GigaChat3.1-10B-A1.8B-q4_K_M.gguf"


def _own(env_var: str, default: str, env: Mapping[str, str] | None = None) -> str:
    """Значение собственной переменной модуля с объявленным умолчанием.

    Пустая строка приравнена к отсутствию — по образцу
    ``tests/conftest.py::resolve_service`` и по той же причине: переменная,
    объявленная пустой в CI, это «не задано», а не «задано пустым».
    """
    source = os.environ if env is None else env
    return source.get(env_var, "").strip() or default


def project_name(env: Mapping[str, str] | None = None) -> str:
    """Имя compose-проекта гейта. Никогда не ``corecrm``, если не попросили явно."""
    return _own(PROJECT_ENV, DEFAULT_PROJECT, env)


def api_port(env: Mapping[str, str] | None = None) -> str:
    """Хостовый порт ``api`` гейта — набор C."""
    return _own(DEPLOYTEST_API_PORT_ENV, DEFAULT_API_PORT, env)


def web_port(env: Mapping[str, str] | None = None) -> str:
    """Хостовый порт ``web`` гейта — набор C."""
    return _own(DEPLOYTEST_WEB_PORT_ENV, DEFAULT_WEB_PORT, env)


def api_base(env: Mapping[str, str] | None = None) -> str:
    """Адрес API ГЕЙТА, а не чужого контура.

    Собирается из порта модуля. Константа ``8000`` здесь была бы хуже, чем
    бесполезной: узел опрашивал бы чужой поднятый контур и мог бы позеленеть на
    чужом ответе — то есть сообщить «поставка работает» о поставке, которую он
    не поднимал.
    """
    return f"http://127.0.0.1:{api_port(env)}"


def child_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Окружение ДОЧЕРНЕГО вызова: имя проекта и оба хостовых порта.

    Три ключа пишутся ВСЕГДА, а не «если не заданы». Значение, стоящее в
    окружении прогона, обязано быть затёрто: иначе правило «у гейта свои порты»
    держалось бы на том, что его никто не запускает рядом с контуром — а именно
    рядом с контуром его и запускает план ``02-28``.

    ``bin/corecrm`` и ``docker compose`` читают эти имена из окружения сами
    (обёртка — строки 25–26, compose — ``COMPOSE_PROJECT_NAME``), поэтому
    второй половины правки в самой обёртке нет и искать её там не нужно.
    """
    source = os.environ if env is None else env
    child = dict(source)
    child[COMPOSE_PROJECT_ENV] = project_name(source)
    child[CONTOUR_API_PORT_ENV] = api_port(source)
    child[CONTOUR_WEB_PORT_ENV] = web_port(source)
    return child


def compose_argv(*args: str, env: Mapping[str, str] | None = None) -> list[str]:
    """Аргументы ``docker compose`` — ЕДИНСТВЕННОЕ место, где они собираются.

    ``-p`` стоит здесь, а не у вызывающего, потому что вызывающих больше одного,
    а забыть можно ровно один раз: цена забытого ``-p`` — снесённый том чужого
    проекта. Узел-охранник
    :func:`test_every_docker_compose_call_of_this_module_names_its_own_project`
    читает исходник модуля и краснеет на любом ``docker compose``, собранном
    мимо этой функции.
    """
    return ["docker", "compose", "-p", project_name(env), "-f", str(COMPOSE_FILE), *args]


# ---------------------------------------------------------------------------
# Запуск внешних команд
# ---------------------------------------------------------------------------
def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    """Единственная точка запуска внешнего процесса в этом модуле.

    Одна — намеренно: окружение с именем проекта и портами гейта уезжает
    отсюда в КАЖДЫЙ вызов, включая ``bin/corecrm up``. Второй вызов
    ``subprocess.run`` мимо этой функции означал бы вызов без окружения, и
    охранник его ловит.
    """
    # Аргументы собираются здесь же, из констант модуля, а не из внешнего ввода.
    return subprocess.run(
        argv,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=child_environment(),
    )


def _compose(
    *args: str, timeout: int = COMPOSE_CALL_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    return _run(compose_argv(*args), timeout=timeout)


def _compose_logs() -> str:
    """Логи контура — чтобы падение по таймауту говорило, ЧТО именно не поднялось."""
    try:
        result = _compose("logs", "--no-color", "--tail", "80", timeout=60)
    except subprocess.TimeoutExpired:
        return "(docker compose logs не ответил)"
    return result.stdout or result.stderr or "(логи пусты)"


def _posix_shell() -> str | None:
    """POSIX-оболочка для запуска ``bin/corecrm``.

    На Windows это Git Bash. Отсутствие оболочки — состояние машины, а не дефект
    поставки, поэтому вызывающая сторона делает skip, а не fail.
    """
    for candidate in ("sh", "bash"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _docker_unavailable_reason() -> str | None:
    """``None``, если контур можно поднимать. Иначе — человекочитаемая причина."""
    if shutil.which("docker") is None:
        return "docker не найден в PATH — контур поднимать нечем (состояние машины, не дефект)"

    try:
        version = _compose("version", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker compose не отвечает: {exc}"
    if version.returncode != 0:
        return f"docker compose (v2) недоступен: {version.stderr.strip() or version.stdout.strip()}"

    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"демон Docker не отвечает: {exc}"
    if info.returncode != 0:
        return (
            "демон Docker не запущен — это состояние машины, а не дефект контура. "
            f"Запустите Docker Desktop и повторите. Ответ docker info: "
            f"{info.stderr.strip() or info.stdout.strip()}"
        )
    return None


def _model_weights_reason() -> str | None:
    """``None``, если веса модели на месте. Иначе — человекочитаемая причина.

    Отсутствие весов — **состояние машины, а не дефект поставки**: то же
    правило, которое докстрока модуля объявляет для незапущенного демона
    Docker, и по той же причине. ``llama-server`` без файла весов healthy не
    станет НИКОГДА, поэтому красный узел здесь сообщал бы «поставка сломана» —
    утверждение, которого прогон без весов установить не может. Цена измерена:
    находка ``02-23`` — 132 с до отказа ``failed to open GGUF file``.

    Каталог берётся из :data:`MODELS_DIR_ENV`, имя файла — из хвоста
    :data:`LLM_MODEL_PATH_ENV`: этот путь КОНТЕЙНЕРНЫЙ (``/models/…``), а
    смотреть надо на хостовую сторону того же тома, поэтому берётся имя, а не
    путь целиком. ``PurePosixPath`` — потому что путь пишет compose, а не
    хозяйская ОС: на Windows ``Path`` разобрал бы ``/models/x.gguf`` иначе.
    """
    models_dir = Path(_own(MODELS_DIR_ENV, DEFAULT_MODELS_DIR))
    if not models_dir.is_absolute():
        models_dir = (REPO_ROOT / models_dir).resolve()
    weights = models_dir / PurePosixPath(_own(LLM_MODEL_PATH_ENV, DEFAULT_MODEL_PATH)).name
    if weights.is_file():
        return None
    return (
        f"весов модели нет: файл {weights} отсутствует. Каталог берётся из "
        f"{MODELS_DIR_ENV} (умолчание {DEFAULT_MODELS_DIR}), имя файла — из "
        f"{LLM_MODEL_PATH_ENV} (умолчание {DEFAULT_MODEL_PATH}). Это состояние "
        "машины, а не дефект поставки: llama-server без весов healthy не станет "
        "никогда, и красный узел здесь означал бы «поставка сломана» — путать эти "
        "два состояния нельзя (то же правило, что для демона Docker выше)."
    )


# ---------------------------------------------------------------------------
# Состояние сервисов
# ---------------------------------------------------------------------------
def _services() -> dict[str, dict[str, Any]]:
    """Состояние всех сервисов проекта, включая завершившиеся.

    ``-a`` обязателен: без него одноразовый ``migrate`` в выводе отсутствует —
    он уже вышел, — и проверять было бы нечего.
    """
    result = _compose("ps", "-a", "--format", "json")
    raw = result.stdout.strip()
    if not raw:
        return {}
    # Разные версии compose печатают то массив, то по объекту на строку.
    entries: list[dict[str, Any]]
    if raw.startswith("["):
        entries = json.loads(raw)
    else:
        entries = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return {entry["Service"]: entry for entry in entries}


def _inspect(container_id: str, go_template: str) -> str:
    result = _run(["docker", "inspect", container_id, "--format", go_template], timeout=60)
    assert result.returncode == 0, f"docker inspect {container_id}: {result.stderr.strip()}"
    return result.stdout.strip()


def _parse_docker_time(value: str) -> datetime:
    """Разобрать отметку времени Docker.

    Docker печатает наносекунды (девять знаков), а ``datetime.fromisoformat``
    принимает три или шесть. Дробная часть усекается до микросекунд — точности
    заведомо достаточно, разрыв между событиями измеряется сотнями миллисекунд.
    """
    normalized = re.sub(r"\.(\d{6})\d+", r".\1", value.strip())
    normalized = normalized.replace("Z", "+00:00")
    return datetime.fromisoformat(normalized)


def _wait_for(check: Any, *, what: str, timeout: int) -> None:
    """Дождаться условия или упасть, приложив логи контура.

    ``check`` возвращает ``(готово, что видно сейчас)``. Тест, падающий просто
    «по таймауту», заставляет разбираться руками; здесь причина уже в сообщении.
    """
    deadline = time.monotonic() + timeout
    seen = "(состояние ни разу не прочитано)"
    while time.monotonic() < deadline:
        ready, seen = check()
        if ready:
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise AssertionError(
        f"{what} — не наступило за {timeout} с.\n"
        f"Последнее наблюдавшееся состояние: {seen}\n\n"
        f"Логи контура:\n{_compose_logs()}"
    )


def _http_json(path: str) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(f"{api_base()}{path}", headers={"Accept": "application/json"})
    # Схема и хост заданы константами модуля: это localhost собственного контура.
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
        payload: dict[str, Any] = json.loads(body) if body else {}
        status: int = response.status
        return status, payload


# ---------------------------------------------------------------------------
# Фикстура
# ---------------------------------------------------------------------------
@pytest.fixture
def clean_contour() -> Any:
    """Чистый том до теста и после него.

    ``down -v`` с обеих сторон, а не только перед: повторяемость — это отдельное
    требование приёмки, и она держится на том, что тест убирает за собой даже
    когда падает.
    """
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(reason)
    if _posix_shell() is None:
        pytest.skip("POSIX-оболочка (sh/bash) не найдена — bin/corecrm запустить нечем")
    assert COMPOSE_FILE.is_file(), f"нет {COMPOSE_FILE}"
    assert WRAPPER.is_file(), f"нет {WRAPPER}"

    _compose("down", "-v")
    # Образ скелета — первым, как у обёртки (CR-D01 ревью фазы 12). У процессов бэкенда
    # секции build: нет, и узлы, зовущие compose напрямую (`up -d --build worker`,
    # `up -d api`), иначе подняли бы `migrate`/`api` на образе прежнего дерева, а сборка
    # `llm` не нашла бы отметки профиля, если образа скелета ещё нет вовсе.
    built = _compose("build", SKELETON_SERVICE, timeout=UP_TIMEOUT_SECONDS)
    assert built.returncode == 0, (
        f"docker compose build {SKELETON_SERVICE} завершился кодом {built.returncode}\n"
        f"stdout:\n{built.stdout}\nstderr:\n{built.stderr}"
    )
    try:
        yield
    finally:
        _compose("down", "-v")


# ---------------------------------------------------------------------------
# Узлы-охранники: чужого не трогаем ни именем проекта, ни портом
#
# Docker им не нужен, поэтому маркера ``slow`` на них НЕТ: вызов, добавленный
# мимо обёртки, обязан краснеть до медленного прогона, а не во время него.
# ---------------------------------------------------------------------------


def _docker_compose_argv_literals(source: str) -> list[list[str]]:
    """Список-литералы исходника, собирающие командную строку ``docker compose``.

    Ищутся именно списки строковых литералов, где рядом стоят ``docker`` и
    ``compose``: это и есть форма, которой запускают compose. Разбор
    синтаксическим деревом, а не грепом — грепу пришлось бы угадывать переносы
    строк, а форматтер их расставляет по своему усмотрению.
    """
    tree = ast.parse(source, filename=str(SELF))
    found: list[list[str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.List):
            continue
        literals = [
            element.value
            for element in node.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
        if "docker" in literals and "compose" in literals:
            found.append(literals)
    return found


def test_every_docker_compose_call_of_this_module_names_its_own_project() -> None:
    """У КАЖДОГО вызова ``docker compose`` этого модуля есть ``-p``.

    Утверждается «у всех», а не «у первого»: следующий вызов, добавленный мимо
    :func:`compose_argv`, попал бы в глобальный проект ``corecrm`` молча — и
    цена этого уже измерена дважды (находки ``02-03`` и ``01-16``).
    """
    argvs = _docker_compose_argv_literals(SELF.read_text("utf-8"))

    # Защита от вакуумности: узел, не нашедший ни одной командной строки,
    # обязан краснеть, а не радоваться пустому списку.
    assert argvs, "в модуле не найдено ни одной командной строки docker compose"
    without_project = [argv for argv in argvs if "-p" not in argv]
    assert not without_project, (
        f"вызов docker compose без -p — попадёт в чужой проект: {without_project}"
    )


def test_the_project_guard_actually_catches() -> None:
    """Канарейка. Без неё «чисто» неотличимо от «охранник ничего не смотрит».

    Проверяются обе стороны: вызов мимо обёртки ловится, а список без
    ``compose`` (``docker inspect``, ``docker info``) — нет. Охранник,
    краснеющий на любом упоминании ``docker``, запретил бы и то, у чего проекта
    не бывает, и его выключили бы.
    """
    rogue = 'x = _run(["docker", "compose", "down", "-v"], timeout=1)\n'
    found = _docker_compose_argv_literals(rogue)

    # Ожидание записано КОРТЕЖАМИ, а не списками, и это не стиль: список
    # строковых литералов с ``docker`` и ``compose`` внутри — ровно то, что
    # охранник ловит, и написанный здесь он покраснел бы на собственной
    # канарейке. Правило, краснеющее на своей же пробе, вычёркивают вместе с
    # пробой.
    assert [tuple(argv) for argv in found] == [("docker", "compose", "down", "-v")], found
    assert [argv for argv in found if "-p" not in argv], (
        "охранник не считает вызов мимо обёртки нарушением — он бесполезен"
    )

    fine = (
        'a = _run(["docker", "inspect", cid, "--format", tpl], timeout=1)\n'
        'b = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=1)\n'
    )
    assert _docker_compose_argv_literals(fine) == []


def test_only_one_place_in_this_module_starts_a_process_and_it_passes_env() -> None:
    """``subprocess.run`` зовётся ровно один раз и всегда с ``env=``.

    Это и есть механическая половина утверждения «окружение уезжает в КАЖДЫЙ
    вызов»: точка запуска одна, значит забыть окружение можно только заведя
    вторую — и тогда краснеет этот узел.
    """
    tree = ast.parse(SELF.read_text("utf-8"), filename=str(SELF))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert len(calls) == 1, (
        f"вызовов subprocess.run в модуле {len(calls)}, ожидался один — "
        "второй означал бы запуск без окружения гейта"
    )
    assert any(keyword.arg == "env" for keyword in calls[0].keywords), (
        "единственный запуск процесса идёт без env — имя проекта и порты гейта "
        "до дочернего вызова не доедут"
    )


def test_the_contour_ports_of_the_run_cannot_leak_into_the_gate() -> None:
    """Наследование НЕВОЗМОЖНО: 8010/8090 в окружении прогона не проходят.

    Проверяется на чистой функции, а не на живом Docker: предмет — сборка
    окружения, и она обязана быть предметом узла быстрой полосы. План ``02-28``
    прогоняет этот модуль в окружении, где обе контурные переменные уже стоят со
    значениями набора B, и это ровно тот вход, который здесь подсажен.
    """
    polluted = {
        CONTOUR_API_PORT_ENV: "8010",
        CONTOUR_WEB_PORT_ENV: "8090",
        COMPOSE_PROJECT_ENV: "corecrm",
    }
    child = child_environment(polluted)

    assert child[CONTOUR_API_PORT_ENV] == DEFAULT_API_PORT
    assert child[CONTOUR_WEB_PORT_ENV] == DEFAULT_WEB_PORT
    assert child[COMPOSE_PROJECT_ENV] == DEFAULT_PROJECT
    assert DEFAULT_PROJECT != "corecrm", "умолчание имени проекта совпало с глобальным"

    # Свои имена, наоборот, слушаются — иначе переопределить было бы нечем.
    own = child_environment(
        {
            PROJECT_ENV: "corecrm-wt42",
            DEPLOYTEST_API_PORT_ENV: "8021",
            DEPLOYTEST_WEB_PORT_ENV: "8101",
            CONTOUR_API_PORT_ENV: "8010",
        }
    )
    assert own[COMPOSE_PROJECT_ENV] == "corecrm-wt42"
    assert own[CONTOUR_API_PORT_ENV] == "8021"
    assert own[CONTOUR_WEB_PORT_ENV] == "8101"

    # Пустая строка — это «не задано», а не «задано пустым».
    assert (
        child_environment({DEPLOYTEST_API_PORT_ENV: "  "})[CONTOUR_API_PORT_ENV] == DEFAULT_API_PORT
    )


def test_the_gate_ports_belong_to_no_other_set_of_the_phase() -> None:
    """Набор C не пересекается ни с умолчаниями продукта, ни с контуром приёмки.

    Попарная непересекаемость — это то, ради чего раскладка вообще существует.
    Числа 8010/8090, которые предлагала прежняя редакция плана, заняты набором
    B: взять их значило бы перенести столкновение, а не снять его.
    """
    set_a = {"8000", "8080"}  # умолчания продукта: compose.yaml, bin/corecrm
    set_b = {"8010", "8090", "55433", "58011"}  # контур приёмки фазы, план 02-28
    set_c = {DEFAULT_API_PORT, DEFAULT_WEB_PORT}

    assert len(set_c) == 2, "оба порта гейта совпали — web поедет поверх api"
    assert not (set_c & set_a), f"порт гейта совпал с умолчанием продукта: {set_c & set_a}"
    assert not (set_c & set_b), f"порт гейта совпал с контуром приёмки: {set_c & set_b}"
    assert api_base({}) == f"http://127.0.0.1:{DEFAULT_API_PORT}", (
        "API_BASE собран не из порта модуля — узел опрашивал бы чужой контур"
    )


def test_the_project_and_both_ports_travel_with_every_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Каждый запуск — и compose, и ``bin/corecrm up`` — несёт окружение гейта.

    Динамическая половина утверждения: статический узел выше говорит «точка
    запуска одна и у неё есть ``env=``», этот — «что именно в ней лежит».
    Окружение прогона намеренно загрязнено значениями набора B.
    """
    recorded: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append((argv, dict(kwargs["env"])))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setenv(CONTOUR_API_PORT_ENV, "8010")
    monkeypatch.setenv(CONTOUR_WEB_PORT_ENV, "8090")
    monkeypatch.setenv(COMPOSE_PROJECT_ENV, "corecrm")
    monkeypatch.setattr(subprocess, "run", fake_run)

    _compose("down", "-v")
    _run(["sh", str(WRAPPER), "up"], timeout=1)

    assert len(recorded) == 2, recorded
    compose_call, wrapper_call = recorded

    assert "-p" in compose_call[0], compose_call[0]
    assert compose_call[0][compose_call[0].index("-p") + 1] == DEFAULT_PROJECT
    assert str(WRAPPER) in wrapper_call[0], wrapper_call[0]

    for argv, env in recorded:
        assert env[COMPOSE_PROJECT_ENV] == DEFAULT_PROJECT, argv
        assert env[CONTOUR_API_PORT_ENV] == DEFAULT_API_PORT, argv
        assert env[CONTOUR_WEB_PORT_ENV] == DEFAULT_WEB_PORT, argv


# ---------------------------------------------------------------------------
# Тесты поставки: поднимают контур, поэтому медленные
# ---------------------------------------------------------------------------
@pytest.mark.slow
def test_one_command_up(clean_contour: None) -> None:
    """OPS-01: `bin/corecrm up` на чистом томе доводит контур до отвечающего API."""
    shell = _posix_shell()
    assert shell is not None

    started = time.monotonic()
    result = _run([shell, str(WRAPPER), "up"], timeout=UP_TIMEOUT_SECONDS)
    elapsed = time.monotonic() - started
    assert result.returncode == 0, (
        f"bin/corecrm up завершился кодом {result.returncode} за {elapsed:.0f} с\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\n\n"
        f"Логи контура:\n{_compose_logs()}"
    )

    def db_is_healthy() -> tuple[bool, str]:
        service = _services().get("db")
        if service is None:
            return False, "сервис db в выводе compose ps отсутствует"
        health = service.get("Health", "")
        return health == "healthy", f"db: state={service.get('State')} health={health!r}"

    _wait_for(db_is_healthy, what="healthcheck db", timeout=READY_TIMEOUT_SECONDS)

    def migrate_completed() -> tuple[bool, str]:
        service = _services().get("migrate")
        if service is None:
            return False, "сервис migrate в выводе compose ps отсутствует"
        state, code = service.get("State"), service.get("ExitCode")
        return (state == "exited" and code == 0), f"migrate: state={state} exit={code}"

    _wait_for(migrate_completed, what="migrate завершился кодом 0", timeout=READY_TIMEOUT_SECONDS)

    def healthz_answers() -> tuple[bool, str]:
        try:
            status, _ = _http_json("/healthz")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return False, f"GET {api_base()}/healthz: {exc}"
        return status == 200, f"GET /healthz -> {status}"

    _wait_for(
        healthz_answers,
        what=f"GET {api_base()}/healthz отвечает 200",
        timeout=READY_TIMEOUT_SECONDS,
    )

    status, payload = _http_json("/api/system/version")
    assert status == 200, f"GET /api/system/version -> {status}"
    schema_version = payload.get("schema_version")
    assert schema_version, (
        "версия схемы пуста — значит API поднялся, но БД не на head либо роль "
        f"приложения не видит alembic_version. Ответ целиком: {payload}"
    )
    # Утверждение ниже устанавливает РОВНО ОДИН факт: ключ адреса воркера доехал
    # до контейнера `api`. Больше оно не устанавливает ничего, и это решение
    # D-82. Механизм: `ask_available()` есть `bool(settings.worker_url.strip())`
    # (adapters/worker_client.py) — то есть НЕПУСТОТА переменной, а не
    # способность воркера ответить. Поэтому обещание про доступность ASK с этого
    # утверждения и с его сообщения об отказе СНЯТО: гейт не имеет права
    # обещать того, чего установить не может.
    #
    # Способность ASK отвечать устанавливает ОТДЕЛЬНЫЙ узел под маркером `slow`
    # — test_the_contour_reaches_the_state_where_ask_can_answer ниже: он ждёт
    # healthy у `llm` И у `worker`, чего не делает ни этот гейт (`_wait_for`
    # зовётся для db, migrate и /healthz), ни compose при `bin/corecrm up`
    # (собственный healthcheck воркера не ждёт никто). Пара «сужённая
    # формулировка + узел, принявший снятое обещание» охраняется из быстрой
    # полосы узлом test_the_deploy_gate_reads_the_model_field: половина без
    # половины не проходит.
    #
    # Сетевой пробы воркера здесь НЕТ намеренно: /api/system/version объявляет
    # доступность ASK-пути, а не факт «воркер ответил секунду назад»
    # (ограничение закреплено узлом
    # test_the_model_state_follows_the_declared_availability_and_not_a_live_probe).
    # Гейт развёртывания проверяет то же свойство, что и продукт, а не более
    # сильное.
    assert payload.get("model") == "available", (
        "/api/system/version печатает `model` не равным «available» — значит "
        "CORECRM_WORKER_URL в контейнере `api` пуст либо отсутствует. Механизм: "
        "ask_available() возвращает bool(settings.worker_url.strip()), то есть "
        "читает НЕПУСТОТУ этой переменной; пустая означает «ASK объявлен "
        "недоступным», и /api/ask сразу отдаёт событие `error: model-unavailable`. "
        "Починка: ключ CORECRM_WORKER_URL в api.environment файла compose.yaml. "
        "Про способность воркера ОТВЕТИТЬ это утверждение не говорит ничего — её "
        "устанавливает test_the_contour_reaches_the_state_where_ask_can_answer. "
        f"Ответ целиком: {payload}"
    )


@pytest.mark.slow
def test_the_contour_reaches_the_state_where_ask_can_answer(clean_contour: None) -> None:
    """ПРЕДУСЛОВИЕ способности ASK: и `llm`, и `worker` дошли до healthy.

    Узел заведён решением ``D-82`` и принял обещание, снятое с
    :func:`test_one_command_up`. Разделение сил здесь не стилистическое, а
    измеренное: нулевой код ``bin/corecrm up`` подразумевает healthy у ``llm``
    через ``depends_on`` ВОРКЕРА, а СОБСТВЕННЫЙ healthcheck воркера
    (``start_period: 120s``) не ждёт никто — значит различающая половина узла
    именно воркер. Воркер, упавший кодом 78 из-за недоступного
    ``CORECRM_LLM_MODEL_PATH``, сегодняшний гейт развёртывания проходит МОЛЧА.

    **Чего узел НЕ утверждает.** Он не задаёт вопроса о клиенте и не читает
    поток ``/api/ask``. Сквозной поток — предмет
    ``tests/integration/test_ask_stream.py`` и полосы ``eval``; здесь
    устанавливается предусловие: оба процесса, без которых ASK не отвечает,
    дошли до состояния, в котором объявляют себя готовыми.

    ``api`` и ``web`` не запрашиваются намеренно: их сборка стоила бы минут без
    отношения к предмету. Запрашивается ``worker``, а ``db``, ``migrate`` и
    ``llm`` compose подтягивает сам по ``depends_on`` — тот же приём, что в
    соседнем узле про порядок миграций.

    Цена ``start_period: 300s`` платится ЗДЕСЬ и только здесь: узел помечен
    ``slow``, а быстрая полоса гоняется как ``-m "not slow and not eval"``. Это
    объявленная цена ``OPS-01``, а не обход её.
    """
    reason = _model_weights_reason()
    if reason is not None:
        pytest.skip(reason)

    started = time.monotonic()
    result = _compose("up", "-d", "--build", "worker", timeout=UP_TIMEOUT_SECONDS)
    elapsed = time.monotonic() - started
    assert result.returncode == 0, (
        f"docker compose up -d --build worker завершился кодом {result.returncode} "
        f"за {elapsed:.0f} с\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}\n\n"
        f"Логи контура:\n{_compose_logs()}"
    )

    def llm_is_healthy() -> tuple[bool, str]:
        service = _services().get("llm")
        if service is None:
            return False, "сервис llm в выводе compose ps отсутствует"
        health = service.get("Health", "")
        return health == "healthy", f"llm: state={service.get('State')} health={health!r}"

    _wait_for(
        llm_is_healthy,
        what="healthcheck llm — модель загружена и /health отвечает 200",
        timeout=MODEL_READY_TIMEOUT_SECONDS,
    )

    def worker_is_healthy() -> tuple[bool, str]:
        service = _services().get("worker")
        if service is None:
            return False, (
                "сервис worker в выводе compose ps отсутствует — значит он не был "
                "создан вовсе, а не «ещё не готов»"
            )
        health = service.get("Health", "")
        return health == "healthy", (
            f"worker: state={service.get('State')} health={health!r} exit={service.get('ExitCode')}"
        )

    _wait_for(
        worker_is_healthy,
        what="healthcheck worker — счётчик токенов построен и отметка готовности лежит",
        timeout=WORKER_READY_TIMEOUT_SECONDS,
    )


@pytest.mark.slow
def test_api_does_not_start_before_migrations(clean_contour: None) -> None:
    """T-01-04-03: гонки «API стартовал раньше схемы» не бывает.

    Утверждается не косвенно («API ответил, значит успело»), а по отметкам
    времени Docker: `migrate` завершился раньше, чем `api` запустился.
    Запрашивается ТОЛЬКО `api` — зависимости compose подтягивает сам, и в этом
    вся суть проверки.
    """
    result = _compose("up", "-d", "api", timeout=UP_TIMEOUT_SECONDS)
    assert result.returncode == 0, (
        f"docker compose up -d api завершился кодом {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    services = _services()
    assert "migrate" in services, (
        "compose не поднял migrate при запросе только api — значит depends_on "
        f"перестал связывать их. Видно: {sorted(services)}"
    )

    migrate, api = services["migrate"], services["api"]
    assert migrate["State"] == "exited", f"migrate: {migrate['State']} (ожидалось exited)"
    assert migrate["ExitCode"] == 0, f"migrate вышел кодом {migrate['ExitCode']}"
    assert api["State"] == "running", f"api: {api['State']} (ожидалось running)"

    migrate_finished = _parse_docker_time(_inspect(migrate["ID"], "{{.State.FinishedAt}}"))
    api_started = _parse_docker_time(_inspect(api["ID"], "{{.State.StartedAt}}"))
    assert migrate_finished <= api_started, (
        "api стартовал раньше, чем завершилась миграция: "
        f"migrate.FinishedAt={migrate_finished.isoformat()} > "
        f"api.StartedAt={api_started.isoformat()}"
    )
