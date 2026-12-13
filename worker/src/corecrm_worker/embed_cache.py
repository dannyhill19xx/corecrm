"""Кэш эмбеддингов в Postgres: два запроса и один батч (ENGINE-04, D-12, D-31).

``EmbeddingRetriever.index()`` движка зовёт ``embed_fn`` **по одному чанку** —
батча внутри нет. Поэтому кэш здесь не оптимизация, а условие вменяемого времени
сборки: Core CRM сначала ОДНИМ запросом достаёт из Postgres все уже посчитанные
вектора, ОДНИМ батчем считает недостающие, кладёт их обратно ОДНИМ запросом — и
только потом отдаёт в ``build_index`` функцию-заглушку, для которой каждый вызов
это обращение к словарю.

Дисциплина доступа к БД перенесена из бэкенда дословно
(``corecrm/app/outbox.py``, ``corecrm/adapters/db/uow.py``):

* SQL — **литералом**, параметры отдельным аргументом. Ни одной склейки строк:
  единственный способ, которым sha256 или версия модели могли бы стать SQL, —
  это конкатенация, и её здесь нет;
* тенант-контекст — ``set_config('app.tenant_id', %s, true)``, то есть
  **транзакционно и параметризованно**. Плейн ``SET`` запрещён: он живёт до
  конца соединения и утечёт через пул в чужой запрос (``T-02-12-02``);
* вставка — ОДИН оператор на N строк. ``executemany`` дал бы N операторов на
  сервере, а склейка ``values (...), (...)`` — SQL, собранный строками.
  ``jsonb_to_recordset`` снимает оба: параметр один, оператор один.

**Что здесь НЕ кэшируется: запросы.** ``query_embed`` считается каждый раз.
Кэшировать вопрос значило бы складывать в бессрочную таблицу хэши того, что
люди спрашивают, — и получить оракул существования вопроса рядом с оракулом
существования фрагмента, ради борьбы с которым кэш и ключуется тенантом.
Экономии при этом нет: вопрос по построению новый.

**Хранится ПОЛНАЯ размерность, усечение живёт на ЧТЕНИИ (D-13).** Это не
деталь, а половина смысла Matryoshka: смена рабочей размерности не должна
требовать переэмбеддинга. Поэтому ``model_version`` строки кэша называет
ГЕОМЕТРИЮ ХРАНЕНИЯ (``…@768``), а не рабочую размерность: под одним ключом
по-прежнему не могут оказаться вектора разной геометрии (``T-02-12-03``), но
переход 768 → 256 — это попадание в кэш, а не полный промах.

Первая редакция клала в кэш усечённое и ключевала рабочей размерностью. Это
проходило все узлы воркера и падало на живом Postgres:
``check constraint "embed_cache_dim_check"``. Ограничение ревизии 0010 сделало
ровно то, ради чего написано, — назвало противоречие раньше, чем оно уехало в
поставку.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, LiteralString, Protocol

from corecrm_worker.embedder import (
    FULL_DIM,
    WORKING_DIM,
    embed_documents,
    embed_query,
    model_version,
    truncated,
)

__all__ = [
    "CACHE_COUNTERS",
    "STORED_DIM",
    "CacheCounters",
    "EmbedFns",
    "cache_version",
    "make_embed_fns",
    "set_tenant_context",
    "text_digest",
]

#: Размерность, в которой кэш ХРАНИТ (D-13). Всегда полная и только полная:
#: ревизия 0010 объявляет ``check (dim = 768)`` — то есть это не соглашение
#: между модулями, а ограничение базы.
STORED_DIM: Final = FULL_DIM


class _Connection(Protocol):
    """Ровно то, что нужно от ``psycopg.Connection``.

    Протокол, а не импорт типа: модуль не должен зависеть от того, синхронное
    соединение ему дали или обёртку пула, — а узлы получают возможность
    подставить считающую обёртку, не подделывая психопг.
    """

    def execute(self, query: LiteralString, params: Any = ..., /) -> Any: ...


#: Функции, которые ждёт ``build_index(embed_fns=...)``: документ и запрос.
EmbedFns = tuple[Callable[[str], list[float]], Callable[[str], list[float]]]


@dataclass
class CacheCounters:
    """Счётчики процесса. Читаются внутренней поверхностью (``http.py``).

    **Зачем счётчики вообще.** Узел ENGINE-04 живёт в тестах БЭКЕНДА, а его
    предмет — внутри воркера. «Строк в кэше не добавилось» и «модель не звалась»
    — РАЗНЫЕ утверждения, и второе из первого не следует: кэш мог попасть, а
    модель всё равно позваться (на запрос, на чужой текст, на повтор). Считать
    время нельзя — оно мигает от загрузки машины (прямой урок ``01-18``).
    Остаётся счётчик, и он обязан быть виден снаружи процесса.

    Счётчики живут ЗДЕСЬ, а не в ``http.py``: инкрементирует их этот модуль, а
    поверхность только показывает. Планы 02-13 и 02-14 добавят свои — тогда,
    возможно, появится общий реестр; заводить его на одном потребителе значило
    бы проектировать по одному примеру.
    """

    #: Сколько раз собирался store. Растёт на каждый ``make_embed_fns``.
    store_builds: int = 0

    #: Сколько текстов пришло на вход — до всякого кэша.
    texts_seen: int = 0

    #: Сколько нашлось в Postgres.
    cache_hits: int = 0

    #: Сколько НЕ нашлось.
    cache_misses: int = 0

    #: **Сколько текстов реально ушло в модель.** Ноль на второй сборке того же
    #: корпуса — это и есть ENGINE-04, выраженное числом.
    texts_embedded: int = 0

    #: Сколько раз позван батч модели. Один на сборку с промахами, ноль без них.
    model_batches: int = 0

    #: Сколько раз позван эмбеддер запроса. Кэшу не подчиняется по построению.
    query_embeddings: int = 0

    #: Обращения к заглушке со стороны движка: он зовёт её по одному чанку.
    #: Разрыв между этим числом и ``texts_embedded`` — это и есть выигрыш кэша.
    embedder_calls: int = 0

    #: Запросы К КЭШУ (SELECT + INSERT). Постановка тенант-контекста сюда не
    #: входит: она не растёт с N и не является обращением к кэшу.
    cache_queries: int = 0

    def snapshot(self) -> dict[str, int]:
        """Копия для представления. Ни одного текста — только числа."""
        return {
            "store_builds": self.store_builds,
            "texts_seen": self.texts_seen,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "texts_embedded": self.texts_embedded,
            "model_batches": self.model_batches,
            "query_embeddings": self.query_embeddings,
            "embedder_calls": self.embedder_calls,
            "cache_queries": self.cache_queries,
        }

    def reset(self) -> None:
        """Обнулить. Нужно узлам, а не продукту: «после рестарта» — это новый
        процесс, и подделывать его обнулением счётчиков продукт не должен."""
        for name in self.snapshot():
            setattr(self, name, 0)


#: Счётчики процесса. Один экземпляр — процесс один.
CACHE_COUNTERS: Final = CacheCounters()

#: Тенант-контекст. ``true`` третьим аргументом — это ``SET LOCAL``: значение
#: живёт до конца транзакции. Плейн ``SET`` пережил бы её и уехал бы в пул.
_SET_TENANT: Final[LiteralString] = "select set_config('app.tenant_id', %s, true)"

#: Живость контура — вторым запросом, сразу за тенантом (ревизия ``0054``, ``D-12.1-21``): та же
#: функция базы, что зовёт транзакция бэкенда. Сообщение удалённого контура, обработанное после
#: удаления, отказывает SQLSTATE ``TD002`` до первой записи (``index_state``, ``embed_cache``), а
#: сборка, поставившая тенант раньше удаления, держит строку реестра, и удаление её дожидается.
_LIVE_CONTOUR: Final[LiteralString] = "select app.assert_contour_alive(%s::uuid)"

#: Один SELECT по списку хэшей. ``= any(%s)`` вместо ``in (...)``: список
#: параметром, а не развёрнутый в текст запроса — иначе форма запроса зависела
#: бы от N и план перестраивался бы на каждой сборке.
_SELECT_CACHED: Final[LiteralString] = """
select text_sha256, vec
  from app.embed_cache
 where tenant_id = %s
   and model_version = %s
   and text_sha256 = any(%s)
