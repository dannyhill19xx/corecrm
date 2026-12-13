"""Тонкий клиент Bot API: четыре метода, два различимых отказа, ноль утечек токена.

**Сети здесь нет ни в одном узле, и это не удобство.** Транспорт подменён
``httpx.MockTransport``: узел, который иногда ходит в интернет, — это узел,
который иногда красный не по делу, и его перестают читать. Достижимость
платформы — предмет ОТДЕЛЬНОГО замера
(``tests/integration/test_telegram_reachability.py``), и смешивать два вопроса
в одном узле нельзя: первый спрашивает «что клиент делает из ответа», второй —
«отвечает ли платформа».

**Четыре узла утверждают о клиенте РАЗБОРОМ, а не текстом файла** (урок фазы 6:
гейт, краснеющий на собственном объяснении, живёт недолго — его сужают, потом
выключают). Поэтому докстрока этого модуля свободно называет и ``setWebhook``,
и ``sleep``, и ``self.__token``: узлы ниже смотрят в разобранное дерево кода, а
не грепают буквы.
"""

from __future__ import annotations

import ast
import inspect
import re
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from corecrm.adapters import telegram_client as tg
from corecrm.adapters.telegram_client import (
    API_METHODS,
    GET_UPDATES_READ_MARGIN,
    GET_UPDATES_SERVER_TIMEOUT,
    TelegramClient,
    TelegramRejected,
    TelegramUnreachable,
)

SOURCE = Path(inspect.getfile(tg))
TREE = ast.parse(SOURCE.read_text("utf-8"))

#: Токен-канарейка. Форма настоящая (``<id>:<секрет>``), значение — заведомо
#: узнаваемое: узлы ищут именно ЭТУ строку в текстах отказов.
TOKEN = "8123456789:AA-secret-do-not-leak"

#: Имена, держащие СЕКРЕТ либо АДРЕС. Ни одно не имеет права попасть ни в текст
#: исключения, ни в аргумент журнала: и то и другое уезжает в лог, а лог читают
#: не только те, кому положено знать токен бота (T-07-02-01).
#:
#: Список точный, а не по подстроке, и это несущее решение: ``token_file`` —
#: это ПУТЬ, он в отказе законен и полезен (``07-01`` сделал секрет путём именно
#: затем, чтобы путь можно было называть вслух). Гейт по подстроке ``token``
#: запретил бы полезное вместе с опасным и был бы выключен первым же, кому он
#: помешал.
FORBIDDEN_IN_MESSAGES = frozenset(
    {"token", "_TelegramClient__token", "base_url", "url", "API_ROOT"}
)

#: Методы Bot API, которых в этом клиенте быть не должно. ``setWebhook`` —
#: потому что вебхук требует входящего соединения в контур (T-07-02-04);
#: остальные — потому что клиент тонкий и растёт только по плану.
FORBIDDEN_API_METHODS = ("setWebhook", "deleteWebhook", "logOut", "close")

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    """Токен ФАЙЛОМ, а не значением: история оболочки и список процессов."""
    path = tmp_path / "telegram.token"
    path.write_bytes((TOKEN + "\n").encode("utf-8"))
    return path


