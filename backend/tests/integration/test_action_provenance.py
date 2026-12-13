"""AUDIT-06: провенанс действия — номер хода в журнале, номер действия в ходе.

Полоса про ДВА ПРОВОДА, без которых уровни отката 2 («откатить ход целиком») и
3 («причинная цепочка») невыразимы вовсе, а не «неудобны»:

* ``app.action_log.run_id`` — внутри какого хода агента сделано действие;
* ``app.agent_run.trigger_action_id`` — каким действием порождён сам ход.

**Почему всё на настоящем PostgreSQL и через настоящую шину.** Проверяемый путь
— это ``Actor.run_id`` → пятый ``set_config`` в ``adapters/db/uow.py`` →
транзакционный GUC ``app.run_id`` → ``SECURITY DEFINER``-функция
``app.begin_action`` → колонка бессрочного журнала. Ни одно звено этой цепочки
на двойнике не воспроизводится: GUC живёт в транзакции, функция исполняется
правами владельца, а колонку заполняет она, а не приложение. Тест на моках
подтвердил бы только то, что мы правильно записали собственные ожидания.

**Что изменилось волной 4 фазы 6 и почему это записано здесь.** До плана
``06-06`` ход агента оставлял в журнале РОВНО одну строку: единственной
командой с правом была ``agent.propose``, а доменная попытка отклонялась
``require_capability`` ДО открытия транзакции и следа не оставляла вовсе.
Прежняя редакция этой докстроки прямо предсказывала правку — «счёт строк в
ходе станет содержательным, когда фаза 6 выдаст агенту вторую команду», — и
она настала: агент получил ``note:create`` и ``client:update``, доменная
попытка доходит до предикатов ВНУТРИ транзакции, и её отказ оставляет честную
строку ``outcome='failed'``.

Форма проверки при этом не изменилась и меняться не должна: утверждение
«выборка по ходу возвращает ровно его действия» проверяется как РАЗБИЕНИЕ
журнала (ход R1 | ход R2 | действия людей). Разбиение и есть то, на что
опирается откат уровня 2; счёт строк в ходе — наблюдение о наборе прав, и
привязываться к нему значило бы краснеть на каждой следующей выданной команде.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.agent.explanation import Fact, LabelledValue
from corecrm.app.agent.loop import Outcome, run_agent_turn
from corecrm.app.bus import CommandBus
from corecrm.app.commands.agent_propose import AgentPropose
from corecrm.app.commands.client_update_fields import UpdateClientFields
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME
from tests.integration import test_agent_run, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Единственное право роли ``agent`` (ревизия ``0014``).
RECORD = "agent_run:record"

#: Право человека на правку реквизитов карточки.
CLIENT_UPDATE = "client:update"


@pytest.fixture(autouse=True)
def _settings_are_not_borrowed_from_a_neighbour() -> Iterator[None]:
    """Настройки читаются заново: соседние полосы подменяют окружение.

    ``agent_shadow_enabled`` кешируется, и полоса, унаследовавшая чужой кеш,
    проверяла бы не тот режим. Умолчание — shadow ВКЛЮЧЁН, как в контуре без
    настройки: ``agent.propose`` проходит через него по белому списку (K-6).
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def a_proposal(client_id: uuid.UUID, run_id: uuid.UUID, **overrides: Any) -> AgentPropose:
    """Предложение хода — минимальное и валидное.

    Форма повторяет ``test_agent_feed.a_proposal`` намеренно: полоса проверяет
    ПРОВЕНАНС действия, а не канал вывода, и своя редакция предложения означала
    бы, что при правке команды разъедутся два места.
    """
    payload: dict[str, Any] = {
        "client_id": ClientId(client_id),
        "run_id": run_id,
        "outcome": "proposed",
        "trigger_subject": "Сроки приёмки этапа 2",
        "facts": [Fact(span_id=uuid.uuid4(), claim="Клиент просит сдвинуть приёмку")],
        "inference": "Клиент согласовал перенос приёмки, документ подписан.",
        "action_command": "client.add_note",
        "action_args": [LabelledValue(label="Текст", value="Приёмка перенесена")],
        "blocker": None,
    }
    payload.update(overrides)
    return AgentPropose(**payload)


def turn_actor(agent_id: uuid.UUID, tenant_id: uuid.UUID, run_id: uuid.UUID) -> Actor:
    """Актор ХОДА: тот же агент, но с номером хода.

    ``dataclasses.replace`` поверх общего конструктора, а не своя сборка
    ``Actor``: набор прав агента объявлен в одном месте, и второе объявление
    разошлось бы с ним молча.
    """
    return dataclasses.replace(agent_actor_with_caps(agent_id, tenant_id, RECORD), run_id=run_id)


