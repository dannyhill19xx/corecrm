"""OPS-06, TENANT-01: поверхность вкладки «Здоровье» и имя контура на двух ручках.

Три предмета, по задаче плана ``11-11`` на каждый:

1. **Право до домена** (задача 1). ``GET /api/settings/health`` отдаёт пять
   разделов тому, у кого есть ``contour:read``, и ``403`` всем остальным, причём
   отказ не стоит ни одного запроса в базу. Порядок проверяется ПОДМЕНОЙ фабрики
   соединения, а не временем ответа: время зелено у медленного отказа и красно
   на нагруженной машине.
2. **Одно имя контура** (задача 2). ``GET /api/me`` несёт ``tenant_name``, и это
   то же значение, что строка «Тенант» вкладки «Агент». Совпадение утверждается
   на ДВУХ тенантах профиля ``isolation``: на одном оно зелено и у ручки,
   отдающей литерал.
3. **Контракт ответа** (задача 3). Ни адреса, ни DSN, ни имени сервиса, ни
   переменной окружения — двумя узлами (исходник и сериализованный ответ) с ОДНИМ
   списком игл; необязательных ключей нет; ноль и ``null`` доезжают до JSON
   разными значениями.

Фикстуры входа взяты у ``test_auth``, контур с доменной уборкой — у ``test_bus``,
дверь журнала — у ``test_contour_health``: вторая копия онбординга или записи
отказа разошлась бы с первой молча (довод ``test_system_version.py``).
"""

from __future__ import annotations

import ast
import json
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, get_args

import psycopg
import pytest
from fastapi.routing import APIRoute
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api import health as health_api
from corecrm.api.app import create_app
from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.app.commands.tenant_create import CONTOUR_NAME_MAX
from corecrm.app.failures import FAILURES
from corecrm.app.health import HEALTH_COMPONENTS, HEALTH_STATE_KEYS
from corecrm.app.messenger.stub import ChannelStubReason
from corecrm.app.queries import health as health_query
from corecrm.app.queries.health import ERRORS_WINDOW_DAYS, ContourHealthView, EngineModel
from corecrm.domain.access import capability
from corecrm.seed import generator
from corecrm.seed.profiles import NEIGHBOUR_TENANT_SLUG, SEED_TENANT_SLUG, profile_named
from corecrm.settings import get_settings
from tests.boundary.test_capability_completeness import (
    AWAITING_A_COMMAND,
    capabilities_of_surfaces,
)
from tests.boundary.test_delivery_contract import REPO_ROOT, declared_services
from tests.boundary.test_openapi_contract import COMMITTED_DOCUMENT, _in_dispatch_order
from tests.integration import (
    test_agent_shadow,
    test_auth,
    test_bus,
    test_contour_health,
    test_engine_probe,
    test_tenant_isolation_seed,
)
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import TEST_MASTER_SEED, laid_tenant

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
contour = test_auth.contour
client = test_auth.client
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
worker_double = test_engine_probe.worker_double

pytestmark = [pytest.mark.db]

#: Адрес поверхности. Одной константой: узлы права, контракта и ответа обязаны
#: спрашивать одну и ту же ручку.
HEALTH_PATH: Final = "/api/settings/health"

#: Право вкладки — литералом, как его объявляет модуль поверхности.
CONTOUR_READ: Final = capability("contour:read")

#: Ключи ответа целиком. НАБОР, а не наличие: поле, добавленное «заодно», обязано
#: ронять узел, а не приезжать молча (довод ``VERSION_KEYS``).
VIEW_KEYS: Final = frozenset(
    {"as_of", "errors_window_days", "queues", "passes", "channels", "engine", "errors"}
)

#: Исходник поверхности — узлы задачи 3 читают ЕГО, а не докстроку о нём.
HEALTH_API_SOURCE: Final[Path] = Path(health_api.__file__)


async def _capabilities_of(http: AsyncClient) -> list[str]:
    """Права вошедшего по ``/api/me`` — предпосылка узлов права."""
    response = await http.get("/api/me")
    assert response.status_code == 200, response.text
    granted: list[str] = response.json()["capabilities"]
    return granted


# ---------------------------------------------------------------------------
# Задача 1: право до домена
# ---------------------------------------------------------------------------


