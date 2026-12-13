"""OPS-06 / CHAN-12 / TENANT-01: состояние контура — посчитано по тенанту спрашивающего.

План ``11-10``. Вкладка «Здоровье» (``11-UI-SPEC`` § Экран 41) печатает пять
разделов: очереди, каналы, движок, регулярные проходы, последние ошибки. Числа
этого модуля обязаны быть ТЕНАНТНЫМИ: durable-консюмер один на весь стрим
``CORECRM`` (замер P11-05), и его ``num_pending`` растёт от работы ЛЮБОГО
заказчика. Показанный администратору A, он сообщил бы о работе заказчика B, и не
покраснело бы ничего.

Три предмета, и ни один не выводится из другого.

1. **Адрес успеха** (задача 1): у каждой записи реестра ``success_source`` назван
   адресом в домене либо объявлен ``None``; число ``None`` сверяется с замером.
2. **Запрос** (задача 2): ``contour_health`` — пять разделов на ОДИН момент,
   без предиката по тенанту, с порогами у реестра.
3. **Состояния** (задача 3): пять узлов с предпосылками, обе половины
   ``CHAN-12``, тенантность сравнением двух сессий на ПОЛНОМ ответе.

**Под какой ролью идут узлы.** Каждое утверждение о том, что видит контур,
снимается ПРИКЛАДНОЙ ролью под тенантом сессии (``Database.unit_of_work``). Владелец
тестового кластера — суперпользователь с ``rolbypassrls`` (``D-10-36``): те же
проверки его соединением были бы зелены при снятой политике, и узел тенантности
сравнивал бы два одинаково контурных ответа. Владелец здесь только КЛАДЁТ
предпосылки, которых прикладной роли класть нечем (старая отметка успеха, строка
конфига ящика), и убирает за узлами.
"""

from __future__ import annotations

import ast
import dataclasses
import re
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.security.passwords import hash_password
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.health import HEALTH_COMPONENTS, Component, SuccessSource
from corecrm.app.messenger import channels as registry
from corecrm.app.queries import health
from corecrm.app.queries.health import ContourHealthView, EngineModel, contour_health
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.seed.loader import WIPE_ORDER
from tests.integration import (
    test_agent_shadow,
    test_auth,
    test_bus,
    test_channel_state,
    test_contour_journal,
    test_digest,
)

Contour = test_auth.Contour
Person = test_auth.Person

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user

pytestmark = [pytest.mark.db]

#: Исходник запроса — узлы-грепы читают ЕГО, а не докстроку о нём.
HEALTH_QUERY: Final[Path] = Path(health.__file__)

#: Исходник реестра — узел ограничения читает абзац-довод там, где он живёт.
REGISTRY_SOURCE: Final[Path] = Path(cli.__file__).parent / "app" / "health.py"

# ---------------------------------------------------------------------------
# Задача 1: у каждого компонента адрес его «последнего успеха»
# ---------------------------------------------------------------------------

#: Компоненты, у которых ТЕНАНТНОГО следа успешного прогона в домене нет. Замер
#: 2026-11-04 (таблица — в ``11-10-SUMMARY.md``): ``sweep`` удаляет просроченные
#: предпросмотры импорта и не пишет НИЧЕГО, что пережило бы проход; его исход —
#: отсутствие строки, а отсутствие не датируется.
#:
#: **Имена, а не только число.** Следующий план, тихо переведший ещё один
#: компонент в «следа нет», покраснеет здесь обоими утверждениями — и строка
#: «Ждёт работы» не появится молча там, где раньше было наблюдение.
MEASURED_WITHOUT_A_TRACE: Final[frozenset[str]] = frozenset({"sweep"})

#: Сколько их. Отдельной константой, потому что так велит план: число — то, что
#: читатель SUMMARY сверяет с таблицей замера глазами.
MEASURED_WITHOUT_A_TRACE_COUNT: Final = 1

#: Компоненты, чья отметка движется ОПРОСОМ — то есть и на пустом прогоне. Ровно
#: три писателя ревизии ``0041`` (план ``11-03``): ящик, канал мессенджера,
#: приёмник звонков. У остальных отметка движется только СДЕЛАННОЙ РАБОТОЙ.
POLL_MARKED: Final[frozenset[str]] = frozenset({"ingest", "tgingest", "ari"})

#: Адреса, которые владелец разобрал и ЗАПРЕТИЛ как «последний успех»
#: (``11-UI-SPEC`` § Правила поверхности, решение 5): первое — последний ЗВОНОК,
#: второе — агрегат, не отличающий «прошёл и пусто» от «не прошёл».
FORBIDDEN_ADDRESSES: Final[frozenset[str]] = frozenset(
    {"app.call.started_at", "app.mail_cursor.updated_at"}
)


def _by_key() -> dict[str, Component]:
    return {component.key: component for component in HEALTH_COMPONENTS}


def test_every_record_names_its_success_source_or_declares_none() -> None:
    """У КАЖДОЙ записи поле названо, и число ``None`` равно числу из замера."""
    untraced = sorted(c.key for c in HEALTH_COMPONENTS if c.success_source is None)
    assert len(untraced) == MEASURED_WITHOUT_A_TRACE_COUNT, (
        f"записей без следа успеха {len(untraced)} ({untraced}), а замер насчитал "
        f"{MEASURED_WITHOUT_A_TRACE_COUNT}: компонент, тихо переведённый в «следа нет», "
        "навсегда печатает «Ждёт работы» там, где раньше было наблюдение"
    )
    assert set(untraced) == MEASURED_WITHOUT_A_TRACE, (
        f"без следа — {untraced}, замер называл {sorted(MEASURED_WITHOUT_A_TRACE)}"
    )


def test_every_success_source_is_an_address_and_not_a_recipe() -> None:
    """Адрес — ``схема.таблица.колонка``, а не текст запроса и не описание."""
    malformed = sorted(
        f"{c.key}: {c.success_source.address!r}"
        for c in HEALTH_COMPONENTS
        if c.success_source is not None
        and (
            len(c.success_source.address.split(".")) != 3
            or not all(part.isidentifier() for part in c.success_source.address.split("."))
        )
    )
    assert not malformed, f"адрес успеха не в форме схема.таблица.колонка: {malformed}"


def test_no_success_source_is_an_address_the_owner_forbade() -> None:
    """Последний звонок и агрегат курсора почты — НЕ «последний успех» (решение 5)."""
    forbidden = sorted(
        f"{c.key}: {c.success_source.address}"
        for c in HEALTH_COMPONENTS
        if c.success_source is not None and c.success_source.address in FORBIDDEN_ADDRESSES
    )
    assert not forbidden, f"запрещённый адрес успеха: {forbidden}"


def test_the_success_source_tells_a_poll_from_the_appearance_of_a_record() -> None:
    """Отметка ОПРОСА — ровно у трёх писателей ``0041``, и это их колонка.

    Различие несущее: отметка опроса движется на пустом прогоне (исправный ящик
    без писем «Работает»), отметка работы — только когда было что делать. Свести
    их значило бы либо назвать молчащим пустой ящик, либо — работающим
    потребитель, которому нечего было делать и который мёртв.
    """
    polled = {
        c.key for c in HEALTH_COMPONENTS if c.success_source and c.success_source.marks == "poll"
    }
    assert polled == POLL_MARKED, (
        f"отметку опроса несут {sorted(polled)}, а не {sorted(POLL_MARKED)}"
    )
    columns = sorted(
        {
            c.success_source.address.rsplit(".", 1)[1]
            for c in HEALTH_COMPONENTS
            if c.success_source and c.success_source.marks == "poll"
        }
    )
    assert columns == ["last_success_at"], (
        f"отметка опроса читается не из колонки ревизии 0041: {columns}"
    )


