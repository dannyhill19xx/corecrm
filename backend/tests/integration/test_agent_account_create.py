"""TENANT-05, D-11-14: служебную учётку агента заводит КОМАНДА, она одна и ею не входят.

План ``11-22``, решение владельца от 2026-11-04 по ``D-11-14``. До плана учётку с
ролью ``agent`` клал ТОЛЬКО загрузчик сида вставкой владельца — мимо шины и
аудита, — и контур, заведённый ``tenant create``, оставался для агента мёртвым:
процесс агента ищет учётку по роли (``cli._agent_actor_required``) и без неё ход
не начинает. Предметов четыре, и ни один не выводится из другого.

1. **Объявление.** Решения ``Meta`` — каждое своим отказом; поле одно; права
   ``user:create`` у агента нет.
2. **Учётка.** Роль ``agent``, хеша нет, неактивна, почта и имя выведены, а не
   приняты; процесс агента находит её СВОИМ продуктовым поиском.
3. **Единственность — по РОЛИ, а не по почте.** Вторая команда на контуре с
   учёткой команды и команда на контуре, где учётку положил сид с ДРУГОЙ почтой,
   — оба отказ ``AGENT_ACCOUNT_EXISTS``. Второй узел существует ровно затем, чтобы
   единственность не держалась случайным совпадением почты: снятая проверка роли
   краснит их РАЗНЫМ текстом (проба (б) плана).
4. **Входа нет.** Продуктовый ``POST /api/auth/login`` отвечает 401, а
   ``user.create`` агентскую роль по-прежнему не принимает (``T-11-07-03``).

**Под какой ролью идут узлы.** Команда исполняется шиной на ``Database``
ПРИКЛАДНОЙ ролью — тем путём, каким её позовут поверхность ``api`` и проход
онбординга. Владелец кластера только СЧИТАЕТ и кладёт учётку «сида» узла 5.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.api import auth as auth_api
from corecrm.app.bus import CommandOutcome
from corecrm.app.commands import Reversibility, load_all
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.agent_account_create import (
    AGENT_ACCOUNT_EXISTS,
    AGENT_DISPLAY_NAME,
    CreateAgentAccount,
)
from corecrm.app.commands.user_create import ROLE_NOT_FOUND, ROLE_NOT_HUMAN, CreateUser
from corecrm.app.defaults import capabilities_of
from corecrm.app.failures import AgentAccountMissing
from corecrm.domain.access import Role, capability
from tests.integration import test_auth, test_user_create
from tests.integration.test_agent_identity import _agent_account

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
neighbour = test_auth.neighbour
owner = test_user_create.owner
database = test_user_create.database
bare_contour = test_user_create.bare_contour

_admin_of = test_user_create._admin_of
_attempt = test_user_create._attempt

pytestmark = [pytest.mark.db]

COMMAND_NAME: Final = "agent.account_create"

#: Пароль попытки входа учёткой агента. Любой — подойти ему не к чему; ЛАТИНИЦЕЙ и
#: уникальный в дереве, потому что проба (в) плана кладёт учётке хеш ИМЕННО его, и
#: узел входа обязан тогда покраснеть 204, а не промолчать.
ANY_PASSWORD: Final = "Pass-phrase-of-11-22-5d0e7b21"

#: Учётки с ролью агента в контуре — по РОЛИ, тем же соединением владельца, которым
#: узлы считают; порядок — тот же, каким берёт процесс агента.
_AGENTS_SQL: Final[LiteralString] = (
    "select u.id, u.email, u.display_name, u.password_hash, u.is_active"
    "  from app.app_user u"
    "  join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = 'agent'"
    " order by u.created_at, u.id"
)


# ---------------------------------------------------------------------------
# 1. Объявление
# ---------------------------------------------------------------------------


def test_agent_account_create_is_registered_with_its_decisions() -> None:
    """``agent.account_create`` есть в реестре, и решения ``Meta`` — ровно те, что записаны.

    Каждое решение сверяется отдельно и называется в отказе. **Компенсации нет —
    и это утверждается**: обратное к заведению учётки — деактивация, а команды
    деактивации в продукте нет (``D-11-13``, перенос в v1.x).
    """
    registry = load_all()
    assert COMMAND_NAME in registry, (
        f"команды {COMMAND_NAME} нет в реестре: служебную учётку агента кладёт только "
        "загрузчик сида вставкой владельца, и контур `tenant create` для агента мёртв (D-11-14)"
    )
    command = registry[COMMAND_NAME]
    meta = command.Meta
    assert meta.surfaces == frozenset({"api"}), (
        f"поверхности {sorted(meta.surfaces)}: агент акторов не заводит — «заведи себе "
        "вторую учётку» было бы путём обхода валидации промпт-инжекшном"
    )
    assert meta.capability == "user:create", (
        f"право {meta.capability}: держатель права заводить строки app.app_user один — admin"
    )
    assert meta.authorize is None, "у заведения учётки нет ответственного — хука быть не должно"
    assert meta.reversibility is Reversibility.COMPENSATABLE, (
        f"обратимость {meta.reversibility}: обратный дифф — DELETE актора журнала, "
        "снимается он деактивацией; необратимая команда в продукте ровно одна"
    )
    assert (meta.subject.kind, meta.subject.field) == ("user", "user_id"), meta.subject
    assert meta.idempotency == "required", "повтор доставки — норма: ключ обязателен"
    assert set(command.model_fields) == {"user_id"}, (
        f"поля {sorted(command.model_fields)}: почта и имя учётки ВЫВОДЯТСЯ, а не принимаются"
    )
    assert COMMAND_NAME not in compensations(), (
        "у agent.account_create появился хук компенсации: значит, приехала деактивация — "
        "переверните этот узел и закройте D-11-13"
    )
    assert capability("user:create") not in capabilities_of(Role.AGENT), (
        "право user:create выдано агенту: поверхность команды — лишь вторая половина рубежа"
    )


# ---------------------------------------------------------------------------
# Приборы живых узлов
# ---------------------------------------------------------------------------


def _agents_of(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[object, ...]]:
    return [tuple(row) for row in owner.execute(_AGENTS_SQL, (tenant_id,)).fetchall()]


def _slug_of(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> str:
    row = owner.execute("select slug from app.tenant where id = %s", (tenant_id,)).fetchone()
    assert row is not None, f"строки реестра {tenant_id} нет"
    return str(row[0])


async def _lay(
    database: Database, contour: Contour, *, user_id: uuid.UUID | None = None, key: str = ""
) -> tuple[CreateAgentAccount, CommandOutcome | Exception]:
    """Доставить команду администратором контура; исход — значение (форма ``11-06``)."""
    command = CreateAgentAccount(user_id=uuid.uuid4() if user_id is None else user_id)
    outcome = await _attempt(
        database,
        _admin_of(contour.tenant_id, contour.admin.user_id),
        command,
        key=key or f"agent-account-{command.user_id}",
    )
    return command, outcome


# ---------------------------------------------------------------------------
# 2. Учётка
# ---------------------------------------------------------------------------


async def test_the_account_is_an_agent_without_a_password_and_inactive(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Роль ``agent``, хеша нет, неактивна; почта — ``agent@{слаг}.invalid``; имя — как у сида.

    Правило почты записано здесь ЛИТЕРАЛОМ, а не вызовом продуктовой функции:
    функция, поменявшая домен на настоящий, сделала бы учётку адресатом, и
    сверка с ней самой этого бы не заметила. Имя сверяется с учёткой агента,
    которую строит ``seed.generator.build()``, — одно значение в двух местах.
    Образ вставки в ``audit.change_log`` принадлежит ЭТОМУ действию: учётка легла
    шиной, а не вставкой владельца.
    """
    command, outcome = await _lay(database, contour)
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", repr(outcome)

    slug = _slug_of(owner, contour.tenant_id)
    assert _agents_of(owner, contour.tenant_id) == [
        (command.user_id, f"agent@{slug}.invalid", AGENT_DISPLAY_NAME, None, False)
    ]
    assert AGENT_DISPLAY_NAME == _agent_account().display_name, (
        "имя служебной учётки команды разошлось с именем учётки агента сида"
    )
    images = owner.execute(
        "select op, action_id from audit.change_log where table_name = 'app.app_user'"
        " and row_id = %s",
        (command.user_id,),
    ).fetchall()
    assert [tuple(row) for row in images] == [("I", outcome.action_id)], images


