"""Конвейер расшифровки: пятый клиент, четвёртый консюмер и три разных «ждать».

Полоса про ОДИН путь — «байты присоединены → текст в домене» — и про четыре его
свойства, ни одно из которых не выводится из другого:

* **таймаут ВЫВЕДЕН, а не назначен.** Слагаемых два, и у каждого свой источник:
  своя работа — потолок разговора, умноженный на цену секунды записи из замера
  ``09-03``; чужая работа впереди — таймаут клиента класса, стоящего выше рангом.
  Число, назначенное круглым, через месяц станет причиной обрывов, о которых
  никто не сможет сказать, почему именно столько;
* **``ack_wait`` согласован с таймаутом клиента ЧИСЛОМ.** Два числа, обязанные
  быть согласованными и живущие в разных файлах, расходятся молча, а расхождение
  проявляется как «иногда звонок расшифровывается дважды»;
* **три «ждать» различимы.** ``queued`` ставится при постановке в очередь,
  ``transcribing`` — когда воркер ВЗЯЛ слот. Слить их значило бы стереть видимое
  лицо критерия 4: звонок физически стоит в очереди, пока работает ``ask``,
  ``agent.run`` или ``index.build``, и слово «Расшифровывается» на звонке,
  которым сейчас никто не занят, — неправда о продукте (``P9-08``);
* **повторная доставка безопасна ПО ПОСТРОЕНИЮ.** Спайк ``S8`` фазы 6 доказал
  сверкой ``xmin``, что шаговый чекпойнт даёт at-least-once: эффект и чекпойнт
  лежат в разных транзакциях, а убийство внутри шага отправило письмо дважды.
  Значит перевыдача СЛУЧИТСЯ, и вторая доставка обязана не создавать второй
  версии транскрипта — заявкой состояния, а не вежливостью ретрая.

**Распознавание подменено двойником, и подменено ЧЕСТНО.** Настоящее живёт в
процессе воркера (``D-16``: два пакета не ставятся в одно окружение), и позвать
его отсюда нечем. Двойник отдаёт реплики ОБЪЯВЛЕННОЙ формы — ровно той, которую
собирает :func:`corecrm.adapters.stt_worker.SttWorkerClient.transcribe` из тела
ответа ручки. Настоящую ручку проверяет ``worker/tests/test_http.py``, а сквозную
цепочку с живым воркером — ``tests/integration/test_call_pipeline.py``.
"""

from __future__ import annotations

import asyncio
import re
import tomllib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import ValidationError

from corecrm import cli
from corecrm.adapters import agent_consumer, doc_consumer, stt_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.document_worker import PARSE_TIMEOUT_SECONDS
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.adapters.stt_worker import (
    TRANSCRIBE_PATH,
    TRANSCRIBE_TIMEOUT_SECONDS,
    UNREACHABLE,
    WORKER_TIMEOUT,
    SttTranscribeFailed,
    SttWorkerClient,
    Transcribed,
)
from corecrm.app.bus import CommandBus
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.mail.ingest import INTERACTION_CREATED
from corecrm.app.telephony import CALL_SIDES
from corecrm.app.telephony.recording import (
    CONVERSATION_CEILING,
    RECORDING_WAIT,
    STATE_AFTER_ATTACH,
    STATE_WHILE_TRANSCRIBING,
)
from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
)
from tests.integration import test_agent_process, test_call_recording

_json_reply = test_agent_process._json_reply
fake_worker = test_agent_process.fake_worker
dead_address = test_agent_process.dead_address
worker_address = test_agent_process.worker_address

#: ``parents[1]`` — ``backend/tests``.
TESTS_ROOT: Final[Path] = Path(__file__).resolve().parents[1]

#: Замер ``09-03``/``09-04`` — ЕДИНСТВЕННЫЙ дом секунд слота. Узел цитирует его
#: с диска, а не повторяет число: цитата, набранная руками, перестаёт быть
#: цитатой в первый же день, когда замер перепрогнали.
MEASUREMENT: Final[Path] = TESTS_ROOT / "eval" / "stt_measurement.toml"

#: Корень продукта: узлы, читающие исходник, ходят отсюда.
SOURCE_ROOT: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "corecrm"

_TENANT: Final = uuid.UUID("33333333-3333-4333-8333-333333333333")
_HASH: Final = "a" * 64


def measured() -> dict[str, Any]:
    return tomllib.loads(MEASUREMENT.read_text("utf-8"))


