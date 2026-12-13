"""Бэкап установки честен об очередях КАЖДОГО контура (критерий 11 § Phase 12.1, план ``12.1-18``).

**Откуда.** ``D-11-44`` (WR-02 ревью фазы 11): единственная защита от потери ``D-11-28``
(«опубликованное и не обработанное к моменту снимка после восстановления не доставится») была
процедурной — шаг 1 раздела «Снятие бэкапа и восстановление» просил увидеть ноль в разделе
«Очереди» вкладки «Здоровье». Вкладка тенантная: оператор установки на пять контуров видит ноль
СВОЕГО контура, а снимок берёт все. Опись при этом не записывала, были ли очереди пусты: проверить
это восстановление не могло.

**Решение владельца (``12.1-CONTEXT``, «Бэкап, вход и экран оператора»).** Отказа при непустых
очередях нет. ``backup`` считает очереди каждого живого контура ТЕМИ ЖЕ определениями, что раздел
«Очереди» вкладки (``app/queries/health.py``, ``WORK_SQL``), под ролью приложения и тенантом
контура, в той же транзакции ``REPEATABLE READ``, что снимок; пишет числа в опись новой формы
``corecrm-backup/2`` и печатает ненулевые; ``restore`` печатает их тоже, а для описи
``corecrm-backup/1`` — строку «очереди не записаны». Потеря ``D-11-28`` принята и названа числом.

**Обстановка узлов — своя база кластера сессии** (форма ``test_storage_relayout._throwaway``):
снимок берёт ВСЕ контуры базы, и чужие контуры общей базы сессии сделали бы числа гаданием. Два
контура заложены продуктовой командой ``tenant create``; у соседа (второго по машинному имени,
то есть НЕ того, чей счёт идёт первым) — одно событие ``interaction.created`` без хода агента,
уже опубликованное: ровно тот случай, который ``D-11-28`` называет потерей.

**Предметы, и ни один не выводится из другого.**

1. Опись ``/2``: у соседа ненулевое число по адресу очереди агента, у первого контура — нули.
   Нули первого — это и есть проба RLS (``T-12.1-18-01``): владелец, считающий без роли
   приложения, увидел бы событие соседа и у первого.
2. Числа описи равны числам вкладки «Здоровье» каждого контура — одни определения, а не похожие.
3. ``backup`` и ``restore`` печатают строку соседа и итог; опись ``/1`` — «не записаны».
4. Снимок базы НЕ на голове образа считать нечем (определения образа написаны для его схемы):
   опись пишется формой ``/1`` — её читает образ той ревизии, — и это говорится строкой.
5. ``D-12.1-06``: ``restore`` в ПУСТУЮ базу и одноразовый ``migrate`` под журналом запуска держат
   экран — строки alembic уходят в файл журнала, а не на экран оператора.

Узлы — только testcontainers (``slow``): они заводят и сносят базы кластера и меняют пароль роли
приложения (``D-11-08``).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.types.json import Jsonb

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app import backup
from corecrm.app.mail.ingest import INTERACTION_CREATED
from corecrm.app.queries import health
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_tenant_create
from tests.integration.test_auth import with_credentials
from tests.integration.test_backup_restore import _migrate, _run_cli, _with_database
from tests.one_shot_screen_support import child_cli, journal_events, screen_lines

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Адрес очереди агента в реестре — то, по чему опись называет число соседа.
AGENT_QUEUE: Final = "app.agent_run.finished_at"

#: Форма описи до плана ``12.1-18`` — та, что пишет и читает выпуск 0.6.0 и раньше.
FIRST_FORM: Final = "corecrm-backup/1"

#: Строка ``restore`` для описи без чисел очередей.
NOT_RECORDED: Final = f"restore: очереди на момент снимка не записаны (опись {FIRST_FORM})"


@dataclass(frozen=True, slots=True)
class Laid:
    """Контур, заложенный ``tenant create``: идентификатор, машинное имя, первый администратор."""

    tenant_id: uuid.UUID
    slug: str
    admin_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class Installation:
    """Установка из двух контуров и всё, что с ней сделали снятие и два восстановления."""

    owner_url: str
    app_url: str
    first: Laid
    neighbour: Laid
    volume: Path
    snapshot: Path
    backup_exit: int
    backup_out: str
    inventory: dict[str, Any]
    restore_exit: int
    restore_out: str
    first_form_exit: int
    first_form_out: str


def _drop(database_url: str, name: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(
            pgsql.SQL("drop database if exists {} with (force)").format(pgsql.Identifier(name))
        )


def _create(database_url: str, name: str) -> str:
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
    return _with_database(database_url, name)


def _lay(app_url: str, owner_url: str, patch: pytest.MonkeyPatch, slug: str) -> Laid:
    """Контур продуктовым путём ``tenant create`` под ролью приложения (шесть частей)."""
    argv = test_tenant_create._cli_args(slug)
    assert test_tenant_create._run_cli(app_url, patch, *argv) == 0, f"контур {slug} не заложен"
    tenant_id = contour_id_for(slug)
    with psycopg.connect(owner_url, autocommit=True) as owner:
        row = owner.execute(
            "select id from app.app_user where tenant_id = %s and email = %s",
            (tenant_id, f"first-{slug}@example.test"),
        ).fetchone()
    assert row is not None, f"у контура {slug} нет первого администратора"
    return Laid(tenant_id=tenant_id, slug=slug, admin_id=uuid.UUID(str(row[0])))


def _published_event(owner_url: str, tenant_id: uuid.UUID) -> None:
    """Одно ``interaction.created`` без хода агента — УЖЕ опубликованное (случай ``D-11-28``).

    Владельцем: предмет узлов — счёт, а не цепочка приёма, которая событие кладёт (её держат
    узлы ``test_contour_health``). Событие опубликовано, то есть после восстановления релей его не
    перевыдаст — ровно та работа, которую опись обязана назвать числом.
    """
    with psycopg.connect(owner_url, autocommit=True) as owner:
        owner.execute(
            "insert into app.outbox (tenant_id, subject, payload, published_at)"
            " values (%s, %s, %s, now())",
            (
                tenant_id,
                INTERACTION_CREATED,
                Jsonb({"client_id": str(uuid.uuid4()), "interaction_id": str(uuid.uuid4())}),
            ),
        )


def _first_form(snapshot: Path, target: Path) -> Path:
    """Копия снимка с описью ПРЕЖНЕЙ формы — такой, какую пишет выпуск 0.6.0 и раньше."""
    shutil.copytree(snapshot, target)
    described = target / backup.INVENTORY_NAME
    body = json.loads(described.read_text(encoding="utf-8"))
    body["format"] = FIRST_FORM
    body.pop("queues", None)
    body.pop("contours", None)
    described.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return target


@pytest.fixture(scope="module")
def installation(
    database_url: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Installation]:
    """Своя база: два контура, у соседа одно событие; снять, восстановить, восстановить ``/1``."""
    name = f"corecrm_queues_{uuid.uuid4().hex[:10]}"
    owner_url = _create(database_url, name)
    volume = tmp_path_factory.mktemp("queues-volume")
    snapshot = tmp_path_factory.mktemp("queues-snapshot") / "corecrm"
    patch = pytest.MonkeyPatch()
    try:
        _migrate(owner_url)
        password = f"queues{uuid.uuid4().hex[:16]}"
        with psycopg.connect(owner_url, autocommit=True) as admin:
            set_role_password(admin, APP_ROLE, password)
        app_url = with_credentials(owner_url, APP_ROLE, password)
        stem = uuid.uuid4().hex[:8]
        # Машинные имена упорядочены: первый контур идёт первым и в счёте, и в описи.
        first = _lay(app_url, owner_url, patch, f"q-a-{stem}")
        neighbour = _lay(app_url, owner_url, patch, f"q-b-{stem}")
        _published_event(owner_url, neighbour.tenant_id)

        patch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(volume))
        get_settings.cache_clear()
        backup_exit, backup_out = _run_cli(
            ["--database-url", owner_url, "backup", "--out", str(snapshot)]
        )
        described = snapshot / backup.INVENTORY_NAME
        inventory: dict[str, Any] = (
            json.loads(described.read_text(encoding="utf-8")) if described.is_file() else {}
        )
        restore_exit, restore_out = _run_cli(
            ["--database-url", owner_url, "restore", "--from", str(snapshot)]
        )
        first_form = _first_form(snapshot, tmp_path_factory.mktemp("queues-first-form") / "c")
        first_form_exit, first_form_out = _run_cli(
            ["--database-url", owner_url, "restore", "--from", str(first_form)]
        )
        yield Installation(
            owner_url=owner_url,
            app_url=app_url,
            first=first,
            neighbour=neighbour,
            volume=volume,
            snapshot=snapshot,
            backup_exit=backup_exit,
            backup_out=backup_out,
            inventory=inventory,
            restore_exit=restore_exit,
            restore_out=restore_out,
            first_form_exit=first_form_exit,
            first_form_out=first_form_out,
        )
    finally:
        patch.undo()
        get_settings.cache_clear()
        _drop(database_url, name)


def _queue_addresses() -> tuple[str, ...]:
    return tuple(address for _key, address in health.QUEUE_SOURCES)


def _key_of(address: str) -> str:
    return dict((a, k) for k, a in health.QUEUE_SOURCES)[address]


# ---------------------------------------------------------------------------
# 1. Опись /2: числа каждого контура
# ---------------------------------------------------------------------------


def test_the_inventory_names_the_waiting_work_of_every_contour(installation: Installation) -> None:
    """Опись ``/2``: у соседа число по адресу очереди агента, у первого — нули по всем четырём.

    Нули первого контура — проба RLS в той же сборке (``T-12.1-18-01``): событие соседа лежит в
    той же таблице, и владелец, считающий без роли приложения и тенанта контура, увидел бы его у
    обоих. Предпосылка — снятие прошло кодом 0.
    """
    assert installation.backup_exit == 0, installation.backup_out
    body = installation.inventory
    assert body.get("format") == backup.INVENTORY_FORMAT == "corecrm-backup/2", body.get("format")
    queues = body.get("queues")
    contours = body.get("contours")
    first, neighbour = str(installation.first.tenant_id), str(installation.neighbour.tenant_id)
    assert isinstance(queues, dict) and isinstance(contours, dict), sorted(body)
    assert list(queues) == [first, neighbour], f"опись назвала не те контуры: {list(queues)}"
    assert contours == {first: installation.first.slug, neighbour: installation.neighbour.slug}
    for tenant in (first, neighbour):
        assert tuple(queues[tenant]) == _queue_addresses(), (
            f"у контура {tenant} в описи не четыре очереди раздела «Очереди»: {queues[tenant]}"
        )
    assert queues[neighbour][AGENT_QUEUE] == 1, (
        f"работа соседа, ждавшая агента на момент снимка, в описи не названа: {queues[neighbour]}"
    )
    assert set(queues[first].values()) == {0}, (
        f"у первого контура в описи чужая работа — счёт шёл мимо RLS: {queues[first]}"
    )


def test_the_numbers_of_the_inventory_are_the_numbers_of_the_health_tab(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Одни определения с вкладкой: числа описи равны ``pending`` раздела «Очереди» каждого контура.

    Вкладка читает под ролью приложения и тенантом своего администратора (``Database``), опись —
    владелец под ``set local role`` в транзакции снимка. Совпадение чисел у ОБОИХ контуров и есть
    «тех же определений», а не похожих.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", installation.app_url)
    get_settings.cache_clear()

    async def tab(laid: Laid) -> dict[str, int | None]:
        actor = Actor(
            kind="human",
            id=UserId(laid.admin_id),
            tenant=TenantId(laid.tenant_id),
            capabilities=frozenset(),
        )
        db = Database(min_size=1, max_size=1)
        await db.open()
        try:
            async with db.unit_of_work(actor) as uow:
                view = await health.contour_health(
                    uow, now=_db_now(installation.owner_url), engine="unavailable"
                )
        finally:
            await db.close()
        return {row.key: row.pending for row in view.queues}

    try:
        for laid in (installation.first, installation.neighbour):
            shown = asyncio.run(tab(laid), loop_factory=asyncio.SelectorEventLoop)
            recorded = installation.inventory["queues"][str(laid.tenant_id)]
            assert {_key_of(a): n for a, n in recorded.items()} == shown, (
                f"контур {laid.slug}: опись {recorded}, вкладка {shown}"
            )
    finally:
        get_settings.cache_clear()


def _db_now(owner_url: str) -> Any:
    with psycopg.connect(owner_url, autocommit=True) as owner:
        row = owner.execute("select clock_timestamp()").fetchone()
    assert row is not None
    return row[0]


# ---------------------------------------------------------------------------
# 2. Печать: backup, restore, опись /1
# ---------------------------------------------------------------------------


def _contour_line(out: str, verb: str, slug: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith(f"{verb}: ") and slug in line]


def test_backup_prints_the_contour_with_waiting_work_and_the_total(
    installation: Installation,
) -> None:
    """``backup`` печатает строку соседа (имя, очередь агента, число) и итог; первый — молчит."""
    out = installation.backup_out
    print(out)
    assert installation.backup_exit == 0, out
    lines = _contour_line(out, "backup", installation.neighbour.slug)
    assert len(lines) == 1 and f"agent ({AGENT_QUEUE}): 1" in lines[0], (
        f"строки соседа с числом очереди агента нет: {out}"
    )
    assert not _contour_line(out, "backup", installation.first.slug), (
        f"контур без ожидающей работы получил строку: {out}"
    )
    assert "backup: очереди на момент снимка — контуров 2, с ожидающей работой 1" in out, out


def test_restore_prints_the_numbers_of_the_inventory(installation: Installation) -> None:
    """``restore`` печатает то же из описи: строку соседа и итог — и что это значит для работы."""
    out = installation.restore_out
    print(out)
    assert installation.restore_exit == 0, out
    lines = _contour_line(out, "restore", installation.neighbour.slug)
    assert len(lines) == 1 and f"agent ({AGENT_QUEUE}): 1" in lines[0], out
    assert "restore: очереди на момент снимка — контуров 2, с ожидающей работой 1" in out, out
    assert "сама не доставится" in out, f"restore не говорит, что значит число: {out}"


def test_restore_of_an_inventory_of_the_first_form_says_the_queues_were_not_recorded(
    installation: Installation,
) -> None:
    """Опись ``/1`` (снимок выпуска до 0.7.0) восстанавливается и говорит «очереди не записаны»."""
    out = installation.first_form_out
    print(out)
    assert installation.first_form_exit == 0, out
    assert NOT_RECORDED in out.splitlines(), out
    assert "очереди на момент снимка — контуров" not in out, out


# ---------------------------------------------------------------------------
# 3. Снимок базы не на голове образа: считать нечем — опись /1 и строка
# ---------------------------------------------------------------------------


def test_a_snapshot_of_a_database_off_the_head_is_written_in_the_first_form(
    installation: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Образ новее базы (шаг 2 процедуры обновления для выпуска без ``backup``) — не отказ.

    Определения очередей образа написаны для схемы его головы: на базе другой ревизии их запрос
    мог бы упасть (``app.tenant.deleted_at`` есть только с ``0047``) и уронить снятие целиком.
    Поэтому очереди не считаются, а опись пишется ПРЕЖНЕЙ формой — её читает образ той ревизии,
    который один и восстановит снимок, — и об этом печатается строка.
    """
    monkeypatch.setattr(cli, "schema_head", lambda: "0000_another_head")
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(installation.volume))
    get_settings.cache_clear()
    out_dir = tmp_path / "off-head"
    try:
        code, out = _run_cli(
            ["--database-url", installation.owner_url, "backup", "--out", str(out_dir)]
        )
    finally:
        get_settings.cache_clear()
    assert code == 0, out
    body = json.loads((out_dir / backup.INVENTORY_NAME).read_text(encoding="utf-8"))
    assert body["format"] == FIRST_FORM and "queues" not in body, sorted(body)
    assert "backup: очереди не посчитаны" in out and FIRST_FORM in out, out


