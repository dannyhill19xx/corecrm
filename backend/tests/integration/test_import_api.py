"""Стейджинг файла импорта и команда предпросмотра: байты роутером, строка командой.

ГРАНИЦА РОУТЕРА — ПРЕДМЕТ ПЕРВОГО УЗЛА, А НЕ ПРЕДПОЛОЖЕНИЕ
-----------------------------------------------------------

``api/documents.py:1-21`` объявляет её дословно: «``POST /api/documents/staging``
**не пишет ни строки ленты, ни строки ``app.action_log``, ни единой доменной
записи**». Импорт повторяет и объявление, и рубеж — но объявление проверяется
ЧТЕНИЕМ шапки, а рубеж СЧЁТОМ строк журнала до и после. Ни одно из двух не
следует из другого: шапка без рубежа — обещание, рубеж без шапки — правило,
которое следующий читатель не увидит и допишет сюда доменную логику.

ПОТОЛОК — УЗЕЛ НА ЧИСЛО ПРОЧИТАННЫХ БАЙТОВ, А НЕ НА КОД ОТВЕТА
---------------------------------------------------------------

Код ``413`` вернёт и роутер, дочитавший двадцать мегабайт. Различает раннюю и
позднюю проверку ТОЛЬКО объём записи, и меряет его обёртка хранилища —
``test_document_intake.MeasuringStore``, переиспользованная целиком: вторая
такая обёртка была бы вторым прибором для одного утверждения.

ОПОЗНАНИЕ — ПОСЛЕ ПРИЁМА, И ЭТО ЗАМЕР, А НЕ НЕБРЕЖНОСТЬ
--------------------------------------------------------

``10-RESEARCH § 1.4, Ловушка 2`` и докстрока ``app/imports/formats.py``:
``xl/workbook.xml`` в файле на 50 000 строк лежит на смещении **6 584 727**, то
есть ЗА первым куском (``CHUNK_BYTES`` = 1 МиБ). Поэтому :func:`recognise`
читает центральный каталог zip, а роутер зовёт её ПОСЛЕ того, как файл дочитан.
Узел на это ставит книгу РЕАЛЬНОГО размера — за пределом первого МиБ, — а не
четыре байта сигнатуры: на маленьком файле зелены обе реализации.

ИСТЕЧЕНИЕ — СОСТОЯНИЕ, А НЕ ФИЛЬТР
-----------------------------------

``10-UI-SPEC``, состояние 8 Экрана 37: «Предпросмотр устарел» — экран, который
ГОВОРИТ, и экран, который просто пуст, разные продукты. Поэтому запрос чтения
ОТДАЁТ просроченную строку вместе с её сроком, и узел ниже требует именно
этого, а не отсутствия строки.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.file_store import FileDocumentStore
from corecrm.api import imports as imports_api
from corecrm.api.app import create_app
from corecrm.api.auth import reset_login_throttle
from corecrm.api.commands import ERROR_CODE_HEADER
from corecrm.api.documents import CHUNK_BYTES, TOO_LARGE_CODE, UNSUPPORTED_FORMAT_CODE
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.import_preview import CreateImportPreview
from corecrm.app.documents.storage import path_for
from corecrm.app.imports.formats import (
    ACCEPTED,
    CSV_MIME,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    WORKBOOK_MARKER,
    XLSX_MIME,
)
from corecrm.app.imports.sweep import PREVIEW_TTL
from corecrm.settings import get_settings
from tests.integration import test_auth, test_document_intake

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
MeasuringStore = test_document_intake.MeasuringStore
files_on_disk = test_document_intake.files_on_disk

pytestmark = [pytest.mark.slow, pytest.mark.db]

SRC_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"
ROUTER_SOURCE: Final[Path] = SRC_ROOT / "api" / "imports.py"

#: Куски шапки-границы, обязанные стоять в роутере ДОСЛОВНО. Не пересказ: то же
#: утверждение, тот же адрес аналога, та же причина двух шагов.
BOUNDARY_CLAIMS: Final[tuple[str, ...]] = (
    "app.action_log",
    "api/documents.py",
    "import.preview",
    "application/json",
)

#: Строк в книге, которой меряется опознание. Замер этого узла на этой машине:
#: 12 000 строк случайных значений дают ``xl/workbook.xml`` на смещении 901 933
#: (ВНУТРИ первого куска — узел был бы холостым), 20 000 строк — на 1 500 410,
#: то есть ЗА ним. Значения случайные намеренно: повторяющийся текст жмётся, и
#: на нём тот же счёт строк даёт вчетверо меньший архив.
WORKBOOK_ROWS: Final = 20_000


@pytest.fixture
def store_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "imports"
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
async def client(
    store_root: Path, app_role_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """ASGI-клиент к настоящему приложению со СВОИМ корнем хранилища."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    reset_login_throttle()
    application = create_app()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
            yield http
    get_settings.cache_clear()


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def a_csv(rows: int = 2) -> bytes:
    """Файл импорта с BOM — тем самым, который пишет выгрузка (решение 8)."""
    body = ["Клиент;Почта;Телефон"]
    body += [
        f"ООО «Ромашка {index}»;r{index}@example.test;+7495000{index:04d}" for index in range(rows)
    ]
    return ("﻿" + "\r\n".join(body) + "\r\n").encode("utf-8")