def slot_seconds_per_recorded_second() -> float:
    """Цена одной секунды записи в секундах слота — ВЕРХНЯЯ граница замера.

    Берётся ``*_speech_bound`` («звонок без молчания вовсе»), а не медиана, и это
    решение: таймаут обязан переживать САМЫЙ дорогой законный звонок. Клиент,
    посчитанный по медиане, оборвал бы ровно те записи, у которых молчания мало,
    — то есть самые содержательные.
    """
    facts = measured()
    bound = float(facts["rtfx"][facts["chosen_configuration"]]["slot_seconds_per_reference_call"])
    speech = float(
        facts["rtfx"][facts["chosen_configuration"]]["slot_seconds_per_reference_call_speech_bound"]
    )
    assert speech >= bound, (speech, bound)
    return speech / float(facts["reference_call_seconds"])


@asynccontextmanager
async def silent_worker() -> AsyncIterator[str]:
    """Двойник, который ПРИНЯЛ соединение и не отвечает, пока его не погасят.

    Отличается от ``fake_worker`` ровно одним и ровно тем, ради чего написан:
    сокет остаётся открытым. Двойник, закрывающий его, даёт клиенту
    ``RemoteProtocolError`` — то есть ту же причину, что закрытый порт, — и узел
    на различимости трёх отказов прошёл бы мимо своей третьей причины.
    """
    held: list[asyncio.StreamWriter] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)
        with suppress(OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await reader.readuntil(b"\r\n\r\n")
            await asyncio.sleep(30.0)  # гасится вместе с сервером

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{int(server.sockets[0].getsockname()[1])}"
    try:
        yield url
    finally:
        for writer in held:
            writer.close()
        server.close()
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 5.0)


# ---------------------------------------------------------------------------
# Задача 1: пятый клиент — таймаут со слагаемыми и три разные причины отказа
# ---------------------------------------------------------------------------


def test_the_transcribe_timeout_is_the_sum_of_two_summands_that_both_have_a_source() -> None:
    """Таймаут ВЫВЕДЕН: своя работа — из замера, чужая впереди — из соседа.

    Своя работа: :data:`CONVERSATION_CEILING` (потолок разговора, который CRM
    считает разговором) умноженный на цену секунды записи замера ``09-03``.
    Чужая впереди: :data:`PARSE_TIMEOUT_SECONDS` — сколько ждёт клиент класса,
    стоящего НАД ``stt`` по рангу; ``stt`` последний (план ``09-05``), значит его
    ожидание складывается из чужой работы целиком.

    **Сверка идёт ПОРЯДКОМ величины (×0.5…×2), а не равенством**, и довод
    измеренный, тот же, что у ранга четвёртого класса (``09-05``): секунды между
    тремя прогонами полосы гуляли 105.4 → 143.1 → 103.9. Равенство покраснело бы
    от занятости машины, а узел, краснеющий от занятости машины, отключают.
    """
    own = CONVERSATION_CEILING.total_seconds() * slot_seconds_per_recorded_second()
    expected = PARSE_TIMEOUT_SECONDS + own

    assert TRANSCRIBE_TIMEOUT_SECONDS > PARSE_TIMEOUT_SECONDS, (
        f"клиент расшифровки ждёт {TRANSCRIBE_TIMEOUT_SECONDS} с при таймауте разбора "
        f"{PARSE_TIMEOUT_SECONDS} с: класс stt стоит НИЖЕ разбора, то есть его "
        "ожидание не может быть короче чужого"
    )
    assert 0.5 * expected <= TRANSCRIBE_TIMEOUT_SECONDS <= 2.0 * expected, (
        f"таймаут {TRANSCRIBE_TIMEOUT_SECONDS} с разошёлся с выводимым {expected:.1f} с "
        f"({PARSE_TIMEOUT_SECONDS} чужой работы впереди + {own:.1f} своей) больше чем "
        "вдвое: слагаемые перестали объяснять число"
    )


def test_the_summands_of_the_timeout_are_written_next_to_the_number() -> None:
    """Слагаемые записаны у числа, а не в чьей-то памяти.

    Через месяц единственным объяснением числа будет этот комментарий — ровно
    как «660 = 600 (чужая работа впереди) + 60 (свои ~36 с с запасом)» у разбора
    документа. Узел требует, чтобы у объявления стояли ОБА источника поимённо.
    """
    source = (SOURCE_ROOT / "adapters" / "stt_worker.py").read_text("utf-8")
    head, marker, _ = source.partition("TRANSCRIBE_TIMEOUT_SECONDS: Final =")
    assert marker, "таймаут перестал быть объявленной константой"
    # Последние сорок строк ПЕРЕД числом — это и есть «у числа», а не «где-то в
    # файле»: источник, названный в заголовке модуля, читатель числа не увидит.
    nearby = "\n".join(head.splitlines()[-40:])
    for needle in ("CONVERSATION_CEILING", "PARSE_TIMEOUT_SECONDS", "stt_measurement.toml"):
        assert needle in nearby, (
            f"у объявления таймаута не назван источник {needle!r}: число без слагаемых "
            "нечем защитить от округления"
        )


