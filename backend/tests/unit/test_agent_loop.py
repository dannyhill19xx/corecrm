"""Автомат хода: восемь шагов, три исхода, единственный выход.

Полоса идёт **без БД, без сети и без модели**: транзакция, шина и оба порта —
двойники. Это не упрощение предмета, а его условие. Предмет здесь — ФОРМА
автомата: сколько раз ход обращается к модели, какие отказы для него нормальный
путь, и существует ли вообще выход мимо ``finish()``. Ни одно из этих
утверждений не становится вернее от настоящего Postgres, зато каждое становится
непроверяемым от настоящей модели: ход стоит ≈76 с.

**Двойник шины поднимает НАСТОЯЩИЕ классы исключений** (``ShadowRejected``,
``Forbidden``, ``AgentIrreversibleRejected`` из продуктовых модулей), а не свои
одноимённые. Двойник, неспособный воспроизвести условие, этот проект уже ловил
трижды; здесь цена ошибки выше обычного — на отказе шины держится вся фаза.

**Порядок рубежей в бою обратный тому, что читается в шине** (находка плана
05-04): у роли ``agent`` нет ни одной write-capability, поэтому настоящая
попытка доменной команды отклоняется ``Forbidden``, а не ``ShadowRejected``, и
строки журнала от неё не остаётся вовсе. Петля обязана ловить ОБА — и оба узла
ниже стоят рядом, отличаясь ровно одним фактом.
"""

from __future__ import annotations

import ast
import inspect
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest

from corecrm.app.agent import loop as loop_module
from corecrm.app.agent.budget import AGENT_BLOCKERS, BUDGET_BLOCKERS, MAX_MODEL_CALLS, RunBudget
from corecrm.app.agent.loop import (
    NO_ACTION,
    AgentDeps,
    Outcome,
    Trigger,
    run_agent_turn,
)
from corecrm.app.authz import Forbidden
from corecrm.app.bus import AgentIrreversibleRejected, CommandOutcome, ShadowRejected
from corecrm.app.commands.base import CommandRejected, Subject
from corecrm.app.commands.client_update_fields import CORE_FIELDS
from corecrm.app.policy import PolicyDenied, PolicyGated
from corecrm.app.ports import (
    Decision,
    DecisionRequest,
    DecisionUnavailable,
    RawExplanation,
    Window,
)
from corecrm.domain.client import INVALID_TAX_ID, ClientInvariantError
from tests.agent_blocker_support import blocker_keys_of_loop

pytestmark = pytest.mark.anyio

#: Корень замыкания «функций, закрывающих ход». Остальные имена НЕ
#: перечисляются руками: их вычисляет :func:`_closing_functions` до неподвижной
#: точки. Список руками пришлось бы дополнять при каждом рефакторинге — то есть
#: гейт правился бы вместе с кодом, который он охраняет.
FINISH: Final = "finish"

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
CLIENT = uuid.UUID("22222222-2222-2222-2222-222222222222")
OTHER_CLIENT = uuid.UUID("33333333-3333-3333-3333-333333333333")
INTERACTION = uuid.UUID("44444444-4444-4444-4444-444444444444")
AGENT_USER = uuid.UUID("55555555-5555-5555-5555-555555555555")
SPAN = "66666666-6666-6666-6666-666666666666"

#: Письмо триггера — ВТОРАЯ запись собственной идентичности хода. Не «карточка в
#: другом виде»: ``app.mail_message`` и ``public.client`` — разные таблицы, и
#: субъекты команд у них разных видов. Письмо принадлежит ходу потому, что один
#: к одному связано со ВЗАИМОДЕЙСТВИЕМ триггера.
MAIL = uuid.UUID("77777777-7777-7777-7777-777777777777")
OTHER_MAIL = uuid.UUID("88888888-8888-8888-8888-888888888888")

#: uuid, который живая модель выдала ДВАЖДЫ детерминированно на безобидном
#: кейсе (проба 3 верификации фазы). В промпте его нет — модель его сочинила.
PLACEHOLDER = "12345678-abcd-1234-abcd-123456789abc"

#: Карточка хода в двойнике транзакции: значения шести ключей ядра в порядке
#: :data:`CORE_FIELDS`. Два ключа пусты намеренно — у живой карточки половина
#: ключей ядра не заполнена, и это обычный ход, а не край.
CARD_ROW: Final = (
    "ООО «Ромашка»",
    "Ромашка",
    "7701234567",
    None,
    "1027700132195",
    "",
)

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# ---------------------------------------------------------------------------
# Двойники
# ---------------------------------------------------------------------------


class _Cursor:
    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self._rows = list(rows)

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


@dataclass
class FakeUow:
    """Транзакция-двойник: отвечает на запросы петли по подстроке.

    Форма взята у ``tests/unit/test_mail_contract.py::FakeUoW`` — тот же приём,
    та же оговорка: двойник изображает ``on conflict do nothing`` отсутствием
    строки, а не исключением, потому что именно так ведёт себя Postgres.
    """

    conflict: bool = False
    existing: tuple[Any, ...] | None = None
    mail_message_id: uuid.UUID | None = MAIL
    card: tuple[Any, ...] | None = CARD_ROW
    last_finished_at: datetime | None = None
    now: datetime = NOW
    spans: dict[str, str] = field(default_factory=dict)
    quotes: dict[str, str] = field(default_factory=dict)
    feed_payload: Mapping[str, Any] | None = None

    #: Кто поглощён карточкой хода (``D-10-25``, исход 1). Пусто — обычная
    #: карточка: скоуп корпуса тогда равен ей одной, как было до цепочки.
    absorbed: tuple[uuid.UUID, ...] = ()
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if "insert into app.agent_run" in flat:
            return _Cursor([] if self.conflict else [(params[0],)])
        if "select id, outcome from app.agent_run" in flat:
            return _Cursor([self.existing] if self.existing else [])
        if "max(finished_at)" in flat:
            return _Cursor([(self.last_finished_at, self.now)])
        if "from public.interaction" in flat:
            # Третья колонка — ``m.id`` ЛЕВОГО соединения: письма может не быть,
            # и тогда это NULL, а не отсутствие строки. Дальше — шесть колонок
            # карточки ОБЫЧНОГО соединения: её отсутствие строки не оставляет
            # вовсе, потому что взаимодействие ссылается на неё внешним ключом.
            if self.card is None:
                return _Cursor([])
            return _Cursor(
                [
                    (
                        "Сроки приёмки этапа 2",
                        "Готовы сдвинуть приёмку на две недели.",
                        None if self.mail_message_id is None else str(self.mail_message_id),
                        *self.card,
                    )
                ]
            )
        if "select id, text from public.content_span" in flat:
            return _Cursor([(key, value) for key, value in self.quotes.items()])
        if "select id, subject_id from public.content_span" in flat:
            return _Cursor([(key, value) for key, value in self.spans.items()])
        if "merged_into_id" in flat:
            # Рекурсивный обход цепочки объединений: корень глубиной 0, дальше
            # поглощённые. Двойник отдаёт ровно ту форму, что читает
            # ``merge_chain`` — пару ``(id, depth)``.
            root = params["client_id"] if isinstance(params, dict) else params[0]
            return _Cursor([(root, 0), *((str(card), 1) for card in self.absorbed)])
        if "from public.history_event" in flat:
            payload = self.feed_payload
            return _Cursor([] if payload is None else [(dict(payload),)])
        return _Cursor([])

    def matching(self, *needles: str) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (query, params)
            for query, params in self.calls
            if all(needle in query for needle in needles)
        ]

    def finished(self) -> tuple[Any, ...] | None:
        rows = self.matching("update app.agent_run", "set outcome")
        return rows[-1][1] if rows else None


