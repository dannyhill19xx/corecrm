"""152-ФЗ: удаление записи по сроку ДОХОДИТ до четырёх мест, а не объявлено.

Запись, удалённая из хранилища, но оставшаяся в индексе, — это те же
персональные данные, только найденные поиском. Мест **четыре**, и они
установлены по дереву, а не придуманы:

1. **байты** — файла нет по адресу от хэша;
2. **транскрипт** — строк версий и реплик нет; **строка ленты ОСТАЁТСЯ** — звонок
   был, и состояние становится ``recording_deleted``;
3. **индекс** — спаны звонка удалены **и** ``app.index_state.epoch`` поднят: без
   поднятия у клиента может жить уже собранный store, и удалённая запись
   продолжит находиться поиском — ровно тот случай, против которого закон и
   заводился;
4. **кэш** — ``app.embed_cache``, строки по ``text_sha256`` текста удалённых
   реплик. **Это тот кэш, который здесь значит.** Семантического кэша ОТВЕТОВ в
   продукте нет и быть не может: ключа конфигурации не существует, и узел
   ``worker/tests/test_config.py::test_answer_cache_is_off`` проверяет его
   ОТСУТСТВИЕ. Записано здесь потому, что иначе следующий читатель будет искать
   кэш ответов и не найдёт его.

ФОРМА УЗЛА — «СНАЧАЛА ЕСТЬ, ПОТОМ НЕТ», И ОБЕ ПОЛОВИНЫ ОБЯЗАТЕЛЬНЫ
-------------------------------------------------------------------

Узел, который удаляет и проверяет пустоту, **зелен и на контуре, где записи не
было никогда**. Поэтому шаг 1 утверждает НЕПУСТОТУ всех четырёх мест — включая
то, что спан НАХОДИТСЯ В КОРПУСЕ, а не просто лежит в таблице, — шаг 2 выполняет
удаление, шаг 3 утверждает пустоту всех четырёх и сохранность строки ленты.

ЧЕТЫРЕ УТВЕРЖДЕНИЯ, А НЕ ОДНО ОБЩЕЕ
------------------------------------

Урок ``08-06`` дословно: правка одного из двух мест оставляет второе зелёным.
Одна общая проверка «ничего не осталось» прошла бы три места из четырёх и
промолчала о четвёртом. Каждое место — своё ``assert`` со своим текстом, и
каждая проба срывом обязана покрасить ИМЕННО своё.

ЧЕГО ЭТОТ ФАЙЛ НЕ ДОКАЗЫВАЕТ, И ЭТО НАЗВАНО ЗДЕСЬ
--------------------------------------------------

**Сметание сроков ИСПОЛНЯЕТСЯ процессом — с плана ``09-20``, и это перемена
предмета, а не формулировки.** До него планировщика в дереве не было вовсе
(долг ``D-09-19``), и файл нёс узел-канарейку, утверждавший ОТСУТСТВИЕ
вызывающего. Канарейка сработала ровно так, как обещала: первая же правка,
приведшая сметание в действие, покрасила её текстом «у сметания сроков появился
вызывающий: ['cli.py']. Закройте D-09-19 письменно и снимите этот узел вместе с
ним». Снята она ВМЕСТЕ с письменным закрытием долга и ОДНОЙ правкой с
узлом-инверсией ``test_the_sweep_of_retention_is_executed_and_not_merely_written``:
дерево, в котором канарейки уже нет, а инверсии ещё нет, — это дерево, где
исполнение закона не утверждает никто.

**Остаточное ограничение объявлено долгом, а не умолчано** (``D-09-28``):
сметание исполняет процесс приёмника АТС ТОГО ЖЕ тенанта, и у тенанта без
приёмника сроки не сметаются вовсе.

**Адрес ВТОРОГО плеча разговора продукту сегодня неизвестен** (остаток
``D-09-14``): у ``app.call`` одна пара колонок адреса записи, и одно
присоединение = одна дорожка. Значит удаление доходит до ВСЕХ адресов, которые у
продукта есть, — и узел
``test_the_call_carries_exactly_one_recording_address_and_retention_reaches_it``
краснеет в день, когда второй адрес появится.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.documents.storage import path_for
from corecrm.app.telephony.recording import (
    STATE_AFTER_DELETION,
    STATE_WHILE_TRANSCRIBING,
    claim_for_transcription,
)
from corecrm.app.telephony.retention import (
    RETENTION_INDEX_AUDIENCE,
    RETENTION_INDEX_SCOPE,
    ErasedRecording,
    erase_expired_recordings,
    erase_recording,
    expired_recordings,
)
from corecrm.app.telephony.transcript import (
    TRANSCRIPT_STATE_DONE,
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    RecordingAlreadyErased,
    record_transcript,
)
from tests.boundary import test_delivery_contract as delivery
from tests.integration import test_call_pipeline, test_call_recording, test_stt_consumer

Domain = test_call_recording.Domain
app_role_url = test_call_recording.app_role_url
database = test_call_recording.database
store_root = test_call_recording.store_root
call_domain = test_call_recording.domain


@pytest.fixture
async def domain(call_domain: Domain, migrated_db: str) -> AsyncIterator[Domain]:
    """Контур записи ПЛЮС уборка трёх таблиц, которых конвейер не касался.

    Своя обёртка, а не правка чужой фикстуры: ``test_call_recording.domain``
    писалась под конвейер и ни кэша эмбеддингов, ни состояния индекса, ни
    конфига телефонии не трогала. Здесь все три заводятся намеренно — это
    четвёртое место очистки, вторая половина третьего и сам срок хранения, — и
    без уборки удаление тенанта упирается в внешний ключ каждой из них.

    **Это тот же дефект, что описан у ревизии ``0010``**: «удаление тенанта
    оставляло бы векторы его переписки жить в кэше уже после того, как самого
    тенанта нет». Продуктовый путь уборки — ``seed.loader._WIPE_ORDER``, и все
    три таблицы в нём есть; фикстура звонка его не зовёт, поэтому строки
    снимаются здесь.
    """
    yield call_domain
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        for statement in (
            "delete from app.embed_cache where tenant_id = %s",
            "delete from app.index_state where tenant_id = %s",
            "delete from app.telephony_config where tenant_id = %s",
        ):
            admin.execute(statement, (call_domain.tenant_id,))


attach_a_recording = test_stt_consumer.attach_a_recording
deps_with = test_stt_consumer.deps_with
state_of = test_stt_consumer.state_of
GoldenStt = test_call_pipeline.GoldenStt
corpus_of = test_call_pipeline.corpus_of
feed_rows = test_call_pipeline.feed_rows

REPO: Final[Path] = Path(__file__).resolve().parents[3]
DEFERRED: Final[Path] = REPO / ".planning" / "phases" / "09-telephony" / "deferred-items.md"
BACKEND_SRC: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Операция, ИСПОЛНЯЮЩАЯ 152-ФЗ, и её модуль-владелец. Определение вызовом не
#: является — отсюда исключение владельца у прибора вызывающих.
RETENTION_ENTRY: Final = "erase_expired_recordings"
RETENTION_OWNER: Final = "app/telephony/retention.py"

#: Канарейка прибора: имя, которое зовёт только собственный модуль.
RETENTION_INTERNAL_ONLY: Final = "expired_recordings"

#: Заголовок раздела письменного закрытия долга. СТРУКТУРНЫЙ маркер, а не слово
#: «закрыт»: слово живёт в прозе всякой открытой записи («почему НЕ закрыто этим
#: планом»), и проверка на него была бы зелена на долге, который никто не
#: закрывал.
DEBT_CLOSED_MARKER: Final = "### ЗАКРЫТО"

#: Остаточные ограничения, вынесенные ОТДЕЛЬНЫМИ записями при закрытии
#: ``D-09-19``. Слитые в одну они были бы закрыты наполовину, и половина
#: потерялась бы молча.
RESIDUAL_DEBTS: Final = ("D-09-28", "D-09-29")

#: Дорожка золотого набора, которой строится обстановка. Та же, что у сквозного
#: узла ``09-09``: обстановка обязана быть ПРОДУКТОВОЙ, а не выдуманной здесь.
TRACK: Final = "one-side-client-01"

#: Версия ключа кэша. Значение безразлично — предмет узла в том, что строка
#: кэша УДАЛЕНА по хэшу ТЕКСТА, а не в том, какой моделью она посчитана.
CACHE_MODEL_VERSION: Final = "deepvk/USER2-base@768"

CACHE_DIM: Final = 768

#: Подпись расшифровки для ПРЯМЫХ вызовов писателя (перепрогон и опоздавший
#: воркер). Четыре поля — те же, что несёт строка версии ``app.call_transcript``.
#: Значения безразличны: предмет узлов ниже в том, что писатель делает с
#: СОСТОЯНИЕМ звонка, а не в том, чем разговор распознан.
LATE_MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a83",
    quantization="fp32",
    package_version="onnx-asr-0.12.0",
)

#: Текст реплики. **Непустой намеренно.** Пустая расшифровка в состоянии
#: ``done`` отвергается РАНЬШЕ (``EmptyTranscriptIsNotDone``), и узел на
#: опоздавшем писателе покраснел бы НЕ ТЕМ отказом — то есть доказывал бы
#: проверку, которой не занимается.
LATE_TEXT: Final = "приёмку переносим на двадцатое, договорились"


def late_tracks() -> tuple[RecognisedTrack, ...]:
    """Дорожка воркера, вернувшегося с распознаванием. Одна, сторона клиента.

    Собирается объектами продукта (``RecognisedTrack``/``RecognisedReply``/
    ``RecognisedModel``), а не вставкой в таблицы: предмет узлов — путь
    ПИСАТЕЛЯ, и обойти его своей вставкой значило бы проверить свою вставку.
    """
    words = LATE_TEXT.split()
    return (
        RecognisedTrack(
            side="client",
            author=None,
            model=LATE_MODEL,
            replies=(
                RecognisedReply(
                    side="client",
                    ts_from=1.5,
                    ts_to=7.25,
                    text=LATE_TEXT,
                    tokens=tuple(
                        RecognisedToken(text=word, at=1.5 + index * 0.4)
                        for index, word in enumerate(words)
                    ),
                ),
            ),
        ),
    )


def text_digest(text: str) -> bytes:
    """``sha256`` текста в UTF-8 — ТА ЖЕ формула, что у писателя кэша.

    Повторена, а не импортирована: ``corecrm_worker.embed_cache`` живёт в другом
    дереве и бэкендом не импортируется (``D-16``). Совпадение формул держит
    отдельный узел ниже — он читает исходник воркера.
    """
    return hashlib.sha256(text.encode("utf-8")).digest()


async def transcribe(database_: Database, domain_: Domain, trigger: Any) -> None:
    """Расшифровка ПРОДУКТОВЫМ консюмером — не своей вставкой в таблицы."""
    from corecrm.adapters import stt_consumer

    outcome = await stt_consumer.transcribe_one(trigger, deps_with(database_, GoldenStt([TRACK])))
    assert outcome is stt_consumer.SttOutcome.RECORDED, outcome


async def span_texts(database_: Database, domain_: Domain) -> list[str]:
    """Тексты фрагментов звонка — то, что писатель кэша и эмбеддит."""
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select s.text from public.content_span s"
            " where s.tenant_id = %s and s.source_kind = 'call' order by s.ord",
            (str(domain_.tenant_id),),
        )
        return [str(row[0]) for row in await cursor.fetchall()]


async def warm_the_cache(database_: Database, domain_: Domain) -> int:
    """Наполнить ``app.embed_cache`` строками ПО ТЕКСТАМ фрагментов звонка.

    Наполняет узел, а не воркер, и это объявлено: считать эмбеддинги здесь нечем
    — модель живёт в процессе воркера (``D-16``), позвать её отсюда невозможно.
    Предмет утверждения при этом сохраняется целиком: ключ строки кэша — ХЭШ
    ТЕКСТА, и попадает ли в неё настоящий вектор или нули, удалению безразлично.
    """
    texts = await span_texts(database_, domain_)
    assert texts, "фрагментов звонка нет — наполнять кэш нечем"
    vector = [0.0] * CACHE_DIM
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        for text in texts:
            await uow.execute(
                "insert into app.embed_cache (tenant_id, text_sha256, model_version, dim, vec)"
                " values (%s, %s, %s, %s, %s) on conflict do nothing",
                (str(domain_.tenant_id), text_digest(text), CACHE_MODEL_VERSION, CACHE_DIM, vector),
            )
    return len(texts)


async def cache_rows(database_: Database, domain_: Domain) -> int:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute("select count(*) from app.embed_cache")
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


async def span_rows(database_: Database, domain_: Domain) -> int:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select count(*) from public.content_span where source_kind = 'call'"
        )
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


async def transcript_rows(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> tuple[int, int]:
    """Версии и реплики — ДВА числа. Версия без реплик и реплики без версии —
    разные дефекты, и одно число их не различает."""
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        versions = await (
            await uow.execute(
                "select count(*) from app.call_transcript where call_uuid = %s", (str(call_uuid),)
            )
        ).fetchone()
        replies = await (
            await uow.execute(
                "select count(*) from app.call_reply r join app.call_transcript t"
                " on t.id = r.transcript_id where t.call_uuid = %s",
                (str(call_uuid),),
            )
        ).fetchone()
    assert versions is not None and replies is not None
    return int(versions[0]), int(replies[0])


async def current_version_of(
    database_: Database, domain_: Domain, call_uuid: uuid.UUID
) -> uuid.UUID:
    """Адрес ТЕКУЩЕЙ версии расшифровки. Утверждает заодно, что она ровно одна.

    Две текущие версии — это дефект, который число версий не различает: строк
    станет две, и обе будут «текущими» для корпусного запроса.
    """
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select id from app.call_transcript where call_uuid = %s and is_current",
            (str(call_uuid),),
        )
        rows = await cursor.fetchall()
    assert len(rows) == 1, f"текущих версий {len(rows)}, а обязана быть ровно одна"
    return uuid.UUID(str(rows[0][0]))


async def seed_index_state(database_: Database, domain_: Domain) -> int:
    """Строка состояния индекса — ТОЙ ЖЕ формой, какой её пишет воркер.

    Без строки поднимать нечего, и «epoch поднят» было бы утверждением о
    пустоте. Форма (``scope_kind``/``audience``) берётся у константы продукта:
    набранная здесь, она разошлась бы с воркером молча, и бамп попадал бы в
    строку, которой воркер не читает.
    """
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        await uow.execute(
            "insert into app.index_state"
            " (tenant_id, scope_kind, scope_id, audience, epoch, chunker_version)"
            " values (%s, %s, %s, %s, 1, %s)"
            " on conflict (tenant_id, scope_kind, scope_id, audience) do nothing",
            (
                str(domain_.tenant_id),
                RETENTION_INDEX_SCOPE,
                str(domain_.client_id),
                RETENTION_INDEX_AUDIENCE,
                ACTIVE_CHUNKER_VERSION,
            ),
        )
    return await epoch_of(database_, domain_)


async def epoch_of(database_: Database, domain_: Domain) -> int:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select epoch from app.index_state where scope_kind = %s and scope_id = %s"
            " and audience = %s",
            (RETENTION_INDEX_SCOPE, str(domain_.client_id), RETENTION_INDEX_AUDIENCE),
        )
        row = await cursor.fetchone()
    assert row is not None, "строки состояния индекса нет — поднимать нечего"
    return int(row[0])


async def configure(database_: Database, domain_: Domain, *, retention_days: int) -> None:
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        await uow.execute(
            "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
            " values (%s, %s, %s) on conflict (tenant_id) do update"
            " set retention_days = excluded.retention_days",
            (str(domain_.tenant_id), "Разговор записывается.", retention_days),
        )


def age_the_call(owner_dsn: str, call_uuid: uuid.UUID, *, days: int) -> None:
    """Сделать звонок ровно ``days`` дней от роду. Ролью ВЛАДЕЛЬЦА.

    ``started_at`` продукту не правится: колонка не входит в колоночный
    ``grant update`` ревизии ``0031`` намеренно — время начала есть тождество
    строки, и приложение его менять не вправе (попытка отвечает
    ``permission denied for table call``). Состаривание поэтому идёт мимо
    приложения, и это честнее, чем расширять грант ради обстановки узла.

    **Возраст ставится АБСОЛЮТНЫЙ, а не вычитается из текущего**, и это находка
    первой же редакции: фикстура ``stasis_start_leg_a`` несёт ``creationtime``
    марта 2026 года, то есть звонок рождается уже полугодовалым. Вычитание дало
    бы возраст «190 + сколько попросили», и узел на сроке 90 дней покраснел бы
    при исправном продукте — то есть мерил бы фикстуру, а не правило.
    """
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        conn.execute(
            "update app.call set started_at = now() - make_interval(days => %s) where id = %s",
            (days, call_uuid),
        )


def audit_rows(owner_dsn: str, call_uuid: uuid.UUID) -> int:
    """Строк аудита по этой строке звонка. Смотрит ВЛАДЕЛЕЦ — журнал не его дело.

    ``audit.change_log`` прикладной роли на чтение не выдан вовсе: журнал
    показывается лентой действий, а не запросом из приложения.
    """
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        row = conn.execute(
            "select count(*) from audit.change_log where row_id = %s", (call_uuid,)
        ).fetchone()
    assert row is not None
    return int(row[0])


class Ready:
    """Звонок с записью, расшифровкой, фрагментами и тёплым кэшем."""

    def __init__(self, call_uuid: uuid.UUID, content_hash: str, replies: int, spans: int) -> None:
        self.call_uuid = call_uuid
        self.content_hash = content_hash
        self.replies = replies
        self.spans = spans


async def ready_call(
    database_: Database, domain_: Domain, root: Path, *, payload: bytes = b"retention-sample"
) -> Ready:
    """Всё четыре места НЕПУСТЫ — продуктовой цепочкой целиком."""
    trigger = await attach_a_recording(database_, domain_, root, payload=payload)
    await transcribe(database_, domain_, trigger)
    await warm_the_cache(database_, domain_)
    async with cli._ingest_uow(database_, domain_.tenant_id) as uow:
        cursor = await uow.execute(
            "select recording_sha256 from app.call where id = %s", (str(trigger.call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None and row[0] is not None
    versions, replies = await transcript_rows(database_, domain_, trigger.call_uuid)
    assert versions == 1, versions
    return Ready(trigger.call_uuid, str(row[0]), replies, await span_rows(database_, domain_))


# ===========================================================================
# 1. «Сначала есть, потом нет» — обе половины в ОДНОМ узле
# ===========================================================================


@pytest.mark.slow
@pytest.mark.db
async def test_the_erasure_reaches_all_four_places_and_the_feed_row_stays(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Четыре непустоты, удаление, четыре пустоты и сохранная строка ленты.

    Шаг «сначала есть» несущий: без него все четыре утверждения ниже зелены на
    контуре, где записи не было никогда. Спан при этом утверждается В КОРПУСЕ —
    тем же запросом, которым его берёт ASK, — а не только наличием строки в
    таблице: фрагмент, выпавший из соединения с текущей версией, лежит в таблице
    и в корпус не попадает.

    **У третьего места ДВА утверждения, и это НАХОДКА ПРОБЫ, а не симметрия.**
    Первая редакция узла проверяла пустоту корпуса и только её. Проба 3a
    («не удалять спаны») оставила узел зелёным на этом утверждении и покраснела
    в самом конце, на числе отчёта: запрос корпуса соединяется с ТЕКУЩЕЙ версией
    расшифровки (``s.ord between t.ord_from and t.ord_to``), а версия к тому
    моменту уже удалена местом 2 — значит спаны выпадают из корпуса ПО ЧУЖОЙ
    ПРИЧИНЕ и выглядят удалёнными, оставаясь в таблице. Строки при этом несут
    текст разговора и видны всякому, кто спросит таблицу напрямую.

    Поэтому третье место утверждается ДВАЖДЫ: строк нет в ``content_span`` и
    фрагментов нет в корпусе. Первое ловит несделанное удаление, второе — живой
    store; ни одно не выводится из другого.
    """
    await configure(database, domain, retention_days=30)
    ready = await ready_call(database, domain, store_root)
    epoch_before = await seed_index_state(database, domain)
    store = FileDocumentStore(store_root)

    # ---- шаг 1: ВСЕ ЧЕТЫРЕ НЕПУСТЫ
    assert store.exists(domain.tenant_id, ready.content_hash), (
        "байтов нет — удалять нечего, узел холост"
    )
    versions, replies = await transcript_rows(database, domain, ready.call_uuid)
    assert (versions, replies) == (1, ready.replies), (versions, replies)
    corpus = await corpus_of(database, domain)
    assert len(corpus) == ready.spans > 0, (len(corpus), ready.spans)
    assert await cache_rows(database, domain) == ready.spans, "кэш не наполнен"

    # ---- шаг 2: удаление по сроку
    age_the_call(migrated_db, ready.call_uuid, days=31)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        erased = await erase_expired_recordings(uow, store, now=None)
    assert len(erased) == 1, erased
    outcome = erased[0]

    # ---- шаг 3: ВСЕ ЧЕТЫРЕ ПУСТЫ, каждое своим утверждением
    assert not store.exists(domain.tenant_id, ready.content_hash), (
        "МЕСТО 1 (байты): файл по адресу от хэша на месте — запись удалена только "
        "в базе, а разговор по-прежнему лежит на диске контура"
    )
    versions, replies = await transcript_rows(database, domain, ready.call_uuid)
    assert (versions, replies) == (0, 0), (
        f"МЕСТО 2 (транскрипт): версий {versions}, реплик {replies} — текст "
        "удалённого разговора остался в базе"
    )
    assert await span_rows(database, domain) == 0, (
        f"МЕСТО 3 (индекс, строки): фрагментов звонка в public.content_span "
        f"{await span_rows(database, domain)} — текст удалённого разговора остался "
        "в таблице, из которой индексатор собирает корпус"
    )
    assert await corpus_of(database, domain) == [], (
        "МЕСТО 3 (индекс, корпус): фрагменты звонка по-прежнему видны запросом "
        "ASK — удалённая запись продолжит находиться поиском"
    )
    assert await epoch_of(database, domain) == epoch_before + 1, (
        f"МЕСТО 3 (индекс, epoch): {await epoch_of(database, domain)} против "
        f"{epoch_before} — у клиента может жить уже собранный store, и он ответит "
        "по корпусу, которого больше нет"
    )
    assert await cache_rows(database, domain) == 0, (
        "МЕСТО 4 (кэш): строки app.embed_cache по хэшам текста удалённых реплик "
        "остались — производное от разговора пережило сам разговор"
    )

    # ---- и строка ленты ОСТАЛАСЬ: звонок был
    rows = await feed_rows(database, domain)
    assert len(rows) == 1, f"строк ленты {len(rows)}: удаление тронуло ленту"
    assert await state_of(database, domain, ready.call_uuid) == STATE_AFTER_DELETION

    assert outcome.spans_removed == ready.spans, outcome
    assert outcome.cache_rows_removed == ready.spans, outcome
    assert outcome.bytes_removed is True, outcome
    assert outcome.epochs_bumped == 1, outcome


