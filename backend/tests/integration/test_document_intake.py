"""Приём документа: байты потоком, рубежи с одним домом, повтор ГОВОРИТ.

Полоса про ОДИН путь и три его рубежа, и каждый проверяется отдельно, потому
что из другого не выводится:

* **потолок** сверяется ДО того, как файл дочитан, и после отказа в хранилище
  не остаётся ни временного файла, ни конечного (T-08-03-03);
* **формат** определяется по СИГНАТУРЕ содержимого, а не по заголовку браузера
  (T-08-03-04): текстовый файл, переименованный в ``.pdf``, отвергается здесь,
  а не ломается в разборе через план;
* **повтор** не создаёт второй записи и ГОВОРИТ датой первой загрузки (D-09):
  тихое отсутствие дубля неотличимо от тихой потери файла.

**Файлы берутся из ЗОЛОТОГО НАБОРА**, а не собираются здесь минимальным
валидным PDF. Довод — D-03: документ золотого набора обязан проезжать
ПРОДУКТОВОЙ цепочкой приёма, и узел, работающий на выдуманных четырёх байтах,
остался бы зелёным на цепочке, которая настоящий договор не принимает.
"""

from __future__ import annotations

import ast
import hashlib
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Final

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.file_store import FileDocumentStore
from corecrm.api import documents as documents_api
from corecrm.api.app import create_app
from corecrm.api.auth import reset_login_throttle
from corecrm.api.commands import (
    ALREADY_ATTACHED_CODE,
    ATTACHED_AT_HEADER,
    ATTACHED_EVENT_HEADER,
    ERROR_CODE_HEADER,
)
from corecrm.api.documents import CHUNK_BYTES, TOO_LARGE_CODE, UNSUPPORTED_FORMAT_CODE
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.document_attach import AttachDocument
from corecrm.app.documents.formats import ACCEPTED, PDF_MIME
from corecrm.app.documents.intake import document_id, document_interaction_id
from corecrm.app.documents.storage import MAX_UPLOAD_BYTES, DocumentStore, path_for
from corecrm.domain.records import RecordClass
from corecrm.settings import get_settings
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Золотой набор плана ``08-01``: 54 страницы шести классов трудности.
GOLDEN: Final[Path] = Path(__file__).resolve().parents[1] / "eval" / "golden_pages" / "files"

#: Файл, на котором меряется приём. Класс ``two_columns`` — PDF с текстовым
#: слоем, у которого ``text_coverage`` 0.9995 и ``reading_order`` 1.0000
#: (``parse_measurement.toml``), то есть формат, который ``ACCEPTED`` и
#: обещает. Брать скан здесь было бы нечестно в обе стороны: он в ``ACCEPTED``
#: тоже входит форматом, но его класс отложен по числу.
GOLDEN_PDF: Final[Path] = GOLDEN / "contract-two-columns-01.pdf"

#: Начало настоящего PDF. Нужно там, где предмет узла — РАЗМЕР, а не
#: содержимое: файл обязан пройти опознание формата, чтобы упереться именно в
#: потолок, а не в сигнатуру.
PDF_HEAD: Final[bytes] = b"%PDF-1.7" + bytes([10])


@pytest.fixture
def store_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Корень хранилища — свой на узел, и он же наблюдаемый.

    Ставится ПЕРЕМЕННОЙ ОКРУЖЕНИЯ, а не подменой объекта: так проверяется
    ровно тот путь, которым корень приезжает в поставке, и заодно снимается
    вопрос «а прочитает ли процесс настройку».
    """
    root = tmp_path / "documents"
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
async def client(
    store_root: Path, app_role_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """ASGI-клиент к настоящему приложению — с СВОИМ корнем хранилища.

    Форма ``test_auth.client`` повторена, а не переиспользована, ровно по одной
    причине: та фикстура чистит кэш настроек ВНУТРИ себя, и корень, поставленный
    после неё, процесс уже не прочитал бы. Зависимость от ``store_root``
    задаёт порядок, а копия тела делает этот порядок видимым.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    reset_login_throttle()
    application = create_app()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
            yield http
    get_settings.cache_clear()


