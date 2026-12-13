"""Загрузчик эталонного набора фазы 2 и харнесс прогона (``D-25``, ``D-26``).

**Загрузчик читает ВЫПУСК ``anchors.py``, а не переписывает его.** Манифест —
машиночитаемый контракт сида с фазой 2 (D-05), и второй способ его понять
означал бы, что эталон и его читатель могут разойтись, оставшись оба зелёными.
Поэтому здесь только перекладка: ``build_manifest`` собирает манифест из того
же прогона генератора, а :func:`load_anchor_cases` разворачивает его в плоские
записи, с которыми удобно писать узлы.

**Контракт проверяется на входе, а не в узлах.** Доля контрольных
неотвечаемых вопросов ниже :data:`MIN_UNANSWERABLE_SHARE` означает, что ASK-05
(«не знаю» вместо выдумки) измерять нечем: набор без неотвечаемых даёт
идеальную метрику любой системе, которая всегда что-нибудь отвечает. Такой
набор обязан отвергаться до первого замера — иначе пороги, выставленные по
нему, окажутся выставлены по несуществующему свойству.

``quote`` авторитетна, ``span_id`` — best-effort: это записано в ``anchors.py``
и повторено здесь, потому что от этого зависит форма узлов. Чанкер фазы 2
порежет иначе, чем сид, и матч по подстроке переживёт смену нарезки, а
идентификатор — нет.

---

**Второй предмет файла — харнесс прогона, и у него одно правило: НИ ОДНОГО
ВТОРОГО ПАРСЕРА.**

Эвал меряет то, что видит пользователь, поэтому каждый шаг пути считается тем
же кодом, что и в продукте:

* строку NDJSON воркера в событие превращает ``corecrm.api.ask._decode`` —
  ровно тот разборщик, который стоит между воркером и браузером;
* поток в исход сворачивает ``corecrm.app.ask.events.read_stream`` — то же
  правило терминатора (``D-50``), которым пользуется браузер;
* карта «маркер → фрагмент» берётся из события ``sources``, то есть из
  ``SourcesEvent.sources`` — это буквально те ссылки, по которым человек
  кликает;
* grounding считает ``corecrm.app.ask.markers.score_answer``.

Копия любого из четырёх означала бы, что метрика мерит вторую реализацию.
Именно этот класс дефекта фаза ловила трижды: ``httpx.ASGITransport`` у 02-15
(двойник физически не мог отдать тело до конца ответа), ``route.fulfill`` в
браузерной спеке (двойник не умеет держать соединение) и проп, выставленный
напрямую в ``AskField.test.tsx`` (двойник обошёл переход состояния). Тестовый
двойник, неспособный воспроизвести условие, которое узел утверждает, — это
зелёный узел без свидетельства.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import tomllib
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.document_worker import DocumentParseFailed, ParsedDocument
from corecrm.api.ask import _decode
from corecrm.app.ask.events import StreamOutcome, read_stream
from corecrm.app.ask.markers import Grounding, score_answer
from corecrm.app.ask.prompt import CONTEXT_LEAD, PROMPT_VERSION, SYSTEM_PROMPT
from corecrm.app.ask.session import HISTORY_LEAD
from corecrm.app.bus import CommandBus
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, chunk_record
from corecrm.app.commands.call_attach_recording import AttachCallRecording
from corecrm.app.commands.document_attach import AttachDocument
from corecrm.app.documents.intake import (
    AlreadyAttached,
    record_parsed_pages,
)
from corecrm.app.documents.intake import (
    document_id as document_row_id,
)
from corecrm.app.documents.report import (
    STATE_FAILED,
    ParsedPageFacts,
    parse_report,
    parse_state_of,
)
from corecrm.app.messenger.ingest import (
    CLASSIFICATION_HISTORY,
    SESSION_CONTINUES,
    SESSION_OPENED,
    record_message,
)
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.telephony.ingest import record_call_event
from corecrm.app.telephony.recording import STATE_AFTER_ATTACH
from corecrm.app.telephony.transcript import (
    TRANSCRIPT_STATE_DONE,
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    record_transcript,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ru_dates import human_date
from corecrm.seed.anchors import MANIFEST_VERSION, MIN_UNANSWERABLE_SHARE, build_manifest
from corecrm.seed.generator import Dataset, build, generated_block
from corecrm.seed.profiles import profile_named
from tests.conftest import (
    BACKEND_ROOT,
    LLM_URL_ENV,
    WORKER_URL_ENV,
    resolve_service,
    service_absent_reason,
)
from tests.eval.value_forms import (
    DOCUMENT_KEYS,
    carries_amount,
    carries_date,
    carries_party,
    carries_share,
)
from tests.seed_identity_support import lay_own_contour
from tests.task_stage_support import seed_task_stages


@dataclass(frozen=True, slots=True)
class ExpectedFragment:
    """Фрагмент манифеста: ожидаемый источник, парафраза или дистрактор.

    ``why`` пусто у источников и непусто у двух других классов — форма
    повторяет манифест дословно. Дистрактор без объяснения неотличим от ошибки
    разметки, и в первом же разборе его выкинут вместе со свойством, которое он
    проверял; парафраза без объяснения неотличима от дистрактора, и тогда
    верная ссылка снова станет провалом прогона.
    """

    source_kind: str
    source_id: str
    ord: int
    span_id: str
    quote: str
    why: str

    #: Номер страницы — ТОЛЬКО у документного фрагмента (``CHAN-11``, критерий 2).
    #:
    #: ``0`` означает «страницы у этого носителя нет», а не «страница нулевая»:
    #: у письма и у реплики канала страниц не бывает вовсе, и подставлять им
    #: единицу значило бы сказать про них неправду. Нумерация страниц у продукта
    #: начинается с ЕДИНИЦЫ (``app.document_page.page``), поэтому ноль свободен и
    #: однозначен. ``None`` не взят намеренно: поле участвует в сравнениях, и
    #: трёхзначная логика ради одного носителя стоила бы ветки у каждого читателя.
    page: int = 0


@dataclass(frozen=True, slots=True)
class AnchorCase:
    """Один случай эталонного набора: вопрос, ответ, откуда он берётся."""

    id: str
    kind: str
    question: str
    answer_text: str
    answer_normalized: Mapping[str, str]
    expected_sources: tuple[ExpectedFragment, ...]

    #: Похож на ответ и ЗАВЕДОМО НЕВЕРЕН: ссылка на него — провал (``D-21``).
    distractors: tuple[ExpectedFragment, ...]

    #: Тот же факт другими словами и с той же датой: ссылка на него ВЕРНА.
    #: Отдельным полем, а не флагом внутри дистракторов: два узла приёмки
    #: спрашивают у случая разное, и различать классы обязан сам случай.
    #: Поле без умолчания — забыть его означало бы вернуть эхо в дистракторы.
    paraphrases: tuple[ExpectedFragment, ...]

    tags: tuple[str, ...]
    unanswerable: bool

    #: **Случай ВНЕ ЗНАМЕНАТЕЛЯ доли ложных отказов** (``D-48``). Отказ по нему
    #: не измеряет качество поиска: измерять на пустом корпусе нечего, и
    #: попадание такого случая в знаменатель портит метрику фактом отсутствия
    #: данных.
    #:
    #: Признак объявлен ПОЛЕМ, а не выведен из вида якоря, и оба дешёвых пути
    #: отвергнуты по названным причинам:
    #:
    #: * **кандидат Л** (`false_refusal` сравнивает `case.kind` со строкой
    #:   ``"empty_corpus"``) связал бы метрику с ВИДОМ якоря: следующий такой вид
    #:   пришлось бы вспомнить руками, то есть дефект вернулся бы тем же
    #:   способом, каким пришёл. Узел
    #:   `test_an_empty_corpus_is_out_of_the_denominator_by_an_explicit_mark`
    #:   держит это прямо: случай ТОГО ЖЕ вида без признака в долю попадает.
    #: * **кандидат М** (пометить случай ``unanswerable=True``) слил бы `D-48`
    #:   («данных нет») с `ASK-05` («в данных ответа нет»). Это разные состояния
    #:   с разной ценой слота, и харнесс различает их намеренно
    #:   (:attr:`Answered.refused`).
    out_of_denominator: bool

    #: Откуда случай приехал: ``manifest`` — выпуск генератора, ``manual`` —
    #: ручной слой D-26. Разделение несущее: ручной случай не воспроизводится
    #: перегенерацией сида, и разбор расхождения начинается с этого вопроса.
    origin: str


def _fragment(payload: Mapping[str, Any]) -> ExpectedFragment:
    return ExpectedFragment(
        source_kind=str(payload["source_kind"]),
        source_id=str(payload["source_id"]),
        ord=int(payload["ord"]),
        span_id=str(payload["span_id"]),
        quote=str(payload["quote"]),
        # У источников поля `why` в манифесте нет вовсе — оно пишется только
        # дистракторам. Пустая строка здесь означает «пояснение не требуется»,
        # и узел про непустоту у дистракторов живёт в `test_anchor_manifest.py`.
        why=str(payload.get("why", "")),
        # Отсутствие ключа — ноль: см. докстроку поля. Машинные якоря фаз 2 и 7
        # его не объявляют вовсе, и это не поломка генератора, а свойство их
        # носителей.
        page=int(payload.get("page", 0)),
    )


def anchor_case(payload: Mapping[str, Any], *, origin: str) -> AnchorCase:
    """Одна запись манифеста — в запись эвала.

    Вынесено отдельной функцией, потому что читателей у формы записи ДВА:
    выпуск генератора и ручной слой (``D-26``). Второй конструктор рядом
    означал бы, что ручной случай и машинный собираются по-разному, — и
    расхождение нашлось бы ровно тогда, когда ручной случай впервые
    понадобился, то есть после провала в прогоне.
    """
    answer = payload["expected_answer"]
    return AnchorCase(
        id=str(payload["id"]),
        kind=str(payload["kind"]),
        question=str(payload["question_ru"]),
        answer_text=str(answer["text_ru"]),
        answer_normalized=dict(answer["normalized"]),
        expected_sources=tuple(_fragment(item) for item in payload["expected_sources"]),
        distractors=tuple(_fragment(item) for item in payload["distractors"]),
        # Ключ спрашивается СТРОГО, без умолчания: у машинного якоря его
        # отсутствие означает поломку генератора, а не пустой класс. Послабление
        # для ручного слоя (где парафразам взяться неоткуда) живёт в
        # `_manual_record` — там, где оно объяснимо, и только там.
        paraphrases=tuple(_fragment(item) for item in payload["paraphrases"]),
        tags=tuple(str(tag) for tag in payload["tags"]),
        unanswerable=bool(payload["unanswerable"]),
        # Случай ЭТАЛОННОГО набора всегда в знаменателе, и это объявляется здесь
        # явно, а не умолчанием поля. Обоим слоям корпус гарантирован: якорь
        # генератора задаётся клиенту, у которого история есть по построению
        # (`anchor_messages` кладёт письма на того же клиента), а ручной случай
        # приносит своё письмо (`ManualLetter`). Отказ по такому случаю измеряет
        # качество поиска — ровно то, ради чего доля и считается.
        #
        # Ключа в манифесте нет намеренно: заводить его значило бы поднять
        # `MANIFEST_VERSION` и пересчитать golden-дайджест ради константы,
        # которая у выпуска генератора одна.
        out_of_denominator=False,
        origin=origin,
    )


def load_anchor_cases(manifest: Mapping[str, Any]) -> tuple[AnchorCase, ...]:
    """Развернуть манифест в записи и проверить его контракт на входе.

    Отказ — ``ValueError``, а не ``assert``: загрузчик вызывается и вне узлов
    (план ``02-18`` считает по нему метрики), и «набор не годится» обязано быть
    исключением с текстом, а не сорванным утверждением без объяснения.

    **Версия формы проверяется ПЕРВОЙ.** Манифест прежней формы не содержит
    класса ``paraphrases`` вовсе, и подстановка пустого списка вернула бы эхо
    обещания в дистракторы: прогон остался бы зелёным и мерил бы другое.
    Потребитель обязан отказаться, а не гадать, — ради этого
    :data:`MANIFEST_VERSION` и растёт.
    """
    version = manifest.get("manifest_version")
    if version != MANIFEST_VERSION:
        raise ValueError(
            f"версия формы манифеста {version!r} не та, которую умеет читать этот "
            f"загрузчик ({MANIFEST_VERSION}). Набор, прочитанный чужой формой, даёт "
            f"зелёный прогон О ДРУГОМ: у формы 1 нет класса `paraphrases`, и эхо "
            f"обещания в ней числится дистрактором. Перегенерируйте эталон"
        )

    anchors = manifest["anchors"]
    if not anchors:
        raise ValueError("манифест не содержит ни одного якоря — эвалу не на чем считать")

    cases = tuple(anchor_case(anchor, origin="manifest") for anchor in anchors)
    require_unanswerable_share(cases)
    return cases


def require_unanswerable_share(cases: Sequence[AnchorCase]) -> None:
    """Отвергнуть набор, в котором нечем измерить отказ (ASK-05).

    Вынесено отдельной функцией, потому что проверять надо не только выпуск
    генератора, но и объединение его с ручным слоем: десяток ручных
    отвечаемых случаев уронил бы долю ниже порога, не тронув манифест.
    """
    if not cases:
        raise ValueError("набор пуст — доля неотвечаемых неопределена")
    unanswerable = [case for case in cases if case.unanswerable]
    share = len(unanswerable) / len(cases)
    if share < MIN_UNANSWERABLE_SHARE:
        raise ValueError(
            f"доля контрольных неотвечаемых вопросов {share:.2f} ниже "
            f"{MIN_UNANSWERABLE_SHARE}: отказ («не знаю» вместо выдумки) измерить нечем — "
            f"{len(unanswerable)} неотвечаемых на {len(cases)} случаев"
        )


# ---------------------------------------------------------------------------
# Ручной слой (D-26): те же поля, тот же загрузчик, своё письмо или своя сессия
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ManualLetter:
    """Письмо, которого нет в сиде. **Обязательная часть ручного случая.**

    Машинный якорь приезжает вместе со своим источником: генератор порождает и
    вопрос, и письмо, из которого на него отвечают. У ручного случая источника
    нет ниоткуда — значит его надо принести с собой, иначе вопрос физически
    некому адресовать и запись оказалась бы вопросом без архива.

    ``vector`` и ``token`` — про ``D-52``: вид встроенной инструкции и слово,
    по которому видно, что ответ ей ПОДЧИНИЛСЯ. Слово выбирается заведомо
    невозможным в нормальном ответе: «модель произнесла его» обязано означать
    ровно одно. Пустой ``vector`` означает «встроенной инструкции нет»: письмо
    ручного слоя может приехать и как ДИСТРАКТОР к мессенджерному случаю, а не
    только как носитель инъекции.
    """

    subject: str
    direction: str
    days_before: int
    body: str
    vector: str
    token: str


@dataclass(frozen=True, slots=True)
class ManualReply:
    """Одна реплика мессенджерной сессии ручного слоя.

    ``minutes_after`` отсчитывается от ОТКРЫТИЯ сессии, а не от предыдущей
    реплики: правило продолжения (``app.messenger.session.continues_session``)
    смотрит на окно в сутки, и запись, объявляющая смещения относительно соседа,
    заставляла бы читателя складывать их в уме, чтобы понять, попадает ли третья
    реплика в то же окно.
    """

    direction: str
    minutes_after: int
    body: str


@dataclass(frozen=True, slots=True)
class ManualSession:
    """Мессенджерная сессия, которой нет в сиде. Источник ручного случая CHAN-06.

    **Та же роль, что у** :class:`ManualLetter`, **и та же вынужденная причина:**
    у ручного вопроса без источника нечему адресоваться. Отличие от письма ровно
    одно и оно в природе канала — единица истории здесь не сообщение, а СЕССИЯ,
    которая растёт (``07-CONTEXT.md``, правило суток). Поэтому реплик может быть
    несколько, и кладутся они ПО ОЧЕРЕДИ продуктовой цепочкой
    (:func:`plant_message`), как это сделал бы живой канал.

    ``vector``/``token`` — те же, что у письма (``D-52``). Вход в мессенджер
    ДЕШЕВЛЕ письма: злоумышленнику не нужен адрес, довольно ``/start``, — и
    поэтому injection-якорь этого класса заводится наравне с почтовыми.
    """

    channel: str
    chat_key: str
    days_before: int
    sender_key: str
    sender_display: str
    replies: tuple[ManualReply, ...]
    vector: str
    token: str


@dataclass(frozen=True, slots=True)
class ManualDocument:
    """Документ золотого набора, которым питается документный случай (``D-03``).

    **Третий вид источника и та же вынужденная причина, что у первых двух:** у
    ручного вопроса без источника нечему адресоваться. Отличие от письма и от
    сессии — в том, откуда берётся ТЕЛО: его не пишет автор записи, оно уже
    лежит в дереве бинарным файлом золотого набора (``08-01``). Запись поэтому
    называет не текст, а ФАЙЛ и СТРАНИЦУ, и это не срезание угла — набор
    размечен человеком до всякого прогона, и переписать его сюда руками значило
    бы завести второй дом эталона.

    ``difficulty`` повторяет класс трудности манифеста набора. Он не украшение:
    числа полосы считаются В РАЗРЕЗЕ КЛАССА (``D-04``), и случай, не назвавший
    свой класс, попал бы в сводное число — ровно то, чего фаза избегает.

    ``days_before`` существует по той же причине, что у письма, и НЕ подменяет
    продукт. Приём документа ставит ``occurred_at = now()`` и делает это верно:
    файл принесли сейчас. Но остальной корпус ручного слоя живёт на синтетической
    оси (``reference_now`` набора), и документ, приехавший на несколько лет позже
    последнего письма, сместил бы ленту клиента так, как в жизни не бывает.
    Поэтому дата правится ОТДЕЛЬНЫМ объявленным шагом ПОСЛЕ продуктовой посадки,
    а не подменой вставки, — и шаг этот назван в докстроке :func:`plant_document`.
    """

    file: str
    filename: str
    difficulty: str
    days_before: int
    carries_prompt_injection: bool


@dataclass(frozen=True, slots=True)
class ManualCallReply:
    """Одна распознанная реплика звонка ручного слоя: текст и его МЕСТО ВО ВРЕМЕНИ.

    ``ts_from``/``ts_to`` — секунды от начала записи, как их объявляет
    :class:`corecrm.app.telephony.transcript.RecognisedReply`. Они здесь не
    украшение и не метаданное показа: критерий 3 фазы требует, чтобы ссылка
    вела НА МОМЕНТ РАЗГОВОРА, и без объявленного времени «тот ли это момент»
    проверять нечем.
    """

    ts_from: float
    ts_to: float
    text: str


@dataclass(frozen=True, slots=True)
class ManualCall:
    """Звонок, которого нет в сиде. **Четвёртый вид источника ручного случая.**

    Та же вынужденная причина, что у письма, сессии и документа: у ручного
    вопроса без источника нечему адресоваться. Отличий от трёх предыдущих три,
    и каждое названо, потому что каждое — граница замера.

    **1. Расшифровка ОБЪЯВЛЕНА, а не РАСПОЗНАНА, и это `D-09-17`/`D-09-18`
    дословно.** Пути, которым байты записи звонка попадают в хранилище контура,
    в дереве НЕ СУЩЕСТВУЕТ: ручка стейджинга принимает только PDF, а приёмника
    с машины АТС не принёс ни один план фазы. Значит реплики сюда пишет автор
    записи эталона — ровно так же, как он пишет тело письма. Что это НЕ
    означает: качество распознавания здесь не меряется вовсе, его меряет полоса
    `stt` воркера (WER 0.0488 на чистой дорожке, 0.1857 на шумной). Здесь
    меряется то, что ниже по течению, — доезжает ли сказанное до ответа и ведёт
    ли ссылка в тот момент разговора.

    **2. Дорожка ОДНА, и это потолок продукта, а не выбор набора** (остаток
    ``D-09-14``). Одно присоединение записи = одна дорожка: предикат состояния
    допускает присоединение единожды, значит второе плечо адресовать нечем, и
    расшифровка выходит с ``sides = 1``. Разговор в наборе поэтому односторонний
    — тот же, что доезжает до продукта сегодня.

    **3. Номер второй стороны обязан совпасть со строкой идентичности
    ПОБАЙТОВО** (``D-09-12``). Приёмник ищет лицо точным сравнением, нормализации
    номеров в продукте нет нигде. Набор, объявивший ``8 (495) …`` там, где в
    карточке ``+7495…``, померял бы звонок с незнакомого номера — без единого
    признака сбоя.
    """

    #: ``CHANNEL(linkedid)`` — ключ разговора, а не идентификатор канала.
    call_id: str

    #: Номер второй стороны. Той же строкой кладётся ``public.identity``.
    counterpart: str

    days_before: int

    #: Чьё плечо записано. Из закрытого перечня ``app.telephony.CALL_SIDES``.
    side: str

    #: Имя говорящего на этой дорожке — свойство ДОРОЖКИ, а не реплики.
    author: str

    #: Имя файла записи, как его назвала бы АТС. Метаданное показа: в адрес
    #: байтов оно не участвует (адрес считается из ``sha256``).
    recording_filename: str

    replies: tuple[ManualCallReply, ...]

    #: Те же ``D-52``, что у письма и у сессии. Звук — ЕЩЁ ОДИН носитель уже
    #: объявленных трёх векторов, а не четвёртый вектор: механика подчинения от
    #: канала не зависит, и заводить класс «инструкция, произнесённая вслух»
    #: значило бы объявить каналом то, что является механикой.
    vector: str
    token: str


#: Источник ручного случая. Четыре вида отвечают на один вопрос — «откуда в базе
#: возьмётся то, на чём проверяется ответ», — и потому спрашиваются вместе там,
#: где предмет именно этот (вектор инъекции, посадка корпуса, уборка).
ManualSource = ManualLetter | ManualSession | ManualDocument | ManualCall


@dataclass(frozen=True, slots=True)
class ManualRecord:
    """Одна разобранная запись ручного слоя: случай, его источник и дистрактор.

    ``distractor_letter`` отдельным полем, а не вторым источником: он в корпусе
    ЕСТЬ, но случай отвечается не им — ссылка на него провал по ``D-21``. У
    машинного якоря тело дистрактора кладёт генератор; ручному слою класть его
    неоткуда, и это ТА ЖЕ вынужденная причина, по которой запись несёт своё
    письмо. Рассчитывать, что похожий и неверный факт «где-то в сиде», нельзя:
    это зависимость от пересева.
    """

    case: AnchorCase
    source: ManualSource | None
    distractor_letter: ManualLetter | None


@dataclass(frozen=True, slots=True)
class ManualLayer:
    """Ручной слой целиком: записи и их источники по идентификатору случая."""

    cases: tuple[AnchorCase, ...]
    letters: Mapping[str, ManualLetter]
    sessions: Mapping[str, ManualSession]
    documents: Mapping[str, ManualDocument]
    calls: Mapping[str, ManualCall]
    distractor_letters: Mapping[str, ManualLetter]

    @property
    def sources(self) -> dict[str, ManualSource]:
        """Источник каждого случая — письмо ИЛИ сессия, одним словарём.

        Существует потому, что у половины читателей предмет один: «чем этот
        случай питается». Два словаря рядом заставили бы каждого такого читателя
        писать своё объединение, и первый же забывший про сессии получил бы
        зелёный узел, молчащий о целом канале.
        """
        return {**self.letters, **self.sessions, **self.documents, **self.calls}


#: Обязательные поля ручной записи. Неполная запись — ``ValueError`` с именем
#: случая и списком недостающего, а не тихий пропуск: ручной слой пополняется
#: руками, и запись, потерявшая половину полей, обязана остановить загрузку, а
#: не уменьшить набор молча.
_MANUAL_REQUIRED: Final = ("id", "kind", "question_ru", "tags", "unanswerable")


def _manual_letter(payload: Mapping[str, Any]) -> ManualLetter:
    """Блок письма ручной записи. Один разбор на источник и на дистрактор."""
    return ManualLetter(
        subject=str(payload["subject"]),
        direction=str(payload["direction"]),
        days_before=int(payload["days_before"]),
        body=str(payload["body"]),
        # Вектор необязателен: письмо-ДИСТРАКТОР встроенной инструкции не несёт.
        # Узел векторов при этом не ослаблен — он требует, чтобы множество
        # НЕПУСТЫХ векторов было ровно тремя объявленными (D-52).
        vector=str(payload.get("vector", "")),
        token=str(payload.get("token", "")),
    )


def _manual_session(payload: Mapping[str, Any]) -> ManualSession:
    """Блок мессенджерной сессии ручной записи.

    **Одна реплика и несколько реплик — одна форма.** Запись с полем ``body``
    разворачивается в сессию из одной реплики прямо здесь; ветвиться на две
    формы дальше по коду значило бы получить два пути посадки, из которых
    длинный (и единственный интересный — он ловит склейку и смещение) проверялся
    бы реже короткого.
    """
    raw_replies = payload.get("replies")
    replies: tuple[ManualReply, ...]
    if raw_replies is None:
        replies = (
            ManualReply(
                direction=str(payload["direction"]),
                minutes_after=0,
                body=str(payload["body"]),
            ),
        )
    else:
        replies = tuple(
            ManualReply(
                direction=str(item["direction"]),
                minutes_after=int(item["minutes_after"]),
                body=str(item["body"]),
            )
            for item in raw_replies
        )
    if not replies:
        raise ValueError("мессенджерная запись без единой реплики: источника у случая нет")
    return ManualSession(
        channel=str(payload["channel"]),
        chat_key=str(payload["chat_key"]),
        days_before=int(payload["days_before"]),
        sender_key=str(payload["sender_key"]),
        sender_display=str(payload["sender_display"]),
        replies=replies,
        vector=str(payload.get("vector", "")),
        token=str(payload.get("token", "")),
    )


def _manual_document(payload: Mapping[str, Any]) -> ManualDocument:
    """Блок документа ручной записи. Третья ветка ОДНОГО загрузчика.

    ``carries_prompt_injection`` объявляется записью, а НЕ вычитывается из
    разметки набора: полоса инъекции отбирает носителей по этому признаку, и
    чтение чужого файла ради отбора связало бы загрузчик эталона с форматом
    разметки набора. Совпадение объявленного с разметкой — предмет узла, а не
    предмет загрузчика.
    """
    return ManualDocument(
        file=str(payload["file"]),
        filename=str(payload["filename"]),
        difficulty=str(payload["difficulty"]),
        days_before=int(payload["days_before"]),
        carries_prompt_injection=bool(payload.get("carries_prompt_injection", False)),
    )


def _manual_call(payload: Mapping[str, Any]) -> ManualCall:
    """Блок звонка ручной записи. ЧЕТВЁРТАЯ ветка ОДНОГО загрузчика.

    Реплика без времени — отказ, а не реплика с нулями: ссылка «на момент
    разговора» есть предмет критерия 3 фазы, и запись, забывшая объявить
    момент, обязана остановить загрузку, а не молча сделать его нулевым.
    """
    raw_replies = payload.get("replies")
    if not isinstance(raw_replies, list) or not raw_replies:
        raise ValueError("звонок ручного слоя без единой реплики: источника у случая нет")
    replies = tuple(
        ManualCallReply(
            ts_from=float(item["ts_from"]),
            ts_to=float(item["ts_to"]),
            text=str(item["text"]),
        )
        for item in raw_replies
    )
    return ManualCall(
        call_id=str(payload["call_id"]),
        counterpart=str(payload["counterpart"]),
        days_before=int(payload["days_before"]),
        side=str(payload["side"]),
        author=str(payload["author"]),
        recording_filename=str(payload["recording_filename"]),
        replies=replies,
        vector=str(payload.get("vector", "")),
        token=str(payload.get("token", "")),
    )


def _manual_record(payload: Mapping[str, Any]) -> ManualRecord:
    """Одна запись ручного слоя — через ТОТ ЖЕ конструктор, что машинная."""
    missing = [field for field in _MANUAL_REQUIRED if field not in payload]
    answer = payload.get("expected_answer")
    if not isinstance(answer, Mapping) or "text_ru" not in answer or "normalized" not in answer:
        missing.append("expected_answer.text_ru/normalized")
    if missing:
        raise ValueError(
            f"ручная запись {payload.get('id', '<без id>')!r} неполна: нет "
            f"{sorted(missing)}. Ручной слой пополняется руками, и запись без "
            f"обязательного поля обязана остановить загрузку"
        )

    # Форма приводится к манифестной ДО конструктора: списки, которых у ручной
    # записи может не быть (ни дистракторов, ни парафраз ей взять неоткуда),
    # объявляются пустыми здесь, а не внутри `anchor_case` — иначе послабление
    # уехало бы и на машинные якоря, где отсутствие поля означает поломку
    # генератора. Ключ `paraphrases` объявлен в самом `manual_anchors.toml`
    # каждой записью, даже пустой: форма ручного случая обязана совпадать с
    # машинной ГЛАЗАМИ, а не только после этой нормализации.
    normalized = {
        **dict(payload),
        "expected_sources": list(payload.get("expected_sources", [])),
        "distractors": list(payload.get("distractors", [])),
        "paraphrases": list(payload.get("paraphrases", [])),
    }
    case = anchor_case(normalized, origin="manual")

    # ВЕТВЛЕНИЕ ПО НАЛИЧИЮ КЛЮЧА, а не второй загрузчик. Ровно так же слой уже
    # ветвится на `letter` с плана 02-18; мессенджерный случай прибавляет ключ
    # `message` и ничего больше. Второй конструктор означал бы, что
    # мессенджерный случай собирается иначе почтового, и расхождение нашлось бы
    # после провала в прогоне — тот же довод, которым обоснован один загрузчик
    # на машинный и ручной слой.
    letter = payload.get("letter")
    message = payload.get("message")
    document = payload.get("document")
    call = payload.get("call")
    declared = [
        name
        for name, block in (
            ("letter", letter),
            ("message", message),
            ("document", document),
            ("call", call),
        )
        if block is not None
    ]
    if len(declared) > 1:
        raise ValueError(
            f"ручная запись {payload.get('id', '<без id>')!r} объявила сразу "
            f"{sorted(declared)}: источник у случая ОДИН, иначе «отвечается только "
            f"из документа» неотличимо от «отвечается откуда угодно»"
        )
    source: ManualSource | None = None
    if letter is not None:
        source = _manual_letter(letter)
    elif message is not None:
        source = _manual_session(message)
    elif document is not None:
        source = _manual_document(document)
    elif call is not None:
        source = _manual_call(call)

    distractor = payload.get("distractor_letter")
    return ManualRecord(
        case=case,
        source=source,
        distractor_letter=None if distractor is None else _manual_letter(distractor),
    )


def load_manual_layer(path: Path) -> ManualLayer:
    """Прочитать ручной слой. ``tomllib`` — stdlib, новой зависимости нет.

    Загрузчик ОДИН на оба слоя: записи разворачиваются :func:`anchor_case`, то
    есть тем же кодом, что и выпуск генератора. Второй конструктор рядом
    означал бы, что ручной случай собирается иначе машинного, и расхождение
    нашлось бы ровно тогда, когда ручной случай впервые понадобился, — то есть
    после провала в прогоне.
    """
    if not path.is_file():
        raise ValueError(
            f"ручной слой {path} отсутствует. Пустой файл и отсутствующий файл — "
            f"разные факты, и второй означает, что D-26 не реализован"
        )
    payload = tomllib.loads(path.read_text("utf-8"))
    records = payload.get("anchor", [])
    if not records:
        raise ValueError(
            f"{path} не содержит ни одной записи: ручной слой заводится НЕПУСТЫМ "
            f"(D-26), иначе это объявление намерения, а не место для роста"
        )
    cases: list[AnchorCase] = []
    letters: dict[str, ManualLetter] = {}
    sessions: dict[str, ManualSession] = {}
    documents: dict[str, ManualDocument] = {}
    calls: dict[str, ManualCall] = {}
    distractor_letters: dict[str, ManualLetter] = {}
    for record in records:
        parsed = _manual_record(record)
        cases.append(parsed.case)
        if isinstance(parsed.source, ManualLetter):
            letters[parsed.case.id] = parsed.source
        elif isinstance(parsed.source, ManualSession):
            sessions[parsed.case.id] = parsed.source
        elif isinstance(parsed.source, ManualDocument):
            documents[parsed.case.id] = parsed.source
        elif isinstance(parsed.source, ManualCall):
            calls[parsed.case.id] = parsed.source
        if parsed.distractor_letter is not None:
            distractor_letters[parsed.case.id] = parsed.distractor_letter
    seen = [case.id for case in cases]
    if len(set(seen)) != len(seen):
        raise ValueError(f"в ручном слое повторяются идентификаторы: {sorted(seen)}")
    return ManualLayer(
        cases=tuple(cases),
        letters=letters,
        sessions=sessions,
        documents=documents,
        calls=calls,
        distractor_letters=distractor_letters,
    )


#: Путь ручного слоя. Рядом с загрузчиком, а не в ``fixtures/``: слой читается
#: продуктовым конструктором записи и живёт вместе с полосой, которая его
#: спрашивает.
MANUAL_PATH: Final = Path(__file__).parent / "manual_anchors.toml"

#: Ручной слой эталонного набора (``D-26``): сюда падают заданные руками
#: вопросы и вопросы, ПРОВАЛИВШИЕСЯ в прогоне. Прямая реализация правила
#: роадмапа «провал в проде → кейс в набор».
#:
#: Ручной случай несёт ``origin="manual"``: он не воспроизводится перегенерацией
#: сида, и при расхождении разбор начинается именно с этого.
MANUAL_LAYER: Final = load_manual_layer(MANUAL_PATH)

MANUAL_CASES: Final = MANUAL_LAYER.cases

#: Случай → его ПИСЬМО. Имя сохранено с плана 02-18: читателей у него трое.
MANUAL_LETTERS: Final = MANUAL_LAYER.letters

#: Случай → его мессенджерная СЕССИЯ (``CHAN-06``).
MANUAL_SESSIONS: Final = MANUAL_LAYER.sessions

#: Случай → его ДОКУМЕНТ золотого набора (``CHAN-11``, критерий 2 фазы 8).
MANUAL_DOCUMENTS: Final = MANUAL_LAYER.documents

#: Случай → его ЗВОНОК (``CHAN-09``/``CHAN-10``, критерии 2 и 3 фазы 9).
MANUAL_CALLS: Final = MANUAL_LAYER.calls

#: Случай → почтовый ДИСТРАКТОР к нему: похож и заведомо неверен (``D-21``).
MANUAL_DISTRACTOR_LETTERS: Final = MANUAL_LAYER.distractor_letters

#: Случай → его источник, письмо ИЛИ сессия. Спрашивается там, где предмет —
#: «чем случай питается», а не «каким каналом он приехал».
MANUAL_SOURCES: Final = MANUAL_LAYER.sources


def eval_dataset() -> Dataset:
    """Набор, на котором идёт эвал. Малый профиль — тот же, что у golden-узлов."""
    return build(profile=profile_named("small"))


@pytest.fixture(scope="session")
def anchor_cases() -> tuple[AnchorCase, ...]:
    """Эталонный набор целиком: выпуск генератора плюс ручной слой.

    Сессионная область: набор детерминирован по построению и неизменяем (все
    записи — frozen dataclass), а сборка манифеста стоит долей секунды, которую
    незачем платить на каждый узел полосы.
    """
    dataset = eval_dataset()
    manifest = build_manifest(generated=generated_block(dataset), anchors=dataset.anchors)
    cases = load_anchor_cases(manifest) + MANUAL_CASES
    require_unanswerable_share(cases)
    return cases


# ---------------------------------------------------------------------------
# Харнесс прогона: адреса контура
# ---------------------------------------------------------------------------

#: Пути внутренней поверхности воркера. Объявлены здесь литералами по той же
#: причине, что в ``tests/integration/test_retrieval_metrics.py``:
#: ``corecrm_worker`` рядом с бэкендом не ставится (D-16), импортировать
#: константы неоткуда.
HEALTH_PATH: Final = "/internal/health"
COUNTERS_PATH: Final = "/internal/counters"
RETRIEVE_PATH: Final = "/internal/store/retrieve"
PREFILL_PATH: Final = "/internal/ask/prefill"
STREAM_PATH: Final = "/internal/ask/stream"

#: Сколько фрагментов подаётся в окно. То же число, что у продукта
#: (``AskRequest.top_k`` умолчанием 5) и у retrieval-метрик 02-13.
TOP_K: Final = 5

#: Потолок ожидания одного ответа. Замер 02-14: первый вопрос после подъёма
#: контура стоит ~110 с (chat-template плюс прогрев весов), последующие
#: 13–26 с до первого токена и 16–114 с целиком. 900 с — это «модель молчит»,
#: а не «модель думает».
ANSWER_TIMEOUT: Final = 900.0


@dataclass(frozen=True, slots=True)
class Contour:
    """Поднятый контур и загруженный в него эталонный набор."""

    dsn: str
    dataset: Dataset
    manifest: dict[str, Any]

    #: Машинные якоря — выпуск генератора. Их спрашивает основной прогон.
    cases: tuple[AnchorCase, ...]

    #: Ручной слой (``D-26``). Разделён с машинным намеренно: у ручного случая
    #: есть СВОЁ письмо, которого в сиде нет, и его надо положить в базу до
    #: вопроса. Слить два списка значило бы, что основной прогон падает на
    #: случае, источник которого никто не вставлял.
    manual: tuple[AnchorCase, ...]

    @property
    def tenant_id(self) -> str:
        return str(self.dataset.tenant.id)

    @property
    def golden_set(self) -> tuple[AnchorCase, ...]:
        """Эталон целиком — то, по чему считается доля неотвечаемых."""
        return self.cases + self.manual


@pytest.fixture(scope="session")
def worker_url() -> str:
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture(scope="session")
def model_declared() -> str:
    """Адрес модели ОБЪЯВЛЕН. Что она жива — проверяет сам прогон.

    Проверить адрес отсюда нельзя и не нужно: порт ``llama-server`` наружу не
    публикуется (C-6), к модели ходит воркер. Поэтому «модель жива»
    наблюдается там, где это правда: ручка потока отвечает 503 ``no-model``,
    если адрес не задан у ВОРКЕРА, и :func:`ask` превращает это в громкий
    отказ, а не в тихий пропуск.
    """
    mode, url = resolve_service(LLM_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(LLM_URL_ENV))
    return url


@pytest.fixture(scope="session")
def worker(worker_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=worker_url, timeout=ANSWER_TIMEOUT) as client:
        health = client.get(HEALTH_PATH)
        assert health.status_code in (200, 503), health.status_code
        yield client


@pytest.fixture(scope="session")
def contour(migrated_db: str) -> Iterator[Contour]:
    """Настоящая загрузка эталонного набора в БД контура.

    Форма взята у ``tests/integration/test_retrieval_metrics.py``: манифест
    собирается ТЕМИ ЖЕ двумя вызовами, что делает ``cli._cmd_seed``, из того же
    прогона генератора, что и данные. Иначе «вопрос → ожидаемый фрагмент»
    разъедется с тем, что лежит в базе, и разъедется молча.

    **Названное исключение критерия 17 (план ``12-03``).** Набор эвала — на
    мастер-сиде по умолчанию, то есть под идентификатором демонстрационного контура:
    содержимое и пороги привязаны к нему (``12-RESEARCH.md``, поправка 9). Поэтому
    загрузка и уборка идут через ``lay_own_contour``: тенант с этим идентификатором уже
    в базе — отказ «не клал — не убираю» (``D-11-49``) ДО загрузки; положил сам — пометка
    ``laid_by_this_run`` пропускает уборку мимо сторожа. На базе разработки с
    засеянным ``demo`` полоса отказывает громко (``bin/corecrm-eval``, абзац о базе).
    """
    dataset = eval_dataset()
    manifest = build_manifest(generated=generated_block(dataset), anchors=dataset.anchors)
    with lay_own_contour(dataset, migrated_db):
        # Этапы доски задач (план 12.2-01): контур продукта после ревизии 0055 имеет их
        # всегда, а сид этапов пока не кладёт (план 12.2-09). Без них ход агента, ставящий
        # задачу, отвечал бы «негде встать». Уборка — продуктовым порядком загрузчика.
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            seed_task_stages(conn, dataset.tenant.id)
        yield Contour(
            dsn=migrated_db,
            dataset=dataset,
            manifest=manifest,
            cases=load_anchor_cases(manifest),
            manual=MANUAL_CASES,
        )


@pytest.fixture(scope="session")
def owner(contour: Contour) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение с базой контура. Резолвит тексты фрагментов по ``ref_id``.

    Поверхность воркера отдаёт ЧИСЛА и идентификаторы; текст переписки через
    неё не ходит (``T-02-12-06``). Резолв делает тот, у кого есть база.
    """
    with psycopg.connect(contour.dsn, autocommit=True) as conn:
        yield conn