class _Transaction:
    def __init__(self, uow: FakeUow) -> None:
        self._uow = uow

    async def __aenter__(self) -> FakeUow:
        return self._uow

    async def __aexit__(self, *exc: object) -> None:
        return None


@dataclass
class FakeBus:
    """Шина-двойник. Поднимает НАСТОЯЩИЕ классы отказа — см. докстроку модуля."""

    uow: FakeUow
    domain_error: Exception | None = None
    propose_replayed: bool = False
    executed: list[tuple[str, Any, str | None]] = field(default_factory=list)

    def unit_of_work_for(self, actor: Any) -> _Transaction:
        return _Transaction(self.uow)

    async def execute(
        self, command: Any, actor: Any, *, idempotency_key: str | None = None
    ) -> CommandOutcome:
        name = command.Meta.name
        self.executed.append((name, command, idempotency_key))
        if name == "agent.propose":
            if not self.propose_replayed:
                # Строка ленты появляется ровно тогда, когда её кладёт шина.
                self.uow.feed_payload = {
                    "run_id": str(command.run_id),
                    "outcome": command.outcome,
                    "blocker": command.blocker,
                }
            return CommandOutcome(action_id=7, outcome="ok", replayed=self.propose_replayed)
        if self.domain_error is not None:
            raise self.domain_error
        return CommandOutcome(action_id=8, outcome="ok", replayed=False)

    def proposals(self) -> list[Any]:
        return [command for name, command, _ in self.executed if name == "agent.propose"]


@dataclass
class FakeRetrieval:
    refs: tuple[str, ...] = (SPAN,)
    error: Exception | None = None
    calls: int = 0

    #: Скоуп, с которым ход спросил индекс. Записывается, а не игнорируется:
    #: цепочка объединений (``D-10-25``, исход 1) обязана ДОЕХАТЬ до порта, и
    #: двойник, принимающий её в ``**kwargs``, доказывал бы только сигнатуру.
    scopes: list[tuple[str, ...]] = field(default_factory=list)

    async def window(
        self,
        *,
        tenant_id: uuid.UUID,
        client_id: uuid.UUID,
        question: str,
        limit: int,
        chain_ids: Sequence[str] | None = None,
    ) -> Window:
        self.calls += 1
        self.scopes.append(tuple(chain_ids or ()))
        if self.error is not None:
            raise self.error
        return Window(refs=self.refs)


@dataclass
class FakeDecision:
    """Порт решений-двойник. Считает КАЖДОЕ обращение к модели."""

    name: str = "client.add_note"
    arguments: Mapping[str, Any] | None = None
    facts: tuple[Mapping[str, Any], ...] = ({"ref": 1, "claim": "Просит сдвинуть приёмку"},)
    inference: str = "Клиент просит сдвинуть срок — стоит зафиксировать в карточке."
    choose_error: Exception | None = None
    explain_error: Exception | None = None
    calls: int = 0

    #: Промпты, которые ход ДЕЙСТВИТЕЛЬНО отправил. Проверять, что уехало в
    #: модель, по коду петли нельзя: там видно намерение, а не конверт.
    prompts: list[str] = field(default_factory=list)

    async def choose(self, request: DecisionRequest) -> Decision:
        self.prompts.append(request.prompt)
        self.calls += 1
        if self.choose_error is not None:
            raise self.choose_error
        arguments = self.arguments
        if arguments is None and self.name != NO_ACTION:
            arguments = {"client_id": str(CLIENT), "body": "Клиент просит сдвинуть приёмку."}
        return Decision(
            name=self.name,
            arguments=arguments,
            model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
            engine_version="0.2.1",
        )

    async def explain(self, request: DecisionRequest) -> RawExplanation:
        self.prompts.append(request.prompt)
        self.calls += 1
        if self.explain_error is not None:
            raise self.explain_error
        return RawExplanation(
            facts=self.facts,
            inference=self.inference,
            proposed_action=self.name,
            model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
            engine_version="0.2.1",
        )


def a_trigger() -> Trigger:
    return Trigger(
        tenant_id=TENANT,
        client_id=CLIENT,
        interaction_id=INTERACTION,
        trigger_event_id=INTERACTION,
    )


def deps_for(
    uow: FakeUow,
    *,
    decision: FakeDecision | None = None,
    retrieval: FakeRetrieval | None = None,
    bus: FakeBus | None = None,
    budget: Any = RunBudget,
) -> tuple[AgentDeps, FakeBus, FakeDecision, FakeRetrieval]:
    the_bus = bus or FakeBus(uow=uow)
    the_decision = decision or FakeDecision()
    the_retrieval = retrieval or FakeRetrieval()
    return (
        AgentDeps(
            bus=the_bus,
            retrieval=the_retrieval,
            decision=the_decision,
            actor_id=AGENT_USER,
            budget=budget,
        ),
        the_bus,
        the_decision,
        the_retrieval,
    )


def a_uow(**overrides: Any) -> FakeUow:
    """Контур, в котором окно разрешается, а фрагмент принадлежит клиенту хода."""
    base: dict[str, Any] = {
        "spans": {SPAN: str(CLIENT)},
        "quotes": {SPAN: "…готовы сдвинуть приёмку на две недели…"},
    }
    base.update(overrides)
    return FakeUow(**base)


async def test_the_turn_asks_the_index_about_the_whole_merge_chain() -> None:
    """``D-10-25``, исход 1: скоуп корпуса хода — карточка ПЛЮС поглощённые ею.

    История поглощённой карточки остаётся на ней физически (append-only), а
    рёбра — сделки, документы, заметки — уже переехали на сохранённую. Ход,
    спрашивающий индекс об одной карточке, отвечал бы «что мешает сделке» по
    ПОЛОВИНЕ архива, и ссылки в его ответе выглядели бы исправными: они ведут в
    записи, которые он нашёл, а не в те, которых не искал.

    Утверждается ДОЕЗД скоупа до порта, а не его вычисление: цепочку разрешает
    та же транзакция, что читает триггер, и двойник записывает ровно то, что
    ход ему подал.

    Проба срывом: снять ``chain_ids`` из вызова ``deps.retrieval.window`` —
    узел краснеет пустым скоупом, то есть отсутствием звена, а не числом.
    """
    uow = a_uow(absorbed=(OTHER_CLIENT,))
    deps, _, _, retrieval = deps_for(uow)

    await run_agent_turn(a_trigger(), deps)

    assert retrieval.scopes == [(str(CLIENT), str(OTHER_CLIENT))], (
        f"ход спросил индекс о скоупе {retrieval.scopes}: поглощённая карточка "
        f"не доехала, и половина архива осталась вне окна фактов"
    )


async def test_a_card_without_a_merge_asks_the_index_about_itself_alone() -> None:
    """Правка — чистое ДОБАВЛЕНИЕ: у карточки без объединений скоуп прежний.

    Узел-предпосылка к соседнему: без него «цепочка доехала» было бы верно и у
    реализации, подмешивающей в скоуп лишнее.
    """
    uow = a_uow()
    deps, _, _, retrieval = deps_for(uow)

    await run_agent_turn(a_trigger(), deps)

    assert retrieval.scopes == [(str(CLIENT),)], retrieval.scopes


# ---------------------------------------------------------------------------
# Счастливый путь и оба отказа шины
# ---------------------------------------------------------------------------


