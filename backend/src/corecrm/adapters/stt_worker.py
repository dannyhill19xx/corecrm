"""Канал расшифровки звонка к воркеру. ПЯТОЕ и последнее место ``httpx``.

**Почему пятый клиент, а не метод у одного из четырёх.** Список ``httpx`` закрыт
УЗЛОМ, и закрыт ДВАЖДЫ — ``tests/integration/test_agent_process.py`` и
``tests/integration/test_ask_stream.py``. Закрытость себя уже оправдала трижды:
канал Telegram (``07-02``) и канал разбора документа (``08-04``) приехали в оба
списка КРАСНЫМИ, а не были дописаны заранее. Пятое вхождение приехало тем же
путём и покрасило ОБА списка одним прогоном.

**У расшифровки СВОЯ физика, и различие измеряется в порядках.**

===============================  ==============================  ==============
канал                            своя работа                     таймаут
===============================  ==============================  ==============
``worker_client`` (вопрос)       секунды, читатель ждёт живьём    300 с
``agent_worker`` (ход агента)    8.3–67.1 с на обращение          600 с
``document_worker`` (разбор)     потолок ~36 с на 2000 страниц    660 с
**``stt_worker`` (расшифровка)** **МИНУТЫ: 103.9 с слота на       см. ниже
                                 эталонный 14-минутный звонок**
===============================  ==============================  ==============

Слить расшифровку с разбором значило бы оборвать первый же длинный звонок по
чужому потолку: 660 с разбора не покрывают даже часового разговора. Слить её с
каналом агента значило бы дать ходу агента таймаут расшифровки — то есть держать
живой ход открытым сорок минут. **И третье, чего не видно из таблицы:** класс
очереди на той стороне у расшифровки СВОЙ и ПОСЛЕДНИЙ по рангу (``admission.STT``,
план ``09-05``), значит её ожидание складывается из чужой работы ЦЕЛИКОМ, включая
работу разбора.

**Байтов клиент не видит и видеть не должен.** Они лежат в файловом хранилище
контура, смонтированном обоим процессам одним томом, и адресуются содержимым
(``D-08``). Дословный довод ``document_worker``: гонять десятки мегабайт WAV по
HTTP между двумя процессами одной машины ради того, что оба и так читают с диска,
значило бы заплатить памятью за симметрию с чужими протоколами.

**Сторона едет ВМЕСТЕ с адресом и в том же объекте.** Два параллельных списка
(хэши и стороны) связаны только порядком: потерянный элемент переставил бы
говорящих на ВСЁМ звонке, не дав ни ошибки, ни признака, — и транскрипт
безупречной формы соврал бы про каждую реплику.

**Отказ НИКОГДА не превращается в пустую расшифровку.** Тишина у этой модели даёт
ровно ноль символов (измерено ``09-03`` на трёх дорожках), то есть «распознали
ноль реплик» и «канал сломан» выглядели бы одинаково, а лечатся противоположным.
Причин отказа ТРИ, и каждая чинится в своём месте:

* :data:`UNREACHABLE` — воркера нет, порт закрыт, тело не разбирается. Чинит тот,
  кто собирал контур;
* имя отказа ВОРКЕРА (шесть: ``recording-not-stored``,
  ``recording-format-unsupported``, ``stt-weights-absent``,
  ``stt-timestamps-lost``, ``stt-hardware-profile-absent``,
  ``transcription-refused``). Чинит тот, кто настраивал АТС или ставил веса;
* :data:`WORKER_TIMEOUT` — ответа не дождались. Не чинит никто: это сообщение о
  том, что очередь длиннее объявленного, и вход в решение о ранге.

Свернуть три в одну значило бы лечить закрытый порт перенастройкой
распознавателя.

**Формы реплик берутся у ПИСАТЕЛЯ, а не объявляются здесь третьей копией.**
:mod:`corecrm.app.telephony.transcript` уже держит зеркала
``RecognisedTrack``/``RecognisedReply``/``RecognisedToken`` — ровно те, что
принимает ``record_transcript``. Третья копия в адаптере стала бы третьим местом
расхождения, а перенос через границу процессов обязан быть переименованием нуля
полей. ``author`` при этом приходит НЕ отсюда: воркер не знает ни имени клиента,
ни имени сотрудника, и заполняет его контур.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import httpx

from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
)
from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = [
    "SLOT_SECONDS_PER_RECORDED_SECOND",
    "TRANSCRIBE_PATH",
    "TRANSCRIBE_TIMEOUT_SECONDS",
    "UNREACHABLE",
    "WORKER_TIMEOUT",
    "SttTranscribeFailed",
    "SttWorkerClient",
    "Transcribed",
    "call_transcriber",
    "transcriber_available",
]

log = get_logger("corecrm.telephony.channel")

#: Ручка расшифровки звонка (план ``09-05``).
#:
#: **Объявлен здесь ВТОРОЙ раз** (первый — ``corecrm_worker.http.STT_PATH``), и
#: свести их в одно место нечем: пакеты не импортируют друг друга по построению
#: (``D-16``).
#:
#: **И здесь, как у разбора, оговорки НЕ ДОСТАТОЧНО — у пары стоит прибор.** Про
#: ``DECIDE_PATH`` сказано «расхождение не тихое, оно даёт 404 на первом же
#: ходе», и это правда: ход агента идёт по письму и виден сразу. Расшифровка
#: идёт ФОНОМ по событию присоединения записи, её 404 не увидит никто, а звонок
#: останется в состоянии ``queued`` навсегда — и через неделю это прочтут как
#: «телефония не работает». Пару сводит
#: ``tests/boundary/test_worker_path_parity.py`` разбором исходников ОБОИХ
#: деревьев.
TRANSCRIBE_PATH: Final = "/internal/stt/transcribe"

#: Цена одной секунды записи в секундах слота — ВЕРХНЯЯ граница замера ``09-03``.
#:
#: ``193.2627 / 840.0`` — это ``slot_seconds_per_reference_call_speech_bound``
#: конфигурации ``rnnt_fp32``, делённая на ``reference_call_seconds``, обе из
#: ``backend/tests/eval/stt_measurement.toml``. Замер читать из поставки нельзя
#: (файл эвала в колесо не едет), поэтому число ПОВТОРЕНО здесь — но повторено
#: с указанием файла и ключей, и сверяет повтор узел
#: ``tests/integration/test_stt_consumer.py``.
#:
#: **Берётся ``*_speech_bound``, а не медиана, и это решение.** Медиана посчитана
#: по набору, где молчания 54.1 % на самой длинной дорожке; ``speech_bound`` —
#: цена звонка БЕЗ молчания вовсе. Таймаут, посчитанный по медиане, оборвал бы
#: ровно те записи, у которых молчания мало, то есть самые содержательные.
#:
#: **Сверка с замером идёт ПОРЯДКОМ величины (×0.5…×2), а не равенством**, и
#: довод измеренный (``D-09-07``): секунды между тремя прогонами полосы гуляли
#: 105.4 → 143.1 → 103.9. Плюс ``09-05`` передал детектору ``batch_size = 1``, и
#: прежние секунды сняты на пачке по восемь — то есть следующий прогон замера
#: СДВИНЕТ это число, а направление сдвига не измерено.
SLOT_SECONDS_PER_RECORDED_SECOND: Final = 193.2627 / 840.0

#: Сколько ждать ответа воркера на расшифровку одного звонка, секунды.
#:
#: **Число ВЫВЕДЕНО из двух слагаемых, и у каждого свой источник.**
#:
#: * ``1656`` — **своя работа**: ``CONVERSATION_CEILING`` (два часа — потолок
#:   того, что CRM считает разговором, ``app/telephony/recording.py``) умноженный
#:   на :data:`SLOT_SECONDS_PER_RECORDED_SECOND` из замера
#:   ``backend/tests/eval/stt_measurement.toml``. Не «103.9 с эталонного звонка»:
#:   эталон длится 14 минут, а продукт принимает записи до потолка;
#: * ``660`` — **чужая работа впереди**: :data:`~corecrm.adapters.
#:   document_worker.PARSE_TIMEOUT_SECONDS`, столько ждёт клиент класса, стоящего
#:   НАД ``stt`` по рангу. Класс ``stt`` последний (``09-05``), значит до начала
#:   собственной работы звонок ждёт чужую ЦЕЛИКОМ. Клиент, более строгий, обрывал
#:   бы звонок, который просто стоит в очереди, и симптом читался бы как
#:   «расшифровка не работает», а не «очередь занята».
#:
#: Сумма ``660 + 1656.5 = 2316.5`` округлена ВВЕРХ до 2320: округление вниз
#: съело бы запас, ради которого взята верхняя граница замера.
TRANSCRIBE_TIMEOUT_SECONDS: Final = 2320.0

#: Установление соединения внутри сети контура — дело миллисекунд. Короткий
#: connect отличает «воркера нет» от «воркер занят»: первое обязано отказать
#: сразу, второе — ждать столько, сколько объявлено выше. То же число, что у
#: каналов агента и разбора.
_CONNECT_TIMEOUT: Final = 10.0

#: Машинное имя отказа, которого воркер не называл: сеть, закрытый порт,
#: нечитаемое тело. Отдельное от шести имён воркера намеренно — «воркер сказал,
#: что запись нечитаема» и «воркера нет» чинятся в разных местах.
UNREACHABLE: Final = "worker-unreachable"

#: Машинное имя ТРЕТЬЕЙ причины: соединение установлено, ответа не дождались.
#:
#: Отдельное от :data:`UNREACHABLE` потому, что означает противоположное:
#: воркер ЕСТЬ и, скорее всего, работает — просто дольше, чем объявлено. Свернув
#: его в «воркер недоступен», администратор пошёл бы чинить сеть у исправной
#: сети. Отказ НЕтерминальный: то же сообщение придёт снова.
WORKER_TIMEOUT: Final = "worker-timeout"

#: Печатается процессом расшифровки, когда адреса воркера нет.
TRANSCRIBE_CHANNEL_NOTICE: Final = (
    "call transcription disabled: the query worker address is not configured; "
    "attached recordings will stay queued"
)


class SttTranscribeFailed(RuntimeError):
    """Расшифровка не состоялась. ``status`` — машинное имя причины.

    Наследник ``RuntimeError``, а не порт-уровневого типа, и довод дословно тот
    же, что у :class:`~corecrm.adapters.document_worker.DocumentParseFailed`:
    ловит его КОНСЮМЕР, живущий в ``adapters`` рядом, и портового объявления для
    этого не требуется.
    """

    def __init__(self, status: str, detail: str) -> None:
        super().__init__(f"[{status}] {detail}")
        self.status = status
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Transcribed:
    """Расшифровки плюс ТРИ числа про то, как именно она заняла процессор.

    Числа не украшение: ``segments_count`` и ``yields`` вместе отличают «фон
    отдал слот» от «фон просто быстро кончился», а ``held_ms`` — та самая цена,
    ранг которой выведен числом (``D-08-07``). Они уезжают в строку журнала
    эксплуатации, и без них журнал не даёт базы для сравнения в день, когда
    расшифровка вдруг начала есть время ответа.
    """

    tracks: tuple[RecognisedTrack, ...]
    segments_count: int
    yields: int
    held_ms: int


def transcriber_available() -> bool:
    """Настроен ли путь к воркеру. Переключателя у этого нет.

    Функция, а не константа: процесс спрашивает про СОСТОЯНИЕ, и появление
    второго источника адреса не потребует править места вызова. Та же форма, что
    у ``document_parser_available`` и ``outbox.relay_enabled``.
    """
    return bool(get_settings().worker_url.strip())


class SttWorkerClient:
    """Один метод: расшифровать дорожки звонка по адресу их байтов."""

    __slots__ = ("__base_url", "__http")

    def __init__(self) -> None:
        base_url = get_settings().worker_url.strip()
        if not base_url:
            # Явное падение, а не «походим на localhost»: умолчание адресом
            # означало бы, что содержимое РАЗГОВОРА уедет туда, куда случайно
            # ответят по этому порту.
            raise SttTranscribeFailed(
                UNREACHABLE,
                "CORECRM_WORKER_URL не задан: расшифровывать звонок нечем. "
                "Отсутствие настройки объявляется явно, а не подменяется localhost.",
            )
        self.__base_url = base_url.rstrip("/")
        self.__http = httpx.AsyncClient(
            timeout=httpx.Timeout(TRANSCRIBE_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT),
        )

    def read_timeout(self) -> float:
        """Сколько живой клиент действительно ждёт ответа, секунды.

        Существует ради узла, и довод тот же, что у двух соседей: константа,
        которую никто не передал в ``httpx.Timeout``, — это комментарий, и она
        осталась бы зелёной ровно в том рефакторинге, ради которого узел стоит.
        """
        return float(self.__http.timeout.read or 0.0)

    async def aclose(self) -> None:
        await self.__http.aclose()

    async def transcribe(
        self, *, tenant_id: UUID, tracks: Sequence[tuple[str, str]]
    ) -> Transcribed:
        """Расшифровать дорожки. Отказ — исключение, а не пустая расшифровка.

        ``tracks`` — пары «адрес байтов, сторона». Пара едет ОБЪЕКТОМ и в
        запросе: см. довод в заголовке модуля.
        """
        payload = await self._post(
            TRANSCRIBE_PATH,
            {
                "tenant_id": str(tenant_id),
                "tracks": [
                    {"content_hash": content_hash, "side": side} for content_hash, side in tracks
                ],
            },
        )
        try:
            transcripts = payload["transcripts"]
            if not isinstance(transcripts, list):
                raise TypeError("расшифровки не списком")
            return Transcribed(
                tracks=tuple(_track_of(item) for item in transcripts),
                segments_count=int(payload["segments_count"]),
                yields=int(payload["yields"]),
                held_ms=int(payload["held_ms"]),
            )
        except (KeyError, TypeError, ValueError) as broken:
            # Ответ не той формы — отказ КАНАЛА, а не расшифровка без реплик:
            # последнее выглядело бы как «они молчали четырнадцать минут».
            raise SttTranscribeFailed(
                UNREACHABLE, f"ответ расшифровки не той формы: {type(broken).__name__} {broken}"
            ) from broken

    async def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Одно обращение к внутренней поверхности воркера.

        Единственное место модуля, где случается сеть, и единственное, где отказ
        превращается в объявленный тип. Тело отказа читается ровно на одно поле
        — машинное имя состояния: ``detail`` воркера называет пути и переменные
        окружения контура, и им незачем ехать даже в лог этого процесса.
        """
        try:
            response = await self.__http.post(f"{self.__base_url}{path}", json=dict(payload))
        except httpx.TimeoutException as late:
            # ПЕРВЫМ, до общего `HTTPError`: `TimeoutException` — его наследник,
            # и порядок веток здесь и есть различие двух причин. Поменяй их
            # местами — и третья причина исчезнет молча, оставив узел на
            # различимости отказов красным ровно один раз.
            log.warning("telephony.channel.timeout", path=path, waited=TRANSCRIBE_TIMEOUT_SECONDS)
            raise SttTranscribeFailed(
                WORKER_TIMEOUT,
                f"воркер не ответил за {TRANSCRIBE_TIMEOUT_SECONDS} с: {type(late).__name__}",
            ) from late
        except httpx.HTTPError as broken:
            # Адрес воркера входит в текст любой сетевой ошибки `httpx`; наружу
            # уезжает только имя класса исключения.
            log.warning("telephony.channel.unreachable", path=path, error=type(broken).__name__)
            raise SttTranscribeFailed(
                UNREACHABLE, f"воркер недоступен: {type(broken).__name__}"
            ) from broken

        if response.status_code >= 400:
            status = _status_of(response.text)
            log.warning(
                "telephony.channel.refused", path=path, code=response.status_code, status=status
            )
            raise SttTranscribeFailed(status, f"воркер ответил {response.status_code}")

        try:
            body = response.json()
        except ValueError as unreadable:
            raise SttTranscribeFailed(
                UNREACHABLE, f"воркер ответил телом, которое не разбирается: {unreadable!r}"
            ) from unreadable
        if not isinstance(body, dict):
            raise SttTranscribeFailed(UNREACHABLE, "воркер ответил не объектом")
        return body


