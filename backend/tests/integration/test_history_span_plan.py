"""Форма плана ``GET /api/clients/{id}/history?span=``: запись ведут ключи, связь — индексы.

**Критерий 26 § Phase 12.1, ``D-12-39``** (13 с на контуре разработки). Замер плана ``12.1-22``
(``explain (analyze, buffers, settings)`` на ``demo`` профиля ``large``, только чтение) назвал
ДВЕ причины, и узел держит обе:

1. **Порядок соединений.** Построитель записи (``_ITEM_COLUMNS`` + ``_ITEM_SOURCE``) — 12
   элементов соединения при ``join_collapse_limit = 8``. Пока ключи страницы стояли
   полусоединением ``where e.id in (…)``, нижняя подзадача ``[e … cl]`` планировалась БЕЗ них, и
   каждая половина окна собирала записи для ВСЕЙ ленты контура (35 849 строк, 6–7 с), чтобы
   оставить 13 и 26. Узел требует, чтобы ``public.history_event`` читался только индексом ключей
   (``history_event_tenant_client_idx``) и первичным ключом — то есть поштучно, по ключу.
2. **Связь записи с её каналом.** Подзапрос контрагента и соединение длительности звонка ищут
   ``app.mail_message`` / ``app.call`` по ``(tenant_id, interaction_id)``, а индекса с таким
   началом у этих таблиц не было (у ``app.document`` он есть с ревизии ``0029``). На сиде почта
   пуста, и это не видно; на установке с почтовым ящиком каждая строка страницы читала бы всю
   почту контура. Узел требует, чтобы КАЖДЫЙ проход по этим трём таблицам шёл индексом связи.

**Контур собирает ВЛАДЕЛЕЦ одним запросом на таблицу** (форма ``test_history_search.bulk`` и
``test_deal_board_cost.bulk_board``): узлу формы плана нужны страницы таблиц и селективный
предикат, а не строки аудита. Без объёма вывод EXPLAIN не значит ничего — на трёх письмах
планировщик честно выбирает ``Seq Scan``.

**Спрашивает РОЛЬ ПРИЛОЖЕНИЯ** — ``set local role corecrm_app`` в транзакции владельца-
суперпользователя (приём ``cli._QUEUE_ROLE_SQL``) с теми же GUC, что ставит
``adapters/db/uow.py``: политики RLS и подпланы видимости в плане те же, что у сессии API. Одна
транзакция нужна пробе срывом: ``drop index`` и ``explain`` видят одно и то же, а откат
возвращает индекс.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final, LiteralString

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.queries import history_feed as subject
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour

contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Записей ленты карточки — по трети на письмо, звонок и документ. Порядок — как у
#: ``test_deal_board_cost.BULK``: таблицы в сотни страниц, и индекс выигрывает у прохода.
ROWS: Final = 9_000

#: Соседние карточки того же контура и записей на каждой. Карточка узла — пятая часть ленты
#: контура, а не вся она: на контуре из ОДНОЙ карточки ``client_id`` неселективен, и ключи
#: страницы планировщик законно берёт индексом времени контура (``history_event_tenant_
#: occurred_idx``) — узел краснел бы формой контура, а не запросом. На ``demo`` профиля
#: ``large`` карточка — одна из двухсот.
NEIGHBOUR_CARDS: Final = 36
NEIGHBOUR_ROWS: Final = 1_000

#: Индексы связи записи ленты с её каналом. Два — ревизии ``0052``, третий — ``0029``.
LINK_INDEXES: Final[dict[str, str]] = {
    "mail_message": "mail_message_tenant_interaction_ix",
    "call": "call_tenant_interaction_ix",
    "document": "document_tenant_interaction_ix",
}

#: Чем построителю разрешено читать ленту: ключи страницы и первичный ключ.
KEY_INDEXES: Final = frozenset({"history_event_tenant_client_idx", "history_event_pkey"})

#: Три запроса страницы — у них ОДИН построитель записи (окно, лента вниз, лента вверх).
PAGE_QUERIES: Final = frozenset({"window", "feed", "feed_up"})

#: Таблицы, полный проход по которым — регресс именно этого запроса.
NO_SEQ_SCAN: Final = frozenset(
    {"history_event", "interaction", "content_span", "mail_message", "call", "document"}
)


@dataclass(frozen=True, slots=True)
class Card:
    """Карточка объёма и цель окна — фрагмент письма из середины её ленты."""

    client_id: uuid.UUID
    span_id: uuid.UUID


@pytest.fixture
def card(owner: psycopg.Connection[TupleRow], domain: Contour) -> Iterator[Card]:
    """Карточка менеджера с ``ROWS`` записями: письма с ``app.mail_message``, звонки, документы.

    Рядом — ``NEIGHBOUR_CARDS`` соседних карточек по ``NEIGHBOUR_ROWS`` писем (без строк канала):
    им нужна только лента, чтобы ``client_id`` был селективен, как на настоящем контуре.

    Идентификаторы взаимодействий выводятся из номера (``md5``) — так строки канала находят своё
    взаимодействие без второго прохода. Фрагмент у каждого взаимодействия свой: на таблице из
    одной строки ``content_span`` планировщик выбрал бы проход, и узел краснел бы размером. Вид
    фрагмента — канал взаимодействия, как у загрузчика сида (``seed/loader.py``).
    """
    tenant = domain.tenant_id
    client_id = uuid.uuid4()
    mailbox_id = uuid.uuid4()
    params: dict[str, Any] = {
        "tenant": tenant,
        "client": client_id,
        "mailbox": mailbox_id,
        "rows": ROWS,
        "chunker": ACTIVE_CHUNKER_VERSION,
        "manager": domain.manager.user_id,
        "cards": NEIGHBOUR_CARDS,
        "per_card": NEIGHBOUR_ROWS,
    }
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant, "ООО «Объём связи»", "Объём связи", domain.manager.user_id),
    )
    owner.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        " smtp_port, address, username, password_file, folders)"
        " values (%s, %s, 'imap.invalid', 143, 'unencrypted', 'smtp.invalid', 1025,"
        "         'crm@span-plan.test', %s, '/nonexistent/mail_password', %s)",
        (mailbox_id, tenant, f"box-{mailbox_id.hex[:8]}", ["INBOX"]),
    )
    owner.execute(
        """
        insert into public.interaction
          (id, tenant_id, client_id, channel, direction, occurred_at, subject, body, record_class)
        select md5('span-plan-' || g)::uuid, %(tenant)s, %(client)s,
               (array['email', 'call', 'document'])[1 + g %% 3], 'in',
               now() - (g || ' minutes')::interval,
               'Запись номер ' || g, 'Обсуждали поставку узла ' || g, 'observed'
          from generate_series(1, %(rows)s) g
        """,
        params,
    )
    owner.execute(
        """
        insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)
        select md5('span-plan-card-' || n)::uuid, %(tenant)s, 'ООО «Сосед ' || n || '»',
               'Сосед ' || n, %(manager)s
          from generate_series(1, %(cards)s) n
        """,
        params,
    )
    owner.execute(
        """
        insert into public.interaction
          (id, tenant_id, client_id, channel, direction, occurred_at, subject, body, record_class)
        select gen_random_uuid(), %(tenant)s, md5('span-plan-card-' || n)::uuid, 'email', 'in',
               now() - (g || ' minutes')::interval,
               'Соседнее письмо ' || g, 'Соседняя переписка ' || g, 'observed'
          from generate_series(1, %(cards)s) n, generate_series(1, %(per_card)s) g
        """,
        params,
    )
    owner.execute(
        """
        insert into public.history_event
          (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,
           record_class, title, body)
        select gen_random_uuid(), i.tenant_id, i.client_id, i.occurred_at, 'interaction',
               i.id, 'system', 'observed', i.subject, i.body
          from public.interaction i
         where i.tenant_id = %(tenant)s
        """,
        params,
    )
    owner.execute(
        """
        insert into app.mail_message
          (id, tenant_id, mailbox_id, folder, uid, external_key, from_addr, to_addrs, body_text,
           classification, interaction_id, group_id)
        select gen_random_uuid(), %(tenant)s, %(mailbox)s, 'INBOX', g, '<span-plan-' || g || '@t>',
               'client' || g || '@span-plan.test', array['crm@span-plan.test'],
               'Обсуждали поставку узла ' || g, 'history', md5('span-plan-' || g)::uuid,
               gen_random_uuid()
          from generate_series(1, %(rows)s) g
         where g %% 3 = 0
        """,
        params,
    )
    owner.execute(
        """
        insert into app.call
          (id, tenant_id, client_id, interaction_id, call_id, direction, counterpart, started_at,
           duration_ms)
        select gen_random_uuid(), %(tenant)s, %(client)s, md5('span-plan-' || g)::uuid,
               'call-span-plan-' || g, 'in', '+7000' || lpad(g::text, 7, '0'),
               now() - (g || ' minutes')::interval, 60000
          from generate_series(1, %(rows)s) g
         where g %% 3 = 1
        """,
        params,
    )
    owner.execute(
        """
        insert into app.document
          (id, tenant_id, client_id, interaction_id, content_hash, filename, mime, size_bytes)
        select gen_random_uuid(), %(tenant)s, %(client)s, md5('span-plan-' || g)::uuid,
               encode(sha256(('span-plan-' || g)::bytea), 'hex'), 'Договор ' || g || '.pdf',
               'application/pdf', 1024
          from generate_series(1, %(rows)s) g
         where g %% 3 = 2
        """,
        params,
    )
    owner.execute(
        """
        insert into public.content_span
          (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id, quote, text)
        select gen_random_uuid(), i.tenant_id, i.channel, i.id, 0, %(chunker)s, i.client_id,
               i.body, i.body
          from public.interaction i
         where i.client_id = %(client)s
        """,
        params,
    )
    for table in (
        "public.client",
        "public.interaction",
        "public.history_event",
        "public.content_span",
        "app.mail_message",
        "app.call",
        "app.document",
    ):
        owner.execute(f"analyze {table}")
    # Цель — фрагмент ПИСЬМА из середины ленты: окно вокруг неё содержит все три канала.
    row = owner.execute(
        "select s.id from public.content_span s"
        " where s.tenant_id = %s and s.source_id = md5('span-plan-' || %s)::uuid",
        (tenant, ROWS // 2 - (ROWS // 2) % 3),
    ).fetchone()
    assert row is not None
    yield Card(client_id, uuid.UUID(str(row[0])))


def _as_app(conn: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Роль приложения и те же пять ``set_config``, что ставит ``adapters/db/uow.py``."""
    conn.execute("set local role corecrm_app")
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.run_id', %s, true),"
        "       set_config('app.visibility_scope', %s, true)",
        (str(contour.tenant_id), str(contour.admin.user_id), "human", "", "user"),
    )
    who = conn.execute("select current_user").fetchone()
    assert who is not None and who[0] == "corecrm_app", who


