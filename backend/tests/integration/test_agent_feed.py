"""Канал вывода агента: команда предложения, разворот ссылок, проекция ленты.

Полоса собрана вокруг одного утверждения фазы: **право записи агента сведено к
праву оставить запись О СЕБЕ**, и это видно в декларации команды, а не в
комментарии. Отсюда три группы узлов, и все три идут на настоящей БД.

1. **Команда.** ``agent.propose`` зарегистрирована импортом, невидима модели,
   недоступна по HTTP, отвергает предложение без единого факта на уровне модели
   и гасит повтор ключом ``run_id``. Домен при этом не сдвигается ни на строку —
   это проверяется снимком таблиц до и после, а не чтением обработчика.

2. **Два рубежа ссылок, и они РАЗНОЙ силы.** Первый — грамматика (план 05-02):
   модель не эмитит ``span_id`` вовсе, она называет НОМЕР окна, а номера в
   грамматике перечислены фактические, поэтому промах непредставим по
   построению. Второй — :func:`~corecrm.app.agent.explanation.resolve_facts`:
   он ловит не галлюцинацию, а РАССОГЛАСОВАНИЕ окна с базой (переиндексация
   между упаковкой и записью). Проверка «спан этого клиента» стоит ОТДЕЛЬНО от
   проверки «спан существует»: фрагмент соседней карточки того же тенанта
   проходит первую и обязан не пройти вторую — это межклиентская утечка внутри
   тенанта, а не отсутствующая ссылка.

3. **Проекция.** Строка ленты хода несёт обоснование и версии хода. JOIN идёт
   по ``payload->>'run_id'``, а НЕ по ``group_id``: колонка занята JWZ-тредом
   письма (CHAN-04, ревизия 0013), и ход, положивший туда свой идентификатор,
   выглядел бы письмом в треде и попал бы под запрос слияния тредов.

**Почему узлы ходят в шину, а не пишут ленту сами.** Строку ленты пишет шина —
единственный писатель (гейт ``test_no_handler_writes_the_feed_directly``).
Полоса, кладущая строку предложения руками, была бы зелена и на команде, которой
нет: она проверяла бы форму SQL в тесте, а не форму продукта.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.app import create_app
from corecrm.app.agent.explanation import Fact, LabelledValue
from corecrm.app.bus import CommandBus, registered_commands
from corecrm.app.commands.agent_propose import AgentPropose
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS, Reversibility
from corecrm.app.queries.history_feed import FeedItem, HistoryPage, history_feed
from corecrm.app.tool_registry import all_tool_schemas
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.domain.records import RecordClass
from corecrm.settings import get_settings
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право, которым команда исполняется. Единственное у роли ``agent`` (0014).
RECORD = "agent_run:record"

#: Доменные таблицы, ни одна из которых не имеет права сдвинуться за ход.
DOMAIN_SNAPSHOT = ("public.client", "public.note", "public.interaction")


@pytest.fixture(autouse=True)
def _shadow_stays_on() -> Iterator[None]:
    """Умолчание полосы — shadow ВКЛЮЧЁН, как в контуре без настройки.

    Канал вывода обязан проходить именно при включённом режиме: пропуск даёт
    ему белый список (K-6), а не выключенный гейт. Полоса, снявшая режим,
    доказывала бы работоспособность выключателя.
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def counts(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Снимок доменных таблиц тенанта."""
    snapshot: dict[str, int] = {}
    for table in DOMAIN_SNAPSHOT:
        row = conn.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
        ).fetchone()
        assert row is not None
        snapshot[table] = int(row[0])
    return snapshot


def feed_rows(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Строки ленты вида «ход агента» — то, что написала ШИНА."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, record_class, actor_kind, tool, title, body, payload, group_id"
            "  from public.history_event"
            " where tenant_id = %s and client_id = %s and source_kind = 'agent_run'"
            " order by occurred_at, id",
            (tenant_id, client_id),
        )
    ]


def a_proposal(client_id: uuid.UUID, run_id: uuid.UUID, **overrides: Any) -> AgentPropose:
    """Предложение по умолчанию: один факт, вывод, действие с одним аргументом."""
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


# ---------------------------------------------------------------------------
# Задача 1: команда как декларация — реестр, невидимость, недоступность
# ---------------------------------------------------------------------------


def test_the_registry_picks_up_agent_propose_by_import_alone() -> None:
    """Команда появляется в реестре сама: списков, которые правят руками, нет.

    Утверждается не «модуль импортируется», а декларация целиком: поверхность,
    право, субъект, обратимость, идемпотентность и вид записи в ленте. Каждое
    из шести полей закрывает свой способ, которым канал вывода перестал бы им
    быть, — и потому проверяется значением, а не наличием.
    """
    registry = registered_commands()
    assert "agent.propose" in registry, (
        "реестр наполняется walk_packages: команда, которой в нём нет, не "
        "существует ни для шины, ни для тестов"
    )
    meta = registry["agent.propose"].Meta

    assert meta.name in AGENT_OUTPUT_COMMANDS, (
        "белый список K-6 обязан называть ИМЕННО эту команду: он и пропускает её "
        "через shadow, и убирает её из tool-блока"
    )
    assert meta.surfaces == frozenset({"agent"}), (
        f"поверхности {sorted(meta.surfaces)}: 'api' здесь завёл бы HTTP-ручку, "
        "которой не может воспользоваться ни один человек (capability есть только "
        "у роли agent, а войти учёткой агента нельзя)"
    )
    assert meta.capability == RECORD
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert meta.authorize is None
    assert meta.subject.kind == "client"
    assert meta.subject.field == "client_id"
    assert meta.idempotency == "required", (
        "без ключа краш между записью предложения и простановкой исхода дал бы "
        "вторую строку об одном предложении"
    )
    assert meta.feed.source_kind == "agent_run"
    assert meta.feed.record_class is RecordClass.DERIVED, (
        "предложение — вывод агента, а не наблюдение: третьего класса записи "
        "фаза не заводит, три визуальных канала фазы 1 работают без правок"
    )


async def test_the_tool_block_never_shows_agent_propose_to_the_model(
    database: Database, domain: Contour, agent_user: uuid.UUID
) -> None:
    """Модель не видит собственный канал вывода — по ФАКТИЧЕСКОМУ контракту.

    Проверяется не фильтр в исходнике, а список, который уедет в промпт: иначе
    узел остался бы зелёным при втором генераторе схем, собранном по другому
    правилу.
    """
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)
    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        schemas = await all_tool_schemas(uow)

    names = {entry["name"] for entry in schemas}
    assert names, "контракт инструментов пуст — узел проверял бы пустоту"
    assert "agent.propose" not in names, (
        "канал вывода попал в блок инструментов: автомат сможет ВЫБРАТЬ его как "
        f"действие. Видно: {sorted(names)}"
    )


def test_no_http_route_is_built_for_agent_propose() -> None:
    """HTTP-поверхности у команды нет — в собранном приложении, а не в реестре.

    ``surfaces`` — утверждение о доступности, и проверяется оно там, где оно
    исполняется: роутер записи строится из реестра и пропускает всё, у чего нет
    ``api``.

    Пути берутся из документа OpenAPI, а не из ``router.routes``: FastAPI
    группирует подключённые роутеры в обёртки, и плоский список маршрутов
    приложения команд не содержит вовсе — узел был бы зелен вакуумно.
    """
    paths = set(create_app().openapi()["paths"])
    assert "/api/commands/client.add_note" in paths, (
        "роутер записи пуст или собран иначе — узел проверял бы пустоту"
    )
    assert "/api/commands/agent.propose" not in paths, (
        "у канала вывода появился HTTP-маршрут: право записи агента перестало "
        "быть правом оставить запись О СЕБЕ"
    )


def test_propose_refuses_an_outcome_proposed_without_a_single_fact() -> None:
    """Предложение без проверяемого факта отвергает МОДЕЛЬ, а не обработчик.

    Решение владельца: «предложение без проверяемого факта в ленту не
    попадает». Рубеж стоит на модели команды намеренно — обработчик уже внутри
    транзакции, и отказ оттуда стоил бы строки журнала и отката; кроме того,
    модель команды — единственный рубеж, который стоит и на пути агента, и на
    любом будущем вызывающем.
    """
    with pytest.raises(ValueError) as refusal:
        a_proposal(uuid.uuid4(), uuid.uuid4(), facts=[])

    assert "факт" in str(refusal.value).lower(), (
        f"отказ обязан назвать предмет, а не только поле: {refusal.value}"
    )


def test_propose_accepts_an_escalated_turn_without_facts() -> None:
    """Второй исход того же правила: у эскалации фактов может не быть.

    Без этого узла запрет выше объяснялся бы «модель требует непустой список» —
    то есть проверялась бы длина, а не решение владельца.

    **``escalation_kind`` здесь обязателен, и это правка плана ``06-10``**, а не
    оформление: третья ось хода (AGENT-13) требует НЕПУСТОЙ формы у исхода
    «нужен человек». Предмет узла от этого не изменился — он про ФАКТЫ, — но
    без формы команда теперь не строится вовсе, и узел молчал бы о своём
    предмете, падая на чужом.
    """
    command = a_proposal(
        uuid.uuid4(),
        uuid.uuid4(),
        outcome="escalated",
        facts=[],
        action_command=None,
        action_args=[],
        blocker="budget_time",
        escalation_kind="review",
    )
    assert command.facts == []
    assert command.blocker == "budget_time"
    assert command.escalation_kind == "review"


async def test_propose_writes_one_feed_row_and_touches_no_domain_table(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Ход оставляет РОВНО одну строку ленты и ни одной доменной.

    Строку пишет шина; обработчик возвращает факты и не исполняет ни одного
    INSERT. Проверяется снимок домена до и после — утверждение «обработчик
    ничего не пишет» наблюдаемо только так.
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)
    run_id = uuid.uuid4()
    before = counts(owner, domain.tenant_id)

    outcome = await CommandBus(database).execute(
        a_proposal(client_id, run_id), actor, idempotency_key=str(run_id)
    )

    assert outcome.outcome == "ok"
    assert counts(owner, domain.tenant_id) == before, (
        "агент read-only: за ход не изменилась ни одна доменная таблица"
    )

    rows = feed_rows(owner, domain.tenant_id, client_id)
    assert len(rows) == 1, f"строк ленты о ходе {len(rows)}, а обязана быть одна"
    _, record_class, actor_kind, _tool, title, body, payload, group_id = rows[0]

    assert record_class == "derived"
    assert actor_kind == "agent"
    assert group_id is None, (
        "тред-ключ занят JWZ-группой письма (CHAN-04): ход, положивший туда "
        "свой идентификатор, выглядел бы письмом в треде"
    )
    assert "Сроки приёмки этапа 2" in title, "заголовок обязан назвать предмет хода"
    assert body == "Клиент согласовал перенос приёмки, документ подписан."

    assert isinstance(payload, dict)
    assert payload["run_id"] == str(run_id), (
        "по этому ключу стоит индекс ревизии 0014 и по нему идёт JOIN проекции"
    )
    assert payload["outcome"] == "proposed"
    assert payload["trigger_subject"] == "Сроки приёмки этапа 2"
    assert [fact["claim"] for fact in payload["facts"]] == ["Клиент просит сдвинуть приёмку"]
    assert payload["facts"][0]["span_id"]
    assert payload["inference"] == "Клиент согласовал перенос приёмки, документ подписан."
    assert payload["action"] == {
        "command": "client.add_note",
        "args": [{"label": "Текст", "value": "Приёмка перенесена"}],
    }
    assert payload["blocker"] is None


async def test_propose_replayed_with_the_same_run_id_returns_the_first_action(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Повтор гасится идемпотентностью: второй строки в ленте не появляется.

    Ключ — ``run_id``, потому что повторно доезжает именно ХОД: краш между
    записью предложения и простановкой исхода оставляет ход незакрытым, и
    перезапуск доходит до записи снова.
    """
    client_id = seed_client(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)
    run_id = uuid.uuid4()
    bus = CommandBus(database)

    first = await bus.execute(a_proposal(client_id, run_id), actor, idempotency_key=str(run_id))
    second = await bus.execute(a_proposal(client_id, run_id), actor, idempotency_key=str(run_id))

    assert first.replayed is False
    assert second.replayed is True, "повтор обязан вернуть прошлый исход, а не выполниться"
    assert second.action_id == first.action_id
    assert len(feed_rows(owner, domain.tenant_id, client_id)) == 1, (
        "повтор доставки завёл вторую строку об одном предложении"
    )


# ---------------------------------------------------------------------------
# Задача 2: номер окна → span_id, два рубежа, отказ хода ЦЕЛИКОМ
# ---------------------------------------------------------------------------


def a_span(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    quote: str = "…готовы сдвинуть приёмку на две недели…",
    source_id: uuid.UUID | None = None,
    ord_: int = 1,
    chunker_version: str = "2",
) -> uuid.UUID:
    """Фрагмент источника, принадлежащий карточке ``subject_id``.

    ``subject_id`` — карточка, а не контактное лицо: с ревизии ``0008`` это
    ключ скоупа фрагмента и предмет RESTRICTIVE-политики ``visibility``.
    """
    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'interaction', %s, %s, %s, %s, 'observed', 0, %s, %s, %s)",
        (
            span_id,
            tenant_id,
            source_id or uuid.uuid4(),
            ord_,
            chunker_version,
            subject_id,
            len(quote),
            quote,
            quote,
        ),
    )
    return span_id