def _track_of(item: Any) -> RecognisedTrack:
    """Одна дорожка ответа → форма, которую принимает писатель.

    ``author=None`` здесь НЕ умолчание «на всякий случай»: воркер не знает ни
    имени лица, ни имени сотрудника — он видит байты и сторону. Имя ставит
    контур, знающий карточку звонка, и ставит его ОДНОЙ заменой поля.
    """
    if not isinstance(item, Mapping):
        raise TypeError("дорожка не объектом")
    signature = item["model"]
    if not isinstance(signature, Mapping):
        raise TypeError("подпись расшифровки не объектом")
    replies = item["replies"]
    if not isinstance(replies, list):
        raise TypeError("реплики не списком")
    return RecognisedTrack(
        side=str(item["side"]),
        author=None,
        model=RecognisedModel(
            model=str(signature["model"]),
            model_revision=str(signature["model_revision"]),
            quantization=str(signature["quantization"]),
            package_version=str(signature["package_version"]),
        ),
        replies=tuple(_reply_of(reply) for reply in replies),
    )


def _reply_of(item: Any) -> RecognisedReply:
    """Одна реплика ответа. ``char_from``/``char_to`` не переносятся: их считает
    писатель, склеивая тело расшифровки, и второй счётчик смещений разошёлся бы
    с первым."""
    if not isinstance(item, Mapping):
        raise TypeError("реплика не объектом")
    tokens = item["tokens"]
    if not isinstance(tokens, list):
        raise TypeError("токены не списком")
    return RecognisedReply(
        side=str(item["side"]),
        ts_from=float(item["ts_from"]),
        ts_to=float(item["ts_to"]),
        text=str(item["text"]),
        tokens=tuple(_token_of(token) for token in tokens),
    )