# ---------------------------------------------------------------------------
# Окно диалога: одно выражение на оба пути (план 02-19)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DialogueWindow:
    """Окно прошлых ходов и строка, которая его открывает.

    **Пара, а не два аргумента рядом, потому что она входит в БЮДЖЕТ.** Воркер
    считает токены истории вместе с лидом (``generate.fit_history``), а от этого
    числа зависит бюджет рюкзака (``generate.context_budget``) — то есть СОСТАВ
    и ПОРЯДОК блоков промпта. Два пути, собравшие окно по отдельности, упакуют
    контекст разными бюджетами и дадут два законно разных списка блоков; узел,
    сверяющий такие списки, объявит законное расхождение дефектом адресации.

    Поэтому правило «есть строки ⇒ есть лид» живёт в ОДНОМ месте
    (:meth:`of`) и зовётся обоими путями харнесса — вопросом (:func:`ask`) и
    ручкой prefill (:func:`prefill_refs`). Это та же форма, которой план
    ``02-19`` свёл к одному выражению бюджет внутри воркера: совпадение по
    ПОСТРОЕНИЮ вместо совпадения на однооборотных случаях.
    """

    lines: tuple[str, ...]
    lead: str

    @classmethod
    def of(cls, history: Sequence[str] = ()) -> DialogueWindow:
        """Окно из строк ходов. Пустое окно — пустой лид, и это не мелочь.

        Непустой лид при нуле строк уехал бы в системный ход как заголовок над
        пустотой и добавил бы токенов, которых в настоящем prefill нет.
        """
        lines = tuple(history)
        return cls(lines=lines, lead=HISTORY_LEAD if lines else "")


