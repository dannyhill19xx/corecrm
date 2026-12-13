"""Сметание просроченных предпросмотров — и у него ЕСТЬ кому его вызвать.

ПОЧЕМУ ЭТОТ ФАЙЛ СУЩЕСТВУЕТ, ЧИСЛОМ
------------------------------------

Фаза 9 написала ``expire_awaiting_recordings`` и ``erase_expired_recordings``,
проверила их узлами и НЕ позвала ниоткуда, кроме ``backend/tests/**``: замер
верификации фазы нашёл ноль продуктовых вызывающих, и план ``09-20`` закрыл долг
процессом ``corecrm ari``. Цена, названная там же (``D-09-28``): дом сметания
выбран по КОНФИГУРАЦИИ приёмника, значит «у тенанта БЕЗ приёмника сроки не
сметаются вовсе» — а узел-канарейка при этом зелен. Импорт своего процесса не
имеет; дом вызывающего выбран здесь (``cli.py``, ``corecrm sweep``) с доводом и
ценой, и этот файл утверждает три вещи порознь:

1. **проход ПРАВИЛЬНЫЙ** (узлы поведения под RLS: просроченное уходит,
   непросроченное и применённое остаются, чужой тенант не тронут);
2. **у прохода ровно ОДИН продуктовый вызывающий** (разбор дерева, форма
   ``test_seed_call_path.py``); проба срывом — убрать вызов из ``cli.py``: узел
   обязан покраснеть и НАЗВАТЬ функцию. Число вызывающих сверяется на ``== 1``,
   а не ``> 0``: второй вызывающий означает два расписания сметания;
3. **вызывающий ОБЪЯВЛЕН В ПОСТАВКЕ** (сервис ``sweep`` в ``compose.yaml``,
   форма ``09-20``: вырез блока по имени плюс список сервисов).

Ни одно из трёх не следует из двух других: функция без вызывающего зелена по
поведению; вызывающий без сервиса — глагол, который в поднятом контуре не
запускает никто; сервис без подкоманды — контейнер, падающий на разборе
аргументов.

ДВЕРЬ ПЕРЕЧИСЛЕНИЯ ТЕНАНТОВ
----------------------------

Проход идёт ПО ТЕНАНТАМ, каждый — своей транзакцией ``_ingest_uow`` (RLS, а
не предикат в питоне). Список тенантов процессу без per-tenant GUC не виден по
построению, и его отдаёт объявленная definer-дверь
``app.import_batch_expired_tenants(p_now)`` — форма ``app.mailbox_list``
(``0013``): дверь называет тенантов, работа идёт под их RLS. Дверь — только
предфильтр по ``expires_at``; ПРАВИЛО (применённый не сметается) живёт одним
домом — ``sweep_expired_imports``. Дверь объявлена в
``SECURITY_DEFINER_FUNCTIONS`` (``test_db_guards.py``) с причиной, и узел ниже
утверждает, что она отдаёт ровно тенантов с просроченными строками.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.imports import sweep as sweep_module
from corecrm.app.imports.sweep import PREVIEW_TTL, STATE_APPLIED, sweep_expired_imports
from tests.boundary import test_delivery_contract as delivery
from tests.integration import test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database

#: Функция прохода и её модуль-ВЛАДЕЛЕЦ: определение вызовом не является.
SWEEP_ENTRY: Final = "sweep_expired_imports"
SWEEP_OWNER: Final = "app/imports/sweep.py"

#: Единственный дом вызывающего. Число — РОВНО один вызов: второй означал бы
#: второе расписание сметания.
EXPECTED_CALLERS: Final[dict[str, int]] = {"cli.py": 1}

#: Имя сервиса поставки и подкоманды — одно слово.
SWEEP_SERVICE: Final = "sweep"

#: Секрет прикладной роли: единственный, который процессу нужен.
DB_SECRET: Final = "db_app_password"

#: Дверь перечисления тенантов с просроченными предпросмотрами.
EXPIRED_TENANTS_DOOR: Final = "app.import_batch_expired_tenants"


class _Journal:
    """Журнал прохода, собранный записями. Форма — ``test_call_recording._SweepLog``.

    ``structlog`` настроен с ``cache_logger_on_first_use``, то есть
    ``capture_logs`` не перехватил бы логгер, связанный при импорте.
    """

    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.records.append((event, fields))

    debug = info = warning = error = _record

    def names(self) -> list[str]:
        return [name for name, _ in self.records]


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def tenants(
    owner: psycopg.Connection[TupleRow],
) -> AsyncIterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два тенанта с человеком в каждом — авторы предпросмотров. Убирает за собой."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"s-{tenant_id.hex[:12]}", "Узел сметания"),
        )
        owner.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (_author_of(tenant_id), tenant_id, f"u-{tenant_id.hex[:12]}@example.test", "Менеджер"),
        )
    yield pair
    for table in ("app.import_batch", "app.app_user"):
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _author_of(tenant_id: uuid.UUID) -> uuid.UUID:
    """Автор тенанта — детерминирован от тенанта, чтобы не таскать пару."""
    return uuid.uuid5(tenant_id, "author")


def plant(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    expires_at: datetime,
    state: str = "ready",
) -> uuid.UUID:
    """Строка предпросмотра — владельцем, с заданным сроком и состоянием."""
    batch_id = uuid.uuid4()
    owner.execute(
        "insert into app.import_batch"
        " (id, tenant_id, created_by, file_name, file_size_bytes, file_format,"
        "  content_hash, row_count, will_create, will_match, will_skip, state,"
        "  expires_at, applied_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, 0, 0, 0, 0, %s, %s, %s)",
        (
            batch_id,
            tenant_id,
            _author_of(tenant_id),
            "клиенты.csv",
            1024,
            "csv",
            uuid.uuid4().hex,
            state,
            expires_at,
            expires_at if state == STATE_APPLIED else None,
        ),
    )
    return batch_id


def _ids_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> set[uuid.UUID]:
    return {
        row[0]
        for row in owner.execute(
            "select id from app.import_batch where tenant_id = %s", (tenant_id,)
        ).fetchall()
    }


# ---------------------------------------------------------------------------
# Поведение прохода — под RLS, ролью приложения
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_an_expired_preview_disappears_and_a_fresh_one_stays(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Оба конца срока порознь: ДО — строка на месте, ПОСЛЕ — её нет, и адрес назван."""
    tenant_a, _ = tenants
    now = datetime.now(UTC)
    stale = plant(owner, tenant_a, expires_at=now - timedelta(minutes=1))
    fresh = plant(owner, tenant_a, expires_at=now + PREVIEW_TTL)

    async with cli._ingest_uow(database, tenant_a) as uow:
        swept = await sweep_expired_imports(uow, now=now)

    assert swept == (stale,), (
        f"проход назвал не тот адрес: {swept}. Число вместо адресов отвечает «сколько» "
        f"там, где расследованию нужно «какие»"
    )
    assert _ids_of(owner, tenant_a) == {fresh}, "непросроченный предпросмотр не пережил проход"


