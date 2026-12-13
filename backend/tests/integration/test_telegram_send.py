"""CHAN-06: исходящая половина канала — очередь ревизии ``0027`` и команда ``telegram.send``.

Узлы делятся на две группы, и предметы у них разные:

* **форма схемы и ТЕЛА трёх дверей** (ревизия ``0027``) — ни одного сетевого
  вызова, ни одной поднятой поверхности; те же дисциплина и довод, что у
  ``test_messenger_schema.py`` ревизии ``0026``;
* **поведение команды** — она кладёт строку в очередь и больше НЕ ДЕЛАЕТ
  НИЧЕГО: внешнего эффекта у неё нет вовсе, ленту она не трогает, а
  ``surfaces = {"api"}`` держат три существующих гейта (``07-06``).

**Почему очередь, а не отправка в обработчике.** У почты отказ транспорта есть
отказ команды (``email.send``, Pattern 4), и это верно ровно потому, что SMTP
отвечает за секунду. Платформа канала держит лимит не более одного сообщения в
секунду на чат — команда, ждущая своей секунды, держала бы HTTP-запрос человека
И транзакцию БД. Цена названа честно и здесь: между нажатием и уходом сообщения
существует окно, и отмены в нём НЕТ.

**Интервал лимита приезжает в дверь ПАРАМЕТРОМ, а не литералом.** Число,
записанное в тело функции применённой ревизии, невозможно изменить без новой
ревизии, а ревизия, уехавшая на контур заказчика, не переписывается. Поэтому
узел :func:`test_the_claim_door_takes_the_interval_as_a_parameter_and_not_a_literal`
разбирает ОПРЕДЕЛЕНИЕ функции из каталога, а не докстроку ревизии: докстрока
описывает намерение автора, каталог — состояние базы, и расходятся они молча.
"""

from __future__ import annotations

import pathlib
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_agent_shadow, test_auth, test_bus

pytestmark = [pytest.mark.db]

# Фикстуры контура заимствуются, а не переписываются: второй онбординг тенанта
# разошёлся бы с продуктовым молча (тот же приём, что у test_client_brief).
app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
seed_client = test_bus.seed_client
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

#: Таблица очереди. Одно имя на все контексты (форма, изоляция, уборка).
QUEUE_TABLE = "app.outbound_message"

#: Три двери ревизии. Список закрытый: узел контракта
#: (``tests/boundary/test_db_guards.py``) сверяет МНОЖЕСТВО имён, и четвёртая
#: дверь обязана краснеть там, а не проезжать здесь незамеченной.
DOORS = ("app.outbound_claim", "app.outbound_mark", "app.messenger_channel_list")

#: Право, которое ревизия выдаёт ролям людей.
MESSENGER_SEND = "messenger:send"

#: Роли, у которых право обязано быть, и роль, у которой его быть не должно.
#: Списки объявлены здесь, а не набраны по месту: узел утверждает ОБЕ стороны.
SENDING_ROLES = ("admin", "head", "manager")
NON_SENDING_ROLES = ("agent",)

#: Признак ЗАМОРОЖЕННОГО интервала в теле функции: литерал длительности, который
#: нельзя изменить, не выпустив новую ревизию.
#:
#: Признак сужен: слово ``interval`` в объявлении ТИПА параметра
#: (``p_min_interval interval``) законно и обязано проходить, а
#: ``interval '1 second'`` и ``'1 second'::interval`` — нет. Односторонняя проба
#: сужения слепа (``06-16``), поэтому обе половины проверяются канарейкой
#: :func:`test_the_frozen_interval_detector_catches_both_forms_and_lets_the_type_through`.
FROZEN_INTERVAL = re.compile(r"interval\s*'|'[^']*'\s*::\s*interval", re.IGNORECASE)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ — форма ``test_messenger_schema.app_conn``.

    Владельцем эти узлы доказывались бы вакуумно: суперпользователя
    ``FORCE ROW LEVEL SECURITY`` не останавливает, и «RLS держит» была бы
    зелёной со снятой политикой. Не autocommit: узлам нужен
    ``set_config(..., true)``, живущий ровно до конца транзакции.
    """
    password = f"out{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def two_tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта. Уборка БЕЗУСЛОВНА и идёт до снятия самих тенантов.

    Урок ``07-01``, проба 2: уборка, стоящая после чего-либо, что может не
    случиться, оставляет блокировку на ``app.tenant`` — и следующий узел ждёт её
    десять минут вместо восьми секунд.
    """
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"q-{tenant_id.hex[:12]}", "Узел исходящих"),
        )
    yield pair
    owner.execute(f"delete from {QUEUE_TABLE} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.messenger_channel where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _queue(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    chat_key: str = "-1001",
    channel: str = "telegram",
    body: str = "Счёт направим завтра.",
    state: str = "queued",
    not_before: datetime | None = None,
    sent_at: datetime | None = None,
) -> int:
    """Строка очереди, положенная ВЛАДЕЛЬЦЕМ. Возвращает её ``id``."""
    row = conn.execute(
        f"insert into {QUEUE_TABLE}"
        " (tenant_id, channel, chat_key, body, state, not_before, sent_at)"
        " values (%s, %s, %s, %s, %s, coalesce(%s, now()), %s) returning id",
        (tenant_id, channel, chat_key, body, state, not_before, sent_at),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _claim(
    conn: psycopg.Connection[TupleRow], *, limit: int = 10, interval: timedelta | None = None
) -> list[tuple[Any, ...]]:
    """Забор очереди дверью. ``interval`` — ПАРАМЕТР, и другого пути его задать нет."""
    window = timedelta(seconds=0) if interval is None else interval
    return list(conn.execute("select * from app.outbound_claim(%s, %s)", (limit, window)))


def _definition(conn: psycopg.Connection[TupleRow], name: str) -> str:
    """Определение функции ИЗ КАТАЛОГА. Пусто — значит двери нет."""
    row = conn.execute(
        "select pg_get_functiondef(p.oid)"
        "  from pg_proc as p join pg_namespace as n on n.oid = p.pronamespace"
        " where n.nspname = %s and p.proname = %s",
        tuple(name.split(".", 1)),
    ).fetchone()
    return "" if row is None else str(row[0])


def _columns(conn: psycopg.Connection[TupleRow], table: str) -> dict[str, tuple[str, str]]:
    """Колонка → (тип, nullable) по каталогу, а не по тексту ревизии."""
    schema, _, name = table.partition(".")
    return {
        str(row[0]): (str(row[1]), str(row[2]))
        for row in conn.execute(
            "select column_name, data_type, is_nullable"
            "  from information_schema.columns"
            " where table_schema = %s and table_name = %s",
            (schema, name),
        )
    }


def _indexes(conn: psycopg.Connection[TupleRow], table: str) -> dict[str, str]:
    """Индексы таблицы: имя → определение. Условие частичности — часть определения."""
    schema, _, name = table.partition(".")
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes where schemaname = %s and tablename = %s",
            (schema, name),
        )
    }


