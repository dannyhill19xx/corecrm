"""HTTP-адаптер хранимой записи ARI — без сети, через шов транспорта (критерий 5 § Phase 12.1).

ПОЧЕМУ HTTP, А НЕ СОКЕТ
-----------------------

Команды АТС продукт шлёт кадром ``RESTRequest`` того же сокета событий
(``adapters/ari_client.py``). Двоичное тело так не отдаётся: спайк ``12.1-11`` получил на
``GET recordings/stored/{name}/file`` сокетом ``406 Not Acceptable. Use HTTP GET`` на настоящем
Asterisk 22.9.0. Поэтому байты записи — отдельный адаптер ``adapters/ari_http.py`` на тех же
адресе и учётке, шестой клиент ``httpx`` бэкенда (оба узла-близнеца переписи его знают).

ЧТО УТВЕРЖДАЕТСЯ
----------------

* **Готовность** — 404, пока post-process не перенёс файл, затем 200 (замер ``12.1-11``):
  ``fetch_stored`` отвечает ``False``/``True`` и пишет поток в приёмник.
* **Отказы различимы:** 5xx и сетевой отказ — :class:`AriUnreachable` (повторить), прочие ``≥ 400``
  — :class:`AriRejected` (чинить учётку или имя).
* **Имя — строгим регексом ДО адреса:** чужая форма не порождает ни одного запроса.
* **Пароль — двумя формами** (форма ``test_ari_client.py``): прогоном (записи журнала на ветках
  отказа без подстроки пароля) и разбором кода (ни вызов журнала, ни ``raise`` не несут имён
  пароля). Пароль едет только заголовком basic-auth — не в адресе.
"""

from __future__ import annotations

import ast
import base64
import io
from collections.abc import Callable
from pathlib import Path
from typing import Final

import httpx
import pytest

from corecrm.adapters import ari_http
from corecrm.adapters.ari_client import AriCredentials, AriRejected, AriUnreachable
from tests.integration.test_ari_client import PASSWORD, USERNAME, Recorder, leaks_of

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
SOURCE: Final = Path(__file__).resolve().parents[2] / "src/corecrm/adapters/ari_http.py"

NAME: Final = "corecrm-1795841245.0-r"
BODY: Final = b"RIFF\x24\x00\x00\x00WAVEfmt " + bytes(range(256)) * 64

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def credentials(tmp_path: Path) -> AriCredentials:
    """Пароль ФАЙЛОМ, как у процесса ``ari`` (``/run/secrets/ari/<слаг>``)."""
    secret = tmp_path / "ari_password"
    secret.write_text(f"{PASSWORD}\n", encoding="utf-8")
    return AriCredentials(
        host="127.0.0.1", port=8088, app="corecrm", username=USERNAME, password_file=secret
    )


def scripted(*answers: httpx.Response) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    """Транспорт, отвечающий по списку (обработчик с состоянием) и запоминающий обращения."""
    queue = list(answers)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert queue, f"лишнее обращение к АТС: {request.method} {request.url}"
        return queue.pop(0)

    return httpx.MockTransport(handler), seen


