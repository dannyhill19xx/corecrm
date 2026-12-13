"""ENGINE-04: повторная сборка не переэмбеддит неизменённый корпус.

**Почему узел здесь, а предмет — в другом процессе.** Кэш эмбеддингов живёт в
``corecrm_worker``, который рядом с бэкендом не ставится (D-16): колесо движка
пиннит ``fastapi==0.115.*`` и ``httpx==0.27.*`` против ``0.141.*``/``0.28.*``
бэкенда, и отказ резолвера ``uv`` — это и есть причина второго проекта. Значит
ни импортом, ни моком счётчик обращений к модели отсюда не виден.

**Из ассерта по БД он тоже не выводится.** «Строк в кэше не добавилось» и
«модель не звалась» — РАЗНЫЕ утверждения: вставка ``on conflict do nothing``
ничего не меняет и тогда, когда модель позвали. Время мерить нельзя — оно мигает
от загрузки машины (прямой урок ``01-18``).

**Канал наблюдения — СБОРКА STORE КЛИЕНТА** (``POST /internal/store/build``), то
есть ровно та ручка, которой пользуется продукт. До плана 02-25 узлы смотрели на
кэш через отдельную ручку прогрева, принимавшую ``tenant_id`` и ПРОИЗВОЛЬНЫЙ
список текстов; она удалена (``WR-09``), и наблюдение переехало, а не пропало.
Обмен честный в обе стороны: канал сузился (текста снаружи в кэш больше не
подать), а утверждение усилилось — счётчики снимаются с того пути, который
работает в поставке, а не с соседнего, заведённого ради узла.

Ответ ручки сборки несёт ``counters`` — тот же снимок процесса, что отдаёт
``/internal/counters``. Узлы читают ``texts_embedded`` ИМЕННО оттуда.

**Пересборка запрашивается явно (``rebuild=true``), и это несущая деталь.** Без
неё вторая сборка попала бы в LRU store'ов воркера и не дошла бы до кэша
эмбеддингов вовсе: «модель не звалась» было бы верно и означало бы «корпус не
читался». Утверждение о кэше требует, чтобы store собирался ЗАНОВО.

Как поднять то, что нужно этим узлам (без этого они честно пропускаются с
печатью причины — молчаливый skip запрещён каноном «тихих заглушек нет»):

    # 1. Своя БД, не общая с соседним агентом
    docker run -d --name corecrm-p12-db -p 55432:5432 \\
        -e POSTGRES_USER=corecrm_owner -e POSTGRES_PASSWORD=... \\
        -e POSTGRES_DB=corecrm postgres:18.4-alpine
    # 2. Схема и пароль прикладной роли
    cd backend && TEST_DATABASE_URL=... uv run alembic upgrade head
    # 3. Воркер с DSN прикладной роли (НЕ владельца: владелец обходит RLS)
    cd worker && CORECRM_DATABASE_URL=postgresql://corecrm_app:...@127.0.0.1:55432/corecrm \\
        uv run python ../backend/artifacts/run_worker.py
    # 4. Прогон
    cd backend && TEST_DATABASE_URL=... CORECRM_WORKER_URL=http://127.0.0.1:8090 \\
        uv run pytest tests/integration/test_embed_cache.py -m slow

**Этот модуль гоняется ОТДЕЛЬНОЙ сессией pytest, и это не вкус.** Соседние
модули сьюта (``test_ask_access.py``, ``test_history_search.py`` и другие) ставят
роли ``corecrm_app`` СЛУЧАЙНЫЙ пароль своими фикстурами — известное ограничение
харнесса, записанное в ``02-RESEARCH.md § Runtime State Inventory``. Воркер,
поднятый с фиксированным DSN, теряет аутентификацию посреди общего прогона, и
узлы этого модуля падают ``500`` из ручки сборки. Наблюдалось при исполнении
плана 02-12: общий прогон дал ``3 failed, 580 passed``, отдельный — ``4 passed``.
Симптом (``500 Internal Server Error``) далеко от причины
(``password authentication failed for user "corecrm_app"``), поэтому она записана
здесь, а не оставлена следующему на раскопки.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.seed.loader import write_active_spans
from tests.conftest import WORKER_URL_ENV, resolve_service, service_absent_reason

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Ручки внутренней поверхности воркера. Пути объявлены в
#: ``worker/src/corecrm_worker/http.py``; импортировать их отсюда нельзя по той
#: же причине, по какой нужен весь этот файл, — пакет воркера в это окружение не
#: ставится. Расхождение поймает не глаз, а 404 на первом же обращении.
BUILD_PATH = "/internal/store/build"
COUNTERS_PATH = "/internal/counters"
HEALTH_PATH = "/internal/health"

#: Корпус замера. Русский и осмысленный: эмбеддер выбран ради русского. Каждое
#: письмо — ОДИН абзац, то есть один спан: число текстов, ушедших в модель,
#: обязано быть выводимо из корпуса, а не подбираться под ответ.
CORPUS = [
    (
        "Сроки приёмки",
        "Приёмку по договору подряда закрываем до 30 апреля, акт вышлем в тот же день.",
    ),
    (
        "Счёт на предоплату",
        "Счёт на предоплату выставим в понедельник, реквизиты остались прежними.",
    ),
    ("Смена ответственного", "Ответственный по проекту сменился: теперь это Ольга Наумова."),
]

#: Отметка времени писем. ФИКСИРОВАННАЯ, а не ``now()``, и это условие узла
#: изоляции: дата уезжает в augmentation-префикс спана
#: (``corecrm.app.chunking._augmentation``), поэтому у двух тенантов с разными
#: датами тексты РАЗОШЛИСЬ БЫ — и «сосед посчитан заново» означало бы «у соседа
#: другой текст», а не «кэш ключуется тенантом».
OCCURRED_AT = "2026-04-01 10:00:00+00"


@dataclass(frozen=True, slots=True)
class Party:
    """Клиент со своим тенантом. Корпус у всех дословно один и тот же."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID


