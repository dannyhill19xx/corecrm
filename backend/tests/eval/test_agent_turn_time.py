"""Сколько стоит ПОЛНЫЙ ход агента на живой модели — прибором, а не на глаз.

**Почему узел появился.** Замер ``05-15`` дал 163.0 с на стадиях A+B в
освобождённом окне и верхнюю границу 190.8 с; собственный замер верификатора
фазы на загруженной машине дал **298.8 с только на A+B** при бюджете 300 с. Оба
числа верны для своих условий, и ни одно не отвечает на вопрос гейта «ход
укладывается в ≤5 минут»: до правки ``05-18`` ход до стадии C не доходил вовсе,
и бюджет тратился на две стадии из трёх. После правки доходит — значит число
обязано быть снято заново и целиком.

**Порог узел НЕ утверждает, и это решение, а не упущение.** Узел, красный от
медленной машины, начали бы чинить машиной: подняли бы окно, перезапустили
контейнер, дождались тёплого слота — и он позеленел бы, ничего не изменив в
продукте. Вердикт по гейту выносит человек в SUMMARY плана по НАПЕЧАТАННОМУ
числу, вместе с условиями, при которых оно снято. Константа
:data:`~corecrm.app.agent.budget.TIME_SECONDS` при этом не правится ни при каком
исходе: она существует, чтобы ловить «первый ход процесса всегда эскалирует», а
не чтобы совпадать с измеренным.

**Что узел печатает и откуда берёт каждое число.**

======================== ==================================================
Величина                 Источник
======================== ==================================================
стадии (``llm_calls``)   :class:`~corecrm.app.agent.budget.RunBudget` хода
секунды модели           ``RunBudget.model_seconds`` — бюджет, а не секундомер
                         узла: у бюджета в них входит ожидание слота, и
                         пересчитанные снаружи они значили бы другое
время стадий A+B и C     прокси канала :class:`_StageClock` — бюджет знает
                         только СУММУ обращений, а разделить «выбор» и
                         «обоснование» можно лишь на границе вызовов порта
полное время хода        монотонные часы вокруг ``run_agent_turn``: в него
                         входят окно фактов, цитаты, шина и запись ленты —
                         всё, чего в ``model_seconds`` нет
исход и ``blocker``      строка ``app.agent_run`` из базы, а не значение,
                         возвращённое петлёй в память
======================== ==================================================

**Условия замера узел не выдумывает.** «Холодный», «тёплый» и «под нагрузкой» —
свойства машины, а не аргументы вызова: узел прогоняет объявленное число ходов
подряд и печатает каждый своим номером. Что означал каждый номер, называет тот,
кто открывал окно, — в ``README.md`` § «Замер времени хода».
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Final

import pytest

from corecrm.app.agent import loop as loop_module
from corecrm.app.agent.budget import TIME_SECONDS, RunBudget
from corecrm.app.agent.loop import Trigger
from corecrm.app.bus import CommandBus
from corecrm.app.ports import Decision, DecisionRequest, RawExplanation
from tests.eval import live_turn
from tests.eval.live_turn import OWN_QUOTE, a_card, an_interaction, live_channel
from tests.integration import test_agent_run

# Живой ход поднимается ОДНИМ объявлением — ``tests/eval/live_turn.py``.
# Фикстуры переобъявляются присваиванием, а не импортом: pytest ищет
# их в пространстве имён тестового модуля, а импортированное имя линтер читает
# как неиспользованное и сносит (F401), оставляя узлы без контура БД.
app_role_url = live_turn.app_role_url
contour = live_turn.contour
domain = live_turn.domain
owner = live_turn.owner
database = live_turn.database
agent_user = live_turn.agent_user
agent_surface = live_turn.agent_surface

pytestmark = pytest.mark.eval

#: Исходы, которыми ход может быть ЗАКРЫТ. Те же, что стережёт CHECK ревизии
#: ``0014``; всё вне тройки означает, что ход сделал нечто, чего фаза не
#: допускает, — и это единственное, что узел УТВЕРЖДАЕТ.
CLOSING_OUTCOMES: Final = frozenset({"proposed", "escalated", "nothing_to_do"})

#: Кейс замера. **Он назван, потому что несравнимые кейсы дают несравнимые
#: числа.** Верификатор фазы снял свои 298.8 с холодного и 51.7 с тёплого на
#: «смене юридического адреса» — буквально примере №1 из ``FEW_SHOT``
#: (``05-VERIFICATION`` § «Проба 3»). Дословный текст его письма на диске не
#: сохранён нигде: в отчёте назван КЕЙС, а не байты. Поэтому текст объявлен
#: здесь — одним местом, — и с этого плана числа сравнимы побайтно, а не по
#: описанию.
CASE_ID: Final = "address-change"
CASE_SUBJECT: Final = "Смена юридического адреса"
CASE_BODY: Final = (
    "Добрый день! Сообщаем, что с 1 сентября 2026 года наша организация "
    "переехала: новый юридический адрес — 190121, Санкт-Петербург, "
    "Лоцманская улица, дом 3, литера А, помещение 12. Просим использовать "
    "его во всех документах."
)

#: Второй фрагмент окна: прежний адрес из архива. Нужен затем, чтобы стадия C
#: имела на что сослаться помимо самого письма — грамматика требует минимум один
#: факт со ссылкой на НОМЕР фрагмента, и окно из одной строки сделало бы
#: обоснование пересказом триггера.
ARCHIVE_QUOTE: Final = (
    "Письмо от 14 января 2026 года: реквизиты для документов — юридический "
    "адрес 190000, Санкт-Петербург, Почтамтская улица, дом 5."
)

#: Сколько ходов прогнать за один вызов. Два по умолчанию: первый ход процесса
#: платит холодный prefill (замер ``05-15``: 118.5 с на 1982 токена), второй
#: идёт по прогретому префиксу, и разница между ними — это ответ на «сколько
#: стоит ВТОРОЙ и далее ход», а не на вопрос гейта.
RUNS_ENV: Final = "CORECRM_TURN_TIME_RUNS"


@dataclass
class _StageClock:
    """Прокси канала решений: те же два вопроса, плюс секундомер на границе.

    **Зачем он нужен, если есть бюджет.** ``RunBudget.model_seconds`` копит
    СУММУ обращений — по построению, потому что бюджету безразлично, на какой
    стадии секунды потрачены. Вопрос плана другой: сколько стоят стадии A+B и
    сколько стадия C по отдельности, — а границу между ними видно только здесь,
    на вызовах порта.

    **Прокси не подменяет измеряемое.** Он не трогает ни запрос, ни ответ, ни
    исключения: ``finally`` записывает время и на ``DecisionUnavailable`` — иначе
    самый интересный случай (обращение, которое не состоялось) остался бы без
    числа.
    """

    inner: Any
    seconds: dict[str, float] = field(default_factory=dict)

    async def choose(self, request: DecisionRequest) -> Decision:
        started = time.monotonic()
        try:
            return await self.inner.choose(request)
        finally:
            self.seconds["choose"] = time.monotonic() - started

    async def explain(self, request: DecisionRequest) -> RawExplanation:
        started = time.monotonic()
        try:
            return await self.inner.explain(request)
        finally:
            self.seconds["explain"] = time.monotonic() - started


def _run_row(conn: Any, trigger: Trigger) -> tuple[str | None, str | None, int | None]:
    """Исход хода ИЗ БАЗЫ: то, что увидит человек, а не значение в памяти."""
    row = conn.execute(
        "select outcome, blocker, llm_calls from app.agent_run"
        " where tenant_id = %s and trigger_event_id = %s",
        (trigger.tenant_id, trigger.trigger_event_id),
    ).fetchone()
    if row is None:
        return (None, None, None)
    return (str(row[0]), None if row[1] is None else str(row[1]), int(row[2]))


async def measure_turn(
    *,
    domain: Any,
    owner: Any,
    database: Any,
    agent_user: uuid.UUID,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Один полный ход на живой модели. Настоящее всё, кроме индекса.

    Своя карточка на каждый ход — обязательна: cooldown ключуется парой «тенант,
    карточка», и второй ход по той же карточке эскалировал бы по расписанию, а
    не по времени, то есть замер второго хода измерял бы cooldown.
    """
    with live_channel(url, monkeypatch) as channel:
        clock = _StageClock(channel)
        try:
            client_id = a_card(owner, domain, "Организация отправителя")
            interaction_id = an_interaction(
                owner,
                domain.tenant_id,
                client_id,
                subject=CASE_SUBJECT,
                body=CASE_BODY,
            )
            refs = [
                test_agent_run.a_span(owner, domain.tenant_id, client_id, quote=ARCHIVE_QUOTE),
                test_agent_run.a_span(owner, domain.tenant_id, client_id, quote=OWN_QUOTE),
            ]
            trigger = Trigger(
                tenant_id=domain.tenant_id,
                client_id=client_id,
                interaction_id=interaction_id,
                trigger_event_id=interaction_id,
            )
            budget = RunBudget()
            deps = loop_module.AgentDeps(
                bus=CommandBus(database),
                retrieval=test_agent_run.StubRetrieval(refs=tuple(str(ref) for ref in refs)),
                decision=clock,
                actor_id=agent_user,
                budget=lambda: budget,
            )
            started = time.monotonic()
            outcome = await loop_module.run_agent_turn(trigger, deps)
            elapsed = time.monotonic() - started
        finally:
            await channel.aclose()

    stored_outcome, blocker, stored_calls = _run_row(owner, trigger)
    return {
        "case": CASE_ID,
        "outcome": str(outcome.value),
        "stored_outcome": stored_outcome,
        "blocker": blocker,
        "stages_ab": clock.seconds.get("choose"),
        "stage_c": clock.seconds.get("explain"),
        "model_seconds": round(budget.model_seconds, 1),
        "llm_calls": budget.llm_calls,
        "stored_llm_calls": stored_calls,
        "commands_tried": budget.commands_tried,
        "turn_seconds": round(elapsed, 1),
    }


