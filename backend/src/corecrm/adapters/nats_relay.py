"""Релей outbox → NATS JetStream: claim → publish → mark (план 03-11).

**Зачем.** Транзакционный outbox существует с фазы 1 ровно ради зазора
«закоммитили, но не опубликовали» (докстрока ``app/outbox.py``); этот модуль —
вторая половина решения: отдельный процесс (``corecrm relay``) выносит
накопленные строки в JetStream. Публикация из транзакции обработчика осталась
бы тем самым зазором, поэтому публикует не обработчик, а процесс-читатель.

**Кросс-тенантность — только через объявленные двери.** RLS на ``app.outbox``
per-tenant, а релей обслуживает ВСЕ тенанты: ролью приложения без tenant-GUC
он видел бы ноль строк — «релей работает, published_at пуст» (Pitfall 6).
Дверь — SECURITY DEFINER-функции ревизии 0013: ``app.outbox_claim(p_limit)``
и ``app.outbox_mark_published(p_ids)``. Прямого SELECT/UPDATE к таблице здесь
нет по построению; контракт дверей держит ``SECURITY_DEFINER_FUNCTIONS`` в
guard-тестах, отсутствие прямого доступа — grep-гейт плана.

**At-least-once с серверным дедупом.** Порядок строго claim → publish → mark:
краш между publish и mark оставляет строку незапомеченной, следующий проход
публикует её ПОВТОРНО — с тем же заголовком ``Nats-Msg-Id: outbox-{id}``, и
JetStream гасит дубль на окне ``duplicate_window``. Дубль вне окна дошёл бы
до консюмера — и это учтено там: пересборка индекса идемпотентна
(``rebuild=True``, план 03-08). Обратный порядок (mark → publish) при краше
терял бы событие насовсем — хуже повтора.

**Дофазовые строки публикуются честно (Pitfall 10).** С фазы 1 в очереди
копятся события с subject'ами-именами команд (``client.add_note``); релей не
переписывает их задним числом и не фильтрует — публикует всё незапомеченное
как есть, а формы фильтрует КОНСЮМЕР: подписка воркера стоит с
``filter_subject`` ровно на ``interaction.created`` (``worker/events.py``),
чужие subject'ы она не получает даже в очередь — фильтрует сервер. Переписать
``published_at`` у старых строк значило бы подделать историю очереди.

**Поллинг, не LISTEN/NOTIFY, — решение, записанное вслух.** Пустой claim
стоит одного SELECT definer-функции раз в :data:`DEFAULT_POLL_SECONDS`;
событие доезжает до JetStream максимум с той же задержкой — при критерии фазы
«письмо за минуты» она не наблюдаема. LISTEN/NOTIFY экономил бы этот SELECT
ценой второго канала доставки (выделенное LISTEN-соединение плюс
fallback-поллинг, который всё равно нужен после реконнекта) — MVP эту цену
не платит.

StreamConfig объявлен ЛИТЕРАЛАМИ модуля и обязан совпадать с
``worker/src/corecrm_worker/events.py``: два дерева не могут импортировать
друг друга (D-16), поэтому паритет держит source-level узел
``tests/integration/test_outbox_relay.py::test_stream_config_parity_with_worker``
— расхождение красит узел, а не расползается молча.
"""

from __future__ import annotations

import asyncio
from typing import Final, LiteralString

import nats
from nats.js import JetStreamContext
from psycopg import AsyncConnection
from psycopg.rows import TupleRow

from corecrm.adapters.db.pool import psycopg_dsn
from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = [
    "CLAIM_BATCH",
    "DEFAULT_POLL_SECONDS",
    "DUPLICATE_WINDOW_SECONDS",
    "MSG_ID_HEADER",
    "RECONNECT_BACKOFF_SECONDS",
    "STREAM_NAME",
    "STREAM_SUBJECTS",
    "ensure_stream",
    "relay_pass",
    "run_relay",
]

log = get_logger("corecrm.relay")

# ---------------------------------------------------------------------------
# StreamConfig — литералы, согласованные с worker/events.py (узел паритета
# назван в докстроке модуля). Переименование или смена значения здесь обязаны
# красить тот узел.
# ---------------------------------------------------------------------------

#: Имя стрима всех доменных событий контура.
STREAM_NAME: Final = "CORECRM"

#: Подписки стрима: per-tenant prefix — исполнение STACK.md §2
#: (``corecrm.{tenant_id}.events.{subject}``).
STREAM_SUBJECTS: Final = "corecrm.*.events.>"

#: Окно дедупликации JetStream, секунды. Задано ЯВНО, а не серверным дефолтом:
#: ширина окна — часть контракта at-least-once (03-RESEARCH § Pattern 6).
DUPLICATE_WINDOW_SECONDS: Final = 120

#: Заголовок дедупликации JetStream. Литерал сверен с константой
#: ``nats.js.api.Header.MSG_ID`` установленного nats-py 2.15 (03-RESEARCH
#: § Code Examples «Релей»); записан строкой, потому что значение — часть
#: контракта at-least-once, а не деталь клиентской библиотеки.
MSG_ID_HEADER: Final = "Nats-Msg-Id"

#: Сколько строк забирает один проход. 100 — накопленная с фазы 1 очередь
#: (Pitfall 10) разбирается крупными порциями на первом запуске, а в штатном
#: режиме события приходят поштучно и батча не ждут.
CLAIM_BATCH: Final = 100

