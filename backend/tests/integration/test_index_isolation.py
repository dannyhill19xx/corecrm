"""``TENANT-02``: чужой фрагмент не попадает в top-k, потому что его нет в store.

Требование сформулировано ОТРИЦАНИЕМ («не фильтром после retrieval»), и у этого
есть измеренная причина. ``service.rag.retrieve_and_pack`` применяет фильтр
``domain`` ПОСЛЕ ``store.retrieve_scored(question, k=20)`` — то есть чужие чанки
успевают занять места в окне и вытеснить свои ещё до того, как фильтр сработает.
Ответ при этом выглядит нормально: он просто короче и беднее, чем должен быть, а
понять это может только тот, кто знает, чего в нём не хватает.

Поэтому изоляция здесь — свойство КЛЮЧА store (``(tenant_id, client_id)``) и
предиката запроса (``content_span.subject_id``), и узлы ниже проверяют именно
это: не «фильтр отработал», а «чужого в индексе нет».

**Корпус собран руками, а не взят из сида, и это решение.** Трём клиентам
раздана ОДНА И ТА ЖЕ фраза — дословно. Значит, попади чужой спан в store, он
конкурировал бы за первое место на равных: BM25 дал бы ему тот же счёт, а RRF —
тот же ранг. Сидовый корпус такого не гарантирует: там у каждого клиента свои
формулировки, и «чужого нет в top-k» могло бы означать всего лишь «чужое было
менее похоже».

**Канарейка стоит рядом и проверена срывом.** ``test_the_isolation_gate_actually_catches``
кормит ту же проверку НАСТОЯЩИМИ чужими ``ref_id`` — взятыми из store самого
чужого клиента — и требует, чтобы она упала. Без неё «чужого нет» было бы
неотличимо от «проверка ничего не смотрит».

Как поднять то, что нужно этим узлам (иначе они честно пропускаются с печатью
причины — молчаливый skip запрещён каноном «тихих заглушек нет»):

    cd worker && CORECRM_DATABASE_URL=postgresql://corecrm_app:...@host/corecrm \\
        uv run python ../backend/artifacts/run_worker.py
    cd backend && TEST_DATABASE_URL=... CORECRM_WORKER_URL=http://127.0.0.1:8090 \\
        uv run pytest tests/integration/test_index_isolation.py -m slow

**Модуль гоняется ОТДЕЛЬНОЙ сессией pytest**, по той же причине, что и
``test_embed_cache.py``: соседние модули сьюта ставят роли ``corecrm_app``
случайный пароль своими фикстурами, и воркер с фиксированным DSN теряет
аутентификацию посреди общего прогона (``02-RESEARCH.md § Runtime State
Inventory``).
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
RETRIEVE_PATH = "/internal/store/retrieve"
HEALTH_PATH = "/internal/health"

#: Фраза, розданная ТРЁМ клиентам дословно. Она и делает конкуренцию настоящей.
SHARED = "Приёмку по договору подряда закрываем до 30 апреля, акт вышлем в тот же день."

#: Вопрос под неё. Лексическое пересечение полное — BM25 поставит все три копии
#: рядом, если они окажутся в одном индексе.
QUESTION = "Когда закрываем приёмку по договору подряда?"


@dataclass(frozen=True, slots=True)
class Party:
    """Клиент со своим тенантом."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID
    label: str


@pytest.fixture
def worker_url() -> str:
    """Адрес внутренней поверхности воркера или честный пропуск с причиной."""
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture
def worker(worker_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=worker_url, timeout=300.0) as client:
        health = client.get(HEALTH_PATH)
        assert health.status_code in (200, 503), health.status_code
        yield client


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им заводится контур и им же резолвятся ``ref_id``."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def parties(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[Party, Party, Party]]:
    """Два тенанта, три клиента, одна и та же фраза у каждого.

    Спаны активной версии кладёт ПРОДУКТОВЫЙ писатель
    (``corecrm.seed.loader.write_active_spans``), а не вторая реализация рядом:
    иначе узел проверял бы корпус, которого в поставке не бывает.
    """
    first_tenant, second_tenant = uuid.uuid4(), uuid.uuid4()
    mine = Party(first_tenant, uuid.uuid4(), "свой клиент")
    neighbour = Party(first_tenant, uuid.uuid4(), "сосед по тенанту")
    stranger = Party(second_tenant, uuid.uuid4(), "клиент другого тенанта")

    try:
        for tenant_id in (first_tenant, second_tenant):
            _create_tenant(owner, tenant_id)
        for party in (mine, neighbour, stranger):
            _create_client(owner, party)
            _add_letter(owner, party, subject="Сроки приёмки", body=SHARED)
            _add_letter(
                owner,
                party,
                subject=f"Разное {party.label}",
                body=f"Внутренняя записка про {party.label}: договорённостей нет.",
            )
        for tenant_id in (first_tenant, second_tenant):
            write_active_spans(owner, tenant_id)
        yield mine, neighbour, stranger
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
                ([first_tenant, second_tenant],),
            )
        owner.execute("delete from app.tenant where id = any(%s)", ([first_tenant, second_tenant],))


