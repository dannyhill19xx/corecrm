"""AUDIT-04/05: три уровня отката — три СЕЛЕКТОРА над одним механизмом.

Уровень 1 (действие) существует с фазы 1 и живёт в ``test_revert.py``. Здесь —
два новых предмета отката и ровно то, чем они отличаются друг от друга:

* **ход** (``run_scope``): «всё, что агент сделал за этот ход», и НИ ОДНОГО
  соседнего действия по той же карточке;
* **причинная цепочка** (``chain_scope``): «всё, что ПОРОЖДЕНО этим действием»,
  и это не то же самое, что «всё, что случилось после».

**Разница «после» и «из-за» — весь смысл файла, и она проверяется контрольным
действием.** В каждом узле цепочки есть действие, случившееся ПОЗЖЕ корня по
времени и по той же карточке, но корнем не порождённое. Узел, в котором такого
действия нет, зелен на селекторе ``id > root`` — то есть не проверяет ничего.

**Почему журнал строится напрямую через ``app.begin_action``, а не шиной.**
Предмет узлов — SQL селектора, а не путь записи: провенанс (``run_id`` в
журнале, ``trigger_action_id`` в ходе) доказан планом ``06-01`` настоящей шиной
и настоящей петлёй, и повторять это здесь значило бы проверять чужое свойство
третий раз. Зато прямая запись даёт то, чего шина сегодня дать не может: ход из
ДВУХ действий (единственная agent-команда сегодня одна) и цепочку глубиной 12.
Та же дисциплина, что у ``seed_client`` — «мимо шины, чтобы проверять правку, а
не создание».

**Читают селекторы под ролью приложения и под RLS**, а пишет журнал владелец:
скоуп обязан давать политика, а не ``where`` в коде (D-18).
"""

from __future__ import annotations

import dataclasses
import time
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import NOT_FOUND_DETAIL
from corecrm.app.bus import CommandBus, CommandOutcome, CommandRejected
from corecrm.app.commands.action_revert import RevertConflictDetected
from corecrm.app.commands.action_revert_chain import RevertChain
from corecrm.app.commands.action_revert_run import RUN_NOT_FOUND, RevertRun
from corecrm.app.commands.base import Command
from corecrm.app.commands.client_update_fields import UpdateClientFields
from corecrm.app.queries.revert_scope import _CHAIN_SCOPE_SQL, chain_scope, run_scope
from corecrm.domain.ids import ActionId, ClientId
from corecrm.settings import get_settings
from tests.integration import test_agent_policy, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько порождённых действий обязан вернуть селектор, не поперхнувшись.
#: Число из реестра угроз плана (``T-06-03-04``): рекурсивный CTE на бессрочном
#: журнале — это отказ в обслуживании, если он не ограничен ничем.
DEEP_CHAIN = 12

#: Потолок времени на глубокую цепочку. Не бюджет производительности, а
#: детектор бесконечности: узел с циклом обязан ОТВЕТИТЬ, а не висеть.
CHAIN_DEADLINE_SECONDS = 5.0

#: Предложение, которым запрос защищён от цикла на данных. Живёт здесь
#: строкой, потому что узел о независимости рубежей СНИМАЕТ его из боевого
#: запроса подстановкой — то есть текст обязан совпадать дословно.
CYCLE_CLAUSE = "cycle action_id set looped using path"

#: Сколько ждать зацикленный запрос, прежде чем назвать его зациклившимся.
CYCLE_PROBE_TIMEOUT = "4s"


# ---------------------------------------------------------------------------
# Инструменты: журнал строится руками, потому что предмет — селектор
# ---------------------------------------------------------------------------


def act(
    writer: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    command: str = "client.update_fields",
    actor_kind: str = "human",
    run_id: uuid.UUID | None = None,
) -> int:
    """Строка журнала так, как её пишет шина: через ``app.begin_action``.

    Пятый слот контекста (``app.run_id``) ставится ТЕМ ЖЕ ``set_config``, каким
    его ставит ``adapters/db/uow.py`` (план ``06-01``): пустая строка означает
    «хода нет», и ``nullif`` внутри функции превращает её в NULL.

    Соединение обязано быть НЕ autocommit: ``set_config(..., true)`` живёт до
    конца транзакции, а в autocommit транзакция кончается на том же запросе.
    """
    writer.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.run_id', %s, true)",
        (str(tenant_id), actor_kind, str(actor_id), "" if run_id is None else str(run_id)),
    )
    row = writer.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", "client", str(subject_id), "reversible", None),
    ).fetchone()
    assert row is not None
    action_id = int(row[0])
    writer.execute(
        "update app.action_log set outcome = 'ok', finished_at = now() where id = %s",
        (action_id,),
    )
    return action_id


def seed_run(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    *,
    trigger_action_id: int | None = None,
) -> uuid.UUID:
    """Строка хода агента с провенансом. Ход настоящий по форме, не по пути."""
    run_id = uuid.uuid4()
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, trigger_event_id, client_id, actor_id, outcome, trigger_action_id)"
        " values (%s, %s, %s, %s, %s, 'proposed', %s)",
        (run_id, tenant_id, uuid.uuid4(), client_id, actor_id, trigger_action_id),
    )
    return run_id


def undo(conn: psycopg.Connection[TupleRow], action_id: int, by_action_id: int) -> None:
    """Отметить действие откатанным — единственная разрешённая правка журнала."""
    conn.execute(
        "update app.action_log set undone_by = %s where id = %s", (by_action_id, action_id)
    )


