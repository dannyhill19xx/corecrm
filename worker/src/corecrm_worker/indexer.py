"""Состояние индекса: ``epoch`` как признак устаревания (D-30).

``app.index_state`` заведена ревизией ``0003`` и до этого плана не имела
писателя вовсе. Здесь появляется первый: воркер читает ``epoch`` перед каждой
выдачей store из LRU и записывает состояние после сборки.

**Одна форма инвалидации на оба пути записи.** Запись через шину команд кладёт
событие в ``app.outbox`` в той же транзакции, что и доменное изменение; запись
напрямую (загрузчик сида) бампит ``epoch`` явным запросом. Сходятся оба пути в
одном столбце — иначе у «индекс устарел» было бы два разных ответа, и один из
них рано или поздно оказался бы неверным.

**``scope_kind='tenant'`` этой фазой НЕ пишется ни разу (D-08).** Все девять
ASK-требований — про клиента; потребители tenant-store это триаж (фаза 3) и
агент (фаза 5). Форма ключа в таблице уже заложена, ретрофита не будет.
Ограничение проверяется узлом, а не подразумевается:
``backend/tests/integration/test_index_corpus.py`` спрашивает
``select count(*) from app.index_state where scope_kind = 'tenant'`` и требует
ноль.

**``audience='user'``, а не умолчание ``'agent'``.** Столбец входит в первичный
ключ намеренно (D-20): контекст агента и контекст пользовательского вопроса —
два разных вызова с разным scope, а не два фильтра поверх одного пути. Фаза 2
строит store под вопрос человека, поэтому пишется ``'user'``; второй ``audience``
появится в фазе 5. Значение ставится ЯВНО ровно потому, что умолчание тут
работает в опасную сторону: агентское состояние, записанное молча, прочиталось
бы как пользовательское.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final, LiteralString, Protocol

from corecrm_worker.embed_cache import set_tenant_context

__all__ = [
    "CLIENT_SCOPE",
    "INITIAL_EPOCH",
    "TENANT_SCOPE_FORBIDDEN",
    "USER_AUDIENCE",
    "ScopeState",
    "current_epoch",
    "engine_version",
    "outbox_watermark",
    "read_state",
    "record_build",
    "refresh_epoch_from_outbox",
    "set_scope_context",
]

#: Скоуп индекса этой фазы. Строка переименована ревизией ``0008`` из
#: ``'person'``: клиент по D-06 — компания, а не контактное лицо.
CLIENT_SCOPE: Final = "client"

#: Аудитория store'а этой фазы. Разбор — в докстроке модуля.
USER_AUDIENCE: Final = "user"

#: Скоуп, который эта фаза НЕ пишет (``D-08``). Объявлен константой, а не
#: комментарием, ровно затем, чтобы узел мог утверждать его отсутствие: запрет,
#: который нельзя проверить, — это не запрет.
TENANT_SCOPE_FORBIDDEN: Final = "tenant"

#: Epoch скоупа, у которого ещё нет строки. Единица — то же значение, что стоит
#: умолчанием столбца в ревизии ``0003``: любое другое число заставило бы первую
#: же сборку объявить себя устаревшей и пересобраться вхолостую.
INITIAL_EPOCH: Final = 1

_READ_STATE: Final[LiteralString] = """
select epoch, watermark_outbox_id, chunk_count, built_at,
       embed_model_version, engine_version, chunker_version, skipped_without_client
  from app.index_state
 where tenant_id = %s and scope_kind = %s and scope_id = %s and audience = %s
"""

#: Максимальный номер события ЭТОГО клиента. Клиента, а не тенанта: общий
#: watermark означал бы, что письмо одному клиенту двигает отметку у всех
#: остальных — и их store'ы стали бы вечно свежими по чужому событию.
#:
#: Скоуп события читается из ``payload`` (``app.bus`` кладёт туда
#: ``subject_kind``/``subject_id`` на каждой команде). Колонки под это в
#: ``app.outbox`` нет и заводить её не надо: очередь публикации — транспорт, а
#: не индекс, и вторая форма того же факта разошлась бы с первой.
_MAX_OUTBOX_ID: Final[LiteralString] = """
select max(o.id)
  from app.outbox o
 where o.tenant_id = %s
   and o.payload->>'subject_kind' = 'client'
   and o.payload->>'subject_id' = %s
