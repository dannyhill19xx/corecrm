"""Клиент Asterisk ARI: один цикл событий, команды тем же сокетом.

Форма списана с официального образца ``ast_ari_websocket.py``
(``asterisk/asterisk-websocket-examples``, Apache-2.0) — **включая имена**, и
это решение, а не подражание: расхождение с образцом в мелочах через полгода
сделает невозможным сравнение с ним при отладке у заказчика, где под рукой
будет именно образец, а не этот файл.

**Что образец делает НЕПРАВИЛЬНО и что здесь повторять нельзя.** Он логирует
URI целиком, а в URI лежит ``api_key=<user>:<password>``. Логируются хост, порт
и имя Stasis-приложения; пароль не попадает ни в журнал, ни в текст отказа
(``T-09-07-01``, утверждается двумя формами узлов —
``tests/integration/test_ari_client.py``).

REST-over-WebSocket: КОМАНДЫ — КАДРОМ СОКЕТА, БАЙТЫ ЗАПИСИ — ОТДЕЛЬНЫМ HTTP-АДАПТЕРОМ
------------------------------------------------------------------------------------

Команда АТС — это кадр ТОГО ЖЕ сокета::

    {"type": "RESTRequest", "request_id": "<uuid4>",
     "method": "POST", "uri": "channels/<id>/snoop?spy=in&app=corecrm"}

Ответ приходит кадром ``RESTResponse`` с тем же ``request_id``. Этот модуль HTTP-клиента не
заводит и не заведёт: команды и события едут одним сокетом.

**Двоичное тело так не едет, и это замер, а не чтение.** На ``GET
recordings/stored/{name}/file`` сокетом настоящий Asterisk 22.9.0 отвечает ``406 Not
Acceptable. Use HTTP GET`` (спайк ``12.1-11``). Поэтому байты записи разговора забирает
ОТДЕЛЬНЫЙ адаптер :mod:`corecrm.adapters.ari_http` — HTTP GET на тех же адресе и учётке
(план ``12.1-14``). Он шестой клиент ``httpx`` бэкенда, и список клиентов по-прежнему
закрыт двумя узлами-близнецами: шестое имя внесено в оба одним коммитом с этим доводом.

**Цена названа, и проверить её обязана ПОСТАВКА, а не фаза.** REST-over-WebSocket
требует достаточно свежего Asterisk. Ни один узел этого дерева про версию АТС
заказчика ничего не говорит: сервер, к которому ходят узлы, поднят в процессе
прогона и отвечает потому, что мы его так написали. Проверка на контуре
заказчика — часть поставки; узел под неё объявлен и ПРОПУЩЕН с названной
причиной, чтобы её отсутствие было видно в выводе прогона. Правило дерева
применяется буквально: заглушка внешней интеграции допустима только ЯВНАЯ — с
логом и зафиксированным ограничением; «тихих» заглушек нет.

ДИСПЕТЧЕР ИЩЕТ ОБРАБОТЧИК ПО ИМЕНИ, И НЕИЗВЕСТНОЕ ОТБРАСЫВАЕТСЯ
---------------------------------------------------------------

``getattr(self, f"handle_{msg['type'].lower()}", None)`` — форма образца. Тип,
у которого метода нет, отбрасывается СО СТРОКОЙ ЖУРНАЛА, а не роняет цикл:
Asterisk прибавляет канальные типы с версиями, и клиент, падающий на
неизвестном типе, остановил бы канал на первом же обновлении АТС — выглядело бы
это как «телефония перестала работать».

``ChannelVarset`` отбрасывается ПЕРВОЙ строкой своего обработчика (так делает и
образец). Событие приходит на каждую установку переменной канала — в том числе
на ``MIXMONITOR_FILENAME`` — и несёт ПОЛНЫЙ снапшот, то есть выглядит ровно как
событие, на котором можно завести звонок.

``linkedid``: ОСНОВНОЙ ПУТЬ И ОБЪЯВЛЕННЫЙ ЗАПАСНОЙ
--------------------------------------------------

Ключ разговора берётся из ``channel.channelvars`` (``ari.conf`` →
``channelvars = CHANNEL(linkedid)``) — без единого дополнительного запроса.
Когда ``channelvars`` у заказчика не настроены, значение спрашивается
``GET channels/{id}/variable?variable=CHANNEL(linkedid)`` **тем же сокетом**, и
КАЖДЫЙ такой вызов пишет строку журнала: это +1 round-trip на звонок, и цена,
не попавшая в журнал, обнаруживается только счётом пакетов у заказчика.

Тихого отката на ``Channel.id`` не происходит НИГДЕ: ``Channel.id`` адресует
одно ПЛЕЧО, а разговор состоит минимум из двух
(:class:`~corecrm.app.telephony.ingest.LinkedIdMissing`).

РЕКОННЕКТ — ЧИСЛАМИ, А НЕ НАДЕЖДОЙ
----------------------------------

АТС перезапускают. Клиент, падающий насмерть на первом разрыве, — это канал,
который «иногда не работает». Число попыток и пауза объявлены константами
модуля и живут в ОДНОМ месте: узел полосы читает те же константы, а не свои
копии.

Уровней отказа ДВА, и в журнале они различимы: ``ari.connect.failed`` — сокет
не поднялся (бюджет ограничен, исчерпание — отказ с причиной);
``ari.session.ended`` — сокет работал и кончился, то есть АТС перезапустили.
Бюджет попыток считается от ПОСЛЕДНЕЙ СОСТОЯВШЕЙСЯ СЕССИИ: сокет, который
проработал, — свидетельство, что АТС жива, и пять её перезапусков за сутки
канал не убивают.

ОДИН ПРОЦЕСС НА ВСЕ КОНТУРЫ — АТС КОНТУРА В ЕГО КОНФИГУРАЦИИ
-----------------------------------------------------------

Тенант в кадре сокета не приходит вовсе — ARI ничего не знает про наших
тенантов, и вывести его из события нечем. Поэтому тенант — неизбежно
КОНФИГУРАЦИЯ, и вопрос только в том, чья. До плана ``12.1-12`` это была
конфигурация ПРОЦЕССА (окружение), и цена была объявлена ограничением: у
заказчика с двумя АТС процессов было два.

С плана ``12.1-12`` (решение владельца фазы 12.1 «Настройки АТС», ``D-09-28``)
это конфигурация ТЕНАНТА: адрес, порт, приложение, пользователь и ПУТЬ к файлу
пароля лежат в строке ``app.telephony_config`` контура (ревизия ``0048``), их
кладёт часть «Телефония» ``corecrm tenant configure``. Процесс ``ari`` — **один
процесс на все контуры**: он читает перечень дверью ``app.telephony_list()`` и
держит по экземпляру этого клиента на АТС каждого контура
(``cli._ari_supervise``). Тенант события — тенант той АТС, чей сокет его принёс.
Довод против двери, записанный планом ``09-19`` (ревизия под процесс, которого
ещё нет, — ``D-09-14``), снят: процесс и писатель есть оба.

Сам клиент от этого не изменился и не должен: он по-прежнему знает ОДНУ АТС —
ту, чью :class:`AriCredentials` ему дали. Сколько их и чьи — решает процесс.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from corecrm.app.telephony.ingest import LINKEDID_VAR, NOISY_EVENT_TYPE
from corecrm.logging import get_logger

__all__ = [
    "ARI_EVENTS_PATH",
    "HANDLED_EVENT_TYPES",
    "RECONNECT_ATTEMPTS",
    "RECONNECT_PAUSE_SECONDS",
    "REST_REQUEST_TYPE",
    "REST_RESPONSE_TYPE",
    "REST_TIMEOUT_SECONDS",
    "AriClient",
    "AriCredentials",
    "AriError",
    "AriRejected",
    "AriUnreachable",
]

log = get_logger("corecrm.telephony.ari")

#: Путь потока событий ARI. Константа модуля, а не аргумент: куда подключается
#: канал — топология поставки, а не параметр вызова (довод перенесён из
#: ``telegram_client.API_ROOT``).
ARI_EVENTS_PATH: Final = "/ari/events"

#: Типы событий, у которых есть обработчик. **Множество, а не ветка ``if``**:
#: неизвестный тип обязан отбрасываться, а не угадываться. Состав шире, чем
#: :data:`~corecrm.app.telephony.ingest.CALL_EVENT_TYPES`, и это не расхождение:
#: там перечислено, на чём ЗАВОДИТСЯ строка звонка, здесь — что цикл вообще
#: берёт в руки. ``StasisEnd`` и ``Recording*`` разбираются и отбрасываются
#: приёмником, а не диспетчером.
HANDLED_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "StasisStart",
        "StasisEnd",
        "ChannelDestroyed",
        "RecordingFinished",
        "RecordingFailed",
    }
)

#: Кадр запроса REST-over-WebSocket и кадр ответа на него. Имена — из протокола
#: ARI, а не наши: сверять их с документацией АТС придётся буквально.
REST_REQUEST_TYPE: Final = "RESTRequest"
REST_RESPONSE_TYPE: Final = "RESTResponse"

#: Потолок ожидания ответа на команду АТС, секунд. Команды короткие
#: (``snoop``, ``record``, чтение переменной канала), и ждать дольше означает
#: держать вызывающего на сокете, по которому ответ уже не придёт.
REST_TIMEOUT_SECONDS: Final = 15.0

#: Сколько раз подряд клиент пробует подняться, прежде чем отказать.
#:
#: **Пять попыток по три секунды = 12 секунд пауз** (после последней попытки
#: ждать незачем). Число выведено из наблюдаемого, а не назначено круглым:
#: перезапуск ``asterisk`` службой занимает единицы секунд, и окно в 12 с
#: переживает его, не переживая при этом отключённой машины — второе обязано
#: стать ОТКАЗОМ, а не вечным молчанием.
RECONNECT_ATTEMPTS: Final = 5

#: Пауза между попытками, секунд. Живёт здесь и больше нигде: два числа в двух
#: местах разъезжаются молча, и политика, напечатанная в журнале, начинает врать
#: с точностью до секунды.
RECONNECT_PAUSE_SECONDS: Final = 3.0


class AriError(RuntimeError):
    """Общий предок отказов канала телефонии.

    Ни один его текст не несёт ни пароля, ни полного адреса подключения: у
    журнала и у текста отказа больше читателей, чем у того, кому положено знать
    пароль ARI (``T-09-07-01``).
    """


class AriRejected(AriError):
    """АТС ОТВЕТИЛА и отвергла команду (``status_code >= 400``).

    Отдельный тип, а не пустой ответ, и довод тот же, что у
    ``TelegramRejected``/``TelegramUnreachable``: «канала нет» и «переменная
    пуста» — два разных события, и различить их обязан тот, кто читает журнал.
    Пустой ответ на отказ сделал бы их неотличимыми.
    """


class AriUnreachable(AriError):
    """До АТС не дошли: сокет не поднялся, разорвался, ответа нет.

    Сюда же приходит исчерпание попыток реконнекта: «АТС перезапускают» —
    ожидаемое состояние, «АТС не поднялась за 12 секунд» — отказ с причиной.
    """


def _read_password(password_file: Path) -> str:
    """Пароль ARI — из ФАЙЛА, а не из значения.

    Форма и довод — ``telegram_client._read_token``: значение, приехавшее
    аргументом командной строки или переменной окружения, оседает в истории
    оболочки и в списке процессов. ``.env`` в git исключён каноном 10 §3.
    """
    try:
        return password_file.read_text("utf-8").strip()
    except OSError as failure:
        # Текст называет ПУТЬ и не называет содержимого: путь — то, что чинят.
        raise AriUnreachable(f"пароль ARI недоступен: {password_file}") from failure


@dataclass(frozen=True, slots=True)
class AriCredentials:
    """Адрес АТС и доступ к ней. Пароль хранится ПУТЁМ, а не значением."""

    host: str
    port: int
    app: str
    username: str
    password_file: Path

    @property
    def public_address(self) -> str:
        """Адрес БЕЗ ``api_key`` — единственная форма, которую можно логировать.

        Свойство существует затем, чтобы «залогировать адрес» и «залогировать
        пароль» перестали быть одним действием: у образца это одна строка, и
        ровно поэтому он утекает.
        """
        return f"ws://{self.host}:{self.port}{ARI_EVENTS_PATH}"

    def events_uri(self) -> str:
        """Полный адрес подключения. **Не логировать: в нём пароль.**

        Метод, а не свойство, и это подсказка читателю: значение вычисляется под
        вызов и не хранится в объекте, который кто-нибудь однажды напечатает
        целиком.
        """
        password = _read_password(self.password_file)
        return (
            f"{self.public_address}"
            f"?subscribeAll=false&app={self.app}&api_key={self.username}:{password}"
        )


class AriClient:
    """Один цикл событий ARI и команды тем же сокетом.

    ``connect`` и ``sleep`` внедряемы — так узлы полосы поднимают сервер в
    процессе прогона и не ждут по-настоящему. Подменяется ТРАНСПОРТ, то есть
    слой ниже адреса; сам адрес и политика реконнекта неподменяемы.
    """

    def __init__(
        self,
        credentials: AriCredentials,
        *,
        connect: Callable[[str], Any] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        on_event: Callable[[Mapping[str, Any]], Any] | None = None,
        on_connected: Callable[[], Any] | None = None,
    ) -> None:
        self._credentials = credentials
        self._connect = ws_connect if connect is None else connect
        self._sleep = asyncio.sleep if sleep is None else sleep
        self._on_event = on_event
        # Крючок «сокет событий поднялся» — той же формы, что ``on_event``, и по
        # тому же доводу: адаптер про базу не знает, а процесс приёма отмечает
        # успешный опрос АТС (ревизия ``0041``) именно здесь. Зовётся ПОСЛЕ
        # состоявшегося подключения в :meth:`run` и никогда — после отказа.
        self._on_connected = on_connected
        self._socket: Any | None = None
        self._pending: dict[str, asyncio.Future[Mapping[str, Any]]] = {}

    # -- журнал ------------------------------------------------------------

    def announce(self) -> None:
        """Сказать в журнал, куда подключается канал. БЕЗ ``api_key``.

        Отдельный метод, а не строка внутри ``run``: он же зовётся из узла
        пароля, и его существование делает утечку проверяемой без поднятого
        сокета.
        """
        log.info(
            "ari.connect",
            host=self._credentials.host,
            port=self._credentials.port,
            app=self._credentials.app,
        )

    # -- соединение --------------------------------------------------------

    @asynccontextmanager
    async def connected(self) -> Any:
        """Открыть сокет на время блока. Форма образца: ``async with connect(uri)``."""
        self.announce()
        try:
            socket = await self._connect(self._credentials.events_uri())
        except (OSError, WebSocketException) as failure:
            raise AriUnreachable(
                f"ARI не отвечает: {self._credentials.public_address}"
            ) from failure
        self._socket = socket
        reader = asyncio.create_task(self._consume(socket))
        try:
            yield self
        finally:
            reader.cancel()
            self._socket = None
            self._fail_pending("сокет ARI закрыт до прихода ответа")
            try:
                await socket.close()
            except (OSError, WebSocketException):  # pragma: no cover - закрытие поверх обрыва
                pass

    async def _consume(self, socket: Any) -> None:
        """Читать кадры сокета до его закрытия."""
        try:
            async for raw in socket:
                await self.dispatch(raw)
        except (OSError, WebSocketException, asyncio.CancelledError):
            self._fail_pending("сокет ARI оборвался до прихода ответа")
            raise

    async def run(self) -> None:
        """Держать цикл событий, переживая перезапуск АТС.

        Курсор канала продвигается СНАРУЖИ и после commit'а вызывающего — здесь
        только транспорт: сокет, разбор кадра и диспетчер.

        **ДВА УРОВНЯ ОТКАЗА, И ОНИ РАЗЛИЧИМЫ В ЖУРНАЛЕ.** Форма и довод —
        ``stt_consumer``/``nats_relay``/``agent_consumer``, где живут
        ``*.connect.retry`` и ``*.loop.retry``:

        * ``ari.connect.failed`` — сокет НЕ ПОДНЯЛСЯ. Бюджет ограничен
          (:data:`RECONNECT_ATTEMPTS`), исчерпание — :class:`AriUnreachable` с
          последним исключением в ``from``. «АТС не отвечает» обязано становиться
          отказом с причиной, а не вечным молчанием;
        * ``ari.session.ended`` — сокет РАБОТАЛ и кончился. Это перезапуск АТС,
          и он НЕ отказ: цикл возвращается к подключению.

        **Бюджет попыток считается от ПОСЛЕДНЕЙ СОСТОЯВШЕЙСЯ СЕССИИ, а не от
        старта процесса.** Сокет, который поднялся и проработал, — свидетельство,
        что АТС жива; засчитывать предыдущие обрывы в бюджет значило бы, что пять
        перезапусков АТС за сутки убивают канал насмерть. Поэтому счётчик ведётся
        ПЕРЕМЕННОЙ, а не ``range``: сбросить бюджет ``range`` не даёт, и это и есть
        разница между «канал переживает перезапуск» и «канал переживает один
        перезапуск».

        **«СОСТОЯВШАЯСЯ» значит «принявшая хотя бы один кадр», и это не
        придирка.** Прежняя редакция сбрасывала бюджет после ВСЯКОГО выхода из
        ``async for``, не различая «сокет проработал» и «сокет закрылся
        немедленно». Обстановка, дающая второе, обыденная: неверное имя
        Stasis-приложения, выключенный ``ari.conf``, прокси или балансировщик,
        принимающий handshake и рвущий соединение. Получался цикл без конца —
        ``ari.session.ended`` → пауза → ``ari.connect`` → снова, — в котором
        :class:`AriUnreachable` не наступал НИКОГДА, а строка уровня ``warning``
        каждые три секунды забивала журнал контура. Обещание двумя абзацами выше
        («исчерпание попыток — отказ с причиной, а не вечное молчание») в этом
        сценарии не исполнялось вовсе.

        Свидетельство жизни АТС — КАДР, а не handshake: кадр присылает
        Stasis-приложение, handshake принимает всякий, кто слушает порт.

        Из цикла нет молчаливого выхода НИ ОДНОГО. Прежняя редакция выходила
        ``return``'ом после окончания ``async for``: исключения нет, строки журнала
        нет, процесс жив, звонки не приходят — худшая из форм отказа канала,
        потому что чинить её начинают не здесь.
        """
        last: Exception | None = None
        attempt = 0
        while True:
            attempt += 1
            try:
                self.announce()
                socket = await self._connect(self._credentials.events_uri())
            except (OSError, WebSocketException) as failure:
                last = failure
                # ПРИЧИНА обязательна, и форма её — `error=repr(...)` четырёх
                # соседних консюмеров того же дерева (`stt_consumer`,
                # `nats_relay`, `agent_consumer`). Без неё «DNS не разрешился»,
                # «connection refused», «401 от ari.conf» и «неверный app»
                # неотличимы по журналу, а причина появляется один раз, в самом
                # конце, внутри `AriUnreachable … from last` — и только если
                # бюджет исчерпался (а он может и не исчерпаться).
                #
                # Пароля это не даёт, и довод не в аккуратности текстов: ЭТОТ ЖЕ
                # объект исключения и так доезжает до администратора цепочкой
                # `from last` последнего `raise`. Печатать его раньше не
                # открывает ничего нового; молчать о причине пять попыток
                # подряд — открывает ровно то, ради чего строку и читают.
                log.warning(
                    "ari.connect.failed",
                    host=self._credentials.host,
                    port=self._credentials.port,
                    app=self._credentials.app,
                    attempt=attempt,
                    of=RECONNECT_ATTEMPTS,
                    error=repr(failure),
                )
                if attempt >= RECONNECT_ATTEMPTS:
                    break
                await self._sleep(RECONNECT_PAUSE_SECONDS)
                continue

            # Подключение СОСТОЯЛОСЬ — и только теперь крючок. Отказ выше до этой
            # строки не доходит ни одной ветвью (`continue`/`break`).
            await self._notify_connected()
            self._socket = socket
            frames = 0
            try:
                async for raw in socket:
                    frames += 1
                    await self.dispatch(raw)
            except (OSError, WebSocketException) as failure:  # pragma: no cover - обрыв
                last = failure
            finally:
                self._socket = None
                self._fail_pending("сокет ARI закрыт до прихода ответа")

            # Сначала СКАЗАТЬ, потом сбросить: порядок строк читается как порядок
            # событий, а запись об окончании сессии — единственное, по чему
            # администратор отличит перезапуск АТС от «АТС не отвечает».
            # Адрес берётся полями, а не `events_uri()`: в нём пароль.
            #
            # `frames` едет в строку, потому что именно оно различает две
            # сессии, выглядящие в журнале одинаково: «АТС перезапустили» и
            # «сокет принимает и молчит». Без числа администратор видит одну и
            # ту же запись раз в три секунды и не знает, которая из двух.
            log.warning(
                "ari.session.ended",
                host=self._credentials.host,
                port=self._credentials.port,
                app=self._credentials.app,
                after_attempt=attempt,
                frames=frames,
            )
            if frames:
                # АТС ЖИВА: она нам что-то сказала. Только это и сбрасывает
                # бюджет — handshake принимает всякий, кто слушает порт.
                attempt = 0
            elif attempt >= RECONNECT_ATTEMPTS:
                # Сокет поднимается и молча закрывается уже N раз подряд. Это
                # НЕ перезапуск АТС, и вечно ждать здесь нечего: причина
                # называется и цикл кончается отказом, как и всякое другое
                # исчерпание бюджета.
                last = AriUnreachable(
                    f"сокет ARI принимает подключение и закрывает его, не прислав "
                    f"ни одного кадра ({RECONNECT_ATTEMPTS} раз подряд): проверить "
                    f"имя Stasis-приложения {self._credentials.app!r} в extensions.conf "
                    f"и включённость ari.conf"
                )
                break
            # Тем же внедрённым `_sleep`, что и после отказа подключения: узел,
            # ждущий по-настоящему, стоил бы полосе секунд и был бы выключен
            # первым же, кому помешал.
            await self._sleep(RECONNECT_PAUSE_SECONDS)

        raise AriUnreachable(
            f"ARI не отвечает после {RECONNECT_ATTEMPTS} попыток с паузой "
            f"{RECONNECT_PAUSE_SECONDS} с: {self._credentials.public_address}"
        ) from last

    # -- диспетчер ---------------------------------------------------------

    async def dispatch(self, raw: str | bytes) -> None:
        """Разобрать один кадр и отдать его обработчику ПО ИМЕНИ ТИПА.

        Порядок ветвей — предмет, а не стиль: ответ на команду разбирается
        ПЕРВЫМ, иначе он попал бы в поиск обработчика события и отбросился бы
        как неизвестный тип, оставив запрос висеть до таймаута.
        """
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("ari.frame.unreadable", app=self._credentials.app)
            return
        if not isinstance(message, dict):
            log.warning("ari.frame.unreadable", app=self._credentials.app)
            return

        kind = str(message.get("type", ""))
        if kind == REST_RESPONSE_TYPE:
            self._settle(message)
            return

        handler = getattr(self, f"handle_{kind.lower()}", None)
        if handler is None:
            log.info("ari.event.dropped", type=kind, app=self._credentials.app)
            return
        await handler(message)

    async def _notify_connected(self) -> None:
        if self._on_connected is None:
            return
        outcome = self._on_connected()
        if asyncio.iscoroutine(outcome):
            await outcome

    async def _deliver(self, event: Mapping[str, Any]) -> None:
        if self._on_event is None:
            return
        outcome = self._on_event(event)
        if asyncio.iscoroutine(outcome):
            await outcome

    async def handle_channelvarset(self, event: Mapping[str, Any]) -> None:
        """Шум. Отбрасывается ПЕРВОЙ строкой — так делает и официальный образец.

        Событие несёт полный снапшот канала, то есть выглядит ровно как событие,
        на котором можно завести звонок; приёмник, не отбросивший его, завёл бы
        строку истории на факт записи файла, ПЕРЕХВАТИВ ключ разговора.
        """
        return

    async def handle_stasisstart(self, event: Mapping[str, Any]) -> None:
        """Звонок вошёл в наше приложение."""
        await self._deliver(event)

    async def handle_stasisend(self, event: Mapping[str, Any]) -> None:
        """Канал вышел из приложения. Ни причины, ни конца разговора не несёт."""
        await self._deliver(event)

    async def handle_channeldestroyed(self, event: Mapping[str, Any]) -> None:
        """Конец плеча с причиной — место, где несостоявшийся звонок отличим."""
        await self._deliver(event)

    async def handle_recordingfinished(self, event: Mapping[str, Any]) -> None:
        """Запись завершена (путь ARI-``record``; у ``MixMonitor`` события нет)."""
        await self._deliver(event)

    async def handle_recordingfailed(self, event: Mapping[str, Any]) -> None:
        """Запись НЕ состоялась — состояние, а не тишина."""
        await self._deliver(event)

    # -- REST-over-WebSocket ----------------------------------------------

    def _settle(self, message: Mapping[str, Any]) -> None:
        """Связать ответ с запросом по ``request_id``.

        Неизвестный ``request_id`` отбрасывается в журнал: ответ на запрос,
        которого уже никто не ждёт (таймаут, обрыв), — это не отказ канала.
        """
        request_id = str(message.get("request_id", ""))
        waiting = self._pending.pop(request_id, None)
        if waiting is None:
            log.info("ari.rest.orphan", request_id=request_id, app=self._credentials.app)
            return
        if not waiting.done():
            waiting.set_result(message)

    def _fail_pending(self, reason: str) -> None:
        """Оборвать всех ждущих ответа — иначе они ждут до таймаута впустую."""
        for request_id, waiting in list(self._pending.items()):
            self._pending.pop(request_id, None)
            if not waiting.done():
                waiting.set_exception(AriUnreachable(reason))

    async def request(self, method: str, uri: str) -> Any:
        """Команда АТС кадром того же сокета. HTTP-клиента не заводится.

        Возвращает разобранное тело ответа (``message_body``) либо ``None``,
        когда тела нет. Отказ АТС — :class:`AriRejected` с кодом в тексте.
        """
        socket = self._socket
        if socket is None:
            raise AriUnreachable(
                f"команда {method} {uri} отправлена без сокета: цикл событий не поднят"
            )
        request_id = str(uuid.uuid4())
        waiting: asyncio.Future[Mapping[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = waiting
        frame = {
            "type": REST_REQUEST_TYPE,
            "request_id": request_id,
            "method": method,
            "uri": uri,
        }
        try:
            await socket.send(json.dumps(frame))
            answer = await asyncio.wait_for(waiting, timeout=REST_TIMEOUT_SECONDS)
        except TimeoutError as failure:
            self._pending.pop(request_id, None)
            raise AriUnreachable(f"АТС не ответила на {method} {uri}") from failure
        except (OSError, WebSocketException) as failure:
            self._pending.pop(request_id, None)
            raise AriUnreachable(f"команда {method} {uri} не ушла в сокет") from failure

        status = int(answer.get("status_code", 0))
        if status >= 400:
            reason = str(answer.get("reason_phrase", ""))
            raise AriRejected(f"АТС отвергла {method} {uri}: {status} {reason}".strip())
        body = answer.get("message_body")
        if body in (None, ""):
            return None
        try:
            return json.loads(body)
        except (TypeError, ValueError):
            return body

    # -- команды канала ----------------------------------------------------

    async def channel_variable(self, channel_id: str, variable: str) -> str | None:
        """Прочитать переменную канала. Один round-trip тем же сокетом."""
        answer = await self.request("GET", f"channels/{channel_id}/variable?variable={variable}")
        if isinstance(answer, Mapping):
            found = answer.get("value")
            return None if found is None else str(found)
        return None

    async def linkedid_of(self, event: Mapping[str, Any]) -> str | None:
        """Ключ разговора: снапшот, а если его там нет — ОБЪЯВЛЕННЫЙ запрос.

        Тихого отката на ``Channel.id`` нет и быть не может: он адресует ОДНО
        ПЛЕЧО, а разговор состоит минимум из двух, и ключ по плечу создал бы две
        строки истории на один разговор.
        """
        channel = event.get("channel")
        if not isinstance(channel, Mapping):
            return None
        variables = channel.get("channelvars")
        if isinstance(variables, Mapping):
            found = variables.get(LINKEDID_VAR)
            if found:
                return str(found)

        channel_id = str(channel.get("id", ""))
        # Цена запасного пути НАЗВАНА в журнале: +1 round-trip на каждый звонок.
        # Не названная, она обнаруживается только счётом пакетов у заказчика.
        log.info(
            "ari.linkedid.fallback",
            channel_id=channel_id,
            variable=LINKEDID_VAR,
            round_trips=1,
            app=self._credentials.app,
            fix="объявить channelvars = CHANNEL(linkedid) в ari.conf",
        )
        return await self.channel_variable(channel_id, LINKEDID_VAR)

    async def snoop_channel(self, channel_id: str, *, spy: str) -> Any:
        """Соглядатай плеча: ``spy=in`` либо ``spy=out`` (путь B записи)."""
        return await self.request(
            "POST",
            f"channels/{channel_id}/snoop?spy={spy}&app={self._credentials.app}",
        )

    async def record_channel(self, channel_id: str, *, name: str, recording_format: str) -> Any:
        """Начать запись канала. Формат приезжает АРГУМЕНТОМ, и это решение.

        Пин формата — ПРОДУКТОВОЕ ограничение и живёт в
        :mod:`corecrm.app.telephony.recording` (слой приложения), а не здесь:
        адаптер знает протокол и не знает, какие форматы продукт способен
        прочитать. Второй дом множества разошёлся бы с первым молча — и разошёлся
        бы ровно в тот день, когда кто-нибудь добавил бы ``gsm`` «для экономии».
        """
        return await self.request(
            "POST",
            f"channels/{channel_id}/record?name={name}&format={recording_format}",
        )

    async def hangup_channel(self, channel_id: str) -> Any:
        """Положить трубку."""
        return await self.request("DELETE", f"channels/{channel_id}")

    async def subscribe_channel(self, channel_id: str) -> Any:
        """Подписать приложение на события канала — чтобы его ``ChannelDestroyed`` дошёл.

        ``D-12.1-23`` (замер спайка ``12.1-11``): с подпиской ``subscribeAll=false`` канал
        попадает в приложение только через ``Stasis()``, и на ``StasisEnd`` приложение от него
        отписывается — разрушение канала, положившего трубку в Stasis, уходит мимо (6 звонков из
        6). Явная подписка после ``StasisStart`` возвращает событие через 4 мс после
        ``StasisEnd``. Зовёт её ПРОЦЕСС (``cli._ari_subscribing``) отдельной задачей: ответ на
        кадр читает тот же цикл, что принёс событие, и ожидание внутри диспетчера держало бы его
        до таймаута. Сам клиент её не зовёт — узел спайка о поведении АТС остаётся доводом.
        """
        return await self.request(
            "POST",
            f"applications/{self._credentials.app}/subscription?eventSource=channel:{channel_id}",
        )


#: Шумный тип переэкспортирован НЕ БУДЕТ: его дом — приёмник (слой ``app``), и
#: адаптер его импортирует, а не объявляет. Строка существует затем, чтобы
#: следующий читатель не завёл здесь вторую константу с тем же значением.
_NOISY_LIVES_IN_THE_APP_LAYER: Final = NOISY_EVENT_TYPE
