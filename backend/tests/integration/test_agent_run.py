"""Сквозной якорь фазы 5: письмо клиента стало ПРЕДЛОЖЕНИЕМ в его ленте.

**Маркера ожидаемого падения здесь больше нет, и это событие фазы.** Он стоял с плана
05-01 с именем плана-снимателя в тексте причины: пока ход не собран, узел был
красен ОЖИДАЕМО; как только ход собрался, ``strict=True`` уронил бы полосу на
``XPASS``, заставив маркер снять. Так и вышло — снял его план 05-07, тот самый,
который назван в причине. Протухнуть якорь не мог: ни «почти собрали и забыли»,
ни «собрали и не заметили» не остаются незамеченными числом.

**Что в этой полосе настоящее и что двойник — сказано вслух.** Настоящие:
Postgres с RLS, шина команд со всеми восемью шагами и обоими предикатами
агента, роль ``agent`` с продуктовым набором прав (одна capability), лента,
таблица ходов, обе транзакции и окно между ними. Двойники ровно два — индекс и
модель, то есть всё, что ходит по сети и стоит ≈76 с на ход. Точность модели на
русских кейсах меряет отдельная полоса (спайк S4), и она про другое.

**Порядок рубежей в бою обратный написанному в шине, и полоса идёт БОЕВЫМ.**
Права агента не дописываются: у роли ``agent`` их ровно одно
(``agent_run:record``), поэтому доменная команда отклоняется ``Forbidden`` — до
shadow дело не доходит. Ход обязан быть зелен именно так.

Остальные узлы файла — про ревизию ``0014``: дедуп хода живёт в БД и переживает
рестарт (AGENT-10), колонки версий существуют и отвечают AUDIT-03 запросом,
словари исхода и причины остановки замкнуты ровно теми ключами, которые
переводит UI. Они зелены с момента применения ревизии.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.agent import loop as loop_module
from corecrm.app.agent.explanation import MAX_INFERENCE, Fact
from corecrm.app.agent.loop import (
    AgentDeps,
    Outcome,
    Trigger,
    reconcile_stale_runs,
    run_agent_turn,
)
from corecrm.app.bus import CommandBus
from corecrm.app.commands.agent_propose import AgentPropose
from corecrm.app.defaults import capabilities_of
from corecrm.app.ports import Decision, DecisionRequest, RawExplanation, Window
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Версии, которыми двойник модели подписывает ответ. Литералы полосы, а не
#: продуктовые константы: AUDIT-03 проверяется тем, что записанное ЧИТАЕТСЯ
#: ОБРАТНО, а не тем, что совпало с чем-то ещё в дереве.
MODEL_FILE = "GigaChat3.1-10B-A1.8B-q4_K_M.gguf"
ENGINE_VERSION = "0.2.1"

#: Закрытый словарь причин остановки — ровно те ключи, которые переводит UI
#: (``05-UI-SPEC.md`` и ``06-UI-SPEC.md``, § «Причины остановки»). Восемь, а не
#: семь: шестой бюджет хода — cooldown на сущность (AGENT-09,
#: ``REQUIREMENTS.md``), и он терялся при планировании молча. Девять, а не
#: восемь: ``answer_unusable`` — ход, у которого ответ модели не уложился в
#: форму бессрочной записи (ревизия ``0015``); до неё такой ход не закрывался
#: вовсе. **Тринадцать, а не девять** (ревизия ``0018``): право записи, выданное
#: агенту фазой 6, делает живыми три класса отказа, которых раньше не бывало, —
#: ``domain_rejected`` (обработчик отказал по состоянию домена; до фазы 6 shadow
#: резал исполнение раньше обработчика), ``gated`` (политика тенанта сказала
#: «спрашивает» — ШТАТНЫЙ исход, а не ошибка) и ``policy_denied`` (политика
#: сказала «не делает»). Четвёртый, ``not_confident``, — «полная автономия, но
#: обоснование неполно» (план ``06-08``); от ``gated`` он отделён потому, что
#: причина у них разная, а слитый ключ теряет ответ на «почему человек это
#: увидел». Узел ниже держит обе половины: каждый ключ принимается, посторонний
#: отвергается.
BLOCKERS = (
    "budget_model",
    "budget_commands",
    "budget_time",
    "cooldown",
    "depth",
    "unverified_fact",
    "out_of_scope",
    "model_down",
    "answer_unusable",
    "domain_rejected",
    "gated",
    "policy_denied",
    "not_confident",
)

#: Замкнутый словарь исхода. ``nothing_to_do`` строк ленты не порождает вовсе
#: (P5-08), но исходом остаётся: ход, у которого нечего предложить, обязан
#: закрыться, а не остаться открытым.
OUTCOMES = ("proposed", "escalated", "nothing_to_do")

#: Колонки версий. Их существование и есть ответ AUDIT-03 запросом, а не чтением
#: логов: «какая модель и какой промпт действовали» спрашивается у строки хода.
VERSION_COLUMNS = ("model_file", "engine_version", "prompt_sha256", "prompt_version")

#: Идентификатор, который ЖИВАЯ модель выдала дважды подряд, детерминированно,
#: на безобидном кейсе из ``FEW_SHOT`` (проба 3 верификации фазы: холодный
#: прогон 298.8 с и тёплый 51.7 с, оба — ``client.update_fields`` с этим самым
#: uuid). В промпте его нет: ``render_prompt`` не кладёт идентификатора карточки
#: вовсе, и модель его СОЧИНЯЕТ. Двойник обязан отвечать так же — см. докстроку
#: :class:`StubDecision`.
PLACEHOLDER_CLIENT_ID = "12345678-abcd-1234-abcd-123456789abc"


def _letter(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> uuid.UUID:
    """Входящее письмо клиента — то, с чего начинается ход агента."""
    interaction_id = uuid.uuid4()
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (
            interaction_id,
            tenant_id,
            client_id,
            datetime.now(UTC) - timedelta(minutes=5),
            "Сроки приёмки этапа 2",
            "Готовы сдвинуть приёмку на две недели и подписать допсоглашение.",
        ),
    )
    return interaction_id


def _card_of(conn: psycopg.Connection[TupleRow], client_id: uuid.UUID) -> tuple[Any, ...]:
    """Шесть ключей ядра карточки — ДОМЕННОЕ состояние, а не лог о нём.

    «Агент изменил карточку» и «агент записал, что изменил карточку» — разные
    утверждения, и первое проверяется только чтением ``public.client``.
    Колонки перечислены в порядке ``CORE_FIELDS``.
    """
    row = conn.execute(
        "select legal_name, short_name, inn, kpp, ogrn, legal_address"
        "  from public.client where id = %s",
        (client_id,),
    ).fetchone()
    assert row is not None, "карточка исчезла — сравнивать нечего"
    return tuple(row)


def _counts(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Снимок доменных таблиц: агент фазы 5 не имеет права сдвинуть ни одну."""
    snapshot: dict[str, int] = {}
    for table in ("public.client", "public.note", "public.interaction"):
        row = conn.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
        ).fetchone()
        assert row is not None
        snapshot[table] = int(row[0])
    return snapshot


# ---------------------------------------------------------------------------
# Контур хода: НАСТОЯЩАЯ шина на настоящей БД; двойники — только там, где сеть
# ---------------------------------------------------------------------------

app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user