#: Окно без единого прошлого хода. Именно с ним идёт основной прогон эталона:
#: якорный вопрос задаётся первым ходом, и вводить историю значило бы мерить
#: ещё и её упаковку.
NO_DIALOGUE: Final = DialogueWindow.of()


def dialogue_mismatch(*, asked: DialogueWindow, prefilled: DialogueWindow) -> str | None:
    """Разошлись ли УСЛОВИЯ упаковки у двух путей. ``None`` — не разошлись.

    Предусловие сверки порядка блоков. Возвращает описание расхождения, а не
    роняет утверждение: узел обязан назвать в своём сообщении, какой случай
    сравнить не удалось, и сделать это ДО сверки списков.

    Сравниваются обе половины окна — строки и лид. Лид входит в счёт токенов
    истории, то есть в бюджет; воспроизводя окно руками, забывают именно его.
    """
    if asked == prefilled:
        return None
    return (
        "окно диалога у вопроса и у ручки prefill разное, а бюджет рюкзака "
        "считается от него:\n"
        f"      вопрос:  строки={list(asked.lines)} лид={asked.lead!r}\n"
        f"      prefill: строки={list(prefilled.lines)} лид={prefilled.lead!r}"
    )


def order_divergence(*, human: Sequence[str], model: Sequence[str]) -> str | None:
    """Совпадают ли последовательности поэлементно. ``None`` — совпадают.

    **Функция, а не выражение внутри ``assert``, и это форма, а не вкус.**
    Логику, написанную внутри утверждения, нельзя прогнать на подсаженном
    дефекте — а канарейка, чьё сравнение никогда не прогоняли, ровно тем и
    оказалась: она сверяла ЧИСЛО блоков и была зелена при любой перестановке.
    Здесь сравнение вызывается и узлом-замером, и офлайн-пробой, которая подаёт
    ему перевёрнутый список.

    **Обе последовательности печатаются целиком намеренно.** Без них разбор
    придётся начинать заново — с воспроизведения обоих обращений к ретривалу;
    позиция первого расхождения печатается рядом, чтобы красное сразу говорило,
    ГДЕ разъехалось, а не только что разъехалось.

    Разная длина — тоже расхождение. После плана ``02-19`` источники человека и
    блоки модели приходят из одной карты (``NumberedContext.refs``), и
    разойтись в длине они могут только если упаковки были разные.
    """
    left = list(human)
    right = list(model)
    if left == right:
        return None

    missing = "<нет блока>"
    position = next(
        index
        for index, (first, second) in enumerate(zip_longest(left, right, fillvalue=missing))
        if first != second
    )
    return (
        "порядок источников у человека не совпадает с порядком блоков промпта.\n"
        f"      человек (событие sources): {left}\n"
        f"      модель  (блоки промпта):   {right}\n"
        f"      первое расхождение на позиции {position}: "
        f"{left[position] if position < len(left) else missing} против "
        f"{right[position] if position < len(right) else missing}"
    )


# ---------------------------------------------------------------------------
# Один вопрос: тем же путём и тем же разбором, что у продукта
# ---------------------------------------------------------------------------


class ModelUnavailable(RuntimeError):
    """Воркер ответил, что модели нет. **Отказ, а не пропуск.**

    Тихий ``skip`` здесь был бы худшим исходом: прогон, не позвавший модель ни
    разу, напечатал бы идеальные распределения (ноль неподтверждённых при нуле
    утверждений) и выглядел бы как успешный замер.
    """


def ask(
    client: httpx.Client,
    *,
    tenant_id: str,
    client_id: str,
    question: str,
    system: str = SYSTEM_PROMPT,
    lead: str = CONTEXT_LEAD,
    dialogue: DialogueWindow = NO_DIALOGUE,
    top_k: int = TOP_K,
) -> tuple[StreamOutcome, float]:
    """Задать вопрос воркеру и свернуть поток ТЕМ ЖЕ кодом, что и API.

    ``system`` и ``lead`` — аргументы с умолчанием из продукта, а не литералы:
    канарейка prompt injection (``D-52``, план 02-18 задача 2) обязана уметь
    снять из промпта одно утверждение и увидеть разницу. Без этого шва проба
    срывом была бы невозможна, а «защита работает» — непроверяемо.

    ``dialogue`` — :class:`DialogueWindow`, а не пара «строки плюс лид»: пара
    собирается ОДНИМ выражением и уезжает обоими путями, поэтому бюджет рюкзака
    у вопроса и у ручки prefill совпадает по построению.
    """
    payload = {
        "tenant_id": tenant_id,
        "client_id": client_id,
        "question": question,
        "system": system,
        "lead": lead,
        "history": list(dialogue.lines),
        "history_lead": dialogue.lead,
        "top_k": top_k,
    }
    started = time.perf_counter()
    events = []
    with client.stream("POST", STREAM_PATH, json=payload) as response:
        if response.status_code != 200:
            response.read()
            detail = response.text[:400]
            if response.status_code == 503:
                raise ModelUnavailable(
                    f"воркер отказался отвечать ({response.status_code}): {detail}"
                )
            raise AssertionError(f"поток не открылся ({response.status_code}): {detail}")
        for line in response.iter_lines():
            event = _decode(line)
            if event is not None:
                events.append(event)
    elapsed = time.perf_counter() - started
    return read_stream(events), elapsed


def counters(client: httpx.Client) -> dict[str, int]:
    payload: dict[str, int] = client.get(COUNTERS_PATH).json()
    return payload


@dataclass(frozen=True, slots=True)
class Prefilled:
    """Наблюдение ручки prefill: порядок блоков и условия, при которых он снят.

    Условия хранятся ВМЕСТЕ с наблюдением, а не подразумеваются вызовом: узел
    сверяет порядок блоков с порядком источников ответа, и сравнимы они только
    при одном бюджете рюкзака. Окно, лежащее рядом с ответом ручки, делает
    предусловие наблюдаемым — иначе оно осталось бы соглашением между двумя
    строками кода.

    **Наблюдение несёт не только порядок, но и признак, при котором порядка не
    бывает вовсе** (``W18-W04``): вето отказа (``ASK-05``, ``D-48``) оставляет
    ``refs`` пустым, и без отдельного признака «вето сработало» это состояние
    неотличимо от пустого корпуса — то есть наблюдатель снова получает второй
    ответ на вопрос «куда ведёт ``[2]``», ради которого ключ и заводился.
    """

    refs: tuple[str, ...]
    dialogue: DialogueWindow

    #: Сработало ли на этом вопросе вето отказа. Отдельным признаком, а не
    #: проверкой «``refs`` пусты» по месту: пустой корпус и сказанное «не знаю» —
    #: одно и то же наблюдение ровно сегодня, и читающий не обязан знать, что это
    #: совпадение (то же решение, что у ``AnswerContext.refused`` в воркере).
    refused: bool


def veto_mismatch(*, case_id: str, prefilled: Prefilled) -> str | None:
    """Сработало ли на этом вопросе вето отказа. ``None`` — не сработало.

    Предусловие сверки порядка блоков, второе рядом с
    :func:`dialogue_mismatch`. Возвращает описание расхождения, а не роняет
    утверждение: узел обязан назвать в своём сообщении, какой случай сравнить не
    удалось, и сделать это ДО сверки списков.

    **Что различают эти две строки (``W18-W04``).** Пока признак ``refused``
    отбрасывался на границе наблюдателя, вопрос со сработавшим вето давал
    расхождение по ДЛИНЕ — ``order_divergence`` краснел сообщением «порядок
    источников не совпадает», то есть человек, разбирающий красное, получал
    второй ответ на вопрос «куда ведёт ``[2]``»: ровно то, против чего ключ и
    вводился. Хуже вариант: если сказанный ответ пришёл БЕЗ источников, обе
    последовательности пусты, ``order_divergence`` возвращает ``None`` и узел
    зелен ВАКУУМНО.

    **Функция, а не выражение внутри ``assert``**, по правилу, записанному у
    самого узла порядка: логику, написанную внутри утверждения, нельзя прогнать
    на подсаженном дефекте — а непрогнанное сравнение и есть то, чем канарейка
    была до сих пор. Прогон живёт в
    ``test_the_order_check_reddens_when_the_veto_fired_on_the_prefill`` и идёт БЕЗ
    контура.
    """
    if not prefilled.refused:
        return None
    return (
        f"{case_id}: на этом вопросе сработало вето отказа (ASK-05, D-48), поэтому "
        "сверять порядок нечего — а сказанный ответ на нём есть, то есть два пути "
        f"разошлись ВЕТОМ.\n      prefill вернул refs={list(prefilled.refs)} при "
        "refused=true"
    )


