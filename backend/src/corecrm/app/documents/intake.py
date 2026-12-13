"""Доменная запись документа одной транзакцией; повтор ГОВОРИТ.

**Модуль называется** ``intake.py``, **а не** ``ingest.py``, **и это часть
контракта, а не вкус.** Гейт ``tests/boundary/test_span_source_kind.py``
(строки 399–400) ключует найденные вставки фрагментов по ``path.name`` и
утверждает ``mail == {"ingest.py": "email"}``. Документный модуль с тем же
именем уронил бы чужой узел не по своему предмету.

ТРИ ДОМА ФАКТА — ТЕ ЖЕ, ЧТО У ПИСЬМА И СООБЩЕНИЯ (D-10)
-------------------------------------------------------

``app.document`` (метаданные и состояние разбора) + ``public.interaction``
канала ``document`` + строка ``public.history_event``. Вторая лента не
заводится — это дословное решение фазы 7 «Единство ленты». Единица ленты —
ДОКУМЕНТ, а не страница.

**Строку ленты пишет ШИНА, а не этот модуль** (Ш-1): обработчик возвращает
:class:`~corecrm.app.commands.base.FeedFacts`, и прямая вставка в
``public.history_event`` красит AST-гейт
``test_no_handler_writes_the_feed_directly``. Отличие от
``messenger/ingest.py``, где ``_INSERT_FEED_SQL`` ЕСТЬ: тот путь идёт не через
шину, а из процесса канала. Рука, потянувшаяся скопировать оттуда вставку
ленты, обязана остановиться здесь.

ПОРЯДОК ВСТАВОК ЗАДАН ВНЕШНИМ КЛЮЧОМ, А НЕ ВКУСОМ
--------------------------------------------------

``app.document.interaction_id`` объявлен ``not null`` и ссылается на
``public.interaction``, значит взаимодействие вставляется ПЕРВЫМ. На повторе
конфликтуют оба: взаимодействие — по частичному индексу
``(tenant_id, channel, external_id)``, документ — по полному
``(tenant_id, content_hash)``. Второй конфликт и есть исход «уже загружен», а
первый к этому моменту уже нашёл существующую строку — то есть лишнего запроса
не делается.

ИДЕНТИФИКАТОРЫ ПРОИЗВОДНЫЕ, А НЕ СЛУЧАЙНЫЕ
------------------------------------------

Материал — ``(tenant_id, content_hash)``, то есть тот же натуральный ключ, по
которому стоит уникальное ограничение схемы. Три довода против ``uuid4``
выписаны в ``messenger/ingest.py`` дословно и действуют здесь все три:

1. идентификатор строки — ФУНКЦИЯ её ключа, а не второй ответ на тот же вопрос:
   ``insert ... on conflict do nothing returning id`` на конфликте не возвращает
   ничего, и цепочке пришлось бы вторым запросом искать строку, которую она
   только что не вставила;
2. прецедент в этом же дереве — ``domain/spans.py::span_id``, производный и
   замороженный ровно затем, чтобы ссылка на цитату резолвилась после любой
   переиндексации;
3. сид обязан быть воспроизводим ПОБАЙТОВО (``DATA-02``), а ``uuid4`` означал
   бы, что два ``corecrm seed`` дают разные идентификаторы.

Столкновений производные идентификаторы добавить не могут: два разных ключа
дают два разных ``uuid5``, а один ключ упирается в ``on conflict``, как и
прежде.

ПОВТОР ОБЯЗАН ГОВОРИТЬ (D-09)
-----------------------------

Отличие документа от почты и мессенджера ровно одно и оно несущее: там повтор
МОЛЧИТ законно (доставку перевыдала платформа, человек об этом не знает), здесь
повтор — это ЧЕЛОВЕК, который нажал «Загрузить». Тихое отсутствие дубля
неотличимо от тихой потери файла: ни ошибки, ни новой записи, и нет способа
узнать, какая из двух вещей случилась.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, chunk_document_page
from corecrm.app.commands.base import CommandRejected
from corecrm.app.documents.report import STATE_FAILED, STATE_PARSING
from corecrm.app.ports import UnitOfWork
from corecrm.domain.spans import span_id

__all__ = [
    "DOCUMENT_CHANNEL",
    "PAGE_SEPARATOR",
    "RECORD_NAMESPACE",
    "AlreadyAttached",
    "ParseRecorded",
    "RecordedDocument",
    "document_id",
    "document_interaction_id",
    "mark_parse_failed",
    "record_document",
    "record_parsed_pages",
]

#: Пространство имён производных идентификаторов документной цепочки.
#:
#: Своё, а не общее с мессенджером (``ingest.py``): пространства имён разделяют
#: предметы, и общее означало бы, что два разных механизма однажды посчитают
#: один и тот же идентификатор из похожих строк. Последние знаки — номер
#: ревизии, которой цепочка появилась.
RECORD_NAMESPACE: Final = uuid.UUID("5c4d7a30-0000-5000-8000-000000000028")

#: Канал взаимодействия. Литерал, а не параметр: канал у документа ОДИН, и
#: параметр был бы параметром с единственным значением.
#:
#: Подписи этого канала в реестре (``label_keys()``) ПОКА НЕТ, и это решение, а
#: не пропуск: гейт ``test_span_source_kind.py`` сверяет объявленное множество с
#: тем, что продукт СПОСОБЕН записать в ``content_span.source_kind`` разбором
#: исходников. Объявить ``document`` раньше, чем в дереве появится вставка спана
#: литералом, значит покрасить чужой гейт по ветке «объявленное значение,
#: которого не пишет никто». Обе половины едут одним коммитом в плане ``08-04``.
DOCUMENT_CHANNEL: Final = "document"

#: Направление записи. ``internal``: документ не пришёл извне и не ушёл наружу —
#: его принёс человек из своей файловой системы. У письма и реплики канала здесь
#: ``in``/``out``, и подставить одно из них значило бы соврать про источник.
DOCUMENT_DIRECTION: Final = "internal"

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

# Ловушка 5 фаз 3/7: индекс interaction_tenant_channel_external_uq ЧАСТИЧНЫЙ,
# поэтому предикат в conflict-target ОБЯЗАТЕЛЕН — без него PostgreSQL не найдёт
# арбитра и INSERT упадёт. У app.document ниже индекс полный, и предиката там
# нет: формы разные, и разница выписана, чтобы её не «выровняли».
_INSERT_INTERACTION_SQL: Final[LiteralString] = (
    "insert into public.interaction"
    " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
    "  subject, body, record_class, external_id)"
    " values (%s, %s, %s, null, %s, %s, now(), %s, '', 'observed', %s)"
    " ON CONFLICT (tenant_id, channel, external_id) WHERE external_id IS NOT NULL DO NOTHING"
    " returning id"
)

_EXISTING_INTERACTION_SQL: Final[LiteralString] = (
    "select id from public.interaction where channel = %s and external_id = %s"
)

#: D-09 ОГРАНИЧЕНИЕМ, а не проверкой в коде. Проверка «посмотрим, есть ли
#: такой» и следом вставка — это гонка: две вкладки одного человека проходят её
#: обе. Индекс не проходит никто.
_INSERT_DOCUMENT_SQL: Final[LiteralString] = (
    "insert into app.document"
    " (id, tenant_id, client_id, interaction_id, content_hash, filename, mime, size_bytes)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (tenant_id, content_hash) DO NOTHING"
    " returning id"
)

#: Что известно о ПЕРВОЙ загрузке того же файла.
#:
#: Третьим полем едет адрес строки ленты, и он не украшение: повтор обязан вести
#: в существующую запись (Экран 27, состояние 6), а адресуется лента событием
#: (``?event=``). Без него действие «Показать документ» было бы кнопкой,
#: ведущей в никуда, — то есть тихой заглушкой, ради снятия которых написана
#: фаза. Подзапросом, а не вторым обращением: обе строки читаются одной
#: транзакцией и одним планом.
#:
#: ``tool is not null`` — строку ленты написала ШИНА (у сидовой вставки этой
#: колонки нет вовсе); ``undone_by_action_id is null`` — откатанная запись
#: адресом не является.
_EXISTING_DOCUMENT_SQL: Final[LiteralString] = (
    "select d.id, d.created_at,"
    "       (select e.id from public.history_event e"
    "         where e.tenant_id = d.tenant_id"
    "           and e.source_id = d.interaction_id"
    "           and e.tool is not null"
    "           and e.undone_by_action_id is null"
    "         order by e.occurred_at desc, e.id desc limit 1) as event_id"
    "  from app.document d where d.content_hash = %s"
)


class AlreadyAttached(CommandRejected):
    """Этот файл уже загружен — и ответ называет ДАТУ первой загрузки.

    Подтип :class:`~corecrm.app.commands.base.CommandRejected`, потому что для
    шины это отказ команды до всякой записи. Собственный тип нужен поверхности:
    исход «уже есть» отвечает 409 и несёт дату, а всякий другой отказ — 400 и
    только текст. Поверхность, которая забудет про тип, ответит 400 с тем же
    текстом — то есть деградирует в обычный отказ, а не в пятисотку.

    ``event_id`` — адрес строки ленты той, ПЕРВОЙ загрузки, и он может быть
    ``None``: строку пишет шина, и до плана ``08-07`` она не заполняла
    ``source_id``, поэтому у документа, загруженного раньше починки, соединение
    не найдёт ничего. ``None`` здесь означает «вести некуда», и поверхность
    обязана НЕ рисовать действия — а не рисовать его в пустоту.
    """

    def __init__(
        self,
        document_id: uuid.UUID,
        attached_at: datetime,
        event_id: uuid.UUID | None = None,
    ) -> None:
        super().__init__(f"документ уже загружен {attached_at.isoformat()}")
        self.document_id = document_id
        self.attached_at = attached_at
        self.event_id = event_id


class BytesNotStaged(CommandRejected):
    """Байтов с таким хэшем в хранилище нет: команда сослалась на пустоту.

    Отдельный тип, а не общий отказ: это дефект ПОРЯДКА вызовов (команда без
    стейджинга), и в логе он обязан читаться иначе, чем отказ по данным.
    """


def document_interaction_id(tenant_id: uuid.UUID, content_hash: str) -> uuid.UUID:
    """Идентификатор строки ``public.interaction`` документа.

    Материал — ключ частичного уникального индекса
    ``interaction_tenant_channel_external_uq``: канал у документа один и равен
    :data:`DOCUMENT_CHANNEL`, а ``external_id`` и есть ``content_hash``.
    Разделитель ``|`` не встречается ни в UUID, ни в шестнадцатеричном хэше,
    поэтому склеиться в неоднозначность пара не может.
    """
    return uuid.uuid5(
        RECORD_NAMESPACE, f"interaction|{tenant_id}|{DOCUMENT_CHANNEL}|{content_hash}"
    )


def document_id(tenant_id: uuid.UUID, content_hash: str) -> uuid.UUID:
    """Идентификатор строки ``app.document``.

    Материал — ключ уникального индекса ``document_tenant_content_uq``. Префикс
    отличается от префикса взаимодействия, поэтому две строки одной загрузки
    получают два разных идентификатора из одного и того же ключа.
    """
    return uuid.uuid5(RECORD_NAMESPACE, f"document|{tenant_id}|{content_hash}")


@dataclass(frozen=True, slots=True)
class RecordedDocument:
    """Что записал приём: ОБА идентификатора одной загрузки.

    **Второй идентификатор возвращается, а не пересчитывается обработчиком, и
    это не удобство.** ``document_interaction_id()`` — производная функция, и на
    ветке конфликта приём ПОДМЕНЯЕТ её результат тем, что прочитал из базы:
    строка, положенная до введения производного ключа, лежит с другим
    идентификатором. Пересчёт в обработчике дал бы адрес, которого в таблице
    нет, — то есть строку ленты с `source_id`, не соединяющимся ни с чем. Это
    хуже прежнего ``NULL``: ``NULL`` хотя бы честно не соединяется.

    Носитель ОБЪЯВЛЕН типом, а не кортежем: ``uuid, uuid`` на вызове читается
    как «какой из них какой», и перепутать их местами нечему помешать.
    """

    document_id: uuid.UUID
    interaction_id: uuid.UUID


async def record_document(
    uow: UnitOfWork,
    *,
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    content_hash: str,
    filename: str,
    mime: str,
    size_bytes: int,
) -> RecordedDocument:
    """Положить документ и его взаимодействие ОДНОЙ транзакцией.

    Возвращает ОБА идентификатора (:class:`RecordedDocument`). Строку ленты не
    пишет — её пишет шина из возвращённых обработчиком фактов, и адрес
    взаимодействия едет туда полем ``FeedFacts.source_id`` (план ``08-07``,
    ``D-08-08``).

    ``pipeline_version`` и ``parse_report`` не заполняются вовсе, и это не
    пропуск: разбора ещё не было, а версия конвейера известна только тому, кто
    разбирал (план ``08-04``). Строка-заглушка вроде ``"unparsed"`` сказала бы
    то же, что уже говорит ``parse_state = 'parsing'``, — то есть завела бы
    второй дом одного факта.
    """
    interaction_id = document_interaction_id(tenant_id, content_hash)
    cursor = await uow.execute(
        _INSERT_INTERACTION_SQL,
        (
            str(interaction_id),
            str(tenant_id),
            str(client_id),
            DOCUMENT_CHANNEL,
            DOCUMENT_DIRECTION,
            filename,
            content_hash,
        ),
    )
    if await cursor.fetchone() is None:
        # Взаимодействие уже есть — значит есть и документ, и ниже мы упрёмся в
        # его ограничение. Строку всё же находим: без неё вторая вставка
        # сослалась бы на идентификатор, которого может не быть (строка, лежащая
        # с ДРУГИМ производным идентификатором, положена до этой правки).
        cursor = await uow.execute(_EXISTING_INTERACTION_SQL, (DOCUMENT_CHANNEL, content_hash))
        row = await cursor.fetchone()
        if row is not None:
            interaction_id = uuid.UUID(str(row[0]))

    cursor = await uow.execute(
        _INSERT_DOCUMENT_SQL,
        (
            str(document_id(tenant_id, content_hash)),
            str(tenant_id),
            str(client_id),
            str(interaction_id),
            content_hash,
            filename,
            mime,
            size_bytes,
        ),
    )
    row = await cursor.fetchone()
    if row is None:
        # Ни строки ленты, ни переиндексации — и ВИДИМЫЙ исход (D-09).
        cursor = await uow.execute(_EXISTING_DOCUMENT_SQL, (content_hash,))
        existing = await cursor.fetchone()
        if existing is None:  # pragma: no cover - RLS отфильтровала бы чужого тенанта
            raise CommandRejected("документ уже загружен, но прочитать его не удалось")
        attached_at = existing[1]
        if not isinstance(attached_at, datetime):  # pragma: no cover - колонка timestamptz
            raise CommandRejected("документ уже загружен, но дата первой загрузки не прочиталась")
        found_event = existing[2]
        raise AlreadyAttached(
            uuid.UUID(str(existing[0])),
            attached_at,
            None if found_event is None else uuid.UUID(str(found_event)),
        )
    return RecordedDocument(document_id=uuid.UUID(str(row[0])), interaction_id=interaction_id)


async def client_is_visible(uow: UnitOfWork, client_id: uuid.UUID) -> bool:
    """Виден ли клиент актору транзакции.

    Отдельным чтением, а не ловлей нарушения внешнего ключа: ``SubjectNotFound``
    даёт тот же 404 и то же тело, что чтение карточки, а нарушение ключа дало бы
    500 и текст драйвера. Разницу между «нет» и «не видно» этот запрос не
    наблюдает и наблюдать не может — RLS отфильтровывает чужую строку до того,
    как её увидит ``where``.
    """
    cursor = await uow.execute(_CLIENT_SQL, (str(client_id),))
    return await cursor.fetchone() is not None


# ---------------------------------------------------------------------------
# Разбор: страницы, спаны и состояние — ОДНОЙ транзакцией (план 08-04)
# ---------------------------------------------------------------------------

#: Разделитель страниц в СКЛЕЕННОМ теле документа.
#:
#: **Склеенного тела нигде не хранится, и это решение.** Текст живёт постранично
#: в ``app.document_page`` (её комментарий говорит это дословно: «ИСХОДНИК ДЛЯ
#: ПОКАЗА, а не второй провенанс»), а склейка существует только как ПРОСТРАНСТВО
#: КООРДИНАТ: ``content_span.char_from`` отсчитывается в ней, а
#: ``document_page.char_from`` переводит координату обратно в страницу. Записать
#: склейку ещё и в ``interaction.body`` значило бы завести второй дом одного
#: текста — и первым же перепрогоном разбора (``D-17``) они разошлись бы.
#:
#: Пустая строка между страницами, а не один перевод: ``_paragraph_bounds``
#: нарезчика режет по пустой строке, и разделитель обязан быть границей абзаца —
#: иначе последний абзац страницы N и первый страницы N+1 слиплись бы в один
#: фрагмент при любой будущей нарезке склейки целиком.
PAGE_SEPARATOR: Final = "\n\n"

#: Следующий свободный ``ord`` фрагмента этого документа в активной версии.
#: ``coalesce(max(ord), -1) + 1``, а не ``count(*)`` — довод дословно тот же, что
#: у ``messenger/ingest.py::_SPAN_TAIL_SQL``: дыры в нумерации ломают счёт и не
#: ломают максимум. Версия в предикате обязательна: ``content_span`` намеренно
#: держит строки всех версий рядом (``D-17``).
_SPAN_TAIL_SQL: Final[LiteralString] = (
    "select coalesce(max(ord), -1) + 1 from public.content_span"
    " where source_id = %s and chunker_version = %s"
)

# Вставка фрагмента документа. Форма колонок та же, что у почты и мессенджера —
# чанкер ОДИН (D-11), — плюс ОДНА колонка: `page`.
#
# `source_kind` здесь ЛИТЕРАЛ 'document', в отличие от мессенджера, где он
# приезжает параметром. Довод тот же, по которому литерал 'email' законен у
# почты: канал у документа ОДИН, и параметр был бы параметром с единственным
# значением. Гейт tests/boundary/test_span_source_kind.py видит этот литерал
# разбором исходника — и именно поэтому подпись «Документ» въезжает в реестр
# ОДНИМ коммитом с этой строкой (D-16).
#
# `record_class` — литерал 'observed': фрагмент документа есть НАБЛЮДЕНИЕ, а не
# вывод (D-21). Из этого следует главное: grounding строится только по observed,
# то есть извлечённое агентом поле (план 08-10, класс `derived`) источником для
# ASK не станет — источником останется фрагмент, на который оно ссылается.
#
# `subject_id`, а НЕ `person_id`: колонка переименована ревизией 0008.
_INSERT_SPAN_SQL: Final[LiteralString] = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, page, quote, text, created_at)"
    " values (%s, %s, 'document', %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s, now())"
)

#: Страница как ИСХОДНИК ДЛЯ ПОКАЗА. ``char_from`` — начало страницы в склеенном
#: теле; без него подсветка цитаты Экрана 29 не нашла бы свою страницу, а искать
#: по тексту запрещено (``P8-14``): повторяющаяся строка подсветилась бы первым
#: вхождением.
_INSERT_PAGE_SQL: Final[LiteralString] = (
    "insert into app.document_page (tenant_id, document_id, page, char_from, text)"
    " values (%s, %s, %s, %s, %s)"
)

#: ЗАЯВКА на разбор и запись его результата ОДНИМ оператором.
#:
#: **Предикат ``parse_state = %s`` и есть ключ идемпотентности.** Он берёт
#: строчную блокировку и одновременно утверждает, что разбора ещё не было: на
#: повторной доставке второй оператор ждёт коммита первого, видит уже НЕ
#: ``parsing`` и возвращает ноль строк — то есть ни страницы, ни спана, ни
#: события не пишется. Проверка «посмотрим, разобран ли» и следом запись была бы
#: гонкой: две доставки проходят её обе.
#:
#: Оператор стоит ПЕРВЫМ в транзакции намеренно. Поставь его последним — и
#: страницы со спанами уже были бы записаны к моменту, когда выяснится, что
#: писать их не следовало.
_CLAIM_PARSE_SQL: Final[LiteralString] = (
    "update app.document"
    "   set parse_state = %s, parse_report = %s::jsonb, pipeline_version = %s"
    " where id = %s and parse_state = %s"
    " returning client_id, interaction_id, filename"
)


@dataclass(frozen=True, slots=True)
class ParseRecorded:
    """Что записал разбор. Числа — вход строки лога эксплуатации (третий дом)."""

    document_id: uuid.UUID
    client_id: uuid.UUID
    interaction_id: uuid.UUID
    filename: str
    parse_state: str
    pages_written: int
    spans_written: int


async def record_parsed_pages(
    uow: UnitOfWork,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    pages: Sequence[tuple[int, str]],
    report: Mapping[str, Any],
    parse_state: str,
) -> ParseRecorded | None:
    """Страницы, спаны, отчёт и состояние — ОДНОЙ транзакцией.

    ``None`` означает «этот документ уже разобран»: повторная доставка события —
    норма JetStream, а не отказ, и удваивать по ней страницы и спаны нельзя.
    Ключ идемпотентности — ``(document_id)`` вместе с ``parse_state``, и держит
    его предикат :data:`_CLAIM_PARSE_SQL`, а не проверка в Python.

    **Публикацию ``interaction.created`` эта функция НЕ делает**, и это не
    разделение ради разделения: событие обязано уехать в ``app.outbox`` ПОСЛЕ
    спанов и в ТОЙ ЖЕ транзакции, а порядок внутри транзакции — предмет узла.
    Спрятать его между строками этой функции значило бы сделать порядок
    ненаблюдаемым для того, кто зовёт её целиком.

    Смещения — две величины, и каждая стережёт своё, дословно по образцу
    ``messenger/ingest.py::_write_spans``:

    * ``ord_base`` бережёт ``span_id`` от коллизии. Функция заморожена и считает
      ключ ИЗ ``ord``; повтор нуля на второй странице дал бы либо конфликт
      первичного ключа, либо — что страшнее — молча потерянный фрагмент;
    * ``char_base`` бережёт координаты цитаты от съезда: нарезчик считает их от
      начала СТРАНИЦЫ, а подсветка ищет их в склеенном теле документа.

    Документ добавляет ТРЕТЬЮ величину — ``page``, — и она не смещение, а
    координата: едет прямо в кортеж значений вставки.
    """
    cursor = await uow.execute(
        _CLAIM_PARSE_SQL,
        (
            parse_state,
            json.dumps(dict(report), ensure_ascii=False),
            str(report["pipeline_version"]),
            str(document_id),
            STATE_PARSING,
        ),
    )
    claimed = await cursor.fetchone()
    if claimed is None:
        return None
    client_id = uuid.UUID(str(claimed[0]))
    interaction_id = uuid.UUID(str(claimed[1]))
    filename = str(claimed[2])

    cursor = await uow.execute(_SPAN_TAIL_SQL, (str(interaction_id), ACTIVE_CHUNKER_VERSION))
    tail = await cursor.fetchone()
    ord_base = 0 if tail is None else int(tail[0])

    char_base = 0
    spans_written = 0
    for page, text in pages:
        await uow.execute(
            _INSERT_PAGE_SQL, (str(tenant_id), str(document_id), page, char_base, text)
        )
        spans = chunk_document_page(
            source_id=interaction_id, page=page, text=text, filename=filename
        )
        for span in spans:
            ord_ = ord_base + span.ord
            await uow.execute(
                _INSERT_SPAN_SQL,
                (
                    str(span_id(interaction_id, ord_, span.chunker_version)),
                    str(tenant_id),
                    str(interaction_id),
                    ord_,
                    span.chunker_version,
                    str(client_id),
                    char_base + span.char_from,
                    char_base + span.char_to,
                    page,
                    span.quote,
                    span.text,
                ),
            )
            spans_written += 1
        ord_base += len(spans)
        char_base += len(text) + len(PAGE_SEPARATOR)

    return ParseRecorded(
        document_id=document_id,
        client_id=client_id,
        interaction_id=interaction_id,
        filename=filename,
        parse_state=parse_state,
        pages_written=len(pages),
        spans_written=spans_written,
    )


#: Пометить документ неразбираемым. ТОЙ ЖЕ заявкой, что у успеха: предикат
#: состояния — единственный ключ идемпотентности на обе ветви, и вторая его
#: форма рядом разошлась бы с первой на первой же правке.
#:
#: ``pipeline_version`` НЕ пишется намеренно: конвейер не отработал, и строка
#: на его месте была бы версией того, чего не было. NULL здесь означает ровно
#: то же, что в момент приёма, — «разбора не случилось», а отличает эти два
#: состояния ``parse_state``, у которого для этого есть отдельное значение.
_MARK_FAILED_SQL: Final[LiteralString] = (
    "update app.document"
    "   set parse_state = %s, parse_report = %s::jsonb"
    " where id = %s and parse_state = %s"
    " returning id"
)


async def mark_parse_failed(uow: UnitOfWork, *, document_id: uuid.UUID, refusal: str) -> bool:
    """Записать, что документ разобрать НЕ удалось, и назвать причину.

    Возвращает, случилась ли запись: ``False`` означает «состояние уже не
    ``parsing``», то есть повторную доставку — тот же исход и тот же ключ, что
    у :func:`record_parsed_pages`.

    Отчёт несёт машинное имя отказа, а не прозу: его читает тот, кто чинит, и
    ``format-unsupported`` ищется в журнале запросом, а «не удалось разобрать
    файл» — нет. Числа страниц здесь нули НЕ по умолчанию: разбор не состоялся,
    и считать было нечего.
    """
    report = {
        "pages_total": 0,
        "pages_with_text": 0,
        "pages_without_text": 0,
        "tables_found": 0,
        "pipeline_version": None,
        "approximate_pages": False,
        "pages_ocr": 0,
        "refusal": refusal,
    }
    cursor = await uow.execute(
        _MARK_FAILED_SQL,
        (
            STATE_FAILED,
            json.dumps(report, ensure_ascii=False),
            str(document_id),
            STATE_PARSING,
        ),
    )
    return await cursor.fetchone() is not None
