"""Store на клиента: изоляция ключом, ленивая сборка, LRU (``TENANT-02``, D-28).

**Фильтр ``domain`` движка НЕ используется, и это решение, а не пропуск.**
``retrieve_and_pack`` применяет его ПОСЛЕ ``store.retrieve_scored(question,
k=20)`` — то есть чужие чанки успевают попасть в окно и вытеснить свои ещё до
того, как фильтр сработает. Один общий store с фильтром выглядит упрощением
(«зачем двести индексов, если можно один?») ровно до того момента, когда
становится дырой: ответ по клиенту А оказывается собран из переписки клиента Б,
и заметить это может только тот, кто узнает чужой текст. Поэтому изоляция здесь
— свойство КЛЮЧА: ``(tenant_id, client_id)``, и корпус читается предикатом
запроса (:mod:`corecrm_worker.corpus`), а не отсеивается после.

Тот же вывод — в ``02-RESEARCH.md § Anti-Patterns`` дословно: «фильтровать чужие
чанки после ``retrieve_scored(k=20)``».

**Сборка ленивая (D-28).** Клиентский store маленький — сотни чанков, — а
строить двести store'ов большого профиля, из которых спросят один, значит
тратить CPU в конкуренции с моделью. Первое ожидание оплачивается один раз на
клиента; сколько оно стоит на самом деле, меряет спайк ``S-lat``.

**Рестарт воркера ничего не требует (D-31).** LRU живёт в памяти процесса, но
вектора — в Postgres (``ENGINE-04``), поэтому пересборка после рестарта это
BM25-индекс и чтение векторов, а не переэмбеддинг.

Движок зовётся через :mod:`corecrm_worker.engine_contract` — единственную точку
импорта во всём продукте. ``build_index`` приезжает оттуда под именем
``build_context_store``.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from corecrm_worker.corpus import CorpusDocument
from corecrm_worker.engine_contract import build_context_store, make_generation_stream

__all__ = [
    "CHUNK_TOKENS",
    "MAX_DOC_WORDS",
    "OVERLAP",
    "RETRIEVAL_COUNTERS",
    "SCOPE_SEPARATOR",
    "STORE_CACHE",
    "ClientStore",
    "EmbedFns",
    "RetrievalCounters",
    "StoreCache",
    "StoreKey",
    "build_client_store",
    "counted_generation_stream",
    "dense_top_score",
    "retrieve_fragments",
    "store_key",
]

#: Объект движка. Типом он не приезжает: у ``ramcrusher-engine`` нет ни
#: аннотаций, ни ``py.typed`` — объявленная граница
#: (``worker/pyproject.toml``, ``[[tool.mypy.overrides]]``). Псевдоним нужен,
#: чтобы намерение читалось в подписи, а не терялось в голом ``Any``.
ContextStore = Any

#: Пара функций, которую ждёт ``build_index(embed_fns=…)``: документ и запрос.
#: Ту же пару отдаёт ``corecrm_worker.embed_cache.make_embed_fns``.
EmbedFns = tuple[Callable[[str], list[float]], Callable[[str], list[float]]]

#: Разделитель звеньев цепочки внутри ключа. Вертикальная черта, а не запятая
#: и не пробел: в каноническом представлении UUID её не бывает, значит склейка
#: ОБРАТИМА и два разных скоупа не могут дать один ключ.
SCOPE_SEPARATOR: Final = "|"

#: Ключ store. Строки, а не UUID: ключ приходит и из HTTP-запроса, и из кода, и
#: две формы одного ключа означали бы два разных store'а на одного клиента.
#:
#: Вторая строка — не «клиент», а СКОУП: звенья цепочки объединений, склеенные
#: знаком, которого в UUID быть не может (разбор — у :func:`store_key`).
StoreKey = tuple[str, str]

#: Размер окна движка в СЛОВАХ (``ContextStore`` режет по ``text.split()``).
CHUNK_TOKENS: Final = 512

#: Перекрытие окон. Ноль задан ЯВНО, а не взят дефолтом 32 — `overlap=0` в
#: вызове ниже. Порог, за которым движок молча роняет ``quote`` в ``None``, —
#: это ШАГ окна (``chunk_tokens - overlap``), и дефолт сузил бы его с 512 до
#: 480, не изменив ни строки в этом файле.
OVERLAP: Final = 0

#: Потолок слов в одном документе. Ровно шаг окна: документ, который в него не
#: уложился, породит два окна, и ``quote`` обнулится у ОБОИХ (Pitfall 4).
#:
#: Согласие с потолком чанкера (``MAX_WORDS_PER_SPAN = 400`` плюс до сорока слов
#: augmentation) — предмет узла бэкенда ``test_chunker_version_agreement.py``.
#: Здесь стоит канарейка на случай, если числа всё-таки разойдутся.
MAX_DOC_WORDS: Final = CHUNK_TOKENS - OVERLAP

#: Сколько клиентских store'ов держать в памяти. Число небольшое намеренно:
#: store — это ещё и вектора чанков в RAM, а профиль поставки ≥16 ГиБ уже занят
#: моделью. Вытесненный store перестраивается лениво и дёшево (``ENGINE-04``:
#: вектора приезжают из Postgres, а не из модели).
DEFAULT_CACHE_SIZE: Final = 32


@dataclass
class RetrievalCounters:
    """Счётчики процесса вокруг store и движка.

    Живут рядом со счётчиками кэша эмбеддингов
    (``corecrm_worker.embed_cache.CacheCounters``), а не внутри них: у тех один
    владелец — кэш, у этих другой — store. Оба снимка объединяет внутренняя
    поверхность, и это единственное место, где они встречаются.

    **Зачем счётчик обращений к МОДЕЛИ в плане, который ничего не генерирует.**
    ``D-25`` требует, чтобы retrieval-метрики считались БЕЗ генерации, и это
    утверждение обязано быть наблюдаемым, а не декларативным. Наблюдать его
    можно ровно одним способом: считать вызовы и требовать ноль. Чтобы
    требование не было выполнено сломанным счётчиком, есть узел
    ``tests/test_stores.py::test_the_generation_seam_is_counted``, который
    доказывает, что через шов счётчик РАСТЁТ.
    """

    #: Сколько раз строился store — включая пересборки.
    index_builds: int = 0

    #: Сколько сборок было ПОЛНЫМИ пересборками по требованию (``ENGINE-05``).
    index_rebuilds: int = 0

    #: Сколько раз store отдался из LRU без сборки.
    index_cache_hits: int = 0

    #: Сколько раз store не нашёлся или устарел и был собран заново.
    index_cache_misses: int = 0

    #: Сколько раз извлекались фрагменты.
    retrievals: int = 0

    #: **Сколько раз позвана генерация.** Ноль на пути retrieval-метрик — это и
    #: есть ``D-25``, выраженное числом.
    generation_calls: int = 0

    def snapshot(self) -> dict[str, int]:
        """Копия для представления. Ни одного текста — только числа."""
        return {
            "index_builds": self.index_builds,
            "index_rebuilds": self.index_rebuilds,
            "index_cache_hits": self.index_cache_hits,
            "index_cache_misses": self.index_cache_misses,
            "retrievals": self.retrievals,
            "generation_calls": self.generation_calls,
        }

    def reset(self) -> None:
        """Обнулить. Нужно узлам, а не продукту: «после рестарта» — это новый
        процесс, и подделывать его обнулением счётчиков продукт не должен."""
        for name in self.snapshot():
            setattr(self, name, 0)


#: Счётчики процесса. Один экземпляр — процесс один.
RETRIEVAL_COUNTERS: Final = RetrievalCounters()


@dataclass(frozen=True, slots=True)
class ClientStore:
    """Собранный store вместе с тем, что о нём надо знать снаружи."""

    key: StoreKey
    store: ContextStore

    #: Значение ``app.index_state.epoch`` НА МОМЕНТ СБОРКИ. Сравнение с текущим
    #: — единственный признак устаревания (``D-30``).
    epoch: int
    chunk_count: int
    skipped_without_client: int
    built_at: datetime
    build_seconds: float


def store_key(tenant_id: Any, client_ids: Sequence[Any]) -> StoreKey:
    """Ключ store. **Тенант входит в ключ, а не подразумевается.**

    Клиентские идентификаторы уникальны, но полагаться на это значило бы
    сделать изоляцию тенантов следствием генератора UUID, а не решением.

    **Вторая половина ключа — ЦЕПОЧКА ОБЪЕДИНЕНИЙ, а не одна карточка**
    (``D-10-25``, исход 1). Корпус собирается по всем её звеньям, и звенья эти
    выбраны ВИДИМОСТЬЮ СПРАШИВАЮЩЕГО на стороне бэкенда. Оставь ключ одиночным
    — и два спрашивающих с разной видимостью делили бы один store: тот, кто
    видит только сохранённую карточку, получил бы индекс, собранный вместе с
    поглощённой, и ответ с цитатой из неё. Ключ — единственное место, где это
    различие вообще может быть выражено: изоляция здесь свойство КЛЮЧА
    (докстрока модуля), а не фильтра после retrieval.

    Порядок звеньев несущий: цепочка приходит детерминированной (корень, потом
    поглощённые по глубине и идентификатору), поэтому один и тот же скоуп даёт
    один и тот же ключ. Пересортировать его здесь значило бы завести второе
    правило порядка рядом с первым.

    **Одиночная карточка передаётся СПИСКОМ из одного элемента, и упрощения
    «либо строка, либо список» здесь нет намеренно.** Два способа назвать один
    скоуп — это два ключа на один store, то есть ровно тот дефект, против
    которого написана первая строка докстроки модуля.
    """
    return (str(tenant_id), SCOPE_SEPARATOR.join(str(item) for item in client_ids))


def build_client_store(
    documents: Sequence[CorpusDocument],
    *,
    embed_fns: EmbedFns | None = None,
    dense_abstain_floor: float | None = None,
    counters: RetrievalCounters | None = None,
) -> ContextStore:
    """Собрать store клиента.

    ``dense_abstain_floor`` пробрасывается, но значения здесь не получает:
    порог — предмет плана ``02-14``, и он выводится из абсолютных уровней
    косинуса ТОЙ конфигурации эмбеддера, которая будет в поставке
    (``02-SPIKE-S7.md`` § Результат 1). Число, поставленное здесь по вкусу, до
    того замера было бы вторым объявлением того же порога.
    """
    metrics = RETRIEVAL_COUNTERS if counters is None else counters
    _refuse_documents_over_the_ceiling(documents)
    metrics.index_builds += 1
    return build_context_store(
        [document.as_engine_doc() for document in documents],
        chunk_tokens=CHUNK_TOKENS,
        # Ноль ЯВНО. Дефолт движка — 32, и он сузил бы шаг окна молча.
        overlap=OVERLAP,
        embed_fns=embed_fns,
        dense_abstain_floor=dense_abstain_floor,
    )


def _refuse_documents_over_the_ceiling(documents: Iterable[CorpusDocument]) -> None:
    """Отказать, если документ не уложится в одно окно.

    Отказ, а не ``assert``: ``assert`` снимается ключом ``-O``, а свойство,
    которое он охраняет, продуктовое — человеку показывается augmented-строка
    вместо его собственного письма, и ни один тест этого не увидит.
    """
    for document in documents:
        words = len(document.text.split())
        if words > MAX_DOC_WORDS:
            raise ValueError(
                f"документ {document.ref_id} длиннее окна: {words} слов при потолке "
                f"{MAX_DOC_WORDS} (chunk_tokens={CHUNK_TOKENS}, overlap={OVERLAP}). "
                "Такой документ движок режет на два окна и обнуляет quote у обоих — "
                "то есть человеку показывается augmentation вместо его письма. "
                "Резать обязан чанкер (corecrm.app.chunking), а не store."
            )


class StoreCache:
    """LRU клиентских store'ов. Ключ — ``(tenant_id, client_id)``.

    Не ``functools.lru_cache``: нужно уметь выбрасывать запись по УСТАРЕВАНИЮ
    (``epoch``) и по требованию (полная пересборка, ``ENGINE-05``), а
    ``lru_cache`` умеет только «забыть всё».
    """

    def __init__(self, *, max_size: int = DEFAULT_CACHE_SIZE) -> None:
        if max_size < 1:
            raise ValueError("размер LRU не может быть меньше одного store")
        self._max_size = max_size
        self._entries: OrderedDict[StoreKey, ClientStore] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def keys(self) -> tuple[StoreKey, ...]:
        """Ключи в порядке от давнего к недавнему. Для наблюдения, не для логики."""
        return tuple(self._entries)

    def get(self, key: StoreKey, *, epoch: int) -> ClientStore | None:
        """Свежий store по ключу — или ``None``.

        Устаревший не просто не отдаётся: он ВЫБРАСЫВАЕТСЯ. Оставить его
        лежать значило бы держать в памяти историю, которой уже нет, и ждать,
        пока LRU когда-нибудь вытеснит её сам.
        """
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.epoch != epoch:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return entry

    def remember(
        self,
        key: StoreKey,
        *,
        store: ContextStore,
        epoch: int,
        chunk_count: int,
        skipped_without_client: int,
        build_seconds: float,
    ) -> ClientStore:
        """Положить собранный store и вернуть запись о нём."""
        entry = ClientStore(
            key=key,
            store=store,
            epoch=epoch,
            chunk_count=chunk_count,
            skipped_without_client=skipped_without_client,
            built_at=datetime.now(UTC),
            build_seconds=build_seconds,
        )
        self._entries[key] = entry
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_size:
            self._entries.popitem(last=False)
        return entry

    def drop(self, key: StoreKey) -> None:
        """Забыть один store. Соседи не трогаются."""
        self._entries.pop(key, None)


#: LRU процесса. Один на процесс — как и модель, и по той же причине.
STORE_CACHE: Final = StoreCache()


def get_or_build(
    cache: StoreCache,
    key: StoreKey,
    *,
    epoch: int,
    build: Callable[[], tuple[ContextStore, int, int]],
    rebuild: bool = False,
    counters: RetrievalCounters | None = None,
) -> tuple[ClientStore, bool]:
    """Свежий store из кэша или собранный заново. Второе значение — «собрали».

    Флаг возвращается, а не выводится из счётчиков, потому что от него зависит
    ЗАПИСЬ состояния индекса: ``built_at`` обязано означать «когда построен», а
    не «когда спросили», и запись на каждый вопрос сделала бы колонку
    бессмысленной.

    ``rebuild=True`` — **штатная операция** (``ENGINE-05``), а не отладочный
    крючок: индекс это расходуемое производное от Postgres, и полная пересборка
    обязана быть тем, что можно сделать в любой момент, не меняя ответов.

    ``build`` возвращает ``(store, chunk_count, skipped_without_client)``.
    Замыкание, а не аргументы: читать корпус — дело вызывающего, у которого есть
    соединение, а кэш про БД знать не должен.
    """
    metrics = RETRIEVAL_COUNTERS if counters is None else counters
    if rebuild:
        cache.drop(key)
        metrics.index_rebuilds += 1
    else:
        cached = cache.get(key, epoch=epoch)
        if cached is not None:
            metrics.index_cache_hits += 1
            return cached, False

    metrics.index_cache_misses += 1
    started = time.perf_counter()
    store, chunk_count, skipped = build()
    elapsed = time.perf_counter() - started
    entry = cache.remember(
        key,
        store=store,
        epoch=epoch,
        chunk_count=chunk_count,
        skipped_without_client=skipped,
        build_seconds=elapsed,
    )
    return entry, True


def dense_top_score(store: ContextStore) -> Callable[[str], float] | None:
    """Функция «максимум dense-магнитуды для этого вопроса» — или ``None``.

    ``None`` означает, что store не гибридный (собран без ``embed_fns``): у
    BM25-only отказ уже работает по знаку счёта, и вето ему не нужно.

    **Читается ТОТ ЖЕ объект, который сравнивает с порогом сам движок**
    (``HybridRetriever.scores`` берёт ``raw`` у своих ``parts``). Считать
    косинус рядом значило бы завести вторую реализацию dense-ретривала и мерить
    её, а не продуктовую. Форма ``parts`` — часть контракта движка, и её сторожит
    ``tests/test_engine_contract.py``, а не надежда.
    """
    parts = getattr(getattr(store, "retriever", None), "parts", None)
    if not parts or len(parts) < 2:
        return None
    dense = parts[1][0]

    def _top(question: str) -> float:
        scores = dense.scores(question)
        return float(max(scores)) if scores else 0.0

    return _top


def retrieve_fragments(
    store: ContextStore,
    question: str,
    *,
    top_k: int = 5,
    counters: RetrievalCounters | None = None,
    dense_floor: float | None = None,
) -> list[dict[str, Any]]:
    """Top-k фрагментов: ``ref_id``, ``kind``, ``title``, ``score``.

    **На пути ОТВЕТА это вето отказа и счётчик — и ничего больше.** Порядок,
    который здесь возвращается, адресом ссылки не является: событие ``sources``
    собирается из карты промпта (``generate.retrieve_for_answer`` →
    ``NumberedContext.refs``), потому что человек кликает по тому, из чего
    писала модель. Два списка ``ref_id`` из двух разных вызовов ретривала — это
    два ответа на вопрос «куда ведёт ``[2]``», и расходились они систематически:
    порядок блоков промпта это порядок ПЛОТНОСТИ после рюкзака, а здесь —
    порядок релевантности (замер: порядок совпал на 2 якорях из 12, ``CR-01``).

    Собственный предмет функции при этом не изменился: ``/internal/store/retrieve``
    остаётся источником retrieval-МЕТРИК (``D-25``, ``02-13``), и recall там
    по-прежнему меряется на порядке ``retrieve_scored``. Эта метрика корректна и
    после правки — но она больше НЕ описывает порядок блоков промпта, и это
    записано здесь, а не оставлено читателю.

    **Наружу уезжают идентификаторы, а не текст.** Резолвит их тот, у кого есть
    база: узел бэкенда сверяет ожидаемую цитату с ``content_span.text``
    запросом. Отдать текст отсюда значило бы отдать содержимое переписки через
    поверхность, которая создавалась ради чисел.

    **Зовётся ``retrieve_scored``, а не ``retrieve_and_pack``, и это важно для
    метрики.** ``retrieve_and_pack`` вдобавок к retrieval укладывает результат
    в бюджет контекста рюкзаком и режет до ``rerank_top``. Метрика, снятая
    после укладки, мерила бы рюкзак: фрагмент, найденный первым и выброшенный
    бюджетом, читался бы как «retrieval не нашёл». Бюджет — предмет плана
    ``02-14``, и мерить его надо там же, где он ставится.

    **Отбор ``score > 0`` под гибридом не отсекает ничего, и отказ держит не
    он.** Под RRF счёт считается по рангу, поэтому худший чанк корпуса всё равно
    получает ``w / (k0 + n) > 0`` — фильтр по знаку, на котором стоял отказ у
    BM25-only, под гибридом не срабатывает никогда (измерено самим движком:
    abstain precision 0.667 → 0.000). Сам отбор остаётся: он работает у
    BM25-only store (без ``embed_fns``).

    **Вето по dense-магнитуде — здесь, и это правка ЗАМЕРОМ (план 02-14).**
    ``dense_abstain_floor`` движка сам по себе отказа не восстанавливает:
    ``service/rag.py`` ставит ``min_scores = [1e-9, floor]``, а
    ``HybridRetriever`` считает вето КОНЪЮНКЦИЕЙ — «ни одна компонента не набрала
    своего порога». То есть отказ требует, чтобы у BM25 не нашлось НИ ОДНОГО
    лексического совпадения. Замер на нашем корпусе (профиль ``large``,
    36 неотвечаемых вопросов): BM25 top-1 у них **4.82–5.28**, нулевых — **0 из
    36**, поэтому вето движка не срабатывает НИ ПРИ КАКОМ значении порога, от
    0.0 до 0.8. Разбор — ``02-SPIKE-S-Q4.md § Порог отказа``.

    Почему у движка так и почему у нас иначе: его собственный комментарий
    называет причину — на ЕГО корпусе распределения перекрывались («answerable
    0.197-0.715, unanswerable 0.189-0.558»), и одна dense-магнитуда их не
    разделяла. На нашем корпусе с USER2-base они **не перекрываются**:
    отвечаемые 0.6963–0.8139, неотвечаемые 0.5199–0.5329, разрыв 0.1634. Это
    ровно тот случай, ради которого ``D-24`` требует мерить порог на своём
    корпусе, а не брать движковый: чужим оказался не только порог, но и правило.

    Цена названа: вопрос с сильным лексическим совпадением и слабым
    семантическим теперь получает отказ. На корпусе сида таких нет (BM25 и dense
    согласны на всех 54 вопросах), а доля ложных отказов — измеряемая, не
    блокирующая величина (``D-20``). Решением владельца от 2026-08-16 (план
    ``02-29``) она такой и осталась: порога у неё нет вовсе, она печатается
    распределением рядом с тремя блокирующими числами.
    """
    metrics = RETRIEVAL_COUNTERS if counters is None else counters
    metrics.retrievals += 1

    if dense_floor is not None:
        top = dense_top_score(store)
        if top is not None and top(question) < dense_floor:
            return []

    hits: list[dict[str, Any]] = []
    for chunk, score in store.retrieve_scored(question, k=top_k):
        if score <= 0:
            continue
        hits.append(
            {
                "ref_id": str(chunk.ref_id or ""),
                "kind": str(chunk.kind or ""),
                "title": str(chunk.title or ""),
                "score": round(float(score), 6),
            }
        )
    return hits


# ---------------------------------------------------------------------------
# Шов генерации: объявлен здесь, потому что здесь живут счётчики движка
# ---------------------------------------------------------------------------


def counted_generation_stream(
    *,
    injected: Callable[..., Iterable[str]] | None = None,
    cfg: Any = None,
    counters: RetrievalCounters | None = None,
) -> Callable[..., Iterable[str]]:
    """Поток генерации, считающий ВЫЗОВЫ, а не построения.

    **Единственный путь воркера к генерации.** Планы ``02-14`` и ``02-15``
    обязаны звать это, а не ``make_generation_stream`` напрямую: иначе
    утверждение «retrieval не звал модель» перестанет быть наблюдаемым в тот
    день, когда генерация появится, и никто этого не заметит — узел останется
    зелёным.

    Считаются именно вызовы: ``make_stream_fn`` только ВОЗВРАЩАЕТ функцию, и
    счётчик на нём означал бы «сколько раз мы приготовились генерировать».

    Модуль ему не родной, и это названо, а не спрятано: генерации в этой фазе
    нет, а счётчик нужен уже сейчас. Когда у генерации появится свой модуль
    (``02-14``), шов переезжает туда вместе со своим узлом.
    """
    metrics = RETRIEVAL_COUNTERS if counters is None else counters
    inner = make_generation_stream(injected=injected, cfg=cfg)

    def stream(*args: Any, **kwargs: Any) -> Iterable[str]:
        metrics.generation_calls += 1
        # Приведение явное: движок без аннотаций, и `Any` отсюда утёк бы в
        # подпись обёртки, сделав её обещание типом без содержания.
        produced: Iterable[str] = inner(*args, **kwargs)
        return produced

    return stream
