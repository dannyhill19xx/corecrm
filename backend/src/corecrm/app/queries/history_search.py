"""Обычный поиск по переписке и заметкам — вторая группа ⌘K (ASK-08, D-67…D-73).

**Это поиск без ИИ, и «без ИИ» здесь несущее.** ASK-08 требует, чтобы человек
находил текст переписки, когда ASK недоступен (D-55): без готовности индекса
движка, без модели, без воркера. Отсюда Postgres FTS с конфигурацией ``russian``
вместо BM25 движка — иначе поиск начал бы зависеть от store в памяти процесса,
который может быть не поднят вовсе.

**Границу видимости держит политика БД, а не текст этого запроса** (D-70).
RESTRICTIVE-политика ``visibility`` ревизии ``0005`` стоит на ``interaction``,
``note``, ``history_event`` и ``client``, ревизии ``0008`` — на ``content_span``.
Второго условия видимости здесь нет и быть не должно: второе место, где написан
тот же предикат, — это второе место, где он может разойтись с первым. Измерено в
плане ``01-09``: явный повтор ``app.can_see`` удорожает выборку в 2.4–4.8 раза и
не меняет план, потому что SQL-функция, читающая таблицы, не встраивается
(``hasSubLinks``).

**Пользовательский ввод идёт ТОЛЬКО параметром.** ``websearch_to_tsquery``
разбирает кавычки, минус и ``or`` сам; ``to_tsquery`` со склейкой отвечал бы
синтаксической ошибкой на первом же ``&`` — и был бы инъекцией
(``T-02-09-01``). Порт :class:`~corecrm.app.ports.UnitOfWork` объявляет
``LiteralString`` (PEP 675) именно затем, чтобы склейка была ошибкой ``mypy``, а
не потенциальной дырой.

**``ts_headline`` считается ТОЛЬКО для строк страницы.** Вырезка стоит дорого:
она разбирает документ целиком. В ``lateral`` над уже отобранной страницей
таких документов ровно столько, сколько строк увидит человек.

**Пустая выдача — одна форма на все причины** (D-18, правило 3): «ничего не
нашлось», «нашлось, но не видно» и «запрос слишком короткий» дают
:data:`_NOTHING` — дословно одно и то же. Отдельного признака «нашлось, но не
показано» нет и быть не может: он и есть оракул.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.history_feed import RECORD_BODY_SQL
from corecrm.app.queries.search import MIN_QUERY_LENGTH

__all__ = [
    "CANDIDATE_LIMIT",
    "DEFAULT_LIMIT",
    "HEADLINE_OPTIONS",
    "HISTORY_SEARCH_SQL",
    "MATCH_FUNCTION",
    "MAX_LIMIT",
    "SEARCH_CONFIG",
    "HistoryMatch",
    "HistoryMatchPage",
    "search_history",
]

#: Конфигурация текстового поиска. Та же, что в ревизии ``0009``: вектор в
#: колонке и запрос обязаны быть построены ОДНИМ словарём, иначе совпадений не
#: будет вовсе, и выглядеть это будет как «поиск ничего не находит».
SEARCH_CONFIG: Final = "russian"

#: Разделители вырезки. Не теги: тело письма — данные внешнего канала, и в фазе
#: 3 канал станет настоящим. Разбирает их в React-узлы ``SearchSnippet``
#: (план ``02-06``); вставки готовой разметки во фронтенде нет ни одной.
#:
#: ``MaxFragments=1`` — одна вырезка на строку: строка выдачи имеет объявленную
#: высоту (88px), и вторая вырезка её ломает.
HEADLINE_OPTIONS: Final = "StartSel=<<,StopSel=>>,MaxFragments=1,MaxWords=14,MinWords=6"

#: Оператор ``tsvector @@ tsquery``, помеченный ``LEAKPROOF`` ревизией ``0009``.
#: Имя объявлено здесь, а не только в миграции, потому что его знает проба
#: срывом: узел ``test_the_plan_is_index_backed`` снимает пометку и требует,
#: чтобы план перестал быть индексным. Два литерала имени разошлись бы молча —
#: проба перестала бы срывать что-либо и осталась бы зелёной.
MATCH_FUNCTION: Final = "pg_catalog.ts_match_vq(tsvector, tsquery)"

#: Сколько совпадений доезжает до ранжирования — **восьмая переменная фазы**.
#:
#: ``ORDER BY ts_rank`` по всем совпадениям стоит 773 мс на 34 287 строках
#: (``02-RESEARCH`` § Pitfall 3): GIN отдаёт совпадения, а ранжирование считает
#: ``ts_rank`` по каждому из них, и индекс тут не помогает по построению.
#: Поэтому кандидаты отсекаются ДО ранжирования — ``limit`` в CTE.
#:
#: **Отсечение идёт БЕЗ ``order by``, и это правка замером, а не небрежность.**
#: Первая редакция резала кандидатов по свежести (``occurred_at desc``), чтобы
#: набор был воспроизводим между страницами. Замер на корпусе 40 000 писем:
#: узкий запрос («приёмку», ~1 % корпуса) — 33–41 мс, широкий («монтажа»,
#: ~99 % корпуса) — **7 296–9 379 мс**. Причина механическая: ``order by``
#: обязывает прочитать ВСЕ совпадения, а RESTRICTIVE-политика вычисляет
#: ``app.can_see`` на каждом из них — 39 600 вызовов SQL-функции, которая не
#: встраивается (``hasSubLinks``). Без ``order by`` чтение останавливается на
#: :data:`CANDIDATE_LIMIT`-й строке, и цена широкого запроса перестаёт зависеть
#: от числа совпадений. Девять секунд на слово, стоящее в каждом письме, — это
#: не «медленно», это ``T-02-09-05``.
#:
#: **Цена решения названа.** Набор кандидатов широкого запроса становится
#: произвольным подмножеством совпадений: лучшая по ``ts_rank`` строка в него
#: может не попасть. Это ровно та «честная деградация на широких запросах»,
#: которую § Pitfall 3 называет второй допустимой формой; альтернатива —
#: расширение RUM в кластер заказчика, отвергнутое отдельно. На порядок выдачи
#: внутри набора это не влияет, а «Показать ещё» остаётся согласованным:
#: подмножество зависит от физического порядка строк, а не от вызова, и в
#: пределах одного вопроса человека данные не меняются.
#:
#: **Значение стартовое.** Окончательное ставит замер, и живёт оно восьмым в
#: реестре чисел (план ``02-14``, задача 1); узел
#: ``test_the_numbers_match_the_specification`` сверяет реестр с этим объявлением.
CANDIDATE_LIMIT: Final = 500

#: Потолок группы «В истории» в палитре: три строки, «Показать ещё» поднимает
#: его курсором. Число согласовано с высотой ``Command.List`` (424px) в
#: ``02-UI-SPEC`` § Экран 11 — не назначено порознь.
DEFAULT_LIMIT: Final = 3

#: Потолок страницы: ``?history_limit=1000000`` не должен становиться способом
#: выгрузить переписку одним запросом в обход курсора.
MAX_LIMIT: Final = 20

#: Разделитель внутри курсора. Ни в числе, ни в UUID не встречается.
_CURSOR_SEPARATOR: Final = "|"


class HistoryMatch(BaseModel):
    """Строка выдачи «В истории» (D-71): клиент · дата · тема · вырезка.

    **Скора здесь нет ни числом, ни признаком.** Обычный поиск честно
    показывает, ПОЧЕМУ строка нашлась, — вырезкой с подсвеченным совпадением; у
    retrieval показывать скор решено не было (D-56), и второго правила для
    второго поиска не заводится.

    ``span_id`` пуст, когда у источника нет фрагмента активной версии, в котором
    есть совпадение: индекс мог быть ещё не собран, а ASK-08 от его готовности
    не зависит. Тогда ссылка ведёт по ``event_id`` — тот же deep-link, что у
    ссылки из ответа, только без полезной нагрузки цитаты (D-69).
    """

    model_config = ConfigDict(frozen=True)

    #: Идентификатор ИСТОЧНИКА (письма или заметки). Ссылкой не является: по
    #: нему ничего не открывается, он нужен интерфейсу как ключ строки списка.
    source_id: uuid.UUID
    source_kind: str

    client_id: uuid.UUID

    #: Название клиента — то же, что в строке группы «Клиенты». Два разных имени
    #: одного клиента в одной палитре читались бы как два клиента.
    client_name: str

    #: Запись ленты, в которую ведёт строка.
    event_id: uuid.UUID
    occurred_at: datetime

    #: Заголовок строки. У письма это его тема дословно, у заметки — заголовок
    #: записи ленты: темы у заметки не существует, и придумывать её сервер права
    #: не имеет.
    title: str

    #: Вырезка ``ts_headline`` с разделителями ``<<`` / ``>>``.
    snippet: str

    #: Фрагмент активной нарезки, в котором есть совпадение. ``None`` — фрагмента
    #: нет; ссылка тогда ведёт по ``event_id``.
    span_id: uuid.UUID | None


class HistoryMatchPage(BaseModel):
    """Страница второй группы: строки и курсор. Ни одного счётчика.

    «Есть ли ещё» определяется наличием курсора, а не числом: «показано 3 из 47»
    раскрывает объём невидимого (D-18, правило 1) и запрещено на всех
    поверхностях без исключения.
    """

    model_config = ConfigDict(frozen=True)

    items: list[HistoryMatch]
    next_cursor: str | None


#: Пустая выдача. Ровно та же форма, что у непустой.
_NOTHING: Final = HistoryMatchPage(items=[], next_cursor=None)


#: Запрос поиска. Форма — ``02-RESEARCH`` § Pattern 7, с двумя правками,
#: каждая из которых стоила замера.
#:
#: **1. Кандидаты отсекаются ДО ранжирования** (:data:`CANDIDATE_LIMIT`).
#: ``ts_rank`` по всем совпадениям — это Pitfall 3 и 773 мс.
#:
#: **2. Совпадения двух таблиц объединяются ``union all``, а не ищутся двумя
#: запросами.** Порядок по ``ts_rank`` общий на обе группы источников: две
#: страницы, склеенные на стороне приложения, дали бы порядок, в котором
#: заметка всегда стоит после письма независимо от того, насколько точно она
#: отвечает на вопрос.
#:
#: **3. Запись ленты приезжает ``lateral``-соединением с ``limit 1``.** У
#: источника может быть больше одной записи ленты (правка, откат), и обычное
#: соединение размножило бы строку выдачи. Соединение ВНУТРЕННЕЕ: источник, до
#: которого нельзя дойти ссылкой, не является результатом поиска — показать его
#: значило бы показать строку, которая никуда не ведёт.
#:
#: **4. Фрагмент выбирается ПО СОВПАДЕНИЮ, а не первый попавшийся.** ``quote``
#: фрагмента прогоняется через тот же словарь; выигрывает тот, у кого выше
#: ``ts_rank``, при равенстве — меньший ``ord``. Первый фрагмент письма — это
#: «Добрый день!», и ссылка на него вела бы мимо найденного. Вектор здесь
#: считается на лету и индекса не имеет намеренно: фрагментов у страницы
#: десятки, а не десятки тысяч, и второй GIN ради этого — цена без выигрыша.
#:
#: ``source_kind`` фрагмента НЕ сравнивается с видом источника: в
#: ``content_span`` он несёт КАНАЛ (``email``, ``document``), а не имя таблицы.
#:
#: **5. Тело для вырезки берётся из ОДНОГО дома — ``RECORD_BODY_SQL``** (план
#: ``08-07``), а не списывается вторым ``coalesce(i.body, n.body, …)``. Дом
#: объявлен у ленты, потому что первый его читатель — «Показать исходник», и
#: правило там же выписано: пустая строка в ``interaction.body`` документа есть
#: ЗАГЛУШКА, а не факт. Следствие видно прямо здесь: после ``nullif`` цепочка
#: ``coalesce`` впервые доходит до ``e.body`` — то есть до заголовка строки
#: ленты, и документ приезжает в выдачу без вырезки (``D-08-14``), а не с
#: вырезкой из пустоты.
HISTORY_SEARCH_SQL: Final[LiteralString] = f"""
with q as (
  select websearch_to_tsquery('{SEARCH_CONFIG}', %(query)s) as tsq
),
candidates as (
  (select 'interaction'::text as source_kind, i.id as source_id, i.fts as fts
     from public.interaction i, q
    where i.fts @@ q.tsq
    limit %(candidates)s)
  union all
  (select 'note'::text, n.id, n.fts
     from public.note n, q
    where n.fts @@ q.tsq
    limit %(candidates)s)
),
ranked as (
  select c.source_kind, c.source_id, ts_rank(c.fts, q.tsq) as rank
    from candidates c, q
),
page as (
  select r.source_kind, r.source_id, r.rank
    from ranked r
   where %(cursor_id)s::uuid is null
      or (r.rank, r.source_id) < (%(cursor_rank)s::real, %(cursor_id)s::uuid)
   order by r.rank desc, r.source_id desc
   limit %(limit)s
),
found as (
  select p.source_kind,
         p.source_id,
         p.rank,
         e.id           as event_id,
         e.client_id    as client_id,
         e.occurred_at  as occurred_at,
         cl.legal_name  as client_name,
         coalesce(nullif(btrim(i.subject), ''), e.title) as title,
         ts_headline('{SEARCH_CONFIG}', coalesce({RECORD_BODY_SQL}, e.body, ''),
                     (select tsq from q), '{HEADLINE_OPTIONS}') as snippet,
         sp.id          as span_id
    from page p
    join lateral (
      select e.id, e.tenant_id, e.client_id, e.occurred_at, e.title, e.body
        from public.history_event e
       where e.source_kind = p.source_kind
         and e.source_id = p.source_id
       order by e.occurred_at desc, e.id desc
       limit 1
    ) e on true
    join public.client cl on cl.tenant_id = e.tenant_id and cl.id = e.client_id
    left join public.interaction i
           on p.source_kind = 'interaction'
          and i.tenant_id = e.tenant_id
          and i.id = p.source_id
    left join public.note n
           on p.source_kind = 'note'
          and n.tenant_id = e.tenant_id
          and n.id = p.source_id
    left join lateral (
      -- Соединение с ТЕКУЩЕЙ версией расшифровки (план 09-08). Перепрогон
      -- звонка кладёт новые фрагменты со сдвигом `ord` при ТОЙ ЖЕ версии
      -- нарезки, и прежние остаются рядом ради выданных ссылок. Без него ⌘K
      -- подсветил бы фрагмент расшифровки, которой на экране больше нет, —
      -- переход по строке привёл бы в звонок и не нашёл бы в нём цитаты.
      -- Источники без звука проходят: у них `c.id` приходит null.
      select s.id
        from q,
             public.content_span s
        left join app.call c
               on c.tenant_id = s.tenant_id and c.interaction_id = s.source_id
        left join app.call_transcript t
               on t.tenant_id = c.tenant_id and t.call_uuid = c.id and t.is_current
       where s.tenant_id = e.tenant_id
         and s.source_id = p.source_id
         and s.chunker_version = %(chunker_version)s
         and (c.id is null or s.ord between t.ord_from and t.ord_to)
         and to_tsvector('{SEARCH_CONFIG}', s.quote) @@ q.tsq
       order by ts_rank(to_tsvector('{SEARCH_CONFIG}', s.quote), q.tsq) desc, s.ord
       limit 1
    ) sp on true
)
select coalesce(
         jsonb_agg(to_jsonb(found) order by found.rank desc, found.source_id desc),
         '[]'::jsonb)
  from found