#: Пауза после пустого claim, секунды. 2 — задержка доставки события не
#: наблюдаема на фоне критерия фазы «письмо за минуты», а пустой SELECT
#: definer-функции раз в 2 с — не нагрузка для БД. Почему не LISTEN/NOTIFY —
#: в докстроке модуля.
DEFAULT_POLL_SECONDS: Final = 2.0

#: Пауза перед переподключением после потери NATS или БД, секунды — то же
#: значение и та же семантика, что у консюмера воркера
#: (``RECONNECT_BACKOFF_SECONDS`` в worker/events.py).
RECONNECT_BACKOFF_SECONDS: Final = 5.0

# Claim и mark — ТОЛЬКО definer-двери ревизии 0013 (Pitfall 6): прямого
# обращения к таблице очереди в этом модуле нет. Форма — app/outbox.py.
# ``payload::text`` — байты публикации без круга dict → json в Python: jsonb
# уже нормализован сервером, и повторная публикация того же id даёт те же
# байты, что и первая.
_CLAIM_SQL: Final[LiteralString] = (
    "select id, tenant_id, subject, payload::text from app.outbox_claim(%s)"
)
_MARK_SQL: Final[LiteralString] = "select app.outbox_mark_published(%s::bigint[])"


async def ensure_stream(js: JetStreamContext) -> None:
    """Идемпотентно объявить стрим CORECRM.

    Тот же StreamConfig объявляет консюмер воркера — кто первым поднялся, тот
    и создал. Расхождение конфигов упало бы ошибкой JetStream, и это желаемое
    поведение: паритет литералов держит именованный узел (докстрока модуля).
    """
    from nats.js.api import StreamConfig

    await js.add_stream(
        StreamConfig(
            name=STREAM_NAME,
            subjects=[STREAM_SUBJECTS],
            duplicate_window=DUPLICATE_WINDOW_SECONDS,
        )
    )


async def relay_pass(
    conn: AsyncConnection[TupleRow],
    js: JetStreamContext,
    *,
    batch: int = CLAIM_BATCH,
) -> int:
    """Один проход claim → publish → mark. Возвращает число опубликованных строк.

    Вынесен из вечного цикла намеренно: интеграционные узлы зовут его напрямую
    (``batch=1``) и проверяют состояние между проходами — краш между publish и
    mark имитируется без гонок и sleep'ов.

    Соединение — autocommit: у каждой definer-двери своя транзакция, и mark
    становится долговечным сразу. mark идёт ОДНИМ вызовом после публикации
    всего батча: краш в середине батча повторит уже опубликованные строки, и
    это учтённый режим — их гасит серверный дедуп по ``Nats-Msg-Id``.
    """
    cursor = await conn.execute(_CLAIM_SQL, (batch,))
    rows = await cursor.fetchall()
    if not rows:
        return 0
    ids: list[int] = []
    for row_id, tenant_id, subject, payload_text in rows:
        await js.publish(
            f"corecrm.{tenant_id}.events.{subject}",
            str(payload_text).encode("utf-8"),
            headers={MSG_ID_HEADER: f"outbox-{row_id}"},
        )
        ids.append(int(row_id))
    await conn.execute(_MARK_SQL, (ids,))
    # Только номера строк: в payload лежит содержимое переписки, ему в логах
    # делать нечего (T-03-11-01 — события всех тенантов в одном процессе).
    log.info("relay.published", rows=len(ids), first_id=ids[0], last_id=ids[-1])
    return len(ids)


async def run_relay(*, nats_url: str, poll_interval: float = DEFAULT_POLL_SECONDS) -> None:
    """Вечный цикл релея: подключение → стрим → claim/publish/mark → пауза.

    Ошибка соединения (NATS перезапустился, БД моргнула) — не смерть процесса:
    клиенты закрываются, пауза :data:`RECONNECT_BACKOFF_SECONDS`, подключение
    заново; незапомеченные строки честно публикуются повторно, дубль гасит
    сервер. Останавливает цикл только отмена (``CancelledError`` проходит
    насквозь — её ждёт SIGTERM-обвязка cli).

    DSN берётся из настроек процесса и не принимается аргументом — тот же
    довод, что у ``Database``: строка подключения — выбор роли
    (``corecrm_app``, NOBYPASSRLS), часть модели безопасности, а не параметр
    вызова. Tenant-GUC НЕ ставится намеренно: definer-двери и есть
    единственная видимость этого процесса.
    """
    dsn = psycopg_dsn(get_settings().database_url)
    while True:
        try:
            nc = await nats.connect(nats_url)
        except Exception as exc:  # любой отказ подключения = retry, не смерть
            log.warning("relay.connect.retry", target="nats", error=repr(exc))
            await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
            continue
        try:
            js = nc.jetstream()
            await ensure_stream(js)
            conn = await AsyncConnection.connect(dsn, autocommit=True)
            try:
                while True:
                    published = await relay_pass(conn, js, batch=CLAIM_BATCH)
                    if published == 0:
                        await asyncio.sleep(poll_interval)
            finally:
                await conn.close()
        except Exception as exc:  # разрыв любого рода = reconnect
            log.warning("relay.loop.retry", error=repr(exc))
        finally:
            # Закрыть клиент и при штатном reconnect'е, и при отмене задачи:
            # CancelledError — BaseException и веткой выше не ловится.
            try:
                await nc.close()
            except Exception:  # закрытие уже мёртвого клиента ничего не должно
                pass
        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
