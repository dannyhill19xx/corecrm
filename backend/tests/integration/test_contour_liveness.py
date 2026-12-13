"""Запись в удалённый контур отказывает в базе при любом порядке действий (``D-12.1-21``).

Решение владельца 2026-11-28 «запрет в базе» (план ``12.1-23``, поправка координатора): КАЖДАЯ
транзакция при установке тенанта проверяет, что контур жив. До плана строка реестра удалённого
контура оставалась надгробием, и каждый внешний ключ ``(tenant_id) references app.tenant`` для
неё выполнялся: писатель, начавший транзакцию до коммита удаления (запрос ``api``), и
потребитель, обработавший сообщение после него (воркер: ``indexer.record_build``,
``embed_cache``), клали строку в удалённый контур. Процедура RUNBOOK (пустые очереди и ``down``)
остаётся — она закрывает то, что продукт не видит; механизм закрывает остальное.

Механизм — ``app.assert_contour_alive(uuid)`` (ревизия ``0054``): строка реестра своего тенанта
берётся ``for key share`` и надгробие отказывает SQLSTATE ``TD002``. Блокировка несущая:
удаление берёт строку ``for update`` и потому ЖДЁТ транзакцию, уже поставившую тенант, а
транзакция, поставившая тенант после блокировки удаления, ждёт его коммита и перечитывает
строку — и видит надгробие. Порядков три, и узел на каждый:

1. **после** — удаление закоммичено, транзакция контура открывается: отказ ``TD002`` на входе,
   ни одной строки; шина отвечает объявленным отказом ``CommandRejected``;
2. **во время** — удаление держит строку и ещё не закоммичено, транзакция контура открывается: она
   ждёт и после коммита удаления отказывает;
3. **до** — транзакция поставила тенант раньше удаления и пишет, пока удаление ждёт: удаление
   дожидается её коммита и снимает её строку. Это и есть «запрос в полёте»: без блокировки
   удаление прошло бы, не дожидаясь, и строка легла бы ПОСЛЕ него.

Плюс путь воркера (свой интерпретатор окружения воркера, тот же ``set_scope_context`` и
``record_build``, что у сборки по сообщению) и живой контур, которого правка не задевает.
Перепись мест постановки тенанта держит, что проверку зовёт каждое, кроме объявленных.

Только testcontainers: узлы кладут и удаляют контуры.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands.client_create import CreateClient
from corecrm.app.defaults import capabilities_of
from corecrm.app.tenants import deletion
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from tests.integration import test_auth, test_tenant_create

app_role_url = test_auth.app_role_url
laid = test_tenant_create.laid
owner = test_tenant_create.owner
database = test_tenant_create.database

pytestmark = [pytest.mark.slow, pytest.mark.db]

REPO: Final[Path] = Path(__file__).resolve().parents[3]

#: SQLSTATE отказа (ревизия ``0054``): класс ``TD`` — удаление контура, ``TD001`` — дверь
#: обезличивания на живом контуре (``0047``).
CONTOUR_DELETED_STATE: Final = "TD002"

#: Сколько ждать, прежде чем утверждать «транзакция стоит на блокировке», секунды.
BLOCKED_FOR: Final = 1.5

#: Запись контура, у которой внешний ключ ведёт ТОЛЬКО в реестр: строка состояния индекса той
#: же формы, что пишет воркер (``indexer.record_build``). Ключ на клиента или человека дал бы
#: отказ внешнего ключа после удаления и сделал бы пробу слепой.
_WRITE_SQL: Final = (
    "insert into app.index_state (tenant_id, scope_kind, scope_id, audience)"
    " values (%s, 'client', %s, 'user')"
)
_WRITTEN_SQL: Final = "select count(*) from app.index_state where tenant_id = %s"

#: Интерпретатор окружения воркера — раскладка ``.venv`` разная на Windows и POSIX.
WORKER_PYTHON: Final[tuple[Path, ...]] = (
    REPO / "worker" / ".venv" / "Scripts" / "python.exe",
    REPO / "worker" / ".venv" / "bin" / "python",
)

#: Запись воркера по сообщению: тенант-контекст ОДНОЙ формой воркера и строка состояния индекса.
_WORKER_PROGRAM: Final = """
import sys, uuid, psycopg
from corecrm_worker.indexer import record_build, set_scope_context
dsn, tenant = sys.argv[1], sys.argv[2]
try:
    with psycopg.connect(dsn) as conn, conn.transaction():
        set_scope_context(conn, tenant)
        record_build(conn, tenant_id=tenant, client_id=uuid.uuid4(), epoch=1,
                     watermark_outbox_id=None, chunk_count=0, skipped_without_client=0,
                     embed_model_version="probe", engine_version="probe",
                     chunker_version="probe")
