"""Store на клиента: ключ, потолок слов, ленивая сборка, устаревание.

**Изоляция здесь проверяется как свойство КЛЮЧА, а не как «чужого не видно».**
Второе утверждение подделке соединения не по силам и живёт в
``backend/tests/integration/test_index_isolation.py``, где есть настоящая RLS и
настоящие два клиента. Здесь проверяется то, из-за чего изоляция вообще может
сломаться в памяти процесса: кэш, отдающий store другого ключа, и кэш, отдающий
устаревший store.

Модель не поднимается ни в одном узле: ``embed_fns`` инжектируются
детерминированной подделкой. Это не упрощение — это то же место шва, которым
пользуется продукт (``make_embed_fns`` кэша), и узел, поднимающий ONNX ради
проверки ключа, мерил бы не то.
"""

from __future__ import annotations

import hashlib
import uuid

import pytest

from corecrm_worker.corpus import CorpusDocument
from corecrm_worker.stores import (
    CHUNK_TOKENS,
    MAX_DOC_WORDS,
    OVERLAP,
    RetrievalCounters,
    StoreCache,
    build_client_store,
    counted_generation_stream,
    retrieve_fragments,
    store_key,
)

TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_TENANT = uuid.UUID("33333333-3333-4333-8333-333333333333")
CLIENT = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_CLIENT = uuid.UUID("44444444-4444-4444-8444-444444444444")


