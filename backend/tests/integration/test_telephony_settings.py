"""Экран 33 и отчёт звонка: 152-ФЗ как функция ПРОДУКТА, а не инструкция.

Файл держит ТРИ независимых предмета, и ни один не выводится из другого:

1. **Текст уведомления и срок хранения приезжают С СЕРВЕРА.** Литерал во
   фронтенде обещал бы уведомление, которого АТС не произносит, а срок хранения
   — конфиг ТЕНАНТА, а не константа продукта. Тенант без строки конфига отвечает
   ``null``, а не выдуманным текстом: «не настроено» и «настроено вот так» —
   разные факты, и различие обязано доезжать до глаз.
2. **Отметка уведомления есть у КАЖДОГО звонка, в одном из двух видов.**
   ``null`` — ОБЪЯВЛЕННОЕ состояние «не зафиксировано», а не отсутствие ключа:
   ключ, которого в ответе нет, приезжает браузеру как ``undefined``, и четвёртая
   строка шапки раскрытия просто исчезает — молча, без единого красного узла.
3. **Адрес записи выдаётся СЕРВЕРОМ и уважает рубеж видимости карточки**
   (``D-07``). Прямая ссылка на файл мимо этого рубежа была бы обходом
   единственного места, где видимость решается. И у ``recording_deleted`` адреса
   не бывает СВОЙСТВОМ ОТВЕТА, а не проверкой во фронтенде: проверка на экране
   зелена в контуре, где сервер продолжает отдавать ссылку на удалённые байты.

ЧЕГО ЭТОТ ФАЙЛ НЕ СТРОИТ, И ЭТО ОБЪЯВЛЕНО
------------------------------------------

**Ручной кнопки «Удалить запись» фаза не строит** (§ 0.1 контракта интерфейса):
удаление — срок хранения тенанта, то есть КОНФИГУРАЦИЯ, а не действие в
карточке. Своя кнопка была бы вторым путём к тому же состоянию и вторым местом,
где надо помнить про четыре адреса очистки. Видимое лицо удаления — состояние
``recording_deleted``, и узел ниже утверждает именно его.

**Мутационных ручек у поверхности нет ПО ПОСТРОЕНИЮ**, а не по дисциплине:
объявлены только ``GET``. Узел на метод фиксирует это наблюдаемо — форма
``api/mail_settings.py`` дословно.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.api import telephony as surface
from corecrm.app.bus import CommandBus
from corecrm.app.commands.call_attach_recording import ATTACH_CAPABILITY
from corecrm.app.defaults import DEFAULT_ROLES, capabilities_of
from corecrm.app.documents.storage import path_for
from corecrm.app.queries.call_report import RECORDING_FILE_HREF
from corecrm.app.telephony.ingest import record_call_event
from corecrm.app.telephony.recording import STATE_AFTER_DELETION
from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    record_transcript,
)
from corecrm.domain.access import capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import (
    test_auth,
    test_bus,
    test_call_recording,
    test_document_intake,
    test_rls,
)

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_rls.database
store_root = test_document_intake.store_root
client = test_document_intake.client

pytestmark = [pytest.mark.db]

#: Живые узлы помечаются ПООТДЕЛЬНО: статические разборы предмета БД не имеют,
#: и модульная метка ``slow`` выкинула бы их из быстрой полосы — то есть из
#: единственного прогона, который видит каждый коммит.
_DB = [pytest.mark.slow, pytest.mark.db]

#: Внешний номер фикстуры разговора — он же значение идентичности лица.
EXTERNAL_NUMBER: Final = test_call_recording.EXTERNAL_NUMBER

#: Текст уведомления обстановки. Заводится НЕПОХОЖИМ на что-либо в дереве:
#: узел обязан утверждать, что строка приехала из БАЗЫ, а не совпала с чьим-то
#: умолчанием.
NOTICE_TEXT: Final = "Разговор записывается для контроля качества обслуживания."

RETENTION_DAYS: Final = 90

#: Момент уведомления. Явный и детерминированный: «недавно» утверждать нечем.
NOTICE_AT: Final = datetime(2026, 3, 12, 10, 4, 9, tzinfo=UTC)

MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a832e8560ae6d3ad0b10adc1a42ffae412b9476f25620aae4f4a508",
    quantization="fp32",
    package_version="0.12.0",
)


def configure_telephony(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    notice_text: str = NOTICE_TEXT,
    retention_days: int = RETENTION_DAYS,
) -> None:
    """Строка ``app.telephony_config`` ролью-владельцем — путь онбординга контура.

    Ровно как ``test_mail_settings._register_mailbox``: конфиг канала кладёт
    владелец, а не приложение. Приложение имеет ``insert``/``update`` на эту
    таблицу, но заводить её из узла шиной нечем — команды у неё нет и не
    заводится (вкладка read-only).
    """
    conn.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, %s, %s)"
        " on conflict (tenant_id) do update set notice_text = excluded.notice_text,"
        " retention_days = excluded.retention_days",
        (tenant_id, notice_text, retention_days),
    )


def seed_contact(
    conn: psycopg.Connection[TupleRow],
    contour_: Contour,
    client_id: uuid.UUID,
    *,
    number: str = EXTERNAL_NUMBER,
) -> uuid.UUID:
    """Лицо с телефонной идентичностью: без него звонок не найдёт карточку."""
    contact_id = uuid.uuid4()
    conn.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, contour_.tenant_id, client_id, "Марина Соколова"),
    )
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'phone', %s)",
        (uuid.uuid4(), contour_.tenant_id, contact_id, number),
    )
    return contact_id


def attach_actor(contour_: Contour) -> Actor:
    """Администратор с правом присоединить запись — тот же, кому видна карточка."""
    return Actor(
        kind="human",
        id=UserId(contour_.admin.user_id),
        tenant=TenantId(contour_.tenant_id),
        capabilities=frozenset({capability(ATTACH_CAPABILITY)}),
    )


class PlantedCall:
    """Звонок, положенный ПРОДУКТОВОЙ цепочкой, и три его адреса."""

    def __init__(self, client_id: uuid.UUID, call_uuid: uuid.UUID, event_id: uuid.UUID) -> None:
        self.client_id = client_id
        self.call_uuid = call_uuid
        self.event_id = event_id


async def plant_call(
    database_: Database, contour_: Contour, conn: psycopg.Connection[TupleRow]
) -> PlantedCall:
    """Событие ARI → приёмник → строка звонка, взаимодействие и строка ленты.

    Своей вставки в ``app.call`` нет намеренно: посаженная строка проходит
    поверх сломанного приёма — тем самым механизмом, которым дефект ``D-08-08``
    прятался две волны.
    """
    client_id = seed_client(conn, contour_)
    seed_contact(conn, contour_, client_id)
    event = test_call_recording._event("stasis_start_leg_a")
    async with cli._ingest_uow(database_, contour_.tenant_id) as uow:
        recorded = await record_call_event(uow, tenant_id=contour_.tenant_id, event=event)
    assert recorded is not None, "приёмник не завёл строку звонка — проверять нечего"
    assert recorded.event_id is not None, "звонок не нашёл карточку — адресовать отчёт нечем"
    return PlantedCall(client_id, recorded.call_row_id, recorded.event_id)


async def attach_recording(
    database_: Database, contour_: Contour, planted: PlantedCall, root: Path
) -> str:
    """Байты в хранилище портом и команда присоединения ЧЕРЕЗ ШИНУ."""
    digest = test_call_recording._stage_bytes(
        root, contour_.tenant_id, test_call_recording.RIFF_HEAD + b"sample"
    )
    outcome = await CommandBus(database_, documents=FileDocumentStore(root)).execute(
        test_call_recording.attach_command(
            planted.call_uuid,
            digest,
            filename="1773572651.4417-r.wav16",
            recording_format="wav16",
            side="client",
        ),
        attach_actor(contour_),
        idempotency_key=f"{digest[:24]}-settings",
    )
    assert outcome.outcome == "ok", outcome
    return digest


async def transcribe(
    database_: Database, contour_: Contour, planted: PlantedCall, *, sides: int = 1
) -> None:
    """Версия расшифровки ПИСАТЕЛЕМ продукта, а не своей вставкой."""
    tracks = tuple(
        RecognisedTrack(
            side=side,
            author=None,
            model=MODEL,
            replies=(
                RecognisedReply(
                    side=side,
                    ts_from=start,
                    ts_to=start + 2.0,
                    text=text,
                    tokens=(RecognisedToken(text=text.split()[0], at=start),),
                ),
            ),
        )
        for side, start, text in (
            ("client", 0.0, "Добрый день, хотел уточнить по договору."),
            ("internal", 4.0, "Здравствуйте, сейчас посмотрю."),
        )[:sides]
    )
    async with cli._ingest_uow(database_, contour_.tenant_id) as uow:
        await record_transcript(
            uow,
            tenant_id=contour_.tenant_id,
            call_uuid=planted.call_uuid,
            tracks=tracks,
            transcript_state="done",
        )


def mark_notice(
    conn: psycopg.Connection[TupleRow], call_uuid: uuid.UUID, at: datetime = NOTICE_AT
) -> None:
    """Отметка уведомления — колонкой, которую приёмник контура заполняет."""
    conn.execute("update app.call set notice_at = %s where id = %s", (at, call_uuid))


def mark_deleted(conn: psycopg.Connection[TupleRow], call_uuid: uuid.UUID) -> None:
    """Состояние удалённой записи — то, что ставит срок хранения (план 09-11)."""
    conn.execute(
        "update app.call set transcript_state = %s, recording_deleted_at = now() where id = %s",
        (STATE_AFTER_DELETION, call_uuid),
    )


async def report_of(http: AsyncClient, client_id: uuid.UUID, event_id: uuid.UUID) -> Response:
    return await http.get(f"/api/clients/{client_id}/history/{event_id}/call")


async def recording_of(http: AsyncClient, client_id: uuid.UUID, event_id: uuid.UUID) -> Response:
    return await http.get(f"/api/clients/{client_id}/history/{event_id}/recording")


def comparable(response: Response) -> tuple[int, bytes, dict[str, str]]:
    """Код, тело и показательные заголовки — три, а не один.

    Различие в любом из трёх делает поверхность оракулом «такая запись есть, но
    она не ваша». Форма ``test_document_pages._comparable`` дословно.
    """
    headers = {
        name: value
        for name, value in response.headers.items()
        if name.lower() in {"content-type", "content-disposition", "x-error-code"}
    }
    return response.status_code, response.content, headers


# ---------------------------------------------------------------------------
# 1. Вкладка «Телефония»: четыре величины, и все с сервера
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_tab_gets_the_notice_and_the_retention_from_the_server(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Четыре величины Экрана 33, и ни одна не выдумана фронтендом.

    Дата канала — ``last_success_at`` строки конфига, отметка ПРИЁМНИКА АТС, а не
    самый поздний звонок (быстрая задача ``261108-u11``): решение 5 владельца
    называет последний звонок запрещённым прочтением «последнего успеха», и
    вкладка «Здоровье» датирует строку «Звонок» той же колонкой. Звонок в
    обстановке положен НАМЕРЕННО: его момент другой, и узел краснеет, если
    вкладка снова начнёт датировать канал звонком.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    assert await cli._ari_mark_success(database, domain.tenant_id)

    assert (await login(client, domain.manager)).status_code == 204
    answer = await client.get("/api/settings/telephony")
    assert answer.status_code == 200, answer.text

    body = answer.json()
    assert body["notice_text"] == NOTICE_TEXT, body
    assert body["retention_days"] == RETENTION_DAYS, body
    assert body["configured"] is True, body
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        cursor = await uow.execute(
            "select started_at from app.call where id = %s", (str(planted.call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None
    mark = owner.execute(
        "select last_success_at from app.telephony_config where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchone()
    assert mark is not None and mark[0] is not None, "предпосылка: приёмник отметил успех"
    assert mark[0] != row[0], "предпосылка: отметка приёмника и звонок — разные моменты"
    assert datetime.fromisoformat(body["last_success_at"]) == mark[0], body
    assert "last_call_at" not in body, "вкладка снова датирует канал последним звонком"


@pytest.mark.slow
@pytest.mark.db
async def test_a_tenant_without_a_config_answers_null_and_not_an_invented_text(
    client: AsyncClient, domain: Contour
) -> None:
    """Канал не настроен — ``null`` во всех четырёх, и ``configured: false``.

    Умолчание вместо ``null`` было бы обещанием: экран напечатал бы текст
    уведомления, которого АТС заказчика не произносит ни разу.
    """
    assert (await login(client, domain.manager)).status_code == 204
    answer = await client.get("/api/settings/telephony")
    assert answer.status_code == 200, answer.text

    body = answer.json()
    assert body["notice_text"] is None, body
    assert body["retention_days"] is None, body
    assert body["configured"] is False, body
    assert body["last_success_at"] is None, body


@pytest.mark.slow
@pytest.mark.db
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
async def test_the_settings_surface_accepts_no_writes(
    client: AsyncClient, domain: Contour, method: str
) -> None:
    """Вкладка — конфиг, а не пульт: ни одного мутационного метода.

    Проверяется МЕТОДОМ, а не отсутствием кода: код, которого нет, появляется.
    405 означает, что маршрут объявлен только на чтение.
    """
    assert (await login(client, domain.manager)).status_code == 204
    answer = await client.request(
        method.upper(),
        "/api/settings/telephony",
        json={"retention_days": 1},
        headers={"Origin": ORIGIN},
    )
    assert answer.status_code == 405, (
        f"{method.upper()} /api/settings/telephony ответил {answer.status_code}: "
        "у read-only вкладки появился второй путь к конфигу тенанта"
    )


def test_the_read_surface_is_closed_by_the_right_that_opens_the_card() -> None:
    """Право — ``client:read``, и оно ВЫДАНО хотя бы одной роли.

    Декоративное право хуже отсутствующего: оно создаёт ложное представление о
    рубеже, ничего не ограничивая. Гейт ``test_capability_completeness`` читает
    ``DEFAULT_ROLES``, и узел здесь фиксирует выбор наблюдаемо.
    """
    assert surface.READ_TELEPHONY == capability("client:read"), surface.READ_TELEPHONY
    holders = [role for role in DEFAULT_ROLES if surface.READ_TELEPHONY in capabilities_of(role)]
    assert holders, "право поверхности не выдано ни одной роли — экран не откроется ни у кого"


# ---------------------------------------------------------------------------
# 2. Отметка уведомления: ВСЕГДА, в одном из двух видов
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_report_carries_the_notice_mark_always_and_null_is_a_declared_value(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Ключ ``notice_at`` ЕСТЬ в ответе и равен ``null``, а не отсутствует.

    Различие несущее и молчащее: ключ, которого нет, приезжает браузеру как
    ``undefined``, четвёртая строка шапки просто не рисуется — и не краснеет
    ничего. Поэтому узел проверяет ПРИСУТСТВИЕ ключа, а не его значение.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)

    await login(client, domain.admin)
    answer = await report_of(client, planted.client_id, planted.event_id)
    assert answer.status_code == 200, answer.text

    report = answer.json()["call_report"]
    assert "notice_at" in report, (
        f"ключа notice_at в отчёте нет вовсе: {sorted(report)}. Браузер получит "
        "undefined, строка шапки исчезнет, и не покраснеет ничего"
    )
    assert report["notice_at"] is None, report


@pytest.mark.slow
@pytest.mark.db
async def test_the_notice_mark_arrives_as_a_timestamp_once_the_contour_records_it(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Второй из двух видов: отметка времени приезжает ровно той, что в колонке."""
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)
    mark_notice(owner, planted.call_uuid)

    await login(client, domain.admin)
    answer = await report_of(client, planted.client_id, planted.event_id)
    assert answer.status_code == 200, answer.text
    assert datetime.fromisoformat(answer.json()["call_report"]["notice_at"]) == NOTICE_AT