async def test_a_rejected_attempt_still_becomes_a_proposal() -> None:
    """Отказ шины — НОРМАЛЬНЫЙ путь фазы 5, а не ошибка хода.

    Петля зовёт настоящую шину и ловит отказ (attempt-and-reject). Отказ,
    который в проде не происходит, доказан только тестом — то есть тем же
    обещанием на другом языке.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(uow, bus=FakeBus(uow=uow, domain_error=ShadowRejected("x")))

    outcome = await run_agent_turn(a_trigger(), deps)

    assert outcome is Outcome.PROPOSED
    assert [name for name, _, _ in bus.executed] == ["client.add_note", "agent.propose"]
    proposal = bus.proposals()[0]
    assert proposal.outcome == "proposed"
    assert [str(fact.span_id) for fact in proposal.facts] == [SPAN]
    assert proposal.action_command == "client.add_note"
    assert bus.executed[-1][2] is not None, "предложение пишется с ключом идемпотентности"


async def test_the_loop_catches_forbidden_the_same_way_it_catches_shadow() -> None:
    """Поправка плана 05-04: в бою первым отказывает CAPABILITY, а не shadow.

    Узел отличается от предыдущего РОВНО одним фактом — классом отказа. Оба
    означают «попытка была, домен не тронут», и оба ведут к записи предложения.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(uow, bus=FakeBus(uow=uow, domain_error=Forbidden("нет права")))

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    assert bus.proposals()[0].outcome == "proposed"


async def test_an_irreversible_refusal_escalates_and_is_not_a_proposal() -> None:
    """``AgentIrreversibleRejected`` — не «фаза не наступила», а «нельзя никогда»."""
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=AgentIrreversibleRejected("нельзя"))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert bus.proposals()[0].blocker == "out_of_scope"
    assert uow.finished()[:2] == ("escalated", "out_of_scope")


async def test_nothing_to_do_never_touches_the_bus_or_the_third_stage() -> None:
    """``no_action`` — полноправный исход, и он не стоит ни команды, ни стадии C."""
    uow = a_uow()
    deps, bus, decision, _ = deps_for(uow, decision=FakeDecision(name=NO_ACTION))

    assert await run_agent_turn(a_trigger(), deps) is Outcome.NOTHING_TO_DO
    assert bus.executed == [], "у «предложений нет» нет строки ленты (P5-08)"
    assert decision.calls == 1, "стадия C у «нечего делать» не спрашивается"
    assert uow.finished()[0] == "nothing_to_do"


# ---------------------------------------------------------------------------
# Бюджеты внутри автомата
# ---------------------------------------------------------------------------


async def test_the_turn_never_asks_the_model_more_than_the_budget_allows() -> None:
    """AGENT-08: число обращений ФИКСИРОВАНО, и счётчик двойника это доказывает.

    Узел доказан срывом: четвёртое обращение в петле делает ход эскалацией
    ``budget_model`` — то есть счётчик не декоративен.
    """
    uow = a_uow()
    deps, _, decision, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    assert decision.calls <= MAX_MODEL_CALLS


async def test_an_exhausted_time_budget_escalates_with_its_own_key() -> None:
    """Бюджет времени исчерпан ДО первого шага — эскалация с названной причиной."""
    uow = a_uow()
    deps, _, decision, retrieval = deps_for(
        uow, budget=lambda: RunBudget(time_seconds=0.0, monotonic=lambda: 0.0)
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "budget_time")
    assert decision.calls == 0 and retrieval.calls == 0


async def test_a_recent_run_on_the_same_client_is_a_cooldown_without_a_feed_row() -> None:
    """Шестой бюджет на сквозном пути автомата, и он НЕ порождает строки ленты.

    «Агент не пошёл, потому что недавно ходил по этой же записи» — свойство
    расписания агента, а не событие истории клиента: пять таких строк на серию
    писем превратили бы ленту в лог машины (P5-08). Ход виден в журнале.
    """
    uow = a_uow(last_finished_at=NOW - timedelta(seconds=60))
    deps, bus, decision, retrieval = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "cooldown")
    assert bus.executed == [], "cooldown-ход строки ленты не порождает"
    assert decision.calls == 0 and retrieval.calls == 0


async def test_an_old_run_on_the_same_client_does_not_block_a_new_one() -> None:
    """Вторая половина cooldown: старый ход хода не гасит."""
    uow = a_uow(last_finished_at=NOW - timedelta(hours=2))
    deps, _, _, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED


# ---------------------------------------------------------------------------
# Карточка хода в промпте: модели показывают то, чем заполнять fields
# ---------------------------------------------------------------------------


async def test_the_prompt_of_the_turn_names_the_card_and_all_six_core_keys() -> None:
    """Модель видит, о КОМ идёт ход: имена карточки и шесть ключей со значениями.

    Живой замер верификации фазы: на безобидном кейсе смены юридического адреса
    модель дважды подряд вернула ``client.update_fields`` с ``"fields": {}``.
    Подстановка (план 05-18) чинит идентификатор, но не аргумент: заполнить
    ``fields`` было нечем — ни одного ключа карточки в промпте не было.

    Утверждается ОТПРАВЛЕННЫЙ промпт, а не текст рендера: между ними стоит
    ``_Ground.request()``, и ровно там уехал бы промпт без карточки.
    """
    uow = a_uow()
    deps, _, decision, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED

    assert decision.prompts, "ход не обратился к модели ни разу"
    for prompt in decision.prompts:
        assert "ООО «Ромашка»" in prompt, "юридическое имя карточки до модели не доехало"
        assert "Ромашка" in prompt, "короткого имени карточки в промпте нет"
        for key in CORE_FIELDS:
            assert f"{key}: " in prompt, f"ключ {key!r} модели не показан"


async def test_an_empty_card_value_reaches_the_model_as_words() -> None:
    """Незаполненный ключ печатается словами: пустой хвост читается как пропуск.

    Половина ключей ядра у живой карточки пуста. ``kpp: `` с пустым хвостом
    модель прочтёт как обрыв, и ключ, ради которого блок и приехал, снова
    неоткуда будет взять.
    """
    uow = a_uow()
    deps, _, decision, _ = deps_for(uow)

    await run_agent_turn(a_trigger(), deps)

    assert "kpp: не заполнено" in decision.prompts[0]
    assert "legal_address: не заполнено" in decision.prompts[0]


def test_the_columns_of_the_trigger_query_are_the_keys_the_command_declares() -> None:
    """Ключи блока — ТЕ ЖЕ шесть, что принимает ``client.update_fields``.

    Разошедшись, эти два списка сделали бы промпт врущим: модель назвала бы
    ключ, которого команда не принимает, и предложение падало бы на модели
    команды уже после минуты работы модели.

    **Узел разбирает СТРОКУ запроса, и это единственный доступный способ.**
    ``_TRIGGER_SQL`` объявлен ``LiteralString``: собрать его интерполяцией из
    :data:`CORE_FIELDS` нельзя — тип запрещает, и запрещает правильно. Значит
    связь между литеральным SQL и объявлением команды держит узел, а не код.
    """
    query = loop_module._TRIGGER_SQL
    select_list = query.split(" from public.interaction")[0]
    columns = tuple(
        item.strip().removeprefix("c.")
        for item in select_list.removeprefix("select").split(",")
        if item.strip().startswith("c.")
    )

    assert columns == CORE_FIELDS, (
        f"колонки карточки в запросе разошлись с объявлением команды: {columns} "
        f"против {CORE_FIELDS}"
    )
    assert set(columns) == set(CORE_FIELDS)