def _plans(
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    card: Card,
    *,
    drop: str | None = None,
) -> dict[str, Any]:
    """Планы запросов ленты под ролью приложения; ``drop`` — индекс, снятый в той же транзакции.

    Порядок вызовов — тот же, что у :func:`history_window`: цель разрешается ``_SPAN_SQL`` (здесь
    — исполнением, чтобы окно получило настоящую позицию), затем окно и батч цитат. Страницы
    ленты вниз и вверх стоят рядом: построитель у трёх запросов страницы ОДИН.
    """
    scope = [str(card.client_id)]
    plans: dict[str, Any] = {}
    with owner.transaction(force_rollback=True):
        if drop is not None:
            owner.execute(f"drop index app.{drop}")
        _as_app(owner, contour)
        found = owner.execute(
            subject._SPAN_SQL, {"client_ids": scope, "span_id": str(card.span_id)}
        ).fetchone()
        assert found is not None, "цель окна не разрешилась под ролью приложения"
        target = found[0]
        half = subject.DEFAULT_HALF_WINDOW
        queries: dict[str, tuple[LiteralString, dict[str, Any]]] = {
            "span": (subject._SPAN_SQL, {"client_ids": scope, "span_id": str(card.span_id)}),
            "window": (
                subject._WINDOW_SQL,
                {
                    "client_ids": scope,
                    "target_id": target["event_id"],
                    "target_at": target["occurred_at"],
                    "older_limit": half + 2,
                    "newer_limit": half + 1,
                    "preview_source_limit": subject.PREVIEW_SOURCE_LIMIT,
                },
            ),
            "fact_spans": (
                subject._FACT_SPANS_SQL,
                {"client_ids": scope, "span_ids": [str(card.span_id)]},
            ),
            "feed": (
                subject._FEED_SQL,
                {
                    "client_ids": scope,
                    "before": None,
                    "cursor_at": None,
                    "cursor_id": None,
                    "limit": subject.DEFAULT_LIMIT + 1,
                    "preview_source_limit": subject.PREVIEW_SOURCE_LIMIT,
                },
            ),
            "feed_up": (
                subject._FEED_UP_SQL,
                {
                    "client_ids": scope,
                    "before": None,
                    "cursor_at": target["occurred_at"],
                    "cursor_id": target["event_id"],
                    "limit": subject.DEFAULT_LIMIT + 1,
                    "preview_source_limit": subject.PREVIEW_SOURCE_LIMIT,
                },
            ),
        }
        for name, (sql, params) in queries.items():
            row = owner.execute("explain (format json) " + sql, params).fetchone()
            assert row is not None
            plans[name] = row[0][0]["Plan"]
    return plans