def test_the_mail_source_folds_min_for_the_channel_and_max_for_the_pass() -> None:
    """Свёртка ящиков — СВОЙСТВО записи: канал — минимум, проход — максимум.

    Один сломанный ящик делает КАНАЛ «Почта» молчащим (§ Density 2), а ПРОХОД
    «Приём почты» жив, пока опросился хотя бы один ящик. Пара строк макета
    «Почта · Молчит» рядом с «Приём почты · Работает» существует ровно благодаря
    этому различию.
    """
    source = _by_key()["ingest"].success_source
    assert isinstance(source, SuccessSource), "у приёма почты нет адреса успеха"
    assert source.address == "app.mailbox.last_success_at", source.address
    assert (source.rollup, source.channel_rollup) == ("max", "min"), (
        f"свёртка ящиков: проход {source.rollup}, канал {source.channel_rollup}; "
        "ожидались max и min"
    )


def test_every_channel_fed_by_a_success_source_is_a_known_channel_and_fed_once() -> None:
    """Строку раздела «Каналы» кормит ровно один проход, и её ключ знает словарь."""
    fed = Counter(
        c.success_source.channel_key
        for c in HEALTH_COMPONENTS
        if c.success_source is not None and c.success_source.channel_key is not None
    )
    known = {registry.MAIL_LABEL_KEY, *registry.CHANNELS}
    unknown = sorted(set(fed) - known)
    assert not unknown, f"канал успеха без записи словаря каналов: {unknown}"
    twice = sorted(key for key, count in fed.items() if count > 1)
    assert not twice, f"строку канала кормят два прохода: {twice} — какой из них прав?"
    halves = sorted(
        c.key
        for c in HEALTH_COMPONENTS
        if c.success_source is not None
        and (c.success_source.channel_key is None) != (c.success_source.channel_rollup is None)
    )
    assert not halves, f"канал без свёртки или свёртка без канала: {halves}"


