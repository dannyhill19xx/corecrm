"""Критерий 9 § Phase 12.1 (`D-10-38`): каждый объявленный том отдан тому, кто в него пишет.

Свежий именованный том Docker заводит за ``root:root 0755``, а процессы бэкенда работают под
uid образа (``useradd --uid`` в ``deploy/Dockerfile.backend``). Кто первым смонтировал том —
решал случай: замер плана ``10-27`` — ``POST /api/imports/staging`` отвечал ``503`` на любой
файл, весь путь документов фазы 8 на таком контуре был мёртв, а починка была ручной
(``chown -R 10001:999``) — той, которой у заказчика не будет. Замер плана ``12.1-21`` на
образе до правки: свежий том ``0:0 755``, ``test -w`` от uid 10001 — код 1.

Лечение — одноразовый сервис :data:`INIT_SERVICE`: образ бэкенда, ``user: "0:0"``, без сети,
без секретов и без зависимостей, точка входа — сценарий :data:`INIT_SCRIPT`. Каждый процесс,
монтирующий именованный том НА ЗАПИСЬ, ждёт его ``condition: service_completed_successfully``,
и процесс рантайма остаётся не-root (критерий 22). Этот узел держит ОБЪЯВЛЕНИЕ поставки:

* сервис инициализации стоит в той форме, в какой ему можно доверить root (:func:`init_problems`);
* каждый писатель именованного тома ждёт его — кроме образов, отдающих свой том сами
  (:data:`SELF_OWNING`, строка с доводом); одноразовые глаголы обёртки, монтирующие том
  ``-v`` на запись, — тоже писатели (:data:`ONE_SHOT_WRITERS`), и ``--no-deps`` у них
  снял бы отдачу;
* перепись томов compose = перепись сценария: каждый том, который отдаётся, назван строкой
  ``give <том> <путь>`` сценария и смонтирован сервису инициализации по тому же пути — и
  ничего сверх этого.

Что лежит в томе ПОСЛЕ отдачи — владелец корня, запись от uid образа, чтение ФАЙЛА воркером
(uid 10002, `D-12.1-33`) — меряет ``slow``-узел ``tests/integration/test_volume_ownership.py`` в
собранном образе. Этот — его дешёвый страж в быстрой полосе.

``compose.yaml`` читается как текст разбором гейта поставки (``test_delivery_contract.py``):
PyYAML не объявлен ни в одной группе зависимостей, довод записан там.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tests.boundary.test_delivery_contract import (
    COMPOSE,
    REPO_ROOT,
    declared_services,
    service_block,
    without_comments,
)
from tests.boundary.test_tessdata_source import stages

#: Одноразовый сервис отдачи томов.
INIT_SERVICE: Final = "volumes"

#: Сценарий отдачи в дереве и его путь в образе бэкенда (точка входа сервиса).
INIT_SCRIPT: Final = REPO_ROOT / "deploy" / "volumes-init.sh"
INIT_ENTRYPOINT: Final = "/usr/local/bin/corecrm-volumes-init"

BACKEND_DOCKERFILE: Final = REPO_ROOT / "deploy" / "Dockerfile.backend"
WRAPPER: Final = REPO_ROOT / "bin" / "corecrm"

#: Условие, которым писатель ждёт отдачи: сервис ОТРАБОТАЛ и вышел кодом 0. ``service_started``
#: пропустил бы писателя к тому, пока сценарий ещё идёт, а упавший сценарий — не остановил бы.
COMPLETED: Final = "service_completed_successfully"

#: Образы, которые отдают свой том сами, — с доводом. Замер плана ``12.1-21`` (``docker image
#: inspect`` и тома контура разработки). Строка без довода — свалка: она не говорит, можно ли её
#: снять.
SELF_OWNING: Final[dict[str, str]] = {
    "db": (
        "postgres: точка входа образа идёт от root и сама отдаёт PGDATA пользователю postgres "
        "(docker-entrypoint.sh: find PGDATA ! -user postgres -exec chown postgres), затем gosu"
    ),
    "nats": (
        "образ nats без USER: брокер пишет JetStream-стор в /data от root, и свежий том от "
        "root — ровно его владелец (замер: corecrm_natsdata 0:0 755)"
    ),
    "dovecot": (
        "rootless-образ (USER vmail) с каталогом /srv/vmail в самом образе: свежий том Docker "
        "наполняет копией этого каталога вместе с владельцем (замер: corecrm_vmail 1000:1000 700)"
    ),
}

#: Сервисы, которым том на запись монтирует ОБЁРТКА (``dc run … -v "$volume:<путь>"``), а не
#: ``compose.yaml``, — с доводом. ``docker compose run`` поднимает зависимости сервиса, поэтому
#: ``depends_on`` у них — та же отдача, что у долгоживущих писателей.
ONE_SHOT_WRITERS: Final[dict[str, str]] = {
    "migrate": (
        "глаголы restore, storage relayout и tenant delete кладут и снимают байты тома documents "
        "владельцем базы в контейнере migrate; `up` зовёт перенос раскладки ДО подъёма сервисов"
    ),
}

#: Довод короче этого числа слов не называет причины. Порог — защита от «исключение 1».
MIN_REASON_WORDS: Final = 6

#: Ключ ``volumes:`` блока сервиса (отступ четыре пробела).
_MOUNTS_KEY: Final = re.compile(r"^ {4}volumes:\s*$")

#: Элемент списка монтирований короткой формы.
_MOUNT_ITEM: Final = re.compile(r'^ {6}-\s+"?(?P<value>[^"]+?)"?\s*$')

#: Именованный том: ``<том>:<путь>[:<режим>]``. Привязка каталога начинается с ``.``, ``/`` или
#: ``${`` и сюда не попадает.
_NAMED: Final = re.compile(
    r"^(?P<volume>[a-z][a-z0-9_-]*):(?P<target>/[^:]*)(?::(?P<mode>[a-z,]+))?$"
)

#: ``depends_on:`` блока сервиса и его элементы длинной формы.
_DEPENDS_KEY: Final = re.compile(r"^ {4}depends_on:\s*$")
_DEPENDENCY: Final = re.compile(r"^ {6}(?P<name>[a-z][a-z0-9_-]*):\s*$")
_CONDITION: Final = re.compile(r"^ {8}condition:\s*(?P<condition>\S+)\s*$")
_SHORT_DEPENDENCY: Final = re.compile(r"^ {6}-\s+(?P<name>[a-z][a-z0-9_-]*)\s*$")

#: Строка сценария, отдающая том: ``give <том> <путь>`` на верхнем уровне сценария.
_GIVE: Final = re.compile(r"^give\s+(?P<volume>[a-z][a-z0-9_-]*)\s+(?P<target>/\S+)\s*$")

#: Монтирование тома обёрткой на одноразовый запуск: ``-v "$volume:<путь>[:ro]"``.
_WRAPPER_MOUNT: Final = re.compile(r'-v\s+"\$volume:(?P<target>/[^":]+)(?P<ro>:ro)?"')

#: Сервис одноразового запуска — слово перед ``corecrm`` в строке ``dc run``.
_WRAPPER_SERVICE: Final = re.compile(r"\s(?P<service>[a-z][a-z0-9_-]*)\s+corecrm\b")

#: Пользователь образа: строка ``useradd`` с ``--uid`` (комментарии Dockerfile называют
#: ``useradd`` без него) — число и последнее слово команды, то есть имя.
_USERADD: Final = re.compile(
    r"useradd\b[^\n]*--uid\s+(?P<uid>\d+)[^\n]*\s(?P<name>[a-z][a-z0-9_-]*)\s*\\?$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Mount:
    """Именованный том, смонтированный сервису."""

    service: str
    volume: str
    target: str
    read_only: bool


def mounts(text: str, service: str) -> list[Mount]:
    """Именованные тома сервиса. Длинная форма — громкий отказ, а не тихий пропуск."""
    found: list[Mount] = []
    inside = False
    for line in without_comments(service_block(text, service)):
        if _MOUNTS_KEY.match(line):
            inside = True
            continue
        if not inside:
            continue
        item = _MOUNT_ITEM.match(line)
        if item is None:
            if line.strip():
                break
            continue
        value = item.group("value")
        assert not value.startswith(("type:", "source:", "target:")), (
            f"монтирование сервиса {service} длинной формы: {value!r} — разбор её не знает, "
            "и узел краснеет, а не пропускает том"
        )
        named = _NAMED.match(value)
        if named is None:
            continue
        mode = named.group("mode") or ""
        found.append(
            Mount(service, named.group("volume"), named.group("target"), "ro" in mode.split(","))
        )
    return found


def dependencies(text: str, service: str) -> dict[str, str | None]:
    """``depends_on`` сервиса: имя → условие (короткая форма — ``None``, то есть «стартовал»)."""
    found: dict[str, str | None] = {}
    inside = False
    current: str | None = None
    for line in without_comments(service_block(text, service)):
        if _DEPENDS_KEY.match(line):
            inside = True
            continue
        if not inside:
            continue
        if (short := _SHORT_DEPENDENCY.match(line)) is not None:
            found[short.group("name")] = None
            continue
        if (named := _DEPENDENCY.match(line)) is not None:
            current = named.group("name")
            found[current] = None
            continue
        if (condition := _CONDITION.match(line)) is not None and current is not None:
            found[current] = condition.group("condition")
            continue
        if line.strip() and not line.startswith(" " * 8):
            break
    return found


def script_gives(script: str) -> set[tuple[str, str]]:
    """Пары «том, путь» строк ``give`` сценария (комментарии сняты)."""
    return {
        (found.group("volume"), found.group("target"))
        for line in without_comments(script.splitlines())
        if (found := _GIVE.match(line.strip())) is not None
    }


def image_user(dockerfile: str) -> tuple[str, str]:
    """(имя, uid) пользователя образа из команды ``useradd`` Dockerfile."""
    found = _USERADD.search(dockerfile)
    assert found is not None, "Dockerfile не заводит пользователя useradd --uid"
    return found.group("name"), found.group("uid")


def wrapper_writers(wrapper: str) -> dict[str, list[str]]:
    """Сервис → строки ``dc run`` обёртки, монтирующие ей том ``$volume`` НА ЗАПИСЬ."""
    found: dict[str, list[str]] = {}
    for line in without_comments(wrapper.splitlines()):
        if "dc run" not in line:
            continue
        written = [m for m in _WRAPPER_MOUNT.finditer(line) if m.group("ro") is None]
        if not written:
            continue
        service = _WRAPPER_SERVICE.search(line)
        assert service is not None, f"строка обёртки без сервиса перед corecrm: {line.strip()!r}"
        found.setdefault(service.group("service"), []).append(line.strip())
    return found


def _reason_problems(census: dict[str, str], what: str) -> list[str]:
    return [
        f"{what} {name}: довод короче {MIN_REASON_WORDS} слов — {reason!r}"
        for name, reason in census.items()
        if len(reason.split()) < MIN_REASON_WORDS
    ]


def init_problems(text: str, script: str, dockerfile: str) -> list[str]:
    """Чем сервис инициализации отступает от формы, в которой ему можно доверить root."""
    if INIT_SERVICE not in declared_services(text):
        return [f"сервиса {INIT_SERVICE!r} в compose.yaml нет — тома никто не отдаёт писателям"]
    block = [line.strip() for line in without_comments(service_block(text, INIT_SERVICE))]
    problems: list[str] = []
    wanted = (
        "image: *backend-image",
        "pull_policy: never",
        'user: "0:0"',
        f'entrypoint: ["{INIT_ENTRYPOINT}"]',
        "network_mode: none",
        'restart: "no"',
    )
    problems += [f"{INIT_SERVICE}: нет строки `{line}`" for line in wanted if line not in block]
    forbidden = ("depends_on:", "secrets:", "ports:", "command:", "environment:", "profiles:")
    problems += [
        f"{INIT_SERVICE}: секция `{key}` — сервису с root она не нужна"
        for key in forbidden
        if any(line.startswith(key) for line in block)
    ]
    runtime = [stage for stage in stages(dockerfile) if stage.name == "runtime"]
    instructions = runtime[0].instructions if len(runtime) == 1 else ()
    if f"COPY deploy/volumes-init.sh {INIT_ENTRYPOINT}" not in instructions:
        problems.append(f"runtime-стадия Dockerfile.backend не кладёт сценарий в {INIT_ENTRYPOINT}")
    if not any(
        i.startswith("RUN") and "chmod 0755" in i and INIT_ENTRYPOINT in i for i in instructions
    ):
        problems.append(f"runtime-стадия не ставит {INIT_ENTRYPOINT} режим 0755")
    raw = script.encode("utf-8")
    if not raw.isascii():
        problems.append("сценарий не ASCII")
    if b"\r" in raw:
        problems.append("сценарий с CR: `sh\\r` в образе не исполнится")
    lines = script.splitlines()
    if not lines or lines[0] != "#!/bin/sh":
        problems.append(f"первая строка сценария не `#!/bin/sh`: {lines[:1]}")
    if "set -eu" not in lines:
        problems.append("сценарий без `set -eu`: упавший шаг не остановил бы писателей")
    code = "\n".join(without_comments(lines))
    for pattern, why in (
        (r"\bchown\s+-R\b", "chown -R перебирает содержимое — копия каждого файла"),
        (r"\bchmod\s+-R\b", "chmod -R без отбора меняет и то, что уже верно"),
        (r"\[\[|\bfunction\b|\blocal\b", "не POSIX sh"),
        (r"\b(?:curl|wget|nc)\b", "сеть сценарию не нужна"),
    ):
        if re.search(pattern, code):
            problems.append(f"сценарий: {why}")
    name, _ = image_user(dockerfile)
    if not re.search(rf"^user={re.escape(name)}$", code, re.MULTILINE):
        problems.append(f"сценарий не отдаёт тома пользователю образа `{name}` (user={name})")
    return problems


def writer_problems(text: str, wrapper: str, script: str) -> list[str]:
    """Чем перепись писателей томов расходится с отдачей (пусто — ничем)."""
    services = [name for name in declared_services(text) if name != INIT_SERVICE]
    problems = _reason_problems(SELF_OWNING, "SELF_OWNING")
    problems += _reason_problems(ONE_SHOT_WRITERS, "ONE_SHOT_WRITERS")
    written = [m for name in services for m in mounts(text, name) if not m.read_only]
    owners = {m.service for m in written}
    problems += [
        f"SELF_OWNING {name}: сервис не пишет ни одного именованного тома — строка устарела"
        for name in SELF_OWNING
        if name not in owners
    ]
    given: set[tuple[str, str]] = set()
    for mount in written:
        if mount.service in SELF_OWNING:
            continue
        given.add((mount.volume, mount.target))
        condition = dependencies(text, mount.service).get(INIT_SERVICE, "нет")
        if condition != COMPLETED:
            problems.append(
                f"{mount.service} пишет том {mount.volume} ({mount.target}), а отдачи "
                f"{INIT_SERVICE!r} не ждёт: depends_on.{INIT_SERVICE} = {condition!r}, "
                f"нужно {COMPLETED}"
            )
    one_shot = wrapper_writers(wrapper)
    problems += [
        f"ONE_SHOT_WRITERS {name}: обёртка не монтирует ему том на запись — строка устарела"
        for name in ONE_SHOT_WRITERS
        if name not in one_shot
    ]
    init_mounts = mounts(text, INIT_SERVICE)
    init_targets = {m.target: m.volume for m in init_mounts}
    for service, lines in sorted(one_shot.items()):
        if service not in ONE_SHOT_WRITERS:
            problems.append(f"обёртка монтирует том на запись сервису {service}, а перепись молчит")
        condition = dependencies(text, service).get(INIT_SERVICE, "нет")
        if condition != COMPLETED:
            problems.append(
                f"{service} получает том на запись от обёртки, а отдачи не ждёт: "
                f"depends_on.{INIT_SERVICE} = {condition!r}"
            )
        for line in lines:
            if "--no-deps" in line:
                problems.append(f"--no-deps снимает отдачу тома: {line}")
            for found in _WRAPPER_MOUNT.finditer(line):
                if found.group("ro") is None and found.group("target") not in init_targets:
                    problems.append(
                        f"обёртка пишет в {found.group('target')}, а {INIT_SERVICE} его не отдаёт"
                    )
    shown = {(m.volume, m.target) for m in init_mounts}
    if any(m.read_only for m in init_mounts):
        problems.append(f"{INIT_SERVICE} монтирует том только на чтение — отдать его нельзя")
    if shown != given:
        problems.append(
            f"тома сервиса {INIT_SERVICE} {sorted(shown)} != тома писателей {sorted(given)}"
        )
    named = script_gives(script)
    if named != shown:
        problems.append(
            f"строки give сценария {sorted(named)} != тома {INIT_SERVICE} {sorted(shown)}"
        )
    return problems


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


def test_the_init_service_is_one_shot_root_without_network_and_ships_its_script() -> None:
    """``volumes``: образ поставки, root, без сети, секретов и зависимостей; сценарий в образе."""
    problems = init_problems(_read(COMPOSE), _read(INIT_SCRIPT), _read(BACKEND_DOCKERFILE))
    assert problems == [], "сервис инициализации томов не в той форме:\n  - " + "\n  - ".join(
        problems
    )


def test_every_writer_of_a_named_volume_waits_for_the_init_service() -> None:
    """Писатель тома ждёт отдачи ``service_completed_successfully``; перепись = сценарий."""
    problems = writer_problems(_read(COMPOSE), _read(WRAPPER), _read(INIT_SCRIPT))
    assert problems == [], (
        "том поставки достаётся писателю случаем, а не отдачей (D-10-38, критерий 9):\n  - "
        + "\n  - ".join(problems)
    )


def test_the_worker_reads_the_documents_volume_and_never_writes_it() -> None:
    """Воркер (uid 10002) байтов не пишет (поправка 14 RESEARCH, ``grep worker/src``): том ему
    смонтирован только на чтение, и в перепись писателей он не входит по построению."""
    worker = [m for m in mounts(_read(COMPOSE), "worker") if m.volume == "documents"]
    assert worker and all(m.read_only for m in worker), (
        f"воркер монтирует documents не только на чтение: {worker}"
    )


# ---------------------------------------------------------------------------
# Канарейка разбора — без Docker
# ---------------------------------------------------------------------------

_CANARY_COMPOSE: Final = """\
services:
  db:
    image: postgres
    volumes:
      - pgdata:/var/lib/postgresql
  nats:
    image: nats
    volumes:
      - natsdata:/data
  dovecot:
    image: dovecot
    volumes:
      - vmail:/srv/vmail
  volumes:
    image: *backend-image
    volumes:
      - "documents:/var/lib/corecrm/documents"
  migrate:
    image: *backend-image
    depends_on:
      db:
        condition: service_healthy
      volumes:
        condition: service_completed_successfully
  api:
    image: *backend-image
    volumes:
      - "documents:/var/lib/corecrm/documents"
    depends_on:
      volumes:
        condition: service_completed_successfully
  worker:
    image: worker
    volumes:
      - "${CORECRM_MODELS_DIR:-./models}:/models:ro"
      - "documents:/var/lib/corecrm/documents:ro"