class MeasuringStore:
    """Хранилище-обёртка, которая помнит, СКОЛЬКО байтов доехало до диска.

    Существует ради одного утверждения, которое иначе недоказуемо: «потолок
    проверяется ДО того, как файл дочитан». Снаружи ранняя и поздняя проверка
    неразличимы — обе отвечают 413 и обе не оставляют файла, потому что
    временный убирает контекст стейджинга. Различает их только объём записи:
    ранняя обрывает чтение на первом куске за потолком, поздняя пишет файл
    целиком, каким бы он ни был.
    """

    def __init__(self, inner: DocumentStore) -> None:
        self._inner = inner
        self.written_bytes = 0

    @property
    def staging_dir(self) -> Path:
        return self._inner.staging_dir

    @contextmanager
    def staging(self) -> Any:
        with self._inner.staging() as path:
            try:
                yield path
            finally:
                # ДО уборки внутреннего контекста: он сработает следующим.
                if path.exists():
                    self.written_bytes = path.stat().st_size

    def put(self, tenant_id: uuid.UUID, temp_path: Path, content_hash: str) -> None:
        self.written_bytes = temp_path.stat().st_size
        self._inner.put(tenant_id, temp_path, content_hash)

    def open(self, tenant_id: uuid.UUID, content_hash: str) -> BinaryIO:
        return self._inner.open(tenant_id, content_hash)

    def exists(self, tenant_id: uuid.UUID, content_hash: str) -> bool:
        return self._inner.exists(tenant_id, content_hash)

    def remove(self, tenant_id: uuid.UUID, content_hash: str) -> bool:
        return self._inner.remove(tenant_id, content_hash)

    def remove_tenant(self, tenant_id: uuid.UUID) -> int:
        return self._inner.remove_tenant(tenant_id)


def files_on_disk(root: Path) -> list[Path]:
    """Всё, что лежит в хранилище — включая недописанное в стейджинге."""
    return sorted(path for path in root.rglob("*") if path.is_file()) if root.exists() else []


async def stage(http: AsyncClient, name: str, payload: bytes) -> Any:
    """Положить байты в стейджинг ровно так, как это сделает браузер."""
    return await http.post(
        "/api/documents/staging",
        files={"file": (name, payload, "application/pdf")},
        headers={"Origin": ORIGIN},
    )


# ---------------------------------------------------------------------------
# Стейджинг: хэш, потолок, формат
# ---------------------------------------------------------------------------


