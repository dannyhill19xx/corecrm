"""Хранимая запись АТС по HTTP: формат, байты и удаление копии (критерий 5 § Phase 12.1).

ПОЧЕМУ ОТДЕЛЬНЫЙ АДАПТЕР, А НЕ КАДР СОКЕТА
------------------------------------------

Команды АТС продукт шлёт кадром ``RESTRequest`` того же сокета событий
(:mod:`corecrm.adapters.ari_client`), и второго HTTP-стека ради них не заводилось. Байты записи
так не едут: двоичное тело REST-over-WebSocket не отдаёт, и настоящий Asterisk 22.9.0 ответил на
``GET recordings/stored/{name}/file`` сокетом ``406 Not Acceptable. Use HTTP GET`` (спайк
``12.1-11``). Поэтому этот модуль — HTTP GET на ТЕХ ЖЕ адресе и учётке
(:class:`~corecrm.adapters.ari_client.AriCredentials`), и он ШЕСТОЙ клиент ``httpx`` бэкенда: оба
узла-близнеца переписи клиентов (``test_ask_stream.py``, ``test_agent_process.py``) называют его
одним коммитом.

СЛОВАРЬ ОТВЕТОВ — СВОЙ
----------------------

Разбор «от менее осведомлённого к более» (форма ``telegram_client._parse``): 5xx и сетевой отказ —
:class:`~corecrm.adapters.ari_client.AriUnreachable` (АТС вернётся — повторить по расписанию); 404 —
НЕ отказ, а «запись ещё не перенесена» (до post-process ``mv``) либо «уже снята»; прочие ``≥ 400`` —
:class:`~corecrm.adapters.ari_client.AriRejected` (учётка, права: чинить, а не ждать).

ПАРОЛЬ — ТОЛЬКО ЗАГОЛОВКОМ
--------------------------

Пароль читается из ФАЙЛА под каждый запрос (``ari_client._read_password``, тот же дом, что у
сокета) и едет basic-auth заголовком. В адресе его нет, в журнал и в текст отказа уходят адрес
без учётки (:func:`stored_address`) и имя класса сетевой ошибки: сообщения ``httpx`` несут адрес
запроса, и печатать их — привычка, от которой правило и стоит (``T-12.1-14-02``, узел двух форм
``tests/unit/test_ari_http.py``).

ИМЯ — ДО АДРЕСА
---------------

Имя записи проверяется регексом правил (:data:`~corecrm.app.telephony.fetch.RECORDING_NAME`) ДО
сборки адреса: чужая форма не порождает ни одного запроса (``T-12.1-14-01``).
"""

from __future__ import annotations

from typing import Final, Protocol

import httpx

from corecrm.adapters.ari_client import (
    AriCredentials,
    AriRejected,
    AriUnreachable,
    _read_password,
)
from corecrm.app.telephony.fetch import RECORDING_NAME
from corecrm.logging import get_logger

__all__ = [
    "CALL_TIMEOUT",
    "CONNECT_TIMEOUT",
    "STORED_PATH",
    "Sink",
    "delete_stored",
    "fetch_stored",
    "stored_address",
    "stored_format",
]

log = get_logger("corecrm.telephony.ari_http")

#: Каталог хранимых записей в REST ARI. Константа модуля, а не аргумент: куда ходит забор —
#: протокол АТС, а не параметр вызова (довод ``ari_client.ARI_EVENTS_PATH``).
STORED_PATH: Final = "/ari/recordings/stored"

#: Потолок чтения одного ответа, секунд. Запись разговора ограничена двумя часами
#: (``CONVERSATION_CEILING``): WAV16 моно — 32 000 Б/с, около 230 МБ; поток по локальной сети
#: укладывается в минуты, а ПАУЗА между кусками дольше этого — уже обрыв.
CALL_TIMEOUT: Final = 60.0

#: Потолок подключения, секунд. АТС в той же сети установки: дольше — недоступна.
CONNECT_TIMEOUT: Final = 5.0

#: Ответ «записи нет» — не отказ (до переноса post-process и после удаления копии).
_ABSENT: Final = 404


class Sink(Protocol):
    """Куда пишется поток байтов записи: файл стейджинга хранилища или его обёртка со счётом."""

    def write(self, data: bytes, /) -> object: ...


def stored_address(credentials: AriCredentials) -> str:
    """Адрес каталога хранимых записей БЕЗ учётки — единственная форма для журнала."""
    return f"http://{credentials.host}:{credentials.port}{STORED_PATH}"


def _checked(name: str) -> str:
    """Имя записи — нашей формы, иначе отказ ДО сборки адреса. Имя в текст не повторяется."""
    if not RECORDING_NAME.fullmatch(name):
        raise AriRejected("имя записи на АТС не нашей формы: запрос не собирается")
    return name