def _fake_embed(text: str) -> list[float]:
    """Детерминированный вектор из хэша. Модель не поднимается."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [byte / 255.0 for byte in digest[:16]]


FAKE_EMBED_FNS = (_fake_embed, _fake_embed)


def _doc_half(text: str) -> list[float]:
    """Вектор документа в ПЕРВОЙ половине координат."""
    return _fake_embed(text) + [0.0] * 16


def _query_half(text: str) -> list[float]:
    """Вектор запроса во ВТОРОЙ половине: косинус с документом строго ноль.

    Ортогональность здесь не трюк, а способ снять зависимость от модели: узел
    про отказ обязан проверять ВЕТО, а не то, насколько случайные хэш-вектора
    оказались похожи.
    """
    return [0.0] * 16 + _fake_embed(text)


ORTHOGONAL_EMBED_FNS = (_doc_half, _query_half)


def _doc(quote: str, *, kind: str = "email", title: str = "Сроки") -> CorpusDocument:
    return CorpusDocument(
        ref_id=str(uuid.uuid4()),
        kind=kind,
        title=title,
        text=f"{title} · 12 марта 2025 года · {quote}",
        quote=quote,
    )


CORPUS = [
    _doc("Приёмку по договору подряда закрываем до 30 апреля."),
    _doc("Счёт на предоплату выставим в понедельник, реквизиты прежние."),
    _doc("Ответственный по проекту сменился: теперь это Ольга Наумова.", kind="note"),
]


# ---------------------------------------------------------------------------
# Параметры сборки
# ---------------------------------------------------------------------------


def test_the_window_step_is_the_whole_chunk_because_overlap_is_zero() -> None:
    """Шаг окна равен ``chunk_tokens``: перекрытие ноль и задано ЯВНО.

    Дефолт движка — 32, и он сузил бы шаг молча: порог потери ``quote`` это
    ШАГ (``chunk_tokens - overlap``), а не ``chunk_tokens``. Проверяется
    построенный ОБЪЕКТ, а не текст вызова — подмена дефолта в движке
    покраснела бы здесь, а grep по исходнику её бы не заметил.
    """
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS)

    assert OVERLAP == 0
    assert store.overlap == 0, store.overlap
    assert store.chunk_tokens == CHUNK_TOKENS
    assert MAX_DOC_WORDS == CHUNK_TOKENS - OVERLAP


def test_every_chunk_keeps_its_quote() -> None:
    """Ни один документ не породил двух окон (Pitfall 4).

    Движок молча роняет ``quote`` в ``None``, если документ не уложился в одно
    окно, — и человеку тогда показывается augmented-строка вместо его
    собственного письма. Отказ тихий, поэтому проверяется прямо.
    """
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS)

    assert len(store.chunks) == len(CORPUS)
    assert all(chunk.quote is not None for chunk in store.chunks), [
        chunk.id for chunk in store.chunks if chunk.quote is None
    ]


def test_a_document_over_the_ceiling_is_refused_before_the_index_is_built() -> None:
    """Канарейка потолка: документ сверх шага окна — отказ, а не два окна.

    Это не защитное программирование. Потолок слов объявлен в ДВУХ местах —
    у чанкера бэкенда (``MAX_WORDS_PER_SPAN``) и здесь, — и согласие чисел
    стережёт узел бэкенда. Если они разойдутся, документ приедет длиннее
    окна, ``quote`` обнулится у всех чанков документа, и обнаружится это на
    экране пользователя. Отказ переводит тихую потерю в громкую.
    """
    too_wide = CorpusDocument(
        ref_id=str(uuid.uuid4()),
        kind="email",
        title="Длинное",
        text=" ".join(["слово"] * (MAX_DOC_WORDS + 1)),
        quote="слово",
    )

    with pytest.raises(ValueError, match="потолк"):
        build_client_store([*CORPUS, too_wide], embed_fns=FAKE_EMBED_FNS)


def test_a_document_exactly_at_the_ceiling_is_accepted() -> None:
    """Граница включительная: ровно потолок — одно окно и живая цитата.

    Без этой половины отказ выше мог бы стоять на шаг раньше, и корпус терял
    бы законные абзацы молча.
    """
    at_ceiling = CorpusDocument(
        ref_id=str(uuid.uuid4()),
        kind="email",
        title="Ровно",
        text=" ".join(["слово"] * MAX_DOC_WORDS),
        quote="слово",
    )

    store = build_client_store([at_ceiling], embed_fns=FAKE_EMBED_FNS)
    assert len(store.chunks) == 1
    assert store.chunks[0].quote is not None


# ---------------------------------------------------------------------------
# Ключ и кэш
# ---------------------------------------------------------------------------


def test_the_key_carries_the_tenant_and_the_whole_chain() -> None:
    """``TENANT-02``. Ключ store — пара, а вторая её половина — СКОУП.

    Клиентские идентификаторы уникальны, но полагаться на это значило бы
    сделать изоляцию тенантов следствием генератора UUID.

    Цепочка объединений входит в ключ целиком (``D-10-25``, исход 1), и это
    рубеж, а не деталь: звенья выбирает ВИДИМОСТЬ спрашивающего на стороне
    бэкенда, поэтому одиночный ключ отдал бы store, собранный вместе с
    поглощённой карточкой, тому, кто её видеть не должен.
    """
    assert store_key(TENANT, [CLIENT]) != store_key(OTHER_TENANT, [CLIENT])
    assert store_key(TENANT, [CLIENT]) != store_key(TENANT, [OTHER_CLIENT])
    assert store_key(TENANT, [CLIENT]) == store_key(str(TENANT), [str(CLIENT)])
    assert store_key(TENANT, [CLIENT]) != store_key(TENANT, [CLIENT, OTHER_CLIENT]), (
        "карточка и её цепочка дали ОДИН ключ: спрашивающий, видящий только "
        "сохранённую карточку, получил бы индекс, собранный вместе с поглощённой"
    )
    assert store_key(TENANT, [CLIENT, OTHER_CLIENT]) != store_key(TENANT, [OTHER_CLIENT, CLIENT]), (
        "порядок звеньев потерян: цепочка приходит детерминированной, и два "
        "разных скоупа обязаны давать два разных ключа"
    )


def test_the_cache_never_hands_out_a_store_of_another_key() -> None:
    """Кэш отдаёт ровно свой ключ. Промах — это ``None``, а не «похожий»."""
    cache = StoreCache(max_size=4)
    entry = cache.remember(
        store_key(TENANT, [CLIENT]),
        store=build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS),
        epoch=1,
        chunk_count=len(CORPUS),
        skipped_without_client=0,
        build_seconds=0.0,
    )

    assert cache.get(store_key(TENANT, [CLIENT]), epoch=1) is entry
    assert cache.get(store_key(TENANT, [OTHER_CLIENT]), epoch=1) is None
    assert cache.get(store_key(OTHER_TENANT, [CLIENT]), epoch=1) is None


def test_a_stale_epoch_is_a_miss_and_the_entry_is_dropped() -> None:
    """D-30. Store с устаревшим epoch не отдаётся и не остаётся лежать.

    Отдать его значило бы ответить по истории, которой уже нет, — и человек
    не отличил бы этого от «модель не нашла».
    """
    cache = StoreCache(max_size=4)
    key = store_key(TENANT, [CLIENT])
    cache.remember(
        key,
        store=build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS),
        epoch=1,
        chunk_count=len(CORPUS),
        skipped_without_client=0,
        build_seconds=0.0,
    )

    assert cache.get(key, epoch=2) is None
    assert len(cache) == 0, "устаревший store остался занимать память"


def test_the_cache_evicts_the_least_recently_used() -> None:
    """LRU, а не «первый попавшийся»: спрошенный недавно переживает сборку соседа."""
    cache = StoreCache(max_size=2)
    keys = [store_key(TENANT, [uuid.uuid4()]) for _ in range(3)]
    for key in keys[:2]:
        cache.remember(
            key,
            store=build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS),
            epoch=1,
            chunk_count=len(CORPUS),
            skipped_without_client=0,
            build_seconds=0.0,
        )

    assert cache.get(keys[0], epoch=1) is not None  # первый снова свежий
    cache.remember(
        keys[2],
        store=build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS),
        epoch=1,
        chunk_count=len(CORPUS),
        skipped_without_client=0,
        build_seconds=0.0,
    )

    assert cache.get(keys[1], epoch=1) is None, "вытеснен не самый давний"
    assert cache.get(keys[0], epoch=1) is not None
    assert cache.get(keys[2], epoch=1) is not None


def test_dropping_a_key_leaves_the_neighbours_alone() -> None:
    """Полная пересборка одного клиента не роняет store'ы остальных (ENGINE-05)."""
    cache = StoreCache(max_size=4)
    mine, neighbour = store_key(TENANT, [CLIENT]), store_key(TENANT, [OTHER_CLIENT])
    for key in (mine, neighbour):
        cache.remember(
            key,
            store=build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS),
            epoch=1,
            chunk_count=len(CORPUS),
            skipped_without_client=0,
            build_seconds=0.0,
        )

    cache.drop(mine)

    assert cache.get(mine, epoch=1) is None
    assert cache.get(neighbour, epoch=1) is not None


