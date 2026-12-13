"""Сквозная цепочка звонка: событие → запись → расшифровка → ФРАГМЕНТЫ В КОРПУСЕ.

**Узел, утверждающий, что звонок «доехал до ленты», зелен и в контуре, где
фрагментов в корпусе нет вовсе.** Фаза 8 платила за этот урок дважды (``D-08-08``
и приёмка ``08-11``): строка ленты проходит поверх мёртвой ссылки, потому что
ленту пишет ШИНА, а корпус собирает индексатор из ``public.content_span``, и эти
два места про друг друга ничего не знают. Поэтому здесь утверждаются ОБА конца, и
их независимость доказывается ПРОБОЙ: снимаем фрагменты — строка ленты остаётся
зелёной, а утверждение о корпусе краснеет.

ЧТО ЗДЕСЬ «ПРОДУКТОВАЯ ЦЕПОЧКА» И ГДЕ ПРОХОДИТ ЕЁ ГРАНИЦА
---------------------------------------------------------

Обстановка строится цепочкой целиком и без единой своей вставки: событие ARI
(фикстура ``09-02``) → ``record_call_event`` → байты портом хранилища → команда
``call.attach_recording`` ЧЕРЕЗ ШИНУ → журнал действий и ``app.outbox`` →
``stt_consumer.transcribe_one`` → писатель ``record_transcript`` → фрагменты.

Подменён РОВНО ОДИН шаг — счёт ``onnxruntime``, — и подменён честно: он живёт в
процессе воркера (``D-16``), позвать его отсюда нечем, а двойник отдаёт текст ИЗ
РАЗМЕТКИ ЗОЛОТОГО НАБОРА, то есть ровно то, что исправное распознавание обязано
вернуть. Придуманные здесь реплики мерили бы составителя. Форма и довод —
``test_document_parse.FakeParser`` дословно.

**Таймкоды реплик — НАШИ, а не из разметки**, и это названо здесь, потому что
скрывать такое дороже: манифест набора несёт текст дорожки целиком, посегментной
разметки времени в нём нет. Числа времени здесь монотонны и укладываются в
``duration_s`` дорожки — этого достаточно для того, что проверяется (порядок
реплик, адрес фрагмента), и недостаточно для утверждений о точности таймкодов.
Их проверяет замер ``09-03``, а не этот файл.

ЧЕГО ЭТОТ ФАЙЛ НЕ ДОКАЗЫВАЕТ, И ЭТО НАЗВАНО, А НЕ ОСТАВЛЕНО ЧИТАТЕЛЮ
--------------------------------------------------------------------

**Разговор двух плеч доезжает до продукта с ОДНОЙ стороной.** Одно присоединение
= одна дорожка: предикат состояния допускает присоединение единожды, значит
второе плечо адресовать нечем (остаток ``D-09-14``). Узел
``…two_legs_reach_the_product_with_one_side…`` утверждает это ПРЯМО и краснеет в
день, когда второй адрес появится, — то есть требует переписать учёт, а не молчит.

**Живого распознавания здесь нет.** Узел, который его требует, объявлен и
ПРОПУСКАЕТСЯ с названной причиной: ему нужны поднятый воркер, веса в контуре и
запись WAV в хранилище контура (``D-09-17``). Под ``CORECRM_EVAL_REQUIRE_LIVE=1``
непрогон падает, а не молчит.
"""

from __future__ import annotations

import asyncio
import re
import tomllib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm import cli
from corecrm.adapters import stt_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.adapters.stt_worker import (
    TRANSCRIBE_TIMEOUT_SECONDS,
    Transcribed,
    call_transcriber,
)
from corecrm.app.bus import CommandBus, SubjectNotFound
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.telephony.recording import (
    RECORDING_WAIT,
    STATE_AFTER_ATTACH,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_TRANSCRIBING,
    STATE_WHILE_WAITING,
    TRANSCRIPTION_WAIT,
    claim_for_transcription,
    expire_awaiting_recordings,
    release_stuck_transcription,
)
from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
)
from corecrm.cli import _contour_journal
from tests.conftest import (
    recording_absent_reason,
    recording_in_the_contour,
    resolve_service,
    service_absent_reason,
)
from tests.integration import test_call_recording, test_stt_consumer

Domain = test_call_recording.Domain
app_role_url = test_call_recording.app_role_url
database = test_call_recording.database
domain = test_call_recording.domain
store_root = test_call_recording.store_root

attach_a_recording = test_stt_consumer.attach_a_recording
counts_of = test_stt_consumer.counts_of
deps_with = test_stt_consumer.deps_with
state_of = test_stt_consumer.state_of

#: ``parents[1]`` — ``backend/tests``; ``parents[3]`` — корень репозитория.
TESTS_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
REPO: Final[Path] = Path(__file__).resolve().parents[3]

GOLDEN_MANIFEST: Final[Path] = TESTS_ROOT / "eval" / "stt_golden" / "manifest.toml"

