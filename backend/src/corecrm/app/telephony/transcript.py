"""Версия расшифровки, лента реплик и фрагменты с адресом — одной транзакцией.

Модуль превращает распознанные дорожки в ТЕКСТ ИСТОРИИ С АДРЕСОМ: строку
версии, ленту реплик двух плеч и фрагменты ``public.content_span``, по которым
отвечает ASK.

ВЕРСИЯ, А НЕ РАСШИФРОВКА — И ОТСЮДА СЛЕДУЕТ ВСЁ ОСТАЛЬНОЕ
----------------------------------------------------------

Перепрогон кладёт НОВУЮ строку ``app.call_transcript`` и новые спаны со сдвигом
``ord``; прежние не удаляются и не правятся. Причина названа блокирующей
задачей А: выданная наружу ссылка на фрагмент обязана продолжать резолвиться,
а :func:`~corecrm.domain.spans.span_id` заморожен на ``(source_id, ord,
chunker_version)``.

Признак «эта версия текущая» живёт на СТРОКЕ ВЕРСИИ, а не на спане, и это
решение, а не деталь: ``grant update`` на ``public.content_span`` роли
приложения не выдан вовсе (ревизия ``0003``, и ни одна из ``0004``–``0032`` его
не добавляет). Отличить спаны текущей версии от прежних корпусный запрос
обязан СОЕДИНЕНИЕМ по диапазону ``ord_from``/``ord_to`` — колонки заведены
ревизией ``0031`` ровно под это и снабжены комментарием, чтобы их не снесли как
уборку.

ПОРЯДОК ПИСЬМА ЗАДАН, И ПЕРЕСТАВИТЬ ЕГО НЕЛЬЗЯ
-----------------------------------------------

1. **Заявка состояния** (:data:`_CLAIM_SQL`) — первой. Она берёт строчную
   блокировку на ``app.call`` и одновременно отвечает на ДВА вопроса: «а есть
   ли звонок» и «а не удалена ли его запись по сроку хранения». Поставь её
   последней — и реплики со спанами были бы уже записаны к моменту, когда
   выяснится, что писать их не следовало; для второго вопроса цена этой ошибки
   названа законом, а не вкусом (152-ФЗ, ст. 13.11 КоАП в редакции с
   30.05.2025). Форма и довод — ``documents/intake.py::_CLAIM_PARSE_SQL``
   дословно.
2. **Признак текущей снимается с прежних версий** — ДО вставки новой, иначе
   между двумя записями существует момент, когда текущих две.
3. **Строка версии вставляется С УЖЕ ИЗВЕСТНЫМ диапазоном.** Нарезка чистая и
   случается раньше всякой записи, поэтому ``ord_from``/``ord_to`` известны до
   вставки. Выданный ревизией ``0031`` ``grant update (ord_from, ord_to)``
   остаётся НЕИСПОЛЬЗОВАННЫМ намеренно: строки версии с неизвестным диапазоном
   не существует ни одного мгновения, и это свойство сильнее права дописать.
4. **Реплики, затем спаны.**

ПЕРЕБИВАНИЕ НЕ ЛЕЧИТСЯ, И ЭТО ЗАКРЫТЫЙ ВОПРОС
----------------------------------------------

Реплики двух дорожек сводятся в одну ленту по возрастанию ``ts_from``.
Пересечение сегментов ОСТАВЛЯЕТСЯ КАК ЕСТЬ. **Продукт не знает, кто кого
перебил, и не собирается знать:** две реплики с близкими таймкодами — это
наблюдение, а любое их слияние или переупорядочивание было бы ДОГАДКОЙ о
разговоре. Открытый вопрос исследования фазы («что делать с перекрытием плеч»)
закрывается именно так, и закрытие названо здесь, а не оставлено читателю.

ПОМЕТКИ ДОСТОВЕРНОСТИ ЗДЕСЬ НЕТ, И ЭТО ИЗМЕРЕНО
-----------------------------------------------

Требование «ненадёжный фрагмент помечается» снято владельцем 2026-09-20 по ДВУМ
замерам: разделимость 0.5018 (``logprob``), 0.5861 и 0.5495 (признаки ``A8``)
при требовании 0.90. Ни одного поля и ни одной колонки этот писатель на такую
пометку не тратит; гейт ``tests/boundary/
test_transcript_has_no_reliability_mark.py`` краснеет на попытку вернуть её.
Осиротевшие колонки ревизии ``0031`` сняты ревизией ``0033``.

СКЛЕЙКА — ПРОСТРАНСТВО КООРДИНАТ, А НЕ ВТОРОЙ ДОМ ТЕКСТА
--------------------------------------------------------

Дословный довод ``PAGE_SEPARATOR`` документа: склеенное тело НИКУДА НЕ
ПИШЕТСЯ. Оно существует ровно затем, чтобы у реплики была координата
``char_from``, по которой ставится подсветка цитаты. Записать склейку ещё и в
``interaction.body`` значило бы завести второй дом одного текста — и первым же
перепрогоном они разошлись бы.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, LiteralString, NoReturn

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, chunk_call_reply
from corecrm.app.commands.base import CommandRejected
from corecrm.app.ports import UnitOfWork
from corecrm.app.telephony import TRANSCRIPT_STATES
from corecrm.app.telephony.recording import STATE_AFTER_DELETION
from corecrm.domain.spans import span_id

__all__ = [
    "CALL_SOURCE_KIND",
    "MAX_TRACKS",
    "REPLY_SEPARATOR",
    "TRANSCRIPT_STATE_DONE",
    "CallNotFound",
    "EmptyTranscriptIsNotDone",
    "PlacedReply",
    "RecognisedModel",
    "RecognisedReply",
    "RecognisedToken",
    "RecognisedTrack",
    "RecordingAlreadyErased",
    "TooManyTracks",
    "TracksDisagreeOnModel",
    "TranscriptRecorded",
    "TranscriptRefused",
    "UnknownTranscriptState",
    "place_replies",
    "record_transcript",
]

#: Разделитель реплик в склейке. **Пустая строка, а не один перевод**, и довод
#: дословно тот же, что у ``documents.intake.PAGE_SEPARATOR``:
#: :func:`~corecrm.app.chunking._paragraph_bounds` режет по пустой строке, и
#: разделитель обязан быть границей абзаца — иначе конец одной реплики и начало
#: следующей слиплись бы в ОДИН фрагмент при любой будущей нарезке склейки
#: целиком, то есть цитата состояла бы из слов двух человек.
REPLY_SEPARATOR: Final = "\n\n"

#: Вид источника фрагмента звонка. Совпадает с ключом канала в реестре
#: (``app.messenger.channels``), и совпадение это проверяет гейт
#: ``tests/boundary/test_span_source_kind.py`` разбором ЛИТЕРАЛА во вставке
#: ниже. Значение здесь объявлено для читателя; в SQL оно стоит литералом,
#: потому что канал у звонка ОДИН — параметр был бы параметром с единственным
#: значением (дословный довод почтовой вставки).
CALL_SOURCE_KIND: Final = "call"

#: Состояние, которое ОБЕЩАЕТ наличие текста. Единственное из семи, у которого
#: есть инвариант, и потому единственное, названное здесь константой.
TRANSCRIPT_STATE_DONE: Final = "done"

#: Дорожек у разговора не больше двух. Число не выбрано, а вытекает из
#: ``sides smallint check (sides in (1, 2))`` ревизии ``0031`` и из физики
#: раздельной записи ``MixMonitor r()/t()``: плеч у разговора два, третьей
#: дорожки взять неоткуда. Отказ громкий, потому что тихий записал бы версию,
#: которую CHECK отвергнет уже после реплик.
MAX_TRACKS: Final = 2


class TranscriptRefused(CommandRejected):
    """Расшифровка не записана, и причина названа. Общий предок четырёх исходов.

    Подтип :class:`~corecrm.app.commands.base.CommandRejected`: для поверхности
    это отказ ДО всякой записи, и различать его от ошибки запроса обязана она.
    Иерархия ровно та же, что у ``ParseRefused`` документов.
    """


class CallNotFound(TranscriptRefused):
    """Строки звонка нет — версии, висящей в воздухе, не будет.

    Отвечает заявка (``update … returning``), а не отдельный ``select``:
    проверка «а есть ли строка» и следом запись — это гонка, которую проходят
    обе доставки. Ноль строк в ответе заявки означает ЛИБО отсутствие звонка,
    ЛИБО его принадлежность другому тенанту (RLS отфильтровала); оба исхода для
    вызывающего одинаковы, и различать их значило бы выдать факт существования
    чужой строки.

    **Третий исход нулевой заявки отсюда ВЫНЕСЕН** и носит своё имя:
    :class:`RecordingAlreadyErased`. Он не про видимость строки, а про закон,
    и администратору говорит другое.
    """


class EmptyTranscriptIsNotDone(TranscriptRefused):
    """``done`` обещает текст, а текста нет.

    Запись без распознанной речи обязана приходить в ``failed`` («речь не
    распознана»), а не в ``done`` с пустым списком реплик. Цена ошибки видна на
    экране: раскрытие под ``done`` открывается пустым, и человек читает это как
    «они молчали 14 минут». Гейт состояния раскрытия дыру НЕ ловит — кнопка при
    ``done`` есть по построению.
    """


class TracksDisagreeOnModel(TranscriptRefused):
    """Дорожки распознаны разными подписями — одна строка версии соврала бы.

    Строка ``app.call_transcript`` несёт ОДНУ подпись на четыре колонки, и она
    едет на экран как ответ на вопрос «чем сделано». Две дорожки, распознанные
    разными ревизиями весов, дали бы строку, утверждающую про половину реплик
    неправду.
    """


class TooManyTracks(TranscriptRefused):
    """Дорожек больше двух — плеч у разговора столько не бывает."""


class RecordingAlreadyErased(TranscriptRefused):
    """Запись стёрта по сроку хранения — текст разговора обязан остаться стёртым.

    Сметание по 152-ФЗ закоммитилось, ПОКА шёл воркер: между заявкой консюмера и
    этой записью стоит обращение к расшифровщику длиной до сорока минут
    (``TranscribeDeps``), а выборка сметания берёт звонок в любом состоянии,
    кроме ``recording_deleted``. Записать версию сейчас значило бы вернуть
    удалённые по закону персональные данные В ИНДЕКС: реплики несут слова
    разговора, спаны попадают в корпус ASK, а ``transcript_state`` при этом
    сказал бы «расшифрован».

    **Отдельный класс, а не :class:`CallNotFound`, и это не аккуратность.**
    «Звонка нет» и «запись стёрта по закону» — разные события эксплуатации:
    первое отправляет администратора искать приёмник событий АТС, второе не
    требует от него ничего вовсе. Слитые в один отказ, они дали бы неверное
    указание в тот единственный раз, когда отказ читают.

    Терминален: повторить его бессмысленно — удаление необратимо, и та же
    доставка даст тот же исход. Объявлять терминальность вторым местом не
    нужно, она следует из наследования (``stt_consumer``: ``except
    TranscriptRefused`` подтверждает сообщение и пишет причину).
    """


class UnknownTranscriptState(TranscriptRefused):
    """Состояние вне закрытого перечня из семи.

    Дом набора один (:data:`~corecrm.app.telephony.TRANSCRIPT_STATES`), и CHECK
    ревизии ``0031`` отверг бы значение всё равно. Отказ здесь стоит затем,
    чтобы отвергнуть его ДО записи реплик: ``CheckViolation`` на последней
    вставке откатил бы транзакцию, назвав колонку, а не причину.
    """


@dataclass(frozen=True, slots=True)
class RecognisedToken:
    """Один токен реплики и его АБСОЛЮТНЫЙ адрес в записи.

    Зеркало ``corecrm_worker.stt.Token``. Копия, а не импорт: колесо воркера в
    окружение бэкенда не ставится (``D-16``), и свести два объявления нечем.
    Имя поля :attr:`at` и единица — секунды с дробной частью — повторены
    дословно затем, чтобы перенос через границу процессов был переименованием
    нуля полей.
    """

    #: Текст токена как его эмитировал декодер: подслово, а не слово.
    text: str

    #: Секунды ОТ НАЧАЛА ЗАПИСИ. **НЕ миллисекунды и НЕ от начала реплики.**
    at: float


@dataclass(frozen=True, slots=True)
class RecognisedReply:
    """Одна распознанная реплика: сторона, границы сегмента, текст и токены."""

    side: str
    ts_from: float
    ts_to: float
    text: str
    tokens: tuple[RecognisedToken, ...] = ()


@dataclass(frozen=True, slots=True)
class RecognisedModel:
    """Подпись расшифровки в ЧЕТЫРЁХ проверяемых частях.

    Ровно эти четыре имени носят колонки ``app.call_transcript``. Собранной
    строки здесь нет намеренно: писателю она не нужна, а разбирать её обратно
    значило бы завести парсер там, где хватает поля.
    """

    model: str
    model_revision: str
    quantization: str
    package_version: str


@dataclass(frozen=True, slots=True)
class RecognisedTrack:
    """Расшифровка ОДНОЙ дорожки: сторона, имя говорящего, подпись и реплики.

    ``author`` — свойство ДОРОЖКИ, а не реплики, и это не экономия: дорожка
    раздельной записи — это одно плечо, то есть один человек. Имя приезжает
    ГОТОВЫМ (у клиентской стороны — имя лица или номер, у внутренней — имя
    сотрудника); ``None`` законен только у внутренней стороны, когда внутренний
    номер не сопоставлен человеку, и вырождается на экране в объявленное слово.
    """

    side: str
    author: str | None
    model: RecognisedModel
    replies: tuple[RecognisedReply, ...]


@dataclass(frozen=True, slots=True)
class PlacedReply:
    """Реплика, получившая МЕСТО в склейке: координаты плюс всё своё.

    ``char_from``/``char_to`` отсчитываются в склеенном теле, которое никуда не
    пишется (см. заголовок модуля). Хранятся, а не ищутся по тексту: в разговоре
    «Да» и «Хорошо» повторяются десятками, и подсветка по совпадению подсветила
    бы первое из них.
    """

    side: str
    author: str | None
    ts_from: float
    ts_to: float
    text: str
    char_from: int
    char_to: int
    tokens: tuple[RecognisedToken, ...]


@dataclass(frozen=True, slots=True)
class TranscriptRecorded:
    """Что записала расшифровка. Числа — вход строки лога эксплуатации."""

    transcript_id: uuid.UUID
    call_uuid: uuid.UUID
    client_id: uuid.UUID | None
    interaction_id: uuid.UUID | None
    transcript_state: str
    sides: int
    redone: bool
    replies_written: int
    spans_written: int

    #: Диапазон ``ord`` записанных спанов. ``None`` у версии, не записавшей ни
    #: одного: у звонка без карточки адресовать фрагмент нечем.
    ord_from: int | None
    ord_to: int | None


#: ЗАЯВКА на запись расшифровки и продвижение состояния ОДНИМ оператором.
#:
#: **Предикат — ОТРИЦАНИЕ, и обе его половины несущие.**
#:
#: ЧТО ОН ЗАПРЕЩАЕТ. Звонок, у которого запись удалена по сроку хранения
#: (:data:`~corecrm.app.telephony.recording.STATE_AFTER_DELETION`), не имеет
#: права снова стать ``done`` — это вернуло бы в индекс текст, который контур
#: обязался забыть: реплики несут слова разговора, спаны попадают в корпус ASK,
#: а состояние сказало бы «расшифрован» про то, чего больше нет нигде. Порядок
#: законен во времени, а не выдуман: между заявкой консюмера и этой записью
#: стоит обращение к воркеру длиной до сорока минут, а выборка сметания
#: (``retention._EXPIRED_SQL``) берёт звонок в ЛЮБОМ состоянии, кроме уже
#: удалённого, — то есть и в ``transcribing`` тоже. Довод и форма перенесены у
#: сиблинга того же слоя, ``recording._ATTACH_SQL``, где они уже написаны.
#:
#: ЧТО ОН НЕ ЗАПРЕЩАЕТ. Перепрогон. Он ЗАКОНЕН по построению фазы (``09-08``,
#: блокирующая задача А), и предикат вида «только если ещё не расшифрован» —
#: то есть белый список разрешённых состояний — запретил бы ровно то, ради чего
#: всё построено. Отрицание не запрещает ничего, кроме одного названного
#: состояния: из ``done``, ``failed``, ``queued`` и ``transcribing`` заявка
#: проходит. Канарейка стоит именно на этом
#: (``test_a_rerun_of_a_done_call_still_lays_a_new_version``).
#:
#: Состояние приезжает ПАРАМЕТРОМ, а не литералом в строке SQL: дом значения
#: один (``recording.py``), и набранное здесь второй раз оно разошлось бы с
#: первым молча. Прецедент импорта между модулями пакета — ``retention.py``.
#:
#: Тенант в предикате не назван: его ставит RLS, и второй рубеж изоляции рядом
#: с настоящим разошёлся бы с ним молча (довод ``_ATTACH_SQL``).
#:
#: Работу «кто первый» по-прежнему делает строчная блокировка: два
#: одновременных распознавания одного звонка выстроятся в очередь, и вторая
#: версия станет текущей — то есть исход у гонки определён, а не случаен.
#:
#: **Ноль строк перестал означать ОДИН исход**, и разбирает их
#: :func:`_refuse_the_claim`.
_CLAIM_SQL: Final[LiteralString] = (
    "update app.call set transcript_state = %s"
    " where id = %s and transcript_state <> %s"
    " returning client_id, interaction_id"
)

#: Состояние строки ПОСЛЕ нулевой заявки.
#:
#: Читается ОТДЕЛЬНЫМ запросом и служит ТОЛЬКО ИМЕНИ отказа. Решение «писать или
#: нет» уже принято заявкой, одним оператором, — гонки «проверил, потом
#: записал» здесь не заводится, и поменять эти два обращения местами нельзя.
#: Форма и довод — ``recording._STATE_SQL``.
_CLAIM_STATE_SQL: Final[LiteralString] = "select transcript_state from app.call where id = %s"

#: Была ли у звонка версия раньше. ``limit 1`` вместо ``count(*)``: сколько
#: именно их было — число, которого вопрос не задавал.
_PREVIOUS_VERSION_SQL: Final[LiteralString] = (
    "select 1 from app.call_transcript where call_uuid = %s limit 1"
)

#: Снять признак текущей со ВСЕХ прежних версий звонка. Предикат
#: ``is_current`` не для экономии: он делает оператор повторяемым и делает ноль
#: затронутых строк осмысленным ответом («прежних текущих не было»).
_SUPERSEDE_SQL: Final[LiteralString] = (
    "update app.call_transcript set is_current = false where call_uuid = %s and is_current"
)

#: Строка ВЕРСИИ. ``is_current`` литералом ``true``: версия, которую пишут
#: сейчас, текущая по определению — параметр здесь допускал бы вставку версии,
#: не являющейся текущей ни для кого, то есть текст без читателя.
_INSERT_VERSION_SQL: Final[LiteralString] = (
    "insert into app.call_transcript"
    " (id, tenant_id, call_uuid, model, model_revision, quantization, package_version,"
    "  redone, is_current, sides, ord_from, ord_to)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s)"
)

#: Строка РЕПЛИКИ. ``app.call_reply`` append-only: ``update`` на ней не выдан
#: вовсе, и перепрогон кладёт новые реплики новой версии, а не правит старые.
_INSERT_REPLY_SQL: Final[LiteralString] = (
    "insert into app.call_reply"
    " (id, tenant_id, transcript_id, side, author, ts_from, ts_to, char_from, char_to, text)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)

#: Следующий свободный ``ord`` фрагмента этого источника в активной версии
#: нарезки. ``coalesce(max(ord), -1) + 1``, а не ``count(*)`` — довод дословно
#: тот же, что у ``documents/intake.py`` и ``messenger/ingest.py``: дыры в
#: нумерации ломают счёт и не ломают максимум.
#:
#: **Здесь этот хвост несёт вторую работу, которой у соседей нет.** Он и есть
#: механизм «новая версия ложится РЯДОМ»: спаны прежней расшифровки остаются на
#: своих номерах, новые начинаются за ними, и диапазоны двух версий не
#: пересекаются. Уникальности по ``(source_id, ord)`` у таблицы нет намеренно
#: (ревизия ``0003``), и ранее выданные ссылки продолжают резолвиться.
_SPAN_TAIL_SQL: Final[LiteralString] = (
    "select coalesce(max(ord), -1) + 1 from public.content_span"
    " where source_id = %s and chunker_version = %s"
)

#: Вставка фрагмента звонка. Форма колонок та же, что у почты, мессенджера и
#: документа — чанкер ОДИН (``D-11``), — плюс ДВЕ колонки: ``ts_from``/
#: ``ts_to``.
#:
#: Единица обеих названа комментарием колонки (ревизия ``0031``): СЕКУНДЫ с
#: дробной частью, НЕ миллисекунды. Умножения при записи здесь нет ни одного, и
#: это не стиль: место умножения на 1000 и есть место ошибки в 1000 раз, а на
#: экране она выглядит исправной подписью «на 0:00.72» вместо «на 12:04».
#:
#: ``source_kind`` ЛИТЕРАЛОМ ``'call'``, как ``'document'`` у документа и
#: ``'email'`` у почты: канал у звонка один, и параметр был бы параметром с
#: единственным значением. Гейт ``tests/boundary/test_span_source_kind.py``
#: видит этот литерал разбором исходника; ключ канала въехал в реестр планом
#: ``09-06``, то есть объявление старше вставки.
#:
#: ``record_class`` — литерал ``'observed'``: расшифровка есть ИЗМЕРЕНИЕ записи,
#: а не вывод модели о клиенте (``D-21``). Отсюда следует, что она попадает в
#: grounding, — ради чего всё и написано.
_INSERT_SPAN_SQL: Final[LiteralString] = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, ts_from, ts_to, quote, text, created_at)"
    " values (%s, %s, 'call', %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s, %s, now())"
)


def place_replies(
    tracks: Sequence[RecognisedTrack],
) -> tuple[str, tuple[PlacedReply, ...]]:
    """Свести дорожки в ОДНУ ленту по времени и раздать координаты в склейке.

    **Порядок — по возрастанию** ``ts_from``, **старые сверху.** Внутри
    разговора время идёт вперёд, как внутри переписки и внутри документа; лента
    снаружи остаётся обратной, и это разные вопросы.

    **Перекрытие сегментов оставляется как есть.** Сортировка стабильна
    (``sorted`` в Python таков), поэтому две реплики с ОДИНАКОВЫМ началом
    сохраняют порядок дорожек, а не тасуются. Склеивать или переупорядочивать
    перекрытие нельзя: продукт не знает, кто кого перебил, и догадка об этом
    была бы догадкой о разговоре.

    Возвращается ПАРА: склеенное тело и размещённые реплики. Тело никуда не
    пишется — оно есть пространство координат (см. заголовок модуля), и отдаётся
    здесь затем, чтобы инвариант ``raw[char_from:char_to] == text`` можно было
    проверить, а не подразумевать.
    """
    ordered = sorted(
        ((track, reply) for track in tracks for reply in track.replies),
        key=lambda pair: pair[1].ts_from,
    )

    placed: list[PlacedReply] = []
    parts: list[str] = []
    cursor = 0
    for track, reply in ordered:
        if parts:
            cursor += len(REPLY_SEPARATOR)
        parts.append(reply.text)
        placed.append(
            PlacedReply(
                side=reply.side,
                author=track.author,
                ts_from=reply.ts_from,
                ts_to=reply.ts_to,
                text=reply.text,
                char_from=cursor,
                char_to=cursor + len(reply.text),
                tokens=reply.tokens,
            )
        )
        cursor += len(reply.text)
    return REPLY_SEPARATOR.join(parts), tuple(placed)


def _token_starts(reply: PlacedReply) -> tuple[int, ...]:
    """Смещение каждого токена В ТЕКСТЕ РЕПЛИКИ — выравниванием, а не делением.

    **Задача и её единственная трудность.** Токен — это ПОДСЛОВО, эмитированное
    декодером, а текст реплики прошёл пунктуацию и нормализацию варианта
    ``e2e_*``. Значит «i-й токен = i-е слово» неверно, а делить длину поровну
    значило бы выдумать адрес.

    **Решение — ход курсором по тексту.** Каждый токен ищется в тексте, начиная
    с позиции после предыдущего; найденный сдвигает курсор, ненайденный
    (нормализация переписала «двадцать» в «20») оставляет его на месте. Курсор
    НИКОГДА не идёт назад, поэтому смещения неубывающие по построению — а
    именно на этом держится строгий порядок таймкодов кусков.

    Маркер начала слова (``▁`` у SentencePiece, ведущий пробел у иных
    словарей) снимается перед поиском: он принадлежит словарю модели, а не
    тексту.
    """
    starts: list[int] = []
    cursor = 0
    for token in reply.tokens:
        piece = token.text.replace("▁", " ").strip()
        found = reply.text.find(piece, cursor) if piece else -1
        if found < 0:
            starts.append(cursor)
            continue
        starts.append(found)
        cursor = found + len(piece)
    return tuple(starts)


def _interpolated(reply: PlacedReply, offset: int) -> float:
    """Запасной адрес: доля пути по СЕГМЕНТУ, пропорциональная доле по тексту.

    Применяется в двух случаях, и оба названы: у реплики без единого токена
    (распознаватель их потерял) и у куска, для которого выравнивание не нашло
    ни одного токена. Значение всегда лежит ВНУТРИ сегмента реплики и строго
    растёт со смещением — то есть адрес остаётся правдоподобным и порядок кусков
    не ломается.

    **Это приближение, и оно объявлено.** Точный адрес — таймстемп первого
    токена куска; приближение стоит только там, где токена нет.
    """
    length = len(reply.text)
    if length <= 0:
        return reply.ts_from
    share = min(max(offset / length, 0.0), 1.0)
    return reply.ts_from + (reply.ts_to - reply.ts_from) * share


def _piece_times(
    reply: PlacedReply, bounds: Sequence[tuple[int, int]]
) -> list[tuple[float, float]]:
    """Таймкоды кусков ОДНОЙ реплики. Ловушка 11 закрывается здесь.

    **Что идёт не так без этой функции.** Нарезчик режет реплику по потолку
    слов (``MAX_WORDS_PER_SPAN``), и монолог на полторы минуты даёт несколько
    спанов. Наивная запись присвоит всем кускам таймкод РЕПЛИКИ — и ссылка на
    второй кусок приведёт к началу монолога, за минуту до цитаты. На экране это
    исправная подпись, а не поломка.

    **Правило.** Первый кусок начинается там же, где реплика: его начало —
    факт сегмента, а не догадка о токене. Каждый следующий начинается на
    АБСОЛЮТНОМ таймстемпе своего первого токена. Конец куска — таймстемп его
    последнего токена; у последнего куска — конец реплики.

    **Строгий рост гарантирован, а не получен случайно.** Если выравнивание
    вернуло адрес, не больший предыдущего (токенов оказалось меньше, чем
    кусков), берётся запасной :func:`_interpolated` — он строго растёт со
    смещением по построению. Без этой страховки два куска могли бы получить
    один адрес, и ссылка на второй вела бы в первый.
    """
    starts = _token_starts(reply)
    times: list[tuple[float, float]] = []
    previous = reply.ts_from
    for index, (char_from, char_to) in enumerate(bounds):
        inside = [position for position, start in enumerate(starts) if char_from <= start < char_to]
        if index == 0:
            begin = reply.ts_from
        elif inside:
            begin = reply.tokens[inside[0]].at
        else:
            begin = _interpolated(reply, char_from)
        if index > 0 and begin <= previous:
            begin = _interpolated(reply, char_from)
        end = (
            reply.ts_to
            if index == len(bounds) - 1
            else (reply.tokens[inside[-1]].at if inside else _interpolated(reply, char_to))
        )
        times.append((begin, max(end, begin)))
        previous = begin
    return times


def _one_model(tracks: Sequence[RecognisedTrack]) -> RecognisedModel:
    """Подпись, общая для всех дорожек. Расхождение — громкий отказ."""
    signatures = {track.model for track in tracks}
    if len(signatures) > 1:
        raise TracksDisagreeOnModel(
            "дорожки распознаны разными подписями: "
            + "; ".join(
                sorted(f"{one.model}/{one.quantization}/{one.model_revision}" for one in signatures)
            )
            + ". Строка версии несёт ОДНУ подпись на четыре колонки, и она едет на экран "
            "ответом на вопрос «чем сделано» — значит про половину реплик она соврала бы"
        )
    return next(iter(signatures))


async def _refuse_the_claim(uow: UnitOfWork, call_uuid: uuid.UUID) -> NoReturn:
    """Назвать исход НУЛЕВОЙ заявки. Всегда поднимает — и это проверяет ТИП.

    Исходов два, и слить их в один нельзя: «звонка нет» отправляет
    администратора искать приёмник события АТС, «запись стёрта по закону» не
    требует от него ничего вовсе. Одно имя на два события дало бы неверное
    указание ровно в тот единственный раз, когда отказ читают.

    ``NoReturn``, а не комментарий «всегда поднимает»: утверждение о потоке
    управления обязано проверяться типами, иначе вызывающий не знает, что после
    этой строки кода нет.
    """
    cursor = await uow.execute(_CLAIM_STATE_SQL, (str(call_uuid),))
    row = await cursor.fetchone()
    if row is not None and str(row[0]) == STATE_AFTER_DELETION:
        raise RecordingAlreadyErased(
            f"запись звонка {call_uuid} удалена по сроку хранения тенанта —"
            " расшифровка не записывается. Сметание по 152-ФЗ закоммитилось, пока"
            " шёл воркер; версия, записанная сейчас, вернула бы в индекс слова"
            " разговора, который контур обязался забыть"
        )
    raise CallNotFound(
        f"звонка {call_uuid} нет — расшифровывать нечего. Строку звонка заводит"
        " приёмник события АТС, и версия без неё висела бы в воздухе"
    )


async def record_transcript(
    uow: UnitOfWork,
    *,
    tenant_id: uuid.UUID,
    call_uuid: uuid.UUID,
    tracks: Sequence[RecognisedTrack],
    transcript_state: str,
) -> TranscriptRecorded:
    """Версия, реплики и фрагменты — ОДНОЙ транзакцией вызывающего.

    Commit делает вызывающий: разбиение цепочки на две транзакции запрещено —
    между ними лежит ровно то половинное состояние (версия есть, текста нет),
    ради отсутствия которого всё это построено.

    **Перепрогон — законный путь, а не исключение.** Вызов на звонке, у
    которого версия уже есть, кладёт НОВУЮ строку, снимает признак текущей с
    прежней и помечает себя ``redone``. Прежние спаны при этом не удаляются и
    не правятся: ранее выданные ссылки обязаны продолжать резолвиться
    (``ASK-04``), и держит это отсутствие ``grant update`` на
    ``public.content_span``, а не дисциплина писателя.

    **Звонок без карточки получает реплики и НЕ получает фрагментов.** У номера,
    не сопоставленного лицу, ``client_id`` и ``interaction_id`` пусты
    (``CLIENT-11``): адресовать фрагмент нечем и приписать его некому. Отказа
    при этом нет — расшифровка обязана существовать, иначе переклассификация
    звонка потом нашла бы пустоту.

    **Звонок, у которого запись удалена по сроку хранения, отказывает.** Заявка
    несёт предикат состояния, и опоздавший писатель получает
    :class:`RecordingAlreadyErased` — отдельным именем, а не «звонка нет».
    Состояние при этом НЕ сдвигается и остаётся ``recording_deleted``: «запись
    удалена» сильнее, чем «расшифровка не удалась», и ``mark_transcription_
    failed`` своим предикатом (``transcribing``) в такую строку не попадёт.

    Поднимает :class:`CallNotFound`, :class:`RecordingAlreadyErased`,
    :class:`EmptyTranscriptIsNotDone`, :class:`TracksDisagreeOnModel`,
    :class:`TooManyTracks` и :class:`UnknownTranscriptState` — все ДО первой
    записи.
    """
    if transcript_state not in TRANSCRIPT_STATES:
        raise UnknownTranscriptState(
            f"состояние расшифровки {transcript_state!r} не входит в закрытый перечень"
            f" из семи: {', '.join(TRANSCRIPT_STATES)}"
        )
    if len(tracks) > MAX_TRACKS:
        raise TooManyTracks(
            f"дорожек {len(tracks)}, а плеч у разговора не больше {MAX_TRACKS}:"
            " третьей дорожки раздельная запись не порождает"
        )
    if not tracks:
        raise TooManyTracks(
            "дорожек ноль: расшифровка без единой дорожки не отличима от её отсутствия"
        )

    signature = _one_model(tracks)
    raw, placed = place_replies(tracks)
    if transcript_state == TRANSCRIPT_STATE_DONE and not placed:
        raise EmptyTranscriptIsNotDone(
            "расшифровка без единой реплики не может называться готовой: состояние"
            " «done» обещает, что текст есть, и пустое раскрытие под ним читается как"
            " «они молчали 14 минут». Запись без распознанной речи приходит в «failed»"
        )
    assert raw is not None  # склейка существует всегда, в том числе пустой строкой

    cursor = await uow.execute(_CLAIM_SQL, (transcript_state, str(call_uuid), STATE_AFTER_DELETION))
    claimed = await cursor.fetchone()
    if claimed is None:
        await _refuse_the_claim(uow, call_uuid)
    client_id = None if claimed[0] is None else uuid.UUID(str(claimed[0]))
    interaction_id = None if claimed[1] is None else uuid.UUID(str(claimed[1]))

    cursor = await uow.execute(_PREVIOUS_VERSION_SQL, (str(call_uuid),))
    redone = await cursor.fetchone() is not None
    if redone:
        await uow.execute(_SUPERSEDE_SQL, (str(call_uuid),))

    # Нарезка ЧИСТАЯ и случается до всякой записи — поэтому диапазон известен к
    # моменту вставки строки версии, и строки с неизвестным диапазоном не
    # существует ни одного мгновения.
    ord_base = 0
    rows: list[tuple[object, ...]] = []
    if client_id is not None and interaction_id is not None:
        cursor = await uow.execute(_SPAN_TAIL_SQL, (str(interaction_id), ACTIVE_CHUNKER_VERSION))
        tail = await cursor.fetchone()
        ord_base = 0 if tail is None else int(tail[0])
        rows = _span_rows(
            tenant_id=tenant_id,
            client_id=client_id,
            interaction_id=interaction_id,
            placed=placed,
            ord_base=ord_base,
        )

    ord_from = ord_base if rows else None
    ord_to = ord_base + len(rows) - 1 if rows else None

    transcript_id = uuid.uuid4()
    await uow.execute(
        _INSERT_VERSION_SQL,
        (
            str(transcript_id),
            str(tenant_id),
            str(call_uuid),
            signature.model,
            signature.model_revision,
            signature.quantization,
            signature.package_version,
            redone,
            len(tracks),
            ord_from,
            ord_to,
        ),
    )

    for reply in placed:
        await uow.execute(
            _INSERT_REPLY_SQL,
            (
                str(uuid.uuid4()),
                str(tenant_id),
                str(transcript_id),
                reply.side,
                reply.author,
                reply.ts_from,
                reply.ts_to,
                reply.char_from,
                reply.char_to,
                reply.text,
            ),
        )

    for row in rows:
        await uow.execute(_INSERT_SPAN_SQL, row)

    return TranscriptRecorded(
        transcript_id=transcript_id,
        call_uuid=call_uuid,
        client_id=client_id,
        interaction_id=interaction_id,
        transcript_state=transcript_state,
        sides=len(tracks),
        redone=redone,
        replies_written=len(placed),
        spans_written=len(rows),
        ord_from=ord_from,
        ord_to=ord_to,
    )


def _span_rows(
    *,
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    interaction_id: uuid.UUID,
    placed: Sequence[PlacedReply],
    ord_base: int,
) -> list[tuple[object, ...]]:
    """Кортежи вставки фрагментов. Смещения ЖИВУТ ЗДЕСЬ, у писателя.

    Величин три, и каждая стережёт своё:

    * ``ord_base`` бережёт ``span_id`` от коллизии. Функция заморожена и
      считает ключ ИЗ ``ord``; повтор нуля на второй реплике дал бы либо
      конфликт первичного ключа, либо — что страшнее — молча потерянный
      фрагмент. Здесь у него есть и вторая работа: он кладёт новую версию
      РЯДОМ с прежней, не трогая её;
    * ``char_base`` бережёт координаты цитаты от съезда: нарезчик считает их от
      начала РЕПЛИКИ, а подсветка ищет их в склеенном теле;
    * таймкод куска — не смещение, а КООРДИНАТА, и едет прямо в кортеж
      значений вставки (см. :func:`_piece_times`).

    Смещение живёт здесь, а не в нарезчике: научить смещениям
    :func:`~corecrm.app.chunking.chunk_call_reply` значило бы тронуть
    замороженную окрестность ``span_id`` ради удобства единственного
    вызывающего — дословный довод ``messenger/ingest.py::_write_spans``.
    """
    rows: list[tuple[object, ...]] = []
    for reply in placed:
        spans = chunk_call_reply(
            source_id=interaction_id,
            text=reply.text,
            side=reply.side,
            speaker=reply.author,
        )
        if not spans:
            continue
        times = _piece_times(reply, [(span.char_from, span.char_to) for span in spans])
        for span, (ts_from, ts_to) in zip(spans, times, strict=True):
            ord_ = ord_base + len(rows)
            rows.append(
                (
                    str(span_id(interaction_id, ord_, span.chunker_version)),
                    str(tenant_id),
                    str(interaction_id),
                    ord_,
                    span.chunker_version,
                    str(client_id),
                    reply.char_from + span.char_from,
                    reply.char_from + span.char_to,
                    ts_from,
                    ts_to,
                    span.quote,
                    span.text,
                )
            )
    return rows
