"""CHAN-08: байты записи доезжают до контура — в ОБЪЯВЛЕННОМ формате и по правилу.

ПУТЬ ЗАПИСИ ВЫБРАН: ``MixMonitor`` С ``r()``/``t()``, И ВЫБОР ОБРАТИМ КОНФИГОМ
-----------------------------------------------------------------------------

Путей два, и оба настоящие. Путь B (ARI ``snoopChannel`` + ``record``) удобен,
когда контур целиком в ARI и нужны события завершения записи
(``RecordingFinished``). Путь A (``MixMonitor`` из диалплана или командой ARI)
выбран потому, что **АТС заказчика обычно УЖЕ пишет звонки диалпланом**: путь B
потребовал бы отключить эту запись или смириться с двойной, а путь A встаёт на
то, что там уже работает.

**Выбор НЕ отменяет второго пути**, и это записано затем, чтобы следующий
читатель не счёл отсутствующую ветку недоделкой: заказчик может прийти с
контуром, где диалплана нет вовсе, и модуль обязан допустить путь B
КОНФИГУРАЦИЕЙ, а не форком. Команда :meth:`~corecrm.adapters.ari_client.
AriClient.snoop_channel` уже есть в адаптере ровно поэтому; недостающее —
настройка тенанта, а не код.

ФОРМАТ ПИННИТСЯ ПРОДУКТОМ, А НЕ НАСТРАИВАЕТСЯ НА АТС
----------------------------------------------------

``onnx-asr`` читает WAV стандартным модулем ``wave``, а он умеет **только
несжатый PCM**. Прогнано на этой машине (Python 3.13.4, план ``09-02``):
A-law — ``wave.Error: unknown format: 6``, µ-law — ``7``, GSM — ``49``.
Обходного пути в стандартной библиотеке НЕТ: ``audioop`` удалён (PEP 594),
``sunau``/``aifc`` удалены там же, а ffmpeg в поставку не входит (GPL, продукт
тиражируется).

Отсюда :data:`RECORDING_FORMATS` — **множество из двух**, и оно живёт ЗДЕСЬ, а
не в адаптере: адаптер знает протокол и не знает, что продукт способен
прочитать. ``.wav49`` отвергается ДО записи байтов и НАЗВАННОЙ причиной, а не
после неудачного чтения — Asterisk МОЛЧА превращает его в ``.WAV`` (GSM), то
есть в нечитаемый файл, и «пустой транскрипт» неотличим от тишины.

**Расширение ``wav16`` — буквально ``.wav16``**, а не ``.wav``. Любая логика
отбора файлов по одной строке ``".wav"`` пропустит его молча, притом что
``wave.open`` такой файл читает (на расширение он не смотрит). Поэтому отбор
идёт по :data:`RECORDING_SUFFIXES` — МНОЖЕСТВУ, а не по одной строке.

ПЛЕЧИ ПИШУТСЯ РАЗДЕЛЬНО, И ОПЦИЯ ``n`` НЕ ПЕРЕДАЁТСЯ НИКОГДА
------------------------------------------------------------

``n`` ОТКЛЮЧАЕТ вставку тишины, которая держит два файла (``r``/``t``) на одной
шкале. Без неё файлы имеют разную длину и разные нулевые точки — таймкоды двух
плеч не сводятся, слияние реплик по времени даёт неверный порядок разговора, и
выглядит это как «модель плохо распознала очерёдность». Запрет записан у места
вызова (:func:`mixmonitor_options`) и проверяется узлом.

.. warning::

   ``r()`` = ``AST_AUDIOHOOK_DIRECTION_READ`` = «Reading audio **in**»
   (``include/asterisk/audiohook.h:49``), то есть то, что записываемая сторона
   **ГОВОРИТ**; слово «receive» в документации приложения
   (``apps/app_mixmonitor.c:500``) читается ровно наоборот.

   Выведено чтением исходника и **ЗАМЕРЕНО спайком ``12.1-11``** на настоящем
   Asterisk 22.9.0: ``-r`` несёт 440 Гц клиента, ``-t`` — 1000 Гц оператора, три
   прогона одинаково, ``MixMonitor`` стоит на канале, обращённом к клиенту. Долг
   ``D-09-01`` закрыт замером; правило сторон забора — ``fetch.LEG_SIDES``.

СКАЧИВАЕМАЯ ЗАПИСЬ ОДНА, ДОРОЖЕК ДО ДВУХ (план ``12.1-13``, ``D-09-14`` закрыт)
--------------------------------------------------------------------------------

``app.call`` несёт ОДНУ пару ``recording_path``/``recording_sha256``, интерфейс —
ОДИН ``recording_href`` («дорога к байтам есть, и она одна», ``09-UI-SPEC``
P9-11). Это адрес ПЕРВОЙ дорожки — той, которую человек скачивает; его читают
лента, отчёт и ручка скачивания. Раздельные плечи — вход РАСШИФРОВКИ и предмет
СРОКА ХРАНЕНИЯ, а не вторая запись звонка: все дорожки, включая первую, лежат
строками ``app.call_track`` (ревизия ``0049``), по строке на плечо. Второй адрес на
``app.call`` был бы вторым домом того, что человек скачивает; адрес второго плеча
в бессрочном ``app.action_log.params`` пережил бы срок хранения молча — поэтому
дочерняя таблица. Единственный писатель обоих — :func:`attach_tracks` (команда
``call.attach_recording``), в одной транзакции. :func:`attach_recording` пишет
только адрес звонка — им пользуется сид, у которого есть адрес и нет ни байтов,
ни стороны.

ИМЯ ОТ АТС НИКОГДА НЕ СТАНОВИТСЯ ПУТЁМ
--------------------------------------

Байты ложатся портом :mod:`corecrm.app.documents.storage`: адрес считается ИЗ
ТЕНАНТА И ХЭША и только из них (:func:`~corecrm.app.documents.storage.path_for`
принимает ровно два аргумента — подставить имя файла в него НЕЧЕМ). Имя,
пришедшее от АТС, остаётся МЕТАДАННЫМ показа и расследования: ``MIXMONITOR_
FILENAME`` приходит из-за границы доверия, и путь, собранный хотя бы отчасти из
этой строки, ломается не при первой попытке обхода каталога, а при первой
УДАЧНОЙ — молча и один раз (``T-09-07-02``).

ВЕЧНОГО «ЕЩЁ НЕ ПРИШЛА» НЕ СУЩЕСТВУЕТ
-------------------------------------

Открытый вопрос 4 контракта интерфейса закрывается :data:`RECORDING_WAIT` —
ОДНИМ числом в ОДНОМ месте. Состояние, навсегда остающееся
``awaiting_recording``, — это тихая заглушка с лишним шагом: оно выглядит как
работа продукта и является его молчанием (P9-07).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, LiteralString
from uuid import UUID, uuid4

from corecrm.app.commands.base import CommandRejected
from corecrm.app.identity_keys import canonicalizer_for, key_of
from corecrm.app.outbox import publish
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import TenantId
from corecrm.logging import get_logger

__all__ = [
    "CONVERSATION_CEILING",
    "DELIVERY_WAIT",
    "PATH_TO_THE_BYTES_IS_A_DELIVERY_REQUIREMENT",
    "RECORDING_FORMATS",
    "RECORDING_FORMAT_DEFAULT",
    "RECORDING_SUFFIXES",
    "RECORDING_WAIT",
    "REJECTED_FORMATS",
    "SILENCE_SYNC_OPTION",
    "STATE_AFTER_ATTACH",
    "STATE_AFTER_DELETION",
    "STATE_AFTER_FAILURE",
    "STATE_AFTER_THE_WAIT",
    "STATE_WHILE_TRANSCRIBING",
    "STATE_WHILE_WAITING",
    "TRANSCRIPTION_WAIT",
    "AttachedRecording",
    "AwaitingCall",
    "CallSpeakers",
    "RecordingFormatNotSupported",
    "RecordingTrack",
    "attach_recording",
    "attach_tracks",
    "awaiting_call",
    "awaiting_calls",
    "claim_for_transcription",
    "expire_awaiting_recordings",
    "is_recording_file",
    "mark_transcription_failed",
    "mixmonitor_options",
    "pinned_format",
    "recording_is_overdue",
    "release_stuck_transcription",
    "release_to_the_queue",
    "speakers_of",
    "state_of_call",
    "stuck_transcriptions",
    "suffix_of",
]

log = get_logger("corecrm.telephony.recording")

#: Форматы записи, которые продукт СПОСОБЕН прочитать. Оба — несжатый PCM:
#: ``wav`` = ``ast_format_slin`` (8 кГц), ``wav16`` = ``slin16`` (16 кГц),
#: проверено в ``formats/format_wav.c:517–558``.
#:
#: Множество ЗДЕСЬ и больше нигде: адаптер ARI принимает формат аргументом
#: (:meth:`~corecrm.adapters.ari_client.AriClient.record_channel`), и второй дом
#: разошёлся бы с первым в тот день, когда кто-нибудь добавил бы ``gsm`` «для
#: экономии места».
RECORDING_FORMATS: Final[frozenset[str]] = frozenset({"wav", "wav16"})

#: Формат, который продукт ПРОСИТ у АТС по умолчанию. ``wav16``, а не ``wav``:
#: распознаватель обучен на 16 кГц, и апсемплинг 8→16 кГц восстанавливает
#: частоту дискретизации, но не полосу — потерянного выше 4 кГц в записи уже
#: нет. Просить сразу 16 кГц дешевле, чем измерять потерю.
RECORDING_FORMAT_DEFAULT: Final = "wav16"

#: Формат → РАСШИФРОВКА расширения файла, которое Asterisk даст записи.
#:
#: ``wav16`` пишется в файл с расширением **буквально** ``.wav16``. Отбор файлов
#: по одной строке ``".wav"`` пропустил бы его МОЛЧА — а ``wave.open`` такой
#: файл читает, на расширение он не смотрит. Именно поэтому :func:`is_recording_file`
#: спрашивает МНОЖЕСТВО, а не одну строку.
RECORDING_SUFFIXES: Final[Mapping[str, str]] = {"wav": ".wav", "wav16": ".wav16"}

#: Форматы, которые Asterisk пишет штатно и которые продукт прочитать НЕ МОЖЕТ.
#: Значение — причина, называемая в отказе. Словарь, а не список: отказ,
#: говорящий «формат не поддерживается» и не называющий механизм, чинят
#: перенастройкой АТС наугад.
REJECTED_FORMATS: Final[Mapping[str, str]] = {
    "wav49": (
        "Asterisk МОЛЧА пишет его как .WAV (GSM): wave.Error «unknown format: 49», "
        "то есть файл нечитаем, а выглядит как обычный wav"
    ),
    "gsm": "wave.Error «unknown format: 49»: сжатый кодек, стандартный wave читает только PCM",
    "alaw": "wave.Error «unknown format: 6»: audioop удалён из Python 3.13 (PEP 594)",
    "ulaw": "wave.Error «unknown format: 7»: audioop удалён из Python 3.13 (PEP 594)",
    "g722": "wave.Error: сжатый кодек; перекодировать нечем — ffmpeg в поставку не входит (GPL)",
}

#: Опция ``MixMonitor``, которая ОТКЛЮЧАЕТ вставку тишины между плечами.
#: Объявлена ЗАТЕМ, чтобы запрет на неё был проверяем узлом, а не жил в
#: комментарии: имя, которого нет в дереве, нельзя ни найти, ни запретить.
SILENCE_SYNC_OPTION: Final = "n"

#: Состояние строки звонка, пока записи нет. Совпадает с
#: ``TRANSCRIPT_STATE_INITIAL`` по значению и НЕ импортируется псевдонимом:
#: здесь это ответ на вопрос «чего мы ждём», там — «с чем строка рождается».
STATE_WHILE_WAITING: Final = "awaiting_recording"

#: Состояние после присоединения байтов. ``queued``, а не ``done``: текста ещё
#: нет, и «В очереди на расшифровку» — то, что человек читает (P9-11, состояние 4).
STATE_AFTER_ATTACH: Final = "queued"

#: Состояние, пока воркер ДЕРЖИТ слот на этом звонке.
#:
#: **Отдельное от :data:`STATE_AFTER_ATTACH`, и различие есть ВИДИМОЕ ЛИЦО
#: критерия 4** (``P9-08``). Полоса STT — жёстко один поток, класс ``stt``
#: стоит ПОСЛЕДНИМ по рангу и вытесняется первым (план ``09-05``). Значит звонок
#: физически стоит в очереди, пока работает ``ask``, ``agent.run`` или
#: ``index.build``, и стоять может долго. Слово «Расшифровывается» на звонке,
#: которым сейчас никто не занят, — неправда о продукте; одно общее слово
#: скрыло бы ровно то, что критерий 4 исполняется.
#:
#: Прецедент формы готов и он ровно такой: ``queued`` против ``sending`` в
#: очереди исходящих фазы 7.
STATE_WHILE_TRANSCRIBING: Final = "transcribing"

#: Состояние, в которое ожидание переходит ПО ПРАВИЛУ. «Звонок не записан» —
#: конец ожидания, а не его продолжение: человек перестаёт ждать и идёт искать
#: другой источник (P9-07).
STATE_AFTER_THE_WAIT: Final = "no_recording"

#: Состояние, которым кончается неудавшаяся расшифровка.
STATE_AFTER_FAILURE: Final = "failed"

#: Состояние записи, удалённой ПО СРОКУ ХРАНЕНИЯ (152-ФЗ, план ``09-11``).
#:
#: **Седьмое из семи и последнее по жизни строки.** Оно и есть ВИДИМОЕ ЛИЦО
#: удаления: ручной кнопки «Удалить запись» продукт не строит — удаление есть
#: срок хранения тенанта, то есть конфигурация, а не действие в карточке.
#:
#: **Строка ленты при этом ОСТАЁТСЯ**, и молчаливое превращение «расшифрован» в
#: «текста нет» запрещено ровно поэтому: звонок БЫЛ. Сведи это состояние к
#: ``no_recording`` — и удалённая по закону запись станет неотличима от звонка,
#: который не записывался вовсе, то есть продукт потеряет единственный след
#: того, что он закон исполнил.
#:
#: Дом значения — :data:`corecrm.app.telephony.TRANSCRIPT_STATES`; здесь стоит
#: ИМЯ, под которым его знает домен записи, и сверяет их узел.
STATE_AFTER_DELETION: Final = "recording_deleted"

#: **Потолок разговора: дольше — не разговор клиента, а склейка смены.**
#:
#: Разговор дольше двух часов CRM разговором не считает — оператор сменяется, и
#: такая запись есть склейка смены. Слагаемое выведено, а не назначено круглым.
#:
#: **Объявлено константой планом ``09-09``, а не оставлено прозой**, и повод
#: прямой: у числа появился ВТОРОЙ читатель — таймаут клиента расшифровки
#: (``adapters/stt_worker.py``) считает свою работу как «потолок разговора ×
#: цена секунды записи из замера». Оставь потолок прозой — и адаптер вычислил
#: бы «два часа» вторым, своим способом; разошлись бы они молча и в ту сторону,
#: где обрыв клиента читается как отказ распознавания.
CONVERSATION_CEILING: Final = timedelta(hours=2)

#: **Сколько ждать сам файл после разъединения.**
#:
#: Файл появляется в каталоге записей ARI ПОСЛЕ разъединения (post-process
#: ``MixMonitor``; замер ``12.1-11`` — 0,17–0,19 с), и процесс ``ari`` забирает его
#: HTTP GET (план ``12.1-14``). Два часа — запас на АТС под нагрузкой, на её
#: перезапуск и на перезапуск процесса ``ari`` посреди ожидания; число не сдвинулось
#: с плана ``09-07``. Второй читатель — правило опроса ``fetch.next_poll`` (предел
#: от конца разговора); слагаемое стоит рядом с первым затем, чтобы сумма ниже
#: читалась как сумма, а не как «четыре».
DELIVERY_WAIT: Final = timedelta(hours=2)

#: **Срок ожидания записи. ОДНО число, ОДИН дом.**
#:
#: Четыре часа = :data:`CONVERSATION_CEILING` + :data:`DELIVERY_WAIT`. Значение
#: не сдвинулось ни на секунду с плана ``09-07``: сумма записана слагаемыми, а
#: не литералом, потому что у первого слагаемого появился свой читатель.
#:
#: **Отсчёт идёт от ``started_at``, а не от конца разговора**, и это решение:
#: ``started_at`` — единственная отметка, которая есть ВСЕГДА. ``duration_ms``
#: бывает ``null`` (конец неизвестен), и правило, опирающееся на конец, для
#: такого звонка не сработало бы НИКОГДА — то есть вернуло бы ровно то вечное
#: ожидание, ради запрета которого написано.
RECORDING_WAIT: Final = CONVERSATION_CEILING + DELIVERY_WAIT

#: **Сколько ждать САМУ расшифровку — от МОМЕНТА ЗАЯВКИ. Порог «зависшего».**
#:
#: 2700 с против 2320 с, которые ждёт ответа воркера клиент расшифровки
#: (``adapters/stt_worker.TRANSCRIBE_TIMEOUT_SECONDS``), и против 2440 с, через
#: которые JetStream перевыдаёт неподтверждённое сообщение
#: (``adapters/stt_consumer.ACK_WAIT_SECONDS`` = таймаут + 120). То есть порог
#: переживает И обращение к воркеру целиком, И одну перевыдачу.
#:
#: **Часы порога — ``app.call.transcription_claimed_at``** (ревизия ``0050``, план
#: ``12.1-15``, ``D-09-29``), а не начало разговора. До неё порог мерился от
#: ``started_at`` суммой ``RECORDING_WAIT + TRANSCRIPTION_WAIT`` (бывшая константа
#: ``STUCK_TRANSCRIPTION_AFTER``), и цена была названа числами: свежий звонок, чей
#: процесс убит сразу после заявки, висел до 4 ч 45 мин после НАЧАЛА разговора
#: (``T-09-18-06``), а звонок, чья запись приехала позже порога, отбирался у живого
#: воркера на первой перевыдаче (``T-09-18-07``). Момент заявки снимает обе цены:
#: суммы больше нет, порог — это число.
#:
#: **Ни одно из чисел воркера сюда не приезжает, и это контракт слоёв, а не
#: небрежность:** слой ``app`` адаптеры не импортирует. Отношение утверждает УЗЕЛ на
#: числах продукта
#: (``test_call_pipeline.test_the_wait_for_the_transcription_outlasts_the_call_to_the_worker``).
TRANSCRIPTION_WAIT: Final = timedelta(minutes=45)

#: Требование к КОНТУРУ, названное вслух. С плана ``12.1-14`` байты записи забирает сам
#: продукт — процесс ``ari`` по HTTP тем же адресом и учёткой АТС контура; предположение
#: ПОСТАВКИ осталось одно, и оно про диалплан заказчика: плечи ``MixMonitor`` под нашими
#: именами и перенос закрытых файлов в каталог записей ARI. Объявлено строкой затем, чтобы
#: звонок, у которого запись так и не появилась, назвал в журнале, что проверять.
PATH_TO_THE_BYTES_IS_A_DELIVERY_REQUIREMENT: Final = (
    "продукт забирает запись с АТС сам: процесс ari, HTTP GET "
    "/ari/recordings/stored/corecrm-<linkedid>-r|t/file той же учёткой АТС контура. "
    "Требование к диалплану АТС — RUNBOOK «Телефония: запись разговора с АТС» "
    "(MixMonitor r()/t() в monitor, post-process mv в recording). Пока записи нет, "
    f"строка звонка остаётся в состоянии {STATE_WHILE_WAITING!r} — с НАЗВАННОЙ "
    f"причиной в журнале, а не молча, — и по истечении {RECORDING_WAIT} становится "
    f"{STATE_AFTER_THE_WAIT!r}"
)


class RecordingFormatNotSupported(CommandRejected):
    """Формат записи прочитать нечем — отказ ДО записи байтов.

    Порядок несущий. Отказ ПОСЛЕ, на неудачном чтении, дал бы строку звонка со
    ссылкой на байты, которые никто никогда не прочтёт, и состояние ``failed``
    вместо честного «АТС настроена не тем форматом». Первое чинят обращением к
    оператору АТС, второе — ничем.
    """


@dataclass(frozen=True, slots=True)
class RecordingTrack:
    """Одна дорожка записи — ПЛЕЧО разговора (строка ``app.call_track``, ревизия ``0049``).

    Сторону называет контур, настроивший ``MixMonitor`` ``r()``/``t()`` (замер ``12.1-11``:
    ``-r`` — клиент, ``-t`` — оператор); имя от АТС — метаданное, в путь к байтам не входит.
    """

    content_hash: str
    side: str
    filename: str
    recording_format: str


@dataclass(frozen=True, slots=True)
class AttachedRecording:
    """Что стало со строкой звонка после присоединения байтов."""

    call_uuid: UUID
    client_id: UUID | None
    content_hash: str
    #: Состояние ДО присоединения. Нужно вызывающему, чтобы отличить «запись
    #: приехала вовремя» от «приехала после того, как мы перестали её ждать»:
    #: второе — законный исход, и он обязан быть виден в журнале.
    state_before: str
    state_after: str


def pinned_format(name: str) -> str:
    """Проверить, что формат — один из двух, которые продукт читает.

    Отказ НАЗЫВАЕТ механизм потери, а не только факт: «формат не поддерживается»
    без причины отправляет перенастраивать АТС наугад.
    """
    value = name.strip().lower().lstrip(".")
    if value in RECORDING_FORMATS:
        return value
    reason = REJECTED_FORMATS.get(value)
    raise RecordingFormatNotSupported(
        f"формат записи {name!r} продукт прочитать не может. "
        + (f"{reason}. " if reason else "")
        + f"Допустимы только {sorted(RECORDING_FORMATS)}: стандартный wave читает "
        f"только несжатый PCM, audioop удалён из Python 3.13 (PEP 594), а ffmpeg "
        f"в поставку не входит (GPL — продукт тиражируется)"
    )


def suffix_of(recording_format: str) -> str:
    """Расширение файла, которое Asterisk даст записи этого формата."""
    return RECORDING_SUFFIXES[pinned_format(recording_format)]


def is_recording_file(name: str) -> bool:
    """Отбор файлов записи — по МНОЖЕСТВУ расширений, а не по одной строке.

    ``.wav16`` теряется молча у всякого, кто написал ``name.endswith(".wav")``:
    файл при этом читается, просто до чтения дело не доходит.

    **Сравнение РЕГИСТРОЗАВИСИМОЕ, и это решение, а не недосмотр.** Расширение
    ``.WAV`` заглавными — это ровно то, во что Asterisk МОЛЧА превращает
    ``wav49``: GSM внутри, ``wave.Error: unknown format: 49`` на чтении.
    Регистронезависимый отбор пропустил бы такой файл, и он доехал бы до
    распознавателя — то есть отказ случился бы там, где его читают как «речь не
    распознана», а не как «АТС настроена не тем форматом».

    Первая редакция этой функции приводила имя к нижнему регистру «для
    надёжности», и узел полосы покраснел на ``1773572651.4417.WAV`` первым же
    прогоном. Запись оставлена здесь затем, чтобы следующий читатель не вернул
    ``.lower()`` обратно как очевидное улучшение.
    """
    return any(name.endswith(suffix) for suffix in RECORDING_SUFFIXES.values())


def mixmonitor_options(*, read_file: str, write_file: str) -> str:
    """Опции ``MixMonitor`` для РАЗДЕЛЬНОЙ записи плеч.

    ``r(file)`` — поток READ, ``t(file)`` — поток WRITE
    (``apps/app_mixmonitor.c:500-501``).

    **Опция ``n`` НЕ ПЕРЕДАЁТСЯ НИКОГДА.** Она отключает вставку тишины, которая
    держит два файла на одной шкале; без неё длины и нулевые точки расходятся,
    таймкоды плеч не сводятся, и порядок реплик в разговоре получается неверным.
    Выглядит это как «модель плохо распознала очерёдность» — то есть дефект
    ищут не там.

    **``r()`` = ``AST_AUDIOHOOK_DIRECTION_READ`` = «Reading audio in»
    (``include/asterisk/audiohook.h:49``) — то, что записываемая сторона
    ГОВОРИТ; слово «receive» в документации приложения читается наоборот.
    Выведено чтением исходника и ЗАМЕРЕНО спайком ``12.1-11`` на настоящем
    Asterisk 22.9.0 (``tests/integration/test_pbx_recording_contract.py``): при
    ``MixMonitor`` на канале, обращённом к клиенту, ``-r`` несёт 440 Гц клиента,
    ``-t`` — 1000 Гц оператора, три прогона одинаково. Долг ``D-09-01`` закрыт
    замером.**

    Узел ``09-04`` T3 (метка стороны переживает конвейер) ошибку сопоставления
    поймать по-прежнему НЕ МОЖЕТ: он сверяет метку на входе расшифровки с меткой
    на выходе. Ловит её проба ``swap`` спайка — ``r()``/``t()`` переставлены в
    копии диалплана, и узел сторон красен. Цена ошибки та же — транскрипт
    безупречной формы с переставленными говорящими, — поэтому требование к
    диалплану заказчика называет, на каком канале стоит ``MixMonitor`` (RUNBOOK).
    """
    return f"r({read_file})t({write_file})"


def recording_is_overdue(started_at: datetime, *, now: datetime) -> bool:
    """Истёк ли срок ожидания записи. Правило — ОДНО, и число у него одно.

    Чистая функция рядом с запросом (:func:`expire_awaiting_recordings`) не
    дублирует его: узел читает ТО ЖЕ значение :data:`RECORDING_WAIT`, а не свою
    копию, и краснеет от его изменения.
    """
    return now - started_at >= RECORDING_WAIT


#: Присоединение байтов. ``where`` несёт СОСТОЯНИЕ, а не только идентификатор:
#: звонок, у которого запись уже удалена по сроку хранения
#: (``recording_deleted``), не имеет права снова стать ``queued`` — это вернуло
#: бы в индекс текст, который контур обязался забыть.
#:
#: Тенант в предикате не назван: его ставит RLS, и второй рубеж изоляции рядом с
#: настоящим разошёлся бы с ним молча (довод ``ingest._IDENTITY_SQL``).
_ATTACH_SQL: Final[LiteralString] = (
    "update app.call"
    "   set recording_path = %s, recording_sha256 = %s, transcript_state = %s"
    " where id = %s and transcript_state = any(%s)"
    " returning client_id, transcript_state"
)

#: Состояние ДО присоединения — читается ОТДЕЛЬНЫМ запросом, потому что
#: ``returning`` отдаёт НОВОЕ значение колонки, а вызывающему нужно прежнее:
#: «запись приехала вовремя» и «приехала после того, как мы перестали ждать» —
#: разные события журнала, и различить их можно только прежним состоянием.
_STATE_SQL: Final[LiteralString] = "select transcript_state from app.call where id = %s"

#: Истечение срока. Предикат ПО ВРЕМЕНИ, а не по счётчику попыток: попытки
#: считал бы тот, кто их делает, а записи никто не запрашивает — она либо
#: доехала, либо нет.
_EXPIRE_SQL: Final[LiteralString] = (
    "update app.call"
    "   set transcript_state = %s"
    " where transcript_state = %s and started_at <= %s"
    " returning id"
)


async def attach_recording(
    uow: UnitOfWork,
    *,
    call_uuid: UUID,
    content_hash: str,
    filename: str,
    recording_format: str,
) -> AttachedRecording | None:
    """Присоединить байты записи к строке звонка. Второй строки ленты НЕ создаёт.

    Возвращает ``None``, когда строки звонка не видно или её состояние
    присоединения не допускает. Различить это вызывающему нужно — но НЕ здесь:
    отказ с текстом принадлежит команде, а функция домена сообщает факт.

    **Формат проверяется ПЕРВЫМ**, до всякого обращения к базе: команда,
    назвавшая ``wav49``, не имеет права оставить после себя ни строки — иначе
    состояние ``queued`` указало бы на байты, которые никто не прочтёт.

    **Имя файла НЕ участвует в адресе байтов.** Оно едет колонкой
    ``recording_path`` как метаданное показа; адрес считается из
    ``content_hash`` портом хранилища, и подставить сюда имя НЕЧЕМ.
    """
    pinned = pinned_format(recording_format)

    cursor = await uow.execute(_STATE_SQL, (str(call_uuid),))
    row = await cursor.fetchone()
    if row is None:
        return None
    state_before = str(row[0])

    cursor = await uow.execute(
        _ATTACH_SQL,
        (
            filename,
            content_hash,
            STATE_AFTER_ATTACH,
            str(call_uuid),
            # Обе ветки законны, и вторая — предмет критерия 1: запись, ПРИШЕДШАЯ
            # ПОЗЖЕ того, как продукт перестал её ждать, обязана приехать, а не
            # отказать. Карточка при этом не ломается: строка ленты та же, у неё
            # меняется СОСТОЯНИЕ — ровно как разбор документа меняет parse_state.
            [STATE_WHILE_WAITING, STATE_AFTER_THE_WAIT],
        ),
    )
    attached = await cursor.fetchone()
    if attached is None:
        log.info(
            "telephony.recording.refused",
            call_uuid=str(call_uuid),
            state=state_before,
            reason="состояние строки звонка не допускает присоединения записи",
        )
        return None

    log.info(
        "telephony.recording.attached",
        call_uuid=str(call_uuid),
        recording_format=pinned,
        state_before=state_before,
        state_after=STATE_AFTER_ATTACH,
        late=state_before == STATE_AFTER_THE_WAIT,
    )
    client_id = attached[0]
    return AttachedRecording(
        call_uuid=call_uuid,
        client_id=None if client_id is None else UUID(str(client_id)),
        content_hash=content_hash,
        state_before=state_before,
        state_after=STATE_AFTER_ATTACH,
    )


#: Дорожка записи — строкой ``app.call_track``. Тенант и звонок берутся из СТРОКИ звонка
#: (под RLS видна только своя): тенант вызывающего вторым источником, способным разойтись
#: со строкой, здесь не заводится — довод ``retention._CALL_SQL``. ``with check`` политики
#: держит то же вторым рубежом.
_TRACK_SQL: Final[LiteralString] = (
    "insert into app.call_track"
    " (id, tenant_id, call_uuid, side, content_hash, recording_format, filename)"
    " select %s, c.tenant_id, c.id, %s, %s, %s, %s from app.call as c where c.id = %s"
)


async def attach_tracks(
    uow: UnitOfWork, *, call_uuid: UUID, tracks: Sequence[RecordingTrack]
) -> AttachedRecording | None:
    """Присоединить дорожки звонка: адрес ПЕРВОЙ — в строку звонка, ВСЕ — в ``app.call_track``.

    Единственный писатель пары «адрес звонка + дорожки» (план ``12.1-13``): обе записи —
    в транзакции вызывающего, поэтому инвариант «хэш звонка есть среди его дорожек» держится
    построением, а не дисциплиной. Первая дорожка — скачиваемая (P9-11); порядок задаёт
    вызывающий.

    **Форматы проверяются ВСЕ и ДО базы**: команда, назвавшая ``wav49`` у второго плеча, не
    имеет права оставить после себя ``queued`` с первым. Состояние — прежний предикат
    :func:`attach_recording`: присоединение единожды, из ``awaiting_recording`` либо
    ``no_recording``; ``None`` — строки не видно или состояние не допускает, и тогда ни одной
    дорожки не пишется.
    """
    if not tracks:
        raise ValueError("дорожек ноль: присоединять нечего — набор проверяет команда")
    formats = [pinned_format(track.recording_format) for track in tracks]

    first = tracks[0]
    attached = await attach_recording(
        uow,
        call_uuid=call_uuid,
        content_hash=first.content_hash,
        filename=first.filename,
        recording_format=first.recording_format,
    )
    if attached is None:
        return None
    for track, recording_format in zip(tracks, formats, strict=True):
        await uow.execute(
            _TRACK_SQL,
            (
                str(uuid4()),
                track.side,
                track.content_hash,
                recording_format,
                track.filename,
                str(call_uuid),
            ),
        )
    log.info(
        "telephony.recording.tracks",
        call_uuid=str(call_uuid),
        sides=[track.side for track in tracks],
    )
    return attached


#: ЗАЯВКА на расшифровку. ``queued`` → ``transcribing`` ОДНИМ оператором.
#:
#: **Это и есть ключ идемпотентности конвейера, а не вежливость ретрая.** Спайк
#: ``S8`` фазы 6 доказал сверкой ``xmin``, что перевыдача сообщения СЛУЧИТСЯ:
#: эффект и чекпойнт лежат в разных транзакциях. Значит вторая доставка обязана
#: быть безопасной ПО ПОСТРОЕНИЮ — и здесь она безопасна потому, что предикат
#: требует ``queued``, а первая доставка это состояние уже сняла. Ноль строк —
#: законный и молчаливый исход, а не отказ.
#:
#: Тенант в предикате не назван: его ставит RLS (довод ``_ATTACH_SQL``).
#:
#: **Момент заявки пишется ТЕМ ЖЕ оператором** (ревизия ``0050``, план ``12.1-15``):
#: ``now()`` — часы базы на транзакции заявки. Отдельный ``update`` после заявки оставил бы
#: окно, в котором звонок ``transcribing`` без момента, — то есть без часов возврата.
_CLAIM_SQL: Final[LiteralString] = (
    "update app.call set transcript_state = %s, transcription_claimed_at = now()"
    " where id = %s and transcript_state = %s"
    " returning client_id"
)

#: Конец заявки по исходу (``failed`` после отказа). Момент заявки остаётся как был: звонок
#: в ``failed`` не заявлен заново, и момент последней заявки — наблюдение, а не часы правила.
#:
#: Предикат требует ``transcribing``: вернуть в очередь звонок, которого никто
#: не брал, значило бы сбросить чужую работу.
_RELEASE_SQL: Final[LiteralString] = (
    "update app.call set transcript_state = %s where id = %s and transcript_state = %s returning id"
)

#: Возврат в очередь после НЕтерминального отказа. Форма :data:`_RELEASE_SQL` плюс погашенный
#: момент заявки: в очереди заявки нет, и следующая заявка поставит свой.
_REQUEUE_SQL: Final[LiteralString] = (
    "update app.call set transcript_state = %s, transcription_claimed_at = null"
    " where id = %s and transcript_state = %s returning id"
)

#: Возврат звонка, ЗАВИСШЕГО в ``transcribing``, — ОДНИМ оператором вместе с событием, которое
#: поведёт его к расшифровке заново.
#:
#: **Часы — момент заявки** (``transcription_claimed_at <= now − TRANSCRIPTION_WAIT``), а не
#: начало разговора. **Предикат состояния обязателен рядом с предикатом времени**
#: (``T-12.1-15-01``): без него операция сбросила бы в очередь и ``done``, и
#: ``recording_deleted``, то есть вернула бы в индекс текст, который контур обязался забыть.
#:
#: **Действие присоединения — условие возврата, а не украшение.** Консюмер расшифровки читает
#: СООБЩЕНИЕ, а не строку: возврат в ``queued`` без нового события оставил бы звонок «В
#: очереди» навсегда (Pitfall 2 исследования фазы). Событие — копия события присоединения, и
#: его ``action_id`` берётся ИЗ ЖУРНАЛА (последнее успешное ``call.attach_recording`` этого
#: звонка), а не выдумывается (``T-12.1-15-03``). Звонка без такого действия (сид кладёт адрес
#: мимо шины) возврат не трогает: повторять нечего, а возврат без события поменял бы одну
#: вечность на другую молча. ``update … from`` с подзапросом: ноль строк журнала — ноль
#: строк возврата.
#:
#: Тенант строки журнала — тенант звонка: под RLS это тот же контур, а под ролью, обходящей
#: RLS, равенство не даёт взять действие соседа с тем же идентификатором субъекта.
_RELEASE_STUCK_SQL: Final[LiteralString] = (
    "update app.call as c"
    "   set transcript_state = %s, transcription_claimed_at = null"
    "  from (select l.tenant_id, l.id, l.actor_kind, l.actor_id"
    "          from app.action_log as l"
    "         where l.command = %s and l.outcome = 'ok'"
    "           and l.subject_kind = %s and l.subject_id = %s"
    "         order by l.id desc"
    "         limit 1) as a"
    " where c.id = %s and c.tenant_id = a.tenant_id"
    "   and c.transcript_state = %s and c.transcription_claimed_at <= %s"
    " returning c.tenant_id, a.id, a.actor_kind, a.actor_id"
)

#: Кто говорит на каждом плече. Имя КЛИЕНТСКОЙ стороны — имя лица, если номер
#: сопоставлен, иначе сам номер: у звонка с незнакомого номера имени нет, а
#: номер есть всегда (``counterpart`` not null, ревизия ``0031``).
#:
#: Сопоставление — по ключу точки ``identity.canonicalize`` (``match_key``, план
#: ``12-13``), ТОЙ ЖЕ реализацией контура, что у приёмника событий
#: (``telephony.ingest._IDENTITY_SQL``): два разных ответа на вопрос «чей это
#: номер» — здесь и там — исключены одной реализацией, а не одной строкой SQL.
#: Печать — ``value``: имя лица или номер, как его записал звонок.
#:
#: Поэтому соединения ``identity`` со звонком в SQL больше нет: реализация —
#: функция Python, и собеседник канонизируется между двумя запросами. Тенант
#: идентичности — тенант СТРОКИ звонка (как в прежнем соединении), параметром.
_COUNTERPART_SQL: Final[LiteralString] = (
    "select c.tenant_id, c.counterpart from app.call as c where c.id = %s"
)

#: Имя лица по ключу номера собеседника — в тенанте строки звонка.
_SPEAKER_SQL: Final[LiteralString] = (
    "select ct.full_name"
    "  from public.identity as i"
    "  join public.contact as ct on ct.tenant_id = i.tenant_id and ct.id = i.contact_id"
    " where i.tenant_id = %s and i.kind = %s and i.match_key = %s"
    " limit 1"
)

#: Вид идентичности клиентской стороны звонка — номер.
_SPEAKER_KIND: Final = "phone"


@dataclass(frozen=True, slots=True)
class CallSpeakers:
    """Имена говорящих по сторонам. ``None`` законен только у внутренней.

    Дорожка раздельной записи — это одно плечо, то есть ОДИН человек, поэтому
    имя есть свойство дорожки, а не реплики (``09-08``). У внутренней стороны
    имени сегодня нет: внутренний номер человеку не сопоставлен, сопоставлять
    его нечем, и выдумывать «Оператор» здесь запрещено — вырождение пустого
    имени в слово принадлежит ЭКРАНУ, а не писателю.
    """

    client: str
    internal: str | None = None

    def of(self, side: str) -> str | None:
        return self.client if side == "client" else self.internal


async def speakers_of(uow: UnitOfWork, *, call_uuid: UUID) -> CallSpeakers | None:
    """Имена говорящих у звонка, либо ``None``, если строки не видно."""
    cursor = await uow.execute(_COUNTERPART_SQL, (str(call_uuid),))
    row = await cursor.fetchone()
    if row is None:
        return None
    tenant_id, counterpart = str(row[0]), str(row[1])
    canonicalize = await canonicalizer_for(uow)
    key = key_of(canonicalize, _SPEAKER_KIND, counterpart)
    found = None
    if key is not None:
        cursor = await uow.execute(_SPEAKER_SQL, (tenant_id, _SPEAKER_KIND, key))
        found = await cursor.fetchone()
    full_name = None if found is None else found[0]
    return CallSpeakers(client=str(full_name) if full_name else counterpart)


async def claim_for_transcription(uow: UnitOfWork, *, call_uuid: UUID) -> bool:
    """Взять звонок в работу: ``queued`` → ``transcribing``. ``False`` — не наш.

    ``False`` означает ровно одно: состояние звонка уже не ``queued``. Кто его
    сдвинул — предыдущая доставка того же сообщения, параллельный воркер или
    удаление записи по сроку хранения — вызывающему не важно и знать незачем:
    во всех трёх случаях делать здесь нечего.
    """
    cursor = await uow.execute(
        _CLAIM_SQL, (STATE_WHILE_TRANSCRIBING, str(call_uuid), STATE_AFTER_ATTACH)
    )
    return await cursor.fetchone() is not None


async def release_to_the_queue(uow: UnitOfWork, *, call_uuid: UUID, reason: str) -> bool:
    """Вернуть звонок в очередь после НЕтерминального отказа.

    **Без этого возврата звонок остался бы «расшифровывается» навсегда.** Заявка
    уже сдвинула состояние; перевыдача сообщения упёрлась бы в собственную
    заявку, получила бы ``False`` и подтвердила бы сообщение за оригинал — то
    есть текст не появился бы никогда, а экран показывал бы работу.
    """
    cursor = await uow.execute(
        _REQUEUE_SQL, (STATE_AFTER_ATTACH, str(call_uuid), STATE_WHILE_TRANSCRIBING)
    )
    released = await cursor.fetchone() is not None
    if released:
        log.warning(
            "telephony.transcribe.requeued",
            call_uuid=str(call_uuid),
            reason=reason,
            state=STATE_AFTER_ATTACH,
        )
    return released


async def release_stuck_transcription(uow: UnitOfWork, *, call_uuid: UUID, now: datetime) -> bool:
    """Вернуть в очередь звонок, ЗАВИСШИЙ в «Расшифровывается», и опубликовать его повод заново.

    ``True`` — вернули, и в ``app.outbox`` той же транзакции лежит копия события присоединения.

    **Симптом, ради которого она есть, называется словами:** звонок висит
    «Расшифровывается» дольше, чем расшифровка вообще может идти, текст не
    появляется, опрос карточки раз в десять секунд идёт вечно. Так выглядит
    процесс, убитый МЕЖДУ заявкой и возвратом: заявка сдвинула состояние
    отдельной закоммиченной транзакцией и пережила смерть процесса, а возврату
    (:func:`release_to_the_queue`) отработать было уже нечем.

    **Часы — момент заявки** (``transcription_claimed_at``, ревизия ``0050``): порог
    :data:`TRANSCRIPTION_WAIT` от него. Порог считается ЗДЕСЬ и не приезжает аргументом —
    по тому же доводу, что у :func:`expire_awaiting_recordings`: аргумент сделал бы правило
    свойством вызывающего. Предикат ``transcribing`` делает операцию идемпотентной и
    безопасной для ``done``/``recording_deleted``, предикат времени — для живой работы.

    **Возврат без события — Pitfall 2, и потому они одна транзакция** (план ``12.1-15``,
    решение планировщика по Open Q6 исследования фазы): консюмер расшифровки читает
    сообщение, а не строку, и ``queued`` без сообщения — «В очереди» навсегда. Событие —
    копия события присоединения, которое пишет шина (``bus.py``): субъект — имя команды,
    payload — форма ``per_command_payload`` поверхности (``outbox.PUBLIC_EVENTS``), значения —
    из ПОСЛЕДНЕГО успешного ``call.attach_recording`` этого звонка в журнале действий
    (``action_id``, актор). Повтор события для подписчика слоя — та же доставка
    at-least-once, что перевыдача JetStream; заявка состояния делает её безопасной по
    построению. Звонок без такого действия (сид) не возвращается — довод у
    :data:`_RELEASE_STUCK_SQL`.

    **Вызывающих два, и оба названы** (``D-09-29``, перепись — узел
    ``test_delivery_contract``): перевыдача сообщения (``adapters/stt_consumer``, ветка
    «заявка не удалась, звонок ``transcribing``») и проход ``sweep`` ПО ВРЕМЕНИ
    (``cli._telephony_sweep_tenant``, план ``12.1-15``) — он и есть ответ на дыру «сообщение
    ушло из стрима, и звать возврат некому».
    """
    from corecrm.app.commands.call_attach_recording import AttachCallRecording

    # Имя команды и вид её субъекта — у самой команды: переименование увело бы субъект события
    # и фильтр консюмера разом, а не порознь (довод `stt_consumer.FILTER_SUBJECT`). Импорт в
    # функции: модуль команды импортирует этот модуль.
    meta = AttachCallRecording.Meta
    threshold = now - TRANSCRIPTION_WAIT
    cursor = await uow.execute(
        _RELEASE_STUCK_SQL,
        (
            STATE_AFTER_ATTACH,
            meta.name,
            meta.subject.kind,
            str(call_uuid),
            str(call_uuid),
            STATE_WHILE_TRANSCRIBING,
            threshold,
        ),
    )
    row = await cursor.fetchone()
    if row is None:
        return False
    tenant_id, action_id, actor_kind, actor_id = row
    await publish(
        uow,
        tenant=TenantId(UUID(str(tenant_id))),
        subject=meta.name,
        payload={
            "action_id": int(action_id),
            "command": meta.name,
            "subject_kind": meta.subject.kind,
            "subject_id": str(call_uuid),
            "actor_kind": str(actor_kind),
            "actor_id": None if actor_id is None else str(actor_id),
        },
    )
    # Строка пишется ТОЛЬКО когда что-то нашлось: возврат — событие эксплуатации, а не такт
    # опроса, и лог, говорящий «ничего» на каждом проходе, перестают читать раньше, чем
    # случится первый настоящий.
    log.warning(
        "telephony.transcribe.unstuck",
        call_uuid=str(call_uuid),
        reason=(
            "звонок висел «Расшифровывается» дольше, чем расшифровка может идти: процесс "
            "убит между заявкой и возвратом; событие присоединения опубликовано заново"
        ),
        waited=str(TRANSCRIPTION_WAIT),
        action_id=int(action_id),
        state=STATE_AFTER_ATTACH,
    )
    return True


#: Кандидаты возврата контура — звонки ``transcribing`` с заявкой старше порога, под RLS
#: транзакции тенанта. Порядок — от старых заявок к новым. Это ПРЕДФИЛЬТР по часам: условие
#: «есть действие присоединения» живёт одним домом в :data:`_RELEASE_STUCK_SQL`, и кандидат
#: без него будет назван и тихо пройден (``release_stuck_transcription`` вернёт ``False``).
_STUCK_SQL: Final[LiteralString] = (
    "select id from app.call"
    " where transcript_state = %s and transcription_claimed_at <= %s"
    " order by transcription_claimed_at, id"
)


async def stuck_transcriptions(uow: UnitOfWork, *, now: datetime) -> tuple[UUID, ...]:
    """Звонки контура, зависшие в «Расшифровывается» дольше :data:`TRANSCRIPTION_WAIT` от заявки.

    Массовая половина правила (``D-09-29``, пункт 1: «сегодня есть только адресная»): читает
    кандидатов, а возвращает каждого :func:`release_stuck_transcription` — один дом правила и
    повторной публикации. Порог считается ЗДЕСЬ из того же числа и не приезжает аргументом.
    """
    cursor = await uow.execute(_STUCK_SQL, (STATE_WHILE_TRANSCRIBING, now - TRANSCRIPTION_WAIT))
    return tuple(UUID(str(row[0])) for row in await cursor.fetchall())


async def state_of_call(uow: UnitOfWork, *, call_uuid: UUID) -> str | None:
    """Состояние расшифровки звонка. ``None`` — строки не видно.

    Тонкий публичный читатель поверх ``_STATE_SQL``: второго запроса не
    заводится, потому что два запроса про одно состояние разошлись бы молча в
    тот день, когда у колонки появится второй дом.
    """
    cursor = await uow.execute(_STATE_SQL, (str(call_uuid),))
    row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def mark_transcription_failed(uow: UnitOfWork, *, call_uuid: UUID, refusal: str) -> bool:
    """Пометить расшифровку неудавшейся. Причина НАЗВАНА, а не подразумевается.

    Отказ без машинного имени отправляет перенастраивать АТС наугад. Само имя в
    строку звонка не пишется: колонки под него нет, и заводить её ради текста,
    который читает администратор, а не человек, значило бы завести второй дом
    состояния. Дом причины — журнал эксплуатации и ``app.action_log``.
    """
    cursor = await uow.execute(
        _RELEASE_SQL, (STATE_AFTER_FAILURE, str(call_uuid), STATE_WHILE_TRANSCRIBING)
    )
    marked = await cursor.fetchone() is not None
    log.warning(
        "telephony.transcribe.failed", call_uuid=str(call_uuid), status=refusal, marked=marked
    )
    return marked


async def expire_awaiting_recordings(uow: UnitOfWork, *, now: datetime) -> tuple[UUID, ...]:
    """Перевести просроченные ожидания в «Звонок не записан». Возвращает адреса.

    **Возвращаются идентификаторы, а не число.** Число отвечает на вопрос
    «сколько», а расследованию нужен вопрос «какие»: звонок, у которого запись
    не приехала, — это отказ КОНТУРА (общий том не смонтирован, копирование
    встало), и первый же случай обязан быть адресуемым.

    Порог считается ЗДЕСЬ из :data:`RECORDING_WAIT` и не приезжает аргументом:
    аргумент сделал бы правило свойством вызывающего, а вызывающих со временем
    становится больше одного.
    """
    threshold = now - RECORDING_WAIT
    cursor = await uow.execute(_EXPIRE_SQL, (STATE_AFTER_THE_WAIT, STATE_WHILE_WAITING, threshold))
    rows = await cursor.fetchall()
    given_up = tuple(UUID(str(row[0])) for row in rows)
    if given_up:
        # Причина НАЗВАНА, а не подразумевается: «записи нет» у заказчика
        # означает чаще всего не «АТС не записала», а «байты не доехали».
        log.warning(
            "telephony.recording.given_up",
            calls=len(given_up),
            waited=str(RECORDING_WAIT),
            requirement=PATH_TO_THE_BYTES_IS_A_DELIVERY_REQUIREMENT,
        )
    return given_up


@dataclass(frozen=True, slots=True)
class AwaitingCall:
    """Звонок, ждущий запись, — то, что нужно забору: адрес строки, ключ АТС и часы.

    ``call_id`` — ``linkedid`` (из него забор вычисляет имена записей на АТС), ``duration_ms``
    пуст, пока конец разговора не дописан (``ChannelDestroyed``).
    """

    call_uuid: UUID
    call_id: str
    started_at: datetime
    duration_ms: int | None


#: Звонки контура в ожидании записи — под RLS транзакции тенанта. Порядок — от старых к
#: новым: перезапущенный процесс доводит сперва те, чей предел ближе.
_AWAITING_SQL: Final[LiteralString] = (
    "select id, call_id, started_at, duration_ms from app.call"
    " where transcript_state = %s order by started_at, id"
)

#: Один звонок по адресу строки — в том же виде; ``None``, если он больше не ждёт записи.
_AWAITING_ONE_SQL: Final[LiteralString] = (
    "select id, call_id, started_at, duration_ms from app.call"
    " where id = %s and transcript_state = %s"
)


def _awaiting_of(row: Sequence[object]) -> AwaitingCall:
    duration = row[3]
    started = row[2]
    assert isinstance(started, datetime), started
    return AwaitingCall(
        call_uuid=UUID(str(row[0])),
        call_id=str(row[1]),
        started_at=started,
        duration_ms=None if duration is None else int(str(duration)),
    )


async def awaiting_calls(uow: UnitOfWork) -> tuple[AwaitingCall, ...]:
    """Все звонки контура, ждущие запись: их доводит забор после перезапуска процесса ``ari``.

    Курсора у сокета АТС нет, но и не нужен: имена записей вычисляются из ``linkedid``, и
    процесс, поднявшийся посреди ожидания, находит работу по СОСТОЯНИЮ строк (план ``12.1-14``).
    """
    cursor = await uow.execute(_AWAITING_SQL, (STATE_WHILE_WAITING,))
    return tuple(_awaiting_of(row) for row in await cursor.fetchall())


async def awaiting_call(uow: UnitOfWork, *, call_uuid: UUID) -> AwaitingCall | None:
    """Звонок ``call_uuid``, если он всё ещё ждёт запись; ``None`` — уже нет (или не виден)."""
    cursor = await uow.execute(_AWAITING_ONE_SQL, (str(call_uuid), STATE_WHILE_WAITING))
    row = await cursor.fetchone()
    return None if row is None else _awaiting_of(row)