@pytest.fixture
def foreign_tenant(owner: psycopg.Connection[TupleRow], migrated_db: str) -> Iterator[uuid.UUID]:
    """Второй тенант в том же кластере. Убирается за собой.

    Нужен для утверждения, которое на одном тенанте недоказуемо: фрагмент
    ЧУЖОГО тенанта не «отклоняется проверкой», а не существует для запроса —
    его отфильтровала политика ``tenant_isolation`` до того, как строку увидел
    ``where``.
    """
    tenant_id = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"foreign-{tenant_id.hex[:12]}", "Соседний контур"),
    )
    yield tenant_id
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("delete from public.content_span where tenant_id = %s", (tenant_id,))
        conn.execute("delete from app.agent_run where tenant_id = %s", (tenant_id,))
        conn.execute("delete from app.tenant where id = %s", (tenant_id,))


def a_neighbour_client(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Вторая карточка ТОГО ЖЕ тенанта.

    Заводится здесь, а не ``seed_client``-ом: у того ИНН фиксирован, а
    уникальность ``client_tenant_inn_uq`` — per-tenant (правило фазы 1), поэтому
    вторая карточка обязана иметь свой ИНН.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            contour.tenant_id,
            "ООО «Южный Стандарт»",
            "Южный Стандарт",
            "7736050003",
            contour.admin.user_id,
        ),
    )
    return client_id