# ---------------------------------------------------------------------------
# Извлечение фрагментов
# ---------------------------------------------------------------------------


def test_retrieval_returns_ref_ids_of_the_indexed_documents() -> None:
    """Наружу уезжает ``ref_id``, а не текст: резолвит его тот, у кого есть БД."""
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS)

    hits = retrieve_fragments(store, "Когда закрываем приёмку?", top_k=3)

    assert hits, "top-k пуст — узел был бы вакуумным"
    known = {document.ref_id for document in CORPUS}
    assert {hit["ref_id"] for hit in hits} <= known
    for hit in hits:
        assert set(hit) == {"ref_id", "kind", "title", "score"}
        assert isinstance(hit["score"], float)


def test_retrieval_does_not_call_the_model() -> None:
    """Метрики retrieval считаются БЕЗ генерации (D-25).

    Счётчик обращений к модели — накопительный на процесс, поэтому здесь
    сравнивается ПРИРОСТ. Что счётчик вообще считает, доказывает соседний
    узел: иначе «ноль обращений» было бы выполнено сломанным счётчиком.
    """
    counters = RetrievalCounters()
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS, counters=counters)

    before = counters.generation_calls
    retrieve_fragments(store, "Когда закрываем приёмку?", top_k=3, counters=counters)

    assert counters.generation_calls == before == 0
    assert counters.retrievals == 1
    assert counters.index_builds == 1