def responder(response: httpx.Response) -> tuple[Handler, list[httpx.Request]]:
    """Транспорт, отвечающий одним и тем же и запоминающий обращения."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response

    return handler, seen


def client(token_file: Path, handler: Handler) -> TelegramClient:
    return TelegramClient(token_file, transport=httpx.MockTransport(handler))


def identifiers(node: ast.AST) -> set[str]:
    """Все имена и атрибуты, упомянутые в поддереве."""
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


# ---------------------------------------------------------------------------
# Форма канала: ровно четыре метода и ни одного адреса, которого платформа
# не принимает
# ---------------------------------------------------------------------------


def test_the_client_carries_exactly_four_methods() -> None:
    """Четыре метода — закрытый список, пятый обязан краснеть.

    Клиент тонкий не из аскезы: каждый лишний метод Bot API — это ещё один
    способ канала повести себя не так, как описано в спецификации экрана, и
    ещё одна поверхность, за которой некому следить.
    """
    methods = sorted(
        name
        for name, value in vars(TelegramClient).items()
        if not name.startswith("_") and callable(value)
    )
    assert methods == ["assert_no_webhook", "get_me", "get_updates", "send_message"], (
        f"состав методов канала изменился: {methods}"
    )


def test_the_declared_api_methods_are_the_four_read_only_ones() -> None:
    """Список методов платформы объявлен значением и закрыт."""
    assert API_METHODS == frozenset({"getMe", "getUpdates", "sendMessage", "getWebhookInfo"})


def test_no_forbidden_api_method_is_ever_called() -> None:
    """``setWebhook`` не вызывается — утверждение о РАЗОБРАННОМ коде.

    Докстрока модуля называет ``setWebhook`` прямым текстом; узел от этого
    зелен, потому что смотрит только на строковые аргументы вызовов. Гейт,
    краснеющий от объяснения запрета, уже дважды выключался в фазе 6.
    """
    called: set[str] = set()
    for node in ast.walk(TREE):
        if isinstance(node, ast.Call):
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
            called |= {
                argument.value
                for argument in arguments
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str)
            }
    leaked = sorted(called & set(FORBIDDEN_API_METHODS))
    assert leaked == [], f"клиент вызывает запрещённые методы платформы: {leaked}"


def test_no_signature_takes_a_username_or_a_phone() -> None:
    """Ловушка 1 исследования: адрес ответа — существующий чат, и только он.

    «Bots can't start conversations with users» — дословно из
    ``core.telegram.org/bots``. Аргумент вида ``to_username`` или ``phone``
    означает, что модель канала неверна, и обнаружить это на ревью дороже, чем
    здесь. ``chat_id`` типизирован ``int`` тем же доводом: ``@username``
    строкой платформа приняла бы, а продукту он не нужен и не достижим.

    **Перебираются ВСЕ публичные методы, а не объявленные четыре**, и это
    правка по находке пробы срывом: с прежним списком пятый метод с аргументом
    ``to_username`` проходил здесь зелёным (краснел только счёт методов). Узел,
    смотрящий в свой список вместо живого класса, — это случай 4 каталога фазы 6:
    дом, который проба снимает, узел не читает.
    """
    public = [
        name
        for name, value in vars(TelegramClient).items()
        if not name.startswith("_") and callable(value)
    ]
    assert public, "у канала не осталось публичных методов — узел проверяет пустоту"
    for name in public:
        signature = inspect.signature(getattr(TelegramClient, name))
        for parameter in signature.parameters.values():
            assert not re.search(r"username|phone|login|email", parameter.name), (
                f"{name}({parameter.name}): канал не умеет писать первым — "
                "модель канала неверна (Ловушка 1)"
            )
    assert inspect.signature(TelegramClient.send_message).parameters["chat_id"].annotation == "int"


# ---------------------------------------------------------------------------
# Разбор ответа платформы: успех, отказ, троттлинг, транспорт
# ---------------------------------------------------------------------------


async def test_ok_true_returns_the_result(token_file: Path) -> None:
    handler, seen = responder(
        httpx.Response(200, json={"ok": True, "result": {"id": 42, "is_bot": True}})
    )
    async with client(token_file, handler) as channel:
        assert await channel.get_me() == {"id": 42, "is_bot": True}
    assert [request.url.path for request in seen] == [f"/bot{TOKEN}/getMe"]


async def test_ok_false_is_a_platform_rejection(token_file: Path) -> None:
    """``ok:false`` — платформа ОТВЕТИЛА и отвергла.

    Очередь скажет об этом иначе, чем о молчании канала:
    ``platform_rejected`` против ``channel_unreachable`` (``07-UI-SPEC``,
    § Экран 24).
    """
    handler, _ = responder(
        httpx.Response(
            400,
            json={"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
        )
    )
    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramRejected) as failure:
            await channel.send_message(chat_id=777, text="привет")
    assert failure.value.error_code == 400
    assert "chat not found" in str(failure.value)
    assert failure.value.retry_after is None


async def test_the_throttle_carries_retry_after_and_the_client_never_waits(
    token_file: Path,
) -> None:
    """429 приезжает ЗНАЧЕНИЕМ поля, а не сном внутри клиента.

    Лимит платформы держит ОЧЕРЕДЬ тенанта (локед-решение фазы), а не цикл
    отправки: клиент, уснувший на ``retry_after``, держал бы вызывающего и
    превратил бы троттлинг одного чата в остановку всего канала (T-07-02-03).
    """
    handler, _ = responder(
        httpx.Response(
            429,
            json={
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests: retry after 42",
                "parameters": {"retry_after": 42},
            },
        )
    )
    started = time.monotonic()
    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramRejected) as failure:
            await channel.send_message(chat_id=777, text="привет")
    assert failure.value.retry_after == 42
    assert time.monotonic() - started < 1.0, "клиент спал внутри вызова"


async def test_a_transport_failure_is_unreachable(token_file: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramUnreachable) as failure:
            await channel.get_me()
    assert failure.value.retry_after is None


async def test_a_server_error_is_unreachable(token_file: Path) -> None:
    """5xx — не отказ платформы, а её недоступность: ответа по контракту нет."""
    handler, _ = responder(httpx.Response(502, text="<html>bad gateway</html>"))
    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramUnreachable):
            await channel.get_me()


async def test_a_body_that_is_not_json_is_unreachable(token_file: Path) -> None:
    """Страница-заглушка провайдера с кодом 200 — это НЕ успех.

    Ровно так выглядит фильтрация на пути: код 200, тело — HTML. Разбор по
    контракту платформы такого ответа не даёт, и молча вернуть ``None`` значило
    бы сообщить каналу, что всё в порядке.
    """
    handler, _ = responder(httpx.Response(200, text="<html>Доступ ограничен</html>"))
    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramUnreachable):
            await channel.get_me()


def test_the_two_failures_are_distinguishable() -> None:
    """Два исхода, а не один: очередь превращает их в два разных текста провала."""
    assert not issubclass(TelegramRejected, TelegramUnreachable)
    assert not issubclass(TelegramUnreachable, TelegramRejected)


# ---------------------------------------------------------------------------
# Токен: приходит файлом, не течёт никуда
# ---------------------------------------------------------------------------


async def test_the_token_comes_from_the_file_and_is_stripped(tmp_path: Path) -> None:
    r"""Перевод строки в конце файла — норма редактора, а не часть токена.

    Файл, записанный на Windows, приезжает с ``\r\n``; токен с хвостом даёт
    401 и симптом «канал не работает, хотя токен верный».
    """
    path = tmp_path / "telegram.token"
    path.write_bytes((TOKEN + "\r\n").encode("utf-8"))
    handler, seen = responder(httpx.Response(200, json={"ok": True, "result": {}}))
    async with client(path, handler) as channel:
        await channel.get_me()
    assert seen[0].url.path == f"/bot{TOKEN}/getMe"


async def test_the_token_never_reaches_the_text_of_a_failure(token_file: Path) -> None:
    """Ни один из четырёх отказов не несёт токена — ни в тексте, ни в цепочке причин."""

    def refusing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "error_code": 400, "description": "no"})

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    def blocked(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>Доступ ограничен</html>")

    def dead(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    for handler in (refusing, broken, blocked, dead):
        async with client(token_file, handler) as channel:
            with pytest.raises((TelegramRejected, TelegramUnreachable)) as failure:
                await channel.get_me()
        printed = "".join(
            traceback.format_exception(
                type(failure.value), failure.value, failure.value.__traceback__
            )
        )
        assert TOKEN not in printed, "токен уехал в текст отказа — а отказ уезжает в лог"


def test_no_raise_carries_the_token_or_the_address() -> None:
    """Утверждение РАЗБОРОМ: ни один ``raise`` не упоминает секрет и адрес.

    Проба срывом: подсадить ``self.__token`` или ``response.request.url`` в
    текст любого исключения — узел краснеет. Именно так утечка и происходит на
    практике: не намеренно, а «чтобы понятнее было, куда мы ходили».
    """
    for node in ast.walk(TREE):
        if isinstance(node, ast.Raise) and node.exc is not None:
            leaked = sorted(identifiers(node.exc) & FORBIDDEN_IN_MESSAGES)
            assert leaked == [], f"текст исключения несёт секрет или адрес: {leaked}"


def test_no_log_call_carries_the_token_or_the_address() -> None:
    """То же для журнала: у лога больше читателей, чем у исключения."""
    levels = {"debug", "info", "warning", "error", "exception", "critical"}
    for node in ast.walk(TREE):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr not in levels:
                continue
            arguments: list[ast.AST] = [*node.args, *(kw.value for kw in node.keywords)]
            leaked: set[str] = set()
            for argument in arguments:
                leaked |= identifiers(argument) & FORBIDDEN_IN_MESSAGES
            assert sorted(leaked) == [], f"в журнал уезжает секрет или адрес: {sorted(leaked)}"


def test_the_client_never_sleeps() -> None:
    """Ни одного вызова ``sleep`` — тоже разбором, а не грепом по файлу.

    Докстрока клиента объясняет, ПОЧЕМУ он не спит, и слово ``sleep`` в ней
    есть. Узел смотрит на вызовы.
    """
    sleeping = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep")
            or (isinstance(node.func, ast.Name) and node.func.id == "sleep")
        )
    ]
    assert sleeping == [], "клиент спит внутри вызова — лимит держит очередь, а не клиент"


# ---------------------------------------------------------------------------
# Long polling и вебхук
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("server_timeout", [1, GET_UPDATES_SERVER_TIMEOUT, 50])
async def test_long_polling_waits_longer_than_the_platform_is_asked_to(
    token_file: Path, server_timeout: int
) -> None:
    """Клиентский таймаут БОЛЬШЕ серверного — при любом аргументе.

    Иначе клиент рвёт соединение раньше, чем платформа отвечает, и получается
    тихий цикл пустых опросов: канал «работает», входящих нет.
    """
    handler, seen = responder(httpx.Response(200, json={"ok": True, "result": []}))
    async with client(token_file, handler) as channel:
        assert await channel.get_updates(offset=17, timeout=server_timeout) == []
    request = seen[0]
    body = request.read().decode("utf-8")
    assert f'"timeout": {server_timeout}' in body or f'"timeout":{server_timeout}' in body
    assert '"offset": 17' in body or '"offset":17' in body
    read = request.extensions["timeout"]["read"]
    assert read > server_timeout, f"клиент ждёт {read} с, а платформу просит ждать {server_timeout}"
    assert read == server_timeout + GET_UPDATES_READ_MARGIN


async def test_the_webhook_check_fails_when_a_webhook_is_set(token_file: Path) -> None:
    """Вебхук и ``getUpdates`` взаимоисключающи на стороне платформы.

    Без этой проверки симптом был бы «канал молчит» — без единого указания на
    причину. Плюс рубеж: установленный вебхук — это чужой путь входящих в
    контур (T-07-02-02).
    """
    handler, _ = responder(
        httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"url": "https://evil.example/hook", "pending_update_count": 3},
            },
        )
    )
    async with client(token_file, handler) as channel:
        with pytest.raises(TelegramRejected) as failure:
            await channel.assert_no_webhook()
    assert "evil.example" not in str(failure.value)


async def test_the_webhook_check_passes_when_there_is_none(token_file: Path) -> None:
    """Вторая половина той же пробы: законное состояние обязано ПРОХОДИТЬ.

    Односторонний узел («запрещённое краснеет») зелен и у сторожа, который
    краснеет всегда, — находка ``06-16``.
    """
    handler, _ = responder(httpx.Response(200, json={"ok": True, "result": {"url": ""}}))
    async with client(token_file, handler) as channel:
        await channel.assert_no_webhook()


async def test_the_channel_refuses_to_work_outside_its_context(token_file: Path) -> None:
    """Соединение живёт в контекст-менеджере, и взять его наружу нечем."""
    channel = TelegramClient(
        token_file, transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )
    with pytest.raises(RuntimeError):
        await channel.get_me()
