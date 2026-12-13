"""CLIENT-10 + AGENT-18 + AGENT-20: «что было последним» и «что дальше» — ОДНО поле.

Три требования закрываются одной колонкой и одной командой, и это решение, а не
экономия. Пользователь видит обе строки на одном экране (``06-UI-SPEC`` § Экран
22), значит единица отката у них обязана быть одна: разные единицы дали бы
наблюдаемое враньё — «откатил саммари, подводка осталась о нём».

**CLIENT-10 требует буквально «предвычисленное саммари, не расчёт по запросу».**
Это утверждение о СПОСОБЕ получения, а не о значении, поэтому и проверяется оно
способом (``explain`` плана запроса карточки), а не сравнением полей: карточка,
собирающая тот же блок агрегатом по ленте, вернула бы те же байты.

Полоса разбита ровно по этой границе:

* задача 1 — команда пишет, откатывается целиком, обе части несут ссылку;
* задача 2 — карточка ЧИТАЕТ готовое значение и не трогает ленту ради него.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Final, LiteralString

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.agent.confidence import has_content
from corecrm.app.bus import CommandBus
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.client_add_note import AddClientNote
from corecrm.app.commands.client_set_brief import (
    BRIEF_EMPTY,
    LAST_NEEDS_ITS_SOURCE,
    NEXT_NEEDS_ITS_TASK,
    SOURCE_UNKNOWN,
    SetClientBrief,
)
from corecrm.app.queries.client_card import _CARD_SQL, ClientCardView, client_card
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass
from tests.integration import test_agent_shadow, test_auth, test_bus
from tests.integration.test_client_card import CountingUnitOfWork

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право на правку карточки. То же, что у ``client.update_fields``: блок
#: «Коротко» — часть карточки, а не отдельная сущность, и второе право читалось
#: бы как отдельный рубеж, ничего не ограничивая (довод дословно —
#: ``client_set_responsible.py``).
CLIENT_UPDATE = "client:update"

#: Право завести заметку. Нужно ради ЛЕНТЫ: строка ленты заметки и есть та
#: запись, на которую ссылается «что было последним», и брать её продуктовым
#: путём честнее, чем вставлять строку ленты в обход шины.
NOTE_CREATE = "note:create"

#: Сколько имён видит модель в tool-блоке ПОСЛЕ появления ``client.set_brief``.
#:
#: Число записано, а не подразумевается: блок tool-схем обязан быть стабильным
#: префиксом, и рост его — перестройка префикса, оплачиваемая холодным
#: prefill-ом (замер — план ``06-21``). Восемь имён держала фаза 5, девять —
#: ``email.draft`` (план ``06-07``).
#: **Пересчитано планом ``06-11``: одиннадцатым именем стал ``task.create``.**
#: Предмет узла ниже от этого не изменился и остался своим — ``client.set_brief``
#: стоит МЕЖДУ ``client.create`` и ``client.update_fields``; новое имя встало
#: ПОСЛЕ обоих (``e`` < ``t``), то есть проверяемое соседство не тронуто.
#: **ДВЕНАДЦАТОЕ имя приехало планом `08-08` (`document.set_field`).** Рост блока
#: — решение, а не следствие: он оплачивается ТОКЕНАМИ стабильного префикса, и
#: цена измерена планом `06-21` (+476 токенов дали −0.2 с, что неотличимо от
#: разброса между соседними прогонами; запас `n_ctx` — около 26 команд при 159
#: токенах на команду). Число правится РУКАМИ ровно затем, чтобы решение было
#: видно в диффе.
#: **ТРИНАДЦАТОЕ имя приехало планом `10-10` (`deal.move_stage`, DEAL-05).** Та
#: же цена и тот же довод: блок планируется ПО ТОКЕНАМ (запас ~26 команд), и
#: имя встаёт ВНУТРЬ блока — между `client.update_fields` и
#: `document.set_field`, сдвигая всё, что после. Правка руками, решение в диффе.
#: **ЧЕТЫРНАДЦАТОЕ имя приехало планом `12.2-07` — блок вырос на `task.move_stage`**
#: (критерий 4 § Phase 12.2). Та же цена и тот же довод: блок планируется ПО ТОКЕНАМ
#: (запас ~26 команд), и имя встаёт ВНУТРЬ блока — между `task.create` и
#: `triage.attach`, сдвигая четыре `triage.*`; проверяемое здесь соседство
#: `client.set_brief → client.update_fields` не тронуто. Предел слоя заказчика 13 → 12
#: (`layer.LAYER_TOOL_LIMIT`, узел `test_layer_tool_budget.py`). Правка руками,
#: решение в диффе.
TOOL_BLOCK_NAMES = 14

LAST_TEXT = "Клиент согласовал перенос приёмки на две недели."
NEXT_TEXT = "Позвонить по срокам приёмки этапа 2 — сегодня."

#: Имя, которого в плане запроса карточки быть не должно. Ищется ПОЛНОЕ имя со
#: схемой: подстрока ``history_event`` встретилась бы и в имени индекса, и в
#: имени чужой таблицы, которую заведут потом.
HISTORY_TABLE = "history_event"

#: Зонд канарейки: запрос, который к ленте ХОДИТ. Нужен затем, чтобы отличить
#: «в плане карточки таблицы нет» от «проверка ничего не смотрит»: гейт, не
#: проверяющий себя, неотличим от выключенного.
_FEED_PROBE_SQL: Final[LiteralString] = (
    "select count(*) from public.history_event where client_id = %s"
)


async def _explain(connection: Any, query: LiteralString, client_id: str) -> str:
    """План запроса одной строкой — чтобы искать в нём имена, а не разбирать дерево.

    ``costs off`` убирает из плана числа: они меняются от статистики, и узел,
    сравнивающий их, мигал бы. Предмет — СОСТАВ плана, а не его стоимость.
    """
    cursor = await connection.execute("explain (costs off, format json) " + query, (client_id,))
    row = await cursor.fetchone()
    assert row is not None, "explain не вернул плана — проверять нечего"
    return json.dumps(row[0], ensure_ascii=False)


def brief_of(conn: psycopg.Connection[TupleRow], client_id: uuid.UUID) -> Any:
    """Значение колонки ``public.client.brief`` — ДОМЕННАЯ запись, а не журнал о ней."""
    row = conn.execute("select brief from public.client where id = %s", (client_id,)).fetchone()
    assert row is not None, f"клиента {client_id} нет вовсе"
    return row[0]


async def a_feed_event(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
) -> uuid.UUID:
    """Строка ленты клиента, заведённая ПРОДУКТОВЫМ путём, и её идентификатор.

    Заметка, а не прямая вставка в ``public.history_event``: лента append-only и
    единственный её писатель — шина, поэтому проба, вставляющая строку в обход,
    проверяла бы форму, которой в продукте не бывает.
    """
    actor = human_actor_with_caps(contour.admin.user_id, contour.tenant_id, NOTE_CREATE)
    outcome = await CommandBus(database).execute(
        AddClientNote(client_id=ClientId(client_id), body="Созвон по приёмке этапа 2."),
        actor,
        idempotency_key=f"note-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"заметка не прошла шину: {outcome}"
    row = owner.execute(
        "select id from public.history_event where tenant_id = %s and client_id = %s"
        " order by created_at desc, id desc limit 1",
        (contour.tenant_id, client_id),
    ).fetchone()
    assert row is not None, "заметка не оставила строки ленты — ссылаться не на что"
    return uuid.UUID(str(row[0]))


def a_second_client(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Вторая карточка того же тенанта — без ИНН, чтобы не спорить с per-tenant unique.

    ``test_bus.seed_client`` ставит один и тот же ИНН, и второй его вызов упёрся
    бы в ``client_tenant_inn_uq`` — тот самый индекс, который ревизия ``0003``
    завела намеренно. Форма записи та же, ИНН пуст: для этого узла он не значит
    ничего, а второе значение пришлось бы придумывать.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, null, %s)",
        (client_id, contour.tenant_id, "ООО «Второй»", "Второй", contour.admin.user_id),
    )
    return client_id


def _brief(client_id: uuid.UUID, event_id: uuid.UUID, **overrides: Any) -> SetClientBrief:
    """Минимальный валидный блок «Коротко»: обе части и обе ссылки."""
    payload: dict[str, Any] = {
        "client_id": ClientId(client_id),
        "last_text": LAST_TEXT,
        "last_event_id": event_id,
        "next_text": NEXT_TEXT,
        "next_task_id": uuid.uuid4(),
    }
    payload.update(overrides)
    return SetClientBrief(**payload)


# ---------------------------------------------------------------------------
# Задача 1: одно поле, одна команда, одна единица отката
# ---------------------------------------------------------------------------


def test_the_declaration_says_client_subject_reversible_and_derived() -> None:
    """Четыре утверждения декларации, и каждое куплено отдельно.

    ``Subject("client", "client_id")`` даёт строку ленты (``bus.py``) и
    generic-откат (``action_revert.py``) БЕСПЛАТНО: шина пишет ленту только
    субъектам-клиентам, а откатчик требует того же вида субъекта. Любой другой
    вид означал бы дописывать оба механизма.

    ``record_class = DERIVED`` объявлен ЯВНО: блок «Коротко» — пересказ, а не
    наблюдение, и умолчание ``FeedSpec`` (``observed``) сделало бы прозу модели
    наблюдением. Это самая дорогая ошибка в этом месте (bootstrap poisoning,
    CLIENT-04), поэтому она проверяется, а не подразумевается.
    """
    meta = SetClientBrief.Meta
    assert meta.name == "client.set_brief"
    assert meta.surfaces == frozenset({"api", "agent"})
    assert meta.capability == CLIENT_UPDATE, (
        "второе право читалось бы как отдельный рубеж, ничего не ограничивая"
    )
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")
    assert meta.feed.record_class is RecordClass.DERIVED, (
        "блок «Коротко» объявлен наблюдением: проза агента получила бы достоверность факта"
    )


async def test_the_command_writes_both_halves_into_one_field(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Обе части приезжают одной командой в одну колонку.

    Проверяется ДОМЕННАЯ колонка, а не исход шины: «команда прошла» и «блок
    существует» — разные утверждения, и первое зелено у обработчика, который не
    написал ничего.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    command = _brief(client_id, event_id)

    outcome = await CommandBus(database).execute(
        command, actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok", f"блок не прошёл шину: {outcome}"

    stored = brief_of(owner, client_id)
    assert stored is not None, "колонка brief пуста — блок никуда не записался"
    assert sorted(stored) == ["generated_at", "last", "next"], (
        f"форма блока не закрыта моделью команды: {sorted(stored)}"
    )
    assert stored["last"] == {"text": LAST_TEXT, "event_id": str(event_id)}
    assert stored["next"] == {"text": NEXT_TEXT, "task_id": str(command.next_task_id)}
    assert stored["generated_at"], "у блока нет времени — мета «когда собрано» пуста"


async def test_the_feed_row_declares_the_block_derived(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Класс записи доехал до БАЗЫ, а не только до декларации.

    Требование фазы 1: каждая запись видна пользователю с классом ``observed``
    или ``derived``. Декларация — это намерение; строка ленты со значением
    ``derived`` — факт. Проверяются оба, потому что между ними стоит шина.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)

    outcome = await CommandBus(database).execute(
        _brief(client_id, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    row = owner.execute(
        "select record_class, source_kind, tool from public.history_event"
        " where tenant_id = %s and action_id = %s",
        (domain.tenant_id, int(outcome.action_id)),
    ).fetchone()
    assert row is not None, "строки ленты у блока нет — субъект-клиент не сработал"
    assert row[0] == RecordClass.DERIVED.value, (
        f"строка ленты объявлена {row[0]!r}: пересказ получил достоверность наблюдения"
    )
    assert row[2] == "client.set_brief"


async def test_a_brief_without_both_halves_is_refused_before_the_transaction(
    domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Обнуление обеих частей — стирание, а не «коротко». Отказ ДО транзакции.

    «До транзакции» проверяется журналом: у отказа моделью строки ``action_log``
    не остаётся вовсе, потому что до ``begin_action`` дело не доходит. Отказ,
    пришедший из обработчика, оставил бы строку ``failed`` — то есть след
    попытки стереть блок, которого никто не совершал.
    """
    client_id = seed_client(owner, domain)

    with pytest.raises(ValidationError, match=BRIEF_EMPTY):
        SetClientBrief(client_id=ClientId(client_id))

    assert test_bus.journal(owner, domain) == [], (
        "отказ модели оставил строку журнала — значит проверка стоит после begin_action"
    )


