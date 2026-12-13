"""D-12-15: предел тела запроса у ворот поставки выведен из предела API, а не набран заново.

Ворота поставки — nginx образа ``web`` (``deploy/nginx.conf``, ``deploy/Dockerfile.frontend``).
До быстрой задачи ``261109-ngx`` директивы ``client_max_body_size`` в файле не было, и
действовало умолчание nginx — 1 МиБ, тогда как стейджинг документа и стейджинг файла
импорта принимают по 20 МиБ (:data:`~corecrm.app.documents.storage.MAX_UPLOAD_BYTES`,
:data:`~corecrm.app.imports.formats.MAX_IMPORT_BYTES`). Замер плана ``12-09``: через
``web`` тело 1 048 586 байт получало 413 от nginx и до API не доходило — документ или
файл импорта больше мегабайта через ворота продукта не загружался вовсе.

ЧИСЛО ВЫВОДИТСЯ ЗДЕСЬ
---------------------

nginx не импортирует Python, поэтому дом вывода — этот модуль: предел ворот для ручки =
предел API + :data:`MULTIPART_ENVELOPE_BYTES`. Поднимут предел в API — узел покраснеет и
назовёт число, которое обязано стоять в ``nginx.conf``. Краснеет он и на МЕНЬШЕМ числе
(файл в предел API не пройдёт ворота), и на БОЛЬШЕМ (ворота пускают в буфер nginx тело,
которое API всё равно отвергнет). Узел требует ещё, чтобы ``location``, получившая
предел, сама проксировала в API: вложенная ``location`` наследует ``proxy_set_header`` и
прочее, но НЕ ``proxy_pass`` — без него nginx отдал бы этот путь статике.

БОЛЬШОЕ ТЕЛО — ТОЛЬКО РУЧКАМ ФАЙЛОВ
-----------------------------------

FastAPI читает тело запроса ДО разрешения зависимостей, то есть до проверки сессии.
Предел 20 МиБ на ``server`` или на всём ``location /api/`` дал бы анонимному
вызывающему 20 МиБ памяти API на любой ручке входа или команды. Поэтому прочие пути
контракта обязаны остаться на умолчании nginx — второй узел. Множество «ручек с большим
телом» сверяется с контрактом: каждый путь, чьё тело в ``openapi.json`` —
``multipart/form-data``, обязан иметь здесь объявленный предел API (перепись).

РАЗБОР, А НЕ ПОИСК ПОДСТРОКИ
----------------------------

Подстрока ``client_max_body_size`` в файле не говорит, КАКАЯ ``location`` её получила, а
nginx применяет директиву по месту. Поэтому файл разбирается в дерево блоков, и для пути
выбирается ``location`` тем же порядком, что у nginx для используемых здесь форм: точное
``=`` → самый длинный префикс → вложенные в выбранную. Регулярную ``location`` разборщик
не разрешает и отказывает громко (:class:`UnsupportedLocation`): тихо неверное
разрешение было бы хуже отсутствия узла. Уровень ``http`` в этом файле не виден — его
держит ``nginx.conf`` официального образа, и директивы там нет (``nginx -T`` в
``corecrm-web-1``, замер ``12-09``: 0 вхождений).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Final

import pytest
from fastapi import APIRouter
from fastapi.routing import APIRoute

from corecrm.api import documents as documents_api
from corecrm.api import imports as imports_api
from corecrm.app.documents.storage import MAX_UPLOAD_BYTES
from corecrm.app.imports.formats import MAX_IMPORT_BYTES
from tests.conftest import BACKEND_ROOT

REPO_ROOT: Final = BACKEND_ROOT.parent

#: Конфигурация ворот: файл заменяет ``default.conf`` образа целиком.
NGINX_CONF: Final = REPO_ROOT / "deploy" / "nginx.conf"

#: Закоммиченный контракт HTTP. С приложением его сверяет
#: ``tests/boundary/test_openapi_contract.py`` — здесь он читается как перепись путей.
OPENAPI: Final = REPO_ROOT / "frontend" / "src" / "lib" / "openapi.json"

DIRECTIVE: Final = "client_max_body_size"
PROXY_PASS: Final = "proxy_pass"
MULTIPART: Final = "multipart/form-data"

#: Умолчание nginx, когда директивы нет ни на одном уровне (``ngx_http_core_module``).
NGINX_DEFAULT_BODY_BYTES: Final = 1024 * 1024

#: Конверт multipart вокруг байтов файла. Открывающая граница (≤ 70 знаков по RFC 2046,
#: плюс ``--`` и CRLF), заголовки части — ``Content-Disposition`` с ``name`` и
#: ``filename`` (имя до 255 знаков: в UTF-8 до ~1 КиБ, браузер процентует ``"``, CR, LF)
#: и ``Content-Type``, — пустая строка и закрывающая граница: меньше 2 КиБ даже в худшем
#: случае. 64 КиБ — круглый запас ≈ 30× сверх этого и 0,3 % от 20 МиБ. Файл в предел API
#: + 1 байт проходит ворота и получает 413 ОТ API — строкой продукта, а не страницей nginx.
MULTIPART_ENVELOPE_BYTES: Final = 64 * 1024

_UNITS: Final = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
_SIZE: Final = re.compile(r"(\d+)([kKmMgG]?)")
_TOKEN: Final = re.compile(
    r"""
      (?P<comment>\#[^\n]*)
    | (?P<quoted>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
    | (?P<punct>[{};])
    | (?P<word>[^\s{};"'\#]+)
    | (?P<space>\s+)
    """,
    re.VERBOSE,
)
_TEMPLATE: Final = re.compile(r"\{[^}]+\}")


class UnsupportedLocation(Exception):
    """``location`` той формы, чей порядок выбора разборщик не воспроизводит."""


@dataclass
class Block:
    """Блок nginx: имя, аргументы, простые директивы и вложенные блоки."""

    name: str
    args: tuple[str, ...]
    directives: dict[str, list[tuple[str, ...]]] = field(default_factory=dict)
    children: list[Block] = field(default_factory=list)


def _tokens(text: str) -> list[tuple[str, str]]:
    """Токены nginx: ``(вид, значение)``; комментарии и пробелы отброшены.

    Вид хранится рядом со значением, чтобы ``"{"`` в кавычках не стал скобкой блока.
    """
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"не разобран знак на позиции {position}: {text[position:][:20]!r}")
        kind = match.lastgroup
        assert kind is not None
        if kind == "quoted":
            tokens.append(("word", match.group()[1:-1]))
        elif kind in ("word", "punct"):
            tokens.append((kind, match.group()))
        position = match.end()
    return tokens


def parse(text: str) -> Block:
    """Дерево блоков конфигурации; незакрытый блок или лишняя скобка — отказ."""
    root = Block("main", ())
    stack = [root]
    words: list[str] = []
    for kind, value in _tokens(text):
        if kind == "word":
            words.append(value)
            continue
        if value == ";":
            if not words:
                raise ValueError("пустая директива: «;» без имени")
            stack[-1].directives.setdefault(words[0], []).append(tuple(words[1:]))
        elif value == "{":
            if not words:
                raise ValueError("блок без имени: «{» без директивы")
            block = Block(words[0], tuple(words[1:]))
            stack[-1].children.append(block)
            stack.append(block)
        else:
            if words or len(stack) == 1:
                raise ValueError("«}» без открытого блока или после незавершённой директивы")
            stack.pop()
        words = []
    if words or len(stack) != 1:
        raise ValueError("незакрытый блок или незавершённая директива в конце файла")
    return root


def the_server(root: Block) -> Block:
    """Единственный ``server`` файла ворот."""
    servers = [child for child in root.children if child.name == "server"]
    assert len(servers) == 1, f"в файле ворот {len(servers)} блоков server, ожидался один"
    return servers[0]


def location_chain(server: Block, path: str) -> list[Block]:
    """Цепочка ``location``, которую nginx выберет для пути, от внешней к внутренней.

    На каждом уровне: точная ``=`` с этим путём выигрывает сразу (внутрь точной nginx
    вкладывать не даёт); иначе — самый длинный префикс (``^~`` — тоже префикс), и поиск
    продолжается среди вложенных в него. Именованные (``@…``) по пути не выбираются.
    """
    chain: list[Block] = []
    level = server
    while True:
        exact: Block | None = None
        best: tuple[int, Block] | None = None
        for location in (child for child in level.children if child.name == "location"):
            match location.args:
                case ("=", target):
                    if target == path:
                        exact = location
                case (target,) | ("^~", target):
                    if target.startswith("@"):
                        continue
                    if path.startswith(target) and (best is None or len(target) > best[0]):
                        best = (len(target), location)
                case _:
                    raise UnsupportedLocation(
                        f"location {' '.join(location.args)!r}: порядок выбора регулярных "
                        f"location разборщик не воспроизводит — узел не берётся судить"
                    )
        if exact is not None:
            chain.append(exact)
            return chain
        if best is None:
            return chain
        chain.append(best[1])
        level = best[1]


def size_bytes(text: str) -> int:
    """Размер nginx (``20544k``, ``1m``, ``0``) в байтах."""
    match = _SIZE.fullmatch(text)
    if match is None:
        raise ValueError(f"не размер nginx: {text!r}")
    return int(match.group(1)) * _UNITS[match.group(2).lower()]


def nginx_size(value: int) -> str:
    """Запись числа байт так, как её удобно поставить в ``nginx.conf``."""
    for suffix, unit in (("m", 1024**2), ("k", 1024)):
        if value % unit == 0:
            return f"{value // unit}{suffix}"
    return str(value)


def effective_body_limit(server: Block, path: str) -> int | None:
    """Действующий ``client_max_body_size`` для пути; ``None`` — директивы нет нигде."""
    for block in reversed([server, *location_chain(server, path)]):
        values = block.directives.get(DIRECTIVE)
        if values:
            assert len(values) == 1, f"{DIRECTIVE} повторён в одном блоке: nginx -t откажет"
            (size,) = values[0]
            return size_bytes(size)
    return None


def _route_path(router: APIRouter, endpoint: object) -> str:
    """Путь ручки — из маршрутизатора по объекту обработчика, а не литералом."""
    paths = [
        route.path
        for route in router.routes
        if isinstance(route, APIRoute) and route.endpoint is endpoint
    ]
    assert len(paths) == 1, f"у обработчика {endpoint!r} маршрутов {len(paths)}, ожидался один"
    return paths[0]


#: Ручки, принимающие файл, и предел API каждой. Обе константы — импортом.
UPLOAD_LIMITS: Final[dict[str, int]] = {
    _route_path(documents_api.router, documents_api.stage): MAX_UPLOAD_BYTES,
    _route_path(imports_api.router, imports_api.stage): MAX_IMPORT_BYTES,
}


def _contract_paths() -> dict[str, Any]:
    paths: dict[str, Any] = json.loads(OPENAPI.read_text("utf-8"))["paths"]
    return paths


def _gate() -> Block:
    return the_server(parse(NGINX_CONF.read_text("utf-8")))


@pytest.mark.parametrize(("path", "api_limit"), sorted(UPLOAD_LIMITS.items()))
def test_the_gate_passes_an_upload_up_to_the_api_limit_and_no_further(
    path: str, api_limit: int
) -> None:
    """U1. Ворота пускают к ручке файла ровно предел API + конверт multipart и проксируют в API."""
    server = _gate()
    chain = location_chain(server, path)
    limit = effective_body_limit(server, path)
    expected = api_limit + MULTIPART_ENVELOPE_BYTES
    wanted = f"{DIRECTIVE} {nginx_size(expected)}"

    assert limit is not None, (
        f"{path}: в deploy/nginx.conf нет {DIRECTIVE} — действует умолчание nginx "
        f"{NGINX_DEFAULT_BODY_BYTES} байт (1 МиБ), а API принимает {api_limit}: файл больше "
        f"мегабайта получит 413 от nginx и до API не дойдёт (D-12-15). Нужно «{wanted};» "
        f"= предел API + {MULTIPART_ENVELOPE_BYTES} байт конверта multipart"
    )
    assert limit != 0, (
        f"{path}: {DIRECTIVE} 0 снимает проверку nginx целиком — в буфер ворот поедет тело "
        f"любого размера. Нужно «{wanted};»"
    )
    assert limit >= expected, (
        f"{path}: ворота пускают {limit} байт, а API принимает {api_limit} + конверт "
        f"{MULTIPART_ENVELOPE_BYTES} = {expected}: файл в предел API получит 413 от nginx. "
        f"Нужно «{wanted};»"
    )
    assert limit <= expected, (
        f"{path}: ворота пускают {limit} байт — шире предела API {api_limit} + конверт "
        f"{MULTIPART_ENVELOPE_BYTES} = {expected}: тело, которое API всё равно отвергнет, "
        f"ляжет в буфер nginx. Нужно «{wanted};»"
    )

    assert chain, f"{path}: ни одна location ворот не выбирается для пути"
    handler = chain[-1].directives.get(PROXY_PASS)
    upstream = chain[0].directives.get(PROXY_PASS)
    assert handler is not None, (
        f"{path}: location {' '.join(chain[-1].args)!r} получила предел, но сама не "
        f"проксирует — proxy_pass не наследуется вложенной location, и nginx отдаст путь "
        f"статике, а не API"
    )
    assert handler == upstream, (
        f"{path}: location {' '.join(chain[-1].args)!r} проксирует в {handler}, а ворота API "
        f"— в {upstream}"
    )


def test_the_large_body_is_opened_only_on_the_upload_routes() -> None:
    """U2. Все прочие пути контракта остаются на умолчании nginx — 1 МиБ.

    FastAPI читает тело до проверки сессии: большой предел на ``server`` или на всём
    ``/api/`` дал бы анонимному вызывающему память API на любой ручке.
    """
    server = _gate()
    others = [path for path in _contract_paths() if path not in UPLOAD_LIMITS]
    assert others, "в контракте нет путей, кроме ручек файлов: узлу нечего проверять"

    widened: dict[str, int] = {}
    for path in others:
        limit = effective_body_limit(server, _TEMPLATE.sub("0", path))
        if limit is not None and (limit == 0 or limit > NGINX_DEFAULT_BODY_BYTES):
            widened[path] = limit
    assert not widened, (
        f"большое тело открыто {len(widened)} путям из {len(others)}, которые файлов не "
        f"принимают (например, {sorted(widened)[:3]}): предел {DIRECTIVE} стоит шире двух "
        f"ручек стейджинга — на server или на location /api/"
    )


def test_every_multipart_route_of_the_contract_has_a_declared_api_limit() -> None:
    """U3. Перепись: множество ручек файлов контракта = множество ручек с пределом здесь."""
    multipart = {
        path
        for path, operations in _contract_paths().items()
        for operation in operations.values()
        if isinstance(operation, dict)
        and MULTIPART in operation.get("requestBody", {}).get("content", {})
    }
    assert multipart, "в контракте нет ни одной ручки multipart: перепись пуста"
    assert multipart == set(UPLOAD_LIMITS), (
        f"ручки файлов контракта {sorted(multipart)} не совпадают с ручками, чей предел "
        f"здесь объявлен {sorted(UPLOAD_LIMITS)}: новой ручке файла нужны её константа "
        f"предела в UPLOAD_LIMITS и location ворот"
    )


CANARY_CONF: Final = """
server {
    client_max_body_size 2m;   # уровень server
    add_header X-Canary "a { b } ; # не комментарий" always;
    set $api_upstream http://api:8000;
    location /api/ {
        proxy_pass http://api:8000;
        location = /api/big {
            client_max_body_size 20544k;
            proxy_pass http://api:8000;
        }
        location = /api/var { proxy_pass $api_upstream; }
    }
    location ^~ /static/ { client_max_body_size 0; }
    location @fallback { return 404; }
}
"""


def test_the_resolver_picks_the_location_nginx_would() -> None:
    """Канарейка разборщика: без неё U1–U2 зелены у разборщика, который не видит ничего."""
    server = the_server(parse(CANARY_CONF))
    assert server.directives["add_header"] == [("X-Canary", "a { b } ; # не комментарий", "always")]
    assert effective_body_limit(server, "/api/big") == 21_037_056
    assert effective_body_limit(server, "/api/big/more") == 2 * 1024**2
    assert effective_body_limit(server, "/api/other") == 2 * 1024**2
    assert effective_body_limit(server, "/static/x") == 0
    assert [location.args for location in location_chain(server, "/api/big")] == [
        ("/api/",),
        ("=", "/api/big"),
    ]
    # Адрес через переменную (D-11-45) — слово, а не синтаксис: `$` разборщик не съедает.
    assert server.directives["set"] == [("$api_upstream", "http://api:8000")]
    assert location_chain(server, "/api/var")[-1].directives[PROXY_PASS] == [("$api_upstream",)]
    assert effective_body_limit(server, "/api/var") == 2 * 1024**2
    bare = the_server(parse("server { location /api/ { proxy_pass http://api:8000; } }"))
    assert effective_body_limit(bare, "/api/documents/staging") is None
    with pytest.raises(UnsupportedLocation):
        location_chain(the_server(parse("server { location ~ ^/api/ { } }")), "/api/x")
    with pytest.raises(ValueError):
        parse("server { location /api/ { proxy_pass http://api:8000; }")
    assert size_bytes("20544k") == 21_037_056
    for value in (21_037_056, 1024**2, 1000):
        assert size_bytes(nginx_size(value)) == value