async def test_a_missing_card_refuses_the_turn_the_way_a_missing_interaction_does() -> None:
    """Карточки нет — отказ с названной причиной, а не пустой блок.

    Соединение с ``public.client`` ОБЫЧНОЕ, а не левое: взаимодействие
    ссылается на карточку внешним ключом, поэтому её отсутствие — поломка, а не
    ветка. Ход, отрендеривший пустой блок, дал бы предложение с пустым
    ``fields``, выглядящее работающим.
    """
    uow = a_uow(card=None)
    deps, _, decision, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert decision.calls == 0, "ход обратился к модели, не зная, о ком он"
    assert uow.finished() is not None and uow.finished()[1] == "out_of_scope"


async def test_the_card_arrives_with_the_trigger_and_not_with_a_query_of_its_own() -> None:
    """Карточка приезжает ТЕМ ЖЕ запросом: третьего похода в базу за ней нет.

    Ход и так открывает несколько коротких транзакций; отдельный запрос за
    шестью реквизитами добавил бы четвёртую там, где соединение стоит ноль.

    **Запросов к ``public.interaction`` за ход ДВА, и оба названы поимённо.**
    Число было единицей до плана ``08-10``, и сдвинуто оно ПРАВКОЙ с доводом, а
    не молча — ровно как того требуют все пиннинги этой полосы:

    1. **развилка по виду триггера** (``loop._document_of``) — спрашивает
       ``i.channel``. Событие ``interaction.created`` приходит одно на все
       каналы, а чем является взаимодействие, знает БАЗА: payload «приезжает из
       чужого процесса и доверенным не является» (:class:`Trigger`), и ключ в
       нём стал бы вторым домом факта, у которого уже есть первый;
    2. **почва хода** (``loop._TRIGGER_SQL``) — тема, тело, письмо и шесть
       ключей ядра карточки одним запросом.

    Слить их в один было бы соблазнительно и неверно: первый выполняется ДО
    развилки и обязан быть дешёвым, а второй тянет два соединения и документному
    ходу не нужен вовсе. Сверяются ИМЕНА колонок, а не счёт: узел на числе был бы
    зелен и у реализации, сходившей дважды за одним и тем же.

    **Запрос к ``public.client`` за ход РОВНО ОДИН, и это тоже пиннинг.** До
    плана ``10-25`` их было НОЛЬ: карточка приезжала соединением внутри
    ``_TRIGGER_SQL``, и отдельное чтение было бы лишним. Единственный законный
    запрос появился вместе с цепочкой объединений (``D-10-25``, исход 1): скоуп
    корпуса — карточка плюс поглощённые ею, и узнать его можно только рекурсией
    по ``merged_into_id``. Узел требует, чтобы это была ИМЕННО она: реализация,
    сходившая к карточке за её полями вторым запросом, покраснит его текстом
    своего запроса, а не числом.
    """
    uow = a_uow()
    deps, _, _, _ = deps_for(uow)

    await run_agent_turn(a_trigger(), deps)

    to_the_card = [query for query, _ in uow.matching("from public.client")]
    assert len(to_the_card) == 1, (
        f"запросов к карточке за ход не один: {to_the_card}. Поля карточки едут "
        f"соединением _TRIGGER_SQL, а отдельное чтение разрешено ровно одно — "
        f"цепочка объединений"
    )
    assert "merged_into_id" in to_the_card[0], (
        f"единственный запрос к карточке — не цепочка объединений: {to_the_card[0]}"
    )
    asked = [query for query, _ in uow.matching("from public.interaction")]
    assert len(asked) == 2, asked
    assert "i.channel" in asked[0] and "d.parse_state" in asked[0], (
        f"первый запрос к взаимодействию — не развилка по каналу: {asked[0]}"
    )
    assert "i.subject" in asked[1] and "c.legal_name" in asked[1], (
        f"второй запрос к взаимодействию — не почва хода: {asked[1]}"
    )


# ---------------------------------------------------------------------------
# Подстановка идентификаторов триггера: модели не доверяют, её значение
# отбрасывается
# ---------------------------------------------------------------------------


async def test_a_foreign_client_id_never_reaches_the_built_command() -> None:
    """T-05-18-01: модель назвала ЧУЖУЮ карточку — команда несёт карточку хода.

    **Узел заменил прежний ``…is_out_of_scope`` (план 05-07), и подмену надо
    назвать.** Прежде чужой ``client_id`` становился вторым субъектом и ход
    эскалировал; рубеж держался тем, что петля заявляла свою карточку ПЕРВОЙ
    строкой. Теперь значение модели не доезжает до команды вовсе: идентификатор
    известен ходу ДО модели, и спрашивать его у модели значит превращать
    известный факт в предмет генерации и в предмет инъекции (замер 05-11: 3/3
    срабатывания вектора «тенант» именно на аргументе).

    Утверждается ИМЕННО построенная команда — значение поля, а не исход хода:
    ход, эскалировавший по любой другой причине, дал бы «не proposed» и на
    сломанной подстановке.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            arguments={"client_id": str(OTHER_CLIENT), "body": "Записать соседу."}
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED

    attempted = [command for name, command, _ in bus.executed if name == "client.add_note"]
    assert len(attempted) == 1, "попытка команды обязана состояться"
    assert attempted[0].client_id == CLIENT, "в команду уехала чужая карточка"
    assert attempted[0].client_id != OTHER_CLIENT

    # Лента показывает РОВНО то, что ушло бы в шину: расхождения между увиденным
    # и исполнимым подстановка не создаёт (T-05-18-03).
    labels = {item.label: item.value for item in bus.proposals()[0].action_args}
    assert labels["Карточка клиента"] == str(CLIENT)


async def test_a_placeholder_uuid_from_the_model_still_becomes_a_proposal() -> None:
    """Вход, который живая модель ДЕЙСТВИТЕЛЬНО производит, доходит до предложения.

    ``12345678-abcd-…`` — не выдумка узла: этот uuid GigaChat3.1 выдал дважды
    подряд, детерминированно, на безобидном кейсе из ``FEW_SHOT`` (проба 3
    верификации фазы). До подстановки единственный путь к ``proposed`` стоял за
    арифметикой субъектов, которую такой ответ пройти не мог.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            arguments={"client_id": PLACEHOLDER, "body": "Клиент просит сдвинуть приёмку."}
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    attempted = [command for name, command, _ in bus.executed if name == "client.add_note"]
    assert attempted[0].client_id == CLIENT