def test_the_surface_declares_the_contour_capability_by_a_literal() -> None:
    """Гейт полноты прав видит поверхность: ``capability("contour:read")`` — в ``health.py``.

    Читатель гейта отбирает ВЫЗОВ фабрики с литералом, а не имя константы, —
    право, импортированное из домена, этот читатель пропустил бы, и
    ``contour:read`` снова числилось бы декоративным.
    """
    surfaces = capabilities_of_surfaces()
    assert surfaces.get(CONTOUR_READ) == [HEALTH_API_SOURCE.name], (
        f"право contour:read требуют {surfaces.get(CONTOUR_READ)}, а ожидался ровно "
        f"{HEALTH_API_SOURCE.name}: поверхность вкладки «Здоровье» объявляет право литералом"
    )
    assert CONTOUR_READ not in AWAITING_A_COMMAND, (
        "contour:read всё ещё в AWAITING_A_COMMAND, хотя поверхность появилась: "
        "список ожидающих начал прикрывать настоящее требование"
    )


def test_the_route_answers_with_the_view_of_the_query_and_not_a_model_of_its_own() -> None:
    """Модель ответа ручки — ``ContourHealthView`` запроса, а не вторая модель в ``api/``.

    Вторая модель была бы местом, где поле вычисляется ЗДЕСЬ, — то есть вторым
    домом классификации, против которого написан ``classify`` (P11-04).
    """
    # Развёрнутый обход: подключённый роутер лежит в `routes` обёрткой, и плоский
    # обход не видит ни одного маршрута `/api/…` (FastAPI 0.141).
    routes = [
        route
        for route in _in_dispatch_order(create_app().routes)
        if isinstance(route, APIRoute)
        and route.path == HEALTH_PATH
        and "GET" in (route.methods or set())
    ]
    assert len(routes) == 1, f"маршрутов GET {HEALTH_PATH}: {len(routes)}"
    model = routes[0].response_model
    assert model is ContourHealthView, (
        f"ручка отвечает моделью {model!r}, а не видом запроса ContourHealthView: "
        "поле, собранное в api/, — второй дом классификации"
    )


