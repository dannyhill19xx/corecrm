"""Falsifiable-узлы ревизии 0026: провенанс реплики канала и конфиг канала тенанта.

Предмет узлов — **форма схемы и её границы**, а не мессенджер: ни одного
сетевого вызова здесь нет и не будет. Поэтому маркера ``slow`` тоже нет — узлы
обязаны краснеть в момент правки миграции, а не через полчаса (то же решение и
тот же довод, что у ``test_mail_migration.py`` ревизии ``0013``).

Что именно ловится, по одному симптому на узел:

* **Повтор апдейта создаёт вторую строку истории.** Платформа перевыдаёт
  апдейт при любом обрыве long polling, и «воркер аккуратный» защитой не
  является: идемпотентность обязана держаться ОГРАНИЧЕНИЕМ (CHAN-02), потому
  что ограничение действует и на код, который напишут после нас.
* **Сессия чужого тенанта видна роли приложения.** Обе половины рубежа
  проверяются порознь: ``USING`` (чужого не видно) и ``WITH CHECK`` (в чужого
  не записать). Разделение не косметическое — замер ``06-04`` показал, что
  при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` Postgres переиспользует ``USING`` как
  проверку вставки, то есть половины держатся разными механизмами и краснеют
  от разных срывов.
* **Значение токена бота в схеме.** Строка конфига читается прикладной ролью;
  колонка со значением секрета сделала бы эту дорогу дорогой к секрету
  (T-07-01-02). Утверждается ЗАПРОСОМ к каталогу, а не комментарием в
  ревизии, и предикат сужен так, что ``token_file`` (путь) законен, а
  ``token`` (значение) — нет. Проверяются ОБЕ половины сужения.
* **Смещение реплики вычисляется при чтении.** ``body_offset`` обязан быть
  хранимой колонкой: подсветка цитаты ищет реплику КООРДИНАТОЙ (P7-07), а
  генерируемая колонка или вычисление в запросе означали бы второй разбор
  склеенного тела сессии на каждой странице ленты.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.db]

#: Таблицы ревизии 0026 — в одном месте, потому что их перебирают три контекста
#: (изоляция, уборка и скан секретов). Разошедшиеся копии списка проверяли бы
#: разные множества: ровно тот дефект, которым ``MAIL_TABLES`` фазы 3 не даёт
#: себе стать.
MESSENGER_TABLES = ("app.messenger_message", "app.messenger_channel")

#: Слова, наличие которых в имени колонки означает, что в строке лежит САМО
#: ЗНАЧЕНИЕ секрета. Список закрытый — открытый («всё, что похоже») не
#: проверяем и не воспроизводим.
SECRET_WORDS = ("token", "secret", "password", "apikey", "api_key")

#: Единственная законная форма секрета в схеме — ПУТЬ к файлу в контуре.
#: Прецедент дословный: ``app.mailbox.password_file`` (ревизия ``0013``).
#: Это исключение и СУЖАЕТ признак выше, поэтому обе половины сужения
#: проверяются узлом-канарейкой: без неё ``token_file`` был бы ложным
#: срабатыванием, а с ней — ``bot_token`` мог бы просочиться.
SECRET_PATH_SUFFIX = "_file"

_MESSAGE_INSERT = (
    "insert into app.messenger_message (id, tenant_id, channel, external_key, chat_key,"
    " direction, sender_key, sender_display, body_text, body_offset, raw, occurred_at,"
    " classification)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)"
)

#: Строку конфига кладёт ВЛАДЕЛЕЦ — так же, как её положит `corecrm channel set`
#: (план 07-18): включение канала есть конфиг контура, а не действие
#: приложения.
_CHANNEL_INSERT = (
    "insert into app.messenger_channel (tenant_id, channel, enabled, token_file)"
    " values (%s, %s, %s, %s)"
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_mail_migration.app_conn``.

    Владельцем эти узлы доказывались бы вакуумно: суперпользователя
    ``FORCE ROW LEVEL SECURITY`` не останавливает, и «RLS держит» была бы
    зелёной со снятой политикой. Не autocommit: узлам нужен
    ``set_config(..., true)``, живущий ровно до конца транзакции.
    """
    password = f"msg{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


