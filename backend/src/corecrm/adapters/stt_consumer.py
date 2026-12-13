"""Четвёртый durable-консюмер: присоединённая запись расшифровывается и ложится в индекс.

**Ни одного нового транспорта.** Шина публикует ``call.attach_recording`` в
``app.outbox``, релей (план ``03-11``) уносит строку в
``corecrm.{tenant}.events.call.attach_recording``. Этот модуль — ЧЕТВЁРТЫЙ
читатель того же стрима рядом с ``indexer`` (воркер), ``agent`` и ``docparse``:
своё durable-имя, своя позиция чтения на сервере, свой фильтр. Форма списана с
``adapters/doc_consumer.py`` целиком, включая приём «``StreamConfig`` здесь не
объявляется: имя стрима приезжает импортом из релея» — четвёртое объявление
стало бы четвёртым местом расхождения.

**Прямая публикация из обработчика запрещена**, и запрет этот механический:
команда пишет строку в ``app.outbox`` ТОЙ ЖЕ транзакцией, которой меняет
состояние звонка. Публикуй обработчик сам — и краш между ``commit`` и
``publish`` дал бы звонок с байтами, которого расшифровка не увидит никогда.

ПОЧЕМУ КОНСЮМЕР В ``adapters``, А ЗАПИСЬ — В ``app``
----------------------------------------------------

``nats`` запрещён слоям ``app``/``domain`` контрактом слоёв, и это не
формальность: запись, умеющая читать очередь, не прогонялась бы в полосе без
брокера. Консюмер собирает повод, зовёт расшифровку у воркера и передаёт
ДОРОЖКИ в ``app.telephony.transcript.record_transcript``; про то, откуда взялся
повод, та не спрашивает.

ТРИ РАЗНЫХ «ЖДАТЬ», И ДВА ИЗ НИХ ДВИГАЕТ ЭТОТ МОДУЛЬ
-----------------------------------------------------

``awaiting_recording`` (записи нет) — не его; ``queued`` ставит команда
присоединения. Этот модуль переводит ``queued`` → ``transcribing`` в момент,
когда воркер ВЗЯЛ работу, и ``transcribing`` → ``done``/``failed`` по исходу.

**Различие ``queued`` и ``transcribing`` есть ВИДИМОЕ ЛИЦО критерия 4**
(``P9-08``). Полоса STT — жёстко один поток, класс ``stt`` последний по рангу и
вытесняется первым. Значит звонок физически стоит в очереди, пока работает
``ask``, ``agent.run`` или ``index.build``, и слово «Расшифровывается» на
звонке, которым сейчас никто не занят, — неправда о продукте. Сливать их нельзя
даже «для простоты».

ЗАЯВКА СОСТОЯНИЯ — ЭТО КЛЮЧ ИДЕМПОТЕНТНОСТИ, А НЕ ВЕЖЛИВОСТЬ РЕТРАЯ
--------------------------------------------------------------------

Спайк ``S8`` фазы 6 доказал сверкой ``xmin``, что шаговый чекпойнт даёт
at-least-once: эффект и чекпойнт лежат в РАЗНЫХ транзакциях (932/933, 952/953,
1058/1059), а убийство внутри шага отправило письмо дважды, потом трижды. Значит
перевыдача СЛУЧИТСЯ при любом решении, и вторая доставка обязана быть
безопасной по построению. Здесь она безопасна потому, что
:func:`~corecrm.app.telephony.recording.claim_for_transcription` требует
состояния ``queued``, а первая доставка его уже сняла.

**Возврат в очередь при НЕтерминальном отказе — вторая половина того же
механизма.** Заявка сдвинула состояние; исключение, брошенное поверх неё без
возврата, оставило бы звонок «расшифровывается» навсегда, а перевыдача упёрлась
бы в собственную заявку и подтвердила бы сообщение за оригинал.

**С ЭТОГО ПЛАНА КАЖДАЯ РАСШИФРОВКА БУДИТ АГЕНТА ВТОРОЙ РАЗ НА ТОМ ЖЕ ЗВОНКЕ**
-------------------------------------------------------------------------------

``record_call_event`` публикует ``interaction.created`` В МОМЕНТ СОБЫТИЯ —
иначе строка ленты появилась бы позже самого звонка. Значит корпус клиента
собирается БЕЗ реплик звонка: их тогда ещё нет, и второго события не будет, если
его не опубликовать здесь. Публикация после записи спанов — единственное, что
кладёт фрагменты звонка в индекс; без неё «звонок доехал до ленты» было бы
правдой, а «звонок отвечает на вопрос» — нет.

Цена названа: ``agent_consumer.FILTER_SUBJECT`` — тот же subject, поэтому агент
получает ВТОРОЙ повод по тому же звонку. Ход обязан завершаться объявленным
исходом и не оставлять незакрытых строк ``app.agent_run``; это названо ЗДЕСЬ, а
не обнаружено через две волны.

НЕИСПОЛНИМОЕ СОБЫТИЕ ПИШЕТ СТРОКУ ЖУРНАЛА КОНТУРА (план ``11-09``, OPS-06)
--------------------------------------------------------------------------

Отказ, вылетевший из расшифровки наружу (повторяемый отказ воркера, отказ базы
после заявки), до этого плана оставлял след ТОЛЬКО в строке лога
``telephony.consumer.loop.retry``. Теперь он ложится строкой ``app.contour_error``
тенанта звонка с компонентом :data:`DURABLE_NAME` (ключ реестра здоровья
``stttranscribe``) и кодом из ТИПА отказа: отказ воркера —
:data:`~corecrm.app.failures.WORKER_REFUSED`, остальное —
:func:`~corecrm.app.failures.classify`. Терминальные отказы строки журнала НЕ
дают: звонок получает ``failed`` и говорит об этом своей строкой ленты.

**Граница «ничего, кроме записи» сдвинута решением владельца ``D-11-17`` (план
``11-23``).** До него возврат заявки, неподтверждение сообщения и ``raise`` шли
при любом отказе, а строка журнала была добавкой к ним. Теперь отказ с
ПОСТОЯННЫМ кодом (:func:`~corecrm.app.failures.is_permanent` —
``event.subject_missing``: запись, на которую ссылается событие, исчезла и не
появится) после ЛЕГШЕЙ строки журнала завершается (``term()``), и строка — его
последний след. Возврат заявки при этом остаётся на месте: его делает
:func:`transcribe_one` раньше, чем отказ доходит до прохода. Лечимый отказ
(``worker.refused``) перевыдаётся как прежде. Постоянный отказ, чья строка НЕ
легла (тенанта нет — граница ``11-09``; запись отказала), тоже перевыдаётся:
завершить его значило бы стереть событие без следа. Предела перевыдач и
парковки по-прежнему нет — владелец отверг их прямо. Довод порядка «строка,
затем ``term()``» — в докстроке ``agent_consumer.agent_pass``.

**Звонок, оставшийся в ``queued`` после ``term()`` — объявленная цена.** Внешний
ключ может быть нарушен не на самом звонке, а на ДРУГОЙ записи (например, лицо
или карточку удалили, пока звонок ждал расшифровки). Тогда строка ``app.call``
жива, :func:`transcribe_one` вернул её в ``queued``, а события, которое повело бы
её к расшифровке, больше нет. Строка «Расшифровка звонков» вкладки «Здоровье»
считает такой звонок в ``pending`` (тот же класс, что ``D-11-18``: звонки в
ожидании без события), а объяснение ему — строка журнала с этим кодом.
Автоматического возврата такого звонка в работу в v1 нет.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final, LiteralString

import nats
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import ConsumerConfig

from corecrm.adapters.nats_relay import (
    RECONNECT_BACKOFF_SECONDS,
    STREAM_NAME,
    ensure_stream,
)
from corecrm.adapters.stt_worker import TRANSCRIBE_TIMEOUT_SECONDS, SttTranscribeFailed
from corecrm.app import failures
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.failures import TenantSession
from corecrm.app.mail.ingest import INTERACTION_CREATED, PAYLOAD_ACTOR_KIND, PAYLOAD_DEPTH
from corecrm.app.outbox import publish
from corecrm.app.ports import UnitOfWork
from corecrm.app.telephony.recording import (
    STATE_AFTER_FAILURE,
    STATE_WHILE_TRANSCRIBING,
    claim_for_transcription,
    mark_transcription_failed,
    release_stuck_transcription,
    release_to_the_queue,
    speakers_of,
    state_of_call,
)
from corecrm.app.telephony.transcript import (
    TRANSCRIPT_STATE_DONE,
    RecognisedTrack,
    TranscriptRefused,
    record_transcript,
)
from corecrm.domain.ids import TenantId
from corecrm.logging import get_logger

__all__ = [
    "ACK_WAIT_SECONDS",
    "DURABLE_NAME",
    "FETCH_BATCH",
    "FETCH_TIMEOUT_SECONDS",
    "FILTER_SUBJECT",
    "TERMINAL_REFUSALS",
    "DepsFn",
    "SttOutcome",
    "SttTrigger",
    "TranscribeDeps",
    "ensure_consumer",
    "failure_of",
    "run_stt_consumer",
    "stt_pass",
    "subscribe",
    "transcribe_one",
]

log = get_logger("corecrm.telephony.consumer")

# ---------------------------------------------------------------------------
# Настройки консюмера. StreamConfig НЕ объявляется здесь: имя стрима и его
# subjects приезжают импортом из релея (``nats_relay``).
# ---------------------------------------------------------------------------

#: Имя durable-консюмера. Четвёртый рядом с ``indexer``, ``agent`` и
#: ``docparse``, а не вместо них: одно сообщение получают все четверо, каждый со
#: своей позицией чтения.
DURABLE_NAME: Final = "stttranscribe"

#: Что вычитывает расшифровка. Имя КОМАНДЫ, а не доменного события: строку
#: ``app.outbox`` пишет ШИНА, и subject'ом она ставит имя команды
#: (``bus.py``: ``subject=meta.name``). Имя берётся у самой команды, а не
#: повторяется литералом: переименование команды увело бы subject, и фильтр
#: перестал бы ловить — молча, потому что пустая очередь неотличима от
#: «звонков с записью нет».
FILTER_SUBJECT: Final = f"corecrm.*.events.{AttachCallRecording.Meta.name}"

#: Сколько сервер ждёт подтверждения, прежде чем выдать сообщение снова, секунды.
#:
#: **Арифметика и следствие.** Клиент расшифровки ждёт ответа воркера
#: :data:`~corecrm.adapters.stt_worker.TRANSCRIBE_TIMEOUT_SECONDS` = 2320 с (660
#: — чужая работа впереди в очереди к модели, 1656 — своя на потолке разговора);
#: сверх этого идёт транзакция записи версии, реплик и фрагментов. 2440 = 2320 +
#: 120 запаса, и форма та же, что у консюмера документов (780 = 660 + 120) и
#: агента (420 = 300 + 120).
#:
#: Умолчание JetStream — **30 с** — здесь непригодно ПО ПОСТРОЕНИЮ и дороже, чем
#: у документов: переотправка пришла бы посреди живой расшифровки, копия взяла
#: бы ТОТ ЖЕ единственный слот к процессору, и один звонок считался бы дважды
#: параллельно на контуре, где параллельности нет (``T-09-09-02``).
#:
#: **Число СЧИТАЕТСЯ, а не повторяется**, и в этом отличие от консюмера
#: документов, где стоит литерал 780. Два числа, обязанные быть согласованными и
#: живущие в разных файлах, расходятся молча; здесь расхождение невозможно по
#: построению, а узел согласования стоит сверх того — он краснеет, если кто-то
#: заменит выражение литералом.
ACK_WAIT_SECONDS: Final = TRANSCRIBE_TIMEOUT_SECONDS + 120.0

#: Сколько сообщений забирает один pull. **Единица, и это не осторожность.**
#: Расшифровка длится МИНУТЫ; сообщения, взятые в тот же батч, ждали бы своей
#: очереди неподтверждёнными, и :data:`ACK_WAIT_SECONDS` перестал бы их
#: покрывать уже на втором.
FETCH_BATCH: Final = 1

#: Сколько ждать сообщений, прежде чем спросить сервер заново, секунды.
FETCH_TIMEOUT_SECONDS: Final = 30

#: Отказы расшифровки, после которых ПОВТОРЯТЬ НЕЧЕГО: файл не изменится.
#:
#: Ровно ОДИН, и это не экономия. ``recording-format-unsupported`` означает
#: «этих байтов прочитать нечем»: Asterisk записал GSM или µ-law, стандартный
#: ``wave`` их не читает, перекодировать в поставке нечем. Повтор не поможет
#: никогда, и звонок получает ``failed`` с машинной причиной.
#:
#: Остальные пять имён воркера — ``recording-not-stored``, ``stt-weights-absent``,
#: ``stt-timestamps-lost``, ``stt-hardware-profile-absent``,
#: ``transcription-refused`` — и любое будущее шестое повторяемы ПО УМОЛЧАНИЮ,
#: потому что множество объявлено ДОПОЛНЕНИЕМ. Ошибиться в эту сторону дешевле:
#: «не расшифровалось, повторим» чинится администратором, «объявлено битым» — нет.
#:
#: Самый частый из повторяемых — ``recording-not-stored``: так выглядит том
#: хранилища, смонтированный НЕ обоим процессам. Пометь его ``failed`` — и на
#: неправильно собранном контуре каждый звонок навсегда стал бы битым.
TERMINAL_REFUSALS: Final = frozenset({"recording-format-unsupported"})

#: Дорожки звонка — строки ``app.call_track`` (ревизия ``0049``, план ``12.1-13``). Отсюда
#: расшифровка узнаёт ОБА факта, которых нет в событии шины: адрес байтов и СТОРОНУ плеча.
#:
#: Звонок — из события (``subject_id``), тенант — RLS транзакции контура. Порядок — по
#: стороне: детерминированный, и тот же, в каком плечи лежат в ответе воркера.
_TRACKS_SQL: Final[LiteralString] = (
    "select content_hash, side from app.call_track where call_uuid = %s order by side"
)


class SttOutcome(StrEnum):
    """Чем кончился ВЫЗОВ расшифровки. Ни один исход не молчит.

    У каждого члена записано ДВА факта: пишет ли он состояние звонка и
    подтверждает ли он сообщение шины.

    * ``RECORDED`` и ``FAILED`` пишут состояние; сообщение подтверждают.
    * ``ALREADY_TAKEN`` не пишет ничего и работой не является — это свойство
      ДОСТАВКИ, ровно как ``ALREADY_PARSED`` у разбора; сообщение подтверждает,
      потому что в состояниях ``done``/``failed``/``no_recording``/
      ``recording_deleted`` делать нечего НИКОГДА.
    * ``INCOMPLETE`` — событие, из которого расшифровка не собирается: разбирать
      нечего, состояние получает ``failed``, сообщение подтверждается.
    * ``STILL_RUNNING`` — **ТРЕТИЙ ИСХОД ДОСТАВКИ В ЭТОМ ДЕРЕВЕ, И ОН ЕДИНСТВЕННЫЙ,
      КТО СООБЩЕНИЕ НЕ ПОДТВЕРЖДАЕТ.** Заявка не удалась, а состояние звонка —
      ``transcribing``: его держит либо живой оригинал, либо процесс, умерший
      между заявкой и возвратом. Состояние сам он НЕ пишет: пишет попытка
      :func:`~corecrm.app.telephony.recording.release_stuck_transcription`, и
      только если срок от МОМЕНТА ЗАЯВКИ вышел (ревизия ``0050``); вернув звонок,
      она той же транзакцией публикует событие присоединения заново.

      **Цена названа числом, прочитанным у продукта, а не вписанным:** сообщение
      остаётся неподтверждённым, значит следующая попытка придёт через
      :data:`ACK_WAIT_SECONDS` — то есть примерно через сорок минут. Именно
      поэтому возврат зависших ПО ВРЕМЕНИ обязателен: без него этот исход стал
      бы вечным кругом перевыдач, и звонок мололся бы в очереди навсегда.
    """

    RECORDED = "recorded"
    FAILED = "failed"
    ALREADY_TAKEN = "already_taken"
    INCOMPLETE = "incomplete"
    STILL_RUNNING = "still_running"


@dataclass(frozen=True, slots=True)
class SttTrigger:
    """Повод для расшифровки: тенант, строка звонка и действие присоединения."""

    tenant_id: uuid.UUID
    call_uuid: uuid.UUID
    action_id: int


@dataclass(frozen=True, slots=True)
class TranscribeDeps:
    """Всё, чем расшифровка располагает. Собирает их процесс (``cli.py``).

    ``session`` — функция, а не готовая транзакция, и по той же причине, что у
    разбора: расшифровка открывает ТРИ — заявку, чтение дорожек и рабочую на
    запись, — потому что между ними стоит обращение к воркеру длиной до сорока
    минут. Держать транзакцию открытой всё это время значило бы держать
    соединение и строчную блокировку ради ожидания сети.
    """

    session: Callable[[uuid.UUID], AbstractAsyncContextManager[UnitOfWork]]
    transcriber: Any


#: Сборка зависимостей расшифровки по тенанту. Живёт в процессе (``cli.py``), а
#: не здесь: консюмер знает про очередь, а не про то, из чего собран контур.
DepsFn = Callable[[uuid.UUID], Awaitable[TranscribeDeps]]


async def ensure_consumer(
    js: JetStreamContext,
    *,
    durable: str = DURABLE_NAME,
    ack_wait: float = ACK_WAIT_SECONDS,
) -> None:
    """Идемпотентно объявить durable-консюмера С НУЖНЫМ ``ack_wait``.

    Отдельным шагом, а не аргументом ``pull_subscribe``, и по той же причине,
    что у агента и разбора: ``nats-py`` 2.15 создаёт консюмера только если его
    ещё нет, и на существующем durable переданный ``config`` игнорируется МОЛЧА.
    Консюмер, однажды созданный с умолчанием 30 с, так и остался бы на 30 с, а
    константа выше стала бы комментарием.
    """
    await js.add_consumer(
        STREAM_NAME,
        config=ConsumerConfig(
            durable_name=durable,
            filter_subject=FILTER_SUBJECT,
            ack_wait=ack_wait,
        ),
    )


async def subscribe(js: JetStreamContext) -> JetStreamContext.PullSubscription:
    """Стрим, консюмер с нужным ``ack_wait``, привязка к нему."""
    await ensure_stream(js)
    await ensure_consumer(js)
    return await js.pull_subscribe_bind(DURABLE_NAME, stream=STREAM_NAME)


def _trigger(msg: Msg, payload: Mapping[str, Any]) -> SttTrigger | None:
    """Повод из сообщения. ``None`` — событие расшифровкой не оборачивается.

    ``tenant_id`` берётся из subject-сегмента [1] (``corecrm.{tenant}.events.…``
    — форма релея), остальное из payload шины. ``subject_id`` у этой команды
    есть ЗВОНОК (``Subject("call", "call_uuid")``), а не карточка: у звонка с
    незнакомого номера ``client_id`` пуст, и субъект-клиент пришлось бы выдумать.
    """
    try:
        tenant_id = uuid.UUID(msg.subject.split(".")[1])
        call_uuid = uuid.UUID(str(payload["subject_id"]))
        action_id = int(payload["action_id"])
    except (KeyError, ValueError, IndexError, TypeError):
        return None
    return SttTrigger(tenant_id=tenant_id, call_uuid=call_uuid, action_id=action_id)


async def _tracks_of(uow: UnitOfWork, trigger: SttTrigger) -> tuple[tuple[str, str], ...]:
    """Дорожки звонка — строками ``app.call_track``, по паре «адрес байтов, сторона».

    **Дорожек столько, сколько плеч присоединила команда — одна или две** (``D-09-14``
    закрыт планом ``12.1-13``): оба плеча едут одной командой ``call.attach_recording``
    (поле ``tracks``) и лежат строками таблицы, а не в параметрах действия. Прежний дом —
    ``app.action_log.params`` — нёс одну дорожку, и второе плечо до воркера не доезжало
    (``sides = 1``). Подставлять второе имя, выведенное из первого заменой суффикса,
    по-прежнему ЗАПРЕЩЕНО: стороны и адреса называет контур, а не догадка.

    Пусто — у звонка дорожек нет (присоединён до ревизии ``0049`` или строка исчезла):
    вызывающий пометит расшифровку ``failed`` с причиной ``recording-address-absent``.
    """
    cursor = await uow.execute(_TRACKS_SQL, (str(trigger.call_uuid),))
    return tuple((str(content_hash), str(side)) for content_hash, side in await cursor.fetchall())


def _named(tracks: Sequence[RecognisedTrack], speakers: Any) -> tuple[RecognisedTrack, ...]:
    """Проставить говорящих. Воркер их не знает и знать не может.

    Он видит байты и сторону; имя лица живёт в карточке, имя сотрудника — в
    контуре. Замена ОДНОГО поля, а не сборка новой формы: перенос через границу
    процессов обязан быть переименованием нуля полей.
    """
    return tuple(dataclasses.replace(track, author=speakers.of(track.side)) for track in tracks)


async def transcribe_one(trigger: SttTrigger, deps: TranscribeDeps) -> SttOutcome:
    """Расшифровка одного звонка целиком: заявка → воркер → запись → событие.

    Транзакций ТРИ, и границы между ними несущие. Первая берёт заявку и читает
    дорожки звонка; между ней и второй стоит обращение к воркеру длиной до
    сорока минут; вторая пишет версию, реплики, фрагменты и событие — либо
    возвращает звонок в очередь, либо помечает его ``failed``.

    **Порядок внутри ПОСЛЕДНЕЙ транзакции несущий:** версия и реплики → фрагменты
    → событие ``interaction.created``. Событие последним потому, что его читает
    индексатор воркера и строит корпус из ``public.content_span``: опубликуй
    раньше фрагментов — и корпус соберётся без реплик звонка, а настоящий не
    соберётся никогда, потому что третьего события не будет.
    """
    async with deps.session(trigger.tenant_id) as uow:
        if not await claim_for_transcription(uow, call_uuid=trigger.call_uuid):
            # Состояние уже не `queued`, и ветка эта БОЛЬШЕ НЕ ОДНА. Состояние
            # читается, потому что «делать нечего» и «звонок кто-то держит» —
            # разные события доставки: первое подтверждает сообщение, второе
            # не имеет права его подтвердить.
            state_now = await state_of_call(uow, call_uuid=trigger.call_uuid)
            if state_now == STATE_WHILE_TRANSCRIBING:
                # Держит его либо живой оригинал, либо процесс, умерший между
                # заявкой и возвратом. Различает их МОМЕНТ ЗАЯВКИ (ревизия 0050):
                # пробуется возврат по нему — вернувший публикует событие заново, —
                # а это сообщение остаётся неподтверждённым и придёт снова.
                unstuck = await release_stuck_transcription(
                    uow, call_uuid=trigger.call_uuid, now=datetime.now(UTC)
                )
                log.info(
                    "telephony.transcribe.still_running",
                    call_uuid=str(trigger.call_uuid),
                    tenant_id=str(trigger.tenant_id),
                    unstuck=unstuck,
                    retry_after_seconds=ACK_WAIT_SECONDS,
                )
                return SttOutcome.STILL_RUNNING
            # `done`, `failed`, `no_recording`, `recording_deleted` — состояния,
            # в которых делать нечего НИКОГДА. Сообщение подтверждается.
            log.info(
                "telephony.transcribe.already",
                call_uuid=str(trigger.call_uuid),
                tenant_id=str(trigger.tenant_id),
                state=state_now,
            )
            return SttOutcome.ALREADY_TAKEN
        tracks = await _tracks_of(uow, trigger)
        speakers = await speakers_of(uow, call_uuid=trigger.call_uuid)

    # ЗАЯВКА СНЯТА — И ВСЁ, ЧТО НИЖЕ, ОХРАНЯЕТСЯ ЦЕЛИКОМ. Она сдвинула состояние
    # ОТДЕЛЬНОЙ закоммиченной транзакцией и переживает смерть процесса; значит
    # снять её обязан тот, кто её снял, на ВСЯКОМ отказе после неё — включая
    # отказ БД на вставке версии, отказ публикации и `CancelledError`.
    try:
        if not tracks or speakers is None:
            async with deps.session(trigger.tenant_id) as uow:
                await mark_transcription_failed(
                    uow, call_uuid=trigger.call_uuid, refusal="recording-address-absent"
                )
            log.info(
                "telephony.transcribe.incomplete",
                action_id=trigger.action_id,
                tenant_id=str(trigger.tenant_id),
            )
            return SttOutcome.INCOMPLETE

        transcribed = await deps.transcriber.transcribe(tenant_id=trigger.tenant_id, tracks=tracks)

        # **Запись без распознанной речи — НЕ `done`, и это не вкус.** Состояние
        # `done` ОБЕЩАЕТ, что текст есть, и пустое раскрытие под ним читается как
        # «они молчали четырнадцать минут». Писатель это обещание стережёт
        # (`EmptyTranscriptIsNotDone`), но отдать ему `done` и поймать отказ значило
        # бы узнать про молчание исключением; состояние выводится ЗДЕСЬ, до записи.
        spoken = any(track.replies for track in transcribed.tracks)
        state = TRANSCRIPT_STATE_DONE if spoken else STATE_AFTER_FAILURE

        async with deps.session(trigger.tenant_id) as uow:
            try:
                recorded = await record_transcript(
                    uow,
                    tenant_id=trigger.tenant_id,
                    call_uuid=trigger.call_uuid,
                    tracks=_named(transcribed.tracks, speakers),
                    transcript_state=state,
                )
            except TranscriptRefused as refused:
                # Отказ ПИСАТЕЛЯ детерминирован: те же дорожки дадут тот же отказ, и
                # повторять его бессмысленно. Сообщение подтверждается, звонок
                # получает `failed` с именем отказа — иначе он остался бы
                # «расшифровывается» навсегда, а перевыдача мололась бы вечно.
                log.warning(
                    "telephony.transcribe.refused",
                    call_uuid=str(trigger.call_uuid),
                    error=type(refused).__name__,
                    detail=str(refused),
                )
                refused_name = type(refused).__name__
            else:
                refused_name = ""
                if recorded.interaction_id is not None:
                    # ПОСЛЕ версии, реплик и фрагментов, и в ТОЙ ЖЕ транзакции.
                    # `actor_kind='system'` потому, что расшифровка есть работа
                    # КОНТУРА: звонок сделал человек, но событие породил процесс.
                    await publish(
                        uow,
                        tenant=TenantId(trigger.tenant_id),
                        subject=INTERACTION_CREATED,
                        payload={
                            "interaction_id": str(recorded.interaction_id),
                            "client_id": str(recorded.client_id),
                            "action_id": trigger.action_id,
                            PAYLOAD_ACTOR_KIND: "system",
                            PAYLOAD_DEPTH: 0,
                        },
                    )

        if refused_name:
            async with deps.session(trigger.tenant_id) as uow:
                await mark_transcription_failed(
                    uow, call_uuid=trigger.call_uuid, refusal=refused_name
                )
            return SttOutcome.FAILED

        _say(trigger, recorded, transcribed)
        return SttOutcome.RECORDED if spoken else SttOutcome.FAILED

    except SttTranscribeFailed as refused:
        if refused.status not in TERMINAL_REFUSALS:
            # Повторять НАДО: звонок ждёт починки контура, а не объявления
            # битым. Состояние возвращается в очередь ЯВНО, иначе перевыдача
            # упрётся в собственную заявку; сообщение остаётся неподтверждённым.
            async with deps.session(trigger.tenant_id) as uow:
                await release_to_the_queue(uow, call_uuid=trigger.call_uuid, reason=refused.status)
            raise
        async with deps.session(trigger.tenant_id) as uow:
            await mark_transcription_failed(
                uow, call_uuid=trigger.call_uuid, refusal=refused.status
            )
        return SttOutcome.FAILED
    except BaseException:
        # **ВСЁ ОСТАЛЬНОЕ, ЧТО МОЖЕТ СЛУЧИТЬСЯ ПОСЛЕ ЗАЯВКИ.** `BaseException`, а
        # не `Exception`, потому что `CancelledError` наследует первый и веткой
        # выше не ловится — а именно она приходит на штатном рестарте
        # контейнера. Тот же довод стоит в четырёх домах: `run_stt_consumer`
        # ниже, `agent_consumer:383`, `doc_consumer:496`, `nats_relay:219`.
        #
        # Стоит ПОСЛЕ `except SttTranscribeFailed` намеренно: поменяй ветки
        # местами — и терминальные отказы расшифровки перестали бы различаться.
        # Двойного возврата не возникает: `raise` внутри соседнего `except` не
        # ловится этим `except` того же `try`.
        #
        # **Граница названа:** если отмена пришла ПОВТОРНО, возврат не доедет —
        # его собственный `await` поднимет `CancelledError` снова. Ровно на этот
        # путь и поставлен возврат по времени: звонок вернётся в очередь через
        # `TRANSCRIPTION_WAIT` от момента заявки — проходом `sweep` или
        # перевыдачей, — а не надеждой.
        async with deps.session(trigger.tenant_id) as uow:
            await release_to_the_queue(uow, call_uuid=trigger.call_uuid, reason="interrupted")
        raise


def _say(trigger: SttTrigger, recorded: Any, transcribed: Any) -> None:
    """Строка журнала эксплуатации. Пишется на КАЖДОЙ расшифровке.

    Включая удавшуюся, и это не многословие: лог, молчащий на исправном звонке,
    не даёт базы для сравнения в тот день, когда расшифровка вдруг стала
    занимать вдвое дольше. Числа слота (``held_ms``, ``yields``,
    ``segments_count``) едут сюда потому, что критерий 4 меряется журналом
    выдач слота, а не порогом TTFT (план ``09-05``).
    """
    log.info(
        "telephony.transcribe.done",
        call_uuid=str(trigger.call_uuid),
        tenant_id=str(trigger.tenant_id),
        transcript_id=str(recorded.transcript_id),
        sides=recorded.sides,
        redone=recorded.redone,
        replies_written=recorded.replies_written,
        spans_written=recorded.spans_written,
        segments_count=transcribed.segments_count,
        yields=transcribed.yields,
        held_ms=transcribed.held_ms,
    )


def failure_of(failed: BaseException) -> failures.Failure:
    """Код отказа расшифровки ПО ТИПУ: отказ воркера — свой код, остальное — общий разбор.

    Тип адаптера (:class:`SttTranscribeFailed`) слою ``app`` недоступен по
    контракту слоёв, поэтому его сводит к коду ЗДЕСЬ, кодом из того же перечня
    :data:`~corecrm.app.failures.FAILURES`, — второго перечня не заводится.
    """
    if isinstance(failed, SttTranscribeFailed):
        return failures.WORKER_REFUSED
    return failures.classify(failed)


async def stt_pass(
    psub: JetStreamContext.PullSubscription,
    *,
    deps_for: DepsFn,
    journal: TenantSession,
    batch: int = FETCH_BATCH,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> int:
    """Один проход: pull → расшифровка → ``ack`` ПО ИСХОДУ. Возвращает число расшифрованных.

    Вынесен из вечного цикла намеренно — по образцу ``relay_pass``,
    ``agent_pass`` и ``docparse_pass``: узлы зовут его напрямую и смотрят
    состояние между проходами, без гонок и sleep'ов.

    ``ack`` — ПОСЛЕДНИМ, и это половина шва. JetStream перевыдаёт только
    НЕподтверждённое; подтвердить до записи значило бы превратить at-least-once
    в at-most-once, и краш между ``ack`` и коммитом терял бы звонок навсегда в
    состоянии ``transcribing``.

    **``ack`` стоит ПОД УСЛОВИЕМ ИСХОДА, а не безусловно, и вторая половина шва
    именно в этом.** :data:`SttOutcome.STILL_RUNNING` сообщение НЕ подтверждает:
    перевыдача, упёршаяся в чужую живую заявку, подтверждала бы его ЗА ОРИГИНАЛ,
    и звонок, чей оригинал умер, не подобрал бы никто. Цена третьего исхода
    названа числом продукта: неподтверждённое сообщение вернётся через
    :data:`ACK_WAIT_SECONDS` = 2440 с, то есть примерно через сорок минут.

    Остальные четыре исхода подтверждают сообщение, как и раньше. Граница здесь
    несущая в обе стороны: «не подтверждать никогда» дало бы вечный круг
    перевыдач, и её стережёт отдельный узел
    (``test_call_pipeline.test_a_redelivery_onto_a_finished_call_still_confirms_the_message_once``).
    """
    try:
        msgs = await psub.fetch(batch, timeout=timeout)
    except TimeoutError:
        # nats.errors.TimeoutError наследует TimeoutError: событий нет — это
        # нормальное состояние фоновой расшифровки, а не отказ.
        return 0

    done = 0
    for msg in msgs:
        try:
            payload = json.loads(msg.data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Нечитаемый payload — яд: без term() сервер перевыдавал бы его
            # вечно, и расшифровка молола бы одно сообщение вместо работы.
            log.warning("telephony.transcribe.poison", subject=msg.subject, error=repr(exc))
            await msg.term()
            continue

        trigger = _trigger(msg, payload) if isinstance(payload, dict) else None
        if trigger is None:
            log.info("telephony.transcribe.unreadable", subject=msg.subject)
            await msg.ack()
            continue

        try:
            deps = await deps_for(trigger.tenant_id)
            outcome = await transcribe_one(trigger, deps)
        except Exception as failed:
            # Строка журнала контура — первой; заявку уже вернул `transcribe_one`.
            # Затем постоянный код при легшей строке завершает событие (`term()`),
            # а всё остальное — тот же `raise`: сообщение не подтверждается
            # (граница — в докстроке модуля). `CancelledError` сюда не попадает.
            failure = failure_of(failed)
            recorded = await failures.journal_failure(
                journal, trigger.tenant_id, component=DURABLE_NAME, failure=failure
            )
            if failures.is_permanent(failure) and recorded:
                await msg.term()
                log.warning(
                    "telephony.transcribe.terminated",
                    code=failure.code,
                    tenant_id=str(trigger.tenant_id),
                    call_uuid=str(trigger.call_uuid),
                    error=type(failed).__name__,
                )
                continue
            raise
        if outcome is SttOutcome.STILL_RUNNING:
            # **ЕДИНСТВЕННЫЙ ИСХОД, КОТОРЫЙ СООБЩЕНИЕ НЕ ПОДТВЕРЖДАЕТ.** Звонок
            # держит кто-то другой: либо живой оригинал, либо процесс, умерший
            # между заявкой и возвратом. Подтверди здесь — и перевыдача
            # подтвердила бы сообщение ЗА ОРИГИНАЛ, то есть умерший оригинал
            # больше не подобрал бы никто.
            continue
        # ACK ПОСЛЕ РАБОТЫ. Исключение наружу НЕ гасится: сообщение остаётся
        # неподтверждённым, сервер перевыдаст его после ACK_WAIT_SECONDS, а
        # дефект будет видно. Свернуть его в «не расшифровалось, ack» значило бы
        # тихо терять звонки.
        await msg.ack()
        if outcome is SttOutcome.RECORDED:
            done += 1
    return done


async def run_stt_consumer(*, nats_url: str, deps_for: DepsFn, journal: TenantSession) -> None:
    """Вечный цикл расшифровки: подключение → стрим и консюмер → проход.

    Ошибка соединения (NATS перезапустился, БД моргнула) — не смерть процесса:
    клиент закрывается, пауза :data:`RECONNECT_BACKOFF_SECONDS`, подключение
    заново; durable-консюмер переживает разрыв на сервере, и чтение продолжается
    с места остановки.

    **Watchdog у этого процесса ЕСТЬ, и зовут его**
    :func:`~corecrm.app.telephony.recording.release_stuck_transcription`. До плана
    ``09-18`` эта докстрока обещала watchdog'а, которого не существовало ни одной
    строкой, и звонок, чей процесс убили между заявкой и возвратом, висел
    «Расшифровывается» навсегда.

    Сверки между проходами в ЭТОМ процессе нет, и это решение с доводом, а не
    пропуск: звонок застревает только тем путём, на котором сообщение остаётся
    НЕподтверждённым, — значит возврат пробует сама перевыдача, проходом
    продукта. Перевыдача упирается в чужую заявку, получает
    :data:`SttOutcome.STILL_RUNNING`, зовёт возврат зависших по времени и
    сообщение при этом **не подтверждается** — следующая попытка придёт через
    :data:`ACK_WAIT_SECONDS` = 2440 с.

    Второй механизм — **возврат заявки** тем же писателем
    :func:`~corecrm.app.telephony.recording.release_to_the_queue`: заявка
    снимается на ВСЯКОМ отказе после неё, включая ``CancelledError``, поэтому
    расшифровка, шедшая в момент остановки, **не теряется**.

    Прежняя остаточная дыра — сообщение ушло из стрима (``max_age``, чистка,
    пересоздание консюмера), перевыдачи нет, и звать возврат некому (``D-09-29``) —
    закрыта планом ``12.1-15``: возврат по МОМЕНТУ ЗАЯВКИ зовёт и проход ``sweep``
    по времени, и вернувший публикует событие присоединения заново — сообщение
    появляется у этого консюмера снова, а не остаётся надеждой на перевыдачу.
    """
    while True:
        try:
            nc = await nats.connect(nats_url)
        except Exception as exc:  # любой отказ подключения = retry, не смерть
            log.warning("telephony.consumer.connect.retry", target="nats", error=repr(exc))
            await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
            continue
        try:
            psub = await subscribe(nc.jetstream())
            while True:
                await stt_pass(psub, deps_for=deps_for, journal=journal)
        except Exception as exc:  # разрыв любого рода = reconnect
            log.warning("telephony.consumer.loop.retry", error=repr(exc))
        finally:
            # Закрыть клиент и при штатном reconnect'е, и при отмене задачи:
            # CancelledError — BaseException и веткой выше не ловится.
            try:
                await nc.close()
            except Exception:  # закрытие уже мёртвого клиента ничего не должно
                pass
        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
