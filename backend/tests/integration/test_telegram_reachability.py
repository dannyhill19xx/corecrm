"""ЗАМЕР достижимости `api.telegram.org` С КОНТУРА — вместе с контрольной пробой.

**Почему этот замер вообще существует.** Исследование фазы сняло его с машины
разработчика, получило 401 за 0.73 с (валидный протокольный ответ Bot API ⇒
хост отвечает) — и **само объявило свой замер холостым**. Механика находки:
контрольная проба. С той же машины ``www.facebook.com`` и ``www.instagram.com``
ответили 200, будучи заблокированными в РФ на уровне провайдеров с марта 2022.
Значит исходящий путь машины не является обычным российским ISP, и прибор
измерил что угодно, только не достижимость у заказчика.

**Здесь повторяется ПРИЁМ, а не результат.** Замер без контрольной пробы — это
утверждение о машине разработчика, выданное за утверждение о продукте.
Поэтому контрольная проба идёт В ТОМ ЖЕ прогоне, тем же клиентом, из того же
контейнера, и её результат ложится рядом с основным.

**Замер идёт ИЗ КОНТУРА, а не с машины.** Вопрос — «дойдёт ли ПРОДУКТ», а не
«дойдёт ли браузер»: у контейнера свои DNS, своя сеть и свой список доверенных
корней. Инструмент — тот же ``httpx``, которым ходит канал.

**Три исхода объявлены ЗАРАНЕЕ** (:data:`OUTCOMES`, :func:`verdict`), чтобы
результат не подгонялся под ожидание, и все три законны:

* :data:`REACHABLE` — хост отвечает, контрольная проба ЧИСТА ⇒ канал строится
  и включается;
* :data:`UNREACHABLE` — хост не отвечает, контрольная проба чиста ⇒ заглушка
  с причиной ``blocked_in_region``, требование ``CHAN-06`` встаёт ``Partial``;
* :data:`HOLLOW` — контрольная проба ответила ⇒ замер холост, и это находка о
  ПРИБОРЕ, а не о канале.

**Узел НЕ краснеет от недостижимости.** Недостижимость — наблюдение о среде, а
не дефект дерева: канал от исхода не меняет ни строки кода, меняется ЗНАЧЕНИЕ в
поставке. Красным узел становится ровно в одном случае — замер не удалось
СНЯТЬ (ни контейнера, ни образа), потому что тогда о продукте не сказано
ничего, а зелёный результат означал бы, что сказано.

**Три исхода различимы в отчёте, а не только в артефакте.** Достижимость и
недостижимость — зелёный узел с предупреждением (строка вердикта видна в
сводке предупреждений); холостой замер — ``xfail`` с причиной. Молчаливо
зелёными эти состояния быть не могут: молчание сделало бы «прибор измерил не
то» неотличимым от «канал работает».

**Чего этот замер НЕ решает.** Он не про клиентский Telegram и не про долю
недоступности у пользователей. Ограничения РКН направлены на MTProto;
``api.telegram.org`` — отдельный HTTPS-хост. Цифра «80–90 % недоступности» из
вторичных источников сюда не приезжает как довод: она ``LOW`` и методики под
ней нет.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any, Final

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = BACKEND_ROOT / "artifacts"

#: Контейнер контура, из которого снимается замер. Имя — из ``compose.yaml``
#: (``name: corecrm``, сервис ``api``): проект назван явно, поэтому имя
#: контейнера предсказуемо, а не угадывается.
CONTOUR_CONTAINER: Final = "corecrm-api-1"

#: Образ того же процесса. Запасной путь: контур может быть опущен, а образ
#: собран — тогда замер всё равно снимается ИЗ КОНТЕЙНЕРА, то есть отвечает на
#: тот же вопрос. Пропускать замер потому, что контур сейчас не поднят, значило
#: бы отвечать «не знаем» там, где ответ достижим.
CONTOUR_IMAGE: Final = "corecrm-backend:local"

#: Переменная с ПУТЁМ к файлу токена бота — путём, а не значением (``07-01``):
#: значение в переменной окружения оседает в списке процессов и в истории
#: оболочки.
TOKEN_FILE_ENV: Final = "CORECRM_TELEGRAM_TOKEN_FILE"

#: Куда ложится снятый замер. ``artifacts/`` уже в ``.gitignore``: замер — это
#: измерение ЭТОЙ машины и ЭТОГО дня, его место в отчёте плана, а не в индексе.
MEASUREMENT_FILE: Final = ARTIFACTS / "telegram-reachability.json"

REACHABLE: Final = "достижим"
UNREACHABLE: Final = "недостижим"
HOLLOW: Final = "замер холост"

#: Три исхода и то, ЧТО ИЗ НИХ СЛЕДУЕТ для поставки. Следствие выражено
#: ЗНАЧЕНИЕМ конфига, а не правкой кода: механика планов ``07-01``…``07-16`` от
#: исхода не зависит — «недостижим» живёт значением в реестре причин заглушки.
OUTCOMES: Final = {
    REACHABLE: "канал строится и включается: enabled=true в конфиге тенанта",
    UNREACHABLE: "заглушка с причиной blocked_in_region; CHAN-06 встаёт Partial с причиной",
    HOLLOW: "не следует ничего: прибор измерил не то. Повторить замер с контура заказчика",
}

#: Что спрашиваем у платформы.
TELEGRAM_HOST: Final = "api.telegram.org"

#: **Контрольная проба.** Два ресурса, заблокированных в РФ на уровне
#: провайдеров с марта 2022. Ответ 200 от любого из них означает, что исходящий
#: путь этой машины не российский, и основной результат не значит ничего.
CONTROL_HOSTS: Final = ("www.facebook.com", "www.instagram.com")

#: Токен-заглушка, когда настоящего нет. Форма валидна, значение заведомо
#: чужое: платформа ответит 401, а 401 — это ПРОТОКОЛЬНЫЙ ответ Bot API, то
#: есть доказательство, что хост отвечает. Достижимость ХОСТА измеряется без
#: токена; ``getMe`` без токена не подменяется мокком, а честно пропускается.
PLACEHOLDER_TOKEN: Final = "1:AA-reachability-probe-not-a-real-token"

#: Сколько ждём каждую цель, секунд. Замер, ждущий долго, не снимают.
PROBE_TIMEOUT: Final = 8.0

#: Скрипт, исполняемый ВНУТРИ контейнера. Токен приезжает через stdin, а не
#: аргументом и не переменной окружения: аргумент виден в списке процессов
#: хоста, переменная — в ``/proc/<pid>/environ`` контейнера.
PROBE_SOURCE: Final = f"""
import json, socket, sys, time
import httpx

