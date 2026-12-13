"""Приём события АТС против настоящего Postgres: строки и ЧИСЛА, а не форма.

Разделение с ``tests/unit/test_call_report.py`` несущее и объявлено там же: узел
без БД доказывает четыре ЧИСТЫХ решения приёмника (длительность, признак
«состоялся», вторая сторона, ключ), но принимает любой SQL — в том числе тот, на
котором настоящий сервер падает. Здесь проверяется исполнимость и результат.

Что ловится, по одному симптому на узел:

* **Два плеча одного разговора создали ДВЕ строки истории.** Симптом — карточка
  клиента, где каждый входящий звонок стоит дважды, и обе строки выглядят
  исправными. Держит это уникальный индекс ``(tenant_id, call_id)``, а не
  проверка в коде: проверка — гонка, ограничение гонкой не является. Узел
  считает ЧИСЛО строк, а не отсутствие исключения.
* **Повтор промолчал.** Молчаливый повтор неотличим от успеха, и вызывающий
  (цикл ARI плана ``09-07``) не может отличить «уже учтено» от «записано
  сейчас». Отказ несёт ДАТУ первой записи и адрес её строки ленты — та же
  форма, что у ``document.attach``.
* **Отсутствие ``linkedid`` привело к тихому откату на ``Channel.id``.** Это
  худший исход из всех: прогон зеленеет, а продукт начинает удваивать историю
  ровно там, где разговор состоял из двух плеч. Узел утверждает и отказ, и
  ОТСУТСТВИЕ строки с ключом, равным ``Channel.id``.
* **``source_id`` строки ленты остался пустым** (урок ``D-08-08``). Дефект
  выглядит как «страница не найдена» при переходе по ссылке ``?span=``, то есть
  как поломка совсем в другом месте. Приёмник заполняет адрес САМ — как почта и
  мессенджер, и в отличие от шины.
* **Заголовок выродился в «Звонок».** Он становится сегментом «где» у источника
  ответа ASK, и без второй стороны ссылка критерия 3 безадресна.
* **Звонок с незнакомого номера не оставил следа.** Номер, не сопоставленный ни
  одному лицу, обязан оставить строку: звонок с незнакомого номера — ровно то,
  что человек хочет увидеть. Клиент при этом молча не заводится (``CLIENT-11``).
* **Итог разговора выброшен.** Строку заводит ``StasisStart`` — в Stasis-приложение
  канал иначе не попадает, — а конец, состояние ``Up`` и причину несёт только
  ``ChannelDestroyed`` ТОГО ЖЕ ключа. Приёмник, отвечающий на него одним отказом,
  оставляет ``duration_ms`` пустым у КАЖДОГО настоящего звонка, и состоявшийся
  звонок становится в базе неотличим от несостоявшегося. Узел подаёт ПАРУ и
  считает строки: дописывание не имеет права завести вторую.

Транзакция узла — та же, что у цепочки: ``record_call_event`` не коммитит,
потому что коммит — право вызывающего. Каждое событие приходит СВОЕЙ
транзакцией, и узлы повторов устроены так же.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from corecrm.adapters.db.uow import Database
from corecrm.app.telephony import TRANSCRIPT_STATE_INITIAL
from corecrm.app.telephony.ingest import (
    CALL_ALREADY_RECORDED_STATUS,
    CALL_CHANNEL,
    CallAlreadyRecorded,
    LinkedIdMissing,
    call_report,
    conversation_duration_ms,
    record_call_event,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_rls

pytestmark = [pytest.mark.slow, pytest.mark.db]

app_role_url = test_rls.app_role_url
database = test_rls.database

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "ari_events"

#: Внешний номер обеих фикстур разговора. Он же значение идентичности лица,
#: которую кладёт фикстура домена, — иначе звонок не нашёл бы клиента.
EXTERNAL_NUMBER = "+74999999101"

#: Ключ разговора двух плеч — ``CHANNEL(linkedid)``.
CONVERSATION_KEY = "1773572651.4417"

#: Событие КОНЦА того же разговора. Второе событие ПАРЫ, которую АТС присылает
#: на каждый настоящий звонок: ``linkedid`` тот же (``…4417``), состояние ``Up``,
#: и только у него известен конец — то есть только из него берутся длительность
#: и признак «состоялся».
END_EVENT = "channel_destroyed_answered"

#: Конец ОТМЕНЁННОЙ ветки веера того же разговора. ``linkedid`` тот же
#: (``…4417``), ``Channel.id`` — второго плеча, состояние ``Ring`` (до ``Up`` эта
#: ветка не дошла), причина 26 «Answered elsewhere» — ровно та, которой Asterisk
#: гасит непринятые ветки ring group. Приезжает РАНЬШЕ настоящего конца: ветку
#: снимают в момент ответа, а разговор после этого идёт ещё восемь минут.
CANCELLED_LEG_B_EVENT = "channel_destroyed_cancelled_leg_b"

#: Конец ОТВЕТИВШЕГО второго плеча того же разговора: состояние ``Up``, конец
#: тот же с точностью до 11 мс, а вот ``creationtime`` — СВОЙ (``10:04:13.905``
#: против ``10:04:11.470`` у плеча, заведшего строку). Существует затем, чтобы
#: узел мог отличить «померено от начала строки» от «померено от начала плеча,
#: чей конец приехал»: на этих числах разница 2.4 с.
ANSWERED_LEG_B_EVENT = "channel_destroyed_answered_leg_b"

#: Ключ ЧУЖОГО разговора, у которого есть конец и нет начала: канал не дошёл до
#: ``Up``, звонок не состоялся, длительность ``0``. Номер за ним лицу не
#: сопоставлен, поэтому строки ленты у него не бывает по построению.
SILENT_KEY = "1773589402.6643"

#: ``Channel.id`` ВТОРОГО плеча. Объявлен затем, чтобы узел отказа мог
#: утверждать ОТСУТСТВИЕ строки с таким ключом: тихий откат на ``Channel.id``
#: создал бы её и выглядел бы успехом.
LEG_B_CHANNEL_ID = "1773572651.4418"

CONTACT_NAME = "Марина Соколова"

CHAIN_TABLES = (
    "app.call",
    "public.interaction",
    "public.history_event",
    "app.outbox",
)


def _event(name: str) -> dict[str, Any]:
    """Событие с диска. JSON читается, а не собирается здесь."""
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


class Domain:
    """Тенант с клиентом, лицом и телефонной идентичностью этого лица."""

    def __init__(self, actor: Actor, client_id: uuid.UUID, contact_id: uuid.UUID) -> None:
        self.actor = actor
        self.tenant_id = uuid.UUID(str(actor.tenant))
        self.client_id = client_id
        self.contact_id = contact_id


@pytest.fixture
async def domain(database: Database, migrated_db: str) -> AsyncIterator[Domain]:
    """Свежий тенант. Заводится и убирается РОЛЬЮ ПРИЛОЖЕНИЯ — тем же путём, что продукт.

    Уборка безусловна и идёт в ``finally``, порядок удаления обратный порядку
    внешних ключей. Форма и довод — ``test_messenger_ingest.domain`` дословно.
    """
    actor = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset(),
    )
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    async with database.unit_of_work(actor) as conn:
        await conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(actor.tenant), f"c-{actor.tenant.hex[:12]}", "Тенант телефонии"),
        )
        await conn.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (str(actor.id), str(actor.tenant), f"u-{actor.id.hex[:12]}@example.test", "Менеджер"),
        )
        await conn.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
            " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
            (
                str(client_id),
                str(actor.tenant),
                "ООО «Ветропарк»",
                "Ветропарк",
                f"{uuid.uuid4().int % 10**10:010d}",
                str(actor.id),
            ),
        )
        await conn.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, %s)",
            (str(contact_id), str(actor.tenant), str(client_id), CONTACT_NAME),
        )
        await conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'phone', %s)",
            (str(uuid.uuid4()), str(actor.tenant), str(contact_id), EXTERNAL_NUMBER),
        )
    try:
        yield Domain(actor, client_id, contact_id)
    finally:
        # Уборка ВЛАДЕЛЬЦЕМ: `public.history_event` append-only, удаление
        # отказывает и владельцу тоже, поэтому триггер гасится на время уборки —
        # а `disable trigger` прикладной роли не разрешён по построению.
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute("alter table public.history_event disable trigger user")
            try:
                for statement in (
                    "delete from app.outbox where tenant_id = %s",
                    "delete from app.call where tenant_id = %s",
                    "delete from public.content_span where tenant_id = %s",
                    "delete from public.history_event where tenant_id = %s",
                    "delete from public.interaction where tenant_id = %s",
                    "delete from public.identity where tenant_id = %s",
                    "delete from public.contact where tenant_id = %s",
                    "delete from public.client where tenant_id = %s",
                    "delete from app.app_user where tenant_id = %s",
                    "delete from app.tenant where id = %s",
                ):
                    admin.execute(statement, (str(actor.tenant),))
            finally:
                admin.execute("alter table public.history_event enable trigger user")


async def _count(conn: Any, table: str, tenant_id: uuid.UUID) -> int:
    cursor = await conn.execute(
        f"select count(*) from {table} where tenant_id = %s",
        (str(tenant_id),),
    )
    row = await cursor.fetchone()
    return int(row[0])


async def _counts(database: Database, domain: Domain) -> dict[str, int]:
    """Числа по всем таблицам цепочки — в ОТДЕЛЬНОЙ транзакции.

    Отдельной намеренно: узел повтора считает строки ПОСЛЕ отката транзакции,
    в которой повтор отказал, и делать это внутри той же транзакции было бы
    вопросом к откаченному состоянию.
    """
    async with database.unit_of_work(domain.actor) as conn:
        return {table: await _count(conn, table, domain.tenant_id) for table in CHAIN_TABLES}


async def _outcomes(database: Database, domain: Domain) -> dict[str, tuple[Any, Any]]:
    """Итог каждого разговора тенанта — ``(duration_ms, answered)`` по ключу.

    Читается ОТДЕЛЬНОЙ транзакцией по той же причине, что и :func:`_counts`:
    узлы дописывания смотрят на состояние ПОСЛЕ транзакции, в которой оно
    менялось (или отказало), и вопрос к откаченному состоянию был бы вопросом
    ни о чём.
    """
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select call_id, duration_ms, answered from app.call where tenant_id = %s"
            " order by call_id",
            (str(domain.tenant_id),),
        )
        rows = await cursor.fetchall()
    return {str(row[0]): (row[1], row[2]) for row in rows}


# ---------------------------------------------------------------------------
# цепочка целиком
# ---------------------------------------------------------------------------


async def test_the_whole_chain_lands_in_one_transaction(database: Database, domain: Domain) -> None:
    """Первое событие: строки во всех четырёх таблицах, и вставка сессии исполнима.

    Исполнимость — половина предмета этого файла: ``on conflict`` с предикатом
    частичного индекса ``interaction_tenant_channel_external_uq`` на fake-UoW
    проходит любой, а на настоящем сервере без ``where external_id is not null``
    PostgreSQL не находит арбитра и падает («Ловушка 5» фаз 3 и 7).
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
        assert recorded is not None
        assert recorded.call_id == CONVERSATION_KEY
        assert recorded.interaction_id is not None

        for table in CHAIN_TABLES:
            assert await _count(conn, table, domain.tenant_id) == 1, table

        cursor = await conn.execute(
            "select channel, direction, external_id, subject, client_id, contact_id"
            "  from public.interaction where id = %s",
            (str(recorded.interaction_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        channel, direction, external_id, subject, client_id, contact_id = row
        assert channel == CALL_CHANNEL == "call"
        assert direction == "in"
        assert external_id == CONVERSATION_KEY
        assert subject is None, "у звонка темы нет — подстановка сюда сделала бы её выдумкой"
        assert uuid.UUID(str(client_id)) == domain.client_id
        assert uuid.UUID(str(contact_id)) == domain.contact_id


async def test_the_call_is_born_awaiting_its_recording(database: Database, domain: Domain) -> None:
    """Состояние при создании — ``awaiting_recording``, а не ``null``.

    Строку создаёт СОБЫТИЕ; аудио присоединяется отдельной командой (план
    ``09-07``), и отсутствие записи — ЯВНОЕ состояние. ``null`` здесь означал бы
    «продукт не знает, что с распознаванием», и строка состояния на экране
    исчезла бы молча.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
        cursor = await conn.execute(
            "select transcript_state, counterpart, answered, notice_at, recording_path"
            "  from app.call where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        state, counterpart, answered, notice_at, recording = row
        assert str(state) == TRANSCRIPT_STATE_INITIAL
        assert str(counterpart) == EXTERNAL_NUMBER
        assert answered is False, "плечо в состоянии Ring объявлено состоявшимся разговором"
        assert notice_at is None, "отметка уведомления выдумана приёмником"
        assert recording is None, "адрес записи выдуман приёмником"


async def test_the_feed_row_carries_the_address_of_its_own_source(
    database: Database, domain: Domain
) -> None:
    """``source_id`` заполняет ПРИЁМНИК — урок ``D-08-08``, заплаченный фазой 8.

    До починки плана ``08-07`` строку документа писала шина и ``source_id`` не
    заполняла вовсе. Дефект не падает и не логируется: он выглядит как
    «страница не найдена» при переходе по ссылке ``?span=``, то есть как поломка
    совсем в другом месте продукта.

    Утверждается РАВЕНСТВО адресу сессии, а не непустота: ненулевой, но чужой
    адрес — тот же дефект с лучшей маскировкой.
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
        assert recorded is not None
        cursor = await conn.execute(
            "select source_kind, source_id, title, body, actor_kind, record_class, payload"
            "  from public.history_event where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        source_kind, source_id, title, body, actor_kind, record_class, payload = row
        assert source_kind == "interaction"
        assert source_id is not None, "адрес источника строки ленты пуст — ссылка не резолвится"
        assert uuid.UUID(str(source_id)) == recorded.interaction_id
        assert actor_kind == "system"
        assert record_class == "observed", "отчёт АТС — ИЗМЕРЕНИЕ, а не вывод модели"
        assert body is None, "превью выдумано до расшифровки"
        assert EXTERNAL_NUMBER in str(title) or CONTACT_NAME in str(title), (
            f"заголовок не называет вторую сторону: {title!r}"
        )
        assert payload["call_id"] == CONVERSATION_KEY
        assert payload["channel"] == CALL_CHANNEL


async def test_the_title_never_degenerates_into_a_bare_word(
    database: Database, domain: Domain
) -> None:
    """Заголовок — «Звонок с {кем}», и второй стороны в нём не бывает пустой.

    Он становится сегментом «где» у источника ответа ASK и ЗАМОРОЖЕН
    (``history_event`` append-only): правится только миграцией данных. «Звонок»
    без второй стороны выглядел бы исправной строкой и делал бы ссылку
    критерия 3 безадресной — то есть дефект дожил бы до заказчика невидимым.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
        cursor = await conn.execute(
            "select title from public.history_event where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        title = str(row[0])
        assert title != "Звонок", "заголовок выродился в вид записи без адресата"
        assert title.startswith("Звонок с "), title
        assert len(title) > len("Звонок с "), "вторая сторона в заголовке пуста"


# ---------------------------------------------------------------------------
# Идемпотентность: ОДНА строка на разговор, и повтор ГОВОРИТ
# ---------------------------------------------------------------------------


async def test_two_legs_of_one_conversation_give_exactly_one_row_of_history(
    database: Database, domain: Domain
) -> None:
    """Два ``StasisStart`` двух плеч ⇒ ОДНА строка звонка и ОДНА строка ленты.

    Плечи несут РАЗНЫЕ ``Channel.id`` (``…4417`` и ``…4418``) и ОДИН
    ``linkedid``. Ключ по плечу дал бы две строки истории на один разговор, и
    обе выглядели бы исправными — то есть карточка клиента показывала бы каждый
    входящий звонок дважды.

    Утверждается ЧИСЛО строк, а не отсутствие исключения: второе плечо
    упирается в уникальный индекс так же, как повтор того же события, и это
    не совпадение — на уровне домена это ОДИН факт «разговор уже учтён».
    """
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )

    with pytest.raises(CallAlreadyRecorded):
        async with database.unit_of_work(domain.actor) as conn:
            await record_call_event(
                conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_b")
            )

    counts = await _counts(database, domain)
    assert counts["app.call"] == 1, counts
    assert counts["public.history_event"] == 1, counts
    assert counts["public.interaction"] == 1, counts


async def test_the_repeat_speaks_with_the_date_of_the_first_record(
    database: Database, domain: Domain
) -> None:
    """Повтор ГОВОРИТ: дата первой записи словами, адрес её строки ленты и 409.

    Молчаливый повтор неотличим от успеха — вызывающий (цикл ARI плана
    ``09-07``) не может отличить «уже учтено» от «записано сейчас», и обе ветки
    выглядят одинаково.

    Три части отказа проверяются порознь, потому что они отвечают на разные
    вопросы: ДАТА словами — человеку в тексте ответа; ``event_id`` — поверхности,
    которой есть куда вести; код 409 — вызывающему, который обязан отличить
    состояние системы от ошибки запроса (400).
    """
    async with database.unit_of_work(domain.actor) as conn:
        first = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
        assert first is not None

    with pytest.raises(CallAlreadyRecorded) as refusal:
        async with database.unit_of_work(domain.actor) as conn:
            await record_call_event(
                conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
            )

    said = refusal.value
    assert said.call_id == CONVERSATION_KEY
    assert isinstance(said.recorded_at, datetime)
    assert said.recorded_at.strftime("%d.%m.%Y") in str(said), (
        f"дата первой записи не названа СЛОВАМИ в тексте отказа: {said!r}"
    )
    assert said.event_id is not None, (
        "адрес строки ленты первой записи не найден: поверхности некуда вести человека"
    )
    assert said.event_id == first.event_id
    assert CALL_ALREADY_RECORDED_STATUS == 409


# ---------------------------------------------------------------------------
# Отсутствие ключа — ГРОМКИЙ отказ, а не тихий откат
# ---------------------------------------------------------------------------


async def test_a_snapshot_without_linkedid_writes_nothing_and_never_falls_back(
    database: Database, domain: Domain
) -> None:
    """Нет ``channelvars`` ⇒ отказ, ноль строк и НИ ОДНОГО отката на ``Channel.id``.

    Третье утверждение несущее и без него первые два зелены у реализации,
    которая сначала пробует ``linkedid``, а потом молча берёт ``Channel.id``: она
    записала бы строку, прогон остался бы зелёным, и продукт начал бы удваивать
    историю ровно там, где разговор состоял из двух плеч.
    """
    with pytest.raises(LinkedIdMissing):
        async with database.unit_of_work(domain.actor) as conn:
            await record_call_event(
                conn,
                tenant_id=domain.tenant_id,
                event=_event("stasis_start_without_channelvars"),
            )

    counts = await _counts(database, domain)
    assert counts["app.call"] == 0, counts
    assert counts["public.history_event"] == 0, counts

    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select count(*) from app.call where call_id = %s", ("1773577208.5031",)
        )
        row = await cursor.fetchone()
        assert row is not None
        assert int(row[0]) == 0, "приёмник тихо откатился на Channel.id — дубли неотличимы"


async def test_the_noisy_event_writes_nothing_at_all(database: Database, domain: Domain) -> None:
    """``ChannelVarset`` отбрасывается — при том что несёт ПОЛНЫЙ снапшот канала.

    Он приходит на каждую установку переменной канала, включая
    ``MIXMONITOR_FILENAME``, и выглядит ровно как событие, на котором можно
    завести звонок. Приёмник, не отбросивший его первой строкой, завёл бы строку
    истории на факт записи файла — с тем же ``linkedid``, то есть перехватив
    ключ настоящего разговора.
    """
    async with database.unit_of_work(domain.actor) as conn:
        dropped = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("channel_varset_noise")
        )
        assert dropped is None

    counts = await _counts(database, domain)
    assert counts == dict.fromkeys(CHAIN_TABLES, 0), counts


# ---------------------------------------------------------------------------
# Итог разговора: ПАРА событий одного ключа
# ---------------------------------------------------------------------------


async def test_the_end_of_the_conversation_completes_the_row_its_start_created(
    database: Database, domain: Domain
) -> None:
    """``StasisStart`` → ``ChannelDestroyed`` одного ключа: ОДНА строка, ДВА факта.

    **Это обстановка ПОСТАВКИ, а не выдуманная.** В Stasis-приложение канал
    иначе не попадает, значит первым ВСЕГДА приходит начало, и строка рождается
    без конца разговора: ``duration_ms = NULL``, ``answered = false``. Конец
    приезжает ВТОРЫМ событием того же ``linkedid``, и до плана ``09-16`` он
    целиком уходил в отказ — длительность не записывалась ни у одного
    настоящего звонка, а «0 с» (объявленный единственный признак
    несостоявшегося звонка) не появлялось никогда.

    **Число считает ПРОДУКТ, а не узел.** Ожидаемая длительность берётся у
    :func:`call_report` на том же событии — той же функцией, что и в поставке.
    Вписанный литерал мерил бы узел, а не приёмник (правило карты паттернов,
    п. 4).

    **Дописывание не заводит второй строки — ни ленты, ни сессии, ни события
    шины,** и утверждаются ЧИСЛА по всем четырём таблицам цепочки, а не
    отсутствие исключения: строка истории у разговора одна, и она уже есть.

    **Третья доставка того же события измеренное значение НЕ меняет.**
    Перевыдача — норма транспорта, а не ошибка; предикат «итога ещё нет» делает
    оператор повторяемым, и повтор отказывает ГРОМКО, не переписав числа.
    """
    async with database.unit_of_work(domain.actor) as conn:
        started = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
    assert started is not None
    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (None, False), (
        "начало разговора записало конец, которого ещё не было"
    )

    end_event = _event(END_EVENT)
    async with database.unit_of_work(domain.actor) as conn:
        finished = await record_call_event(conn, tenant_id=domain.tenant_id, event=end_event)
    assert finished is not None, "событие конца отброшено — итог разговора выброшен"
    assert finished.finished is True, (
        "дописывание итога неотличимо от первой записи: вызывающему нечего написать в журнал"
    )
    assert finished.call_row_id == started.call_row_id, "конец разговора попал в ЧУЖУЮ строку"

    counts = await _counts(database, domain)
    assert counts == dict.fromkeys(CHAIN_TABLES, 1), counts

    measured = call_report(end_event).duration_ms
    assert isinstance(measured, int) and measured > 0, measured
    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (measured, True), (
        "итог разговора не доехал до базы: длительность и признак «состоялся» выброшены"
    )

    with pytest.raises(CallAlreadyRecorded):
        async with database.unit_of_work(domain.actor) as conn:
            await record_call_event(conn, tenant_id=domain.tenant_id, event=end_event)

    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (measured, True), (
        "повторная доставка переписала измеренное значение"
    )
    assert await _counts(database, domain) == dict.fromkeys(CHAIN_TABLES, 1)


async def test_the_cancelled_branch_does_not_bury_a_conversation_that_happened(
    database: Database, domain: Domain
) -> None:
    """Веер вызова: у разговора ТРИ события и ДВА конца, и хоронит его первый.

    **Обстановка поставки, а не выдуманная.** ``ChannelDestroyed`` — событие
    КАНАЛА, а ключ строки — ``linkedid``, то есть РАЗГОВОР; концов у разговора
    столько же, сколько плеч. На веере (ring group, отменённая ветка ``Dial``,
    второй аппарат) непринятая ветка уничтожается РАНЬШЕ разговора и с
    состоянием НЕ ``Up``. Её конец приезжает первым.

    Предикат «итога ещё нет» отдавал право записи ему: в строку ложились
    ``duration_ms = 0`` и ``answered = false``, а настоящий конец разговора
    получал ``CallAlreadyRecorded`` и уходил в журнал как ``ari.event.repeat`` —
    неотличимо от штатного второго плеча. На экране это «0 с», то есть
    ОБЪЯВЛЕННЫЙ единственный признак несостоявшегося звонка, у разговора,
    который шёл восемь минут.

    **Правило, которое узел стережёт: итог пишет ОТВЕТИВШЕЕ плечо.** Состояние
    строки движется только вверх по решётке «неизвестно → разговора не было →
    разговор состоялся» и назад не возвращается ни перевыдачей, ни порядком
    доставки. Отсюда оба утверждения ниже, и второе без первого бессмысленно:
    отменённая ветка ставит ноль (без этого узел зелен у реализации, вовсе не
    пускающей неотвеченные концы, — и «0 с» исчезло бы у по-настоящему
    несостоявшихся звонков), а ответившее плечо этот ноль СНИМАЕТ.

    Третья доставка отменённой ветки после этого измеренное значение не
    трогает: вниз по решётке хода нет, и повтор отказывает ГРОМКО.
    """
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )

    cancelled = _event(CANCELLED_LEG_B_EVENT)
    async with database.unit_of_work(domain.actor) as conn:
        buried = await record_call_event(conn, tenant_id=domain.tenant_id, event=cancelled)
    assert buried is not None and buried.finished is True, (
        "конец отменённой ветки отброшен — тогда «0 с» не появилось бы и у звонка, "
        "который действительно не состоялся"
    )
    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (0, False), (
        "отменённая ветка не поставила ноль: признак несостоявшегося звонка пропал"
    )

    end_event = _event(END_EVENT)
    async with database.unit_of_work(domain.actor) as conn:
        finished = await record_call_event(conn, tenant_id=domain.tenant_id, event=end_event)
    assert finished is not None and finished.finished is True, (
        "настоящий конец разговора отказан: право записи забрала ветка, которая "
        "разговор не вела, и восьмиминутный звонок записан как «0 с»"
    )

    measured = call_report(end_event).duration_ms
    assert isinstance(measured, int) and measured > 0, measured
    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (measured, True), (
        "ноль отменённой ветки пережил конец состоявшегося разговора"
    )
    assert await _counts(database, domain) == dict.fromkeys(CHAIN_TABLES, 1), (
        "дописывание итога завело вторую строку истории"
    )

    with pytest.raises(CallAlreadyRecorded):
        async with database.unit_of_work(domain.actor) as conn:
            await record_call_event(conn, tenant_id=domain.tenant_id, event=cancelled)
    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (measured, True), (
        "перевыдача отменённой ветки вернула разговор в «не состоялся»"
    )


async def test_the_length_is_measured_from_the_start_of_the_row_not_of_the_leg_that_hung_up(
    database: Database, domain: Domain
) -> None:
    """Длительность считается от ``started_at`` СТРОКИ, а не от ``creationtime`` события.

    Строку завело плечо A (``creationtime`` ``10:04:11.470``), а конец разговора
    приехал снапшотом плеча B (``creationtime`` ``10:04:13.905``). Оба поля
    приходят от АТС, продукт их не назначает, и разница между ними — 2.4 с.
    Итог, посчитанный по снапшоту пришедшего события, кладёт в строку число, у
    которого ``started_at + duration_ms`` не равно концу разговора НИ В ОДНОМ
    двухплечевом звонке — а ``started_at`` в ленту едет колонкой.

    **Предмет узла существует, и это утверждается отдельно:** число, посчитанное
    от начала строки, и число, посчитанное от начала плеча, здесь РАЗНЫЕ. Без
    этой канарейки узел был бы зелен на любой фикстуре, где оба начала совпали,
    — то есть на той самой паре ``leg_a`` → ``channel_destroyed_answered``, на
    которой всё и мерилось до сих пор.

    Ожидаемое число считает ПРОДУКТ той же функцией, что и поставка
    (:func:`conversation_duration_ms`); литерал мерил бы узел.
    """
    start_event = _event("stasis_start_leg_a")
    end_event = _event(ANSWERED_LEG_B_EVENT)

    row_started_at = call_report(start_event).started_at
    leg_report = call_report(end_event)
    from_the_row = conversation_duration_ms(
        row_started_at, leg_report.ended_at, answered=leg_report.answered
    )
    assert from_the_row != leg_report.duration_ms, (
        "у фикстур совпали начала плеч — узел не может отличить одно правило от другого "
        "и зелен по построению"
    )

    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(conn, tenant_id=domain.tenant_id, event=start_event)
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(conn, tenant_id=domain.tenant_id, event=end_event)

    assert (await _outcomes(database, domain))[CONVERSATION_KEY] == (from_the_row, True), (
        "длительность померена от начала ПЛЕЧА, чей конец приехал: started_at строки "
        "плюс duration_ms не сходятся с концом разговора"
    )


# ---------------------------------------------------------------------------
# Длительность: 0 и null доезжают до базы как ДВА значения
# ---------------------------------------------------------------------------


async def test_the_zero_and_the_unknown_duration_reach_the_database_as_two_values(
    database: Database, domain: Domain
) -> None:
    """В БАЗЕ лежат ``0`` и ``NULL``, и это два разных факта.

    Узел арифметики (``tests/unit/test_call_report.py``) доказывает, что приёмник
    их РАЗЛИЧАЕТ; здесь доказывается, что различие ПЕРЕЖИВАЕТ запись. Колонка
    ``not null default 0`` свела бы их в одно значение молча, и в ленте каждый
    незавершённый звонок стал бы несостоявшимся.

    **``NULL`` — состояние ВРЕМЕННОЕ, и узел предъявляет обе его границы.**
    Прежняя редакция подавала ``…4417`` и ``…6643`` — ДВА РАЗНЫХ разговора — и
    сама это утверждала (``len(by_key) == 2``); различие «0 против NULL» она
    получала даром, потому что конец ``…4417`` не приходил НИКОГДА. Такой узел
    зеленел и над приёмником, выбрасывающим итог, то есть не утверждал ничего.
    Теперь ``NULL`` стоит РОВНО ПОКА конец не пришёл, и приход конца его
    снимает; ноль же остаётся нулём и после — он не «ещё не знаем», а «разговора
    не было».
    """
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(
            conn,
            tenant_id=domain.tenant_id,
            event=_event("channel_destroyed_no_answer_cause_19"),
        )

    waiting = await _outcomes(database, domain)
    unknown, silent = waiting[CONVERSATION_KEY], waiting[SILENT_KEY]
    assert unknown[0] is None, "конец неизвестен, а длительность записана числом"
    assert silent[0] == 0, "канал без Up записан с неизвестной длительностью"
    assert unknown[0] != silent[0], "«не знаю» и «разговора не было» слились в одно значение"
    assert silent[1] is False

    end_event = _event(END_EVENT)
    async with database.unit_of_work(domain.actor) as conn:
        await record_call_event(conn, tenant_id=domain.tenant_id, event=end_event)

    ended = await _outcomes(database, domain)
    assert ended[CONVERSATION_KEY] == (call_report(end_event).duration_ms, True), (
        "конец разговора пришёл, а длительность осталась неизвестной"
    )
    assert ended[SILENT_KEY] == (0, False), (
        "ноль несостоявшегося звонка поехал вслед за чужим итогом"
    )


# ---------------------------------------------------------------------------
# Неопознанный собеседник
# ---------------------------------------------------------------------------


async def test_a_call_from_an_unknown_number_leaves_a_trace_without_a_client(
    database: Database, domain: Domain
) -> None:
    """Номер без лица: строка звонка ЕСТЬ, истории клиента НЕТ, клиент не заведён.

    Звонок с незнакомого номера — ровно то, что человек хочет увидеть, и потеря
    его следа была бы худшим из исходов. Но истории он не создаёт и клиента
    молча не заводит (``CLIENT-11``): автопривязки по номеру, не сопоставленному
    лицу, в продукте нет.

    Форма — ``app.messenger_message.interaction_id``: провенанс сохраняется,
    цепочка не продолжается.
    """
    event = _event("channel_destroyed_busy_cause_17")
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await record_call_event(conn, tenant_id=domain.tenant_id, event=event)
        assert recorded is not None
        assert recorded.interaction_id is None
        assert recorded.client_id is None
        assert recorded.event_id is None

    counts = await _counts(database, domain)
    assert counts["app.call"] == 1, counts
    assert counts["public.interaction"] == 0, counts
    assert counts["public.history_event"] == 0, counts

    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select client_id, interaction_id, counterpart from app.call where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        assert row[0] is None and row[1] is None
        assert str(row[2]) == "211", "вторая сторона не записана — звонок остался без адреса"


# ---------------------------------------------------------------------------
# Мост процесса: кадр сокета ДОЕЗЖАЕТ до строки, а не только компилируется
# ---------------------------------------------------------------------------
#
# Узлы ниже зовут `corecrm.cli._ari_bridge` — то есть ровно то, что процесс
# `corecrm ari` ставит крючком `AriClient.on_event`. Дом у них здесь, а не в
# `test_ari_client.py`, по тому же разделению, которым живёт этот файл: там
# предмет — АДАПТЕР без базы, здесь — исполнимость против настоящего Postgres.
#
# ПОЧЕМУ ЭТИ УЗЛЫ ВООБЩЕ ПОЯВИЛИСЬ (план `09-19`). Первая редакция моста была
# замыканием внутри `_ari_serve`, то есть недостижима ни одним узлом. Она несла
# `await uow.commit()` внутри блока `connection.transaction()` — psycopg такой
# вызов ЗАПРЕЩАЕТ, значит ни одно событие звонка не записалось бы вовсе. Три
# узла процесса (калитка, баннер, разбор подкоманды) были при этом зелены:
# звать им было нечего. Мост, который нельзя выполнить, — это мост, про который
# известно только то, что он скомпилировался.


async def test_the_bridge_of_the_process_turns_a_frame_into_a_row_and_commits_it(
    database: Database, domain: Domain
) -> None:
    """Кадр, отданный мосту процесса, становится строкой звонка — и она КОММИТИТСЯ.

    Два утверждения, и второе сильнее первого. «Строка появилась» проверяется в
    ОТДЕЛЬНОЙ транзакции, открытой после возврата моста: запись, видимая только
    изнутри своей транзакции, — это запись, которой не будет после выхода из
    неё, и отличить одно от другого нельзя иначе, чем посмотрев снаружи.

    Коммитит при этом контекстный менеджер `unit_of_work`, а не мост: внутри
    блока `connection.transaction()` явный `commit()` psycopg запрещает. Узел
    краснеет на ОБЕИХ ошибках — и когда коммита нет, и когда он явный.
    """
    from corecrm.cli import _ari_bridge

    bridge = _ari_bridge(database, domain.tenant_id)
    await bridge(_event("stasis_start_leg_a"))

    counts = await _counts(database, domain)
    assert counts["app.call"] == 1, (
        f"кадр не стал строкой звонка: {counts}. Канал телефонии в поставке не "
        f"принимает ни одного звонка, и процесс при этом выглядит живым"
    )
    assert counts["public.interaction"] == 1, counts
    assert counts["public.history_event"] == 1, counts

    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select call_id, client_id from app.call where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
        assert row is not None
        assert str(row[0]) == CONVERSATION_KEY, row
        assert row[1] is not None, "звонок не нашёл клиента по номеру второй стороны"


async def test_the_bridge_says_its_four_outcomes_apart_and_none_of_them_is_silent(
    database: Database, domain: Domain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Четыре исхода приёмника — четыре РАЗНЫЕ строки журнала, и молчит ноль из них.

    Строка журнала, не различающая отказы, — та же тихая заглушка, только в
    эксплуатации: администратор, ищущий пропавший звонок, обязан отличить
    «второе плечо того же разговора» от «приёмник событие не принял» и от
    «у заказчика не настроены channelvars».

    Имя исхода «приёмник вернул None» — `ari.ingest.dropped`, а НЕ
    `ari.event.dropped`: второе уже занято диспетчером адаптера и значит другое
    («АТС прислала тип, который мы не обрабатываем»). Узел утверждает и это:
    два разных события под одним именем отняли бы ровно то различение, ради
    которого имя и заводится.
    """
    import corecrm.cli as cli_module
    from corecrm.cli import _ari_bridge

    said: list[str] = []

    class Recorder:
        def _record(self, event: str, **fields: Any) -> None:
            said.append(event)

        debug = info = warning = error = _record

    monkeypatch.setattr(cli_module, "log", Recorder())
    bridge = _ari_bridge(database, domain.tenant_id)

    await bridge(_event("stasis_start_leg_a"))  # 1. строка заведена
    await bridge(_event(END_EVENT))  # 2. итог дописан
    await bridge(_event("stasis_start_leg_b"))  # 3. второе плечо — повтор
    await bridge(_event("channel_varset_noise"))  # 4. отброс приёмником

    assert said == [
        "ari.event.recorded",
        "ari.event.finished",
        "ari.event.repeat",
        "ari.ingest.dropped",
    ], f"исходы моста не различимы в журнале: {said}"


async def test_the_bridge_names_the_unset_channelvars_instead_of_swallowing_the_refusal(
    database: Database, domain: Domain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Событие без ключа разговора — ГРОМКАЯ строка, называющая ненастроенное.

    `LinkedIdMissing` — не ошибка кода, а состояние КОНТУРА ЗАКАЗЧИКА: в
    `ari.conf` не выставлен `channelvars = CHANNEL(linkedid)`. Тот, кто будет
    это чинить, не читал ни плана, ни исследования фазы, и единственное место,
    где он узнает, ЧТО чинить, — эта строка журнала.

    Тихого отката на `Channel.id` при этом не происходит нигде, и узел
    утверждает ОТСУТСТВИЕ строки: откат починил бы прогон и удвоил историю.
    """
    import corecrm.cli as cli_module
    from corecrm.app.telephony.ingest import LINKEDID_VAR
    from corecrm.cli import _ari_bridge

    said: list[tuple[str, dict[str, Any]]] = []

    class Recorder:
        def _record(self, event: str, **fields: Any) -> None:
            said.append((event, fields))

        debug = info = warning = error = _record

    monkeypatch.setattr(cli_module, "log", Recorder())
    bridge = _ari_bridge(database, domain.tenant_id)
    await bridge(_event("stasis_start_without_channelvars"))

    assert [name for name, _ in said] == ["ari.ingest.unkeyed"], said
    assert said[0][1]["needs"] == LINKEDID_VAR, (
        f"строка не называет, ЧТО не настроено у заказчика: {said[0][1]}"
    )

    counts = await _counts(database, domain)
    assert counts["app.call"] == 0, (
        f"строка звонка появилась у события без ключа разговора: {counts}. Откат "
        f"на Channel.id удвоил бы историю там, где разговор состоит из двух плеч"
    )
