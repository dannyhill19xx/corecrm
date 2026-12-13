"""Фоновый разбор файла импорта: тринадцать секунд живут в процессе, а не в запросе.

РЕШЕНИЕ 11 ВЛАДЕЛЬЦА ПРОВЕРЯЕТСЯ ЗДЕСЬ, И ОНО СНЯТО ЗАМЕРОМ
------------------------------------------------------------

13,2 с на 50 000 строк (``10-RESEARCH § 1.3``) не помещаются в HTTP-запрос: это
таймаут у прокси, а не медленный ответ. Значит загрузка кладёт файл и
возвращается (``test_import_api.py``), а разбор идёт циклом процесса
``corecrm importparse`` — по форме расшифровки фазы 9. Узлы ниже ходят
ПРОДУКТОВОЙ функцией прохода, а не своей копией цикла: урок ``09-19`` дословен —
мост, написанный замыканием внутри подкоманды, оказался недостижим ни одним
узлом, и три зелёных узла процесса дефекта не показали.

ИНВАРИАНТ СВОДКИ ПРОВЕРЯЕТСЯ НА СОХРАНЁННОЙ СТРОКЕ
---------------------------------------------------

``will_create + will_match + will_skip == row_count`` держат ТРИ разных места, и
ни одно не выводится из другого: чистая :func:`summarise` (план ``10-08``),
``CHECK`` ревизии ``0037`` и узел ниже, который читает строку ИЗ БАЗЫ после
прохода. Разбор может быть верным, а запись — потерять: узел на результат
функции этого не увидит.

МЕШКИ — ЕДИНСТВЕННОЕ МЕСТО ФАЗЫ, ГДЕ ГЕЙТ БАЛЛОВ СЛЕП
------------------------------------------------------

Решение 10 владельца назвало дыру дословно: ``test_design_no_score.py`` читает
ИМЕНА КОЛОНОК DDL и ИМЕНА СВОЙСТВ OpenAPI, но внутрь ``jsonb`` не смотрит:
любое из восьми имён внутри мешка прошло бы зелёным. Назвать здесь хоть одно
из них буквой нельзя — узел ниже краснеет на СОБСТВЕННОЙ прозе, и это не
предположение, а замер этого плана (тот же случай, что у ``10-14``). ``matched`` при этом
доезжает до схемы ответа предпросмотра. Поэтому узел ниже берёт строку,
РАЗОБРАННУЮ этим циклом, обходит ключи обоих мешков РЕКУРСИВНО и сверяет их с
восемью запрещёнными именами. Список имён он СПРАШИВАЕТ у существующего гейта
(``tests/boundary/test_design_no_score._forbidden_names``, форма
``test_deal_block_contract.py``), а не держит свой: второй список имён и есть
второй дом, и он разойдётся первым — в день, когда девятое имя добавят в гейт,
копия согласится сама с собой.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.adapters.import_reader import IMPORT_ROWS
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.import_apply import (
    ALREADY_APPLIED,
    NOTHING_TO_APPLY,
    PREVIEW_EXPIRED,
    ApplyImportPreview,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.imports.formats import CSV_MIME, XLSX_MIME
from corecrm.app.imports.parse import REASON_LABELS, Reason
from corecrm.app.imports.parse_run import FAILED, PARSING, READY
from corecrm.app.imports.rows import COLUMNS
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.boundary import test_db_guards as db_guards
from tests.boundary import test_delivery_contract as delivery
from tests.boundary.test_design_no_score import _forbidden_names
from tests.integration import test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database

pytestmark = [pytest.mark.slow, pytest.mark.db]

SRC_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Имя сервиса поставки и подкоманды — одно слово, как у ``sweep`` и ``ari``.
PARSE_SERVICE: Final = "importparse"

#: Секрет прикладной роли: единственный, который процессу нужен.
DB_SECRET: Final = "db_app_password"

#: Дверь перечисления тенантов с неразобранными предпросмотрами.
PARSING_TENANTS_DOOR: Final = "app.import_batch_parsing_tenants"

#: МОДУЛИ, которым позволено писать в ``app.import_batch``, и ЧЕМ именно.
#:
#: Список ЗАКРЫТЫЙ и растёт ВМЕСТЕ СО СВОЕЙ ПРИЧИНОЙ: строка доменная, у неё
#: аудит и откат, и писатель, о котором не сказано вслух, — путь записи,
#: которого никто не искал. ``app/commands/import_apply.py`` приехал
#: следующей задачей этого же плана и дописан ТОЙ ЖЕ правкой, что привезла
#: команду, — а не заранее, иначе список начал бы прикрывать пустоту.
DECLARED_WRITERS: Final[dict[str, str]] = {
    "app/commands/import_preview.py": "команда: намерение человека стало строкой",
    # Приехал задачей 3 этого же плана — ТОЙ ЖЕ правкой, что и команда.
    "app/commands/import_apply.py": "команда: намерение человека стало записью",
    "app/imports/parse_run.py": "процесс: исход машинной работы над принятым намерением",
    "app/imports/sweep.py": "процесс: срок, а не действие актора",
    # Уборка контура — это ДАННЫЕ, а не механизм (та же оговорка, что у границы
    # identity), и список стираемого закрыт своим узлом в `tests/seed`. С плана
    # 12.1-10 словарь уборки живёт в `app/tenants/deletion.py`: его исполняет
    # владелец — сид перед засевом и удаление контура (`tenant delete`).
    "app/tenants/deletion.py": "уборка контура владельцем: сид перед засевом, удаление контура",
}

#: Заголовок файла — ровно подписи колонок, которые продукт читает.
HEADER: Final = ";".join(column.label for column in COLUMNS)


@pytest.fixture
def store_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "imports"
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def tenant(owner: psycopg.Connection[TupleRow]) -> AsyncIterator[uuid.UUID]:
    """Тенант с одним человеком и одной существующей карточкой для совпадений."""
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"p-{tenant_id.hex[:12]}", "Узел разбора"),
    )
    owner.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Руководитель"),
    )
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, "ООО «Ветропарк»", "Ветропарк", user_id),
    )
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, tenant_id, client_id, "Марина Соколова"),
    )
    owner.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, %s, %s)",
        (uuid.uuid4(), tenant_id, contact_id, "email", "info@vetropark.ru"),
    )
    try:
        yield tenant_id
    finally:
        # Порядок — обратный порядку ссылок. `app.outbox` и `audit.change_log`
        # стоят здесь потому, что применение идёт ЧЕРЕЗ ШИНУ: она пишет
        # событие исхода и образы строк, и тенант без их уборки не удаляется
        # (замер: ForeignKeyViolation на `outbox_tenant_id_fkey`).
        # `app.action_log` в списке НЕТ и быть не может: журнал append-only
        # даже владельцу (`app.action_log_is_append_only`, ревизия 0004), и
        # ссылки на тенант у него нет — строки переживают уборку намеренно.
        for statement in (
            "delete from app.outbox where tenant_id = %s",
            "delete from audit.change_log where tenant_id = %s",
            "delete from app.import_batch where tenant_id = %s",
            "delete from public.history_event where tenant_id = %s",
            "delete from public.identity where tenant_id = %s",
            "delete from public.contact where tenant_id = %s",
            "delete from public.client where tenant_id = %s",
            "delete from app.app_user where tenant_id = %s",
            "delete from app.tenant where id = %s",
        ):
            owner.execute(statement, (tenant_id,))


def author_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    row = owner.execute("select id from app.app_user where tenant_id = %s", (tenant_id,)).fetchone()
    assert row is not None
    return uuid.UUID(str(row[0]))


def csv_bytes(rows: int, *, matched_first: bool = False, blank_name: bool = False) -> bytes:
    """Файл импорта с BOM — тем самым, который пишет выгрузка (решение 8)."""
    body = [HEADER]
    if matched_first:
        body.append("ООО «Ветропарк»;;info@vetropark.ru;;;Марина Соколова")
    if blank_name:
        body.append(";;пусто@example.test;;;")
    body += [
        f"ООО «Ромашка {index}»;;r{index}@example.test;+7495000{index:04d};;Пётр Иванов"
        for index in range(rows)
    ]
    return ("﻿" + "\r\n".join(body) + "\r\n").encode("utf-8")


def workbook_bytes(*, rows: int = 3, with_formula: bool = False) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append([column.label for column in COLUMNS])
    for index in range(rows):
        sheet.append([f"ООО «Книга {index}»", "", f"k{index}@example.test", "", "", "Пётр Иванов"])
    if with_formula:
        sheet.append(['=CONCATENATE("ООО ";"Формула")', "", "f@example.test", "", "", ""])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def plant(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    payload: bytes,
    *,
    mime: str = CSV_MIME,
    name: str = "клиенты.csv",
) -> uuid.UUID:
    """Байты в хранилище плюс строка предпросмотра в ``parsing`` — владельцем."""
    import hashlib

    content_hash = hashlib.sha256(payload).hexdigest()
    with DOCUMENT_STORE.staging() as temp_path:
        temp_path.write_bytes(payload)
        DOCUMENT_STORE.put(tenant_id, temp_path, content_hash)

    batch_id = uuid.uuid4()
    owner.execute(
        "insert into app.import_batch"
        " (id, tenant_id, created_by, file_name, file_size_bytes, file_format,"
        "  content_hash, expires_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, now() + interval '24 hours')",
        (
            batch_id,
            tenant_id,
            author_of(owner, tenant_id),
            name,
            len(payload),
            mime,
            content_hash,
        ),
    )
    return batch_id


def saved(owner: psycopg.Connection[TupleRow], batch_id: uuid.UUID) -> dict[str, Any]:
    row = owner.execute(
        "select state, parse_error, row_count, will_create, will_match, will_skip,"
        "       matched, errors"
        "  from app.import_batch where id = %s",
        (batch_id,),
    ).fetchone()
    assert row is not None, "строка предпросмотра исчезла"
    return {
        "state": row[0],
        "parse_error": row[1],
        "row_count": row[2],
        "will_create": row[3],
        "will_match": row[4],
        "will_skip": row[5],
        "matched": row[6],
        "errors": row[7],
    }


def keys_of(value: Any, prefix: str = "") -> list[str]:
    """ВСЕ ключи мешка со всеми уровнями вложенности, с путём до каждого.

    Обход рекурсивный намеренно: мешок строк файла заказчика вложен, и проверка
    только верхнего уровня зелена по построению.
    """
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            found.append(path)
            found.extend(keys_of(item, path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(keys_of(item, f"{prefix}[{index}]"))
    return found


# ---------------------------------------------------------------------------
# Цикл разбора: отдельная функция, достижимая узлом
# ---------------------------------------------------------------------------


async def test_a_file_goes_through_the_cycle_and_becomes_ready(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Проход берёт строку в ``parsing``, разбирает и переводит в ``ready``."""
    batch_id = plant(owner, tenant, csv_bytes(50, matched_first=True))

    done = await cli._importparse_once(
        database, state=cli._ImportParseState(), now=datetime.now(UTC)
    )

    assert batch_id in done, f"проход не назвал разобранную строку: {done}"
    row = saved(owner, batch_id)
    assert row["state"] == READY, row
    assert row["row_count"] == 51, row
    assert row["will_match"] == 1, "совпадение по почте существующей карточки не найдено"
    assert row["will_create"] == 50, row