async def test_the_admin_gets_five_sections_by_the_contour_capability(
    client: AsyncClient, domain: Contour
) -> None:
    """Человек с правом получает ``200``, момент, срок ошибок и пять разделов."""
    await login(client, domain.admin)
    assert str(CONTOUR_READ) in await _capabilities_of(client), (
        "предпосылка: у администратора контура нет contour:read — узел проверял бы не то"
    )

    response = await client.get(HEALTH_PATH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == VIEW_KEYS, f"ключи ответа {sorted(body)}, ожидались {sorted(VIEW_KEYS)}"
    assert body["as_of"], "ответ без момента: строка «Данные на …» стала бы неправдой"
    assert body["errors_window_days"] == ERRORS_WINDOW_DAYS
    assert [row["key"] for row in body["queues"] + body["passes"]] == [
        component.key
        for section in ("queue", "pass")
        for component in HEALTH_COMPONENTS
        if component.section == section
    ], "строки компонентов разошлись с порядком реестра"


async def test_a_person_without_the_capability_is_forbidden_and_not_given_an_empty_section(
    client: AsyncClient, domain: Contour
) -> None:
    """Без ``contour:read`` — ``403`` с общим текстом отказа, а не пустой раздел.

    Это СОСТОЯНИЕ, а не отказ (P11-02): вкладки у такого человека не будет вовсе,
    и экран молчит о ней целиком. Пустой раздел сказал бы «у контура всё тихо».
    """
    await login(client, domain.manager)
    assert str(CONTOUR_READ) not in await _capabilities_of(client), (
        "предпосылка: у менеджера есть contour:read — отказ не наблюдается"
    )

    response = await client.get(HEALTH_PATH)

    assert response.status_code == 403, response.text
    assert response.json() == {"detail": FORBIDDEN_DETAIL}


async def test_the_forbidden_answer_costs_no_database_request(
    client: AsyncClient, domain: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отказ не стоит запроса в БД — подменённая фабрика соединения НЕ вызвана.

    Подменяется имя ``get_database`` в модуле ручки: сессию резолвит зависимость
    (``api/deps.py``), и её обращения к базе — цена входа, а не отказа. Вторая
    половина — канарейка: тот же подменённый путь у человека С правом вызван ровно
    один раз, иначе первая половина была бы зелена у подмены мимо пути.
    """
    real = health_api.get_database
    calls: list[str] = []

    def recording() -> Any:
        calls.append("get_database")
        return real()

    monkeypatch.setattr(health_api, "get_database", recording)

    # P5 (план 11-25): отказ не стоит и ПРОБЫ движка — сетевого хода к воркеру. Та же
    # подмена имени в модуле ручки, та же канарейка у человека с правом.
    real_probe = health_api.engine_answers
    probes: list[str] = []

    async def recording_probe() -> bool:
        probes.append("engine_answers")
        return await real_probe()

    monkeypatch.setattr(health_api, "engine_answers", recording_probe)

    await login(client, domain.manager)
    refused = await client.get(HEALTH_PATH)
    assert refused.status_code == 403, refused.text
    assert calls == [], (
        f"отказ в праве contour:read открыл соединение ({calls}): проверка права стоит "
        "ПОСЛЕ обращения к домену, и человек без права платит запросом в базу"
    )
    assert probes == [], (
        f"отказ в праве contour:read пробовал движок ({probes}): человек без права "
        "гоняет трафик к внутреннему воркеру — проба стоит ДО проверки права"
    )

    await login(client, domain.admin)
    allowed = await client.get(HEALTH_PATH)
    assert allowed.status_code == 200, allowed.text
    assert calls == ["get_database"], (
        f"у человека с правом подменённая фабрика вызвана {len(calls)} раз: подмена стоит "
        "мимо пути ручки, и первая половина узла была бы зелена ни о чём"
    )
    assert probes == ["engine_answers"], (
        f"у человека с правом проба движка вызвана {len(probes)} раз: подмена стоит мимо "
        "пути ручки, или проба на опрос не одна"
    )


# ---------------------------------------------------------------------------
# План 11-25: строка движка пробует воркер, «О системе» остаётся объявленной
# ---------------------------------------------------------------------------

#: Случаи P4: адрес воркера → (строка движка вкладки, ``model`` у ``/api/system/version``).
#: ``None`` вместо адреса — двойник воркера, отвечающий телом случая.
ENGINE_CASES: Final[dict[str, tuple[str | None, dict[str, str] | None, tuple[str, str]]]] = {
    "адрес не задан": ("", None, ("unavailable", "unavailable")),
    "адрес, по которому никто не слушает": (
        test_engine_probe.NOBODY_LISTENS,
        None,
        ("unavailable", "available"),
    ),
    "воркер готов, модель отвечает": (None, test_engine_probe.ALIVE, ("available", "available")),
    "воркер готов, модель мертва": (
        None,
        test_engine_probe.MODEL_DEAD,
        ("unavailable", "available"),
    ),
}


@pytest.mark.parametrize(
    "case",
    list(ENGINE_CASES),
    ids=["no-address", "nobody-listens", "model-answers", "model-dead"],
)
async def test_the_engine_row_probes_the_worker_while_the_system_version_stays_declared(
    client: AsyncClient,
    domain: Contour,
    worker_double: test_engine_probe.WorkerDouble,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """P4 — замена узла P11-07 «две ручки не расходятся» (план ``11-25``).

    **Решение владельца 14** (``11-CONTEXT.md``, строка 14): «О системе» и
    ``/api/system/version`` остаются объявленной НАСТРОЙКОЙ, живую пробу делает только
    вкладка «Здоровье» под правом ``contour:read``. Поэтому согласие двух ручек больше не
    утверждается. Утверждается другое: где объявленное совпадает с наблюдённым (адрес не
    задан; модель отвечает), ручки равны; где нет (адрес-пустышка; модель мертва), они
    расходятся ИМЕННО так — вкладка «unavailable», «О системе» «available». Слова этих
    двух экранов разводит план ``11-26``.

    P6 — в случае «адрес не задан»: двойник поднят, но адрес не объявлен, и обращений
    к нему ноль — проба не ищет воркер там, где его не объявляли.
    """
    address, body, expected = ENGINE_CASES[case]
    if body is not None:
        worker_double.answer(200, body)
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_double.url if address is None else address)
    get_settings.cache_clear()
    await login(client, domain.admin)

    tab = await client.get(HEALTH_PATH)
    about = await client.get("/api/system/version")

    assert (tab.status_code, about.status_code) == (200, 200), (tab.text, about.text)
    observed = (tab.json()["engine"]["model"], about.json()["model"])
    assert observed == expected, (
        f"{case}: вкладка {observed[0]!r}, «О системе» {observed[1]!r}, ожидалось {expected}"
    )
    if address == "":
        assert worker_double.hits == 0, (
            f"адрес воркера не задан, а проба обратилась к двойнику {worker_double.hits} раз"
        )


# ---------------------------------------------------------------------------
# Задача 2: одно имя контура на двух ручках
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SeedContour:
    """Контур профиля ``isolation``: его администратор и имя, которое положил сид."""

    slug: str
    tenant_id: uuid.UUID
    admin: test_auth.Person
    display_name: str


def _seed_admin(dataset: generator.Dataset) -> test_auth.Person:
    """Администратор набора с паролем В ОТКРЫТОМ ВИДЕ — тем, что печатает загрузчик."""
    admin_role = {role.id for role in dataset.roles if role.code == "admin"}
    admins = [user for user in dataset.users if user.role_id in admin_role and user.password]
    assert len(admins) == 1, f"администраторов с паролем в наборе {len(admins)}"
    found = admins[0]
    assert found.password is not None
    return test_auth.Person(found.id, found.email, found.password, "admin")


@pytest.fixture(scope="module")
def isolation_contours(
    migrated_db: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[dict[str, SeedContour]]:
    """Два контура профиля ``isolation``, загруженные ПРОДУКТОВОЙ командой ``seed``.

    Команда — импортированная ``_seed_command`` узлов изоляции сида, уборка —
    импортированная ``_wipe_seed_tenant``: её список таблиц приходит из
    продуктового ``loader.WIPE_ORDER``. Учётки и имена берутся у ГЕНЕРАТОРА того
    же профиля и мастер-сида: это и есть данные, которые приехали в базу, а не
    вторая их запись в тесте.
    """
    profile = profile_named(test_tenant_isolation_seed.ISOLATION_PROFILE)
    manifest = tmp_path_factory.mktemp("isolation") / "anchors.isolation.json"
    assert test_tenant_isolation_seed._seed_command(migrated_db, manifest) == 0
    neighbour = generator.neighbour_dataset(profile, master_seed=TEST_MASTER_SEED)
    assert neighbour is not None, "профиль isolation перестал объявлять соседа"
    contours: dict[str, SeedContour] = {}
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for dataset in (generator.build(profile=profile, master_seed=TEST_MASTER_SEED), neighbour):
            slug = dataset.tenant.slug
            # Контур — по идентификатору ГЕНЕРАТОРА, а не по слагу (D-12-04, узел C7):
            # нет такого в базе — громкий отказ, а не молча найденный чужой контур.
            tenant_id = laid_tenant(conn, dataset.tenant.id)
            contours[slug] = SeedContour(
                slug, tenant_id, _seed_admin(dataset), dataset.tenant.display_name
            )
    names = {contour.display_name for contour in contours.values()}
    assert len(names) == len(contours), (
        f"имена двух контуров сида совпадают ({names}): совпадение двух ручек на них "
        "было бы зелено и у ручки, отдающей литерал"
    )
    try:
        yield contours
    finally:
        for seeded in contours.values():
            _wipe_seed_tenant(migrated_db, seeded.tenant_id)


async def test_me_carries_the_tenant_name_of_the_session(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``GET /api/me`` несёт ``tenant_name`` — имя строки ``app.tenant`` этой сессии."""
    row = owner.execute(
        "select display_name from app.tenant where id = %s", (contour.tenant_id,)
    ).fetchone()
    assert row is not None, "предпосылка: контура фикстуры нет в реестре"

    await login(client, contour.manager)
    body = (await client.get("/api/me")).json()

    assert "tenant_name" in body, f"/api/me не несёт имени контура: ключи {sorted(body)}"
    assert body["tenant_name"] == str(row[0])


def test_the_tenant_name_is_a_required_string_and_never_null() -> None:
    """В схеме ``Me`` поле обязательно и ``null`` не допускает.

    Сессия без тенанта не существует по построению: ``null`` означал бы ветку
    клиента, которая не выполнится никогда, а необязательное поле — ветку «ключа
    нет», которая выполнится в день, когда сервер перестанет присылать ключ.
    """
    schema = create_app().openapi()["components"]["schemas"]["Me"]
    assert "tenant_name" in schema["properties"], f"в Me нет tenant_name: {sorted(schema)}"
    assert "tenant_name" in schema["required"], "tenant_name объявлено необязательным"
    field = schema["properties"]["tenant_name"]
    assert field.get("type") == "string" and "anyOf" not in field, (
        f"tenant_name допускает что-то кроме строки: {field}"
    )


@pytest.mark.slow
@pytest.mark.parametrize("slug", [SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG])
async def test_the_tenant_name_is_one_value_on_me_and_on_the_agent_tab(
    client: AsyncClient, isolation_contours: dict[str, SeedContour], slug: str
) -> None:
    """Один вошедший получает ОДНО имя от ``/api/me`` и от ``/api/agent/status``.

    Одно имя в двух местах — один факт, отвечающий на два вопроса: «в каком я
    контуре» (верхняя панель) и «в чьих границах ходит агент» (``TENANT-06``).
    Второе утверждение — имя равно тому, что положил сид: без него ручки,
    отдающие ОДИН И ТОТ ЖЕ литерал, совпали бы на обоих тенантах.
    """
    seeded = isolation_contours[slug]
    await login(client, seeded.admin)
    me = await client.get("/api/me")
    agent = await client.get("/api/agent/status")
    assert me.status_code == 200, me.text
    assert agent.status_code == 200, agent.text

    on_me = me.json()["tenant_name"]
    on_agent = agent.json()["who"]["tenant_name"]
    assert on_me == on_agent, (
        f"контур {slug}: GET /api/me отдаёт имя {on_me!r}, а GET /api/agent/status — "
        f"{on_agent!r}. Одно имя контура в двух местах — один факт, и человек с двумя "
        "вкладками различал бы контуры по двум разным ответам"
    )
    assert on_me == seeded.display_name, (
        f"контур {slug}: обе ручки отдают {on_me!r}, а сид положил {seeded.display_name!r}"
    )


@pytest.mark.slow
@pytest.mark.parametrize("slug", [SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG])
async def test_the_tenant_name_of_the_seed_fits_the_top_panel(
    client: AsyncClient, isolation_contours: dict[str, SeedContour], slug: str
) -> None:
    """Имя контура сида, приехавшее в ``/api/me``, не длиннее ``CONTOUR_NAME_MAX``.

    Обрезки на экране нет (правило 9 линта), значит гарантию даёт сервер: на входе
    её держит правило имени ``tenant.create`` (``11-06``), а этот узел предъявляет
    её на ДАННЫХ СИДА — на том, что приедет в панель на живом контуре.
    """
    await login(client, isolation_contours[slug].admin)
    name = (await client.get("/api/me")).json()["tenant_name"]
    assert name.strip(), f"контур {slug}: имя пусто"
    assert len(name) <= CONTOUR_NAME_MAX, (
        f"контур {slug}: имя {name!r} длиной {len(name)} не помещается в верхнюю панель "
        f"({CONTOUR_NAME_MAX} знаков), а обрезки на экране нет"
    )


# ---------------------------------------------------------------------------
# Задача 3: контракт ответа — ни адресов, ни необязательных ключей
# ---------------------------------------------------------------------------

#: Файлы поставки, в которых объявлены сервисы. Оба: имя, объявленное только в
#: контуре разработки (``mailpit``), — та же карта контура, что и боевое.
COMPOSE_FILES: Final[tuple[Path, ...]] = (
    REPO_ROOT / "compose.yaml",
    REPO_ROOT / "compose.dev.yaml",
)

#: Исходники, которые стережёт узел (а): поверхность и запрос, который она отдаёт.
SOURCES: Final[tuple[Path, ...]] = (HEALTH_API_SOURCE, Path(health_query.__file__))

#: Имена, которыми модуль дотянулся бы до окружения процесса.
ENVIRONMENT_READERS: Final = frozenset({"environ", "getenv", "get_settings", "Settings"})

#: Поля ответа-моменты: строка обязана разбираться как момент ISO 8601 и ничем
#: иным быть не может, поэтому иглы по ней не гоняются (часы ``06:44`` иначе
#: читались бы «хостом с портом»).
MOMENTS: Final = frozenset({"as_of", "last_success_at", "first_at", "last_at"})


def compose_service_names() -> tuple[str, ...]:
    """Имена сервисов поставки — читателем гейта поставки, а не вторым разбором yaml."""
    names: set[str] = set()
    for path in COMPOSE_FILES:
        names.update(declared_services(path.read_text(encoding="utf-8")))
    return tuple(sorted(names))


@dataclass(frozen=True, slots=True)
class Needle:
    """Что утекло и как это узнаётся в строке."""

    kind: str
    pattern: re.Pattern[str]


def _token(name: str) -> re.Pattern[str]:
    """Имя целым словом: ``agent_run`` таблицы не есть сервис ``agent``."""
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", re.IGNORECASE)


#: Иглы ОБОИХ узлов — одним списком. Два списка разошлись бы, и разошлись бы
#: молча: это уже стоило фазе 10 отдельного разбора. Узел по исходнику и узел по
#: ответу читают ЭТУ константу и только её.
NEEDLES: Final[tuple[Needle, ...]] = (
    Needle("адрес со схемой (DSN базы, брокер, воркер)", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")),
    Needle(
        "строка подключения libpq",
        re.compile(r"\b(?:host|hostaddr|port|dbname|user|password)=", re.IGNORECASE),
    ),
    Needle("адрес петли", re.compile(r"localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]", re.IGNORECASE)),
    Needle("хост с портом", re.compile(r"\b[A-Za-z][A-Za-z0-9.-]*:\d{2,5}\b")),
    Needle("роль базы", re.compile(r"\bcorecrm_[a-z]+\b", re.IGNORECASE)),
    Needle("переменная окружения", re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9]\b")),
    *(Needle(f"имя сервиса поставки «{name}»", _token(name)) for name in compose_service_names()),
)


def _offences(text: str) -> list[str]:
    """Роды игл, найденных в строке. Пусто — строка ничего не рассказывает о топологии."""
    return [needle.kind for needle in NEEDLES if needle.pattern.search(text)]


def _closed_vocabularies() -> dict[str, frozenset[str]]:
    """Поля ответа с ЗАКРЫТЫМ словарём: имя поля → допустимые значения.

    **Ключ реестра — не имя сервиса, хотя совпадает с ним буквой.** Девять из
    одиннадцати ключей (``agent``, ``ingest``, ``relay``…) суть и имена сервисов
    ``compose.yaml`` (реестр называет процесс, поставка его поднимает). Отличить
    одно от другого можно только ПОЗИЦИЕЙ: в поле ``key``/``component`` значение
    сверяется с реестром и иглы по нему не гоняются, а в любом другом месте ответа
    то же слово — имя сервиса. Обратная сторона: в поле ключа может стоять ТОЛЬКО
    ключ реестра, поэтому ``worker`` там — отказ, а не «похоже на ключ». Коды
    журнала (``worker.refused``, ``db.unavailable``) — тот же случай: закрытый
    перечень ``FAILURES``, а не свободный текст.
    """
    registry = frozenset(component.key for component in HEALTH_COMPONENTS)
    return {
        "key": registry,
        "component": registry,
        "state": frozenset(HEALTH_STATE_KEYS),
        "channel": frozenset(health_query._channel_keys()),
        "stub_reason": frozenset(reason.value for reason in ChannelStubReason),
        "model": frozenset(get_args(EngineModel)),
        "code": frozenset(failure.code for failure in FAILURES),
    }


def _strings(node: Any, path: str = "", field: str = "") -> Iterator[tuple[str, str, str]]:
    """Каждая строка ответа вместе с адресом и именем поля, где она лежит."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(value, f"{path}.{key}" if path else str(key), str(key))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _strings(item, f"{path}[{index}]", field)
    elif isinstance(node, str):
        yield path, field, node


def _keys(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Каждое имя поля ответа вместе с адресом."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            yield here, str(key)
            yield from _keys(value, here)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _keys(item, f"{path}[{index}]")


def answer_offences(body: Any) -> list[str]:
    """Отказы сериализованного ответа: закрытые поля — по словарю, остальные — по иглам."""
    closed = _closed_vocabularies()
    found: list[str] = []
    for path, field, value in _strings(body):
        if field in closed:
            if value not in closed[field]:
                found.append(f"{path}: {value!r} вне закрытого словаря поля {field}")
            continue
        if field in MOMENTS:
            try:
                datetime.fromisoformat(value)
            except ValueError:
                found.append(f"{path}: {value!r} в поле-моменте не разбирается как момент")
            continue
        found.extend(f"{path}: {kind}: {value[:80]!r}" for kind in _offences(value))
    for path, key in _keys(body):
        found.extend(f"{path}: {kind} в имени поля" for kind in _offences(key))
    return found


def _docstrings(tree: ast.Module) -> set[int]:
    """Узлы докстрок: их текст объясняет запрет и литералом ответа не является."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def _route_paths(tree: ast.Module) -> set[int]:
    """Путь маршрута в ``router.get("…")`` — адрес ПОВЕРХНОСТИ, а не сервиса.

    ``/api/settings/health`` несёт слово ``api``, совпадающее с сервисом поставки,
    и это тот же случай, что ключ реестра: путь публичен (он и есть ручка, его
    печатает ``openapi.json``), а сервис ``api`` назван в нём не как топология.
    Изъятие — ПОЗИЦИЕЙ первого аргумента вызова роутера, а не значением.
    """
    found: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "router"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            found.add(id(node.args[0]))
    return found


def _exports(tree: ast.Module) -> set[int]:
    """Элементы ``__all__`` — имена экспорта модуля, а не данные ответа.

    ``ERRORS_WINDOW_DAYS`` по форме неотличим от переменной окружения, и отличает
    его ПОЗИЦИЯ: строка в ``__all__`` называет имя питона в этом же модуле.
    """
    found: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
            )
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            found.update(id(element) for element in node.value.elts)
    return found


def source_offences(path: Path) -> list[str]:
    """Отказы исходника: литералы по иглам и обращения к окружению процесса.

    Изъятий три, и все — ПОЗИЦИЕЙ, а не значением: докстроки (объясняют запрет),
    путь маршрута (адрес поверхности) и ``__all__`` (имена экспорта).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped = _docstrings(tree) | _route_paths(tree) | _exports(tree)
    found: list[str] = []
    literals = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skipped
        ):
            literals += 1
            found.extend(
                f"{path.name}:{node.lineno}: {kind}: {node.value[:80]!r}"
                for kind in _offences(node.value)
            )
        name = (
            node.id
            if isinstance(node, ast.Name)
            else node.attr
            if isinstance(node, ast.Attribute)
            else node.name
            if isinstance(node, ast.alias)
            else None
        )
        if name in ENVIRONMENT_READERS:
            found.append(f"{path.name}:{getattr(node, 'lineno', '?')}: чтение окружения {name}")
    assert literals, f"в {path.name} не найдено ни одного литерала: узел читает не тот файл"
    return found


def test_the_needles_of_both_addresses_nodes_catch_every_kind_and_spare_a_registry_key() -> None:
    """Канарейка обоих узлов: каждая игла ловит свой образец, ключ реестра — не отказ.

    Без неё зелёные узлы (а) и (б) ничего не значили бы на списке, где игла
    промахивается: перепись сервисов, вернувшая пусто, выключила бы половину
    запрета молча.
    """
    services = compose_service_names()
    assert {"worker", "agent", "api", "db", "nats"} <= set(services), (
        f"перепись сервисов поставки не видит известных имён: {services}"
    )
    samples = (
        "postgresql://corecrm_app:secret@db:5432/corecrm",
        "host=db port=5432 password=secret",
        "http://localhost:8090",
        "nats://nats:4222",
        "CORECRM_DATABASE_URL",
        *services,
    )
    blind = [
        needle.kind for needle in NEEDLES if not any(needle.pattern.search(s) for s in samples)
    ]
    assert not blind, f"иглы не ловят ни одного своего образца: {blind}"
    assert _offences("select count(*) from app.agent_run") == [], (
        "имя таблицы app.agent_run принято за сервис agent: иглы краснели бы на SQL"
    )

    registry_key = {"queues": [{"key": "agent", "state": "working"}]}
    assert answer_offences(registry_key) == [], "ключ реестра agent в поле key принят за сервис"
    assert answer_offences({"queues": [{"key": "worker"}]}), (
        "worker в поле key прошёл: в поле ключа может стоять только ключ реестра"
    )
    assert answer_offences({"errors": [{"reason": "Отказал сервис agent."}]}), (
        "имя сервиса в ТЕКСТЕ причины прошло: свободный текст обязан проверяться иглами"
    )


def test_the_source_of_the_surface_and_the_query_names_no_addresses() -> None:
    """Узел (а): ни ``api/health.py``, ни запрос не держат литерала-адреса и не читают окружение.

    Литерал, совпавший с ключом реестра, здесь тоже отказ, и это не ложная
    тревога: ключи приходят ИЗ РЕЕСТРА (``HEALTH_COMPONENTS``), и ключ,
    выписанный литералом, — второй его дом.
    """
    offences = [found for path in SOURCES for found in source_offences(path)]
    assert not offences, (
        "исходник поверхности здоровья знает о топологии поставки: "
        f"{offences}. Ответ отдаёт состояние, а не карту контура (T-11-11-02)"
    )


async def test_the_serialized_answer_names_no_addresses_even_in_the_reason_of_an_error(
    client: AsyncClient, domain: Contour, database: Database
) -> None:
    """Узел (б): тот же список игл не встречается ни в одном значении ответа.

    Обязателен рядом с (а): причина отказа приезжает СТРОКОЙ с сервера (журнал
    ``app.contour_error``), и именно через неё адрес попал бы в ответ, не тронув
    ни строчки исходника. Поэтому контур ЗАСЕЯН ошибками единственной дверью
    журнала — по строке на КАЖДЫЙ отказ перечня ``FAILURES``: все писатели берут
    причину оттуда, и узел проверяет каждую причину, которая вообще может
    доехать до экрана. Список игл, проверенный на пустом разделе ошибок, зелен ни
    о чём.
    """
    async with database.unit_of_work(test_contour_health._admin(domain)) as uow:
        for failure in FAILURES:
            assert await test_contour_health.door_record(uow, ("agent", failure))

    await login(client, domain.admin)
    response = await client.get(HEALTH_PATH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert sorted(group["code"] for group in body["errors"]) == sorted(
        failure.code for failure in FAILURES
    ), (
        f"предпосылка: раздел ошибок несёт {len(body['errors'])} групп из {len(FAILURES)} — "
        "причины не доехали, и иглы проверяли бы пустоту"
    )
    assert all(group["reason"].strip() for group in body["errors"])

    offences = answer_offences(body)
    assert not offences, f"ответ вкладки «Здоровье» рассказывает о топологии поставки: {offences}"


def test_no_key_of_the_health_contract_is_optional_and_absence_is_nullable() -> None:
    """По закоммиченному ``openapi.json``: каждое поле ответа ``required``, отсутствие — ``null``.

    Необязательное поле означало бы ветку «ключа нет» на клиенте, которая либо
    не выполнится никогда, либо выполнится в день, когда сервер перестанет
    присылать ключ (довод ``api/system.py``). Схема читается та, из которой
    сгенерированы типы браузера, — а не та, что собрало бы приложение сейчас.
    """
    document = json.loads(COMMITTED_DOCUMENT.read_text(encoding="utf-8"))
    operation = document["paths"].get(HEALTH_PATH, {}).get("get")
    assert operation is not None, (
        f"в закоммиченном openapi.json нет GET {HEALTH_PATH}: типы браузера сняты с "
        "контракта, в котором вкладки нет"
    )
    schemas = document["components"]["schemas"]
    root = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]

    seen: dict[str, dict[str, Any]] = {}
    pending = [root]
    while pending:
        name = pending.pop().rsplit("/", maxsplit=1)[-1]
        if name in seen:
            continue
        seen[name] = schema = schemas[name]
        pending.extend(_references(schema))

    assert {
        "ContourHealthView",
        "ComponentHealthRow",
        "ChannelHealthRow",
        "EngineHealthRow",
        "ErrorGroup",
    } <= set(seen), f"обход схемы ответа не дошёл до всех моделей: {sorted(seen)}"
    optional = {
        name: sorted(set(schema["properties"]) - set(schema.get("required", [])))
        for name, schema in seen.items()
        if "properties" in schema
    }
    assert not any(optional.values()), f"необязательные ключи ответа: {optional}"
    nullable = sorted(
        f"{name}.{field}"
        for name, schema in seen.items()
        for field, prop in schema.get("properties", {}).items()
        if any(alt.get("type") == "null" for alt in prop.get("anyOf", []))
    )
    assert "ComponentHealthRow.done_24h" in nullable, (
        f"отсутствие величины объявлено не через null: допускающие null поля {nullable}"
    )


def _references(node: Any) -> Iterator[str]:
    """Все ``$ref`` схемы, на любой глубине."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _references(value)
    elif isinstance(node, list):
        for item in node:
            yield from _references(item)


async def test_the_contract_tells_zero_from_null_and_both_reach_the_json(
    client: AsyncClient, domain: Contour
) -> None:
    """Ноль — «сработало и пусто», ``null`` — «не наблюдается»; оба доезжают до JSON.

    Строка очереди агента на свежем контуре считает ходы за сутки и честно
    отвечает нулём; проход без следа (``MEASURED_WITHOUT_A_TRACE`` узлов
    ``11-10``) величины не имеет и отвечает ``null``. Выпавший ключ или ноль
    вместо ``null`` сказали бы экрану другое утверждение.
    """
    await login(client, domain.admin)
    response = await client.get(HEALTH_PATH)
    assert response.status_code == 200, response.text
    rows = {row["key"]: row for row in response.json()["queues"] + response.json()["passes"]}

    counted = rows["agent"]
    assert "done_24h" in counted and type(counted["done_24h"]) is int, counted
    assert counted["done_24h"] == 0, f"предпосылка: у свежего контура ходов за сутки {counted}"
    (untraced_key,) = sorted(test_contour_health.MEASURED_WITHOUT_A_TRACE)
    untraced = rows[untraced_key]
    assert "done_24h" in untraced, f"ключ done_24h выпал из строки {untraced_key}: {untraced}"
    assert untraced["done_24h"] is None, untraced

    text = response.text
    assert re.search(r'"key":"agent"[^}]*"done_24h":0[,}]', text), text
    assert re.search(rf'"key":"{untraced_key}"[^}}]*"done_24h":null[,}}]', text), text