volumes:
  pgdata: {}
"""

_CANARY_WRAPPER: Final = """\
cmd_restore() {
    with_run_journal dc run --rm -v "$volume:/var/lib/corecrm/documents" migrate corecrm restore
}
cmd_backup() {
    with_run_journal dc run --rm -v "$volume:/var/lib/corecrm/documents:ro" migrate corecrm backup
}
"""

_CANARY_SCRIPT: Final = (
    "#!/bin/sh\nset -eu\nuser=corecrm\ngive documents /var/lib/corecrm/documents\n"
)


def test_the_census_rule_reads_a_clean_delivery_and_names_each_breach() -> None:
    """Чистая поставка — ни одного отказа; каждая порча — свой отказ. Без канарейки зелёный
    узел мог бы значить «разбор ничего не нашёл»."""
    assert writer_problems(_CANARY_COMPOSE, _CANARY_WRAPPER, _CANARY_SCRIPT) == []
    breaches = {
        "api без зависимости": (
            _CANARY_COMPOSE.replace(
                "  api:\n    image: *backend-image\n    volumes:\n"
                '      - "documents:/var/lib/corecrm/documents"\n    depends_on:\n'
                "      volumes:\n        condition: service_completed_successfully\n",
                "  api:\n    image: *backend-image\n    volumes:\n"
                '      - "documents:/var/lib/corecrm/documents"\n',
            ),
            _CANARY_WRAPPER,
            _CANARY_SCRIPT,
        ),
        "условие started": (
            _CANARY_COMPOSE.replace(
                "      volumes:\n        condition: service_completed_successfully\n  api:",
                "      volumes:\n        condition: service_started\n  api:",
            ),
            _CANARY_WRAPPER,
            _CANARY_SCRIPT,
        ),
        "воркер на запись": (
            _CANARY_COMPOSE.replace(
                "documents:/var/lib/corecrm/documents:ro", "documents:/var/lib/corecrm/documents"
            ),
            _CANARY_WRAPPER,
            _CANARY_SCRIPT,
        ),
        "сценарий молчит о томе": (_CANARY_COMPOSE, _CANARY_WRAPPER, "#!/bin/sh\nset -eu\n"),
        "лишний том в сценарии": (
            _CANARY_COMPOSE,
            _CANARY_WRAPPER,
            _CANARY_SCRIPT + "give vmail /srv/vmail\n",
        ),
        "одноразовый глагол с --no-deps": (
            _CANARY_COMPOSE,
            _CANARY_WRAPPER.replace("dc run --rm -v", "dc run --rm --no-deps -v", 1),
            _CANARY_SCRIPT,
        ),
        "обёртка пишет без строки переписи": (
            _CANARY_COMPOSE,
            _CANARY_WRAPPER
            + 'x() {\n    dc run --rm -v "$volume:/var/lib/corecrm/documents" api corecrm x\n}\n',
            _CANARY_SCRIPT,
        ),
    }
    for name, (compose, wrapper, script) in breaches.items():
        assert (
            compose != _CANARY_COMPOSE or wrapper != _CANARY_WRAPPER or script != _CANARY_SCRIPT
        ), name
        assert writer_problems(compose, wrapper, script), f"порча «{name}» не дала отказа"
    long_form = _CANARY_COMPOSE.replace(
        '      - "documents:/var/lib/corecrm/documents"\n    depends_on',
        "      - type: volume\n    depends_on",
        1,
    )
    try:
        writer_problems(long_form, _CANARY_WRAPPER, _CANARY_SCRIPT)
    except AssertionError as loud:
        assert "длинной формы" in str(loud), loud
    else:
        raise AssertionError("длинная форма монтирования прошла молча")


def test_the_census_rows_name_their_reasons() -> None:
    """Строки переписи с доводом; имена — реальные сервисы поставки."""
    services = set(declared_services(_read(COMPOSE)))
    assert set(SELF_OWNING) <= services, sorted(set(SELF_OWNING) - services)
    assert set(ONE_SHOT_WRITERS) <= services, sorted(set(ONE_SHOT_WRITERS) - services)
    assert not _reason_problems(SELF_OWNING, "SELF_OWNING")
    assert not _reason_problems(ONE_SHOT_WRITERS, "ONE_SHOT_WRITERS")


def _unused(_: Iterable[str]) -> None:  # pragma: no cover - удерживает импорт для mypy
    return None