@pytest.mark.slow
@pytest.mark.db
async def test_the_report_carries_the_replies_in_the_order_the_conversation_went(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Реплики — по возрастанию таймкода, СТАРЫЕ СВЕРХУ, и число сторон честное.

    Внутри разговора время идёт вперёд, как внутри переписки и внутри документа;
    лента снаружи остаётся обратной, и это разные вопросы.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted, sides=2)

    await login(client, domain.admin)
    body = (await report_of(client, planted.client_id, planted.event_id)).json()

    assert body["transcript_state"] == "done", body
    assert body["call_report"]["sides"] == 2, body["call_report"]
    assert body["transcript"]["model"] == MODEL.model, body["transcript"]
    assert body["transcript"]["redone"] is False, body["transcript"]
    stamps = [reply["ts_from"] for reply in body["replies"]]
    assert stamps == sorted(stamps), stamps
    assert [reply["side"] for reply in body["replies"]] == ["client", "internal"], body["replies"]
    assert all(isinstance(reply["char_from"], int) for reply in body["replies"]), body["replies"]


# ---------------------------------------------------------------------------
# 3. Адрес записи: сервер, рубеж видимости и удалённая запись
# ---------------------------------------------------------------------------


def test_the_route_of_the_recording_is_the_address_the_report_hands_to_the_browser() -> None:
    """Ручка отдачи стоит РОВНО там, куда отчёт отправил кнопку «Скачать запись».

    Молчащее звено: ручка по другому адресу не роняет ни одного узла — она просто
    не вызывается, а кнопка отвечает 404 при нажатии. Сверяется ШАБЛОН, а не
    собранный адрес: собранный совпал бы у двух шаблонов, отличающихся именем
    параметра.
    """
    routes = {
        getattr(route, "path", "")
        for route in surface.router.routes
        if "history" in getattr(route, "path", "")
    }
    assert RECORDING_FILE_HREF in routes, (
        f"отчёт отдаёт браузеру {RECORDING_FILE_HREF!r}, а ручки по этому адресу "
        f"нет: {sorted(routes)}"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_recording_address_is_handed_out_by_the_server_and_refused_to_a_stranger(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Узел НА ОТКАЗЕ, а не только на успехе.

    Узел только на успехе зелен в контуре, где видимость не проверяется вовсе.
    Обстановка ВНУТРИТЕНАНТНАЯ: кросс-тенантная проба здесь холоста — её удержала
    бы ``tenant_isolation``, и рубеж видимости остался бы непроверенным.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)

    await login(client, domain.admin)
    mine = await report_of(client, planted.client_id, planted.event_id)
    assert mine.status_code == 200, mine.text
    assert mine.json()["recording_href"] == RECORDING_FILE_HREF.format(
        client_id=planted.client_id, event_id=planted.event_id
    ), mine.json()

    await login(client, domain.manager)
    invisible = await report_of(client, planted.client_id, planted.event_id)
    missing = await report_of(client, planted.client_id, uuid.uuid4())
    assert comparable(invisible) == comparable(missing), (
        f"ответы разошлись: невидимый {comparable(invisible)}, несуществующий "
        f"{comparable(missing)}. Различие и есть оракул «этот звонок существует»"
    )
    assert invisible.status_code == 404


@pytest.mark.slow
@pytest.mark.db
async def test_the_recording_bytes_travel_the_same_boundary_as_the_card(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Байты записи — тот же рубеж, и здесь цена ошибки выше всего.

    Утечёт сам разговор, а не сведение о нём. Заголовки объявлены оба и оба
    несущие: ``attachment`` не даёт браузеру проигрывать чужой файл в своей
    вкладке, ``nosniff`` не даёт ему додумать тип за нас.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)

    await login(client, domain.admin)
    mine = await recording_of(client, planted.client_id, planted.event_id)
    assert mine.status_code == 200, mine.text
    assert mine.content.startswith(test_call_recording.RIFF_HEAD), mine.content[:16]
    assert mine.headers["X-Content-Type-Options"] == "nosniff"
    assert mine.headers["Content-Disposition"].startswith("attachment;"), mine.headers

    await login(client, domain.manager)
    invisible = await recording_of(client, planted.client_id, planted.event_id)
    missing = await recording_of(client, planted.client_id, uuid.uuid4())
    assert comparable(invisible) == comparable(missing), (
        f"ответы разошлись: невидимый {comparable(invisible)}, несуществующий {comparable(missing)}"
    )
    assert invisible.status_code == 404


@pytest.mark.slow
@pytest.mark.db
async def test_recording_bytes_lying_only_with_the_neighbour_give_no_address_and_no_file(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """Байты записи, лежащие только в каталоге СОСЕДА, этому контуру не отдаются.

    Отчёт спрашивает хранилище тенантом строки, ручка «Скачать запись» — тенантом
    сессии (план ``12.1-07``, ``T-12.1-07-02``). Файл переносится в каталог
    соседа тем же хэшем: спроси продукт одним хэшем — нашёл бы его и отдал.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    digest = await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)
    neighbour = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
    own = store_root / path_for(domain.tenant_id, digest)
    theirs = store_root / path_for(neighbour, digest)
    theirs.parent.mkdir(parents=True, exist_ok=True)
    own.rename(theirs)

    await login(client, domain.admin)
    report = await report_of(client, planted.client_id, planted.event_id)
    assert report.status_code == 200, report.text
    assert report.json()["recording_href"] is None, (
        f"адрес записи выдан по байтам соседа: {report.json()['recording_href']!r}"
    )
    download = await recording_of(client, planted.client_id, planted.event_id)
    assert download.status_code == 404, download.status_code
    assert not download.content.startswith(test_call_recording.RIFF_HEAD), (
        "ручка отдала байты записи, лежащие у соседнего контура"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_deleted_recording_has_no_address_in_the_answer_itself(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    store_root: Path,
) -> None:
    """``recording_deleted`` ⇒ ``recording_href: null`` СВОЙСТВОМ ОТВЕТА.

    Не проверкой во фронтенде: проверка на экране зелена в контуре, где сервер
    продолжает отдавать ссылку на удалённые байты, — и первый же человек,
    открывший карточку в другом клиенте, эту ссылку получит.

    Байты в хранилище здесь ЕСТЬ: узел проверяет правило ответа, а не побочный
    эффект отсутствия файла. Если бы адрес гасило только отсутствие блоба, узел
    зеленел бы и у сервера, который про состояние не знает вовсе.
    """
    configure_telephony(owner, domain.tenant_id)
    planted = await plant_call(database, domain, owner)
    digest = await attach_recording(database, domain, planted, store_root)
    await transcribe(database, domain, planted)
    mark_deleted(owner, planted.call_uuid)

    assert FileDocumentStore(store_root).exists(domain.tenant_id, digest), (
        "байты пропали из хранилища — узел проверял бы отсутствие файла, а не правило ответа"
    )

    await login(client, domain.admin)
    body = (await report_of(client, planted.client_id, planted.event_id)).json()
    assert body["transcript_state"] == STATE_AFTER_DELETION, body
    assert body["recording_href"] is None, (
        f"адрес удалённой записи всё ещё отдан: {body['recording_href']!r}. "
        "Запись удалена по сроку хранения, а ссылка на неё жива"
    )

    refused = await recording_of(client, planted.client_id, planted.event_id)
    assert refused.status_code == 404, (
        "байты удалённой записи по-прежнему отдаются прямым обращением: "
        "адрес погашен только в отчёте, а ручка о состоянии не знает"
    )


def test_the_deleted_state_is_the_one_the_closed_dictionary_declares() -> None:
    """Состояние берётся у ДОМА перечня, а не набирается строкой в двух местах."""
    from corecrm.app.telephony import TRANSCRIPT_STATES

    assert STATE_AFTER_DELETION in TRANSCRIPT_STATES, STATE_AFTER_DELETION
    assert STATE_AFTER_DELETION == "recording_deleted", STATE_AFTER_DELETION


def test_the_surface_declares_no_route_that_writes() -> None:
    """Ни одного метода записи во ВСЁМ роутере — свойство конструкции.

    Узел на 405 проверяет один маршрут; этот проверяет весь роутер разом и
    краснеет на маршруте, добавленном завтра.
    """
    methods = {
        method
        for route in surface.router.routes
        for method in getattr(route, "methods", set()) or set()
    }
    assert methods <= {"GET", "HEAD"}, (
        f"роутер телефонии объявил методы записи: {sorted(methods - {'GET', 'HEAD'})}. "
        "Вкладка — конфиг, а не пульт; изменение состояния едет шиной команд"
    )