def a_workbook(rows: int = WORKBOOK_ROWS) -> bytes:
    """Книга РЕАЛЬНОГО размера: ``xl/workbook.xml`` за пределом первого куска."""
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Клиент", "Почта", "Телефон"])
    for _ in range(rows):
        sheet.append(
            [
                f"ООО «{uuid.uuid4().hex}»",
                f"{uuid.uuid4().hex}@example.test",
                uuid.uuid4().hex,
            ]
        )
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


async def stage(http: AsyncClient, name: str, payload: bytes) -> Any:
    """Положить байты в стейджинг ровно так, как это сделает браузер."""
    return await http.post(
        "/api/imports/staging",
        files={"file": (name, payload, "text/csv")},
        headers={"Origin": ORIGIN},
    )


def action_rows(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    row = owner.execute(
        "select count(*) from app.action_log where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Граница роутера: объявлена словом и держится счётом
# ---------------------------------------------------------------------------


def test_the_router_header_declares_the_boundary_with_the_address_of_its_analogue() -> None:
    """Шапка роутера объявляет границу — с адресом аналога и причиной двух шагов.

    Читается ПРОДУКТОВЫЙ файл, а не этот. Узел, проверяющий собственную прозу,
    зелен у роутера, который пишет домен.
    """
    header = ROUTER_SOURCE.read_text(encoding="utf-8").split('"""', 2)[1]
    missing = [claim for claim in BOUNDARY_CLAIMS if claim not in header]
    assert missing == [], (
        f"в шапке {ROUTER_SOURCE.name} нет утверждений {missing}: без них следующий "
        f"читатель либо сочтёт стейджинг вторым путём записи в домен, либо начнёт "
        f"дописывать сюда доменную логику"
    )


async def test_staging_writes_not_one_row_of_the_action_log(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Счёт строк журнала до и после: стейджинг — транспорт, и только транспорт."""
    await login(client, contour.admin)
    before = action_rows(owner, contour.tenant_id)

    response = await stage(client, "клиенты.csv", a_csv())

    assert response.status_code == 200, response.text
    assert action_rows(owner, contour.tenant_id) == before, (
        "стейджинг оставил строку в app.action_log: он стал вторым путём записи в домен"
    )


async def test_the_ceiling_stops_the_read_and_does_not_wait_for_the_whole_file(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Узел на ЧИСЛО прочитанных байтов: код 413 вернёт и роутер, дочитавший всё."""
    await login(client, contour.admin)
    spy = MeasuringStore(imports_api.IMPORT_STORE)
    monkeypatch.setattr(imports_api, "IMPORT_STORE", spy)

    response = await stage(client, "огромный.csv", b"a;b\n" + b"0" * (2 * MAX_IMPORT_BYTES))

    assert response.status_code == 413, response.text
    assert response.headers[ERROR_CODE_HEADER] == TOO_LARGE_CODE
    assert spy.written_bytes <= MAX_IMPORT_BYTES + CHUNK_BYTES, (
        f"до диска доехало {spy.written_bytes} байт при потолке {MAX_IMPORT_BYTES}: "
        f"потолок сверяется ПОСЛЕ приёма, то есть не защищает ни от чего"
    )


async def test_a_file_over_the_ceiling_leaves_nothing_on_disk(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """После отказа в хранилище нет ни временного файла, ни конечного."""
    await login(client, contour.admin)

    response = await stage(client, "огромный.csv", b"a;b\n" + b"0" * (2 * MAX_IMPORT_BYTES))

    assert response.status_code == 413, response.text
    assert files_on_disk(store_root) == [], "после отказа в хранилище остались файлы"


async def test_a_file_that_is_neither_csv_nor_xlsx_is_refused(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """Опознание по СОДЕРЖИМОМУ: заголовок мультипарта говорит ``text/csv``, а внутри нули."""
    await login(client, contour.admin)

    response = await stage(client, "клиенты.csv", bytes(64) + b"\x00\x01\x02")

    assert response.status_code == 415, response.text
    assert response.headers[ERROR_CODE_HEADER] == UNSUPPORTED_FORMAT_CODE
    assert set(response.json()) == {"detail"}, "тело отказа разошлось с поверхностью чтения"


async def test_a_workbook_beyond_the_first_chunk_is_recognised_as_xlsx(
    client: AsyncClient, contour: Contour
) -> None:
    """Книга РЕАЛЬНОГО размера опознаётся: каталог zip читается с конца, а не с головы.

    Узел на замер ``10-RESEARCH § 1.4``: у книги на 12 000 строк ``xl/workbook.xml``
    лежит за первым куском, и опознание по первому МиБ ответило бы «формат не
    принимается» на исправном файле.
    """
    await login(client, contour.admin)
    payload = a_workbook()
    offsets = {
        item.filename: item.header_offset
        for item in zipfile.ZipFile(io.BytesIO(payload)).infolist()
    }
    assert offsets[WORKBOOK_MARKER] > CHUNK_BYTES, (
        f"{WORKBOOK_MARKER} книги узла лежит на смещении {offsets[WORKBOOK_MARKER]}, "
        f"то есть ВНУТРИ первого куска ({CHUNK_BYTES}): узел зелен у обеих "
        f"реализаций опознания и потому ничего не проверяет"
    )

    response = await client.post(
        "/api/imports/staging",
        files={"file": ("клиенты.xlsx", payload, "application/octet-stream")},
        headers={"Origin": ORIGIN},
    )

    assert response.status_code == 200, response.text
    assert response.json()["mime"] == XLSX_MIME, response.json()


async def test_staging_answers_its_own_sha256(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """Хэш считается здесь заново: сверка ответа с самим собой ничего не доказывает.

    Байты лежат по пути от ТЕНАНТА СЕССИИ и хэша (план ``12.1-07``): тот же порт и
    то же правило адреса, что у документа.
    """
    await login(client, contour.admin)
    payload = a_csv()

    body = (await stage(client, "клиенты.csv", payload)).json()

    assert body["content_hash"] == hashlib.sha256(payload).hexdigest()
    assert body["size_bytes"] == len(payload)
    assert body["mime"] == CSV_MIME
    assert body["filename"] == "клиенты.csv"
    landed = store_root / path_for(contour.tenant_id, body["content_hash"])
    assert landed.read_bytes() == payload, "файл импорта лёг не в каталог контура сессии"


# ---------------------------------------------------------------------------
# Четыре числа и список форматов — С СЕРВЕРА
# ---------------------------------------------------------------------------


async def test_limits_carry_four_answers_from_the_server(
    client: AsyncClient, contour: Contour
) -> None:
    """Потолок байтов, потолок строк, срок и список форматов — все четыре ручкой."""
    await login(client, contour.admin)

    body = (await client.get("/api/imports/limits")).json()

    assert body["max_bytes"] == MAX_IMPORT_BYTES
    assert body["max_rows"] == MAX_IMPORT_ROWS
    assert body["preview_ttl_hours"] == int(PREVIEW_TTL.total_seconds() // 3600)
    assert [item["label"] for item in body["accepted_formats"]] == [
        item.label for item in ACCEPTED
    ], "список форматов разошёлся с каталогом сервера"


async def test_limits_are_refused_to_the_one_who_cannot_import(
    client: AsyncClient, contour: Contour
) -> None:
    """Ручка отвечает на вопрос «что я могу загрузить»; тому, кто не может, отвечать нечего."""
    await login(client, contour.manager)

    assert (await client.get("/api/imports/limits")).status_code == 403


# ---------------------------------------------------------------------------
# Команда предпросмотра: доменная строка — ею, и только ею
# ---------------------------------------------------------------------------


def test_the_preview_command_declares_its_surfaces_and_its_class() -> None:
    """Поверхность одна, класс объявлен, субъект назван, ключ идемпотентности обязателен."""
    meta = CreateImportPreview.Meta
    assert meta.surfaces == frozenset({"api"}), sorted(meta.surfaces)
    assert meta.capability == "client:import"
    assert meta.reversibility is Reversibility.COMPENSATABLE
    assert (meta.subject.kind, meta.subject.field) == ("import_batch", "import_id")
    assert meta.idempotency == "required"


async def test_the_preview_command_creates_the_row_in_parsing_with_a_deadline(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка появляется командой, в состоянии ``parsing`` и со сроком с сервера."""
    await login(client, contour.admin)
    staged = (await stage(client, "клиенты.csv", a_csv())).json()
    import_id = uuid.uuid4()

    response = await client.post(
        "/api/commands/import.preview",
        json={
            "import_id": str(import_id),
            "content_hash": staged["content_hash"],
            "file_name": "клиенты.csv",
            "file_size_bytes": staged["size_bytes"],
            "file_format": staged["mime"],
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )

    assert response.status_code == 200, response.text
    row = owner.execute(
        "select state, expires_at, row_count, created_by from app.import_batch where id = %s",
        (import_id,),
    ).fetchone()
    assert row is not None, "команда не создала строки предпросмотра"
    assert row[0] == "parsing", row
    assert row[1] > datetime.now(UTC), "срок предпросмотра уже истёк в момент создания"
    assert row[1] <= datetime.now(UTC) + PREVIEW_TTL, "срок разошёлся с константой сервера"
    assert row[3] == contour.admin.user_id, "автором записан не тот, кто загрузил"


async def test_the_preview_command_refuses_bytes_that_were_never_staged(
    client: AsyncClient, contour: Contour
) -> None:
    """Команда, сославшаяся на несуществующие байты, строки не создаёт."""
    await login(client, contour.admin)

    response = await client.post(
        "/api/commands/import.preview",
        json={
            "import_id": str(uuid.uuid4()),
            "content_hash": "0" * 64,
            "file_name": "клиенты.csv",
            "file_size_bytes": 10,
            "file_format": CSV_MIME,
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )

    assert response.status_code == 400, response.text


async def test_the_preview_command_refuses_bytes_staged_by_another_contour(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """Байты того же хэша у СОСЕДНЕГО контура — для команды их нет (T-12.1-07-02)."""
    await login(client, contour.admin)
    payload = a_csv()
    content_hash = hashlib.sha256(payload).hexdigest()
    neighbour = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
    store = FileDocumentStore(store_root)
    with store.staging() as temp_path:
        temp_path.write_bytes(payload)
        store.put(neighbour, temp_path, content_hash)

    response = await client.post(
        "/api/commands/import.preview",
        json={
            "import_id": str(uuid.uuid4()),
            "content_hash": content_hash,
            "file_name": "клиенты.csv",
            "file_size_bytes": len(payload),
            "file_format": CSV_MIME,
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )

    assert response.status_code == 400, response.text


async def test_an_expired_preview_is_read_and_carries_its_deadline(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Просроченная строка ЧИТАЕТСЯ и несёт ``expires_at`` в прошлом.

    Запрос, молча прячущий просроченное, делает состояние 8 Экрана 37
    недостижимым: экран, который ГОВОРИТ «предпросмотр устарел», и экран,
    который просто пуст, — разные продукты.
    """
    await login(client, contour.admin)
    staged = (await stage(client, "клиенты.csv", a_csv())).json()
    import_id = uuid.uuid4()
    await client.post(
        "/api/commands/import.preview",
        json={
            "import_id": str(import_id),
            "content_hash": staged["content_hash"],
            "file_name": "клиенты.csv",
            "file_size_bytes": staged["size_bytes"],
            "file_format": staged["mime"],
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )
    stale = datetime.now(UTC) - timedelta(hours=1)
    owner.execute("update app.import_batch set expires_at = %s where id = %s", (stale, import_id))

    response = await client.get(f"/api/imports/{import_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert datetime.fromisoformat(body["expires_at"]) < datetime.now(UTC), body
    assert body["state"] == "parsing", body
    assert body["file"]["format"] == "CSV", body


async def test_a_preview_of_another_tenant_is_not_found(
    client: AsyncClient, contour: Contour
) -> None:
    """Несуществующий и чужой предпросмотр отвечают одинаково — RLS отсекает до ``where``."""
    await login(client, contour.admin)

    assert (await client.get(f"/api/imports/{uuid.uuid4()}")).status_code == 404


# ---------------------------------------------------------------------------
# CR-03: мешок совпадений сопоставлен по ТЕНАНТУ, а отвечает по ВИДИМОСТИ
# ---------------------------------------------------------------------------

#: Карточек в мешке совпадений и сколько из них видно узкому актору.
#: Числа СТРОГО разные: на контуре, где видно всё, рубеж зелен и без рубежа.
MATCHED_CARDS: Final = 4
SEEN_BY_THE_HEAD: Final = 1


def a_card_of(
    owner: psycopg.Connection[TupleRow], contour: Contour, responsible: uuid.UUID, name: str
) -> uuid.UUID:
    """Карточка с названным ответственным: видимость даёт ДЕРЕВО, а не роль."""
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, "ООО «" + name + "»", name, responsible),
    )
    return client_id


def make_the_manager_a_head(owner: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Менеджер получает роль ``head``: право ``client:import`` выдано ей и ``admin``.

    Дерево подчинения НЕ трогается — он остаётся под администратором, то есть
    видит своё поддерево и не видит карточек начальника. Ровно тот ``head``
    одного подразделения, которым описан ``CR-03``.
    """
    owner.execute(
        "update app.app_user set role_id ="
        " (select id from app.role where tenant_id = %s and code = 'head')"
        " where id = %s",
        (contour.tenant_id, contour.manager.user_id),
    )


def a_preview_with_matches(
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    matched: list[dict[str, Any]],
) -> uuid.UUID:
    """Строка предпросмотра в ``ready`` с ГОТОВЫМ мешком совпадений.

    Мешок кладётся прямо, а не собирается проходом ``importparse``, и это
    решение: предмет узла — что делает с мешком ЧТЕНИЕ, а не как мешок
    складывается. Тенантная видимость сопоставителя — данность этой находки:
    она объявлена в докстроке ``analyse`` и измерена планом ``10-15``; прогон
    разбора здесь удлинил бы узел, не добавив ни одного утверждения.
    """
    batch_id = uuid.uuid4()
    owner.execute(
        "insert into app.import_batch"
        " (id, tenant_id, created_by, file_name, file_size_bytes, file_format,"
        "  content_hash, expires_at, state, row_count, will_create, will_match,"
        "  will_skip, matched, errors)"
        " values (%s, %s, %s, %s, %s, %s, %s, now() + interval '24 hours',"
        "         'ready', %s, 0, %s, 0, %s::jsonb, '[]'::jsonb)",
        (
            batch_id,
            contour.tenant_id,
            contour.admin.user_id,
            "клиенты.csv",
            128,
            CSV_MIME,
            "a" * 64,
            len(matched),
            len(matched),
            json.dumps(matched, ensure_ascii=False),
        ),
    )
    return batch_id


def a_matched_bag(cards: list[uuid.UUID], names: dict[uuid.UUID, str]) -> list[dict[str, Any]]:
    """Мешок совпадений в той форме, которую кладёт ``parse_run.analyse``."""
    return [
        {
            "row": index + 1,
            "client_id": str(card),
            "client_name": names[card],
            "identity_kind": "email",
            "identity_value": "probe" + str(index) + "@example.test",
        }
        for index, card in enumerate(cards)
    ]


async def test_the_preview_names_only_the_cards_the_asker_can_see(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``CR-03``: четыре совпадения в мешке, названа одна — счёт по ОТВЕТУ.

    Сопоставление ходит видимостью на ВЕСЬ тенант намеренно (совпадение,
    невидимое загрузившему, — всё равно совпадение, иначе импорт заведёт вторую
    карточку той же компании). Но мешок отдавался наружу КАК ЕСТЬ, вместе с
    ``client_id`` и ``client_name``, а право ``client:import`` выдано ``admin``
    **и** ``head``. То есть ``head`` одного подразделения, загрузив CSV из одной
    колонки «Почта» с перебором адресов, получал подтверждение существования
    карточки чужого подразделения и её ИМЯ — оракул, живущий 24 часа и
    перечитываемый сколько угодно раз.

    Узел считает строки ОТВЕТА, а не результат запроса, и утверждает три вещи:

    1. строк по-прежнему ЧЕТЫРЕ — ``will_match`` не соврал: число отвечает на
       вопрос «сколько строк файла НЕ заведёт новую карточку», и ответ на него
       от спрашивающего не зависит;
    2. названа РОВНО ОДНА — та, что видна;
    3. ни имени, ни адреса трёх остальных в теле ответа НЕТ — проверяется по
       сырым байтам, а не по разобранной модели.

    Проба срывом: снять сверку с видимостью в ``queries/imports.preview`` —
    узел краснеет числом названных (4 вместо 1) и подстрокой имени в байтах.
    """
    make_the_manager_a_head(owner, contour)
    mine = a_card_of(owner, contour, contour.manager.user_id, "Моя")
    theirs = [
        a_card_of(owner, contour, contour.admin.user_id, "Чужая " + str(index))
        for index in range(MATCHED_CARDS - SEEN_BY_THE_HEAD)
    ]
    names = {mine: "Моя"}
    names.update({card: "Чужая " + str(index) for index, card in enumerate(theirs)})
    import_id = a_preview_with_matches(owner, contour, a_matched_bag([mine, *theirs], names))

    await login(client, contour.manager)
    narrow = await client.get("/api/imports/" + str(import_id))
    assert narrow.status_code == 200, narrow.text
    body = narrow.json()

    assert len(body["matched"]) == MATCHED_CARDS, (
        "строка совпадения исчезла вместе с именем: список разошёлся с will_match, "
        "и предпросмотр обещал бы завести карточки, которых не заведёт"
    )
    assert body["will_match"] == MATCHED_CARDS, body["will_match"]
    named = [row for row in body["matched"] if row["client_id"] is not None]
    assert len(named) == SEEN_BY_THE_HEAD, (
        f"названо {len(named)} карточек из {MATCHED_CARDS} при видимости в одну: "
        f"предпросмотр остаётся оракулом существования чужих карточек"
    )
    assert named[0]["client_id"] == str(mine)
    assert named[0]["client_name"] == "Моя"
    assert all(row["client_name"] is None for row in body["matched"] if row["client_id"] is None)
    # Причина совпадения печатается ВСЕГДА: значение приехало из файла, который
    # загрузил сам спрашивающий, — прятать от него его собственную строку не от кого.
    assert all(row["identity_label"] for row in body["matched"])

    raw = narrow.content.decode("utf-8")
    for card in theirs:
        assert str(card) not in raw, f"адрес невидимой карточки {card} в байтах ответа"
        assert names[card] not in raw, f"имя невидимой карточки {names[card]} в байтах ответа"


async def test_the_same_preview_under_the_wide_actor_names_every_card(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Вторая половина рубежа: администратору названы ВСЕ четыре.

    Без неё узел выше зелен и у сервера, который стирает имена ВСЕГДА, — то есть
    проверял бы не рубеж видимости, а отсутствие поля.
    """
    mine = a_card_of(owner, contour, contour.manager.user_id, "Моя")
    theirs = [
        a_card_of(owner, contour, contour.admin.user_id, "Чужая " + str(index))
        for index in range(MATCHED_CARDS - SEEN_BY_THE_HEAD)
    ]
    names = {mine: "Моя"}
    names.update({card: "Чужая " + str(index) for index, card in enumerate(theirs)})
    import_id = a_preview_with_matches(owner, contour, a_matched_bag([mine, *theirs], names))

    await login(client, contour.admin)
    wide = await client.get("/api/imports/" + str(import_id))
    assert wide.status_code == 200, wide.text
    named = [row for row in wide.json()["matched"] if row["client_id"] is not None]
    assert len(named) == MATCHED_CARDS, (
        f"администратору названо {len(named)} карточек из {MATCHED_CARDS}: имена стираются "
        f"всем подряд, и соседний узел проверяет не рубеж"
    )