@pytest.mark.parametrize(
    ("overrides", "refusal"),
    [
        pytest.param({"last_event_id": None}, LAST_NEEDS_ITS_SOURCE, id="last-bez-ssylki"),
        pytest.param({"last_text": None}, LAST_NEEDS_ITS_SOURCE, id="ssylka-bez-last"),
        pytest.param({"next_task_id": None}, NEXT_NEEDS_ITS_TASK, id="next-bez-zadachi"),
        pytest.param({"next_text": None}, NEXT_NEEDS_ITS_TASK, id="zadacha-bez-next"),
    ],
)
def test_a_half_without_its_link_is_refused_by_the_model(
    overrides: dict[str, Any], refusal: str
) -> None:
    """У прозы агента в карточке клиента обязано быть дно (P6-22).

    Обе половины пробы существенны. «Текст без ссылки» — это проза, которую
    некуда проверить; «ссылка без текста» — строка-кнопка без подписи, то есть
    блок, у которого есть дно и нет содержания. Модель отвергает обе.
    """
    with pytest.raises(ValidationError, match=refusal):
        _brief(uuid.uuid4(), uuid.uuid4(), **overrides)


async def test_the_source_of_the_last_half_must_lead_into_this_client_history(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ссылка, которая никуда не ведёт, — это дно, которого нет.

    Модель проверяет ФОРМУ (ссылка названа), обработчик — что она РАЗРЕШАЕТСЯ в
    строку ленты того же клиента. Без второй проверки агент кладёт в бессрочную
    карточку кнопку, открывающую пустоту, — и «у прозы есть дно» становится
    обещанием.

    Проверяется и чужая строка ленты, а не только выдуманный uuid: ссылка на
    существующее событие ДРУГОГО клиента формально разрешается, а по существу
    ведёт не туда.
    """
    client_id = seed_client(owner, domain)
    other_id = a_second_client(owner, domain)
    foreign_event = await a_feed_event(database, owner, domain, other_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    bus = CommandBus(database)

    for bad_event in (uuid.uuid4(), foreign_event):
        with pytest.raises(Exception, match=SOURCE_UNKNOWN):
            await bus.execute(
                _brief(client_id, bad_event),
                actor,
                idempotency_key=f"brief-{uuid.uuid4()}",
            )
    assert brief_of(owner, client_id) is None, "отказанный блок всё-таки записался"


async def test_the_revert_returns_the_previous_value_whole_including_the_null(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Откат возвращает ПРЕЖНЕЕ значение целиком, и «было null» — тот же случай.

    Откат идёт ПРОДУКТОВЫМ путём (``POST /api/actions/{id}/revert``), тем же,
    каким человек нажимает кнопку. Ничего специфичного для команды здесь нет:
    обратный дифф из ``audit.change_log`` применяет generic-механизм, а
    ``jsonb_populate_record`` кладёт обратно ровно тот документ, который был.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)

    outcome = await CommandBus(database).execute(
        _brief(client_id, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"
    assert brief_of(owner, client_id) is not None, "блока нет — откатывать нечего"

    await login(client, domain.admin)
    undone = await client.post(
        f"/api/actions/{int(outcome.action_id)}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    assert undone.status_code == 200, undone.text
    assert brief_of(owner, client_id) is None, (
        "откат оставил блок: «было null» обязано возвращаться так же, как любое значение"
    )


async def test_the_revert_of_the_second_brief_returns_both_halves_of_the_first(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Единица отката — БЛОК, а не половина блока.

    Это и есть довод против двух таблиц, сделанный исполняемым: второй блок
    переписывает обе части сразу, откат обязан вернуть обе. Полверсии — ровно то
    наблюдаемое враньё («откатил саммари, подводка осталась о нём»), ради
    предотвращения которого части живут одним полем.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    bus = CommandBus(database)

    first = await bus.execute(
        _brief(client_id, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert first.outcome == "ok"
    was = brief_of(owner, client_id)

    second = await bus.execute(
        _brief(
            client_id,
            event_id,
            last_text="Клиент попросил счёт на предоплату.",
            next_text="Выставить счёт до пятницы.",
        ),
        actor,
        idempotency_key=f"brief-{uuid.uuid4()}",
    )
    assert second.outcome == "ok"
    assert brief_of(owner, client_id) != was

    await login(client, domain.admin)
    undone = await client.post(
        f"/api/actions/{int(second.action_id)}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    assert undone.status_code == 200, undone.text
    assert brief_of(owner, client_id) == was, (
        "откат вернул не весь блок: части перестали быть одной единицей отката"
    )


def test_the_gate_of_empty_content_does_not_catch_an_empty_brief() -> None:
    """Почему рубеж пустоты живёт в модели, а не опирается на гейт уверенности.

    Опереться на :func:`~corecrm.app.agent.confidence.has_content` нельзя, и это
    ЗАМЕР, а не предпочтение: у блока, обнулившего обе части, предикат
    возвращает ``True`` — то есть пустого блока он не видит вовсе.

    Причина названа в самой докстроке предиката и является решением, а не
    дефектом: аргументы приезжают как ``model_dump(exclude_unset=True)``, и явный
    ``null`` у необязательного поля означает «сказать нечего», а не «сказано
    пусто». Понятие пустоты у блока ДРУГОЕ — «обе части обнулены», — и правило,
    дописанное в общий предикат, изменило бы поведение всех девяти остальных
    команд ради одной.

    Второй довод — место в порядке: гейт уверенности стоит перед шиной и только
    у агента, а «стирание под видом обновления» обязано отвергаться и у
    человека тоже.
    """
    identifiers = {"client_id"}
    emptied = {"client_id": str(uuid.uuid4()), "last_text": None, "next_task_id": None}
    assert has_content(emptied, identifiers) is True, (
        "has_content стал ловить обнулённый блок — рубеж модели можно снимать, "
        "но сначала перечитать, что случилось с остальными командами"
    )


def test_the_tool_block_grew_to_ten_names_and_the_brief_sits_between_them() -> None:
    """Десять имён вместо девяти, и ``client.set_brief`` встаёт МЕЖДУ ``client.*``.

    Число утверждается ЯВНО, а не «стало больше»: блок tool-схем — стабильный
    префикс, и рост его оплачивается холодным prefill-ом. Порядок — по имени,
    значит новая команда не дописывается в хвост, а сдвигает его: это
    ПЕРЕСТРОЙКА префикса, и цена её измеряется планом ``06-21``.
    """
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"имён в tool-блоке {len(names)}: {names}"
    assert names == sorted(names), "блок tool-схем перестал быть отсортированным по имени"
    assert names.index("client.set_brief") == names.index("client.update_fields") - 1, (
        f"client.set_brief встал не между client.create и client.update_fields: {names}"
    )


# ---------------------------------------------------------------------------
# Задача 2: карточка ЧИТАЕТ готовый блок, а не считает его
# ---------------------------------------------------------------------------


async def test_the_card_carries_the_ready_block_with_both_links(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Карточка отдаёт блок целиком: обе части, обе ссылки и время сборки.

    Проверяется тот же запрос, которым карточку читает продукт, — а не колонка:
    между колонкой и ответом стоит ``jsonb_build_object`` и валидация
    ``pydantic``, и разъехавшееся имя поля падает именно там.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    command = _brief(client_id, event_id)

    outcome = await CommandBus(database).execute(
        command, actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    async with database.unit_of_work(actor) as connection:
        card = await client_card(connection, ClientId(client_id))

    assert card is not None
    assert card.brief is not None, "карточка не отдала блок «Коротко»"
    assert card.brief.last is not None
    assert (card.brief.last.text, card.brief.last.event_id) == (LAST_TEXT, event_id)
    assert card.brief.next is not None
    assert (card.brief.next.text, card.brief.next.task_id) == (NEXT_TEXT, command.next_task_id)
    assert card.brief.generated_at is not None, "у блока нет времени сборки"


async def test_the_card_reads_a_column_and_never_walks_the_feed_for_the_block(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Несущий узел CLIENT-10: блок ПРЕДВЫЧИСЛЕН, и это про способ, а не про значение.

    **Форма доказательства выбрана и записана: ``explain``, а не счётчик
    запросов.** Счётчик здесь бессилен по построению — карточка собирается ОДНИМ
    обращением (CLIENT-01) и осталась бы одним, даже если бы блок собирался
    подзапросом по ``public.history_event`` внутри того же запроса. То есть
    счётчик ответил бы «одно обращение» и на предвычисленном блоке, и на
    посчитанном; различить их может только план.

    Утверждение сформулировано как отсутствие имени ``history_event`` в плане
    запроса карточки. Оно сильнее, чем «нет агрегата»: план назовёт таблицу при
    любом способе к ней обратиться — соединением, подзапросом, боковым
    ``lateral`` или функцией.

    **Канарейка в том же узле.** ``explain``-проверка, промахнувшаяся мимо плана
    (пустой ответ, другой формат, неразобранный JSON), была бы вечно зелёной, и
    отличить её от работающей нельзя ничем, кроме зонда: тот же предикат обязан
    НАЙТИ таблицу в плане запроса, который к ней действительно ходит.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)

    outcome = await CommandBus(database).execute(
        _brief(client_id, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    async with database.unit_of_work(actor) as connection:
        counting = CountingUnitOfWork(connection)
        card = await client_card(counting, ClientId(client_id))
        plan = await _explain(connection, _CARD_SQL, str(client_id))
        probe = await _explain(connection, _FEED_PROBE_SQL, str(client_id))

    assert card is not None and card.brief is not None
    # Один запрос — и он ТОТ САМЫЙ, план которого снят ниже. Без этой строки
    # `explain` мерил бы константу, а не то, что выполнил продукт.
    assert counting.calls == [_CARD_SQL], (
        f"карточка выполнила не тот набор запросов: {len(counting.calls)} шт."
    )
    assert HISTORY_TABLE not in plan, (
        f"план запроса карточки обращается к {HISTORY_TABLE}: блок считается по ленте, "
        f"а CLIENT-10 требует предвычисленного. План: {plan[:400]}"
    )
    assert HISTORY_TABLE in probe, (
        "зонд не нашёл таблицу в плане запроса, который к ней ходит, — "
        "значит и утверждение выше зелено ни о чём"
    )


async def test_a_card_without_a_block_omits_the_key_entirely(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """«Блока нет» и «блок с пустыми строками» — разные ответы, и различие доезжает.

    UI рисует по этому различию: заголовка без содержимого не бывает, поэтому
    карточка без блока не показывает ни строк, ни прочерка (``06-UI-SPEC``
    D-72). Объект с двумя ``null`` означал бы «блок есть, сказать нечего» — то
    есть заголовок без содержимого, который D-72 запрещает.

    Проверяется ПОВЕРХНОСТЬ, а не модель: ключ обязан исчезнуть из документа,
    который читает браузер, а не из объекта, который живёт в процессе.
    """
    without = seed_client(owner, domain)
    with_block = a_second_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, with_block)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    outcome = await CommandBus(database).execute(
        _brief(with_block, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    await login(client, domain.admin)
    empty = await client.get(f"/api/clients/{without}", headers={"Origin": ORIGIN})
    filled = await client.get(f"/api/clients/{with_block}", headers={"Origin": ORIGIN})

    assert empty.status_code == 200, empty.text
    assert "brief" not in empty.json(), (
        f"карточка без блока прислала ключ brief: {empty.json().get('brief')!r}. "
        f"«Блока нет» обязано быть отличимо от «блок с пустой строкой»"
    )
    assert filled.status_code == 200, filled.text
    assert filled.json()["brief"]["last"]["event_id"] == str(event_id)
    assert filled.json()["brief"]["next"]["text"] == NEXT_TEXT


#: Поля карточки, ОТСУТСТВИЕ которых есть утверждение, а не пропуск.
#:
#: Оба выражают «этого у карточки нет» отсутствием ключа, а не значением
#: ``null``: ключ со значением ``null`` означал бы «есть, сказать нечего».
#:
#: * ``brief`` — блока «Коротко» у карточки не заводили (``CLIENT-10``);
#: * ``merged_into`` — карточку не объединяли, ЛИБО сохранённая сторона не видна
#:   спрашивающему (``D-18``; план ``10-24``, ``P10-22``).
#:
#: Список объявлен, а не вычтен литералом: третье такое поле обязано встретить
#: требование написать свою причину здесь, а не тихо дописаться в вычитание.
ABSENT_BY_DESIGN: Final[frozenset[str]] = frozenset({"brief", "merged_into"})


async def test_the_exclude_unset_mode_drops_the_absent_block_and_nothing_else(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Цена режима ``response_model_exclude_unset`` названа и ограничена узлом.

    Режим объявлен на маршруте карточки ради ОДНОГО поля, а действует он на все:
    поле, которое однажды перестанет приезжать из запроса, молча исчезнет из
    ответа, и первым это заметит браузер, а не сборка. Поэтому состав документа
    сверяется с составом модели ЦЕЛИКОМ, а не проверяется на «brief нет».

    **Ключи со значением ``null`` обязаны остаться.** ``inn``, ``kpp``,
    ``ogrn``, ``legal_address``, ``last_activity_at`` у незаполненной карточки
    пусты, и их исчезновение было бы сужением контракта, из которого порождены
    типы браузера. Свойство держится тем, что ``jsonb_build_object`` перечисляет
    их ВСЕГДА, — то есть после ``model_validate`` они установлены, каким бы ни
    было значение.

    **Полей, отсутствующих ПО ЗАМЫСЛУ, стало ДВА, и они объявлены списком**
    (:data:`ABSENT_BY_DESIGN`), а не вычтены литералом. Узел покраснел на
    втором из них в первый же день (план ``10-24``) — ровно так, как обещает
    его собственная докстрока: состав документа сверяется с составом модели
    целиком. Третий заставит того, кто его заведёт, написать причину в этом
    списке, а не дописать имя в вычитание.
    """
    client_id = seed_client(owner, domain)
    await login(client, domain.admin)

    card = await client.get(f"/api/clients/{client_id}", headers={"Origin": ORIGIN})

    assert card.status_code == 200, card.text
    body = card.json()
    expected = set(ClientCardView.model_fields) - set(ABSENT_BY_DESIGN)
    assert set(body) == expected, (
        f"режим exclude_unset унёс из ответа не только объявленное: не хватает "
        f"{sorted(expected - set(body))}, лишнее {sorted(set(body) - expected)}"
    )
    assert [body["kpp"], body["ogrn"], body["legal_address"], body["last_activity_at"]] == [
        None,
        None,
        None,
        None,
    ], "ключи с пустым значением исчезли из ответа — контракт сузился молча"


async def test_the_block_of_a_card_i_cannot_see_is_not_reported_at_all(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Скоуп блока — видимость спрашивающего, и он НЕ переписывается.

    Блок едет колонкой той же строки ``public.client``, поэтому чужая карточка
    не отдаёт его по той же причине, по которой не отдаёт ИНН: RESTRICTIVE-
    политика ревизии ``0005`` отфильтровывает строку до того, как её увидит
    ``where``. Ответ 404 при этом дословно тот же, что на несуществующий
    идентификатор, — иначе он сообщал бы, что запись есть (D-18, правило 4).

    Менеджер подчинён администратору, значит карточку администратора он не
    видит; проба на ДВУХ пользователях, а не на одном, потому что «не отдал
    блок» и «не отдал ничего» — разные утверждения, и второе проверяется только
    сравнением с тем, кто карточку видит.
    """
    client_id = seed_client(owner, domain)
    event_id = await a_feed_event(database, owner, domain, client_id)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    outcome = await CommandBus(database).execute(
        _brief(client_id, event_id), actor, idempotency_key=f"brief-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    await login(client, domain.manager)
    hidden = await client.get(f"/api/clients/{client_id}", headers={"Origin": ORIGIN})
    nowhere = await client.get(f"/api/clients/{uuid.uuid4()}", headers={"Origin": ORIGIN})

    assert hidden.status_code == 404, hidden.text
    assert hidden.json() == nowhere.json(), (
        "ответ по чужой карточке отличается от ответа по несуществующей — "
        "различие само сообщает, что запись существует"
    )
    assert "brief" not in hidden.text

    await login(client, domain.admin)
    mine = await client.get(f"/api/clients/{client_id}", headers={"Origin": ORIGIN})
    assert mine.status_code == 200 and "brief" in mine.json(), (
        "владелец карточки блока не увидел — узел выше зелен ни о чём"
    )