# ===========================================================================
# 2. Срок — КОНФИГ тенанта, а не константа продукта
# ===========================================================================


@pytest.mark.slow
@pytest.mark.db
async def test_two_tenants_with_different_terms_lose_different_calls(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Удаляется ровно то, что вышло ЗА СВОЙ срок.

    Два тенанта, два срока, один возраст звонка. Узел на одном тенанте зелен и у
    продукта, где срок — константа: константа тоже «сработала бы» на звонке
    старше неё.
    """
    await configure(database, domain, retention_days=30)
    ready = await ready_call(database, domain, store_root)
    age_the_call(migrated_db, ready.call_uuid, days=45)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        due = await expired_recordings(uow, now=None)
    assert due == (ready.call_uuid,), due

    await configure(database, domain, retention_days=90)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        not_due = await expired_recordings(uow, now=None)
    assert not_due == (), (
        f"звонок объявлен просроченным при сроке 90 дней и возрасте 45: {not_due}. "
        "Срок берётся не из конфига тенанта"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_tenant_without_a_term_loses_nothing(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Нет конфига — нет срока — нет удаления, и это ЯВНОЕ поведение.

    Умолчание сроком было бы решением за заказчика, принятым молча: продукт
    удалил бы записи тенанта, который срока не назначал. Отсутствие строки
    конфига означает «канал не настроен», а не «хранить ноль дней».
    """
    ready = await ready_call(database, domain, store_root)
    age_the_call(migrated_db, ready.call_uuid, days=3650)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        due = await expired_recordings(uow, now=None)
    assert due == (), (
        f"звонок тенанта БЕЗ конфига телефонии объявлен просроченным: {due}. "
        "Продукт назначил срок хранения за заказчика"
    )


# ===========================================================================
# 3. Идемпотентность и границы
# ===========================================================================


@pytest.mark.slow
@pytest.mark.db
async def test_the_erasure_spares_the_file_of_the_same_hash_in_the_neighbour_contour(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Удаление по сроку снимает файл ЭТОГО контура; файл соседа того же хэша цел.

    Граница ``D-09-20`` прежде была названа в докстроке модуля и не закрыта:
    корень хранилища был один на контур, RLS показывал проверке ссылок только
    свой тенант, и совпавшие у двух тенантов байты удалялись по сроку одного.
    Теперь каталог тенанта — первая ступень пути (план ``12.1-07``), и тенант
    байтов берётся из СТРОКИ звонка.
    """
    await configure(database, domain, retention_days=30)
    ready = await ready_call(
        database, domain, store_root, payload=b"retention-shared-with-neighbour"
    )
    store = FileDocumentStore(store_root)
    neighbour = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
    with store.staging() as temp:
        temp.write_bytes((store_root / path_for(domain.tenant_id, ready.content_hash)).read_bytes())
        store.put(neighbour, temp, ready.content_hash)

    age_the_call(migrated_db, ready.call_uuid, days=31)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        erased = await erase_expired_recordings(uow, store, now=None)

    assert [outcome.bytes_removed for outcome in erased] == [True], erased
    assert not store.exists(domain.tenant_id, ready.content_hash), (
        "файл контура, чей срок вышел, остался на диске"
    )
    assert store.exists(neighbour, ready.content_hash), (
        "удаление по сроку одного контура сняло файл соседнего контура того же хэша"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_erasure_is_a_no_op_and_writes_no_second_audit_row(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Повтор не падает, ничего не меняет и не пишет второй строки аудита.

    Журнал действий бессрочен: сметание, пишущее строку на каждый проход,
    утопило бы его тем самым событием, ради которого он ведётся.
    """
    await configure(database, domain, retention_days=30)
    ready = await ready_call(database, domain, store_root)
    await seed_index_state(database, domain)
    age_the_call(migrated_db, ready.call_uuid, days=31)
    store = FileDocumentStore(store_root)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        first = await erase_recording(uow, store, call_uuid=ready.call_uuid, now=None)
    assert first is not None and first.already_deleted is False, first

    audit_after_first = audit_rows(migrated_db, ready.call_uuid)
    epoch_after_first = await epoch_of(database, domain)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        second = await erase_recording(uow, store, call_uuid=ready.call_uuid, now=None)
    assert second is not None, "повторное удаление отказало на уже удалённой записи"
    assert second.already_deleted is True, second
    assert (second.spans_removed, second.cache_rows_removed, second.versions_removed) == (0, 0, 0)

    audit_after_second = audit_rows(migrated_db, ready.call_uuid)
    assert audit_after_second == audit_after_first, (
        f"второй проход написал строку аудита: {audit_after_second} против "
        f"{audit_after_first}. Журнал бессрочен, и сметание по расписанию утопило "
        "бы его строкой на каждый проход"
    )
    assert await epoch_of(database, domain) == epoch_after_first, (
        "второй проход поднял epoch: каждое сметание заставляло бы воркера "
        "пересобирать store клиента заново"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_bytes_shared_with_a_living_call_are_kept_and_the_outcome_says_so(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """Хранилище АДРЕСУЕТСЯ СОДЕРЖИМЫМ, и два звонка могут делить один файл.

    Снять байты, на которые ссылается ЖИВАЯ запись, значило бы удалить чужой
    разговор — молча и по сроку, который к нему не относится. Исход называет
    число оставшихся ссылок, а не молчит: «байты не удалены» без причины
    неотличимо от «удаление не сработало».
    """
    await configure(database, domain, retention_days=30)
    first = await ready_call(database, domain, store_root)

    # Второй звонок ТЕХ ЖЕ байтов. Своя строка, свой адрес — общий файл.
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        await uow.execute(
            "insert into app.call (id, tenant_id, call_id, direction, counterpart,"
            " started_at, transcript_state, recording_sha256)"
            " values (%s, %s, %s, 'in', %s, now(), 'queued', %s)",
            (
                str(uuid.uuid4()),
                str(domain.tenant_id),
                f"twin-{uuid.uuid4().hex[:12]}",
                "+74999999102",
                first.content_hash,
            ),
        )

    age_the_call(migrated_db, first.call_uuid, days=31)
    store = FileDocumentStore(store_root)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        erased = await erase_recording(uow, store, call_uuid=first.call_uuid, now=None)

    assert erased is not None
    assert erased.bytes_removed is False, erased
    assert erased.bytes_kept_for == 1, (
        f"число живых ссылок на те же байты не названо: {erased.bytes_kept_for}"
    )
    assert store.exists(domain.tenant_id, first.content_hash), (
        "байты удалены при живой второй ссылке — у второго звонка запись пропала "
        "по чужому сроку хранения"
    )
    # Транскрипт, индекс и кэш при этом ВСЁ РАВНО очищены: они принадлежат
    # ЭТОМУ звонку, а не байтам.
    assert erased.spans_removed > 0, erased
    assert await state_of(database, domain, first.call_uuid) == STATE_AFTER_DELETION


# ===========================================================================
# 4. Писатель расшифровки, пришедший ПОСЛЕ сметания
# ===========================================================================


@pytest.mark.slow
@pytest.mark.db
async def test_the_sweep_takes_a_call_whose_worker_still_holds_the_slot(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """ПРЕДПОСЫЛКА узла ниже: сметание берёт звонок, которым воркер ЗАНЯТ.

    Выборка ``retention._EXPIRED_SQL`` отбирает по состоянию ОТРИЦАНИЕМ («любое,
    кроме ``recording_deleted``»), то есть и ``transcribing`` тоже. Без этого
    факта порядок «сметание закоммитилось → писатель дописал» был бы невозможен,
    и предикат заявки писателя стерёг бы пустоту.

    Состояние ставит ПРОДУКТОВЫЙ писатель (``claim_for_transcription``), а не
    ``update`` по месту: узел, поставивший состояние своим запросом, доказывал
    бы свой запрос. Между заявкой консюмера и записью стоит обращение к воркеру
    длиной до сорока минут (``TranscribeDeps``) — сметание успевает пройти
    целиком.
    """
    await configure(database, domain, retention_days=30)
    trigger = await attach_a_recording(database, domain, store_root)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        assert await claim_for_transcription(uow, call_uuid=trigger.call_uuid) is True
    assert await state_of(database, domain, trigger.call_uuid) == STATE_WHILE_TRANSCRIBING

    age_the_call(migrated_db, trigger.call_uuid, days=31)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        due = await expired_recordings(uow, now=None)

    assert due == (trigger.call_uuid,), (
        f"звонок, которым воркер занят прямо сейчас, сметанию не виден: {due}. "
        "Тогда порядка «сметание прошло, пока шёл воркер» не существовало бы — а "
        "он существует, и предикат заявки писателя стоит ровно ради него"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_writer_arriving_after_the_sweep_is_refused_and_returns_nothing_to_the_index(
    database: Database, domain: Domain, store_root: Path, migrated_db: str
) -> None:
    """**V-6. Опоздавший писатель НЕ воскрешает удалённые по закону ПДн.**

    Порядок законен во времени: между заявкой консюмера и записью стоит
    обращение к воркеру длиной до сорока минут, а выборка сметания берёт звонок
    в любом состоянии, кроме ``recording_deleted`` (узел-предпосылка выше).
    Значит сметание успевает закоммититься ПЕРЕД тем, как писатель вернётся с
    текстом.

    Без предиката состояния у заявки писатель переводит ``recording_deleted`` →
    ``done``, кладёт реплики со словами разговора в ``app.call_reply`` и спаны в
    ``public.content_span`` — то есть **возвращает удалённые по закону
    персональные данные В ИНДЕКС**, а ``transcript_state`` при этом говорит
    «расшифрован». Штраф по ст. 13.11 КоАП в редакции с 30.05.2025 — до 700 тыс.
    руб. для юридических лиц.

    **Форма «сначала есть, потом нет», и первая половина несущая.** Без неё все
    утверждения о пустоте зелены на контуре, где текста не было никогда, — это
    дословный урок ``09-11``. Числа непустоты сняты ПРОДУКТОВОЙ цепочкой
    (``ready_call``), а не назначены здесь: они же и говорят, сколько строк
    положил бы опоздавший писатель, если бы ему не отказали.

    **Фактов четыре, и ни один не следует из другого.** Отказ мог бы случиться
    ПОСЛЕ вставок; вставки реплик могли бы случиться без вставок спанов (реплики
    несут СЛОВА разговора, и проверка одних только спанов зелена у писателя,
    положившего реплики и не дошедшего до нарезки); состояние могло бы сдвинуться
    независимо от обоих.
    """
    await configure(database, domain, retention_days=30)
    ready = await ready_call(database, domain, store_root)
    store = FileDocumentStore(store_root)

    # ---- шаг 1: СНАЧАЛА ЕСТЬ. Текст разговора лежит во всех своих местах.
    versions, replies = await transcript_rows(database, domain, ready.call_uuid)
    assert (versions, replies) == (1, ready.replies), (versions, replies)
    assert ready.replies > 0, "реплик не записано — узел холост на второй половине"
    assert ready.spans > 0, "фрагментов не записано — узел холост на первой половине"
    assert await span_rows(database, domain) == ready.spans
    assert store.exists(domain.tenant_id, ready.content_hash), (
        "байтов нет — сметанию нечего сметать"
    )

    # ---- шаг 2: сметание по сроку ЗАКОММИТИЛОСЬ, пока шёл воркер
    age_the_call(migrated_db, ready.call_uuid, days=31)
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        erased = await erase_expired_recordings(uow, store, now=None)
    assert len(erased) == 1, erased
    assert erased[0].spans_removed == ready.spans, erased[0]
    assert await state_of(database, domain, ready.call_uuid) == STATE_AFTER_DELETION

    # ---- шаг 3: воркер вернулся с текстом. ЧЕТЫРЕ факта.
    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        with pytest.raises(RecordingAlreadyErased):
            await record_transcript(
                uow,
                tenant_id=domain.tenant_id,
                call_uuid=ready.call_uuid,
                tracks=late_tracks(),
                transcript_state=TRANSCRIPT_STATE_DONE,
            )

    assert await span_rows(database, domain) == 0, (
        f"фрагментов звонка {await span_rows(database, domain)} при ожидаемых нуле: "
        "опоздавший писатель вернул в индекс текст, который контур обязался забыть"
    )
    assert await corpus_of(database, domain) == [], (
        "фрагменты звонка снова видны запросом ASK — удалённая по закону запись "
        "опять находится поиском"
    )
    versions, replies = await transcript_rows(database, domain, ready.call_uuid)
    assert (versions, replies) == (0, 0), (
        f"версий {versions}, реплик {replies} при ожидаемых нуле: реплики несут "
        "СЛОВА разговора, и одна их строка — это те же персональные данные"
    )
    assert await state_of(database, domain, ready.call_uuid) == STATE_AFTER_DELETION, (
        "состояние сдвинулось с «запись удалена»: карточка сказала бы «расшифрован» "
        "про разговор, текста которого больше нет нигде"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_rerun_of_a_done_call_still_lays_a_new_version(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """КАНАРЕЙКА ЗАКОННОСТИ ПЕРЕПРОГОНА. Зелена ДО правки и обязана быть ПОСЛЕ.

    Узел стоит здесь не ради перепрогона — его доказывает
    ``test_transcript_versions``, — а ради ФОРМЫ предиката заявки писателя.
    Предикат обязан быть ОТРИЦАНИЕМ («что угодно, кроме удалённой по закону
    записи»), а не белым списком разрешённых состояний: белый список запретил бы
    перепрогон из ``done``, то есть ровно то, ради чего построена версионность
    транскрипта (``09-08``, блокирующая задача А) — выданная наружу ссылка на
    фрагмент обязана резолвиться и после переделки.

    Проба срывом снята и записана в ``09-17-SUMMARY.md``: подмена предиката на
    белый список без ``done`` красит ИМЕННО этот узел.
    """
    ready = await ready_call(database, domain, store_root)
    assert await state_of(database, domain, ready.call_uuid) == TRANSCRIPT_STATE_DONE
    first = await current_version_of(database, domain, ready.call_uuid)

    async with cli._ingest_uow(database, domain.tenant_id) as uow:
        redone = await record_transcript(
            uow,
            tenant_id=domain.tenant_id,
            call_uuid=ready.call_uuid,
            tracks=late_tracks(),
            transcript_state=TRANSCRIPT_STATE_DONE,
        )

    assert redone.redone is True, "перепрогон не помечен redone"
    versions, _replies = await transcript_rows(database, domain, ready.call_uuid)
    assert versions == 2, f"версий {versions}: перепрогон новой строки не положил"
    current = await current_version_of(database, domain, ready.call_uuid)
    assert current == redone.transcript_id, (current, redone.transcript_id)
    assert current != first, "признак текущей остался на ПРЕЖНЕЙ версии"
    assert await state_of(database, domain, ready.call_uuid) == TRANSCRIPT_STATE_DONE


# ===========================================================================
# 5. Границы, объявленные УЗЛОМ, а не умолчанием
# ===========================================================================


def test_retention_reaches_every_track_of_the_call_and_not_only_its_address() -> None:
    """``D-09-14`` закрыт планом ``12.1-13``: удаление по сроку доходит до ВСЕХ дорожек.

    Прежний узел этого места утверждал, что адрес записи у звонка ОДИН, и требовал
    переписать удаление в день, когда появится второй. Он появился — строки
    ``app.call_track`` (ревизия ``0049``), — и три запроса удаления обязаны их знать:
    чтение адресов звонка, снятие строк дорожек и подсчёт живых ссылок на тот же хэш.
    Журнал действий бессрочен: адрес, живущий только в ``app.action_log.params``, оставил
    бы байты второй дорожки в хранилище после срока хранения — молча. Поведение держит
    ``test_call_tracks.py::test_retention_takes_both_legs_off_the_volume_and_the_rows``.
    """
    from corecrm.app.telephony import retention

    for name in ("_TRACKS_SQL", "_DROP_TRACKS_SQL", "_REFERENCES_SQL"):
        assert "app.call_track" in str(getattr(retention, name, "")), (
            f"retention.{name} не знает дорожек звонка: второе плечо переживёт срок хранения"
        )
    source = (BACKEND_SRC / "app" / "telephony" / "retention.py").read_text("utf-8")
    assert "D-09-14" in source, "модуль не называет долг, которым закрыта его полнота"


def test_the_fourth_place_is_the_embedding_cache_and_the_answer_cache_does_not_exist() -> None:
    """Четвёртое место — ``embed_cache``, и это записано В ДОКСТРОКЕ модуля.

    Без записи следующий читатель потратит день на поиск несуществующего кэша
    ОТВЕТОВ. Узел проверяет не наличие слов, а наличие ССЫЛКИ на узел, который
    отсутствие того кэша утверждает.
    """
    source = (BACKEND_SRC / "app" / "telephony" / "retention.py").read_text("utf-8")
    assert "embed_cache" in source, source[:200]
    assert "test_answer_cache_is_off" in source, (
        "докстрока не ссылается на узел, проверяющий ОТСУТСТВИЕ кэша ответов"
    )


def test_the_cache_key_formula_is_the_one_the_worker_writes_with() -> None:
    """Формула ключа кэша — ``sha256`` текста в UTF-8, и домов у неё два.

    Бэкенд воркера не импортирует (``D-16``), поэтому согласие держится узлом, а
    не типом: разойдись формулы — удаление чистило бы строки, которых нет, и
    молчало бы об оставшихся.
    """
    worker = (REPO / "worker" / "src" / "corecrm_worker" / "embed_cache.py").read_text("utf-8")
    assert 'hashlib.sha256(text.encode("utf-8")).digest()' in worker, (
        "писатель кэша считает ключ иначе — удаление по хэшу текста промахнётся"
    )
    source = (BACKEND_SRC / "app" / "telephony" / "retention.py").read_text("utf-8")
    assert "sha256" in source and "UTF8" in source, source[:200]


def test_the_sweep_of_retention_is_executed_and_not_merely_written() -> None:
    """V-12. У сметания сроков ЕСТЬ продуктовый вызывающий — то есть закон исполняется.

    **Инверсия снятой канарейки, и она встала ОДНОЙ правкой с её снятием.**
    Прежний узел утверждал ОТСУТСТВИЕ вызывающего и предписывал свою судьбу
    дословно: «у сметания сроков появился вызывающий: ['cli.py']. Закройте
    D-09-19 письменно и снимите этот узел вместе с ним». Он сделан ровно это, и
    заглушать его ``skip``-ом было нельзя: пропущенный узел считается пройденным.

    **Этот краснеет в день, когда вызывающего уберут**, — то есть охраняет
    ИСПОЛНЕНИЕ закона, а не факт его написания. Цена красного названа числом:
    записи звонков не удаляются НИКОГДА при честном «90 дней» на вкладке
    «Телефония» (ст. 13.11 КоАП, до 700 тыс. руб. для юридических лиц с
    30.05.2025).

    Прибор берётся у гейта ПОСТАВКИ третьим пользователем, а не копируется
    третьим экземпляром. Дом утверждений «сервис объявлен в поставке» — тот,
    другой файл; здесь утверждается ИСПОЛНЕНИЕ операции домена. Разбором, а не
    поиском подстроки: снятая канарейка искала имя ТЕКСТОМ и засчитала бы
    докстроку, комментарий и строку учёта за вызов.
    """
    callers = delivery.product_callers(RETENTION_ENTRY, owner=RETENTION_OWNER)
    assert callers, (
        f"у `{RETENTION_ENTRY}` нет ни одного продуктового вызывающего: записи звонков "
        f"не удаляются по сроку НИКОГДА, а вкладка «Телефония» честно показывает "
        f"объявленный срок. 152-ФЗ исполняется функцией, которую никто не зовёт"
    )
    assert DEFERRED.exists(), f"нет {DEFERRED}: учёт отложенного вести негде"
    text = DEFERRED.read_text("utf-8")
    assert "## D-09-19" in text, "записи D-09-19 в учёте нет"
    section = text.split("## D-09-19", 1)[1].split("\n## ", 1)[0]
    assert DEBT_CLOSED_MARKER in section, (
        f"в записи D-09-19 нет раздела «{DEBT_CLOSED_MARKER}»: долг закрыт КОДОМ и не закрыт "
        "ПИСЬМЕННО. Следующий читатель учёта увидит открытую запись про механизм, который "
        "уже работает, и заведёт вторую — ровно тот класс дефекта, ради которого весь этот "
        "файл и ведётся"
    )
    for residual in RESIDUAL_DEBTS:
        assert f"## {residual}" in text, (
            f"остаточное ограничение {residual} не объявлено записью: половина, потерянная "
            f"молча при закрытии соседней, — это то, из-за чего учёт и заведён"
        )


def test_the_prober_of_the_sweep_is_silent_where_there_is_no_caller() -> None:
    """Канарейка прибора В ЭТОМ файле: имя без вызывающего возвращает ПУСТО.

    Узел выше зелен у прибора, который считает ОПРЕДЕЛЕНИЯ вместо вызовов, — и
    тогда он утверждает «функция написана», то есть ровно то, что утверждал
    снятый предшественник. Канарейка стоит здесь, а не только в доме прибора,
    потому что читатель этого файла пришёл за 152-ФЗ и не обязан ходить за
    доказательством зоркости прибора в чужой модуль.

    Роль имени без продуктового вызывающего играет ``expired_recordings``: его
    зовёт ТОЛЬКО собственный модуль (``erase_expired_recordings`` строкой
    ниже), и ни один план объёма этого не меняет.
    """
    assert delivery.product_callers(RETENTION_INTERNAL_ONLY, owner=RETENTION_OWNER) == {}, (
        f"прибор нашёл продуктовых вызывающих у `{RETENTION_INTERNAL_ONLY}`, которых "
        f"быть не должно: он считает не вызовы, и V-12 не стережёт ничего"
    )


LEGAL_BOUNDARY: Final[Path] = (
    REPO / ".planning" / "phases" / "09-telephony" / "09-LEGAL-BOUNDARY.md"
)


def test_the_boundary_of_competence_is_declared_in_the_tree_and_not_in_correspondence() -> None:
    """Граница компетенции объявлена ДОКУМЕНТОМ ФАЗЫ, а не устно.

    Продукт не даёт правовой оценки — он объявляет границу своей компетенции.
    Утверждение, живущее в переписке, не находится тем, кто через полгода откроет
    дерево; поэтому проверяется файл, а не намерение.

    Четыре части обязательны и проверяются ПОРОЗНЬ:

    1. что проверено ФАКТИЧЕСКИ (цифры штрафа и дата вступления);
    2. что НЕ проверено — тремя названными вопросами, а не одной оговоркой;
    3. уровень уверенности правовой части — **LOW**, объявленный, а не выведенный;
    4. ссылка на экранную половину того же утверждения (план ``09-14``).

    Документ без третьей части читается как заключение; без четвёртой — как
    примечание, которое до пользователя не доедет.
    """
    assert LEGAL_BOUNDARY.exists(), f"нет {LEGAL_BOUNDARY}: граница объявлена негде"
    text = LEGAL_BOUNDARY.read_text("utf-8")

    assert "не юридическая консультация" in text, "документ не отказывается от правовой оценки"
    assert "проверка юристом" in text, "не названо, кто закрывает вопрос до первого заказчика"

    # 1. Проверенное — числом и датой, а не словом «проверено».
    assert "420-ФЗ" in text and "30.05.2025" in text, "не названы закон и дата вступления"
    assert "700" in text, "не названа верхняя граница штрафа"

    # 2. Непроверенное — ТРИ разных вопроса. Один общий («правовые вопросы не
    #    проверялись») снял бы вопрос у читателя вместо того, чтобы его поставить.
    for question in ("основани", "сроки хранения", "биометри"):
        assert question in text, f"в списке непроверенного нет вопроса про «{question}»"

    # 3. Уверенность — ОБЪЯВЛЕННАЯ. «LOW» в тексте, а не вывод читателя.
    assert "LOW" in text, "уровень уверенности правовой части не объявлен"

    # 4. Экранная половина названа планом, который её кладёт.
    assert "09-14" in text, "нет ссылки на план, кладущий экранную строку границы"
    assert "41-ФЗ" in text, (
        "два ограничения не разведены: 41-ФЗ — граница ПОСТАВКИ и к телефонии не "
        "относится, и через фазу их сведут в одно"
    )


def test_the_outcome_names_every_one_of_the_four_places_by_its_own_number() -> None:
    """Исход несёт ЧЕТЫРЕ числа, а не одно «удалено».

    Одно число отвечает «сработало», а расследованию нужно «что именно
    осталось». Поля объявлены — значит отчёт сметания можно читать, не открывая
    базу.
    """
    fields = set(ErasedRecording.__dataclass_fields__)
    for name in (
        "bytes_removed",
        "versions_removed",
        "replies_removed",
        "spans_removed",
        "cache_rows_removed",
        "epochs_bumped",
    ):
        assert name in fields, (name, sorted(fields))