async def selected(
    database: Database, domain: Contour, selector: Any, argument: Any
) -> list[ActionId]:
    """Прогнать селектор под ролью приложения и под RLS спрашивающего."""
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:update")
    async with database.unit_of_work(actor) as uow:
        return await selector(uow, argument)


# ---------------------------------------------------------------------------
# Уровень 2: ход — ровно свои действия и ни одного соседнего
# ---------------------------------------------------------------------------


async def test_the_run_selector_takes_its_own_actions_and_no_neighbour(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Два хода по ОДНОЙ карточке и правка человека между ними — три ответа.

    Карточка одна намеренно: два хода по разным карточкам разделились бы и без
    ``run_id``, по субъекту, и узел был бы зелёным на неработающем селекторе.

    Порядок — ``id desc``: более позднее откатывается раньше. Утверждается
    список, а не множество, потому что порядок здесь несущий.
    """
    client_id = seed_client(owner, domain)
    first = seed_run(owner, domain.tenant_id, agent_user, client_id)
    second = seed_run(owner, domain.tenant_id, agent_user, client_id)

    with psycopg.connect(migrated_db) as writer:
        early = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=first
        )
        late = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=first
        )
        human = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        other = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=second
        )
        writer.commit()

    assert await selected(database, domain, run_scope, first) == [late, early], (
        "селектор хода вернул не свои действия или не в том порядке"
    )
    assert await selected(database, domain, run_scope, second) == [other]

    both = set(await selected(database, domain, run_scope, first)) | set(
        await selected(database, domain, run_scope, second)
    )
    assert human not in both, (
        f"правка человека {human} попала в выборку хода: откат уровня 2 отменил бы "
        "чужую работу, потому что она случилась рядом по времени"
    )


async def test_the_run_selector_skips_what_is_already_undone(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Откатанное действие в предмет отката не входит.

    Иначе откат хода, у которого одно действие уже откатали поштучно, отказывал
    бы целиком — то есть первый же поштучный откат делал бы уровень 2
    недоступным навсегда.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)

    with psycopg.connect(migrated_db) as writer:
        first = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=run_id
        )
        second = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=run_id
        )
        reverting = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    assert await selected(database, domain, run_scope, run_id) == [second, first]

    undo(owner, first, reverting)
    assert await selected(database, domain, run_scope, run_id) == [second], (
        "уже откатанное действие осталось в предмете отката"
    )


async def test_a_run_of_another_tenant_is_not_visible_at_all(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Скоуп даёт политика, а не ``where`` в коде (D-18).

    Номер хода — uuid и снаружи не угадывается, но опираться на это нельзя:
    селектор не фильтрует по тенанту вовсе, и если бы RLS на ``app.action_log``
    не действовала, чужой ход возвращался бы целиком. Узел утверждает именно
    отсутствие строк, а не «мы передали правильный tenant_id».
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    with psycopg.connect(migrated_db) as writer:
        act(writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=run_id)
        writer.commit()

    stranger = Contour(tenant_id=uuid.uuid4(), admin=domain.admin, manager=domain.manager)
    assert await selected(database, stranger, run_scope, run_id) == [], (
        "ход чужого тенанта виден: селектор опирается не на политику"
    )


# ---------------------------------------------------------------------------
# Уровень 3: причинная цепочка — ПОРОЖДЁННОЕ, а не «всё, что после»
# ---------------------------------------------------------------------------


async def test_the_chain_finds_what_was_spawned_and_not_what_merely_followed(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Контрольное действие «после, но не из-за» в цепочку не попадает.

    Это несущая истина плана целиком. В журнале четыре действия позже корня:
    два порождены им через ход, одно — правка человека рядом по времени, одно —
    действие ЧУЖОГО хода, порождённого не корнем. Селектор обязан вернуть ровно
    первые два.
    """
    client_id = seed_client(owner, domain)

    with psycopg.connect(migrated_db) as writer:
        root = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    spawned = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    foreign = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=None)

    with psycopg.connect(migrated_db) as writer:
        caused_first = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=spawned
        )
        control = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        caused_second = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=spawned
        )
        unrelated = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=foreign
        )
        writer.commit()

    chain = await selected(database, domain, chain_scope, ActionId(root))

    assert chain == [caused_second, caused_first], f"цепочка собрана неверно: {chain}"
    assert control not in chain, (
        f"контрольное действие {control} попало в цепочку: селектор берёт «всё, что "
        "случилось после», а обязан брать «всё, что случилось из-за»"
    )
    assert unrelated not in chain, (
        f"действие чужого хода {unrelated} попало в цепочку: ход, не порождённый корнем, "
        "не является следствием корня"
    )
    assert root not in chain, "корень вернулся в собственную цепочку — вызывающий знает его сам"


async def test_the_chain_is_transitive_and_goes_deeper_than_one_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Цепочка идёт «действие → ход → действие → ход → …», а не на один шаг.

    Один уровень выражался бы обычным JOIN'ом и рекурсии не требовал: узел
    существует затем, чтобы отсутствие рекурсии краснело, а не выглядело
    упрощением.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        root = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    caused: list[int] = []
    parent = root
    for _ in range(DEEP_CHAIN):
        run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=parent)
        with psycopg.connect(migrated_db) as writer:
            parent = act(
                writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=run_id
            )
            writer.commit()
        caused.append(parent)

    started = time.monotonic()
    chain = await selected(database, domain, chain_scope, ActionId(root))
    elapsed = time.monotonic() - started

    assert chain == sorted(caused, reverse=True), f"глубокая цепочка собрана неверно: {chain}"
    assert elapsed < CHAIN_DEADLINE_SECONDS, (
        f"цепочка из {DEEP_CHAIN} действий считалась {elapsed:.1f} с — это отказ в обслуживании"
    )