@pytest.fixture
def two_tenants(owner: psycopg.Connection[TupleRow]) -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    """Два свежих тенанта. Убирает за собой всё, что узлы в них положили."""
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"g-{tenant_id.hex[:12]}", "Мессенджерный узел"),
        )
    yield pair
    for table in MESSENGER_TABLES:
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _message_params(
    tenant_id: uuid.UUID,
    *,
    channel: str = "telegram",
    external_key: str | None = None,
    chat_key: str = "-1001",
    direction: str = "in",
    body_offset: int = 0,
    classification: str = "history",
) -> tuple[object, ...]:
    """Параметры INSERT одной реплики. ``raw`` — апдейт целиком, как он пришёл."""
    message_id = uuid.uuid4()
    key = external_key if external_key is not None else f"{chat_key}:{message_id.hex[:8]}"
    return (
        message_id,
        tenant_id,
        channel,
        key,
        chat_key,
        direction,
        "77001",
        "Пётр Смирнов",
        "Здравствуйте! Когда будет счёт?",
        body_offset,
        json.dumps({"update_id": 1, "message": {"text": "Здравствуйте! Когда будет счёт?"}}),
        datetime.now(UTC),
        classification,
    )


def _holds_a_secret_value(column: str) -> bool:
    """Несёт ли колонка с таким именем ЗНАЧЕНИЕ секрета.

    Признак сужен ровно одним исключением — суффиксом пути, — и сужение здесь
    же и проверяется канарейкой: односторонняя проба сужения слепа (``06-16``).
    """
    lowered = column.lower()
    if lowered.endswith(SECRET_PATH_SUFFIX):
        return False
    return any(word in lowered for word in SECRET_WORDS)


def _columns(
    conn: psycopg.Connection[TupleRow], schema: str, table: str
) -> dict[str, tuple[str, str]]:
    """Колонка → (тип, nullable) по каталогу, а не по тексту ревизии."""
    return {
        str(row[0]): (str(row[1]), str(row[2]))
        for row in conn.execute(
            "select column_name, data_type, is_nullable"
            "  from information_schema.columns"
            " where table_schema = %s and table_name = %s",
            (schema, table),
        )
    }


def _checks(conn: psycopg.Connection[TupleRow], table: str) -> dict[str, str]:
    """CHECK-ограничения таблицы: имя → текст определения."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select con.conname, pg_get_constraintdef(con.oid)"
            "  from pg_constraint con"
            " where con.conrelid = %s::regclass and con.contype = 'c'",
            (table,),
        )
    }


def _indexes(conn: psycopg.Connection[TupleRow], schema: str, table: str) -> dict[str, str]:
    """Индексы таблицы: имя → определение. Порядок сортировки — часть определения."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes where schemaname = %s and tablename = %s",
            (schema, table),
        )
    }


# ---------------------------------------------------------------------------
# Провенанс реплики канала
# ---------------------------------------------------------------------------