TIMEOUT = {PROBE_TIMEOUT}
PLACEHOLDER = {PLACEHOLDER_TOKEN!r}
token = sys.stdin.read().strip() or PLACEHOLDER


def dns(host):
    started = time.monotonic()
    try:
        info = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        return {{"address": info[0][4][0], "seconds": round(time.monotonic() - started, 3)}}
    except OSError as broken:
        return {{"error": type(broken).__name__, "seconds": round(time.monotonic() - started, 3)}}


def http(url):
    started = time.monotonic()
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
            response = client.get(url)
        try:
            body = response.json()
        except ValueError:
            body = None
        return {{
            "status": response.status_code,
            "seconds": round(time.monotonic() - started, 3),
            "body": body if isinstance(body, dict) else None,
        }}
    except Exception as broken:
        return {{"error": type(broken).__name__, "seconds": round(time.monotonic() - started, 3)}}


report = {{
    "telegram": {{
        "host": {TELEGRAM_HOST!r},
        "dns": dns({TELEGRAM_HOST!r}),
        "http": http("https://" + {TELEGRAM_HOST!r} + "/bot" + token + "/getMe"),
        "token_present": token != PLACEHOLDER,
    }},
    "control": {{
        host: {{"dns": dns(host), "http": http("https://" + host + "/")}}
        for host in {CONTROL_HOSTS!r}
    }},
}}
print(json.dumps(report, ensure_ascii=False))
"""


def token_absent_reason() -> str:
    """Причина пропуска «токена бота нет» — ДЕТЕРМИНИРОВАННАЯ, со способом снять.

    Форма взята у ``conftest.database_absent_reason``, а не у
    ``service_absent_reason``, и по той же причине, по которой та стоит
    ОТДЕЛЬНО: текст ``service_absent_reason`` называет способ починки «поднять
    контур и задать адрес сервиса», а здесь нет ни сервиса, ни адреса — есть
    файл с секретом, которого у нас нет. Причина, называющая неверный способ
    починки, хуже отсутствующей: она закрывает вопрос.
    """
    return (
        f"токена бота нет: {TOKEN_FILE_ENV} не задан. Получить токен у @BotFather, "
        f"положить в файл и задать {TOKEN_FILE_ENV} ПУТЁМ к нему (не значением)"
    )


def verdict(measurement: dict[str, Any]) -> str:
    """Какой из трёх объявленных исходов наступил. Чистая функция.

    Порядок проверок несущий: **сначала контрольная проба**. Если она ответила,
    об основном результате говорить нечего — он получен не тем прибором, и
    любой вывод из него будет выводом о машине разработчика. Замер, у которого
    вердикт зависит от порядка чтения, — это замер, который подгоняют.
    """
    control = measurement.get("control", {})
    for outcome in control.values():
        if outcome.get("http", {}).get("status") == 200:
            return HOLLOW
    if measurement.get("telegram", {}).get("http", {}).get("status") is not None:
        return REACHABLE
    return UNREACHABLE


def contour_python() -> list[str] | None:
    """Команда, запускающая Python ВНУТРИ контейнера. ``None`` — снять нечем."""
    docker = shutil.which("docker")
    if docker is None:
        return None
    running = subprocess.run(
        [docker, "ps", "--filter", f"name=^{CONTOUR_CONTAINER}$", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    # Ребёнок — Python ВНУТРИ контейнера: окружение хоста до него не доезжает, поэтому
    # кодировка его потоков названа ключом `-e`, а вывод читается `encoding="utf-8"`
    # (D-10-24, гейт `tests/boundary/test_console_encoding.py`). Это правка ЧТЕНИЯ в
    # тесте, не поведения продукта.
    if CONTOUR_CONTAINER in running.stdout:
        return [
            docker,
            "exec",
            "-i",
            "-e",
            "PYTHONIOENCODING=utf-8",
            CONTOUR_CONTAINER,
            "python",
            "-c",
            PROBE_SOURCE,
        ]
    images = subprocess.run(
        [docker, "images", "-q", CONTOUR_IMAGE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if images.stdout.strip():
        return [
            docker,
            "run",
            "--rm",
            "-i",
            "-e",
            "PYTHONIOENCODING=utf-8",
            "--entrypoint",
            "python",
            CONTOUR_IMAGE,
            "-c",
            PROBE_SOURCE,
        ]
    return None


def measure(token: str) -> dict[str, Any]:
    """Снять замер из контура. Падает, если снять нечем, — и это единственный красный."""
    command = contour_python()
    if command is None:
        pytest.fail(
            f"ЗАМЕР СНЯТЬ НЕ УДАЛОСЬ: ни контейнера {CONTOUR_CONTAINER}, ни образа "
            f"{CONTOUR_IMAGE}. Это НЕ «канал недостижим» — это отсутствие прибора, и "
            "зелёный результат здесь означал бы, что о продукте что-то сказано. "
            "Поднять контур: bin/corecrm dev"
        )
    probe = subprocess.run(
        command,
        input=token,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        pytest.fail(
            f"ЗАМЕР СНЯТЬ НЕ УДАЛОСЬ: прибор внутри контейнера вернул {probe.returncode}. "
            f"stderr: {probe.stderr[-2000:]}"
        )
    return dict(json.loads(probe.stdout))


def report(measurement: dict[str, Any], outcome: str) -> str:
    """Человеческий текст замера. Печатается, предупреждается и уезжает в артефакт."""
    telegram = measurement["telegram"]
    lines = [
        "=== ЗАМЕР ДОСТИЖИМОСТИ TELEGRAM BOT API С КОНТУРА ===",
        f"снят из: {CONTOUR_CONTAINER} либо {CONTOUR_IMAGE}",
        f"{telegram['host']}: DNS {telegram['dns']} · HTTP {telegram['http']}",
        f"токен: {'есть' if telegram.get('token_present') else 'НЕТ (замер хоста по 401)'}",
        "--- КОНТРОЛЬНАЯ ПРОБА (заблокированы в РФ с марта 2022) ---",
    ]
    for host, seen in measurement["control"].items():
        lines.append(f"{host}: DNS {seen['dns']} · HTTP {seen['http']}")
    lines += [
        f"--- ИСХОД: {outcome} ---",
        f"следствие для поставки: {OUTCOMES[outcome]}",
    ]
    return "\n".join(lines)


def show(text: str) -> None:
    """Напечатать замер, не рискуя покраснеть об кодировку консоли.

    Найдено пробой срывом (обстановка «канал недостижим»): под ``-s`` вывод
    идёт в консоль Windows напрямую, а в cp1251 нет стрелки ``U+2192``, которая
    стояла в тексте следствия для исхода «недостижим». Узел падал
    ``UnicodeEncodeError`` — то есть КРАСНЕЛ ОТ НЕДОСТИЖИМОСТИ, ровно от того,
    от чего краснеть не имеет права, и только в этом одном исходе из трёх.
    Символ из текста убран, а печать сделана безопасной: вердикт замера не
    имеет права зависеть от кодовой страницы машины.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    sys.stdout.write("\n" + text.encode(encoding, "replace").decode(encoding, "replace") + "\n")