def test_a_snapshot_role_that_cannot_take_the_app_role_is_refused_before_the_first_file(
    installation: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Роль снимка с ``BYPASSRLS``, но не суперпользователь и не член роли приложения, — отказ.

    Проверка роли снимка пропускает и такую роль (``rolbypassrls``), а встать в роль приложения
    она не может: ``set local role`` падает правом. Это отказ строкой и кодом 78 до первого
    файла, а не «снятие прервано» с текстом драйвера и не опись без чисел.
    """
    role = f"q_bypass_{uuid.uuid4().hex[:8]}"
    password = uuid.uuid4().hex
    with psycopg.connect(installation.owner_url, autocommit=True) as owner:
        owner.execute(
            pgsql.SQL("create role {} login bypassrls password {}").format(
                pgsql.Identifier(role), pgsql.Literal(password)
            )
        )
        owner.execute(
            pgsql.SQL("grant usage on schema app, public to {}").format(pgsql.Identifier(role))
        )
        owner.execute(
            pgsql.SQL("grant select on app.tenant, public.alembic_version to {}").format(
                pgsql.Identifier(role)
            )
        )
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(installation.volume))
    get_settings.cache_clear()
    out_dir = tmp_path / "refused"
    try:
        code, out = _run_cli(
            [
                "--database-url",
                with_credentials(installation.owner_url, role, password),
                "backup",
                "--out",
                str(out_dir),
            ]
        )
    finally:
        get_settings.cache_clear()
        with psycopg.connect(installation.owner_url, autocommit=True) as owner:
            owner.execute(pgsql.SQL("drop owned by {}").format(pgsql.Identifier(role)))
            owner.execute(pgsql.SQL("drop role {}").format(pgsql.Identifier(role)))
    assert code == cli._EX_CONFIG, out
    assert "под ролью приложения corecrm_app" in out, out
    assert not (out_dir / backup.INVENTORY_NAME).exists(), "отказ оставил опись"
    assert not (out_dir / backup.DATABASE_DIR).exists(), "отказ начал снимать файлы"


# ---------------------------------------------------------------------------
# 4. D-12.1-06: alembic под журналом запуска — в файл, а не на экран
# ---------------------------------------------------------------------------


def _alembic_events(journal_dir: Path) -> list[dict[str, Any]]:
    return [
        event
        for event in journal_events(journal_dir)
        if event.get("event") == "library.log"
        and str(event.get("logger", "")).startswith("alembic")
    ]


def test_a_restore_into_an_empty_database_shows_only_delivery_lines(
    installation: Installation, database_url: str, tmp_path: Path
) -> None:
    """``D-12.1-06``: ``restore`` в пустую базу — на экране только строки ``restore:``.

    До плана ``migrations/env.py`` безусловно звал ``fileConfig``: обработчик корня подменялся
    потоком stderr, логгер драйвера выключался, и строки «INFO [alembic.runtime.migration] Running
    upgrade …» шли на экран оператора, а в файл журнала — ничего. Ребёнок — свежий процесс под
    журналом запуска, как его зовёт обёртка; база — пустая база кластера сессии.
    """
    name = f"corecrm_empty_{uuid.uuid4().hex[:10]}"
    empty = _create(database_url, name)
    journal = tmp_path / "journal"
    try:
        done = child_cli(
            ["--database-url", empty, "restore", "--from", str(installation.snapshot)],
            journal_dir=journal,
        )
    finally:
        _drop(database_url, name)
    screen = screen_lines(done)
    assert done.returncode == 0, screen
    stray = [line for line in screen if not line.startswith("restore: ")]
    assert not stray, f"на экране не строки поставки: {stray}"
    assert any(line.startswith("restore: база пуста") for line in screen), screen
    assert _contour_line("\n".join(screen), "restore", installation.neighbour.slug), screen
    assert _alembic_events(journal), "строки alembic не дошли до файла журнала запуска"


def test_a_one_shot_migrate_into_an_empty_database_keeps_the_screen_empty(
    database_url: str, tmp_path: Path
) -> None:
    """``D-12.1-06``, вторая дорога: ``up`` мигрирует одноразовым ``migrate`` (план ``12.1-16``).

    Успешная миграция под журналом запуска не печатает на экран ничего; строки alembic — в файле.
    Консоль cp1251 — та, на которой оператор Windows видел бы мусор вместо текста библиотеки.
    """
    name = f"corecrm_empty_{uuid.uuid4().hex[:10]}"
    empty = _create(database_url, name)
    journal = tmp_path / "journal"
    try:
        done = child_cli(
            ["--database-url", empty, "migrate"], journal_dir=journal, encoding="cp1251"
        )
    finally:
        _drop(database_url, name)
    screen = screen_lines(done)
    assert done.returncode == 0, screen
    assert screen == [], f"успешная миграция напечатала на экран: {screen}"
    assert _alembic_events(journal), "строки alembic не дошли до файла журнала запуска"