def test_the_provenance_table_carries_the_declared_shape(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Форма ``app.messenger_message`` — калька ``app.mail_message`` с названными отличиями.

    Отличий ровно три, и каждое проверяется здесь, а не подразумевается:

    * ``direction`` есть СРАЗУ и он ``not null``. У письма направление
      выводится из папки (``INBOX``/``Sent``), у сообщения оно приезжает в
      самом апдейте — выводить его неоткуда и незачем.
    * ``folder``/``uid``/``uidvalidity`` отсутствуют вовсе: у канала нет ни
      папок, ни UID-пространства, и колонка «на всякий случай» в бессрочной
      таблице стоит дороже, чем кажется.
    * ``body_offset`` добавлен, и его у письма нет: письмо ЕСТЬ единица, а
      сессия РАСТЁТ.

    ``interaction_id`` nullable намеренно — тот же довод, что у почты: шум
    сохраняется (его можно переклассифицировать), но истории не создаёт.
    """
    columns = _columns(owner, "app", "messenger_message")
    assert columns, "таблицы app.messenger_message нет — ревизия 0026 её не создала"

    expected = {
        "id": ("uuid", "NO"),
        "tenant_id": ("uuid", "NO"),
        "channel": ("text", "NO"),
        "external_key": ("text", "NO"),
        "chat_key": ("text", "NO"),
        "direction": ("text", "NO"),
        "sender_key": ("text", "YES"),
        "sender_display": ("text", "YES"),
        "body_text": ("text", "NO"),
        "body_offset": ("integer", "NO"),
        "raw": ("jsonb", "NO"),
        "occurred_at": ("timestamp with time zone", "NO"),
        "classification": ("text", "NO"),
        "interaction_id": ("uuid", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        # Ревизия 0051 (критерий 20 § Phase 12.1): ключ отправителя для соединения карточки.
        # Nullable ровно как sender_key — ключ есть тогда и только тогда, когда есть
        # отправитель (ограничение messenger_message_sender_match_key_ck).
        "sender_match_key": ("text", "YES"),
    }
    assert columns == expected, (
        "форма провенанса разошлась с объявленной: "
        f"{sorted(set(columns.items()) ^ set(expected.items()))}"
    )

    absent = {"folder", "uid", "uidvalidity"} & set(columns)
    assert not absent, f"почтовые колонки приехали в канал вместе с калькой: {sorted(absent)}"

    checks = " ".join(sorted(_checks(owner, "app.messenger_message").values()))
    for value in ("'telegram'", "'whatsapp'", "'in'", "'out'", "'history'", "'triage'", "'noise'"):
        assert value in checks, f"закрытый перечень не закрыт: {value} не назван ни одним CHECK"


def test_the_provenance_stores_the_reply_offset_and_does_not_compute_it(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``body_offset`` — ХРАНИМАЯ координата реплики в теле сессии (CHAN-13, P7-07).

    Утверждается три вещи, и ни одна не следует из остальных:

    1. колонка есть и она ``not null`` — реплики без координаты не бывает;
    2. колонка не является генерируемой (``is_generated = 'NEVER'``): у
       генерируемой значение считается выражением, то есть «хранится» ровно до
       первой правки этого выражения;
    3. комментарий называет требование дословно — утверждение о СПОСОБЕ
       («координата, а не поиск по тексту») обязано жить там, где его прочитает
       следующий автор запроса, а не в закрытом плане.

    Почему координата, а не поиск реплики по тексту: в диалоге «Да» и «Хорошо»
    повторяются десятками, и подсветка по совпадению подсветила бы первое из
    них. Ретрофит этой колонки был бы невозможен ровно так же, как был
    невозможен ретрофит ``public.content_span.char_from``: у уже склеенных тел
    координат больше нет.
    """
    row = owner.execute(
        "select c.data_type, c.is_nullable, c.is_generated,"
        "       col_description('app.messenger_message'::regclass, c.ordinal_position)"
        "  from information_schema.columns c"
        " where c.table_schema = 'app' and c.table_name = 'messenger_message'"
        "   and c.column_name = 'body_offset'"
    ).fetchone()
    assert row is not None, "ревизия 0026 не завела app.messenger_message.body_offset"
    data_type, nullable, generated, comment = (
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3] or ""),
    )
    assert data_type == "integer", f"body_offset объявлен {data_type!r}, а не integer"
    assert nullable == "NO", "body_offset nullable: реплика без координаты стала возможной"
    assert generated == "NEVER", (
        "body_offset — генерируемая колонка: значение считается выражением, "
        "то есть координата вычисляется, а не хранится"
    )
    missing = [piece for piece in ("CHAN-13", "координат") if piece not in comment]
    assert missing == [], (
        f"comment on column app.messenger_message.body_offset не называет требование: "
        f"не хватает {missing}; сам комментарий — {comment!r}"
    )