except psycopg.Error as refused:
    print("refused", refused.sqlstate)
    sys.exit(3)
print("written")
"""


def _create(app_role_url: str, monkeypatch: pytest.MonkeyPatch, laid: list[uuid.UUID]) -> str:
    slug = test_tenant_create._slug()
    laid.append(contour_id_for(slug))
    assert (
        test_tenant_create._run_cli(app_role_url, monkeypatch, *test_tenant_create._cli_args(slug))
        == 0
    )
    return slug


async def _lay(database: Database, laid: list[uuid.UUID]) -> str:
    """Контур проходом онбординга напрямую — для узлов, которые сами идут в цикле событий."""
    slug = test_tenant_create._slug()
    laid.append(contour_id_for(slug))
    await test_tenant_create._pass(database, slug)
    return slug


def _delete(migrated_db: str, slug: str) -> Any:
    with psycopg.connect(migrated_db) as conn:
        return deletion.delete_contour(conn, slug)


def _system(tenant_id: uuid.UUID) -> Actor:
    return Actor(
        kind="system", id=UserId(uuid.uuid4()), tenant=TenantId(tenant_id), capabilities=frozenset()
    )


def _written(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    row = owner.execute(_WRITTEN_SQL, (tenant_id,)).fetchone()
    assert row is not None
    return int(row[0])


def _sqlstate(failure: BaseException) -> str | None:
    link: BaseException | None = failure
    while link is not None:
        state = getattr(link, "sqlstate", None)
        if isinstance(state, str):
            return state
        link = link.__cause__ or link.__context__
    return None


async def test_after_the_delete_a_transaction_of_the_contour_is_refused_and_writes_nothing(
    database: Database,
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    laid: list[uuid.UUID],
) -> None:
    """Порядок «после»: отказ ``TD002`` на входе транзакции; шина — объявленный отказ."""
    from corecrm.app import failures

    gone = await _lay(database, laid)
    alive = await _lay(database, laid)
    gone_id, alive_id = contour_id_for(gone), contour_id_for(alive)
    _delete(migrated_db, gone)

    with pytest.raises(Exception) as refused:
        async with database.unit_of_work(_system(gone_id)) as uow:
            await uow.execute(_WRITE_SQL, (str(gone_id), str(uuid.uuid4())))
    # Число SQLSTATE — в двух домах (ревизия и приложение): узел держит их равенство на базе.
    assert _sqlstate(refused.value) == CONTOUR_DELETED_STATE == failures.CONTOUR_DELETED_STATE, (
        repr(refused.value)
    )
    assert _written(owner, gone_id) == 0

    admin = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(gone_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    with pytest.raises(CommandRejected) as rejected:
        await CommandBus(database).execute(
            CreateClient(
                client_id=ClientId(uuid.uuid4()), legal_name="ООО «Ромашка»", short_name="Ромашка"
            ),
            admin,
            idempotency_key=str(uuid.uuid4()),
        )
    assert str(rejected.value) == failures.CONTOUR_DELETED_LINE

    # Живой контур не задет: транзакция открывается, запись ложится.
    async with database.unit_of_work(_system(alive_id)) as uow:
        await uow.execute(_WRITE_SQL, (str(alive_id), str(uuid.uuid4())))
    assert _written(owner, alive_id) == 1


async def test_a_transaction_opened_while_the_delete_holds_the_row_waits_and_is_refused(
    database: Database,
    migrated_db: str,
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    laid: list[uuid.UUID],
) -> None:
    """Порядок «во время»: удаление держит строку, не закоммичено — транзакция ждёт, отказывает."""
    slug = await _lay(database, laid)
    tenant_id = contour_id_for(slug)

    with psycopg.connect(migrated_db) as deleting:
        # Первые шаги удаления — строка реестра под блокировкой и надгробие, без коммита.
        deleting.execute("select id from app.tenant where slug = %s for update", (slug,))
        deleting.execute("update app.tenant set deleted_at = now() where id = %s", (tenant_id,))

        async def write() -> None:
            async with database.unit_of_work(_system(tenant_id)) as uow:
                await uow.execute(_WRITE_SQL, (str(tenant_id), str(uuid.uuid4())))

        task = asyncio.create_task(write())
        await asyncio.sleep(BLOCKED_FOR)
        assert not task.done(), (
            "транзакция контура не ждала удаления: тенант поставлен без блокировки строки реестра"
            + ("" if not task.done() or task.exception() is None else f" ({task.exception()!r})")
        )
        deleting.commit()

    with pytest.raises(Exception) as refused:
        await asyncio.wait_for(task, timeout=30)
    assert _sqlstate(refused.value) == CONTOUR_DELETED_STATE, repr(refused.value)


async def test_a_transaction_that_set_the_tenant_first_is_waited_for_and_its_row_removed(
    database: Database,
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    laid: list[uuid.UUID],
) -> None:
    """Порядок «до» — запрос в полёте: удаление ждёт его коммита и снимает его строку."""
    slug = await _lay(database, laid)
    tenant_id = contour_id_for(slug)

    async with database.unit_of_work(_system(tenant_id)) as uow:
        removing = asyncio.create_task(asyncio.to_thread(_delete, migrated_db, slug))
        await asyncio.sleep(BLOCKED_FOR)
        assert not removing.done(), (
            "удаление прошло, не дождавшись транзакции, уже поставившей тенант: её строка "
            "ляжет после него"
        )
        await uow.execute(_WRITE_SQL, (str(tenant_id), str(uuid.uuid4())))

    report = await asyncio.wait_for(removing, timeout=60)
    assert not report.already
    assert _written(owner, tenant_id) == 0, "строка транзакции в полёте пережила удаление"


def test_the_workers_write_by_message_is_refused_after_the_delete_and_lands_in_a_live_contour(
    migrated_db: str,
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    laid: list[uuid.UUID],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Путь воркера: та же постановка тенанта и та же запись, что у сборки по сообщению."""
    python = next((path for path in WORKER_PYTHON if path.is_file()), None)
    if python is None:
        pytest.skip(f"окружения воркера нет ({[str(p) for p in WORKER_PYTHON]}): узел пропущен")
    gone = _create(app_role_url, monkeypatch, laid)
    alive = _create(app_role_url, monkeypatch, laid)
    _delete(migrated_db, gone)

    def run(slug: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(python), "-I", "-c", _WORKER_PROGRAM, app_role_url, str(contour_id_for(slug))],
            cwd=REPO / "worker",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )

    refused = run(gone)
    assert refused.returncode == 3, (refused.returncode, refused.stdout, refused.stderr[-800:])
    assert refused.stdout.split() == ["refused", CONTOUR_DELETED_STATE], refused.stdout
    assert _written(owner, contour_id_for(gone)) == 0

    written = run(alive)
    assert written.returncode == 0, (written.returncode, written.stdout, written.stderr[-800:])
    assert _written(owner, contour_id_for(alive)) == 1