def test_the_generation_seam_is_counted() -> None:
    """Счётчик модели не вакуумен: через шов он растёт.

    Без этого узла утверждение «retrieval не звал модель» выполнялось бы
    счётчиком, который не считает ничего. Модель здесь не поднимается —
    движок принимает подставленный поток (``injected=``).
    """
    counters = RetrievalCounters()
    stream = counted_generation_stream(injected=lambda *_a, **_k: iter(["ок"]), counters=counters)

    assert counters.generation_calls == 0, "шов посчитал ПОСТРОЕНИЕ, а не вызов"
    produced = list(stream("system", "context", "question", 16))

    assert produced == ["ок"]
    assert counters.generation_calls == 1


def test_without_a_floor_the_hybrid_cannot_abstain_at_all() -> None:
    """**Измеренный факт, а не ожидание:** отбор ``score > 0`` под RRF не отсекает НИЧЕГО.

    RRF считает по РАНГУ: худший чанк корпуса всё равно получает
    ``w / (k0 + n) > 0``. Значит фильтр «счёт больше нуля», на котором стоит
    отказ у BM25-only, под гибридом не срабатывает никогда — право сказать «не
    знаю» исчезает вместе с переходом на гибрид (Pitfall 9, и то же измерено
    самим движком: abstain precision 0.667 → 0.000).

    **Утверждение осталось верным и после того, как план 02-14 поставил порог**
    — потому что оно про ОТСУТСТВИЕ порога. Изменилось другое: чем именно
    восстанавливается отказ. Прежняя редакция обещала, что его вернёт
    ``dense_abstain_floor``, переданный движку; замер показал, что сам по себе
    он этого не делает, и рабочее вето теперь стоит в
    :func:`retrieve_fragments`. Разбор и числа —
    ``tests/test_retrieval.py::test_the_engine_floor_alone_does_not_restore_the_refusal``
    и ``02-SPIKE-S-Q4.md § Порог отказа``.
    """
    store = build_client_store(CORPUS, embed_fns=ORTHOGONAL_EMBED_FNS)

    hits = retrieve_fragments(store, "zzzz qqqq wwww", top_k=3)

    assert hits, "фильтр по знаку внезапно сработал — перечитать min_scores движка"
    assert all(hit["score"] > 0 for hit in hits), hits


def test_the_engine_floor_is_a_lever_only_when_bm25_found_nothing() -> None:
    """``dense_abstain_floor`` доезжает до движка — и там срабатывает УСЛОВНО.

    **Узел переписан планом 02-14 по замеру, а не ослаблен.** Прежнее имя было
    ``test_the_floor_is_the_lever_that_restores_the_refusal``, и оно обещало
    больше, чем механизм даёт: ``service/rag.py`` ставит
    ``min_scores = [1e-9, floor]``, а ``HybridRetriever`` считает вето
    КОНЪЮНКЦИЕЙ — «ни одна компонента не набрала своего порога». Значит порог
    dense решает что-либо ТОЛЬКО когда у BM25 ноль совпадений.

    Здесь это условие выполнено искусственно: «zzzz qqqq wwww» не делит с
    корпусом ни одного слова, а вектора документа и запроса ортогональны по
    построению. **На живых вопросах оно не выполняется**: у 36 контрольных
    неотвечаемых вопросов корпуса сида BM25 top-1 равен 4.82–5.28, нулевых нет
    ни одного. Поэтому продуктовый отказ держит вето по магнитуде в
    :func:`retrieve_fragments`, а этот узел свидетельствует о шве движка — и
    только о нём.
    """
    store = build_client_store(CORPUS, embed_fns=ORTHOGONAL_EMBED_FNS, dense_abstain_floor=0.5)

    assert retrieve_fragments(store, "zzzz qqqq wwww", top_k=3) == []
    # И обратная сторона: осмысленный вопрос порог не роняет.
    assert retrieve_fragments(store, "Когда закрываем приёмку?", top_k=3) != []


def test_the_counters_are_numbers_and_only_numbers() -> None:
    """Снимок счётчиков уезжает на поверхность — в нём не должно быть текста."""
    counters = RetrievalCounters()
    snapshot = counters.snapshot()

    assert snapshot, "снимок пуст — проверять было бы нечего"
    for name, value in snapshot.items():
        assert isinstance(name, str)
        assert isinstance(value, int), f"{name} отдаётся типом {type(value).__name__}"
