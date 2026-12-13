"""Falsifiable-узлы ревизии ``0031``: четыре таблицы телефонии и ЕДИНИЦА времени.

Предмет узлов — **форма схемы и её границы**, а не телефония: ни одного
сетевого вызова здесь нет и не будет. Маркера ``slow`` тоже нет — узлы обязаны
краснеть в момент правки миграции, а не через полчаса (то же решение и тот же
довод, что у ``test_messenger_schema.py`` ревизии ``0026``).

Что именно ловится, по одному симптому на узел:

* **Единица временного адреса не объявлена.** ``numeric`` без объявленной
  единицы читается как секунды, и ошибка в 1000 раз даёт «на 0:00.72» вместо
  «на 12:04» — **на экране это исправная подпись**. Ни один узел цепочки
  критерия 3 от неё не краснеет, потому что число доезжает целиком и выглядит
  правдоподобно. Колонки ``public.content_span.ts_from``/``ts_to`` существуют
  пустыми с ревизии ``0003``, и это единственный момент в жизни продукта, когда
  единицу можно назначить бесплатно.
* **Комментарий называет ТИП, а не единицу.** Узел на непустоту комментария
  зелен на строке «numeric, время фрагмента» — то есть проверял бы наличие
  прозы. Поэтому признак сужен до слова «СЕКУНД» И отрицания миллисекунд, и
  сужение здесь же проверено канарейкой: односторонняя проба слепа.
* **Состояние расшифровки разошлось с объявленным.** Значение, выпавшее из
  словаря, не даёт ни ошибки, ни машинного имени — строка состояния ИСЧЕЗАЕТ с
  экрана. Сверка идёт равенством МНОЖЕСТВ, а не вхождением: вхождение зелено и
  на схеме, куда досыпали восьмое значение.
* **Два плеча одного разговора создали две строки истории.** Держит это
  уникальный индекс ``(tenant_id, call_id)``, а не проверка в коде: проверка —
  это гонка, а ограничение гонкой не является. Уникальность **per-tenant**:
  глобальная выдавала бы факт существования записи у другого тенанта.
* **Звонок чужого тенанта виден роли приложения.** Обе половины рубежа
  проверяются порознь: ``USING`` (чужого не видно) и ``WITH CHECK`` (в чужого
  не записать). Разделение не косметическое — замер ``06-04`` показал, что при
  ОТСУТСТВУЮЩЕМ ``WITH CHECK`` Postgres переиспользует ``USING`` как проверку
  вставки, поэтому узел, просто удаляющий ``WITH CHECK``, не краснеет ничем.
  Краснеет он только от подмены на ``with check (true)``, и ровно такой пробой
  проверен.
* **``grant update`` доехал до ``public.content_span``.** Спан append-only с
  ревизии ``0003``: правка текста фрагмента означала бы, что выданная цитата
  задним числом стала другой. Комментарий колонки ставится ВЛАДЕЛЬЦЕМ при
  миграции и права роли не трогает — но убедиться в этом обязан узел, а не
  память.
* **Строчный ``update`` вместо колоночного.** Он дал бы расшифровке право
  переписать ``call_id`` — то есть подменить ключ идемпотентности у уже
  положенного звонка.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.queries import history_feed
from corecrm.app.queries.history_feed import SpanQuote
from corecrm.app.telephony import CALL_SIDES, TRANSCRIPT_STATE_INITIAL, TRANSCRIPT_STATES
from corecrm.app.telephony.transcript import (
    RecognisedModel,
    RecognisedReply,
    RecognisedToken,
    RecognisedTrack,
    record_transcript,
)
from tests.boundary.test_call_span_address import RecordingUoW
from tests.boundary.test_span_source_kind import SPAN_TABLE
from tests.conftest import APP_ROLE, set_role_password

pytestmark = [pytest.mark.db]

#: Таблицы ревизии ``0031`` — в одном месте, потому что их перебирают три
#: контекста (форма, изоляция и уборка). Порядок — тот, в котором их можно
#: чистить: обратный порядку внешних ключей.
TELEPHONY_TABLES = (
    "app.call_reply",
    "app.call_transcript",
    "app.call",
    "app.telephony_config",
)

#: Слово, которым комментарий обязан НАЗВАТЬ единицу. Заглавными — так его
#: пишет исследование фазы, и так его невозможно спутать со словом «секунд» в
#: соседнем предложении про что-нибудь другое.
UNIT_WORD = "СЕКУНД"

#: Отрицание, без которого комментарий называет единицу, но не запрещает
#: вторую. Признак сужен до ОБОИХ условий: комментарий «время в секундах»
#: пройдёт узел на слово и не остановит того, кто решит домножить на 1000
#: «для точности».
UNIT_DENIAL = "миллисекунд"

#: **Контрольный адрес — ЗАМЕР, а не набранное здесь число.** Манифест золотого
#: набора (`tests/eval/stt_golden/manifest.toml`, план ``09-02``) объявляет
#: ``checkpoint_ts = 724.0`` — построенный расчётом И независимо измеренный
#: детектором, — а конвейер воркера (план ``09-04``) дал на нём ``ts_from``
#: контрольной реплики **724.002 с** и адрес первого токена **724.082 с**.
#: Узел берёт ОБЪЯВЛЕННОЕ значение, потому что проверяет ЕДИНИЦУ, а не точность
#: детектора: набери он число заново — через волну разошёлся бы с набором.
#:
#: 724 с = 12 мин 04 с. Это и есть «на 12:04» контракта интерфейса, и именно это
#: число ошибка в 1000 раз превращает в правдоподобную подпись «на 0:00.72».
CHECKPOINT_TS = 724.0

#: Подпись, которую контрольный адрес обязан дать. Строка, а не арифметика в
#: утверждении: число, посчитанное тем же выражением, что и проверяемое,
#: совпадает с собой при любой единице.
CHECKPOINT_TIMECODE = "12:04"

#: Функция выдачи, которая резолвит ``?span=``. Имя объявлено здесь, потому что
#: узел «предъявление адресом» обязан краснеть и от ПЕРЕИМЕНОВАНИЯ резолвера:
#: разбор, не нашедший функции, иначе зеленел бы на пустой строке — ровно тот
#: способ молчать, которым цепочка теряет звенья.
RESOLVER = "history_window"

#: Начало СЛЕДУЮЩЕГО определения — граница тела резолвера при разборе. Вынесено
#: константой, чтобы перевод строки не приходилось экранировать внутри
#: утверждения: экранированный, он читается хуже, чем называется.
_NEXT_DEF = "\nasync def "

_CALL_INSERT = (
    "insert into app.call (id, tenant_id, call_id, direction, counterpart,"
    " started_at, answered) values (%s, %s, %s, %s, %s, %s, %s)"
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем (суперпользователь тестового кластера)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ. Форма — ``test_messenger_schema.app_conn``.

    Владельцем эти узлы доказывались бы вакуумно: суперпользователя
    ``FORCE ROW LEVEL SECURITY`` не останавливает, и «RLS держит» была бы
    зелёной со снятой политикой. Не autocommit: узлам нужен
    ``set_config(..., true)``, живущий ровно до конца транзакции.
    """
    password = f"tel{uuid.uuid4().hex[:16]}"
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
            (tenant_id, f"t-{tenant_id.hex[:12]}", "Телефонный узел"),
        )
    yield pair
    for table in TELEPHONY_TABLES:
        owner.execute(f"delete from {table} where tenant_id = any(%s)", (list(pair),))
    owner.execute("delete from app.tenant where id = any(%s)", (list(pair),))


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _call_params(tenant_id: uuid.UUID, *, call_id: str = "1773572651.4417") -> tuple[object, ...]:
    """Параметры INSERT одной строки звонка. Клиента и сессии у пробы нет намеренно.

    Обе ссылки объявлены NULLABLE (неопознанный собеседник — форма
    ``app.messenger_message.interaction_id``), и проба формы обязана обходиться
    без клиентского графа: узел про изоляцию тенанта, который сначала строит
    клиента, контакт и ответственного, краснеет от чужой ревизии тоже.
    """
    return (
        uuid.uuid4(),
        tenant_id,
        call_id,
        "in",
        "+74999999101",
        datetime(2026, 3, 12, 10, 4, 11, 470000, tzinfo=UTC),
        True,
    )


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
    """Индексы таблицы: имя → определение."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes where schemaname = %s and tablename = %s",
            (schema, table),
        )
    }


def _comment(conn: psycopg.Connection[TupleRow], qualified: str, column: str) -> str:
    """Комментарий колонки через ``col_description`` — прибор уже принят в дереве.

    Форма дословно та же, что у ``test_messenger_schema.py`` (``body_offset``) и
    ``test_migrations.py`` (``client.brief``): читается КАТАЛОГ, а не текст
    ревизии. Ревизию можно переписать, не тронув базу; каталог врать не умеет.
    """
    schema, _, table = qualified.partition(".")
    row = conn.execute(
        "select col_description(%s::regclass, c.ordinal_position)"
        "  from information_schema.columns c"
        " where c.table_schema = %s and c.table_name = %s and c.column_name = %s",
        (qualified, schema, table, column),
    ).fetchone()
    assert row is not None, f"колонки {qualified}.{column} нет вовсе"
    return str(row[0] or "")


def _names_the_unit(comment: str) -> bool:
    """Назвал ли комментарий ЕДИНИЦУ — и запретил ли вторую.

    Два условия, а не одно, и второе несущее. «Время фрагмента в секундах»
    проходит проверку на слово и ничего не говорит тому, кто завтра решит
    хранить целые миллисекунды «для точности»: тип колонки это позволяет, а
    единственное место, где ошибка в 1000 раз становится видимой, — экран, на
    котором она выглядит исправной подписью.
    """
    return UNIT_WORD in comment and UNIT_DENIAL in comment.lower()


# ---------------------------------------------------------------------------
# Форма четырёх таблиц
# ---------------------------------------------------------------------------


def test_the_revision_creates_the_four_tables_of_the_phase(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Четыре таблицы, и границы между ними — решение плана, а не следствие.

    Утверждается СОСТАВ колонок звонка точным равенством, а не вхождением:
    колонка, приехавшая «на всякий случай» в бессрочную таблицу, стоит дороже,
    чем кажется, и убрать её потом нельзя без миграции данных.
    """
    missing = [
        table
        for table in TELEPHONY_TABLES
        if not _columns(owner, table.split(".")[0], table.split(".")[1])
    ]
    assert missing == [], f"ревизия 0031 не создала таблицы: {missing}"

    expected = {
        "id": ("uuid", "NO"),
        "tenant_id": ("uuid", "NO"),
        "client_id": ("uuid", "YES"),
        "interaction_id": ("uuid", "YES"),
        "call_id": ("text", "NO"),
        "direction": ("text", "NO"),
        "counterpart": ("text", "NO"),
        "started_at": ("timestamp with time zone", "NO"),
        "duration_ms": ("bigint", "YES"),
        "answered": ("boolean", "NO"),
        "transcript_state": ("text", "NO"),
        "notice_at": ("timestamp with time zone", "YES"),
        "recording_path": ("text", "YES"),
        "recording_sha256": ("character", "YES"),
        "recording_deleted_at": ("timestamp with time zone", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        # 0050 (план 12.1-15, D-09-29): момент заявки расшифровки — часы возврата зависшей.
        # Пуст, пока заявки нет: умолчание now() нарисовало бы заявку каждому звонку.
        "transcription_claimed_at": ("timestamp with time zone", "YES"),
    }
    columns = _columns(owner, "app", "call")
    assert columns == expected, (
        "форма строки звонка разошлась с объявленной: "
        f"{sorted(set(columns.items()) ^ set(expected.items()))}"
    )


# ---------------------------------------------------------------------------
# ЕДИНИЦА временного адреса — блокирующая задача Б контракта интерфейса
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("column", ["ts_from", "ts_to"])
def test_the_unit_of_the_time_address_is_named_in_the_schema(
    owner: psycopg.Connection[TupleRow], column: str
) -> None:
    """``content_span.ts_from``/``ts_to`` — СЕКУНДЫ, и это сказано в каталоге.

    **Обе колонки, а не одна.** Комментарий, поставленный только на начало
    фрагмента, оставляет конец неназванным — а именно разностью двух чисел
    считается длина цитаты, и ошибка в единице одного из них даёт фрагмент
    длиной в тысячу секунд, который никто не заметит.

    Утверждение о СПОСОБЕ живёт в схеме, а не в закрытом плане: следующий автор
    запроса читает каталог (прецедент — ``comment on column
    public.client.brief``, ревизия ``0021``).
    """
    comment = _comment(owner, "public.content_span", column)
    assert comment, (
        f"comment on column public.content_span.{column} пуст: numeric без объявленной "
        "единицы читается как секунды, и ошибка в 1000 раз неотличима от верного "
        "результата на экране"
    )
    assert _names_the_unit(comment), (
        f"comment on column public.content_span.{column} не называет единицу и не "
        f"отрицает вторую: нужны слово {UNIT_WORD!r} и отрицание {UNIT_DENIAL!r}; "
        f"получено {comment!r}"
    )


def test_a_comment_that_names_the_type_but_not_the_unit_is_refused(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Канарейка сужения: узел выше проверяет ЕДИНИЦУ, а не непустоту прозы.

    Без неё «комментарий есть» было бы зелено на строке, называющей тип, —
    то есть узел проверял бы наличие текста. Обе половины сужения проверяются
    порознь, потому что они разные: одна ловит молчание, вторая — вторую
    единицу, оставленную законной.

    Настоящий комментарий проверяется здесь же: канарейка, зелёная на пустой
    схеме, не канарейка (случай №3 каталога).
    """
    assert not _names_the_unit("Время фрагмента звонка, numeric"), (
        "признак не сужен: комментарий, называющий ТИП, принят за объявление единицы"
    )
    assert not _names_the_unit("Начало фрагмента в СЕКУНДАХ от начала записи"), (
        "признак не сужен: комментарий без отрицания миллисекунд принят, и тот, кто "
        "завтра домножит на 1000 «для точности», не встретит ни одного возражения"
    )
    assert _names_the_unit(_comment(owner, "public.content_span", "ts_from")), (
        "признак сужен НАСТОЛЬКО, что настоящий комментарий ревизии его не проходит"
    )


# ---------------------------------------------------------------------------
# БЛОКИРУЮЩАЯ ЗАДАЧА Б, ВТОРАЯ ПОЛОВИНА: единица — на ИЗВЕСТНОМ значении
#
# Первая половина (комментарий колонки) исполнена ревизией `0031` и прогоняется
# двумя узлами выше. Вторая — здесь, и она другого рода: комментарий объявляет
# единицу ЧИТАТЕЛЮ, а узел на известном значении объявляет её ПРОДУКТУ.
#
# ПОЧЕМУ УЗЕЛ ЧИТАЕТ ЗАПРОСОМ, А НЕ КОЛОНКУ. Прямое `select ts_from from
# public.content_span` проверяет путь ЗАПИСИ и молчит о пути ЧТЕНИЯ: множитель,
# внесённый в `_SPAN_SQL`/`_FACT_SPANS_SQL` или в сериализацию модели ответа,
# оставил бы такой узел зелёным. Участок «выборка → модель ответа» не покрыт
# больше ничем: сторож фронтенда (план `09-12`) запрещает пересчёт только в
# файлах фазы ВО ФРОНТЕНДЕ. Поэтому здесь исполняется ИМЕННО константа продукта
# `history_feed._SPAN_SQL`, её результат проходит `SpanQuote.model_validate` и
# `model_dump(mode="json")` — то есть ровно тот тракт, которым значение доедет до
# браузера, минус транспорт.
#
# ПОЧЕМУ УЗЕЛ ПИШЕТ ПИСАТЕЛЕМ, А НЕ СВОЕЙ ВСТАВКОЙ. Иначе две пробы срывом из
# трёх (×1000 и ÷1000 ПРИ ЗАПИСИ) проверять было бы нечем: своя вставка кладёт
# то, что ей дали, и ошибка писателя проходит мимо.
# ---------------------------------------------------------------------------

#: Подпись расшифровки — четыре части, как их отдаёт конвейер воркера (`09-04`).
_MODEL = RecognisedModel(
    model="gigaam-v3-e2e-rnnt",
    model_revision="cd60b3764a83",
    quantization="fp32",
    package_version="onnx-asr-0.12.0",
)


def _as_timecode(seconds: float) -> str:
    """Секунды → «мм:сс». **Арифметика УЗЛА, а не продукта, и это решение.**

    Продуктовый форматтер живёт во фронтенде (`lib/datetime.ts`, план `09-12`):
    в ответ приезжает ЧИСЛО, а строка, собранная на сервере, сделала бы сервер
    вторым мнением о том, как выглядит момент разговора. Импортировать сюда
    нечего, и подменять число строкой на сервере ради узла было бы правкой
    контракта ради проверки контракта.

    Утверждение сравнивается с ЛИТЕРАЛОМ ``"12:04"``, а не с результатом той же
    формулы: число, посчитанное тем же выражением, совпадает с собой при любой
    единице, и такой узел был бы зелен и на миллисекундах.
    """
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


@pytest.fixture
def a_card(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> Iterator[tuple[uuid.UUID, uuid.UUID, uuid.UUID]]:
    """Карточка с записью ленты: тенант, ответственный, клиент и строка истории.

    Нужна потому, что фрагмент резолвится **НЕ сам по себе, а через запись
    ленты** этой карточки: ``_SPAN_SQL`` соединяется с ``public.history_event``
    по ``source_id`` и требует ``client_id``. Узел без записи ленты был бы красен
    по причине, к единице отношения не имеющей.

    Возвращает ``(tenant_id, client_id, source_id)``. Убирает за собой всё, что
    положила, ДО уборки тенанта: порядок фикстур это гарантирует, а внешние ключи
    его требуют.
    """
    tenant_id = two_tenants[0]
    user_id, client_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:10]}@example.test", "Пётр Одинцов"),
    )
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, "ООО «Северный Стандарт»", "Северный Стандарт", user_id),
    )
    owner.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', %s, 'observed', %s)",
        (
            uuid.uuid4(),
            tenant_id,
            client_id,
            datetime(2026, 3, 12, 10, 4, 11, tzinfo=UTC),
            source_id,
            user_id,
            "Звонок с Мариной Соколовой",
        ),
    )
    yield tenant_id, client_id, source_id
    owner.execute("delete from public.content_span where tenant_id = %s", (tenant_id,))
    # Лента append-only, и удаление запрещено ТРИГГЕРОМ, а не правом: он гасится
    # ровно на время уборки и возвращается тем же блоком — той же формой, какой
    # это делает загрузчик сида (`seed/loader.py::set_triggers`). Погасить его
    # «на всякий случай» шире было бы подменой рубежа удобством уборки.
    owner.execute("alter table public.history_event disable trigger aa_history_event_append_only")
    try:
        owner.execute("delete from public.history_event where tenant_id = %s", (tenant_id,))
    finally:
        owner.execute(
            "alter table public.history_event enable trigger aa_history_event_append_only"
        )
    owner.execute("delete from public.client where tenant_id = %s", (tenant_id,))
    owner.execute("delete from app.app_user where tenant_id = %s", (tenant_id,))


def _reply(*, ts_from: float, ts_to: float, text: str) -> RecognisedReply:
    """Реплика клиентской дорожки с токенами, разложенными по её сегменту."""
    words = text.split()
    step = (ts_to - ts_from) / max(len(words), 1)
    return RecognisedReply(
        side="client",
        ts_from=ts_from,
        ts_to=ts_to,
        text=text,
        tokens=tuple(
            RecognisedToken(text=word, at=ts_from + step * index)
            for index, word in enumerate(words)
        ),
    )


async def _written_by_the_product(
    owner: psycopg.Connection[TupleRow],
    *,
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    source_id: uuid.UUID,
    replies: tuple[RecognisedReply, ...],
) -> None:
    """Прогнать ПИСАТЕЛЯ и положить ЕГО строки в живую базу ЕГО оператором.

    Двойник транзакции отвечает писателю тремя заготовленными ответами (строка
    звонка, отсутствие прежней версии, хвост нумерации), а вставки фрагментов
    исполняются на настоящем кластере ТЕМ ЖЕ текстом, который писатель отдал бы
    драйверу. Значения при этом считает писатель — то есть путь записи в узле
    участвует целиком, и ошибка в нём краснеет.
    """
    uow = RecordingUoW(client_id=client_id, interaction_id=source_id)
    await record_transcript(
        uow,  # type: ignore[arg-type]
        tenant_id=tenant_id,
        call_uuid=uuid.uuid4(),
        tracks=(
            RecognisedTrack(side="client", author="Марина Соколова", model=_MODEL, replies=replies),
        ),
        transcript_state="done",
    )
    for sql, params in uow.inserts(SPAN_TABLE):
        owner.execute(sql, params)


def _read_as_the_link_does(
    owner: psycopg.Connection[TupleRow], *, client_id: uuid.UUID, span_id: uuid.UUID
) -> dict[str, object]:
    """Прочитать фрагмент ТЕМ ЖЕ запросом и ТОЙ ЖЕ моделью, что и ``?span=``.

    Адрес запроса предъявлен: :data:`corecrm.app.queries.history_feed._SPAN_SQL`,
    та самая константа, которую исполняет ``history_feed_around`` при
    ``?span=``. Копия текста запроса здесь зеленела бы при множителе, внесённом в
    продукт, — то есть проба срывом прошла бы мимо (урок ``09-08``).

    Результат прогоняется через ``SpanQuote`` и ``model_dump(mode="json")``:
    множитель, внесённый в сериализацию модели ответа, обязан краснеть тоже.
    """
    # Скоуп запроса — ЦЕПОЧКА объединений карточки (``D-10-25``, исход 1), и
    # здесь она состоит из одного звена: обстановка узла объединений не делает.
    # Подставить её литералом честнее, чем звать ``merge_chain`` синхронным
    # соединением: предмет узла — таймкод, а не разрешение цепочки.
    row = owner.execute(
        history_feed._SPAN_SQL, {"client_ids": [str(client_id)], "span_id": str(span_id)}
    ).fetchone()
    assert row is not None, "фрагмент не разрешился запросом ссылки — обстановка пуста"
    return dict(SpanQuote.model_validate(row[0]).model_dump(mode="json"))


def _spans_of(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[object, ...]]:
    """Записанные фрагменты в порядке нумерации: ``(id, ord, ts_from)``."""
    return [
        tuple(row)
        for row in owner.execute(
            "select id, ord, ts_from from public.content_span where tenant_id = %s order by ord",
            (tenant_id,),
        )
    ]


async def test_a_fragment_that_begins_at_twelve_zero_four_prints_as_twelve_zero_four(
    owner: psycopg.Connection[TupleRow], a_card: tuple[uuid.UUID, uuid.UUID, uuid.UUID]
) -> None:
    """Вторая половина блокирующей задачи Б: единица УТВЕРЖДЕНА на замере.

    Контрольный адрес **724.0 с** взят у манифеста золотого набора (`09-02`,
    ``checkpoint_ts``) и подтверждён конвейером (`09-04`: ``ts_from`` контрольной
    реплики 724.002 с, адрес первого токена 724.082 с). 724 с — это 12 минут
    04 секунды, и подпись обязана быть ровно «12:04».

    **Узел стоит на реплике, которая НЕ первая в дорожке**, и порядковый номер
    утверждается. Узел на первой реплике зелен при ОБЕИХ ошибках конвейера — и
    при забытом слагаемом ``seg.start`` (таймстемпы внутри VAD-сегмента
    относительны его началу), и при перепутанной единице: у первой реплики оба
    дефекта дают число, близкое к нулю, то есть правдоподобное.

    **Комментарий колонки прогоняется здесь же** — это первая половина задачи Б,
    исполненная ревизией ``0031``. Два утверждения в одном узле не для экономии:
    задача, исполненная наполовину и объявленная закрытой, — ровно тот механизм,
    которым унаследовался ``D-17``.
    """
    tenant_id, client_id, source_id = a_card
    await _written_by_the_product(
        owner,
        tenant_id=tenant_id,
        client_id=client_id,
        source_id=source_id,
        replies=(
            _reply(ts_from=3.2, ts_to=9.6, text="Добрый день, соединяю с отделом поставок."),
            _reply(
                ts_from=CHECKPOINT_TS,
                ts_to=731.4,
                text="Приёмку по договору закрываем тридцатого апреля.",
            ),
        ),
    )

    spans = _spans_of(owner, tenant_id)
    assert len(spans) == 2, f"писатель записал {len(spans)} фрагментов вместо двух: {spans}"
    span_id, ord_, _ = spans[1]
    assert ord_ == 1, (
        f"контрольный фрагмент встал под номером {ord_}: узел обязан стоять на фрагменте, "
        "который НЕ первый, иначе он зелен при забытом слагаемом seg.start"
    )

    quote = _read_as_the_link_does(owner, client_id=client_id, span_id=uuid.UUID(str(span_id)))

    assert quote["ts_from"] == CHECKPOINT_TS, (
        f"адрес контрольной реплики приехал как {quote['ts_from']!r} вместо {CHECKPOINT_TS}: "
        f"подпись стала бы «на {_as_timecode(float(str(quote['ts_from'])))}» вместо "
        f"«на {CHECKPOINT_TIMECODE}» — и на экране это ИСПРАВНАЯ подпись, а не поломка"
    )
    assert _as_timecode(float(str(quote["ts_from"]))) == CHECKPOINT_TIMECODE, quote["ts_from"]

    # Первая половина задачи Б — ПРОГОНЯЕТСЯ, а не пересказывается.
    comment = _comment(owner, "public.content_span", "ts_from")
    assert UNIT_WORD in comment and _names_the_unit(comment), (
        "комментарий колонки перестал называть единицу: узел на известном значении "
        "доказывает единицу ПРОДУКТУ, комментарий — ЧИТАТЕЛЮ, и половины не заменяют "
        "друг друга"
    )


async def test_the_zero_of_the_first_greeting_is_a_number_and_not_a_null(
    owner: psycopg.Connection[TupleRow], a_card: tuple[uuid.UUID, uuid.UUID, uuid.UUID]
) -> None:
    """``ts_from = 0`` отдаётся ЧИСЛОМ. Утверждается тип, а не истинность.

    Фрагмент в самом начале записи част: приветствие — первое, что распознаётся.
    Его адрес равен нулю, и серверная половина требования — отдать ``0``, а не
    ``null``: интерфейс ветвится ``typeof tsFrom === 'number'``, и ``null`` увёл
    бы сегмент в ветку «источник не звуковой», то есть выбросил бы таймкод молча,
    на одном фрагменте из ста.

    Проверка идёт ``is not None`` и по типу, а не ``assert value``: истинностное
    утверждение здесь зелено ровно тогда, когда продукт сломан.
    """
    tenant_id, client_id, source_id = a_card
    await _written_by_the_product(
        owner,
        tenant_id=tenant_id,
        client_id=client_id,
        source_id=source_id,
        replies=(_reply(ts_from=0.0, ts_to=2.4, text="Алло, добрый день."),),
    )

    spans = _spans_of(owner, tenant_id)
    assert len(spans) == 1, spans
    quote = _read_as_the_link_does(owner, client_id=client_id, span_id=uuid.UUID(str(spans[0][0])))

    assert quote["ts_from"] is not None, (
        "адрес приветствия приехал null: ноль подменён отсутствием, и сегмент момента "
        "разговора исчезнет у самого частого фрагмента"
    )
    assert isinstance(quote["ts_from"], int | float), type(quote["ts_from"]).__name__
    assert quote["ts_from"] == 0, quote["ts_from"]
    assert _as_timecode(float(str(quote["ts_from"]))) == "0:00", quote["ts_from"]


def test_the_link_resolver_reads_through_the_very_same_constant() -> None:
    """Предъявление АДРЕСОМ: ``?span=`` исполняет ту же константу, что узел выше.

    Без этого утверждения фраза «узел читает тем же запросом» держалась бы на
    слове. Здесь она держится на разборе: в ветке ``span_id is not None``
    функции ``history_feed_around`` исполняется ``_SPAN_SQL``, и другого
    резолвера ссылки на фрагмент в модуле нет.

    Второй резолвер — это ровно тот способ, которым узел, зелёный на своём
    тракте, перестаёт что-либо говорить о продуктовом.
    """
    source = Path(history_feed.__file__).read_text(encoding="utf-8")
    assert source.count("uow.execute(_SPAN_SQL") == 1, (
        "резолверов ссылки на фрагмент стало не один: узел единицы читает ОДИН из них, "
        "и второй уехал бы без проверки"
    )
    _, _, window = source.partition("async def " + RESOLVER)
    assert window, (
        f"функции {RESOLVER}() в модуле выдачи нет — имя резолвера ссылки сменилось, и "
        "узел единицы сторожит несуществующий тракт"
    )
    assert "_SPAN_SQL" in window.split(_NEXT_DEF)[0], (
        f"{RESOLVER}() перестала исполнять _SPAN_SQL — ссылка на фрагмент резолвится "
        "чем-то другим, и узел единицы говорит не о продуктовом тракте"
    )
    # И выборка действительно НАЗЫВАЕТ адрес: без этого узел выше краснел бы
    # отказом разбора модели, а не сравнением числа, и причина была бы неясна.
    assert "'ts_from'" in history_feed._SPAN_SQL, (
        "_SPAN_SQL перестал брать временной адрес — звено 2 оборвано в половине «ссылка»"
    )


def test_the_span_table_did_not_gain_a_write_right_along_with_the_comment(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Комментарий поставлен, права не тронуты: спан остался append-only.

    Ревизия ``0003`` выдала на ``public.content_span`` ровно
    ``select, insert, delete`` — правка текста фрагмента означала бы, что
    выданная цитата задним числом стала другой. Проверяются ОБА вида права:
    строчный ``update`` и колоночный. Без второй половины ревизия, выдавшая
    ``grant update (ts_from)``, прошла бы узел.
    """
    row = owner.execute(
        "select has_table_privilege(%(role)s, 'public.content_span', 'update'),"
        "       has_any_column_privilege(%(role)s, 'public.content_span', 'update'),"
        "       has_table_privilege(%(role)s, 'public.content_span', 'select')",
        {"role": APP_ROLE},
    ).fetchone()
    assert row is not None
    row_wide, columnar, readable = bool(row[0]), bool(row[1]), bool(row[2])
    assert readable, "роль приложения потеряла чтение фрагментов — узел ниже был бы вакуумным"
    assert not row_wide, (
        "на public.content_span появился строчный update: спан перестал быть append-only"
    )
    assert not columnar, (
        "на public.content_span появился КОЛОНОЧНЫЙ update: выданная цитата стала "
        "изменяемой задним числом"
    )


# ---------------------------------------------------------------------------
# Семь состояний расшифровки
# ---------------------------------------------------------------------------


def test_the_transcript_states_are_closed_and_equal_the_declared_dictionary(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Множество значений CHECK'а РАВНО объявленному словарю. Равенством множеств.

    Вхождение здесь зелено в обе неправильные стороны: схема с восьмым
    значением («частично расшифровано») даёт состояние, которому интерфейс не
    найдёт подписи и молча сотрёт строку; словарь с восьмым ключом обещает
    состояние, которого продукт записать не может.

    Ожидание спрашивается у :data:`corecrm.app.telephony.TRANSCRIPT_STATES`, а
    не пишется здесь литералом: литерал совпадал бы сам с собой всегда, в том
    числе в день, когда словарь прибавит значение.
    """
    checks = _checks(owner, "app.call")
    about_state = [text for text in checks.values() if "transcript_state" in text]
    assert about_state, (
        "CHECK'а на transcript_state нет вовсе: значение стало строкой на усмотрение "
        f"писателя; ограничения таблицы — {sorted(checks)}"
    )
    values = {value for text in about_state for value in re.findall(r"'([a-z_]+)'::text", text)}
    declared = set(TRANSCRIPT_STATES)
    assert values == declared, {
        "лишние": sorted(values - declared),
        "недостающие": sorted(declared - values),
    }
    assert len(declared) == 7, f"состояний расшифровки стало {len(declared)}, а не семь"


def test_the_call_is_born_in_the_declared_state_and_not_in_a_null(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Умолчание колонки равно объявленному начальному состоянию.

    Строку создаёт СОБЫТИЕ, а аудио присоединяется отдельной командой, — значит
    отсутствие записи есть ЯВНОЕ состояние. ``null`` здесь означал бы «продукт
    не знает, что с распознаванием», и строка состояния на экране исчезла бы.
    """
    tenant_a, _ = two_tenants
    owner.execute(_CALL_INSERT, _call_params(tenant_a))
    row = owner.execute(
        "select transcript_state from app.call where tenant_id = %s", (tenant_a,)
    ).fetchone()
    assert row is not None
    assert str(row[0]) == TRANSCRIPT_STATE_INITIAL, (
        f"звонок родился в состоянии {row[0]!r}, а не {TRANSCRIPT_STATE_INITIAL!r}"
    )


# ---------------------------------------------------------------------------
# Комментарии на неочевидных величинах
# ---------------------------------------------------------------------------


def test_the_zero_duration_and_the_unknown_duration_are_declared_different(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``duration_ms``: ``0`` и ``null`` — РАЗНЫЕ значения, и схема это говорит.

    ``0`` читается «0 с» — разговора не было; ``null`` — сегмента меты нет
    вовсе, продукт не знает, сколько он шёл. Свести их к одному значению
    значило бы потерять единственный признак несостоявшегося звонка в ленте, и
    потеря была бы невидимой: обе ленты выглядят одинаково исправными.

    Поэтому колонка обязана быть NULLABLE — ``not null default 0`` объявил бы
    каждый неизвестный звонок несостоявшимся.
    """
    columns = _columns(owner, "app", "call")
    assert columns.get("duration_ms") == ("bigint", "YES"), (
        "duration_ms не nullable: «неизвестно» стало неотличимо от «разговора не было»"
    )
    comment = _comment(owner, "app.call", "duration_ms")
    missing = [piece for piece in ("0", "null") if piece not in comment.lower()]
    assert missing == [], (
        f"comment on column app.call.duration_ms не называет РАЗНИЦУ двух значений: "
        f"не хватает {missing}; сам комментарий — {comment!r}"
    )


def test_the_answered_flag_stands_on_the_state_and_the_comment_says_why(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Признак «состоялся» стоит на ``state``, а НЕ на ``cause`` — и это записано.

    Довод не стилистический: у ``ChannelDestroyed`` в части сценариев причина
    отсутствует вовсе (открытые баги апстрима ``asterisk#963``, ``#1660``).
    Правило на одном ``cause`` молча перестало бы работать у заказчика, чья
    версия АТС попала в эти сценарии, — а неверный признак «не ответили»
    выглядит в ленте так же исправно, как верный.
    """
    comment = _comment(owner, "app.call", "answered")
    for piece in ("state", "cause"):
        assert piece in comment.lower(), (
            f"comment on column app.call.answered не называет {piece!r}: правило «ответили "
            f"или нет» осталось без объявленного основания; сам комментарий — {comment!r}"
        )


def test_the_side_of_a_reply_is_two_values_and_a_property_of_the_track(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``side`` закрыт ДВУМЯ значениями, и комментарий называет их происхождение.

    Третьего значения не бывает ПО ПОСТРОЕНИЮ раздельной записи плеч: сторона —
    свойство ДОРОЖКИ, а не догадка о голосе. Диаризация по смешанному файлу
    запрещена фазой прямым текстом, и колонка, допускающая ``unknown``,
    открыла бы ей дверь значением.
    """
    checks = _checks(owner, "app.call_reply")
    side_checks = " ".join(text for text in checks.values() if "side" in text)
    for value in ("'client'", "'internal'"):
        assert value in side_checks, f"закрытый перечень сторон не закрыт: {value} не назван"

    # РАВЕНСТВО МНОЖЕСТВ с домом набора на стороне сервера (план 09-09). До него
    # словаря сторон в приложении не было вовсе — сторону знал только писатель,
    # и проверить её НА ПРИЁМЕ было нечем. Литерал выше вхождением зелен в обе
    # неправильные стороны, равенство — ни в одну.
    values = {value for text in [side_checks] for value in re.findall(r"'([a-z_]+)'::text", text)}
    declared = set(CALL_SIDES)
    assert values == declared, {
        "лишние": sorted(values - declared),
        "недостающие": sorted(declared - values),
    }
    assert len(declared) == 2, f"сторон стало {len(declared)}, а не две"

    comment = _comment(owner, "app.call_reply", "side")
    assert "дорожк" in comment.lower(), (
        "comment on column app.call_reply.side не называет сторону свойством ДОРОЖКИ: "
        f"получено {comment!r}"
    )


def test_the_notice_mark_declares_its_own_absence(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``notice_at``: ``null`` — ОБЪЯВЛЕННОЕ состояние «не зафиксировано».

    Шапка раскрытия показывает отметку ВСЕГДА, в одном из двух видов, — значит
    пустота обязана иметь имя. Колонка ``not null`` заставила бы приёмник
    выдумать время уведомления, которого не было.
    """
    columns = _columns(owner, "app", "call")
    assert columns.get("notice_at") == ("timestamp with time zone", "YES"), (
        "notice_at не nullable: продукт вынужден выдумать время уведомления"
    )
    comment = _comment(owner, "app.call", "notice_at")
    assert "null" in comment.lower(), (
        f"comment on column app.call.notice_at не объявляет смысл пустоты: {comment!r}"
    )


def test_the_ordinal_range_of_a_version_names_its_reader(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``ord_from``/``ord_to`` у версии транскрипта заведены СРАЗУ — и объяснены.

    Писать в них будет план ``09-08``, а завести их обязана эта ревизия: они —
    единственное, чем корпусный запрос отличит спаны текущей версии от спанов
    прежней, не получая ``grant update`` на ``public.content_span`` и не заводя
    ему новой колонки. Без записанного довода следующий читатель сочтёт поля
    неиспользуемыми и снесёт их — и снос будет выглядеть уборкой.
    """
    columns = _columns(owner, "app", "call_transcript")
    for column in ("ord_from", "ord_to"):
        assert columns.get(column) == ("integer", "YES"), (
            f"{column} у версии транскрипта нет или он не nullable: у версии, которая "
            "ещё не писала спанов, диапазона не существует"
        )
        comment = _comment(owner, "app.call_transcript", column)
        assert "content_span" in comment, (
            f"comment on column app.call_transcript.{column} не называет читателя: "
            f"поле выглядит неиспользуемым и будет снесено как уборка; получено {comment!r}"
        )


def test_no_column_of_the_transcript_marks_a_fragment_as_doubtful(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Колонок пометки достоверности НЕТ — ни у реплики, ни у версии.

    Ревизия ``0031`` завела ``app.call_reply.unreliable`` и
    ``app.call_transcript.unreliable_count`` под требование, которое владелец
    снял 2026-09-20 по ДВУМ замерам: разделимость 0.5018 (``logprob``), 0.5861
    и 0.5495 (признаки ``A8``) при требовании 0.90. Писателя у колонок не
    появилось, и ревизия ``0033`` их сняла.

    **Почему это узел, а не «миграция прошла».** Колонка ``not null default
    false``, которую никто не пишет, — не пустое место, а УТВЕРЖДЕНИЕ: каждая
    реплика помечена «надёжная». То есть каталог говорит ровно то, чего два
    замера не подтвердили, и говорит молча. Гейт
    ``tests/boundary/test_transcript_has_no_reliability_mark.py`` стережёт
    ПРОИЗВОДИТЕЛЯ пометки и колонок не видит намеренно — вторую половину
    держит этот узел.
    """
    for schema, table in (("app", "call_reply"), ("app", "call_transcript")):
        found = sorted(
            name
            for name in _columns(owner, schema, table)
            if "unreliab" in name or "reliab" in name
        )
        assert found == [], (
            f"у {schema}.{table} остались колонки пометки достоверности: {found}. "
            "Колонка, которую никто не пишет, утверждает «проверено и надёжно» — "
            "то есть ровно то, чего два замера не подтвердили"
        )


# ---------------------------------------------------------------------------
# Идемпотентность: ограничение, а не проверка в коде
# ---------------------------------------------------------------------------


def test_two_legs_of_one_conversation_cannot_become_two_rows(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Тот же ``call_id`` дважды в одном тенанте ⇒ отказ БАЗЫ.

    Входящий звонок на внутренний номер порождает минимум ДВА канала с разными
    ``Channel.id`` и одним ``linkedid``. Ключ по ``Channel.id`` создал бы две
    строки истории на один разговор, и обе выглядели бы исправными — то есть
    дефект дожил бы до заказчика невидимым.
    """
    tenant_a, _ = two_tenants
    owner.execute(_CALL_INSERT, _call_params(tenant_a))
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(_CALL_INSERT, _call_params(tenant_a))


def test_the_same_call_key_is_legal_in_another_tenant(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Уникальность PER-TENANT, а не глобальная. Вторая половина обязательна.

    ``linkedid`` — это ``uniqueid`` первого канала у КОНКРЕТНОЙ АТС, то есть
    строка вида ``1773572651.4417``. Две АТС двух заказчиков выдают такие
    строки независимо, и глобальный уникальный индекс отказал бы второму
    тенанту вставку — то есть выдал бы факт существования записи у первого.
    Односторонняя проба этого не видит (находка ``06-16``).
    """
    tenant_a, tenant_b = two_tenants
    owner.execute(_CALL_INSERT, _call_params(tenant_a))
    owner.execute(_CALL_INSERT, _call_params(tenant_b))
    row = owner.execute(
        "select count(*) from app.call where call_id = %s", ("1773572651.4417",)
    ).fetchone()
    assert row is not None
    assert int(row[0]) == 2, "тот же ключ звонка у другого тенанта не прошёл: индекс глобальный"

    indexes = _indexes(owner, "app", "call")
    assert "call_tenant_call_id_uq" in indexes, (
        f"уникального индекса (tenant_id, call_id) нет: {sorted(indexes)}"
    )
    assert "tenant_id" in indexes["call_tenant_call_id_uq"], (
        f"индекс call_tenant_call_id_uq не ведёт тенантом: {indexes['call_tenant_call_id_uq']!r}"
    )


# ---------------------------------------------------------------------------
# Изоляция тенанта: две половины, два механизма, два срыва
# ---------------------------------------------------------------------------


def test_a_call_of_another_tenant_is_invisible_to_the_app_role(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Первая половина рубежа (``USING``): под GUC тенанта A строк тенанта B нет.

    Пробу кладёт владелец (RLS его не держит), поэтому отдельно утверждается,
    что она В БАЗЕ ЕСТЬ: без этого узел был бы зелёным на пустой таблице.
    """
    tenant_a, tenant_b = two_tenants
    owner.execute(_CALL_INSERT, _call_params(tenant_b))
    planted = owner.execute(
        "select count(*) from app.call where tenant_id = %s", (tenant_b,)
    ).fetchone()
    assert planted is not None
    assert int(planted[0]) >= 1, "проба не легла — узел был бы вакуумным"

    _set_tenant(app_conn, tenant_a)
    try:
        visible = app_conn.execute("select count(*) from app.call").fetchone()
        assert visible is not None
        assert int(visible[0]) == 0, "звонки тенанта B видны под GUC тенанта A"
    finally:
        app_conn.rollback()


def test_the_app_role_cannot_write_a_call_into_another_tenant(
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Вторая половина рубежа (``WITH CHECK``): в чужого тенанта не записать.

    Половина отдельная, потому что механизм отдельный, и это ЗАМЕРЕНО, а не
    выведено: при ОТСУТСТВУЮЩЕМ ``WITH CHECK`` у политики ``for all`` Postgres
    переиспользует ``USING`` как проверку вставки (находка ``06-04``), поэтому
    узел, который просто удаляет ``WITH CHECK``, не краснеет ничем. Краснеет он
    только от подмены на ``with check (true)``.

    Законная половина здесь же и обязательна: в СВОЕГО тенанта та же вставка
    обязана проходить. Без неё «не пишется вовсе» было бы зелёным.

    ``finally`` несущий: при подменённой политике вставка чужой строки
    ПРОХОДИТ, узел краснеет на ``pytest.raises`` — и оставляет открытую
    транзакцию, держащую блокировку на строке ``app.tenant``. Уборка фикстуры
    встала бы на ней навсегда, а узел, краснеющий зависанием, неотличим от
    сломанной машины.
    """
    tenant_a, tenant_b = two_tenants
    _set_tenant(app_conn, tenant_a)
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(_CALL_INSERT, _call_params(tenant_b))
    finally:
        app_conn.rollback()

    _set_tenant(app_conn, tenant_a)
    try:
        app_conn.execute(_CALL_INSERT, _call_params(tenant_a))
        mine = app_conn.execute("select count(*) from app.call").fetchone()
        assert mine is not None
        assert int(mine[0]) == 1, (
            "роль приложения не может писать и в СВОЕГО тенанта — рубеж слишком широк"
        )
    finally:
        app_conn.rollback()


def test_the_app_role_is_not_the_owner_of_the_new_tables(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Роль приложения НЕ владелец — и именно поэтому рубеж достоверен.

    Владелец таблицы политики обходит, пока не поставлен ``FORCE``; но ``FORCE``
    адресован ВЛАДЕЛЬЦУ, а не прикладной роли — замер ``06-04`` показал, что
    снятие ``FORCE`` узел изоляции не роняет. Единственное, что делает изоляцию
    достоверной для приложения, — то, что оно не владелец. Это и утверждается.
    """
    owners = {
        str(row[0]): str(row[1])
        for row in owner.execute(
            "select c.relname, pg_get_userbyid(c.relowner)"
            "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = 'app' and c.relname = any(%s)",
            ([table.split(".", 1)[1] for table in TELEPHONY_TABLES],),
        )
    }
    assert len(owners) == len(TELEPHONY_TABLES), f"таблицы ревизии 0031 не все на месте: {owners}"
    wrong = sorted(name for name, holder in owners.items() if holder == APP_ROLE)
    assert wrong == [], f"роль приложения владеет таблицами телефонии: {wrong}"


def test_the_update_grant_on_the_call_is_columnar_and_not_row_wide(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Строчного ``update`` на звонке нет; колоночный есть ровно там, где правка бывает.

    Строчный дал бы конвейеру расшифровки право переписать ``call_id`` — то есть
    подменить ключ идемпотентности у уже положенного звонка, после чего второе
    плечо создало бы вторую строку истории и обе выглядели бы исправными.

    Обе половины несущие: без второй «прав нет вовсе» было бы зелёным, и
    состояние расшифровки не смогло бы сдвинуться ни разу.
    """
    row = owner.execute(
        "select has_table_privilege(%(role)s, 'app.call', 'update'),"
        "       has_column_privilege(%(role)s, 'app.call', 'transcript_state', 'update'),"
        "       has_column_privilege(%(role)s, 'app.call', 'call_id', 'update'),"
        "       has_column_privilege(%(role)s, 'app.call', 'transcription_claimed_at', 'update'),"
        "       has_column_privilege(%(role)s, 'app.call', 'started_at', 'update')",
        {"role": APP_ROLE},
    ).fetchone()
    assert row is not None
    row_wide, state_writable, key_writable = bool(row[0]), bool(row[1]), bool(row[2])
    claim_writable, start_writable = bool(row[3]), bool(row[4])
    assert not row_wide, "на app.call выдан СТРОЧНЫЙ update: ключ идемпотентности стал изменяемым"
    assert state_writable, (
        "состояние расшифровки не изменяемо: звонок навсегда остался бы в "
        "awaiting_recording, и это выглядело бы как «запись не пришла»"
    )
    assert not key_writable, "call_id изменяем: ключ идемпотентности можно подменить"
    # 0050: заявка пишет свой момент ТЕМ ЖЕ оператором, что сдвигает состояние; часы разговора
    # (`started_at`) — тождество строки и правке не подлежат — потому момент и стал колонкой.
    assert claim_writable, "момент заявки не изменяем ролью приложения: заявка его не запишет"
    assert not start_writable, "started_at изменяем: время начала разговора — тождество строки"