def _scans(node: dict[str, Any]) -> Iterator[tuple[str, str, str | None]]:
    """Все проходы по таблицам: ``(вид узла, таблица, индекс)``, включая подпланы."""
    relation = node.get("Relation Name")
    if relation is not None:
        yield node["Node Type"], relation, node.get("Index Name")
    for child in node.get("Plans", ()):
        yield from _scans(child)


def _violations(name: str, plan: dict[str, Any]) -> list[str]:
    """Что в плане запроса ``name`` нарушает форму. Пусто — форма держится.

    Правило «лента — только по ключу» — для ТРЁХ запросов страницы: разрешение цели
    (``_SPAN_SQL``) и батч цитат (``_FACT_SPANS_SQL``) законно ищут запись ленты по источнику
    фрагмента (``history_event_tenant_source_idx``), и для них узел требует только отсутствия
    полного прохода.
    """
    page = name in PAGE_QUERIES
    found: list[str] = []
    used: set[str] = set()
    for kind, relation, index in _scans(plan):
        if index is not None:
            used.add(index)
        if kind == "Seq Scan" and relation in NO_SEQ_SCAN:
            found.append(f"{name}: Seq Scan on {relation}")
        if page and relation == "history_event" and index not in KEY_INDEXES:
            found.append(f"{name}: history_event читается {kind} {index}, а не по ключу")
        if relation in LINK_INDEXES and index != LINK_INDEXES[relation]:
            found.append(f"{name}: {relation} читается {kind} {index}, а не индексом связи")
    if page:
        absent = sorted(set(LINK_INDEXES.values()) - used)
        if absent:
            found.append(f"{name}: в плане нет индексов связи {absent}")
        if "history_event_pkey" not in used:
            found.append(f"{name}: построитель не читает ленту первичным ключом по ключам страницы")
    return found