# ---------------------------------------------------------------------------
# Прибор: три исхода проверяются на подсаженном входе, а не только на прогоне
# ---------------------------------------------------------------------------


def test_the_three_outcomes_are_declared_and_told_apart() -> None:
    """Вердикт — чистая функция, и все три исхода достижимы на синтетике.

    Узел существует потому, что настоящий прогон даёт ОДИН исход из трёх, и
    ветки, в которую он не попал, никем не проверены. Прибор, у которого две
    трети логики не прогонялись никогда, — это прибор, которому нельзя верить
    в тот единственный день, когда он покажет другое.
    """
    clean = {host: {"http": {"error": "ConnectTimeout"}} for host in CONTROL_HOSTS}
    assert verdict({"telegram": {"http": {"status": 401}}, "control": clean}) == REACHABLE
    assert (
        verdict({"telegram": {"http": {"error": "ConnectError"}}, "control": clean}) == UNREACHABLE
    )
    answering = {host: {"http": {"status": 200}} for host in CONTROL_HOSTS}
    assert verdict({"telegram": {"http": {"status": 401}}, "control": answering}) == HOLLOW
    assert (
        verdict({"telegram": {"http": {"error": "ConnectError"}}, "control": answering}) == HOLLOW
    ), "контрольная проба обесценивает замер ЛЮБОГО исхода, а не только успешного"
    assert set(OUTCOMES) == {REACHABLE, UNREACHABLE, HOLLOW}


