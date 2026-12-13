"""Раскрытый звонок: реплики, полный отчёт и адрес записи (Экран 32).

Read-модель по образцу :mod:`corecrm.app.queries.documents`: тот же рубеж, тот
же адрес «запись ленты + карточка», та же форма отказа. Документ и звонок — две
записи одной ленты, и два разных ответа на вопрос «кому это видно» разошлись бы
молча.

АДРЕС — ЗАПИСЬ ЛЕНТЫ, А НЕ ``call_id`` И НЕ ХЭШ СОДЕРЖИМОГО
------------------------------------------------------------

``/api/clients/{client_id}/history/{event_id}/…`` — та же форма, что у
документа (``08-09``), и довод дословно тот же. Запись ленты УЖЕ охраняется
RESTRICTIVE-политикой ``visibility`` той же карточки: **рубеж не заводится, а
наследуется**. Адрес по ``call_id`` потребовал бы второго рубежа на ``app.call``
— то есть второго ответа на вопрос «кому видно». Хэш содержимого в адресе был бы
оракулом «есть ли у вас ЭТОТ файл» (``T-08-07-01``).

``e.client_id = any(%s::uuid[])`` — не второй рубеж, а проверка того, что запись
принадлежит НАЗВАННОЙ карточке: адрес несёт оба идентификатора, и запись чужой
карточки того же тенанта обязана отвечать «нет», а не своим разговором.

**Массив — это ЦЕПОЧКА ОБЪЕДИНЕНИЙ карточки** (``D-10-25``, исход 1,
:mod:`corecrm.app.clients.chain`), а не ослабление рубежа. Лента сохранённой
карточки показывает записи поглощённой и собирает их ссылки на СВОЙ адрес; с
одиночным предикатом ссылка на разговор, случившийся до объединения, отвечала бы
404 — то есть ломалась бы ровно там, ради чего цепочка и разрешена. Карточка вне
цепочки по-прежнему получает «нет».

У ``recording_deleted`` АДРЕСА НЕ БЫВАЕТ — СВОЙСТВОМ ОТВЕТА
------------------------------------------------------------

Правило живёт ЗДЕСЬ, а не во фронтенде, и это не стиль. Проверка на экране
(«не рисовать кнопку, если состояние такое-то») зелена в контуре, где сервер
продолжает отдавать ссылку на удалённые байты: первый же человек, открывший
карточку другим клиентом — или просто набравший адрес руками, — эти байты
получит. Поэтому гасит адрес СЕРВЕР, и ту же проверку делает сама ручка отдачи:
поле ответа и поведение ручки — два места, и оба обязаны знать про состояние.

**Байты при этом могут ещё лежать в хранилище**, и правило от этого не зависит:
удаление по сроку снимает их одной операцией (:mod:`corecrm.app.telephony.
retention`), но состояние ставится в той же транзакции, а файловая система
транзакций не знает. Ответ обязан быть верным и в тот момент, когда байты уже
объявлены удалёнными, а физически ещё есть.

ЧЕГО ЗДЕСЬ НЕТ
--------------

**Склеенного тела (``raw_body``)** — интерфейс его не разбирает (``P9-10``);
координаты цитаты живут у реплик (``char_from``), и этого достаточно подсветке.

**Версии НАРЕЗКИ** — её дом строка источника ASK, где на ней построено правило
устаревшей ссылки. В шапке звонка человек судит ЗВОНОК, а не ссылку.

**Пометки достоверности реплики** — её в продукте нет и не будет: признак
измерен дважды и не подтверждён, а отсутствие держит гейт
``tests/boundary/test_transcript_has_no_reliability_mark.py``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.clients.chain import merge_chain
from corecrm.app.documents.storage import DocumentStore, DocumentStoreUnavailable
from corecrm.app.ports import UnitOfWork
from corecrm.app.telephony.recording import STATE_AFTER_DELETION
from corecrm.domain.ids import ClientId

__all__ = [
    "RECORDING_FILE_HREF",
    "RECORDING_MIME",
    "CallReplyView",
    "CallReport",
    "CallView",
    "RecordingFileRef",
    "TranscriptView",
    "call_recording",
    "call_view",
]

#: Шаблон адреса записи звонка.
#:
#: Собран ТОЙ ЖЕ формой, что ``history_feed.DOCUMENT_FILE_HREF``, и по тому же
#: доводу. Отличается последним сегментом: ``recording``, а не ``file``, — у
#: одной записи ленты не бывает и того и другого, но общий сегмент заставил бы
#: ручку выбирать между двумя таблицами по содержимому, то есть завёл бы
#: ветвление там, где сегодня стоит соединение.
RECORDING_FILE_HREF: Final = "/api/clients/{client_id}/history/{event_id}/recording"

#: MIME записи. ЛИТЕРАЛ, а не колонка, и это следствие пиннинга формата:
#: :data:`corecrm.app.telephony.recording.RECORDING_FORMATS` — множество из
#: двух, и оба являются НЕСЖАТЫМ PCM WAV (``slin`` 8 кГц и ``slin16`` 16 кГц).
#: Колонка под MIME была бы колонкой с единственным значением; расширение
#: ``.wav16`` — свойство ИМЕНИ файла у Asterisk, а не второй тип содержимого.
RECORDING_MIME: Final = "audio/wav"

#: Звонок, адресованный СТРОКОЙ ЛЕНТЫ, вместе с ТЕКУЩЕЙ версией расшифровки.
#:
#: Соединение ``history_event`` → ``app.call`` через ``interaction_id`` и есть
#: рубеж видимости: политика стоит на ленте, и невидимая карточка не даёт ни
#: одной строки ДО того, как запрос дойдёт до ``where``.
#:
#: ``left join`` на версию обязателен: звонок в состоянии ``queued`` версии ещё
#: не имеет, и ``inner join`` отвечал бы на него «записи нет» — то есть тремя
#: состояниями из семи поверхность не пользовалась бы вовсе.
#:
#: ``t.is_current`` в условии соединения, а не в ``where``: у перепрогнанного
#: звонка версий несколько, и предикат, уехавший в ``where``, превратил бы
#: внешнее соединение во внутреннее — молча и ровно на тех звонках, у которых
#: версия ещё не записана.
#:
#: ``v.tenant_id`` — ПОСЛЕДНЕЙ колонкой, и это тенант СТРОКИ: каталог хранилища,
#: в котором лежат её байты (план ``12.1-07``). Отчёт спрашивает хранилище им;
#: наружу он не уезжает.
_CALL_OF_EVENT_SQL: Final[LiteralString] = (
    "select v.id, v.direction, v.duration_ms, v.transcript_state, v.notice_at,"
    "       v.recording_sha256, v.recording_path,"
    "       t.id, t.model, t.model_revision, t.made_at, t.redone, t.sides,"
    "       v.tenant_id"
    "  from public.history_event e"
    "  join app.call v"
    "    on v.tenant_id = e.tenant_id and v.interaction_id = e.source_id"
    "  left join app.call_transcript t"
    "    on t.tenant_id = v.tenant_id and t.call_uuid = v.id and t.is_current"
    " where e.id = %s and e.client_id = any(%s::uuid[])"
)

#: Реплики ТЕКУЩЕЙ версии по возрастанию таймкода — СТАРЫЕ СВЕРХУ.
#:
#: Внутри разговора время идёт вперёд, как внутри переписки и внутри документа;
#: лента снаружи остаётся обратной, и это разные вопросы. Порядок берётся
#: индексом ``call_reply_tenant_transcript_ix (tenant_id, transcript_id,
#: ts_from)``, заведённым ревизией ``0031`` ровно под него.
#:
#: ``id`` во втором ключе сортировки: две реплики разных плеч могут начинаться
#: в один и тот же момент (перебивание), и порядок между ними обязан быть
#: ОПРЕДЕЛЁННЫМ, а не зависеть от плана запроса. Какой именно — продукт не
#: знает и знать не может; он знает лишь, что одинаковый ответ на один и тот же
#: вопрос дороже правдоподобного.
_REPLIES_SQL: Final[LiteralString] = (
    "select r.side, r.author, r.ts_from, r.char_from, r.text"
    "  from app.call_reply r"
    " where r.transcript_id = %s"
    " order by r.ts_from, r.id"
)


class CallReport(BaseModel):
    """Полный отчёт о разговоре — четвёртая строка шапки раскрытия (``P9-15``).

    Виден ВСЕГДА, включая чистую расшифровку: отчёт описывает ЗВОНОК, а не
    текст, и звонок без претензий к расшифровке остаётся звонком с направлением,
    длительностью и числом записанных сторон.
    """

    model_config = ConfigDict(frozen=True)

    #: ``in`` либо ``out``. Закрытый перечень держит ``check`` ревизии ``0031``.
    direction: str

    #: Длительность разговора. **``0`` и ``null`` — РАЗНЫЕ значения**: ноль
    #: читается «0 с» и означает, что разговора не было (канал не достиг ``Up``),
    #: ``null`` означает, что конец неизвестен, и сегмента длительности нет
    #: ВОВСЕ. Свести их к одному значению значило бы потерять единственный
    #: признак несостоявшегося звонка.
    duration_ms: int | None

    #: Сколько СТОРОН записано: 1 либо 2. ``null`` — версии расшифровки ещё нет,
    #: и число сторон неизвестно; ноль здесь был бы утверждением «записано ноль
    #: сторон», которого никто не делал.
    sides: int | None

    #: **Отметка времени уведомления о записи — ВСЕГДА, в одном из двух видов.**
    #:
    #: ``null`` — ОБЪЯВЛЕННОЕ состояние «не зафиксировано», а не отсутствие
    #: поля. Различие молчащее и потому названо здесь: ключ, которого в ответе
    #: нет, приезжает браузеру как ``undefined``, четвёртая строка шапки просто
    #: не рисуется — и не краснеет ничего. Умолчания у поля поэтому НЕТ: оно
    #: сделало бы ключ необязательным в схеме OpenAPI.
    #:
    #: Строка на экране называет ФАКТ («Уведомление о записи не зафиксировано»),
    #: а не вывод («использовать нельзя»): продукт не даёт правовой оценки — он
    #: объявляет границу своей компетенции, и делает это один раз, на Экране 33.
    notice_at: datetime | None


class CallReplyView(BaseModel):
    """Одна реплика разговора: сторона, имя, адрес момента и координата цитаты."""

    model_config = ConfigDict(frozen=True)

    #: ``client`` либо ``internal``. **Свойство ДОРОЖКИ раздельной записи, а не
    #: догадка о голосе**: третьего значения не бывает по построению, и
    #: диаризация по смешанному файлу фазой запрещена.
    side: str

    #: Имя стороны, приезжающее ГОТОВЫМ. ``null`` допустим ТОЛЬКО у внутренней
    #: стороны, когда внутренний номер не сопоставлен сотруднику, и вырождается
    #: на экране в объявленное слово.
    author: str | None

    #: Начало реплики в **СЕКУНДАХ** с дробной частью от начала записи. Та же
    #: единица, что у ``public.content_span.ts_from``, и второго мнения о том,
    #: что такое момент разговора, продукт не заводит. **Ноль — законное
    #: значение:** приветствие распознаётся первым, и проверка истинностью
    #: выбросила бы сегмент ровно у него.
    ts_from: float

    #: Смещение начала реплики в склеенном теле расшифровки. Без него подсветка
    #: цитаты по координатам не найдёт свою реплику, а поиск по тексту запрещён
    #: (``P9-20``): в разговоре «Да» и «Хорошо» повторяются десятками.
    char_from: int

    text: str


class TranscriptView(BaseModel):
    """Подпись расшифровки: чем распознано, когда и не перепрогон ли это.

    **Имя модели НЕ переводится** — это критерий 2 дословно: человек видит
    версию распознавателя, а не её пересказ.
    """

    model_config = ConfigDict(frozen=True)

    model: str
    model_revision: str
    made_at: datetime

    #: Расшифровка не первая. Прежние ссылки при этом продолжают резолвиться:
    #: перепрогон кладёт версию РЯДОМ, а не правит старую.
    redone: bool


class CallView(BaseModel):
    """Раскрытый звонок целиком: состояние, адрес записи, отчёт, подпись, реплики."""

    model_config = ConfigDict(frozen=True)

    #: Состояние расшифровки на момент чтения РАСКРЫТИЯ, а не на момент чтения
    #: ленты. Закрытый перечень из семи значений — дом у
    #: :data:`corecrm.app.telephony.TRANSCRIPT_STATES`.
    transcript_state: str

    #: Адрес записи. ``null`` ⇒ кнопки «Скачать запись» нет вовсе (правило «нет
    #: обработчика — нет и кнопки»). Три причины ``null`` и все три законные:
    #: записи не было, она удалена по сроку, байтов нет в хранилище. Различать
    #: их адресом нечем и не нужно — различает СОСТОЯНИЕ.
    recording_href: str | None

    call_report: CallReport

    #: ``null`` — версии расшифровки ещё нет (``awaiting_recording``, ``queued``,
    #: ``transcribing``) либо не будет (``no_recording``, ``failed``,
    #: ``recording_deleted``).
    transcript: TranscriptView | None

    #: По возрастанию таймкода, старые сверху. Пустой список у звонка без
    #: текущей версии — это ответ, а не отказ.
    replies: list[CallReplyView]


@dataclass(frozen=True, slots=True)
class RecordingFileRef:
    """Чем отдавать запись: адрес байтов и имя показа.

    Не модель ответа: наружу уезжают БАЙТЫ, а это то, что нужно поверхности,
    чтобы их найти и назвать. ``content_hash`` отсюда в адрес НЕ попадает — он
    спрашивается у хранилища и остаётся на сервере.

    ``filename`` — имя, которым файл назвала АТС. Оно пришло ИЗ-ЗА ГРАНИЦЫ
    ДОВЕРИЯ (``T-09-07-02``) и в заголовок попадает только процентным
    кодированием; путём байтов оно не становится ни одним знаком.
    """

    content_hash: str
    filename: str


async def _call_of_event(
    uow: UnitOfWork, *, client_id: ClientId, event_id: uuid.UUID
) -> tuple[Any, ...] | None:
    """Строка звонка, адресованная записью ленты. ``None`` — «нет».

    Один запрос на обе поверхности (отчёт и байты), и это не экономия: два
    запроса были бы двумя ответами на вопрос «виден ли этот звонок», и
    разошлись бы они молча в день, когда один из них получит лишний предикат.
    """
    cursor = await uow.execute(
        _CALL_OF_EVENT_SQL, (str(event_id), list(await merge_chain(uow, client_id)))
    )
    row = await cursor.fetchone()
    return None if row is None else tuple(row)


def _href(
    *,
    client_id: ClientId,
    event_id: uuid.UUID,
    transcript_state: str,
    tenant_id: uuid.UUID,
    content_hash: Any,
    documents: DocumentStore | None,
) -> str | None:
    """Адрес записи либо его ОБЪЯВЛЕННОЕ отсутствие.

    Порядок проверок несущий. Состояние спрашивается ПЕРВЫМ: запись, удалённая
    по сроку хранения, не имеет адреса независимо от того, успела ли файловая
    система догнать транзакцию. Проверь сначала блоб — и в промежутке между
    ``commit`` и физическим ``unlink`` поверхность отдавала бы ссылку на байты,
    которые продукт уже объявил удалёнными.

    **Порт может отсутствовать, и тогда адреса нет.** Поверхность без хранилища
    — дефект сборки, но отвечать на него отказом чтения звонка нельзя: разговор
    читается и без файла. Довод дословно тот же, что у документа.
    """
    if transcript_state == STATE_AFTER_DELETION or content_hash is None or documents is None:
        return None
    try:
        if not documents.exists(tenant_id, str(content_hash)):
            return None
    except DocumentStoreUnavailable:
        return None
    return RECORDING_FILE_HREF.format(client_id=client_id, event_id=event_id)


async def call_view(
    uow: UnitOfWork,
    *,
    client_id: ClientId,
    event_id: uuid.UUID,
    documents: DocumentStore | None = None,
) -> CallView | None:
    """Раскрытый звонок. ``None`` — показывать нечего.

    ``None`` покрывает три причины разом — записи нет, запись не этой карточки,
    карточка спрашивающему не видна — и различать их поверхность не будет
    (``D-18``, правило 4). Звонок, расшифровка которого ещё идёт, ``None`` НЕ
    даёт: у него есть состояние, и это другой ответ.
    """
    found = await _call_of_event(uow, client_id=client_id, event_id=event_id)
    if found is None:
        return None
    (
        _call_uuid,
        direction,
        duration_ms,
        transcript_state,
        notice_at,
        recording_sha256,
        _recording_path,
        transcript_id,
        model,
        model_revision,
        made_at,
        redone,
        sides,
        row_tenant,
    ) = found

    replies: list[CallReplyView] = []
    if transcript_id is not None:
        cursor = await uow.execute(_REPLIES_SQL, (str(transcript_id),))
        replies = [
            CallReplyView(
                side=str(side),
                author=None if author is None else str(author),
                ts_from=float(ts_from),
                char_from=int(char_from),
                text=str(text),
            )
            for side, author, ts_from, char_from, text in await cursor.fetchall()
        ]

    return CallView(
        transcript_state=str(transcript_state),
        recording_href=_href(
            client_id=client_id,
            event_id=event_id,
            transcript_state=str(transcript_state),
            tenant_id=uuid.UUID(str(row_tenant)),
            content_hash=recording_sha256,
            documents=documents,
        ),
        call_report=CallReport(
            direction=str(direction),
            duration_ms=None if duration_ms is None else int(duration_ms),
            sides=None if sides is None else int(sides),
            notice_at=notice_at,
        ),
        transcript=None
        if transcript_id is None
        else TranscriptView(
            model=str(model),
            model_revision=str(model_revision),
            made_at=made_at,
            redone=bool(redone),
        ),
        replies=replies,
    )


async def call_recording(
    uow: UnitOfWork, *, client_id: ClientId, event_id: uuid.UUID
) -> RecordingFileRef | None:
    """Где лежат байты записи и как их назвать. ``None`` — «нет».

    Тот же рубеж и тот же единственный запрос, что у отчёта: адрес файла —
    поверхность, на которой ошибка видимости стоит дороже всего, и своего правила
    у неё быть не должно.

    **Состояние проверяется ЗДЕСЬ, а не только в отчёте.** Погасить адрес в
    ответе и оставить ручку отдающей — значит закрыть кнопку и оставить дверь:
    адрес угадывается из соседнего звонка той же карточки за одну подстановку.
    """
    found = await _call_of_event(uow, client_id=client_id, event_id=event_id)
    if found is None:
        return None
    transcript_state, recording_sha256, recording_path = found[3], found[5], found[6]
    if str(transcript_state) == STATE_AFTER_DELETION or recording_sha256 is None:
        return None
    return RecordingFileRef(
        content_hash=str(recording_sha256),
        # Имя от АТС может отсутствовать: колонка nullable, и контур,
        # присоединивший байты без имени, законен. Запасное имя строится из
        # СЕГМЕНТА АДРЕСА, а не из хэша: хэш в имени файла был бы тем же
        # оракулом содержимого, только уехавшим в папку «Загрузки».
        filename=f"call-{event_id}.wav" if recording_path is None else str(recording_path),
    )