#: Места постановки тенанта, которые проверку живости НЕ зовут, — с доводом.
TENANT_SETTERS_WITHOUT_THE_CHECK: Final[dict[str, str]] = {
    "backend/src/corecrm/app/tenants/deletion.py": (
        "удаление само: владелец ставит тенант своему контуру уже под блокировкой for update и "
        "до надгробия; проверка в той же транзакции была бы вопросом к самому себе"
    ),
    "backend/src/corecrm/cli.py": (
        "снимок бэкапа считает очереди живых контуров: только чтение, repeatable read, список "
        "контуров снят тем же снимком с предикатом deleted_at is null"
    ),
}

_SETTER: Final = re.compile(r"set_config\('app\.tenant_id', %s")
_CHECK: Final = "app.assert_contour_alive("


def test_every_place_that_sets_the_tenant_calls_the_liveness_check_or_says_why_not() -> None:
    """Перепись: каждое место ``set_config('app.tenant_id', %s, …)`` в продукте зовёт проверку."""
    roots = (REPO / "backend" / "src", REPO / "worker" / "src")
    setters = sorted(
        path.relative_to(REPO).as_posix()
        for root in roots
        for path in root.rglob("*.py")
        if _SETTER.search(path.read_text(encoding="utf-8"))
    )
    # Перепись не слепа: мест не меньше четырёх (транзакция бэкенда, воркер, удаление, бэкап).
    assert len(setters) >= 4, setters
    unchecked = [
        path
        for path in setters
        if path not in TENANT_SETTERS_WITHOUT_THE_CHECK
        and _CHECK not in (REPO / path).read_text(encoding="utf-8")
    ]
    assert not unchecked, f"тенант ставится без проверки живости контура: {unchecked}"
    stale = [path for path in TENANT_SETTERS_WITHOUT_THE_CHECK if path not in setters]
    assert not stale, f"объявленные исключения переписи тенант больше не ставят: {stale}"