def basic_of(username: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode("ascii")


# ---------------------------------------------------------------------------
# 1. Готовность: 404, затем 200 — поток в приёмник
# ---------------------------------------------------------------------------


async def test_the_recording_is_absent_until_moved_and_then_streams_into_the_sink(
    credentials: AriCredentials,
) -> None:
    transport, seen = scripted(
        httpx.Response(404, json={"message": "Recording not found"}),
        httpx.Response(200, content=BODY, headers={"content-type": "audio/wav16"}),
    )
    sink = io.BytesIO()
    assert await ari_http.fetch_stored(credentials, NAME, sink, transport=transport) is False
    assert sink.getvalue() == b"", "на 404 в приёмник не пишется ни байта"
    assert await ari_http.fetch_stored(credentials, NAME, sink, transport=transport) is True
    assert sink.getvalue() == BODY

    assert [(request.method, request.url.path) for request in seen] == [
        ("GET", f"/ari/recordings/stored/{NAME}/file"),
        ("GET", f"/ari/recordings/stored/{NAME}/file"),
    ]


async def test_the_password_rides_basic_auth_and_never_the_address(
    credentials: AriCredentials,
) -> None:
    transport, seen = scripted(httpx.Response(200, content=BODY))
    await ari_http.fetch_stored(credentials, NAME, io.BytesIO(), transport=transport)
    request = seen[0]
    assert request.headers["Authorization"] == basic_of(USERNAME, PASSWORD)
    assert PASSWORD not in str(request.url), str(request.url)
    assert str(request.url).startswith(ari_http.stored_address(credentials))
    assert PASSWORD not in ari_http.stored_address(credentials)


async def test_the_format_comes_from_the_stored_recording_and_absence_is_none(
    credentials: AriCredentials,
) -> None:
    transport, seen = scripted(
        httpx.Response(404, json={"message": "Recording not found"}),
        httpx.Response(200, json={"name": NAME, "format": "wav16"}),
    )
    assert await ari_http.stored_format(credentials, NAME, transport=transport) is None
    assert await ari_http.stored_format(credentials, NAME, transport=transport) == "wav16"
    assert [request.url.path for request in seen] == [f"/ari/recordings/stored/{NAME}"] * 2


async def test_the_copy_on_the_pbx_is_deleted_by_name_and_a_gone_copy_is_not_a_failure(
    credentials: AriCredentials,
) -> None:
    transport, seen = scripted(httpx.Response(204), httpx.Response(404))
    assert await ari_http.delete_stored(credentials, NAME, transport=transport) is True
    assert await ari_http.delete_stored(credentials, NAME, transport=transport) is False
    assert [(request.method, request.url.path) for request in seen] == [
        ("DELETE", f"/ari/recordings/stored/{NAME}"),
        ("DELETE", f"/ari/recordings/stored/{NAME}"),
    ]


# ---------------------------------------------------------------------------
# 2. Отказы различимы
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (httpx.Response(503), AriUnreachable),
        (httpx.Response(500), AriUnreachable),
        (httpx.Response(401), AriRejected),
        (httpx.Response(403), AriRejected),
    ],
)
async def test_a_server_failure_is_unreachable_and_a_refusal_is_rejected(
    credentials: AriCredentials, answer: httpx.Response, failure: type[Exception]
) -> None:
    for call in (
        lambda transport: ari_http.fetch_stored(
            credentials, NAME, io.BytesIO(), transport=transport
        ),
        lambda transport: ari_http.stored_format(credentials, NAME, transport=transport),
        lambda transport: ari_http.delete_stored(credentials, NAME, transport=transport),
    ):
        transport, _seen = scripted(httpx.Response(answer.status_code))
        with pytest.raises(failure):
            await call(transport)


async def test_a_network_failure_is_unreachable(credentials: AriCredentials) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(AriUnreachable):
        await ari_http.fetch_stored(
            credentials, NAME, io.BytesIO(), transport=httpx.MockTransport(broken)
        )


@pytest.mark.parametrize(
    "name",
    ["corecrm-1795841245.0-x", "../../etc/passwd", "corecrm-1795841245.0-r/file", "x?y=1", ""],
)
async def test_a_name_of_another_form_is_refused_before_any_request(
    credentials: AriCredentials, name: str
) -> None:
    transport, seen = scripted()
    with pytest.raises(AriRejected):
        await ari_http.fetch_stored(credentials, name, io.BytesIO(), transport=transport)
    with pytest.raises(AriRejected):
        await ari_http.stored_format(credentials, name, transport=transport)
    with pytest.raises(AriRejected):
        await ari_http.delete_stored(credentials, name, transport=transport)
    assert seen == [], "имя чужой формы дошло до адреса"


# ---------------------------------------------------------------------------
# 3. Пароль — двумя формами
# ---------------------------------------------------------------------------


async def test_the_password_never_reaches_a_log_record_on_any_failure(
    credentials: AriCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Прогон: ветки отказа (5xx, 401, сеть) пишут журнал — пароля в нём нет, адрес есть."""
    recorder = Recorder()
    monkeypatch.setattr(ari_http, "log", recorder)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {request.url}", request=request)

    for transport in (
        scripted(httpx.Response(503))[0],
        scripted(httpx.Response(401))[0],
        httpx.MockTransport(broken),
    ):
        with pytest.raises((AriUnreachable, AriRejected)) as raised:
            await ari_http.fetch_stored(credentials, NAME, io.BytesIO(), transport=transport)
        assert PASSWORD not in str(raised.value), str(raised.value)

    rendered = recorder.rendered()
    assert recorder.records, "ветки отказа не пишут журнал вовсе — узлу нечего проверять"
    assert leaks_of(rendered, PASSWORD) == [], rendered
    assert "127.0.0.1" in rendered, f"адрес АТС не назван в журнале: {rendered}"


def test_no_log_call_and_no_raise_of_the_adapter_carries_a_password_name() -> None:
    """Разбор кода: имена пароля не попадают ни в вызов журнала, ни в текст отказа."""
    tree = ast.parse(SOURCE.read_text("utf-8"))
    forbidden = {"password", "_password", "_read_password", "auth", "api_key", "secret"}
    guilty: list[str] = []
    for node in ast.walk(tree):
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
            if names & forbidden:
                guilty.append(f"строка {node.lineno}: {sorted(names & forbidden)}")
    assert guilty == [], f"имя пароля уезжает в журнал либо в отказ: {guilty}"