#: Корпус клиента собирает ИНДЕКСАТОР ВОРКЕРА, и его запрос — это тот самый
#: запрос, которым фрагменты берёт ASK. Импортировать его нечем (``D-16``),
#: поэтому он читается ИЗ ИСХОДНИКА: копия, набранная здесь, зеленела бы при
#: снятом соединении в продукте — то есть проба срывом прошла бы мимо. Тот же
#: приём, что у ``tests/boundary/test_current_transcript_join.py``.
WORKER_CORPUS: Final[Path] = REPO / "worker" / "src" / "corecrm_worker" / "corpus.py"

DEFERRED: Final[Path] = REPO / ".planning" / "phases" / "09-telephony" / "deferred-items.md"

#: Последствие, которое транскрипт ОБЯЗАН нести на одной стороне. Слов второй
#: стороны в нём нет, и молчать об этом нельзя: односторонний текст, поданный
#: как разговор, читается как «второй участник ничего не сказал».
ONE_SIDE_CONSEQUENCE: Final = "Слов второй стороны в расшифровке нет."


def golden_track(track_id: str) -> dict[str, Any]:
    """Дорожка золотого набора ИЗ ЕГО РАЗМЕТКИ, а не из выдумки узла."""
    manifest = tomllib.loads(GOLDEN_MANIFEST.read_text("utf-8"))
    for entry in manifest["track"]:
        if entry["id"] == track_id:
            return dict(entry)
    raise AssertionError(f"дорожки {track_id!r} нет в манифесте набора")


def replies_of(entry: dict[str, Any]) -> tuple[RecognisedReply, ...]:
    """Реплики дорожки: ТЕКСТ из разметки, ВРЕМЯ наше и монотонное.

    Манифест несёт текст дорожки целиком; посегментной разметки времени в нём
    нет. Числа времени здесь монотонны и укладываются в ``duration_s`` — этого
    хватает порядку реплик и адресу фрагмента и не хватает утверждениям о
    точности таймкодов. Последние проверяет замер ``09-03``.
    """
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", entry["transcript"])]
    sentences = [part for part in sentences if part]
    duration = float(entry["duration_s"])
    step = duration / (len(sentences) + 1)
    side = str(entry["side"])
    return tuple(
        RecognisedReply(
            side=side,
            ts_from=round(step * index, 3),
            ts_to=round(step * (index + 1), 3),
            text=text,
            tokens=(RecognisedToken(text=text.split()[0], at=round(step * index, 3)),),
        )
        for index, text in enumerate(sentences)
    )


GOLDEN_MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a832e8560ae6d3ad0b10adc1a42ffae412b9476f25620aae4f4a508",
    quantization="fp32",
    package_version="0.12.0",
)


class GoldenStt:
    """Двойник распознавания, отдающий разметку золотого набора.

    Сторона берётся ИЗ ЗАПРОСА и сверяется с манифестом: двойник, всегда
    отвечающий ``client``, был бы зелен и у конвейера, теряющего сторону по
    дороге.
    """

    def __init__(self, track_ids: Sequence[str]) -> None:
        self.entries = [golden_track(track_id) for track_id in track_ids]
        self.calls = 0

    async def transcribe(
        self, *, tenant_id: uuid.UUID, tracks: Sequence[tuple[str, str]]
    ) -> Transcribed:
        self.calls += 1
        asked = [side for _hash, side in tracks]
        given = [str(entry["side"]) for entry in self.entries[: len(tracks)]]
        assert asked == given, f"конвейер запросил стороны {asked}, а набор несёт {given}"
        recognised = tuple(
            RecognisedTrack(
                side=str(entry["side"]),
                author=None,
                model=GOLDEN_MODEL,
                replies=replies_of(entry),
            )
            for entry in self.entries[: len(tracks)]
        )
        return Transcribed(
            tracks=recognised,
            segments_count=sum(len(track.replies) for track in recognised),
            yields=1,
            held_ms=1200,
        )


def corpus_query() -> str:
    """Запрос корпуса клиента — ЧТЕНИЕМ исходника воркера, а не копией.

    Копия, набранная здесь, осталась бы зелёной ровно в том дне, когда продукт
    перестанет соединяться с текущей версией расшифровки, — то есть проба
    срывом прошла бы мимо своего предмета.
    """
    source = WORKER_CORPUS.read_text("utf-8")
    found = re.search(r'_SPANS: Final\[LiteralString\] = f"""(.+?)"""', source, re.DOTALL)
    assert found is not None, "в корпусе воркера больше нет _SPANS: запрос ASK переехал"
    observed = re.search(r'^OBSERVED: Final = "([a-z_]+)"$', source, re.MULTILINE)
    assert observed is not None, "в корпусе воркера больше нет OBSERVED"
    return found.group(1).replace("{OBSERVED}", observed.group(1))


async def corpus_of(database: Database, domain: Any) -> list[tuple[Any, ...]]:
    """Фрагменты клиента ТЕМ ЖЕ запросом, которым их берёт ASK.

    **Скоуп едет СПИСКОМ, а не одним идентификатором** (``D-10-25`` исход 1):
    продуктовый предикат — ``s.subject_id = any(%s::uuid[])``, и одиночная
    строка на этом месте не «работает чуть иначе», а отвергается базой
    (``malformed array literal``). У обстановки этого файла объединений нет,
    поэтому цепочка здесь ровно одно звено — но ОДНО ЗВЕНО СПИСКА, а не
    скаляр: форма параметра принадлежит запросу, а не тому, сколько карточек
    оказалось в цепочке у конкретного узла.
    """
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            corpus_query(),
            (str(domain.tenant_id), [str(domain.client_id)], ACTIVE_CHUNKER_VERSION),
        )
        return list(await cursor.fetchall())