def _all_violations(plans: dict[str, Any]) -> list[str]:
    return [line for name, plan in plans.items() for line in _violations(name, plan)]


def test_the_history_window_plan_is_key_driven_and_index_linked(
    owner: psycopg.Connection[TupleRow], domain: Contour, card: Card
) -> None:
    """Окно ``?span=`` и обе страницы ленты: лента — по ключам, каналы — индексами связи.

    До правки ``12.1-22`` узел красен обеими причинами: ``Seq Scan on history_event`` (построитель
    собирает всю ленту контура) и ``app.mail_message``/``app.call`` без индекса связи.
    """
    violations = _all_violations(_plans(owner, domain, card))
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    "index", ["mail_message_tenant_interaction_ix", "call_tenant_interaction_ix"]
)
def test_probe_dropping_a_link_index_turns_the_plan_red(
    owner: psycopg.Connection[TupleRow], domain: Contour, card: Card, index: str
) -> None:
    """Проба срывом: индекс связи ревизии ``0052`` снят в транзакции с откатом — узел красен.

    Без пробы утверждение «план индексный» не отличало бы работающий индекс от таблицы, которая
    просто мала. После отката индекс на месте, и форма снова держится.
    """
    without = _all_violations(_plans(owner, domain, card, drop=index))
    table = next(name for name, value in LINK_INDEXES.items() if value == index)
    assert any(table in line for line in without), (
        f"со снятым {index} план остался прежним — узел не смотрит на то, что называет:\n"
        + "\n".join(without)
    )

    restored = _all_violations(_plans(owner, domain, card))
    assert not restored, "\n".join(restored)