"""


def _encode_cursor(rank: float, source_id: uuid.UUID) -> str:
    """Позиция последней выданной строки в порядке ранжирования.

    Ранг едет в курсоре потому, что порядок задан ИМ: позиция, восстановленная
    из одного идентификатора, потребовала бы пересчёта ранга — то есть второго
    места, где написано, как считается порядок.
    """
    raw = f"{rank!r}{_CURSOR_SEPARATOR}{source_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[float, uuid.UUID]:
    """Разобрать курсор строго. Любое отклонение — :class:`InvalidCursor`.

    Молча проигнорированный курсор возвращает первую страницу, то есть выдачу,
    которая никогда не заканчивается.
    """
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as broken:
        raise InvalidCursor("курсор не является корректной строкой") from broken

    rank, separator, identifier = raw.partition(_CURSOR_SEPARATOR)
    if not separator:
        raise InvalidCursor("в курсоре нет разделителя позиции")
    try:
        source_id = uuid.UUID(identifier)
    except ValueError as broken:
        raise InvalidCursor("вторая часть курсора не идентификатор") from broken
    try:
        position = float(rank)
    except ValueError as broken:
        raise InvalidCursor("первая часть курсора не позиция ранжирования") from broken
    return position, source_id


async def search_history(
    uow: UnitOfWork,
    *,
    query: str | None,
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> HistoryMatchPage:
    """Вторая группа ⌘K: совпадения в переписке и заметках, по убыванию ранга.

    Выдача клиента, которого спрашивающий не видит, и выдача запроса, не
    нашедшего ничего, совпадают побайтово — не потому, что это проверяется, а
    потому что проверять нечего: RESTRICTIVE-политика отфильтровывает строки до
    того, как их увидит ``where``, и оба случая выполняют один и тот же SQL с
    разным параметром (D-18, правило 4).
    """
    if limit < 1:
        raise ValueError("размер страницы не может быть меньше одной строки")
    text = (query or "").strip()
    if len(text) < MIN_QUERY_LENGTH:
        return _NOTHING

    page_size = min(limit, MAX_LIMIT)
    cursor_rank: float | None = None
    cursor_id: uuid.UUID | None = None
    if cursor is not None:
        cursor_rank, cursor_id = _decode_cursor(cursor)

    result = await uow.execute(
        HISTORY_SEARCH_SQL,
        {
            "query": text,
            "candidates": CANDIDATE_LIMIT,
            # Лишняя строка — весь механизм «есть ли ещё».
            "limit": page_size + 1,
            "cursor_rank": cursor_rank,
            "cursor_id": None if cursor_id is None else str(cursor_id),
            "chunker_version": ACTIVE_CHUNKER_VERSION,
        },
    )
    row = await result.fetchone()
    raw: list[Any] = [] if row is None else list(row[0])

    has_more = len(raw) > page_size
    items = [HistoryMatch.model_validate(record) for record in raw[:page_size]]
    if not has_more or not items:
        return HistoryMatchPage(items=items, next_cursor=None)
    return HistoryMatchPage(
        items=items,
        next_cursor=_encode_cursor(float(raw[page_size - 1]["rank"]), items[-1].source_id),
    )