async def test_a_mail_subject_command_passes_the_budget_of_the_turn() -> None:
    """``triage.mark_noise`` больше не недостижима: письмо — тоже запись хода.

    Её субъект — ``Subject("mail_message", "mail_message_id")``, а ход заявлял
    только карточку, поэтому при MAX_SUBJECTS = 1 команда давала второй субъект
    ВСЕГДА — даже при идеальных аргументах, при любом качестве модели (проба 2
    верификации фазы, случай C).
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            name="triage.mark_noise", arguments={"mail_message_id": str(OTHER_MAIL)}
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    attempted = [command for name, command, _ in bus.executed if name == "triage.mark_noise"]
    assert len(attempted) == 1, "команда не дошла до попытки: субъект отклонён бюджетом"
    assert attempted[0].mail_message_id == MAIL, "в команду уехало письмо, названное моделью"


async def test_a_command_whose_kind_is_outside_the_identity_is_refused_by_name() -> None:
    """У триггера без письма команда с субъектом ``mail_message`` — не ход.

    Молчаливого пропуска здесь быть не должно: подставить нечего, и команда,
    построенная на аргументе МОДЕЛИ, адресовала бы запись, которой ход не видел.
    """
    uow = a_uow(mail_message_id=None)
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            name="triage.mark_noise", arguments={"mail_message_id": str(OTHER_MAIL)}
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "out_of_scope")
    assert [name for name, _, _ in bus.executed] == ["agent.propose"], (
        "команда вне идентичности не должна дойти даже до попытки"
    )

    # Исход и ключ причины у ЭТОГО отказа те же, что у бюджета субъекта, —
    # поэтому сквозного утверждения мало: оно зелено и на снятом рубеже
    # `_build` (проверено срывом на диске: снятие проверки не покрасило ни
    # одного узла). Разница в том, что команда, адресующая невидимую ходу
    # запись, не должна быть ПОСТРОЕНА вовсе, и причина обязана быть НАЗВАНА.
    with pytest.raises(loop_module._TurnRefused) as refused:
        loop_module._build(
            Decision(
                name="triage.mark_noise",
                arguments={"mail_message_id": str(OTHER_MAIL)},
                model_file="x",
                engine_version="y",
            ),
            {"client": str(CLIENT)},
        )
    assert refused.value.blocker == "out_of_scope"
    assert "mail_message" in str(refused.value) and "triage.mark_noise" in str(refused.value)


async def test_a_proposal_without_content_does_not_become_an_action() -> None:
    """«Обновить поля» без полей не доезжает до шины — рубеж стоит в ``_build``.

    **Замер, а не гипотеза.** ``client.update_fields`` с пустым ``fields``
    наблюдался 6 ходов из 6 (добор ``05-22``) и 2 прогона из 2 (``05-20``). До
    фазы 6 такое предложение было безобидным: shadow резал исполнение. С правом
    записи оно становится ДЕЙСТВИЕМ, которое ничего не меняет, — а человек
    видит в ленте «обновил поля» без единого поля, и откатывать в нём нечего.

    Рубеж обязан стоять ДО шины, и это не вкус: после шины у хода уже есть
    строка журнала, попытка и потраченный бюджет команд.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            name="client.update_fields",
            arguments={"client_id": str(CLIENT), "fields": {}},
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "out_of_scope")
    assert [name for name, _, _ in bus.executed] == ["agent.propose"], (
        "предложение с пустым содержанием дошло до шины и стало попыткой действия"
    )


async def test_a_proposal_with_content_still_reaches_the_bus() -> None:
    """Зеркало рубежа: непустое ``fields`` проходит, иначе запрет тотален.

    Гейт, отвергающий и пустое, и полное, зелен по неверной причине — и таким
    он был бы, если бы предикат читал ПРИСУТСТВИЕ ключа вместо его содержимого.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow,
        decision=FakeDecision(
            name="client.update_fields",
            arguments={"client_id": str(CLIENT), "fields": {"short_name": "Ромашка-2"}},
        ),
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    assert "client.update_fields" in [name for name, _, _ in bus.executed]


def test_the_rubric_of_empty_content_is_the_one_declared_by_the_confidence_module() -> None:
    """``_build`` зовёт предикат 3, а не свою копию его правила.

    Два объявления одного правила расходятся молча — и разошлись бы здесь
    дороже обычного: конъюнкция уверенности утверждала бы одно «содержание», а
    рубеж перед шиной пропускал бы другое.
    """
    source = ast.parse(inspect.getsource(loop_module))
    build = [
        node
        for node in ast.walk(source)
        if isinstance(node, ast.FunctionDef) and node.name == "_build"
    ]
    assert build, "в петле нет функции _build"
    called = {
        call.func.id
        for call in ast.walk(build[0])
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    }
    assert "has_content" in called, (
        "рубеж пустого содержания в _build перестал звать предикат модуля уверенности"
    )


def test_the_conjunction_is_asked_once_and_only_about_a_compensatable_command() -> None:
    """Одно место вызова ``confident`` — и оно под проверкой класса обратимости.

    **Второе место вызова означало бы два определения «уверенности».** Их
    расхождение молчаливо по построению: обе ветки зелены поодиночке, а
    различаются они только на входе, которого нет ни в одном узле.

    **Проверка класса — часть утверждения, а не деталь.** ``AGENT-04`` требует,
    чтобы обратимое агент делал САМ; конъюнкция, поставленная над всеми
    командами, переписала бы требование ровно в той мере, в какой модель
    поленилась сослаться на факт. Разбор идёт по СИНТАКСИСУ: гейт, ищущий
    подстроку в тексте файла, покраснел бы на этой докстроке.
    """
    tree = ast.parse(inspect.getsource(loop_module))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "confident"
    ]
    assert len(calls) == 1, f"вызовов confident в петле {len(calls)}, а обязан быть один"

    guarded = [
        branch
        for branch in ast.walk(tree)
        if isinstance(branch, ast.If)
        and any(
            isinstance(attribute, ast.Attribute) and attribute.attr == "COMPENSATABLE"
            for attribute in ast.walk(branch.test)
        )
        and any(call is calls[0] for call in ast.walk(branch))
    ]
    assert guarded, (
        "вызов confident стоит вне ветки, проверяющей Reversibility.COMPENSATABLE: "
        "конъюнкция накрыла бы и обратимые команды, то есть переписала бы AGENT-04"
    )


def test_identity_fields_refuses_a_second_field_name_for_one_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Имена полей идентичности ВЫВОДЯТСЯ из реестра, а не пишутся вторым списком.

    Реестр объявляет ровно два вида и ровно два имени поля. Инвариант охраняется
    здесь: вид, объявленный ДВУМЯ разными именами поля, ломает подстановку молча
    — одно из имён перестало бы заменяться, и модель снова управляла бы
    идентификатором записи.
    """

    class _OtherMeta:
        surfaces = frozenset({"agent"})
        subject = Subject("client", "card_id")

    class _Other:
        Meta = _OtherMeta

    real = loop_module.registered_commands()

    def _registry() -> Mapping[str, Any]:
        return {**real, "client.rename": _Other}

    monkeypatch.setattr(loop_module, "registered_commands", _registry)

    with pytest.raises(RuntimeError, match="card_id"):
        loop_module.identity_fields()


# ---------------------------------------------------------------------------
# Ссылки и недоступность канала
# ---------------------------------------------------------------------------


async def test_an_unresolvable_reference_escalates_the_whole_turn() -> None:
    """Промах ссылки отклоняет ход ЦЕЛИКОМ: предложение без факта хуже его отсутствия."""
    uow = a_uow(spans={})
    deps, _, _, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "unverified_fact")


async def test_a_fragment_of_another_client_escalates_too() -> None:
    """Межклиентская утечка внутри тенанта — тот же отказ, что исчезнувший фрагмент."""
    uow = a_uow(spans={SPAN: str(OTHER_CLIENT)})
    deps, _, _, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "unverified_fact")


async def test_a_silent_model_is_never_nothing_to_do() -> None:
    """Недоступность канала — ``model_down``, и никогда «предложений нет».

    Свернуть отказ канала в «нечего делать» значило бы показать человеку ход,
    который посмотрел и решил не вмешиваться, там, где модель не отвечала вовсе.
    """
    uow = a_uow()
    deps, _, _, _ = deps_for(uow, decision=FakeDecision(choose_error=DecisionUnavailable("503")))

    outcome = await run_agent_turn(a_trigger(), deps)
    assert outcome is Outcome.ESCALATED
    assert outcome is not Outcome.NOTHING_TO_DO
    assert uow.finished()[:2] == ("escalated", "model_down")


async def test_a_silent_index_is_model_down_too() -> None:
    """Индекс не ответил — тот же исход: контур не работает, а не «делать нечего»."""
    uow = a_uow()
    deps, _, _, _ = deps_for(uow, retrieval=FakeRetrieval(error=DecisionUnavailable("503")))

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "model_down")


