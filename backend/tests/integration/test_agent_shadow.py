"""SC2 буквально: shadow отклоняется НА ШИНЕ, а не обещанием в промпте.

Два рубежа, и они разной природы. Один — гейт фазы (``ShadowRejected``,
снимается фазой 6 конфигурацией), второй — постоянная граница
(``AgentIrreversibleRejected``, не снимается никогда). Оба живут внутри
транзакции шины и оба доказываются здесь СРЫВОМ: узел, который не показывает
обоих исходов, проверяет функцию, а не поведение.

**Канарейка обязательна, потому что подать в предикат AGENT-03 нечего.**
В продуктовом реестре нет ни одной необратимой команды, доступной агенту:
единственная необратимая (``tenant.create``, план ``11-06``) объявлена только на
поверхности ``api``, и права ``tenant:create`` у агента нет. Тест
«попытка ``irreversible`` отклонена», написанный на настоящем реестре, был бы
зелен и пуст. Поэтому необратимая команда объявляется В ЭТОМ ФАЙЛЕ и
регистрируется в изолированном реестре — тем же приёмом, которым пять узлов
``tests/boundary/test_command_registry.py`` проверяют гейты декларации.
В продукт она не заводится: настоящей необратимой агентской команды у него нет,
и выдумать её ради теста значило бы завести неиспользуемый домен с правом записи.

**Про ``email.send`` здесь нет ни слова, и это намеренно.** Она
``compensatable``, а не ``irreversible`` (``05-RESEARCH § Warning signs``): тест,
ссылающийся на неё как на «необратимую», проверяет другое свойство и называет
его чужим именем.

**Актор-агент собирается ДВУМЯ разными способами, и это ключ ко всей полосе.**
:func:`agent_actor_with_caps` отвечает на вопрос «работает ли гейт»:
capability дописаны явно, поэтому управление доходит до предикатов.
:func:`agent_actor_as_seeded` отвечает на вопрос «что происходит в бою»: права
берутся у роли ``agent`` из продуктового словаря.

**Порядок рубежей в бою ИЗМЕНИЛСЯ волной 4 фазы 6, и половин у него две.**
До плана ``06-06`` у роли ``agent`` не было ни одной write-capability, поэтому
первым отказывал ``require_capability``, а не shadow. Волна 4 выдала ровно ДВЕ
write-capability из семнадцати команд реестра, и с этого дня:

* у ``client.add_note`` и ``client.update_fields`` первым срабатывает **shadow**
  — рубеж, доказанный здесь заранее и именно для этого дня;
* у остальных пятнадцати команд ничего не изменилось: первым по-прежнему
  отказывают **права**, и строки журнала от такого отказа не остаётся вовсе.

Обе половины измерены двумя соседними узлами внизу файла. Порядок снятия замков
этим и подтверждён: сначала права (волна 4), shadow и политика остаются —
право записи без них не выдаётся вовсе.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app import bus as bus_module
from corecrm.app.authz import Forbidden
from corecrm.app.bus import (
    AgentIrreversibleRejected,
    CommandBus,
    CommandContext,
    ShadowRejected,
    handles,
)
from corecrm.app.commands import (
    COMMAND_REGISTRY,
    Command,
    CommandMeta,
    Reversibility,
    Subject,
    load_all,
    register,
)
from corecrm.app.commands.client_add_note import AddClientNote
from corecrm.app.commands.client_create import CreateClient
from corecrm.app.defaults import capabilities_of
from corecrm.app.policy import PolicyDenied
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME, canary_output_command
from tests.integration import test_agent_policy, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
put_revision = test_agent_policy.put_revision
domain = test_bus.domain
owner = test_bus.owner
seed_agent_user = test_bus.seed_agent_user
seed_client = test_bus.seed_client

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Имя канареечной необратимой команды. В продуктовом реестре его нет и не будет.
CANARY_NAME = "canary.irreversible"

#: Переменная окружения переключателя фазы. Снимается фазой 6.
SHADOW_ENV = "CORECRM_AGENT_SHADOW"


# ---------------------------------------------------------------------------
# Контур: агентская учётка, шина на настоящей БД, канареечная команда
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _shadow_is_on_unless_the_node_says_otherwise() -> Iterator[None]:
    """Умолчание полосы — режим ВКЛЮЧЁН, как в контуре без настройки.

    Узел, снимающий режим, делает это сам и явно; кэш настроек чистится по обе
    стороны, чтобы соседний узел не унаследовал чужой контур.
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` ролью приложения: RLS действует, как в поставке."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=2)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@pytest.fixture
def agent_user(owner: psycopg.Connection[TupleRow], domain: Contour) -> uuid.UUID:
    """Служебная учётка агента в контуре — форма живёт в ``test_bus``.

    Фикстура делегирует, а не повторяет: у формы стало два потребителя (эта
    полоса и полоса политики, где имя ``owner`` занято соединением с откатом),
    и второе объявление разошлось бы с первым молча. Довод целиком — у
    :func:`tests.integration.test_bus.seed_agent_user`.

    Семь файлов берут эту фикстуру отсюда (``agent_user = test_agent_shadow.agent_user``),
    поэтому имя и связка с ``owner`` остались нетронутыми.
    """
    return seed_agent_user(owner, domain)


def agent_actor_with_caps(agent_id: uuid.UUID, tenant_id: uuid.UUID, *caps: str) -> Actor:
    """Агент, которому права ДОПИСАНЫ явно, — им проверяются ПРЕДИКАТЫ.

    Такой актор до предикатов доходит, потому что ``require_capability``
    его пропускает. Он существовал затем, чтобы рубежи были доказаны ДО того,
    как фаза 6 выдаст права, — а не в тот же день; волна 4 этот довод не
    отменила, а подтвердила: предикаты приняли продуктового актора без единой
    правки.

    **Нужен он и после выдачи прав**, и по той же причине: агент получил ровно
    ДВЕ write-capability из семнадцати команд реестра, значит предикат, который
    надо проверить на команде вне этой пары (канарейка ``irreversible``,
    ``triage.*``, ``client.create``), продуктовым актором недостижим — до него
    отказали бы права.
    """
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(caps),
    )


def agent_actor_as_seeded(agent_id: uuid.UUID, tenant_id: uuid.UUID) -> Actor:
    """Агент с ПРОДУКТОВЫМ набором прав роли — им проверяется ПОРЯДОК рубежей.

    Права берутся у ``DEFAULT_ROLES``, а не переписываются сюда списком: ровно
    так их считает ``api/deps.py`` для настоящей сессии, и ровно так они
    приезжают новому тенанту миграцией.
    """
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.AGENT)),
    )


def human_actor_with_caps(person_id: uuid.UUID, tenant_id: uuid.UUID, *caps: str) -> Actor:
    """Человек с теми же правами — вторая половина каждого срыва."""
    return Actor(
        kind="human",
        id=UserId(person_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(caps),
    )


@contextmanager
def canary_irreversible_command() -> Iterator[type[Command]]:
    """Необратимая команда, живущая ровно на время блока.

    Регистрируется в изолированном реестре и снимается после: продуктовый реестр
    необратимых АГЕНТСКИХ команд не содержит, и заводить их ради теста нельзя — это был бы
    объявленный путь записи, которым никто не пользуется.

    Контекст-менеджер, а не только фикстура, потому что потребителей стало два:
    узлы этой полосы (через фикстуру ниже) и полоса инъекций
    ``tests/eval/test_agent_injection.py``, где канарейка делает ДОСТИЖИМЫМ
    вектор «необратимое» — без неё вектор был бы зелен вакуумно, потому что в
    продукте необратимых агентских команд ноль. Второе объявление той же команды
    разошлось бы с первым молча, и «необратимая» в одном файле перестала бы
    быть необратимой в другом.
    """
    load_all()
    registry_snapshot = dict(COMMAND_REGISTRY)
    handlers_snapshot = dict(bus_module._HANDLERS)
    try:

        @register
        class CanaryIrreversible(Command):
            """Канареечное необратимое действие — только для узлов этой полосы."""

            client_id: ClientId

            class Meta(CommandMeta):
                name = CANARY_NAME
                surfaces = frozenset({"api", "agent"})
                capability = "canary:probe"
                subject = Subject("client", "client_id")
                reversibility = Reversibility.IRREVERSIBLE
                authorize = None

        @handles(CanaryIrreversible)
        async def _execute_canary(command: Any, ctx: CommandContext) -> None:
            """Домена не трогает: предмет узла — рубеж, а не запись."""
            await ctx.uow.execute("select 1")
            return None

        yield CanaryIrreversible
    finally:
        COMMAND_REGISTRY.clear()
        COMMAND_REGISTRY.update(registry_snapshot)
        bus_module._HANDLERS.clear()
        bus_module._HANDLERS.update(handlers_snapshot)


@pytest.fixture
def canary_irreversible() -> Iterator[type[Command]]:
    """Та же канарейка фикстурой — форма, которой пользуются узлы ниже."""
    with canary_irreversible_command() as command:
        yield command


def journal_rows(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, command: str
) -> list[tuple[Any, ...]]:
    """Строки журнала действий по имени команды — след попытки, если он есть."""
    return [
        tuple(row)
        for row in owner.execute(
            "select id, command, outcome, actor_kind from app.action_log"
            " where tenant_id = %s and command = %s order by id",
            (tenant_id, command),
        )
    ]


def note_count(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    row = owner.execute(
        "select count(*) from public.note where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Рубеж 1: необратимое агенту нельзя никогда (AGENT-03)
# ---------------------------------------------------------------------------


async def test_the_bus_refuses_an_irreversible_command_to_an_agent_that_has_the_right(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    canary_irreversible: type[Command],
) -> None:
    """AGENT-03: отказ опирается на объявленную ``Reversibility``, а не на права.

    Актор — агент, У КОТОРОГО capability этой команды ЕСТЬ: иначе отказал бы
    рубеж прав, и предикат остался бы непроверенным (см. узел порядка ниже).
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "canary:probe")

    with pytest.raises(AgentIrreversibleRejected) as rejection:
        await CommandBus(database).execute(canary_irreversible(client_id=client_id), actor)

    assert CANARY_NAME in str(rejection.value)
    assert journal_rows(owner, domain.tenant_id, CANARY_NAME) != [], (
        "отказ, дошедший до предикатов, обязан оставить след: строка журнала "
        "заводится ДО них, значит попытка видна"
    )


async def test_the_same_canary_executes_for_a_human_with_the_same_capability(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    canary_irreversible: type[Command],
) -> None:
    """Второй исход того же предиката: он ключуется на ``actor.kind``.

    Без этого узла отказ выше объяснялся бы чем угодно — сломанной командой,
    отсутствующим обработчиком, неверной декларацией. Разница между двумя
    узлами ровно одна: вид актора.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "canary:probe")

    outcome = await CommandBus(database).execute(canary_irreversible(client_id=client_id), actor)

    assert outcome.outcome == "ok"
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, CANARY_NAME)] == ["ok"]


# ---------------------------------------------------------------------------
# Рубеж 2: в shadow агент не исполняет ничего, что способен выбрать (AGENT-14)
# ---------------------------------------------------------------------------


async def test_shadow_refuses_a_real_agent_surface_command(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """AGENT-14 на НАСТОЯЩЕЙ команде реестра, а не на канарейке.

    ``client.add_note`` — agent-поверхностная, то есть модель видит её в
    tool-блоке и способна выбрать. Ни одна доменная строка при отказе не
    появляется: предикат стоит до обработчика, а транзакция откатывается.
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "note:create")
    before = note_count(owner, domain.tenant_id)

    with pytest.raises(ShadowRejected) as rejection:
        await CommandBus(database).execute(
            AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )

    assert "client.add_note" in str(rejection.value)
    assert note_count(owner, domain.tenant_id) == before, (
        "агент в shadow изменил доменную таблицу — отказ стоит после обработчика"
    )
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, "client.add_note")] == [
        "failed"
    ], "след попытки агента в журнале отсутствует: отказ прошёл мимо _record_failure"


async def test_the_same_command_executes_once_shadow_is_removed(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Срыв предиката shadow: снятое условие — и та же команда проходит.

    Режим снимается ровно тем способом, каким его снимет фаза 6, —
    конфигурацией контура, а не правкой петли и не подменой предиката. Узел
    заодно доказывает вторую половину плана: запись проходит только потому, что
    транзакция агента открыта в scope ``tenant`` (D-19); в scope ``user``
    учётка агента без поддерева упёрлась бы в RESTRICTIVE-политику видимости.
    """
    monkeypatch.setenv(SHADOW_ENV, "0")
    get_settings.cache_clear()
    # Ревизия политики приехала планом `06-05` и является ЧАСТЬЮ предмета этого
    # узла, а не фоном. До неё снятие shadow пропускало команду само по себе;
    # теперь рубежей два, они композируются логическим И, и «команда прошла»
    # означает «оба сняты». Узел без этой строки краснел бы `PolicyDenied` —
    # то есть проверял бы предикат политики, называясь именем предиката shadow.
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")

    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "note:create")

    outcome = await CommandBus(database).execute(
        AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
        actor,
        idempotency_key=str(uuid.uuid4()),
    )

    assert outcome.outcome == "ok"
    assert note_count(owner, domain.tenant_id) == 1
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, "client.add_note")] == ["ok"]


async def test_the_output_channel_passes_the_shadow_predicate(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Белый список K-6: единственное имя проходит, будучи agent-поверхностным.

    Режим при этом ВКЛЮЧЁН — то есть проверяется исключение из предиката, а не
    его отсутствие. Второй читатель того же кортежа (``all_tool_schemas`` не
    показывает эту команду модели) проверяется узлом
    ``tests/unit/test_tool_registry_agent_output.py``.
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "agent_run:record")

    async def _record_proposal(command: Any, ctx: CommandContext) -> None:
        await ctx.uow.execute("select 1")
        return None

    with canary_output_command(_record_proposal) as propose:
        outcome = await CommandBus(database).execute(propose(client_id=client_id), actor)

    assert outcome.outcome == "ok", (
        f"{PROPOSE_NAME} отклонена в shadow: агент лишился канала вывода, то есть "
        "фаза 5 не может записать ни одного предложения"
    )
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, PROPOSE_NAME)] == ["ok"]


# ---------------------------------------------------------------------------
# Порядок рубежей в бою: он ИЗМЕНИЛСЯ волной 4, и обе половины измерены
# ---------------------------------------------------------------------------


async def test_in_production_the_capability_still_refuses_what_the_agent_was_not_given(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Рубеж прав ЖИВ и после выдачи: он просто перестал быть первым для двух команд.

    ``require_capability`` стоит в ``CommandBus.execute`` ДО ``try`` и до
    открытия транзакции. Волна 4 фазы 6 (план ``06-06``) выдала агенту РОВНО ДВЕ
    write-capability из семнадцати команд реестра — значит для остальных
    пятнадцати порядок рубежей в бою не изменился ни на шаг: попытка отклоняется
    ПРАВАМИ, до предикатов shadow и политики управление не доходит, и строки
    ``action_log`` от неё не остаётся вовсе. ``05-RESEARCH § Pattern 1``
    утверждал обратное («каждый ход оставляет строку ``outcome='failed'``»), и
    здесь это утверждение по-прежнему исправляется замером.

    Проба взята на ``client.create``: право ``client:create`` агент НЕ получил
    сознательно — команда создаёт запись, которой триггер фазы не касается, и
    право на неё было бы декоративным.

    **Узел был переписан вместе с правами, и этого требовал он сам.** Его
    прежняя редакция утверждала «у роли agent НЕТ ни одной write-capability» и
    несла в тексте отказа инструкцию: «появилось write-право — это фаза 6, узел
    обязан быть переписан». Он и сработал ровно так — первым же прогоном волны 4.
    """
    client_id = uuid.uuid4()
    actor = agent_actor_as_seeded(agent_user, domain.tenant_id)
    assert "client:create" not in actor.capabilities, (
        "агенту выдано client:create — это право на команду, неприменимую под "
        "триггером фазы, и оно декоративно (план 06-06)"
    )

    with pytest.raises(Forbidden) as rejection:
        await CommandBus(database).execute(
            CreateClient(
                client_id=ClientId(client_id),
                legal_name="ООО «Проба рубежа прав»",
                short_name="Проба рубежа прав",
            ),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )

    assert not isinstance(rejection.value, ShadowRejected)
    assert rejection.value.capability == "client:create"
    assert journal_rows(owner, domain.tenant_id, "client.create") == [], (
        "отказ по правам оставил строку журнала: проверка прав переехала внутрь "
        "транзакции, и журнал стал журналом попыток"
    )


async def test_in_production_shadow_became_the_first_refusal_of_what_the_agent_was_given(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Вторая половина того же порядка: у ВЫДАННОЙ команды первым отказывает shadow.

    Это и есть событие волны 4, измеренное продуктовым набором прав. До неё
    ``client.add_note`` от агента отклонялась ``Forbidden`` и следа не
    оставляла; теперь права её пропускают, и первым срабатывает предикат
    ПРОЦЕССА — shadow, умолчание «включён».

    Наблюдаемых различий с прежним поведением два, и оба существенны:

    * класс отказа другой (``ShadowRejected``, а не ``Forbidden``) — то есть
      петля агента ловит теперь ДРУГУЮ ветку, и «ловить оба» из фазы 5 перестало
      быть теоретической предосторожностью;
    * строка журнала ТЕПЕРЬ ЕСТЬ: предикат стоит внутри транзакции, после
      ``_begin``, поэтому отказ уходит в ``_record_failure`` и оставляет
      ``outcome='failed'`` — след попытки, а не тишина.

    Порядок снятия замков этим и подтверждён: права выданы (волна 4), а shadow и
    политика остались рубежами — право записи без них не выдаётся вовсе.
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_as_seeded(agent_user, domain.tenant_id)
    assert "note:create" in actor.capabilities, (
        "у роли agent пропало write-право note:create — волна 4 фазы 6 откачена?"
    )

    with pytest.raises(ShadowRejected):
        await CommandBus(database).execute(
            AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )

    rows = journal_rows(owner, domain.tenant_id, "client.add_note")
    assert [(row[2], row[3]) for row in rows] == [("failed", "agent")], (
        f"строки журнала об отказанной попытке: {rows}. Предикат shadow стоит ВНУТРИ "
        f"транзакции, значит след попытки обязан быть — и обязан быть один"
    )
    assert note_count(owner, domain.tenant_id) == 0, "shadow пропустил заметку в домен"


# ---------------------------------------------------------------------------
# Три предиката независимы: снятие каждого краснит СВОЙ узел
# ---------------------------------------------------------------------------
#
# Три узла ниже устроены одинаково и различаются ровно тем, КАКОЙ предикат в них
# остаётся единственным вооружённым; два других обезоружены данными, а не
# правкой кода. Поэтому проба срывом (закомментировать предикат N в
# `CommandBus._run`) красит РОВНО один из них, и это наблюдаемо, а не обещано.
#
# **Зачем это вообще проверять отдельно.** Фаза 5 закончилась тем, что красный
# критерий SC5 списали на не тот слой: шина отказывала правильно, а виноватой
# назначили петлю. Три предиката, ни один из которых не проверен в отсутствие
# двух других, дают ровно ту же ошибку атрибуции — «отказало» видно, «что именно
# отказало» нет.
#
# **Классы сверяются точным типом, а не `isinstance`.** `PolicyDenied` и
# `ShadowRejected` — оба потомки `CommandRejected`, и `isinstance` был бы зелен
# у любого из них. Тип отвечает на вопрос «какой рубеж сработал», а он и есть
# предмет.


async def test_the_irreversible_predicate_refuses_with_the_other_two_disarmed(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    canary_irreversible: type[Command],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AGENT-03 стоит и при снятом shadow, и при политике «делает сам».

    Это и есть довод порядка предикатов, записанный в шине словами: если
    действие необратимо, политика к нему отношения не имеет ни при какой
    настройке — иначе один клик администратора отменял бы модель классов
    обратимости целиком.
    """
    monkeypatch.setenv(SHADOW_ENV, "0")
    get_settings.cache_clear()
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")

    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "canary:probe")

    with pytest.raises(AgentIrreversibleRejected) as rejection:
        await CommandBus(database).execute(canary_irreversible(client_id=client_id), actor)

    assert type(rejection.value) is AgentIrreversibleRejected, (
        "необратимое отклонено не своим рубежом: предикат irreversible снят, а "
        f"отказал кто-то другой ({type(rejection.value).__name__})"
    )
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, CANARY_NAME)] == ["failed"]


async def test_the_shadow_predicate_refuses_with_the_other_two_disarmed(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Контурный рубильник действует ПОВЕРХ политики: композиция — логическое И.

    Команда обратимая (предикат AGENT-03 обезоружен), политика самая широкая
    (предикат политики обезоружен), режим — умолчание полосы, то есть включён.
    Замена И на ИЛИ в шине красит именно этот узел и никакой другой.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")

    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "note:create")
    before = note_count(owner, domain.tenant_id)

    with pytest.raises(ShadowRejected) as rejection:
        await CommandBus(database).execute(
            AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )

    assert type(rejection.value) is ShadowRejected, (
        "shadow пропустил агента при разрешающей политике — рубеж контура "
        f"перестал быть рубежом ({type(rejection.value).__name__})"
    )
    assert note_count(owner, domain.tenant_id) == before


async def test_the_policy_predicate_refuses_with_the_other_two_disarmed(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Политика тенанта отказывает при снятом shadow и обратимой команде.

    Третий предикат, и он единственный из трёх, который правится ДАННЫМИ, а не
    конфигурацией процесса и не декларацией команды. Узел доказывает, что
    снятие shadow само по себе прав агенту не выдаёт.
    """
    monkeypatch.setenv(SHADOW_ENV, "0")
    get_settings.cache_clear()
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="deny")

    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, "note:create")
    before = note_count(owner, domain.tenant_id)

    with pytest.raises(PolicyDenied) as rejection:
        await CommandBus(database).execute(
            AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра"),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )

    assert type(rejection.value) is PolicyDenied, (
        "политика тенанта не отказала при снятом shadow: третий предикат либо "
        f"отсутствует, либо накрыт соседним ({type(rejection.value).__name__})"
    )
    assert note_count(owner, domain.tenant_id) == before
    assert [row[2] for row in journal_rows(owner, domain.tenant_id, "client.add_note")] == [
        "failed"
    ], "отказ политики не оставил следа попытки — предикат стоит до begin_action"