def test_the_conversation_ceiling_is_the_summand_the_waiting_rule_already_uses() -> None:
    """Потолок разговора объявлен ОДИН раз и участвует в ДВУХ правилах.

    Он уже стоял слагаемым :data:`RECORDING_WAIT` («два часа потолка разумного
    разговора + два часа на доставку файла»), но стоял ПРОЗОЙ. Второе его
    вычисление в адаптере разошлось бы с первым молча, и разошлось бы в ту
    сторону, где обрыв выглядит как отказ распознавания.
    """
    assert CONVERSATION_CEILING < RECORDING_WAIT, (CONVERSATION_CEILING, RECORDING_WAIT)
    assert RECORDING_WAIT - CONVERSATION_CEILING == CONVERSATION_CEILING, (
        "срок ожидания записи перестал быть суммой двух равных слагаемых: "
        "потолок разговора и доставка файла объявлены по два часа каждое"
    )


async def test_a_dead_socket_a_refusal_and_a_timeout_get_three_different_reasons(
    worker_address: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Три отказа — три машинные причины. Свернуть их в одну значило бы лечить
    закрытый порт перенастройкой распознавателя.

    ``worker-unreachable`` чинит тот, кто собирал контур; имя отказа воркера
    (``recording-format-unsupported`` и прочие пять) чинит тот, кто настраивал
    АТС; ``worker-timeout`` не чинит никто — он говорит «очередь длиннее, чем
    объявлено», и это вход в решение о ранге, а не дефект.
    """
    reasons: list[str] = []

    async with dead_address() as url:
        worker_address(url)
        client = SttWorkerClient()
        with pytest.raises(SttTranscribeFailed) as dead:
            await client.transcribe(tenant_id=_TENANT, tracks=((_HASH, "client"),))
        await client.aclose()
    reasons.append(dead.value.status)

    async with fake_worker(
        _json_reply(415, {"status": "recording-format-unsupported", "detail": "GSM"})
    ) as worker:
        worker_address(worker.url)
        client = SttWorkerClient()
        with pytest.raises(SttTranscribeFailed) as refused:
            await client.transcribe(tenant_id=_TENANT, tracks=((_HASH, "client"),))
        await client.aclose()
    reasons.append(refused.value.status)

    # Третий двойник МОЛЧИТ, но соединения НЕ РВЁТ, и это различие несущее:
    # разорванное соединение даёт `RemoteProtocolError`, то есть ту же причину,
    # что закрытый порт. Узел на рвущем двойнике был бы зелен у клиента, который
    # таймаут не отличает вовсе — измерено первым же прогоном этой полосы.
    monkeypatch.setattr("corecrm.adapters.stt_worker.TRANSCRIBE_TIMEOUT_SECONDS", 0.25)
    async with silent_worker() as url:
        worker_address(url)
        client = SttWorkerClient()
        with pytest.raises(SttTranscribeFailed) as late:
            await client.transcribe(tenant_id=_TENANT, tracks=((_HASH, "client"),))
        await client.aclose()
    reasons.append(late.value.status)

    assert reasons == [UNREACHABLE, "recording-format-unsupported", WORKER_TIMEOUT], reasons
    assert len(set(reasons)) == 3, f"отказы неразличимы: {reasons}"


async def test_the_client_carries_the_declared_path_and_the_declared_tracks(
    worker_address: Callable[[str], None],
) -> None:
    """Путь и состав запроса — те, что объявлены, а не те, что похожи.

    Сторона едет ВМЕСТЕ с адресом байтов и в том же объекте: два параллельных
    списка (хэши и стороны) связаны только порядком, и потерянный элемент
    переставил бы говорящих на всём звонке, не дав ни ошибки, ни признака.
    """
    payload = {
        "transcripts": [
            {
                "side": "client",
                "model_version": "gigaam-v3-e2e-rnnt/fp32/abc/0.12.0",
                "model": {
                    "model": "gigaam-v3-e2e-rnnt",
                    "quantization": "fp32",
                    "model_revision": "abc",
                    "package_version": "0.12.0",
                },
                "replies": [
                    {
                        "side": "client",
                        "ts_from": 0.5,
                        "ts_to": 2.0,
                        "text": "добрый день",
                        "tokens": [{"text": "добрый", "at": 0.5}],
                    }
                ],
            }
        ],
        "segments_count": 1,
        "yields": 1,
        "held_ms": 1200,
    }
    async with fake_worker(_json_reply(200, payload)) as worker:
        worker_address(worker.url)
        client = SttWorkerClient()
        transcribed = await client.transcribe(
            tenant_id=_TENANT, tracks=((_HASH, "client"), ("b" * 64, "internal"))
        )
        await client.aclose()

    assert worker.paths == [TRANSCRIBE_PATH], worker.paths
    assert worker.bodies[0]["tracks"] == [
        {"content_hash": _HASH, "side": "client"},
        {"content_hash": "b" * 64, "side": "internal"},
    ]
    assert worker.bodies[0]["tenant_id"] == str(_TENANT)

    assert transcribed.segments_count == 1
    assert transcribed.yields == 1
    assert transcribed.held_ms == 1200
    assert len(transcribed.tracks) == 1
    track = transcribed.tracks[0]
    assert track.side == "client"
    assert track.author is None, "автор — свойство КОНТУРА, а не ответа воркера"
    assert track.model.model_revision == "abc"
    assert track.replies[0].tokens[0].at == 0.5


async def test_an_answer_of_the_wrong_shape_is_a_channel_failure_not_an_empty_transcript(
    worker_address: Callable[[str], None],
) -> None:
    """Пустая расшифровка неотличима от тишины, и поэтому ею не прикидываются.

    Тишина у этой модели даёт ровно ноль символов (измерено ``09-03`` на трёх
    дорожках). Свернуть неразбираемый ответ в «распознали ноль реплик» значило бы
    сделать сломанный канал неотличимым от молчащего звонка — а лечатся они
    противоположным.
    """
    async with fake_worker(_json_reply(200, {"transcripts": "нет"})) as worker:
        worker_address(worker.url)
        client = SttWorkerClient()
        with pytest.raises(SttTranscribeFailed) as broken:
            await client.transcribe(tenant_id=_TENANT, tracks=((_HASH, "client"),))
        await client.aclose()
    assert broken.value.status == UNREACHABLE


def test_the_client_says_why_the_parse_channel_is_not_reused() -> None:
    """Довод про СВОЮ физику записан у клиента, а не подразумевается.

    У разбора документа потолок собственной работы ~36 с; у расшифровки —
    минуты, и на эталонном звонке измерено 103.9 с слота. Клиент, слитый с
    разбором, оборвал бы первый же длинный звонок по причине, не имеющей к нему
    отношения; клиент, слитый с ходом агента, дал бы ходу таймаут расшифровки.
    """
    source = (SOURCE_ROOT / "adapters" / "stt_worker.py").read_text("utf-8")
    assert "document_worker" in source, "клиент не называет соседа, с которым его не слили"
    for needle in ("минут", "очеред"):
        assert needle in source, f"докстрока клиента не называет {needle!r}"


# ---------------------------------------------------------------------------
# Обстановка живого контура: звонок ПРОДУКТОВОЙ цепочкой и двойник расшифровки
# ---------------------------------------------------------------------------

Domain = test_call_recording.Domain
app_role_url = test_call_recording.app_role_url
database = test_call_recording.database
domain = test_call_recording.domain
store_root = test_call_recording.store_root

#: Заголовок WAV, которым двойник стейджинга помечает байты. Настоящего звука в
#: них нет и не нужно: распознавание здесь подменено, а адрес байтов считается
#: из sha256 — то есть проверяется путь, а не звук.
RIFF_HEAD: Final[bytes] = test_call_recording.RIFF_HEAD

#: Подпись расшифровки. Четыре части — ровно те, что носят колонки
#: ``app.call_transcript`` (ревизия ``0031``).
FAKE_MODEL: Final = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a832e8560ae6d3ad0b10adc1a42ffae412b9476f25620aae4f4a508",
    quantization="fp32",
    package_version="0.12.0",
)


def one_track_answer(tracks: Sequence[tuple[str, str]] = ()) -> Transcribed:
    """Ответ воркера ОБЪЯВЛЕННОЙ формы: одна дорожка, две реплики, три числа.

    Сторона берётся из ЗАПРОСА, а не назначается: двойник, всегда отвечающий
    ``client``, был бы зелен и у конвейера, который сторону теряет по дороге.
    """
    side = tracks[0][1] if tracks else "client"
    return Transcribed(
        tracks=(
            RecognisedTrack(
                side=side,
                author=None,
                model=FAKE_MODEL,
                replies=(
                    RecognisedReply(
                        side=side,
                        ts_from=0.5,
                        ts_to=2.4,
                        text="добрый день, это Ветропарк",
                        tokens=(RecognisedToken(text="добрый", at=0.5),),
                    ),
                    RecognisedReply(
                        side=side,
                        ts_from=3.1,
                        ts_to=6.0,
                        text="приёмку переносим на двадцатое",
                        tokens=(RecognisedToken(text="приёмку", at=3.1),),
                    ),
                ),
            ),
        ),
        segments_count=2,
        yields=1,
        held_ms=1200,
    )


class FakeStt:
    """Двойник канала расшифровки: объявленный ответ либо объявленный отказ.

    Двойник, а не мок: узел объявляет ВХОД и ИСХОД, а не последовательность
    вызовов. Единственное, что считается, — ЧИСЛО обращений, и считается оно
    ради одного утверждения: повторная доставка не имеет права занять слот
    второй раз.
    """

    def __init__(
        self,
        answer: Callable[..., Awaitable[Transcribed]] | None = None,
        *,
        refuse: str | None = None,
    ) -> None:
        self.answer = answer
        self.refuse = refuse
        self.calls = 0

    async def transcribe(
        self, *, tenant_id: uuid.UUID, tracks: Sequence[tuple[str, str]]
    ) -> Transcribed:
        self.calls += 1
        if self.refuse is not None:
            raise SttTranscribeFailed(self.refuse, "двойник расшифровки объявил отказ")
        if self.answer is not None:
            return await self.answer(tenant_id=tenant_id, tracks=tracks)
        return one_track_answer(tracks)


def deps_with(db: Database, transcriber: Any) -> Any:
    """Зависимости расшифровки с ТОЙ ЖЕ транзакцией, что открывает процесс.

    ``cli._ingest_uow``, а не своя сборка актора: видимость расширяется до
    тенанта ровно в одном месте бэкенда (``D-19``), и узел, открывший транзакцию
    по-своему, проверял бы не тот путь, которым ходит поставка. Дословный довод
    ``test_document_parse.deps_with``.
    """

    def session(tenant_id: uuid.UUID) -> Any:
        return cli._ingest_uow(db, tenant_id)

    return stt_consumer.TranscribeDeps(session=session, transcriber=transcriber)


async def attach_a_recording(
    database: Database,
    domain: Any,
    store_root: Path,
    *,
    side: str = "client",
    payload: bytes = b"sample-recording",
    call_uuid: uuid.UUID | None = None,
) -> Any:
    """Звонок и его запись — ПРОДУКТОВОЙ цепочкой целиком, без единой своей вставки.

    Событие ARI → приёмник → строка звонка; байты → порт хранилища; команда
    ``call.attach_recording`` через ШИНУ → журнал действий и ``app.outbox``.
    Повод расшифровки собирается из ``action_id`` — то есть из того самого
    журнала, который эта цепочка пишет.

    ``call_uuid`` передаётся тем узлам, которым нужно НАБЛЮДАТЬ строку звонка ДО
    присоединения: приёмник идемпотентен по ``(tenant_id, call_id)`` и второе
    событие того же разговора отвергает громко (``CallAlreadyRecorded``), а не
    заводит вторую строку.
    """
    if call_uuid is None:
        call_uuid = await test_call_recording._plant_call(database, domain)
    digest = test_call_recording._stage_bytes(store_root, domain.tenant_id, RIFF_HEAD + payload)
    outcome = await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        test_call_recording.attach_command(
            call_uuid,
            digest,
            filename="1773572651.4417-r.wav16",
            recording_format="wav16",
            side=side,
        ),
        domain.actor,
        idempotency_key=f"{digest[:24]}-{side}",
    )
    assert outcome.outcome == "ok", outcome
    return stt_consumer.SttTrigger(
        tenant_id=domain.tenant_id, call_uuid=call_uuid, action_id=outcome.action_id
    )


async def state_of(database: Database, domain: Any, call_uuid: uuid.UUID) -> str:
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select transcript_state from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None, "строка звонка исчезла"
    return str(row[0])


async def counts_of(database: Database, domain: Any, call_uuid: uuid.UUID) -> tuple[int, int, int]:
    """Версии, реплики и фрагменты — ТРИ числа, а не одно.

    Версия упала бы громко на первичном ключе; реплики и фрагменты удвоились бы
    ТИХО, получив новые адреса от хвоста нумерации.
    """
    async with database.unit_of_work(domain.actor) as conn:
        versions = await (
            await conn.execute(
                "select count(*) from app.call_transcript where call_uuid = %s", (str(call_uuid),)
            )
        ).fetchone()
        replies = await (
            await conn.execute(
                "select count(*) from app.call_reply r join app.call_transcript t"
                " on t.id = r.transcript_id where t.call_uuid = %s",
                (str(call_uuid),),
            )
        ).fetchone()
        spans = await (
            await conn.execute(
                "select count(*) from public.content_span"
                " where tenant_id = %s and source_kind = 'call'",
                (str(domain.tenant_id),),
            )
        ).fetchone()
    assert versions and replies and spans
    return int(versions[0]), int(replies[0]), int(spans[0])


async def published_count(database: Database, domain: Any) -> int:
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select count(*) from app.outbox where tenant_id = %s and subject = %s",
            (str(domain.tenant_id), INTERACTION_CREATED),
        )
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Задача 2: четвёртый durable-консюмер — объявлениями, без контура
# ---------------------------------------------------------------------------


def test_the_consumer_filters_the_subject_the_bus_actually_publishes() -> None:
    """Фильтр выведен ИЗ ИМЕНИ КОМАНДЫ, а не повторён литералом.

    Строку ``app.outbox`` пишет шина, и subject'ом она ставит ``meta.name``.
    Литерал совпадал бы с именем ровно до первого переименования команды, после
    чего очередь стала бы пустой — а пустая очередь неотличима от «звонков без
    записи нет».

    **Прямая публикация из обработчика запрещена**, и это не стиль: она даёт
    «закоммитили, но не опубликовали» при краше между ``commit`` и ``publish``,
    то есть звонок с байтами, которого расшифровка не увидит никогда.
    """
    assert stt_consumer.FILTER_SUBJECT == f"corecrm.*.events.{AttachCallRecording.Meta.name}"
    assert stt_consumer.FETCH_BATCH == 1, (
        "батч больше единицы держал бы соседние сообщения неподтверждёнными всё "
        "время расшифровки, и ack_wait перестал бы их покрывать"
    )


def test_the_durable_names_of_the_consumers_are_three_and_not_two() -> None:
    """Каждый консюмер — своя позиция чтения.

    Два консюмера с одним durable-именем делят ОДНУ позицию: половина событий
    досталась бы одному, половина другому, и обе половины выглядели бы исправно.
    """
    names = {
        agent_consumer.DURABLE_NAME,
        doc_consumer.DURABLE_NAME,
        stt_consumer.DURABLE_NAME,
    }
    assert len(names) == 3, f"durable-имена совпали: {names}"


def test_the_ack_wait_covers_the_whole_transcription_and_says_so_by_arithmetic() -> None:
    """``ack_wait`` больше таймаута клиента — узел импортирует ОБЕ величины.

    **Это не ретрай-вежливость, а запрет на вторую расшифровку.** Ack-wait
    меньше таймаута означает перевыдачу сообщения ВО ВРЕМЯ работы: второй запуск
    взял бы тот же слот, и звонок расшифровывался бы дважды параллельно на
    контуре, где слот один (``T-09-09-02``). Умолчание JetStream — 30 с — здесь
    непригодно по построению.
    """
    assert stt_consumer.ACK_WAIT_SECONDS > TRANSCRIBE_TIMEOUT_SECONDS, (
        f"ack_wait {stt_consumer.ACK_WAIT_SECONDS} с при таймауте клиента "
        f"{TRANSCRIBE_TIMEOUT_SECONDS} с: сервер перевыдаст событие раньше, чем "
        f"клиент перестанет ждать"
    )
    gap = stt_consumer.ACK_WAIT_SECONDS - TRANSCRIBE_TIMEOUT_SECONDS
    assert gap >= 120.0, (
        f"запас между ack_wait и таймаутом {gap} с: форма та же, что у разбора "
        f"(780 = 660 + 120) и у агента (420 = 300 + 120) — сверх ожидания ответа "
        f"идёт транзакция записи версии, реплик и спанов"
    )


def test_the_only_terminal_refusal_is_the_one_the_file_will_not_change() -> None:
    """Терминален ровно один отказ, и остальные объявлены ДОПОЛНЕНИЕМ множества.

    ``recording-format-unsupported`` означает «этот файл прочитать нечем», и
    повторять его бессмысленно: байты не изменятся. Все прочие повторяемы ПО
    УМОЛЧАНИЮ, и самый частый из них — ``recording-not-stored``: так выглядит
    том хранилища, смонтированный НЕ обоим процессам. Пометь его ``failed`` — и
    на неправильно собранном контуре каждый звонок навсегда стал бы битым.

    Имена читаются из ИСХОДНИКА ВОРКЕРА: список, набранный здесь руками,
    разошёлся бы с теми шестью, которые воркер действительно печатает.
    """
    worker_stt = (
        Path(__file__).resolve().parents[3] / "worker" / "src" / "corecrm_worker" / "stt.py"
    ).read_text("utf-8")
    published = set(re.findall(r'status: ClassVar\[str\] = "([a-z0-9-]+)"', worker_stt))
    assert len(published) >= 5, f"имена отказов воркера не нашлись: {published}"
    assert stt_consumer.TERMINAL_REFUSALS <= published, (
        "терминальными объявлены имена, которых воркер не печатает: "
        f"{stt_consumer.TERMINAL_REFUSALS - published}"
    )
    assert stt_consumer.TERMINAL_REFUSALS == {"recording-format-unsupported"}, (
        stt_consumer.TERMINAL_REFUSALS
    )
    assert "recording-not-stored" not in stt_consumer.TERMINAL_REFUSALS, (
        "несмонтированный том объявлен битым файлом: на неправильно собранном "
        "контуре каждый звонок навсегда стал бы failed"
    )


def test_the_event_carries_the_address_of_the_bytes_and_not_the_bytes() -> None:
    """``T-09-09-05``: в шину едет АДРЕС и сторона, а не байты и не текст.

    Команда — единственный производитель этого события, и её поля и есть
    полезная нагрузка журнала действий, который хранится БЕССРОЧНО. Ни одно из
    них не несёт содержимого разговора.
    """
    # С плана ``12.1-13`` адрес и сторона едут ДОРОЖКАМИ (``tracks``): по объекту на плечо.
    track = AttachCallRecording.model_fields["tracks"].annotation.__args__[0]  # type: ignore[union-attr]
    assert set(AttachCallRecording.model_fields) == {"call_uuid", "tracks"}
    track_fields = set(track.model_fields)
    assert track_fields == {"content_hash", "filename", "recording_format", "side"}, track_fields
    fields = set(AttachCallRecording.model_fields) | track_fields
    for forbidden in ("bytes", "payload", "audio", "text", "transcript", "base64"):
        assert not any(forbidden in name for name in fields), (
            f"поле {forbidden!r} в команде присоединения: содержимое разговора "
            "уехало бы в app.action_log, который хранится БЕССРОЧНО"
        )


def test_the_side_of_the_track_is_declared_by_the_contour_and_not_guessed() -> None:
    """Сторона приезжает ОТ КОНТУРА, который сам назвал файлы плечами.

    ``MixMonitor`` пишет ``r()``/``t()`` РАЗДЕЛЬНО, и тот, кто настроил
    диалплан, знает, какой файл чей. Вывести сторону из звука значило бы
    диаризацию по смешанному файлу — знание, которого у продукта нет; вывести из
    имени файла значило бы построить поведение на строке из-за границы доверия.

    Дом словаря сторон ОДИН на стороне сервера, и это тот же приём, что у семи
    состояний расшифровки: кортеж плюс узел схемы, сверяющий его с ``CHECK``.
    """
    assert CALL_SIDES == ("client", "internal"), CALL_SIDES
    with pytest.raises(ValidationError):
        test_call_recording.attach_command(
            uuid.uuid4(),
            "a" * 64,
            filename="1773572651.4417-r.wav16",
            recording_format="wav16",
            side="unknown",
        )


# ---------------------------------------------------------------------------
# Задача 2: живой контур — состояния, идемпотентность, два вида отказа
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_the_states_move_the_product_way_and_transcribing_is_not_queued(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """``queued`` → ``transcribing`` → ``done``, и второе НЕ ставится первым.

    Два разных «ждать» есть ВИДИМОЕ ЛИЦО критерия 4 (``P9-08``): звонок
    физически стоит в очереди, пока работает ``ask``, ``agent.run`` или
    ``index.build``. Слово «Расшифровывается» на звонке, которым сейчас никто не
    занят, — неправда о продукте, и узел утверждает ровно её отсутствие:
    состояние ПОСЛЕ присоединения равно ``queued``, а ``transcribing``
    появляется только когда воркер ВЗЯЛ слот.
    """
    trigger = await attach_a_recording(database, domain, store_root)

    assert await state_of(database, domain, trigger.call_uuid) == STATE_AFTER_ATTACH == "queued"

    seen: list[str] = []

    async def watch(**_: Any) -> Transcribed:
        seen.append(await state_of(database, domain, trigger.call_uuid))
        return one_track_answer()

    outcome = await stt_consumer.transcribe_one(trigger, deps_with(database, FakeStt(watch)))
    assert outcome is stt_consumer.SttOutcome.RECORDED, outcome

    assert seen == [STATE_WHILE_TRANSCRIBING], (
        f"во время обращения к воркеру состояние было {seen}, а обязано быть "
        f"{STATE_WHILE_TRANSCRIBING!r}: иначе два разных «ждать» слились в одно"
    )
    assert await state_of(database, domain, trigger.call_uuid) == "done"


@pytest.mark.slow
@pytest.mark.db
async def test_a_second_delivery_does_not_create_a_second_version_of_the_transcript(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Повторная доставка — норма JetStream, а не отказ.

    Спайк ``S8`` фазы 6 доказал сверкой ``xmin``, что перевыдача СЛУЧИТСЯ:
    эффект и чекпойнт лежат в разных транзакциях. Значит безопасность повтора
    обязана быть свойством ПОСТРОЕНИЯ — заявкой состояния, — а не надеждой на то,
    что сообщение не придёт дважды.

    Считаются ВЕРСИИ, реплики и фрагменты: версия упала бы громко на ключе, а
    фрагменты получили бы новые ``ord`` от хвоста и удвоились бы ТИХО.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    faker = FakeStt()

    first = await stt_consumer.transcribe_one(trigger, deps_with(database, faker))
    assert first is stt_consumer.SttOutcome.RECORDED
    before = await counts_of(database, domain, trigger.call_uuid)
    assert before[0] == 1 and before[1] > 0 and before[2] > 0, before

    second = await stt_consumer.transcribe_one(trigger, deps_with(database, faker))

    assert second is stt_consumer.SttOutcome.ALREADY_TAKEN, second
    assert faker.calls == 1, "вторая доставка позвала воркера заново — слот занят дважды"
    after = await counts_of(database, domain, trigger.call_uuid)
    assert after == before, f"повторная доставка изменила счёт: было {before}, стало {after}"


@pytest.mark.slow
@pytest.mark.db
async def test_a_terminal_refusal_marks_the_call_failed_and_is_not_resent(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Нечитаемый формат — ``failed``, и сообщение подтверждается.

    Оставить его неподтверждённым значило бы молоть один битый файл вечно вместо
    работы — ровно то, от чего защищает ``term()`` у ядовитого payload'а.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    faker = FakeStt(refuse="recording-format-unsupported")

    outcome = await stt_consumer.transcribe_one(trigger, deps_with(database, faker))

    assert outcome is stt_consumer.SttOutcome.FAILED, outcome
    assert await state_of(database, domain, trigger.call_uuid) == "failed"


@pytest.mark.slow
@pytest.mark.db
async def test_a_non_terminal_refusal_returns_the_call_to_the_queue_and_is_resent(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Несмонтированный том — НЕ битый файл: звонок возвращается в очередь.

    **И возвращается он ЯВНО, а не остаётся в ``transcribing``.** Заявка уже
    сдвинула состояние; исключение, брошенное поверх неё без возврата, оставило
    бы звонок «расшифровывается» навсегда, а перевыдача упёрлась бы в
    собственную заявку и подтвердила бы сообщение за оригинал.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    faker = FakeStt(refuse="recording-not-stored")

    with pytest.raises(SttTranscribeFailed):
        await stt_consumer.transcribe_one(trigger, deps_with(database, faker))

    state = await state_of(database, domain, trigger.call_uuid)
    assert state == STATE_AFTER_ATTACH, (
        f"после нетерминального отказа звонок остался в {state!r}: перевыдача "
        "упёрлась бы в собственную заявку, и текст не появился бы никогда"
    )

    faker.refuse = None
    again = await stt_consumer.transcribe_one(trigger, deps_with(database, faker))
    assert again is stt_consumer.SttOutcome.RECORDED, again


@pytest.mark.slow
@pytest.mark.db
async def test_a_recorded_transcript_publishes_the_subject_the_index_listens_to(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """**Названо здесь, а не обнаружено через две волны.**

    ``record_call_event`` публикует ``interaction.created`` В МОМЕНТ СОБЫТИЯ —
    иначе строка ленты появилась бы позже самого звонка. Значит индекс клиента
    собирается по корпусу БЕЗ реплик звонка: их тогда ещё нет. Второго события не
    будет, если его не опубликовать здесь, и фрагменты звонка не попали бы в
    индекс НИКОГДА — молча, при исправной строке ленты.

    Событие уезжает ПОСЛЕ фрагментов и в ТОЙ ЖЕ транзакции: опубликуй раньше — и
    корпус соберётся пустым по той же причине.
    """
    trigger = await attach_a_recording(database, domain, store_root)
    before = await published_count(database, domain)

    recorded = await stt_consumer.transcribe_one(trigger, deps_with(database, FakeStt()))
    assert recorded is stt_consumer.SttOutcome.RECORDED

    assert await published_count(database, domain) == before + 1, (
        "расшифровка не опубликовала interaction.created: индекс клиента остался "
        "бы собранным по корпусу без реплик звонка"
    )
    assert agent_consumer.FILTER_SUBJECT == f"corecrm.*.events.{INTERACTION_CREATED}", (
        "консюмер агента слушает другой subject — значит утверждение про "
        "пробуждение агента перестало быть верным"
    )
    source = (SOURCE_ROOT / "adapters" / "stt_consumer.py").read_text("utf-8")
    assert "БУДИТ" in source, (
        "из докстроки консюмера исчезло объявление о том, что расшифровка будит "
        "агента ВТОРОЙ раз на том же звонке: следствие, не названное вслух, "
        "находят через две волны"
    )