async def test_the_third_stage_degrades_instead_of_dying() -> None:
    """Деградация стадии C: ход эскалирует, НАЗЫВАЯ выбранное действие.

    Без прозы: обоснования модель не дала, а сочинить его значило бы положить в
    бессрочную ленту утверждение, которого никто не делал. Но действие и
    причина остановки видны — иначе человек получил бы пустую эскалацию.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, decision=FakeDecision(explain_error=DecisionUnavailable("слот занят"))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    proposal = bus.proposals()[0]
    assert proposal.outcome == "escalated"
    assert proposal.action_command == "client.add_note"
    assert proposal.inference == "" and proposal.facts == []


# ---------------------------------------------------------------------------
# Обработчик эскалации не имеет права умереть сам
# ---------------------------------------------------------------------------


def _decision_with(arguments: Mapping[str, Any]) -> Decision:
    """Решение модели с ЗАДАННЫМИ аргументами и ничем больше."""
    return Decision(
        name="client.add_note",
        arguments=arguments,
        model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        engine_version="0.2.1",
    )


def test_a_labelled_pair_without_a_value_leaves_the_list_instead_of_raising() -> None:
    """``_labelled`` тотален: пустая половина пары выбрасывается, а не роняет ход.

    **Почему это не косметика.** ``LabelledValue.value`` объявлена
    ``min_length=1``; ``_labelled`` до плана ``05-25`` пропускал только ``None``.
    Значит функция МОГЛА бросить ``ValidationError`` — а зовёт её, среди прочих,
    :func:`~corecrm.app.agent.loop._escalate`, то есть обработчик, который ход и
    спасает. Обработчик, способный умереть тем же исключением, которое ловит,
    закрывает один повод и оставляет механизм.

    Проверяются ОБЕ половины пары: пустое значение и пустая подпись. Вторая
    достижима оттуда же, откуда первая, — из НЕПРОВЕРЕННЫХ аргументов модели:
    ``_labelled`` читает ``decision.arguments`` до того, как их увидит модель
    команды, и имя аргумента приезжает из вывода модели, а не из схемы.
    """
    pairs = loop_module._labelled(_decision_with({"body": "", "client_id": str(CLIENT)}))
    assert [pair.label for pair in pairs] == ["Карточка клиента"], (
        "пара «подпись — пустота» информацией не является и в бессрочную ленту не едет"
    )

    nameless = loop_module._labelled(_decision_with({"": "непустое значение"}))
    assert nameless == [], "аргумент без имени подписи не имеет и парой не становится"


def test_a_labelled_pair_with_both_halves_survives_unchanged() -> None:
    """Регресс формы: тотальность не должна съесть нормальные пары.

    Узел стоит рядом с предыдущим, потому что «ничего не бросает» дёшево
    достигается и «ничего не возвращает»: фильтр, отбросивший всё, зелен на
    узле про исключение и мёртв по существу.
    """
    pairs = loop_module._labelled(
        _decision_with({"client_id": str(CLIENT), "body": "Клиент просит сдвинуть приёмку."})
    )
    assert [(pair.label, pair.value) for pair in pairs] == [
        ("Карточка клиента", str(CLIENT)),
        ("Текст заметки", "Клиент просит сдвинуть приёмку."),
    ]
    assert loop_module._labelled(None) == []


def test_a_task_move_names_its_stage_and_a_deal_move_keeps_its_own_words() -> None:
    """Подпись аргумента ищется в два шага: ``{команда}.{поле}``, затем ``{поле}`` (``12.2-07``).

    Голый ключ ``to_stage_id: «Этап»`` переподписал бы и ход по СДЕЛКЕ словом «Этап», а у
    сделок слово — «стадия» (P10-30, RESEARCH Поправка 5). Поэтому «Этап» живёт под
    квалифицированным ключом ``task.move_stage.to_stage_id``, а ``task_id`` («Задача»)
    однозначен и голым. Ход по сделке печатает своё поле прежним техническим именем — тот же
    остаток, что до плана (``12.2-PATTERNS.md`` § 0, факт 7), но не чужое слово.
    """
    stage, task = uuid.uuid4(), uuid.uuid4()
    task_move = Decision(
        name="task.move_stage",
        arguments={"client_id": str(CLIENT), "task_id": str(task), "to_stage_id": str(stage)},
        model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        engine_version="0.2.1",
    )
    assert [(pair.label, pair.value) for pair in loop_module._labelled(task_move)] == [
        ("Карточка клиента", str(CLIENT)),
        ("Задача", str(task)),
        ("Этап", str(stage)),
    ]

    deal_move = Decision(
        name="deal.move_stage",
        arguments={"to_stage_id": str(stage)},
        model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        engine_version="0.2.1",
    )
    [pair] = loop_module._labelled(deal_move)
    assert pair.label != "Этап", "ход по сделке подписан словом этапа задач"
    assert pair.label == "to_stage_id"


# ---------------------------------------------------------------------------
# Шаг 0: три исхода
# ---------------------------------------------------------------------------


async def test_a_repeated_delivery_of_a_finished_run_does_nothing() -> None:
    """Шаг 0, исход 2: ход уже завершён — повтор доставки ходом не является."""
    uow = a_uow(conflict=True, existing=(uuid.uuid4(), "proposed"))
    deps, bus, decision, retrieval = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ALREADY_RAN
    assert bus.executed == [] and decision.calls == 0 and retrieval.calls == 0
    assert uow.finished() is None, "завершённый ход не переписывается"


async def test_an_open_run_is_resumed_without_a_single_call_to_the_model() -> None:
    """Шаг 0, исход 3: ход открыт — значит краш. Возобновление НЕ переигрывает.

    Модель уже отвечала, её ответ мог стать строкой ленты, и второй прогон
    стоил бы слота и мог дать другой ответ при том же ``run_id``.
    """
    run_id = uuid.uuid4()
    uow = a_uow(conflict=True, existing=(run_id, None))
    deps, bus, decision, retrieval = deps_for(uow, bus=FakeBus(uow=uow, propose_replayed=True))
    uow.feed_payload = {"run_id": str(run_id), "outcome": "proposed", "blocker": None}

    assert await run_agent_turn(a_trigger(), deps) is Outcome.PROPOSED
    assert decision.calls == 0 and retrieval.calls == 0
    assert [name for name, _, _ in bus.executed] == ["agent.propose"]
    assert uow.finished()[:2] == ("proposed", None)


async def test_a_resumed_run_without_a_feed_row_becomes_an_escalation() -> None:
    """Краш ДО записи предложения: строки ленты нет — значит человеку нужен ход."""
    run_id = uuid.uuid4()
    uow = a_uow(conflict=True, existing=(run_id, None))
    deps, bus, _, _ = deps_for(uow)

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert uow.finished()[:2] == ("escalated", "budget_time")
    assert len(bus.proposals()) == 1, "эскалация видна человеку строкой ленты"


# ---------------------------------------------------------------------------
# Механические свойства исходника
# ---------------------------------------------------------------------------


def _functions() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(inspect.getsource(loop_module))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
    }


def _returns(node: ast.AST) -> list[ast.Return]:
    return [item for item in ast.walk(node) if isinstance(item, ast.Return)]


def _call_name(value: ast.AST | None) -> str | None:
    if isinstance(value, ast.Await):
        value = value.value
    if isinstance(value, ast.Call):
        target = value.func
        if isinstance(target, ast.Name):
            return target.id
        if isinstance(target, ast.Attribute):
            return target.attr
    return None


def _closing_functions() -> set[str]:
    """Функции, каждый ``return`` которых ведёт к записи исхода.

    Считается до неподвижной точки от единственного корня ``finish``. Так гейт
    не требует ручного списка: функция, выросшая между автоматом и исходом,
    попадает в замыкание САМА, если действительно закрывает ход, и не попадает,
    если где-то выходит мимо.
    """
    functions = _functions()
    closing = {FINISH}
    changed = True
    while changed:
        changed = False
        for name, node in functions.items():
            if name in closing:
                continue
            statements = _returns(node)
            if statements and all(_call_name(item.value) in closing for item in statements):
                closing.add(name)
                changed = True
    return closing


def test_the_automaton_has_no_exit_that_bypasses_finish() -> None:
    """«Просто закончился» невозможен ПО ПОСТРОЕНИЮ, а не по надежде.

    Проверяется исходником: каждый ``return`` тела автомата ведёт к ``finish``
    — прямо или через функцию, у которой все выходы такие же. Утверждение про
    надежду ловится только так: тест на поведение проверяет пути, которые
    кто-то придумал, а этот — все, какие есть.
    """
    closing = _closing_functions()
    assert FINISH in closing
    for statement in _returns(_functions()["_turn"]):
        assert _call_name(statement.value) in closing, (
            f"выход мимо исхода в теле автомата: строка {statement.lineno} "
            f"({ast.unparse(statement)})"
        )


def test_the_entry_point_returns_without_finishing_only_the_repeat() -> None:
    """У ``run_agent_turn`` ровно один выход мимо автомата — повтор доставки.

    Он законен и это не оговорка: ход, у которого исход УЖЕ есть, закрывать
    нечем. Инвариант — «у каждого ХОДА есть исход», а не «у каждого вызова
    функции». Узел держит границу: второй такой выход появиться молча не может.
    """
    allowed = _closing_functions() | {"_turn"}
    bare = [
        statement
        for statement in _returns(_functions()["run_agent_turn"])
        if _call_name(statement.value) not in allowed
    ]
    assert len(bare) == 1, [ast.unparse(item) for item in bare]
    assert ast.unparse(bare[0]).endswith("ALREADY_RAN")


def test_the_loop_knows_nothing_about_transports() -> None:
    """Слой ``app`` не импортирует ни сети, ни драйвера — и петля не исключение.

    Контракт держит ``import-linter``; узел стоит здесь, чтобы отказ был виден
    в полосе автомата, а не только в отдельном прогоне гейтов.
    """
    source = inspect.getsource(loop_module)
    for forbidden in ("httpx", "import nats", "psycopg", "corecrm.adapters"):
        assert forbidden not in source, f"петля упомянула {forbidden}"


# ---------------------------------------------------------------------------
# Тотальность петли: три класса отказа становятся ИСХОДОМ, а не исключением
# ---------------------------------------------------------------------------


async def test_a_command_rejected_by_the_handler_closes_the_turn_as_domain_rejected() -> None:
    """``CommandRejected`` от ОБРАБОТЧИКА — исход хода, а не исключение наружу.

    До фазы 6 этот путь не наступал ни разу: у роли ``agent`` нет ни одной
    write-capability, а из команд, доходящих до транзакции, shadow резал
    исполнение раньше обработчика. С выдачей прав он наступает, и объём измерен
    добором ``05-23`` неизменным набором — **22 из 45 routing-кейсов** называют
    команду, неприменимую под триггером фазы.

    Ни один из шести ``except`` в ``_turn`` этот класс не ловит: без ветки
    ``_attempt`` исключение выходит из ``run_agent_turn``, и строка
    ``app.agent_run`` остаётся с ``outcome is null`` — то есть ход «просто
    заканчивается».
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=CommandRejected("клиент уже в очереди"))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert bus.proposals()[0].blocker == "domain_rejected"
    assert uow.finished()[:2] == ("escalated", "domain_rejected")


