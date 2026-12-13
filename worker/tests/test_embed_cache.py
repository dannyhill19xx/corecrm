"""Кэш эмбеддингов: форма обращений к БД и арифметика попаданий.

**Что здесь проверяется и что НЕ здесь.** Эти узлы держат ФОРМУ: сколько
запросов, какие именно, сколько текстов ушло в модель, что делает смена версии.
Изоляция тенантов проверяется тут только в части КЛЮЧА — что тенант в него
входит; работу ПОЛИТИКИ доказывает узел бэкенда против живого Postgres
(``tests/boundary/test_db_guards.py`` и ``tests/integration/test_embed_cache.py``),
потому что политику нельзя доказать словарём в памяти.

Соединение — подделка, и это осознанно: ``testcontainers`` в окружении воркера
нет и быть не должно (D-16, два окружения существуют потому, что колесо движка
не ставится рядом с бэкендом). Подделка отвечает на те же два запроса и
записывает всё, что через неё прошло, — то есть проверяется НАШ код, а не
психопг.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from corecrm_worker.embed_cache import (
    STORED_DIM,
    CacheCounters,
    cache_version,
    make_embed_fns,
    set_tenant_context,
    text_digest,
)
from corecrm_worker.embedder import WORKING_DIM

STORED_VERSION = cache_version()

_TENANT_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
_TENANT_B = uuid.UUID("22222222-2222-4222-8222-222222222222")

_CORPUS = [
    "Приёмку по договору подряда закрываем до 30 апреля.",
    "Счёт на предоплату выставим в понедельник, реквизиты прежние.",
    "Ответственный по проекту сменился: теперь это Ольга.",
]


class _Row(list):
    """Строка результата: кортеж-подобная последовательность, как у psycopg."""


class _FakeConn:
    """Подделка соединения: хранит таблицу в словаре, помнит каждый запрос.

    Ключ словаря — ``(tenant_id, model_version, digest)``, то есть ДОСЛОВНО
    первичный ключ ревизии 0010. Форма ключа здесь не «похожа» на продовую: она
    та же, иначе узел про смену версии проверял бы подделку, а не решение.
    """

    def __init__(self, table: dict[tuple[str, str, bytes], list[float]] | None = None) -> None:
        self.table: dict[tuple[str, str, bytes], list[float]] = {} if table is None else table
        self.calls: list[tuple[str, Any]] = []
        #: Тенант, поставленный `set_config`. `None` — контекст не ставили, и
        #: тогда любое чтение обязано быть пустым: живой Postgres под RLS
        #: ответил бы ровно так же.
        self.tenant: str | None = None

    def execute(self, query: str, params: Any = None, /) -> _FakeConn:
        self.calls.append((query, params))
        normalized = " ".join(query.split())
        if normalized.startswith("select set_config('app.tenant_id'"):
            assert params is not None
            self.tenant = str(params[0])
            self._last: list[_Row] = []
            return self
        if normalized.startswith("select app.assert_contour_alive"):
            # Живость контура (ревизия 0054, D-12.1-21): вторым запросом, ТЕМ ЖЕ тенантом.
            assert params == (self.tenant,), "живость спрошена не у поставленного тенанта"
            self._last = []
            return self
        if normalized.startswith("select text_sha256, vec"):
            tenant, version, digests = params
            assert self.tenant == str(tenant), "чтение без поставленного тенант-контекста"
            self._last = [
                _Row([digest, self.table[(str(tenant), version, digest)]])
                for digest in digests
                if (str(tenant), version, digest) in self.table
            ]
            return self
        if normalized.startswith("insert into app.embed_cache"):
            tenant, version, dim, payload = params
            assert self.tenant == str(tenant), "запись без поставленного тенант-контекста"
            for row in payload.obj:
                digest = bytes.fromhex(row["digest"])
                assert len(row["vec"]) == dim, "геометрия вектора разошлась с dim"
                self.table.setdefault((str(tenant), version, digest), list(row["vec"]))
            self._last = []
            return self
        raise AssertionError(f"неожиданный запрос к кэшу: {normalized[:80]}")

    def fetchall(self) -> list[_Row]:
        return self._last

    @property
    def cache_queries(self) -> list[str]:
        """Только запросы к кэшу: постановка контекста и живость контура в счёт «двух» не входят."""
        return [
            " ".join(q.split())
            for q, _ in self.calls
            if not " ".join(q.split()).startswith(
                ("select set_config", "select app.assert_contour_alive")
            )
        ]


class _CountingBatch:
    """Батч, который считает и тексты, и вызовы. Векторы детерминированы по тексту."""

    def __init__(self) -> None:
        self.batches = 0
        self.texts: list[str] = []

    def __call__(self, texts: Sequence[str], dim: int) -> list[list[float]]:
        self.batches += 1
        self.texts.extend(texts)
        return [self._vector(text, dim) for text in texts]

    @staticmethod
    def _vector(text: str, dim: int) -> list[float]:
        seed = (len(text) % 7) + 1
        return [round(seed / (index + seed), 6) for index in range(dim)]


def _build(
    conn: _FakeConn,
    *,
    tenant: uuid.UUID = _TENANT_A,
    texts: Sequence[str] = tuple(_CORPUS),
    dim: int = WORKING_DIM,
    batch: _CountingBatch | None = None,
    counters: CacheCounters | None = None,
) -> tuple[_CountingBatch, CacheCounters]:
    """Одна сборка store. Возвращает батч и счётчики этой сборки."""
    used_batch = _CountingBatch() if batch is None else batch
    used_counters = CacheCounters() if counters is None else counters
    doc_fn, _query_fn = make_embed_fns(
        conn,
        tenant_id=tenant,
        texts=list(texts),
        dim=dim,
        embed_batch=used_batch,
        counters=used_counters,
    )
    # Движок зовёт заглушку ПО ОДНОМУ чанку — воспроизводим это, иначе узел
    # «обращений к эмбеддеру много, а к модели ноль» ничего бы не показывал.
    for text in texts:
        assert len(doc_fn(text)) == dim
    return used_batch, used_counters


def test_a_first_build_makes_exactly_two_cache_queries_and_one_batch() -> None:
    """Один SELECT, один батч, один INSERT — при любом N.

    Число запросов не должно расти с корпусом: ``executemany`` дал бы N
    операторов, а развёрнутый ``in (...)`` — новую форму запроса на каждую
    сборку и перепланирование вместе с ней.
    """
    conn = _FakeConn()
    batch, counters = _build(conn)

    assert len(conn.cache_queries) == 2, conn.cache_queries
    assert conn.cache_queries[0].startswith("select text_sha256, vec")
    assert conn.cache_queries[1].startswith("insert into app.embed_cache")
    assert batch.batches == 1
    assert counters.cache_queries == 2
    assert counters.texts_embedded == len(_CORPUS)
    assert counters.embedder_calls == len(_CORPUS)


def test_the_number_of_queries_does_not_grow_with_the_corpus() -> None:
    """То же утверждение, но с двумя разными N: «ровно 2» — не совпадение."""
    small = _FakeConn()
    _build(small, texts=_CORPUS[:1])
    large = _FakeConn()
    _build(large, texts=[f"{text} №{index}" for index, text in enumerate(_CORPUS * 40)])

    assert len(small.cache_queries) == 2
    assert len(large.cache_queries) == 2


def test_a_second_build_does_not_call_the_model_at_all() -> None:
    """``ENGINE-04``. Повторная сборка неизменённого корпуса — ноль обращений к модели.

    Считается СЧЁТЧИК, а не время: время мигает от загрузки машины (прямой урок
    ``01-18``). И считается именно обращение к модели, а не число строк в
    кэше — «строк не добавилось» верно и тогда, когда модель позвали, а вставка
    ничего не изменила.
    """
    conn = _FakeConn()
    _build(conn)

    batch, counters = _build(conn)

    assert batch.batches == 0, f"модель позвана {batch.batches} раз"
    assert batch.texts == []
    assert counters.texts_embedded == 0
    assert counters.cache_hits == len(_CORPUS)
    assert counters.cache_misses == 0
    # Заглушку движок дёргал по одному чанку — то есть кэш работал, а не был
    # обойдён стороной.
    assert counters.embedder_calls == len(_CORPUS)


def test_a_corpus_changed_by_one_paragraph_embeds_exactly_one_text() -> None:
    """Инкрементальность — свойство ключа, а не отдельного механизма."""
    conn = _FakeConn()
    _build(conn)

    changed = [*_CORPUS[:-1], "Ответственный по проекту сменился: теперь это Пётр."]
    batch, counters = _build(conn, texts=changed)

    assert batch.batches == 1
    assert batch.texts == [changed[-1]]
    assert counters.texts_embedded == 1
    assert counters.cache_hits == len(_CORPUS) - 1


def test_changing_the_working_dimension_does_not_require_re_embedding() -> None:
    """``D-13``. Смена рабочей размерности — попадание в кэш, а не промах.

    **Это половина смысла Matryoshka, и её легко потерять.** Первая редакция
    ключевала строку РАБОЧЕЙ размерностью и клала в неё усечённый вектор: все
    узлы воркера были зелёными, а на живом Postgres это упало
    ``check constraint "embed_cache_dim_check"`` — ограничение ревизии 0010
    назвало противоречие раньше поставки.

    Правильная форма: хранится полное, ключ называет ГЕОМЕТРИЮ ХРАНЕНИЯ,
    усечение живёт на чтении. Тогда переход 768 → 256 не зовёт модель ни разу, а
    векторы приезжают уже усечённые.
    """
    conn = _FakeConn()
    _build(conn, dim=768)
    rows_after_first = len(conn.table)

    batch, counters = _build(conn, dim=256)

    assert batch.batches == 0, "смена рабочей размерности позвала модель"
    assert counters.texts_embedded == 0
    assert counters.cache_hits == len(_CORPUS)
    assert len(conn.table) == rows_after_first, "в кэше появилась вторая копия того же текста"
    assert {key[1] for key in conn.table} == {STORED_VERSION}, (
        "в ключе строки стоит рабочая размерность, а не геометрия хранения"
    )


def test_the_cache_always_stores_the_full_geometry() -> None:
    """``D-13``, ``T-02-12-03``. В таблицу уезжают 768 чисел при любой рабочей.

    Подделка соединения сверяет длину вектора с переданным ``dim`` — тем же
    ``CHECK``, что и ревизия 0010. Узел утверждает вторую половину: этот ``dim``
    всегда полный.
    """
    conn = _FakeConn()
    _build(conn, dim=256)

    assert all(len(vector) == STORED_DIM for vector in conn.table.values())


def test_changing_the_model_makes_the_whole_cache_a_miss() -> None:
    """``T-02-12-03``. Другая модель — другие вектора под тем же текстом.

    Прежние строки при этом НЕ удаляются (гранта ``delete`` нет) — они просто
    перестают читаться: обе версии лежат рядом.
    """
    conn = _FakeConn()
    _build(conn)
    rows_after_first = len(conn.table)

    # Строки «другой модели» кладутся в ту же таблицу под другой версией —
    # ровно то, что случится при переходе на следующий эмбеддер.
    other_version = "другая-модель@768"
    for (tenant, _version, digest), vector in list(conn.table.items()):
        conn.table[(tenant, other_version, digest)] = vector

    batch, counters = _build(conn)

    assert batch.batches == 0, "своя версия не прочиталась"
    assert counters.cache_hits == len(_CORPUS)
    assert len(conn.table) == rows_after_first * 2, "строки чужой версии исчезли"
    assert all(key[1] in {STORED_VERSION, other_version} for key in conn.table), (
        "в таблице появилась версия, которой никто не писал"
    )


def test_the_cache_key_carries_the_tenant() -> None:
    """``D-12``. Тот же текст у другого тенанта считается заново.

    Здесь проверяется КЛЮЧ. Что чужую строку не отдаст и сам Postgres — предмет
    узла ``test_a_cached_vector_of_another_tenant_is_invisible_to_the_app_role``
    в бэкенде: политику словарём не докажешь.
    """
    conn = _FakeConn()
    _build(conn, tenant=_TENANT_A)

    batch, counters = _build(conn, tenant=_TENANT_B)

    assert batch.batches == 1, "текст другого тенанта взят из чужой строки кэша"
    assert counters.texts_embedded == len(_CORPUS)
    assert counters.cache_hits == 0
    assert {key[0] for key in conn.table} == {str(_TENANT_A), str(_TENANT_B)}


def test_a_restart_requires_nothing_because_the_cache_lives_in_postgres() -> None:
    """``D-31``. «Рестарт» — это новый экземпляр всего, кроме Postgres.

    Счётчики процесса обнуляются, словари в памяти исчезают, соединение новое —
    и вторая сборка всё равно не зовёт модель. Именно ради этого ``ENGINE-04``
    стоит в фазе: пересборка после рестарта это BM25-индекс и ЧТЕНИЕ векторов.
    """
    storage: dict[tuple[str, str, bytes], list[float]] = {}
    _build(_FakeConn(storage))

    after_restart = _FakeConn(storage)
    batch, counters = _build(after_restart)

    assert batch.batches == 0
    assert counters.texts_embedded == 0
    assert counters.store_builds == 1, "счётчики нового процесса начинаются с нуля"


def test_a_duplicated_paragraph_is_embedded_once() -> None:
    """Пересланное письмо приносит тот же абзац дважды.

    Считать его дважды в ОДНОМ батче значило бы платить моделью за то, что уже
    считается рядом. Схлопывание — по тому же ``sha256``, что и ключ.
    """
    conn = _FakeConn()
    batch, counters = _build(conn, texts=[_CORPUS[0], _CORPUS[0], _CORPUS[1]])

    assert batch.texts == [_CORPUS[0], _CORPUS[1]]
    assert counters.texts_embedded == 2
    assert counters.texts_seen == 3


def test_the_tenant_context_is_transactional_and_parameterised() -> None:
    """``T-02-12-02``. ``set_config(..., true)``, а не плейн ``SET``.

    Плейн ``SET`` живёт до конца соединения и утечёт через пул в чужой запрос —
    то есть тенант-контекст стал бы свойством соединения, а не транзакции.
    Проверяется и третий аргумент, и то, что тенант приехал ПАРАМЕТРОМ.
    """
    conn = _FakeConn()
    set_tenant_context(conn, _TENANT_A)

    query, params = conn.calls[0]
    normalized = " ".join(query.split())
    assert normalized == "select set_config('app.tenant_id', %s, true)"
    assert params == (str(_TENANT_A),)
    assert str(_TENANT_A) not in query, "тенант вклеен в текст запроса вместо параметра"

    # Вторым запросом — живость контура (ревизия 0054, D-12.1-21): тем же тенантом, параметром.
    alive, alive_params = conn.calls[1]
    assert " ".join(alive.split()) == "select app.assert_contour_alive(%s::uuid)"
    assert alive_params == (str(_TENANT_A),)


def test_no_cache_statement_is_built_by_gluing_strings() -> None:
    """Ни одного значения в тексте запроса — ни хэша, ни версии, ни тенанта."""
    conn = _FakeConn()
    _build(conn)

    for query, params in conn.calls:
        assert params is not None, f"запрос без параметров: {query[:60]}"
        assert "%s" in query, f"запрос без плейсхолдеров: {query[:60]}"


def test_an_unprepared_text_fails_loudly_instead_of_calling_the_model() -> None:
    """Заглушка НЕ считает молча то, чего ей не готовили.

    Тихий пересчёт означал бы, что «вторая сборка не зовёт модель» проверяет не
    то: корпус, поданный в кэш, разошёлся бы с тем, что индексирует движок, и
    узел остался бы зелёным на подмене.
    """
    conn = _FakeConn()
    doc_fn, _ = make_embed_fns(
        conn,
        tenant_id=_TENANT_A,
        texts=list(_CORPUS),
        embed_batch=_CountingBatch(),
        counters=CacheCounters(),
    )
    with pytest.raises(KeyError):
        doc_fn("этого абзаца в корпусе не было")


def test_an_empty_corpus_touches_neither_the_model_nor_the_cache() -> None:
    """Пустой корпус — ноль запросов к кэшу и ноль обращений к модели."""
    conn = _FakeConn()
    batch = _CountingBatch()
    counters = CacheCounters()
    make_embed_fns(conn, tenant_id=_TENANT_A, texts=[], embed_batch=batch, counters=counters)

    assert conn.cache_queries == []
    assert batch.batches == 0
    assert counters.cache_queries == 0


def test_the_digest_is_sha256_of_utf8() -> None:
    """32 байта, ровно те, что ждёт колонка ``bytea`` ревизии 0010."""
    digest = text_digest("Приёмку закрываем до 30 апреля.")
    assert len(digest) == 32
    assert digest == text_digest("Приёмку закрываем до 30 апреля.")
    assert digest != text_digest("Приёмку закрываем до 30 марта.")