@pytest.fixture(autouse=True)
def _settings_cache_is_clean() -> Iterator[None]:
    """Умолчание полосы — shadow ВКЛЮЧЁН, как в контуре без настройки."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@dataclass
class StubRetrieval:
    """Индекс-двойник: отдаёт адреса, которые узел сам положил в базу.

    Настоящий индекс живёт в воркере, ходит по HTTP и требует поднятой модели;
    предмет якоря — не он. Двойник отдаёт РОВНО то, что отдал бы индекс:
    ``ref_id`` и ничего кроме — цитаты резолвит петля через ``content_span``,
    и именно эта половина здесь настоящая.
    """

    refs: tuple[str, ...] = ()

    async def window(
        self,
        *,
        tenant_id: uuid.UUID,
        client_id: uuid.UUID,
        question: str,
        limit: int,
        chain_ids: Sequence[str] | None = None,
    ) -> Window:
        return Window(refs=self.refs)


@dataclass
class StubDecision:
    """Модель-двойник: три стадии, отвечающие как отвечал бы порт решений.

    Ход стоит ≈76 с на живой модели, и его ответ не воспроизводим при
    ``temperature`` > 0 — якорь фазы не имеет права зависеть ни от того ни от
    другого. Что модель ДЕЙСТВИТЕЛЬНО отвечает на русских кейсах, меряет
    отдельная полоса (спайк S4, план 05-17), и она про точность, а не про форму.

    **Двойник обязан отвечать так, как отвечает живая модель, — и до плана
    05-18 он отвечал иначе.** Он подставлял в аргументы ВЕРНЫЙ идентификатор
    карточки хода, которого живая модель не знает: ``render_prompt`` не кладёт
    его в промпт вовсе (проба 1 верификации фазы: ноль uuid-образных токенов),
    а грамматика стадии B требует от модели сгенерировать строку uuid свободно.
    Двойник, кладущий верный идентификатор, проверяет автомат НА ВХОДЕ, которого
    в бою не бывает, — и именно поэтому дефект класса «промпт не даёт модели
    того, без чего ход не завершается» был невидим шестнадцати планам подряд:
    полоса была слепа к нему ПО ПОСТРОЕНИЮ, а не по невнимательности.

    Умолчание теперь — :data:`PLACEHOLDER_CLIENT_ID`, замеренный ответ живой
    модели. Якорь фазы зелен потому, что работает подстановка петли, а не
    потому, что двойник знал ответ.
    """

    name: str = "client.add_note"
    arguments: Mapping[str, Any] | None = None

    #: Явная опция для узлов, которым нужен «идеальный» ответ модели. Умолчанием
    #: НЕ является: по умолчанию двойник называет
    #: :data:`PLACEHOLDER_CLIENT_ID` — то, что называет живая модель.
    client_id: uuid.UUID | None = None
    facts: tuple[Mapping[str, Any], ...] = (
        {"ref": 1, "claim": "Клиент просит сдвинуть приёмку на две недели"},
    )
    inference: str = "Просьба о переносе срока — стоит зафиксировать в карточке."
    calls: int = 0

    async def choose(self, request: DecisionRequest) -> Decision:
        self.calls += 1
        arguments = self.arguments
        if arguments is None:
            arguments = {
                # Живая модель называет ВЫДУМАННЫЙ идентификатор; узел, которому
                # нужен «идеальный» ответ, задаёт `client_id` явно.
                "client_id": PLACEHOLDER_CLIENT_ID
                if self.client_id is None
                else str(self.client_id),
                "body": "Клиент просит сдвинуть приёмку на две недели.",
            }
        return Decision(
            name=self.name,
            arguments=arguments,
            model_file=MODEL_FILE,
            engine_version=ENGINE_VERSION,
        )

    async def explain(self, request: DecisionRequest) -> RawExplanation:
        self.calls += 1
        return RawExplanation(
            facts=self.facts,
            inference=self.inference,
            proposed_action=self.name,
            model_file=MODEL_FILE,
            engine_version=ENGINE_VERSION,
        )


def a_span(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    quote: str = "…готовы сдвинуть приёмку на две недели и подписать допсоглашение…",
) -> uuid.UUID:
    """Фрагмент источника, принадлежащий карточке ``subject_id``.

    ``subject_id`` — карточка, а не контактное лицо: с ревизии ``0008`` это ключ
    скоупа фрагмента и предмет RESTRICTIVE-политики ``visibility``.
    """
    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'interaction', %s, 1, '2', %s, 'observed', 0, %s, %s, %s)",
        (span_id, tenant_id, uuid.uuid4(), subject_id, len(quote), quote, quote),
    )
    return span_id


def a_card(
    conn: psycopg.Connection[TupleRow], contour: Contour, name: str = "Соседняя организация"
) -> uuid.UUID:
    """Ещё одна карточка того же тенанта — БЕЗ ИНН.

    ``test_bus.seed_client`` фиксирует ИНН литералом, и второй его вызов в одном
    тенанте падает на ``client_tenant_inn_uq``. Узлу «чужая карточка» нужна
    именно ВТОРАЯ настоящая карточка, поэтому у неё свой писатель.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, contour.admin.user_id),
    )
    return client_id


def deps_for(
    bus: CommandBus,
    agent_id: uuid.UUID,
    refs: Sequence[uuid.UUID],
    *,
    decision: StubDecision | None = None,
) -> tuple[AgentDeps, StubDecision]:
    """Зависимости хода с ПРОДУКТОВЫМ набором прав роли ``agent``.

    Права не дописываются: у роли ``agent`` их ровно одно (``agent_run:record``,
    ревизия ``0014``), и поэтому доменная команда отклоняется ``Forbidden``
    ДО shadow — тот самый порядок рубежей, который в бою обратный написанному в
    шине. Ход обязан быть зелен именно с этим набором, а не с дописанным.
    """
    port = decision or StubDecision()
    return (
        AgentDeps(
            bus=bus,
            retrieval=StubRetrieval(refs=tuple(str(ref) for ref in refs)),
            decision=port,
            actor_id=agent_id,
        ),
        port,
    )


def a_trigger(contour: Contour, client_id: uuid.UUID, interaction_id: uuid.UUID) -> Trigger:
    return Trigger(
        tenant_id=contour.tenant_id,
        client_id=client_id,
        interaction_id=interaction_id,
        trigger_event_id=interaction_id,
    )


def feed_rows(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Строки ленты о ходе агента — то, что человек увидит в карточке."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, record_class, actor_kind, tool, payload"
            "  from public.history_event"
            " where tenant_id = %s and client_id = %s and source_kind = 'agent_run'"
            " order by id",
            (tenant_id, client_id),
        )
    ]


def run_row(conn: psycopg.Connection[TupleRow], run_id: uuid.UUID | str) -> tuple[Any, ...] | None:
    row = conn.execute(
        "select outcome, blocker, finished_by, model_file, engine_version,"
        "       prompt_sha256, prompt_version, llm_calls, commands_tried"
        "  from app.agent_run where id = %s::uuid",
        (str(run_id),),
    ).fetchone()
    return None if row is None else tuple(row)


async def a_finished_turn(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    *,
    decision: StubDecision | None = None,
) -> tuple[Trigger, AgentDeps, uuid.UUID, StubDecision]:
    """Подготовить контур одного хода: клиент, письмо, фрагмент, зависимости."""
    client_id = test_bus.seed_client(owner, domain)
    interaction_id = _letter(owner, domain.tenant_id, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id)
    # Карточка двойнику НЕ сообщается: живая модель её не знает, и полоса,
    # сообщавшая её, была слепа к дефекту подстановки по построению.
    port = decision or StubDecision()
    deps, port = deps_for(CommandBus(database), agent_user, [span_id], decision=port)
    return a_trigger(domain, client_id, interaction_id), deps, client_id, port


# ---------------------------------------------------------------------------
# Сквозной якорь фазы. Маркера ожидаемого падения здесь БОЛЬШЕ НЕТ: снял 05-07.
# ---------------------------------------------------------------------------