def _create_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"iso-{tenant_id.hex[:12]}", "Тенант узла изоляции"),
    )
    role_id, user_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "insert into app.role (id, tenant_id, code, display_name)"
        " values (%s, %s, 'admin', 'Администратор')",
        (role_id, tenant_id),
    )
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
        " values (%s, %s, %s, 'Ответственный', %s)",
        (user_id, tenant_id, f"iso-{user_id.hex[:10]}@example.test", role_id),
    )


def _create_client(conn: psycopg.Connection[TupleRow], party: Party) -> None:
    row = conn.execute(
        "select id from app.app_user where tenant_id = %s limit 1", (party.tenant_id,)
    ).fetchone()
    assert row is not None
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (party.client_id, party.tenant_id, f"ООО «{party.label}»", party.label, row[0]),
    )


def _add_letter(
    conn: psycopg.Connection[TupleRow], party: Party, *, subject: str, body: str
) -> uuid.UUID:
    letter_id = uuid.uuid4()
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', now(), %s, %s, 'observed')",
        (letter_id, party.tenant_id, party.client_id, subject, body),
    )
    return letter_id


def _retrieve(worker: httpx.Client, party: Party, *, top_k: int = 5) -> list[str]:
    """Top-k ``ref_id`` клиента. Ровно тот канал, которым пользуется продукт."""
    response = worker.post(
        RETRIEVE_PATH,
        json={
            "tenant_id": str(party.tenant_id),
            "client_id": str(party.client_id),
            "question": QUESTION,
            "top_k": top_k,
            "rebuild": True,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    payload = response.json()
    return [hit["ref_id"] for hit in payload["hits"]]


def _owners_of(conn: psycopg.Connection[TupleRow], refs: list[str]) -> list[tuple[str, str, str]]:
    """``(ref_id, tenant_id, subject_id)`` по каждому фрагменту — из базы, не из ответа.

    Резолв идёт ЗДЕСЬ, а не в воркере: поверхность воркера отдаёт числа и
    идентификаторы, и превращать её в канал выдачи переписки ради удобства узла
    нельзя. Заодно это делает проверку независимой от того, что воркер про свои
    фрагменты думает.
    """
    if not refs:
        return []
    rows = conn.execute(
        "select id, tenant_id, subject_id from public.content_span where id = any(%s)",
        ([uuid.UUID(ref) for ref in refs],),
    ).fetchall()
    return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]


def _assert_every_fragment_belongs_to(
    conn: psycopg.Connection[TupleRow], party: Party, refs: list[str]
) -> None:
    """**Проверка, которую проверяет канарейка.** Одна функция на оба узла.

    Две копии одного условия разошлись бы ровно тем способом, которым
    расходятся все копии: канарейка проверяла бы уже не то, что первый узел.
    """
    assert refs, "top-k пуст — утверждение о его составе было бы вакуумным"
    resolved = _owners_of(conn, refs)
    assert len(resolved) == len(set(refs)), (
        f"часть фрагментов не резолвится в content_span: {refs} → {resolved}"
    )
    foreign = [
        row for row in resolved if row[1] != str(party.tenant_id) or row[2] != str(party.client_id)
    ]
    assert foreign == [], f"в top-k {party.label} попали чужие фрагменты: {foreign}"


# ---------------------------------------------------------------------------
# Изоляция
# ---------------------------------------------------------------------------


def test_foreign_tenant_never_enters_topk(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party, Party],
) -> None:
    """Ни один фрагмент чужого тенанта не попадает в top-k.

    Два независимых рубежа стоят здесь одновременно, и назвать надо оба, иначе
    узел припишет заслугу не тому: тенант входит в КЛЮЧ store и в предикат
    запроса, а сверх того ``public.content_span`` закрыта тенант-политикой
    (ревизия ``0003``), которую воркер не обходит — он ходит ролью
    ``corecrm_app`` с ``NOBYPASSRLS``. Этот узел свидетельствует о СОСТАВЕ
    top-k; о самой политике свидетельствует ``tests/integration/test_rls.py``.
    """
    mine, _neighbour, stranger = parties

    # Не вакуумно: у чужого тенанта лежит ДОСЛОВНО та же фраза.
    strangers_copies = owner.execute(
        "select count(*) from public.content_span"
        " where tenant_id = %s and chunker_version = %s and text like %s",
        (stranger.tenant_id, ACTIVE_CHUNKER_VERSION, f"%{SHARED}%"),
    ).fetchone()
    assert strangers_copies is not None and int(strangers_copies[0]) > 0, (
        "у чужого тенанта нет конкурирующего фрагмента — узел был бы вакуумным"
    )

    _assert_every_fragment_belongs_to(owner, mine, _retrieve(worker, mine))


