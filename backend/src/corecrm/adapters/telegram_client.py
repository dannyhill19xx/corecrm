"""Тонкий клиент Telegram Bot API. Четыре метода, и все четыре — по одному доводу.

**Третье и последнее место продукта, где ``httpx`` легален.** Контракт 2
``import-linter`` запрещает драйвер слоям ``app`` и ``domain``; список
конкретных модулей держат два узла-близнеца
(``test_ask_stream.py::test_httpx_lives_in_exactly_the_three_declared_clients`` и
``test_agent_process.py``). Оба расширены этим планом с двух имён до трёх —
именно так закрытый список и обязан расти: не молча, а красным узлом, который
кто-то пришёл и осознанно поправил, назвав причину. Причина здесь: у канала
мессенджера чужая платформа на другом конце, свой контракт ответа
(``{"ok": …}``) и свой словарь отказов; слить его с каналом к воркеру значило
бы дать вопросу человека разбор чужого протокола.

**Почему клиент СВОЙ, а не ``aiogram``.** Новых зависимостей фаза не ставит ни
одной: исходящего лимитера в ``aiogram`` нет вовсе (то есть главное, ради чего
его берут, всё равно пришлось бы писать), он тянет второй HTTP-стек
(``aiohttp``) рядом с боевым ``httpx`` и пинит ``pydantic<2.14`` — а это потолок
на ядро, где ``pydantic`` держит схемы команд. Четыре метода стоят дешевле
любого из трёх этих следствий.

**Ровно четыре метода, и список закрыт** (:data:`API_METHODS`):

* ``getMe`` — живость канала и проверка токена;
* ``getUpdates`` — приём. Long polling, а не вебхук: вебхук требует ВХОДЯЩЕГО
  соединения из интернета в контур заказчика, что противоречит центральной
  ценности продукта (T-07-02-04). Цена — свой процесс с курсором;
* ``sendMessage`` — ответ;
* ``getWebhookInfo`` — ранняя диагностика (:meth:`TelegramClient.assert_no_webhook`).

``setWebhook`` здесь нет и не будет. Методов WhatsApp Cloud API здесь нет тоже:
WhatsApp — объявленная заглушка, и клиент к ней не пишется даже «на будущее».

**Признак ранней диагностики, ради которого эта строка и написана: если в
сигнатуре появился аргумент вида ``to_username`` или ``phone`` — модель канала
неверна.** Дословно ``core.telegram.org/bots``: «Bots can't start conversations
with users. A user must either add them to a group or send them a message
first.» Адрес ответа — существующий чат (``chat_id``, целое), и ничего другого
платформа не принимает. Сценарий «нашёл карточку клиента и написал ему в
Telegram» невыполним, и это не дефект реализации.

**Отказ выражается ДВУМЯ неродственными исключениями, и различие несущее:**

* :class:`TelegramRejected` — платформа ОТВЕТИЛА и отвергла (``ok:false``);
* :class:`TelegramUnreachable` — до платформы не дошли: таймаут, DNS, TLS, 5xx,
  а также ответ не по контракту (код 200 с HTML внутри — так выглядит страница
  фильтрации на пути).

Очередь исходящих превращает их в два разных текста провала —
``platform_rejected`` и ``channel_unreachable`` (``07-UI-SPEC`` § Экран 24).
Один общий тип отказа сделал бы эти два состояния неразличимыми для человека,
который смотрит на очередь и решает, что делать.

**Клиент не спит НИКОГДА.** ``retry_after`` из 429 уезжает полем исключения
(:attr:`TelegramError.retry_after`) и обрабатывается очередью тенанта. Вызов
``sleep`` внутри клиента держал бы вызывающего и превращал бы троттлинг одного
чата в остановку канала (T-07-02-03); лимит платформы держит ОЧЕРЕДЬ, а не цикл
отправки — решение фазы, а не деталь этого модуля.

**Токен приходит ПУТЁМ К ФАЙЛУ, а не значением** (форма заложена ``07-01``:
``app.messenger_channel.token_file``). Значение, приехавшее аргументом командной
строки или переменной окружения, оседает в истории оболочки и в списке
процессов. Ни одна строка этого модуля не кладёт токен ни в текст исключения,
ни в журнал: у обоих больше читателей, чем у того, кому положено знать токен
бота (T-07-02-01). Утверждается это разбором кода, а не обещанием, — четырьмя
узлами ``tests/unit/test_telegram_client.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any, Final

import httpx

from corecrm.logging import get_logger

__all__ = [
    "API_METHODS",
    "API_ROOT",
    "CALL_TIMEOUT",
    "CONNECT_TIMEOUT",
    "GET_UPDATES_READ_MARGIN",
    "GET_UPDATES_SERVER_TIMEOUT",
    "TelegramClient",
    "TelegramError",
    "TelegramRejected",
    "TelegramUnreachable",
]

log = get_logger("corecrm.telegram")

#: Единственный адрес, куда ходит канал. Константа модуля, а не аргумент: куда
#: уходит переписка клиентов — это топология поставки, а не параметр вызова
#: (довод перенесён из ``worker_client``, свойство 3). Подменяется в узлах
#: ТРАНСПОРТ, то есть слой ниже адреса, — сам адрес неподменяем.
API_ROOT: Final = "https://api.telegram.org"

#: Методы платформы, которые канал имеет право звать. Список закрытый, и его
#: закрытость проверяется узлом: каждый лишний метод — ещё одна поверхность, за
#: которой некому следить. Все четыре — читающие либо отвечающие в уже открытый
#: чат; ни одного, меняющего настройки бота.
API_METHODS: Final = frozenset({"getMe", "getUpdates", "sendMessage", "getWebhookInfo"})

#: Потолок обычного вызова, секунд. ``getMe``/``sendMessage``/``getWebhookInfo``
#: — короткие запросы; платформа отвечает за доли секунды, и ждать дольше
#: означает держать вызывающего на мёртвом соединении.
CALL_TIMEOUT: Final = 15.0

#: Потолок установления соединения, секунд. Отдельно от чтения: «не дозвонились»
#: и «дозвонились, но ответа нет» — разные события, и первое обязано быть
#: коротким, иначе недостижимость платформы выглядит как её медлительность.
CONNECT_TIMEOUT: Final = 10.0

#: Сколько платформу ПРОСЯТ держать соединение открытым в ``getUpdates``.
#:
#: Long polling: платформа не отвечает, пока нет входящих или пока не истечёт
#: это время. 25 с — компромисс между числом пустых обращений и временем
#: реакции на остановку процесса.
GET_UPDATES_SERVER_TIMEOUT: Final = 25

#: На сколько клиентское ожидание ДЛИННЕЕ серверного, секунд.
#:
#: Запас, а не отдельный таймаут, и это несущая форма. Клиентский таймаут,
#: объявленный собственным числом, разъезжается с серверным при первой же
#: правке одного из них, и симптом получается тихий: клиент рвёт соединение
#: раньше, чем платформа отвечает, — канал «работает», входящих нет,
#: обращений в минуту втрое больше. Запасом соотношение «клиент ждёт дольше»
#: держится при ЛЮБОМ аргументе вызова.
GET_UPDATES_READ_MARGIN: Final = 10.0

#: Текст отказа, когда клиент позвали вне его контекст-менеджера.
_OUTSIDE_CONTEXT: Final = (
    "канал Telegram вызван вне своего контекста: соединение живёт "
    "в `async with TelegramClient(...)`"
)


class TelegramError(RuntimeError):
    """Общий предок двух отказов канала. Сам не поднимается никогда.

    Несёт :attr:`retry_after` — единственное, что у двух отказов общего:
    платформа может назвать паузу (429), а может не назвать. Пауза едет
    ЗНАЧЕНИЕМ поля, а не третьим классом исключения: «канал попросил подождать»
    — это состояние того же отказа, а не его отдельный вид, и очередь исходящих
    отличает одно от другого проверкой поля.
    """

    def __init__(
        self, message: str, *, error_code: int | None = None, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retry_after = retry_after


class TelegramRejected(TelegramError):
    """Платформа ответила и ОТВЕРГЛА: ``{"ok": false, …}``.

    Означает «запрос дошёл, ответа по существу не будет»: чат не найден, бот
    заблокирован пользователем, текст слишком длинный, лимит (429). Очередь
    исходящих превращает это в ``platform_rejected``: человеку сообщается, что
    сообщение не принято платформой, а не что канал молчит.
    """


class TelegramUnreachable(TelegramError):
    """До платформы не дошли, либо ответ пришёл не по её контракту.

    Таймаут, DNS, TLS, 5xx — и, отдельно, код 200 с телом, которое не разбирается
    как ответ Bot API. Последнее — не педантизм: страница фильтрации на пути
    выглядит именно так, и принять её за успех значило бы сообщить каналу, что
    всё в порядке. Очередь превращает это в ``channel_unreachable``.
    """


def _read_token(token_file: Path) -> str:
    """Прочитать токен из файла. Хвостовой перевод строки — не часть токена.

    Файл, записанный любым редактором, приезжает с ``\\n`` или ``\\r\\n`` в
    конце; токен с хвостом даёт 401 и симптом «канал не работает, хотя токен
    верный». Пустой файл — отдельное состояние: без него канал молча ходил бы
    по адресу ``/bot/`` и получал 404 на каждый метод.
    """
    token = token_file.read_text("utf-8").strip()
    if not token:
        raise ValueError(f"файл токена пуст: {token_file}")
    return token


def _parse(response: httpx.Response, method: str) -> Any:
    """Разобрать ответ платформы по её контракту. Единственное место разбора.

    Порядок проверок — от менее осведомлённого к более: сначала «сервер сломан»
    (5xx), потом «это вообще не Bot API» (не JSON), и только потом ``ok``. Иначе
    HTML-страница фильтрации с кодом 200 попала бы в ветку ``ok is not True`` и
    была бы записана как отказ ПЛАТФОРМЫ, которого не было.
    """
    if response.status_code >= 500:
        raise TelegramUnreachable(
            f"Telegram не ответил по существу: {method} → {response.status_code}",
            error_code=response.status_code,
        )
    try:
        payload = response.json()
    except ValueError as broken:
        raise TelegramUnreachable(
            f"ответ на {method} не разбирается как Bot API: код {response.status_code}, "
            f"{type(broken).__name__}",
            error_code=response.status_code,
        ) from broken
    if not isinstance(payload, dict):
        raise TelegramUnreachable(
            f"ответ на {method} не разбирается как Bot API: код {response.status_code}",
            error_code=response.status_code,
        )
    if payload.get("ok") is True:
        return payload.get("result")

    parameters = payload.get("parameters")
    pause = parameters.get("retry_after") if isinstance(parameters, dict) else None
    code = payload.get("error_code")
    raise TelegramRejected(
        f"Telegram отверг {method}: {code} {payload.get('description')}",
        error_code=code if isinstance(code, int) else None,
        retry_after=pause if isinstance(pause, int) else None,
    )


class TelegramClient:
    """Канал к Bot API одного тенанта. Живёт внутри ``async with``.

    **Наружу отдаётся только контекст-менеджер** — форма перенесена из
    ``worker_client`` и ``imap_client``, и оба её свойства здесь несущие:
    публичного «дай мне соединение» не существует, а сам ``httpx.AsyncClient``
    лежит в приватном ``__``-атрибуте. ``channel._http`` подобрать легко,
    ``channel._TelegramClient__http`` уже нужно написать намеренно, и такое
    место видно на ревью.

    Транспорт принимается аргументом — это единственный шов, объявленный ради
    узлов: подменяется слой НИЖЕ адреса, поэтому подменить сам адрес (то есть
    отправить переписку клиентов в другое место, поправив одну строку) швом
    нельзя.
    """

    def __init__(self, token_file: Path, *, transport: httpx.AsyncBaseTransport | None = None):
        self.__token = _read_token(token_file)
        self.__transport = transport
        self.__http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> TelegramClient:
        self.__http = httpx.AsyncClient(
            base_url=f"{API_ROOT}/bot{self.__token}/",
            transport=self.__transport,
            timeout=httpx.Timeout(CALL_TIMEOUT, connect=CONNECT_TIMEOUT),
        )
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        failure: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        http, self.__http = self.__http, None
        if http is not None:
            await http.aclose()

    async def _call(self, method: str, payload: Mapping[str, Any], *, read: float) -> Any:
        """Один запрос к платформе. Единственное место, где канал уходит в сеть.

        ``POST`` для всех методов — платформа принимает и ``GET``, но у ``GET``
        аргументы уезжают в строку запроса, а строка запроса попадает в логи
        промежуточных узлов вместе с текстом сообщения клиента.
        """
        http = self.__http
        if http is None:
            raise RuntimeError(_OUTSIDE_CONTEXT)
        try:
            response = await http.post(
                method,
                json=dict(payload),
                timeout=httpx.Timeout(read, connect=CONNECT_TIMEOUT),
            )
        except httpx.HTTPError as broken:
            # В тексте — только имя класса: сообщения сетевых ошибок несут
            # адреса, а адрес здесь содержит токен.
            log.warning("telegram.unreachable", method=method, error=type(broken).__name__)
            raise TelegramUnreachable(
                f"Telegram недоступен на {method}: {type(broken).__name__}"
            ) from broken
        return _parse(response, method)

    async def get_me(self) -> dict[str, Any]:
        """Кто мы для платформы. Проверка живости канала и пригодности токена."""
        result = await self._call("getMe", {}, read=CALL_TIMEOUT)
        return result if isinstance(result, dict) else {}

    async def get_updates(
        self, *, offset: int | None = None, timeout: int = GET_UPDATES_SERVER_TIMEOUT
    ) -> list[dict[str, Any]]:
        """Забрать входящие. Long polling: ждём столько, сколько попросили платформу, плюс запас.

        ``offset`` — курсор: платформа считает подтверждёнными все обновления до
        него. Курсор живёт в БД и продвигается ПОСЛЕ фиксации входящего, иначе
        падение между забором и записью теряет сообщение безвозвратно —
        входящие хранятся на стороне платформы не дольше 24 часов.
        """
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", payload, read=timeout + GET_UPDATES_READ_MARGIN)
        if not isinstance(result, list):
            raise TelegramUnreachable("ответ на getUpdates не является списком обновлений")
        return [update for update in result if isinstance(update, dict)]

    async def send_message(self, *, chat_id: int, text: str) -> dict[str, Any]:
        """Ответить в СУЩЕСТВУЮЩИЙ чат. Другого адреса у канала нет.

        ``chat_id`` целый намеренно: строкой платформа приняла бы
        ``@username``, а бот не может написать первым (Ловушка 1
        исследования) — то есть такой адрес заведомо не работает, и тип
        закрывает эту дорогу до первого вызова.
        """
        result = await self._call(
            "sendMessage", {"chat_id": chat_id, "text": text}, read=CALL_TIMEOUT
        )
        return result if isinstance(result, dict) else {}

    async def assert_no_webhook(self) -> None:
        """Убедиться, что вебхук не установлен. Ранняя диагностика, не украшение.

        ``getUpdates`` и вебхук взаимоисключающи на стороне платформы: при
        установленном вебхуке опрос возвращает ошибку, и симптом «канал молчит»
        был бы необъясним. Это же и рубеж: установленный вебхук — чужой путь
        входящих в контур (T-07-02-02).

        Адрес чужого вебхука в текст отказа не попадает намеренно: он уезжает
        в лог, а знать его читателям лога незачем.
        """
        info = await self._call("getWebhookInfo", {}, read=CALL_TIMEOUT)
        installed = info.get("url") if isinstance(info, dict) else None
        if installed:
            raise TelegramRejected(
                "у бота установлен вебхук: getUpdates при нём не работает. "
                "Снять вебхук у владельца бота — канал принимает только опросом"
            )