def facts_of(*refs: int) -> list[dict[str, Any]]:
    """Сырые факты в форме, которую отдаёт модель под грамматикой стадии C."""
    return [{"ref": ref, "claim": f"утверждение по фрагменту {ref}"} for ref in refs]


async def test_marker_numbers_resolve_to_the_span_ids_of_the_window(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Номер окна разворачивается в адрес фрагмента ТОЙ ЖЕ картой, что у ASK.

    Проверяется соответствие позиций: второй номер обязан привести ко второму
    источнику окна, а не к первому. Узел на одном фрагменте был бы зелен и при
    нумерации с нуля, и при карте, которая всегда отдаёт первый элемент.
    """
    from corecrm.app.agent.explanation import resolve_facts

    client_id = seed_client(owner, domain)
    first = a_span(owner, domain.tenant_id, client_id, quote="первый фрагмент")
    second = a_span(owner, domain.tenant_id, client_id, quote="второй фрагмент", ord_=2)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        facts = await resolve_facts(uow, facts_of(2, 1), [str(first), str(second)], (client_id,))

    assert [fact.span_id for fact in facts] == [second, first]
    assert [fact.claim for fact in facts] == [
        "утверждение по фрагменту 2",
        "утверждение по фрагменту 1",
    ]


async def test_a_repeated_marker_lands_in_the_facts_as_many_times_as_it_came(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Дубликат номера — не ошибка: модель вправе сослаться на фрагмент дважды.

    Узел фиксирует ПОВЕДЕНИЕ, а не догадку: молчаливая дедупликация выбросила бы
    второе утверждение о том же фрагменте, а это разные утверждения.
    """
    from corecrm.app.agent.explanation import resolve_facts

    client_id = seed_client(owner, domain)
    span_id = a_span(owner, domain.tenant_id, client_id)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        facts = await resolve_facts(uow, facts_of(1, 1), [str(span_id)], (client_id,))

    assert [fact.span_id for fact in facts] == [span_id, span_id]


async def test_a_span_that_disappeared_refuses_the_whole_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Исчезнувший фрагмент отклоняет ход ЦЕЛИКОМ, а не выбрасывает факт.

    Это второй рубеж, и он ловит не галлюцинацию (первый рубеж — грамматика,
    номер вне окна непредставим), а рассогласование окна с базой: переиндексация
    между упаковкой окна и записью предложения.
    """
    from corecrm.app.agent.explanation import ExplanationUnverifiable, resolve_facts

    client_id = seed_client(owner, domain)
    alive = a_span(owner, domain.tenant_id, client_id)
    vanished = uuid.uuid4()
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        with pytest.raises(ExplanationUnverifiable) as refusal:
            await resolve_facts(uow, facts_of(1, 2), [str(alive), str(vanished)], (client_id,))

    assert "целиком" in str(refusal.value), (
        f"отказ обязан назвать, что отклонён ход, а не факт: {refusal.value}"
    )
    assert str(vanished) not in str(refusal.value), (
        "текст отказа называет ЧИСЛА, а не идентификаторы: иначе сообщение об "
        "ошибке становится оракулом существования фрагментов"
    )


async def test_a_span_of_a_neighbour_client_of_the_same_tenant_refuses_the_whole_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Фрагмент СОСЕДНЕЙ карточки того же тенанта отклоняется ОТДЕЛЬНЫМ рубежом.

    Такой фрагмент существует и виден агенту (его транзакция идёт в scope
    ``tenant``, D-19), то есть проверку «существует» он проходит. Сослаться на
    него значит показать в карточке одного клиента цитату из переписки другого —
    межклиентская утечка внутри тенанта. Ловит её только сравнение ``subject_id``
    с клиентом хода.
    """
    from corecrm.app.agent.explanation import ExplanationUnverifiable, resolve_facts

    client_id = seed_client(owner, domain)
    neighbour_id = a_neighbour_client(owner, domain)
    neighbour_span = a_span(owner, domain.tenant_id, neighbour_id, quote="чужая переписка")
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)

    # Канарейка предпосылки: фрагмент соседа агенту ВИДЕН. Без неё узел был бы
    # зелен и от того, что политика видимости скрыла строку, — то есть проверял
    # бы не тот рубеж, чьё имя носит.
    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        cursor = await uow.execute(
            "select subject_id from public.content_span where id = %s", (str(neighbour_span),)
        )
        seen = await cursor.fetchone()
    assert seen is not None, "фрагмент соседа не виден агенту — узел проверяет не тот рубеж"
    assert str(seen[0]) == str(neighbour_id)

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        with pytest.raises(ExplanationUnverifiable) as refusal:
            await resolve_facts(uow, facts_of(1), [str(neighbour_span)], (client_id,))

    assert "другого субъекта" in str(refusal.value), (
        f"отказ обязан отличать чужого субъекта от исчезнувшего: {refusal.value}"
    )