def _token_of(item: Any) -> RecognisedToken:
    """Токен и его АБСОЛЮТНЫЙ адрес. Единица — секунды, умножений по дороге нет
    ни одного: место умножения на 1000 и есть место ошибки в 1000 раз, а на
    экране она выглядит исправной подписью «на 0:00.72» вместо «на 12:04»."""
    if not isinstance(item, Mapping):
        raise TypeError("токен не объектом")
    return RecognisedToken(text=str(item["text"]), at=float(item["at"]))


def _status_of(body: str) -> str:
    """Машинное имя состояния из ответа воркера, или :data:`UNREACHABLE`.

    Читается ТОЛЬКО поле ``status`` — короткий код вида ``recording-not-stored``.
    Поле ``detail`` не берётся намеренно: там текст, который писал воркер, и он
    называет пути в файловой системе контура.
    """
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return UNREACHABLE
    status = parsed.get("status") if isinstance(parsed, dict) else None
    return str(status) if isinstance(status, str) else UNREACHABLE


@asynccontextmanager
async def call_transcriber() -> AsyncIterator[SttWorkerClient]:
    """Клиент на время жизни процесса расшифровки, закрываемый выходом.

    Один на процесс, как у агента и разбора, а не один на звонок: консюмер
    разбирает записи подряд, и новое соединение на каждую стоило бы установки
    там, где очередь на том конце всё равно обслуживает по одному.
    """
    client = SttWorkerClient()
    try:
        yield client
    finally:
        await client.aclose()