async def test_a_cycle_in_the_data_answers_instead_of_looping(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """``CYCLE`` объявлен: цикл на данных даёт ответ, а не отказ базы.

    Цикл сегодня недостижим — глубина хода ограничена константой кода
    (``MAX_DEPTH``). Но журнал бессрочен, а константа правится: запрос,
    зацикливающийся на данных прошлого года после правки константы, — это отказ
    базы, а не строка в логе. Цена конструкции нулевая, поэтому узел проверяет
    её на подсаженном цикле.

    Форма цикла вынужденная: у действия ровно один родитель (ход, его
    породивший), поэтому замкнуть граф можно только через сам корень.

    Заодно это единственная достижимая проба на ``union``: каждое действие
    обязано встретиться в ответе ОДИН раз.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        root = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    first_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    with psycopg.connect(migrated_db) as writer:
        middle = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=first_run
        )
        writer.commit()

    second_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=middle)
    with psycopg.connect(migrated_db) as writer:
        tail = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=second_run
        )
        writer.commit()

    # Замыкание: ход, породивший `middle`, объявляется порождённым `tail`.
    owner.execute(
        "update app.agent_run set trigger_action_id = %s where id = %s", (tail, first_run)
    )

    started = time.monotonic()
    chain = await selected(database, domain, chain_scope, ActionId(middle))
    elapsed = time.monotonic() - started

    assert elapsed < CHAIN_DEADLINE_SECONDS, (
        f"запрос на цикле считался {elapsed:.1f} с — CYCLE не объявлен или не работает"
    )
    assert len(chain) == len(set(chain)), f"действие вернулось дважды: {chain}"
    assert set(chain) == {tail}, f"цикл вернул не то множество: {chain}"


async def test_an_action_that_spawned_nothing_has_an_empty_chain(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Пустая цепочка — законный ответ, а не признак поломки.

    Половина, без которой предыдущие узлы неотличимы от селектора «вернуть
    что-нибудь»: обычное действие человека не порождает ходов, и цепочка у него
    пуста. Именно этот ответ отличает обычный путь отката фазы 1 (без диалога)
    от нового.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        lonely = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        later = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    assert await selected(database, domain, chain_scope, ActionId(lonely)) == [], (
        f"у действия без следствий нашлась цепочка; действие {later} случилось позже, "
        "но не из-за него"
    )


async def test_an_already_undone_link_leaves_the_chain(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Откатанное звено уходит из предмета, а его потомки — остаются.

    Две половины одного условия, и вторая важнее первой. Условие
    ``undone_by is null`` стоит в ФИНАЛЬНОМ ``select``, а не в рекурсивной
    части: внутри рекурсии оно отрезало бы потомков откатанного звена, то есть
    меняло бы СОСТАВ цепочки, а не предмет отката, — и человек, откативший одно
    действие поштучно, потерял бы доступ к его следствиям навсегда.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        root = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    first_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    with psycopg.connect(migrated_db) as writer:
        middle = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=first_run
        )
        writer.commit()

    second_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=middle)
    with psycopg.connect(migrated_db) as writer:
        tail = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=second_run
        )
        reverting = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    assert await selected(database, domain, chain_scope, ActionId(root)) == [tail, middle]

    undo(owner, middle, reverting)
    chain = await selected(database, domain, chain_scope, ActionId(root))
    assert chain == [tail], (
        f"откатанное звено {middle} осталось в предмете либо унесло с собой потомка {tail}"
    )


async def test_the_two_barriers_against_a_cycle_are_independent(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Замер: ``union`` и ``CYCLE`` держат цикл ПООДИНОЧКЕ, а не вместе.

    Предыдущий узел доказывает, что боевая форма запроса на цикле отвечает. Он
    НЕ доказывает, что ``CYCLE`` при этом что-то делает: ``union`` завершает
    рекурсию дедупликацией сам, и предложение ``CYCLE`` могло бы быть
    украшением. Утверждение «два независимых рубежа» без этого узла неотличимо
    от «мы так думали» — ровно тот класс дефекта, которым фаза 5 поймала
    сторож ``canRevert``.

    Варианты СТРОЯТСЯ ИЗ БОЕВОГО ЗАПРОСА подстановкой, а не переписываются
    рядом: второй текст того же SQL разошёлся бы с первым молча, и узел стерёг
    бы свою копию.

    Замер (postgres 18.4, цикл из двух действий, ``statement_timeout = 4s``):

    ========  =======  ==========================================
    setop     CYCLE    исход
    ========  =======  ==========================================
    union      да      0.01 с, ответ
    union      нет     0.01 с, ответ
    union all  да      0.01 с, ответ
    union all  нет     **4.00 с, отмена по таймауту** — бесконечная рекурсия
    ========  =======  ==========================================

    Побочный вывод, поправляющий довод исследования: ``union all`` дублей НЕ
    даёт даже на цикле. У действия ровно один родитель (одно ``run_id``, одно
    ``trigger_action_id``), то есть граф — лес, и «действие, достижимое двумя
    путями», на этой схеме не существует. Довод за ``union`` остаётся, но он
    другой: второй независимый рубеж против отказа базы.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        root = act(writer, domain.tenant_id, domain.admin.user_id, client_id)
        writer.commit()

    first_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    with psycopg.connect(migrated_db) as writer:
        middle = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=first_run
        )
        writer.commit()

    second_run = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=middle)
    with psycopg.connect(migrated_db) as writer:
        tail = act(
            writer, domain.tenant_id, agent_user, client_id, actor_kind="agent", run_id=second_run
        )
        writer.commit()
    owner.execute(
        "update app.agent_run set trigger_action_id = %s where id = %s", (tail, first_run)
    )

    assert CYCLE_CLAUSE in _CHAIN_SCOPE_SQL, "предложение CYCLE исчезло из боевого запроса"
    assert "\n    union\n" in _CHAIN_SCOPE_SQL, "боевой запрос перестал дедуплицировать рекурсию"

    outcomes: dict[tuple[str, bool], str] = {}
    for setop in ("union", "union all"):
        for cycle in (True, False):
            query = _CHAIN_SCOPE_SQL.replace("\n    union\n", f"\n    {setop}\n")
            if not cycle:
                query = query.replace(CYCLE_CLAUSE, "")
            with psycopg.connect(migrated_db) as probe:
                # `set_config`, а не `SET`: утилитный оператор плейсхолдеров не
                # принимает, а склеивать SQL строкой в тестах запрещено узлом
                # `test_no_fixture_builds_ddl_by_gluing_strings`.
                probe.execute(
                    "select set_config('statement_timeout', %s, false)",
                    (CYCLE_PROBE_TIMEOUT,),
                )
                probe.execute(
                    "select set_config('app.tenant_id', %s, true)", (str(domain.tenant_id),)
                )
                try:
                    rows = probe.execute(query, {"root": middle}).fetchall()
                    outcomes[setop, cycle] = f"ответ {[int(row[0]) for row in rows]}"
                except psycopg.errors.QueryCanceled:
                    outcomes[setop, cycle] = "бесконечная рекурсия"

    assert outcomes["union", True] == f"ответ {[tail]}", outcomes
    assert outcomes["union", False] == f"ответ {[tail]}", (
        f"union перестал держать цикл сам: {outcomes}"
    )
    assert outcomes["union all", True] == f"ответ {[tail]}", (
        f"CYCLE перестал держать цикл сам: {outcomes}"
    )
    assert outcomes["union all", False] == "бесконечная рекурсия", (
        f"снятие ОБОИХ рубежей обязано зациклить запрос, иначе рубежей нет вовсе: {outcomes}"
    )


# ---------------------------------------------------------------------------
# Задача 2: две команды отката, каждая — ОДНА транзакция и ОДНА строка ленты
# ---------------------------------------------------------------------------


@pytest.fixture
def the_agent_may_write(
    domain: Contour, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """ОБА рубежа записи агента сняты — иначе откатывать будет нечего.

    Нужна затем, что ход агента в этих узлах ПИШЕТ в домен: ``client.update_fields``
    — agent-поверхностная команда, и до самой записи узел не дойдёт.

    **Фикстура называлась ``shadow_off`` и обещала, что волна 3 снимет один
    рубеж. Обещание оказалось неполным, и это замер, а не придирка.** План
    ``06-05`` поставил в шину ТРЕТИЙ предикат — политику тенанта, — и снятие
    ``CORECRM_AGENT_SHADOW`` перестало быть достаточным условием записи: без
    ревизии политики те же узлы получают ``PolicyDenied``. Именно это свойство
    волна 3 и строила («снятие shadow само по себе прав не выдаёт»), поэтому
    правка здесь — не обход рубежа, а признание того, что рубежей стало два.
    Имя фикстуры названо по СЛЕДСТВИЮ («агент вправе писать»), а не по одному из
    условий: волна 4 добавит третье условие — права роли, — и имя переживёт её.

    Оба условия снимаются ровно теми способами, какими их снимет поставка:
    конфигурацией контура и строкой в ``app.agent_policy``. Ни предикат, ни
    вердикт не подменяются.
    """
    monkeypatch.setenv(test_agent_shadow.SHADOW_ENV, "0")
    get_settings.cache_clear()
    test_agent_policy.put_revision(
        migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto"
    )
    yield
    get_settings.cache_clear()


async def agent_edit(
    database: Database,
    domain: Contour,
    agent_user: uuid.UUID,
    run_id: uuid.UUID,
    client_id: uuid.UUID,
    **fields: str,
) -> int:
    """Правка карточки ВНУТРИ хода агента — через настоящую шину."""
    actor = dataclasses.replace(
        test_agent_shadow.agent_actor_with_caps(agent_user, domain.tenant_id, "client:update"),
        run_id=run_id,
    )
    outcome = await CommandBus(database).execute(
        UpdateClientFields(client_id=ClientId(client_id), fields=dict(fields)),
        actor,
        idempotency_key=str(uuid.uuid4()),
    )
    assert outcome.outcome == "ok", f"ход не записал правку: {outcome}"
    return outcome.action_id


async def human_edit(
    database: Database, domain: Contour, client_id: uuid.UUID, **fields: str
) -> int:
    """Правка карточки человеком — вне всякого хода."""
    outcome = await CommandBus(database).execute(
        UpdateClientFields(client_id=ClientId(client_id), fields=dict(fields)),
        human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:update"),
    )
    assert outcome.outcome == "ok", f"правка человека не прошла: {outcome}"
    return outcome.action_id


async def revert(database: Database, domain: Contour, command: Command) -> CommandOutcome:
    """Нажать «Откатить» человеком, у которого есть ОБЕ половины права."""
    actor = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, "action:revert", "client:update"
    )
    return await CommandBus(database).execute(command, actor, idempotency_key=str(uuid.uuid4()))


def card(
    conn: psycopg.Connection[TupleRow], client_id: uuid.UUID, *columns: str
) -> tuple[Any, ...]:
    """Значения колонок карточки. Смотрит владелец — как во всей полосе отката."""
    listed = ", ".join(columns)
    row = conn.execute(f"select {listed} from public.client where id = %s", (client_id,)).fetchone()
    assert row is not None, "карточка исчезла"
    return tuple(row)


def feed_rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[int]:
    """Номера действий, оставивших строку ленты. Одна команда — одна строка."""
    return [
        int(row[0])
        for row in conn.execute(
            "select action_id from public.history_event where tenant_id = %s order by action_id",
            (tenant_id,),
        )
        if row[0] is not None
    ]


def seed_second_card(
    conn: psycopg.Connection[TupleRow], contour: Contour, inn: str, name: str
) -> uuid.UUID:
    """Вторая карточка того же тенанта. ИНН свой: уникальность per-tenant."""
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, inn, contour.admin.user_id),
    )
    return client_id


async def test_reverting_a_run_undoes_its_actions_and_leaves_the_neighbour_alone(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Уровень 2 работает на настоящих доменных правках, а не на журнале.

    Ход правит ДВА поля двумя действиями; между ними человек правит третье.
    Откат хода обязан вернуть два и не тронуть третье — иначе «откатить ход»
    означало бы «откатить всё, что случилось за это время».
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    before = card(owner, client_id, "short_name", "kpp")

    await agent_edit(database, domain, agent_user, run_id, client_id, short_name="Северный")
    await human_edit(database, domain, client_id, legal_address="Москва, Тверская, 1")
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")

    outcome = await revert(
        database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id))
    )
    assert outcome.outcome == "ok", outcome

    after = card(owner, client_id, "short_name", "kpp", "legal_address")
    assert (after[0], after[1]) == before, "правки хода не вернулись"
    assert after[2] == "Москва, Тверская, 1", (
        "откат хода унёс правку человека — предмет отката определён временем, а не ходом"
    )


async def test_a_run_of_another_card_is_refused_instead_of_widening_the_subject(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """T-06-03-03: чужой субъект в команде — отказ, а не тихое расширение предмета.

    Каллер называет карточку сам (субъект в контракте команды статичен), и без
    сверки с журналом он мог бы откатить ход по ОДНОЙ карточке, назвав в команде
    ДРУГУЮ, — то есть поставить строку отката не в ту ленту и обойти видимость.
    """
    first = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, first)
    await agent_edit(database, domain, agent_user, run_id, first, short_name="Северный")

    second = seed_second_card(owner, domain, "7736050003", "Второй")

    with pytest.raises(CommandRejected) as refused:
        await revert(database, domain, RevertRun(run_id=run_id, client_id=ClientId(second)))

    # Текст утверждается, а не только факт отказа. Без сверки `client_id` с
    # журналом хода отказ всё равно случился бы — его дала бы механика фазы 1 на
    # первом же члене, — но ДРУГИМ текстом («такого действия нет»), и два разных
    # текста на два разных случая и есть оракул. Установлено пробой срывом:
    # узел, утверждавший только `pytest.raises`, на снятой сверке не покраснел.
    assert str(refused.value) == RUN_NOT_FOUND, (
        f"чужая карточка отвечает {str(refused.value)!r}, а несуществующий ход — "
        f"{RUN_NOT_FOUND!r}: два текста различают два случая"
    )
    assert card(owner, first, "short_name") == ("Северный",), "отказ всё-таки применил откат"


async def test_an_empty_scope_is_refused_loudly(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Пустое множество — отказ, а не молчаливый успех.

    Тихий «успех» на пустом предмете даёт строку журнала «ход откатан», за
    которой ничего не стоит: человек считает работу сделанной, а она не
    делалась.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)

    with pytest.raises(CommandRejected):
        await revert(database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id)))


async def test_two_actions_of_one_set_are_not_conflicts_with_each_other(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Член предмета отката не является чужой правкой поверх.

    Ход, дважды тронувший ОДНО поле, — обычный случай. Для механики фазы 1
    второе действие стоит «поверх» первого и даёт ``RevertConflictDetected``:
    она рассуждает про откат ОДНОГО действия. Откат хода откатывает оба,
    поэтому конфликт между своими членами конфликтом не является, а требовать
    подтверждения на него значило бы превращать гейт в rubber-stamping ровно
    там, где подтверждать нечего.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    before = card(owner, client_id, "kpp")

    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="502401001")

    outcome = await revert(
        database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id))
    )
    assert outcome.outcome == "ok", outcome
    assert card(owner, client_id, "kpp") == before, "откат хода не вернул поле к исходному"


async def test_a_hand_from_outside_the_set_still_raises_the_phase_one_dialog(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Чужая правка поверх — по-прежнему диалог D-13, а не тихое затирание.

    Половина, без которой предыдущий узел означал бы «конфликты выключены для
    уровня 2». Отличие ровно одно: чужой считается правка ВНЕ предмета отката.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)

    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    await human_edit(database, domain, client_id, kpp="502401001")

    with pytest.raises(RevertConflictDetected) as raised:
        await revert(database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id)))
    assert raised.value.conflicts, "409 без перечня — Экран 5 нечем нарисовать"
    assert card(owner, client_id, "kpp") == ("502401001",), "конфликт всё-таки применил откат"

    forced = await revert(
        database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id), force=True)
    )
    assert forced.outcome == "ok", forced
    assert card(owner, client_id, "kpp") == (None,), "подтверждённый откат не применился"


async def test_the_chain_is_reverted_by_one_command_and_leaves_one_feed_row(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Уровень 3: корень и всё порождённое — одной командой и одним действием.

    Решение координатора дословно: цепочка откатывается ОДНОЙ командой с ОДНИМ
    ``action_id``, потому что частично откатанная цепочка оставляет состояние,
    которого никогда не было. Лента получает одну строку, а не N.
    """
    client_id = seed_client(owner, domain)
    before = card(owner, client_id, "short_name", "kpp", "legal_address")

    root = await human_edit(database, domain, client_id, short_name="Северный")
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    await agent_edit(database, domain, agent_user, run_id, client_id, legal_address="Москва")

    seen = set(feed_rows(owner, domain.tenant_id))
    outcome = await revert(
        database, domain, RevertChain(action_id=ActionId(root), client_id=ClientId(client_id))
    )
    assert outcome.outcome == "ok", outcome

    assert card(owner, client_id, "short_name", "kpp", "legal_address") == before, (
        "цепочка откатана не целиком"
    )
    fresh = [action_id for action_id in feed_rows(owner, domain.tenant_id) if action_id not in seen]
    assert fresh == [outcome.action_id], (
        f"откат цепочки оставил в ленте {fresh} вместо одной строки {outcome.action_id}"
    )


async def test_a_failure_in_the_middle_leaves_nothing_reverted(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Отказ на последнем члене не оставляет откатанными предыдущие.

    Единственная истина, ради которой цепочка стала ОДНОЙ командой. Отказ
    подсаживается там, где он и случился бы в бою: прежнее значение ИНН больше
    не проходит по уникальности — доменный инвариант, а не подменённая функция.
    Корень откатывается ПОСЛЕДНИМ (порядок ``id desc``), поэтому к моменту
    отказа два действия хода уже откачены в этой же транзакции.
    """
    client_id = seed_client(owner, domain)
    root = await human_edit(database, domain, client_id, inn="7707654321")
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    await agent_edit(database, domain, agent_user, run_id, client_id, legal_address="Москва")

    # Прежний ИНН корня занимает другая карточка ⇒ откат корня упадёт.
    seed_second_card(owner, domain, "7707083893", "Занявший")

    with pytest.raises(CommandRejected):
        await revert(
            database, domain, RevertChain(action_id=ActionId(root), client_id=ClientId(client_id))
        )

    assert card(owner, client_id, "kpp", "legal_address") == ("770701001", "Москва"), (
        "часть цепочки осталась откатанной — состояние, которого никогда не было"
    )


async def test_a_failed_attempt_of_the_same_run_does_not_block_the_revert(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Неудачная попытка агента несёт номер хода — и предметом отката не является.

    Найдено пробой срывом на атомарность, а не рассуждением.
    ``CommandBus._record_failure`` пишет неудачу ОТДЕЛЬНОЙ транзакцией, открытой
    тем же актором, то есть с тем же GUC ``app.run_id``: строка ``failed`` лежит
    в ходе наравне с удачными. Изменений за ней нет — её транзакция откатилась,
    — а ``revert_action`` отвечает на неё ``NOT_REVERSIBLE``. Без условия
    ``outcome = 'ok'`` ход, в котором хоть одна попытка не удалась, стал бы
    неоткатываемым НАВСЕГДА, причём тем громче, чем хуже шёл ход.

    Узел утверждает ОБЕ половины: строка неудачи в ходе есть (иначе он зелен на
    пустом множестве) и откат хода при этом проходит.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    before = card(owner, client_id, "kpp")

    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")

    # Неудача НАСТОЯЩАЯ: КПП неверной формы отвергает доменный инвариант.
    failing = dataclasses.replace(
        test_agent_shadow.agent_actor_with_caps(agent_user, domain.tenant_id, "client:update"),
        run_id=run_id,
    )
    with pytest.raises(Exception):  # noqa: B017 - предмет узла не тип отказа
        await CommandBus(database).execute(
            UpdateClientFields(client_id=ClientId(client_id), fields={"kpp": "не-кпп"}),
            failing,
            idempotency_key=str(uuid.uuid4()),
        )

    outcomes = [
        str(row[0])
        for row in owner.execute(
            "select outcome from app.action_log where run_id = %s order by id", (run_id,)
        )
    ]
    assert outcomes == ["ok", "failed"], f"в ходе нет строки неудачи — проверять нечего: {outcomes}"

    reverted = await revert(
        database, domain, RevertRun(run_id=run_id, client_id=ClientId(client_id))
    )
    assert reverted.outcome == "ok", reverted
    assert card(owner, client_id, "kpp") == before


async def test_a_chain_that_reaches_another_card_reverts_nothing_at_all(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """Цепочка, дотянувшаяся до чужой карточки, отказывает ЦЕЛИКОМ.

    Ход агента адресуется карточкой, но команды внутри него называют субъект
    сами — значит порождённое действие технически может лечь на другую карточку.
    Откат цепочки такой предмет расширить не вправе: строка отката встаёт в ленту
    ОДНОЙ карточки, названной в команде, и молчаливая правка второй прошла бы
    мимо и ленты, и видимости (``T-06-03-03``).

    **Это же единственная в полосе проба атомарности на ПРИКЛАДНОМ отказе.**
    Отказ по доменному инварианту (занятый ИНН) обрывает транзакцию силами самой
    базы: ``InFailedSqlTransaction`` не оставит частичного состояния, даже если
    цикл ошибку проглотит, — то есть таким узлом атомарность цикла НЕ
    проверяется. Здесь же отказ прикладной (``SubjectNotFound`` до всякого SQL),
    транзакция после него исправна, и частично откатанное состояние физически
    возможно: его не даёт ровно то, что исключение уходит наружу.
    """
    home = seed_client(owner, domain)
    away = seed_second_card(owner, domain, "7736050003", "Чужая")

    root = await human_edit(database, domain, home, short_name="Северный")
    run_id = seed_run(owner, domain.tenant_id, agent_user, home, trigger_action_id=root)
    # Раньше по номеру — чужая карточка; позже — своя. Порядок применения
    # обратный (`id desc`), поэтому своя откатится ПЕРВОЙ, а отказ придёт после.
    await agent_edit(database, domain, agent_user, run_id, away, kpp="770701001")
    await agent_edit(database, domain, agent_user, run_id, home, legal_address="Москва")

    with pytest.raises(CommandRejected):
        await revert(
            database, domain, RevertChain(action_id=ActionId(root), client_id=ClientId(home))
        )

    assert card(owner, home, "short_name", "legal_address") == ("Северный", "Москва"), (
        "часть цепочки откатилась и осталась в базе — атомарности нет"
    )
    assert card(owner, away, "kpp") == ("770701001",), "чужая карточка тронута"


async def test_an_invisible_run_is_refused_exactly_like_a_missing_one(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    the_agent_may_write: None,
) -> None:
    """T-06-03-02: невидимый ход и несуществующий отвечают ОДНИМ текстом.

    Половина, которую НЕ держит механика фазы 1, и это установлено пробой
    срывом, а не рассуждением: сверка ``client_id`` с журналом хода, снятая из
    обработчика, не покраснила узел про чужую карточку — там же отказывает
    ``revert_action`` для каждого члена. А вот эту половину она не держит:
    у ХОДА БЕЗ ДЕЙСТВИЙ членов нет вовсе, поэтому до проверок фазы 1 дело не
    доходит, и ответы «хода нет» и «ход есть, но он не твой» разошлись бы —
    то есть перебор номеров стал бы оракулом существования.

    Спрашивает руководитель, который карточку не видит: ``seed_client`` ставит
    ответственным администратора, а RESTRICTIVE-политика ``visibility``
    ревизии ``0005`` отсекает чужое поддерево.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")

    stranger = human_actor_with_caps(
        domain.manager.user_id, domain.tenant_id, "action:revert", "client:update"
    )
    bus = CommandBus(database)

    with pytest.raises(CommandRejected) as invisible:
        await bus.execute(
            RevertRun(run_id=run_id, client_id=ClientId(client_id)),
            stranger,
            idempotency_key=str(uuid.uuid4()),
        )
    with pytest.raises(CommandRejected) as missing:
        await bus.execute(
            RevertRun(run_id=uuid.uuid4(), client_id=ClientId(client_id)),
            stranger,
            idempotency_key=str(uuid.uuid4()),
        )

    assert str(invisible.value) == str(missing.value) == RUN_NOT_FOUND, (
        f"невидимый ход отвечает {str(invisible.value)!r}, несуществующий — "
        f"{str(missing.value)!r}: перебор номеров стал оракулом существования"
    )


# ---------------------------------------------------------------------------
# Задача 3: сухой прогон — что откатится и что ОСТАНЕТСЯ
# ---------------------------------------------------------------------------


async def preview_action(http: AsyncClient, action_id: int) -> Any:
    return await http.post(
        f"/api/actions/{action_id}/revert/preview", headers={"Origin": test_auth.ORIGIN}
    )


async def preview_run(http: AsyncClient, run_id: uuid.UUID) -> Any:
    return await http.post(
        f"/api/agent/runs/{run_id}/revert/preview", headers={"Origin": test_auth.ORIGIN}
    )


def journal_size(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[int, int]:
    """Сколько строк в журнале и в ленте. Сухой прогон обязан не менять ни одну."""
    actions = conn.execute(
        "select count(*) from app.action_log where tenant_id = %s", (tenant_id,)
    ).fetchone()
    feed = conn.execute(
        "select count(*) from public.history_event where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert actions is not None and feed is not None
    return int(actions[0]), int(feed[0])


async def test_the_preview_of_an_action_lists_it_and_its_consequences(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """``will_revert`` — само действие плюс порождённое, в порядке применения.

    Список не пуст никогда: как минимум сам корень. Это и есть та половина
    контракта, по которой интерфейс решает, показывать ли диалог вовсе: одна
    строка — предмет виден в ленте целиком, и диалога нет (UI-SPEC P6-06).
    """
    client_id = seed_client(owner, domain)
    root = await human_edit(database, domain, client_id, short_name="Северный")
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    first = await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    second = await agent_edit(database, domain, agent_user, run_id, client_id, ogrn="1027700132195")

    await login(client, domain.admin)
    answer = await preview_action(client, root)
    assert answer.status_code == 200, answer.text
    body = answer.json()

    assert [item["command"] for item in body["will_revert"]] == [
        "client.update_fields",
        "client.update_fields",
        "client.update_fields",
    ], body
    assert {item["subject_label"] for item in body["will_revert"]} == {"Северный"}, body
    assert all(item["occurred_at"] for item in body["will_revert"]), body
    assert len(body["will_revert"]) == 3, (
        f"в предмет попало {len(body['will_revert'])} действий, а их корень {root} "
        f"плюс порождённые {first} и {second}"
    )
    assert body["will_remain"] == [], body


async def test_the_preview_names_what_will_remain_and_who_did_it(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """``will_remain`` — правки по ТЕМ ЖЕ записям, не входящие в предмет отката.

    Проверяются обе стороны различия: правка человека поверх в список попадает,
    а второе действие ТОГО ЖЕ предмета — нет. Без второй половины список
    показывал бы человеку «останется» то, что на самом деле откатится, — то есть
    диалог врал бы ровно в том поле, ради которого он существует.
    """
    client_id = seed_client(owner, domain)
    root = await human_edit(database, domain, client_id, kpp="770701001")
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="502401001")
    await human_edit(database, domain, client_id, kpp="503001001")

    await login(client, domain.admin)
    body = (await preview_action(client, root)).json()

    assert len(body["will_revert"]) == 2, body
    assert len(body["will_remain"]) == 1, (
        f"«останется» должно назвать ровно правку человека поверх: {body['will_remain']}"
    )
    remaining = body["will_remain"][0]
    assert remaining["command"] == "client.update_fields"
    assert remaining["subject_label"] == "Северный Стандарт"
    assert remaining["actor_name"] == f"Человек {domain.admin.role_code}"
    assert remaining["occurred_at"] is not None


async def test_an_empty_preview_remainder_is_a_list_and_not_a_missing_key(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Пустой ``will_remain`` — ответ, а не пропуск.

    Интерфейс рисует по этому различию РАЗНЫЕ вещи: пустой список означает
    «после этого по этим записям ничего не менялось» и показывается строкой;
    отсутствие ключа означало бы «мы не проверяли». Узел утверждает наличие
    ключа отдельно от его значения — иначе ``body.get("will_remain", [])`` в
    клиенте склеил бы два разных ответа в один.
    """
    client_id = seed_client(owner, domain)
    lonely = await human_edit(database, domain, client_id, short_name="Северный")

    await login(client, domain.admin)
    body = (await preview_action(client, lonely)).json()

    assert "will_remain" in body, body
    assert body["will_remain"] == [], body
    assert len(body["will_revert"]) == 1, body


async def test_the_preview_of_an_invisible_action_answers_like_a_missing_one(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """T-06-03-02: сухой прогон не является оракулом существования.

    Спрашивает руководитель, который карточку не видит: ``seed_client`` ставит
    ответственным администратора. Ответ на настоящее действие обязан совпасть с
    ответом на выдуманный номер — и кодом, и телом.
    """
    client_id = seed_client(owner, domain)
    real = await human_edit(database, domain, client_id, short_name="Северный")

    await login(client, domain.manager)
    invisible = await preview_action(client, real)
    missing = await preview_action(client, real + 100_000)

    assert invisible.status_code == missing.status_code == 404, (
        f"невидимое действие ответило {invisible.status_code}, "
        f"несуществующее — {missing.status_code}"
    )
    assert invisible.json() == missing.json() == {"detail": NOT_FOUND_DETAIL}


async def test_the_preview_of_a_run_lists_the_actions_of_that_run(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Уровень 2 в сухом прогоне: только действия хода, соседние — в «останется».

    Правка человека между двумя действиями хода — это ровно та строка, ради
    которой диалог существует: человек обязан видеть, что она уцелеет.
    """
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")
    await human_edit(database, domain, client_id, kpp="502401001")

    await login(client, domain.admin)
    answer = await preview_run(client, run_id)
    assert answer.status_code == 200, answer.text
    body = answer.json()

    assert len(body["will_revert"]) == 1, body
    assert body["will_revert"][0]["subject_label"] == "Северный Стандарт"
    assert len(body["will_remain"]) == 1, body
    assert body["will_remain"][0]["actor_name"] == f"Человек {domain.admin.role_code}"


async def test_the_preview_of_an_invisible_run_answers_like_a_missing_one(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Та же граница на уровне хода: невидимое неотличимо от несуществующего."""
    client_id = seed_client(owner, domain)
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")

    await login(client, domain.manager)
    invisible = await preview_run(client, run_id)
    missing = await preview_run(client, uuid.uuid4())

    assert invisible.status_code == missing.status_code == 404
    assert invisible.json() == missing.json() == {"detail": NOT_FOUND_DETAIL}


async def test_the_preview_writes_nothing_at_all(
    the_agent_may_write: None,
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Просмотр — не действие: ни строки журнала, ни строки ленты.

    Утверждение из докстроки ручки, проверенное узлом. Строка «человек
    посмотрел» кажется безобидной ровно до того момента, когда просмотр сам
    окажется в аудите и сам потребует отката, — а заводят её обычно «для
    симметрии» с откатом, то есть без отдельного решения.
    """
    client_id = seed_client(owner, domain)
    root = await human_edit(database, domain, client_id, short_name="Северный")
    run_id = seed_run(owner, domain.tenant_id, agent_user, client_id, trigger_action_id=root)
    await agent_edit(database, domain, agent_user, run_id, client_id, kpp="770701001")

    before = journal_size(owner, domain.tenant_id)
    await login(client, domain.admin)
    assert (await preview_action(client, root)).status_code == 200
    assert (await preview_run(client, run_id)).status_code == 200

    assert journal_size(owner, domain.tenant_id) == before, (
        f"сухой прогон изменил счётчики журнала и ленты: было {before}, "
        f"стало {journal_size(owner, domain.tenant_id)}"
    )