async def test_a_span_of_another_tenant_refuses_the_whole_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    foreign_tenant: uuid.UUID,
) -> None:
    """Фрагмент чужого тенанта попадает в тот же отказ — но по ДРУГОЙ причине.

    Он не «не этого клиента», он не существует для запроса вовсе: строку
    отфильтровала политика ``tenant_isolation``. Различие названо узлом
    отдельно, потому что рубежей два и снимаются они по-разному.
    """
    from corecrm.app.agent.explanation import ExplanationUnverifiable, resolve_facts

    client_id = seed_client(owner, domain)
    outsider = a_span(owner, foreign_tenant, uuid.uuid4(), quote="чужой контур")
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)

    # Строка ЕСТЬ — это видно владельцу, обходящему политики.
    exists = owner.execute(
        "select 1 from public.content_span where id = %s", (outsider,)
    ).fetchone()
    assert exists is not None, "фрагмент чужого тенанта не создан — узел проверял бы пустоту"

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        with pytest.raises(ExplanationUnverifiable) as refusal:
            await resolve_facts(uow, facts_of(1), [str(outsider)], (client_id,))

    assert "не разрешилось" in str(refusal.value), (
        "чужой тенант обязан выглядеть как «не нашлось», а не как «чужой субъект»: "
        f"иначе отказ раскрывает существование строки. Видно: {refusal.value}"
    )