@pytest.fixture
def worker_url() -> str:
    """Адрес внутренней поверхности воркера или честный пропуск с причиной."""
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture
def worker(worker_url: str) -> Iterator[httpx.Client]:
    """Клиент к поверхности. Живость проверяется до узла, а не внутри него."""
    with httpx.Client(base_url=worker_url, timeout=300.0) as client:
        health = client.get(HEALTH_PATH)
        assert health.status_code in (200, 503), health.status_code
        yield client


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им заводятся тенанты и им же считаются строки кэша."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def parties(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[Party, Party]]:
    """Два тенанта, по клиенту у каждого, ОДИН И ТОТ ЖЕ корпус дословно.

    Спаны активной версии кладёт ПРОДУКТОВЫЙ писатель
    (``corecrm.seed.loader.write_active_spans``), а не вторая нарезка рядом:
    иначе узел мерил бы кэш на текстах, которых в поставке не бывает.

    Контактов у писем нет намеренно: имя отправителя уезжает в тот же
    augmentation-префикс, что и дата, и два разных контакта развели бы тексты
    тенантов — узел изоляции стал бы вакуумным.
    """
    first, second = Party(uuid.uuid4(), uuid.uuid4()), Party(uuid.uuid4(), uuid.uuid4())
    tenants = [first.tenant_id, second.tenant_id]
    try:
        for party in (first, second):
            _create_tenant_with_client(owner, party)
            for subject, body in CORPUS:
                owner.execute(
                    "insert into public.interaction"
                    " (id, tenant_id, client_id, channel, direction, occurred_at, subject,"
                    "  body, record_class)"
                    " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
                    (uuid.uuid4(), party.tenant_id, party.client_id, OCCURRED_AT, subject, body),
                )
            write_active_spans(owner, party.tenant_id)
        yield first, second
    finally:
        owner.execute("set lock_timeout = '10s'")
        # Порядок и состав — те же, что у `corecrm.seed.loader._WIPE_ORDER`, и
        # `app.embed_cache` здесь не «на всякий случай»: сборка store кладёт туда
        # вектора, а FK на `app.tenant` (ревизия 0010) не даст убрать тенанта.
        for table in (
            "public.content_span",
            "public.interaction",
            "public.client",
            "app.index_state",
            "app.outbox",
            "app.embed_cache",
            "app.app_user",
            "app.role",
        ):
            owner.execute(
                # имя таблицы приходит из закрытого списка выше, а не снаружи
                f"delete from {table} where tenant_id = any(%s)",
                (tenants,),
            )
        owner.execute("delete from app.tenant where id = any(%s)", (tenants,))


