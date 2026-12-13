"""OPS-04 и D-32: версия схемы и состояние индекса видны в HTTP-ответе.

Тест поднимает приложение целиком — вместе с lifespan, который открывает пул и
печатает баннер. Иначе проверялась бы сборка роутера, а не тот путь, по которому
ответ действительно получается.

**Фаза 2 добавила ответу вторую половину (D-32, D-53, D-10)** — версии движка,
эмбеддера, нарезки и системного промпта плюс числа состояния индекса. Числа
читаются ПОД СЕССИЕЙ и под RLS, поэтому здесь два клиента, а не один:
``client`` — анонимный (та половина ответа, которая публична), ``signed_client``
— вошедший (числа своего тенанта). Фикстуры входа взяты у ``test_auth``, как во
всех остальных модулях фазы: вторая копия онбординга тенанта разошлась бы с
первой ровно так, как уже разошлась копия порядка уборки (SUMMARY 02-15,
девиация 3).
"""

from __future__ import annotations

import ast
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

import corecrm
from corecrm.app.ask.prompt import PROMPT_VERSION
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.cli import schema_head
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, WORKER_URL_ENV, set_role_password
from tests.integration import test_auth

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
contour = test_auth.contour
signed_client = test_auth.client

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Ключи ответа целиком. Утверждается НАБОР, а не наличие: поверхность доступна
#: любому, кто дотянулся до порта, и поле, добавленное сюда «заодно», обязано
#: ронять узел, а не приезжать молча (T-01-01-01, T-02-17-01).
VERSION_KEYS = {
    "app_version",
    "schema_version",
    "build_profile",
    "model",
    "engine",
    "embedder",
    "chunk_version",
    "prompt_version",
    "chunk_count",
    "interactions_without_client",
    "index_built_at",
}

#: Строка ``app.index_state`` кладётся ТЕМ ЖЕ оператором, каким её кладёт
#: воркер (``corecrm_worker.indexer._RECORD_BUILD``). Импортировать его нельзя —
#: пакет воркера в это окружение не ставится, — поэтому форма повторена, а не
#: заимствована; расхождение поймает не глаз, а ошибка констрейнта.
_INSERT_STATE = """
insert into app.index_state
       (tenant_id, scope_kind, scope_id, audience, epoch,
        chunk_count, skipped_without_client, built_at,
        embed_model_version, engine_version, chunker_version)
values (%s, 'client', %s, 'user', 1, %s, %s, %s, %s, %s, %s)
"""

#: Read-модель, которую стережёт текстовый узел ниже.
INDEX_STATE_SOURCE = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "queries" / "index_state.py"
)