def test_the_blocker_of_unverifiable_facts_is_a_dictionary_key() -> None:
    """``blocker`` — ключ ЗАКРЫТОГО словаря, а не свободный текст.

    Значение уезжает в ``app.agent_run.blocker``, чей CHECK перечисляет восемь
    ключей (ревизия ``0014``), и его же переводит интерфейс. Свободный текст в
    этом поле означал бы либо падение вставки, либо непереведённую строку.
    """
    from corecrm.app.agent.explanation import UNVERIFIED_FACT, ExplanationUnverifiable

    assert ExplanationUnverifiable.blocker == "unverified_fact"
    assert ExplanationUnverifiable("что угодно").blocker == UNVERIFIED_FACT


# ---------------------------------------------------------------------------
# Задача 3: проекция ленты — обоснование и версии хода в FeedItem
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Letter:
    """Письмо-триггер: строка ``public.interaction`` и её запись ленты."""

    interaction_id: uuid.UUID
    subject: str
    occurred_at: datetime


def a_letter(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    *,
    subject: str = "Сроки приёмки этапа 2",
) -> Letter:
    """Письмо и его запись ленты — источник, из которого читается провенанс.

    Строка ленты нужна не для красоты: адрес фрагмента разрешается ЧЕРЕЗ неё
    (``_SPAN_SQL``), поэтому «где» и «когда» у факта берутся у записи-источника,
    а не у самого фрагмента.
    """
    interaction_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(minutes=5)
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (
            interaction_id,
            contour.tenant_id,
            client_id,
            occurred_at,
            subject,
            "Готовы сдвинуть приёмку на две недели и подписать допсоглашение.",
        ),
    )
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', null, 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            client_id,
            occurred_at,
            interaction_id,
            subject,
            "Готовы сдвинуть приёмку на две недели.",
        ),
    )
    return Letter(interaction_id=interaction_id, subject=subject, occurred_at=occurred_at)


