"""CHAN-08: один цикл событий ARI, команды тем же сокетом, пароль не в логе.

**Предмет узлов — АДАПТЕР, а не АТС.** Живого Asterisk в контуре НЕТ и по
``CLAUDE.md`` быть не может: фикстуры сняты с исходников читаемой версии
(``D-09-06``), а сервер, к которому ходит клиент, поднимается ЗДЕСЬ ЖЕ, в
процессе прогона (``websockets`` умеет и сервер — это тот же пакет, что уже
объявлен зависимостью планом ``09-07``). Что это доказывает и чего НЕ
доказывает, сказано прямо:

* доказывает — что клиент разбирает кадры объявленной формы, связывает запрос с
  ответом по ``request_id``, отбрасывает шум и не кладёт пароль в журнал;
* НЕ доказывает — ни версию Asterisk у заказчика, ни поддержку
  REST-over-WebSocket на ней, ни порядок событий в реальном звонке. Первые две
  проверки — часть ПОСТАВКИ (докстрока ``adapters/ari_client.py``), третья —
  долг ``D-09-06``, который снимается первым контуром с живой АТС.

Узлы, которым нужна живая АТС, ПРОПУСКАЮТСЯ с названной причиной
(:data:`LIVE_PBX_ABSENT`) — образец ``worker/tests/test_parse_branch.py``
``TESSERACT_ABSENT`` дословно: строка детерминированная и объявлена ОДИН раз,
потому что пропуск, чья причина собирается по месту, нельзя ни сверить точным
равенством, ни найти в журнале прогона.

ПАРОЛЬ: ДВЕ ФОРМЫ ПРОВЕРКИ, И НИ ОДНА НЕ ПОКРЫВАЕТ ДРУГУЮ
---------------------------------------------------------

Официальный образец ``ast_ari_websocket.py`` логирует URI ЦЕЛИКОМ, а в URI
лежит ``api_key=user:password``. Это ``T-09-07-01``, и он закрывается двумя
разными способами:

* **разбором кода** (:mod:`ast`) — ни один вызов журнала и ни один ``raise`` не
  несёт ни пароля, ни полного адреса. Так же и по той же причине устроен
  ``tests/unit/test_telegram_client.py``;
* **прогоном** — записи журнала, собранные во время настоящего цикла событий,
  не содержат подстроки пароля.

Разбор кода не увидит утечки через переменную, прогон не увидит ветки, которая
на этих данных не исполнилась.
"""

from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.adapters.ari_client import (
    ARI_EVENTS_PATH,
    HANDLED_EVENT_TYPES,
    RECONNECT_ATTEMPTS,
    RECONNECT_PAUSE_SECONDS,
    REST_REQUEST_TYPE,
    REST_RESPONSE_TYPE,
    AriClient,
    AriCredentials,
    AriRejected,
    AriUnreachable,
)
from corecrm.app.telephony.ingest import LINKEDID_VAR, NOISY_EVENT_TYPE

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/integration``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
FIXTURES: Final[Path] = BACKEND_ROOT / "tests" / "fixtures" / "ari_events"
SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "adapters" / "ari_client.py"
TREE: Final[ast.Module] = ast.parse(SOURCE.read_text("utf-8"))

#: Причина пропуска узлов, которым нужна живая АТС. Строка детерминированная и
#: объявлена ОДИН раз — образец ``TESSERACT_ABSENT``.
LIVE_PBX_ABSENT: Final = (
    "живой Asterisk в контуре отсутствует, и это объявленная граница фазы "
    "(D-09-06): фикстуры сняты с исходников, а не с работающей АТС. Узел "
    "исполним только на контуре заказчика — подтверждение поддержки "
    "REST-over-WebSocket входит в поставку, а не в фазу"
)

#: Пароль обстановки. Значение НАРОЧНО ни на что не похоже: подстрока, которую
#: узел ищет в журнале, обязана быть невозможной случайно.
PASSWORD: Final = "zqx-7413-pbx-secret"
USERNAME: Final = "corecrm-ari"
APP_NAME: Final = "corecrm-telephony"


@pytest.fixture
def password_file(tmp_path: Path) -> Path:
    """Пароль ФАЙЛОМ, а не значением окружения — форма ``telegram_token``.

    Значение, приехавшее аргументом командной строки или переменной окружения,
    оседает в истории оболочки и в списке процессов. ``.env`` в git исключён
    каноном 10 §3.
    """
    target = tmp_path / "ari_password"
    target.write_text(f"{PASSWORD}\n", encoding="utf-8")
    return target


@pytest.fixture
def credentials(password_file: Path) -> AriCredentials:
    return AriCredentials(
        host="127.0.0.1",
        port=8088,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )


class Recorder:
    """Журнал, собранный записями. Заменяет ``log`` модуля на время узла.

    ``structlog`` в этом дереве настроен с ``cache_logger_on_first_use``, то
    есть ``capture_logs`` не перехватил бы логгер, связанный при импорте. Запись
    двойником проверяет ровно то же и не зависит от порядка импортов.
    """

    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.records.append((event, fields))

    debug = info = warning = error = _record

    def rendered(self) -> str:
        return json.dumps(self.records, ensure_ascii=False, default=repr)


def leaks_of(records: str, secret: str) -> list[str]:
    """Правило узла пароля — функцией, чтобы канарейка срывала его ДАННЫМИ."""
    return [] if secret not in records else [f"пароль найден в записях журнала: {secret!r}"]