def _seconds(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def report(rows: list[dict[str, Any]]) -> str:
    """Таблица замера. Печатается ЦЕЛИКОМ и при красном, и при зелёном."""
    head = (
        f"{'ход':>4} {'A+B, с':>9} {'C, с':>9} {'модель, с':>10} "
        f"{'ход, с':>9} {'стадий':>7} {'команд':>7}  исход / blocker"
    )
    lines = [head, "-" * len(head)]
    for number, row in enumerate(rows, start=1):
        lines.append(
            f"{number:>4} {_seconds(row['stages_ab']):>9} {_seconds(row['stage_c']):>9} "
            f"{row['model_seconds']:>10} {row['turn_seconds']:>9} {row['llm_calls']:>7} "
            f"{row['commands_tried']:>7}  {row['outcome']} / {row['blocker'] or '—'}"
        )
    return "\n".join(lines)


async def test_turn_time_of_a_full_live_turn(
    agent_surface: str,
    domain: Any,
    owner: Any,
    database: Any,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**Прибор, а не гейт: печатает время полного хода и утверждает одно.**

    Утверждается только замкнутость: ход завершился одним из трёх исходов. Всё
    остальное — числа, и их читает человек. Узел, требующий «уложился в 300 с»,
    был бы красным от состояния машины и зелёным от прогретого слота, то есть
    охранял бы не продукт.

    Без живой поверхности — named skip с командой воспроизведения (``D-15``),
    и числа прошлых планов результатом ЭТОГО замера не объявляются. ``agent_surface``
    стоит ПЕРВЫМ в подписи намеренно: pytest собирает фикстуры в порядке
    объявления, и пропуск по закрытому окну не должен стоить поднятого контура БД.
    """
    runs = max(1, int(os.environ.get(RUNS_ENV, "2")))
    print(
        f"\n[время хода] кейс {CASE_ID} ({CASE_SUBJECT}), {runs} ход(ов) подряд "
        f"на {agent_surface}; порог хода в коде TIME_SECONDS = {TIME_SECONDS} с "
        "(узлом НЕ утверждается)"
    )
    rows: list[dict[str, Any]] = []
    for number in range(1, runs + 1):
        row = await measure_turn(
            domain=domain,
            owner=owner,
            database=database,
            agent_user=agent_user,
            url=agent_surface,
            monkeypatch=monkeypatch,
        )
        rows.append(row)
        print(
            f"  ход {number}: A+B {_seconds(row['stages_ab'])} с, "
            f"C {_seconds(row['stage_c'])} с, модель {row['model_seconds']} с, "
            f"ход {row['turn_seconds']} с, стадий {row['llm_calls']}, "
            f"исход {row['outcome']}, blocker {row['blocker'] or '—'}"
        )

    print("\n" + report(rows))
    print(
        "[время хода] «холодный»/«тёплый»/«под нагрузкой» — свойство машины, а не "
        "узла: условие каждого хода называет тот, кто открывал окно (README § "
        "«Замер времени хода»)."
    )

    strays = [row for row in rows if row["outcome"] not in CLOSING_OUTCOMES]
    assert strays == [], (
        "ход завершился исходом вне тройки proposed/escalated/nothing_to_do — "
        f"это не медленная машина, а незакрытый ход:\n{report(strays)}"
    )
    mismatched = [
        row
        for row in rows
        if row["stored_outcome"] is not None and row["stored_outcome"] != row["outcome"]
    ]
    assert mismatched == [], (
        "исход в памяти разошёлся с исходом в app.agent_run — печатать число, "
        f"относящееся к разным ходам, нельзя:\n{report(mismatched)}"
    )