def journal(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Журнал тенанта с провенансом: id, команда, вид актора, ход, редакция политики."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, command, actor_kind, run_id, policy_revision"
            "  from app.action_log where tenant_id = %s order by id",
            (tenant_id,),
        )
    ]


def actions_of_run(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, run_id: uuid.UUID
) -> list[int]:
    """Номера действий хода — ТЕМ ЖЕ запросом, каким их возьмёт откат уровня 2."""
    return [
        int(row[0])
        for row in conn.execute(
            "select id from app.action_log where tenant_id = %s and run_id = %s order by id desc",
            (tenant_id, run_id),
        )
    ]


# ---------------------------------------------------------------------------
# Задача 2: пятый слот контекста — номер хода доезжает до журнала
# ---------------------------------------------------------------------------


async def test_the_action_of_an_agent_turn_carries_the_number_of_that_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Действие, сделанное внутри хода, несёт номер этого хода в журнале.

    Первая из двух несущих истин плана. ``Actor.run_id`` объявлен с фазы 1
    (``domain/actor.py:57``) ровно ради ``AUDIT-06``; до этого плана он
    доезжал до петли агента и НЕ доезжал до журнала — ``_SET_CONTEXT_SQL``
    ставил четыре GUC без него, и колонки в журнале не было вовсе.

    Проверяется значение, а не «не NULL»: журнал, записавший ЧУЖОЙ номер хода,
    прошёл бы проверку на непустоту и сделал бы откат уровня 2 отменой не тех
    действий.
    """
    client_id = seed_client(owner, domain)
    run_id = uuid.uuid4()

    outcome = await CommandBus(database).execute(
        a_proposal(client_id, run_id),
        turn_actor(agent_user, domain.tenant_id, run_id),
        idempotency_key=str(run_id),
    )
    assert outcome.outcome == "ok", "ход не дошёл до журнала — проверять нечего"

    rows = journal(owner, domain.tenant_id)
    assert len(rows) == 1, f"строк журнала {len(rows)}, а действие было одно: {rows}"
    action_id, command, actor_kind, journal_run_id, policy_revision = rows[0]

    assert command == "agent.propose"
    assert actor_kind == "agent"
    assert journal_run_id == run_id, (
        f"действие {action_id} не несёт номера хода: в журнале {journal_run_id!r}, "
        f"а ход был {run_id}. Без него «откатить ход целиком» откатывает ноль действий"
    )
    assert policy_revision is None, (
        "app.policy_revision никто ещё не ставит — колонка обязана быть пустой, "
        "а не заполненной каким-нибудь умолчанием"
    )


async def test_the_action_of_a_human_carries_no_turn_at_all(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Действие человека оставляет ``run_id is null`` — хода у него нет.

    Половина, без которой первый узел ничего не стоит: колонка, заполняемая
    всегда, не различает ход и не-ход, и выборка «действия хода R» вернула бы
    заодно правки людей.

    ``policy_revision`` проверяется тем же узлом: оба слота провенанса
    необязательны, и «пусто» для них — законное значение, а не пропуск.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE)
    assert actor.run_id is None, "актор человека не имеет хода по построению"

    outcome = await CommandBus(database).execute(
        UpdateClientFields(client_id=ClientId(client_id), fields={"kpp": "770701001"}),
        actor,
    )
    assert outcome.outcome == "ok", "правка не прошла — проверять нечего"

    rows = journal(owner, domain.tenant_id)
    assert len(rows) == 1, f"строк журнала {len(rows)}, а действие было одно: {rows}"
    _, command, actor_kind, journal_run_id, policy_revision = rows[0]

    assert command == "client.update_fields"
    assert actor_kind == "human"
    assert journal_run_id is None, (
        f"действию человека приписан ход {journal_run_id!r}: выборка по ходу "
        "начала бы возвращать чужие действия"
    )
    assert policy_revision is None


async def test_two_turns_over_one_card_split_the_journal_by_run_id(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Два хода по одной карточке и правка человека — три строки, три разных ответа.

    Проверяется РАЗБИЕНИЕ: выборка по ``run_id`` возвращает ровно действия
    своего хода, не захватывая ни соседний ход, ни действия людей. Это и есть
    выразимость уровня 2 — до этого плана тот же запрос возвращал ноль строк при
    любом ``run_id``, потому что колонки не существовало.

    Карточка одна намеренно: два хода по РАЗНЫМ карточкам разделились бы и без
    ``run_id`` — по субъекту действия, — и узел был бы зелёным на неработающем
    проводе.
    """
    client_id = seed_client(owner, domain)
    first_run, second_run = uuid.uuid4(), uuid.uuid4()
    bus = CommandBus(database)

    await bus.execute(
        a_proposal(client_id, first_run),
        turn_actor(agent_user, domain.tenant_id, first_run),
        idempotency_key=str(first_run),
    )
    await bus.execute(
        a_proposal(client_id, second_run),
        turn_actor(agent_user, domain.tenant_id, second_run),
        idempotency_key=str(second_run),
    )
    await bus.execute(
        UpdateClientFields(client_id=ClientId(client_id), fields={"kpp": "770701001"}),
        human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE),
    )

    rows = journal(owner, domain.tenant_id)
    assert len(rows) == 3, f"ожидались три действия, получено {len(rows)}: {rows}"
    by_run = {row[3]: row[0] for row in rows}
    assert set(by_run) == {first_run, second_run, None}, (
        f"ходы не различились: {sorted(str(key) for key in by_run)}"
    )

    assert actions_of_run(owner, domain.tenant_id, first_run) == [by_run[first_run]]
    assert actions_of_run(owner, domain.tenant_id, second_run) == [by_run[second_run]]
    assert by_run[first_run] != by_run[second_run]