def a_run(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    client_id: uuid.UUID | None,
    actor_id: uuid.UUID,
    seconds: float | None = 3,
    model_file: str = "GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
    engine_version: str = "0.2.1",
    prompt_sha256: str = "a" * 64,
) -> None:
    """Строка хода с колонками версий — то, чем AUDIT-03 отвечается запросом."""
    started_at = datetime.now(UTC) - timedelta(minutes=1)
    finished_at = None if seconds is None else started_at + timedelta(seconds=seconds)
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, trigger_event_id, client_id, actor_id, started_at, finished_at,"
        "  outcome, model_file, engine_version, prompt_sha256, prompt_version)"
        " values (%s, %s, %s, %s, %s, %s, %s, 'proposed', %s, %s, %s, 'agent-1')",
        (
            run_id,
            tenant_id,
            uuid.uuid4(),
            client_id,
            actor_id,
            started_at,
            finished_at,
            model_file,
            engine_version,
            prompt_sha256,
        ),
    )


def human_actor(contour: Contour) -> Actor:
    """Человек контура — тот, кто ЧИТАЕТ ленту.

    Лента читается человеком, а не агентом: проекция обязана работать в scope
    ``user``, под RESTRICTIVE-политикой видимости. Прочитанная агентом (scope
    ``tenant``), она была бы зелена и на строке, которой человек не видит.
    """
    return Actor(
        kind="human",
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(),
    )