def event(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def every_fixture() -> list[str]:
    return sorted(path.stem for path in FIXTURES.glob("*.json"))


# ---------------------------------------------------------------------------
# 1. Диспетчер: что берётся, что отбрасывается, и чем одно отличается от другого
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", every_fixture())
async def test_every_fixture_of_the_set_passes_through_the_dispatcher(
    credentials: AriCredentials, name: str
) -> None:
    """Каждая фикстура набора разбирается циклом и НЕ роняет его.

    Параметризация идёт по КАТАЛОГУ, а не по списку имён: набор растёт планами
    фазы, и список, набранный руками, замолчал бы про одиннадцатую фикстуру,
    оставаясь зелёным.
    """
    seen: list[dict[str, Any]] = []
    client = AriClient(credentials, on_event=lambda payload: seen.append(payload))
    await client.dispatch(json.dumps(event(name)))
    # Утверждение слабое НАМЕРЕННО: предмет этого узла — «цикл не падает ни на
    # одной из фикстур». Что именно берётся, а что отбрасывается, утверждают
    # два следующих узла ПОРОЗНЬ.
    assert isinstance(seen, list)


async def test_the_noisy_event_is_dropped_and_never_reaches_the_receiver(
    credentials: AriCredentials,
) -> None:
    """``ChannelVarset`` отбрасывается ПЕРВОЙ строкой своего обработчика.

    Событие приходит на каждую установку переменной канала, в том числе на
    ``MIXMONITOR_FILENAME``, и несёт ПОЛНЫЙ снапшот — то есть выглядит ровно как
    событие, на котором можно завести звонок. Приёмник, не отбросивший его, завёл
    бы строку истории на факт записи файла, ПЕРЕХВАТИВ ключ настоящего разговора.
    """
    noisy = event("channel_varset_noise")
    assert noisy["type"] == NOISY_EVENT_TYPE, noisy["type"]
    seen: list[dict[str, Any]] = []
    client = AriClient(credentials, on_event=lambda payload: seen.append(payload))
    await client.dispatch(json.dumps(noisy))
    assert seen == [], "шумное событие доехало до приёмника"


async def test_an_unknown_event_type_is_dropped_into_the_log_and_does_not_raise(
    credentials: AriCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Неизвестный тип — отброс со строкой журнала, а не отказ.

    Asterisk прибавляет канальные типы с версиями. Цикл, падающий на
    неизвестном типе, остановил бы КАНАЛ на первом же обновлении АТС у
    заказчика, и выглядело бы это как «телефония перестала работать».
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)
    seen: list[dict[str, Any]] = []
    client = AriClient(credentials, on_event=lambda payload: seen.append(payload))
    await client.dispatch(json.dumps({"type": "ChannelHold", "application": APP_NAME}))
    assert seen == [], "неизвестный тип доехал до приёмника"
    assert any(
        "ChannelHold" in json.dumps(fields, default=repr) for _, fields in recorder.records
    ), f"отброс молчалив — в журнале нет ни одной записи про тип: {recorder.records}"


def test_the_handled_types_are_declared_as_a_set_and_not_guessed() -> None:
    """Состав взятых типов объявлен, а не выводится из наличия ``channel``.

    «Берём всё, у чего есть снапшот» завело бы строку звонка на ``ChannelHold``
    и ``ChannelDtmfReceived`` — оба несут полный снапшот канала.
    """
    assert HANDLED_EVENT_TYPES, "множество взятых типов пусто — цикл не берёт ничего"
    assert NOISY_EVENT_TYPE not in HANDLED_EVENT_TYPES, (
        "шумный тип объявлен взятым: отбрасывать его первой строкой и брать "
        "множеством — взаимоисключающие утверждения"
    )
    for handled in HANDLED_EVENT_TYPES:
        assert hasattr(AriClient, f"handle_{handled.lower()}"), (
            f"тип {handled} объявлен взятым, а обработчика handle_{handled.lower()} нет: "
            f"диспетчер ищет метод ПО ИМЕНИ, и такой тип отбросится молча"
        )


# ---------------------------------------------------------------------------
# 2. REST-over-WebSocket: команда идёт тем же сокетом
# ---------------------------------------------------------------------------


async def _serve(handler: Callable[[Any], Any]) -> AsyncIterator[int]:
    """Поднять сервер WebSocket в процессе прогона и отдать его порт."""
    from websockets.asyncio.server import serve

    async with serve(handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield int(port)


@pytest.fixture
async def rest_echo_port() -> AsyncIterator[int]:
    """Сервер, отвечающий на ``RESTRequest`` кадром ``RESTResponse``.

    Ответ несёт ТОТ ЖЕ ``request_id``: именно по нему клиент связывает ответ с
    запросом, и без связывания два одновременных запроса получили бы ответы
    друг друга — дефект, который не падает и виден только числами.
    """

    async def handler(connection: Any) -> None:
        async for raw in connection:
            message = json.loads(raw)
            if message.get("type") != REST_REQUEST_TYPE:
                continue
            await connection.send(
                json.dumps(
                    {
                        "type": REST_RESPONSE_TYPE,
                        "request_id": message["request_id"],
                        "status_code": 200,
                        "reason_phrase": "OK",
                        "message_body": json.dumps({"value": message["uri"]}),
                    }
                )
            )

    async for port in _serve(handler):
        yield port


async def test_a_rest_request_is_settled_by_its_response_over_the_same_socket(
    password_file: Path, rest_echo_port: int
) -> None:
    """Команда АТС — кадр того же сокета; пятого HTTP-клиента канал не заводит."""
    credentials = AriCredentials(
        host="127.0.0.1",
        port=rest_echo_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )
    client = AriClient(credentials)
    async with client.connected():
        answer = await client.request("GET", "channels/1773572651.4417/variable")
    assert answer == {"value": "channels/1773572651.4417/variable"}, answer


async def test_the_channel_subscription_is_one_rest_frame_of_the_same_socket(
    password_file: Path, rest_echo_port: int
) -> None:
    """``D-12.1-23``: подписка на канал — ОДИН кадр ``RESTRequest`` того же сокета.

    С подпиской ``subscribeAll=false`` приложение не видит ``ChannelDestroyed`` канала, трубку
    которого положили в Stasis (спайк ``12.1-11``, 6 звонков из 6). Явная подписка
    ``POST applications/{app}/subscription?eventSource=channel:{id}`` после ``StasisStart`` его
    возвращает (через 4 мс после ``StasisEnd``). Цена — +1 запрос на звонок.
    """
    credentials = AriCredentials(
        host="127.0.0.1",
        port=rest_echo_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )
    client = AriClient(credentials)
    async with client.connected():
        answer = await client.subscribe_channel("1773572651.4417")
    assert answer == {
        "value": f"applications/{APP_NAME}/subscription?eventSource=channel:1773572651.4417"
    }, answer


async def test_two_requests_in_flight_do_not_swap_their_answers(
    password_file: Path, rest_echo_port: int
) -> None:
    """Связывание идёт по ``request_id``, и это проверяется ЧИСЛАМИ.

    Порядок ответов АТС не гарантирован ничем. Клиент, раздающий ответы по
    порядку прихода, на одном запросе неотличим от правильного.
    """
    credentials = AriCredentials(
        host="127.0.0.1",
        port=rest_echo_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )
    client = AriClient(credentials)
    async with client.connected():
        first, second = await asyncio.gather(
            client.request("GET", "channels/aaa/variable"),
            client.request("GET", "channels/bbb/variable"),
        )
    assert first == {"value": "channels/aaa/variable"}, first
    assert second == {"value": "channels/bbb/variable"}, second


@pytest.fixture
async def rest_refusing_port() -> AsyncIterator[int]:
    """Сервер, отвечающий отказом: 404 на любой запрос."""

    async def handler(connection: Any) -> None:
        async for raw in connection:
            message = json.loads(raw)
            if message.get("type") != REST_REQUEST_TYPE:
                continue
            await connection.send(
                json.dumps(
                    {
                        "type": REST_RESPONSE_TYPE,
                        "request_id": message["request_id"],
                        "status_code": 404,
                        "reason_phrase": "Channel not found",
                    }
                )
            )

    async for port in _serve(handler):
        yield port


async def test_a_rest_refusal_is_a_named_failure_and_not_an_empty_answer(
    password_file: Path, rest_refusing_port: int
) -> None:
    """АТС ОТВЕТИЛА и отвергла — отдельный тип, как ``TelegramRejected``.

    Пустой ответ на отказ сделал бы «канала нет» неотличимым от «переменная
    пуста», а это два разных действия того, кто читает журнал.
    """
    credentials = AriCredentials(
        host="127.0.0.1",
        port=rest_refusing_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )
    client = AriClient(credentials)
    async with client.connected():
        with pytest.raises(AriRejected) as refusal:
            await client.request("GET", "channels/missing/variable")
    assert "404" in str(refusal.value), str(refusal.value)


# ---------------------------------------------------------------------------
# 3. `linkedid`: основной путь и ОБЪЯВЛЕННЫЙ запасной
# ---------------------------------------------------------------------------


async def test_the_linkedid_comes_from_channelvars_without_a_single_round_trip(
    credentials: AriCredentials,
) -> None:
    """Путь (1): значение приезжает в снапшоте, и запроса не случается."""
    asked: list[str] = []
    client = AriClient(credentials)
    client.request = _refuse_to_ask(asked)  # type: ignore[method-assign]
    found = await client.linkedid_of(event("stasis_start_leg_a"))
    assert found == "1773572651.4417", found
    assert asked == [], f"запрос случился там, где значение уже было: {asked}"


def _refuse_to_ask(asked: list[str]) -> Callable[..., Any]:
    async def _request(method: str, uri: str) -> Any:
        asked.append(f"{method} {uri}")
        return {"value": "1773577208.5031"}

    return _request


async def test_the_linkedid_fallback_costs_one_round_trip_and_says_so(
    credentials: AriCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Путь (2): ``channelvars`` не настроены — спрашиваем тем же сокетом.

    **Запасной путь ОБЪЯВЛЕН, а не молчалив.** Он добавляет round-trip на каждый
    звонок, и цена, не попавшая в журнал, обнаруживается только счётом пакетов
    у заказчика. Фикстура ``stasis_start_without_channelvars`` заведена планом
    ``09-02`` именно под этот случай: он самый вероятный из трёх границ
    ``D-09-06``.
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)
    asked: list[str] = []
    client = AriClient(credentials)
    client.request = _refuse_to_ask(asked)  # type: ignore[method-assign]

    found = await client.linkedid_of(event("stasis_start_without_channelvars"))

    assert found == "1773577208.5031", found
    assert len(asked) == 1, f"round-trip обязан быть ровно один: {asked}"
    assert LINKEDID_VAR in asked[0], asked[0]
    rendered = recorder.rendered()
    assert "linkedid" in rendered, f"цена запасного пути не названа в журнале: {rendered}"


# ---------------------------------------------------------------------------
# 4. Пароль: разбором кода и прогоном, плюс проба срывом
# ---------------------------------------------------------------------------


async def test_the_password_never_reaches_a_log_record(
    credentials: AriCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``T-09-07-01``: официальный образец логирует URI, а в нём ``api_key``.

    Логируются хост, порт и имя приложения — то, чем отладка у заказчика
    пользуется, и ровно то, чего достаточно.
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)
    client = AriClient(credentials)
    client.announce()
    await client.dispatch(json.dumps(event("stasis_start_leg_a")))
    await client.dispatch(json.dumps({"type": "ChannelHold"}))

    rendered = recorder.rendered()
    assert leaks_of(rendered, PASSWORD) == [], rendered
    assert APP_NAME in rendered, f"имя приложения не логируется вовсе: {rendered}"
    assert "127.0.0.1" in rendered, f"хост не логируется вовсе: {rendered}"


def test_logging_the_whole_uri_reddens_the_password_node() -> None:
    """Проба срывом: тот самый вызов, который делает официальный образец.

    Срывается ДАННЫМИ, а не правкой модуля: проба, требующая правки исходника,
    не воспроизводится в прогоне и поэтому частью гейта не является.
    """
    as_the_sample_does = json.dumps(
        [
            [
                "ari.connect",
                {"uri": f"ws://127.0.0.1:8088{ARI_EVENTS_PATH}?api_key={USERNAME}:{PASSWORD}"},
            ]
        ],
        ensure_ascii=False,
    )
    assert leaks_of(as_the_sample_does, PASSWORD), "утечка пароля прошла мимо правила узла"


def test_no_log_call_and_no_raise_carries_the_password_or_the_full_uri() -> None:
    """Разбор кода: вторая форма того же запрета.

    Прогон не увидит ветки, которая на его данных не исполнилась. Имена
    ``password``, ``events_uri`` и ``api_key`` не имеют права попасть ни в вызов
    журнала, ни в текст отказа НИ НА ОДНОЙ ветке.
    """
    forbidden = {"password", "events_uri", "api_key", "_password"}
    guilty: list[str] = []
    for node in ast.walk(TREE):
        arguments: list[ast.AST] = []
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr not in {"debug", "info", "warning", "error", "exception"}:
                continue
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
        elif isinstance(node, ast.Raise) and node.exc is not None:
            arguments = [node.exc]
        else:
            continue
        for argument in arguments:
            names = {child.id for child in ast.walk(argument) if isinstance(child, ast.Name)} | {
                child.attr for child in ast.walk(argument) if isinstance(child, ast.Attribute)
            }
            leaked = sorted(names & forbidden)
            if leaked:
                guilty.append(f"строка {node.lineno}: {leaked}")
    assert guilty == [], f"пароль или полный адрес уезжают в журнал либо в отказ: {guilty}"


def test_the_module_imports_no_http_client() -> None:
    """Команды АТС идут тем же сокетом ⇒ клиент событий HTTP-клиента не заводит.

    Байты записи разговора — другое дело: сокетом АТС их не отдаёт (``406 Use HTTP
    GET``, спайк ``12.1-11``), и за ними ходит ОТДЕЛЬНЫЙ адаптер
    ``adapters/ari_http.py`` — шестой клиент ``httpx``, внесённый в оба узла-близнеца
    переписи (план ``12.1-14``). Здесь утверждается, что клиент СОБЫТИЙ остался без
    HTTP: команды по-прежнему едут кадром сокета.
    """
    roots: set[str] = set()
    for node in ast.walk(TREE):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".", 1)[0])
    assert "httpx" not in roots, "адаптер ARI завёл HTTP-клиент — REST-over-WS его отменяет"
    assert "requests" not in roots and "aiohttp" not in roots, sorted(roots)
    assert "websockets" in roots, "протокол не импортирован вовсе — читается не тот модуль"