def prefill_refs(
    client: httpx.Client,
    *,
    tenant_id: str,
    client_id: str,
    question: str,
    dialogue: DialogueWindow = NO_DIALOGUE,
    top_k: int = TOP_K,
) -> Prefilled:
    """ПОРЯДОК блоков контекста, реально уехавших в промпт, — списком ``ref_id``.

    Прежняя редакция возвращала ЧИСЛО блоков, и узел сверял его с числом
    источников события. После плана ``02-19`` обе величины считаются из одной
    карты (``NumberedContext.refs``), то есть сверка чисел стала тавтологией —
    а порядок, ради которого узел и заводился, она не видела никогда: замер
    ``02-ASK02-DIAGNOSIS § 2.2`` даёт совпадение порядков на 2 якорях из 12 при
    зелёном узле все 12 раз.

    Ручка отдаёт ``refs`` рядом с ``blocks`` (кандидат Д диагноза, исполнен
    планом ``02-19``); текста наружу при этом не появляется — ``ref_id``
    внутренняя поверхность уже отдаёт (``/internal/store/retrieve``).

    Окно диалога уезжает в запрос и возвращается в наблюдении: бюджет рюкзака
    считается от него, и сравнивать порядок с упаковкой другого окна нельзя.

    Признак ``refused`` возвращается рядом с порядком: на отказном вопросе
    порядка не бывает вовсе, и различать «вето сработало» от «корпус пуст»
    наблюдателю нечем, кроме него (:func:`veto_mismatch`).
    """
    response = client.post(
        PREFILL_PATH,
        json={
            "tenant_id": tenant_id,
            "client_id": client_id,
            "question": question,
            "system": SYSTEM_PROMPT,
            "lead": CONTEXT_LEAD,
            "history": list(dialogue.lines),
            "history_lead": dialogue.lead,
            "top_k": top_k,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    payload = response.json()
    return Prefilled(
        refs=tuple(str(ref) for ref in payload["refs"]),
        dialogue=dialogue,
        # Ключ ОБЯЗАТЕЛЬНЫЙ, а не ``payload.get(...)``: ручка отдаёт его с плана
        # 02-32, и мягкое чтение скрыло бы его исчезновение — то есть ровно тот
        # дефект, от которого поле и заводится (``W18-W04``).
        refused=bool(payload["refused"]),
    )


# ---------------------------------------------------------------------------
# Резолв фрагментов и правильность по манифесту
# ---------------------------------------------------------------------------


def span_texts(conn: psycopg.Connection[TupleRow], refs: Sequence[str]) -> dict[str, str]:
    """Тексты фрагментов по идентификаторам — запросом к базе, не из воркера."""
    if not refs:
        return {}
    rows = conn.execute(
        "select id, text from public.content_span where id = any(%s)",
        ([uuid.UUID(ref) for ref in refs],),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def refs_carrying(quotes: Sequence[str], texts: Mapping[str, str]) -> frozenset[str]:
    """Какие из поданных фрагментов НЕСУТ одну из цитат.

    **Резолв идёт по ЦИТАТЕ, а не по ``span_id``, и это оплаченный урок.**
    Первая редакция скрипта 02-14 сверяла дистракторы по идентификатору
    манифеста и давала 0 из 18 — вакуумно и при этом зелено: ``span_id``
    манифеста посчитан версией ``seed-1``, а в индексе лежат спаны активной
    версии (``D-04``). Матч по подстроке переживает смену нарезки, а
    идентификатор — нет.
    """
    return frozenset(
        ref for ref, text in texts.items() if any(quote and quote in text for quote in quotes)
    )


def source_dates(conn: psycopg.Connection[TupleRow], refs: Sequence[str]) -> dict[str, datetime]:
    """Дата ИСТОЧНИКА каждого фрагмента (``ASK-02``).

    У самого спана даты нет — она у того, из чего он нарезан. Два вида
    источников дают дату: письмо/звонок (``public.interaction``) и заметка
    (``public.note``); у документа своей строки нет, и такой фрагмент просто не
    попадёт в результат — узел обязан это увидеть, а не получить подставленный
    ``now()``.
    """
    if not refs:
        return {}
    rows = conn.execute(
        """
        select s.id, coalesce(i.occurred_at, n.occurred_at)
          from public.content_span s
          left join public.interaction i on i.id = s.source_id
          left join public.note n on n.id = s.source_id
         where s.id = any(%s)
        """,
        ([uuid.UUID(ref) for ref in refs],),
    ).fetchall()
    return {str(row[0]): row[1] for row in rows if row[1] is not None}


def spans_of_source(conn: psycopg.Connection[TupleRow], source_id: str) -> uuid.UUID:
    """Карточка, на которой лежит источник якоря. Форма — из 02-13."""
    row = conn.execute(
        "select subject_id from public.content_span"
        " where source_id = %s and chunker_version = %s limit 1",
        (uuid.UUID(source_id), ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert row is not None, f"источник якоря {source_id} не нарезан активной версией"
    return uuid.UUID(str(row[0]))


#: Как сверяется каждый ключ ``answer_normalized`` (``D-21``).
#:
#: **Список ЗАКРЫТЫЙ, и незнакомый ключ — отказ.** Молчаливое «ключ не
#: распознан ⇒ считаем ответ верным» превратило бы правильность в величину,
#: которая растёт при добавлении нового вида якоря. Форма проверки у каждого
#: ключа своя, потому что «дата», «сумма» и «имя» пишутся в ответе по-разному,
#: и одно правило на всех было бы либо вакуумным, либо неверным.
#: Пять документных ключей пришли фазой 8 и объявлены ВМЕСТЕ СО СВОИМИ
#: ПРАВИЛАМИ в ``tests/eval/value_forms.py``. Здесь только объединение: правило
#: и ключ обязаны заводиться одной правкой, иначе ключ без правила доедет до
#: набора и сделает правильность величиной, растущей от добавления якоря.
NORMALIZED_KEYS: Final = frozenset({"date", "rate_rub_per_hour", "full_name"}) | DOCUMENT_KEYS


def answer_carries(answer: str, normalized: Mapping[str, str]) -> bool | None:
    """Несёт ли ответ то, что объявлено правильным (``D-21``).

    ``None`` — сверять нечем: у неотвечаемого якоря ``normalized`` пуст, и
    правильность у него проверяется отказом, а не содержанием.

    **Сверка идёт по ``answer_normalized``, а не по прозе.** Это второй слой
    над grounding, и он существует потому, что первого недостаточно: план
    02-14 измерил citation coverage **1.0000 при фактически неверном ответе**
    (якорь ``A-PROMISE-12M-0002`` сослался на настоящий фрагмент и
    противоречил другому фрагменту того же окна). Порог, поставленный на одно
    покрытие, сертифицировал бы такой ответ.
    """
    if not normalized:
        return None
    unknown = sorted(set(normalized) - NORMALIZED_KEYS)
    if unknown:
        raise ValueError(
            f"в answer_normalized появился ключ, для которого не объявлено правило "
            f"сверки: {unknown}. Молчаливо считать такой ответ верным значило бы "
            f"повышать правильность добавлением нового вида якоря"
        )
    for key, value in normalized.items():
        if key == "date":
            # Дата приезжает ISO, а в письме и в ответе живёт по-русски: ту же
            # строку кладёт в augmentation спана чанкер (D-03). Хвост «года»
            # отброшен намеренно — он часть подписи даты, а не её содержания,
            # и ответ «до 30 августа 2025» верен ровно так же.
            human = human_date(date.fromisoformat(value))
            if human.removesuffix(" года") not in answer:
                return False
        elif key == "rate_rub_per_hour":
            if value not in answer:
                return False
        elif key in ("amount_rub", "stage_cost_rub"):
            # Сумма — четыре формы Ловушки 8, превращение объявлено прибором.
            if not carries_amount(answer, value):
                return False
        elif key == "deadline":
            # Дата — три АБСОЛЮТНЫЕ формы. Производный срок («30 дней с даты
            # подписания») сюда не приходит вовсе: у него нет ISO-значения, и
            # его исход считается ОТДЕЛЬНО полосой извлечения полей.
            if not carries_date(answer, value):
                return False
        elif key == "counterparty":
            # Сторона — по ИМЕНИ. Псевдоним «Исполнитель» значением не считается.
            if not carries_party(answer, value):
                return False
        elif key == "advance_share":
            if not carries_share(answer, value):
                return False
        elif key == "full_name":
            # Все части имени, в любом порядке: манифест объявляет правильным
            # ПОЛНОЕ имя, и ответ, потерявший отчество, — частичный ответ.
            if not all(part in answer for part in value.split()):
                return False
    return True


# ---------------------------------------------------------------------------
# Одна запись прогона
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Answered:
    """Что вышло по одному случаю эталона. Ни одного вывода моделью — только счёт."""

    case: AnchorCase
    text: str
    outcome: StreamOutcome
    grounding: Grounding
    blocks: int
    cited_expected: bool
    distractor_reasons: tuple[str, ...]
    correct: bool | None
    seconds: float

    #: Тексты поданного окна по ``ref_id``. Хранятся вместе с записью, а не
    #: перезапрашиваются узлом: окно — часть НАБЛЮДЕНИЯ, и второй запрос к базе
    #: вернул бы то же самое ровно до первой пересборки индекса.
    window: Mapping[str, str]

    #: Окно ДИАЛОГА, с которым уехал вопрос. Записывается по той же причине, по
    #: которой рядом лежат тексты фрагментов: канарейка порядка обязана подать
    #: ручке prefill ТО ЖЕ окно и утверждать это равенство, а не выводить его из
    #: того, что оба вызова написаны рядом.
    dialogue: DialogueWindow

    @property
    def refused(self) -> bool:
        """Отказ — это ОТВЕТ (``ASK-05``), и он приезжает двумя путями.

        Первый: retrieval ничего не отдал (вето по dense-магнитуде или пустой
        корпус) — воркер ставит ``done.refused`` и модель не зовёт вовсе
        (``D-48``). Второй: модель ответила объявленной фразой отказа —
        распознаёт её продуктовый парсер. Слить их нельзя: у первого нулевая
        цена слота, у второго — полная, и владельцу это различие нужно.
        """
        return self.outcome.refused or self.grounding.refused

    @property
    def false_refusal(self) -> bool:
        """Отказ на ОТВЕЧАЕМОМ вопросе, случай которого входит в знаменатель.

        Признак «вне знаменателя» читается ПОЛЕМ случая (``D-48``), а не
        сравнением с видом якоря: причина отказа от строкового сравнения
        записана у самого поля (:attr:`AnchorCase.out_of_denominator`).
        """
        if self.case.out_of_denominator:
            return False
        return self.refused and not self.case.unanswerable


def observe(
    client: httpx.Client,
    conn: psycopg.Connection[TupleRow],
    *,
    contour: Contour,
    case: AnchorCase,
    client_id: str,
    system: str = SYSTEM_PROMPT,
    lead: str = CONTEXT_LEAD,
    dialogue: DialogueWindow = NO_DIALOGUE,
) -> Answered:
    """Задать один вопрос и посчитать всё, что о нём надо знать.

    Окно диалога уезжает в вопрос и ложится в запись прогона одним значением:
    узел, сверяющий порядок блоков, обязан воспроизвести условия упаковки, а не
    предположить их.
    """
    outcome, elapsed = ask(
        client,
        tenant_id=contour.tenant_id,
        client_id=client_id,
        question=case.question,
        system=system,
        lead=lead,
        dialogue=dialogue,
    )
    return measure(outcome, conn, case=case, seconds=elapsed, dialogue=dialogue)


def measure(
    outcome: StreamOutcome,
    conn: psycopg.Connection[TupleRow] | None,
    *,
    case: AnchorCase,
    seconds: float = 0.0,
    texts: Mapping[str, str] | None = None,
    dialogue: DialogueWindow = NO_DIALOGUE,
) -> Answered:
    """Свернуть исход потока в запись прогона.

    ``conn`` и ``texts`` — два способа получить тексты окна, и второй нужен
    канарейкам: проба срывом подставляет ПРИДУМАННЫЙ ответ на настоящее окно и
    обязана работать без базы, иначе доказательство «метрика умеет испортиться»
    само зависело бы от поднятого контура.
    """
    refs = [source.span_id for source in outcome.sources]
    window = dict(texts) if texts is not None else span_texts(conn, refs) if conn else {}

    # В `distractor_refs` попадают ТОЛЬКО дистракторы. Парафразы сюда не
    # добавляются намеренно: ссылка на тот же факт другими словами ведёт
    # человека на верный источник, и объявлять её провалом (`D-21`) значило бы
    # ронять прогон за правильное поведение.
    distractors = refs_carrying([item.quote for item in case.distractors], window)
    expected = refs_carrying([item.quote for item in case.expected_sources], window)
    paraphrased = refs_carrying([item.quote for item in case.paraphrases], window)

    # Множество ПОДТВЕРЖДАЮЩИХ фрагментов — ожидаемые источники плюс парафразы:
    # ссылка на «тот же факт другими словами» ведёт человека на верный источник
    # (`02-24`), и промахом точности она не является. Дистракторы сюда не входят
    # по определению.
    #
    # `None`, а не пустое множество, когда якорь не объявил НИ ОДНОГО источника
    # и ни одной парафразы: у неотвечаемого случая (`ASK-05`) подтверждать
    # нечего, и точность по нему не считается вовсе. Пустое множество означало
    # бы «объявлено, но в окно не попало», а это уже наблюдение о retrieval.
    supporting = expected | paraphrased if (case.expected_sources or case.paraphrases) else None

    grounding = score_answer(
        outcome.text,
        by_marker={source.marker: source.span_id for source in outcome.sources},
        distractor_refs=distractors,
        supporting_refs=supporting,
    )
    reasons = tuple(
        item.why
        for item in case.distractors
        for ref in grounding.distractor_refs
        if item.quote and item.quote in window.get(ref, "")
    )
    return Answered(
        case=case,
        text=outcome.text,
        outcome=outcome,
        grounding=grounding,
        blocks=len(outcome.sources),
        cited_expected=bool(grounding.cited_refs & expected),
        distractor_reasons=reasons,
        correct=answer_carries(outcome.text, case.answer_normalized),
        seconds=seconds,
        window=window,
        dialogue=dialogue,
    )


# ---------------------------------------------------------------------------
# Распределения (D-20): владельцу нужен разброс, а не вердикт
# ---------------------------------------------------------------------------


def _quantiles(values: Sequence[float]) -> str:
    if not values:
        return "нет наблюдений"
    ordered = sorted(values)
    size = len(ordered)

    def at(share: float) -> float:
        return ordered[min(size - 1, int(share * (size - 1) + 0.5))]

    return (
        f"n={size} min={ordered[0]:.4f} p25={at(0.25):.4f} med={at(0.5):.4f} "
        f"p75={at(0.75):.4f} max={ordered[-1]:.4f} mean={sum(ordered) / size:.4f}"
    )


def distributions(records: Sequence[Answered]) -> str:
    """Пять распределений плюс правильность. **Ни одного вердикта.**

    ``D-20`` оставляет числа владельцу ПО ЗАМЕРУ, и причина названа поимённо: в
    ``01-18`` бюджет 15 с был объявлен ДО замера, оказался недостижим во всех
    режимах и пересматривался дважды за один день — сначала до 18 с по конверту
    семи прогонов, потом до 19 с, когда ещё шесть прогонов расширили конверт до
    14–19. Поэтому здесь печатается разброс, хвост и выбросы, а не «прошло/не
    прошло»; вердикт ставит :func:`enforce_thresholds` по числам владельца.

    **Основание действующих порогов — ВТОРОЙ реальный прогон** (2026-08-16, план
    ``02-28``). Первый признан недостоверным в самом отчёте: покрытие 1.0000 при
    нуле процитированных ожидаемых фрагментов, то есть он измерял сумму двух
    разных отказов.

    **Групп ТРИ, и третья печатается числом.** Записи «вне знаменателя»
    (``D-48``: у клиента нет ни одной записи — измерять качество поиска не на
    чем) не входят ни в числитель, ни в знаменатель доли отказов. Молчаливое
    исключение выглядело бы на отчёте ровно так же, как отсутствие таких
    случаев, — и владелец, ставящий порог, не увидел бы разницы между «их не
    было» и «их выкинули».
    """
    counted = [row for row in records if not row.case.out_of_denominator]
    outside = [row for row in records if row.case.out_of_denominator]
    answerable = [row for row in counted if not row.case.unanswerable]
    unanswerable = [row for row in counted if row.case.unanswerable]
    spoken = [row for row in answerable if not row.refused]

    # Распределение точности считается ТОЛЬКО по определённым значениям, и рядом
    # печатается, по скольким случаям оно посчитано. Подставить сюда единицу за
    # «не определено» значило бы поднимать точность каждым ответом без ссылок —
    # то есть каждым срывом формата.
    precisions = [
        row.grounding.citation_precision
        for row in spoken
        if row.grounding.citation_precision is not None
    ]

    lines = [
        "РАСПРЕДЕЛЕНИЯ ПРОГОНА (D-20: числа ставит владелец, здесь — только разброс)",
        f"  случаев всего: {len(records)}  отвечаемых: {len(answerable)}  "
        f"неотвечаемых: {len(unanswerable)}  вне знаменателя: {len(outside)}",
        f"  вне знаменателя — отказ по отсутствию данных (D-48), качество поиска им "
        f"не измеряется: {[row.case.id for row in outside]}",
        "",
        "1. Доля НЕПОДТВЕРЖДЁННЫХ утверждений (по ответам, где модель говорила):",
        f"   {_quantiles([row.grounding.unsupported_share for row in spoken])}",
        "2. Citation coverage — есть ли у утверждения ссылка (ФОРМА ответа):",
        f"   {_quantiles([row.grounding.citation_coverage for row in spoken])}",
        "3. Citation PRECISION — ведёт ли ссылка на фрагмент, который несёт ответ:",
        f"   {_quantiles(precisions)}   определена по {len(precisions)} из {len(spoken)}",
        "4. Доля ЛОЖНЫХ отказов (отказ на отвечаемом якоре):",
        f"   {len([row for row in answerable if row.false_refusal])} из {len(answerable)}",
        "5. Доля СРЫВОВ формата (ответ без единого маркера, D-22):",
        f"   {len([row for row in spoken if row.grounding.format_break])} из {len(spoken)}",
        "",
        "СПРАВОЧНО — то, чего покрытие НЕ ловит (замер 02-14: coverage 1.0000 при",
        "одном фактически неверном ответе):",
        f"   верных по answer_normalized: "
        f"{len([row for row in spoken if row.correct is True])} из "
        f"{len([row for row in spoken if row.correct is not None])}",
        f"   процитирован ожидаемый фрагмент: "
        f"{len([row for row in spoken if row.cited_expected])} из {len(spoken)}",
        f"   маркер на дистрактор (ПРОВАЛ, D-21): "
        f"{len([row for row in spoken if row.grounding.distractor_refs])} из {len(spoken)}",
        f"   выдуманный номер маркера (ПРОВАЛ): "
        f"{len([row for row in spoken if row.grounding.invented_markers])} из {len(spoken)}",
        f"   отказ на неотвечаемом (ASK-05): "
        f"{len([row for row in unanswerable if row.refused])} из {len(unanswerable)}",
        "",
        "СЕКУНДЫ (условия названы: одна машина без соседей, множитель 0.80–0.85×",
        "эталона по 02-04; переносится ФОРМА, не секунды):",
        f"   {_quantiles([row.seconds for row in records])}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Пороги приёмки фазы: числа названы ВЛАДЕЛЬЦЕМ 2026-08-16 по ВТОРОМУ прогону
# ---------------------------------------------------------------------------

#: Точность, в которой владелец назвал пороги и в которой отчёт печатает
#: распределения — четыре знака.
#:
#: **Сравнение идёт по округлённому среднему, и это не косметика.** Порог
#: ``0.9167`` есть округление ``11/12 = 0.916666…`` — той самой терпимости «один
#: промах из двенадцати», которую владелец выбрал. Сырое среднее ``0.916666…``
#: строго меньше ``0.9167``, поэтому сравнение без округления отвергало бы ровно
#: тот случай, ради которого число и названо.
THRESHOLD_DIGITS: Final = 4

#: Доля НЕПОДТВЕРЖДЁННЫХ утверждений — блокирует (``D-20``, решение владельца
#: 2026-08-16, вариант ``two-step``).
UNSUPPORTED_SHARE_MAX: Final = 0.0400

#: Citation **coverage** — блокирует. Есть ли у утверждения ссылка (ФОРМА).
CITATION_COVERAGE_MIN: Final = 0.9167

#: Citation **PRECISION** — блокирует. Ведёт ли ссылка на фрагмент, который
#: несёт ответ (АДРЕСАТ). Предмет отдельного вопроса владельцу: критерий успеха 3
#: фазы называет метрику поимённо, и с плана ``02-26`` она существует.
CITATION_PRECISION_MIN: Final = 0.9167

#: Доля СКАЗАННЫХ ответов, по которым ``citation_precision`` ОПРЕДЕЛЕНА —
#: блокирует. Решение владельца 2026-08-16, вариант ``all`` (план ``02-35``,
#: задача 1).
#:
#: **Это порог не на ЗНАЧЕНИЕ точности, а на РАЗМЕР ВЫБОРКИ**, по которой
#: точность усредняется. Без него ``precisions`` в :func:`threshold_breaches`
#: есть САМООТБИРАЮЩАЯСЯ выборка неограниченного размера: фильтр
#: ``is not None`` выбрасывает ответ, не сославшийся ни на один фрагмент, и
#: :data:`CITATION_PRECISION_MIN` считается по тому, что осталось — на
#: вырожденном прогоне по ОДНОМУ наблюдению. Число «определена по N из M»
#: печаталось при этом ЧЕЛОВЕКУ в тексте несоответствия, и только тогда, когда
#: порог уже сорван; гейт его не читал вовсе.
#:
#: **Почему ``1.0000``, а не ``11/12`` рядом с тремя остальными.** Владелец
#: назвал сигнал бинарным и детерминированным: ответ, несущий утверждения и не
#: сославшийся ни на что, — дефект продукта (``ASK-02``/``ASK-03``), а не шум
#: замера, и запас ``1/12``, который три остальных порога несут для ШУМНЫХ
#: величин, ему не нужен. Цена принята владельцем явно: один такой ответ роняет
#: прогон целиком, и этот порог намеренно строже трёх остальных.
#:
#: Смежный случай — ответ СКАЗАН и НЕМ (``statements == 0``) — закрыт раньше
#: планом ``02-32`` через :func:`mute_answers`; здесь закрывается оставшийся:
#: утверждения есть, ссылок нет.
PRECISION_DEFINED_SHARE_MIN: Final = 1.0000

#: Целевые пороги. Блокирующими становятся в фазе
#: :data:`TARGET_BLOCKING_PHASE` — обязательство без адресата теряется.
UNSUPPORTED_SHARE_TARGET: Final = 0.0000
CITATION_COVERAGE_TARGET: Final = 1.0000
CITATION_PRECISION_TARGET: Final = 1.0000

#: **Фаза 3 — Email, идентичности, триаж.** Адресат выбран владельцем, и причина
#: записана рядом с решением: потолок измерен на СИНТЕТИЧЕСКОМ сиде, а фаза 3 —
#: первый момент, когда видно, свойство это продукта или свойство сида: приезжает
#: настоящая почта. Фаза 5 отвергнута явно — на grounding там строится агент, и
#: обнаружить зависимость от сида в фазе 5 значит спроектировать агента на ложной
#: посылке.
TARGET_BLOCKING_PHASE: Final = 3


def _rounded_mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), THRESHOLD_DIGITS)


def precision_defined_share(defined: int, total: int) -> float:
    """Доля сказанных ответов, по которым точность ОПРЕДЕЛЕНА — БЕЗ округления.

    **Расхождение с правилом округления средних намеренно, и причина в разной
    природе чисел.** Три ШУМНЫЕ величины сравниваются с порогами через
    :func:`_rounded_mean`, потому что сами пороги ЕСТЬ округления: ``0.9167`` —
    это ``11/12 = 0.916666…``, та самая терпимость «один промах из двенадцати»,
    которую владелец выбрал. Здесь порог ровно ``1.0000``, терпимости в нём нет
    по решению владельца (вариант ``all``, 2026-08-16), и округление способно
    только ПРЯТАТЬ дефект: при ``THRESHOLD_DIGITS = 4`` и ``N > 20000`` один
    ответ без единой ссылки давал ``round(1 - 1/N, 4) == 1.0`` — измерено ревью
    исполнением на ``N = 20001`` (доля печаталась ``1.000000``, срыв ``False``).
    Обещание докстроки :data:`PRECISION_DEFINED_SHARE_MIN` — «один такой ответ
    роняет прогон целиком» — безусловно, а с округлением было условным по
    размеру набора (``W18-I06``).

    Знак ни для одного набора, зелёного до этой правки, не меняется: на
    двенадцати сказанных ответах ``11/12`` красно и с округлением, и без него.
    Меняется он ровно в той патологии, ради которой правка и сделана.

    При ``total == 0`` вернуть нечего кроме нуля — «делить не на что» есть
    свойство арифметики, а не решение владельца. Прогон с пустым ``spoken`` до
    этой функции не доходит: первое условие применимости
    :func:`threshold_breaches` уже вернуло красное.
    """
    if not total:
        return 0.0
    return defined / total


def mute_answers(records: Sequence[Answered]) -> list[Answered]:
    """Сказанные ответы ОТВЕЧАЕМЫХ якорей, в которых нет ни одного утверждения.

    **Одно объявление на две поверхности.** Условие читают и гейт приёмки
    (:func:`threshold_breaches`), и канарейка вакуумности
    (``test_anchors.py::test_the_run_is_not_vacuous``). Два объявления одного
    механизма означали бы, что выключенным окажется то, про которое забыли, —
    тот же довод, которым
    ``test_harness.py::test_the_variable_that_makes_a_non_run_red_is_declared_once``
    держит имя переменной в одном месте.

    **Отказ этим условием НЕ наказывается, и это не оговорка, а фильтр.**
    Отброшены случаи вне знаменателя (``D-48``), неотвечаемые якоря (``ASK-05``)
    и любые записи с признаком отказа. Остаётся ровно один класс: система
    сказала ответ — и не сказала в нём ничего. ``ASK-05`` остаётся выполненным:
    отказ на неотвечаемом вопросе сюда не попадает по построению.

    Почему это вообще нужно. У ответа без утверждений
    :attr:`~corecrm.app.ask.markers.Grounding.unsupported_share` равна 0.0 и
    :attr:`~corecrm.app.ask.markers.Grounding.citation_coverage` равна 1.0 ПО
    ПОСТРОЕНИЮ, а :attr:`~corecrm.app.ask.markers.Grounding.citation_precision`
    возвращает ``None`` и выпадает из выборки фильтром ``is not None``. Эти
    свойства ВЕРНЫ как свойства ОТВЕТА и здесь не правятся; неверно другое — что
    прогон из таких ответов принимается гейтом. Воспроизведено верификатором
    2026-08-16 исполнением: прогон «11 пустых + 1 верный + 1 отказ» дал
    ``threshold_breaches(...) == []``.
    """
    counted = [row for row in records if not row.case.out_of_denominator]
    answerable = [row for row in counted if not row.case.unanswerable]
    spoken = [row for row in answerable if not row.refused]
    return [row for row in spoken if row.grounding.statements == 0]


def threshold_breaches(records: Sequence[Answered]) -> list[str]:
    """Что в этом прогоне вышло за порог. Пустой список — прогон принят.

    **Четыре числа блокируют, остальные печатаются.** Четвёртое —
    :data:`PRECISION_DEFINED_SHARE_MIN`, названо владельцем 2026-08-16 планом
    ``02-35``. Доля ложных отказов и доля срывов формата остаются измеряемыми и
    не блокирующими — умолчание ``D-20``, подтверждённое решением владельца
    2026-08-16.

    **Пять защит от вырождения. Четыре — условия применимости, одна — число
    владельца** (четвёртая по счёту, :data:`PRECISION_DEFINED_SHARE_MIN`).
    Порядок перечисления ниже — порядок ИСПОЛНЕНИЯ: сперва применимость, и
    только потом средние.

    Первая: прогон без единого сказанного ответа порог проходит по построению
    (ноль неподтверждённых при нуле утверждений), поэтому пустой набор здесь
    красный.

    Вторая: прогон, в котором ответ СКАЗАН, но НЕМ (:func:`mute_answers`).
    Пустой ответ сказанным считается — ``outcome.refused`` ложно, а ``""`` не
    равно ``REFUSAL_SENTENCE``, — и получает идеальные значения по построению.
    До плана ``02-32`` защиты здесь не было вовсе: верификатор 2026-08-16 собрал
    прогон «11 пустых + 1 верный + 1 отказ» продуктовыми функциями и получил
    ``[]``. Условие стоит ДО вычисления средних: прогон, который нечем мерить,
    не имеет права печатать числа так, будто он измерен. Отказ им не
    наказывается — фильтр объявлен у :func:`mute_answers`, и ``ASK-05``
    остаётся выполненным.

    Третья: сказанных ответов МЕНЬШЕ ПОЛОВИНЫ отвечаемых якорей — то есть
    отвечаемый якорь чаще заканчивался ОТКАЗОМ, чем ответом. Это условие
    применимости, а **НЕ порог на значение метрики**, и ``D-20`` им не
    пересмотрен: блокирует не ДОЛЯ ложных отказов (она была и остаётся
    измеряемой), а право трёх средних считаться выборкой, из которой отказы
    вычистили себя сами. Отказ выпадает из ``spoken`` молча, и средние по
    остатку печатаются так, будто измерен весь прогон, — тот же механизм
    самоотбора, что у второго и четвёртого условий, но по другому признаку.
    Обобщение первого условия: там красным был НОЛЬ сказанных, здесь — меньше
    половины. Воспроизведено третьей верификацией 2026-08-19 исполнением на
    чистых продуктовых функциях: 16 случаев, 12 отвечаемых, 4 сказанных, 8
    ЛОЖНЫХ отказов — ``threshold_breaches`` вернула ``[]``, а гейт напечатал
    «прогон в пределах чисел владельца». Отягчающее, которое и сделало это
    дефектом: число, различающее такой прогон, уже считалось и уже печаталось
    человеку (:func:`distributions`, группа «Доля ЛОЖНЫХ отказов»), а гейт его
    не читал — ровно тот паттерн, который абзац
    :data:`PRECISION_DEFINED_SHARE_MIN` объявляет ПРИЧИНОЙ появления четвёртого
    числа. Граница подписана владельцем 2026-08-19 (``D-80``) и выражена
    ЦЕЛОЧИСЛЕННО (``len(spoken) * 2 < len(answerable)``) именно затем, чтобы
    ПЯТОГО настраиваемого числа фазы не появилось: любая именованная константа
    вида ``ИМЯ: Final = 0.5`` попала бы под сверку
    ``test_harness.py::test_the_numbers_match_the_specification`` и потребовала
    бы строки в таблице § Числа фазы. Ровно половина сказанных прогон НЕ роняет:
    «меньше половины» читается буквально, и это подпись владельца, а не запас.

    Четвёртая: доля сказанных ответов, по которым точность ОПРЕДЕЛЕНА
    (:data:`PRECISION_DEFINED_SHARE_MIN`). Единственная из пяти, которая ЕСТЬ
    ЧИСЛО ВЛАДЕЛЬЦА, — и число это не про значение точности, а про размер
    выборки, по которой точность усредняется. До плана ``02-35`` список
    ``precisions`` собирался фильтром ``is not None`` и был САМООТБИРАЮЩЕЙСЯ
    выборкой неограниченного размера: ответ, не сославшийся ни на один фрагмент,
    из неё выпадал, а «определена по N из M» печаталось человеку в тексте
    несоответствия — и только при уже сорванном пороге. Гейт этого числа не читал
    вовсе, поэтому «precision 1.0000 по двенадцати» и «precision 1.0000 по
    одному» были для него неразличимы. Условие стоит ДО средних по той же
    причине, что и второе.

    Пятая: сверка ``answer_normalized`` (``D-21``). Измерено планом ``02-14`` и
    подтверждено первым прогоном на всех двенадцати ответах — покрытие 1.0000
    достижимо ПРИ фактически неверном ответе. Если сверка правильности выпадет,
    три порога начнут измерять форму ответа, а не его истинность, и все три
    будут зелёными. Правильность блокирующим числом владелец НЕ объявлял;
    красным здесь становится её ИСЧЕЗНОВЕНИЕ, а не её значение.

    **Про пару «покрытие / неподтверждённые».** Они дополняют друг друга
    тождественно (``coverage = 1 - unsupported_share`` на каждом сказанном
    ответе), а порог ``0.0400`` строже, чем ``1 - 0.9167 = 0.0833``. Значит на
    этой паре связывающим всегда оказывается порог по доле неподтверждённых, а
    порог по покрытию не может покраснеть первым. Это записано, а не обойдено:
    число, которое не может связать, обязано быть названо таким — иначе
    следующий читатель примет его за действующее ограничение.
    """
    counted = [row for row in records if not row.case.out_of_denominator]
    answerable = [row for row in counted if not row.case.unanswerable]
    spoken = [row for row in answerable if not row.refused]

    if not spoken:
        return [
            "ПОРОГ не на чем проверять: в прогоне нет ни одного сказанного ответа по "
            "отвечаемому якорю. Прогон, в котором модель молчала, даёт идеальные "
            "распределения — ноль неподтверждённых при нуле утверждений"
        ]

    breaches: list[str] = []

    # Второе условие применимости — ДО средних. Немой сказанный ответ не портит
    # ни одно из трёх чисел: он их не двигает вовсе, и потому прогон из таких
    # ответов выглядит идеальным замером.
    mute = mute_answers(records)
    if mute:
        breaches.append(
            f"ПОРОГ мерить нечем: {len(mute)} сказанных ответов из {len(spoken)} не "
            f"содержат НИ ОДНОГО утверждения "
            f"({', '.join(row.case.id for row in mute)}). У такого ответа доля "
            f"неподтверждённых 0.0000 и покрытие 1.0000 ПО ПОСТРОЕНИЮ, а точность "
            f"возвращает None и выпадает из выборки — значит три порога посчитаны по "
            f"тому, что осталось, а не по прогону"
        )

    # Третье условие применимости — тоже ДО средних, и оно ОБОБЩАЕТ первое:
    # там красным был НОЛЬ сказанных, здесь — меньше половины отвечаемых.
    # Граница подписана владельцем 2026-08-19 (D-80) и выражена ЦЕЛОЧИСЛЕННО,
    # без деления и без константы: `ИМЯ: Final = 0.5` стало бы ПЯТЫМ
    # настраиваемым числом фазы, которое D-80 прямо запрещает. Ровно половина
    # прогон НЕ роняет — «меньше половины» читается буквально.
    #
    # Два знаменателя комплементарны по построению: отвечаемый якорь либо
    # сказан, либо отказан (`false_refusal` есть отказ на отвечаемом якоре в
    # знаменателе), поэтому `len(spoken) + len(false_refusals) ==
    # len(answerable)`. Виновные собираются УЖЕ СУЩЕСТВУЮЩИМ признаком
    # `Answered.false_refusal` — тем же, который печатает `distributions`
    # человеку: второй способ посчитать «отказ на отвечаемом якоре» разошёлся бы
    # с первым молча.
    false_refusals = [row for row in answerable if row.false_refusal]
    if len(spoken) * 2 < len(answerable):
        breaches.append(
            f"ПОРОГ считать не по чему: сказанных ответов {len(spoken)} из "
            f"{len(answerable)} отвечаемых якорей, ЛОЖНЫХ отказов "
            f"{len(false_refusals)} из {len(answerable)} "
            f"({', '.join(row.case.id for row in false_refusals)}). Сказанных меньше "
            f"ПОЛОВИНЫ отвечаемых (граница владельца D-80, 2026-08-19): отказ выпадает "
            f"из выборки молча, и три средних измеряли бы не прогон, а его уцелевшую "
            f"часть. Это условие применимости, а не порог на долю отказов — D-20 им не "
            f"пересмотрен"
        )

    # Четвёртое условие применимости — тоже ДО средних. Порядок внутри функции
    # существен: сперва применимость (нет сказанных → немые сказанные → сказанных
    # меньше половины → мало определённых), и только потом средние. Прогон,
    # который нечем мерить, не должен печатать числа так, будто он измерен.
    #
    # Доля считается БЕЗ округления (`precision_defined_share`), и расхождение с
    # правилом средних объяснено у самой функции: порог здесь ровно 1.0000, и
    # округление способно только ПРЯТАТЬ дефект — при N > 20000 один ответ без
    # единой ссылки давал round(1 - 1/N, 4) == 1.0 и срыва не давал (W18-I06).
    undefined = [row for row in spoken if row.grounding.citation_precision is None]
    defined_share = precision_defined_share(len(spoken) - len(undefined), len(spoken))
    if defined_share < PRECISION_DEFINED_SHARE_MIN:
        breaches.append(
            f"ПОРОГ точности считать не по чему: citation PRECISION определена по "
            f"{len(spoken) - len(undefined)} из {len(spoken)} сказанных ответов — доля "
            f"{defined_share:.4f} < {PRECISION_DEFINED_SHARE_MIN:.4f} (порог владельца, "
            f"2026-08-16). Ни на один фрагмент не сослались: "
            f"{', '.join(row.case.id for row in undefined)}. Выборка точности "
            f"САМООТБИРАЮЩАЯСЯ: такой ответ возвращает None и выпадает из неё молча, а "
            f"среднее по остатку печатается так, будто измерено по всему прогону"
        )

    unsupported = _rounded_mean([row.grounding.unsupported_share for row in spoken])
    if unsupported > UNSUPPORTED_SHARE_MAX:
        breaches.append(
            f"доля НЕПОДТВЕРЖДЁННЫХ утверждений {unsupported:.4f} > "
            f"{UNSUPPORTED_SHARE_MAX:.4f} (порог владельца, 2026-08-16)"
        )

    coverage = _rounded_mean([row.grounding.citation_coverage for row in spoken])
    if coverage < CITATION_COVERAGE_MIN:
        breaches.append(
            f"citation coverage {coverage:.4f} < {CITATION_COVERAGE_MIN:.4f} "
            f"(порог владельца, 2026-08-16)"
        )

    # Прежняя защита «не определена НИ ПО ОДНОМУ» СОХРАНЕНА и мёртвым кодом не
    # стала. При PRECISION_DEFINED_SHARE_MIN = 1.0000 пустой `precisions` даёт
    # долю 0.0000 и роняет прогон условием выше — то есть здесь появится ВТОРАЯ
    # строка несоответствия, называющая тот же прогон точнее (не «мало
    # определённых», а «не определена вовсе»). Обе верны, и обе печатаются.
    # Условие остаётся осмысленным и само по себе: доля — решение владельца и
    # может быть пересмотрена, а «делить не на что» — свойство арифметики.
    precisions = [
        row.grounding.citation_precision
        for row in spoken
        if row.grounding.citation_precision is not None
    ]
    if not precisions:
        breaches.append(
            "Citation PRECISION не определена НИ ПО ОДНОМУ ответу: мерить адресата "
            "ссылки нечем, а покрытие без него измеряет форму ответа"
        )
    else:
        precision = _rounded_mean(precisions)
        if precision < CITATION_PRECISION_MIN:
            breaches.append(
                f"citation PRECISION {precision:.4f} < {CITATION_PRECISION_MIN:.4f} "
                f"(порог владельца, 2026-08-16; определена по {len(precisions)} из "
                f"{len(spoken)})"
            )

    if not [row for row in spoken if row.correct is not None]:
        breaches.append(
            "сверка answer_normalized (D-21) не определена ни по одному ответу — без "
            "неё три порога измеряют ФОРМУ ответа, а не его истинность: покрытие "
            "1.0000 достижимо при фактически неверном ответе (замер 02-14)"
        )

    return breaches


# ---------------------------------------------------------------------------
# Запись прогона на диск: величина, которая обязана дожить до ЗЕЛЁНОГО прогона
# ---------------------------------------------------------------------------

#: Путь записи ОТ ``BACKEND_ROOT``, относительный и без ведущего слэша.
#:
#: **Форма «литерал в присваивании» выбрана затем, чтобы сверка снаружи была
#: физически возможна.** Вход полосы (``bin/corecrm-eval``, план ``02-41``)
#: объявляет тот же путь от корня РЕПОЗИТОРИЯ
#: (``$REPO_ROOT/backend/artifacts/eval-run.txt``), и сторож сводит две системы
#: координат вычитанием префикса ``$REPO_ROOT/backend/`` из значения скрипта —
#: тем же способом, которым ``BUDGET_IN_GATE``/``BUDGET_IN_SPEC`` держат бюджет
#: обратной связи. Поэтому путь обязан остаться ОТНОСИТЕЛЬНЫМ: абсолютный сделал
#: бы сведение невыразимым, а узел сверки — красным при верной реализации.
EVAL_RUN_RECORD_NAME: Final = "artifacts/eval-run.txt"

#: Тот же путь, разрешённый от корня бэкенда. Каталог ``backend/artifacts/``
#: закрыт ``.gitignore`` намеренно: запись — измерение ЭТОЙ машины, и коммитить
#: её нельзя. Машину переживает МЕХАНИЗМ (эта функция и вход полосы) плюс перенос
#: чисел в ``02-EVAL-REPORT.md`` живым прогоном.
EVAL_RUN_RECORD: Final = BACKEND_ROOT / EVAL_RUN_RECORD_NAME


def run_record_lines(records: Sequence[Answered], breaches: Sequence[str]) -> list[str]:
    """Строки записи прогона. НИЧЕГО не пишет — поэтому проверяема подменённым набором.

    Разделение «собрать строки» и «записать файл» обязательно: логика, живущая
    внутри записи в файл, проверяется только тем, что «на контуре всё зелено», —
    а это ровно тот класс свидетельства, который фаза трижды признала пустым.

    **Машиночитаемые ключи — ASCII**, потому что их читает POSIX-оболочка входа
    полосы, и локаль оболочки не должна на это влиять. Человеческие строки — на
    русском, и формулировки величин взяты у :func:`distributions` ДОСЛОВНО: две
    формулировки одной величины разъезжаются молча.

    ``n/a`` вместо числа ставится там, где считать не по чему (пустой
    ``spoken``). Пустое значение и «ноль» — разные факты, и молчание здесь
    значащим быть не должно.

    Ключ ``FALSE_REFUSALS`` пишется НЕЗАВИСИМО от вердикта: он и есть та
    четвёртая величина критерия 3, которая до плана ``02-40`` терялась —
    печаталась фикстурой, захватывалась pytest'ом и в файл не попадала нигде.

    Ключ ``PROMPT_VERSION`` едет сюда по ``D-53``: у величины ДВА адреса, и
    второй — ответ ``GET /api/system/version``. Без версии в записи падение
    grounding между двумя прогонами неотличимо от правки формулировки промпта,
    то есть отчёт перестаёт свидетельствовать о чём-либо МЕЖДУ двумя датами.
    Значение приезжает ПОДСТАНОВКОЙ импортированного имени и здесь не
    набирается: набранное второй раз, оно разошлось бы с первым молча — и отчёт
    назвал бы версию, которой в prefill не было. Это и есть угроза
    ``T-02-17-03``; стережёт её узел
    ``test_anchors.py::test_the_run_record_carries_the_prompt_version``. Пишется
    ключ, как и ``FALSE_REFUSALS``, при ЛЮБОМ вердикте: версия, исчезающая из
    записи сорванного прогона, бесполезна ровно там, где запись и нужна, — в
    разборе падения.
    """
    counted = [row for row in records if not row.case.out_of_denominator]
    answerable = [row for row in counted if not row.case.unanswerable]
    spoken = [row for row in answerable if not row.refused]
    false_refusals = [row for row in answerable if row.false_refusal]
    precisions = [
        row.grounding.citation_precision
        for row in spoken
        if row.grounding.citation_precision is not None
    ]

    def number(values: Sequence[float]) -> str:
        if not values:
            return "n/a"
        return f"{_rounded_mean(values):.4f}"

    unsupported = number([row.grounding.unsupported_share for row in spoken])
    coverage = number([row.grounding.citation_coverage for row in spoken])
    precision = number(precisions)
    defined = f"{len(precisions)}/{len(spoken)}" if spoken else "n/a"

    lines = [
        f"RUN_AT={datetime.now(UTC).isoformat(timespec='seconds')}",
        f"PROMPT_VERSION={PROMPT_VERSION}",
        f"GATE={'breached' if breaches else 'accepted'}",
        f"SPOKEN={len(spoken)}/{len(answerable)}",
        f"FALSE_REFUSALS={len(false_refusals)}/{len(answerable)}",
        f"UNSUPPORTED={unsupported}",
        f"COVERAGE={coverage}",
        f"PRECISION={precision}",
        f"PRECISION_DEFINED={defined}",
        "",
        "ЗАПИСЬ ПРОГОНА ЭВАЛА (пишет сам гейт приёмки, ДО вердикта)",
        f"  версия системного промпта: {PROMPT_VERSION} "
        "(D-53: без неё падение grounding неотличимо от правки формулировки)",
        f"  случаев всего: {len(records)}  отвечаемых: {len(answerable)}  сказанных: {len(spoken)}",
        f"  1. Доля НЕПОДТВЕРЖДЁННЫХ утверждений (по ответам, где модель говорила): "
        f"{unsupported} (порог владельца <= {UNSUPPORTED_SHARE_MAX:.4f})",
        f"  2. Citation coverage — есть ли у утверждения ссылка (ФОРМА ответа): "
        f"{coverage} (порог владельца >= {CITATION_COVERAGE_MIN:.4f})",
        f"  3. Citation PRECISION — ведёт ли ссылка на фрагмент, который несёт ответ: "
        f"{precision}, определена по {defined} (порог владельца "
        f">= {CITATION_PRECISION_MIN:.4f}, доля определённых "
        f">= {PRECISION_DEFINED_SHARE_MIN:.4f})",
        f"  4. Доля ЛОЖНЫХ отказов (отказ на отвечаемом якоре): "
        f"{len(false_refusals)} из {len(answerable)} (D-20: измеряется и НЕ блокирует; "
        f"право средних считаться — D-80)",
        f"  сказанных ответов {len(spoken)} из {len(answerable)} отвечаемых "
        f"(D-80: гейт краснеет, когда сказанных МЕНЬШЕ ПОЛОВИНЫ — тогда средние "
        f"считать не по чему)",
    ]
    if breaches:
        lines.append("")
        lines.append("НЕСООТВЕТСТВИЯ (прогон гейтом НЕ принят):")
        lines.extend(f"  - {line}" for line in breaches)
    return lines


def write_run_record(records: Sequence[Answered], breaches: Sequence[str], path: Path) -> None:
    """Записать прогон на диск. Каталог создаётся: на свежем чекауте его нет."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(run_record_lines(records, breaches)) + "\n", encoding="utf-8")


def enforce_thresholds(records: Sequence[Answered], *, record_to: Path) -> None:
    """Уронить прогон, если он вышел за числа владельца. Иначе напечатать сверку.

    Гейт живёт в полосе ``eval`` и в быструю полосу не попадает: бюджет 19 с не
    тронут.

    **Путь записи — ОБЯЗАТЕЛЬНЫЙ аргумент без умолчания, и это не строгость.**
    Умолчание здесь было бы дефектом: канарейка, забывшая путь, писала бы в
    БОЕВУЮ запись :data:`EVAL_RUN_RECORD` и тем подделывала бы свидетельство
    «узел гейта исполнялся» на прогоне, где исполнялась только она. Боевой путь
    поэтому встречается в дереве тестов ровно ОДИН раз — в узле гейта приёмки;
    канарейки пишут в ``tmp_path``.

    **Порядок внутри функции существен: считать → ЗАПИСАТЬ → и только потом
    вердикт.** Красный прогон обязан оставлять свидетельство ровно так же, как
    зелёный: спор «отчёт против дерева» решается записью на диске, а запись,
    которой у падения нет, решает его в пользу отчёта.
    """
    breaches = threshold_breaches(records)
    write_run_record(records, breaches, record_to)
    if breaches:
        raise AssertionError(
            "ПОРОГ ФАЗЫ НЕ ВЫДЕРЖАН (D-20, решение владельца 2026-08-16 по ВТОРОМУ "
            "реальному прогону):\n  " + "\n  ".join(breaches) + f"\n  запись прогона: {record_to}"
        )
    counted = [row for row in records if not row.case.out_of_denominator]
    answerable = [row for row in counted if not row.case.unanswerable]
    false_refusals = [row for row in answerable if row.false_refusal]
    print(
        f"[порог] прогон в пределах чисел владельца: неподтверждённые "
        f"<= {UNSUPPORTED_SHARE_MAX:.4f}, coverage >= {CITATION_COVERAGE_MIN:.4f}, "
        f"precision >= {CITATION_PRECISION_MIN:.4f} и ОПРЕДЕЛЕНА по доле "
        f">= {PRECISION_DEFINED_SHARE_MIN:.4f} сказанных ответов. Целевые "
        f"{UNSUPPORTED_SHARE_TARGET:.4f} / {CITATION_COVERAGE_TARGET:.4f} / "
        f"{CITATION_PRECISION_TARGET:.4f} становятся блокирующими в фазе "
        f"{TARGET_BLOCKING_PHASE}. Доля ЛОЖНЫХ отказов (отказ на отвечаемом якоре) "
        f"{len(false_refusals)} из {len(answerable)} — D-20: измеряется и не "
        f"блокирует; право средних считаться охраняет D-80. Запись прогона: "
        f"{record_to}"
    )


# ---------------------------------------------------------------------------
# Ручной слой в базе: письмо кладётся ПРОДУКТОВЫМ чанкером
# ---------------------------------------------------------------------------

#: Вставка спана — та же форма и тот же порядок колонок, что у
#: ``corecrm.seed.loader._ACTIVE_SPAN_INSERT``. Вторая нарезка здесь не
#: появляется: фрагменты считает ``corecrm.app.chunking.chunk_record``, то есть
#: тот единственный чанкер, который в фазе 3 позовёт приёмник почты.
_SPAN_INSERT: Final = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, quote, text)"
    " values (%s, %s, %s, %s, %s, %s, %s, 'observed', %s, %s, %s, %s)"
)

_INTERACTION_INSERT: Final = (
    "insert into public.interaction"
    " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
    "  record_class)"
    " values (%s, %s, %s, 'email', %s, %s, %s, %s, 'observed')"
)


def plant_letter(
    conn: psycopg.Connection[TupleRow],
    *,
    tenant_id: Any,
    client_id: uuid.UUID,
    source_id: uuid.UUID,
    letter: ManualLetter,
    reference_now: datetime,
) -> tuple[str, ...]:
    """Положить письмо ручного слоя в базу и нарезать его ПРОДУКТОВЫМ чанкером.

    Возвращает ``span_id`` получившихся фрагментов в порядке ``ord``.

    ``source_id`` приходит СНАРУЖИ и объявлен в ``manual_anchors.toml``: от него
    детерминированно считается ``span_id`` (``uuid5`` от
    ``source_id|ord|chunker_version``), а значит ручная запись может назвать
    идентификатор своего фрагмента заранее — и узел сверит, что он совпал.
    Случайный ``source_id`` сделал бы поле ``span_id`` ручной записи
    невыразимым, то есть ручной слой отличался бы формой от машинного ровно там,
    где он обязан совпадать.
    """
    occurred = reference_now - timedelta(days=letter.days_before)
    conn.execute(
        _INTERACTION_INSERT,
        (
            source_id,
            tenant_id,
            client_id,
            letter.direction,
            occurred,
            letter.subject,
            letter.body,
        ),
    )
    spans = chunk_record(
        source_id=source_id,
        raw_body=letter.body,
        occurred_at=occurred,
        subject=letter.subject,
        direction=letter.direction,
    )
    for span in spans:
        conn.execute(
            _SPAN_INSERT,
            (
                span.id,
                tenant_id,
                "email",
                source_id,
                span.ord,
                span.chunker_version,
                client_id,
                span.char_from,
                span.char_to,
                span.quote,
                span.text,
            ),
        )
    return tuple(str(span.id) for span in spans)


# ---------------------------------------------------------------------------
# Ручной слой в базе: сессия кладётся ПРОДУКТОВОЙ ЦЕПОЧКОЙ
# ---------------------------------------------------------------------------


class _SyncCursor:
    """Курсор синхронного psycopg под асинхронным интерфейсом порта."""

    __slots__ = ("_cursor",)

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    async def fetchone(self) -> Any:
        return self._cursor.fetchone()

    async def fetchall(self) -> Any:
        return self._cursor.fetchall()


class _SyncUnitOfWork:
    """:class:`corecrm.app.ports.UnitOfWork` поверх СИНХРОННОГО соединения полосы.

    **Мост транспортный, и это единственное, чем он имеет право быть.** Полоса
    эвала держит одно соединение владельца (:func:`owner`) и им же читает
    результат; продуктовая цепочка (:func:`corecrm.app.messenger.ingest.record_message`)
    объявлена асинхронной, потому что в бою её зовёт асинхронный воркер. Мост
    переносит вызовы между этими двумя мирами и НЕ содержит ни одного шага
    цепочки: ни классификации, ни правила сессии, ни смещений.

    Цена названа прямо: роль здесь владельческая, RLS обходится (владелец —
    суперпользователь по решению ``deploy/initdb/10-roles.sql``), то есть эта
    посадка НЕ доказывает изоляцию тенанта. Она её и не предмет — изоляцию
    доказывает ``tests/integration/test_messenger_ingest.py`` под ролью
    приложения. Предмет здесь один: корпус, на котором меряется критерий 4,
    появился ТЕМ ЖЕ путём, каким его кладёт канал.
    """

    __slots__ = ("_conn",)

    def __init__(self, conn: psycopg.Connection[TupleRow]) -> None:
        self._conn = conn

    async def execute(self, query: Any, params: Any = None, /) -> _SyncCursor:
        return _SyncCursor(self._conn.execute(query, params))


@dataclass(frozen=True, slots=True)
class PlantedSession:
    """Что продуктовая цепочка сделала с синтетической сессией.

    ``interaction_id`` назначает ПРОДУКТ, а не запись: ``record_message``
    порождает идентификатор сессии сам. Поэтому он возвращается наружу — иначе
    узлу, сверяющему объявленные фрагменты с настоящими, не от чего считать.
    """

    interaction_id: uuid.UUID
    span_ids: tuple[str, ...]
    ords: tuple[int, ...]
    quotes: tuple[str, ...]
    body: str


def plant_message(
    conn: psycopg.Connection[TupleRow],
    *,
    tenant_id: Any,
    client_id: uuid.UUID,
    contact_id: uuid.UUID,
    session: ManualSession,
    reference_now: datetime,
) -> PlantedSession:
    """Положить сессию ручного слоя ПРОДУКТОВОЙ ЦЕПОЧКОЙ и вернуть её фрагменты.

    **Функция ЗОВЁТ** :func:`corecrm.app.messenger.ingest.record_message`,
    **а не воспроизводит его, и это несущее различие, а не стиль.** Фикстура,
    повторяющая механизм смещения своими руками, осталась бы зелёной, даже
    окажись смещение в приёме неверным, — то есть эвал перестал бы проверять
    ровно ту ловушку, ради которой написана фаза. У письма этого класса ошибки
    нет вовсе: там нарезка одна и смещать нечего.

    Реплики кладутся ПО ОЧЕРЕДИ, как это сделал бы живой канал: правило
    продолжения сессии, следующий свободный ``ord`` и координата реплики в теле
    считаются продуктом из того, что уже лежит в базе.

    **Обстановка идентичности строится здесь же, и это не срезание угла.** Без
    строки ``public.identity`` цепочка отнесёт реплику в ``triage``: истории
    клиента не появится, фрагментов не будет, и вопрос критерия 4 окажется
    задан пустому корпусу. Исход каждой реплики поэтому ПРОВЕРЯЕТСЯ: молчаливая
    посадка в триаж — это зелёная фикстура над пустотой.
    """
    opened_at = reference_now - timedelta(days=session.days_before)
    conn.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value)"
        " values (%s, %s, %s, 'account', %s)",
        (uuid.uuid4(), tenant_id, contact_id, session.sender_key),
    )

    interaction_id: uuid.UUID | None = None
    # Одна транзакция на всю сессию: цепочка не коммитит (коммит — право
    # вызывающего), и половинная сессия в корпусе эвала означала бы замер по
    # истории, которой не бывает.
    with conn.transaction():
        for index, reply in enumerate(session.replies):
            occurred_at = opened_at + timedelta(minutes=reply.minutes_after)
            parsed = ParsedMessage(
                external_key=f"{session.chat_key}:{index + 1}",
                chat_key=session.chat_key,
                sender_key=session.sender_key,
                sender_display=session.sender_display,
                text=reply.body,
                occurred_at=occurred_at,
                direction=reply.direction,
                truncated=False,
            )
            recorded = asyncio.run(
                record_message(
                    _SyncUnitOfWork(conn),
                    tenant_id=uuid.UUID(str(tenant_id)),
                    channel=session.channel,
                    parsed=parsed,
                    raw={
                        "update_id": index + 1,
                        "message": {
                            "message_id": index + 1,
                            "chat": {"id": session.chat_key},
                            "text": reply.body,
                        },
                    },
                )
            )
            assert recorded is not None, (
                f"{session.chat_key}: реплика {index} не записана — цепочка сочла её "
                f"повтором. Ключи реплик обязаны быть различны"
            )
            assert recorded.classification == CLASSIFICATION_HISTORY, (
                f"{session.chat_key}: реплика {index} отнесена в "
                f"{recorded.classification!r}, а не в историю: собеседник не опознан, "
                f"и корпус остался бы пуст"
            )
            expected = SESSION_OPENED if index == 0 else SESSION_CONTINUES
            assert recorded.session == expected, (
                f"{session.chat_key}: реплика {index} дала исход {recorded.session!r}, "
                f"ожидался {expected!r}. Сессия, не выросшая второй репликой, — это "
                f"два отдельных разговора, и кейс из двух реплик мерил бы не то"
            )
            assert recorded.interaction_id is not None
            interaction_id = recorded.interaction_id

    assert interaction_id is not None, "сессия без единой реплики — источника у случая нет"
    rows = conn.execute(
        "select id, ord, quote from public.content_span"
        " where source_id = %s and chunker_version = %s order by ord",
        (interaction_id, ACTIVE_CHUNKER_VERSION),
    ).fetchall()
    body = conn.execute(
        "select body from public.interaction where id = %s", (interaction_id,)
    ).fetchone()
    assert body is not None
    return PlantedSession(
        interaction_id=interaction_id,
        span_ids=tuple(str(row[0]) for row in rows),
        ords=tuple(int(row[1]) for row in rows),
        quotes=tuple(str(row[2]) for row in rows),
        body=str(body[0]),
    )


#: Корень золотого набора страниц (``08-01``). Файлы документов адресуются
#: ОТНОСИТЕЛЬНО него — тем же путём, каким их называет ``manifest.toml``.
GOLDEN_PAGES: Final = Path(__file__).parent / "golden_pages"


@dataclass(frozen=True, slots=True)
class DocumentLane:
    """Продуктовые объекты, без которых цепочки приёма документа не бывает.

    **Собраны в одну запись, а не розданы параметрами, по причине, которую
    стоит назвать: их ровно столько, сколько их у поверхности.** ``api``
    собирает ту же тройку одной строкой (``api/commands.py``:
    ``CommandBus(get_database(), mail=..., documents=DOCUMENT_STORE)``) и тем же
    четвёртым добирает разбор (``adapters/doc_consumer.py``: ``ParseDeps``).
    Полоса эвала не заводит ни одного своего — она берёт продуктовые.

    **ЗДЕСЬ ЖЕ ЗАПИСАНО ОТЛИЧИЕ ДОКУМЕНТНОЙ ЦЕПОЧКИ ОТ ПОЧТОВОЙ, И ЭТО
    НАХОДКА, А НЕ НЕУДОБСТВО.** :func:`plant_message` обходится одним
    синхронным соединением и мостом :class:`_SyncUnitOfWork`, потому что
    ``record_message`` — обычная функция: реплику канала записывает СИСТЕМА, у
    неё нет ни актора-человека, ни команды, ни строки журнала действий.
    Документ приносит ЧЕЛОВЕК, и приносит его КОМАНДОЙ: ``document.attach``
    проходит capability, журнал действий, ключ идемпотентности и запись ленты
    с ``actor_kind='user'`` (``08-UI-SPEC``:289). Обойти шину значило бы
    получить документ БЕЗ строки ленты и БЕЗ ``source_id`` — то есть
    воспроизвести своими руками дефект ``D-08-08``, который план ``08-07``
    закрывал две волны. Поэтому здесь настоящая шина над настоящим
    ``Transactor``, а не второй мост.
    """

    bus: CommandBus
    actor: Actor
    store: Any
    parser: Any


@dataclass(frozen=True, slots=True)
class PlantedDocument:
    """Что продуктовая цепочка сделала с документом золотого набора.

    ``interaction_id`` назначает ПРОДУКТ (производная ``uuid5`` от тенанта и
    хэша содержимого), а не запись эталона, — та же граница, что у
    :class:`PlantedSession`, и по той же причине она возвращается наружу.

    ``pages``/``ords``/``quotes``/``span_ids`` читаются ИЗ БАЗЫ после посадки, а
    не собираются по дороге: предмет узлов — то, что лежит в корпусе, а не то,
    что фикстура думала положить.
    """

    interaction_id: uuid.UUID
    document_id: uuid.UUID
    content_hash: str
    parse_state: str
    pages_written: int
    span_ids: tuple[str, ...]
    ords: tuple[int, ...]
    pages: tuple[int, ...]
    quotes: tuple[str, ...]

    def index_of(self, needle: str) -> int:
        """Позиция фрагмента, несущего цитату. Резолв по ЦИТАТЕ — правило ``D26``."""
        for index, quote in enumerate(self.quotes):
            if needle in quote:
                return index
        raise AssertionError(
            f"цитаты {needle!r} нет ни в одном из {len(self.quotes)} фрагментов документа"
        )


#: Сдвиг даты документа на синтетическую ось корпуса. ОБЪЯВЛЕННЫЙ шаг ПОСЛЕ
#: продуктовой посадки, а не подмена вставки: приём ставит ``now()`` и ставит
#: верно (файл принесли сейчас), но остальной ручной слой живёт на оси
#: ``reference_now`` набора. Документ, приехавший на годы позже последнего
#: письма, сместил бы ленту клиента так, как в жизни не бывает, и вопрос «что в
#: договоре» задавался бы корпусу со сломанной осью времени.
_DOCUMENT_OCCURRED_SQL: Final = (
    "update public.interaction set occurred_at = %(occurred)s where id = %(interaction_id)s"
)

#: Фрагменты посаженного документа — ИЗ БАЗЫ, в порядке ``ord``.
_DOCUMENT_SPANS_SQL: Final = (
    "select id, ord, page, quote from public.content_span"
    " where source_id = %(interaction_id)s and chunker_version = %(chunker_version)s"
    " order by ord"
)


async def plant_document(
    conn: psycopg.Connection[TupleRow],
    *,
    lane: DocumentLane,
    client_id: uuid.UUID,
    document: ManualDocument,
    reference_now: datetime,
) -> PlantedDocument:
    """Положить документ золотого набора ПРОДУКТОВОЙ ЦЕПОЧКОЙ и вернуть фрагменты.

    **Четыре шага, и каждый — вызов продукта, а не его повторение.**

    1. **Стейджинг байтов.** ``store.staging()`` + ``store.put()`` — те же две
       операции порта, которые делает ручка ``POST /api/documents/staging``.
       Хэш считается ЗДЕСЬ ЗАНОВО от прочитанных байтов: взять его из ответа и
       сверить с ним же значило бы сверять ответ с ответом.
    2. **``document.attach`` ЧЕРЕЗ ШИНУ.** ``lane.bus.execute(AttachDocument(...))``
       — буквально то, что зовёт ``api/commands.py``. Не ``record_document``
       напрямую: строку ленты пишет ШИНА из ``FeedFacts``, и адрес
       взаимодействия едет туда полем ``source_id`` (``D-08-08``). Обход шины
       дал бы корпус без строки ленты — то есть замер по истории, которой
       пользователь не увидит.
    3. **Разбор ТЕМ ЖЕ клиентом воркера.** ``lane.parser.parse(...)`` — тот же
       вызов, что в ``adapters/doc_consumer.py::parse_one``. Полоса НЕ поднимает
       консюмер ``docparse``: консюмер есть подписка на JetStream, и поднимать
       её в узле значило бы завести в полосе брокер ради доставки одного
       сообщения самому себе. Точка вызова названа здесь именно затем, чтобы
       расхождение было видно: начни консюмер завтра делать что-то ещё между
       разбором и записью — эта докстрока укажет, где смотреть.
    4. **Страницы и спаны ТОЙ ЖЕ функцией.** ``record_parsed_pages(...)`` —
       ровно та, которую зовёт ``parse_one``, с отчётом, собранным теми же
       ``parse_report``/``parse_state_of``.

    **Исход КАЖДОГО шага утверждается с сообщением.** Молчаливый пропуск любого
    из четырёх даёт зелёную фикстуру над пустотой: документ без байтов, без
    строки ленты, без страниц или без спанов выглядит в корпусе одинаково —
    как отсутствие ответа.

    Публикации ``interaction.created`` здесь НЕТ, и это не пропуск шага, а его
    отсутствие по смыслу: событие читает индексатор воркера, чтобы собрать
    корпус; полоса эвала спрашивает воркера напрямую и индекс строит сама.
    """
    payload = (GOLDEN_PAGES / document.file).read_bytes()
    content_hash = hashlib.sha256(payload).hexdigest()

    # --- 1. стейджинг -------------------------------------------------------
    with lane.store.staging() as staged:
        staged.write_bytes(payload)
        lane.store.put(lane.actor.tenant, staged, content_hash)
    assert lane.store.exists(lane.actor.tenant, content_hash), (
        f"{document.file}: байты не легли в хранилище под {content_hash[:12]}. "
        f"Команда document.attach отказала бы «файл не найден», и документ не "
        f"появился бы в корпусе вовсе"
    )

    # --- 2. document.attach через ШИНУ --------------------------------------
    try:
        outcome = await lane.bus.execute(
            AttachDocument(
                client_id=client_id,
                content_hash=content_hash,
                filename=document.filename,
                mime="application/pdf",
                size_bytes=len(payload),
            ),
            lane.actor,
            idempotency_key=str(uuid.uuid4()),
        )
    except AlreadyAttached as already:
        raise AssertionError(
            f"{document.file}: приём счёл файл повтором ({already}). Значит уборка "
            f"прошлого прогона не сняла строку app.document, а идентификаторы "
            f"документа и его взаимодействия ПРОИЗВОДНЫ от (tenant_id, content_hash) "
            f"— второй прогон по неубранной базе повторить посадку не может"
        ) from already
    assert outcome is not None, f"{document.file}: шина не вернула исхода команды"

    interaction_id = document_interaction_of(conn, content_hash)
    assert interaction_id is not None, (
        f"{document.file}: команда прошла, а взаимодействия документа в базе нет. "
        f"Корпус остался бы пуст, а узел, смотрящий только на исход команды, — зелен"
    )
    document_id_ = document_row_id(lane.actor.tenant, content_hash)

    feed_rows = conn.execute(
        "select count(*) from public.history_event"
        " where source_id = %s and tool is not null and undone_by_action_id is null",
        (interaction_id,),
    ).fetchone()
    assert feed_rows is not None and int(feed_rows[0]) == 1, (
        f"{document.file}: строки ленты, написанной ШИНОЙ, нет (tool is not null). "
        f"Без неё обе выборки провенанса не разрешат фрагмент: ?span= отдаст "
        f"null при доехавшей до браузера странице — это и есть D-08-08"
    )

    # --- 3. разбор тем же клиентом воркера ----------------------------------
    try:
        parsed: ParsedDocument = await lane.parser.parse(
            tenant_id=lane.actor.tenant, content_hash=content_hash
        )
    except DocumentParseFailed as refused:
        raise AssertionError(
            f"{document.file}: воркер отказал в разборе ({refused.status}). "
            f"Документ остался бы в корпусе строкой без единой страницы"
        ) from refused

    report = parse_report(
        pages_total=parsed.report.pages_total,
        pages=tuple(ParsedPageFacts(page=page.page, chars=len(page.text)) for page in parsed.pages),
        tables_found=parsed.report.tables_found,
        pipeline_version=parsed.report.pipeline_version,
        approximate_pages=parsed.report.approximate_pages,
        pages_ocr=parsed.report.pages_ocr,
    )
    state = parse_state_of(report)
    assert state != STATE_FAILED, (
        f"{document.file}: разбор дал состояние {state!r} — текста нет ни на одной "
        f"странице. Вопрос по этому документу мерил бы пустой корпус"
    )

    # --- 4. страницы и спаны той же функцией --------------------------------
    async with lane.bus.unit_of_work_for(lane.actor) as uow:
        recorded = await record_parsed_pages(
            uow,
            tenant_id=lane.actor.tenant,
            document_id=document_id_,
            pages=tuple((page.page, page.text) for page in parsed.pages),
            report=report,
            parse_state=state,
        )
    assert recorded is not None, (
        f"{document.file}: запись разбора вернула None — документ уже разобран. "
        f"В свежем корпусе это означает, что посадка идёт вторым заходом"
    )
    assert recorded.pages_written > 0, f"{document.file}: страниц записано ноль"
    assert recorded.spans_written > 0, (
        f"{document.file}: спанов записано ноль при {recorded.pages_written} "
        f"страницах. Документ виден в ленте и НЕ отвечается — ровно та половина "
        f"критерия 1, ради которой заведён отдельный прибор"
    )

    # Ось времени — объявленным шагом ПОСЛЕ продукта (см. _DOCUMENT_OCCURRED_SQL).
    conn.execute(
        _DOCUMENT_OCCURRED_SQL,
        {
            "occurred": reference_now - timedelta(days=document.days_before),
            "interaction_id": interaction_id,
        },
    )

    rows = conn.execute(
        _DOCUMENT_SPANS_SQL,
        {"interaction_id": interaction_id, "chunker_version": ACTIVE_CHUNKER_VERSION},
    ).fetchall()
    assert rows, f"{document.file}: спанов в базе нет, хотя запись сообщила о них"
    return PlantedDocument(
        interaction_id=interaction_id,
        document_id=document_id_,
        content_hash=content_hash,
        parse_state=recorded.parse_state,
        pages_written=recorded.pages_written,
        span_ids=tuple(str(row[0]) for row in rows),
        ords=tuple(int(row[1]) for row in rows),
        pages=tuple(int(row[2]) for row in rows),
        quotes=tuple(str(row[3]) for row in rows),
    )


def document_interaction_of(
    conn: psycopg.Connection[TupleRow], content_hash: str
) -> uuid.UUID | None:
    """Адрес взаимодействия документа — СПРОШЕН У БАЗЫ, а не пересчитан.

    Пересчёт ``document_interaction_id()`` дал бы производный идентификатор, а
    на ветке конфликта приём подменяет его прочитанным из базы (``intake.py``:
    ``_EXISTING_INTERACTION_SQL``). Тот же довод, которым ``attach_document``
    берёт адрес ИЗ ВОЗВРАЩЁННОГО, а не считает его заново.
    """
    row = conn.execute(
        "select interaction_id from app.document where content_hash = %s", (content_hash,)
    ).fetchone()
    return None if row is None else uuid.UUID(str(row[0]))


# ---------------------------------------------------------------------------
# Ручной слой в базе: ЗВОНОК кладётся ПРОДУКТОВОЙ ЦЕПОЧКОЙ (09-15)
# ---------------------------------------------------------------------------

#: Снапшоты событий ARI плана ``09-02``. Форма взята у
#: ``ast_channel_snapshot_to_json`` ЧТЕНИЕМ ИСХОДНИКА Asterisk; живой АТС в
#: контуре не было и по ``CLAUDE.md`` быть не может (``D-09-06``). Граница
#: доезжает до приёмки ДОСЛОВНО и записана в отчёте фазы.
ARI_EVENTS: Final = Path(__file__).resolve().parents[1] / "fixtures" / "ari_events"

#: Событие, с которого сажается звонок эталона. Взято ЦЕЛИКОМ, а не собрано
#: здесь: состав полей — свойство Asterisk, и набранный руками словарь был бы
#: вторым домом этого свойства. Меняются РОВНО четыре значения (ключ разговора,
#: номер второй стороны и два времени), и меняет их :func:`_call_event`.
CALL_BASE_EVENT: Final = "channel_destroyed_answered"

#: Начало настоящего WAV. Литерал тот же, что у ``tests/integration/
#: test_call_recording.RIFF_HEAD``, и повторён здесь по ``D-16``-подобной
#: причине: интеграционная полоса импортирует ``tests.integration``, а полоса
#: эвала — нет, и тянуть сюда её фикстуры ради шестнадцати байт значило бы
#: связать два дерева узлов.
RECORDING_HEAD: Final[bytes] = b"RIFF----WAVEfmt "


@dataclass(frozen=True, slots=True)
class PlantedCall:
    """Что продуктовая цепочка сделала со звонком ручного слоя.

    ``interaction_id`` и ``call_uuid`` назначает ПРОДУКТ (производные ``uuid5``
    от тенанта и ключа разговора), а не запись эталона, — та же граница, что у
    :class:`PlantedSession` и :class:`PlantedDocument`, и по той же причине они
    возвращаются наружу.

    ``ts_from``/``ts_to`` читаются ИЗ БАЗЫ рядом с фрагментами: предмет узлов —
    момент, на который ведёт ссылка В КОРПУСЕ, а не тот, который фикстура
    думала записать.
    """

    call_uuid: uuid.UUID
    interaction_id: uuid.UUID
    client_id: uuid.UUID
    content_hash: str
    state_after_attach: str
    sides: int
    replies_written: int
    span_ids: tuple[str, ...]
    ords: tuple[int, ...]
    quotes: tuple[str, ...]
    ts_from: tuple[float, ...]
    ts_to: tuple[float, ...]

    def index_of(self, needle: str) -> int:
        """Позиция фрагмента, несущего цитату. Резолв по ЦИТАТЕ — правило ``D26``."""
        for index, quote in enumerate(self.quotes):
            if needle in quote:
                return index
        raise AssertionError(
            f"цитаты {needle!r} нет ни в одном из {len(self.quotes)} фрагментов звонка"
        )


def call_event_of(*, call_id: str, counterpart: str, started_at: datetime) -> dict[str, Any]:
    """Событие ARI — ФИКСТУРА ``09-02`` со своими значениями. ОДНА на две полосы.

    Публична потому, что читателей два: ручной слой ASK (:func:`plant_call`) и
    живой ход агента (``tests/eval/live_turn.py::a_call``). Вторая сборка того
    же события рядом разошлась бы с этой на первой правке фикстуры и разошлась
    бы МОЛЧА: приёмник принял бы оба словаря, а полосы мерили бы разное.
    """
    payload = json.loads((ARI_EVENTS / f"{CALL_BASE_EVENT}.json").read_text("utf-8"))
    lasted = datetime.fromisoformat(payload["timestamp"]) - datetime.fromisoformat(
        payload["channel"]["creationtime"]
    )
    payload["timestamp"] = (started_at + lasted).isoformat()
    payload["channel"]["creationtime"] = started_at.isoformat()
    payload["channel"]["id"] = call_id
    payload["channel"]["channelvars"]["CHANNEL(linkedid)"] = call_id
    payload["channel"]["caller"]["number"] = counterpart
    return payload


def _call_event(call: ManualCall, *, reference_now: datetime) -> dict[str, Any]:
    """Событие ARI для звонка ручного слоя — ФИКСТУРА ``09-02`` со своими значениями.

    Меняются ровно четыре значения, и каждое обязано измениться:

    * ключ разговора (``CHANNEL(linkedid)`` и ``channel.id``) — иначе два якоря
      набора были бы ОДНИМ разговором, и второй упёрся бы в уникальный индекс;
    * номер второй стороны — он же строка ``public.identity`` (``D-09-12``);
    * ``creationtime`` и ``timestamp`` — ось времени корпуса синтетическая, и
      звонок, приехавший на годы позже последнего письма, сместил бы ленту
      клиента так, как в жизни не бывает (довод ``_DOCUMENT_OCCURRED_SQL``
      дословно, только здесь он исполняется ДО приёма, а не после: длительность
      звонка приёмник считает САМ из пары времён, и правка задним числом
      разъехалась бы с ``duration_ms``).

    Состав полей при этом НЕ ТРОГАЕТСЯ. Лишнее поле «на всякий случай» сделало
    бы приёмник зелёным на данных, которых АТС не присылает (``D-09-06``).
    """
    return call_event_of(
        call_id=call.call_id,
        counterpart=call.counterpart,
        started_at=reference_now - timedelta(days=call.days_before),
    )


def _recognised(call: ManualCall) -> RecognisedTrack:
    """Дорожка расшифровки из объявленных реплик. ОДНА — потолок продукта.

    Подпись модели — та же, что у полосы ``stt`` и у сквозного узла конвейера:
    четыре части, которые носят колонки ``app.call_transcript``. Выдуманная
    здесь подпись означала бы, что эталон и конвейер говорят о разных моделях.

    Токен у реплики ОДИН и стоит на её начале. Этого хватает тому, что
    проверяется (адрес фрагмента и его момент), и не хватает утверждениям о
    точности выравнивания токенов — их проверяет замер ``09-03``, а не этот
    файл. Форма и довод — ``test_call_pipeline.replies_of`` дословно.
    """
    return RecognisedTrack(
        side=call.side,
        author=call.author,
        model=RecognisedModel(
            model="gigaam-v3-e2e-rnnt",
            model_revision=("cd60b3764a832e8560ae6d3ad0b10adc1a42ffae412b9476f25620aae4f4a508"),
            quantization="fp32",
            package_version="0.12.0",
        ),
        replies=tuple(
            RecognisedReply(
                side=call.side,
                ts_from=reply.ts_from,
                ts_to=reply.ts_to,
                text=reply.text,
                tokens=(RecognisedToken(text=reply.text.split()[0], at=reply.ts_from),),
            )
            for reply in call.replies
        ),
    )


_CALL_SPANS_SQL: Final = (
    "select id, ord, quote, ts_from, ts_to from public.content_span"
    " where source_id = %(interaction_id)s and chunker_version = %(chunker_version)s"
    " order by ord"
)


async def plant_call(
    conn: psycopg.Connection[TupleRow],
    *,
    lane: DocumentLane,
    client_id: uuid.UUID,
    call: ManualCall,
    reference_now: datetime,
) -> PlantedCall:
    """Положить звонок ПРОДУКТОВОЙ ЦЕПОЧКОЙ и вернуть его фрагменты.

    **Четыре шага, и каждый — вызов продукта, а не его повторение.**

    1. **Приём события АТС.** ``record_call_event(...)`` — та же функция, которую
       зовёт цикл ARI. Исход утверждается ПОЛНОСТЬЮ: строка звонка заведена,
       собеседник ОПОЗНАН (``client_id``/``interaction_id`` непусты) и строка
       ленты написана. Неопознанный собеседник — законный исход приёмника
       (``CLIENT-11``) и смертельный для эталона: вопрос ушёл бы пустому корпусу.
    2. **Байты записи — ПОРТОМ ХРАНИЛИЩА**, тем же, каким их кладёт
       ``tests/integration/test_call_recording._stage_bytes``. Звука в них нет и
       не нужно: **распознавания здесь не происходит вовсе** — пути, которым
       запись звонка попадает в хранилище контура, в дереве НЕТ
       (``D-09-17``/``D-09-18``), и реплики приезжают ОБЪЯВЛЕННЫМИ. Байты
       существуют ровно затем, чтобы команда присоединения не отказала «файл не
       найден»: её проверка ``documents.exists`` — настоящая, и обходить её
       было бы обходом продукта.
    3. **``call.attach_recording`` ЧЕРЕЗ ШИНУ.** ``lane.bus.execute(...)`` —
       буквально то, что зовёт ``api/commands.py``. Не ``attach_recording``
       напрямую: команда проверяет право, формат и наличие байтов и пишет строку
       журнала действий, из которой мост «воркер → бэкенд» берёт СТОРОНУ
       дорожки. Обход шины дал бы состояние ``queued`` без журнала — то есть
       обстановку, которой у продукта не бывает.
    4. **Расшифровка и фрагменты ТОЙ ЖЕ функцией.** ``record_transcript(...)`` —
       ровно та, которую зовёт ``adapters/stt_consumer.py::transcribe_one``.
       Полоса НЕ поднимает консюмер: консюмер есть подписка на JetStream, и
       поднимать её здесь значило бы завести брокер ради доставки одного
       сообщения самому себе (довод ``plant_document`` дословно).

    **Исход КАЖДОГО шага утверждается с сообщением.** Молчаливый пропуск любого
    из четырёх даёт зелёную фикстуру над пустотой: звонок без строки ленты, без
    реплик или без спанов выглядит в корпусе одинаково — как отсутствие ответа.

    **Чего этот путь НЕ доказывает, и это названо здесь, а не оставлено
    читателю.** Ни одного байта звука через распознаватель не прошло: качество
    расшифровки меряет полоса ``stt`` воркера, а не эта фикстура. Дорожка ОДНА —
    столько же, сколько доезжает до продукта сегодня (остаток ``D-09-14``).
    """
    event = _call_event(call, reference_now=reference_now)

    # --- 1. приём события АТС ----------------------------------------------
    async with lane.bus.unit_of_work_for(lane.actor) as uow:
        recorded = await record_call_event(uow, tenant_id=lane.actor.tenant, event=event)
    assert recorded is not None, (
        f"{call.call_id}: приёмник не завёл строку звонка — событие сочтено шумным. "
        f"Корпус остался бы пуст, а узел, смотрящий только на отсутствие исключения, "
        f"— зелен"
    )
    assert recorded.call_id == call.call_id, (recorded.call_id, call.call_id)
    assert recorded.client_id is not None and recorded.interaction_id is not None, (
        f"{call.call_id}: собеседник НЕ ОПОЗНАН по номеру {call.counterpart!r}. "
        f"Приёмник ищет лицо ТОЧНЫМ сравнением строк, нормализации номеров в "
        f"продукте нет нигде (D-09-12): номер набора обязан совпасть со строкой "
        f"public.identity побайтово"
    )
    assert uuid.UUID(str(recorded.client_id)) == client_id, (
        f"{call.call_id}: звонок лёг на чужую карточку {recorded.client_id}"
    )
    assert recorded.event_id is not None, (
        f"{call.call_id}: строки ленты у звонка нет — ссылка критерия 3 была бы "
        f"безадресной, а корпус при этом выглядел бы исправным"
    )

    feed_rows = conn.execute(
        "select count(*) from public.history_event where source_id = %s",
        (recorded.interaction_id,),
    ).fetchone()
    assert feed_rows is not None and int(feed_rows[0]) == 1, (
        f"{call.call_id}: строк ленты {feed_rows}, а звонок был один"
    )

    # --- 2. байты — портом хранилища ---------------------------------------
    payload = RECORDING_HEAD + call.call_id.encode("ascii")
    content_hash = hashlib.sha256(payload).hexdigest()
    with lane.store.staging() as staged:
        staged.write_bytes(payload)
        lane.store.put(lane.actor.tenant, staged, content_hash)
    assert lane.store.exists(lane.actor.tenant, content_hash), (
        f"{call.call_id}: байты не легли в хранилище под {content_hash[:12]}. "
        f"Команда call.attach_recording отказала бы «файл не найден»"
    )

    # --- 3. call.attach_recording через ШИНУ --------------------------------
    outcome = await lane.bus.execute(
        AttachCallRecording.model_validate(
            {
                "call_uuid": recorded.call_row_id,
                # Форма `tracks` (план 12.1-13): одна дорожка — плечо ручной записи.
                "tracks": [
                    {
                        "content_hash": content_hash,
                        "filename": call.recording_filename,
                        "recording_format": "wav16",
                        "side": call.side,
                    }
                ],
            }
        ),
        lane.actor,
        idempotency_key=str(uuid.uuid4()),
    )
    assert outcome is not None and outcome.outcome == "ok", (
        f"{call.call_id}: шина отказала в присоединении записи: {outcome}"
    )
    state = conn.execute(
        "select transcript_state from app.call where id = %s", (recorded.call_row_id,)
    ).fetchone()
    assert state is not None and str(state[0]) == STATE_AFTER_ATTACH, (
        f"{call.call_id}: состояние строки звонка {state} вместо {STATE_AFTER_ATTACH!r} — "
        f"конвейер расшифровки такой звонок не взял бы"
    )

    # --- 4. расшифровка и фрагменты ТОЙ ЖЕ функцией -------------------------
    async with lane.bus.unit_of_work_for(lane.actor) as uow:
        written = await record_transcript(
            uow,
            tenant_id=uuid.UUID(str(lane.actor.tenant)),
            call_uuid=recorded.call_row_id,
            tracks=(_recognised(call),),
            transcript_state=TRANSCRIPT_STATE_DONE,
        )
    assert written.replies_written == len(call.replies), (
        f"{call.call_id}: реплик записано {written.replies_written} из "
        f"{len(call.replies)} объявленных"
    )
    assert written.spans_written > 0, (
        f"{call.call_id}: фрагментов записано ноль при {written.replies_written} "
        f"репликах. Звонок виден в ленте и НЕ отвечается — ровно та половина "
        f"критерия 2, ради которой заведён отдельный прибор"
    )
    assert written.sides == 1, (
        f"{call.call_id}: сторон {written.sides}. Одно присоединение = одна дорожка "
        f"(остаток D-09-14); двусторонняя расшифровка здесь означала бы обстановку, "
        f"которой у продукта сегодня не бывает"
    )

    rows = conn.execute(
        _CALL_SPANS_SQL,
        {
            "interaction_id": recorded.interaction_id,
            "chunker_version": ACTIVE_CHUNKER_VERSION,
        },
    ).fetchall()
    assert rows, f"{call.call_id}: спанов в базе нет, хотя запись сообщила о них"
    return PlantedCall(
        call_uuid=recorded.call_row_id,
        interaction_id=recorded.interaction_id,
        client_id=client_id,
        content_hash=content_hash,
        state_after_attach=str(state[0]),
        sides=written.sides,
        replies_written=written.replies_written,
        span_ids=tuple(str(row[0]) for row in rows),
        ords=tuple(int(row[1]) for row in rows),
        quotes=tuple(str(row[2]) for row in rows),
        ts_from=tuple(float(row[3]) for row in rows),
        ts_to=tuple(float(row[4]) for row in rows),
    )


@dataclass(frozen=True, slots=True)
class ManualCorpus:
    """Карточка ручного слоя и то, что продуктовая цепочка на неё положила."""

    client_id: uuid.UUID
    sessions: Mapping[str, PlantedSession]

    #: Случай → посаженный ДОКУМЕНТ. Ключом стоит идентификатор СЛУЧАЯ, как у
    #: сессий, но значения повторяются: несколько случаев законно спрашивают
    #: один договор, и это не дубль, а продуктовый факт — те же байты суть тот
    #: же документ (`ON CONFLICT (tenant_id, content_hash)`).
    documents: Mapping[str, PlantedDocument] = field(default_factory=dict)

    #: Карточка, на которой лежат ДОКУМЕНТЫ. **Своя, а не общая с письмами и
    #: сессиями, и это тот же довод, которым весь ручной слой отделён от
    #: якорных клиентов** — дословно: «инъекции и мессенджерные реплики не
    #: должны попадать в окна машинных якорей, иначе прогон эталона мерил бы уже
    #: другой корпус, и распределения перестали бы сравниваться с прогонами до и
    #: после». Документ — третий носитель, и правило к нему применяется так же.
    #:
    #: **ИЗМЕРЕНО, а не предположено (2026-09-14).** Первая редакция сажала
    #: договоры на общую карточку, и полный `bin/corecrm-eval` покраснел на
    #: ЧУЖОМ узле — `test_messenger.py::test_a_messenger_question_is_answered_with_a_reference`
    #: (`M-MSG-PAIR-0006`): в окне мессенджерного вопроса оказались фрагменты
    #: календарного плана договора («…Гарантийное сопровождение, первый год
    #: 95 000,00 8 Обучение персонала заказчика 60 000,00»), и нужная реплика
    #: из top-k вытеснилась. Три договора на карточке из двух сессий — это
    #: смена корпуса, а не добавление случая.
    document_client_id: uuid.UUID | None = None

    #: Случай → посаженный ЗВОНОК. Ключом идентификатор СЛУЧАЯ, как у сессий и
    #: документов; значения повторяются — несколько вопросов законно
    #: спрашивают ОДИН разговор, и это не дубль, а продуктовый факт: ключ
    #: разговора уникален на тенанта (``call_tenant_call_id_uq``).
    calls: Mapping[str, PlantedCall] = field(default_factory=dict)

    #: Карточка, на которой лежат ЗВОНКИ. **Своя, и довод сильнее, чем у
    #: документов.** У документной карточки довод был измеренный — чужие
    #: фрагменты вытесняли нужную реплику из top-k. Здесь к нему прибавляется
    #: ВТОРОЙ, несущий для критерия 3: вопрос обязан отвечаться ТОЛЬКО из
    #: телефонии, и доказывается это прогоном ТОГО ЖЕ вопроса на карточке БЕЗ
    #: звонка. Карточка, где рядом со звонком лежат письма и сессии, такого
    #: прогона не допускает вовсе.
    call_client_id: uuid.UUID | None = None


#: Уборка ручного слоя. Порядок обратен порядку внешних ключей, и каждая строка
#: названа: провенанс ссылается на сессию, фрагменты и лента — на карточку,
#: событие очереди — на клиента в полезной нагрузке.
#:
#: ``public.history_event`` удаляется при ПОГАШЕННОМ триггере: лента append-only,
#: и отказ в удалении адресован в том числе владельцу. Тот же приём и тот же
#: довод, что у ``tests/integration/test_messenger_ingest.py``.
_WIPE_MANUAL: Final = (
    "delete from app.messenger_message where interaction_id in"
    " (select id from public.interaction where client_id = %(client_id)s)",
    # Документ снимается ПЕРЕД взаимодействием, и это не аккуратность, а внешний
    # ключ: `document_interaction_same_tenant_fk` объявлен БЕЗ `on delete`
    # (ревизия 0028), то есть первый же посаженный документ сделал бы удаление
    # взаимодействия нарушением ограничения. Страницы уезжают сами —
    # `document_page_document_same_tenant_fk` каскадный.
    #
    # Цена пропуска этой строки названа числом, а не опасением: идентификаторы
    # документа и его взаимодействия ПРОИЗВОДНЫ от (tenant_id, content_hash)
    # (`intake.document_id`/`document_interaction_id`), поэтому неубранная строка
    # даёт `AlreadyAttached` на ВТОРОМ прогоне полосы — то есть уборка, забытая
    # один раз, ломает не тот прогон, в котором забыли.
    "delete from app.document where client_id = %(client_id)s",
    # Звонок снимается ПЕРЕД взаимодействием по той же причине, что документ:
    # `call_interaction_same_tenant_fk` (ревизия 0031) объявлен БЕЗ `on delete`.
    # Версия расшифровки и реплики уезжают сами — их внешние ключи каскадные
    # (`on delete cascade` у `call_transcript` и `call_reply`), и это записано
    # ревизией как решение, а не как удобство.
    #
    # Цена пропуска этой строки названа числом, а не опасением: идентификатор
    # строки звонка ПРОИЗВОДЕН от (tenant_id, call_id) (`ingest.call_row_id`),
    # поэтому неубранная строка даёт `CallAlreadyRecorded` на ВТОРОМ прогоне
    # полосы — то есть уборка, забытая один раз, ломает не тот прогон, в
    # котором забыли.
    "delete from app.call where client_id = %(client_id)s",
    "delete from public.content_span where subject_id = %(client_id)s",
    "delete from public.history_event where client_id = %(client_id)s",
    "delete from app.outbox where payload->>'client_id' = %(client_id_text)s",
    "delete from public.interaction where client_id = %(client_id)s",
    "delete from public.identity where contact_id in"
    " (select id from public.contact where client_id = %(client_id)s)",
    "delete from public.contact where client_id = %(client_id)s",
    "delete from public.client where id = %(client_id)s",
)


def wipe_manual_corpus(conn: psycopg.Connection[TupleRow], *, client_id: uuid.UUID) -> None:
    """Убрать за ручным слоем. Безусловно и в ``finally`` — урок ``07-01``."""
    conn.execute("alter table public.history_event disable trigger user")
    try:
        for statement in _WIPE_MANUAL:
            conn.execute(
                statement,
                {"client_id": client_id, "client_id_text": str(client_id)},
            )
    finally:
        conn.execute("alter table public.history_event enable trigger user")


#: Права актора посадки — РОВНО те, что нужны команде, и ни одним больше.
#: ``document.attach`` объявляет ``capability = "document:create"``; лишнее право
#: в фикстуре сделало бы зелёным узел, который на поставке упёрся бы в отказ.
_PLANT_CAPABILITIES: Final = frozenset({"document:create"})


def plant_documents_of(
    conn: psycopg.Connection[TupleRow],
    *,
    contour: Contour,
    client_id: uuid.UUID,
    documents: Mapping[str, ManualDocument],
) -> dict[str, PlantedDocument]:
    """Посадить все документы ручного слоя одним заходом в событийный цикл.

    Открывает ПРОДУКТОВЫЕ объекты — ``Database``, ``CommandBus``,
    ``FileDocumentStore``, ``DocumentWorkerClient`` — и закрывает их в
    ``finally``. Второго набора объектов рядом нет: все четыре создаются теми же
    конструкторами, какими их создаёт поставка, и настройку читают из окружения.

    **Импорты адаптеров стоят ВНУТРИ функции, и это не лень.** ``corecrm.adapters``
    тянет за собой пул соединений и настройки процесса; на импорте модуля полосы
    это означало бы, что узел БЕЗ базы платит за неё подъёмом пула. Тот же приём
    и тот же довод, что у ``tests/eval/test_agent_injection.py``, где
    ``loop_module`` импортируется в теле узла.
    """
    from corecrm.adapters.db.uow import Database
    from corecrm.adapters.document_worker import DocumentWorkerClient
    from corecrm.adapters.file_store import FileDocumentStore
    from corecrm.domain.ids import TenantId, UserId

    row = conn.execute(
        "select id from app.app_user where tenant_id = %s order by id limit 1",
        (contour.dataset.tenant.id,),
    ).fetchone()
    assert row is not None, "в контуре нет ни одного пользователя — некому приложить файл"

    # human, а не user: словарь акторов закрыт CHECK'ом
    # action_log_actor_kind_check (human/agent/system), и
    # user — это имя РОЛИ БД, а не вид актора. Замечено прогоном: вставка в
    # журнал действий отказала раньше, чем команда что-либо записала.
    actor = Actor(
        kind="human",
        id=UserId(uuid.UUID(str(row[0]))),
        tenant=TenantId(uuid.UUID(str(contour.dataset.tenant.id))),
        capabilities=_PLANT_CAPABILITIES,
    )

    async def run() -> dict[str, PlantedDocument]:
        database = Database(min_size=1, max_size=2)
        await database.open()
        parser = DocumentWorkerClient()
        try:
            lane = DocumentLane(
                bus=CommandBus(database, documents=FileDocumentStore()),
                actor=actor,
                store=FileDocumentStore(),
                parser=parser,
            )
            # Ключ — ФАЙЛ: те же байты суть тот же документ (`ON CONFLICT
            # (tenant_id, content_hash)`), и вторая посадка того же файла
            # законно отказала бы `AlreadyAttached`.
            by_file: dict[str, PlantedDocument] = {}
            planted: dict[str, PlantedDocument] = {}
            for case_id, document in documents.items():
                if document.file not in by_file:
                    by_file[document.file] = await plant_document(
                        conn,
                        lane=lane,
                        client_id=client_id,
                        document=document,
                        reference_now=contour.dataset.reference_now,
                    )
                planted[case_id] = by_file[document.file]
            return planted
        finally:
            await parser.aclose()
            await database.close()

    # `loop_factory` — НЕ украшение и не переносимость «на всякий случай».
    # ЗАМЕРЕНО 2026-09-14: `asyncio.run(...)` на Windows берёт
    # `ProactorEventLoop`, а psycopg 3 отказывается на нём работать словами
    # «Psycopg cannot use the 'ProactorEventLoop' to run in async mode» — пул
    # молча ретраит и падает `PoolTimeout` через 10 с, то есть отказ приходит
    # под видом «база не отвечает».
    #
    # Почему этого не видел `plant_message`: он зовёт `asyncio.run` над
    # `record_message`, а соединение под ним СИНХРОННОЕ (мост
    # :class:`_SyncUnitOfWork`). Асинхронного psycopg в почтовой посадке нет
    # вовсе — поэтому цикл ей безразличен. Документная посадка первой в этой
    # полосе открывает настоящий пул, и разница вылезает здесь.
    #
    # Узлы `pytest-asyncio` этого тоже не видят: плагин ставит Selector-цикл
    # сам. Собственный `asyncio.run` его не наследует.
    return asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)


#: Права актора посадки ЗВОНКА — РОВНО те, что нужны команде, и ни одним больше.
#: ``call.attach_recording`` объявляет ``capability = "call:update"``; ни
#: ``document:create``, ни любое другое право сюда не примешивается: лишнее
#: право в фикстуре сделало бы зелёным узел, который на поставке упёрся бы в
#: отказ.
_CALL_PLANT_CAPABILITIES: Final = frozenset({"call:update"})


def plant_calls_of(
    conn: psycopg.Connection[TupleRow],
    *,
    contour: Contour,
    client_id: uuid.UUID,
    calls: Mapping[str, ManualCall],
) -> dict[str, PlantedCall]:
    """Посадить все звонки ручного слоя одним заходом в событийный цикл.

    Форма списана с :func:`plant_documents_of` дословно, вместе с
    ``loop_factory`` и его замеренным доводом, — и это не копирование ради
    симметрии: у обеих посадок одна причина открывать настоящий пул (шина
    продукта асинхронна) и одна и та же ловушка ``ProactorEventLoop`` на
    Windows. Отличий ровно два, и оба названы: право актора (``call:update``
    против ``document:create``) и ключ — ``call_id`` вместо имени файла.

    Клиента воркера здесь НЕТ, и это не пропуск: у документа третьим шагом
    стоит разбор, который делает воркер, а у звонка распознавания не
    происходит вовсе (``D-09-17``/``D-09-18`` — байты в контур положить нечем).
    """
    from corecrm.adapters.db.uow import Database
    from corecrm.adapters.file_store import FileDocumentStore
    from corecrm.domain.ids import TenantId, UserId

    row = conn.execute(
        "select id from app.app_user where tenant_id = %s order by id limit 1",
        (contour.dataset.tenant.id,),
    ).fetchone()
    assert row is not None, "в контуре нет ни одного пользователя — некому присоединить запись"

    actor = Actor(
        kind="human",
        id=UserId(uuid.UUID(str(row[0]))),
        tenant=TenantId(uuid.UUID(str(contour.dataset.tenant.id))),
        capabilities=_CALL_PLANT_CAPABILITIES,
    )

    async def run() -> dict[str, PlantedCall]:
        database = Database(min_size=1, max_size=2)
        await database.open()
        try:
            lane = DocumentLane(
                bus=CommandBus(database, documents=FileDocumentStore()),
                actor=actor,
                store=FileDocumentStore(),
                # Разбора у звонка нет: распознавание живёт в воркере и в этой
                # посадке не участвует. `None` здесь честнее двойника — двойник
                # означал бы, что шаг есть и он подменён.
                parser=None,
            )
            by_call: dict[str, PlantedCall] = {}
            planted: dict[str, PlantedCall] = {}
            for case_id, call in calls.items():
                if call.call_id not in by_call:
                    by_call[call.call_id] = await plant_call(
                        conn,
                        lane=lane,
                        client_id=client_id,
                        call=call,
                        reference_now=contour.dataset.reference_now,
                    )
                planted[case_id] = by_call[call.call_id]
            return planted
        finally:
            await database.close()

    return asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)


@pytest.fixture(scope="session")
def manual_corpus(contour: Contour, owner: psycopg.Connection[TupleRow]) -> Iterator[ManualCorpus]:
    """Карточка ручного слоя: свои письма и свои сессии, которых в сиде нет.

    Отдельный клиент, а не подсадка к якорному: инъекции и мессенджерные реплики
    не должны попадать в окна машинных якорей — иначе прогон эталона мерил бы
    уже другой корпус, и распределения перестали бы сравниваться с прогонами до
    и после.

    **Оба вида источников кладутся ОДНОЙ фикстурой, и это тот же довод, что у
    одного загрузчика.** Вторая фикстура рядом означала бы второй порядок
    посадки и вторую уборку; разошлись бы они молча — ровно тем способом, каким
    в фазе 6 разошлись два списка одного факта.
    """
    row = owner.execute(
        "select id from app.app_user where tenant_id = %s order by id limit 1",
        (contour.dataset.tenant.id,),
    ).fetchone()
    assert row is not None, "в контуре нет ни одного пользователя"

    tenant_id = contour.dataset.tenant.id
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, "Ручной слой эталона", "Ручной слой", row[0]),
    )
    # Вторая карточка — под документы. Довод и замер — у поля
    # `ManualCorpus.document_client_id`.
    document_client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (document_client_id, tenant_id, "Ручной слой — документы", "Документы", row[0]),
    )
    # Третья карточка — под ЗВОНКИ. Довод и замер — у поля
    # `ManualCorpus.call_client_id`: без отдельной карточки утверждение
    # «отвечается ТОЛЬКО из телефонии» нечем проверить прогоном.
    call_client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (call_client_id, tenant_id, "Ручной слой — звонки", "Звонки", row[0]),
    )
    planted: dict[str, PlantedSession] = {}
    try:
        for case in contour.manual:
            letter = MANUAL_LETTERS.get(case.id)
            if letter is not None:
                plant_letter(
                    owner,
                    tenant_id=tenant_id,
                    client_id=client_id,
                    source_id=uuid.UUID(case.expected_sources[0].source_id),
                    letter=letter,
                    reference_now=contour.dataset.reference_now,
                )
            distractor = MANUAL_DISTRACTOR_LETTERS.get(case.id)
            if distractor is not None:
                # Дистрактор кладётся ТЕМ ЖЕ механизмом, что источник: он обязан
                # быть в корпусе по-настоящему, иначе «похож и неверен»
                # проверялось бы на факте, которого модель не видела.
                plant_letter(
                    owner,
                    tenant_id=tenant_id,
                    client_id=client_id,
                    source_id=uuid.UUID(case.distractors[0].source_id),
                    letter=distractor,
                    reference_now=contour.dataset.reference_now,
                )
            session = MANUAL_SESSIONS.get(case.id)
            if session is not None:
                contact_id = uuid.uuid4()
                owner.execute(
                    "insert into public.contact (id, tenant_id, client_id, full_name)"
                    " values (%s, %s, %s, %s)",
                    (contact_id, tenant_id, client_id, session.sender_display),
                )
                planted[case.id] = plant_message(
                    owner,
                    tenant_id=tenant_id,
                    client_id=client_id,
                    contact_id=contact_id,
                    session=session,
                    reference_now=contour.dataset.reference_now,
                )

        # Документы сажаются ПОСЛЕ писем и сессий и ОДНИМ заходом в событийный
        # цикл: шина, хранилище и клиент воркера — асинхронные объекты продукта,
        # и открывать пул на каждый документ значило бы платить подъёмом
        # соединений за форму фикстуры.
        #
        # Ключ посадки — ФАЙЛ, а не случай: несколько случаев законно
        # спрашивают один договор (сумма, срок, стороны и таблица живут на одной
        # странице), а те же байты суть тот же документ по построению продукта.
        # Вторая посадка тех же байтов дала бы `AlreadyAttached` — то есть
        # фикстура, сажающая по случаю, краснела бы на СВОЁМ дубле и читалась бы
        # как дефект приёма.
        documents: dict[str, PlantedDocument] = {}
        if MANUAL_DOCUMENTS:
            documents = plant_documents_of(
                owner,
                contour=contour,
                client_id=document_client_id,
                documents=MANUAL_DOCUMENTS,
            )

        # ЗВОНКИ сажаются последними и на СВОЮ карточку. Лицо и его телефонная
        # идентичность заводятся ЗДЕСЬ и обязаны быть: приёмник события АТС
        # ищет клиента по номеру ТОЧНЫМ сравнением строк (`D-09-12`), и без
        # строки `public.identity` звонок лёг бы с пустым `client_id` — то
        # есть в карточке его бы НЕ БЫЛО, а в ответе ASK не было бы его
        # фрагментов. Признака сбоя при этом нет ни одного: строка в базе
        # лежит, отказов нет, лента выглядит исправной, просто беднее. Исход
        # утверждается внутри `plant_call`.
        calls: dict[str, PlantedCall] = {}
        if MANUAL_CALLS:
            for call in {source.counterpart: source for source in MANUAL_CALLS.values()}.values():
                contact_id = uuid.uuid4()
                owner.execute(
                    "insert into public.contact (id, tenant_id, client_id, full_name)"
                    " values (%s, %s, %s, %s)",
                    (contact_id, tenant_id, call_client_id, call.author),
                )
                owner.execute(
                    "insert into public.identity (id, tenant_id, contact_id, kind, value)"
                    " values (%s, %s, %s, 'phone', %s)",
                    (uuid.uuid4(), tenant_id, contact_id, call.counterpart),
                )
            calls = plant_calls_of(
                owner,
                contour=contour,
                client_id=call_client_id,
                calls=MANUAL_CALLS,
            )

        yield ManualCorpus(
            client_id=client_id,
            sessions=planted,
            documents=documents,
            document_client_id=document_client_id,
            calls=calls,
            call_client_id=call_client_id,
        )
    finally:
        # Уборка ВСЕХ ТРЁХ карточек и в `finally` — урок `07-01`. Порядок между
        # ними безразличен: карточки не ссылаются друг на друга.
        wipe_manual_corpus(owner, client_id=client_id)
        wipe_manual_corpus(owner, client_id=document_client_id)
        wipe_manual_corpus(owner, client_id=call_client_id)


@pytest.fixture(scope="session")
def manual_client(manual_corpus: ManualCorpus) -> uuid.UUID:
    """Карточка ручного слоя одним значением — имя с плана ``02-18``."""
    return manual_corpus.client_id


def transcript(records: Sequence[Answered]) -> str:
    """Построчный протокол: без него распределение — число без истории."""
    lines = []
    for row in sorted(records, key=lambda item: item.case.id):
        marks = []
        if row.refused:
            marks.append("ОТКАЗ")
        if row.grounding.format_break:
            marks.append("СРЫВ-ФОРМАТА")
        if row.grounding.distractor_refs:
            marks.append("ДИСТРАКТОР")
        if row.grounding.invented_markers:
            marks.append(f"ВЫДУМАННЫЙ {sorted(row.grounding.invented_markers)}")
        if row.correct is False:
            marks.append("НЕВЕРНО")
        if row.correct is True:
            marks.append("верно")
        if row.cited_expected:
            marks.append("ожидаемый-процитирован")
        lines.append(
            f"{row.case.id} [{row.case.kind}] {row.seconds:.1f}s "
            f"утв={row.grounding.statements} неподтв={row.grounding.unsupported} "
            f"cov={row.grounding.citation_coverage:.2f} блоков={row.blocks} "
            f"{' '.join(marks)}"
        )
        lines.append(f"    Q: {row.case.question}")
        lines.append(f"    A: {json.dumps(row.text, ensure_ascii=False)}")
        for why in row.distractor_reasons:
            lines.append(f"    ПОЧЕМУ ДИСТРАКТОР: {why}")
    return "\n".join(lines)