def _grants(conn: psycopg.Connection[TupleRow], table: str) -> set[str]:
    """Привилегии прикладной роли на таблицу — по каталогу."""
    schema, _, name = table.partition(".")
    return {
        str(row[0]).lower()
        for row in conn.execute(
            "select privilege_type from information_schema.role_table_grants"
            " where table_schema = %s and table_name = %s and grantee = %s",
            (schema, name, APP_ROLE),
        )
    }


# ---------------------------------------------------------------------------
# Форма очереди
# ---------------------------------------------------------------------------


def test_the_outbound_queue_carries_the_declared_schema(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Форма ``app.outbound_message`` объявлена целиком, включая то, чего в ней НЕТ.

    ``attempts`` и ``not_before`` заведены ВМЕСТЕ с таблицей, а не «когда
    понадобятся»: живой замер D30 фазы 6 (``digest.send`` против недоступного
    SMTP повторился без предела и написал 21 строку журнала) есть прямое
    доказательство, что ретрай без предела приезжает сам, если его не запретить.

    ``action_id`` — ``bigint`` БЕЗ внешнего ключа, как ``resolved_action_id`` у
    ``app.triage_item``: журнал переживает запись, которую описывает (D-15), и
    внешний ключ связал бы их жизненные циклы в обратную сторону.
    """
    columns = _columns(owner, QUEUE_TABLE)
    assert columns, f"таблицы {QUEUE_TABLE} нет — ревизия 0027 её не создала"

    expected = {
        "id": ("bigint", "NO"),
        "tenant_id": ("uuid", "NO"),
        "channel": ("text", "NO"),
        "chat_key": ("text", "NO"),
        "body": ("text", "NO"),
        "action_id": ("bigint", "YES"),
        "interaction_id": ("uuid", "YES"),
        "state": ("text", "NO"),
        "attempts": ("integer", "NO"),
        "not_before": ("timestamp with time zone", "NO"),
        "claimed_at": ("timestamp with time zone", "YES"),
        "sent_at": ("timestamp with time zone", "YES"),
        "failure": ("text", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
    }
    assert columns == expected, (
        "форма очереди разошлась с объявленной: "
        f"{sorted(set(columns.items()) ^ set(expected.items()))}"
    )

    checks = " ".join(
        str(row[0])
        for row in owner.execute(
            "select pg_get_constraintdef(con.oid) from pg_constraint as con"
            " where con.conrelid = %s::regclass and con.contype = 'c'",
            (QUEUE_TABLE,),
        )
    )
    for value in (
        "'queued'",
        "'sending'",
        "'sent'",
        "'failed'",
        "'platform_rejected'",
        "'channel_unreachable'",
    ):
        assert value in checks, f"закрытый перечень не закрыт: {value} не назван ни одним CHECK"


def test_the_queue_carries_the_three_indexes_its_three_questions_need(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Три вопроса — три индекса, и каждый назван своим предметом.

    * забор — частичный по ``state = 'queued'``: очередь бессрочна, а
      незабранных строк в ней меньшинство;
    * сериализация по чату — ``(tenant_id, channel, chat_key, state)``: правило
      «одно сообщение в чат за раз» спрашивается на КАЖДОМ заборе;
    * чтение по сессии — частичный по ``state <> 'sent'``: экран показывает то,
      что ещё не ушло, а ушедшее живёт в ленте, а не в очереди.

    Индекс без вопроса стоит места и времени записи; вопрос без индекса
    становится сканом бессрочной таблицы. Поэтому утверждаются оба направления:
    три названных есть и лишних нет.
    """
    indexes = _indexes(owner, QUEUE_TABLE)
    assert indexes, f"у {QUEUE_TABLE} нет ни одного индекса — таблицы нет вовсе"

    joined = {name: definition.lower() for name, definition in indexes.items()}
    claim = [n for n, d in joined.items() if "where (state = 'queued'::text)" in d]
    assert claim, f"нет частичного индекса забора по state = 'queued': {sorted(joined)}"
    assert any("not_before" in joined[n] for n in claim), (
        "индекс забора не несёт not_before — отложенная строка искалась бы сканом"
    )

    chat = [n for n, d in joined.items() if "chat_key" in d and "state" in d and "where" not in d]
    assert chat, f"нет индекса сериализации по чату: {sorted(joined)}"

    session = [n for n, d in joined.items() if "interaction_id" in d and "where" in d]
    assert session, f"нет частичного индекса чтения по сессии: {sorted(joined)}"


def test_the_queue_is_isolated_by_tenant_in_both_directions(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """``USING`` (чужого не видно) и ``WITH CHECK`` (в чужого не записать) — порознь.

    Разделение не косметическое: замер ``06-04`` показал, что при ОТСУТСТВУЮЩЕМ
    ``WITH CHECK`` Postgres переиспользует ``USING`` как проверку вставки, то
    есть половины держатся разными механизмами и краснеют от разных срывов.
    """
    mine, alien = two_tenants
    _queue(owner, alien, chat_key="-2002")

    _set_tenant(app_conn, mine)
    seen = app_conn.execute(
        f"select count(*) from {QUEUE_TABLE} where tenant_id = %s", (alien,)
    ).fetchone()
    assert seen is not None and seen[0] == 0, "очередь чужого тенанта видна роли приложения"

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute(
            f"insert into {QUEUE_TABLE} (tenant_id, channel, chat_key, body, state)"
            " values (%s, 'telegram', '-3003', 'чужому', 'queued')",
            (alien,),
        )
    app_conn.rollback()


def test_the_application_may_queue_but_not_delete_and_not_mark(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Гранты: ``select, insert`` — и ни ``update``, ни ``delete``.

    ``delete`` не выдан по доводу ``app.mail_message``: строка очереди есть след
    попытки отправки, и право стереть её без следа было бы правом отправить
    сообщение и не оставить об этом ничего.

    ``update`` не выдан по доводу ``app.outbox`` (ревизия ``0013``): пометить
    строку можно ТОЛЬКО через объявленную дверь. Прямой ``update`` дал бы
    процессу право перевести чужую строку в ``sent``, не отправив ничего, — и
    заметить это по флагам RLS было бы нельзя.
    """
    granted = _grants(owner, QUEUE_TABLE)
    assert granted, f"прикладной роли не выдано на {QUEUE_TABLE} ничего — таблицы нет вовсе"
    assert granted == {"select", "insert"}, (
        f"гранты очереди разошлись с объявленными: {sorted(granted)}. Пометка идёт ТОЛЬКО "
        f"дверью, удаления следа отправки не бывает"
    )


# ---------------------------------------------------------------------------
# Тело двери забора: интервал ПАРАМЕТРОМ
# ---------------------------------------------------------------------------


def test_the_claim_door_takes_the_interval_as_a_parameter_and_not_a_literal(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Число лимита в теле применённой ревизии заморозило бы копию себя навсегда.

    Ревизия, уехавшая на контур заказчика, НЕ переписывается — значит литерал
    ``interval '1 second'`` в теле двери означал бы, что смена лимита требует
    новой ревизии, а собственная проба плана ``07-08`` («изменил константу —
    поведение забора обязано измениться») стала бы неспособна покраснеть: дверь
    её константы не читает. Это случай №3 каталога проб, распознанный до
    постановки.

    Утверждение снимается с ОПРЕДЕЛЕНИЯ ФУНКЦИИ в каталоге, а не с текста
    ревизии: миграция могла бы объявить параметр и не воспользоваться им.
    """
    definition = _definition(owner, "app.outbound_claim")
    assert definition, "двери app.outbound_claim нет — ревизия 0027 её не создала"
    assert "p_min_interval interval" in definition, (
        f"дверь забора не принимает интервал параметром: {definition[:400]}"
    )
    assert "p_min_interval" in definition.split(" AS ", 1)[-1], (
        "параметр интервала объявлен и НЕ ИСПОЛЬЗОВАН в теле — объявление без "
        "употребления есть та же заморозка, только незаметная"
    )
    frozen = FROZEN_INTERVAL.search(definition)
    assert frozen is None, (
        f"в теле двери забора стоит литерал длительности: {frozen.group(0) if frozen else ''!r}. "
        f"Ревизия применяется однажды и не переписывается — число обязано приезжать "
        f"параметром вызова"
    )


def test_the_frozen_interval_detector_catches_both_forms_and_lets_the_type_through() -> None:
    """Канарейка сужения: обе половины признака, а не только запрещённая.

    Односторонняя проба сужения слепа (``06-16``): признак, не ловящий
    ``'1 second'::interval``, выглядел бы верным и молчал бы ровно о том, ради
    чего заведён, — а признак, ловящий объявление ТИПА параметра, краснел бы на
    законной двери, и «чинили» бы его снятием параметра.
    """
    for frozen in ("where sent_at > now() - interval '1 second'", "and now() - '1s'::interval"):
        assert FROZEN_INTERVAL.search(frozen), f"признак не увидел замороженный интервал: {frozen}"
    for legal in ("p_min_interval interval", "now() - p_min_interval", "returns interval"):
        assert not FROZEN_INTERVAL.search(legal), f"признак покраснел на законном тексте: {legal}"


# ---------------------------------------------------------------------------
# Поведение двери забора
# ---------------------------------------------------------------------------


def test_the_claim_door_serialises_one_chat_and_lets_other_chats_through(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Обе половины правила: чат сериализован, а РАЗНЫЕ чаты идут параллельно.

    Лимит платформы держит очередь тенанта, а не цикл отправки, и соблюдение
    проверяется ЗАПРОСОМ, а не таймингом (решение фазы). Обе половины несущие:
    правило, запретившее параллельность разных чатов, превратило бы канал
    заказчика с сотней переписок в последовательную ленту на сто секунд.
    """
    mine, other = two_tenants
    _queue(owner, mine, chat_key="-100")
    _queue(owner, mine, chat_key="-100")
    _queue(owner, mine, chat_key="-200")
    _queue(owner, other, chat_key="-300")

    claimed = _claim(app_conn)
    app_conn.rollback()

    chats = [row[3] for row in claimed]
    assert sorted(chats) == ["-100", "-200", "-300"], (
        f"забор вернул не по одной строке на чат: {chats}. Две строки одного чата в "
        f"одном заборе означают две отправки в ту же секунду"
    )
    tenants = {row[1] for row in claimed}
    assert len(tenants) == 2, (
        f"забор оказался НЕ кросс-тенантным: {tenants}. Процесс-отправитель один на "
        f"контур, и без обхода RLS он видит ноль строк"
    )


def test_the_claim_door_holds_the_chat_until_the_attempt_in_flight_is_marked(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Строка в состоянии ``sending`` закрывает ВЕСЬ чат, а не только себя.

    Без этого предиката перезапуск отправителя выдал бы вторую строку того же
    чата, пока первая ещё в полёте, — то есть два сообщения в ту же секунду и
    отказ платформы вместо доставки.
    """
    mine, _ = two_tenants
    _queue(owner, mine, chat_key="-400", state="sending")
    _queue(owner, mine, chat_key="-400")
    _queue(owner, mine, chat_key="-500")

    claimed = _claim(app_conn)
    app_conn.rollback()

    chats = [row[3] for row in claimed]
    assert chats == ["-500"], (
        f"забор выдал строку чата, в котором уже есть попытка в полёте: {chats}"
    )


def test_the_claim_door_respects_the_interval_it_was_given(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Интервал ДЕЙСТВУЕТ, и он ровно тот, который передали, — обе половины.

    Первая половина: чат, в который только что ушло сообщение, при широком окне
    не выдаётся. Вторая: тот же чат при нулевом окне выдаётся сразу. Без второй
    половины узел был бы зелен и у двери, которая не выдаёт НИЧЕГО НИКОГДА.
    """
    mine, _ = two_tenants
    just_now = datetime.now(UTC) - timedelta(milliseconds=200)
    _queue(owner, mine, chat_key="-600", state="sent", sent_at=just_now)
    _queue(owner, mine, chat_key="-600")

    held = _claim(app_conn, interval=timedelta(seconds=30))
    app_conn.rollback()
    assert held == [], (
        f"забор выдал строку чата, в который сообщение ушло 0.2 с назад при окне 30 с: "
        f"{held}. Интервал не применяется"
    )

    passed = _claim(app_conn, interval=timedelta(seconds=0))
    app_conn.rollback()
    assert [row[3] for row in passed] == ["-600"], (
        f"при нулевом окне забор всё равно ничего не выдал: {passed}. Дверь, не "
        f"выдающая ничего никогда, прошла бы первую половину этого узла"
    )


def test_the_claim_door_marks_what_it_took_and_counts_the_attempt(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Забор — это ПОМЕТКА, а не чтение: строка уходит в ``sending`` с ростом попытки.

    Иначе два отправителя, читающие очередь одновременно, отправили бы одно и то
    же дважды, а ``attempts`` остался бы нулём — то есть предел ретраев,
    заведённый вместе с таблицей, некому было бы применить.
    """
    mine, _ = two_tenants
    row_id = _queue(owner, mine, chat_key="-700")

    claimed = _claim(app_conn)
    app_conn.commit()

    assert [row[0] for row in claimed] == [row_id]
    state = owner.execute(
        f"select state, attempts, claimed_at from {QUEUE_TABLE} where id = %s", (row_id,)
    ).fetchone()
    assert state is not None
    assert state[0] == "sending", f"забранная строка осталась в состоянии {state[0]!r}"
    assert state[1] == 1, f"попытка не посчитана: attempts = {state[1]}"
    assert state[2] is not None, "забранная строка без claimed_at — некому заметить зависшую"


def test_the_mark_door_closes_the_attempt_in_all_three_outcomes(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Три исхода попытки, и каждый — своя строка состояния.

    ``sent`` — ушло и датировано; ``failed`` — терминальный отказ с названной
    причиной из закрытого перечня; ``queued`` с отсрочкой — возврат в очередь
    (``retry_after`` платформы приезжает ПАРАМЕТРОМ по той же причине, что и
    интервал забора).
    """
    mine, _ = two_tenants
    sent_id = _queue(owner, mine, chat_key="-810", state="sending")
    failed_id = _queue(owner, mine, chat_key="-820", state="sending")
    retry_id = _queue(owner, mine, chat_key="-830", state="sending")

    app_conn.execute("select app.outbound_mark(%s, 'sent', null, null)", (sent_id,))
    app_conn.execute(
        "select app.outbound_mark(%s, 'failed', 'platform_rejected', null)", (failed_id,)
    )
    app_conn.execute(
        "select app.outbound_mark(%s, 'queued', null, %s)", (retry_id, timedelta(seconds=30))
    )
    app_conn.commit()

    rows = {
        int(row[0]): (str(row[1]), row[2], row[3], row[4])
        for row in owner.execute(
            f"select id, state, sent_at, failure, not_before from {QUEUE_TABLE} where id = any(%s)",
            ([sent_id, failed_id, retry_id],),
        )
    }
    assert rows[sent_id][0] == "sent" and rows[sent_id][1] is not None, (
        f"успешная отправка не датирована: {rows[sent_id]}"
    )
    assert rows[failed_id][0] == "failed" and rows[failed_id][2] == "platform_rejected", (
        f"терминальный отказ не назван: {rows[failed_id]}"
    )
    assert rows[retry_id][0] == "queued", f"возврат в очередь не случился: {rows[retry_id]}"
    assert rows[retry_id][3] > datetime.now(UTC), (
        f"возврат в очередь не отложен: {rows[retry_id][3]}. Ретрай без отсрочки — "
        f"это цикл без предела, замеренный D30"
    )


def test_the_mark_door_touches_nothing_that_is_not_in_flight(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Пометка адресует ТОЛЬКО забранную строку — иначе она переписывает историю.

    Строка, уже уехавшая в ``sent``, повторной пометкой не возвращается: краш
    между отправкой и пометкой обязан давать повтор ПОПЫТКИ, а не отмену
    состоявшегося факта.
    """
    mine, _ = two_tenants
    queued_id = _queue(owner, mine, chat_key="-910")
    sent_id = _queue(owner, mine, chat_key="-920", state="sent", sent_at=datetime.now(UTC))

    app_conn.execute("select app.outbound_mark(%s, 'sent', null, null)", (queued_id,))
    app_conn.execute(
        "select app.outbound_mark(%s, 'failed', 'platform_rejected', null)", (sent_id,)
    )
    app_conn.commit()

    states = {
        int(row[0]): str(row[1])
        for row in owner.execute(
            f"select id, state from {QUEUE_TABLE} where id = any(%s)", ([queued_id, sent_id],)
        )
    }
    assert states[queued_id] == "queued", (
        f"пометка тронула незабранную строку: {states[queued_id]!r}. Отправить её никто "
        f"не отправлял"
    )
    assert states[sent_id] == "sent", (
        f"пометка переписала состоявшуюся отправку: {states[sent_id]!r}"
    )


# ---------------------------------------------------------------------------
# Третья дверь: кросс-тенантное чтение конфига каналов
# ---------------------------------------------------------------------------


def test_the_channel_list_door_reads_across_tenants_and_only_the_enabled(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Дверь конфига каналов — калька ``app.mailbox_list`` и по форме, и по доводу.

    У ``app.messenger_channel`` (ревизия ``0026``) читателя не было вовсе:
    политика таблицы per-tenant, а процессы канала — приёмник и отправитель —
    КРОСС-тенантные, и ролью приложения без tenant-GUC они видят ноль строк.
    Ходить владельцем отвергнуто: на модели «приложение намеренно не владелец»
    стоит достоверность аудита.

    Возвращаются ТОЛЬКО включённые каналы — ровно как у почты: выключенный
    канал не опрашивают и в него не пишут. ``forbidden_by_law`` при этом
    возвращается ЗНАЧЕНИЕМ, а не фильтруется: запрет по праву есть причина
    ЗАГЛУШКИ, а заглушку положено ПОКАЗАТЬ человеку и записать в лог, а не
    молча пропустить строку.
    """
    mine, other = two_tenants
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file)"
        " values (%s, 'telegram', true, '/run/secrets/tg')",
        (mine,),
    )
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, forbidden_by_law)"
        " values (%s, 'telegram', true, true)",
        (other,),
    )
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled)"
        " values (%s, 'whatsapp', false)",
        (mine,),
    )

    listed = {
        (uuid.UUID(str(row[0])), str(row[1])): row
        for row in app_conn.execute("select * from app.messenger_channel_list()")
    }
    app_conn.rollback()

    assert (mine, "telegram") in listed, (
        "дверь не вернула включённый канал своего тенанта — читателя у конфига по-прежнему нет"
    )
    assert (other, "telegram") in listed, (
        "дверь не кросс-тенантная: процесс канала увидит ноль строк ровно так же, как "
        "видел бы их без двери"
    )
    assert (mine, "whatsapp") not in listed, (
        "дверь вернула ВЫКЛЮЧЕННЫЙ канал: процесс пошёл бы в платформу, которую "
        "администратор не включал"
    )
    assert True in tuple(listed[(other, "telegram")]), (
        f"запрет по праву не доехал значением: {listed[(other, 'telegram')]}. "
        f"Отфильтрованная строка означала бы заглушку без причины"
    )


def test_all_three_doors_exist_and_run_as_the_owner_of_the_schema(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Три двери, и каждая — ``security definer``. Ни одной лишней, ни одной чужой.

    Узел не подменяет контракт ``SECURITY_DEFINER_FUNCTIONS``
    (``tests/boundary/test_db_guards.py`` сверяет МНОЖЕСТВО имён схемы) — он
    утверждает обратную половину: что названные ревизией три функции существуют
    и что обход RLS у них ДЕЙСТВИТЕЛЬНО объявлен. Отсутствие имени в контракте
    зелено и при отсутствии самой функции; здесь каждая спрашивается поимённо.
    """
    for name in DOORS:
        schema, _, function = name.partition(".")
        row = owner.execute(
            "select p.prosecdef from pg_proc as p"
            "  join pg_namespace as n on n.oid = p.pronamespace"
            " where n.nspname = %s and p.proname = %s",
            (schema, function),
        ).fetchone()
        assert row is not None, f"двери {name} нет — ревизия 0027 её не создала"
        assert row[0] is True, (
            f"{name} объявлена без security definer — кросс-тенантный процесс увидит "
            f"через неё ноль строк, и это будет выглядеть как пустая очередь"
        )


# ---------------------------------------------------------------------------
# Право: половина ДЕКЛАРАЦИИ (вторая половина — узел ревизии в test_migrations)
# ---------------------------------------------------------------------------


def test_the_send_capability_reaches_fresh_tenants_through_the_declaration() -> None:
    """Половина ПЕРВАЯ права: свежий тенант берёт его из ``DEFAULT_ROLES``.

    Онбординг и сид читают декларацию, а не ревизии, — значит право, выданное
    только миграцией данных, до свежего контура не доедет никогда. Вторая
    половина (существующие контуры) — узел ревизии в ``test_migrations.py``;
    обе покраснели поодиночке пробой срывом плана ``07-06``.

    ``agent`` право НЕ получает, и это утверждается здесь же: поверхности
    ``agent`` у команды нет вовсе (``surfaces = {"api"}``), и право у роли
    агента выглядело бы разрешением на то, чего команда ему не предлагает.
    """
    from corecrm.app.defaults import DEFAULT_ROLES
    from corecrm.domain.access import Role

    granted = {
        role.value: {str(item) for item in caps.capabilities}
        for role, caps in DEFAULT_ROLES.items()
    }
    for code in SENDING_ROLES:
        assert MESSENGER_SEND in granted[code], (
            f"роль {code} не получает {MESSENGER_SEND} из декларации: на свежем контуре "
            f"«Ответить» ответит Forbidden"
        )
    for code in NON_SENDING_ROLES:
        assert MESSENGER_SEND not in granted[code], (
            f"роль {code} получила {MESSENGER_SEND}: поверхности agent у команды нет"
        )
    assert Role.MANAGER.value in SENDING_ROLES, (
        "право не доехало до менеджера — а «ответить из карточки» и «отправить письмо» "
        "есть одна и та же работа с записями"
    )


# ---------------------------------------------------------------------------
# Команда: декларация
# ---------------------------------------------------------------------------


def test_the_command_is_offered_to_people_and_not_to_the_agent() -> None:
    """Декларация ``telegram.send`` целиком, включая то, чего в ней НЕТ.

    ``surfaces = {"api"}`` без ``"agent"``, и рубеж держат ТРИ существующих
    гейта, а не эта строка: добавление ``"agent"`` красит
    ``test_every_agent_command_has_a_first_button_label`` и
    ``test_every_agent_command_has_a_row_in_the_default_policy_set``
    (проба срывом плана ``07-06``). Здесь утверждается сама декларация — без
    неё гейты доказывали бы согласие пустого множества с пустым.

    ``COMPENSATABLE`` БЕЗ зарегистрированной компенсации: сообщение ушло, и
    обратный дифф его не вернёт. Откат отвечает ``NOT_REVERSIBLE`` честно, а не
    делает вид, что отменил. Это ровно тот случай, которым перечисление
    объясняет своё значение, и он проверяется отсутствием имени в реестре
    компенсаций, а не докстрокой.
    """
    from corecrm.app.commands.action_revert import compensations
    from corecrm.app.commands.base import Reversibility
    from corecrm.app.commands.telegram_send import SendTelegramMessage

    meta = SendTelegramMessage.Meta
    assert meta.name == "telegram.send"
    assert meta.surfaces == frozenset({"api"}), (
        f"поверхности команды: {sorted(meta.surfaces)}. Фаза про КАНАЛ, а не про новый "
        f"рот агента — и ни один критерий фазы agent-поверхности не требует"
    )
    assert meta.capability == MESSENGER_SEND
    assert meta.reversibility is Reversibility.COMPENSATABLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id"), (
        f"субъект команды {meta.subject}. Субъект-взаимодействие потребовал бы правки "
        f"механики фазы 1: шина пишет строку ленты только при субъекте-клиенте, и того "
        f"же требует откат"
    )
    assert meta.idempotency == "required"
    assert "telegram.send" not in compensations(), (
        "у отправки объявлена компенсация. Отправленное сообщение необратимо ПО "
        "СУЩЕСТВУ, как письмо: компенсации нет и быть не может"
    )


def test_the_command_has_no_argument_for_writing_first() -> None:
    """Ловушка 1: ``to_username``/``phone``/``chat_id`` в аргументах — неверная модель канала.

    Бот не может написать первым: чат заводит ЧЕЛОВЕК, и адресат ответа
    приезжает СЕССИЕЙ, а не полем. Поле адресата означало бы обещание
    поверхности, которого платформа не выполняет.

    Множество полей перебирается у ЖИВОЙ модели, а не сверяется со списком
    запрещённых имён: узел, перебирающий свой список, слеп к шестому имени
    (находка ``07-02`` на собственном узле).
    """
    from corecrm.app.commands.telegram_send import SendTelegramMessage

    fields = set(SendTelegramMessage.model_fields)
    assert fields == {"client_id", "interaction_id", "body"}, (
        f"аргументы команды: {sorted(fields)}. Новое поле обязано быть объяснено: "
        f"адресат приезжает сессией, а не полем"
    )


def test_the_body_ceiling_is_declared_once_and_reaches_the_contract() -> None:
    """Потолок реплики — ОДНО объявление и ОДНО число на обе стороны канала.

    Платформа документирует один предел текста сообщения (4096 знаков в
    кодовых единицах UTF-16) и применяет его к ``sendMessage`` так же, как к
    входящему ``message.text``. Поэтому исходящий потолок НЕ заводит второго
    числа: он именует то же, что уже объявлено разбором входящих
    (``messenger/parse.MAX_BODY_CHARS``). Два числа из одной строки
    документации разошлись бы молча — ровно тот дефект, которым фаза 2 уронила
    потолок вопроса (объявлен ТРИЖДЫ из ДВУХ источников).

    ``maxLength`` в схеме команды — это то, чем потолок доезжает до интерфейса:
    контракт один на HTTP-поверхность и на браузер, и второй копии числа в
    ``copy.ts`` не заводится.
    """
    from corecrm.app.commands import telegram_send
    from corecrm.app.messenger.parse import MAX_BODY_CHARS

    assert telegram_send.MAX_MESSAGE_CHARS == MAX_BODY_CHARS, (
        "потолок исходящей реплики разошёлся с потолком входящей: одна строка "
        "документации платформы, два числа в продукте"
    )
    source = (
        pathlib.Path(telegram_send.__file__).read_text(encoding="utf-8")
        if telegram_send.__file__
        else ""
    )
    assert re.search(r"^MAX_MESSAGE_CHARS: Final = MAX_BODY_CHARS$", source, re.MULTILINE), (
        "объявление потолка обязано быть ССЫЛКОЙ на единственный дом числа, а не "
        "литералом: литерал здесь и есть второй дом"
    )
    assert str(MAX_BODY_CHARS) not in source, (
        f"число {MAX_BODY_CHARS} записано в модуле команды литералом — второй дом"
    )
    schema = telegram_send.SendTelegramMessage.model_json_schema()
    assert schema["properties"]["body"]["maxLength"] == telegram_send.MAX_MESSAGE_CHARS, (
        "потолок не доехал до контракта: интерфейс взял бы его из своей копии либо не взял вовсе"
    )


# ---------------------------------------------------------------------------
# Команда: поведение
# ---------------------------------------------------------------------------


def _enable_channel(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    channel: str = "telegram",
    token_file: str = "/run/secrets/tg",
    confirmed: bool = True,
) -> None:
    """Включить канал тенанту — ВЛАДЕЛЬЦЕМ, как это сделает ``corecrm channel set``.

    Строку конфига кладёт администратор контура ролью-владельцем (решение
    ревизии ``0026``: прикладной роли выдан ``select`` и колоночный
    ``update (last_seen_at)``, включить себе канал она не может). Без строки
    канал заглушён по причине ``not_configured``, и команда отказывает — то
    есть узел успешного ответа БЕЗ этой строки мерил бы отказ.

    **«Канал работает» — это ДВА шага, а не один (`D48`).** Глагол
    администратора закрывает ДЕКЛАРАЦИЮ и физически не может закрыть
    НАБЛЮДЕНИЕ: токен выдаёт платформа, а обёртка контура кладёт заготовку
    нулевой длины (`D21`). Наблюдение пишет процесс, и ровно ту колонку, на
    которую ревизия ``0026`` выдала прикладной роли колоночный грант. Поэтому
    ``confirmed=True`` делает здесь то же, что ``cli._tg_touch_channel``.

    ``confirmed=False`` — не «выключить обратно», а ОТДЕЛЬНОЕ состояние:
    декларация есть, наблюдения нет. Это состояние по умолчанию свежего
    контура, и до `WR-02` команда в нём принимала строку в очередь, тогда как
    оба экрана объявляли канал заглушённым.
    """
    conn.execute(
        "insert into app.messenger_channel"
        " (tenant_id, channel, enabled, token_file, last_seen_at)"
        " values (%s, %s, true, %s, %s)"
        " on conflict (tenant_id, channel) do update"
        "   set enabled = true, last_seen_at = excluded.last_seen_at",
        (tenant_id, channel, token_file, datetime.now(UTC) if confirmed else None),
    )


def _session(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    *,
    channel: str = "telegram",
    chat_key: str | None = "-1001",
) -> uuid.UUID:
    """Сессия канала: строка ``public.interaction`` и, при ``chat_key``, провенанс.

    ``chat_key=None`` строит сессию БЕЗ единой реплики — то есть без координаты
    чата. Обстановка не выдумана: сессия, у которой провенанс не доехал, — это
    ровно то состояние, в котором отвечать некуда, и оно обязано отвечать тем же
    текстом, что и три остальных.
    """
    interaction_id = uuid.uuid4()
    occurred = datetime.now(UTC)
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, body, record_class)"
        " values (%s, %s, %s, %s, 'in', %s, %s, 'observed')",
        (interaction_id, tenant_id, client_id, channel, occurred, "Здравствуйте!"),
    )
    if chat_key is not None:
        conn.execute(
            "insert into app.messenger_message"
            " (id, tenant_id, channel, external_key, chat_key, direction, body_text,"
            "  body_offset, raw, occurred_at, classification, interaction_id)"
            " values (%s, %s, %s, %s, %s, 'in', %s, 0, %s::jsonb, %s, 'history', %s)",
            (
                uuid.uuid4(),
                tenant_id,
                channel,
                f"{chat_key}:{uuid.uuid4().hex[:8]}",
                chat_key,
                "Здравствуйте!",
                '{"update_id": 1}',
                occurred,
                interaction_id,
            ),
        )
    return interaction_id


def _reply(
    client_id: uuid.UUID, interaction_id: uuid.UUID, body: str = "Счёт направим завтра."
) -> Any:
    """Полезная нагрузка команды. Адресата в ней нет и быть не может."""
    from corecrm.app.commands.telegram_send import SendTelegramMessage
    from corecrm.domain.ids import ClientId

    return SendTelegramMessage(
        client_id=ClientId(client_id), interaction_id=interaction_id, body=body
    )


@pytest.mark.slow
async def test_the_reply_lands_in_the_queue_and_nothing_leaves_the_contour(
    database: Any, domain: Any, owner: psycopg.Connection[TupleRow]
) -> None:
    """Команда кладёт РОВНО ОДНУ строку очереди и не совершает внешнего эффекта.

    Внешнего эффекта у неё нет вовсе — и это не осторожность, а решение с
    названной ценой. Отправка в обработчике означала бы порядок ``email.send``,
    где отказ транспорта есть отказ команды; здесь так нельзя: платформа держит
    лимит не более одного сообщения в секунду на чат, и команда, ждущая своей
    секунды, держала бы HTTP-запрос человека и транзакцию БД.

    Цена названа честно: между нажатием и уходом сообщения существует окно, и
    отмена в нём НЕ строится (это была бы вторая команда, второй класс
    обратимости и второе право).
    """
    from corecrm.app.bus import CommandBus

    _enable_channel(owner, domain.tenant_id)
    client_id = seed_client(owner, domain)
    interaction_id = _session(owner, domain.tenant_id, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)

    outcome = await CommandBus(database).execute(
        _reply(client_id, interaction_id), actor, idempotency_key=f"tg-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok", f"отправка не прошла шину: {outcome}"

    rows = list(
        owner.execute(
            "select channel, chat_key, body, state, action_id, interaction_id, attempts"
            f"  from {QUEUE_TABLE} where tenant_id = %s",
            (domain.tenant_id,),
        )
    )
    assert len(rows) == 1, f"в очереди {len(rows)} строк вместо одной: {rows}"
    channel, chat_key, body, state, action_id, queued_interaction, attempts = rows[0]
    assert channel == "telegram"
    assert chat_key == "-1001", "координата чата взята не из сессии"
    assert body == "Счёт направим завтра."
    assert state == "queued", f"строка положена в состоянии {state!r} — забирать её нечему"
    assert action_id == int(outcome.action_id), (
        "строка очереди не помнит действия, которым положена: журнал и очередь "
        "разошлись бы на первом же разборе инцидента"
    )
    assert uuid.UUID(str(queued_interaction)) == interaction_id
    assert attempts == 0, "попытка посчитана до того, как её кто-либо сделал"


@pytest.mark.slow
async def test_the_handler_writes_no_feed_row_at_all(
    database: Any, domain: Any, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строку ленты пишет запись реплики отправителем, а НЕ команда.

    Две строки об одной отправке — то самое двоение одного факта, от которого
    защищает правило единственного писателя: человек перестаёт понимать,
    сколько раз сообщение ушло. Обработчик аннотирован ``-> None``, шина без
    ``FeedFacts`` строки не пишет, и здесь это проверяется ФАКТОМ в базе, а не
    аннотацией — между ними стоит шина.

    Отсюда же следует, что подписи в словаре ленты команде не положено, и это
    утверждается своим узлом в ``tests/boundary/test_agent_surface_copy.py``.
    """
    from corecrm.app.bus import CommandBus

    _enable_channel(owner, domain.tenant_id)
    client_id = seed_client(owner, domain)
    interaction_id = _session(owner, domain.tenant_id, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)

    outcome = await CommandBus(database).execute(
        _reply(client_id, interaction_id), actor, idempotency_key=f"tg-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    written = owner.execute(
        "select count(*) from public.history_event where tenant_id = %s and action_id = %s",
        (domain.tenant_id, int(outcome.action_id)),
    ).fetchone()
    assert written is not None and written[0] == 0, (
        "команда оставила строку ленты. Единица ленты у канала — СЕССИЯ, которая "
        "растёт, и пишет её запись реплики (план 07-11); строка «действие "
        "telegram.send» рядом с ней означала бы две записи об одной отправке"
    )


@pytest.mark.slow
async def test_a_reply_with_nowhere_to_go_is_refused_by_one_text_in_all_four_situations(
    database: Any, domain: Any, owner: psycopg.Connection[TupleRow]
) -> None:
    """Четыре обстановки — ОДИН текст, и это правило D-18, а не экономия слов.

    Обстановки: сессии нет вовсе; сессия ЧУЖОГО клиента; сессия не мессенджерная
    (почта); сессия мессенджерная, но без единой реплики — то есть без
    координаты чата. Различие текстов раскрыло бы существование чужой записи:
    «не ваш клиент» и «такой сессии нет» суть разные ответы об одном и том же
    идентификаторе.
    """
    from corecrm.app.bus import CommandBus, CommandRejected
    from corecrm.app.commands.telegram_send import REPLY_TARGET_MISSING

    client_id = seed_client(owner, domain)
    other_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (other_id, domain.tenant_id, "ООО «Чужой»", "Чужой", "7707083894", domain.admin.user_id),
    )
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)
    bus = CommandBus(database)

    situations = {
        "сессии нет": uuid.uuid4(),
        "чужой клиент": _session(owner, domain.tenant_id, other_id),
        # Провенанса у почтовой сессии нет ПО ПОСТРОЕНИЮ: CHECK на
        # app.messenger_message закрывает перечень каналов, и строки с
        # channel = 'email' в ней не бывает.
        "не мессенджерная": _session(
            owner, domain.tenant_id, client_id, channel="email", chat_key=None
        ),
        "без координаты чата": _session(owner, domain.tenant_id, client_id, chat_key=None),
    }
    for name, interaction_id in situations.items():
        with pytest.raises(CommandRejected, match=re.escape(REPLY_TARGET_MISSING)) as refused:
            await bus.execute(
                _reply(client_id, interaction_id), actor, idempotency_key=f"tg-{uuid.uuid4()}"
            )
        assert str(refused.value) == REPLY_TARGET_MISSING, (
            f"обстановка «{name}» ответила своим текстом: {refused.value}. Различие "
            f"текстов раскрывает существование чужой записи (D-18, правило 4)"
        )

    queued = owner.execute(
        f"select count(*) from {QUEUE_TABLE} where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert queued is not None and queued[0] == 0, "отказанный ответ всё-таки встал в очередь"


@pytest.mark.slow
async def test_a_stubbed_channel_refuses_and_leaves_the_operational_line(
    database: Any,
    domain: Any,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Первая ЖИВАЯ точка эмиссии заглушки — ``STUB_EMISSION_SITES[0]``.

    До этого плана точек вызова ``emit_channel_stub`` было НОЛЬ, и гейт домов
    заглушки объявлял это вслух (``07-03``). Здесь появляется первая: человек
    жмёт «Ответить» в канал, у которого есть действующая причина заглушки, — и
    получает отказ, а эксплуатация получает строку со ВСЕМИ причинами.

    Канал пробы — WhatsApp: у него причина ВРОЖДЁННАЯ (входящие Cloud API
    требуют публичного вебхука, самоподписанные сертификаты не поддерживаются),
    то есть заглушка не снимается ни включением, ни настройкой. Обстановка не
    синтетическая — это состояние продукта.
    """
    from corecrm.app.bus import CommandBus, CommandRejected
    from corecrm.app.commands import telegram_send

    written: list[tuple[str, dict[str, object]]] = []

    class Recorder:
        def warning(self, event: str, **fields: object) -> None:
            written.append((event, fields))

    monkeypatch.setattr(telegram_send, "log", Recorder())

    client_id = seed_client(owner, domain)
    interaction_id = _session(owner, domain.tenant_id, client_id, channel="whatsapp")
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)

    with pytest.raises(CommandRejected, match=re.escape(telegram_send.CHANNEL_IS_STUBBED)):
        await CommandBus(database).execute(
            _reply(client_id, interaction_id), actor, idempotency_key=f"tg-{uuid.uuid4()}"
        )

    queued = owner.execute(
        f"select count(*) from {QUEUE_TABLE} where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert queued is not None and queued[0] == 0, (
        "заглушённый канал всё-таки принял строку в очередь — отправитель однажды "
        "попробовал бы её отправить"
    )
    stub_lines = [fields for event, fields in written if event == "channel.stub"]
    assert stub_lines, (
        f"строки channel.stub нет: {written}. Заглушка без записи в лог — это отказ, "
        f"который эксплуатация не может ни увидеть, ни объяснить"
    )
    assert stub_lines[0]["channel"] == "whatsapp"
    assert stub_lines[0]["reasons"], "лог не назвал ни одной причины"


@pytest.mark.slow
async def test_a_channel_no_process_confirmed_is_refused_by_the_command_as_well(
    database: Any,
    domain: Any,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ТРЕТИЙ дом аргумента правила заглушки согласован с первыми двумя (`D48`).

    `D48` назвал двух потребителей колонки `enabled` прямым текстом: «читающие
    поверхности **и команда** берут КОЛОНКУ». Починка `D48` перевела на
    конъюнкцию `enabled and last_seen_at is not None` только первого, и команда
    осталась СТРОГО МЯГЧЕ поверхности, которая её охраняет: состояние
    «декларация есть, наблюдения нет» Экран 26 объявляет `not_configured`, а
    `POST /api/commands/telegram.send` в ту же секунду принимал строку в
    очередь. Клиент API получал `200` на канал, который продукт в двух других
    местах объявил неработающим.

    Второе следствие того же разъезда — нарушение `CHAN-13`: ветка `if reasons:`
    не срабатывала, то есть строки `channel.stub` от команды в логе не
    появлялось РОВНО в том состоянии, ради которого `D48` и чинился.

    **Узел утверждает ОБА дома на ОДНОЙ обстановке**, а не только команду:
    утверждение «команда не мягче поверхности» невыразимо одним из них, и узел
    на одной команде остался бы зелёным у починки, которая развела их заново в
    другую сторону.
    """
    from corecrm.app.bus import CommandBus, CommandRejected
    from corecrm.app.commands import telegram_send
    from corecrm.app.queries.channels import tenant_channels

    written: list[tuple[str, dict[str, object]]] = []

    class Recorder:
        def warning(self, event: str, **fields: object) -> None:
            written.append((event, fields))

    monkeypatch.setattr(telegram_send, "log", Recorder())

    client_id = seed_client(owner, domain)
    interaction_id = _session(owner, domain.tenant_id, client_id)
    # ДЕКЛАРАЦИЯ без НАБЛЮДЕНИЯ — состояние по умолчанию свежего контура:
    # администратор включил канал и назвал путь, процесс в платформу ещё не
    # сходил либо сходил и получил отказ.
    _enable_channel(owner, domain.tenant_id, confirmed=False)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)

    # С быстрой задачи `261108-u11` поверхность называет такой канал ПОДКЛЮЧЁННЫМ
    # (причины нет: владелец его объявил, и так же его называет «Здоровье») и НЕ
    # пригодным к отправке (`available` ложно: процесс не подтвердил). «Команда
    # не мягче поверхности» поэтому сверяется по `available`, а не по причине.
    async with database.unit_of_work(actor) as uow:
        surface = {
            row.channel: (row.available, row.stub_reason) for row in await tenant_channels(uow)
        }
    assert surface["telegram"] == (False, None), (
        f"обстановка узла не та: поверхность не назвала канал подключённым и не "
        f"пригодным к отправке ({surface})"
    )

    with pytest.raises(CommandRejected, match=re.escape(telegram_send.CHANNEL_IS_STUBBED)):
        await CommandBus(database).execute(
            _reply(client_id, interaction_id), actor, idempotency_key=f"tg-{uuid.uuid4()}"
        )

    queued = owner.execute(
        f"select count(*) from {QUEUE_TABLE} where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert queued is not None and queued[0] == 0, (
        "команда приняла в очередь канал, который поверхность в ту же секунду "
        "объявила непригодным к отправке: команда мягче охраняющего её экрана"
    )
    stub_lines = [fields for event, fields in written if event == "channel.stub"]
    assert stub_lines, (
        f"строки channel.stub нет: {written}. `CHAN-13` требует заглушку И в UI, И в логе, "
        f"а это ровно то состояние, ради которого чинился D48"
    )
    assert stub_lines[0]["channel"] == "telegram"
    assert "not_configured" in [str(reason) for reason in stub_lines[0]["reasons"]], (  # type: ignore[union-attr]
        f"лог назвал не ту причину: {stub_lines[0]}"
    )


@pytest.mark.slow
async def test_the_same_idempotency_key_does_not_queue_a_second_message(
    database: Any, domain: Any, owner: psycopg.Connection[TupleRow]
) -> None:
    """Повтор с тем же ключом не кладёт второй строки — утверждается ЧИСЛОМ строк.

    Ключ обязателен (``idempotency = "required"``) по той же причине, что у
    agent-поверхностных команд фазы 6: повторная доставка события обязана дать
    одну отправку, а не две. Здесь цена ошибки выше, чем у записи в БД: вторая
    строка очереди означает второе сообщение КЛИЕНТУ, и отменить его нечем.
    """
    from corecrm.app.bus import CommandBus

    _enable_channel(owner, domain.tenant_id)
    client_id = seed_client(owner, domain)
    interaction_id = _session(owner, domain.tenant_id, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, MESSENGER_SEND)
    bus = CommandBus(database)
    key = f"tg-{uuid.uuid4()}"

    first = await bus.execute(_reply(client_id, interaction_id), actor, idempotency_key=key)
    second = await bus.execute(_reply(client_id, interaction_id), actor, idempotency_key=key)

    assert first.outcome == "ok"
    queued = owner.execute(
        f"select count(*) from {QUEUE_TABLE} where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert queued is not None and queued[0] == 1, (
        f"повтор с тем же ключом положил {queued[0] if queued else '?'} строк. Вторая "
        f"строка очереди — это второе сообщение клиенту, и отменить его нечем"
    )
    assert second.action_id == first.action_id, (
        "повтор завёл новое действие: ключ идемпотентности не сработал"
    )