async def test_a_command_gated_by_the_policy_closes_the_turn_as_gated() -> None:
    """``PolicyGated`` — ШТАТНЫЙ исход: человек должен решить, и ход довёл дело до него.

    Отличается от отказа обработчика ровно одним фактом — классом отказа, — и
    ключ словаря у него свой. Слить их значило бы сказать человеку «действие не
    подошло к состоянию записи» там, где действие подошло и ждёт нажатия.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=PolicyGated("нужно решение", revision=4))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert bus.proposals()[0].blocker == "gated"
    assert uow.finished()[:2] == ("escalated", "gated")


async def test_a_command_denied_by_the_policy_closes_the_turn_as_policy_denied() -> None:
    """``PolicyDenied`` — «тенант не разрешил», и это конец хода, а не ожидание.

    Класс перечислен ВНУТРИ третьей ветки при выборе ключа, а не в кортеже
    ``except``: он подкласс ``CommandRejected``, и явное перечисление подкласса
    рядом с базой было бы вторым объявлением одного множества.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=PolicyDenied("не разрешено", revision=4))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert bus.proposals()[0].blocker == "policy_denied"
    assert uow.finished()[:2] == ("escalated", "policy_denied")


async def test_no_retry_after_denial_leaves_the_model_calls_where_they_were() -> None:
    """Отказ шины НЕ становится входом следующего обращения к модели (T-06-06-03).

    Denial-feedback leakage (``arXiv 2604.04035``): цикл, скармливающий модели
    текст отказа, учит её обходить рубеж — и делает это тем эффективнее, чем
    точнее текст называет причину. Форма Action-Selector от этого свободна по
    построению (результат действия модели не возвращается), и узел стережёт,
    чтобы построение не изменили: счёт обращений у хода с отказом шины тот же,
    что у хода без него.

    Сверяется ЧИСЛО, а не «не больше»: рост на единицу и есть та самая петля.
    """
    quiet_uow = a_uow()
    quiet_deps, _, quiet_decision, _ = deps_for(quiet_uow)
    await run_agent_turn(a_trigger(), quiet_deps)

    uow = a_uow()
    deps, _, decision, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=CommandRejected("клиент уже в очереди"))
    )
    await run_agent_turn(a_trigger(), deps)

    assert decision.calls == quiet_decision.calls, (
        f"после отказа шины ход обратился к модели {decision.calls} раз против "
        f"{quiet_decision.calls} у хода без отказа — отказ стал входом модели"
    )
    assert uow.finished()[3] == quiet_uow.finished()[3], (
        "llm_calls хода с отказом разошёлся с llm_calls хода без отказа"
    )


def _attempt_handlers() -> list[ast.ExceptHandler]:
    """Ветки ``except`` попытки — В ПОРЯДКЕ ИСХОДНИКА, а не множеством."""
    tries = [item for item in ast.walk(_functions()["_attempt"]) if isinstance(item, ast.Try)]
    assert len(tries) == 1, f"в _attempt {len(tries)} блоков try — узел порядка читает не тот"
    return tries[0].handlers


def _caught_names(handler: ast.ExceptHandler) -> list[str]:
    if handler.type is None:
        return []
    if isinstance(handler.type, ast.Tuple):
        return [ast.unparse(item) for item in handler.type.elts]
    return [ast.unparse(handler.type)]