@pytest.mark.db
async def test_an_applied_preview_is_not_swept_even_when_expired(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Применённый предпросмотр — доказательство того, что импорт БЫЛ; срок его не касается."""
    tenant_a, _ = tenants
    now = datetime.now(UTC)
    applied = plant(owner, tenant_a, expires_at=now - timedelta(days=3), state=STATE_APPLIED)
    stale = plant(owner, tenant_a, expires_at=now - timedelta(days=3))

    async with cli._ingest_uow(database, tenant_a) as uow:
        swept = await sweep_expired_imports(uow, now=now)

    assert swept == (stale,), swept
    assert _ids_of(owner, tenant_a) == {applied}, (
        "применённый предпросмотр сметён: исчезло доказательство того, что импорт был"
    )


@pytest.mark.db
async def test_the_moment_is_the_argument_and_not_the_clock_of_the_base(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Проход меряет ПЕРЕДАННЫМ моментом: строка, просроченная по часам базы, но не по
    ``now`` прохода, остаётся. Иначе «одно значение на проход» было бы обещанием."""
    tenant_a, _ = tenants
    now = datetime.now(UTC)
    just_expired = plant(owner, tenant_a, expires_at=now - timedelta(minutes=1))

    async with cli._ingest_uow(database, tenant_a) as uow:
        swept = await sweep_expired_imports(uow, now=now - timedelta(minutes=2))

    assert swept == (), f"проход мерил не переданным моментом: {swept}"
    assert _ids_of(owner, tenant_a) == {just_expired}


@pytest.mark.db
async def test_a_pass_under_tenant_a_does_not_touch_tenant_b(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``T-10-15-03``: изоляцию прохода держит RLS транзакции, а не предикат в питоне."""
    tenant_a, tenant_b = tenants
    now = datetime.now(UTC)
    mine = plant(owner, tenant_a, expires_at=now - timedelta(hours=1))
    theirs = plant(owner, tenant_b, expires_at=now - timedelta(hours=1))

    async with cli._ingest_uow(database, tenant_a) as uow:
        swept = await sweep_expired_imports(uow, now=now)

    assert swept == (mine,), swept
    assert _ids_of(owner, tenant_b) == {theirs}, "проход тенанта A унёс просроченное тенанта B"


# ---------------------------------------------------------------------------
# Проход процесса: дверь, один момент, молчание пустого прохода
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_the_door_names_the_tenants_with_expired_previews_and_nobody_else(
    database: Database, owner: psycopg.Connection[TupleRow], tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Дверь отдаёт тенантов с просроченными строками — ролью приложения БЕЗ GUC.

    Спрашивается ПРОДУКТОВЫМ путём (``cli._sweep_tenants``: транзакция нулевого
    тенанта, один вызов двери), а не своим соединением: свой путь доказывал бы
    дверь и ничего не говорил бы о том, ходит ли в неё процесс. Обе половины:
    тенант с просроченной строкой назван, тенант только со свежей — нет. Без
    обхода процесс видел бы ноль тенантов и «работал» с пустым результатом —
    тот самый тихий отказ (Pitfall 6 фазы 3).
    """
    tenant_a, tenant_b = tenants
    now = datetime.now(UTC)
    plant(owner, tenant_a, expires_at=now - timedelta(hours=1))
    plant(owner, tenant_b, expires_at=now + timedelta(hours=1))

    listed = set(await cli._sweep_tenants(database, now=now))
    assert tenant_a in listed, "тенант с просроченным предпросмотром дверью не назван"
    assert tenant_b not in listed, "тенант без просроченных назван дверью"


@pytest.mark.db
async def test_the_pass_takes_one_moment_for_every_tenant(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenants: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``now`` — ОДНО значение на проход, и оно доезжает до каждого тенанта.

    Два тенанта с просроченными строками; проход обязан спросить обоих и
    передать обоим ОДИН И ТОТ ЖЕ момент — иначе строка, попавшая между двумя
    «сейчас», получила бы исход, зависящий от планировщика.
    """
    tenant_a, tenant_b = tenants
    now = datetime.now(UTC)
    plant(owner, tenant_a, expires_at=now - timedelta(hours=1))
    plant(owner, tenant_b, expires_at=now - timedelta(hours=1))
    seen: list[datetime] = []

    async def _spy(uow: Any, *, now: datetime) -> tuple[uuid.UUID, ...]:
        seen.append(now)
        return ()

    monkeypatch.setattr(sweep_module, SWEEP_ENTRY, _spy)

    await cli._import_sweep(database, now=now)

    assert len(seen) == 2, f"проход спросил не обоих тенантов: {len(seen)} вызовов"
    assert len(set(seen)) == 1, f"проход взял «сейчас» порознь: {seen}"
    assert seen[0] == now, "момент прохода не тот, что передан"


@pytest.mark.db
async def test_an_empty_pass_is_silent_and_a_full_one_names_the_number(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenants: tuple[uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пустой проход МОЛЧИТ; непустой пишет одну строку с числом."""
    tenant_a, _ = tenants
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)
    now = datetime.now(UTC)

    swept = await cli._import_sweep(database, now=now)
    assert swept == (), swept
    assert journal.names() == [], f"пустой проход написал в журнал: {journal.records}"

    stale = plant(owner, tenant_a, expires_at=now - timedelta(hours=1))
    swept = await cli._import_sweep(database, now=now)
    assert swept == (stale,), swept
    assert journal.names() == ["sweep.imports.done"], journal.records
    assert journal.records[0][1]["swept"] == 1, journal.records


# ---------------------------------------------------------------------------
# Вызывающий: ровно один, и он в поставке
# ---------------------------------------------------------------------------


def test_the_sweep_has_exactly_one_product_caller() -> None:
    """У ``sweep_expired_imports`` ровно ОДИН вызывающий в продукте — ``cli.py``.

    Проба срывом: убрать вызов из ``cli.py`` — узел обязан покраснеть и НАЗВАТЬ
    функцию. ``== 1``, а не ``> 0``: второй вызывающий означает два расписания.
    """
    callers = delivery.product_callers(SWEEP_ENTRY, owner=SWEEP_OWNER)
    assert callers == EXPECTED_CALLERS, (
        f"у `{SWEEP_ENTRY}` вызывающие в продукте: {callers}, ожидался ровно "
        f"{EXPECTED_CALLERS}. Функция без вызывающего — это D-09-28, долг с ценой: "
        f"просроченные предпросмотры копятся навсегда при зелёных узлах поведения"
    )


def test_the_prober_of_callers_is_silent_where_there_is_no_caller() -> None:
    """Канарейка прибора — в ЭТОМ доме утверждения (дисциплина ``09-20``)."""
    assert (
        delivery.product_callers(delivery.TELEPHONY_INTERNAL_ONLY, owner=delivery.RETENTION_OWNER)
        == {}
    ), "прибор нашёл вызывающих у имени, которое зовёт только собственный модуль"


@delivery.needs_delivery_manifest
def test_the_sweep_is_declared_in_the_delivery() -> None:
    """Подкоманда в разборе И сервис в ``compose.yaml`` — две половины порознь.

    Форма ``09-20``: вырез блока по имени, список сервисов, команда контейнера.
    Комментарии снимаются: комментарий рядом с ключом НАЗЫВАЕТ переменную.
    """
    assert SWEEP_SERVICE in delivery.parser_subcommands(delivery.CLI_SOURCE.read_text("utf-8")), (
        f"подкоманды `{SWEEP_SERVICE}` нет в разборе точки входа"
    )
    text = delivery.COMPOSE.read_text("utf-8")
    services = delivery.declared_services(text)
    assert SWEEP_SERVICE in services, (
        f"сервиса `{SWEEP_SERVICE}` нет в поставке: {services}. Подкоманда существует, но в "
        f"поднятом контуре её не запускает никто — просроченные предпросмотры копятся навсегда"
    )
    block = delivery.without_comments(delivery.service_block(text, SWEEP_SERVICE))
    assert block, f"вырез блока `{SWEEP_SERVICE}` пуст — сломан вырез, а не поставка"
    body = "\n".join(block)
    assert f'command: ["corecrm", "{SWEEP_SERVICE}"]' in body, body
    assert any(line.strip() == f"- {DB_SECRET}" for line in block), (
        f"`{SWEEP_SERVICE}` не подключает секрет {DB_SECRET}"
    )
    assert "migrate:" in body, "сметание читает app.import_batch — до наката схемы её нет"
    assert not any(line.strip().startswith("ports:") for line in block), (
        "у сметания есть секция ports — процессу нечего слушать"
    )
    assert delivery.NATS_URL_KEY not in body, (
        "у сметания объявлен адрес брокера: оно ничего не публикует"
    )


def test_the_ttl_is_one_number_on_the_server() -> None:
    """Срок — число С СЕРВЕРА и одним домом (открытый вопрос 3, правило ``05-14``)."""
    assert PREVIEW_TTL == timedelta(hours=24), PREVIEW_TTL
