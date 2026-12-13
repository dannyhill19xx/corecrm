"""Корпус клиента: активная версия, только наблюдаемое, пропущенное сосчитано.

**Что проверяется здесь и что — в бэкенде.** Здесь проверяется ФОРМА запроса и
формы объектов: какие предикаты стоят в тексте, какие параметры уезжают на
сервер, во что превращается строка. Поведение на настоящих данных под настоящей
RLS живёт в ``backend/tests/integration/test_index_corpus.py`` — оттуда видно то,
чего подделка соединения не покажет никогда: политики, гранты и то, что запрос
вообще выполняется.

Разделение не косметическое. Узел, подделавший соединение, зелен и тогда, когда
запрос не проходит политику: именно так план ``02-12`` получил зелёный воркер и
``CheckViolation`` на живом Postgres. Поэтому здесь нет ни одного утверждения
вида «чужого не видно» — такое утверждение подделке не по силам.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from corecrm_worker.config import ACTIVE_CHUNKER_VERSION
from corecrm_worker.corpus import (
    OBSERVED,
    TENANT_SCOPE,
    CorpusDocument,
    corpus_for,
)

TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
CLIENT = uuid.UUID("22222222-2222-4222-8222-222222222222")

#: Поглощённая карточка — второе звено цепочки объединений (``D-10-25``).
OTHER_CLIENT = uuid.UUID("33333333-3333-4333-8333-333333333333")


class _FakeConn:
    """Соединение-подделка: записывает запросы и отдаёт заготовленные строки.

    Ровно то, что нужно для проверки ФОРМЫ. Ничего про политики она не знает и
    знать не может — поэтому и утверждений про политики здесь нет.
    """

    def __init__(self, *, spans: list[tuple[Any, ...]], skipped: int = 0) -> None:
        self.spans = spans
        self.skipped = skipped
        self.calls: list[tuple[str, Any]] = []
        self._rows: list[tuple[Any, ...]] = []
        self._one: tuple[Any, ...] | None = None
        self.guc: dict[str, str] = {}

    def execute(self, query: str, params: Any = None, /) -> _FakeConn:
        normalized = " ".join(query.split())
        self.calls.append((normalized, params))
        if normalized.startswith("select set_config('app.tenant_id'"):
            self.guc["app.tenant_id"] = str(params[0])
        elif normalized.startswith("select set_config('app.visibility_scope'"):
            self.guc["app.visibility_scope"] = str(params[0])
        elif normalized.startswith("select current_setting"):
            self._one = (
                self.guc.get("app.tenant_id", ""),
                self.guc.get("app.visibility_scope", ""),
            )
        elif "from public.interaction" in normalized:
            self._one = (self.skipped,)
        elif "from public.content_span" in normalized:
            self._rows = list(self.spans)
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._one


def _span_row(
    *,
    span_id: uuid.UUID | None = None,
    kind: str = "email",
    quote: str = "Приёмку закрываем до 30 апреля.",
    text: str = "Сроки · 12 марта 2025 года · Приёмку закрываем до 30 апреля.",
    title: str = "Сроки",
) -> tuple[Any, ...]:
    return (span_id or uuid.uuid4(), kind, quote, text, title)


def test_the_query_asks_for_the_active_version_and_only_it() -> None:
    """Версия нарезки уезжает ПАРАМЕТРОМ и равна активной (D-05).

    Разойдись это число с бэкендом — store оказался бы пуст при зелёном
    прогоне; согласие чисел стережёт узел бэкенда
    ``test_chunker_version_agreement.py``, а здесь проверяется, что воркер
    действительно спрашивает именно его.
    """
    conn = _FakeConn(spans=[_span_row()])
    corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    span_calls = [
        (query, params) for query, params in conn.calls if "from public.content_span" in query
    ]
    assert len(span_calls) == 1, span_calls
    query, params = span_calls[0]
    assert ACTIVE_CHUNKER_VERSION in params, params
    assert "chunker_version = %s" in query, query


def test_the_record_class_filter_stands_at_the_entrance() -> None:
    """``ASK-07``: класс записи фильтруется ЗАПРОСОМ, а не ответом.

    Отсеивать ``derived`` после retrieval поздно: вывод модели лексически
    ближе к вопросу, чем первоисточник, и он уже вытеснил бы факт из top-k.
    """
    conn = _FakeConn(spans=[_span_row()])
    corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    query = next(q for q, _ in conn.calls if "from public.content_span" in q)
    assert f"record_class = '{OBSERVED}'" in query, query


def test_the_scope_of_the_read_is_the_chain_of_one_client() -> None:
    """Ключ чтения — КАРТОЧКА со своей цепочкой, а не тенант (``TENANT-02``, D-08).

    Именно этот предикат делает изоляцию свойством ЗАПРОСА, а не фильтра
    поверх общего котла.

    Предикат стал массивом планом ``10-25`` (``D-10-25``, исход 1): история
    поглощённой карточки остаётся на ней физически, и вопрос о сохранённой
    отвечал бы по половине архива. Список приходит СНАРУЖИ — воркер видит весь
    тенант и, разрешив цепочку сам, собрал бы её полную (``ACCESS-05``).
    """
    conn = _FakeConn(spans=[_span_row()])
    corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT, OTHER_CLIENT])

    query, params = next((q, p) for q, p in conn.calls if "from public.content_span" in q)
    assert "subject_id = any(%s::uuid[])" in query, query
    scope = next(value for value in params if isinstance(value, list))
    assert scope == [str(CLIENT), str(OTHER_CLIENT)], (
        f"скоуп корпуса разошёлся с названной цепочкой: {scope}. Звено, "
        f"потерянное здесь, стало бы половиной архива в ответе"
    )


def test_both_gucs_are_transactional_and_parameterised() -> None:
    """``T-02-13-03``. Контекст ставится ``set_config(..., true)``, значением-параметром.

    Плейн ``SET`` пережил бы транзакцию и уехал бы в пул в чужой запрос, а
    склейка значения в текст запроса была бы инъекцией в самое чувствительное
    место контура.
    """
    conn = _FakeConn(spans=[_span_row()])
    corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    settings = [(q, p) for q, p in conn.calls if q.startswith("select set_config")]
    assert len(settings) == 2, settings
    for query, params in settings:
        assert query.endswith(", true)"), query
        assert "%s" in query, query
        assert params, "значение уехало не параметром"

    assert conn.guc["app.tenant_id"] == str(TENANT)
    assert conn.guc["app.visibility_scope"] == TENANT_SCOPE


def test_the_context_is_read_back_because_autocommit_would_swallow_it() -> None:
    """Читаем ПОСТАВЛЕННОЕ обратно — иначе автокоммит съел бы контекст молча.

    ``set_config(..., true)`` действует до конца ТРАНЗАКЦИИ. На соединении с
    ``autocommit=True`` каждый запрос — своя транзакция, поэтому контекст
    исчезает сразу после постановки, а следующий запрос выполняется без него:
    ``visibility_scope`` пуст ⇒ ``app.can_see`` отказывает ⇒ store пуст, и
    прогон при этом зелёный. Проверка обратным чтением превращает этот отказ в
    громкий.
    """
    conn = _FakeConn(spans=[_span_row()])
    corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    assert any(q.startswith("select current_setting") for q, _ in conn.calls)


def test_a_swallowed_context_is_a_loud_refusal() -> None:
    """Пустой ``visibility_scope`` после постановки — отказ, а не пустой корпус."""

    class _Amnesiac(_FakeConn):
        def execute(self, query: str, params: Any = None, /) -> _FakeConn:
            result = super().execute(query, params)
            self.guc.clear()  # как автокоммит: контекст не пережил запрос
            if " ".join(query.split()).startswith("select current_setting"):
                self._one = ("", "")
            return result

    conn = _Amnesiac(spans=[_span_row()])
    with pytest.raises(RuntimeError, match="контекст"):
        corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])


def test_a_span_becomes_the_document_the_engine_expects() -> None:
    """Документ движка: ``text``/``quote``/``ref_id``/``kind``/``title``.

    ``ref_id`` — идентификатор спана строкой: по нему ответ ведёт в ленту, и он
    же уникален по построению, поэтому дедуп ``links`` по ``(kind, ref_id)`` не
    схлопнет два разных спана.
    """
    span_id = uuid.uuid4()
    conn = _FakeConn(spans=[_span_row(span_id=span_id)])

    corpus = corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    assert corpus.chunk_count == 1
    document = corpus.documents[0]
    assert isinstance(document, CorpusDocument)
    assert document.ref_id == str(span_id)
    engine_doc = document.as_engine_doc()
    assert set(engine_doc) == {"text", "quote", "ref_id", "kind", "title"}
    assert engine_doc["quote"] == "Приёмку закрываем до 30 апреля."
    assert engine_doc["kind"] == "email"


def test_the_skipped_letters_are_counted_and_returned() -> None:
    """D-10: пропущенное возвращается ЧИСЛОМ рядом с числом чанков.

    Класть письмо без карточки некуда — tenant-store в этой фазе не строится
    (D-08). Но молчаливый пропуск это ровно тот дефект, где «дырявая история»
    неотличима от «модель не нашла».
    """
    conn = _FakeConn(spans=[_span_row(), _span_row()], skipped=3)

    corpus = corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])

    assert corpus.chunk_count == 2
    assert corpus.skipped_without_client == 3

    query = next(q for q, _ in conn.calls if "from public.interaction" in q)
    assert "client_id is null" in query, query
    assert f"record_class = '{OBSERVED}'" in query, query


def test_an_empty_corpus_is_zero_documents_and_not_an_error() -> None:
    """Клиент без переписки — пустой корпус, а не отказ.

    Отказ здесь означал бы, что вопрос о новом клиенте ломает продукт; пустой
    корпус означает «нечего показать», и это правильный ответ.
    """
    conn = _FakeConn(spans=[])
    corpus = corpus_for(conn, tenant_id=TENANT, client_ids=[CLIENT])
    assert corpus.documents == ()
    assert corpus.chunk_count == 0