def test_set_config_accepts_null_and_the_empty_string_is_a_choice(
    migrated_db: str,
) -> None:
    """Замер, объясняющий форму пятого слота, — и поправляющий довод плана.

    План ``06-01`` предписал передавать в слот ПУСТУЮ СТРОКУ с доводом
    «``set_config`` NULL не принимает». Довод замером НЕ подтверждается:
    ``set_config(name, NULL, true)`` проходит и оставляет GUC пустой строкой,
    то есть Python-овский ``None`` дал бы ровно тот же результат.

    Форма ``""`` при этом остаётся правильной по ДРУГОМУ доводу, и он записан
    здесь, чтобы следующий читатель не выводил его заново: (1) четыре соседних
    слота передают ``str``, и однородный кортеж параметров не заставляет
    ``mypy`` расширять тип до ``str | None``; (2) приведение NULL к пустой строке
    — поведение сервера, на которое мы нигде не опираемся вслух, и опереться на
    него молча значило бы завести невидимую зависимость от версии PostgreSQL.

    Узел стоит рядом с ``test_guc_after_commit_is_empty_string_so_nullif_is_mandatory``
    по смыслу: оба фиксируют ИЗМЕРЕННОЕ поведение GUC, на котором держится
    ``nullif(..., '')`` в ``app.begin_action``.
    """
    with psycopg.connect(migrated_db) as probe:
        row = probe.execute(
            "select set_config('app.run_id', %s, true),"
            "       current_setting('app.run_id', true),"
            "       nullif(current_setting('app.run_id', true), '')::uuid is null",
            (None,),
        ).fetchone()
        probe.commit()

    assert row is not None
    assert row[0] == "", f"set_config вернул {row[0]!r}, а не пустую строку — довод изменился"
    assert row[1] == "", f"GUC после NULL оказался {row[1]!r}"
    assert row[2] is True, "nullif(..., '')::uuid перестал давать NULL — форма функции неверна"


# ---------------------------------------------------------------------------
# Задача 3: ход помнит породившее действие, и цепочка замыкается
# ---------------------------------------------------------------------------