async def feed_rows(database: Database, domain: Any) -> list[tuple[Any, ...]]:
    """Строки ленты клиента с их источником."""
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select id, source_id, source_kind, title from public.history_event"
            " where tenant_id = %s and client_id = %s order by occurred_at",
            (str(domain.tenant_id), str(domain.client_id)),
        )
        return list(await cursor.fetchall())


async def transcript_of(database: Database, domain: Any, call_uuid: uuid.UUID) -> tuple[Any, ...]:
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select sides, is_current, ord_from, ord_to from app.call_transcript"
            " where call_uuid = %s and is_current",
            (str(call_uuid),),
        )
        row = await cursor.fetchone()
    assert row is not None, "текущей версии расшифровки нет"
    return tuple(row)


# ---------------------------------------------------------------------------
# Оба конца одной цепочки
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_whole_chain_puts_the_call_in_the_feed_and_the_corpus_both(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Исход КАЖДОГО шага утверждён отдельно, и оба конца — тоже.

    Красный на седьмом шаге обязан называть седьмой шаг: одно «всё получилось» в
    конце оставило бы читателя гадать, где именно цепочка порвалась. Поэтому
    шагов здесь семь и у каждого своё число.
    """
    # Шаг 1: событие ARI завело строку звонка и строку ленты.
    trigger = await attach_a_recording(database, domain, store_root)
    rows = await feed_rows(database, domain)
    assert len(rows) == 1, f"строк ленты {len(rows)}, а звонок был один: {rows}"
    assert rows[0][1] is not None, "строка ленты без source_id: ссылка безадресна"

    # Шаг 2: байты присоединены, звонок стоит в очереди.
    assert await state_of(database, domain, trigger.call_uuid) == STATE_AFTER_ATTACH

    # Шаг 3: корпус ПУСТ — расшифровки ещё нет. Утверждение несущее: без него
    # шаг 6 был бы зелен и у контура, где фрагменты приехали откуда-то ещё.
    assert await corpus_of(database, domain) == [], (
        "фрагменты звонка есть в корпусе ДО расшифровки — значит их положил не конвейер"
    )

    # Шаг 4: консюмер прошёл продуктовым путём.
    faker = GoldenStt(["one-side-client-01"])
    outcome = await stt_consumer.transcribe_one(trigger, deps_with(database, faker))
    assert outcome is stt_consumer.SttOutcome.RECORDED, outcome
    assert faker.calls == 1

    # Шаг 5: версия, реплики и фрагменты записаны.
    versions, replies, spans = await counts_of(database, domain, trigger.call_uuid)
    assert versions == 1, versions
    assert replies == len(replies_of(golden_track("one-side-client-01"))), replies
    assert spans > 0, "фрагментов звонка нет вовсе — индекс соберётся пустым"

    # Шаг 6: ВТОРОЙ КОНЕЦ. Фрагменты видны ТЕМ ЖЕ запросом, которым их берёт ASK.
    corpus = await corpus_of(database, domain)
    assert len(corpus) == spans, (
        f"в корпусе {len(corpus)} фрагментов при {spans} записанных: часть звонка "
        f"до ASK не доезжает"
    )
    assert {row[1] for row in corpus} == {"call"}, {row[1] for row in corpus}

    # Шаг 7: строка ленты не размножилась, и диапазон версии покрывает фрагменты.
    assert len(await feed_rows(database, domain)) == 1
    sides, is_current, ord_from, ord_to = await transcript_of(database, domain, trigger.call_uuid)
    assert is_current is True
    assert ord_to - ord_from + 1 == spans, (sides, ord_from, ord_to, spans)


@pytest.mark.slow
@pytest.mark.db
async def test_the_corpus_assertion_reddens_alone_while_the_feed_row_stays_green(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """**ПРОБА СРЫВОМ, и она про независимость двух концов, а не про один из них.**

    Снимаем фрагменты звонка — и смотрим, что осталось. Строка ленты остаётся на
    месте и по-прежнему несёт ``source_id``: она проходит ПОВЕРХ мёртвой ссылки.
    Корпус при этом пуст. Ровно так дефект ``D-08-08`` прятался две волны, и
    ровно поэтому узел выше утверждает ОБА конца, а не один.

    Порча ставится ДАННЫМИ, а не правкой исходника: она обязана воспроизводиться
    в CI, а не жить выводом в чьём-то отчёте.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    assert (
        await stt_consumer.transcribe_one(
            trigger, deps_with(database, GoldenStt(["one-side-client-01"]))
        )
        is stt_consumer.SttOutcome.RECORDED
    )
    assert await corpus_of(database, domain) != []

    async with database.unit_of_work(domain.actor) as conn:
        await conn.execute(
            "delete from public.content_span where tenant_id = %s and source_kind = 'call'",
            (str(domain.tenant_id),),
        )

    rows = await feed_rows(database, domain)
    assert len(rows) == 1 and rows[0][1] is not None, (
        "строка ленты исчезла вместе с фрагментами — значит проба проверила не то: "
        "предмет пробы в том, что лента переживает мёртвую ссылку"
    )
    assert await corpus_of(database, domain) == [], (
        "фрагменты звонка остались в корпусе после удаления — запрос корпуса берёт "
        "их не из content_span, и утверждение шага 6 холосто"
    )


# ---------------------------------------------------------------------------
# Запись позже события и запись, не пришедшая вовсе
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_recording_that_arrives_later_moves_the_state_and_adds_no_second_row(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Критерий 1: одна запись на звонок. Запись ПОЗЖЕ события карточку не ломает.

    Два утверждения, и они про разное: состояние сменилось (значит запись
    доехала) и строк ленты по-прежнему одна (значит второй записи об одном
    разговоре не появилось).
    """
    call_uuid = await test_call_recording._plant_call(database, domain)
    assert await state_of(database, domain, call_uuid) == STATE_WHILE_WAITING
    before = await feed_rows(database, domain)
    assert len(before) == 1, before

    trigger = await attach_a_recording(database, domain, store_root, call_uuid=call_uuid)
    assert trigger.call_uuid == call_uuid, "цепочка завела ВТОРУЮ строку звонка"

    assert await state_of(database, domain, call_uuid) == STATE_AFTER_ATTACH
    after = await feed_rows(database, domain)
    assert [row[0] for row in after] == [row[0] for row in before], (
        f"строк ленты стало {len(after)}: присоединение записи создало вторую "
        f"запись об одном разговоре"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_recording_that_never_arrives_ends_in_no_recording_and_keeps_the_row(
    database: Database, domain: Domain
) -> None:
    """Вечного «ещё не пришла» не существует, и граница — ОДНО объявленное число.

    Два утверждения об одном правиле: ДО срока звонок ждёт, ПОСЛЕ — перестаёт.
    Одного мало: узел только на «после» был бы зелен и у правила, которое сдаётся
    немедленно, а узел только на «до» — у правила, которое не сдаётся никогда.
    """
    call_uuid = await test_call_recording._plant_call(database, domain)
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select started_at from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None
    started_at: datetime = row[0]

    async with database.unit_of_work(domain.actor) as conn:
        given_up = await expire_awaiting_recordings(
            conn, now=started_at + RECORDING_WAIT - timedelta(seconds=1)
        )
    assert given_up == (), given_up
    assert await state_of(database, domain, call_uuid) == STATE_WHILE_WAITING

    async with database.unit_of_work(domain.actor) as conn:
        given_up = await expire_awaiting_recordings(conn, now=started_at + RECORDING_WAIT)
    assert given_up == (call_uuid,), given_up
    assert await state_of(database, domain, call_uuid) == STATE_AFTER_THE_WAIT

    rows = await feed_rows(database, domain)
    assert len(rows) == 1, (
        f"строк ленты {len(rows)}: звонок без записи обязан остаться в истории — "
        f"он состоялся, и человек о нём помнит"
    )
    assert datetime.now(UTC) > started_at


# ---------------------------------------------------------------------------
# Сколько сторон доезжает до продукта — и почему ровно столько
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_one_side_yields_one_side_and_the_consequence_is_said_out_loud(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Одна дорожка — ``sides = 1``, и последствие ОБЪЯВЛЕНО, а не подразумевается.

    Односторонний текст, поданный как разговор, читается как «второй участник
    ничего не сказал». Это не то же самое, что «второй стороны мы не слышали», и
    различие принадлежит продукту, а не догадке читателя.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    assert (
        await stt_consumer.transcribe_one(
            trigger, deps_with(database, GoldenStt(["one-side-client-01"]))
        )
        is stt_consumer.SttOutcome.RECORDED
    )

    sides, _is_current, _ord_from, _ord_to = await transcript_of(
        database, domain, trigger.call_uuid
    )
    assert sides == 1, sides

    spec = (REPO / ".planning" / "phases" / "09-telephony" / "09-UI-SPEC.md").read_text("utf-8")
    assert ONE_SIDE_CONSEQUENCE in spec, (
        f"последствие односторонней записи ({ONE_SIDE_CONSEQUENCE!r}) исчезло из "
        "контракта интерфейса: значит транскрипт на одной стороне молчит о том, "
        "что он односторонний"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_two_legs_reach_the_product_in_one_attachment_and_the_transcript_has_two_sides(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Оба плеча — ОДНОЙ командой, и расшифровка выходит с ``sides = 2`` (план ``12.1-13``).

    ``MixMonitor`` с ``r()``/``t()`` кладёт на диск АТС ДВА файла, и
    ``app.call_transcript.sides`` допускает ``2``. До плана ``12.1-13`` одно присоединение
    давало одну дорожку, второе плечо адресовать было нечем, и прежний узел этого места
    утверждал ``sides = 1`` с требованием переписать учёт в день, когда второй адрес
    появится. Он появился: дорожки — строки ``app.call_track``, обе едут одной командой
    ``call.attach_recording`` (поле ``tracks``), расшифровка берёт их ИЗ ТАБЛИЦЫ.

    Второе присоединение к тому же звонку по-прежнему отвергается прежним предикатом
    состояния — плечи едут вместе, а не по очереди. Учёт переписан: ``D-09-14`` закрыт
    планом ``12.1-13`` (реестр фазы 9).
    """
    call_uuid = await test_call_recording._plant_call(database, domain)
    client = test_call_recording._stage_bytes(
        store_root, domain.tenant_id, test_call_recording.RIFF_HEAD + b"client-leg"
    )
    internal = test_call_recording._stage_bytes(
        store_root, domain.tenant_id, test_call_recording.RIFF_HEAD + b"internal-leg"
    )
    outcome = await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        test_call_recording.attach_command(
            call_uuid,
            client,
            filename="1773572651.4417-r.wav16",
            side="client",
            more=(
                {
                    "content_hash": internal,
                    "side": "internal",
                    "filename": "1773572651.4417-t.wav16",
                    "recording_format": "wav16",
                },
            ),
        ),
        domain.actor,
        idempotency_key=f"{client[:24]}-two-legs",
    )
    assert outcome.outcome == "ok", outcome

    # Второе присоединение — отказ: состояние уже не допускает присоединения.
    with pytest.raises(SubjectNotFound):
        await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
            test_call_recording.attach_command(call_uuid, internal, side="internal"),
            domain.actor,
            idempotency_key=f"{internal[:24]}-again",
        )

    trigger = stt_consumer.SttTrigger(
        tenant_id=domain.tenant_id, call_uuid=call_uuid, action_id=outcome.action_id
    )
    assert (
        await stt_consumer.transcribe_one(
            trigger,
            deps_with(database, GoldenStt(["two-sides-client-01", "two-sides-internal-01"])),
        )
        is stt_consumer.SttOutcome.RECORDED
    )
    sides, _is_current, _ord_from, _ord_to = await transcript_of(database, domain, call_uuid)
    assert sides == 2, (
        f"расшифровка вышла с sides = {sides}: до воркера доехало не оба плеча — "
        "расшифровка читает дорожки не из app.call_track"
    )

    debt = DEFERRED.read_text("utf-8")
    section = debt.split("## D-09-14", 1)[1].split("\n## ", 1)[0]
    assert "Закрыто планом `12.1-13`" in section, "D-09-14 не закрыт письменно в учёте фазы"


