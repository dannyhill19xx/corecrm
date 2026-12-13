"""Строка ленты звонка: длительность, состояние расшифровки и адрес записи.

**Этого производителя не строил НИ ОДИН план фазы, и найдено это чтением, а не
падением.** `09-UI-SPEC § Данные, которые UI обязан получить` требует у СТРОКИ
ЛЕНТЫ три поля — `duration_ms`, `transcript_state`, `recording_href`, — а
`09-11` построил раскрытие (`call_report.py`) и до строки ленты не доходил:
модель `FeedItem` про звонок не знала ничего. Экран 31 плана `09-13` объявлен
фронтендовым целиком; без этих трёх полей строить его не на чем — пятый сегмент
меты рисовать нечем, состояние расшифровки в ленте брать неоткуда, кнопка
«Скачать запись» не имеет адреса.

ПОЧЕМУ УЗЛЫ ЗДЕСЬ, А НЕ В ``test_history_feed.py``
--------------------------------------------------

Там обстановка приезжает СИДОМ, а сид звонков не делает вовсе
(``grep -c call seed/generator.py`` = 0 по предмету). Обстановка здесь строится
ПРОДУКТОВОЙ цепочкой: событие ARI → приёмник → строка звонка и строка ленты;
байты → порт хранилища; команда ``call.attach_recording`` ЧЕРЕЗ ШИНУ. Узел,
который «для простоты» вставил бы строку ``app.call`` руками, доказал бы
выдачу и не доказал бы, что запись доезжает до ленты той же дорогой, которой
её кладёт продукт (дословный довод ``test_document_feed_row``).

ТРИ ПОЛЯ МОЛЧАТ ПО-РАЗНОМУ, И КАЖДОЕ УТВЕРЖДАЕТСЯ ОТДЕЛЬНО
-----------------------------------------------------------

``duration_ms`` молчит ЗНАЧЕНИЕМ: ``0`` и ``null`` — два разных факта
(«разговора не было» против «конец неизвестен»), и узел утверждает их
РАЗЛИЧИЕ, а не каждое порознь. ``transcript_state`` молчит ОТСУТСТВИЕМ: поле,
не доехавшее до модели ответа, приезжает браузеру как ``undefined``, строка
состояния просто не рисуется, и не краснеет ничего. ``recording_href`` молчит
ПРАВДОПОДОБНО: адрес, погашенный только отсутствием блоба, выглядит исправным
у сервера, который про состояние ``recording_deleted`` не знает вовсе.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.queries import history_feed
from corecrm.app.queries.call_report import RECORDING_FILE_HREF
from corecrm.app.telephony.recording import STATE_AFTER_ATTACH, STATE_AFTER_DELETION
from corecrm.domain.ids import ClientId
from tests.integration import test_call_recording, test_stt_consumer

Domain = test_call_recording.Domain
app_role_url = test_call_recording.app_role_url
database = test_call_recording.database
domain = test_call_recording.domain
store_root = test_call_recording.store_root

attach_a_recording = test_stt_consumer.attach_a_recording

#: Событие НАЧАЛА разговора. Первое событие пары и единственное, на котором
#: строка звонка заводится: в Stasis-приложение канал иначе не попадает, поэтому
#: обстановка «конец пришёл, начала не было» у АТС не встречается вовсе.
START_EVENT: Final = "stasis_start_leg_a"

#: Событие конца разговора ТОГО ЖЕ плеча, после которого у звонка появляется
#: ЧИСЛО длительности. Именно ``ChannelDestroyed``, а не ``StasisEnd``: длину
#: считает приёмник по уничтожению канала, и до него конец разговора продукту
#: неизвестен — звонок законно стоит с ``null``.
END_EVENT: Final = "channel_destroyed_answered"


async def feed_of(database: Database, domain: Domain, store_root: Path | None = None) -> list[Any]:
    """Страница ленты клиента ТЕМ ЖЕ запросом, которым её берёт поверхность.

    Хранилище передаётся, когда узлу нужен адрес записи: без порта адреса не
    бывает ни у документа, ни у звонка, и это объявленное поведение, а не
    случайность обстановки.
    """
    documents = None if store_root is None else FileDocumentStore(store_root)
    async with database.unit_of_work(domain.actor) as conn:
        page = await history_feed.history_feed(
            conn, ClientId(domain.client_id), documents=documents
        )
    return list(page.items)


async def one_row(database: Database, domain: Domain, store_root: Path | None = None) -> Any:
    rows = await feed_of(database, domain, store_root)
    assert len(rows) == 1, f"строк ленты {len(rows)}, а звонок был один"
    return rows[0]


async def hash_of(database: Database, domain: Domain, call_uuid: uuid.UUID) -> str:
    """Адрес байтов записи — ИЗ БАЗЫ, а не пересчитанный узлом.

    Пересчёт здесь был бы вторым домом того, как продукт адресует байты: узел
    остался бы зелёным в день, когда формула адреса поменяется, и перестал бы
    проверять именно то, ради чего написан.
    """
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select recording_sha256 from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None and row[0] is not None, "у звонка нет адреса байтов"
    return str(row[0])


async def set_state(database: Database, domain: Domain, call_uuid: uuid.UUID, state: str) -> None:
    """Поставить состояние расшифровки ПРЯМО, и это здесь уместно.

    Узлу нужна обстановка «продукт объявил запись удалённой, а байты ещё
    лежат»: она достижима в поставке (``commit`` прошёл, ``unlink`` ещё нет), и
    единственный способ удержать её — не звать удаление целиком. Сама операция
    удаления по сроку проверена своим набором (``test_recording_retention.py``);
    здесь проверяется ОТВЕТ ЛЕНТЫ на состояние.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await conn.execute(
            "update app.call set transcript_state = %s where id = %s",
            (state, str(call_uuid)),
        )