def test_the_control_probe_is_part_of_the_instrument() -> None:
    """Контрольную пробу нельзя выключить, не тронув прибор.

    Замер без неё зелен и бессмыслен — ровно тем способом, каким исследование
    обмануло само себя. Проба срывом: убрать хост из :data:`CONTROL_HOSTS` —
    узел краснеет.
    """
    assert len(CONTROL_HOSTS) >= 2, "контрольная проба — не один ресурс: один может лежать сам"
    for host in CONTROL_HOSTS:
        assert host in PROBE_SOURCE, f"{host} не спрашивается прибором"
    assert TELEGRAM_HOST in PROBE_SOURCE


# ---------------------------------------------------------------------------
# Сам замер
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_reachability_is_measured_from_the_contour_with_a_control_probe() -> None:
    """Замер снимается, печатается и ложится в артефакт. Исход — один из трёх.

    ``slow`` — не потому, что нужна БД (её здесь нет), а потому, что узел
    уходит в сеть и ждёт до восьми секунд на цель: бюджет обратной связи
    быстрой полосы (19 с) — не место для замера внешней сети.

    **Ни один исход не делает узел красным.** Красное здесь означает ровно
    одно: замер снять не удалось, то есть о продукте не сказано ничего.
    """
    measurement = measure("")
    outcome = verdict(measurement)

    ARTIFACTS.mkdir(exist_ok=True)
    MEASUREMENT_FILE.write_text(
        json.dumps({"outcome": outcome, "measurement": measurement}, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    printed = report(measurement, outcome)
    show(printed)
    warnings.warn(printed, stacklevel=1)

    assert outcome in OUTCOMES
    assert "dns" in measurement["telegram"]
    assert set(measurement["control"]) == set(CONTROL_HOSTS), (
        "контрольная проба не снята — замер без неё есть утверждение о машине разработчика"
    )
    if outcome == HOLLOW:
        pytest.xfail(
            "ЗАМЕР ХОЛОСТ: контрольная проба ответила 200. Это находка о ПРИБОРЕ, а не о "
            "канале: исходящий путь этой машины не российский. Повторить с контура заказчика"
        )


@pytest.mark.slow
def test_get_me_answers_with_the_real_token() -> None:
    """С НАСТОЯЩИМ токеном — ``getMe`` по существу; без него честный пропуск.

    ``getMe`` не подменяется мокком: узел, ставший мокком, не доказывает ничего
    про протокол, а узел, честно пропущенный с печатью причины, доказывает, что
    его не прогнали. Достижимость ХОСТА этим не теряется — её меряет соседний
    узел по 401.
    """
    path = os.environ.get(TOKEN_FILE_ENV, "").strip()
    if not path:
        pytest.skip(token_absent_reason())
    token = Path(path).read_text("utf-8").strip()
    measurement = measure(token)
    show(report(measurement, verdict(measurement)))
    body = measurement["telegram"]["http"].get("body") or {}
    assert body.get("ok") is True, f"getMe не подтвердил токен: {measurement['telegram']['http']}"