# ---------------------------------------------------------------------------
# Заявку снимает тот, кто её снял, — и перевыдача не съедает сообщение
# ---------------------------------------------------------------------------


class FakeMsg:
    """Двойник сообщения шины: РОВНО два глагола и счётчики их вызовов.

    Двойник, а не мок: узел объявляет ВХОД (``subject`` и ``data`` — то, из чего
    консюмер собирает повод) и ИСХОД, а не последовательность вызовов. Считается
    только то, что утверждается, — сколько раз сообщение подтверждено и сколько
    раз объявлено ядовитым. Форм ``nats`` здесь нет намеренно: воспроизведи их —
    и узел стал бы измерять двойник, а не продукт.
    """

    def __init__(self, subject: str, data: bytes) -> None:
        self.subject = subject
        self.data = data
        self.acks = 0
        self.terms = 0

    async def ack(self) -> None:
        self.acks += 1

    async def term(self) -> None:
        self.terms += 1


class OneMessage:
    """Двойник подписки: один ``fetch`` — одно сообщение и ни одного больше."""

    def __init__(self, msg: FakeMsg) -> None:
        self.msg = msg
        self.fetches = 0

    async def fetch(self, batch: int, timeout: float = 0.0) -> list[FakeMsg]:
        self.fetches += 1
        return [self.msg]