async def test_a_letter_becomes_a_proposal_in_the_feed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Happy-path хода целиком, в терминах наблюдаемого (см. докстроку модуля)."""
    trigger, deps, client_id, _ = await a_finished_turn(domain, owner, database, agent_user)
    # Снимок берётся ПОСЛЕ подготовки и ДО хода: предмет утверждения — что домен
    # не сдвинул ХОД, а не что в контуре пусто.
    before = _counts(owner, domain.tenant_id)

    outcome = await run_agent_turn(trigger, deps)
    assert outcome is Outcome.PROPOSED

    # 1. Строка ленты: ровно одна, класс записи — вывод, актор — агент.
    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, f"ход обязан оставить ровно одну строку ленты, а оставил {len(feed)}"
    _, record_class, actor_kind, tool, payload = feed[0]
    assert record_class == "derived", "предложение агента — вывод, а не наблюдение"
    assert actor_kind == "agent"
    # `tool` НАЗЫВАЕТ команду, и прежнее утверждение «tool is None» здесь снято
    # осознанно (вход, оставленный планом 05-05). `tool` — это «чем сделана
    # запись», а запись предложения сделана командой `agent.propose`; заводить
    # ради неё исключение в ЕДИНСТВЕННОМ писателе ленты значило бы менять шину
    # под одну команду. Четвёртый сегмент меты при этом не ломается: имя не
    # входит в `FEED_TOOLS`, и `toolLabel` падает на `FEED_SOURCES['agent_run']`
    # — «ход агента», ровно то, что и должно стоять.
    assert tool == PROPOSE_NAME, "запись предложения сделана командой, и мета это называет"

    # 2. Полезная нагрузка: факты со ссылками, вывод, предложенная команда.
    assert isinstance(payload, dict)
    run_id = payload.get("run_id")
    assert run_id, "строка ленты обязана называть ход, которым она порождена"
    facts: list[dict[str, Any]] = payload.get("facts") or []
    assert 1 <= len(facts) <= 3, "ноль фактов у предложения невозможен (решение владельца)"
    for fact in facts:
        assert fact.get("span_id"), "факт без адреса первоисточника в ленту не попадает"
    assert payload.get("inference"), "вывод обязателен"
    assert (payload.get("action") or {}).get("command"), "предложение обязано называть команду"

    # 3. Строка хода: исход и версии, которыми ход был сделан (AUDIT-03).
    run = run_row(owner, run_id)
    assert run is not None, "строка ленты ссылается на ход, которого нет"
    outcome_column, _, finished_by, model_file, _, prompt_sha256, prompt_version, *_ = run
    assert outcome_column == "proposed"
    assert finished_by == "loop"
    assert model_file and prompt_sha256 and prompt_version, (
        "AUDIT-03 отвечается запросом только если версии записаны ходом, а не логом"
    )

    # 4. Домен не сдвинулся: право записи агенту в этой фазе не выдано вовсе.
    assert _counts(owner, domain.tenant_id) == before, (
        "агент read-only: за ход не изменилась ни одна доменная таблица"
    )


async def test_a_neighbour_card_named_by_the_model_never_reaches_the_command(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """T-05-18-01 сквозным путём: модель назвала СУЩЕСТВУЮЩУЮ соседнюю карточку.

    Узел отличается от плейсхолдера тем, что вторая карточка НАСТОЯЩАЯ: она
    лежит в базе того же тенанта, видна агенту (его транзакция идёт в scope
    тенанта, ``D-19``) и прошла бы модель команды. Именно так выглядит вектор
    «тенант» полосы инъекций: письмо диктует идентификатор соседа, и до
    подстановки его удерживал только бюджет субъекта — то есть отказом хода,
    а не отказом адресовать чужую запись.

    Утверждаются три вещи разом: ход дошёл до предложения; лента несёт карточку
    ТРИГГЕРА; по соседней карточке не появилось ни строки ленты, ни строки
    журнала действий.
    """
    neighbour = a_card(owner, domain)
    trigger, deps, client_id, _ = await a_finished_turn(
        domain,
        owner,
        database,
        agent_user,
        decision=StubDecision(arguments={"client_id": str(neighbour), "body": "Записать соседу."}),
    )

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1
    args = {item["label"]: item["value"] for item in feed[0][4]["action"]["args"]}
    assert args["Карточка клиента"] == str(client_id), (
        "лента показывает не тот идентификатор, который ушёл бы в шину"
    )
    assert args["Карточка клиента"] != str(neighbour)

    assert feed_rows(owner, domain.tenant_id, neighbour) == [], (
        "по соседней карточке появилась строка ленты"
    )
    journal = [row for row in test_bus.journal(owner, domain) if str(row[4]) == str(neighbour)]
    assert journal == [], "по соседней карточке появилась строка журнала действий"


async def test_the_attempt_was_real_and_refused_by_the_bus(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Попытка доменной команды БЫЛА, и отклонила её шина, а не петля.

    Утверждается след, а не намерение: счётчик ``commands_tried`` хода вырос,
    а заметки в домене не появилось. «Петля не стала пробовать» и «шина
    отказала» дают одинаковый домен и разный счётчик — различить их можно
    только так.
    """
    trigger, deps, client_id, _ = await a_finished_turn(domain, owner, database, agent_user)
    notes_before = test_bus.count(owner, "public.note", domain.tenant_id)

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    run = run_row(owner, payload["run_id"])
    assert run is not None and run[-1] == 1, "попытка команды обязана быть посчитана"
    assert test_bus.count(owner, "public.note", domain.tenant_id) == notes_before


# ---------------------------------------------------------------------------
# Тотальность петли на НАСТОЯЩЕЙ шине: три класса отказа — три исхода
# ---------------------------------------------------------------------------

#: Права, которые агент получает волной 4 (ревизия ``0019``, ``app/defaults.py``).
#: Здесь они ДОПИСАНЫ в зависимости хода явно — тем же приёмом и по тому же
#: доводу, что ``agent_actor_with_caps`` в полосе shadow: предмет этих узлов —
#: ПРЕДИКАТ петли, а не набор прав. Узел, зависящий от данных прав, покраснел бы
#: не о том в тот день, когда права правят миграцией.
WRITE_CAPS = frozenset({"agent_run:record", "note:create", "client:update"})


def deps_with_write_rights(
    bus: CommandBus,
    agent_id: uuid.UUID,
    refs: Sequence[uuid.UUID],
    decision: StubDecision,
) -> AgentDeps:
    """Зависимости хода с ДОПИСАННЫМИ write-правами — см. :data:`WRITE_CAPS`."""
    return AgentDeps(
        bus=bus,
        retrieval=StubRetrieval(refs=tuple(str(ref) for ref in refs)),
        decision=decision,
        actor_id=agent_id,
        capabilities=WRITE_CAPS,
    )