def test_every_success_source_is_a_timestamp_column_of_the_schema(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Адрес существует в схеме и это момент с зоной — снято с каталога, а не с памяти."""
    missing: list[str] = []
    for component in HEALTH_COMPONENTS:
        if component.success_source is None:
            continue
        schema, table, column = component.success_source.address.split(".")
        row = db.execute(
            "select data_type from information_schema.columns"
            " where table_schema = %s and table_name = %s and column_name = %s",
            (schema, table, column),
        ).fetchone()
        if row is None or row[0] != "timestamp with time zone":
            missing.append(f"{component.key}: {component.success_source.address} -> {row}")
    assert not missing, f"адрес успеха не колонка timestamptz схемы: {missing}"


# ---------------------------------------------------------------------------
# Задача 2: запрос — пять разделов на один момент, под сессией спрашивающего
# ---------------------------------------------------------------------------


def _admin(of: Contour) -> Actor:
    """Администратор контура — ТОТ, кто смотрит вкладку.

    Права в акторе не нужны: право ручки проверяет поверхность (``11-11``), а
    запрос читает под RLS тенанта сессии.
    """
    return Actor(
        kind="human",
        id=UserId(of.admin.user_id),
        tenant=TenantId(of.tenant_id),
        capabilities=frozenset(),
    )


async def _view(
    database: Database, of: Contour, *, now: datetime, engine: EngineModel = "available"
) -> ContourHealthView:
    """Ответ вкладки под ПРИКЛАДНОЙ ролью и тенантом администратора ``of``.

    Состояние движка — ВХОД запроса (наблюдение ручки, план ``11-25``), а не порт:
    запрос его не считает, и узлы этого модуля его не пробуют.
    """
    async with database.unit_of_work(_admin(of)) as uow:
        return await contour_health(uow, now=now, engine=engine)


def _db_now(conn: psycopg.Connection[TupleRow]) -> datetime:
    """Момент по часам БАЗЫ.

    Отметки пишет ``now()`` сервера, и часы хоста могли бы разойтись с ними на
    секунды ровно там, где узел меряет порог.
    """
    row = conn.execute("select clock_timestamp()").fetchone()
    assert row is not None
    moment: datetime = row[0]
    return moment


def _row(view: ContourHealthView, key: str) -> health.ComponentHealthRow:
    found = [row for row in (*view.queues, *view.passes) if row.key == key]
    assert len(found) == 1, f"строк {key!r} в ответе {len(found)}"
    return found[0]


def _channel(view: ContourHealthView, key: str) -> health.ChannelHealthRow:
    found = [row for row in view.channels if row.channel == key]
    assert len(found) == 1, f"строк канала {key!r} в ответе {len(found)}"
    return found[0]


def _owner_count(conn: psycopg.Connection[TupleRow], table: str, tenant_id: uuid.UUID) -> int:
    row = conn.execute(
        f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def health_failures() -> list[tuple[str, Any]]:
    """Две законные пары (компонент реестра, отказ перечня) — для узлов журнала."""
    from corecrm.app.failures import MAIL_UNAVAILABLE, WORKER_REFUSED

    return [("agent", MAIL_UNAVAILABLE), ("docparse", WORKER_REFUSED)]


async def door_record(uow: Any, pair: tuple[str, Any]) -> bool:
    """Строка журнала ЕДИНСТВЕННОЙ дверью — тем же путём, что у четырёх писателей."""
    from corecrm.app.failures import record_failure

    component, failure = pair
    written: bool = await record_failure(
        uow, component=component, code=failure.code, reason=failure.reason
    )
    return written


async def test_the_view_carries_the_moment_the_window_and_five_sections(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответ несёт ``as_of``, срок ошибок и пять разделов; строки — в порядке реестра."""
    now = _db_now(owner)
    view = await _view(database, domain, now=now)

    assert view.as_of == now, "as_of не равен переданному моменту: строка «Данные на …» соврёт"
    assert view.errors_window_days == health.ERRORS_WINDOW_DAYS
    assert [row.key for row in view.queues] == [
        c.key for c in HEALTH_COMPONENTS if c.section == "queue"
    ]
    assert [row.key for row in view.passes] == [
        c.key for c in HEALTH_COMPONENTS if c.section == "pass"
    ]
    assert [row.channel for row in view.channels] == [registry.MAIL_LABEL_KEY, *registry.CHANNELS]
    assert view.engine.model in ("available", "unavailable")
    assert view.errors == [], "у свежего контура ошибок не было — раздел обязан быть пуст"


async def test_no_section_of_the_view_is_empty_and_an_unconnected_channel_is_a_row_saying_off(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Канал, не подключённый вовсе, приезжает СТРОКОЙ ``off``, а не отсутствием строки."""
    for table in ("app.mailbox", "app.messenger_channel", "app.telephony_config"):
        assert _owner_count(owner, table, domain.tenant_id) == 0, (
            f"предпосылка: у свежего контура нет строк {table} — иначе узел мерил бы не off"
        )
    view = await _view(database, domain, now=_db_now(owner))

    assert view.queues and view.passes and view.channels, "пустой раздел у непустого реестра"
    states = {row.channel: (row.state, row.stub_reason) for row in view.channels}
    assert states == {
        "email": ("off", None),
        "telegram": ("off", "not_configured"),
        "whatsapp": ("off", "no_public_endpoint"),
        "call": ("off", "not_configured"),
    }, states
    off_rows = [row for row in view.channels if row.state == "off"]
    assert all(row.last_success_at is None and row.done_24h is None for row in off_rows), (
        "у неподключённого канала есть числа — сегмент нарисовался бы у того, чего нет"
    )


def test_no_key_of_the_view_is_optional() -> None:
    """Необязательных ключей нет — только допускающие ``null`` (``api/system.py:70-86``)."""
    models = (
        health.ContourHealthView,
        health.ComponentHealthRow,
        health.ChannelHealthRow,
        health.EngineHealthRow,
        health.ErrorGroup,
    )
    optional = sorted(
        f"{model.__name__}.{name}"
        for model in models
        for name, field in model.model_fields.items()
        if not field.is_required()
    )
    assert not optional, f"необязательные ключи ответа: {optional}"


async def test_the_order_of_the_sections_holds_between_two_polls_and_errors_go_by_freshness(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Компоненты — порядок реестра, ошибки — свежесть ``last_at``; два опроса равны."""
    older, newer = health_failures()
    async with database.unit_of_work(_admin(domain)) as uow:
        assert await door_record(uow, older)
    async with database.unit_of_work(_admin(domain)) as uow:
        assert await door_record(uow, newer)
    now = _db_now(owner)

    first = await _view(database, domain, now=now)
    second = await _view(database, domain, now=now)

    assert [(g.component, g.code) for g in first.errors] == [
        (newer[0], newer[1].code),
        (older[0], older[1].code),
    ], first.errors
    assert first.model_dump(mode="json") == second.model_dump(mode="json"), (
        "два опроса на один момент дали разные ответы: список переставлялся бы каждые 30 с"
    )


async def test_the_engine_row_declares_it_has_no_tenant_trace_and_does_not_count_its_own(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ответы ASK видны ТОЛЬКО их автору — и поэтому движок числа не печатает.

    Предпосылка — СЛЕД ЕСТЬ: у администратора есть свой ответ за сутки, и его
    сессия этот ответ видит. Строка движка всё равно приезжает с ``null``: число
    одного человека под подписью контура — звено 7 цепочки критерия 4.
    """
    client_id = test_bus.seed_client(owner, domain)
    session_id = uuid.uuid4()
    owner.execute(
        "insert into app.ask_session (id, tenant_id, user_id, client_id) values (%s, %s, %s, %s)",
        (session_id, domain.tenant_id, domain.admin.user_id, client_id),
    )
    owner.execute(
        "insert into app.ask_turn (id, tenant_id, user_id, session_id, ord, question, answer)"
        " values (%s, %s, %s, %s, 1, 'Что обещали?', 'Поставку в марте [1].')",
        (uuid.uuid4(), domain.tenant_id, domain.admin.user_id, session_id),
    )
    async with database.unit_of_work(_admin(domain)) as uow:
        cursor = await uow.execute("select count(*) from app.ask_turn")
        own = await cursor.fetchone()
    assert own is not None and own[0] == 1, (
        "предпосылка: администратор видит свой ответ — иначе узел мерил бы пустоту"
    )

    view = await _view(database, domain, now=_db_now(owner))
    assert (view.engine.done_24h, view.engine.last_success_at) == (None, None), (
        f"строка движка печатает числа {view.engine}: это ответы ОДНОГО человека, а не контура"
    )


async def test_the_row_without_a_tenant_trace_declares_it_and_does_not_claim_work(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка без тенантного следа не печатает «Работает»: работы никто не наблюдал.

    Предпосылка — ПРЕДМЕТ ПРОХОДА ЕСТЬ: у тенанта лежит просроченный
    неприменённый предпросмотр, то есть ровно то, что сметает ``sweep``. Строка
    всё равно ``waiting`` и без единого числа — объявленное ограничение реестра,
    а не вывод о проходе.

    Ограничение ответ несёт ПРИЗНАКОМ ``success_traced`` (D-11-32, план ``11-27``):
    ``null`` даты у строки без следа — «не наблюдается», а не «успеха не было», и
    экран у неё даты не печатает. Признак стоит ровно у записей реестра без
    адреса успеха — сравнением множеств ключей, а не перечнем: строка, у которой
    признак ложно снят, промолчала бы о дате, которую сервер знает; ложно
    поставленный — напечатала бы «успеха ещё не было», которого сервер не знает.
    """
    owner.execute(
        "insert into app.import_batch (id, tenant_id, created_by, file_name, file_size_bytes,"
        " file_format, content_hash, row_count, will_create, will_match, will_skip, state,"
        " matched, errors, expires_at)"
        " values (%s, %s, %s, 'clients.csv', 10, 'csv', 'h', 0, 0, 0, 0, 'ready',"
        " '[]'::jsonb, '[]'::jsonb, now() - interval '2 days')",
        (uuid.uuid4(), domain.tenant_id, domain.admin.user_id),
    )
    assert _owner_count(owner, "app.import_batch", domain.tenant_id) == 1

    view = await _view(database, domain, now=_db_now(owner))
    untraced = {row.key for row in (*view.queues, *view.passes) if not row.success_traced}
    assert untraced == MEASURED_WITHOUT_A_TRACE, (
        f"«следа нет» у {sorted(untraced)}, а записей реестра без адреса успеха — "
        f"{sorted(MEASURED_WITHOUT_A_TRACE)}"
    )
    for key in sorted(MEASURED_WITHOUT_A_TRACE):
        row = _row(view, key)
        assert (
            row.state,
            row.pending,
            row.done_24h,
            row.last_success_at,
            row.success_traced,
        ) == ("waiting", None, None, None, False), f"строка без следа утверждает наблюдение: {row}"
    source = REGISTRY_SOURCE.read_text(encoding="utf-8")
    assert "ограничение наблюдения" in source and "не вправе" in source, (
        "реестр не объявляет ограничение словами — довод живёт только в узле"
    )


def test_the_read_model_carries_no_tenant_predicate_of_its_own() -> None:
    """Предиката по тенанту в тексте модуля НЕТ: изоляция механизмом, а не копией."""
    source = HEALTH_QUERY.read_text(encoding="utf-8")
    hits = [line for line in source.splitlines() if "tenant_id" in line]
    assert not hits, f"предикат по тенанту в запросе состояния: {hits}"


def test_the_read_path_never_asks_the_broker() -> None:
    """Брокера в read-пути нет: ни обращения, ни импорта — грепом и разбором."""
    source = HEALTH_QUERY.read_text(encoding="utf-8")
    hits = re.findall(r"consumer_info|jetstream|nats", source, re.IGNORECASE)
    assert not hits, f"брокер в read-пути состояния: {hits}"
    tree = ast.parse(source)
    imported = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    foreign = sorted(
        name for name in imported if name.startswith(("nats", "corecrm.adapters", "corecrm.api"))
    )
    assert not foreign, f"запрос состояния импортирует {foreign}"


def test_every_address_of_the_registry_is_read_by_its_own_kind_and_nothing_else_is() -> None:
    """Адрес реестра ↔ чтение запроса: в обе стороны, по роду отметки."""
    named = {
        (c.success_source.marks, c.success_source.address)
        for c in HEALTH_COMPONENTS
        if c.success_source is not None
    }
    read = {("work", a) for a in health.WORK_SQL} | {("poll", a) for a in health._POLL_SQL}
    assert named == read, f"без чтения {sorted(named - read)}, без адреса {sorted(read - named)}"


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


async def test_the_thresholds_live_at_the_registry_and_do_not_travel_to_the_view(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Порогов в ответе нет, и в модуле запроса нет ни одного своего порога."""
    view = await _view(database, domain, now=_db_now(owner))
    leaked = sorted(
        {k for k in _keys(view.model_dump(mode="json")) if re.search("silent|after|thresh", k)}
    )
    assert not leaked, f"порог уехал в ответ: {leaked}"

    literal_windows = [
        ast.unparse(node)
        for node in ast.walk(ast.parse(HEALTH_QUERY.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "timedelta"
        and node.keywords
        and all(isinstance(kw.value, ast.Constant) for kw in node.keywords)
    ]
    assert literal_windows == ["timedelta(hours=24)"], (
        f"литеральные сроки в запросе: {literal_windows} — порог молчания живёт у реестра"
    )


#: Четверть 30-секундного интервала опроса вкладки (P11-12): запрос дольше —
#: решение контракта, а не деталь плана.
POLL_QUARTER_SECONDS: Final = 30 / 4


def test_the_cost_of_the_view_is_measured_three_times_below_a_quarter_of_the_poll() -> None:
    """Цена запроса записана ТРЕМЯ числами до ввода и сверена с четвертью интервала.

    Узел стережёт запись, а не повторяет замер: замер идёт на профиле ``large``
    скриптом из ``11-10-SUMMARY.md``, и одно число на разогретой базе замером
    не является.
    """
    assert len(health.MEASURED_COST) == 3, f"замеров {len(health.MEASURED_COST)}, а не три"
    assert max(health.MEASURED_COST) < POLL_QUARTER_SECONDS, (
        f"запрос дороже четверти интервала опроса: {health.MEASURED_COST} при "
        f"{POLL_QUARTER_SECONDS} с — правится ЧИСЛО интервала, решение «опрашиваем» остаётся"
    )


# ---------------------------------------------------------------------------
# Задача 3: пять состояний, обе половины CHAN-12, тенантность чисел
# ---------------------------------------------------------------------------


def _lay_contour(conn: psycopg.Connection[TupleRow], label: str) -> Contour:
    """Второй контур той же формы, что у ``test_auth.contour``: роли, права, два человека.

    Фикстуру нельзя позвать дважды в одном узле, а соседу нужен ПОЛНЫЙ контур —
    с администратором, чьей сессией он смотрит свою вкладку.
    """
    tenant_id = uuid.uuid4()
    role_ids = {role.value: uuid.uuid4() for role in DEFAULT_ROLES}
    admin = Person(
        uuid.uuid4(), f"health-admin-{tenant_id.hex[:8]}@example.test", "пароль-узла-1", "admin"
    )
    manager = Person(
        uuid.uuid4(), f"health-mgr-{tenant_id.hex[:8]}@example.test", "пароль-узла-2", "manager"
    )
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"h-{tenant_id.hex[:12]}", f"Контур здоровья {label}"),
    )
    for role, defaults in DEFAULT_ROLES.items():
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_ids[role.value], tenant_id, role.value, defaults.display_name),
        )
        for item in sorted(defaults.capabilities):
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_ids[role.value], str(item)),
            )
    for person, manager_of in ((admin, None), (manager, admin)):
        conn.execute(
            "insert into app.app_user"
            " (id, tenant_id, email, display_name, role_id, password_hash, manager_id)"
            " values (%s, %s, %s, %s, %s, %s, %s)",
            (
                person.user_id,
                tenant_id,
                person.email,
                f"Человек {person.role_code}",
                role_ids[person.role_code],
                hash_password(person.password),
                None if manager_of is None else manager_of.user_id,
            ),
        )
    return Contour(tenant_id, admin, manager)


@pytest.fixture
def neighbour(migrated_db: str) -> Iterator[Contour]:
    """Контур ``B`` — сосед, чья работа НЕ обязана сдвинуть ни одного числа у ``A``."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        laid = _lay_contour(conn, "B")
    yield laid
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        test_bus.wipe_domain(conn, laid.tenant_id)
        for table in WIPE_ORDER:
            conn.execute(f"delete from {table} where tenant_id = %s", (laid.tenant_id,))
        conn.execute("delete from app.tenant where id = %s", (laid.tenant_id,))


def _mailbox(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    configured_ago: timedelta = timedelta(0),
    succeeded_ago: timedelta | None = None,
) -> cli._MailboxRow:
    """Включённый ящик — строка конфига ВЛАДЕЛЬЦА (прикладной роли гранта на неё нет).

    ``succeeded_ago`` — ИСТОРИЯ: ящик опросился тогда, а с тех пор опрос не
    удаётся. Неудавшийся опрос отметки не двигает — это свойство писателя,
    снятое живым отказом подключения узлом ``11-03``
    (``test_channel_poll.py::test_failure_of_a_live_refused_connection_…``), и
    здесь оно не перепроверяется, а используется.
    """
    box_id = uuid.uuid4()
    address = f"crm-{box_id.hex[:8]}@example.test"
    conn.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled, created_at)"
        " values (%s, %s, 'imap.invalid', 143, 'unencrypted', 'smtp.invalid', 25, %s, 'crm',"
        " '/nonexistent/mailbox-password', %s, true, now() - %s)",
        (box_id, tenant_id, address, ["INBOX"], configured_ago),
    )
    if succeeded_ago is not None:
        conn.execute(
            "update app.mailbox set last_success_at = now() - %s where id = %s",
            (succeeded_ago, box_id),
        )
    return cli._MailboxRow(
        id=box_id,
        tenant_id=tenant_id,
        imap_host="imap.invalid",
        imap_port=143,
        imap_security="unencrypted",
        address=address,
        username="crm",
        password_file="/nonexistent/mailbox-password",
        folders=("INBOX",),
    )


def _mark_of(conn: psycopg.Connection[TupleRow], box: cli._MailboxRow) -> datetime | None:
    row = conn.execute(
        "select last_success_at from app.mailbox where id = %s", (box.id,)
    ).fetchone()
    assert row is not None
    moment: datetime | None = row[0]
    return moment


def _old_run(conn: psycopg.Connection[TupleRow], of: Contour, *, ago: timedelta) -> datetime:
    """Ход, закрытый петлёй ``ago`` назад, — ИСТОРИЯ, положенная владельцем.

    Продукт не умеет датировать ход задним числом (``finished_at = now()``), а
    узлу нужен успех СТАРШЕ порога и старше суток. Отказ, который узел меряет,
    при этом живой — его кладёт продуктовая цепочка, а не эта строка.
    """
    row = conn.execute(
        "insert into app.agent_run (id, tenant_id, trigger_event_id, actor_id, started_at,"
        " finished_at, outcome, finished_by)"
        " values (%s, %s, %s, %s, now() - %s - interval '1 minute', now() - %s,"
        " 'nothing_to_do', 'loop') returning finished_at",
        (uuid.uuid4(), of.tenant_id, uuid.uuid4(), of.admin.user_id, ago, ago),
    ).fetchone()
    assert row is not None
    finished: datetime = row[0]
    return finished


async def _inbound(
    database: Database, owner: psycopg.Connection[TupleRow], of: Contour, tag: str
) -> uuid.UUID:
    """Входящая реплика известного собеседника — ПРОДУКТОВОЙ цепочкой приёма.

    Цепочка кладёт взаимодействие, провенанс и событие ``interaction.created`` в
    outbox одной транзакцией — то есть ровно ту работу, которую ждут индексация
    и агент. Возвращает идентификатор взаимодействия.
    """
    card = test_channel_state._card(
        owner, of.tenant_id, responsible=of.admin.user_id, name=f"Клиент {tag}"
    )
    test_channel_state._identity(owner, of.tenant_id, card, f"tg-{tag}")
    recorded = await test_channel_state._reply(
        database,
        of,
        channel="telegram",
        chat=f"chat-{tag}",
        sender=f"tg-{tag}",
        text="Пришлите, пожалуйста, счёт.",
        moment=_db_now(owner),
        external=f"ext-{tag}",
    )
    assert recorded.interaction_id is not None, "реплика не стала взаимодействием клиента"
    interaction: uuid.UUID = recorded.interaction_id
    return interaction


def _threshold(key: str) -> timedelta:
    return _by_key()[key].silent_after


async def test_the_agent_row_is_stuck_on_a_live_failure_with_the_consumer_stopped(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Мёртвый потребитель называется «Стоит» — на ЖИВОМ отказе, а не на подсадке.

    Работа, пригодная для хода, положена продуктовой цепочкой приёма, а
    потребитель агента не поднят: событие есть, хода нет. **Предпосылка узла —
    определение ``pending`` через ДОМЕННЫЙ предмет тенанта** (``11-UI-SPEC``
    § Данные): при ``pending``, считаемом у брокера, замеренный сценарий
    роадмапа даёт «Ждёт работы» — ход не создавался вовсе, перевыдачи лежали у
    брокера, счётчик «взятого в работу» равен нулю, — и узел зелен, ничего не
    проверив. Поэтому предпосылка утверждается отдельно: событие лежит в
    домене тенанта, а строки хода по нему нет.

    Звено 6 стоит здесь же: у строки «Стоит» есть дата последнего успеха, и
    она обязана доехать — непереданное поле убрало бы сегмент молча.
    """
    finished = _old_run(owner, domain, ago=timedelta(days=3))
    interaction = await _inbound(database, owner, domain, "stuck")

    events = owner.execute(
        "select payload->>'interaction_id' from app.outbox"
        " where tenant_id = %s and subject = 'interaction.created'"
        " and payload->>'client_id' is not null",
        (domain.tenant_id,),
    ).fetchall()
    assert [row[0] for row in events] == [str(interaction)], (
        f"предпосылка: работа для хода лежит в домене тенанта одним событием, а не {events}"
    )
    runs = owner.execute(
        "select count(*) from app.agent_run where tenant_id = %s and trigger_event_id = %s",
        (domain.tenant_id, interaction),
    ).fetchone()
    assert runs is not None and runs[0] == 0, "предпосылка: хода по событию нет — потребитель стоит"

    later = _db_now(owner) + _threshold("agent") + timedelta(minutes=1)
    row = _row(await _view(database, domain, now=later), "agent")

    assert (row.state, row.pending, row.done_24h) == ("stuck", 1, 0), (
        f"мёртвый потребитель не назван «Стоит»: {row}"
    )
    assert row.last_success_at == finished, (
        f"звено 6: строка «{row.key} · {row.state}» доехала без даты последнего успеха "
        f"({row.last_success_at!r}), хотя ход был {finished}"
    )


async def test_the_receiver_row_works_after_a_live_mark_and_with_no_calls(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Работает» — успех свежее порога; ставит его ПРОДУКТОВЫЙ писатель отметки АТС.

    Звонков ноль, и строка всё равно работает: отметка приёмника — опрос, а не
    звонок (решение 5, ``D-11-04``).
    """
    owner.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, 'Разговор записывается.', 30)",
        (domain.tenant_id,),
    )
    assert await cli._ari_mark_success(database, domain.tenant_id), "отметку некуда положить"
    mark = owner.execute(
        "select last_success_at from app.telephony_config where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchone()
    assert mark is not None and mark[0] is not None, "предпосылка: писатель положил отметку"

    view = await _view(database, domain, now=_db_now(owner))
    receiver, channel = _row(view, "ari"), _channel(view, "call")
    assert (receiver.state, channel.state) == ("working", "working"), (receiver, channel)
    # Число — у строки КАНАЛА (записи), у прохода-опроса его нет: прогонов
    # продукт не записывает (быстрая задача `261108-u11`).
    assert (receiver.last_success_at, receiver.done_24h) == (mark[0], None), receiver
    assert channel.done_24h == 0, channel


async def test_a_mailbox_whose_mark_aged_past_the_threshold_is_silent(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Молчит» — отметка есть, но старше порога. Те же данные на двух моментах.

    Контрольный момент — сразу после отметки, и там строка «Работает»: так
    узел доказывает, что слово сменил ПОРОГ сервера, а не данные.
    """
    box = _mailbox(owner, domain.tenant_id)
    await cli._ingest_mark_polled(database, box)
    mark = _mark_of(owner, box)
    assert mark is not None, "предпосылка: продуктовый писатель отметил опрос"

    now = _db_now(owner)
    fresh = await _view(database, domain, now=now)
    aged = await _view(database, domain, now=now + _threshold("ingest") + timedelta(minutes=1))

    assert (_channel(fresh, "email").state, _row(fresh, "ingest").state) == ("working", "working")
    assert (_channel(aged, "email").state, _row(aged, "ingest").state) == ("silent", "silent"), (
        aged.channels,
        aged.passes,
    )
    assert _channel(aged, "email").last_success_at == mark


async def test_a_queue_with_an_old_success_and_nothing_to_do_waits_for_work(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Ждёт работы» — работы нет, свежего успеха нет. Предпосылка: запросу БЫЛО что прочесть.

    Утверждение «строка в состоянии waiting» зелено и у запроса, которому
    нечего было отдавать; поэтому сначала утверждается, что след старого хода
    доехал до строки.
    """
    finished = _old_run(owner, domain, ago=timedelta(days=3))
    assert _owner_count(owner, "app.outbox", domain.tenant_id) == 0, "предпосылка: работы нет"

    row = _row(await _view(database, domain, now=_db_now(owner)), "agent")
    assert row.last_success_at == finished, (
        f"предпосылка: запрос прочёл след хода — иначе «Ждёт работы» ни о чём: {row}"
    )
    assert (row.state, row.pending, row.done_24h) == ("waiting", 0, 0), row


async def test_a_pass_of_a_channel_that_is_not_connected_is_off_and_connecting_it_changes_it(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Не подключено» — компонента в контуре нет. Предпосылка: запрос ЧИТАЕТ конфиг.

    Подключение канала у того же контура меняет слово: значит ``off`` выведен из
    конфига тенанта, а не напечатан для любого ответа.
    """
    bound = sorted(c.key for c in HEALTH_COMPONENTS if c.channel == "telegram")
    assert bound == ["tgingest", "tgsend"], f"предпосылка: у канала два прохода, а не {bound}"
    assert _owner_count(owner, "app.messenger_channel", domain.tenant_id) == 0

    before = await _view(database, domain, now=_db_now(owner))
    assert [_row(before, key).state for key in bound] == ["off", "off"]
    assert (_channel(before, "telegram").state, _channel(before, "telegram").stub_reason) == (
        "off",
        "not_configured",
    )
    assert all(
        (_row(before, key).pending, _row(before, key).done_24h) == (None, None) for key in bound
    ), "у неподключённого прохода есть числа"

    test_channel_state._configure(owner, domain.tenant_id, "telegram")
    after = await _view(database, domain, now=_db_now(owner))
    assert [_row(after, key).state for key in bound] == ["waiting", "waiting"], after.passes
    assert _channel(after, "telegram").state == "waiting"


async def test_one_broken_mailbox_silences_the_channel_while_the_intake_pass_keeps_working(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """CHAN-12, половина первая: сломанный опрос ОДНОГО ящика — канал молчит, проход жив.

    Обе строки — в ОДНОМ утверждении: предмет узла их расхождение. Канал берёт
    МИНИМУМ по ящикам, проход — МАКСИМУМ (поле записи реестра). Ящик ``broken``
    опросился два часа назад, и с тех пор его опрос не удаётся; ящик ``healthy``
    опросился сейчас продуктовым писателем.
    """
    broken = _mailbox(
        owner, domain.tenant_id, configured_ago=timedelta(days=2), succeeded_ago=timedelta(hours=2)
    )
    healthy = _mailbox(owner, domain.tenant_id, configured_ago=timedelta(days=2))
    await cli._ingest_mark_polled(database, healthy)
    broken_mark, healthy_mark = _mark_of(owner, broken), _mark_of(owner, healthy)
    now = _db_now(owner)
    assert broken_mark is not None and broken_mark < now - _threshold("ingest"), (
        "предпосылка: отметка сломанного ящика старше порога"
    )
    assert healthy_mark is not None and healthy_mark > now - _threshold("ingest"), (
        "предпосылка: исправный ящик опросился только что"
    )

    view = await _view(database, domain, now=now)
    channel, intake = _channel(view, "email"), _row(view, "ingest")
    assert (channel.state, intake.state) == ("silent", "working"), (
        f"«Почта · {channel.state}» рядом с «Приём почты · {intake.state}»: ожидались "
        "«Молчит» и «Работает» — один сломанный ящик делает молчащим КАНАЛ, а не проход"
    )
    assert (channel.last_success_at, intake.last_success_at) == (broken_mark, healthy_mark)


async def test_a_healthy_mailbox_with_no_letters_keeps_working(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """CHAN-12, половина вторая: опрос исправен, писем НОЛЬ — канал «Работает» при нуле.

    Без этой половины первая ничего не доказывает: «Молчит» печатала бы и
    строка, которая молчит у КАЖДОГО ящика без писем. Критерий 4 роадмапа
    (``ROADMAP.md:824``) дословно: «молчащий IMAP виден как молчащий, а не как
    отсутствие писем». **Запрещённое прочтение — «когда пришла запись»**: под
    ним исправно опрашиваемый ящик, за неделю не принёсший писем, получил бы
    «Молчит». Ящик подключён двое суток назад и не принёс ни одной записи; его
    опрос отмечен продуктовым писателем.
    """
    box = _mailbox(owner, domain.tenant_id, configured_ago=timedelta(days=2))
    await cli._ingest_mark_polled(database, box)
    assert _owner_count(owner, "app.mail_message", domain.tenant_id) == 0, (
        "предпосылка: писем нет вовсе"
    )
    cursor = owner.execute(
        "select max(updated_at) from app.mail_cursor where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert cursor is not None and cursor[0] is None, (
        "предпосылка: запрещённое прочтение (агрегат курсора) сказало бы «успеха не было»"
    )

    view = await _view(database, domain, now=_db_now(owner))
    channel, intake = _channel(view, "email"), _row(view, "ingest")
    assert (channel.state, channel.done_24h) == ("working", 0), channel
    # Проход «работает» без числа: его единица — прогон, а прогонов продукт не
    # записывает; ноль записей стоит у строки канала (быстрая задача `261108-u11`).
    assert (intake.state, intake.done_24h) == ("working", None), intake


async def _work_at(
    database: Database, owner: psycopg.Connection[TupleRow], of: Contour, tag: str
) -> None:
    """НАСТОЯЩАЯ работа у контура ``of`` — продуктовыми путями, а не правкой строк.

    Входящая реплика (взаимодействие, провенанс, событие в outbox), опрос ящика
    и подключение АТС их писателями, два отказа дверью журнала и сборка индекса
    клиента той же записью, которой её кладёт воркер (прикладной ролью под
    тенантом контура: воркер ходит той же ролью). Конфиг каналов — строка
    владельца, как в поставке.
    """
    if _owner_count(owner, "app.messenger_channel", of.tenant_id) == 0:
        test_channel_state._configure(owner, of.tenant_id, "telegram")
    if _owner_count(owner, "app.telephony_config", of.tenant_id) == 0:
        owner.execute(
            "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
            " values (%s, 'Разговор записывается.', 30)",
            (of.tenant_id,),
        )
    interaction = await _inbound(database, owner, of, tag)
    box = _mailbox(owner, of.tenant_id)
    await cli._ingest_mark_polled(database, box)
    assert await cli._ari_mark_success(database, of.tenant_id)
    async with database.unit_of_work(_admin(of)) as uow:
        for pair in health_failures():
            assert await door_record(uow, pair)
    client_row = owner.execute(
        "select client_id from public.interaction where id = %s", (interaction,)
    ).fetchone()
    assert client_row is not None
    async with database.unit_of_work(_admin(of)) as uow:
        await uow.execute(
            "insert into app.index_state (tenant_id, scope_kind, scope_id, audience, epoch,"
            " chunk_count, skipped_without_client, built_at)"
            " values (%s, 'client', %s, 'user', 1, 1, 0, now())"
            " on conflict (tenant_id, scope_kind, scope_id, audience)"
            " do update set built_at = excluded.built_at",
            (str(of.tenant_id), str(client_row[0])),
        )


def _differences(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Поля ответа, которые разошлись, — адресом, чтобы отказ называл утечку."""
    found: list[str] = []

    def walk(left: Any, right: Any, where: str) -> None:
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(set(left) | set(right)):
                walk(left.get(key), right.get(key), f"{where}.{key}")
        elif isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
            for index, (a, b) in enumerate(zip(left, right, strict=True)):
                walk(a, b, f"{where}[{index}]")
        elif left != right:
            found.append(f"{where}: {left!r} -> {right!r}")

    walk(before, after, "view")
    return found


async def _two_sessions(
    database: Database, owner: psycopg.Connection[TupleRow], mine: Contour, theirs: Contour
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Ответ ``mine`` целиком до и после работы у ``theirs`` — на ОДИН момент.

    Момент взят с запасом вперёд: работа соседа ложится ДО него, и окна
    «за сутки» её не отрезают — иначе сверка была бы зелена по построению.
    Предпосылка утверждается здесь же: работа соседа видна СОСЕДУ.
    """
    await _work_at(database, owner, mine, "mine")
    moment = _db_now(owner) + timedelta(minutes=10)
    before = (await _view(database, mine, now=moment)).model_dump(mode="json")
    theirs_before = (await _view(database, theirs, now=moment)).model_dump(mode="json")

    await _work_at(database, owner, theirs, "theirs")

    theirs_after = (await _view(database, theirs, now=moment)).model_dump(mode="json")
    assert _differences(theirs_before, theirs_after), (
        "предпосылка: работа соседа не видна даже ему — сравнивать не с чем"
    )
    after = (await _view(database, mine, now=moment)).model_dump(mode="json")
    return before, after


async def test_no_number_of_the_view_moves_when_the_neighbour_works(
    database: Database, domain: Contour, neighbour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """TENANT-01 на этой вкладке: работа у B не меняет НИ ОДНОГО числа у A.

    Сверка — на ПОЛНОМ сериализованном ответе: поле, забытое в сверке, и есть то
    поле, через которое утечёт контурное число. Обе сессии — прикладной ролью.
    """
    before, after = await _two_sessions(database, owner, domain, neighbour)
    assert before == after, f"работа соседа сдвинула числа: {_differences(before, after)}"


async def test_the_comparison_reddens_when_a_queue_number_comes_from_the_contour(
    database: Database,
    domain: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проба срывом сверки, оставленная узлом: ``CONSUMER.INFO`` эмулирован числом контура.

    ``pending`` очередей подменён счётом неопубликованных событий
    ``interaction.created`` ПО ВСЕМУ КЛАСТЕРУ (соединение владельца RLS не
    видит) — число, общее для двух тенантов, как у durable-консюмера брокера.
    Сверка двух сессий обязана это поймать; если бы не поймала, узел выше был
    бы зелен ни о чём.
    """
    honest = health._read_work

    async def contour_wide(uow: Any, address: str, *, now: datetime, channel: str | None) -> Any:
        trace = await honest(uow, address, now=now, channel=channel)
        row = owner.execute(
            "select count(*) from app.outbox"
            " where subject = 'interaction.created' and published_at is null"
        ).fetchone()
        assert row is not None
        return dataclasses.replace(trace, pending=int(row[0]))

    monkeypatch.setattr(health, "_read_work", contour_wide)
    before, after = await _two_sessions(database, owner, domain, neighbour)
    moved = _differences(before, after)
    assert moved, "сверка не заметила контурного числа — узел тенантности холост"
    assert all(".pending" in line for line in moved), moved


class _LogSpy:
    """Логгер модуля запроса — узел читает ПОЛЯ строки, а не её текст."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, dict[str, object]]] = []

    def warning(self, event: str, **fields: object) -> None:
        self.lines.append((event, fields))


async def test_the_repeats_of_all_groups_add_up_to_the_journal_rows_of_the_window(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Сумма ``repeats`` по группам равна числу строк журнала за окно — ЖИВЫМ отказом.

    Три прохода дайджеста против мёртвого SMTP (путь ``cli.send_the_digest``,
    замер фазы 6 в миниатюре) и два отказа разбора дверью журнала. Строка за
    окном — граница окна; она в счёт не входит ни у узла, ни у запроса.
    """
    test_digest.a_mailbox(owner, domain)
    refusing = CommandBus(database, mail=test_contour_journal._RefusingMail())
    actor = test_digest.agent_of(domain, agent_user)
    for _ in range(3):
        with pytest.raises(CommandRejected):
            await cli.send_the_digest(database, refusing, actor)
    async with database.unit_of_work(_admin(domain)) as uow:
        for _ in range(2):
            assert await door_record(uow, health_failures()[1])
    owner.execute(
        "insert into app.contour_error (tenant_id, component, code, reason, occurred_at)"
        " values (%s, 'agent', 'unexpected', 'Строка за окном раздела.', now() - %s)",
        (domain.tenant_id, timedelta(days=health.ERRORS_WINDOW_DAYS + 3)),
    )
    now = _db_now(owner)
    row = owner.execute(
        "select count(*) from app.contour_error where tenant_id = %s and occurred_at > %s",
        (domain.tenant_id, now - timedelta(days=health.ERRORS_WINDOW_DAYS)),
    ).fetchone()
    assert row is not None and row[0] == 5, f"предпосылка: в окне пять строк, а не {row}"

    view = await _view(database, domain, now=now)
    assert sum(group.repeats for group in view.errors) == row[0], view.errors
    assert {(g.component, g.code): g.repeats for g in view.errors} == {
        ("agent", "mail.unavailable"): 3,
        ("docparse", "worker.refused"): 2,
    }, view.errors


async def test_a_group_of_a_component_outside_the_registry_is_refused_and_logged(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ключ вне реестра сервер ОТВЕРГАЕТ явно: в ответе его нет, в логе — есть.

    Дверь такой строки не кладёт, поэтому её кладёт владелец — ровно то, что
    остаётся в журнале после снятия компонента с реестра.
    """
    spy = _LogSpy()
    monkeypatch.setattr(health, "log", spy)
    owner.execute(
        "insert into app.contour_error (tenant_id, component, code, reason)"
        " values (%s, 'retired', 'unexpected', 'Строка снятого компонента.')",
        (domain.tenant_id,),
    )
    async with database.unit_of_work(_admin(domain)) as uow:
        assert await door_record(uow, health_failures()[0])
    assert _owner_count(owner, "app.contour_error", domain.tenant_id) == 2

    view = await _view(database, domain, now=_db_now(owner))
    assert [group.component for group in view.errors] == ["agent"], view.errors
    assert [(event, fields["component"]) for event, fields in spy.lines] == [
        ("health.errors.unknown_component", "retired")
    ], spy.lines


# ---------------------------------------------------------------------------
# Быстрая задача 261108-u11: ОДНО состояние канала на трёх вкладках
# ---------------------------------------------------------------------------
#
# Находка UI-ревью фазы 11 (`11-UI-REVIEW.md`, блокер): на живом контуре
# «Мессенджеры» печатали «Telegram не подключён … Обратитесь к администратору»,
# а «Здоровье» — «Telegram · Молчит»; звонок получал три ответа на трёх
# вкладках. Причина: оба пути чтения звали единственный дом правила заглушки,
# но с РАЗНЫМ аргументом `enabled` (`channel_is_working` против голой колонки),
# а декларацию звонка «Мессенджеры» искали не в той таблице.
#
# Прочтение выбрано по `CHAN-12` («молчащий канал виден молчащим, а не как
# отсутствие писем»): «подключён ли канал» — ДЕКЛАРАЦИЯ владельца, а «работает
# ли» — наблюдение, и у второго своё слово на «Здоровье».


@dataclasses.dataclass(frozen=True)
class _Tabs:
    """Что три вкладки говорят про каналы контура — одной сессией, на один момент."""

    messengers: dict[str, Any]
    telephony: Any
    health: dict[str, health.ChannelHealthRow]


async def _three_tabs(database: Database, of: Contour, *, now: datetime) -> _Tabs:
    """Три пути чтения под ПРИКЛАДНОЙ ролью администратора — те же, что зовут ручки."""
    from corecrm.app.queries.channels import tenant_channels
    from corecrm.app.telephony.settings import telephony_settings

    async with database.unit_of_work(_admin(of)) as uow:
        messengers = {row.channel: row for row in await tenant_channels(uow)}
        telephony = await telephony_settings(uow)
        view = await contour_health(uow, now=now, engine="available")
    return _Tabs(messengers, telephony, {row.channel: row for row in view.channels})


def _disagreements(tabs: _Tabs) -> list[str]:
    """Каждое место, где две вкладки говорят про один канал разное, — адресом."""
    found: list[str] = []
    for key, row in tabs.messengers.items():
        said = tabs.health[key]
        if row.stub_reason != said.stub_reason:
            found.append(
                f"{key}: «Мессенджеры» — причина {row.stub_reason!r}, "
                f"«Здоровье» — {said.stub_reason!r}"
            )
        if (row.stub_reason is not None) != (said.state == "off"):
            found.append(
                f"{key}: «Мессенджеры» — {'не подключён' if row.stub_reason else 'подключён'}, "
                f"«Здоровье» — {said.state!r}"
            )
    call = tabs.health[CALL]
    if tabs.telephony.configured != (call.state != "off"):
        found.append(
            f"{CALL}: «Телефония» — configured={tabs.telephony.configured}, "
            f"«Здоровье» — {call.state!r}"
        )
    told = getattr(tabs.telephony, "last_success_at", "поля нет")
    if tabs.telephony.configured and told != call.last_success_at:
        found.append(
            f"{CALL}: «Телефония» датирует канал {told!r}, «Здоровье» — {call.last_success_at!r}"
        )
    return found


#: Ключ канала звонка. Узлу литерал законен: он СВЕРЯЕТ, а не ветвит.
CALL: Final = "call"

#: Четыре состояния канала, названные заказом быстрой задачи, и что ОБЯЗАНО
#: быть сказано ими на «Здоровье» про Telegram (слово `off` — или нет).
CHANNEL_STATES: Final = (
    "не подключён",
    "запрещён правом",
    "подключён, успеха не было",
    "подключён и молчит",
)


def _lay_channel_state(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, state: str
) -> None:
    """Положить ДЕКЛАРАЦИЮ и историю наблюдения — так, как их кладут владелец и процессы.

    «Подключён и молчит» — отвергнутый токен после настоящего успеха: отметку
    ответа платформы процесс СНЯЛ (`WR-01`), отметка успешного опроса хранит
    историю (`cli._TG_SUCCESS_SQL`), приёмник АТС не отмечался четверо суток.
    """
    if state == "не подключён":
        return
    test_channel_state._configure(
        owner, tenant_id, "telegram", forbidden_by_law=state == "запрещён правом"
    )
    if state == "запрещён правом":
        return
    owner.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, 'Разговор записывается.', 30)",
        (tenant_id,),
    )
    if state == "подключён и молчит":
        owner.execute(
            "update app.messenger_channel set last_seen_at = null,"
            " last_success_at = now() - interval '2 hours' where tenant_id = %s",
            (tenant_id,),
        )
        owner.execute(
            "update app.telephony_config set last_success_at = now() - interval '4 days'"
            " where tenant_id = %s",
            (tenant_id,),
        )


@pytest.mark.parametrize("state", CHANNEL_STATES)
async def test_the_three_tabs_say_one_thing_about_one_channel(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow], state: str
) -> None:
    """«Мессенджеры», «Телефония» и «Здоровье» говорят про ОДИН канал ОДНО.

    Сверяются причина заглушки и ответ «подключён ли» по каждому каналу
    реестра, а у звонка — ещё и дата: «Телефония» обязана датировать канал тем
    же адресом успеха, что строка «Звонок» на «Здоровье» (решение 5 владельца:
    одна общая колонка, а не последний звонок).

    Вторая половина узла — ПРОЧТЕНИЕ, а не только согласие: подключённый канал
    на «Здоровье» не бывает `off`. Без неё согласие достижимо и обратной
    починкой — «Здоровье», научившееся говорить «не подключено» про канал с
    отвергнутым токеном, то есть ровно то, что `CHAN-12` запрещает.
    """
    _lay_channel_state(owner, domain.tenant_id, state)
    tabs = await _three_tabs(database, domain, now=_db_now(owner))

    assert set(tabs.messengers) == set(registry.CHANNELS), "предпосылка: вкладка несёт реестр"
    disagreements = _disagreements(tabs)
    assert not disagreements, f"«{state}»: вкладки говорят разное — {disagreements}"

    declared = state not in ("не подключён", "запрещён правом")
    assert (tabs.health["telegram"].state != "off") is declared, (
        f"«{state}»: «Здоровье» говорит {tabs.health['telegram'].state!r} про Telegram — "
        "подключённый канал обязан быть молчащим или ждущим, а не «не подключено» (CHAN-12)"
    )
    assert (tabs.health[CALL].state != "off") is declared, tabs.health[CALL]


# ---------------------------------------------------------------------------
# Быстрая задача 261108-u11: «Регулярные проходы» не повторяют строку канала
# ---------------------------------------------------------------------------

#: Компоненты, чья отметка — ОПРОС. Выводятся из реестра, а не перечисляются:
#: новый проход-опрос встретит то же правило без правки этого узла.
POLL_PASSES: Final[tuple[Component, ...]] = tuple(
    c
    for c in HEALTH_COMPONENTS
    if c.section == "pass" and c.success_source is not None and c.success_source.marks == "poll"
)


async def test_a_poll_pass_carries_no_number_and_leaves_the_records_to_its_channel(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Проход-ОПРОС меряется прогонами, а прогоны нигде не записаны — числа у строки нет.

    Находка UI-ревью фазы 11: «Приём почты · … · 0 записей за сутки» дословно
    повторял строку «Почта» двумя разделами выше — проход считал ЗАПИСИ своего
    канала, то есть то же число тем же словом. Выбран ОДИН смысл: число строки
    прохода — его ПРОГОНЫ (промпт Stitch, «288 прогонов за сутки»). Отметка
    опроса — одна переписываемая колонка, истории прогонов в домене нет, и
    величины, которой не существует, строка не печатает (``null``, правило
    «0 и null — разные утверждения»). Записи остаются строке КАНАЛА.

    Предпосылка утверждается отдельно: проход подключён (не ``off``), а у его
    канала число есть — иначе ``null`` был бы правдой по случайности.
    """
    assert {c.key for c in POLL_PASSES} == {"ingest", "tgingest", "ari"}, (
        "предпосылка: проходов-опросов три — состав реестра сменился, перечитайте решение"
    )
    await _work_at(database, owner, domain, "pass")
    view = await _view(database, domain, now=_db_now(owner) + timedelta(minutes=1))

    for component in POLL_PASSES:
        assert component.success_source is not None
        channel_key = component.success_source.channel_key
        assert channel_key is not None, f"{component.key}: проход-опрос не кормит строку канала"
        row, channel = _row(view, component.key), _channel(view, channel_key)
        assert row.state != "off", f"предпосылка: {component.key} подключён, а не {row.state}"
        assert isinstance(channel.done_24h, int), (
            f"предпосылка: у канала {channel_key} число записей есть ({channel.done_24h!r})"
        )
        assert row.done_24h is None, (
            f"«{component.key}» печатает {row.done_24h!r} за сутки — это записи канала "
            f"{channel_key}, повторённые строкой прохода; прогонов продукт не записывает"
        )