async def bus_message(database: Database, domain: Domain, trigger: Any) -> FakeMsg:
    """Сообщение перевыдачи — ИЗ ``app.outbox``, а не набранное здесь руками.

    Payload пишет ШИНА, subject склеивает релей (``corecrm.{tenant}.events.{subject}``,
    ``nats_relay:169``). Набери их в узле — и он остался бы зелёным в тот день,
    когда шина перестанет класть в payload ``action_id``: повод собрался бы из
    выдумки составителя, а не из того, что доезжает до консюмера.
    """
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select payload::text from app.outbox"
            " where tenant_id = %s and subject = %s and payload->>'action_id' = %s",
            (str(domain.tenant_id), AttachCallRecording.Meta.name, str(trigger.action_id)),
        )
        row = await cursor.fetchone()
    assert row is not None, (
        "шина не положила событие присоединения в app.outbox — перевыдавать нечего"
    )
    return FakeMsg(
        subject=f"corecrm.{domain.tenant_id}.events.{AttachCallRecording.Meta.name}",
        data=str(row[0]).encode("utf-8"),
    )


def deps_source(database: Database, transcriber: Any) -> Any:
    """``deps_for`` для ``stt_pass``: сборка зависимостей по тенанту."""

    async def deps_for(tenant_id: uuid.UUID) -> Any:
        return deps_with(database, transcriber)

    return deps_for