"""

#: **Инвалидация одним запросом.** Сравнение, инкремент и сдвиг отметки — в
#: одном операторе: разбей его на «прочитать» и «записать», и между ними
#: помещается второе событие, которое после записи выглядит уже учтённым.
#:
#: ``coalesce(s.watermark_outbox_id, 0)`` — потому что ``NULL`` означает «отметки
#: ещё не было», и сравнение с ``NULL`` тихо не сработало бы ни разу.
_REFRESH_EPOCH: Final[LiteralString] = """
update app.index_state s
   set epoch = s.epoch + 1,
       watermark_outbox_id = e.max_id
  from (
    select max(o.id) as max_id
      from app.outbox o
     where o.tenant_id = %s
       and o.payload->>'subject_kind' = 'client'
       and o.payload->>'subject_id' = %s
  ) e
 where s.tenant_id = %s
   and s.scope_kind = %s
   and s.scope_id = %s
   and s.audience = %s
   and e.max_id is not null
   and e.max_id > coalesce(s.watermark_outbox_id, 0)
returning s.epoch
"""

#: Запись состояния после сборки. ``epoch`` НЕ обновляется на конфликте, и это
#: несущее свойство: epoch растёт снаружи — от записи через шину и от загрузчика
#: сида. Сборка, затирающая его своим значением, отменила бы инвалидацию,
#: случившуюся ПОКА она шла, то есть объявила бы свежим store, собранный по
#: корпусу, которого уже нет.
_RECORD_BUILD: Final[LiteralString] = """
insert into app.index_state
       (tenant_id, scope_kind, scope_id, audience, epoch, watermark_outbox_id,
        chunk_count, skipped_without_client, built_at,
        embed_model_version, engine_version, chunker_version)
values (%s, %s, %s, %s, %s, %s, %s, %s, now(), %s, %s, %s)
on conflict (tenant_id, scope_kind, scope_id, audience)
do update set watermark_outbox_id   = excluded.watermark_outbox_id,
              chunk_count           = excluded.chunk_count,
              skipped_without_client = excluded.skipped_without_client,
              built_at              = excluded.built_at,
              embed_model_version   = excluded.embed_model_version,
              engine_version        = excluded.engine_version,
              chunker_version       = excluded.chunker_version