def test_a_repeated_message_cannot_create_a_second_provenance_row(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """CHAN-02 держит ОГРАНИЧЕНИЕ, а не проверка в коде — и обе половины несущие.

    Первая половина: та же тройка ``(tenant_id, channel, external_key)`` дважды
    ⇒ отказ базы. Платформа перевыдаёт апдейт при любом обрыве long polling, и
    «воркер сначала посмотрит, нет ли такого» — это гонка, а не защита.

    Вторая половина обязательна ровно потому, что первая сужает признак: тот же
    ``external_key`` в ДРУГОМ канале обязан проходить. Ключи платформ живут в
    разных пространствах имён (у Telegram это ``chat_id:message_id``, у
    WhatsApp — ``wamid``), и уникальность без ``channel`` молча теряла бы
    сообщение при совпадении строк. Односторонняя проба этого не видит
    (находка ``06-16``).
    """
    tenant_a, _ = two_tenants
    params = _message_params(tenant_a, channel="telegram")
    owner.execute(_MESSAGE_INSERT, params)

    repeat = (uuid.uuid4(), *params[1:])
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(_MESSAGE_INSERT, repeat)

    other_channel = (uuid.uuid4(), params[1], "whatsapp", *params[3:])
    owner.execute(_MESSAGE_INSERT, other_channel)
    planted = owner.execute(
        "select count(*) from app.messenger_message where tenant_id = %s and external_key = %s",
        (tenant_a, params[3]),
    ).fetchone()
    assert planted is not None
    assert planted[0] == 2, (
        "тот же ключ в другом канале не прошёл: уникальность сужена шире объявленного, "
        "и сообщение второй платформы терялось бы молча"
    )


def test_the_provenance_indexes_carry_their_order(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Два индекса ревизии, и порядок сортировки второго — часть предмета.

    ``(tenant_id, interaction_id)`` — им считается число реплик сессии в ленте
    и им же берётся ПОСЛЕДНЯЯ реплика для превью (план ``07-10``); без него оба
    запроса становятся сканом бессрочной таблицы.

    ``(tenant_id, channel, chat_key, occurred_at desc)`` — им ищется ОТКРЫТАЯ
    сессия чата (план ``07-07``). Без ``desc`` это ДРУГОЙ индекс: вопрос
    задаётся как ``order by occurred_at desc limit 1``, и по возрастающему
    индексу он превращается в проход по всей переписке чата.
    """
    indexes = _indexes(owner, "app", "messenger_message")
    assert indexes, "таблицы app.messenger_message нет — ревизия 0026 её не создала"

    unique = indexes.get("messenger_message_tenant_external_uq", "")
    assert "UNIQUE" in unique, "дедуп канала не уникален — CHAN-02 держится верой"
    assert "(tenant_id, channel, external_key)" in unique, unique

    by_interaction = " ".join(
        definition for definition in indexes.values() if "(tenant_id, interaction_id)" in definition
    )
    assert by_interaction, (
        "нет индекса (tenant_id, interaction_id): счёт реплик сессии и выбор последней "
        f"для превью стали сканом. Есть: {sorted(indexes)}"
    )

    by_chat = " ".join(definition for definition in indexes.values() if "chat_key" in definition)
    assert "(tenant_id, channel, chat_key, occurred_at DESC)" in by_chat, (
        f"индекс поиска открытой сессии не тот: {by_chat!r}"
    )


# ---------------------------------------------------------------------------
# Изоляция тенанта: две половины, два механизма, два срыва
# ---------------------------------------------------------------------------


def test_a_session_of_another_tenant_is_invisible_to_the_app_role(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Первая половина рубежа (``USING``): под GUC тенанта A строк тенанта B нет.

    Пробы кладёт владелец (RLS его не держит), поэтому отдельно утверждается,
    что они В БАЗЕ ЕСТЬ: без этого узел был бы зелёным на пустой таблице —
    случай №3 каталога («узел построен так, что проба над ним не властна»).
    """
    tenant_a, tenant_b = two_tenants
    owner.execute(_MESSAGE_INSERT, _message_params(tenant_b))
    owner.execute(_CHANNEL_INSERT, (tenant_b, "telegram", True, "/run/secrets/telegram_token"))

    for table in MESSENGER_TABLES:
        planted = owner.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_b,)
        ).fetchone()
        assert planted is not None
        assert planted[0] >= 1, f"проба в {table} не легла — узел был бы вакуумным"

        _set_tenant(app_conn, tenant_a)
        visible = app_conn.execute(f"select count(*) from {table}").fetchone()
        assert visible is not None
        assert visible[0] == 0, f"{table}: строки тенанта B видны под GUC тенанта A"
        app_conn.rollback()