@pytest.mark.slow
@pytest.mark.db
async def test_a_write_that_fails_after_the_claim_gives_the_call_back_to_the_queue(
    database: Database, domain: Domain, store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**V-4а.** Отказ БД ПОСЛЕ заявки возвращает звонок в очередь, а не съедает его.

    Заявка (``claim_for_transcription``) сдвинула ``queued`` → ``transcribing``
    ОТДЕЛЬНОЙ закоммиченной транзакцией и пережила бы смерть процесса. Значит
    всякий отказ после неё обязан снимать ЕЁ ЖЕ — иначе звонок остаётся
    «Расшифровывается» навсегда, а перевыдача упирается в собственную заявку.

    Подмена ставится на имени, которое видит КОНСЮМЕР
    (``stt_consumer.record_transcript``), а не на модуле-владельце: связанное имя
    подменой у владельца не затрагивается, и узел прошёл бы мимо.
    """
    trigger = await attach_a_recording(database, domain, store_root)

    async def the_database_falls_over(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("БД упала на вставке версии транскрипта")

    monkeypatch.setattr(stt_consumer, "record_transcript", the_database_falls_over)

    with pytest.raises(RuntimeError):
        await stt_consumer.transcribe_one(
            trigger, deps_with(database, GoldenStt(["one-side-client-01"]))
        )

    assert await state_of(database, domain, trigger.call_uuid) == STATE_AFTER_ATTACH, (
        "звонок остался в transcribing после отказа записи: заявка не снята тем, "
        "кто её снял, и «Расшифровывается» стало вечным"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_cancellation_after_the_claim_gives_the_call_back_to_the_queue(
    database: Database, domain: Domain, store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**V-4б.** ``CancelledError`` — ШТАТНЫЙ рестарт контейнера, и он тоже снимает заявку.

    Ветка отдельная от V-4а не для полноты: ``CancelledError`` наследует
    ``BaseException`` и веткой ``except Exception`` НЕ ловится — тот же довод
    стоит в ``stt_consumer:565-571``, ``agent_consumer:383``, ``doc_consumer:496``,
    ``nats_relay:219`` и ``worker/events.py:148``. Именно этим путём звонок
    застревает при обычном ``docker compose restart transcribe``.
    """
    trigger = await attach_a_recording(database, domain, store_root)

    async def sigterm_arrives(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(stt_consumer, "record_transcript", sigterm_arrives)

    with pytest.raises(asyncio.CancelledError):
        await stt_consumer.transcribe_one(
            trigger, deps_with(database, GoldenStt(["one-side-client-01"]))
        )

    assert await state_of(database, domain, trigger.call_uuid) == STATE_AFTER_ATTACH, (
        "звонок остался в transcribing после отмены задачи: штатный рестарт "
        "контейнера расшифровки навсегда оставляет звонок «Расшифровывается»"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_redelivery_onto_a_transcribing_call_confirms_nothing_at_all(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """**V-4в.** Перевыдача, упёршаяся в ЖИВУЮ расшифровку, сообщение НЕ подтверждает.

    Сегодня ``stt_pass`` делает ``ack`` БЕЗУСЛОВНО, включая исход «заявка не
    удалась». То есть вторая доставка подтверждает сообщение ЗА ОРИГИНАЛ: если
    оригинал умер, перевыдавать уже нечего, и звонок теряется молча.

    ``term`` не вызван тоже — и это отдельное утверждение: ядовитым сообщение не
    является, его payload читается.

    Звонок фикстуры ``stasis_start_leg_a`` рождается полугодовалым (``creationtime``
    марта 2026). До плана ``12.1-15`` узел двигал его ``started_at`` к «сейчас»
    ролью владельца: порог возврата мерился от начала разговора, и перевыдача
    сочла бы живую заявку зависшей. Теперь часы — МОМЕНТ ЗАЯВКИ (ревизия ``0050``),
    он свеж по построению, и обстановка этого шага больше не требует.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    async with database.unit_of_work(domain.actor) as conn:
        assert await claim_for_transcription(conn, call_uuid=trigger.call_uuid), (
            "обстановка не собралась: заявка на свежепривязанный звонок не удалась"
        )

    msg = await bus_message(database, domain, trigger)
    faker = GoldenStt(["one-side-client-01"])
    done = await stt_pass_over(msg, database, faker)

    assert done == 0, done
    assert msg.acks == 0, (
        f"сообщение подтверждено {msg.acks} раз при звонке в transcribing: "
        "перевыдача подтвердила его ЗА ОРИГИНАЛ, и умерший оригинал больше "
        "никто не подберёт"
    )
    assert msg.terms == 0, f"сообщение объявлено ядовитым {msg.terms} раз: его payload читается"
    assert faker.calls == 0, "повторная доставка заняла слот к процессору второй раз"
    assert await state_of(database, domain, trigger.call_uuid) == STATE_WHILE_TRANSCRIBING, (
        "состояние звонка сдвинулось: перевыдача вмешалась в чужую живую работу"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_a_redelivery_onto_a_finished_call_still_confirms_the_message_once(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """**V-4г — СТРАЖ, а не предъявление дефекта, и он назван стражем здесь.**

    Он стережёт ПЕРЕВОРОТ соседнего узла. V-4в требует «не подтверждать», и
    самый дешёвый способ его озеленить — не подтверждать НИКОГДА. Цена такой
    починки названа числом: неподтверждённое сообщение возвращается через
    ``ACK_WAIT_SECONDS`` ≈ 2440 с, то есть исход без конца — вечный круг
    перевыдач раз в сорок минут.

    **Он ЗЕЛЁН и до правки, и после — это замер, а не поблажка.** Заявка требует
    ``queued`` (``recording.py:187``), у звонка в ``done`` она не удаётся, и
    сегодняшний безусловный ``ack`` даёт ровно один. Красного прогона у него
    нет и быть не может; его свидетельство — ПРОБА СРЫВОМ: снятый
    ``await msg.ack()`` обязан покрасить его текстом про НОЛЬ вызовов.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    assert (
        await stt_consumer.transcribe_one(
            trigger, deps_with(database, GoldenStt(["one-side-client-01"]))
        )
        is stt_consumer.SttOutcome.RECORDED
    )
    assert await state_of(database, domain, trigger.call_uuid) == "done"

    msg = await bus_message(database, domain, trigger)
    done = await stt_pass_over(msg, database, GoldenStt(["one-side-client-01"]))

    assert done == 0, done
    assert msg.acks == 1, (
        f"сообщение подтверждено {msg.acks} раз при звонке в терминальном состоянии. "
        "Исход, в котором делать нечего, обязан подтверждать сообщение: иначе "
        "сервер выдаёт его снова каждые ACK_WAIT_SECONDS, и круг не кончается"
    )
    assert msg.terms == 0, msg.terms


async def stt_pass_over(msg: FakeMsg, database: Database, transcriber: Any) -> int:
    """Один проход ``stt_pass`` над одним двойником сообщения."""
    return await stt_consumer.stt_pass(
        OneMessage(msg),  # type: ignore[arg-type]
        deps_for=deps_source(database, transcriber),
        # Журнал отказов — ПРОДУКТОВОЙ функцией процесса (план `11-09`): узлы
        # этого модуля отказов наружу не роняют, и строк журнала у них нет.
        journal=_contour_journal(database),
    )


# ---------------------------------------------------------------------------
# «Расшифровывается» получает конец — V-5
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_a_call_stuck_in_transcribing_comes_back_by_time_and_a_fresh_one_does_not(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """**V-5.** Обе половины одного правила, и порознь каждая холоста.

    Узел только на «старый возвращается» зелен у операции, которая возвращает
    ВСЁ ПОДРЯД, — то есть отнимает работу у живого воркера. Узел только на
    «свежий не возвращается» зелен у операции, которая не делает ничего.

    Состояние и его момент ставит ПРОДУКТОВЫЙ ``claim_for_transcription``. Часы
    правила — МОМЕНТ ЗАЯВКИ (ревизия ``0050``, план ``12.1-15``), а не
    ``started_at``: граница — ровно :data:`TRANSCRIPTION_WAIT` от заявки.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    async with database.unit_of_work(domain.actor) as conn:
        assert await claim_for_transcription(conn, call_uuid=trigger.call_uuid)
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select transcription_claimed_at from app.call where id = %s",
            (str(trigger.call_uuid),),
        )
        row = await cursor.fetchone()
    assert row is not None and row[0] is not None, "заявка не записала свой момент"
    claimed_at: datetime = row[0]

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn,
            call_uuid=trigger.call_uuid,
            now=claimed_at + TRANSCRIPTION_WAIT - timedelta(seconds=1),
        )
    assert released is False, (
        "свежий звонок отобран у живого воркера: сметание, срабатывающее до "
        "срока, даёт вторую расшифровку того же разговора"
    )
    assert await state_of(database, domain, trigger.call_uuid) == STATE_WHILE_TRANSCRIBING

    async with database.unit_of_work(domain.actor) as conn:
        released = await release_stuck_transcription(
            conn, call_uuid=trigger.call_uuid, now=claimed_at + TRANSCRIPTION_WAIT
        )
    assert released is True, (
        "звонок, висящий в transcribing дольше порога, не вернулся в очередь — "
        "«Расшифровывается» осталось состоянием без конца"
    )
    assert await state_of(database, domain, trigger.call_uuid) == STATE_AFTER_ATTACH


def test_the_wait_for_the_transcription_outlasts_the_call_to_the_worker() -> None:
    """**Порог возврата зависшей расшифровки ЕСТЬ это число — от момента заявки.**

    До плана ``12.1-15`` порог мерился от ``started_at`` суммой
    ``RECORDING_WAIT + TRANSCRIPTION_WAIT``, и неравенство на сумме выполнялось
    одним первым слагаемым (14400 с) при ЛЮБОМ втором — поэтому узел утверждал
    СЛАГАЕМОЕ. Ревизия ``0050`` завела момент заявки, суммы больше нет: возврат
    мерит :data:`TRANSCRIPTION_WAIT` от заявки, и это число обязано пережить И
    обращение к воркеру целиком (2320 с), И одну перевыдачу (2440 с) — иначе
    перевыдача, пришедшая к ещё считающему воркеру, отняла бы у него звонок.

    Числа импортированы У ВЛАДЕЛЬЦЕВ. Слой ``app`` адаптеры не импортирует
    (контракт слоёв), поэтому число таймаута в ``recording.py`` не приезжает —
    отношение утверждает УЗЕЛ, ровно как ``ack_wait`` консюмера считается, а не
    повторяется.
    """
    assert TRANSCRIPTION_WAIT.total_seconds() > TRANSCRIBE_TIMEOUT_SECONDS, (
        f"ждём расшифровку {TRANSCRIPTION_WAIT.total_seconds()} с при таймауте "
        f"обращения к воркеру {TRANSCRIBE_TIMEOUT_SECONDS} с: возврат по времени "
        "отнимет звонок у воркера, который ещё считает, и тот же разговор будет "
        "расшифрован дважды"
    )
    assert TRANSCRIPTION_WAIT.total_seconds() > stt_consumer.ACK_WAIT_SECONDS, (
        f"ждём расшифровку {TRANSCRIPTION_WAIT.total_seconds()} с при перевыдаче через "
        f"{stt_consumer.ACK_WAIT_SECONDS} с: первая же перевыдача сочтёт живую заявку "
        "зависшей"
    )


# ---------------------------------------------------------------------------
# Та же цепочка с ЖИВЫМ распознаванием
# ---------------------------------------------------------------------------


def live_pipeline_reason() -> str | None:
    """Чего не хватает живой цепочке. ``None`` — не хватает ничего.

    Причин ТРИ, и они РАЗНЫЕ: нет поднятого воркера, нет записи в хранилище
    контура. Слить их в одну значило бы отправить чинить не то: «воркер не
    поднят» и «расшифровывать нечего» лечатся в разных местах.
    """
    mode, _url = resolve_service("CORECRM_WORKER_URL")
    if mode == "absent":
        return service_absent_reason("CORECRM_WORKER_URL")
    if recording_in_the_contour() is None:
        return recording_absent_reason()
    return None


#: Звонок тенанта записи, которому её присоединил ПРОДУКТ, — в очереди расшифровки.
_FETCHED_CALL_SQL: Final = (
    "select c.id, l.id from app.call as c"
    "  join app.action_log as l"
    "    on l.subject_id = c.id and l.command = %s and l.outcome = 'ok'"
    " where c.recording_sha256 = %s and c.transcript_state = %s"
    " order by l.id desc limit 1"
)


@pytest.mark.slow
@pytest.mark.db
async def test_the_live_worker_walks_the_very_same_chain(database: Database) -> None:
    """Та же цепочка, но запись забрал с АТС ПРОДУКТ, а распознаёт НАСТОЯЩИЙ воркер.

    **Полоса названа поимённо: узлу нужны поднятый воркер, веса GigaAM-v3 в контуре и
    запись, которую процесс ``ari`` забрал с АТС** (план ``12.1-14``): переменная
    ``CORECRM_STT_RECORDING_HASH=<uuid тенанта>:<хэш>`` называет её парой (``D-12.1-15``).
    Звонок узел не сажает и байты не кладёт: он берёт звонок ТОГО тенанта, которому
    присоединение сделал забор (строка ``call.attach_recording`` в журнале действий), и
    гонит его расшифровку продуктовым консюмером. Исполняет узел окно с моделью
    (``12.1-30``) — при остановленном процессе ``transcribe``, иначе звонок уйдёт из
    очереди раньше узла. Без воркера или записи — пропуск с названной причиной, а под
    ``CORECRM_EVAL_REQUIRE_LIVE=1`` — падение: непрогон, выглядящий как прогон, — это
    «расшифровка работает», доказанное тишиной.

    Двойника здесь нет НАМЕРЕННО: предмет узла — что байты, лежащие в контуре,
    доезжают до распознавателя и возвращаются текстом. Двойник отвечал бы на
    другой вопрос, и на него уже отвечают узлы выше.
    """
    missing = live_pipeline_reason()
    if missing is not None:
        pytest.skip(missing)

    recording = recording_in_the_contour()
    assert recording is not None
    async with cli._ingest_uow(database, recording.tenant_id) as uow:
        cursor = await uow.execute(
            _FETCHED_CALL_SQL,
            (AttachCallRecording.Meta.name, recording.content_hash, STATE_AFTER_ATTACH),
        )
        found = await cursor.fetchone()
    assert found is not None, (
        f"у тенанта {recording.tenant_id} нет звонка в очереди с записью "
        f"{recording.content_hash[:12]}…, присоединённой командой: запись положил не забор"
    )
    call_uuid = uuid.UUID(str(found[0]))

    trigger = stt_consumer.SttTrigger(
        tenant_id=recording.tenant_id, call_uuid=call_uuid, action_id=int(found[1])
    )
    async with call_transcriber() as transcriber:
        recorded = await stt_consumer.transcribe_one(trigger, deps_with(database, transcriber))
    assert recorded is stt_consumer.SttOutcome.RECORDED, recorded

    async with cli._ingest_uow(database, recording.tenant_id) as uow:
        cursor = await uow.execute(
            "select c.transcript_state, (select count(*) from app.call_reply as r"
            " where r.call_uuid = c.id) from app.call as c where c.id = %s",
            (str(call_uuid),),
        )
        state = await cursor.fetchone()
    assert state is not None and state[0] == "done", state
    assert int(state[1]) > 0, "живая расшифровка не положила ни одной реплики"