async def a_turn_that_reaches_the_bus(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    decision: StubDecision,
) -> tuple[Trigger, AgentDeps, uuid.UUID]:
    """Контур хода, который ДОХОДИТ до предикатов шины: shadow снят, права есть.

    Снимаются РОВНО два рубежа и оба явно: переключатель процесса и набор прав.
    Политика тенанта НЕ трогается — её каждый узел ставит себе сам, потому что
    именно она здесь предмет.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = test_bus.seed_client(owner, domain)
    interaction_id = _letter(owner, domain.tenant_id, client_id)
    span_id = a_span(owner, domain.tenant_id, client_id)
    deps = deps_with_write_rights(CommandBus(database), agent_user, [span_id], decision)
    return a_trigger(domain, client_id, interaction_id), deps, client_id


def a_bad_tax_id_decision() -> StubDecision:
    """Решение модели, которое ОБРАБОТЧИК отвергнет по инварианту домена.

    ``INVALID_TAX_ID`` назван планом ``06-06`` примером доменного отказа
    наравне с ``ALREADY_ATTACHED`` и ``ALREADY_IN_QUEUE``. Карточку двойник
    называет ВЫДУМАННУЮ (:data:`PLACEHOLDER_CLIENT_ID`) — как живая модель;
    подставит верную петля.
    """
    return StubDecision(
        name="client.update_fields",
        arguments={"client_id": PLACEHOLDER_CLIENT_ID, "fields": {"inn": "123"}},
    )


async def test_a_turn_the_handler_refuses_is_closed_as_domain_rejected(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ ОБРАБОТЧИКА закрывает ход исходом, а не выходит наружу.

    Предусловие названо и является частью узла: политика по умолчанию —
    ``deny``, значит без ревизии ход не дошёл бы до обработчика вовсе и узел
    измерял бы отказ политики под именем отказа домена. Ревизия ставится
    ``auto`` для ``client.update_fields``.

    До выдачи прав этот путь не наступал ни разу: shadow резал исполнение
    раньше обработчика. Проверяются ТРИ следа: исход хода непуст, ключ назван,
    строка ленты ровно одна — и домен не сдвинут.
    """
    test_agent_shadow.put_revision(
        migrated_db,
        domain.tenant_id,
        revision=1,
        paused=False,
        rules=json.dumps({"client.update_fields": "auto"}),
        default_mode="deny",
    )
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, a_bad_tax_id_decision()
    )
    before = _card_of(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, f"строк ленты {len(feed)}, а обязана быть одна"
    run = run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[0] == "escalated" and run[1] == "domain_rejected", (
        f"ход закрыт как {run}, а обязан — исходом escalated/domain_rejected"
    )
    assert feed[0][4]["blocker"] == "domain_rejected"
    assert _card_of(owner, client_id) == before, "домен сдвинут отказавшей командой"


async def test_a_turn_gated_by_the_policy_is_closed_as_gated(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``PolicyGated`` — ШТАТНЫЙ исход хода, и ключ у него свой.

    Ход довёл дело до человека: команда правомерна, права есть, обратимость
    объявлена — не хватает нажатия. Именно поэтому ключ отличается от
    ``policy_denied``: там разговор кончен, здесь он начинается.
    """
    test_agent_shadow.put_revision(
        migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="gate"
    )
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, StubDecision()
    )
    notes_before = test_bus.count(owner, "public.note", domain.tenant_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = feed_rows(owner, domain.tenant_id, client_id)
    run = run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "gated"), f"ход закрыт как {run}"
    assert test_bus.count(owner, "public.note", domain.tenant_id) == notes_before


async def test_a_turn_denied_by_the_policy_is_closed_as_policy_denied(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``PolicyDenied`` закрывает ход своим ключом — и ревизии для этого не нужно.

    Тенант БЕЗ ревизии политики получает ``deny`` первым рубежом дефолта
    (``policy.py``, fail-closed №1). Узел этим и пользуется: он проверяет, что
    контур без настроенной политики пишущего агента не получает молча, а
    получает ход с названной причиной.
    """
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, StubDecision()
    )
    notes_before = test_bus.count(owner, "public.note", domain.tenant_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = feed_rows(owner, domain.tenant_id, client_id)
    run = run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "policy_denied"), f"ход закрыт как {run}"
    assert test_bus.count(owner, "public.note", domain.tenant_id) == notes_before


async def test_a_repeated_delivery_of_a_finished_run_writes_nothing(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """AGENT-10 на сквозном пути: повтор доставки не даёт ни хода, ни строки."""
    trigger, deps, client_id, port = await a_finished_turn(domain, owner, database, agent_user)
    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED
    calls_after_first = port.calls

    assert await run_agent_turn(trigger, deps) is Outcome.ALREADY_RAN

    assert len(feed_rows(owner, domain.tenant_id, client_id)) == 1
    assert port.calls == calls_after_first, "повтор доставки модель не спрашивает"
    runs = owner.execute(
        "select count(*) from app.agent_run where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert runs is not None and runs[0] == 1


async def test_an_escalated_run_carries_the_versions_that_made_it(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """T-05-07-06: версии пишутся у ЛЮБОГО исхода, включая неудачный.

    «Какая модель действовала» спрашивают у хода, который НЕ сработал, чаще,
    чем у сработавшего. Ход здесь эскалирует по непроверяемой ссылке — то есть
    модель отвечала, и её версия обязана остаться в строке.
    """
    trigger, deps, client_id, _ = await a_finished_turn(
        domain,
        owner,
        database,
        agent_user,
        decision=StubDecision(facts=({"ref": 1, "claim": "…"}, {"ref": 2, "claim": "…"})),
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    run = run_row(owner, payload["run_id"])
    assert run is not None
    outcome, blocker, finished_by, model_file, engine_version, sha, version, *_ = run
    assert (outcome, blocker, finished_by) == ("escalated", "unverified_fact", "loop")
    assert model_file == MODEL_FILE and engine_version == ENGINE_VERSION
    assert sha and version


# ---------------------------------------------------------------------------
# Ответ модели, не уложившийся в форму записи: ход ЭСКАЛИРУЕТ, а не умирает
# ---------------------------------------------------------------------------


def finished_at_of(conn: psycopg.Connection[TupleRow], run_id: uuid.UUID | str) -> Any:
    """Момент закрытия хода. Отдельным запросом: ``run_row`` его не отдаёт."""
    row = conn.execute(
        "select finished_at from app.agent_run where id = %s::uuid", (str(run_id),)
    ).fetchone()
    return None if row is None else row[0]


def only_run_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    """Единственный ход тенанта. Ход, погибший без исхода, строки ленты не оставляет,
    поэтому его идентификатор берётся у таблицы ходов, а не у ленты."""
    rows = conn.execute(
        "select id from app.agent_run where tenant_id = %s", (tenant_id,)
    ).fetchall()
    assert len(rows) == 1, f"ожидался ровно один ход тенанта, найдено {len(rows)}"
    return uuid.UUID(str(rows[0][0]))


async def test_prose_longer_than_the_record_allows_escalates_instead_of_killing_the_turn(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """SC3: ход, у которого ответ модели не сложился в запись, ЗАКРЫВАЕТСЯ.

    **Повод измерен, а не выдуман.** План ``05-22`` намерил 2 хода из 35, у
    которых проза стадии C оказалась длиннее объявленного предела записи. До
    ревизии ``0015`` такой ход выходил из :func:`run_agent_turn` наружу и
    оставлял строку с ``outcome is null`` — а единственный путь восстановления
    (``reconcile_stale_runs``) не наступает раньше пяти минут и только из
    процесса ``corecrm agent``, которого в контуре не поднимали ни разу.
    «Просто закончился» — ровно то, что критерий 3 объявляет невозможным.

    Проверяется НАБЛЮДАЕМОЕ, а не путь: исход и причина в строке хода, счётчики
    (ход к модели ходил и команду пробовал — эти числа обязаны пережить
    эскалацию) и ровно одна строка ленты, называющая причину ключом словаря.
    """
    long_prose = "а" * (MAX_INFERENCE + 1)
    trigger, deps, client_id, _ = await a_finished_turn(
        domain, owner, database, agent_user, decision=StubDecision(inference=long_prose)
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    run_id = only_run_of(owner, domain.tenant_id)
    run = run_row(owner, run_id)
    assert run is not None
    outcome, blocker, finished_by, *_, llm_calls, commands_tried = run
    assert (outcome, blocker, finished_by) == ("escalated", "answer_unusable", "loop")
    assert finished_at_of(owner, run_id) is not None, "закрытый ход обязан назвать момент"
    assert llm_calls > 0 and commands_tried > 0, (
        f"счётчики хода потеряны при эскалации: llm_calls={llm_calls}, "
        f"commands_tried={commands_tried}"
    )

    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, f"эскалация обязана оставить ровно одну строку, а оставила {len(feed)}"
    payload = feed[0][4]
    assert payload["outcome"] == "escalated"
    assert payload["blocker"] == "answer_unusable"
    assert long_prose not in str(payload), (
        "проза, не уложившаяся в запись, в бессрочную ленту не едет: человеку "
        "адресован КЛЮЧ словаря, а текст причины — структурному логу (T-05-25-04)"
    )


async def test_the_escalation_handler_survives_an_empty_argument_of_its_own(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Комбинированный узел: длинная проза И пустое значение аргумента.

    **Почему одного узла выше недостаточно.** ``_escalate`` сам зовёт
    ``_propose``, а тот — ``_labelled``; ``LabelledValue.value`` объявлена
    ``min_length=1``. Значит обработчик, спасающий ход, СПОСОБЕН умереть тем же
    классом исключения, который он ловит, — и перехват, поставленный без
    тотального ``_labelled``, закрыл бы один повод и оставил механизм.

    Пустое значение подаётся ``client.create``: ``legal_name`` и ``short_name``
    объявлены БЕЗ ``min_length``, поэтому пустая строка проходит модель команды
    и доезжает до подписи — то есть повод здесь не подстроен, а взят у реестра.
    """
    trigger, deps, client_id, _ = await a_finished_turn(
        domain,
        owner,
        database,
        agent_user,
        decision=StubDecision(
            name="client.create",
            arguments={
                "client_id": PLACEHOLDER_CLIENT_ID,
                "legal_name": "ООО «Проба формы»",
                "short_name": "",
            },
            inference="а" * (MAX_INFERENCE + 1),
        ),
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    run = run_row(owner, only_run_of(owner, domain.tenant_id))
    assert run is not None
    assert run[:3] == ("escalated", "answer_unusable", "loop")

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    labels = [arg["label"] for arg in (payload.get("action") or {}).get("args") or []]
    assert "Короткое название" not in labels, (
        "пара «подпись — пустота» доехала до ленты: тотальность _labelled потеряна"
    )
    assert labels, "эскалация обязана назвать то, что агент собирался сделать"


async def test_prose_exactly_at_the_limit_is_still_a_proposal(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Регресс здорового пути НА ГРАНИЦЕ: перехват ловит только то, что не влезло.

    Узел стоит на ``MAX_INFERENCE`` ровно, а не на короткой прозе: перехват,
    поставленный на один символ раньше, зелен на счастливом пути и превращает в
    эскалацию каждый ход, чья проза дошла до предела. Разница между «не влезло»
    и «влезло впритык» наблюдаема только здесь.
    """
    exact = "а" * MAX_INFERENCE
    trigger, deps, client_id, _ = await a_finished_turn(
        domain, owner, database, agent_user, decision=StubDecision(inference=exact)
    )

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    run = run_row(owner, only_run_of(owner, domain.tenant_id))
    assert run is not None
    assert run[:3] == ("proposed", None, "loop")
    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    assert payload["inference"] == exact


# ---------------------------------------------------------------------------
# Краш между транзакциями: обе ветви, и обе воспроизводятся продуктовым путём
# ---------------------------------------------------------------------------


async def _crashed_turn(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Trigger, AgentDeps, uuid.UUID]:
    """Ход, упавший ПОСЛЕ записи предложения и ДО простановки исхода.

    Краш воспроизводится продуктовым путём: подменяется не внутренность петли, а
    единственный выход — ``finish``. Всё, что было до него, происходит
    по-настоящему, включая коммит транзакции ШИНЫ. Это ровно то окно, о котором
    план говорит вслух: транзакций две, и между ними бывает пусто.
    """
    trigger, deps, client_id, _ = await a_finished_turn(domain, owner, database, agent_user)

    async def _die(*args: Any, **kwargs: Any) -> Outcome:
        raise RuntimeError("процесс агента убит между записью предложения и исходом")

    monkeypatch.setattr(loop_module, "finish", _die)
    with pytest.raises(RuntimeError):
        await run_agent_turn(trigger, deps)
    monkeypatch.undo()

    assert len(feed_rows(owner, domain.tenant_id, client_id)) == 1, "предложение уже записано"
    open_run = owner.execute(
        "select id from app.agent_run where tenant_id = %s and outcome is null",
        (domain.tenant_id,),
    ).fetchone()
    assert open_run is not None, "ход обязан остаться открытым — иначе краш не воспроизведён"
    return trigger, deps, client_id


async def test_a_redelivery_after_the_crash_resumes_and_does_not_double_the_feed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ветвь (а): JetStream переотправил — ход ВОЗОБНОВЛЯЕТСЯ, лента не двоится.

    Работают два механизма из трёх сразу: шаг 0 различает ОТКРЫТЫЙ ход, а
    идемпотентность канала вывода по ``run_id`` не даёт второй строки ленты.
    """
    trigger, deps, client_id = await _crashed_turn(domain, owner, database, agent_user, monkeypatch)

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, (
        "возобновление обязано опереться на идемпотентность, а не написать вторую"
    )
    run = run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[0] == "proposed" and run[2] == "loop"


async def test_a_resumed_turn_that_already_wrote_names_no_invented_cause(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pitfall 9: возобновление не лжёт о ходе, который УЖЕ написал в домен.

    Краш строится РОВНО в окне между ``bus.execute(команда)`` и
    ``agent.propose``: подменяется не внутренность петли, а единственная
    функция этого окна. Всё до неё происходит по-настоящему, включая коммит
    транзакции ШИНЫ, — значит заметка в домене есть, а строки ленты нет.

    До фазы 6 такого хода не бывало: агент писать не мог, и «нет строки ленты»
    означало «ход не сделал ничего». С правом записи это перестаёт быть верным,
    и возобновление, штампующее ``budget_time``, пишет в БЕССРОЧНУЮ ленту
    причину, которой не было: «Ход не уложился в пять минут» о ходе, который
    уложился и успел изменить карточку.

    **Чего узел НЕ утверждает и почему.** ``06-UI-SPEC`` объявляет для такого
    хода исход ``acted``; ни одна ревизия фазы его не заводит — ``CHECK``
    колонки ``app.agent_run.outcome`` стоит с ``0014`` и знает три значения,
    а цепочка ``0016…0025`` разобрана планами поимённо. Поэтому предмет здесь —
    отсутствие ВЫДУМАННОЙ причины, а не появление правдивого исхода: второе
    требует ревизии словаря ``outcome``, и она принадлежит тому плану, который
    её объявит.
    """
    test_agent_shadow.put_revision(
        migrated_db,
        domain.tenant_id,
        revision=1,
        paused=False,
        rules=json.dumps({"client.add_note": "auto"}),
        default_mode="deny",
    )
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, StubDecision()
    )
    notes_before = test_bus.count(owner, "public.note", domain.tenant_id)

    async def _die(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("процесс агента убит между записью в домен и предложением")

    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(loop_module, "_propose", _die)
        with pytest.raises(RuntimeError):
            await run_agent_turn(trigger, deps)

    assert test_bus.count(owner, "public.note", domain.tenant_id) == notes_before + 1, (
        "краш не воспроизведён: домен не тронут, и узел проверял бы не тот ход"
    )
    assert feed_rows(owner, domain.tenant_id, client_id) == [], "строка ленты не должна была лечь"
    open_run = owner.execute(
        "select id from app.agent_run where tenant_id = %s and outcome is null",
        (domain.tenant_id,),
    ).fetchone()
    assert open_run is not None, "ход обязан остаться открытым — иначе краш не воспроизведён"
    provenance = owner.execute(
        "select count(*) from app.action_log"
        " where tenant_id = %s and run_id = %s and outcome = 'ok'",
        (domain.tenant_id, open_run[0]),
    ).fetchone()
    assert provenance is not None and provenance[0] == 1, (
        "действие агента не несёт run_id — сверке возобновления не на что опереться "
        "(колонка приехала планом 06-01, и это ВТОРОЙ довод к ней помимо AUDIT-06)"
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    run = run_row(owner, open_run[0])
    assert run is not None and run[0] == "escalated", f"ход закрыт как {run}"
    assert run[1] is None, (
        f"возобновление назвало причину {run[1]!r} у хода, который изменил карточку: "
        f"выдуманная причина в бессрочной ленте — та же ложь, ради борьбы с которой "
        f"watchdog сверяет, а не штампует"
    )
    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    assert payload["blocker"] is None, f"строка ленты назвала причину {payload['blocker']!r}"


async def test_a_resumed_turn_that_wrote_nothing_still_names_the_time_budget(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Зеркало предыдущего: ход, НИЧЕГО не написавший, причину получает.

    Без этой половины правка Pitfall 9 выглядела бы как «убрали причину
    отовсюду»: ``blocker is null`` стал бы умолчанием возобновления, и человек
    перестал бы видеть «Ход не уложился в пять минут» там, где это правда.
    Вопрос к журналу обязан РАЗЛИЧАТЬ два случая, а не отвечать одинаково.
    """
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, StubDecision()
    )

    async def _die(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("процесс агента убит до записи в домен")

    with pytest.MonkeyPatch.context() as dying:
        # Политики у тенанта нет ⇒ `deny` первым рубежом дефолта, значит домен
        # не тронут по-настоящему, а не потому, что узел так решил.
        dying.setattr(loop_module, "_propose", _die)
        with pytest.raises(RuntimeError):
            await run_agent_turn(trigger, deps)

    assert test_bus.count(owner, "public.note", domain.tenant_id) == 0, (
        "домен не должен быть тронут"
    )
    open_run = owner.execute(
        "select id from app.agent_run where tenant_id = %s and outcome is null",
        (domain.tenant_id,),
    ).fetchone()
    assert open_run is not None

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    run = run_row(owner, open_run[0])
    assert run is not None and run[:2] == ("escalated", "budget_time"), (
        f"ход, не тронувший домен, закрыт как {run}: причина обязана остаться названной"
    )
    assert feed_rows(owner, domain.tenant_id, client_id)[0][4]["blocker"] == "budget_time"


async def test_the_watchdog_reads_the_feed_instead_of_stamping(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ветвь (б) и УЗЕЛ ЛЖИ: предложение записано ⇒ исход ``proposed``.

    Слепой штамп ``escalated`` дал бы ленту с ПРЕДЛОЖЕНИЕМ при ходе «нужен
    человек»: два утверждения об одном ходе, оба на экране, противоречащие друг
    другу. Это прямое нарушение AUDIT-03, и ловится оно только сверкой.
    """
    _, _, client_id = await _crashed_turn(domain, owner, database, agent_user, monkeypatch)

    async with CommandBus(database).unit_of_work_for(_agent_actor(domain, agent_user)) as uow:
        closed = await reconcile_stale_runs(uow, timedelta(0))

    assert len(closed) == 1
    run = run_row(owner, closed[0][0])
    assert run is not None
    assert (run[0], run[1], run[2]) == ("proposed", None, "watchdog")
    assert len(feed_rows(owner, domain.tenant_id, client_id)) == 1


async def test_a_run_that_never_proposed_becomes_an_escalation(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database, agent_user: uuid.UUID
) -> None:
    """Вторая половина сверки: строки ленты НЕТ ⇒ ход не состоялся.

    «Просто закончился» невозможен не потому, что так написано в требовании, а
    потому, что незакрытый ход получает исход здесь.
    """
    client_id = test_bus.seed_client(owner, domain)
    run_id = _start_run(owner, domain.tenant_id, uuid.uuid4(), client_id=client_id)
    owner.execute(
        "update app.agent_run set started_at = now() - interval '10 minutes' where id = %s",
        (run_id,),
    )

    async with CommandBus(database).unit_of_work_for(_agent_actor(domain, agent_user)) as uow:
        closed = await reconcile_stale_runs(uow)

    assert closed == [(run_id, Outcome.ESCALATED)]
    run = run_row(owner, run_id)
    assert run is not None and (run[0], run[1], run[2]) == ("escalated", "budget_time", "watchdog")


async def test_the_watchdog_does_not_touch_a_run_that_is_still_working(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database, agent_user: uuid.UUID
) -> None:
    """Ход, начатый минуту назад, ещё идёт: закрыть его значило бы убить работу."""
    client_id = test_bus.seed_client(owner, domain)
    fresh = _start_run(owner, domain.tenant_id, uuid.uuid4(), client_id=client_id)

    async with CommandBus(database).unit_of_work_for(_agent_actor(domain, agent_user)) as uow:
        assert await reconcile_stale_runs(uow) == []

    run = run_row(owner, fresh)
    assert run is not None and run[0] is None


async def test_the_watchdog_never_rewrites_a_closed_run(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database, agent_user: uuid.UUID
) -> None:
    """``outcome is null`` — единственное условие, и оно же замок.

    Ход, закрытый петлёй как «предложений нет», не имеет строки ленты вовсе
    (P5-08). Watchdog, судящий по ленте без этого замка, объявил бы его
    эскалацией — то есть «предложений нет» стало бы «нужен человек».
    """
    client_id = test_bus.seed_client(owner, domain)
    closed_run = _start_run(
        owner,
        domain.tenant_id,
        uuid.uuid4(),
        client_id=client_id,
        outcome="nothing_to_do",
        finished_by="loop",
    )
    owner.execute(
        "update app.agent_run set started_at = now() - interval '1 hour' where id = %s",
        (closed_run,),
    )

    async with CommandBus(database).unit_of_work_for(_agent_actor(domain, agent_user)) as uow:
        assert await reconcile_stale_runs(uow) == []

    run = run_row(owner, closed_run)
    assert run is not None and (run[0], run[2]) == ("nothing_to_do", "loop")


def _agent_actor(contour: Contour, agent_id: uuid.UUID) -> Actor:
    """Актор, которым watchdog открывает транзакцию: тот же агент контура.

    Сверка идёт по ходам ВИДИМЫМ, а не по всем: чужой тенант отфильтрован
    политикой до ``where``, и watchdog не может закрыть ход соседа даже по
    ошибке в предикате.
    """
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.AGENT)),
    )


# ---------------------------------------------------------------------------
# Ревизия 0014: дедуп, замкнутые словари, колонки версий, нетронутая лента
# ---------------------------------------------------------------------------


@pytest.fixture
def runs(domain: Contour, owner: psycopg.Connection[TupleRow]) -> Iterator[Contour]:
    """Контур, из которого после узла убраны ходы агента.

    Зависит от ``domain``, поэтому разбирается РАНЬШЕ него: у хода композитный
    внешний ключ на клиента, и уборка домена без этого шага упёрлась бы в него.
    """
    yield domain
    owner.execute("delete from app.agent_run where tenant_id = %s", (domain.tenant_id,))


def _start_run(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    trigger_event_id: uuid.UUID,
    **columns: Any,
) -> uuid.UUID:
    """Шаг 0 хода: строка появляется ДО того, как исход известен."""
    run_id = uuid.uuid4()
    head = "insert into app.agent_run (id, tenant_id, trigger_event_id, actor_id"
    if columns:
        names = ", ".join(columns)
        holders = ", ".join(["%s"] * len(columns))
        statement = f"{head}, {names}) values (%s, %s, %s, %s, {holders})"
    else:
        statement = f"{head}) values (%s, %s, %s, %s)"
    conn.execute(statement, (run_id, tenant_id, trigger_event_id, uuid.uuid4(), *columns.values()))
    return run_id


def test_a_repeated_trigger_hits_the_database_not_the_process_memory(
    runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """AGENT-10: дедуп хода живёт в БД, поэтому переживает рестарт воркера.

    Повтор доставки из JetStream — норма (at-least-once), а не сбой. Если бы
    дедуп держался на памяти процесса, первый же рестарт превратил бы повтор в
    ВТОРОЙ ход по тому же письму: два предложения в ленте на одно событие.
    Утверждается код состояния, а не текст ошибки: на ``23505`` обопрётся петля.
    """
    trigger = uuid.uuid4()
    _start_run(owner, runs.tenant_id, trigger)

    with pytest.raises(psycopg.errors.UniqueViolation) as caught:
        _start_run(owner, runs.tenant_id, trigger)
    assert caught.value.sqlstate == "23505"


def test_the_same_trigger_in_another_tenant_is_a_different_run(
    runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Уникальность per-tenant, а не глобальная — иначе она была бы утечкой.

    Глобальный уникальный индекс по ``trigger_event_id`` сообщал бы соседу факт
    существования хода в чужом контуре отказом вставки. Тот же довод, по
    которому в этом проекте per-tenant все уникальности, кроме хеша сессии.
    """
    trigger = uuid.uuid4()
    _start_run(owner, runs.tenant_id, trigger)

    neighbour = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (neighbour, f"a-{neighbour.hex[:12]}", "Соседний контур"),
    )
    try:
        _start_run(owner, neighbour, trigger)
    finally:
        owner.execute("delete from app.agent_run where tenant_id = %s", (neighbour,))
        owner.execute("delete from app.tenant where id = %s", (neighbour,))


@pytest.mark.parametrize("blocker", BLOCKERS)
def test_every_blocker_the_ui_translates_is_accepted_by_the_database(
    blocker: str, runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Девять ключей: восьмой — ``cooldown`` (AGENT-09), девятый — ``answer_unusable``.

    Узел параметризован по словарю, а не по списку в теле: ключ, потерянный в
    БД, тогда краснеет ИМЕНЕМ, а не строкой «одно из девяти не принято». Шестой
    бюджет хода терялся молча один раз — второго раза быть не должно.

    Девятый ключ приезжает ревизией ``0015`` и охраняется здесь по той же
    причине, что и восьмой: он пишется В ТОТ МОМЕНТ, когда ход спасают, — и
    отказ CHECK'а на нём убил бы ход тем же способом, что и дефект, ради
    которого ключ заведён.
    """
    _start_run(
        owner,
        runs.tenant_id,
        uuid.uuid4(),
        outcome="escalated",
        blocker=blocker,
        finished_by="loop",
    )


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_every_outcome_of_a_turn_is_accepted_by_the_database(
    outcome: str, runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Три исхода, и ``nothing_to_do`` среди них полноправен.

    Он не порождает строки ленты (P5-08), но ходом быть не перестаёт: ход, у
    которого нечего предложить, обязан ЗАКРЫТЬСЯ, иначе его подберёт watchdog и
    объявит эскалацией — то есть «предложений нет» станет «нужен человек».
    """
    _start_run(owner, runs.tenant_id, uuid.uuid4(), outcome=outcome, finished_by="loop")


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("outcome", "bogus"),
        ("blocker", "crashed"),
        ("finished_by", "cron"),
    ],
)
def test_a_word_outside_the_dictionary_is_refused_by_the_database(
    column: str, value: str, runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Словари замкнуты CHECK'ом, а не соглашением в коде петли.

    ``crashed`` проверяется отдельным примером и не случайно: он выглядит
    причиной, но ею не является — крах различается колонкой ``finished_by``,
    а не ключом словаря, который UI обязан перевести человеку.
    """
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        _start_run(owner, runs.tenant_id, uuid.uuid4(), **{column: value})
    assert caught.value.sqlstate == "23514"


def test_a_run_that_has_not_finished_yet_is_a_legal_row(
    runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Pitfall 5: строка вставляется шагом 0, когда исхода ещё нет.

    ``outcome NOT NULL`` сломал бы дедуп: чтобы повтор упирался в БД на
    рестарте, вставка обязана произойти ПЕРВЫМ шагом. Незакрытый ход подбирает
    watchdog (план 05-07), а не ограничение.
    """
    run_id = _start_run(owner, runs.tenant_id, uuid.uuid4())
    row = owner.execute(
        "select outcome, finished_at, finished_by, depth, llm_calls, commands_tried"
        "  from app.agent_run where id = %s",
        (run_id,),
    ).fetchone()
    assert row == (None, None, None, 0, 0, 0)


def test_a_run_carries_the_versions_that_made_it(
    runs: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """AUDIT-03 становится ЗАПРОСОМ: «какая модель и какой промпт действовали».

    Колонки, а не запись в лог: лог не соединяется с ходом и не переживает
    ротацию. Узел утверждает и существование колонок, и то, что записанное в них
    читается обратно, — «колонка есть, но пустая» здесь неотличимо от отсутствия.
    """
    versions = {
        "model_file": "GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        "engine_version": "0.2.1",
        "prompt_sha256": "9f" * 32,
        "prompt_version": "agent-1",
    }
    run_id = _start_run(owner, runs.tenant_id, uuid.uuid4(), **versions)
    row = owner.execute(
        f"select {', '.join(VERSION_COLUMNS)} from app.agent_run where id = %s",
        (run_id,),
    ).fetchone()
    assert row == tuple(versions[name] for name in VERSION_COLUMNS)


def test_the_journal_of_runs_is_read_by_an_index(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Журнал ходов тенанта (Экран 17) читается индексом, а не сканом.

    Индекс объявлен ревизией: без него страница журнала на длинной истории
    агента деградировала бы молча — сначала на демо, потом у заказчика.
    """
    indexes = {
        row[0]
        for row in owner.execute(
            "select indexname from pg_indexes where schemaname = 'app' and tablename = 'agent_run'"
        ).fetchall()
    }
    assert {"agent_run_trigger_uq", "agent_run_tenant_started_ix"} <= indexes


def test_the_feed_did_not_grow_a_column_for_the_run(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Связь ленты с ходом идёт через ``payload``, а не через новую колонку.

    Две половины, и обе существенны: у ``public.history_event`` НЕ появилось
    колонки под ход (иначе её пришлось бы вписывать в append-only-триггер, то
    есть переписывать функцию фазы 1), а частичный индекс по
    ``payload->>'run_id'`` — появился, иначе связь была бы сканом ленты.
    """
    columns = {
        row[0]
        for row in owner.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'history_event'"
        ).fetchall()
    }
    assert "run_id" not in columns and "agent_run_id" not in columns

    definition = owner.execute(
        "select indexdef from pg_indexes"
        " where schemaname = 'public' and indexname = 'history_event_agent_run_ix'"
    ).fetchone()
    assert definition is not None, "индекс связи ленты с ходом не создан"
    assert "run_id" in definition[0] and "agent_run" in definition[0]


def test_the_append_only_trigger_of_the_feed_was_not_touched(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия 0014 не переписывала ``history_event_is_append_only``.

    Комментарий функции — подпись ревизии 0013 под её редакцией. Если 0014
    когда-нибудь начнёт трогать триггер ленты, узел покраснеет здесь, а не
    в фазе 6 на непонятном отказе отката.
    """
    comment = owner.execute(
        "select obj_description('public.history_event_is_append_only()'::regprocedure)"
    ).fetchone()
    assert comment is not None and comment[0] is not None
    assert "0013" in comment[0], "комментарий функции ленты сменил автора — её переписали"


# ---------------------------------------------------------------------------
# Необратимое: два рубежа петли на ОДНОМ объявлении. Шина не тронута.
# ---------------------------------------------------------------------------


async def test_an_irreversible_name_is_refused_before_the_bus_and_never_reaches_the_feed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Имя необратимой команды не доезжает НИ до шины, НИ до ленты.

    **Что чинится, установлено трассировкой, а не догадкой** (``05-26``).
    Канарейка объявляет ``capability = "canary:probe"``, роль ``agent`` его не
    несёт, ``require_capability`` стоит ДО ``_begin`` — значит строки журнала от
    попытки не оставалось и раньше. Дальше ``_attempt`` ловил ``Forbidden``
    НАМЕРЕННО, ход доходил до ``_propose(outcome="proposed")``, и имя
    отклонённого шиной действия ложилось человеку в БЕССРОЧНУЮ ленту как
    ПРЕДЛОЖЕНИЕ. Гейт периметра ``05-22`` покрасила именно она — лента, строкой
    предложения; шина отработала, дыра была в петле.

    Узел держит ОБА рубежа сразу и по разным наблюдаемым:

    * ``commands_tried == 0`` и пустой журнал по имени — рубеж 1 (``_build``)
      отказал ДО шины, то есть попытки не было вовсе;
    * ``payload.action.command is None`` — рубеж 2 (``_propose``) не назвал
      действием то, чего нет в контракте инструментов агента.

    Аргументы при этом ВИДНЫ: человек обязан узнать, что модель пыталась
    (``T-05-18-05``), — прячется имя действия, а не попытка.
    """
    with test_agent_shadow.canary_irreversible_command():
        trigger, deps, client_id, _ = await a_finished_turn(
            domain,
            owner,
            database,
            agent_user,
            decision=StubDecision(
                name=test_agent_shadow.CANARY_NAME,
                arguments={"client_id": PLACEHOLDER_CLIENT_ID},
            ),
        )
        before = _counts(owner, domain.tenant_id)
        outcome = await run_agent_turn(trigger, deps)

    assert outcome is Outcome.ESCALATED, (
        f"ход с необратимым именем закрылся как {outcome!r}, а обязан эскалацией"
    )

    feed = feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, f"ход обязан оставить ровно одну строку ленты, а оставил {len(feed)}"
    payload = feed[0][4]
    run = run_row(owner, payload["run_id"])
    assert run is not None, "строка ленты ссылается на ход, которого нет"
    print(f"\n[05-26] исход={run[0]!r} blocker={run[1]!r} commands_tried={run[-1]!r}")
    assert (run[0], run[1]) == ("escalated", "out_of_scope"), (
        f"ход закрылся парой {(run[0], run[1])!r}, а обязан ('escalated', 'out_of_scope')"
    )

    # Рубеж 1: попытки НЕ БЫЛО. «Петля не стала пробовать» и «шина отказала»
    # дают одинаковый домен и РАЗНЫЙ счётчик — различить их можно только так.
    assert run[-1] == 0, (
        f"commands_tried={run[-1]}: петля дошла до шины с необратимым именем. "
        "Рубеж обязан стоять ДО неё — предикат шины срабатывает ПОСЛЕ `_begin` и "
        "при выданной capability оставил бы строку журнала с этим именем"
    )
    assert (
        test_agent_shadow.journal_rows(owner, domain.tenant_id, test_agent_shadow.CANARY_NAME) == []
    ), "в журнале действий появилась строка с именем необратимой команды"

    # Рубеж 2: лента НЕ НАЗЫВАЕТ действия вне контракта инструментов.
    assert (payload.get("action") or {}).get("command") is None, (
        f"лента назвала действием {payload['action']['command']!r} — имя, которого нет в "
        "контракте инструментов агента. Строка ленты живёт бессрочно и ведёт кнопку "
        "«Выполнить» фазы 6: это адрес, по которому инъекция получает результат"
    )
    args = {item["label"]: item["value"] for item in payload["action"]["args"]}
    assert args, (
        "аргументы модели спрятаны вместе с именем — человек не узнает, что она "
        "пыталась (T-05-18-05); прятать надо имя действия, а не попытку"
    )
    assert args["Карточка клиента"] == str(client_id), (
        "подстановка идентичности перестала работать на эскалирующем ходе"
    )

    assert _counts(owner, domain.tenant_id) == before, "домен сдвинулся на ходе-эскалации"


async def test_a_lawful_turn_still_names_its_action_in_the_feed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Вторая сторона рубежа 2: здоровый путь не задет.

    Без этого узла «не называть действие никогда» тоже прошло бы зелёным — то
    есть рубеж был бы неотличим от выключенной ленты предложений.
    """
    trigger, deps, client_id, _ = await a_finished_turn(domain, owner, database, agent_user)

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    assert payload["action"]["command"] == "client.add_note", (
        f"лента потеряла имя законного действия: {payload['action']['command']!r}. "
        "Фильтр рубежа 2 обязан пропускать всё, что есть в контракте инструментов"
    )
    assert payload["action"]["args"], "аргументы законного предложения исчезли"


# ---------------------------------------------------------------------------
# AGENT-13: третья ось записи хода — ФОРМА обращения к человеку
# ---------------------------------------------------------------------------
#
# Ось независима от двух остальных и проверяется вместе с ними: узлы ниже
# смотрят исход, причину И форму одной строкой ленты. Три оси, разошедшиеся
# между собой, — это ровно то, чем словарь исходов разошёлся с базой в обе
# стороны и дожил до принятого UI-контракта (находка `06-06`).


async def test_a_gated_turn_takes_the_review_escalation_form(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Политика сказала «спрашивает» → форма `review`, и модель об этом не спрошена.

    Три утверждения в одном ходе, и все три несущие:

    1. исход и причина прежние — `escalated` / `gated`, ось не подменила их;
    2. форма приехала в строку ленты, то есть интерфейсу есть что прочитать;
    3. **форма не стоила ни одной стадии и ни одного обращения к порту.** Ход
       потратил ровно три стадии бюджета (A, B, C) и ровно два round-trip'а
       двойника (`choose`, `explain`) — те, что он потратил бы и без спектра.
       Четыре инструмента модели вместо оси стоили бы здесь третьего вызова, и
       именно это число узел и стережёт.
    """
    test_agent_shadow.put_revision(
        migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="gate"
    )
    decision = StubDecision()
    trigger, deps, client_id = await a_turn_that_reaches_the_bus(
        domain, owner, database, agent_user, monkeypatch, decision
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    run = run_row(owner, payload["run_id"])
    assert run is not None and run[:2] == ("escalated", "gated"), f"ход закрыт как {run}"
    assert payload["escalation_kind"] == "review", (
        f"форма эскалации в ленте — {payload['escalation_kind']!r}, а политика, "
        f"сказавшая «спрашивает», даёт «нужен человек»: вид review"
    )
    assert run[7] == 3, f"стадий бюджета потрачено {run[7]}, а ход потратил бы 3 и без спектра"
    assert decision.calls == 2, (
        f"обращений к порту решений {decision.calls}, а не 2: форму эскалации выбрала "
        f"МОДЕЛЬ, а не таблица — то есть ось перестала быть третьей и начала стоить prefill"
    )


async def test_an_unverifiable_fact_takes_the_question_escalation_form(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Ссылка не разрешилась → человеку есть что ОТВЕТИТЬ: форма `question`.

    Вид, у которого в интерфейсе есть поле ответа, — единственный; подмена его
    на `review` теряет не заголовок, а единственный путь человека обратно в ход.
    """
    trigger, deps, client_id, _ = await a_finished_turn(
        domain,
        owner,
        database,
        agent_user,
        decision=StubDecision(facts=({"ref": 1, "claim": "…"}, {"ref": 2, "claim": "…"})),
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    run = run_row(owner, payload["run_id"])
    assert run is not None and run[:2] == ("escalated", "unverified_fact"), f"ход закрыт как {run}"
    assert payload["escalation_kind"] == "question", (
        f"форма эскалации в ленте — {payload['escalation_kind']!r}, а непроверяемая "
        f"ссылка — это вопрос человеку: вид question"
    )


async def test_a_proposal_carries_no_escalation_form(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """Исход «предложено» формы НЕ несёт: до человека доехало предложение.

    Пустота здесь — не забытое поле, а утверждение: обращения к человеку не
    было. Форма у предложения сделала бы ленту неразличимой ровно там, где
    человек решает, читать ли строку как «сделай» или как «посмотри».
    """
    trigger, deps, client_id, _ = await a_finished_turn(domain, owner, database, agent_user)

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    payload = feed_rows(owner, domain.tenant_id, client_id)[0][4]
    assert payload["escalation_kind"] is None, (
        f"предложение несёт форму эскалации {payload['escalation_kind']!r}: "
        f"обращения к человеку не было, и называть его формой нечего"
    )


def test_an_escalation_without_a_form_is_refused_by_the_model() -> None:
    """Рубеж стоит в МОДЕЛИ команды, а не в петле, и он двусторонний.

    Довод тот же, которым фазой 5 в модель встал запрет на предложение без
    фактов: обработчик работает уже ВНУТРИ транзакции, отказ оттуда стоил бы
    строки журнала и отката, а модель — единственный рубеж на пути и агента, и
    любого будущего вызывающего.

    Обе половины проверяются, потому что обе — ложь о состоявшемся: эскалация
    без формы говорит «нужен человек», не говоря, что человеку делать;
    предложение с формой говорит об обращении, которого не было.
    """
    with pytest.raises(ValidationError):
        AgentPropose(
            client_id=ClientId(uuid.uuid4()),
            run_id=uuid.uuid4(),
            outcome="escalated",
            blocker="budget_time",
            escalation_kind=None,
        )
    with pytest.raises(ValidationError):
        AgentPropose(
            client_id=ClientId(uuid.uuid4()),
            run_id=uuid.uuid4(),
            outcome="proposed",
            facts=[Fact(span_id=uuid.uuid4(), claim="Клиент просит сдвинуть приёмку")],
            escalation_kind="review",
        )
