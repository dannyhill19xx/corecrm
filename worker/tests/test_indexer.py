"""Состояние индекса: форма запросов инвалидации и записи (D-30, ENGINE-05).

Как и в ``test_corpus.py``, здесь проверяется ФОРМА: какие предикаты стоят в
тексте, какие параметры уезжают на сервер, какой скоуп и какая аудитория
пишутся. Поведение на живом Postgres — ``backend/tests/integration/test_index_rebuild.py``:
только там видно, что ``on conflict`` действительно попадает в первичный ключ, а
``update ... from`` действительно двигает watermark.

Разделение то же и по той же причине: подделка соединения зелена и тогда, когда
запрос не проходит политику.
"""

from __future__ import annotations

import uuid
from typing import Any

from corecrm_worker.config import ACTIVE_CHUNKER_VERSION
from corecrm_worker.indexer import (
    CLIENT_SCOPE,
    TENANT_SCOPE_FORBIDDEN,
    USER_AUDIENCE,
    current_epoch,
    outbox_watermark,
    record_build,
    refresh_epoch_from_outbox,
)

TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
CLIENT = uuid.UUID("22222222-2222-4222-8222-222222222222")


class _FakeConn:
    """Соединение-подделка: записывает запросы и отдаёт заготовленные строки."""

    def __init__(self, *, state: tuple[Any, ...] | None = None, watermark: int | None = None):
        self.state = state
        self.watermark = watermark
        self.calls: list[tuple[str, Any]] = []
        self._one: tuple[Any, ...] | None = None

    def execute(self, query: str, params: Any = None, /) -> _FakeConn:
        normalized = " ".join(query.split())
        self.calls.append((normalized, params))
        if normalized.startswith("select set_config"):
            self._one = None
        elif normalized.startswith("select max(o.id)") or normalized.startswith("select max(id)"):
            self._one = (self.watermark,)
        elif normalized.startswith("update app.index_state"):
            self._one = None
        elif normalized.startswith("select epoch"):
            self._one = self.state
        else:
            self._one = None
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._one


def _query(conn: _FakeConn, needle: str) -> tuple[str, Any]:
    return next((q, p) for q, p in conn.calls if needle in q)


def test_the_scope_written_is_the_client_and_the_audience_is_the_user() -> None:
    """``D-08``/``D-20``. Пишется ``scope_kind='client'`` и ``audience='user'``.

    Оба значения ставятся ЯВНО, хотя у ``audience`` есть умолчание ``'agent'``.
    Умолчание тут работает в опасную сторону: агентское состояние, записанное
    молча, прочиталось бы как пользовательское, а ``audience`` входит в
    первичный ключ намеренно — контекст агента и контекст вопроса человека это
    два разных вызова, а не два фильтра поверх одного пути.
    """
    conn = _FakeConn()

    record_build(
        conn,
        tenant_id=TENANT,
        client_id=CLIENT,
        epoch=3,
        watermark_outbox_id=17,
        chunk_count=42,
        skipped_without_client=1,
        embed_model_version="deepvk/USER2-base@768",
        engine_version="0.1.2",
        chunker_version=ACTIVE_CHUNKER_VERSION,
    )

    query, params = _query(conn, "insert into app.index_state")
    assert CLIENT_SCOPE in params, params
    assert USER_AUDIENCE in params, params
    assert TENANT_SCOPE_FORBIDDEN not in params, (
        "в состояние индекса уехал tenant-скоуп — D-08 нарушен"
    )
    assert "on conflict" in query, query


def test_a_repeated_build_does_not_reset_the_epoch() -> None:
    """``on conflict`` обновляет числа сборки, но НЕ ``epoch``.

    Epoch — это то, что растёт снаружи: от записи через шину и от загрузчика
    сида. Сборка, затирающая его своим значением, отменяла бы инвалидацию,
    случившуюся ПОКА она шла, — то есть store, собранный по устаревшему корпусу,
    объявлял бы себя свежим.
    """
    conn = _FakeConn()
    record_build(
        conn,
        tenant_id=TENANT,
        client_id=CLIENT,
        epoch=3,
        watermark_outbox_id=17,
        chunk_count=42,
        skipped_without_client=0,
        embed_model_version="m",
        engine_version="e",
        chunker_version=ACTIVE_CHUNKER_VERSION,
    )

    query, _ = _query(conn, "insert into app.index_state")
    conflict = query.split("do update set", 1)[1]
    assert "epoch" not in conflict, conflict
    for column in ("chunk_count", "skipped_without_client", "built_at", "watermark_outbox_id"):
        assert column in conflict, (column, conflict)


def test_the_watermark_is_the_outbox_id_of_this_client() -> None:
    """Watermark считается по событиям ЭТОГО клиента, а не всего тенанта.

    Общий watermark на тенант означал бы, что письмо одному клиенту двигает
    отметку у всех остальных: их store'ы не пересобрались бы и стали бы вечно
    свежими по чужому событию.
    """
    conn = _FakeConn(watermark=41)

    assert outbox_watermark(conn, tenant_id=TENANT, client_id=CLIENT) == 41

    query, params = _query(conn, "from app.outbox")
    assert "subject_kind" in query and "subject_id" in query, query
    assert str(CLIENT) in [str(value) for value in params], params


def test_a_new_event_raises_the_epoch_and_moves_the_watermark() -> None:
    """D-30. Одно утверждение — один запрос: сравнение, инкремент и сдвиг вместе.

    Разбить его на «прочитать» и «записать» значило бы открыть окно, в котором
    второе событие проскакивает между чтением и записью и теряется.
    """
    conn = _FakeConn(watermark=41)

    refresh_epoch_from_outbox(conn, tenant_id=TENANT, client_id=CLIENT)

    query, _ = _query(conn, "update app.index_state")
    assert "epoch = " in query and "+ 1" in query, query
    assert "watermark_outbox_id" in query, query
    assert "coalesce" in query, "нулевой watermark не отличён от отсутствующего"


def test_reading_the_epoch_refreshes_it_first() -> None:
    """Инвалидация случается ДО решения «отдать store из кэша».

    Порядок наоборот отдал бы устаревший store и обновил бы epoch к следующему
    вопросу — то есть ровно один ответ по истории, которой уже нет. Один
    неверный ответ хуже одной лишней пересборки.
    """
    conn = _FakeConn(state=(7, 41, 42, None, "m", "e", ACTIVE_CHUNKER_VERSION, 0), watermark=41)

    assert current_epoch(conn, tenant_id=TENANT, client_id=CLIENT) == 7

    order = [query for query, _ in conn.calls]
    update_at = next(i for i, q in enumerate(order) if q.startswith("update app.index_state"))
    read_at = next(i for i, q in enumerate(order) if q.startswith("select epoch"))
    assert update_at < read_at, order


def test_a_scope_without_a_row_starts_at_one_like_the_column_default() -> None:
    """Нет строки — epoch равен единице, как умолчание столбца ревизии ``0003``.

    Второе число здесь означало бы, что первая же сборка объявляет себя
    устаревшей и пересобирается вхолостую.
    """
    conn = _FakeConn(state=None, watermark=None)
    assert current_epoch(conn, tenant_id=TENANT, client_id=CLIENT) == 1
