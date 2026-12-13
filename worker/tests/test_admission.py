"""Приоритетный семафор: ``ask`` вперёд фона, отдача слота на границе батча.

``OPS-08``/``D-27``. Модель здесь не поднимается ни в одном узле и не должна:
предмет — очередь, а не генерация. Слот отдаётся и берётся вокруг подставленной
работы, поэтому все узлы идут за доли секунды.

**Асинхронные сценарии запускаются через `asyncio.run`, а не через плагин.**
`pytest-asyncio` в окружении воркера не объявлен, и заводить его ради узлов
одного модуля значило бы поставить пакет там, где план объявил, что пакетов не ставит
(`T-02-14-SC`). Цена названа: тело сценария живёт во вложенной функции. Выгода
существеннее — узел, объявленный `async def` без плагина, pytest не исполняет
вовсе, и «зелёный» такой узел означает ровно ничего.

**Чего эти узлы НЕ проверяют.** Что приоритет доезжает до `llama-server`. Это
свойство держит `-np 1` в `compose.yaml`: при нескольких слотах очередь оказалась
бы в двух местах, и выстроенный здесь порядок разбился бы о FIFO внутри самого
сервера.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import re
import time
import tomllib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

import pytest

import corecrm_worker.admission as admission_module
from corecrm_worker.admission import (
    AGENT_RUN,
    ASK,
    INDEX_BUILD,
    Admission,
    SlotHandle,
    SlotLedger,
)


async def _hold(admission: Admission, cls: str, order: list[str], *, work: float = 0.0) -> None:
    async with admission.slot(cls):
        order.append(cls)
        await asyncio.sleep(work)


async def _until(predicate: Callable[[], bool], *, what: str, spins: int = 10_000) -> None:
    """Прокрутить цикл событий до наступления условия — или упасть с именем условия.

    Циклом по ``sleep(0)``, а не ``sleep(0.05)``: сценарии здесь детерминированы
    по построению, и ожидание временем сделало бы узел зависящим от загрузки
    машины — ровно тот класс мигания, за который уже платили планом ``01-18``.
    Потолок оборотов есть намеренно: узел, не дождавшийся своего условия, обязан
    покраснеть с объяснением, а не повиснуть.
    """
    for _ in range(spins):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"не дождались: {what}")


def test_a_waiting_ask_keeps_the_background_out_even_if_it_came_first() -> None:
    """Фон, пришедший РАНЬШЕ, ждёт: приоритет сильнее очереди прихода.

    Форма проверки существенна. Просто «ask отработал первым» было бы зелено и
    тогда, когда фон успел закончиться сам, поэтому слот здесь ЗАНЯТ третьей
    стороной, а оба претендента становятся в очередь при занятом слоте — то
    есть проверяется именно порядок выдачи, а не скорость работы.
    """

    async def scenario() -> None:
        admission = Admission()
        order: list[str] = []

        async with admission.slot(ASK):  # слот занят: оба претендента будут ждать
            background = asyncio.create_task(_hold(admission, INDEX_BUILD, order))
            await asyncio.sleep(0)  # фон встал в очередь ПЕРВЫМ
            question = asyncio.create_task(_hold(admission, ASK, order))
            await asyncio.sleep(0)

            assert admission.waiting(INDEX_BUILD) == 1
            assert admission.waiting(ASK) == 1

        await asyncio.wait_for(asyncio.gather(background, question), timeout=5)
        assert order == [ASK, INDEX_BUILD], order

    asyncio.run(scenario())


def test_should_yield_is_true_exactly_while_an_ask_is_waiting() -> None:
    """``should_yield()`` читает счётчик ожидающих ``ask``, а не занятость слота.

    Именно это делает приоритет НАБЛЮДАЕМЫМ: фон обязан уметь спросить «меня
    ждут?», не пытаясь взять слот, иначе проверка на границе батча стоила бы
    полного круга по семафору.
    """

    async def scenario() -> None:
        admission = Admission()
        assert admission.should_yield() is False

        async with admission.slot(INDEX_BUILD):
            assert admission.should_yield() is False
            question = asyncio.create_task(_hold(admission, ASK, []))
            await asyncio.sleep(0)
            assert admission.should_yield() is True

        await asyncio.wait_for(question, timeout=5)
        assert admission.should_yield() is False

    asyncio.run(scenario())


def test_the_background_gives_the_slot_back_at_a_batch_boundary() -> None:
    """Фон держит слот через батчи и отдаёт его, когда ``should_yield()`` истинно.

    Несущее свойство, а не оптимизация: если бы фон брал слот заново на КАЖДЫЙ
    батч, он платил бы круг по семафору на каждой границе; если бы держал слот
    до конца работы — вопрос ждал бы всю переиндексацию. Отдача по проверке —
    единственная форма, в которой верно и то, и другое.
    """

    async def scenario() -> None:
        admission = Admission()
        batches_done: list[int] = []
        order: list[str] = []
        question: asyncio.Task[None] | None = None

        async with admission.slot(INDEX_BUILD) as slot:
            for batch in range(6):
                batches_done.append(batch)
                if batch == 1:
                    question = asyncio.create_task(_hold(admission, ASK, order))
                    await asyncio.sleep(0)
                await slot.yield_if_asked()
            yields = slot.yields

        assert question is not None
        await asyncio.wait_for(question, timeout=5)

        assert batches_done == [0, 1, 2, 3, 4, 5], "фон не доработал свои батчи"
        assert order == [ASK], order
        assert yields == 1, f"слот отдавался {yields} раз, ожидался один"

    asyncio.run(scenario())


def test_the_ask_gets_the_slot_before_the_background_finishes() -> None:
    """Вопрос обслуживается ПОСРЕДИ фоновой работы, а не после неё.

    Прямая формулировка ``ASK-09``. Порядок событий записывается в общий список:
    отметка ``ask`` обязана встать между первым и последним батчем фона.
    """

    async def scenario() -> None:
        admission = Admission()
        events: list[str] = []

        async def background() -> None:
            async with admission.slot(INDEX_BUILD) as slot:
                for batch in range(4):
                    events.append(f"batch-{batch}")
                    await slot.yield_if_asked()

        async def ask() -> None:
            await asyncio.sleep(0)
            async with admission.slot(ASK):
                events.append("ask")

        await asyncio.wait_for(asyncio.gather(background(), ask()), timeout=5)

        assert "ask" in events
        position = events.index("ask")
        assert 0 < position < len(events) - 1, events

    asyncio.run(scenario())


def test_cancelling_a_waiting_ask_releases_the_background() -> None:
    """Отменённый ожидающий ``ask`` уменьшает счётчик — иначе фон стоит вечно.

    Отказ тихий и разрушительный: браузер закрыл вкладку, вопрос снят, а фоновая
    переиндексация больше никогда не получает слот, потому что её пускают только
    при пустой очереди вопросов. Проверяется не счётчик сам по себе, а его
    ПОСЛЕДСТВИЕ — фон обязан пройти.
    """

    async def scenario() -> None:
        admission = Admission()
        order: list[str] = []

        async with admission.slot(ASK):
            question = asyncio.create_task(_hold(admission, ASK, order))
            await asyncio.sleep(0)
            background = asyncio.create_task(_hold(admission, INDEX_BUILD, order))
            await asyncio.sleep(0)

            assert admission.waiting(ASK) == 1
            question.cancel()
            await asyncio.sleep(0)

        with pytest.raises(asyncio.CancelledError):
            await question
        await asyncio.wait_for(background, timeout=5)

        assert admission.waiting(ASK) == 0
        assert order == [INDEX_BUILD], order

    asyncio.run(scenario())


def test_only_one_owner_holds_the_slot_in_any_arrival_order() -> None:
    """Property: при ЛЮБОМ порядке прихода владелец слота ровно один.

    Перебор, а не генератор случайных примеров: ``hypothesis`` в окружении
    воркера не объявлен, и заводить пакет ради того, что перечисляется
    исчерпывающе, — плохой обмен. ``2^8 = 256`` последовательностей покрывают
    все чередования двух классов на восьми претендентах; это больше объявленных
    двухсот примеров и, в отличие от них, полное покрытие пространства.
    """
    sequences = list(itertools.product([ASK, INDEX_BUILD], repeat=8))
    assert len(sequences) >= 200, len(sequences)

    async def scenario(order: tuple[str, ...]) -> None:
        admission = Admission()
        live = {"now": 0, "peak": 0}

        async def claim(cls: str) -> None:
            async with admission.slot(cls):
                live["now"] += 1
                live["peak"] = max(live["peak"], live["now"])
                await asyncio.sleep(0)
                live["now"] -= 1

        await asyncio.wait_for(asyncio.gather(*(claim(cls) for cls in order)), timeout=10)

        assert live["peak"] == 1, f"владельцев слота {live['peak']} на порядке {order}"
        assert live["now"] == 0
        assert admission.waiting(ASK) == 0
        assert admission.waiting(INDEX_BUILD) == 0

    for sequence in sequences:
        asyncio.run(scenario(sequence))


def test_the_ledger_records_who_held_the_slot_and_when() -> None:
    """Журнал слота — то, чем узел бэкенда видит очередь внутри воркера.

    Без объявленного канала узел бэкенда утверждал бы про очередь, которой не
    видит: ``corecrm_worker`` рядом с бэкендом не ставится (D-16), и ни импортом,
    ни моком занятость слота оттуда не наблюдаема.
    """

    async def scenario() -> None:
        ledger = SlotLedger()
        admission = Admission(ledger=ledger)

        async with admission.slot(INDEX_BUILD) as slot:
            question = asyncio.create_task(_hold(admission, ASK, []))
            await asyncio.sleep(0)
            await slot.yield_if_asked()

        await asyncio.wait_for(question, timeout=5)

        grants = ledger.snapshot()
        classes = [grant["cls"] for grant in grants]

        assert classes == [INDEX_BUILD, ASK, INDEX_BUILD], classes
        assert [grant["seq"] for grant in grants] == sorted(int(grant["seq"]) for grant in grants)
        for grant in grants:
            assert set(grant) == {"seq", "cls", "granted_ms", "held_ms", "yields"}
            assert isinstance(grant["cls"], str)
            assert isinstance(grant["seq"], int)

    asyncio.run(scenario())


def test_the_form_is_ready_for_four_classes_without_a_second_semaphore() -> None:
    """Классы — СЛОВАРЬ счётчиков, а не поле ``_waiting_ask``.

    Фазы 5 и 9 добавляют ``agent.run`` и ``stt``. Форма, в которой приоритет
    зашит одним полем, потребовала бы переписать семафор целиком; здесь классы
    задаются при построении, и приоритет — это их ПОРЯДОК.
    """
    admission = Admission(classes=("ask", "agent.run", "index.build", "stt"))

    assert admission.classes == ("ask", "agent.run", "index.build", "stt")
    assert admission.waiting("stt") == 0

    with pytest.raises(ValueError, match="неизвестный класс"):
        asyncio.run(_hold(admission, "backup", []))


def test_a_lower_class_waits_for_every_class_above_it() -> None:
    """Приоритет — это ПОРЯДОК классов, а не «ask против всех остальных».

    Проверяется на четырёх классах: ``stt`` не получает слот, пока ждёт
    ``index.build``, а тот — пока ждёт ``agent.run``. Без этого узла обобщение до
    словаря было бы декларацией: два класса ведут себя одинаково при любой
    реализации приоритета.
    """

    async def scenario() -> None:
        classes = ("ask", "agent.run", "index.build", "stt")
        admission = Admission(classes=classes)
        order: list[str] = []

        async with admission.slot("ask"):
            tasks = []
            for cls in reversed(classes[1:]):  # встают в очередь СНИЗУ ВВЕРХ
                tasks.append(asyncio.create_task(_hold(admission, cls, order)))
                await asyncio.sleep(0)

        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert order == ["agent.run", "index.build", "stt"], order

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Владение слотом: освобождает только владелец (WR-02)
# ---------------------------------------------------------------------------


class _AdmissionWithoutOwnershipCheck(Admission):
    """**Подсаженный дефект.** Тот же семафор с ОДНОЙ снятой проверкой владения.

    ``slot()`` здесь дословно в прежней форме: освобождение безусловно и не
    спрашивает, владеет ли вызывающий слотом В ЭТОТ МОМЕНТ. Больше не меняется
    ничего — ни приоритет, ни журнал, ни ``yield_if_asked``.

    Канарейка живёт КЛАССОМ, а не разовым прогоном с правкой продукта: проба
    срывом, которую нельзя повторить, свидетельством не является, а «узел
    покраснел бы» через фазу становится неотличимо от «узел ничего не смотрит».
    """

    @asynccontextmanager
    async def slot(self, cls: str) -> AsyncIterator[SlotHandle]:
        self._check(cls)
        await self._acquire(cls)
        handle = SlotHandle(self, cls, time.perf_counter())
        try:
            yield handle
        finally:
            released_at = time.perf_counter()
            cv = self._condition()
            async with cv:
                # ← снятая проверка: слот обнуляется, кем бы он ни был занят
                self._busy = None
                cv.notify_all()
            self._record(
                cls,
                granted_at=handle.granted_at,
                released_at=released_at,
                yields=handle.yields,
            )


async def _cancel_the_background_while_it_waits_for_the_slot_back(
    admission: Admission,
) -> str | None:
    """Сценарий ``WR-02`` целиком. Возвращает владельца слота ПОСЛЕ уборки.

    Четыре шага ревью, по одному:

    1. фон держит ``index.build`` и зовёт ``yield_if_asked()`` на границе батча;
    2. приходит вопрос — фон отдаёт слот и встаёт в очередь за ним обратно;
    3. вызывающий фоновой ручки отваливается (таймаут HTTP-клиента, остановка
       контейнера) — задача обработчика снимается ровно в этом окне;
    4. смотрим, кто владеет слотом.

    Функция ОДНА на узел и на канарейку намеренно: две копии сценария разошлись
    бы, и канарейка проверяла бы уже не то, что проверяет узел.
    """
    background_entered = asyncio.Event()
    ask_is_queued = asyncio.Event()
    ask_holds_the_slot = asyncio.Event()
    let_the_ask_finish = asyncio.Event()

    async def background() -> None:
        async with admission.slot(INDEX_BUILD) as slot:
            background_entered.set()
            await ask_is_queued.wait()
            await slot.yield_if_asked()

    async def question() -> None:
        async with admission.slot(ASK):
            ask_holds_the_slot.set()
            await let_the_ask_finish.wait()

    task = asyncio.create_task(background())
    await asyncio.wait_for(background_entered.wait(), timeout=5)
    assert admission.busy_with == INDEX_BUILD, admission.busy_with

    asking = asyncio.create_task(question())
    await _until(lambda: admission.waiting(ASK) == 1, what="вопрос встал в очередь")
    ask_is_queued.set()

    await asyncio.wait_for(ask_holds_the_slot.wait(), timeout=5)
    assert admission.busy_with == ASK, "фон не отдал слот — сценарий не воспроизведён"
    await _until(
        lambda: admission.waiting(INDEX_BUILD) == 1,
        what="фон встал в очередь за слотом обратно",
    )

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    owner = admission.busy_with

    let_the_ask_finish.set()
    await asyncio.wait_for(asking, timeout=5)
    return owner


def test_cancelling_the_background_does_not_release_the_slot_of_a_live_ask() -> None:
    """``WR-02``. Снятый фон не может освободить слот, которым владеет ``ask``.

    Двойная выдача слота — это две параллельные генерации на ``llama-server``
    с ``-np 1``: приоритет, ради которого написан весь файл, перестаёт что-либо
    означать, а очередь уезжает внутрь сервера, где её никто не выстраивает.

    Утверждений здесь два, и второе не менее важно первого. Владелец после
    уборки обязан остаться прежним — и в журнале не должно появиться ОТРЕЗКА,
    которого не было: запись «фон держал слот» от задачи, которая в этот момент
    им не владела, и есть та форма, в которой двойная выдача выглядит нормой.
    """

    async def scenario() -> None:
        ledger = SlotLedger()
        admission = Admission(ledger=ledger)

        owner = await _cancel_the_background_while_it_waits_for_the_slot_back(admission)

        assert owner == ASK, "слот выдан дважды: отменённая фоновая задача освободила владение ask"
        assert [grant["cls"] for grant in ledger.snapshot()] == [INDEX_BUILD, ASK], (
            "в журнале появился отрезок владения, которого не было"
        )
        assert admission.busy_with is None
        assert admission.waiting(ASK) == 0
        assert admission.waiting(INDEX_BUILD) == 0

    asyncio.run(scenario())


def test_without_the_ownership_check_the_very_same_scenario_hands_the_slot_out_twice() -> None:
    """**Канарейка, проверенная подсадкой дефекта.** Тот же сценарий, снятая проверка.

    Без неё зелень предыдущего узла означала бы «сценарий не воспроизводит
    двойную выдачу» с той же вероятностью, что и «проверка владения работает».
    Здесь проверка снята — и слот оказывается свободен при живом владельце,
    ровно как описано в ``WR-02``.
    """

    async def scenario() -> None:
        admission = _AdmissionWithoutOwnershipCheck()

        owner = await _cancel_the_background_while_it_waits_for_the_slot_back(admission)

        assert owner is None, (
            "подсаженный дефект не воспроизвёлся: канарейка ничего не свидетельствует"
        )

    asyncio.run(scenario())


def test_releasing_a_slot_you_do_not_own_changes_nothing_however_many_times() -> None:
    """Освобождение идемпотентно и только своё.

    ``_release`` зовётся здесь напрямую, и это единственная форма, в которой
    утверждение выразимо: публичного пути «отпустить чужой слот» у семафора нет
    вовсе — ровно потому, что этот план его закрыл. Узел свидетельствует о шве,
    названном ревью, а не о том, что этот шов кто-то умеет дёргать.

    Второй ассерт про журнал: фантомный отрезок владения — это и есть та запись,
    из-за которой двойная выдача выглядела бы штатной работой.
    """

    async def scenario() -> None:
        ledger = SlotLedger()
        admission = Admission(ledger=ledger)

        async with admission.slot(ASK):
            assert admission.busy_with == ASK
            for attempt in range(3):
                await admission._release(INDEX_BUILD)
                assert admission.busy_with == ASK, f"чужое освобождение №{attempt} сняло владение"

        assert admission.busy_with is None
        assert [grant["cls"] for grant in ledger.snapshot()] == [ASK], (
            "неудавшееся освобождение записалось отрезком владения"
        )

    asyncio.run(scenario())


def test_the_attempt_to_release_someone_elses_slot_lands_in_the_ledger() -> None:
    """``T-02-25-02``. Попытка выдать слот дважды не пропадает молча.

    У двойной выдачи нет собственного следа: журнал показал бы два нормальных
    закрытых отрезка и ни одной аномалии. Поэтому наблюдаемым делается не
    последствие, а сама ПОПЫТКА — отдельной записью, рядом с выдачами, но не
    среди них: отрезок владения и несостоявшееся освобождение — разные события,
    и складывать их в один список значило бы объявить их одним.
    """

    async def scenario() -> None:
        ledger = SlotLedger()
        admission = Admission(ledger=ledger)

        async with admission.slot(ASK):
            await admission._release(INDEX_BUILD)

        conflicts = ledger.release_conflicts()
        assert len(conflicts) == 1, conflicts
        entry = conflicts[0]
        assert set(entry) == {"seq", "asked", "busy"}, entry
        assert entry["asked"] == INDEX_BUILD
        assert entry["busy"] == ASK
        assert isinstance(entry["seq"], int)

        ledger.reset()
        assert ledger.release_conflicts() == [], "reset() забыл про аномалии"

    asyncio.run(scenario())


def test_a_cancelled_owner_leaves_the_slot_free() -> None:
    """Слот не утекает: снятый ВЛАДЕЛЕЦ освобождает его, и следующий проходит.

    Второй риск того же корня, названный ревью: ``await`` внутри отменённой
    задачи не переживает точку приостановки, и ``_busy`` может не обнулиться
    вовсе. Тогда очередь встаёт навсегда — отказ, у которого нет ни ошибки, ни
    таймаута, только тишина.
    """

    async def scenario() -> None:
        admission = Admission()
        holding = asyncio.Event()
        forever = asyncio.Event()

        async def owner() -> None:
            async with admission.slot(ASK):
                holding.set()
                await forever.wait()

        task = asyncio.create_task(owner())
        await asyncio.wait_for(holding.wait(), timeout=5)
        assert admission.busy_with == ASK

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert admission.busy_with is None, "слот утёк: владелец снят, а слот занят"

        order: list[str] = []
        await asyncio.wait_for(_hold(admission, INDEX_BUILD, order), timeout=5)
        assert order == [INDEX_BUILD], "следующий за снятым владельцем не получил слот"

    asyncio.run(scenario())


def test_the_rule_of_yielding_the_slot_is_declared_once() -> None:
    """``IN-01``. «Фон отдаёт слот» и «фон не берёт слот» — один предикат.

    Две дословные копии одного условия расходятся не сразу и не громко: первым
    следом стал бы не отказ, а зависший фон — он отдавал бы слот по одному
    правилу и ждал бы его по другому.

    Проверяется ИСХОДНИК, а не поведение: два одинаковых предиката ведут себя
    одинаково по определению, и поведенческий узел был бы зелёным при любой из
    двух форм — то есть не свидетельствовал бы ни о чём.
    """
    source = inspect.getsource(Admission._blocked)

    assert source.count("def _blocked") == 1, source
    assert "should_yield" in source, "предикат ожидания набран вторым экземпляром"
    assert "self._waiting" not in source, (
        "тело _blocked снова считает счётчики само — это вторая копия правила"
    )


# ---------------------------------------------------------------------------
# Четвёртый класс: расшифровка звонка (план 09-05, ``CHAN-09``, долг ``D-08-07``)
# ---------------------------------------------------------------------------

#: Корень репозитория: ``worker/tests/test_admission.py`` → ``tests`` → ``worker``
#: → корень. Тот же способ, что у ``worker/tests/test_stt_numbers.py``.
REPO: Final = Path(__file__).resolve().parents[2]

#: Машиночитаемый замер распознавания — ЕДИНСТВЕННЫЙ дом секунд слота.
#: Докстрока класса ``STT`` его ЦИТИРУЕТ, а не хранит: цитата обязана называть
#: источник, иначе через план её примут за второй дом.
MEASUREMENT: Final = REPO / "backend" / "tests" / "eval" / "stt_measurement.toml"

#: Потолок разбора документа, замер ``08-04``. Второе слагаемое сравнения ранга.
PARSE_CEILING_SECONDS: Final = 36.0

#: Холодный prefill хода агента, спайк плана ``06-21``. Третье слагаемое.
AGENT_COLD_PREFILL_SECONDS: Final = 258.9


def _measured_slot_seconds() -> float:
    """Секунды слота на эталонный 14-минутный звонок — ИЗ ЗАМЕРА, не из памяти."""
    assert MEASUREMENT.is_file(), f"замера нет: {MEASUREMENT}"
    document = tomllib.loads(MEASUREMENT.read_text("utf-8"))
    return float(document["slot_seconds_per_reference_call"])


def _stt_declaration() -> str:
    """Блок ``#:``-комментария НАД объявлением ``STT`` плюс само объявление.

    Читается ТЕКСТОМ, потому что ``#:``-комментарий рантайму недоступен вовсе:
    докстроки у модульной константы нет, и спросить её у объекта нельзя.
    """
    source = inspect.getsource(admission_module)
    marker = "\nSTT: Final ="
    at = source.index(marker)
    head = source[:at].rsplit("\n\n", 1)[-1]
    return head + source[at : source.index("\n", at + 1)]


def test_the_four_class_tuple_puts_recognition_last() -> None:
    """``DEFAULT_CLASSES`` — ровно ``(ask, agent.run, index.build, stt)``.

    Сверка ЦЕЛЫМ кортежем, а не вхождением: приоритет есть ПОРЯДОК, и
    ``STT in DEFAULT_CLASSES`` осталось бы зелёным при классе, приписанном в
    середину, — то есть при расшифровке, вытесняющей сборку индекса.
    """
    from corecrm_worker.admission import DEFAULT_CLASSES, STT

    assert STT == "stt"
    assert DEFAULT_CLASSES == (ASK, AGENT_RUN, INDEX_BUILD, STT), DEFAULT_CLASSES


def test_the_rank_of_recognition_is_cited_from_the_measurement_and_not_assigned() -> None:
    """Ранг четвёртого класса ВЫВЕДЕН числом секунд слота, и число названо.

    Три требования к объявлению, и все три — про ``D-08-07``: долг закрывается
    числом, а число без источника неотличимо от числа по вкусу.

    * секунды слота названы ЦИФРАМИ;
    * назван ИСТОЧНИК (файл замера и ключ), иначе цитата станет вторым домом;
    * названы ОБЕ величины сравнения — потолок разбора документа и холодный
      prefill хода агента.

    **Сверка порядком величины, а не равенством.** Замер ПОРОЖДАЕТСЯ прогоном и
    переписывается целиком; секунды между прогонами гуляли 105.4 → 143.1 →
    103.9 (``D-09-07``). Равенство краснело бы дважды из трёх раз — и его
    отключили бы, как отключают всякий узел, краснеющий от занятости машины.
    """
    declaration = _stt_declaration()
    measured = _measured_slot_seconds()

    cited = [float(found) for found in re.findall(r"\b\d{2,3}\.\d\b", declaration)]
    assert cited, f"ранг объявлен без единого числа секунд: {declaration!r}"

    slot_numbers = [value for value in cited if 0.5 * measured <= value <= 2.0 * measured]
    assert slot_numbers, (
        f"ни одно число объявления не того порядка, что измеренные секунды слота "
        f"{measured:.4f} с: названы {cited}. Замер переписывается прогоном, поэтому "
        f"сверка идёт ПОРЯДКОМ (×0.5…×2), а не равенством"
    )

    names_its_source = (
        "stt_measurement.toml" in declaration and "slot_seconds_per_reference_call" in declaration
    )
    assert names_its_source, (
        "цитата не называет источника: без файла и ключа она становится вторым "
        f"домом числа — {declaration!r}"
    )
    assert "36" in declaration, "не названа величина сравнения: потолок разбора документа (08-04)"
    assert "258.9" in declaration, (
        "не названа величина сравнения: холодный prefill хода агента (06-21)"
    )


def test_the_measured_seconds_confirm_the_last_rank_against_the_document_parse() -> None:
    """Число ПОДТВЕРЖДАЕТ порядок, а не назначает его.

    Порядок классов задан критерием 4 фазы дословно («расшифровка не ест время
    интерактивного ответа»), и подгонять число под желаемый порядок запрещено.
    Но сказать, подтверждает его замер или нет, обязано дерево, а не SUMMARY:
    работа, держащая слот втрое дольше разбора документа, поставленная ВЫШЕ
    разбора, задержала бы его на всю свою длину.
    """
    measured = _measured_slot_seconds()

    assert measured > PARSE_CEILING_SECONDS, (
        f"секунды слота расшифровки ({measured:.4f}) НЕ БОЛЬШЕ потолка разбора "
        f"документа ({PARSE_CEILING_SECONDS}): ранг остаётся последним по требованию "
        f"критерия 4, но замер его больше не подтверждает — записать это честно"
    )
    assert measured < AGENT_COLD_PREFILL_SECONDS, (
        f"секунды слота расшифровки ({measured:.4f}) превысили холодный prefill хода "
        f"агента ({AGENT_COLD_PREFILL_SECONDS}): сравнение, на котором построено "
        f"объявление ранга, перестало быть верным"
    )


def test_the_module_says_the_subject_of_the_semaphore_is_the_processor() -> None:
    """Предмет семафора РАСШИРЕН, и сказано это там же, где объявлен класс.

    Докстрока называла предметом «слот к модели» и ``llama-server`` с ``-np 1``.
    Расшифровка к ``llama-server`` не ходит вовсе — она занимает ПРОЦЕССОР. На
    CPU-only боксе это та же очередь, но следующий читатель искал бы обращение
    STT к серверу модели и не нашёл его. Прецедент обязательства —
    переименованный вместе с предметом узел в ``08-04``.
    """
    doc = admission_module.__doc__ or ""

    assert "процессор" in doc.lower(), (
        "докстрока модуля по-прежнему называет предметом только слот к модели: "
        "четвёртый класс занимает процессор, и предмет обязан быть переобъявлен"
    )
    assert "llama-server" in doc, "довод про один слот у сервера модели потерян"
    assert "не ходит" in doc, (
        "не сказано ПРЯМО, что расшифровка к llama-server не обращается: читатель "
        "будет искать это обращение и не найдёт его"
    )