@pytest.fixture
async def client(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """Анонимный клиент. Сессии нет — значит, нет и тенанта, чьи числа считать.

    Версия приложения окружением больше НЕ подменяется (план ``12-04``): у неё один
    дом — ``corecrm.__version__``, и узлы ниже подменяют именно его.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", migrated_db)
    monkeypatch.delenv(WORKER_URL_ENV, raising=False)
    get_settings.cache_clear()

    from corecrm.api.app import app

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://corecrm.test") as c:
            yield c

    get_settings.cache_clear()


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им кладутся строки состояния индекса."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def stranger(owner: psycopg.Connection[TupleRow]) -> Iterator[uuid.UUID]:
    """Соседний тенант с ЗАВЕДОМО большим индексом.

    Числа выбраны так, чтобы утечка была видна арифметикой: если предикат
    изоляции перестанет работать, сумма чанков вырастет с 7 до 5007, а не
    «немного изменится».
    """
    tenant_id = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Соседний контур"),
    )
    owner.execute(
        _INSERT_STATE,
        (
            tenant_id,
            uuid.uuid4(),
            5000,
            999,
            "2020-01-01T00:00:00+00:00",
            "чужой-эмбеддер",
            "чужой-движок",
            ACTIVE_CHUNKER_VERSION,
        ),
    )
    yield tenant_id
    owner.execute("delete from app.index_state where tenant_id = %s", (tenant_id,))
    owner.execute("delete from app.tenant where id = %s", (tenant_id,))


def _build(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    chunk_count: int,
    skipped: int,
    built_at: str = "2026-08-07T14:32:00+00:00",
    embedder: str = "deepvk/USER2-base",
    engine: str = "0.1.2",
) -> None:
    """Записать состояние индекса одного клиентского скоупа."""
    owner.execute(
        _INSERT_STATE,
        (
            tenant_id,
            uuid.uuid4(),
            chunk_count,
            skipped,
            built_at,
            embedder,
            engine,
            ACTIVE_CHUNKER_VERSION,
        ),
    )


# ---------------------------------------------------------------------------
# Публичная половина ответа
# ---------------------------------------------------------------------------


async def test_healthz_answers_without_touching_the_database(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_version_reports_the_schema_revision_from_the_database(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/system/version")
    assert response.status_code == 200
    payload = response.json()

    assert set(payload) == VERSION_KEYS
    assert payload["schema_version"] == schema_head()
    assert payload["schema_version"], "версия схемы пуста — ответ не из БД"
    assert payload["app_version"] == corecrm.__version__
    assert payload["build_profile"] == "unknown"


async def test_a_substituted_home_changes_the_answer(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V2 (задача Г). Подмена ``corecrm.__version__`` ПОСЛЕ подъёма приложения — в ответе.

    Приложение поднято целиком, с ``lifespan`` и пулом, ДО подмены. Значит, ответ
    читает дом во время вызова, а не имя, связанное при импорте: ``from corecrm
    import __version__`` такую подмену не увидел бы (``12-PATTERNS.md`` § 2.1).
    """
    monkeypatch.setattr(corecrm, "__version__", "9.9.9-test")
    response = await client.get("/api/system/version")
    assert response.status_code == 200
    assert response.json()["app_version"] == "9.9.9-test"


@pytest.mark.parametrize("declared", ["", "0.0.0-env"], ids=["empty", "set"])
async def test_the_environment_no_longer_speaks_for_the_version(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, declared: str
) -> None:
    """V3 (задача Г). ``CORECRM_APP_VERSION`` — пустая или заданная — ни на что не влияет.

    До плана ``12-04`` заданная переменная ПЕРЕКРЫВАЛА версию колеса на экране «О
    системе»: экран печатал бы объявленное окружением, а не установленное.
    Настройки перечитываются (кеш сброшен), то есть переменная видна процессу —
    и всё равно не слышна.
    """
    monkeypatch.setenv("CORECRM_APP_VERSION", declared)
    get_settings.cache_clear()
    response = await client.get("/api/system/version")
    assert response.status_code == 200
    assert response.json()["app_version"] == corecrm.__version__


async def test_the_active_chunker_version_has_exactly_one_source(
    client: httpx.AsyncClient,
) -> None:
    """``D-61``, решение владельца 2026-08-10. Версия нарезки — ИЗ КОНСТАНТЫ.

    **Зачем поле вообще есть.** Сегмент «ссылка на прежнюю версию нарезки»
    (план ``02-10``) сравнивает ``chunker_version`` спана с активной версией, и
    активную версию браузеру было взять неоткуда: ``ACTIVE_CHUNKER_VERSION``
    живёт в ``corecrm.app.chunking`` и ни одной поверхностью не выводилась.
    Объявить её константой во фронтенде нельзя — это второй источник правды о
    том, чем нарезан корпус.

    **Сверяется с ИМПОРТОМ, а не с литералом ``"clean-1"``.** Ожидание, вписанное
    строкой, зеленело бы вместе с любой правкой чанкера и проверяло бы согласие
    теста с самим собой; здесь утверждается ровно то, что источник ОДИН.

    Ключ ОБЯЗАТЕЛЬНЫЙ (не ``| null``): сервер шлёт его всегда, а необязательный
    ключ был бы обещанием случая, которого не бывает, — тот же дефект, который
    ``02-07`` уже исправлял у ``newer_cursor``, ``target_index`` и ``span``.

    **Поле пережило фазу 2 без изменений, и это утверждается здесь.** План
    ``02-17`` дописывал соседние поля; ``chunk_version`` он обязан был оставить
    ровно таким — активной версией нарезки, а не версией, которой нарезан
    чей-то индекс. Второе живёт в ``app.index_state`` и отвечает на другой
    вопрос.
    """
    payload = (await client.get("/api/system/version")).json()

    assert payload["chunk_version"] == ACTIVE_CHUNKER_VERSION
    assert payload["chunk_version"], "версия нарезки пуста — сегмент D-61 не поставить"


async def test_prompt_version_present(client: httpx.AsyncClient) -> None:
    """``D-53``: версия системного промпта едет в ответ о версии.

    Без неё падение grounding между двумя прогонами эвала неотличимо от правки
    формулировки — то есть метрика перестаёт свидетельствовать о модели.
    Сверяется с ИМПОРТОМ по той же причине, что и версия нарезки: ожидание,
    вписанное литералом ``"ask-1"``, зеленело бы вместе с любой правкой промпта.
    """
    payload = (await client.get("/api/system/version")).json()

    assert payload["prompt_version"] == PROMPT_VERSION
    assert payload["prompt_version"], "версия промпта пуста — эвал нечем подписать"


async def test_version_leaks_neither_dsn_nor_role_names_nor_addresses(
    client: httpx.AsyncClient,
) -> None:
    """T-01-01-01, T-02-04-05, T-02-17-01: наружу — идентичность, а не карта контура.

    Проверяется СЕРИАЛИЗОВАННЫЙ ответ, а не исходник модуля. Исходник стережёт
    ``test_build_profile.py::test_version_answer_does_not_learn_about_the_model_path``
    — два разных утверждения: одно про то, что модуль не знает адресов, второе
    про то, что их нет в теле. Поле, собравшее адрес из чего-нибудь ещё,
    провалит именно этот узел.
    """
    body = (await client.get("/api/system/version")).text
    for secret in (
        "postgresql://",
        "password",
        "corecrm_app",
        "corecrm_owner",
        "@localhost",
        "@127.0.0.1",
        ".gguf",
        "/models",
        ":8081",
        ":8000",
        ":8090",
    ):
        assert secret not in body, f"в ответе нашлось {secret!r}"


#: Поле, считающее клиентов. Правка ``P2-5``: строка «Клиентов с индексом»
#: удалена как агрегатная утечка против ``D-18`` фазы 1.
#:
#: ``clients?_`` требует, чтобы за словом шёл разделитель, — поэтому
#: ``interactions_without_client`` (клиента у записи нет ПО ОПРЕДЕЛЕНИЮ, считать
#: там нечего) под образец не попадает, а ``clients_with_index`` попадает.
CLIENT_COUNTER = re.compile(
    r"clients?_(count|total|indexed|with|having)|(count|number|total)_of_clients",
    re.IGNORECASE,
)


async def test_no_field_of_the_version_answer_counts_clients(
    client: httpx.AsyncClient,
) -> None:
    """``D-18`` фазы 1 через агрегат. Правка ``P2-5``, и она обязана держаться.

    ``/system`` защищён только входом, не ролью: маршрут зарегистрирован внутри
    общего защищённого layout'а и никакой capability не требует. Строка
    «Клиентов с индексом» сообщала бы менеджеру, видящему двух клиентов, что
    клиентов существует минимум три, — и это ровно тот способ, каким ``D-18``
    обычно и нарушается: через агрегат, а не через список.

    Узел утверждает ОТСУТСТВИЕ, чтобы поле не вернулось следующей правкой.
    """
    payload = (await client.get("/api/system/version")).json()
    offenders = sorted(name for name in payload if CLIENT_COUNTER.search(name))
    assert offenders == [], (
        f"в ответе о версии появилось поле, считающее клиентов: {offenders}. "
        "Правка P2-5 удалила такую строку как утечку против D-18"
    )


def test_the_client_counter_gate_actually_catches() -> None:
    """Канарейка: образец, ничего не ловящий, неотличим от выключенного."""
    assert CLIENT_COUNTER.search("clients_with_index")
    assert CLIENT_COUNTER.search("client_count")
    assert CLIENT_COUNTER.search("number_of_clients")
    assert not CLIENT_COUNTER.search("interactions_without_client")
    assert not CLIENT_COUNTER.search("chunk_count")


# ---------------------------------------------------------------------------
# Состояние модели (D-55)
# ---------------------------------------------------------------------------


async def test_the_model_state_is_reported_with_exactly_two_values(
    client: httpx.AsyncClient,
) -> None:
    """``D-55``: состояние модели — объявленное, и значений у него ровно два.

    Ни ``null``, ни свободной строки: экран показывает его СЛОВАМИ, и третье
    значение означало бы строку, которой у владельца строк нет.
    """
    payload = (await client.get("/api/system/version")).json()
    assert payload["model"] in {"available", "unavailable"}


async def test_the_endpoint_answers_two_hundred_when_the_ask_half_is_not_up(
    client: httpx.AsyncClient,
) -> None:
    """Остановленный ``llama-server`` — это состояние, а не пятисотка.

    Фикстура снимает ``CORECRM_WORKER_URL``, то есть воспроизводит контур, в
    котором путь к модели не поднят. CRM обязана работать целиком: ответ 200 и
    честное «недоступна».
    """
    response = await client.get("/api/system/version")
    assert response.status_code == 200
    assert response.json()["model"] == "unavailable"


async def test_the_model_state_follows_the_declared_availability_and_not_a_live_probe(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**Ограничение названо узлом, а не прозой.**

    Решение владельца 14 (``11-CONTEXT.md``, строка 14): «О системе» объявляет
    НАСТРОЙКУ; живость — строка движка вкладки «Здоровье» (план ``11-25``); слова
    двух экранов разведены планом ``11-26``. Состояние здесь берётся у
    ``adapters.worker_client.ask_available`` — той же функции, которой панель
    вопроса объявляет себя недоступной (``02-15``), и которую читает гейт
    развёртывания.

    Цена: адрес, по которому НИКТО не слушает, даёт ``available`` — и это
    утверждение экрана настройки, а не живости. Сетевой пробы у анонимной ручки
    нет, и её отсутствие проверяемо, а не подразумевается. Разбор — в
    комментарии у поля ``model`` в ``corecrm.api.system``.
    """
    monkeypatch.setenv(WORKER_URL_ENV, "http://worker.invalid:9")
    get_settings.cache_clear()
    try:
        payload = (await client.get("/api/system/version")).json()
        assert payload["model"] == "available"
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Состояние индекса (D-32, D-10)
# ---------------------------------------------------------------------------


async def test_an_unbuilt_index_reports_empty_values_rather_than_zeroes(
    signed_client: httpx.AsyncClient, contour: Contour
) -> None:
    """Ноль пропущенных и «сборки не было» — разные ответы (ревизия ``0011``).

    ``NULL`` в ``app.index_state`` означает «сборки ещё не было», а не «ноль».
    Подставь здесь ноль — и человек, получивший отказ, прочитал бы «ничего не
    пропущено» там, где не индексировалось вообще ничего.
    """
    await login(signed_client, contour.manager)
    payload = (await signed_client.get("/api/system/version")).json()

    assert payload["chunk_count"] is None
    assert payload["interactions_without_client"] is None
    assert payload["index_built_at"] is None
    assert payload["embedder"] is None
    assert payload["engine"] is None


async def test_the_numbers_and_versions_of_a_built_index_reach_the_answer(
    signed_client: httpx.AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``D-32``: состояние индекса видно там, где уже видна идентичность процесса."""
    _build(owner, contour.tenant_id, chunk_count=4, skipped=0)
    _build(owner, contour.tenant_id, chunk_count=3, skipped=0)

    await login(signed_client, contour.manager)
    payload = (await signed_client.get("/api/system/version")).json()

    assert payload["chunk_count"] == 7
    assert payload["index_built_at"] is not None
    assert payload["embedder"] == "deepvk/USER2-base"
    assert payload["engine"] == "0.1.2"


async def test_the_skipped_interactions_are_reported_even_when_the_number_is_zero(
    signed_client: httpx.AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``D-10``: ноль пропущенных — это ответ, а не отсутствие ответа.

    Молчаливый пропуск — ровно тот дефект, где «дырявая история» неотличима от
    «модель не нашла». Ноль обязан приезжать нулём, а не ``null``: иначе экран
    покажет «—» и человек не узнает, что пропущенных НЕТ.
    """
    _build(owner, contour.tenant_id, chunk_count=4, skipped=0)

    await login(signed_client, contour.manager)
    payload = (await signed_client.get("/api/system/version")).json()

    assert payload["interactions_without_client"] == 0


async def test_the_versions_come_from_the_most_recent_build(
    signed_client: httpx.AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Версии описывают ПОСЛЕДНЮЮ сборку, а не произвольную строку таблицы.

    Иначе ответ на вопрос «чем собран индекс» зависел бы от порядка строк, то
    есть был бы разным на одних и тех же данных.
    """
    _build(
        owner,
        contour.tenant_id,
        chunk_count=1,
        skipped=0,
        built_at="2026-01-01T00:00:00+00:00",
        embedder="прежний-эмбеддер",
        engine="0.1.1",
    )
    _build(
        owner,
        contour.tenant_id,
        chunk_count=1,
        skipped=0,
        built_at="2026-08-07T14:32:00+00:00",
        embedder="deepvk/USER2-base",
        engine="0.1.2",
    )

    await login(signed_client, contour.manager)
    payload = (await signed_client.get("/api/system/version")).json()

    assert payload["embedder"] == "deepvk/USER2-base"
    assert payload["engine"] == "0.1.2"


async def test_the_numbers_never_cross_the_tenant_boundary(
    signed_client: httpx.AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    stranger: uuid.UUID,
) -> None:
    """**Проба срывом.** Изоляцию держит ПОЛИТИКА, а не предикат в запросе.

    В запросе ``app/queries/index_state.py`` фильтра по тенанту нет намеренно —
    та же форма, что у ``app/queries/custom_fields.py``: второй предикат означал
    бы второе место, где изоляция может разойтись с первым. Значит единственное,
    что отделяет 7 от 5007, — это ``tenant_isolation`` на ``app.index_state``.

    Снимите политику

        alter table app.index_state disable row level security;

    и узел покраснеет числом 5007 — то есть красный здесь читается однозначно.
    Числа соседа выбраны на три порядка больше своих ровно затем, чтобы утечка
    не могла выглядеть как «немного другое число».
    """
    _build(owner, contour.tenant_id, chunk_count=7, skipped=2)

    await login(signed_client, contour.manager)
    payload = (await signed_client.get("/api/system/version")).json()

    assert payload["chunk_count"] == 7, "сумма чанков увидела соседний тенант"
    assert payload["interactions_without_client"] == 2
    assert payload["embedder"] == "deepvk/USER2-base"
    assert payload["engine"] == "0.1.2", "версия приехала из чужой сборки"


async def test_without_a_session_the_answer_has_no_numbers_at_all(
    client: httpx.AsyncClient,
    owner: psycopg.Connection[TupleRow],
    stranger: uuid.UUID,
) -> None:
    """Тенанта нет — считать нечего, и это fail-closed, а не «посчитаем всё».

    Числа по скоупам существуют только внутри тенанта. Анонимный вызов тенанта
    не имеет, поэтому единственный ответ, который не является утечкой, —
    отсутствие чисел. Агрегат «по всем тенантам» был бы утечкой ровно того
    класса, против которого заведён ``test_db_guards.py``.
    """
    payload = (await client.get("/api/system/version")).json()

    assert payload["chunk_count"] is None
    assert payload["interactions_without_client"] is None
    assert payload["index_built_at"] is None
    # Публичная половина при этом на месте: версия схемы и профиль сборки
    # секретами не являются и были публичны с фазы 1.
    assert payload["schema_version"] == schema_head()


# ---------------------------------------------------------------------------
# Роль приложения
# ---------------------------------------------------------------------------


def test_app_role_can_read_the_schema_version(migrated_db: str) -> None:
    """Версия схемы обязана читаться ролью приложения, а не только владельцем.

    Иначе `/api/system/version` показывает ревизию в тестах и `null` в поставке —
    расхождение, которое обнаружилось бы уже у заказчика.
    """
    password = f"probe-{uuid.uuid4().hex[:12]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)

    app_url = _with_credentials(migrated_db, APP_ROLE, password)
    with psycopg.connect(app_url, autocommit=True) as app_conn:
        row = app_conn.execute("select version_num from alembic_version").fetchone()
    assert row is not None
    assert row[0] == schema_head()


def _sql_literals(path: Path) -> list[str]:
    """Недокстринговые строковые литералы файла — то же, что делает сканер вокабуляра.

    Ограничение обязательно, и цена его отсутствия в этом проекте уже оплачена
    дважды: правило, красное на объяснении самого себя, сначала сужают, а потом
    выключают (``Pitfall 5``). Докстрока, объясняющая, ПОЧЕМУ предиката по
    тенанту в запросе нет, обязана иметь право назвать колонку по имени;
    отгружается же не пояснение, а SQL в литерале.
    """
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            docstrings.add(id(first.value))

    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_the_read_model_carries_no_tenant_predicate_of_its_own() -> None:
    """Изоляция — свойство политики, и второго её источника в запросе нет.

    Утверждение текстовое намеренно: предикат по тенанту, дописанный «на всякий
    случай», не роняет ни один узел поведения — он молча заводит второе место,
    где изоляция может разойтись с первым, и делает пробу срывом выше вечно
    зелёной. Та же форма и та же причина, что у ``app/queries/custom_fields.py``.
    """
    source = INDEX_STATE_SOURCE
    assert source.exists(), "read-модели состояния индекса нет на диске"
    offenders = [literal for literal in _sql_literals(source) if "tenant_id" in literal]
    assert offenders == [], (
        f"в чтении состояния индекса появился собственный предикат по тенанту: {offenders}. "
        "Изоляцию держит политика, и второй её источник обесценивает пробу срывом"
    )


def test_the_tenant_predicate_gate_actually_catches(tmp_path: Path) -> None:
    """Канарейка: сканер, не отличающий литерал от докстроки, неотличим от выключенного."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        '"""Докстрока, где tenant_id упомянут законно."""\n'
        'SQL = "select 1 from app.index_state where tenant_id = %s"\n',
        encoding="utf-8",
    )
    assert [literal for literal in _sql_literals(probe) if "tenant_id" in literal] == [
        "select 1 from app.index_state where tenant_id = %s"
    ]


def _with_credentials(url: str, user: str, password: str) -> str:
    """Подменить учётные данные в DSN, сохранив хост, порт и базу."""
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"