async def test_the_agent_process_finds_the_account_by_its_own_lookup(
    database: Database, contour: Contour
) -> None:
    """``cli._agent_actor_required`` возвращает учётку команды — до неё поднимал отказ.

    Первая половина — непустота пробы: без неё узел был бы зелен и у контура, где
    учётку агента положил кто-то ещё, а команда не положила ничего.
    """
    with pytest.raises(AgentAccountMissing):
        await cli._agent_actor_required(database, contour.tenant_id)

    command, outcome = await _lay(database, contour)
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", repr(outcome)

    assert await cli._agent_actor_required(database, contour.tenant_id) == command.user_id


# ---------------------------------------------------------------------------
# 3. Единственность — по роли, а не по почте
# ---------------------------------------------------------------------------


async def test_a_second_account_with_another_key_is_refused_by_the_role(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Вторая команда ДРУГИМ ключом — ``AGENT_ACCOUNT_EXISTS``, а не ``EMAIL_TAKEN``.

    Вторая доставка выводит ту же почту, и индекс почты отказал бы и сам. Узел
    утверждает, КТО отказал: отказ индекса означал бы, что единственность держит
    совпадение адресов, и она пропала бы у первой учётки с другой почтой (узел ниже).
    """
    first, laid = await _lay(database, contour)
    assert isinstance(laid, CommandOutcome) and laid.outcome == "ok", repr(laid)

    _, second = await _lay(database, contour)

    assert isinstance(second, Exception) and str(second) == AGENT_ACCOUNT_EXISTS, (
        f"вторую учётку агента остановил не отказ по роли: {second!r}"
    )
    assert [row[0] for row in _agents_of(owner, contour.tenant_id)] == [first.user_id]


async def test_a_contour_whose_agent_account_the_seed_laid_is_refused_by_the_role(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Учётка сида — вставка владельца, почта ``agent@{домен}`` — тоже «уже есть».

    Форма вставки — ``seed/generator.py`` («Служебная учётка агента»).

    Почты у учётки сида и у выведенной РАЗНЫЕ (утверждается первым — иначе узел
    мерил бы индекс почты), поэтому остановить вторую учётку здесь может только
    проверка роли. Число учёток утверждается ДО исхода: две учётки агента —
    сам дефект (процесс возьмёт первую, вторая проигнорирована молча).
    """
    role = owner.execute(
        "select id from app.role where tenant_id = %s and code = 'agent'", (contour.tenant_id,)
    ).fetchone()
    assert role is not None, "у контура нет роли agent — узел мерил бы пустоту"
    seeded_email = f"agent@seed-{contour.tenant_id.hex[:8]}.example.test"
    seeded_id = uuid.uuid4()
    owner.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, manager_id, is_active, role_id, password_hash)"
        " values (%s, %s, %s, %s, null, false, %s, null)",
        (seeded_id, contour.tenant_id, seeded_email, AGENT_DISPLAY_NAME, role[0]),
    )
    assert seeded_email != f"agent@{_slug_of(owner, contour.tenant_id)}.invalid"

    _, outcome = await _lay(database, contour)

    agents = _agents_of(owner, contour.tenant_id)
    assert [row[0] for row in agents] == [seeded_id], (
        f"в контуре {len(agents)} учётки агента: процесс возьмёт первую, остальные "
        f"проигнорированы молча — {agents}"
    )
    assert isinstance(outcome, Exception) and str(outcome) == AGENT_ACCOUNT_EXISTS, repr(outcome)


