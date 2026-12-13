"""Фикстуры внешних сервисов: воркер и ``llama-server`` (фаза 2), Dovecot и NATS (фаза 3).

**Зачем канал наблюдения через границу окружений вообще объявлен.** Часть узлов
фазы живёт здесь, в тестах бэкенда, а их предмет — внутри процесса
``corecrm_worker``: счётчик обращений к эмбеддеру, состав top-k, занятость слота
модели. Импортом этот предмет не виден (колесо движка рядом с бэкендом не
ставится — конфликт пинов ``httpx``/``fastapi``, воспроизведён отказом
резолвера ``uv``), а из ассерта по БД не выводится: «строк в кэше не
добавилось» и «модель не звалась» — разные утверждения. Канал один — внутренняя
поверхность воркера, и доступ к ней идёт только через фикстуры ниже
(`02-VALIDATION.md` § Test Infrastructure).

**Skip здесь честный, и это требование канона, а не вежливость.** «Тихих
заглушек нет» (PROJECT.md § Out of Scope) — правило про внешние интеграции, но
узел, пропущенный молча, попадает в тот же класс: в отчёте он неотличим от
пройденного, и фаза, чья половина проверок не выполнялась, выглядит зелёной.
Поэтому причина пропуска называет и сервис, и переменную, и команду, которой
это чинится, а режим каждого сервиса печатается в заголовке прогона —
поднятого и НЕ поднятого одинаково.

Выбор режима вынесен в чистую функцию :func:`tests.conftest.resolve_service` —
по образцу ``resolve_db_mode`` и по той же причине: двухрежимность проверяется
узлом в быстрой полосе, где ни воркера, ни модели нет.

**Dovecot и NATS (фаза 3) двухрежимны по образцу БД, а не воркера.** У воркера
один режим отсутствия — «адрес не задан»; у Dovecot/NATS их два: «адрес не
задан» И «контейнер поднять нечем» — ровно та пара, ради которой у БД есть
собственная :func:`tests.conftest.database_absent_reason`. Поэтому причины
пропуска здесь свои, детерминированные, и называют оба способа починки.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.conftest import (
    LLM_URL_ENV,
    WORKER_URL_ENV,
    resolve_service,
    service_absent_reason,
)

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer


def _require(env_var: str) -> str:
    """Адрес сервиса или честный пропуск с причиной.

    Одна функция на оба сервиса: две копии одного условия разошлись бы ровно
    тем способом, которым расходятся все копии, — одна получила бы более
    внятный текст, вторая осталась бы с прежним, и разница читалась бы как
    разница причин.
    """
    mode, url = resolve_service(env_var)
    if mode == "absent":
        pytest.skip(service_absent_reason(env_var))
    assert url is not None
    return url


@pytest.fixture
def worker_url() -> str:
    """Базовый адрес внутренней поверхности воркера.

    Поверхность наружу не публикуется: порт закрыт в compose, и добраться до
    неё можно только из сети контура. Живость и счётчики процесса заводит план
    ``02-12``, служебные ручки — ``02-13`` и ``02-14``, поток ``/ask`` —
    ``02-15``; фикстура объявлена здесь, чтобы им было куда приезжать, а
    пропуск был честным с первого же узла.
    """
    return _require(WORKER_URL_ENV)


@pytest.fixture
def llm_url() -> str:
    """Базовый адрес ``llama-server``.

    Отдельно от воркера намеренно. Воркер поднимается и без модели — сборка
    индекса, кэш эмбеддингов и retrieval-метрики без генерации от неё не
    зависят, — поэтому «модель не поднята» и «воркера нет» обязаны быть двумя
    разными причинами пропуска. Слитые в одну, они дали бы отчёт, по которому
    непонятно, что именно поднимать.
    """
    return _require(LLM_URL_ENV)


# ---------------------------------------------------------------------------
# Фаза 3: Dovecot (IMAP) и NATS (JetStream)
# ---------------------------------------------------------------------------

#: Внешний Dovecot задаётся адресом ``host:port`` (порт — IMAP без TLS: внутри
#: compose-сети TLS не нужен, тот же довод, что у db/llm — STACK.md-канон).
DOVECOT_URL_ENV = "CORECRM_TEST_DOVECOT"

#: Внешний NATS задаётся полным URL вида ``nats://host:port``.
NATS_URL_ENV = "CORECRM_TEST_NATS"

#: Образы пиннятся тегом здесь и digest'ом в ``docs/BOM.md`` — тот же довод,
#: что у ``DEFAULT_POSTGRES_IMAGE``: тег мутабелен, digest — нет.
DOVECOT_IMAGE = "dovecot/dovecot:2.4.4"
NATS_IMAGE = "nats:2.14-alpine"

#: Порт IMAP без TLS в дефолтном конфиге образа dovecot/dovecot 2.4.4
#: (сервис ``MailBoxUnencrypted``; 03-RESEARCH § Pitfalls 11). Конфиг образа
#: НЕ переопределяется (Pitfall 7): дефолт уже даёт passdb static через env
#: ``USER_PASSWORD``, maildir в ``/srv/vmail`` и Sent через
#: ``@mailbox_defaults = english``.
DOVECOT_IMAP_PORT = 31143

#: Клиентский порт NATS-сервера (дефолт апстрима).
NATS_CLIENT_PORT = 4222

#: Пароль static-passdb. Тестовая константа, не боевой секрет: контейнер
#: слушает только петлю (testcontainers публикует порты на 127.0.0.1), и любой
#: логин с этим паролем — свойство дефолтного конфига образа, а не дыра.
#: Внешний контур (``CORECRM_TEST_DOVECOT``) обязан поднимать Dovecot с тем же
#: ``USER_PASSWORD`` — иначе узлы честно упадут на login, а не пройдут мимо.
DOVECOT_PASSWORD = "corecrm-test-dovecot-7c41"

#: Верхняя граница ожидания готовности контейнера, секунды. Сам dovecot/nats
#: стартуют за доли секунды; десятки секунд стоит холодный Docker Desktop на
#: Windows-машине разработчика (распаковка слоёв при первом запуске образа).
#: 60 — выше наблюдавшегося худшего, но ниже терпения прогона: slow-полоса
#: и так не входит в бюджет 19 с быстрой.
CONTAINER_READY_TIMEOUT = 60.0


def dovecot_absent_reason() -> str:
    """Причина пропуска «IMAP-сервер поднять нечем» — детерминированная.

    Своя, а не :func:`tests.conftest.service_absent_reason`: у Dovecot, как и у
    БД, ДВА режима отсутствия — «адрес не задан» и «контейнер поднять нечем», —
    и причина обязана назвать оба способа починки.
    """
    return (
        f"Dovecot не поднят: {DOVECOT_URL_ENV} не задан, а testcontainers недоступен "
        f"(dev-группа не установлена или демон Docker не запущен). Поднять контур: "
        f"bin/corecrm dev, затем задать {DOVECOT_URL_ENV} как host:port IMAP внутри "
        f"сети контура — либо запустить Docker, дающий testcontainers"
    )


def nats_absent_reason() -> str:
    """Причина пропуска «NATS поднять нечем» — та же форма, что у Dovecot."""
    return (
        f"NATS не поднят: {NATS_URL_ENV} не задан, а testcontainers недоступен "
        f"(dev-группа не установлена или демон Docker не запущен). Поднять контур: "
        f"bin/corecrm dev, затем задать {NATS_URL_ENV} как nats://host:port внутри "
        f"сети контура — либо запустить Docker, дающий testcontainers"
    )


def _wait_for_banner(host: str, port: int, expect: bytes) -> None:
    """Дождаться, что сервис на порту отвечает СВОИМ приветствием.

    Одного «порт открылся» мало: testcontainers публикует порт до того, как
    процесс внутри начал слушать, и первый connect может пройти в никуда.
    IMAP-сервер шлёт ``* OK`` первым (RFC 9051 § 7.1.1), NATS — строку
    ``INFO {...}``; баннер — это готовность протокола, а не сокета.
    """
    deadline = time.monotonic() + CONTAINER_READY_TIMEOUT
    last_error = "порт не открылся ни разу"
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2.0) as sock:
                sock.settimeout(2.0)
                banner = sock.recv(256)
        except OSError as exc:
            last_error = str(exc)
        else:
            if expect in banner:
                return
            last_error = f"неожиданный баннер: {banner!r}"
        time.sleep(0.2)
    raise TimeoutError(
        f"{host}:{port} не ответил {expect!r} за {CONTAINER_READY_TIMEOUT} с: {last_error}"
    )


@dataclass(frozen=True)
class DovecotImap:
    """Координаты IMAP-сервера и рычаг смены UIDVALIDITY.

    ``container`` заполнен только в режиме testcontainers: внешнему контуру
    exec внутрь недоступен, и :meth:`bump_uidvalidity` там честно пропускает
    вызывающий узел, а не делает вид, что UIDVALIDITY сменился.
    """

    host: str
    port: int
    password: str
    container: DockerContainer | None = None

    def bump_uidvalidity(self, user: str) -> None:
        """Сменить UIDVALIDITY ящика пользователя — ``doveadm mailbox update``.

        Документированный CLI-путь Dovecot: письма остаются на месте, а
        следующая IMAP-сессия видит новый UIDVALIDITY — ровно то состояние,
        после которого ingest обязан перечитать всё без дублей и потерь
        (CHAN-02). Редакция Wave 0 удаляла ``dovecot-uidlist`` find'ом
        (verified-путь по doc.dovecot.org) — но в образе 2.4.4 нет ни find,
        ни rm, ни cat (проверено прогоном), а ``doveadm`` есть и меняет
        UIDVALIDITY адресно, не трогая чужие maildir'ы; план 03-06 выправил
        механизм, сохранив смысл рычага.
        """
        if self.container is None:
            pytest.skip(
                f"смена UIDVALIDITY требует exec в контейнер: внешний Dovecot "
                f"({DOVECOT_URL_ENV}) этого не позволяет — узел выполняется "
                f"только в режиме testcontainers"
            )
        status = self.container.exec(
            ["doveadm", "mailbox", "status", "-u", user, "uidvalidity", "INBOX"]
        )
        assert status.exit_code == 0, status.output
        current = int(bytes(status.output).decode().strip().rsplit("=", 1)[1])
        result = self.container.exec(
            [
                "doveadm",
                "mailbox",
                "update",
                "-u",
                user,
                "--uid-validity",
                str(current + 1),
                "INBOX",
            ]
        )
        assert result.exit_code == 0, result.output


def _split_host_port(address: str, env_var: str) -> tuple[str, int]:
    """``host:port`` из env — или громкий отказ: кривой адрес не «отсутствие»."""
    host, _, port = address.rpartition(":")
    if not host or not port.isdigit():
        pytest.fail(
            f"{env_var}={address!r}: ожидается host:port — исправить окружение, "
            f"а не пропускать узлы"
        )
    return host, int(port)


@pytest.fixture(scope="session")
def dovecot_imap() -> Iterator[DovecotImap]:
    """IMAP-сервер фазы 3: внешний контур ИЛИ testcontainers.

    Session scope — контейнер один на прогон, изоляцию узлам даёт не новый
    сервер, а свой login-пользователь у каждого теста: passdb static пускает
    любого пользователя с ``USER_PASSWORD``, и каждый получает собственный
    maildir в ``/srv/vmail``.
    """
    mode, address = resolve_service(DOVECOT_URL_ENV)
    if mode == "live":
        assert address is not None
        host, port = _split_host_port(address, DOVECOT_URL_ENV)
        yield DovecotImap(host=host, port=port, password=DOVECOT_PASSWORD)
        return

    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:  # pragma: no cover - dev-зависимость обязана быть
        pytest.skip(dovecot_absent_reason())

    # Тот же drop-in, что монтирует compose (источник настройки один):
    # дефолт Dovecot 2.4 отвергает LOGIN на не-TLS порту с [PRIVACYREQUIRED],
    # и без него ingest не может войти в ящик вовсе — см. комментарий в файле.
    cleartext = (
        Path(__file__).resolve().parents[3] / "deploy" / "dovecot" / "10-corecrm-cleartext.conf"
    )
    container = (
        DockerContainer(DOVECOT_IMAGE)
        .with_env("USER_PASSWORD", DOVECOT_PASSWORD)
        .with_exposed_ports(DOVECOT_IMAP_PORT)
        .with_volume_mapping(str(cleartext), "/etc/dovecot/conf.d/10-corecrm-cleartext.conf", "ro")
    )
    try:
        container.start()
    except Exception:
        # Демон Docker не запущен либо образ недоступен: то же «поднять нечем»,
        # что и отсутствие dev-группы, — второй режим отсутствия из докстринга.
        pytest.skip(dovecot_absent_reason())
    try:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(DOVECOT_IMAP_PORT))
        _wait_for_banner(host, port, b"* OK")
        yield DovecotImap(host=host, port=port, password=DOVECOT_PASSWORD, container=container)
    finally:
        container.stop()


@pytest.fixture(scope="session")
def nats_js() -> Iterator[str]:
    """URL NATS-сервера с включённым JetStream: внешний контур ИЛИ testcontainers.

    Отдаёт URL, а не клиент: никаких моков nats-py — узлы, которым нужен
    JetStream, подключаются настоящим клиентом сами (он приезжает планом
    03-05, поэтому здесь ``nats`` не импортируется вовсе).
    """
    mode, address = resolve_service(NATS_URL_ENV)
    if mode == "live":
        assert address is not None
        yield address
        return

    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:  # pragma: no cover - dev-зависимость обязана быть
        pytest.skip(nats_absent_reason())

    container = DockerContainer(NATS_IMAGE).with_command("-js").with_exposed_ports(NATS_CLIENT_PORT)
    try:
        container.start()
    except Exception:
        pytest.skip(nats_absent_reason())
    try:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(NATS_CLIENT_PORT))
        _wait_for_banner(host, port, b"INFO")
        yield f"nats://{host}:{port}"
    finally:
        container.stop()