def test_another_client_of_the_same_tenant_never_enters_topk(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party, Party],
) -> None:
    """Сосед по тенанту — тот случай, который тенант-политика НЕ ловит.

    RLS отделяет тенанты, но внутри тенанта видны оба клиента: воркер читает под
    ``app.visibility_scope='tenant'`` намеренно (D-19). Единственное, что
    отделяет клиента от клиента, — предикат ``subject_id`` в запросе корпуса и
    ключ store. Если исчезнет он, тенант-политика не заметит ничего.
    """
    mine, neighbour, _stranger = parties

    neighbours_copies = owner.execute(
        "select count(*) from public.content_span"
        " where tenant_id = %s and subject_id = %s and chunker_version = %s and text like %s",
        (neighbour.tenant_id, neighbour.client_id, ACTIVE_CHUNKER_VERSION, f"%{SHARED}%"),
    ).fetchone()
    assert neighbours_copies is not None and int(neighbours_copies[0]) > 0, (
        "у соседа нет конкурирующего фрагмента — узел был бы вакуумным"
    )

    _assert_every_fragment_belongs_to(owner, mine, _retrieve(worker, mine))


def test_the_isolation_gate_actually_catches(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party, Party],
) -> None:
    """**Канарейка.** Подмешанный чужой фрагмент роняет проверку первых двух узлов.

    Чужие ``ref_id`` берутся не из воздуха: это НАСТОЯЩИЙ top-k соседа и
    настоящий top-k чужого тенанта, полученные тем же вызовом. Проверка
    вызывается та же самая — не копия. Значит зелень первых двух узлов означает
    «чужого нет», а не «смотреть было нечего».
    """
    mine, neighbour, stranger = parties

    own = _retrieve(worker, mine)
    from_neighbour = _retrieve(worker, neighbour)
    from_stranger = _retrieve(worker, stranger)

    assert own and from_neighbour and from_stranger, (own, from_neighbour, from_stranger)
    assert not (set(own) & set(from_neighbour)), "фрагменты клиентов совпали по id"

    for foreign, whose in ((from_neighbour, "соседа"), (from_stranger, "чужого тенанта")):
        with pytest.raises(AssertionError, match="чужие фрагменты"):
            _assert_every_fragment_belongs_to(owner, mine, [*own, *foreign])
        assert foreign, whose


def test_the_store_is_keyed_and_not_filtered(
    worker: httpx.Client,
    owner: psycopg.Connection[TupleRow],
    parties: tuple[Party, Party, Party],
) -> None:
    """Число чанков в store равно числу спанов КЛИЕНТА, а не тенанта.

    Это то же утверждение, что и «изоляция ключом», но снятое до retrieval:
    фильтр после выборки дал бы ту же чистую выдачу при индексе, набитом чужим,
    — и разница вылезла бы позже, на вытеснении.
    """
    mine, _neighbour, _stranger = parties

    response = worker.post(
        BUILD_PATH,
        json={
            "tenant_id": str(mine.tenant_id),
            "client_id": str(mine.client_id),
            "rebuild": True,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    built = response.json()

    row = owner.execute(
        "select count(*) from public.content_span"
        " where tenant_id = %s and subject_id = %s and chunker_version = %s"
        "   and record_class = 'observed'",
        (mine.tenant_id, mine.client_id, ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert row is not None
    own_spans = int(row[0])

    tenant_row = owner.execute(
        "select count(*) from public.content_span"
        " where tenant_id = %s and chunker_version = %s and record_class = 'observed'",
        (mine.tenant_id, ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert tenant_row is not None
    tenant_spans = int(tenant_row[0])

    assert own_spans > 0
    assert tenant_spans > own_spans, "у тенанта один клиент — узел был бы вакуумным"
    assert built["chunk_count"] == own_spans, (built["chunk_count"], own_spans, tenant_spans)