"""

#: Один INSERT на N строк. ``jsonb_to_recordset`` — потому что альтернативы
#: хуже: ``executemany`` даёт N операторов, а ``values (...), (...)`` собирается
#: склейкой строк, которой в этом проекте нет нигде.
#:
#: ``on conflict do nothing``: параллельная сборка того же корпуса другим
#: процессом — не ошибка, а именно то, ради чего кэш общий. Строка уже там,
#: и она та же самая: ключ включает хэш текста и версию модели.
_INSERT_MISSING: Final[LiteralString] = """
insert into app.embed_cache (tenant_id, text_sha256, model_version, dim, vec)
select %s, decode(payload.digest, 'hex'), %s, %s, payload.vec
  from jsonb_to_recordset(%s) as payload(digest text, vec real[])
on conflict do nothing
"""


def cache_version() -> str:
    """Версия ГЕОМЕТРИИ ХРАНЕНИЯ: «модель + полная размерность».

    Именно она, а не рабочая размерность, попадает в ключ строки. Иначе переход
    768 → 256 обнулял бы кэш — то есть Matryoshka требовала бы переэмбеддинга,
    ради отказа от которого её и выбрали (D-13).

    Смена модели по-прежнему делает кэш промахом: имя модели — первая половина
    этой строки. Смена ПОЛНОЙ размерности (другая модель, другая геометрия) —
    тоже: она вторая половина.
    """
    return model_version(dim=STORED_DIM)


def text_digest(text: str) -> bytes:
    """``sha256`` текста в UTF-8. 32 байта — ровно то, что ждёт колонка.

    Хэш, а не сам текст в ключе: строка кэша не обязана содержать переписку,
    чтобы её опознать, и не содержит.
    """
    return hashlib.sha256(text.encode("utf-8")).digest()


def set_tenant_context(conn: _Connection, tenant_id: Any) -> None:
    """Поставить ``app.tenant_id`` на текущую транзакцию.

    Отдельной функцией, а не строкой внутри сборки: тенант-контекст нужен и
    читателю корпуса (план 02-13), и он обязан ставиться ОДНОЙ формой. Вторая
    форма рядом с первой — это способ, которым RLS протекает.
    """
    conn.execute(_SET_TENANT, (str(tenant_id),))
    conn.execute(_LIVE_CONTOUR, (str(tenant_id),))


def make_embed_fns(
    conn: _Connection,
    *,
    tenant_id: Any,
    texts: Sequence[str],
    dim: int = WORKING_DIM,
    embed_batch: Callable[[Sequence[str], int], list[list[float]]] | None = None,
    counters: CacheCounters | None = None,
) -> EmbedFns:
    """Подготовить вектора корпуса и вернуть пару функций для ``build_index``.

    Порядок ровно такой и другим быть не может:

    1. один ``SELECT`` по списку ``sha256`` — что уже посчитано;
    2. один батч модели — только на недостающее;
    3. один ``INSERT`` — недостающее обратно в Postgres;
    4. заглушка, для которой каждый вызов движка это обращение к словарю.

    Поменяй местами 2 и 4 — и движок позовёт модель по одному чанку.

    ``embed_batch`` инжектируется ради узлов и ради счёта обращений; продукт
    подставляет :func:`corecrm_worker.embedder.embed_documents`. Инжекция не
    отменяет счётчиков: их ведёт этот модуль, а не подставленная функция.
    """
    metrics = CACHE_COUNTERS if counters is None else counters
    batch = _default_batch if embed_batch is None else embed_batch
    # Ключ называет геометрию ХРАНЕНИЯ, а не рабочую: смена `dim` обязана быть
    # попаданием в кэш, иначе Matryoshka требует переэмбеддинга (D-13).
    version = cache_version()

    metrics.store_builds += 1
    metrics.texts_seen += len(texts)

    # Порядок сохраняем, дубликаты схлопываем: один и тот же абзац встречается в
    # корпусе дважды (пересланное письмо), и считать его дважды значило бы
    # платить моделью за то, что уже посчитано в этом же батче.
    unique: dict[bytes, str] = {}
    for text in texts:
        unique.setdefault(text_digest(text), text)

    set_tenant_context(conn, tenant_id)

    vectors: dict[bytes, list[float]] = {}
    if unique:
        rows = conn.execute(_SELECT_CACHED, (str(tenant_id), version, list(unique))).fetchall()
        metrics.cache_queries += 1
        for digest, vector in rows:
            vectors[bytes(digest)] = [float(value) for value in vector]

    metrics.cache_hits += len(vectors)
    missing = {digest: text for digest, text in unique.items() if digest not in vectors}
    metrics.cache_misses += len(missing)

    if missing:
        # Считаем и храним ПОЛНУЮ размерность — независимо от рабочей.
        computed = batch(list(missing.values()), STORED_DIM)
        metrics.model_batches += 1
        metrics.texts_embedded += len(missing)
        fresh = dict(zip(missing, computed, strict=True))
        vectors |= fresh
        conn.execute(
            _INSERT_MISSING,
            (
                str(tenant_id),
                version,
                STORED_DIM,
                _as_json_payload(fresh),
            ),
        )
        metrics.cache_queries += 1

    # Усечение — на ЧТЕНИИ и один раз на текст, а не на каждый вызов заглушки:
    # движок зовёт её по одному чанку, и усекать внутри значило бы платить
    # нормировкой 768 чисел на каждое обращение.
    working = (
        vectors
        if dim == STORED_DIM
        else {digest: truncated(vector, dim) for digest, vector in vectors.items()}
    )

    def document_vector(text: str) -> list[float]:
        """Заглушка для движка: обращение к словарю, а не к модели."""
        metrics.embedder_calls += 1
        digest = text_digest(text)
        try:
            return working[digest]
        except KeyError as unprepared:
            # ГРОМКО, а не молча посчитать. Тихий пересчёт означал бы, что
            # «вторая сборка не зовёт модель» проверяет не то: корпус, поданный
            # сюда, разошёлся бы с корпусом, который индексирует движок, и узел
            # остался бы зелёным на подмене.
            raise KeyError(
                "текст не готовился этой сборкой: корпус, поданный в make_embed_fns, "
                "разошёлся с тем, что индексирует движок"
            ) from unprepared

    def query_vector(question: str) -> list[float]:
        """Запрос считается всегда — разбор в докстроке модуля."""
        metrics.query_embeddings += 1
        return embed_query(question, dim=dim)

    return document_vector, query_vector


def _default_batch(texts: Sequence[str], dim: int) -> list[list[float]]:
    """Продуктовый батч: тот же ``embed_documents``, что меряет спайк S7.

    ``dim`` здесь всегда :data:`STORED_DIM` — усечение делает читатель. Аргумент
    оставлен, потому что подставляемый батч узлов обязан иметь ту же форму.
    """
    return embed_documents(texts, dim=dim)


def _as_json_payload(fresh: dict[bytes, list[float]]) -> Any:
    """Свежие вектора одним параметром ``jsonb``.

    Hex, а не base64: ``decode(..., 'hex')`` — штатная функция Postgres, и в
    диффе видно, что в параметре лежит хэш, а не текст.
    """
    from psycopg.types.json import Jsonb

    return Jsonb([{"digest": digest.hex(), "vec": vector} for digest, vector in fresh.items()])