# ---------------------------------------------------------------------------
# Три поля доезжают до строки ленты
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_call_row_carries_its_duration_its_state_and_the_address_of_the_recording(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Экран 31 целиком: пятый сегмент меты, состояние и кнопка записи.

    Три утверждения, а не одно: поля молчат по-разному (см. докстроку модуля), и
    общее «строка звонка выглядит правильно» не сказало бы, какое из трёх не
    доехало.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    digest = await hash_of(database, domain, trigger.call_uuid)
    row = await one_row(database, domain, store_root)

    assert row.channel == "call", row.channel
    assert row.transcript_state == STATE_AFTER_ATTACH, row.transcript_state
    assert row.recording_href == RECORDING_FILE_HREF.format(
        client_id=domain.client_id, event_id=row.id
    ), row.recording_href
    # Хэша содержимого в адресе НЕТ: он оракул «есть ли у вас ЭТОТ файл».
    assert digest not in (row.recording_href or "")


@pytest.mark.slow
@pytest.mark.db
async def test_a_call_whose_end_is_unknown_has_no_duration_segment_at_all(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Конец разговора неизвестен ⇒ длительности НЕТ ВОВСЕ, а не «0 с».

    **Различие ``0``/``null`` в БАЗЕ уже доказано** (``test_telephony_ingest::
    test_the_zero_and_the_unknown_duration_reach_the_database_as_two_values``);
    здесь доказывается, что оно ПЕРЕЖИВАЕТ ленту. Дефект, который ловится
    именно здесь, — подстановка на пути: ``coalesce(duration_ms, 0)`` в SQL или
    ``or 0`` в модели ответа выглядят безобидно и превращают каждый
    незавершённый звонок в несостоявшийся, а заметить это по экрану нельзя
    вовсе — сегмент «0 с» выглядит исправным.

    **Звонок без ответа стоит ОТДЕЛЬНЫМ узлом у приёмника, а не здесь**, и это
    граница, а не упрощение: фикстура такого звонка несёт ЧУЖОЙ номер, лица за
    ним нет, и строки ленты у него не бывает по построению (``CLIENT-11``:
    автопривязки по несопоставленному номеру в продукте нет). Ноль поэтому
    ставится значением колонки — узел проверяет ПУТЬ ЗНАЧЕНИЯ, а не приёмник.

    **«Конец неизвестен» — состояние ВРЕМЕННОЕ, и утверждается оно именно ДО
    прихода конца.** Обстановка здесь — один ``StasisStart``: разговор начался и
    ещё идёт. Конец приезжает ВТОРЫМ событием того же ``linkedid`` и итог
    ДОПИСЫВАЕТ (``ingest._FINISH_SQL``); это соседний узел
    (:func:`test_a_finished_call_shows_its_measured_length_and_zero_stays_zero`),
    и пара «начало, потом конец» — единственная обстановка, которую присылает
    АТС. Прежняя редакция этой докстроки утверждала обратное («одно событие на
    разговор»), и правило это фаза 9 отменила планом ``09-16``.
    """
    await attach_a_recording(database, domain, store_root)
    unknown = await one_row(database, domain, store_root)
    assert unknown.duration_ms is None, (
        "конец разговора неизвестен, а лента печатает длительность числом"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_finished_call_shows_its_measured_length_and_zero_stays_zero(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Число считает ПРОДУКТ, а ноль лента не чинит пустотой.

    **Обстановка — ПАРА событий одного ``linkedid``, как у АТС:** ``StasisStart``
    заводит строку без конца разговора, ``ChannelDestroyed`` с состоянием ``Up``
    дописывает итог. Прежняя редакция подавала конец ОДИН, без начала, — такого
    у АТС не бывает вовсе (в Stasis-приложение канал попадает только через
    ``StasisStart``), и узел поэтому зеленел над приёмником, который итог
    выбрасывал. Каждое событие приходит СВОЕЙ транзакцией: ``record_call_event``
    не коммитит.

    Длительность здесь узлом не назначается — её считает
    :func:`record_call_event` из времени создания и уничтожения канала;
    назначенное узлом число мерило бы узел.
    """
    async with database.unit_of_work(domain.actor) as conn:
        started = await test_call_recording.record_call_event(
            conn, tenant_id=domain.tenant_id, event=test_call_recording._event(START_EVENT)
        )
    assert started is not None and started.event_id is not None, (
        "разговор не дошёл до ленты — проверять нечего"
    )

    async with database.unit_of_work(domain.actor) as conn:
        recorded = await test_call_recording.record_call_event(
            conn, tenant_id=domain.tenant_id, event=test_call_recording._event(END_EVENT)
        )
    assert recorded is not None, "событие конца отброшено — итог разговора выброшен"
    assert recorded.call_row_id == started.call_row_id, "конец разговора попал в ЧУЖУЮ строку"
    await attach_a_recording(database, domain, store_root, call_uuid=started.call_row_id)

    measured = await one_row(database, domain, store_root)
    assert isinstance(measured.duration_ms, int) and measured.duration_ms > 0, (
        f"разговор кончился, а лента длительности не знает: {measured.duration_ms}"
    )

    async with database.unit_of_work(domain.actor) as conn:
        await conn.execute(
            "update app.call set duration_ms = 0 where id = %s", (str(recorded.call_row_id),)
        )
    silent = await one_row(database, domain, store_root)
    assert silent.duration_ms == 0, (
        "ноль по дороге до ленты стал пустотой: признак несостоявшегося звонка потерян"
    )
    assert silent.duration_ms is not None, (
        "«не знаю, сколько шло» и «разговора не было» слились в одно значение"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_deleted_recording_has_no_address_even_while_its_bytes_are_still_there(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Адрес гасит СОСТОЯНИЕ, и проверка стоит РАНЬШЕ обращения к хранилищу.

    Обстановка ИСПРАВНАЯ: байты лежат, и это утверждается отдельно. Если бы
    адрес гасило только отсутствие блоба, узел зеленел бы и у сервера, который
    про ``recording_deleted`` не знает вовсе, — то есть в промежутке между
    ``commit`` и физическим ``unlink`` лента отдавала бы ссылку на байты,
    которые продукт уже объявил удалёнными.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    digest = await hash_of(database, domain, trigger.call_uuid)
    assert FileDocumentStore(store_root).exists(domain.tenant_id, digest), (
        "байтов нет в хранилище — узел проверял бы не состояние, а пустоту"
    )

    await set_state(database, domain, trigger.call_uuid, STATE_AFTER_DELETION)

    row = await one_row(database, domain, store_root)
    assert row.transcript_state == STATE_AFTER_DELETION, row.transcript_state
    assert row.recording_href is None, (
        "у записи, объявленной удалённой, остался адрес: кнопка закрыта, дверь открыта"
    )
    assert FileDocumentStore(store_root).exists(domain.tenant_id, digest), (
        "узел сам снял байты — тогда он доказывает пустоту, а не правило"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_without_the_store_there_is_no_address_and_the_feed_still_opens(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Порта нет ⇒ адреса нет, и лента при этом ЧИТАЕТСЯ.

    Поверхность без хранилища — дефект сборки, но отвечать на него отказом
    чтения истории клиента нельзя: разговор читается и без файла. Довод
    дословно тот же, что у документа (:func:`history_feed._file_href`).
    """
    await attach_a_recording(database, domain, store_root)
    row = await one_row(database, domain, store_root=None)
    assert row.recording_href is None, row.recording_href
    assert row.transcript_state == STATE_AFTER_ATTACH, (
        "состояние расшифровки пропало вместе с хранилищем — это разные предметы"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_three_new_fields_mean_nothing_at_a_record_that_is_not_a_call(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """У ЗАМЕТКИ все три поля пусты — новое поле не начинает значить чужое.

    Тот же довод, по которому ``parse_state`` утверждается пустым на письме и
    на сессии: колонка, приехавшая соединением, легко начинает означать
    что-нибудь у соседей, и заметить это по экрану невозможно — сегмент просто
    появляется там, где его не ждали.
    """
    note_id = uuid.uuid4()
    async with database.unit_of_work(domain.actor) as conn:
        await conn.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, record_class, source_kind,"
            "  actor_kind, title)"
            " values (%s, %s, %s, now(), 'observed', 'note', 'human', %s)",
            (str(note_id), str(domain.tenant_id), str(domain.client_id), "Заметка"),
        )

    rows = await feed_of(database, domain, store_root)
    note = next(item for item in rows if item.id == note_id)
    assert note.duration_ms is None, note.duration_ms
    assert note.transcript_state is None, note.transcript_state
    assert note.recording_href is None, note.recording_href