def _create_tenant_with_client(conn: psycopg.Connection[TupleRow], party: Party) -> None:
    """Тенант, роль, пользователь и клиент — минимум, на котором стоит корпус."""
    role_id, user_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (party.tenant_id, f"cache-{party.tenant_id.hex[:12]}", "Тенант замера кэша"),
    )
    conn.execute(
        "insert into app.role (id, tenant_id, code, display_name)"
        " values (%s, %s, 'admin', 'Администратор')",
        (role_id, party.tenant_id),
    )
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
        " values (%s, %s, %s, 'Ответственный', %s)",
        (user_id, party.tenant_id, f"cache-{user_id.hex[:10]}@example.test", role_id),
    )
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, 'ООО «Кэш»', 'Кэш', %s)",
        (party.client_id, party.tenant_id, user_id),
    )


def _build(worker: httpx.Client, party: Party) -> dict[str, int]:
    """Собрать store клиента ЗАНОВО и вернуть счётчики процесса.

    ``rebuild=true`` обязателен: без него вторая сборка попала бы в LRU
    store'ов и до кэша эмбеддингов не дошла бы вовсе.
    """
    response = worker.post(
        BUILD_PATH,
        json={
            "tenant_id": str(party.tenant_id),
            "client_id": str(party.client_id),
            "rebuild": True,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    payload = response.json()
    assert int(payload["chunk_count"]) == len(CORPUS), (
        f"собрано {payload['chunk_count']} чанков вместо {len(CORPUS)}: "
        "корпус узла не тот, о котором он утверждает"
    )
    counters: dict[str, int] = payload["counters"]
    return counters


def _rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    row = conn.execute(
        "select count(*) from app.embed_cache where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_second_build_hits_cache(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party],
) -> None:
    """``ENGINE-04``. Второй прогон того же корпуса не зовёт модель НИ РАЗУ.

    Число берётся из счётчика ``texts_embedded`` внутренней поверхности воркера
    — не из времени и не из числа строк кэша. Прирост между двумя сборками
    обязан быть НУЛЁМ; сам счётчик накопительный, потому что процесс один.
    """
    party, _ = parties

    first = _build(worker, party)
    after_first_rows = _rows(owner, party.tenant_id)
    second = _build(worker, party)

    assert first["texts_embedded"] >= len(CORPUS), first
    assert after_first_rows == len(CORPUS), (
        f"в кэше {after_first_rows} строк вместо {len(CORPUS)} — вставка не сработала, "
        "и «модель не звалась» означало бы «кэш не наполнился»"
    )

    embedded_on_second = second["texts_embedded"] - first["texts_embedded"]
    assert embedded_on_second == 0, (
        f"вторая сборка отправила в модель {embedded_on_second} текстов: кэш не читается"
    )
    assert second["cache_hits"] - first["cache_hits"] == len(CORPUS)
    assert second["model_batches"] == first["model_batches"], "батч модели позван заново"
    # Заглушку движок дёргал бы по одному чанку — счётчик обращений к эмбеддеру
    # растёт, а обращений к модели нет. Именно этот разрыв и есть выигрыш кэша.
    assert _rows(owner, party.tenant_id) == len(CORPUS), "вторая сборка добавила строки"


def test_cache_is_tenant_scoped(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party],
) -> None:
    """``D-12``. Тот же текст у другого тенанта считается заново.

    **Что этот узел доказывает и чего НЕ доказывает — сказано прямо, потому что
    проверено срывом.** Он доказывает КЛЮЧ: тенант входит в первичный ключ
    ревизии 0010 и в предикат запроса кэша, поэтому строка соседа не читается
    даже теоретически. Он НЕ доказывает политику: со снятой ``tenant_isolation``
    (``using (true)``) узел остаётся зелёным — запрос кэша сам фильтрует по
    тенанту, то есть здесь работает второй механизм, а не политика. Прогон
    выполнен, результат записан в SUMMARY плана 02-12.

    **Политику доказывает другой узел** —
    ``tests/boundary/test_db_guards.py::test_a_cached_vector_of_another_tenant_is_invisible_to_the_app_role``:
    он спрашивает таблицу БЕЗ предиката по тенанту и краснеет ровно на снятии
    политики. Та же форма и та же причина, что у пары узлов ``ACCESS-05`` плана
    ``02-08``: узел, защищённый вторым механизмом, не может свидетельствовать о
    первом.

    Воркер при этом ходит в базу ролью ``corecrm_app`` — не владелец,
    ``NOBYPASSRLS``, — поэтому оба механизма стоят на своих местах разом.
    """
    first, second = parties

    # Не вакуумно: тексты спанов у двух тенантов обязаны СОВПАДАТЬ дословно,
    # иначе «посчитано заново» означало бы «текст другой».
    shared = owner.execute(
        "select count(*) from public.content_span a"
        "  join public.content_span b on b.text = a.text"
        " where a.tenant_id = %s and b.tenant_id = %s and a.chunker_version = %s",
        (first.tenant_id, second.tenant_id, ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert shared is not None and int(shared[0]) == len(CORPUS), (
        f"общих текстов у тенантов {shared}, ожидалось {len(CORPUS)}: узел вакуумен"
    )

    built_first = _build(worker, first)
    built_second = _build(worker, second)

    embedded_for_second = built_second["texts_embedded"] - built_first["texts_embedded"]
    assert embedded_for_second == len(CORPUS), (
        f"для второго тенанта посчитано {embedded_for_second} текстов вместо {len(CORPUS)}: "
        "строка кэша прочиталась через границу тенанта"
    )
    assert built_second["cache_hits"] == built_first["cache_hits"], (
        "попадание в кэш засчитано на чужих строках"
    )
    assert _rows(owner, first.tenant_id) == len(CORPUS)
    assert _rows(owner, second.tenant_id) == len(CORPUS)


def test_the_cached_vector_survives_the_round_trip_through_postgres(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party],
) -> None:
    """Хранение точное: ``real[]`` — это ровно те числа, что посчитала модель.

    Без этого узла «вторая сборка не зовёт модель» было бы верно и при
    испорченных векторах: кэш попадал бы, а отвечал бы мусором. Проверяется
    геометрия и норма — то, что делает вектор вектором.
    """
    party, _ = parties
    _build(worker, party)

    rows = owner.execute(
        "select dim, array_length(vec, 1), model_version, octet_length(text_sha256)"
        "  from app.embed_cache where tenant_id = %s",
        (party.tenant_id,),
    ).fetchall()

    assert len(rows) == len(CORPUS)
    for dim, length, version, digest_bytes in rows:
        assert dim == 768, f"хранится усечённый вектор {dim}: D-13 нарушен"
        assert length == dim, (length, dim)
        assert "@" in str(version), f"версия модели без размерности: {version}"
        assert digest_bytes == 32, digest_bytes

    norms = owner.execute(
        "select sqrt(sum(v * v)) from app.embed_cache, unnest(vec) as v"
        " where tenant_id = %s group by text_sha256",
        (party.tenant_id,),
    ).fetchall()
    for (norm,) in norms:
        assert abs(float(norm) - 1.0) < 1e-5, f"норма хранимого вектора {norm}"


def test_the_worker_surface_is_not_published_outside_the_contour(worker_url: str) -> None:
    """``T-02-12-06``. Поверхность отдаёт числа и живёт внутри сети контура.

    Проверяется то, что можно проверить из процесса тестов: ответ состоит из
    чисел. Что порт не опубликован — свойство ``compose.yaml``, и его держит
    ``docker compose config`` (вывод в SUMMARY плана).
    """
    with httpx.Client(base_url=worker_url, timeout=30.0) as client:
        payload = client.get(COUNTERS_PATH).json()

    assert payload, "представление счётчиков пусто — проверять было бы нечего"
    for name, value in payload.items():
        assert isinstance(value, int), f"{name} отдаётся не числом: {type(value).__name__}"


def test_the_cache_warming_handle_is_gone(worker: httpx.Client) -> None:
    """``WR-09``. Ручки, принимавшей чужой текст в кэш названного тенанта, нет.

    Узел стоит ЗДЕСЬ, а не только в тестах воркера, потому что здесь предмет —
    поверхность ЖИВОГО процесса в контуре, а не приложение, собранное в памяти
    тестом. Возвращённая ручка проехала бы мимо узла воркера ровно в том
    случае, когда её вернули не тем же диффом, которым правили тесты.
    """
    response = worker.post(
        "/internal/embed-cache/warm",
        json={"tenant_id": str(uuid.uuid4()), "texts": ["Приёмка до 30 апреля."]},
    )

    assert response.status_code == 404, (response.status_code, response.text[:300])
    for known in (BUILD_PATH, COUNTERS_PATH, HEALTH_PATH):
        assert known not in response.text, known