def test_the_app_role_cannot_write_a_message_into_another_tenant(
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Вторая половина рубежа (``WITH CHECK``): в чужого тенанта не записать.

    Половина отдельная, потому что механизм отдельный, и это ЗАМЕРЕНО, а не
    выведено: при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` у политики ``for all`` Postgres
    переиспользует ``USING`` как проверку вставки (находка ``06-04``), поэтому
    узел, который просто удаляет ``WITH CHECK``, не краснеет ничем. Краснеет он
    только от подмены на заведомо разрешающую проверку — и ровно такой пробой
    этот узел и проверен.

    Законная половина здесь же и обязательна: в СВОЕГО тенанта та же вставка
    обязана проходить. Без неё «не пишется вовсе» было бы зелёным
    (находка ``06-16``).

    **``finally`` здесь несущий, и это находка самой пробы срывом.** При
    подменённой политике вставка чужой строки ПРОХОДИТ, узел краснеет на
    ``pytest.raises`` — и оставляет открытую транзакцию, держащую разделяемую
    блокировку на строке ``app.tenant`` (её берёт проверка внешнего ключа).
    Уборка фикстуры ``two_tenants`` идёт РАНЬШЕ закрытия соединения приложения
    и встаёт на этой блокировке навсегда: прогон висит вместо того, чтобы
    покраснеть. Узел, краснеющий зависанием, неотличим от сломанной машины.
    """
    tenant_a, tenant_b = two_tenants
    _set_tenant(app_conn, tenant_a)
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(_MESSAGE_INSERT, _message_params(tenant_b))
    finally:
        app_conn.rollback()

    _set_tenant(app_conn, tenant_a)
    try:
        app_conn.execute(_MESSAGE_INSERT, _message_params(tenant_a))
        mine = app_conn.execute("select count(*) from app.messenger_message").fetchone()
        assert mine is not None
        assert mine[0] == 1, (
            "роль приложения не может писать и в СВОЕГО тенанта — рубеж слишком широк"
        )
    finally:
        app_conn.rollback()


# ---------------------------------------------------------------------------
# Конфиг канала тенанта: секрета в схеме нет по построению
# ---------------------------------------------------------------------------


def test_the_channel_config_carries_the_declared_shape(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Форма ``app.messenger_channel`` — калька ``app.mailbox`` с двумя отличиями.

    Ключ — ПАРА ``(tenant_id, channel)``, а не суррогат: у тенанта не бывает
    двух конфигураций одного канала, и первичный ключ говорит это ограничением,
    а не соглашением.

    Умолчания — часть предмета, а не оформление. ``enabled = false``: канал,
    включённый одним лишь появлением строки, включался бы у заказчика раньше,
    чем администратор положит секрет. ``forbidden_by_law = false``: 41-ФЗ
    адресует КЛАСС организаций, продукт не имеет права угадывать класс
    заказчика, а ошибочно широкая заглушка при умолчании ``true`` заблокировала
    бы канал у всех и молча (Assumption A2 исследования).

    **Узел продвинут на одно имя, а не ослаблен** (план ``11-03``): ревизия
    ``0041`` завела ``last_success_at`` — момент последнего УСПЕШНОГО ОПРОСА,
    вторую отметку-наблюдение рядом с ``last_seen_at``, nullable и без
    умолчания. Равенство осталось равенством; предмет колонки утверждает
    ``tests/integration/test_channel_poll.py``.
    """
    columns = _columns(owner, "app", "messenger_channel")
    assert columns, "таблицы app.messenger_channel нет — ревизия 0026 её не создала"

    expected = {
        "tenant_id": ("uuid", "NO"),
        "channel": ("text", "NO"),
        "enabled": ("boolean", "NO"),
        "token_file": ("text", "YES"),
        "forbidden_by_law": ("boolean", "NO"),
        "last_seen_at": ("timestamp with time zone", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        "last_success_at": ("timestamp with time zone", "YES"),
    }
    assert columns == expected, (
        "форма конфига канала разошлась с объявленной: "
        f"{sorted(set(columns.items()) ^ set(expected.items()))}"
    )

    defaults = {
        str(row[0]): str(row[1] or "")
        for row in owner.execute(
            "select column_name, column_default from information_schema.columns"
            " where table_schema = 'app' and table_name = 'messenger_channel'"
        )
    }
    assert defaults["enabled"].startswith("false"), (
        f"канал включён умолчанием: {defaults['enabled']!r}. Строка появилась бы раньше "
        "секрета, и канал «работал» бы без токена"
    )
    assert defaults["forbidden_by_law"].startswith("false"), (
        f"запрет по праву включён умолчанием: {defaults['forbidden_by_law']!r}. "
        "Продукт угадал бы класс организации заказчика"
    )

    key = owner.execute(
        "select pg_get_constraintdef(con.oid) from pg_constraint as con"
        " where con.conrelid = 'app.messenger_channel'::regclass and con.contype = 'p'"
    ).fetchone()
    assert key is not None, "у конфига канала нет первичного ключа"
    assert "(tenant_id, channel)" in str(key[0]), (
        f"ключ конфига не пара (tenant_id, channel): {key[0]!r}"
    )


def test_the_secret_predicate_catches_the_value_and_spares_the_path() -> None:
    """Канарейка сужения: обе половины признака, и ни одна не выводится из другой.

    Гейт, не проверяющий сам себя, неотличим от выключенного (тот же довод, что
    у канареек ``test_db_guards``). Здесь он обязателен ещё и по второй причине:
    признак СУЖЕН исключением ``_file``, а односторонняя проба сужения слепа —
    находка ``06-16``. Слева то, что обязано ловиться; справа — то, что обязано
    проходить, включая уже стоящий прецедент ``password_file``.
    """
    for name in ("token", "bot_token", "api_key", "apiKey", "secret", "password", "Token"):
        assert _holds_a_secret_value(name), f"колонка {name!r} со значением секрета не поймана"
    for name in ("token_file", "password_file", "chat_key", "sender_key", "external_key"):
        assert not _holds_a_secret_value(name), f"законная колонка {name!r} принята за секрет"


def test_no_column_of_the_revision_can_hold_a_secret_value(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """T-07-01-02: в схеме есть ПУТЬ к секрету и нет самого секрета.

    Утверждается ЗАПРОСОМ к каталогу, а не комментарием в ревизии: комментарий
    описывает намерение автора, каталог — состояние базы, и расходятся они
    молча. Довод прежний и не наш: строка конфига читается прикладной ролью, и
    значение токена в ней означало бы, что каждая такая дорога — дорога к
    секрету (``app.mailbox.password_file``, ревизия ``0013``).

    Вторая половина обязательна: ``token_file`` обязан существовать. Без неё
    узел был бы зелен и у таблицы, где ссылки на секрет нет вовсе, — то есть у
    таблицы, которой нельзя пользоваться (случай №3 каталога).
    """
    suspects = {
        f"{table}.{name}"
        for table in MESSENGER_TABLES
        for name in _columns(owner, *table.split(".", 1))
        if _holds_a_secret_value(name)
    }
    assert suspects == set(), (
        f"в схеме появилась колонка со значением секрета: {sorted(suspects)}. "
        "Законна только ссылка путём (token_file), потому что строку конфига читает "
        "прикладная роль"
    )

    columns = _columns(owner, "app", "messenger_channel")
    assert columns.get("token_file") == ("text", "YES"), (
        f"пути к секрету в конфиге канала нет: {sorted(columns)}. Тогда токен негде взять "
        "вовсе, и «секрета в схеме нет» стало правдой по бесполезности"
    )


def test_a_channel_of_a_tenant_cannot_be_configured_twice(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Пара ``(tenant_id, channel)`` уникальна — и обе половины несущие.

    Первая: вторая строка того же канала у того же тенанта отвергается базой.
    Иначе «включён ли канал» становится вопросом с двумя ответами, и какой из
    них прочитает экран — вопрос удачи.

    Вторая половина проверяет, что ключ не сужен до одного лишь тенанта: два
    канала у одного тенанта и тот же канал у другого — законные состояния.
    Односторонняя проба этого не видит.
    """
    tenant_a, tenant_b = two_tenants
    owner.execute(_CHANNEL_INSERT, (tenant_a, "telegram", True, "/run/secrets/telegram_token"))
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(_CHANNEL_INSERT, (tenant_a, "telegram", False, None))

    owner.execute(_CHANNEL_INSERT, (tenant_a, "whatsapp", False, None))
    owner.execute(_CHANNEL_INSERT, (tenant_b, "telegram", True, "/run/secrets/telegram_token"))
    rows = owner.execute(
        "select count(*) from app.messenger_channel where tenant_id = any(%s)",
        ([tenant_a, tenant_b],),
    ).fetchone()
    assert rows is not None
    assert rows[0] == 3, (
        "ключ сужен шире объявленного: второй канал тенанта или тот же канал другого "
        "тенанта не прошли, то есть контур на двух заказчиков невозможен"
    )


def test_the_app_role_writes_the_observation_and_not_the_declaration(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Прикладная роль отмечает НАБЛЮДЕНИЕ и не правит ДЕКЛАРАЦИЮ.

    ``last_seen_at`` пишет процесс канала на каждом успешном ответе платформы
    (план ``07-11``) — без писателя ветка Экрана 26 «Подключён · последнее
    сообщение …» непроизводима вовсе. Всё остальное в строке кладёт
    администратор контура ролью-владельцем (``corecrm channel set``, план
    ``07-18``).

    Поэтому грант КОЛОНОЧНЫЙ, и обе половины здесь: отметку роль ставит,
    включение канала и путь к секрету — нет. Строчный ``update`` дал бы
    процессу право включить себе канал и подменить путь к секрету, и заметить
    это по флагам RLS было бы нельзя: политика тенанта такую правку пропускает
    — тенант-то свой.
    """
    tenant_a, _ = two_tenants
    owner.execute(_CHANNEL_INSERT, (tenant_a, "telegram", False, "/run/secrets/telegram_token"))

    _set_tenant(app_conn, tenant_a)
    try:
        app_conn.execute(
            "update app.messenger_channel set last_seen_at = now()"
            " where tenant_id = %s and channel = 'telegram'",
            (tenant_a,),
        )
        seen = app_conn.execute(
            "select last_seen_at is not null from app.messenger_channel"
            " where tenant_id = %s and channel = 'telegram'",
            (tenant_a,),
        ).fetchone()
        assert seen is not None
        assert seen[0] is True, (
            "роль приложения не может отметить наблюдение: ветка «Подключён · последнее "
            "сообщение …» непроизводима, а её узел был бы зелен на обстановке, "
            "которой не бывает"
        )
    finally:
        app_conn.rollback()

    for column, value in (("enabled", "true"), ("token_file", "'/tmp/stolen'")):
        _set_tenant(app_conn, tenant_a)
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app_conn.execute(
                    f"update app.messenger_channel set {column} = {value}"
                    " where tenant_id = %s and channel = 'telegram'",
                    (tenant_a,),
                )
        finally:
            app_conn.rollback()