class CountingUow:
    """Обёртка транзакции, считающая обращения к БД.

    Счётчика в существующих узлах ленты нет, поэтому он заводится здесь и
    ровно на один вопрос: не растёт ли число запросов страницы с числом строк
    хода. Обёртка ничего не меняет в поведении — она пересчитывает вызовы и
    передаёт их дальше.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.queries = 0

    async def execute(self, query: Any, params: Any = None) -> Any:
        self.queries += 1
        return await self._inner.execute(query, params)


async def propose(
    database: Database,
    domain: Contour,
    agent_user: uuid.UUID,
    client_id: uuid.UUID,
    run_id: uuid.UUID,
    **overrides: Any,
) -> None:
    """Записать предложение ЧЕРЕЗ ШИНУ — единственного писателя ленты."""
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, RECORD)
    await CommandBus(database).execute(
        a_proposal(client_id, run_id, **overrides), actor, idempotency_key=str(run_id)
    )


async def read_feed(database: Database, domain: Contour, client_id: uuid.UUID) -> HistoryPage:
    async with database.unit_of_work(human_actor(domain)) as uow:
        return await history_feed(uow, ClientId(client_id))


def only_turn(page: HistoryPage) -> FeedItem:
    """Единственная строка хода на странице."""
    turns = [item for item in page.items if item.source_kind == "agent_run"]
    assert len(turns) == 1, f"строк хода на странице {len(turns)}, а ожидалась одна"
    return turns[0]


async def test_the_feed_row_of_a_turn_carries_the_explanation(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """AUDIT-07 как ДАННЫЕ: факты со ссылками, вывод и действие в одной записи.

    Каждый факт несёт три сегмента провенанса («где · когда · чем») и цитату —
    те же, которыми ASK показывает первоисточник. Второго резолвера цитат не
    заводится: адрес разрешается через запись ленты, а не сам по себе.
    """
    client_id = seed_client(owner, domain)
    letter = a_letter(owner, domain, client_id)
    span_id = a_span(
        owner,
        domain.tenant_id,
        client_id,
        source_id=letter.interaction_id,
        quote="…готовы сдвинуть приёмку на две недели…",
        chunker_version="2",
    )
    run_id = uuid.uuid4()
    await propose(
        database,
        domain,
        agent_user,
        client_id,
        run_id,
        facts=[Fact(span_id=span_id, claim="Клиент просит сдвинуть приёмку")],
    )

    turn = only_turn(await read_feed(database, domain, client_id))

    assert turn.record_class == "derived"
    assert turn.actor.kind == "agent"
    assert turn.changes == [], (
        "блок «было → стало» у предложения не используется вовсе (P5-15): "
        "«стало» о том, чего не стало, — прямая неправда в проверяемой записи"
    )
    assert turn.group_id is None, "тред-ключ занят JWZ-группой письма (CHAN-04)"

    view = turn.agent_run
    assert view is not None, "строка хода приехала без обоснования"
    assert view.outcome == "proposed"
    assert view.trigger_subject == letter.subject
    assert view.inference == "Клиент согласовал перенос приёмки, документ подписан."
    assert view.blocker is None

    assert len(view.facts) == 1
    fact = view.facts[0]
    assert fact.span_id == span_id, "адрес первоисточника обязан доехать до интерфейса"
    assert fact.claim == "Клиент просит сдвинуть приёмку"
    assert fact.quote == "…готовы сдвинуть приёмку на две недели…"
    assert fact.where == letter.subject
    assert fact.when == letter.occurred_at
    assert fact.chunker_version == "2"

    assert view.action is not None
    assert view.action.command == "client.add_note"
    assert [(arg.label, arg.value) for arg in view.action.args] == [("Текст", "Приёмка перенесена")]


async def test_the_feed_row_of_a_turn_carries_the_versions_of_the_turn(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """AUDIT-03 запросом: модель, промпт, версия движка и длительность — в строке.

    ``duration_ms`` считает СЕРВЕР из ``finished_at - started_at`` (UI-SPEC Q6):
    арифметика по двум меткам в браузере зависела бы от часового пояса.
    """
    client_id = seed_client(owner, domain)
    letter = a_letter(owner, domain, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id, source_id=letter.interaction_id)
    run_id = uuid.uuid4()
    await propose(
        database,
        domain,
        agent_user,
        client_id,
        run_id,
        facts=[Fact(span_id=span_id, claim="Клиент просит сдвинуть приёмку")],
    )
    a_run(
        owner,
        domain.tenant_id,
        run_id,
        client_id=client_id,
        actor_id=agent_user,
        seconds=3,
    )

    view = only_turn(await read_feed(database, domain, client_id)).agent_run

    assert view is not None
    assert view.model_file == "GigaChat3.1-10B-A1.8B-q4_K_M.gguf"
    assert view.engine_version == "0.2.1"
    assert view.prompt_sha256 == "a" * 64
    assert view.duration_ms == 3000, f"длительность считает сервер, а посчитано {view.duration_ms}"


async def test_rows_of_other_kinds_carry_no_agent_run(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """У письма поля хода нет — ``None`` вложенной модели, а не дюжина пустых.

    Утверждение про ОТСУТСТВИЕ проверяется на странице, где ход тоже есть:
    иначе узел был бы зелен и при проекции, которая не собирает ход никогда.
    """
    client_id = seed_client(owner, domain)
    letter = a_letter(owner, domain, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id, source_id=letter.interaction_id)
    await propose(
        database,
        domain,
        agent_user,
        client_id,
        uuid.uuid4(),
        facts=[Fact(span_id=span_id, claim="Клиент просит сдвинуть приёмку")],
    )

    page = await read_feed(database, domain, client_id)
    letters = [item for item in page.items if item.source_kind == "interaction"]

    assert letters, "письма на странице нет — узел проверял бы пустоту"
    assert all(item.agent_run is None for item in letters)
    assert only_turn(page).agent_run is not None


async def test_a_turn_whose_run_row_is_invisible_keeps_its_feed_row(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    foreign_tenant: uuid.UUID,
) -> None:
    """Строка хода не видна — версии пусты, а ЛЕНТА НЕ ПАДАЕТ.

    Соединение с ``app.agent_run`` — левое намеренно: строка ленты бессрочна и
    самодостаточна, а строка хода живёт в служебной схеме и закрыта своей
    тенант-политикой. Внутреннее соединение потеряло бы запись истории из-за
    отсутствующей служебной строки — то есть лента переставала бы показывать
    то, что произошло.
    """
    client_id = seed_client(owner, domain)
    letter = a_letter(owner, domain, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id, source_id=letter.interaction_id)
    run_id = uuid.uuid4()
    await propose(
        database,
        domain,
        agent_user,
        client_id,
        run_id,
        facts=[Fact(span_id=span_id, claim="Клиент просит сдвинуть приёмку")],
    )
    # Ход с ТЕМ ЖЕ идентификатором живёт в ЧУЖОМ тенанте: строка есть, но
    # тенант-политика её не отдаёт — ровно то состояние, которое обязано
    # оставлять ленту работоспособной.
    a_run(
        owner,
        foreign_tenant,
        run_id,
        client_id=None,
        actor_id=uuid.uuid4(),
        model_file="чужой контур",
    )
    exists = owner.execute(
        "select 1 from app.agent_run where id = %s and tenant_id = %s",
        (run_id, foreign_tenant),
    ).fetchone()
    assert exists is not None, "ход чужого тенанта не создан — узел проверял бы пустоту"

    view = only_turn(await read_feed(database, domain, client_id)).agent_run

    assert view is not None, "строка ленты обязана остаться и без видимого хода"
    assert view.outcome == "proposed", "обоснование живёт в payload и от JOIN не зависит"
    assert view.model_file is None, "версии чужого хода не имеют права протечь"
    assert view.duration_ms is None


async def test_the_number_of_queries_does_not_grow_with_the_number_of_turns(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Страница ленты — горячий запрос: цитаты берутся ОДНИМ запросом на страницу.

    Запрос на каждый факт (или на каждую строку хода) превращает открытие
    карточки в N+1 — тот самый отказ, ради невыдачи которого лента вообще
    построена на курсоре и без счётчиков (T-05-05-06).
    """
    client_id = seed_client(owner, domain)
    letter = a_letter(owner, domain, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id, source_id=letter.interaction_id)
    fact = [Fact(span_id=span_id, claim="Клиент просит сдвинуть приёмку")]

    await propose(database, domain, agent_user, client_id, uuid.uuid4(), facts=fact)
    async with database.unit_of_work(human_actor(domain)) as uow:
        counter = CountingUow(uow)
        one = await history_feed(counter, ClientId(client_id))
        queries_for_one = counter.queries

    for _ in range(19):
        await propose(database, domain, agent_user, client_id, uuid.uuid4(), facts=fact)
    async with database.unit_of_work(human_actor(domain)) as uow:
        counter = CountingUow(uow)
        twenty = await history_feed(counter, ClientId(client_id))
        queries_for_twenty = counter.queries

    assert len([item for item in one.items if item.source_kind == "agent_run"]) == 1
    assert len([item for item in twenty.items if item.source_kind == "agent_run"]) == 20
    assert queries_for_twenty == queries_for_one, (
        f"страница с 20 ходами сделала {queries_for_twenty} запросов против "
        f"{queries_for_one} на одном: цитаты читаются не батчем"
    )
    assert all(
        item.agent_run is not None and item.agent_run.facts[0].quote
        for item in twenty.items
        if item.source_kind == "agent_run"
    ), "батч обязан наполнить цитатами ВСЕ строки хода, а не первую"