async def test_a_second_delivery_with_the_same_key_replays_the_first(
    database: Database, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Повтор ТЕМ ЖЕ ключом — исход первой доставки, тот же ``action_id``, учётка одна."""
    user_id = uuid.uuid4()
    key = f"agent-account-replay-{user_id}"
    _, first = await _lay(database, contour, user_id=user_id, key=key)
    assert isinstance(first, CommandOutcome) and not first.replayed, repr(first)

    _, second = await _lay(database, contour, user_id=user_id, key=key)

    assert isinstance(second, CommandOutcome), repr(second)
    assert second.replayed and second.action_id == first.action_id, second
    assert [row[0] for row in _agents_of(owner, contour.tenant_id)] == [user_id]


async def test_a_contour_without_roles_refuses_and_the_neighbours_role_is_not_lent(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    bare_contour: uuid.UUID,
) -> None:
    """Контур без ролей — ``ROLE_NOT_FOUND``, хотя у соседа роль ``agent`` есть.

    Роль ищется по КОДУ, коды у контуров одни, и не даёт найти чужую только RLS.
    """
    lent = owner.execute(
        "select count(*) from app.role where tenant_id = %s and code = 'agent'",
        (contour.tenant_id,),
    ).fetchone()
    assert lent == (1,), "у соседнего контура нет роли agent — узел мерил бы пустоту"

    command = CreateAgentAccount(user_id=uuid.uuid4())
    outcome = await _attempt(
        database,
        _admin_of(bare_contour, uuid.uuid4()),
        command,
        key=f"agent-account-bare-{command.user_id}",
    )

    assert isinstance(outcome, Exception) and str(outcome) == ROLE_NOT_FOUND, repr(outcome)
    assert _agents_of(owner, bare_contour) == []
    assert _agents_of(owner, contour.tenant_id) == []


# ---------------------------------------------------------------------------
# 4. Входа нет
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_the_account_laid_by_the_command_cannot_log_in(
    client: AsyncClient,
    database: Database,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Продуктовый ``POST /api/auth/login`` учёткой команды — 401, и при «доверчивой» сверке тоже.

    Форма ``test_agent_identity.test_the_agent_account_cannot_log_in``, вход —
    плана ``11-21``. Половина вторая сильнее первой: сверка, которой любой хеш
    отвечает «да», учётку без хеша и неактивную всё равно не впускает — её слот в
    совпадения не попадает по построению. ``slow`` — по форме ``test_auth``:
    каждая попытка входа стоит четырёх проверок argon2id.
    """
    command, outcome = await _lay(database, contour)
    assert isinstance(outcome, CommandOutcome) and outcome.outcome == "ok", repr(outcome)
    email = f"agent@{_slug_of(owner, contour.tenant_id)}.invalid"
    account = test_auth.Person(command.user_id, email, ANY_PASSWORD, Role.AGENT.value)

    honest = await test_auth.login(client, account)
    assert honest.status_code == 401, f"учёткой агента вошли: {honest.status_code} {honest.text}"

    monkeypatch.setattr(auth_api, "verify_password", lambda stored_hash, password: True)
    credulous = await test_auth.login(client, account)
    assert credulous.status_code == 401, (
        f"учётка агента совпала, когда сверка сказала «да»: {credulous.status_code}"
    )
    assert "set-cookie" not in credulous.headers


def test_user_create_still_refuses_the_agent_role() -> None:
    """``user.create`` агентскую роль не принимает (``T-11-07-03``) — и схема её не предлагает."""
    with pytest.raises(ValidationError) as refused:
        CreateUser(
            user_id=uuid.uuid4(),
            email=f"person-{uuid.uuid4().hex[:8]}@example.test",
            display_name="Человек",
            role=Role.AGENT.value,
            password=ANY_PASSWORD,
        )
    assert ROLE_NOT_HUMAN in str(refused.value)
    assert Role.AGENT.value not in CreateUser.model_json_schema()["properties"]["role"]["enum"]