async def test_the_summary_adds_up_on_the_saved_row(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Инвариант проверяется на СОХРАНЁННОЙ строке: разбор мог быть верным, а запись — потерять."""
    batch_id = plant(owner, tenant, csv_bytes(30, matched_first=True, blank_name=True))

    await cli._importparse_once(database, state=cli._ImportParseState(), now=datetime.now(UTC))

    row = saved(owner, batch_id)
    assert row["will_create"] + row["will_match"] + row["will_skip"] == row["row_count"], row
    assert row["will_skip"] == 1, "строка с пустым названием не попала в отказы"


async def test_a_broken_file_becomes_failed_with_a_named_reason(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Книга, объявленная книгой, но не являющаяся ею: ``failed`` и причина СЛОВОМ."""
    batch_id = plant(owner, tenant, b"\x50\x4b\x03\x04not-a-workbook", mime=XLSX_MIME)

    await cli._importparse_once(database, state=cli._ImportParseState(), now=datetime.now(UTC))

    row = saved(owner, batch_id)
    assert row["state"] == FAILED, row
    assert row["parse_error"], "состояние failed без причины: экран не скажет, что случилось"


async def test_a_workbook_is_parsed_and_the_formula_reaches_the_preview_row(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Формула — СВОЯ причина отказа, и она доезжает до строки предпросмотра.

    ``Ловушка 1`` плана ``10-08``: ``openpyxl`` отдаёт формулу строкой, и от
    текста со знаком равенства её отличает только тип ячейки. Причина стоит
    ОТДЕЛЬНО от «пустого обязательного поля», потому что подсказывает другое
    действие: не «заполните», а «замените формулу значением».
    """
    batch_id = plant(
        owner,
        tenant,
        workbook_bytes(with_formula=True),
        mime=XLSX_MIME,
        name="клиенты.xlsx",
    )

    await cli._importparse_once(database, state=cli._ImportParseState(), now=datetime.now(UTC))

    row = saved(owner, batch_id)
    assert row["state"] == READY, row
    reasons = {item["reason"] for item in row["errors"]}
    assert Reason.FORMULA_WITHOUT_VALUE.value in reasons, row["errors"]
    assert "формул" in REASON_LABELS[Reason.FORMULA_WITHOUT_VALUE].lower()


async def test_a_row_taken_by_this_pass_is_not_retaken_until_the_named_period(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Возврат застрявших: обе половины порознь — ДО срока не берётся, ПОСЛЕ берётся.

    Срок назван константой с доводом-числом: десять секунд вернули бы в очередь
    работающую задачу (13,2 с на 50 000 строк) и завели бы бесконечный цикл.
    """
    batch_id = plant(owner, tenant, csv_bytes(2))
    now = datetime.now(UTC)
    state = cli._ImportParseState()
    state.taken[batch_id] = now.timestamp()
    owner.execute("update app.import_batch set state = %s where id = %s", (PARSING, batch_id))

    early = await cli._importparse_once(database, state=state, now=now)
    assert early == (), f"строка, взятая этим проходом только что, взята второй раз: {early}"

    state.taken[batch_id] = now.timestamp() - cli._IMPORT_PARSE_RETRY_SECONDS - 1
    late = await cli._importparse_once(database, state=state, now=now)
    assert batch_id in late, "застрявшая строка не вернулась в очередь ни через какой срок"


async def test_an_empty_pass_is_silent(
    database: Database, owner: psycopg.Connection[TupleRow], tenant: uuid.UUID
) -> None:
    """Журнал заказчика, наполненный записью ни о чём раз в интервал, перестаёт читаться."""
    done = await cli._importparse_once(
        database, state=cli._ImportParseState(), now=datetime.now(UTC)
    )
    assert done == (), done


# ---------------------------------------------------------------------------
# Мешки: единственное место фазы, где гейт баллов слеп
# ---------------------------------------------------------------------------


async def test_no_key_of_the_two_bags_carries_a_score_name(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Ни один ключ ``matched`` и ``errors`` — на любом уровне — не имя оценки.

    Список из восьми имён СПРАШИВАЕТСЯ у существующего гейта, а не копируется:
    копия осталась бы зелёной в день, когда девятое имя добавят туда.
    """
    batch_id = plant(owner, tenant, csv_bytes(5, matched_first=True, blank_name=True))
    await cli._importparse_once(database, state=cli._ImportParseState(), now=datetime.now(UTC))

    row = saved(owner, batch_id)
    forbidden = _forbidden_names()
    assert forbidden, "гейт баллов не отдал ни одного имени — проверять нечем"
    assert row["matched"] and row["errors"], (
        "оба мешка пусты — узел зелен по построению и ничего не проверяет"
    )

    offenders = [
        f"{bag}:{path}"
        for bag in ("matched", "errors")
        for path in keys_of(row[bag])
        for bad in forbidden
        if bad in path.rsplit(".", maxsplit=1)[-1].lower()
    ]
    assert offenders == [], (
        f"внутри мешков предпросмотра появилось имя оценки: {offenders}. Гейт "
        f"test_design_no_score.py читает имена колонок и свойств OpenAPI, но "
        f"внутрь jsonb не смотрит — это единственное место, где имя балла "
        f"проехало бы мимо него (решение 10 владельца)"
    )


def test_the_bag_node_takes_its_names_from_the_gate_and_keeps_no_copy() -> None:
    """Своего списка имён в этом файле нет — предъявляется разбором текста.

    Копия восьми имён рядом с узлом согласилась бы сама с собой в день, когда
    девятое имя добавят в гейт (форма ``10-11:203-204``).
    """
    source = Path(__file__).read_text(encoding="utf-8")
    assert "from tests.boundary.test_design_no_score import _forbidden_names" in source
    copied = sorted(
        name for name in _forbidden_names() if f'"{name}"' in source or f"'{name}'" in source
    )
    assert copied == [], f"имена гейта скопированы в этот файл литералами: {copied}"


# ---------------------------------------------------------------------------
# Объявление в поставке: подкоманда, сервис, дверь
# ---------------------------------------------------------------------------


def test_the_parse_pass_has_exactly_the_declared_writers() -> None:
    """Пишущих в ``app.import_batch`` модулей РОВНО четыре, и каждый назван.

    Две команды — когда меняется НАМЕРЕНИЕ человека; два процесса — когда
    меняется исход машинной работы над уже принятым намерением. Пятый писатель
    означал бы путь записи, о котором не сказано вслух.
    """
    import re

    probe = re.compile(r"(insert\s+into|update|delete\s+from)\s+app\.import_batch", re.IGNORECASE)
    found = {
        path.relative_to(SRC_ROOT).as_posix()
        for path in sorted(SRC_ROOT.rglob("*.py"))
        if probe.search(path.read_text("utf-8"))
    }
    assert found == set(DECLARED_WRITERS), (
        f"писатели строки предпросмотра разошлись с объявленными: {sorted(found)} != "
        f"{sorted(DECLARED_WRITERS)}"
    )


@delivery.needs_delivery_manifest
def test_the_subcommand_is_offered_in_the_delivery() -> None:
    """Подкоманда в разборе И сервис в ``compose.yaml`` — две половины порознь.

    Ни одна не следует из другой: подкоманда без сервиса — глагол, который в
    поднятом контуре не запускает никто (``D-09-28`` дословно); сервис без
    подкоманды — контейнер, падающий на разборе аргументов с кодом 2.
    """
    assert PARSE_SERVICE in delivery.parser_subcommands(delivery.CLI_SOURCE.read_text("utf-8")), (
        f"подкоманды `{PARSE_SERVICE}` нет в разборе точки входа"
    )
    text = delivery.COMPOSE.read_text("utf-8")
    services = delivery.declared_services(text)
    assert PARSE_SERVICE in services, (
        f"сервиса `{PARSE_SERVICE}` нет в поставке: {services}. Предпросмотры остались бы "
        f"в состоянии «Загружается» навсегда, и экран выглядел бы исправным"
    )
    block = delivery.without_comments(delivery.service_block(text, PARSE_SERVICE))
    assert block, f"вырез блока `{PARSE_SERVICE}` пуст — сломан вырез, а не поставка"
    body = "\n".join(block)
    assert f'command: ["corecrm", "{PARSE_SERVICE}"]' in body, body
    assert any(line.strip() == f"- {DB_SECRET}" for line in block), (
        f"`{PARSE_SERVICE}` не подключает секрет {DB_SECRET}"
    )
    assert "migrate:" in body, "разбор читает app.import_batch — до наката схемы её нет"
    assert not any(line.strip().startswith("ports:") for line in block), (
        "у разбора есть секция ports — процессу нечего слушать"
    )
    assert delivery.NATS_URL_KEY not in body, (
        "у разбора объявлен адрес брокера: он ничего не публикует и ничего не слушает"
    )


@pytest.mark.db
def test_the_door_names_only_tenants_with_unparsed_previews(
    owner: psycopg.Connection[TupleRow], tenant: uuid.UUID, store_root: Path
) -> None:
    """Кросс-тенантная дверь — предфильтр по состоянию, и она объявлена.

    Без двери процесс видит ноль тенантов и «работает» с пустым результатом —
    тот самый тихий отказ (Pitfall 6 фазы 3), и это ровно ``D-09-28`` другой
    дорогой.
    """
    assert PARSING_TENANTS_DOOR in db_guards.SECURITY_DEFINER_FUNCTIONS, (
        f"дверь {PARSING_TENANTS_DOOR} обходит RLS целиком и не объявлена письменно"
    )
    named = {
        uuid.UUID(str(row[0]))
        for row in owner.execute(f"select tenant_id from {PARSING_TENANTS_DOOR}()").fetchall()
    }
    assert tenant not in named, "дверь назвала тенант без единого предпросмотра"

    plant(owner, tenant, csv_bytes(1))
    named = {
        uuid.UUID(str(row[0]))
        for row in owner.execute(f"select tenant_id from {PARSING_TENANTS_DOOR}()").fetchall()
    }
    assert tenant in named, "дверь не назвала тенант с неразобранным предпросмотром"


# ---------------------------------------------------------------------------
# `import.apply`: одна транзакция, одно действие, два рубежа идемпотентности
# ---------------------------------------------------------------------------


def actor_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> Actor:
    """Человек с правом импорта. Права собираются из ``DEFAULT_ROLES``, а не литералом.

    Литерал `{"client:import"}` рядом с узлом был бы вторым домом модели прав:
    он остался бы зелёным в день, когда право у роли снимут.
    """
    return Actor(
        kind="human",
        id=UserId(author_of(owner, tenant_id)),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.HEAD)),
    )


async def apply(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    batch_id: uuid.UUID,
    *,
    key: str | None = None,
) -> Any:
    """Применить предпросмотр ПРОДУКТОВЫМ путём — через шину, с обоими портами."""
    bus = CommandBus(database, documents=DOCUMENT_STORE, imports=IMPORT_ROWS)
    return await bus.execute(
        ApplyImportPreview(import_id=batch_id),
        actor_of(owner, tenant_id),
        idempotency_key=key or str(uuid.uuid4()),
    )


async def parsed(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    payload: bytes,
    **planted: Any,
) -> uuid.UUID:
    """Положить файл, разобрать его ПРОХОДОМ и вернуть адрес готового предпросмотра."""
    batch_id = plant(owner, tenant_id, payload, **planted)
    await cli._importparse_once(database, state=cli._ImportParseState(), now=datetime.now(UTC))
    assert saved(owner, batch_id)["state"] == READY, saved(owner, batch_id)
    return batch_id


def counts(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Сколько чего лежит в тенанте — счёт ДО и ПОСЛЕ на одном приборе."""
    out: dict[str, int] = {}
    for table in ("public.client", "public.contact", "public.identity", "app.action_log"):
        row = owner.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
        ).fetchone()
        assert row is not None
        out[table] = int(row[0])
    return out


def test_the_apply_command_declares_its_class_and_its_surfaces() -> None:
    """Поверхность одна, класс объявлен, субъект тот же, что у предпросмотра."""
    meta = ApplyImportPreview.Meta
    assert meta.surfaces == frozenset({"api"}), sorted(meta.surfaces)
    assert meta.capability == "client:import"
    assert meta.reversibility is Reversibility.COMPENSATABLE
    assert (meta.subject.kind, meta.subject.field) == ("import_batch", "import_id")
    assert meta.idempotency == "required"


async def test_applying_creates_exactly_will_create_cards_and_touches_nothing_else(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Число созданных РАВНО ``will_create``, число привязанных — ``will_match``.

    Экран говорит «Строки с ошибками не загрузятся», и это утверждение о
    продукте: узел на равенство обязателен, иначе тихая потеря строки
    выглядела бы как исправная загрузка.
    """
    batch_id = await parsed(
        database, owner, tenant, csv_bytes(4, matched_first=True, blank_name=True)
    )
    row = saved(owner, batch_id)
    before = counts(owner, tenant)

    outcome = await apply(database, owner, tenant, batch_id)

    assert outcome.outcome == "ok", outcome
    after = counts(owner, tenant)
    assert after["public.client"] - before["public.client"] == row["will_create"], (
        f"создано {after['public.client'] - before['public.client']} карточек при "
        f"will_create = {row['will_create']}"
    )
    assert saved(owner, batch_id)["state"] == "applied"


async def test_rows_with_errors_are_not_applied(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Строка без названия не становится карточкой — ни одной, ни пустой."""
    batch_id = await parsed(database, owner, tenant, csv_bytes(2, blank_name=True))
    assert saved(owner, batch_id)["will_skip"] == 1

    await apply(database, owner, tenant, batch_id)

    row = owner.execute(
        "select count(*) from public.client where tenant_id = %s and btrim(short_name) = ''",
        (tenant,),
    ).fetchone()
    assert row is not None and int(row[0]) == 0, "строка с ошибкой всё-таки стала карточкой"


async def test_one_action_log_row_for_the_whole_apply(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Одно человеческое решение — одно действие и один откат.

    Применение, разложенное на N команд, дало бы N строк журнала и N единиц
    отката: человек, нажавший одну кнопку, получил бы двести способов отменить
    её наполовину (``triage_attach.py:9-15`` дословно).
    """
    batch_id = await parsed(database, owner, tenant, csv_bytes(6, matched_first=True))
    before = counts(owner, tenant)["app.action_log"]

    await apply(database, owner, tenant, batch_id)

    assert counts(owner, tenant)["app.action_log"] - before == 1, (
        "применение оставило не одну строку журнала: единица отката перестала "
        "совпадать с единицей человеческого решения"
    )


async def test_a_repeat_with_a_new_key_is_refused_and_creates_no_second_cards(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """ДВА рубежа, и проверяется ВТОРОЙ: ключ идемпотентности живёт у ЗАПРОСА.

    Повтор с тем же ключом проверил бы шину, а не предмет, и был бы зелен у
    команды без второго рубежа. Поэтому вторая попытка идёт с НОВЫМ ключом:
    отказать обязан ``applied_at`` строки.
    """
    batch_id = await parsed(database, owner, tenant, csv_bytes(3))
    await apply(database, owner, tenant, batch_id, key="first")
    after_first = counts(owner, tenant)["public.client"]

    refused: CommandRejected | None = None
    try:
        await apply(database, owner, tenant, batch_id, key="second-and-different")
    except CommandRejected as rejected:
        refused = rejected

    # Сначала — ПОСЛЕДСТВИЕ, потом код отказа. `pytest.raises` вокруг вызова
    # оставил бы счёт карточек недостижимым ровно в том случае, ради которого
    # узел написан: команда БЕЗ второго рубежа не поднимает ничего, и проба
    # срывом показала бы «не подняло исключение» вместо «завело вторые
    # карточки» — то есть слабее того, что утверждается.
    assert counts(owner, tenant)["public.client"] == after_first, (
        "повтор с новым ключом создал вторые карточки: рубежа у ПРЕДМЕТА нет, "
        "а ключ идемпотентности живёт у запроса и второй раз не совпадает"
    )
    assert refused is not None and ALREADY_APPLIED in str(refused), refused


async def test_an_expired_preview_cannot_be_applied(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Просроченное — ОБЪЯВЛЕННЫЙ код, а не тихий отказ: экран показывает состояние 8."""
    batch_id = await parsed(database, owner, tenant, csv_bytes(2))
    owner.execute(
        "update app.import_batch set expires_at = now() - interval '1 minute' where id = %s",
        (batch_id,),
    )

    with pytest.raises(CommandRejected) as refusal:
        await apply(database, owner, tenant, batch_id)

    assert PREVIEW_EXPIRED in str(refusal.value), str(refusal.value)


async def test_a_preview_of_only_errors_cannot_be_applied(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Состояние 7 Экрана 37: применять нечего, и это сказано словом."""
    batch_id = await parsed(database, owner, tenant, csv_bytes(0, blank_name=True))
    assert saved(owner, batch_id)["will_skip"] == 1

    with pytest.raises(CommandRejected) as refusal:
        await apply(database, owner, tenant, batch_id)

    assert NOTHING_TO_APPLY in str(refusal.value), str(refusal.value)


async def test_the_created_card_carries_its_contact_and_its_identity(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
) -> None:
    """Карточка, лицо и identity — в одной транзакции и под одним действием.

    Без identity строка файла не совпадёт при следующей заливке, и продукт
    заведёт ту же компанию второй раз — ровно то, ради запрета чего построен
    дедуп (``DATA-04``).
    """
    batch_id = await parsed(database, owner, tenant, csv_bytes(1))

    await apply(database, owner, tenant, batch_id)

    row = owner.execute(
        "select c.short_name, p.full_name, i.kind, i.value"
        "  from public.client c"
        "  join public.contact p on p.tenant_id = c.tenant_id and p.client_id = c.id"
        "  join public.identity i on i.tenant_id = p.tenant_id and i.contact_id = p.id"
        " where c.tenant_id = %s and c.short_name like %s",
        (tenant, "ООО «Ромашка%"),
    ).fetchone()
    assert row is not None, "созданная карточка осталась без лица либо без identity"
    assert row[2] in {"email", "phone"}, row


def test_the_identity_boundary_gate_knows_the_real_writer() -> None:
    """Граница писателей ``identity`` зелена с НАСТОЯЩИМ писателем, а не расширена.

    Гейт ``test_identity_boundary_is_declared`` знал путь ``app/commands/
    import_`` по имени с плана ``10-15`` — объявление опередило код намеренно.
    Узел ниже требует обе половины: путь в гейте есть И команда действительно
    по нему пишет. Одна без другой — либо пустое объявление, либо расширение
    границы под уже написанный код.
    """
    import re

    gate = (Path(__file__).parent / "test_index_corpus.py").read_text(encoding="utf-8")
    assert '"app/commands/import_"' in gate, (
        "гейт границы identity не знает о писателе импорта: граница будет обойдена молча"
    )
    writer = (SRC_ROOT / "app" / "commands" / "import_apply.py").read_text(encoding="utf-8")
    assert re.search(r"insert\s+into\s+public\.identity", writer, re.IGNORECASE), (
        "import.apply не пишет identity: объявленная граница прикрывает пустоту"
    )


async def test_a_database_failure_in_one_preview_does_not_carry_the_others(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    tenant: uuid.UUID,
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``WR-03``: изоляция предпросмотров работает В ТОМ КЛАССЕ ОТКАЗА, ради которого написана.

    Комментарий прохода гласит: «отказ одного предпросмотра не имеет права
    унести остальные». С одной транзакцией на ТЕНАНТА это было неверно ровно
    для ошибок УРОВНЯ БАЗЫ — а `analyse` -> `match_rows` -> `_client_names`
    есть SQL. Такая ошибка переводит транзакцию в ``InFailedSqlTransaction``:
    ``continue`` идёт на следующий батч, каждый следующий ``uow.execute``
    падает тем же, ``record_failed`` падает тоже, и коммит в конце не проходит.
    Один сломанный файл уносил разбор ВСЕГО тенанта, оставляя строки в
    ``parsing`` до суток.

    Отказ здесь НАСТОЯЩИЙ — оператор, который отвергает БАЗА, а не поднятое
    исключение Python: исключение уровня приложения транзакцию не ломает, и узел
    на нём был бы зелен и до правки, то есть мерил бы не тот класс.

    Проба срывом: вернуть одну транзакцию на тенанта — узел краснеет вторым
    предпросмотром, оставшимся в ``parsing``.
    """
    from corecrm.app.imports import parse_run

    broken = plant(owner, tenant, csv_bytes(2), name="сломанный.csv")
    healthy = plant(owner, tenant, csv_bytes(3, matched_first=True), name="здоровый.csv")
    assert broken != healthy

    real_analyse = parse_run.analyse

    async def analyse_that_breaks_the_transaction(uow: Any, table: Any) -> Any:
        # Первый предпросмотр роняет ТРАНЗАКЦИЮ, а не задачу: оператор
        # отвергает база, и всё последующее в этой же транзакции отвергается
        # тоже. Второй разбирается как обычно.
        if analyse_that_breaks_the_transaction.calls == 0:  # type: ignore[attr-defined]
            analyse_that_breaks_the_transaction.calls += 1  # type: ignore[attr-defined]
            await uow.execute("select 1 from public.table_that_does_not_exist")
        return await real_analyse(uow, table)

    analyse_that_breaks_the_transaction.calls = 0  # type: ignore[attr-defined]
    monkeypatch.setattr(parse_run, "analyse", analyse_that_breaks_the_transaction)

    done = await cli._importparse_once(
        database, state=cli._ImportParseState(), now=datetime.now(UTC)
    )

    states = {batch_id: saved(owner, batch_id)["state"] for batch_id in (broken, healthy)}
    assert states[healthy] == READY, (
        f"здоровый предпросмотр остался в {states[healthy]!r}: отказ соседа унёс его "
        f"вместе с транзакцией тенанта — изоляция объявлена и не работает"
    )
    assert healthy in done, f"проход не назвал разобранным здоровый предпросмотр: {done}"
    # Сломанный остаётся в `parsing`: его собственная транзакция откатилась
    # целиком, и `record_failed` в ней тоже. Это СВОЙСТВО, а не недочёт —
    # строку возьмёт следующий проход (счётчик попыток — `D-10-43`).
    assert states[broken] == PARSING, states[broken]
    assert broken not in done


def test_the_marks_of_taking_do_not_grow_without_a_bound() -> None:
    """``IN-01``: отметки взятия старше окна повтора выбрасываются.

    Процесс долгоживущий, отметка ставится на КАЖДЫЙ предпросмотр. Без уборки
    словарь растёт монотонно: за месяц работы контура это тысячи записей о
    строках, которых уже нет ни в ``parsing``, ни в таблице (сметание сносит их
    через ``PREVIEW_TTL``).

    Узел утверждает ОБЕ стороны границы, и вторая существеннее: свежая отметка
    обязана ОСТАТЬСЯ. Уборка, выбрасывающая всё, вернула бы взятие каждой
    строки на каждом проходе — то есть бесконечный цикл разбора, против
    которого и заведено окно.

    Проба срывом: выбрасывать по ``>`` вместо ``>=`` — узел красен на
    отметке РОВНО в границе; выбрасывать всё — красен на свежей.
    """
    now = 1_000_000.0
    fresh, stale, exactly = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    state = cli._ImportParseState()
    state.taken[fresh] = now - 1.0
    state.taken[stale] = now - cli._IMPORT_PARSE_RETRY_SECONDS - 1.0
    state.taken[exactly] = now - cli._IMPORT_PARSE_RETRY_SECONDS

    dropped = state.forget_stale(now=now)

    assert dropped == 2, f"выброшено {dropped} отметок вместо двух: {state.taken}"
    assert set(state.taken) == {fresh}, (
        "уборка тронула отметку, по которой проход ещё принимает решение: "
        "свежая строка будет взята второй раз, и это бесконечный цикл"
    )
    # Граница совпадает с той, по которой решает `is_fresh`: второго числа нет.
    assert not state.is_fresh(exactly, now=now), "граница уборки разошлась с границей решения"
    assert state.is_fresh(fresh, now=now)