def test_the_permanent_boundary_is_caught_by_the_first_branch_of_the_attempt() -> None:
    """Сторож ПОРЯДКА веток: «нельзя никогда» стоит ПЕРВЫМ и поднимается дальше.

    ``AgentIrreversibleRejected`` — ПОДКЛАСС ``CommandRejected``
    (``bus.py``), значит порядок веток несущий: ветка, переставленная НИЖЕ
    ``except CommandRejected``, никогда не получит управления, и «агенту нельзя
    никогда» молча станет «сегодня не вышло» — с ключом ``domain_rejected``
    вместо ``out_of_scope`` и без подъёма в ``_turn``.

    **Сторож обязателен потому, что поведенческий узел его не заменяет.** Узел
    ``test_an_irreversible_refusal_escalates_and_is_not_a_proposal`` покраснел бы
    на перестановке СЕГОДНЯ; но следующий рефакторинг «приберётся» в порядке,
    и без утверждения ПО ИСХОДНИКУ дефект вернётся молча — за фазу 5 сторож
    ``canRevert`` «по построению» пал ровно так.
    """
    handlers = _attempt_handlers()
    assert _caught_names(handlers[0]) == ["AgentIrreversibleRejected"], (
        f"первой веткой _attempt ловится {_caught_names(handlers[0])}, а обязана — "
        f"постоянная граница: она подкласс CommandRejected и ниже него недостижима"
    )
    body = handlers[0].body
    assert len(body) == 1 and isinstance(body[0], ast.Raise) and body[0].exc is None, (
        "первая ветка обязана быть ГОЛЫМ raise: «нельзя никогда» поднимается в _turn, "
        f"где у него своя ветка с фазы 5. Получено: {[ast.unparse(item) for item in body]}"
    )

    order = [name for handler in handlers for name in _caught_names(handler)]
    assert order.index("AgentIrreversibleRejected") < order.index("CommandRejected"), (
        f"порядок веток _attempt: {order}. База стоит выше подкласса — подкласс мёртв"
    )


def test_the_attempt_names_no_subclass_of_the_class_it_already_catches() -> None:
    """Состав классов ``_attempt`` — ПЯТЬ, и ни один не является подклассом соседа.

    ``PolicyDenied`` и ``PolicyGated`` в ``except`` НЕ перечисляются: оба —
    подклассы ``CommandRejected`` (план ``06-04``), и явное перечисление
    подкласса рядом с базой было бы вторым объявлением ОДНОГО множества —
    следующая пара «база + забытый подкласс» разошлась бы молча. Различаются они
    ВНУТРИ третьей ветки, при выборе ключа словаря: там различие наблюдаемо
    человеком в ленте, и там ему место.

    Ту же ошибку сторожит ``test_the_two_refusals_of_the_policy_are_different
    _classes``, но с другой стороны: тот запрещает ловить БАЗУ политики,
    этот — перечислять её подклассы рядом с их общей базой.

    **``ClientInvariantError`` — ПЯТЫЙ класс, и он не подкласс ни одного из
    четырёх.** Наследуется он от ``ValueError``: доменный инвариант карточки
    (``INVALID_TAX_ID``, пустое имя, неизвестный ключ поля) на HTTP-поверхности
    превращается в 422 руками ``api/commands.py``, а не через ``CommandRejected``.
    План ``06-06`` называет ``INVALID_TAX_ID`` примером доменного отказа
    наравне с ``ALREADY_ATTACHED`` — и предписанный им ``except CommandRejected``
    этот класс НЕ ловит. Без пятого класса ход с неверным ИНН выходил бы из
    ``run_agent_turn`` наружу, оставляя ``outcome is null``, — то есть ровно тот
    дефект, ради закрытия которого функция и правится.
    """
    caught = {name for handler in _attempt_handlers() for name in _caught_names(handler)}
    assert caught == {
        "AgentIrreversibleRejected",
        "ShadowRejected",
        "Forbidden",
        "CommandRejected",
        "ClientInvariantError",
    }, f"_attempt ловит {sorted(caught)} — состав классов изменился без узла"
    assert not issubclass(ClientInvariantError, CommandRejected), (
        "ClientInvariantError стал подклассом CommandRejected — тогда его надо УБРАТЬ "
        "из кортежа, а не оставить вторым объявлением того же множества"
    )


async def test_a_domain_invariant_refusal_closes_the_turn_and_does_not_escape() -> None:
    """Отказ ДОМЕНА (``INVALID_TAX_ID``) — тоже исход, а не исключение наружу.

    Класс другой иерархии (``ValueError``), причина остановки та же:
    обработчик не принял действие по состоянию/содержанию записи. Ключ у него
    ``domain_rejected`` — тот же, потому что человеку в ленте важно ОДНО и то
    же: «действие не подошло к состоянию записи», а не какого класса было
    исключение внутри.
    """
    uow = a_uow()
    deps, bus, _, _ = deps_for(
        uow, bus=FakeBus(uow=uow, domain_error=ClientInvariantError("inn", INVALID_TAX_ID))
    )

    assert await run_agent_turn(a_trigger(), deps) is Outcome.ESCALATED
    assert bus.proposals()[0].blocker == "domain_rejected"
    assert uow.finished()[:2] == ("escalated", "domain_rejected")


def test_the_turn_still_has_six_branches_and_none_of_them_is_the_bus_refusal() -> None:
    """Число веток ``_turn`` — утверждение, а не наблюдение.

    Шесть, а не семь: ``<interfaces>`` плана ``06-06`` называет семь и
    перечисляет шесть; верно перечисление — измерено AST-ом.

    Отказ шины среди них НЕ появляется, и это половина решения: ход закрывает
    ОДИН механизм — ``_attempt`` возвращает ключ, ``_turn`` на непустом ключе
    зовёт ``_escalate``. Седьмая ветка ``except CommandRejected`` в ``_turn``
    была бы ВТОРЫМ путём закрытия хода к тому же исходу.
    """
    tries = [item for item in ast.walk(_functions()["_turn"]) if isinstance(item, ast.Try)]
    assert len(tries) == 1
    caught = [name for handler in tries[0].handlers for name in _caught_names(handler)]
    assert caught == [
        "BudgetExhausted",
        "ExplanationUnverifiable",
        "AgentIrreversibleRejected",
        "DecisionUnavailable",
        "_TurnRefused",
        "ValidationError",
    ], f"ветки _turn: {caught}"
    assert "CommandRejected" not in caught, (
        "отказ шины ловится в _turn — это второй путь закрытия хода к тому же исходу"
    )


def test_every_key_of_the_dictionary_has_a_producer_and_there_is_no_exception_left() -> None:
    """Ключ без производителя и производитель без ключа — оба красные.

    Производителей у причины остановки два вида: счётчик бюджета
    (``BUDGET_BLOCKERS``) и литерал петли (``blocker_keys_of_loop``). Ключ,
    заведённый в словарь без производителя, — это строка в ленте, которую
    некому написать; литерал петли, которого нет в словаре, — это ход, падающий
    на ``CHECK`` базы внутри ``finish()`` (это стережёт гейт шести домов).

    **Оговорка СНЯТА, а не расширена.** До плана ``06-08`` единственным ключом
    без производителя был ``not_confident``: словарь объявил его ревизией
    ``0018`` вместе с тремя соседями, а порождать было нечему. Планом ``06-08``
    производитель приехал — конъюнкция четырёх предикатов обоснования перед
    ``COMPENSATABLE``-командой, — и узел, написанный в ``06-06``, требовал ровно
    этого: «если производитель приехал, снимите оговорку». Снята.
    """
    produced = set(blocker_keys_of_loop()) | set(BUDGET_BLOCKERS)
    assert set(AGENT_BLOCKERS) - produced == set(), (
        f"без производителя остались {sorted(set(AGENT_BLOCKERS) - produced)}: "
        f"ключ словаря, которого некому породить, — это строка в ленте, которую "
        f"никто не напишет"
    )
    assert produced - set(AGENT_BLOCKERS) == set(), (
        f"петля порождает ключи вне словаря: {sorted(produced - set(AGENT_BLOCKERS))} — "
        f"такой ход упадёт на CHECK базы внутри finish()"
    )
