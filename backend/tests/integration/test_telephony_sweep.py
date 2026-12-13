"""Сметание сроков телефонии — в процессе ``sweep``, и контур БЕЗ приёмника АТС сметается тоже.

ПРЕДМЕТ, ЧИСЛОМ (критерий 6 § Phase 12.1, ``D-09-28``)
------------------------------------------------------

До плана ``12.1-13`` вызывающий ``expire_awaiting_recordings`` и ``erase_expired_recordings``
был один — задача сметания процесса ``ari``, — и обходила она контуры из перечня АТС
(``app.telephony_list()``). Множество контуров, у которых сроки сметаются, равнялось
множеству контуров с настроенной АТС: у контура без приёмника — сид (104 записи из 240
старше срока, замер ``09-21``) или заказчик, выключивший АТС, — срок хранения не исполнялся
вовсе, а вкладка «Телефония» честно показывала «90 дней» (ст. 13.11 КоАП).

Теперь обе работы — часть прохода ``corecrm sweep``: контуры называет дверь
``app.telephony_sweep_tenants`` (ревизия ``0049``) по ДАННЫМ — звонкам и сроку хранения, —
работа идёт под RLS контура транзакцией ``_ingest_uow``. Третья работа прохода — возврат
зависшей расшифровки по моменту заявки (план ``12.1-15``, ``D-09-29``) — держится узлами
``test_stuck_transcription.py``; здесь она входит в «один момент» и в «пустой проход молчит».
Файл держит четыре предмета:

1. **процесс целиком** — ``sweep --once`` на контуре без АТС снимает просроченную запись
   двух дорожек и переводит просроченное ожидание в ``no_recording``;
2. **один момент на проход** — импорт и телефония, и все три работы каждого контура, меряют
   одним ``now``;
3. **независимость работ** — отказ одной не уносит другую, пустой проход молчит;
4. **перепись вызывающих** — обе работы зовёт только ``sweep``; из процесса ``ari`` они
   недостижимы, ``_ari_sweep`` и ``_ari_sweeper`` удалены.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.documents.storage import path_for
from corecrm.app.telephony import recording as recording_module
from corecrm.app.telephony import retention as retention_module
from corecrm.app.telephony.recording import (
    RECORDING_WAIT,
    STATE_AFTER_DELETION,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_WAITING,
)
from corecrm.settings import get_settings
from tests.boundary import test_delivery_contract as delivery
from tests.integration import test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database

pytestmark = [pytest.mark.db]

#: Работы телефонии и их модули-владельцы: определение вызовом не является.
EXPIRY_ENTRY: Final = "expire_awaiting_recordings"
EXPIRY_OWNER: Final = "app/telephony/recording.py"
RETENTION_ENTRY: Final = "erase_expired_recordings"
RETENTION_OWNER: Final = "app/telephony/retention.py"

#: Читатель третьей работы — зависшие расшифровки контура (план ``12.1-15``).
STUCK_READER: Final = "stuck_transcriptions"

#: Дома вызывающих по работам — ровно по вызову. Расписание у обеих одно — точка входа
#: (``cli.py``); загрузчик сида зовёт перевод ожиданий ОДИН раз на своём наборе (сид кладёт
#: состояние ``no_recording`` ПРОДУКТОВЫМ писателем, ``seed/loader.py::write_calls``) — это
#: не второе расписание, и он назван здесь, а не спрятан ``> 0``.
EXPECTED_CALLERS: Final[dict[str, dict[str, int]]] = {
    "expire_awaiting_recordings": {"cli.py": 1, "seed/loader.py": 1},
    "erase_expired_recordings": {"cli.py": 1},
}

#: Главный цикл процесса ``sweep`` и вход процесса ``ari`` — корни переписи достижимости.
SWEEP_ROOT: Final = "_sweep_cycles"
ARI_ROOT: Final = "_ari_serve"

#: Строки журнала, которыми проход называет отказ КАЖДОЙ из двух работ ПОРОЗНЬ.
EXPIRE_FAILED: Final = "sweep.telephony.expire.failed"
ERASE_FAILED: Final = "sweep.telephony.erase.failed"

#: Срок хранения контура узла, дней.
RETENTION_DAYS: Final = 30


class _Journal:
    """Журнал прохода, собранный записями (форма ``test_import_sweep._Journal``)."""

    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.records.append((event, fields))

    debug = info = warning = error = _record

    def names(self) -> list[str]:
        return [name for name, _ in self.records]


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def contours(owner: psycopg.Connection[TupleRow]) -> Iterator[list[uuid.UUID]]:
    """Три голых контура БЕЗ АТС — владельцем. Убирает за собой."""
    laid = [uuid.uuid4() for _ in range(3)]
    for tenant_id in laid:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"w-{tenant_id.hex[:12]}", "Узел сметания телефонии"),
        )
    yield laid
    for table in ("app.call_track", "app.call", "app.telephony_config"):
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (laid,))
    owner.execute("delete from app.tenant where id = any(%s)", (laid,))


@pytest.fixture
def volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Корень тома байтов — переменной окружения, как в поставке (``compose.yaml``)."""
    root = tmp_path / "documents"
    root.mkdir()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