# ---------------------------------------------------------------------------
# 5. Реконнект: число попыток и пауза — В ОДНОМ месте
# ---------------------------------------------------------------------------


async def test_the_reconnect_policy_is_one_number_read_by_the_node_not_a_second_copy(
    credentials: AriCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    """АТС перезапускают; клиент, умирающий на первом разрыве, — это «иногда не работает».

    Узел читает ТЕ ЖЕ константы, что и продукт, и краснеет от их изменения —
    он их не дублирует. Пауза выдерживается ВНЕДРЁННЫМ ``sleep``: узел,
    ждущий по-настоящему, стоил бы полосе пятнадцати секунд и был бы выключен
    первым же, кому он помешал.
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)
    slept: list[float] = []

    #: Причина, отличимая от всех остальных. Узел ищет ИМЕННО ЕЁ, а не наличие
    #: непустого поля: поле `error=None` тоже непустое, а различать по нему
    #: «DNS не разрешился» и «401 от ari.conf» нечем.
    reason = "конкретная причина отказа подключения"

    async def never_connects(uri: str) -> Any:
        raise OSError(reason)

    async def remember(pause: float) -> None:
        slept.append(pause)

    client = AriClient(credentials, connect=never_connects, sleep=remember)
    with pytest.raises(AriUnreachable):
        await client.run()

    assert len(slept) == RECONNECT_ATTEMPTS - 1, (
        f"пауз {len(slept)} при {RECONNECT_ATTEMPTS} попытках: после последней попытки "
        f"ждать незачем, и лишняя пауза — это задержка отказа"
    )
    assert set(slept) == {RECONNECT_PAUSE_SECONDS}, slept

    # WR-03. Строка отказа несёт ПРИЧИНУ. Без неё «DNS не разрешился»,
    # «connection refused», «401 от ari.conf» и «неверный app» по журналу
    # неотличимы, а причина появляется один раз, в самом конце, и только если
    # бюджет исчерпался (WR-02: он может и не исчерпаться).
    refusals = [fields for name, fields in recorder.records if name == "ari.connect.failed"]
    assert refusals, f"отказ подключения не назван вовсе: {recorder.records}"
    assert all(reason in str(fields.get("error", "")) for fields in refusals), (
        f"строка отказа подключения не несёт причины: {refusals}"
    )
    assert leaks_of(recorder.rendered(), PASSWORD) == [], (
        "причина отказа, попавшая в журнал, унесла пароль"
    )


@pytest.fixture
async def one_frame_then_hangup_port() -> AsyncIterator[int]:
    """Сервер, отдающий ОДИН кадр и кладущий трубку. Это ``systemctl restart asterisk``.

    Обрыв УСТАНОВЛЕННОГО сокета и отказ ПОДКЛЮЧЕНИЯ — разные события
    эксплуатации, и обстановка под них тоже разная: здесь сокет поднялся, кадр
    прошёл диспетчер, и только потом АТС ушла. Двойник, который просто не
    подключается, этой ветви не касается вовсе — её и не касался никто.
    """

    async def handler(connection: Any) -> None:
        await connection.send(json.dumps(event("channel_varset_noise")))
        await connection.close()

    async for port in _serve(handler):
        yield port


async def test_a_broken_established_socket_returns_into_the_loop_and_not_into_a_silent_stop(
    password_file: Path,
    one_frame_then_hangup_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-7. Перезапуск АТС не прекращает приём звонков молча.

    Предмет — ветвь, которой не касался ни один узел: ``async for`` по
    установленному сокету КОНЧАЕТСЯ (штатно или обрывом), и дальше не должно
    быть ни тихого выхода, ни молчания. Тихий выход — худший из отказов канала:
    исключения нет, строки журнала нет, процесс жив, звонки не приходят. Такое
    чинят неделями, потому что чинить начинают не здесь.

    Двойник подключения отдаёт ЖИВОЙ сокет ровно на первое обращение и
    отказывает на всех последующих. Это даёт узлу три утверждения сразу:
    обрыв привёл к НОВОЙ попытке (обращений ≥ 2), окончание сессии НАЗВАНО в
    журнале отдельной записью, и узел ТЕРМИНИРУЕТ — исчерпание попыток
    подключения по-прежнему поднимает :class:`AriUnreachable`, а не висит.
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)

    credentials = AriCredentials(
        host="127.0.0.1",
        port=one_frame_then_hangup_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )

    # Счётчиком, а не списком адресов: в адресе лежит `api_key=user:password`,
    # и список, попавший в текст провала, утёк бы паролем в вывод прогона.
    attempts = 0

    async def live_once(uri: str) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            raise OSError("АТС перезапускается")
        from websockets.asyncio.client import connect as real_connect

        return await real_connect(uri)

    slept: list[float] = []

    async def remember(pause: float) -> None:
        slept.append(pause)

    client = AriClient(credentials, connect=live_once, sleep=remember)
    with pytest.raises(AriUnreachable):
        await client.run()

    assert attempts >= 2, (
        f"обращений к connect {attempts}: обрыв УСТАНОВЛЕННОГО сокета не привёл к "
        f"новой попытке — первый же перезапуск АТС тихо прекращает приём звонков"
    )
    assert any(name == "ari.session.ended" for name, _ in recorder.records), (
        "окончание установленной сессии не названо в журнале: администратор не "
        f"отличит «АТС не отвечает» от «АТС перезапустили»: {recorder.records}"
    )
    assert any(name == "ari.connect.failed" for name, _ in recorder.records), (
        "отказ подключения не назван: две записи обязаны быть РАЗНЫМИ событиями"
    )
    assert leaks_of(recorder.rendered(), PASSWORD) == [], (
        "новая строка журнала о конце сессии унесла пароль"
    )


@pytest.fixture
async def accepts_and_says_nothing_port() -> AsyncIterator[int]:
    """Сервер, принимающий handshake и закрывающий соединение НЕ СКАЗАВ НИЧЕГО.

    Обстановка обыденная, а не выдуманная: неверное имя Stasis-приложения,
    выключенный ``ari.conf``, прокси или балансировщик, который handshake
    принимает и рвёт соединение. Отличие от
    :func:`one_frame_then_hangup_port` ровно одно и оно весь предмет: там сокет
    ПРОРАБОТАЛ — кадр прошёл диспетчер, — а здесь не проработал ни мгновения.
    """

    async def handler(connection: Any) -> None:
        await connection.close()

    async for port in _serve(handler):
        yield port


async def test_a_socket_that_accepts_and_says_nothing_exhausts_the_budget_instead_of_looping(
    password_file: Path,
    accepts_and_says_nothing_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Нулевая сессия бюджет НЕ сбрасывает — иначе ``AriUnreachable`` не наступит НИКОГДА.

    ``attempt = 0`` стоял после ВСЯКОГО выхода из ``async for``, без различения
    «сокет проработал» и «сокет закрылся немедленно». Получался цикл без конца:
    ``ari.session.ended`` → пауза 3 с → ``ari.connect`` → снова, — и обещание
    докстроки «исчерпание попыток есть отказ с причиной, а не вечное молчание» в
    этом сценарии не исполнялось вовсе, а строка уровня ``warning`` каждые три
    секунды забивала журнал контура.

    Соседний узел (``…established_socket_returns_into_the_loop…``) эту ветвь не
    закрывает по построению: его двойник отдаёт живой сокет ровно ОДИН раз,
    дальше ``OSError``, — то есть бюджет расходуется отказами ПОДКЛЮЧЕНИЯ, а не
    нулевыми сессиями.

    **Потолок обращений здесь не украшение.** Без него узел на несломанном коде
    просто не кончился бы, и «красный» был бы неотличим от «прогон висит».
    """
    from corecrm.adapters import ari_client

    recorder = Recorder()
    monkeypatch.setattr(ari_client, "log", recorder)

    credentials = AriCredentials(
        host="127.0.0.1",
        port=accepts_and_says_nothing_port,
        app=APP_NAME,
        username=USERNAME,
        password_file=password_file,
    )

    attempts = 0
    ceiling = RECONNECT_ATTEMPTS * 3

    async def counted(uri: str) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts > ceiling:
            raise AssertionError(
                f"подключений {attempts} при бюджете {RECONNECT_ATTEMPTS}: сокет, "
                f"который принимает и сразу закрывает, крутит цикл без конца — "
                f"AriUnreachable не наступит никогда"
            )
        from websockets.asyncio.client import connect as real_connect

        return await real_connect(uri)

    slept: list[float] = []

    async def remember(pause: float) -> None:
        slept.append(pause)

    client = AriClient(credentials, connect=counted, sleep=remember)
    with pytest.raises(AriUnreachable):
        await client.run()

    assert attempts == RECONNECT_ATTEMPTS, (
        f"подключений {attempts} при бюджете {RECONNECT_ATTEMPTS}: нулевая сессия "
        f"засчитана как свидетельство того, что АТС жива"
    )
    assert len(slept) == RECONNECT_ATTEMPTS - 1, (
        f"пауз {len(slept)}: после последней попытки ждать незачем"
    )
    assert any(name == "ari.session.ended" for name, _ in recorder.records), (
        f"конец нулевой сессии не назван в журнале: {recorder.records}"
    )
    assert leaks_of(recorder.rendered(), PASSWORD) == [], (
        "строка журнала о конце нулевой сессии унесла пароль"
    )


# ---------------------------------------------------------------------------
# 6. Граница контура объявлена, а не обнаружена у заказчика
# ---------------------------------------------------------------------------


def test_the_module_says_out_loud_what_the_delivery_has_to_confirm() -> None:
    """Цена REST-over-WS записана в докстроке модуля, а не в плане.

    «Заглушка внешней интеграции допустима только ЯВНАЯ — с логом и
    зафиксированным ограничением; тихих заглушек нет» (правило дерева). Через
    год докстрока и будет единственным местом, где написано, что именно надо
    проверить на контуре заказчика.
    """
    docstring = ast.get_docstring(TREE) or ""
    assert "REST-over-WebSocket" in docstring, docstring[:400]
    assert "поставк" in docstring, (
        "докстрока не называет проверку поддержки REST-over-WS частью поставки"
    )


#: Прежнее ограничение источника тенанта, СЛОВАМИ. Объявлено ОДИН раз — его ОТСУТСТВИЕ
#: узел ищет в обеих половинах кода (план ``12.1-12``): ограничение снято, и половина, где
#: оно осталось, говорила бы заказчику с двумя АТС неправду про второй процесс.
ONE_PBX_PER_PROCESS: Final = "один контур АТС на процесс"

#: Что пришло на его место — тоже СЛОВАМИ и тоже в обеих половинах.
ONE_PROCESS_FOR_ALL: Final = "один процесс на все контуры"


def as_said(text: str) -> str:
    """Схлопнуть пробелы перед поиском обещания. Форма и довод — гейт ``V-9`` (`09-18`).

    Прибор, который замолкает от ПЕРЕНОСА СТРОКИ, слеп: докстрока и описание
    поля переформатируются при первом же проходе автоформатера, и ограничение,
    завёрнутое переносом, перестало бы читаться, оставаясь написанным. Ровно это
    и нашёл первый прогон гейта ``V-9``, и ровно это случилось здесь — красное
    ``'один контур АТС на процесс' not in ...`` при ограничении, стоявшем в
    докстроке через перенос.
    """
    return " ".join(text.split())


#: Исходник точки входа: процесс приёмника читается разбором и текстом.
CLI_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "cli.py"
SETTINGS_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "settings.py"


def test_the_pbx_of_a_contour_is_tenant_data_and_the_process_has_no_ari_setting() -> None:
    """АТС контура — данные тенанта (ревизия ``0048``), а не окружение процесса (``D-09-28``).

    До плана ``12.1-12`` адрес, учётка и тенант приезжали шестью полями ``ari_*`` настроек
    процесса, и у заказчика с двумя АТС процессов было два. Решение владельца фазы 12.1
    «Настройки АТС» переносит их в строку тенанта: процесс читает дверь
    ``app.telephony_list()``, а у настроек процесса нет ни одного поля ``ari_*`` — иначе два
    источника одной АТС разошлись бы молча, и какой из них прав, знал бы только код.
    """
    from corecrm.settings import Settings

    left = sorted(name for name in Settings.model_fields if name.startswith("ari_"))
    assert not left, (
        f"у настроек процесса остались поля АТС {left}: второй источник конфигурации рядом с "
        f"данными тенанта — и окружение снова решает, чей звонок чей"
    )
    source = CLI_SOURCE.read_text("utf-8")
    assert "app.telephony_list()" in source, (
        "процесс приёмника не читает дверь app.telephony_list(): откуда он берёт АТС контуров?"
    )
    assert "CORECRM_ARI_" not in source, (
        "точка входа называет переменную CORECRM_ARI_*: окружение процесса снова источник АТС"
    )


def test_the_one_pbx_per_process_limit_is_gone_from_both_halves_of_the_code() -> None:
    """Ограничение «один контур АТС на процесс» снято в ОБЕИХ половинах одним коммитом.

    Половины прежние: описание поля настроек (его читал собирающий контур) и докстрока
    адаптера (её читает чинящий). Поле ушло вместе с настройками; докстрока адаптера и
    точка входа обязаны сказать, что пришло на место: один процесс на все контуры. Половина,
    в которой ограничение осталось, отправила бы заказчика с двумя АТС поднимать второй
    процесс, которого в поставке больше нет.
    """
    docstring = as_said(ast.get_docstring(TREE) or "")
    settings = as_said(SETTINGS_SOURCE.read_text("utf-8"))
    entry = as_said(CLI_SOURCE.read_text("utf-8"))
    for name, text in (("докстрока адаптера", docstring), ("настройки", settings), ("cli", entry)):
        assert ONE_PBX_PER_PROCESS not in text, (
            f"{name}: ограничение {ONE_PBX_PER_PROCESS!r} осталось после переезда АТС в тенант"
        )
    assert ONE_PROCESS_FOR_ALL in docstring, (
        f"докстрока адаптера не говорит, что пришло на место: {ONE_PROCESS_FOR_ALL!r}"
    )
    assert ONE_PROCESS_FOR_ALL in entry, (
        f"точка входа не говорит {ONE_PROCESS_FOR_ALL!r}: баннер процесса его не назовёт"
    )


def test_no_setting_of_the_process_holds_a_secret_by_value_anywhere() -> None:
    """**СТРАЖ, а не предъявление, и различие записано здесь, чтобы его не спутали.**

    **Имя намеренно шире телефонии, потому что шире предмет.** Прежнее
    (``…of_the_pbx_contour…``) сужало его до контура АТС, а перебирается
    ``Settings.model_fields`` ЦЕЛИКОМ — так утверждение сильнее, и таким оно и
    задумано. Цена неверного имени не косметическая: следующий читатель, заведя
    ``smtp_password``, искал бы причину красноты в телефонии.

    Узел зелен И ДО правки, И ПОСЛЕ: на дереве без полей ``ari_*`` утверждение
    «среди них нет пароля» удовлетворяется ПУСТОТОЙ. Прочитанный как
    доказательство, он был бы ровно тем дефектом, который эта итерация ловит, —
    прибором, зелёным оттого, что мерить нечего.

    Свидетельство у стража одно и оно не красный прогон, а ПРОБА СРЫВОМ:
    подсаженное поле ``ari_password`` обязано его покраснить, назвав имя поля.
    Вывод пробы приложен к ``09-19-SUMMARY.md``.

    Что он стережёт: пароль ARI хранится ПУТЁМ к файлу, а не значением. Форма —
    ``CORECRM_DB_PASSWORD_FILE`` и :class:`AriCredentials` дословно; довод —
    значение, приехавшее переменной окружения, оседает в ``docker inspect``, в
    ``/proc/<pid>/environ`` и в истории оболочки.
    """
    from corecrm.settings import Settings

    holders = sorted(
        name
        for name in Settings.model_fields
        if name.endswith("password") or name.endswith("passwd") or name.endswith("secret")
    )
    assert not holders, (
        f"настройки процесса держат САМ секрет полями {holders}: значение из "
        f"окружения видно в docker inspect и в /proc/<pid>/environ. Секрет "
        f"приезжает ПУТЁМ к файлу — *_password_file"
    )


@pytest.mark.skip(reason=LIVE_PBX_ABSENT)
def test_the_contour_of_the_customer_answers_rest_over_websocket() -> None:
    """Единственная проверка, которую фикстурами закрыть НЕЛЬЗЯ.

    Поддержка REST-over-WebSocket — свойство ВЕРСИИ Asterisk. Ни один узел над
    поднятым в процессе сервером про неё ничего не говорит: сервер отвечает
    потому, что мы его так написали. Узел объявлен и пропущен именно затем,
    чтобы отсутствие проверки было видно в выводе прогона (``-rs``), а не
    выводилось из чтения плана.
    """
    raise AssertionError("узел исполняется только на контуре с живой АТС")


# ---------------------------------------------------------------------------
# 7. Процесс приёмника: один на все контуры, отказ одной АТС — строка её контура
# ---------------------------------------------------------------------------
#
# Дом узлов тот же: предмет — КАНАЛ, а не точка входа вообще. Перечень АТС подменяется
# на уровне процесса (`cli._ari_pbxes`): дверь и её надгробие держит
# `test_tenant_set_telephony.py`, здесь предмет — что процесс делает с перечнем.

#: Второй контур и его учётка. Пароли — разные и ни на что не похожие: подстроку любого из
#: них узел ищет в журнале.
NEIGHBOUR_PASSWORD: Final = "qvz-2287-pbx-neighbour"
NEIGHBOUR_APP: Final = "corecrm-neighbour"


class _NoDatabase:
    """База, которой у узла нет. Крючки процесса обязаны пережить её отказ строкой журнала.

    ``unit_of_work`` отказывает сразу: отметка успеха (``_ari_on_connected``) ловит отказ и
    пишет ``ari.poll_success.failed`` — то же, что при обрыве настоящей базы.
    """

    def unit_of_work(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("узел без базы")


class _Journal:
    """Строки журнала контура, собранные записями вместо ``journal_failure``."""

    def __init__(self) -> None:
        self.rows: list[tuple[Any, str, str]] = []

    async def __call__(
        self, _session: Any, tenant_id: Any, *, component: str, failure: Any
    ) -> bool:
        self.rows.append((tenant_id, component, failure.code))
        return True


def _row(tenant_id: Any, *, port: int, app: str, password_file: Path) -> Any:
    from corecrm import cli

    return cli._PbxRow(
        tenant_id=tenant_id,
        host="127.0.0.1",
        port=port,
        app=app,
        username=USERNAME,
        password_file=str(password_file),
        keep_copy_on_pbx=False,
    )


@pytest.fixture
async def accepting_port() -> AsyncIterator[tuple[int, list[str]]]:
    """Сервер, который принимает сокет событий и держит его, записывая путь подключения."""
    from websockets.asyncio.server import serve

    seen: list[str] = []

    async def handler(connection: Any) -> None:
        seen.append(str(connection.request.path))
        await connection.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield int(port), seen


async def _until(condition: Callable[[], bool], *, seconds: float = 10.0) -> None:
    """Ждать условия с потолком: узел, ждущий вечно, хуже красного."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not condition():
        if loop.time() > deadline:
            raise AssertionError("условие не наступило за отведённое время")
        await asyncio.sleep(0.02)


def _apps(paths: list[str]) -> set[str]:
    """Имена Stasis-приложений подключившихся сокетов — из адреса, БЕЗ ``api_key``."""
    from urllib.parse import parse_qs, urlsplit

    return {parse_qs(urlsplit(path).query)["app"][0] for path in paths}


async def _supervise(
    rows: list[Any], monkeypatch: pytest.MonkeyPatch, journal: _Journal
) -> tuple[asyncio.Task[None], asyncio.Event]:
    from corecrm import cli

    async def _listed(_db: Any) -> list[Any]:
        return list(rows)

    monkeypatch.setattr(cli, "_ari_pbxes", _listed)
    monkeypatch.setattr(cli, "journal_failure", journal)
    stop = asyncio.Event()
    task = asyncio.create_task(cli._ari_supervise(_NoDatabase(), stop=stop, journal=None))
    return task, stop


async def _stopped(task: asyncio.Task[None], stop: asyncio.Event) -> None:
    stop.set()
    await asyncio.wait_for(task, timeout=10)


async def test_two_pbxes_of_two_contours_get_two_sockets_and_no_password_in_the_journal(
    tmp_path: Path,
    accepting_port: tuple[int, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Две АТС двух контуров — два сокета ОДНОГО процесса. Пароль — ни в одной записи журнала.

    Предмет решения владельца буквально: телефония заказчика — конфигурация тенанта, а не
    топология процессов. Форма пароля — вторая (прогоном) из двух (``T-09-07-01``): записи
    журнала процесса и адаптера, собранные во время настоящего подключения двух сокетов, не
    содержат подстроки ни одного из двух паролей.
    """
    import uuid

    from corecrm import cli
    from corecrm.adapters import ari_client

    port, seen = accepting_port
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    mine.write_text(f"{PASSWORD}\n", encoding="utf-8")
    theirs.write_text(f"{NEIGHBOUR_PASSWORD}\n", encoding="utf-8")
    rows = [
        _row(uuid.uuid4(), port=port, app=APP_NAME, password_file=mine),
        _row(uuid.uuid4(), port=port, app=NEIGHBOUR_APP, password_file=theirs),
    ]
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    monkeypatch.setattr(ari_client, "log", recorder)
    journal = _Journal()

    task, stop = await _supervise(rows, monkeypatch, journal)
    await _until(lambda: _apps(seen) == {APP_NAME, NEIGHBOUR_APP})
    assert not task.done(), "надзор кончился, подняв сокеты"
    await _stopped(task, stop)

    assert journal.rows == [], f"исправные АТС легли строками журнала контура: {journal.rows}"
    rendered = recorder.rendered()
    assert leaks_of(rendered, PASSWORD) == [], "пароль первой АТС в журнале процесса"
    assert leaks_of(rendered, NEIGHBOUR_PASSWORD) == [], "пароль второй АТС в журнале процесса"


async def test_an_empty_password_file_is_a_journal_row_of_that_contour_and_the_neighbour_lives(
    tmp_path: Path,
    accepting_port: tuple[int, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пустая заготовка пароля одного контура — строка журнала ЕГО контура; сосед подключён.

    До плана пустой файл давал код 78 всему процессу (и это было честно, пока процесс
    обслуживал один контур). Теперь процесс один на установку, и отказ одной АТС, ставший
    отказом процесса, унёс бы звонки всех контуров — T-12.1-12-04. Отказ сдерживается на
    тенанте: строка ``("ari", "pbx.password_missing")`` его контуру, у соседа строки нет, а его
    сокет поднят.
    """
    import uuid

    from corecrm import cli
    from corecrm.app.failures import PBX_PASSWORD_MISSING

    port, seen = accepting_port
    blank, good = tmp_path / "blank", tmp_path / "good"
    blank.write_text("   \n", encoding="utf-8")
    good.write_text(f"{NEIGHBOUR_PASSWORD}\n", encoding="utf-8")
    broken_id, neighbour_id = uuid.uuid4(), uuid.uuid4()
    rows = [
        _row(broken_id, port=port, app=APP_NAME, password_file=blank),
        _row(neighbour_id, port=port, app=NEIGHBOUR_APP, password_file=good),
    ]
    monkeypatch.setattr(cli, "_ARI_RETRY_SECONDS", 3600)
    journal = _Journal()

    task, stop = await _supervise(rows, monkeypatch, journal)
    await _until(lambda: bool(journal.rows) and _apps(seen) == {NEIGHBOUR_APP})
    assert not task.done(), "отказ одной АТС унёс процесс"
    await _stopped(task, stop)

    assert journal.rows == [(broken_id, "ari", PBX_PASSWORD_MISSING.code)], journal.rows
    assert APP_NAME not in _apps(seen), "сокет поднят с пустым паролем — АТС ответила бы 401"


async def test_no_configured_pbx_keeps_the_process_alive_and_says_so_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ни одной АТС — процесс жив, перечитывает перечень и говорит об этом ОДНОЙ строкой.

    До плана контур без телефонии видел перезапускающийся сервис с кодом 78 по кругу
    (``restart: unless-stopped``). Процесс на все контуры без АТС у всех — законное состояние
    установки до первой настройки; новая строка конфигурации подхватывается следующим
    чтением двери, а не перезапуском. Строка «ни у одного контура» — одна на переход в это
    состояние, а не одна на каждое чтение.
    """
    from corecrm import cli

    calls: list[int] = []

    async def _nothing(_db: Any) -> list[Any]:
        calls.append(1)
        return []

    monkeypatch.setattr(cli, "_ARI_LIST_SECONDS", 0.01)
    journal = _Journal()
    task, stop = await _supervise([], monkeypatch, journal)
    monkeypatch.setattr(cli, "_ari_pbxes", _nothing)
    await _until(lambda: len(calls) >= 5)
    assert not task.done(), "процесс без АТС кончился вместо того, чтобы ждать конфигурацию"
    await _stopped(task, stop)

    said = [line for line in capsys.readouterr().out.splitlines() if "ни у одного контура" in line]
    assert len(said) == 1, f"строка «АТС не настроена» не одна на переход: {said}"
    assert journal.rows == [], journal.rows


def test_the_banner_names_one_process_for_all_contours_and_each_pbx_without_a_password(
    credentials: AriCredentials, capsys: pytest.CaptureFixture[str]
) -> None:
    """Баннер процесса и строка каждой АТС печатают ФАКТ — и ни одного пароля.

    * **процесс** — один на все контуры; каждое записанное событие будит агента
      (``interaction.created``); числа реконнекта прочитаны у продукта;
    * **АТС** — её контур, адрес без ``api_key`` (``T-09-07-01``), приложение и
      пользователь: «подключились не туда» находится чтением журнала, а не счётом звонков.
    """
    import uuid

    from corecrm import cli

    cli._ari_banner()
    tenant_id = uuid.uuid4()
    cli._ari_pbx_banner(
        _row(
            tenant_id, port=credentials.port, app=APP_NAME, password_file=credentials.password_file
        )
    )
    printed = capsys.readouterr().out

    assert ONE_PROCESS_FOR_ALL in as_said(printed), printed
    assert "interaction.created" in printed and "агент" in printed, printed
    assert str(RECONNECT_ATTEMPTS) in printed and f"{RECONNECT_PAUSE_SECONDS:.0f}" in printed
    assert str(tenant_id) in printed, f"строка АТС не назвала контур: {printed!r}"
    assert f"ws://127.0.0.1:{credentials.port}{ARI_EVENTS_PATH}" in printed, printed
    assert APP_NAME in printed and USERNAME in printed, printed
    assert PASSWORD not in printed and "api_key" not in printed, printed


def test_the_entry_point_never_builds_the_uri_with_the_password() -> None:
    """Первая форма пароля (разбором) — для точки входа: адрес с паролем строит ТОЛЬКО адаптер.

    ``events_uri()`` несёт ``api_key=<user>:<password>``; точка входа, позвавшая его сама,
    держала бы значение пароля в своей памяти и в досягаемости своих строк журнала.
    """
    tree = ast.parse(CLI_SOURCE.read_text("utf-8"))
    callers = sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "events_uri"
    )
    assert callers == [], f"точка входа строит адрес с паролем сама, строки {callers}"
    assert "api_key" not in CLI_SOURCE.read_text("utf-8")


def test_the_subcommand_of_the_receiver_is_parsed_and_named_in_the_module_docstring() -> None:
    """У приёмника событий АТС есть ПРОЦЕСС, а не только адаптер.

    Замер до правки (``09-VERIFICATION.md``): поиск по ``cli.py`` имён ``ari`` и
    ``stasis`` давал НОЛЬ совпадений при пятнадцати объявленных подкомандах.
    Канал телефонии в поставке не принимал ни одного звонка, и ни один узел
    этого не утверждал.
    """
    import corecrm.cli as cli_module
    from corecrm.cli import _cmd_ari, build_parser

    assert build_parser().parse_args(["ari"]).func is _cmd_ari
    assert "ari" in (cli_module.__doc__ or ""), (
        "подкоманда есть в разборе и не названа в докстроке модуля: для человека, "
        "открывшего точку входа, её не существует"
    )