def _client(
    credentials: AriCredentials, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    """Клиент на один вызов: адрес АТС, basic-auth из файла, таймауты модуля.

    ``transport`` — единственный шов ради узлов (форма ``TelegramClient``): подменяется слой НИЖЕ
    адреса, сам адрес швом не подменить.
    """
    return httpx.AsyncClient(
        base_url=f"http://{credentials.host}:{credentials.port}",
        auth=httpx.BasicAuth(credentials.username, _read_password(credentials.password_file)),
        transport=transport,
        timeout=httpx.Timeout(CALL_TIMEOUT, connect=CONNECT_TIMEOUT),
    )


def _refusal(credentials: AriCredentials, method: str, name: str, status: int) -> Exception:
    """Отказ по коду ответа: 5xx — АТС не ответила по существу, прочее — отвергла."""
    address = stored_address(credentials)
    log.warning("ari.http.refused", address=address, method=method, name=name, status=status)
    if status >= 500:
        return AriUnreachable(f"АТС не ответила по существу: {method} {address}/{name} → {status}")
    return AriRejected(f"АТС отвергла {method} {address}/{name}: {status}")


def _unreachable(
    credentials: AriCredentials, method: str, name: str, broken: httpx.HTTPError
) -> AriUnreachable:
    """Сетевой отказ: в тексте и журнале — адрес без учётки и ИМЯ КЛАССА, не сообщение ``httpx``."""
    address = stored_address(credentials)
    log.warning(
        "ari.http.unreachable",
        address=address,
        method=method,
        name=name,
        error=type(broken).__name__,
    )
    return AriUnreachable(
        f"АТС недоступна по HTTP: {method} {address}/{name}: {type(broken).__name__}"
    )


async def stored_format(
    credentials: AriCredentials, name: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str | None:
    """Формат хранимой записи (поле ``format`` ответа ``stored/{name}``) либо ``None`` — её нет.

    Дешёвый опрос готовности: JSON в сотню байт, а не тело записи. Забор спрашивает его, пока ждёт
    второе плечо, и тянет байты только тогда, когда пора присоединять.
    """
    checked = _checked(name)
    try:
        async with _client(credentials, transport) as http:
            answer = await http.get(f"{STORED_PATH}/{checked}")
    except httpx.HTTPError as broken:
        raise _unreachable(credentials, "GET", checked, broken) from broken
    if answer.status_code == _ABSENT:
        return None
    if answer.status_code >= 400:
        raise _refusal(credentials, "GET", checked, answer.status_code)
    try:
        payload = answer.json()
    except ValueError as broken:
        raise AriUnreachable(
            f"ответ на {stored_address(credentials)}/{checked} не разбирается как запись ARI: "
            f"{type(broken).__name__}"
        ) from broken
    found = payload.get("format") if isinstance(payload, dict) else None
    return str(found) if found else None


async def fetch_stored(
    credentials: AriCredentials,
    name: str,
    sink: Sink,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Байты хранимой записи — потоком в ``sink``. ``True`` — записаны, ``False`` — нет (404).

    Поток, а не ``answer.content``: запись до двух часов (``CONVERSATION_CEILING``), и держать её
    в памяти процесса, принимающего звонки всех контуров, незачем (``T-12.1-14-05``).
    """
    checked = _checked(name)
    try:
        async with _client(credentials, transport) as http:
            async with http.stream("GET", f"{STORED_PATH}/{checked}/file") as answer:
                if answer.status_code == _ABSENT:
                    return False
                if answer.status_code >= 400:
                    raise _refusal(credentials, "GET", checked, answer.status_code)
                async for chunk in answer.aiter_bytes():
                    sink.write(chunk)
    except httpx.HTTPError as broken:
        raise _unreachable(credentials, "GET", checked, broken) from broken
    return True


async def delete_stored(
    credentials: AriCredentials, name: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> bool:
    """Снять копию записи на АТС. ``True`` — снята, ``False`` — её уже не было (404).

    Зовёт его забор ТОЛЬКО после проверенного присоединения и только у контура, не выключившего
    удаление (``keep_copy_on_pbx``): решение — у процесса, здесь — протокол.
    """
    checked = _checked(name)
    try:
        async with _client(credentials, transport) as http:
            answer = await http.delete(f"{STORED_PATH}/{checked}")
    except httpx.HTTPError as broken:
        raise _unreachable(credentials, "DELETE", checked, broken) from broken
    if answer.status_code == _ABSENT:
        return False
    if answer.status_code >= 400:
        raise _refusal(credentials, "DELETE", checked, answer.status_code)
    return True
