"""D-11-45 (критерий 12 § Phase 12.1): ворота поставки разрешают имя ``api`` на каждый запрос.

Ворота — nginx образа ``web`` (``deploy/nginx.conf``). До плана ``12.1-02`` все четыре
``proxy_pass`` называли адрес литералом ``http://api:8000``, и ``resolver`` в файле не было.
Такое имя nginx разрешает ОДИН раз, при старте, и держит адрес до перезапуска. Замер плана
``11-20``: после пересоздания ``api`` (адрес ``172.23.0.5`` → ``172.23.0.4``) каждый ``/api/*``
получал 502, в журнале ``web`` — ``connect() failed (113: Host is unreachable)``, а сам ``web``
оставался ``healthy``: его проверка здоровья спрашивает статику. Чинил только
``docker restart corecrm-web-1``.

ЧТО ДЕЛАЕТ ИМЯ «НА ЗАПРОС»
-------------------------

Три условия, и узел держит каждое:

1. **``proxy_pass`` через переменную.** Когда адрес собран из переменной, nginx не разрешает
   имя при старте, а спрашивает ``resolver`` при запросе. Литерал ``http://api…`` в любой
   ``proxy_pass`` возвращает резолв при старте — для этой ``location``.
2. **Одна ``set`` на уровне ``server``.** Директивы модуля rewrite вложенной ``location`` не
   наследуются: ``set`` во внешней ``location /api/`` не дошла бы до вложенных
   ``= /api/documents/staging`` и ``= /api/imports/staging``. Rewrite-фаза уровня ``server``
   исполняется для каждого запроса ДО выбора ``location``, поэтому переменная есть везде.
3. **``resolver`` — встроенный DNS Docker ``127.0.0.11``, единственный.** Внешнего резолвера у
   ворот нет (T-12.1-02-02). ``valid=`` ограничивает окно, в котором после пересоздания
   ``api`` nginx ещё помнит прежний адрес; ``ipv6=off`` — сеть контура только IPv4.

ФОРМА URI (T-12.1-02-03)
------------------------

В ``/api/`` и вложенных переменная — без URI-части, и значение ``set`` — адрес без
завершающего ``/``: nginx передаёт исходный URI как есть, ровно как прежний литерал. Слеш в
значении переменной заменил бы URI каждого запроса на ``/``. ``/healthz`` проксирует ровно
в ``/healthz``.

Разборщик — тот же, что у узла предела тела ``test_delivery_body_limit.py`` (импорт, не копия):
его канарейка доказывает, что он видит директивы по месту.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final

import pytest

from tests.boundary.test_delivery_body_limit import (
    NGINX_CONF,
    PROXY_PASS,
    UPLOAD_LIMITS,
    Block,
    parse,
    the_server,
)

RESOLVER: Final = "resolver"
SET: Final = "set"

#: Встроенный DNS Docker: отвечает в пользовательской сети проекта compose именами сервисов.
DOCKER_DNS: Final = "127.0.0.11"

#: Переменная адреса API: её значение ставит одна ``set`` уровня ``server``.
UPSTREAM_VARIABLE: Final = "$api_upstream"

#: Адрес API в сети контура: имя сервиса ``api`` из ``compose.yaml`` и порт uvicorn. Без
#: завершающего ``/`` — иначе URI каждого запроса заменился бы на ``/`` (T-12.1-02-03).
API_ADDRESS: Final = "http://api:8000"

#: Самое широкое окно, в котором nginx после пересоздания ``api`` ещё шлёт запросы на прежний
#: адрес. Строка ожиданий RUNBOOK («Обновление версии и откат») называет это число; шире —
#: только осознанно, правкой узла.
MAX_VALID_SECONDS: Final = 10

#: ``proxy_pass`` каждой ``location`` ворот API: все через переменную. Пути стейджинга —
#: из маршрутизаторов (``UPLOAD_LIMITS`` узла предела тела), а не набраны заново.
EXPECTED_PROXY: Final[dict[tuple[str, ...], str]] = {
    ("/api/",): UPSTREAM_VARIABLE,
    **{("=", path): UPSTREAM_VARIABLE for path in UPLOAD_LIMITS},
    ("=", "/healthz"): f"{UPSTREAM_VARIABLE}/healthz",
}

_TIME: Final = re.compile(r"(\d+)(ms|s|m|h)?")
_TIME_UNITS: Final = {"ms": 0.001, "s": 1, "": 1, "m": 60, "h": 3600}


def _seconds(text: str) -> float:
    """Время nginx (``10s``, ``500ms``, ``1m``, ``30``) в секундах; иная запись — отказ."""
    match = _TIME.fullmatch(text)
    if match is None:
        raise ValueError(f"не время nginx (узел знает ms/s/m/h): {text!r}")
    return int(match.group(1)) * _TIME_UNITS[match.group(2) or ""]


def _blocks(block: Block) -> Iterator[Block]:
    """Все блоки под ``block`` — вглубь, в порядке файла."""
    for child in block.children:
        yield child
        yield from _blocks(child)


def _where(block: Block) -> str:
    return f"{block.name} {' '.join(block.args)}".strip()


def resolver_violations(server: Block) -> list[str]:
    """Нарушения резолвера ворот; пустой список — имя ``api`` спрашивается у DNS Docker."""
    problems: list[str] = []
    for nested in _blocks(server):
        if RESOLVER in nested.directives:
            problems.append(
                f"{_where(nested)!r}: свой {RESOLVER} перекрывает резолвер server — "
                f"резолвер у ворот один, на уровне server"
            )
    declared = server.directives.get(RESOLVER, [])
    if not declared:
        problems.append(
            f"в server нет {RESOLVER}: proxy_pass через переменную спросить имя не у кого, а "
            f"литерал nginx разрешает один раз при старте — после пересоздания api каждый "
            f"/api/* получает 502, пока web не перезапустят (D-11-45). Нужно "
            f"«{RESOLVER} {DOCKER_DNS} valid={MAX_VALID_SECONDS}s ipv6=off;»"
        )
        return problems
    if len(declared) > 1:
        problems.append(f"{RESOLVER} объявлен в server {len(declared)} раз — nginx -t откажет")
        return problems
    (args,) = declared
    addresses = [arg for arg in args if "=" not in arg]
    parameters = dict(arg.split("=", 1) for arg in args if "=" in arg)
    if addresses != [DOCKER_DNS]:
        problems.append(
            f"{RESOLVER} спрашивает {addresses}, а не только встроенный DNS Docker {DOCKER_DNS}: "
            f"имя сервиса api знает лишь он, внешнему резолверу ворота имён не отдают"
        )
    valid = parameters.get("valid")
    if valid is None:
        problems.append(
            f"{RESOLVER} без valid=: nginx держит адрес api столько, сколько велит ответ DNS, "
            f"и окно после пересоздания api не ограничено. Нужно valid={MAX_VALID_SECONDS}s"
        )
    elif _seconds(valid) > MAX_VALID_SECONDS:
        problems.append(
            f"{RESOLVER} valid={valid}: после пересоздания api запросы до {valid} уходят на "
            f"прежний адрес и получают 502 — окно шире {MAX_VALID_SECONDS} с"
        )
    if parameters.get("ipv6") != "off":
        problems.append(f"{RESOLVER} без ipv6=off: сеть контура — IPv4, AAAA спрашивать незачем")
    return problems


def upstream_violations(server: Block) -> list[str]:
    """Нарушения адреса API; пустой список — каждая ``proxy_pass`` разрешает имя на запрос."""
    problems: list[str] = []
    variable_sets = [
        (block, args)
        for block in (server, *_blocks(server))
        for args in block.directives.get(SET, [])
        if args[:1] == (UPSTREAM_VARIABLE,)
    ]
    wanted_set = f"{SET} {UPSTREAM_VARIABLE} {API_ADDRESS};"
    if [(block is server, args) for block, args in variable_sets] != [
        (True, (UPSTREAM_VARIABLE, API_ADDRESS))
    ]:
        found = [f"{_where(block)!r}: {' '.join(args)}" for block, args in variable_sets]
        problems.append(
            f"{UPSTREAM_VARIABLE} {f'ставится в {found}' if found else 'не ставится нигде'}; "
            f"нужна ровно одна «{wanted_set}» на уровне server: set вложенной location не "
            f"наследуется, а значение со слешем или путём подменило бы URI каждого запроса"
        )

    proxied: dict[tuple[str, ...], list[str]] = {}
    for block in _blocks(server):
        for args in block.directives.get(PROXY_PASS, []):
            proxied.setdefault(block.args, []).append(args[0] if args else "")
    for where, targets in proxied.items():
        for target in targets:
            if target != UPSTREAM_VARIABLE and not target.startswith(f"{UPSTREAM_VARIABLE}/"):
                problems.append(
                    f"location {' '.join(where)!r}: proxy_pass {target} — имя в литерале nginx "
                    f"разрешает один раз при старте (D-11-45); нужно proxy_pass {UPSTREAM_VARIABLE}"
                )
    for where, wanted in EXPECTED_PROXY.items():
        if proxied.get(where) != [wanted]:
            problems.append(
                f"location {' '.join(where)!r}: proxy_pass {proxied.get(where)}, ожидалось "
                f"ровно [{wanted!r}]"
            )
    return problems


def _gate() -> Block:
    return the_server(parse(NGINX_CONF.read_text("utf-8")))


def test_the_gate_asks_docker_dns_for_the_api_name() -> None:
    """R1. У ворот один ``resolver`` — встроенный DNS Docker, с ``valid=`` и ``ipv6=off``."""
    problems = resolver_violations(_gate())
    assert not problems, "\n".join(["deploy/nginx.conf:", *problems])


def test_every_proxy_pass_of_the_gate_resolves_the_api_name_per_request() -> None:
    """R2. Все четыре ``proxy_pass`` — через ``$api_upstream``, заданную один раз в ``server``."""
    problems = upstream_violations(_gate())
    assert not problems, "\n".join(["deploy/nginx.conf:", *problems])


#: Прежняя форма ворот: литерал в каждой ``proxy_pass`` и ни одного ``resolver``.
STATIC_CONF: Final = """
server {
    location /api/ {
        proxy_pass http://api:8000;
        location = /api/documents/staging { proxy_pass http://api:8000; }
        location = /api/imports/staging { proxy_pass http://api:8000; }
    }
    location = /healthz { proxy_pass http://api:8000/healthz; }
}
"""

#: Верная форма — относительно неё канарейки ниже ломают по одному условию.
GOOD_CONF: Final = """
server {
    resolver 127.0.0.11 valid=10s ipv6=off;
    set $api_upstream http://api:8000;
    location /api/ {
        proxy_pass $api_upstream;
        location = /api/documents/staging { proxy_pass $api_upstream; }
        location = /api/imports/staging { proxy_pass $api_upstream; }
    }
    location = /healthz { proxy_pass $api_upstream/healthz; }
}
"""


def test_the_static_gate_is_named_for_both_defects() -> None:
    """Канарейка: прежняя конфигурация — нет ``resolver`` И литерал в каждой ``proxy_pass``."""
    static = the_server(parse(STATIC_CONF))
    resolver = resolver_violations(static)
    upstream = upstream_violations(static)
    assert len(resolver) == 1 and f"в server нет {RESOLVER}" in resolver[0], resolver
    literal = [line for line in upstream if f"proxy_pass {API_ADDRESS}" in line]
    assert len(literal) == len(EXPECTED_PROXY), upstream
    assert any(f"{UPSTREAM_VARIABLE} не ставится нигде" in line for line in upstream), upstream
    good = the_server(parse(GOOD_CONF))
    assert resolver_violations(good) == [] and upstream_violations(good) == []


@pytest.mark.parametrize(
    ("before", "after", "named"),
    [
        ("resolver 127.0.0.11 valid=10s", "resolver 127.0.0.11 8.8.8.8 valid=10s", "8.8.8.8"),
        ("resolver 127.0.0.11 valid=10s ipv6=off", "resolver 127.0.0.11 ipv6=off", "без valid="),
        ("valid=10s", "valid=1m", "valid=1m"),
        ("valid=10s ipv6=off", "valid=10s", "без ipv6=off"),
        ("location = /healthz {", "location = /healthz { resolver 1.1.1.1;", "перекрывает"),
        ("set $api_upstream http://api:8000;", "set $api_upstream http://api:8000/;", "ставится"),
        ("    set $api_upstream http://api:8000;\n", "", "не ставится нигде"),
        ("location /api/ {", "location /api/ { set $api_upstream http://api:8000;", "ставится"),
        ("proxy_pass $api_upstream/healthz;", "proxy_pass $api_upstream;", "/healthz"),
        (
            "location = /api/imports/staging { proxy_pass $api_upstream; }",
            "location = /api/imports/staging { proxy_pass http://api:8000; }",
            "/api/imports/staging",
        ),
        (
            "location = /api/documents/staging { proxy_pass $api_upstream; }",
            "location = /api/documents/staging { }",
            "/api/documents/staging",
        ),
    ],
)
def test_every_condition_of_the_node_actually_catches(before: str, after: str, named: str) -> None:
    """Канарейки по одному условию: каждое ломает ровно верную форму и называется."""
    assert GOOD_CONF.count(before) == 1, f"канарейка не нашла {before!r} в верной форме"
    server = the_server(parse(GOOD_CONF.replace(before, after)))
    problems = resolver_violations(server) + upstream_violations(server)
    assert problems, f"узел не заметил {after!r}"
    assert any(named in line for line in problems), problems


def test_time_values_are_read_as_nginx_reads_them() -> None:
    assert [_seconds(value) for value in ("10s", "30", "1m", "500ms", "1h")] == [
        10,
        30,
        60,
        0.5,
        3600,
    ]
    with pytest.raises(ValueError):
        _seconds("1m30s")