async def test_a_pdf_of_the_golden_set_is_staged_and_answers_its_own_sha256(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """Ответ несёт ``sha256``, посчитанный НЕЗАВИСИМО, и байты лежат по пути от него.

    Хэш считается здесь заново, а не берётся из ответа и не сверяется сам с
    собой: сверка ответа с ответом зелена и у реализации, которая считает хэш от
    чего угодно. Путь — от ТЕНАНТА СЕССИИ и хэша (план ``12.1-07``, ``D-09-20``):
    в хранилище нет ни одного файла вне каталога загрузившего контура.
    """
    await login(client, contour.admin)
    payload = GOLDEN_PDF.read_bytes()
    expected = hashlib.sha256(payload).hexdigest()

    response = await stage(client, "contract.pdf", payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["content_hash"] == expected
    assert body["size_bytes"] == len(payload)
    assert body["filename"] == "contract.pdf"
    assert body["mime"] == PDF_MIME
    assert (store_root / path_for(contour.tenant_id, expected)).read_bytes() == payload
    outside = [
        path
        for path in files_on_disk(store_root)
        if not path.is_relative_to(store_root / str(contour.tenant_id))
    ]
    assert outside == [], f"байты легли вне каталога контура сессии: {outside}"


async def test_a_file_over_the_ceiling_is_refused_and_leaves_nothing_on_disk(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """413 с кодом в заголовке, и в хранилище НИ ОДНОГО файла.

    Второе утверждение — не украшение: потолок, проверенный после записи, точно
    так же отвечает 413 и при этом уже занял диск. Обход каталога различает эти
    две реализации, а код ответа — нет.
    """
    await login(client, contour.admin)
    oversized = PDF_HEAD + b"0" * (4 * MAX_UPLOAD_BYTES)
    response = await stage(client, "huge.pdf", oversized)

    assert response.status_code == 413, response.text
    assert response.headers[ERROR_CODE_HEADER] == TOO_LARGE_CODE
    assert set(response.json()) == {"detail"}, "тело отказа разошлось с поверхностью чтения"
    assert files_on_disk(store_root) == [], "после отказа в хранилище остались файлы"


async def test_the_ceiling_stops_the_read_and_does_not_wait_for_the_whole_file(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-08-03-03: файл вчетверо больше потолка занимает диск НА ПОТОЛОК, а не на себя.

    Узел про МОМЕНТ проверки, а не про её исход. Исход у ранней и поздней
    проверки один: 413, код в заголовке, пустое хранилище. Разница — в том,
    сколько байтов успело доехать: ранняя обрывает чтение на первом куске за
    потолком, поздняя принимает файл целиком и лишь потом отказывает, то есть
    «загрузка как способ занять диск» работает при ней ровно так же, как без
    потолка вовсе.
    """
    await login(client, contour.admin)
    spy = MeasuringStore(documents_api.DOCUMENT_STORE)
    monkeypatch.setattr(documents_api, "DOCUMENT_STORE", spy)
    oversized = PDF_HEAD + b"0" * (4 * MAX_UPLOAD_BYTES)

    response = await stage(client, "huge.pdf", oversized)

    assert response.status_code == 413, response.text
    assert spy.written_bytes <= MAX_UPLOAD_BYTES + CHUNK_BYTES, (
        f"до диска доехало {spy.written_bytes} байт при потолке {MAX_UPLOAD_BYTES}: "
        f"чтение не оборвалось на превышении, то есть потолок сверяется ПОСЛЕ"
    )


async def test_a_text_file_renamed_to_pdf_is_refused_by_its_signature(
    client: AsyncClient, contour: Contour, store_root: Path
) -> None:
    """T-08-03-04: формат опознаётся по содержимому, а не по имени и не по заголовку.

    Запрос уходит с ``Content-Type: application/pdf`` — ровно так его отправит
    браузер, прочитавший расширение. Реализация, верящая заголовку, здесь
    зелена, и обнаружится это на разборе, то есть планом позже.
    """
    await login(client, contour.admin)

    response = await stage(client, "contract.pdf", "это просто текст, а не договор".encode())

    assert response.status_code == 415, response.text
    assert response.headers[ERROR_CODE_HEADER] == UNSUPPORTED_FORMAT_CODE
    assert files_on_disk(store_root) == []


async def test_a_docx_is_refused_because_the_measurement_said_so(
    client: AsyncClient, contour: Contour
) -> None:
    """DOCX узнаётся по сигнатуре и всё равно НЕ принимается (D-13).

    Различие несущее: формат отвергнут ИЗМЕРЕННЫМ (``docx_meets_d13 = false``),
    а не неопознанным. Узел на неопознанном мусоре был бы зелен и у поверхности,
    которая просто не умеет читать zip.
    """
    await login(client, contour.admin)
    docx = (GOLDEN / "contract-table-docx-01.docx").read_bytes()

    response = await stage(client, "contract.docx", docx)

    assert response.status_code == 415, response.text
    assert response.headers[ERROR_CODE_HEADER] == UNSUPPORTED_FORMAT_CODE


async def test_the_limits_handle_is_the_only_home_of_the_ceiling(
    client: AsyncClient, contour: Contour
) -> None:
    """``max_bytes`` приезжает С СЕРВЕРА и равен единственному объявлению (P8-28).

    Вторая половина — состав форматов: он тоже приезжает с сервера, потому что
    решает его ЗАМЕР, а не интерфейс.
    """
    await login(client, contour.admin)

    response = await client.get("/api/documents/limits")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["max_bytes"] == MAX_UPLOAD_BYTES
    assert [item["mime"] for item in body["accepted"]] == [item.mime for item in ACCEPTED]
    assert all(item["label"] and item["extension"] for item in body["accepted"])


def test_the_frontend_carries_no_copy_of_the_ceiling() -> None:
    """Во фронтенде числа-зеркала нет: ни в байтах, ни в мегабайтах.

    Ищется ИМЕННО литерал потолка во всех трёх его написаниях. Копия числа —
    это второй потолок: разойдясь с первым, он даст форму, которая не пускает
    файл, принимаемый сервером, и жалобу «загрузка не работает» без способа
    отличить одно от другого.
    """
    frontend = Path(__file__).resolve().parents[3] / "frontend" / "src"
    needles = (str(MAX_UPLOAD_BYTES), "20 * 1024 * 1024", "20971520")
    offenders = [
        f"{path.relative_to(frontend)}: {needle}"
        for path in frontend.rglob("*.ts*")
        for needle in needles
        if needle in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], offenders


# ---------------------------------------------------------------------------
# Команда: доменная запись, повтор ГОВОРИТ, граница вложений
# ---------------------------------------------------------------------------


async def attach(http: AsyncClient, staged: dict[str, Any], client_id: uuid.UUID) -> Any:
    """Позвать команду ровно так, как её позовёт Экран 27 (план 08-07)."""
    return await http.post(
        "/api/commands/document.attach",
        json={
            "client_id": str(client_id),
            "content_hash": staged["content_hash"],
            "filename": staged["filename"],
            "mime": staged["mime"],
            "size_bytes": staged["size_bytes"],
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid.uuid4())},
    )


def rows_of(conn: psycopg.Connection[TupleRow], sql: str, *params: Any) -> list[tuple[Any, ...]]:
    """Смотреть в базу ВЛАДЕЛЬЦЕМ: тест наблюдает, а не участвует."""
    return [tuple(row) for row in conn.execute(sql, params)]


async def test_a_document_becomes_one_row_in_the_same_feed_as_letters_and_chats(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Критерий 1: файл доезжает до ленты — одной строкой, с актором ЧЕЛОВЕК.

    Утверждается ТРИ строки в трёх домах (D-10): документ, взаимодействие и
    запись ленты. Узел на одной из них был бы зелен и у цепочки, которая
    положила документ и не показала его, — а это ровно тот исход, который
    человек читает как «загрузка не работает».

    ``actor_kind`` проверяется ЗНАЧЕНИЕМ в базе, а не наличием строки: файл
    загрузил человек командой через шину, и этим документ отличается от письма
    и сессии канала, где актор ``system`` (``08-UI-SPEC:289``).
    """
    await login(client, domain.admin)
    client_id = seed_client(owner, domain)
    staged = (await stage(client, "Договор №14.pdf", GOLDEN_PDF.read_bytes())).json()

    response = await attach(client, staged, client_id)

    assert response.status_code == 200, response.text
    documents = rows_of(
        owner,
        "select content_hash, filename, size_bytes, parse_state, pipeline_version"
        "  from app.document where tenant_id = %s",
        domain.tenant_id,
    )
    assert len(documents) == 1, documents
    assert documents[0][0].strip() == staged["content_hash"]
    assert documents[0][1] == "Договор №14.pdf"
    assert documents[0][3] == "parsing", "состояние разбора обязано говорить, что разбора не было"
    assert documents[0][4] is None, "версия конвейера известна только разбору (план 08-04)"

    interactions = rows_of(
        owner,
        "select channel, external_id, direction from public.interaction where tenant_id = %s",
        domain.tenant_id,
    )
    assert interactions == [("document", staged["content_hash"], "internal")], interactions

    feed = rows_of(
        owner,
        "select title, actor_kind, source_kind, tool from public.history_event"
        " where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert len(feed) == 1, feed
    title, actor_kind, source_kind, tool = feed[0]
    assert title == "Договор №14.pdf", "заголовок записи — имя файла, как загрузили (P8-25)"
    assert actor_kind == "human", f"актор строки ленты {actor_kind!r}, а файл принёс человек"
    assert source_kind == "interaction"
    assert tool == "document.attach"


async def test_the_second_upload_of_the_same_file_speaks_the_date_of_the_first(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """D-09: повтор НЕ создаёт второй строки и ГОВОРИТ об этом.

    Обе половины обязательны, и вторая — предмет этого узла. Тихое отсутствие
    дубля неотличимо от тихой потери файла: человек нажал «Загрузить», не увидел
    ошибки и не увидел новой записи — и у него нет способа узнать, какая из двух
    вещей случилась.
    """
    await login(client, domain.admin)
    client_id = seed_client(owner, domain)
    staged = (await stage(client, "Договор №14.pdf", GOLDEN_PDF.read_bytes())).json()
    first = await attach(client, staged, client_id)
    assert first.status_code == 200, first.text

    second = await attach(client, staged, client_id)

    assert second.status_code == 409, second.text
    assert second.headers[ERROR_CODE_HEADER] == ALREADY_ATTACHED_CODE
    assert set(second.json()) == {"detail"}, "тело отказа разошлось с поверхностью чтения"

    stored = rows_of(
        owner, "select created_at from app.document where tenant_id = %s", domain.tenant_id
    )
    assert len(stored) == 1, "повтор создал вторую строку документа"
    assert second.headers[ATTACHED_AT_HEADER] == stored[0][0].isoformat(), (
        "ответ назвал не ту дату первой загрузки"
    )
    assert stored[0][0].strftime("%d.%m.%Y") in second.json()["detail"], (
        "тело отказа не несёт даты первой загрузки — повтор молчит"
    )

    # И повтор ВЕДЁТ в существующую запись, а не только сообщает о ней (Экран 27,
    # состояние 6): адрес строки ленты приезжает заголовком, и это ровно тот
    # ``?event=``, которым лента открывается окном вокруг цели. Без него действие
    # «Показать документ» было бы кнопкой в никуда — то есть тихой заглушкой.
    event_rows = rows_of(
        owner,
        "select id from public.history_event where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert second.headers[ATTACHED_EVENT_HEADER] == str(event_rows[0][0]), (
        "ответ повтора не назвал адреса строки ленты первой загрузки"
    )

    feed_rows = rows_of(
        owner,
        "select count(*) from public.history_event where tenant_id = %s and client_id = %s",
        domain.tenant_id,
        client_id,
    )
    assert feed_rows[0][0] == 1, "повтор дописал вторую строку ленты"
    interactions = rows_of(
        owner,
        "select count(*) from public.interaction where tenant_id = %s",
        domain.tenant_id,
    )
    assert interactions[0][0] == 1, "повтор завёл второе взаимодействие"


async def test_a_command_pointing_at_bytes_that_are_not_in_the_store_is_refused(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Команда, сославшаяся на несуществующие байты, не создаёт записи.

    Без этой проверки запись истории появилась бы у документа, которого нет, и
    обнаружилось бы это на первом открытии Экрана 29 — то есть планом позже и не
    у того, кто внёс дефект.
    """
    await login(client, domain.admin)
    client_id = seed_client(owner, domain)

    response = await attach(
        client,
        {
            "content_hash": "b" * 64,
            "filename": "Договор.pdf",
            "mime": PDF_MIME,
            "size_bytes": 1024,
        },
        client_id,
    )

    assert response.status_code == 400, response.text
    documents = rows_of(
        owner, "select count(*) from app.document where tenant_id = %s", domain.tenant_id
    )
    assert documents[0][0] == 0


async def test_a_command_pointing_at_bytes_of_another_contour_is_refused(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    store_root: Path,
) -> None:
    """Байты того же хэша у СОСЕДНЕГО контура — для этой команды их нет (T-12.1-07-02).

    Команда спрашивает хранилище парой (тенант актора, хэш). Спроси она одним
    хэшем — сосед, знающий хэш чужого файла, привязал бы его к своей карточке, а
    скачивание отдало бы ему чужие байты.
    """
    await login(client, domain.admin)
    client_id = seed_client(owner, domain)
    payload = GOLDEN_PDF.read_bytes()
    content_hash = hashlib.sha256(payload).hexdigest()
    neighbour = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
    store = FileDocumentStore(store_root)
    with store.staging() as temp_path:
        temp_path.write_bytes(payload)
        store.put(neighbour, temp_path, content_hash)

    response = await attach(
        client,
        {
            "content_hash": content_hash,
            "filename": "Договор.pdf",
            "mime": PDF_MIME,
            "size_bytes": len(payload),
        },
        client_id,
    )

    assert response.status_code == 400, response.text
    documents = rows_of(
        owner, "select count(*) from app.document where tenant_id = %s", domain.tenant_id
    )
    assert documents[0][0] == 0, "документ заведён на байтах соседнего контура"


async def test_the_refusal_of_an_invisible_client_and_of_a_missing_one_are_byte_identical(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-08-03-02: «нет такого клиента» и «не видно» НЕРАЗЛИЧИМЫ.

    Хэш содержимого — это ещё и оракул «есть ли у вас ЭТОТ файл», поэтому
    различие ответов здесь стоит дороже, чем на обычной карточке: спрашивающий
    подбирает не идентификатор, а файл, который у него уже есть.

    Сравниваются код, тело и заголовок — все три, потому что утечка одинаково
    хорошо проходит через любой из них.
    """
    await login(client, domain.manager)
    invisible = seed_client(owner, domain)
    missing = uuid.uuid4()
    payload = {
        "content_hash": "c" * 64,
        "filename": "Договор.pdf",
        "mime": PDF_MIME,
        "size_bytes": 1024,
    }

    first = await attach(client, payload, invisible)
    second = await attach(client, payload, missing)

    assert first.status_code == second.status_code == 404, (first.text, second.text)
    assert first.content == second.content
    assert first.headers[ERROR_CODE_HEADER] == second.headers[ERROR_CODE_HEADER]


def test_the_command_is_declared_as_the_registry_requires() -> None:
    """Декларация команды — предмет узла, а не соглашение.

    ``surfaces = {"api"}`` здесь несущее: агентской поверхности у загрузки нет
    МЕХАНИЧЕСКИ (P8-26) — файл приносит человек, у агента байтов нет. Класс
    ``REVERSIBLE`` — тоже: откат снимает доменную запись обратным диффом, а
    байты остаются в хранилище (D-12).
    """
    meta = AttachDocument.Meta
    assert meta.name == "document.attach"
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == "document:create"
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")
    assert meta.idempotency == "required"
    assert meta.feed.source_kind == "interaction"
    assert meta.feed.record_class is RecordClass.OBSERVED


def test_the_identifiers_of_the_chain_are_derived_and_not_random() -> None:
    """DATA-02: сид обязан быть воспроизводим ПОБАЙТОВО.

    ``uuid4`` в цепочке приёма означал бы, что два ``corecrm seed`` дают разные
    идентификаторы взаимодействия и строки ленты, — и разошлись бы они молча.
    Три довода против случайности выписаны в ``messenger/ingest.py`` дословно;
    здесь проверяется следствие: та же пара «тенант и хэш» даёт тот же
    идентификатор, другая — другой, а два разных предмета не сходятся в один.
    """
    tenant = uuid.UUID("00000000-0000-4000-8000-000000000001")
    other = uuid.UUID("00000000-0000-4000-8000-000000000002")
    assert document_interaction_id(tenant, "d" * 64) == document_interaction_id(tenant, "d" * 64)
    assert document_interaction_id(tenant, "d" * 64) != document_interaction_id(other, "d" * 64)
    assert document_id(tenant, "d" * 64) != document_interaction_id(tenant, "d" * 64)


def test_the_mail_receiver_declares_the_attachment_boundary_in_its_docstring() -> None:
    """D-11, дом первый из трёх: граница ОБЪЯВЛЕНА там, где её исполняют.

    Докстрока разбирается ``ast``, а не грепается: греп по файлу зеленел бы на
    слове «вложение», встреченном в любом комментарии, — в том числе в том,
    который эту границу однажды снимет.
    """
    source = (
        Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "mail" / "parse.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    holder = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(child, ast.Constant) and child.value == "attachment"
            for child in ast.walk(node)
        )
    )
    # Регистр не предмет: докстрока вправе выделить слово заглавными, и узел,
    # приколоченный к написанию, краснел бы от правки оформления.
    doc = (ast.get_docstring(holder) or "").lower()
    for piece in ("d-11", "сознательно", "08-03"):
        assert piece in doc, (
            f"докстрока {holder.name} не объявляет границу вложений: нет «{piece}». "
            f"Заглушка допустима только явная — с логом и зафиксированным ограничением"
        )