async def test_the_turn_remembers_the_action_that_spawned_it(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Вторая несущая истина: строка хода несёт номер породившего действия.

    Ход настоящий — та же петля и та же шина, что в якоре фазы 5; двойники
    ровно два (индекс и модель). Номер породившего действия берётся из ЖУРНАЛА,
    а не выдумывается: выдуманное число легло бы в колонку без внешнего ключа
    так же охотно, и узел был бы зелен на неработающей цепочке.
    """
    # Порядок тот же, что в бою: сперва действие человека, потом ход, который
    # им порождён. Карточка ОДНА — её заводит подготовка хода, и второй
    # `seed_client` упёрся бы в per-tenant unique по ИНН.
    trigger, deps, client_id, _ = await test_agent_run.a_finished_turn(
        domain, owner, database, agent_user
    )
    spawning = await CommandBus(database).execute(
        UpdateClientFields(client_id=ClientId(client_id), fields={"kpp": "770701001"}),
        human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE),
    )
    assert spawning.outcome == "ok"

    outcome = await run_agent_turn(
        dataclasses.replace(trigger, trigger_action_id=spawning.action_id), deps
    )
    assert outcome is Outcome.PROPOSED, f"ход не прошёл: {outcome}"

    runs = owner.execute(
        "select id, trigger_action_id from app.agent_run where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(runs) == 1, f"ходов {len(runs)}, а был один: {runs}"
    assert runs[0][1] == spawning.action_id, (
        f"ход не помнит породившего действия: в строке {runs[0][1]!r}, "
        f"а действие было {spawning.action_id}"
    )


async def test_a_turn_spawned_without_an_action_closes_exactly_the_same(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Провенанс не является условием хода.

    Половина, без которой предыдущий узел превращает необязательное поле в
    обязательное: событие чистого ingest'а действия не называет, и ход по нему
    обязан пройти ровно так же — с ``trigger_action_id is null`` и тем же
    исходом, а не «без хода».
    """
    trigger, deps, _client_id, _ = await test_agent_run.a_finished_turn(
        domain, owner, database, agent_user
    )
    assert trigger.trigger_action_id is None, "повод по умолчанию действия не называет"

    outcome = await run_agent_turn(trigger, deps)
    assert outcome is Outcome.PROPOSED, f"ход не прошёл: {outcome}"

    runs = owner.execute(
        "select id, outcome, trigger_action_id from app.agent_run where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert len(runs) == 1, runs
    assert runs[0][1] == "proposed", "ход закрылся иначе, чем ход с провенансом"
    assert runs[0][2] is None, f"ходу приписано действие {runs[0][2]!r}, которого не было"


async def test_the_causal_chain_from_a_human_action_to_the_agents_is_closed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Пара ``(action_log.run_id, agent_run.trigger_action_id)`` замкнута.

    Четвёртый критерий плана целиком, и проверяется он ОДНИМ запросом — тем
    самым, которым уровень отката 3 будет строить цепочку:

        действие агента → его ход → породившее ход действие человека

    До этого плана запрос был непредставим дважды: ``action_log.run_id`` не
    существовал, и ``agent_run.trigger_action_id`` не существовал. Узел
    краснеет, если разорвано ЛЮБОЕ из двух звеньев, и это не дублирование двух
    предыдущих узлов: те проверяют звенья порознь, этот — что они соединяются.

    **Строк агента у одного хода стало ДВЕ, и число изменилось по названной
    причине.** До волны 4 фазы 6 (план ``06-06``) у роли ``agent`` не было ни
    одной write-capability, поэтому доменная попытка отклонялась
    ``require_capability`` ДО открытия транзакции и строки журнала не оставляла
    вовсе — в цепочку попадал только канал вывода. Права выданы; теперь
    доменная попытка доходит до предиката shadow, который стоит ВНУТРИ
    транзакции, и оставляет честный след ``outcome='failed'``.

    Предмет узла от этого не изменился: цепочка обязана замыкаться у КАЖДОЙ
    строки агента, а не у одной. Поэтому счёт заменён на непустоту плюс
    поимённую сверку каждого звена — «ровно одна строка» было наблюдением о
    наборе прав, а не о провенансе, и первый же выданный агенту доступ сделал бы
    его неверным молча.
    """
    trigger, deps, client_id, _ = await test_agent_run.a_finished_turn(
        domain, owner, database, agent_user
    )
    spawning = await CommandBus(database).execute(
        UpdateClientFields(client_id=ClientId(client_id), fields={"kpp": "770701001"}),
        human_actor_with_caps(domain.admin.user_id, domain.tenant_id, CLIENT_UPDATE),
    )

    await run_agent_turn(dataclasses.replace(trigger, trigger_action_id=spawning.action_id), deps)

    chain = owner.execute(
        "select agent_action.id, run.id, human_action.id, human_action.actor_kind"
        "  from app.action_log as agent_action"
        "  join app.agent_run  as run"
        "    on run.tenant_id = agent_action.tenant_id and run.id = agent_action.run_id"
        "  join app.action_log as human_action"
        "    on human_action.tenant_id = run.tenant_id"
        "   and human_action.id = run.trigger_action_id"
        " where agent_action.tenant_id = %s and agent_action.actor_kind = 'agent'",
        (domain.tenant_id,),
    ).fetchall()

    assert chain, "цепочка «действие агента → ход → породившее действие» не собралась вовсе"
    runs = {row[1] for row in chain}
    assert len(runs) == 1, f"строки агента разошлись по разным ходам: {chain}"
    for agent_action_id, run_id, human_action_id, human_kind in chain:
        assert agent_action_id != human_action_id
        assert run_id is not None
        assert human_action_id == spawning.action_id, (
            f"звено «ход → породившее действие» разорвано у действия {agent_action_id}: "
            f"цепочка привела к {human_action_id}, а ход породило {spawning.action_id}"
        )
        assert human_kind == "human", "цепочка привела не к человеку, а к чему-то ещё"

    commands = {
        str(row[0])
        for row in owner.execute(
            "select command from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and run_id is not null",
            (domain.tenant_id,),
        )
    }
    assert commands == {"client.add_note", PROPOSE_NAME}, (
        f"строки агента у хода: {sorted(commands)}. Ожидаются две — доменная попытка "
        f"(отклонена shadow ВНУТРИ транзакции, значит след есть) и канал вывода"
    )