def _plant_waiting(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    """Звонок, ждущий запись дольше срока ожидания."""
    call_uuid = uuid.uuid4()
    owner.execute(
        "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at)"
        " values (%s, %s, %s, 'in', '+70000000000', %s)",
        (
            call_uuid,
            tenant_id,
            f"wait-{call_uuid.hex[:12]}",
            datetime.now(UTC) - RECORDING_WAIT - timedelta(minutes=5),
        ),
    )
    return call_uuid


def _plant_expired_two_legs(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, root: Path
) -> tuple[uuid.UUID, tuple[str, str]]:
    """Строка телефонии БЕЗ АТС (только срок хранения), звонок двух дорожек старше срока,
    байты обеих — на томе по ``path_for(тенант, хэш)``."""
    owner.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, 'Разговор записывается', %s)",
        (tenant_id, RETENTION_DAYS),
    )
    legs = []
    for side in ("r", "t"):
        data = f"RIFF----WAVEfmt {tenant_id}-{side}".encode()
        digest = hashlib.sha256(data).hexdigest()
        target = root / path_for(tenant_id, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        legs.append(digest)
    client, internal = legs
    call_uuid = uuid.uuid4()
    owner.execute(
        "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
        " transcript_state, recording_path, recording_sha256)"
        " values (%s, %s, %s, 'in', '+70000000000', %s, 'done', 'r.wav16', %s)",
        (
            call_uuid,
            tenant_id,
            f"old-{call_uuid.hex[:12]}",
            datetime.now(UTC) - timedelta(days=RETENTION_DAYS + 1),
            client,
        ),
    )
    for side, digest in (("client", client), ("internal", internal)):
        owner.execute(
            "insert into app.call_track (id, tenant_id, call_uuid, side, content_hash,"
            " recording_format, filename) values (%s, %s, %s, %s, %s, 'wav16', %s)",
            (uuid.uuid4(), tenant_id, call_uuid, side, digest, f"{side}.wav16"),
        )
    return call_uuid, (client, internal)


def _sweep_once(dsn: str) -> int:
    """Один проход ПРОДУКТОВОЙ командой ``corecrm sweep --once``. Код возврата.

    DSN — роли ПРИЛОЖЕНИЯ (форма ``test_channel_poll._ingest_once``): RLS и гранты
    проверяются тем же путём, каким их исполняет поставка; владелец прошёл бы и без них.
    """
    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = dsn
    get_settings.cache_clear()
    try:
        return cli.main(["sweep", "--once"])
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()


def _call(owner: psycopg.Connection[TupleRow], call_uuid: uuid.UUID) -> tuple[Any, ...]:
    row = owner.execute(
        "select transcript_state, recording_sha256,"
        "       (select count(*) from app.call_track t where t.call_uuid = c.id)"
        "  from app.call c where c.id = %s",
        (call_uuid,),
    ).fetchone()
    assert row is not None, "строка звонка исчезла"
    return tuple(row)


# ===========================================================================
# 1. Процесс целиком: контур без АТС сметается
# ===========================================================================


@pytest.mark.slow
def test_sweep_once_erases_both_legs_of_a_contour_without_a_pbx_and_gives_up_a_stale_wait(
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    volume: Path,
    app_role_url: str,
) -> None:
    """``corecrm sweep --once``: контур БЕЗ конфигурации АТС сметается так же, как с ней.

    Контур A — строка телефонии без единого ключа АТС (только срок хранения 30 дней) и
    звонок двух дорожек 31 дня от роду: после прохода ``recording_deleted``, адреса нет,
    строк дорожек нет, на томе ни одного из двух файлов. Контур B — без строки телефонии
    вовсе, звонок ждёт запись дольше ``RECORDING_WAIT``: после прохода ``no_recording``.

    Обе половины «сначала есть»: состояние и файлы до прохода утверждаются, иначе узел зелен
    на контуре, где удалять было нечего.
    """
    without_pbx, waiting, _ = contours
    erased_call, legs = _plant_expired_two_legs(owner, without_pbx, volume)
    stale_call = _plant_waiting(owner, waiting)
    files = [volume / path_for(without_pbx, digest) for digest in legs]
    assert all(path.is_file() for path in files), "байтов нет — узел холост"
    assert _call(owner, erased_call)[2] == 2
    assert _call(owner, stale_call)[0] == STATE_WHILE_WAITING

    assert _sweep_once(app_role_url) == 0

    state, address, tracks = _call(owner, erased_call)
    left = [path.name for path in files if path.exists()]
    assert (state, address, tracks, left) == (STATE_AFTER_DELETION, None, 0, []), (
        f"контур без АТС не сметён: состояние {state}, адрес {address}, дорожек {tracks}, "
        f"файлов осталось {len(left)}. Срок хранения у контура без приёмника не исполняется — "
        "D-09-28"
    )
    assert _call(owner, stale_call)[0] == STATE_AFTER_THE_WAIT, (
        "просроченное ожидание записи не переведено в «Звонок не записан» проходом sweep"
    )


# ===========================================================================
# 2. Один момент на проход
# ===========================================================================


@pytest.mark.slow
async def test_one_sweep_cycle_measures_imports_and_telephony_by_the_same_moment(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``now`` — ОДНО значение на проход: его получают и импорт, и телефония.

    Две части прохода, взявшие «сейчас» каждая сама, померили бы разные моменты, и
    строка, попавшая между ними, получила бы исход, зависящий от планировщика.
    """
    seen: dict[str, datetime] = {}

    async def _spy_imports(db: Any, *, now: datetime) -> tuple[uuid.UUID, ...]:
        seen["imports"] = now
        return ()

    async def _spy_telephony(db: Any, *, now: datetime) -> tuple[int, int, int]:
        seen["telephony"] = now
        return 0, 0, 0

    monkeypatch.setattr(cli, "_import_sweep", _spy_imports)
    monkeypatch.setattr(cli, "_telephony_sweep", _spy_telephony)

    assert await cli._sweep_cycles(database, once=True, stop=asyncio.Event()) == 0
    assert set(seen) == {"imports", "telephony"}, f"проход сделал не обе части: {sorted(seen)}"
    assert seen["imports"] == seen["telephony"], f"части прохода мерили разными моментами: {seen}"


@pytest.mark.slow
async def test_every_work_of_every_contour_is_measured_by_the_moment_of_the_pass(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Три работы, два контура — все шесть вызовов получают ОДИН момент прохода, не ``None``.

    ``None`` отдал бы порог часам базы: одна операция считала бы по часам процесса, другая —
    по часам кластера, и «одно значение на проход» стало бы обещанием. Третья работа —
    читатель зависших расшифровок (план ``12.1-15``): его порог — тот же момент минус
    ``TRANSCRIPTION_WAIT``.
    """
    first, second, _ = contours
    _plant_waiting(owner, first)
    _plant_waiting(owner, second)
    seen: list[tuple[str, Any]] = []

    async def _spy_expire(uow: Any, *, now: Any) -> tuple[uuid.UUID, ...]:
        seen.append(("expire", now))
        return ()

    async def _spy_erase(uow: Any, store: Any, *, now: Any) -> tuple[Any, ...]:
        seen.append(("erase", now))
        return ()

    async def _spy_stuck(uow: Any, *, now: Any) -> tuple[uuid.UUID, ...]:
        seen.append(("stuck", now))
        return ()

    monkeypatch.setattr(recording_module, EXPIRY_ENTRY, _spy_expire)
    monkeypatch.setattr(retention_module, RETENTION_ENTRY, _spy_erase)
    monkeypatch.setattr(recording_module, STUCK_READER, _spy_stuck)
    moment = datetime.now(UTC)

    await cli._telephony_sweep(database, now=moment)

    # Не меньше двух: дверь кластера узлов может назвать и чужие контуры с работой.
    for work in ("expire", "erase", "stuck"):
        assert sum(1 for name, _ in seen if name == work) >= 2, seen
    assert {now for _, now in seen} == {moment}, f"работы мерили не моментом прохода: {seen}"


# ===========================================================================
# 3. Независимость работ и молчание пустого прохода
# ===========================================================================


@pytest.mark.slow
async def test_a_failing_erasure_does_not_cancel_the_expiry_of_the_wait(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ удаления по сроку НЕ уносит перевод в ``no_recording`` — эффектом в базе.

    ``try/except``, накрывающий обе работы ОДНИМ блоком, зелен на половине узла и краснеет
    только на второй. Проверяется состоянием звонка, а не счётчиком вызовов: счётчик зелен и
    у прохода, чья запись откатилась.
    """
    tenant_id = contours[0]
    call_uuid = _plant_waiting(owner, tenant_id)

    async def _explode(uow: Any, store: Any, *, now: Any) -> tuple[Any, ...]:
        raise RuntimeError("хранилище недоступно")

    monkeypatch.setattr(retention_module, RETENTION_ENTRY, _explode)
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)

    await cli._telephony_sweep_tenant(database, tenant_id, now=datetime.now(UTC))

    assert _call(owner, call_uuid)[0] == STATE_AFTER_THE_WAIT, (
        "отказ удаления по сроку унёс перевод в «Звонок не записан»: две работы связаны одним "
        "блоком"
    )
    assert ERASE_FAILED in journal.names(), (
        f"отказ удаления по сроку не назван в журнале: {journal.names()}"
    )


@pytest.mark.slow
async def test_a_failing_expiry_does_not_cancel_the_erasure_by_retention(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая сторона: отказ перевода в ``no_recording`` НЕ уносит удаление по сроку (152-ФЗ)."""
    tenant_id = contours[0]
    reached: list[Any] = []

    async def _explode(uow: Any, *, now: Any) -> tuple[uuid.UUID, ...]:
        raise RuntimeError("тенант не виден")

    async def _spy_erase(uow: Any, store: Any, *, now: Any) -> tuple[Any, ...]:
        reached.append(now)
        return ()

    monkeypatch.setattr(recording_module, EXPIRY_ENTRY, _explode)
    monkeypatch.setattr(retention_module, RETENTION_ENTRY, _spy_erase)
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)

    await cli._telephony_sweep_tenant(database, tenant_id, now=datetime.now(UTC))

    assert reached, "отказ перевода в «Звонок не записан» унёс удаление по сроку хранения"
    assert EXPIRE_FAILED in journal.names(), journal.names()


@pytest.mark.slow
async def test_an_empty_contour_pass_says_nothing_and_a_full_one_names_the_numbers(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contours: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пустой проход контура МОЛЧИТ; непустой пишет одну строку с тремя числами.

    Строка раз в интервал у контура, где сметать нечего, за сутки даёт сотню записей ни о
    чём, и настоящая теряется среди них (форма ``_import_sweep``).
    """
    tenant_id = contours[0]
    journal = _Journal()
    monkeypatch.setattr(cli, "log", journal)

    now = datetime.now(UTC)
    assert await cli._telephony_sweep_tenant(database, tenant_id, now=now) == (0, 0, 0)
    assert journal.names() == [], f"пустой проход написал в журнал: {journal.records}"

    _plant_waiting(owner, tenant_id)
    now = datetime.now(UTC)
    assert await cli._telephony_sweep_tenant(database, tenant_id, now=now) == (1, 0, 0)
    assert journal.names() == ["sweep.telephony.done"], journal.records
    fields = journal.records[0][1]
    assert (fields["given_up"], fields["erased"], fields["requeued"]) == (1, 0, 0)


# ===========================================================================
# 4. Перепись вызывающих: обе работы зовёт только sweep
# ===========================================================================


def _cli_calls() -> dict[str, set[str]]:
    """Функции верхнего уровня ``cli.py`` → имена, которые они зовут (голым именем или
    атрибутом). Разбором, а не поиском подстроки: имя в докстроке вызовом не является."""
    tree = ast.parse(delivery.CLI_SOURCE.read_text("utf-8"))
    graph: dict[str, set[str]] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        called: set[str] = set()
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                if isinstance(inner.func, ast.Name):
                    called.add(inner.func.id)
                elif isinstance(inner.func, ast.Attribute):
                    called.add(inner.func.attr)
        graph[node.name] = called
    return graph


def _reachable(graph: dict[str, set[str]], root: str) -> set[str]:
    seen: set[str] = set()
    stack = [root]
    while stack:
        name = stack.pop()
        if name in seen or name not in graph:
            continue
        seen.add(name)
        stack.extend(graph[name])
    return seen


@pytest.mark.parametrize(
    ("entry", "owner_module"),
    [(EXPIRY_ENTRY, EXPIRY_OWNER), (RETENTION_ENTRY, RETENTION_OWNER)],
)
def test_the_works_of_telephony_are_called_by_the_sweep_process_alone(
    entry: str, owner_module: str
) -> None:
    """Обе работы зовёт РОВНО один вызов в точке входа, он достижим из ``sweep`` и НЕ из ``ari``.

    Число по файлам — равенством, а не ``> 0``: второй вызывающий — второе расписание (сид
    назван поимённо, :data:`EXPECTED_CALLERS`). Достижимость —
    по графу вызовов ``cli.py``: функция с вызовом обязана быть достижима из главного цикла
    ``sweep`` (``_sweep_cycles``) — иначе проход её не исполняет, и у контура без АТС срок
    не сметается (``D-09-28``), — и недостижима из входа процесса ``ari`` (``_ari_serve``).
    Проба срывом: снять вызов телефонии из ``_sweep_cycles`` — узел красен и называет работу.
    """
    callers = delivery.product_callers(entry, owner=owner_module)
    assert callers == EXPECTED_CALLERS[entry], (
        f"у `{entry}` вызывающие в продукте: {callers}, ожидались ровно {EXPECTED_CALLERS[entry]}"
    )
    graph = _cli_calls()
    homes = {name for name, called in graph.items() if entry in called}
    assert len(homes) == 1, f"`{entry}` зовут функции cli.py: {sorted(homes)}"
    home = homes.pop()
    assert home in _reachable(graph, SWEEP_ROOT), (
        f"`{entry}` зовёт `{home}`, а из главного цикла sweep (`{SWEEP_ROOT}`) он недостижим: "
        "проход sweep эту работу не исполняет — у контура без АТС срок не сметается (D-09-28)"
    )
    assert home not in _reachable(graph, ARI_ROOT), (
        f"`{entry}` по-прежнему достижим из процесса ari через `{home}`: второе расписание "
        "сметания, и только у контуров с настроенной АТС"
    )


def test_the_receiver_of_the_pbx_carries_no_sweep_of_its_own() -> None:
    """Задача сметания процесса ``ari`` удалена целиком — функции, состояние и интервал."""
    graph = _cli_calls()
    left = sorted(
        name for name in ("_ari_sweep", "_ari_sweep_pass", "_ari_sweeper") if name in graph
    )
    assert not left, f"в процессе ari осталось сметание: {left}"
    assert not hasattr(cli, "_AriSweepState"), "состояние сметания ari осталось в точке входа"


def test_the_census_reaches_the_graph_it_claims() -> None:
    """Канарейка прибора: граф видит главный цикл ``sweep`` и в нём — проход импорта.

    Без неё узел выше зелен у прибора, который не разбирает ничего: пустой граф даёт пустую
    достижимость, и обе проверки молчат одинаково для любой правки.
    """
    graph = _cli_calls()
    assert SWEEP_ROOT in graph and ARI_ROOT in graph, sorted(graph)[:10]
    assert "sweep_expired_imports" in {
        called for name in _reachable(graph, SWEEP_ROOT) for called in graph[name]
    }, "прибор не видит прохода импорта в главном цикле sweep — граф слеп"