"""


class _Connection(Protocol):
    """Ровно то, что нужно от ``psycopg.Connection`` — как в соседних модулях."""

    def execute(self, query: LiteralString, params: Any = ..., /) -> Any: ...


@dataclass(frozen=True, slots=True)
class ScopeState:
    """Строка ``app.index_state`` для одного скоупа."""

    epoch: int
    watermark_outbox_id: int | None
    chunk_count: int | None
    built_at: Any = None
    embed_model_version: str | None = None
    engine_version: str | None = None
    chunker_version: str | None = None

    #: Писем без карточки во всём тенанте на момент сборки (``D-10``, колонка
    #: ревизии ``0011``). ``None`` означает «сборки ещё не было», а не «ноль
    #: пропущенных»: строку заводит и загрузчик сида, у которого этого числа нет.
    skipped_without_client: int | None = None


def read_state(conn: _Connection, *, tenant_id: Any, client_id: Any) -> ScopeState | None:
    """Состояние индекса клиента или ``None``, если строки нет.

    ``None`` — это НЕ «epoch равен единице». Отсутствие строки означает «индекс
    для этого скоупа никогда не строился», и путать его с «построен давно»
    нельзя: именно на этой путанице store, собранный до пересида, выглядел бы
    свежим после него.
    """
    row = conn.execute(
        _READ_STATE, (str(tenant_id), CLIENT_SCOPE, str(client_id), USER_AUDIENCE)
    ).fetchone()
    if row is None:
        return None
    values = tuple(row)
    return ScopeState(
        epoch=int(values[0]),
        watermark_outbox_id=None if values[1] is None else int(values[1]),
        chunk_count=None if values[2] is None else int(values[2]),
        built_at=values[3],
        embed_model_version=None if values[4] is None else str(values[4]),
        engine_version=None if values[5] is None else str(values[5]),
        chunker_version=None if values[6] is None else str(values[6]),
        skipped_without_client=None if values[7] is None else int(values[7]),
    )


def outbox_watermark(conn: _Connection, *, tenant_id: Any, client_id: Any) -> int | None:
    """Максимальный номер события этого клиента в ``app.outbox``.

    ``None`` означает «событий не было», и это не то же самое, что ноль:
    ``bigint generated always as identity`` начинается с единицы, поэтому ноль
    здесь был бы значением, которого очередь не выдаёт.
    """
    row = conn.execute(_MAX_OUTBOX_ID, (str(tenant_id), str(client_id))).fetchone()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def refresh_epoch_from_outbox(conn: _Connection, *, tenant_id: Any, client_id: Any) -> int | None:
    """Поднять ``epoch``, если после последней сборки были события. Вернуть новый.

    ``None`` — «поднимать было нечего»: либо событий нет, либо все они уже под
    отметкой, либо строки состояния ещё не существует (тогда первую отметку
    поставит сама сборка).

    Это ПОЛОВИНА механизма инвалидации. Вторая — явный бамп в загрузчике сида,
    который пишет в БД напрямую и событий не порождает. Обе половины сходятся в
    одном столбце намеренно: два разных признака устаревания рано или поздно
    разошлись бы, и один из них оказался бы неверным.
    """
    row = conn.execute(
        _REFRESH_EPOCH,
        (
            str(tenant_id),
            str(client_id),
            str(tenant_id),
            CLIENT_SCOPE,
            str(client_id),
            USER_AUDIENCE,
        ),
    ).fetchone()
    return None if row is None else int(row[0])


def current_epoch(conn: _Connection, *, tenant_id: Any, client_id: Any) -> int:
    """Текущий ``epoch`` скоупа, СНАЧАЛА обновлённый по очереди событий.

    Порядок обязателен. Прочитать epoch и потом обновить его значило бы отдать
    устаревший store на этот вопрос и пересобрать к следующему — то есть ровно
    один ответ по истории, которой уже нет. Один неверный ответ дороже одной
    лишней пересборки.

    Строки нет — :data:`INITIAL_EPOCH`. Различать «строки нет» и «epoch равен
    единице» здесь не нужно и вредно: любое другое число заставило бы первую же
    сборку объявить себя устаревшей. Различие остаётся доступным там, где оно
    что-то значит, — :func:`read_state` возвращает ``None``.
    """
    refresh_epoch_from_outbox(conn, tenant_id=tenant_id, client_id=client_id)
    state = read_state(conn, tenant_id=tenant_id, client_id=client_id)
    return INITIAL_EPOCH if state is None else state.epoch


def record_build(
    conn: _Connection,
    *,
    tenant_id: Any,
    client_id: Any,
    epoch: int,
    watermark_outbox_id: int | None,
    chunk_count: int,
    skipped_without_client: int,
    embed_model_version: str,
    engine_version: str,
    chunker_version: str,
) -> None:
    """Записать состояние индекса после сборки.

    Версии пишутся все три — движка, эмбеддера и чанкера, — потому что каждая из
    них делает индекс другим, и «почему ответы изменились» разбирается по этой
    строке, а не по датам файлов.

    ``watermark_outbox_id`` обязан быть снят ДО чтения корпуса. Снятый после,
    он проглотил бы события, случившиеся во время сборки: они получили бы номер
    меньше отметки и никогда не подняли бы epoch.
    """
    conn.execute(
        _RECORD_BUILD,
        (
            str(tenant_id),
            CLIENT_SCOPE,
            str(client_id),
            USER_AUDIENCE,
            int(epoch),
            watermark_outbox_id,
            int(chunk_count),
            int(skipped_without_client),
            embed_model_version,
            engine_version,
            chunker_version,
        ),
    )


@lru_cache(maxsize=1)
def engine_version() -> str:
    """Версия ``ramcrusher-engine`` из метаданных установленного пакета.

    Читается у пакета, а не хранится константой: константа рядом с пином в
    манифесте была бы вторым объявлением того же числа и разошлась бы на первом
    же обновлении — а колонка ``engine_version`` существует ровно затем, чтобы
    по ней разбирали «почему ответы изменились».

    Отсутствие пакета — НЕ ``"unknown"``: строка, которая выглядит значением, но
    им не является, попадёт в состояние индекса и переживёт разбор. Пишется
    причина.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("ramcrusher-engine")
    except PackageNotFoundError as missing:  # pragma: no cover - движок обязан стоять
        return f"недоступна: {missing}"


def set_scope_context(conn: _Connection, tenant_id: Any) -> None:
    """Тенант-контекст для запросов состояния индекса.

    Одна форма на весь воркер: :func:`corecrm_worker.embed_cache.set_tenant_context`.
    Вторая форма постановки того же GUC рядом с первой — это способ, которым RLS
    протекает.
    """
    set_tenant_context(conn, tenant_id)
