"""Общие фикстуры.

**Два режима подключения к БД.** Если задан ``TEST_DATABASE_URL`` — тесты идут в
этот кластер (compose-контур, CI). Если не задан — поднимается контейнер с
образом, зафиксированным в ``docs/BOM.md``. Режим выбирается один раз на сессию
и печатается в заголовке прогона: иначе локальный прогон и CI разойдутся, и
расхождение обнаружится не там, где возникло.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

BACKEND_ROOT = Path(__file__).resolve().parents[1]

TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
POSTGRES_IMAGE_ENV = "TEST_POSTGRES_IMAGE"

#: Образ БД пиннится тегом **и** digest в ``docs/BOM.md``: тег мутабелен, digest — нет.
DEFAULT_POSTGRES_IMAGE = "postgres:18.4-alpine"

#: Роль приложения. Одно имя на весь проект: расхождение имени между миграцией,
#: initdb и тестами — это способ, которым проверка привилегий становится
#: вакуумной (искали не ту роль и ничего не нашли).
APP_ROLE = "corecrm_app"

#: Роль-владелец схем в поставке (``compose.yaml`` → ``POSTGRES_USER``). В
#: тестовом кластере владельцем может быть другая роль — см.
#: ``tests/boundary/test_db_guards.py``, где проверяется свойство владельца, а не
#: его имя.
OWNER_ROLE = "corecrm_owner"

DbMode = Literal["external", "testcontainers"]

#: Адрес внутренней поверхности воркера фазы 2. Наружу поверхность не
#: публикуется (порт в compose закрыт), поэтому переменная задаётся только там,
#: где контур поднят: в CI и у разработчика после ``bin/corecrm dev``.
WORKER_URL_ENV = "CORECRM_WORKER_URL"

#: Адрес ``llama-server``. Отдельная переменная, а не производная от адреса
#: воркера: воркер может быть поднят без модели (сборка индекса, retrieval-
#: метрики без генерации), и «модель не поднята» обязано отличаться от
#: «воркера нет» — иначе узел, пропущенный по одной причине, читался бы как
#: пропущенный по другой.
LLM_URL_ENV = "CORECRM_LLM_URL"

#: Что именно отсутствует, человеческим языком. Ключ — имя переменной, чтобы
#: причина пропуска и способ его снять были в одной строке.
SERVICE_LABELS: Mapping[str, str] = {
    WORKER_URL_ENV: "воркер",
    LLM_URL_ENV: "llama-server",
}

ServiceMode = Literal["live", "absent"]


def postgres_image(env: Mapping[str, str] | None = None) -> str:
    """Образ Postgres для режима testcontainers."""
    source = os.environ if env is None else env
    return source.get(POSTGRES_IMAGE_ENV, "").strip() or DEFAULT_POSTGRES_IMAGE


def resolve_db_mode(env: Mapping[str, str] | None = None) -> tuple[DbMode, str | None]:
    """Выбрать режим БД по окружению.

    Чистая функция: она же — предмет теста ``test_db_mode_switches_on_env``,
    поэтому двухрежимность проверяется, а не декларируется.
    """
    source = os.environ if env is None else env
    url = source.get(TEST_DATABASE_URL_ENV, "").strip()
    if url:
        return ("external", url)
    return ("testcontainers", None)


def resolve_service(
    env_var: str, env: Mapping[str, str] | None = None
) -> tuple[ServiceMode, str | None]:
    """Выбрать режим внешнего сервиса фазы 2 по окружению.

    Чистая функция — по образцу :func:`resolve_db_mode` и ровно по той же
    причине: двухрежимность обязана быть предметом узла, а не свойством,
    которое проверяется только тем, что «всё работает». Узел живёт в
    ``tests/unit/test_harness.py`` и идёт в быстрой полосе, где ни воркера, ни
    модели нет, — то есть проверяется именно логика выбора, а не сервис.

    Пустая строка и строка из пробелов приравнены к отсутствию: переменная,
    объявленная пустой в compose или в CI, — это не «сервис есть по адресу
    ''», а «адрес не задан».
    """
    source = os.environ if env is None else env
    url = source.get(env_var, "").strip()
    return ("live", url) if url else ("absent", None)


def service_absent_reason(env_var: str) -> str:
    """Причина пропуска — с именем сервиса и способом её снять.

    **Молчаливый skip запрещён каноном «тихих заглушек нет»** (PROJECT.md
    § Out of Scope). Узел, не выполнявшийся молча, в отчёте неотличим от
    пройденного, и это тот же класс дефекта, что заглушка внешней интеграции
    без лога: факт, закрытый тишиной, зелёным не является. ``addopts = -ra``
    печатает эту строку на каждом прогоне, а ``-rs`` — только её.
    """
    label = SERVICE_LABELS.get(env_var, env_var)
    return (
        f"{label} не поднят: {env_var} не задан. Поднять контур: bin/corecrm dev, "
        f"затем задать {env_var} адресом сервиса внутри сети контура"
    )


# Причина стоит РЯДОМ с :func:`service_absent_reason`, но НЕ внутри
# ``SERVICE_LABELS``, и это не вкус. У сервисов ровно один режим отсутствия —
# «адрес не задан», — а у БД их ДВА: «адрес не задан» И «контейнер поднять
# нечем». ``service_absent_reason(TEST_DATABASE_URL_ENV)`` соврал бы, назвав
# только первый, и способ починки в его тексте был бы неполным.
#
# **Цена размена названа здесь, а не умолчана.** Прежний текст пропуска
# интерполировал ``{exc}`` от ``ImportError``, поэтому ТОЧНОЕ равенство с ним
# было невозможно физически, а сверка подстрокой прямо запрещена доводом
# :func:`promote_skip_to_failure` (подстрока однажды поймает чужой пропуск, и
# красный станет не про то). Плата: текст исключения из причины уходит. Она
# принимается потому, что причина отсутствия всегда одна и та же — dev-группа не
# установлена, — а способ починки в тексте назван; диагностическая ценность
# ``{exc}`` меньше, чем способность превратить непрогон в красное.
def database_absent_reason() -> str:
    """Причина пропуска «БД поднять нечем» — ДЕТЕРМИНИРОВАННАЯ, без текста исключения.

    Несёт то же, что несут причины сервисов: что именно не поднято, какие
    переменные это решают и способ снять. Строка обязана быть детерминированной,
    иначе она не попадёт в :func:`service_absent_reasons` — набор, сверяемый
    точным равенством.

    **Зачем это нужно, замером.** На машине без dev-группы — обычное состояние
    поставки — при ЗАДАННЫХ адресах воркера и модели узел гейта приёмки фазы
    пропускался по этой причине, ``promote_skip_to_failure`` её не промотировал,
    pytest отдавал 0, а отслеживаемый вход печатал «OK». Это второй путь того же
    ложного свидетельства, и он не требует никаких аргументов вовсе.
    """
    return (
        f"БД не поднята: {TEST_DATABASE_URL_ENV} не задан, а testcontainers "
        f"недоступен (dev-группа не установлена). Поднять контур: bin/corecrm dev, "
        f"затем задать {TEST_DATABASE_URL_ENV} адресом кластера — либо установить "
        f"dev-группу, дающую testcontainers"
    )


def tesseract_absent_reason() -> str:
    """Причина пропуска «распознавать нечем» — ДЕТЕРМИНИРОВАННАЯ, как у БД.

    **Почему рядом с** :func:`database_absent_reason`, **а не внутри**
    ``SERVICE_LABELS``. Прецедент и довод те же, что у БД (план ``02-41``): у
    объявленного сервиса ровно один режим отсутствия — «адрес не задан», — и
    ``service_absent_reason`` строит причину ПО КЛЮЧУ ПЕРЕМЕННОЙ. У системного
    бинаря переменной нет вовсе: он либо отвечает в ``PATH``, либо нет, и
    причина по несуществующему ключу соврала бы, назвав отсутствующую настройку.

    **Зачем это нужно, и не вообще, а числом.** Узел приёмки скана
    (``tests/integration/test_scan_intake.py``) исполняется НА ХОСТЕ и зовёт
    ``tesseract`` через ``subprocess``. Без бинаря он пропускается — и пропуск
    этот ``promote_skip_to_failure`` НЕ промотировал бы, потому что сверка идёт
    ТОЧНЫМ равенством, а такой строки в наборе не было. То есть вторая половина
    критерия 1 фазы («скан попадает в ленту И В ИНДЕКС») была бы «доказана»
    непрогоном: pytest отдал бы 0, и отслеживаемый вход напечатал бы «OK».
    Ровно тот класс дефекта, который в этой фазе уже случался.

    Строка называет, чего не хватает, и как это снять — оба способа, потому что
    полоса исполняется и на машине разработчика, и в образе.
    """
    return (
        "tesseract не найден: распознавать страницы без текстового слоя нечем. "
        "Поставить бинарь (Windows — сборка UB-Mannheim, Debian — пакет "
        "tesseract-ocr) и набор данных rus.traineddata из tessdata_best; в "
        "образе воркера это делает deploy/Dockerfile.worker"
    )


#: Переменная, называющая запись звонка, УЖЕ ЛЕЖАЩУЮ в хранилище контура, — ПАРОЙ
#: ``<uuid тенанта>:<content_hash>`` (план ``12.1-14``, ``D-12.1-15``).
#:
#: Отдельная переменная, а не производная от адреса воркера, и довод тот же, что
#: у ``LLM_URL_ENV``: воркер может быть поднят, а записи в его хранилище может не
#: быть — «воркера нет» и «расшифровывать нечего» обязаны различаться, иначе
#: узел, пропущенный по одной причине, читался бы как пропущенный по другой.
#:
#: **Пара, а не хэш:** с раскладки по тенантам (план ``12.1-07``) воркер читает байты из
#: ``<тенант>/ab/cd/<хэш>``, и один хэш адресом не является — узлы слали бы тенанта сида,
#: а запись лежала бы у тенанта, чей процесс ``ari`` её забрал.
RECORDING_HASH_ENV = "CORECRM_STT_RECORDING_HASH"

#: Форма адреса записи — для текста причины и для разбора; одна строка на оба.
RECORDING_PAIR_FORM = "<uuid тенанта>:<хэш>"


class RecordingInContour:
    """Запись звонка в хранилище контура: тенант и ``content_hash`` — адрес байтов воркера."""

    __slots__ = ("content_hash", "tenant_id")

    def __init__(self, tenant_id: uuid.UUID, content_hash: str) -> None:
        self.tenant_id = tenant_id
        self.content_hash = content_hash

    def __repr__(self) -> str:
        return f"RecordingInContour({self.tenant_id}:{self.content_hash})"


def _recording_value(env: Mapping[str, str] | None) -> str:
    source = os.environ if env is None else env
    return source.get(RECORDING_HASH_ENV, "").strip()


def recording_in_the_contour(env: Mapping[str, str] | None = None) -> RecordingInContour | None:
    """Запись в хранилище контура парой (тенант, хэш). ``None`` — её там нет или она не названа.

    Пустая строка и строка из пробелов приравнены к отсутствию по тому же
    доводу, что в :func:`resolve_service`: переменная, объявленная пустой в
    матрице CI, — это не «запись с пустым хэшем», а «хэш не задан». Прежняя
    форма «только хэш» (до ``12.1-14``) записью в контуре тоже НЕ считается:
    узел без тенанта спросил бы воркер не о том каталоге (причина —
    :func:`recording_absent_reason`, «назовите тенант записи»).
    """
    tenant, separator, digest = _recording_value(env).partition(":")
    digest = digest.strip()
    if not separator or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    try:
        tenant_id = uuid.UUID(tenant.strip())
    except ValueError:
        return None
    return RecordingInContour(tenant_id, digest)


def recording_absent_reason(env: Mapping[str, str] | None = None) -> str:
    """Причина пропуска «расшифровывать в контуре нечего» — ЧЕТВЁРТЫЙ такой член.

    **Почему рядом с** :func:`database_absent_reason` **и**
    :func:`tesseract_absent_reason`, **а не внутри** ``SERVICE_LABELS``. Прецедент
    и довод те же (планы ``02-41`` и ``08-05``), но своя причина у каждого:
    ``SERVICE_LABELS`` описывает СЕРВИС, у которого один режим отсутствия —
    «адрес не задан». Здесь отсутствует не сервис, а ДАННЫЕ в поднятом сервисе, и
    строка «воркер не поднят» соврала бы о том, что чинить.

    **С плана ``12.1-14`` путь байтов ЕСТЬ**, и причина называет его, а не его
    отсутствие: процесс ``ari`` контура забирает запись с АТС HTTP GET и кладёт её в
    хранилище контура (``D-09-18``). Узлов, которым она нужна, пять (четыре
    ``test_admission_stt.py`` и живая цепочка ``test_call_pipeline.py``), и
    исполняет их окно с моделью (``12.1-30``): нужен живой воркер с весами STT.

    Причин ДВЕ, и они разные: переменная не задана — «положите запись продуктовым
    путём и назовите её»; переменная задана прежней формой без тенанта — «назовите
    тенант записи» (``D-12.1-15``).
    """
    value = _recording_value(env)
    path = (
        "путь байтов продуктовый (план 12.1-14, долг D-09-18): процесс ari контура "
        "забирает запись с АТС и кладёт её в хранилище контура"
    )
    if value:
        return (
            f"запись звонка названа не парой: {RECORDING_HASH_ENV} без тенанта или не той "
            f"формы — назовите тенант записи: {RECORDING_HASH_ENV}={RECORDING_PAIR_FORM}. "
            f"После раскладки по тенантам (12.1-07) один хэш — не адрес байтов; {path}"
        )
    return (
        f"записи звонка в хранилище контура нет: {RECORDING_HASH_ENV} не задан. Сейчас "
        f"{path}; задайте {RECORDING_HASH_ENV}={RECORDING_PAIR_FORM} записи, которую "
        "положил забор (tenant_id и recording_sha256 звонка). Исполняет окно 12.1-30"
    )


#: Переменная, под которой НЕПРОГОН перестаёт быть зелёным.
#:
#: Объявлена здесь и только здесь: второе объявление имени означало бы два
#: выключателя у одного механизма, и выключенным оказался бы тот, про который
#: забыли.
EVAL_REQUIRE_LIVE_ENV = "CORECRM_EVAL_REQUIRE_LIVE"


def live_required(env: Mapping[str, str] | None = None) -> bool:
    """Требует ли прогон, чтобы объявленные сервисы были ПОДНЯТЫ.

    Чистая функция — по образцу :func:`resolve_db_mode` и :func:`resolve_service`
    и ровно по той же причине: двухрежимность обязана быть предметом узла, а не
    свойством, подтверждаемым тем, что «на контуре всё зелено».

    **Зачем это вообще нужно.** Замер верификации фазы 2 прямой:
    ``pytest -m eval -q -rs`` без контура даёт **11 passed / 11 skipped и
    exit 0**. То есть команда, которой предъявляется закрытие разрыва, зелена на
    НЕПРОГОНЕ, и отличить «эвал прошёл» от «эвала не было» по коду возврата
    нельзя. То же верно для пяти воркер-зависимых модулей ``tests/integration``.
    Канон фазы «узел обязан краснеть» применён ко всем продуктовым узлам и не
    был применён к собственным.

    Пустая строка и ``0`` означают «не требуется». Переменная, объявленная
    пустой в CI (``CORECRM_EVAL_REQUIRE_LIVE: ""`` в матрице), не имеет права
    означать «требуется»: иначе выключатель срабатывал бы от того, что о нём
    упомянули.
    """
    source = os.environ if env is None else env
    return (source.get(EVAL_REQUIRE_LIVE_ENV, "").strip() or "0") != "0"


def service_absent_reasons() -> frozenset[str]:
    """Полный набор причин пропуска «объявленный сервис не поднят».

    Ровно эти строки печатают девять мест ``pytest.skip(...)`` в полосе ``eval``
    и в шести интеграционных модулях. Набор строится ИЗ ``SERVICE_LABELS``, а не
    выписывается: список сервисов растёт, и второе его перечисление разошлось бы
    с первым молча.

    **Причина БД стоит РЯДОМ, но не внутри ``SERVICE_LABELS``** (план ``02-41``).
    У сервисов ровно один режим отсутствия — «адрес не задан», — а у БД их два:
    «адрес не задан» И «контейнер поднять нечем». ``service_absent_reason`` по
    ключу ``TEST_DATABASE_URL`` соврал бы, назвав только первый. Поэтому набор
    по-прежнему СТРОИТСЯ из ``SERVICE_LABELS`` и объединяется с одной
    детерминированной строкой :func:`database_absent_reason`, а не выписывается
    вторым списком.

    **Причина Tesseract — ВТОРОЙ такой член** (план ``08-05``), и довод у неё не
    «по аналогии», а свой: у системного бинаря переменной окружения нет вовсе,
    поэтому ключа, по которому ``service_absent_reason`` собрал бы строку, не
    существует. Мощность набора становится ``len(SERVICE_LABELS) + 2``, и узел
    ``tests/unit/test_harness.py``, сверявший её как ``+ 1``, покраснел от этой
    строки — правлен ОСОЗНАННО, с записью в SUMMARY плана, а не подогнан.

    **Причина записи звонка — ТРЕТИЙ такой член** (план ``09-05``), и довод у неё
    снова свой: отсутствует не сервис и не бинарь, а ДАННЫЕ в поднятом сервисе.
    Переменная у неё есть (:data:`RECORDING_HASH_ENV`), но в ``SERVICE_LABELS``
    она не входит: ``service_absent_reason`` собрал бы строку «<label> не поднят»,
    а поднимать здесь нечего. Мощность становится ``len(SERVICE_LABELS) + 3``, и
    узел харнесса, сверявший её как ``+ 2``, покраснел от этой строки — правлен
    ОСОЗНАННО, с записью в SUMMARY плана.
    """
    return frozenset(
        [service_absent_reason(env_var) for env_var in SERVICE_LABELS]
        + [database_absent_reason(), tesseract_absent_reason(), recording_absent_reason()]
    )


def promote_skip_to_failure(reason: str, env: Mapping[str, str] | None = None) -> str | None:
    """Текст падения, если этот пропуск обязан стать красным. Иначе ``None``.

    Чистая функция и предмет узла ``tests/unit/test_harness.py`` — отбор причин
    вынесен сюда именно затем, чтобы его можно было прогнать на подсаженном
    входе, а не только на машине без воркера.

    **Сверка ТОЧНЫМ равенством, а не подстрокой.** Подстрока однажды поймает
    чужой пропуск — «демона Docker нет», «POSIX-оболочки нет», «вторых учётных
    данных нет», — и красный станет не про то. Предмет здесь узкий: непрогон
    из-за НЕПОДНЯТОГО ОБЪЯВЛЕННОГО сервиса, а не всякий пропуск вообще.

    Текст причины не переписывается: он человеческий, его печатает ``-rs``, и
    девять мест ``pytest.skip(service_absent_reason(...))`` этой правкой не
    трогаются вовсе. Механизм стоит в ОДНОМ месте — иначе правка расползлась бы
    по девяти строкам в шести чужих модулях, один из которых правит соседний
    план, и стоила бы конфликта на ровном месте.
    """
    if not live_required(env):
        return None
    if reason not in service_absent_reasons():
        return None
    return (
        f"НЕПРОГОН: {reason}\n\n"
        f"Пропуск превращён в падение переменной {EVAL_REQUIRE_LIVE_ENV}: прогон, "
        "которого не было, не имеет права выглядеть как прогон, который прошёл. "
        f"Поднимите контур либо снимите {EVAL_REQUIRE_LIVE_ENV} — но тогда зелёный "
        "результат не будет свидетельством."
    )


def _skip_reason(report: pytest.TestReport) -> str:
    """Причина пропуска из отчёта. Пустая строка, если её там нет.

    Форма ``longrepr`` у пропуска — тройка ``(файл, строка, "Skipped: причина")``.
    Префикс снимается, потому что сверка идёт с тем, что вернул
    :func:`service_absent_reason`, а не с тем, как pytest это оформил.
    """
    longrepr = getattr(report, "longrepr", None)
    if not (isinstance(longrepr, tuple) and len(longrepr) == 3):
        return ""
    text = str(longrepr[2])
    prefix = "Skipped: "
    return text[len(prefix) :] if text.startswith(prefix) else text


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Iterator[pytest.TestReport]:
    """Под объявленной переменной пропуск по отсутствию сервиса краснеет.

    Хук стоит в корневом ``conftest.py`` и покрывает сразу обе группы: полосу
    ``eval`` (фикстуры ``worker_url`` и ``model_declared``) и шесть
    воркер-зависимых модулей ``tests/integration``. Решение «пропуск или
    падение» живёт в :func:`promote_skip_to_failure` и проверяется узлом
    быстрой полосы; здесь остаётся только применение.
    """
    report = yield
    if report.skipped:
        message = promote_skip_to_failure(_skip_reason(report))
        if message is not None:
            report.outcome = "failed"
            report.longrepr = message
    return report


def _redact(dsn: str) -> str:
    """Убрать пароль из DSN перед печатью."""
    if "@" not in dsn:
        return dsn
    head, _, tail = dsn.rpartition("@")
    scheme, sep, creds = head.partition("://")
    if not sep:
        return f"***@{tail}"
    user = creds.partition(":")[0]
    return f"{scheme}://{user}:***@{tail}"


def pytest_report_header(config: pytest.Config) -> list[str]:
    """Режимы внешних зависимостей видны в заголовке, а не выясняются по симптомам.

    Печатаются ВСЕ три, включая отсутствующие. Сообщать только про поднятые
    значило бы оставить молчание значащим: читатель отчёта не отличил бы
    «воркера нет» от «эта версия харнесса про воркер не знает», а замер,
    снятый не в том режиме, ничего не стоит.

    Хук объявлен в корневом ``conftest.py`` намеренно: pytest вызывает его до
    сбора, поэтому в ``tests/integration/conftest.py`` он не сработал бы — там
    живут только сами фикстуры.
    """
    mode, url = resolve_db_mode()
    if mode == "external":
        assert url is not None
        lines = [f"corecrm: БД внешняя ({TEST_DATABASE_URL_ENV}={_redact(url)})"]
    else:
        lines = [f"corecrm: БД в контейнере (образ {postgres_image()})"]

    for env_var in (WORKER_URL_ENV, LLM_URL_ENV):
        label = SERVICE_LABELS[env_var]
        service_mode, address = resolve_service(env_var)
        if service_mode == "live":
            lines.append(f"corecrm: {label} поднят ({env_var}={address})")
        else:
            lines.append(f"corecrm: {label} НЕ поднят — узлы про него будут пропущены")
    return lines


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]] | None:
    """На Windows асинхронный psycopg требует selector-цикла.

    Умолчание Windows — ProactorEventLoop, и на нём psycopg отказывается
    открывать соединение («Psycopg cannot use the ProactorEventLoop»). Целевая
    поставка — Linux-контейнер, но машина разработчика здесь Windows, и без
    этого весь асинхронный путь к БД красный локально и зелёный в CI.
    """
    if sys.platform != "win32":
        return None
    return {"asyncio": asyncio.SelectorEventLoop}


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """DSN администратора БД (владелец схем). Живёт одну сессию."""
    mode, url = resolve_db_mode()
    if mode == "external":
        assert url is not None
        yield url
        return

    try:
        # testcontainers.postgres объявлен устаревшим в 4.15 в пользу
        # testcontainers.community.postgres — берём сразу неустаревший путь.
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:  # pragma: no cover - dev-зависимость обязана быть
        pytest.skip(database_absent_reason())

    container = PostgresContainer(postgres_image(), driver=None)
    with container as running:
        yield running.get_connection_url()


@pytest.fixture
def db(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем. Autocommit: DDL-проверки не нуждаются в транзакции.

    Зависит от ``migrated_db``, а не от ``database_url``, — и это правка плана
    01-18, а не косметика. Потребителей у фикстуры сегодня ноль, поэтому она
    ничего не ломала; но на ``database_url`` она отдавала бы соединение к базе,
    про схему которой не известно ничего: порядок сессионных фикстур ничем не
    задан, и первый же будущий DDL-тест мог получить пустую схему и **зелёный**
    результат. Тест, ищущий триггер в базе без единой таблицы, не находит его и
    не жалуется — он просто ничего не проверяет.

    ``migrated_db`` возвращает DSN и доводит схему до ``head``, поэтому здесь
    достаточно поменять один аргумент, чтобы отличие «пусто» от «нет такого»
    перестало быть невыразимым.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="session")
def app_role(database_url: str) -> str:
    """Роль приложения существует в кластере. Возвращает её имя.

    В поставке роль заводит ``deploy/initdb/10-roles.sql`` (план 01-04), а в
    тестовом кластере её идемпотентно создаёт первая же ревизия. Фикстура — это
    третий путь: она нужна тестам, которые проверяют свойства самой роли и не
    имеют права зависеть от того, чей именно код её создал.

    ``NOBYPASSRLS`` указан явно, хотя это и умолчание: guard-тест проверяет
    именно отсутствие обхода, и значение обязано быть видно в тексте, а не
    подразумеваться. После 01-04 фикстура — no-op при уже существующей роли.

    **DDL здесь собирается тем же правилом, что продовый SQL (WR-16).** Прежняя
    редакция клеила ``do $$ … $$``-блок f-строкой — единственное место в
    репозитории, где текст SQL собирался конкатенацией, при том что
    ``action_revert.py`` тратит на обход этого три отдельных рубежа, а
    ``uow.py`` не позволяет себе даже ``SET LOCAL`` мимо ``set_config``. Живой
    инъекции там не было (``APP_ROLE`` — константа модуля), но фикстура —
    шаблон для следующего, кто параметризует имя роли переменной окружения.

    Форма выбрана под ограничение самого Postgres: ``CREATE ROLE`` — utility
    statement, серверные параметры в нём невозможны в принципе, поэтому
    существование роли спрашивается ОТДЕЛЬНЫМ запросом с настоящим параметром, а
    имя в DDL проходит через ``sql.Identifier`` — то есть цитируется сервером
    по своим правилам, а не нашими кавычками. Гонка между пробой и созданием
    закрыта не блокировкой, а обработкой ``DuplicateObject``: два процесса
    pytest на одном кластере — обычный случай, и «роль уже есть» для этой
    фикстуры не отказ, а искомое состояние.
    """
    with psycopg.connect(database_url, autocommit=True) as conn:
        found = conn.execute("select 1 from pg_roles where rolname = %s", (APP_ROLE,)).fetchone()
        if found is None:
            try:
                conn.execute(
                    sql.SQL("create role {} login nobypassrls").format(sql.Identifier(APP_ROLE))
                )
            except psycopg.errors.DuplicateObject:
                pass
    return APP_ROLE


def set_role_password(conn: psycopg.Connection[TupleRow], role: str, password: str) -> None:
    """Поставить роли пароль. **Единственное место, где это делается.**

    В поставке пароль прикладной роли ставит ``deploy/initdb``; в тестовом
    кластере некому, и шесть модулей интеграционных тестов заводили его сами —
    каждый своей f-строкой ``alter role corecrm_app password '{password}'``.
    Одна из шести докстрок объясняла, почему это безопасно: «``alter role`` не
    принимает плейсхолдеров, значение — hex uuid». Первая половина верна
    (``ALTER ROLE`` — utility statement, серверных параметров в нём нет),
    вторая — это ровно то рассуждение, которое перестаёт быть верным в тот день,
    когда пароль начнут брать из окружения или из секрета контура.

    Правильный ответ существует и не требует плейсхолдера: ``psycopg.sql``
    собирает текст с цитированием по правилам сервера — ``Identifier`` для
    имени, ``Literal`` для значения. Шесть копий заменены одним вызовом: правило
    «SQL не клеится строками» проверяется узлом
    ``tests/unit/test_harness.py::test_no_fixture_builds_ddl_by_gluing_strings``
    по ВСЕМУ дереву тестов, а не по одному файлу, — иначе он стерёг бы место, а
    не правило.
    """
    conn.execute(
        sql.SQL("alter role {} password {}").format(sql.Identifier(role), sql.Literal(password))
    )


@pytest.fixture(scope="session")
def migrated_db(database_url: str) -> str:
    """БД, доведённая до ``head``. Возвращает тот же DSN.

    Путь к ревизиям и ``alembic.ini`` — из резолвера поставки, тем же путём, каким
    их находит ``corecrm migrate`` (план ``12-04``): фикстура, вычислившая путь
    сама, мигрировала бы тестовую базу не тем каталогом, что продукт.
    """
    from alembic import command
    from alembic.config import Config

    from corecrm.delivery import alembic_ini, migrations_dir

    cfg = Config(str(alembic_ini()))
    cfg.set_main_option("script_location", str(migrations_dir()))
    cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(cfg, "head")
    return database_url


def _guarded(
    original: Callable[..., Any],
    *,
    where: str,
    target: Callable[[Mapping[str, Any]], object],
) -> Callable[..., Any]:
    """Обёртка атрибута загрузчика: сначала отказ сторожа, затем ОРИГИНАЛ.

    Оригинал читается из ``__wrapped__`` обёртки во время вызова, а не из замыкания:
    так узел сторожа (G5) подменяет его записывающей заглушкой и доказывает, что
    тестовая идентичность доходит до оригинала, без базы. Аргументы разбираются
    сигнатурой оригинала — идентификатор находится и позиционным, и ключом;
    вызов, который сигнатуре не соответствует, уходит в оригинал как есть и падает
    там своей ошибкой.
    """
    from tests.seed_identity_support import refuse_demo_target

    signature = inspect.signature(original)

    @functools.wraps(original)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            arguments = signature.bind(*args, **kwargs).arguments
        except TypeError:
            return guarded.__wrapped__(*args, **kwargs)
        refuse_demo_target(target(arguments), where=where)
        return guarded.__wrapped__(*args, **kwargs)

    return guarded


@pytest.fixture(scope="session", autouse=True)
def _seed_demo_guard() -> Iterator[None]:
    """Сторож критерия 17: ни один путь прогона не нацелится на демонстрационный контур.

    **Почему сессия и ``autouse``.** Предмет — ПРОГОН, а не модуль: прогон медленных
    модулей с ``TEST_DATABASE_URL`` на базе разработки снял ``demo`` 2026-11-08
    (``D-11-49``), и сторож обязан стоять в любом прогоне, а не там, где его
    попросили. Функциональный ``monkeypatch`` в сессионной фикстуре недоступен —
    отсюда ``pytest.MonkeyPatch.context()``, который возвращает атрибуты на выходе.

    **Почему атрибут.** Подменяются ``corecrm.seed.loader.load`` и
    ``loader.wipe_tenant`` — ОБЁРТКАМИ, а не заглушками: узлы сида продолжают класть
    набор, а отказ получает только идентификатор демо и его соседа по умолчанию.
    ``cli._cmd_seed`` зовёт ``loader.load(...)`` атрибутом модуля во время вызова, и
    обёртка достаёт и команду ``main([... "seed" ...])``. Общая уборка
    ``wipe_seed_tenant`` отказывает сама, первой строкой — её держат импортом по имени.

    **Чего сторож не видит, и кто это держит.** Модуль, импортировавший ``load`` или
    ``wipe_tenant`` ИМЕНЕМ на загрузке (``from corecrm.seed.loader import load``),
    связал оригинал при сборе — до этой фикстуры, — и обёртка до него не доходит.
    Это держит перепись ``tests/boundary/test_seed_identity.py``: вызов атрибутом
    либо запись в ``SEED_IDENTITY_EXCEPTIONS`` с доводом.
    """
    from corecrm.seed import loader

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            loader,
            "load",
            _guarded(
                loader.load,
                where="loader.load",
                target=lambda arguments: arguments["dataset"].tenant.id,
            ),
        )
        patch.setattr(
            loader,
            "wipe_tenant",
            _guarded(
                loader.wipe_tenant,
                where="loader.wipe_tenant",
                target=lambda arguments: arguments["tenant_id"],
            ),
        )
        yield


@pytest.fixture
def tenant(migrated_db: str) -> Iterator[uuid.UUID]:
    """Свежий тенант.

    Тип — ``uuid.UUID``, а не ``TenantId``: доменные NewType-идентификаторы
    заводит план 01-03, и создавать их файл здесь означало бы залезть в чужую
    декларацию файлов.
    """
    tenant_id = uuid.uuid4()
    slug = f"t-{tenant_id.hex[:12]}"
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, slug, f"Тестовый тенант {slug}"),
        )
    yield tenant_id
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("delete from app.tenant where id = %s", (tenant_id,))
