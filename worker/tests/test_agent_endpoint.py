"""Канал хода агента: класс очереди ``agent.run`` и ручка ``/internal/agent/decide``.

Всё здесь — дефолтная полоса воркера: ни модели, ни GGUF, ни сети. Канал к
модели подменяется injected-фейком (тот же шов, что объявляет сам движок —
``make_agent_fn(cfg, injected=...)``), очередь прогоняется через ``asyncio.run``
без плагина (``pytest-asyncio`` в окружении воркера не объявлен — тот же довод,
что записан в ``tests/test_admission.py``).

**Класс и ручка живут в ОДНОМ файле намеренно.** Приоритет ``ask ≻ agent.run ≻
index.build`` существует ради одного потребителя — хода агента, — и узел
«``agent.run`` вытесняет ``index.build``», лежащий отдельно от узла «ручка
держит слот ``agent.run``», позволял бы обеим половинам разойтись молча: класс
объявлен и ничем не берётся, ручка берёт слот и приоритета не имеет.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import corecrm_worker.agent
from corecrm_worker.admission import AGENT_RUN, ASK, INDEX_BUILD, Admission, SlotLedger
from corecrm_worker.config import get_settings
from corecrm_worker.decision import NO_ACTION, openai_envelope
from corecrm_worker.embed_cache import CacheCounters
from corecrm_worker.http import DECIDE_PATH, LEDGER_PATH, build_app

# ---------------------------------------------------------------------------
# Task 1: приоритет ask ≻ agent.run ≻ index.build — ПОРЯДКОМ кортежа
# ---------------------------------------------------------------------------


async def _hold(admission: Admission, cls: str, order: list[str]) -> None:
    async with admission.slot(cls):
        order.append(cls)


def test_the_default_classes_declare_the_priority_by_their_order() -> None:
    """``DEFAULT_CLASSES`` — ровно ``(ask, agent.run, index.build, stt)``.

    Сверка ЦЕЛЫМ кортежем, а не вхождением: приоритет — это ПОРЯДОК, и
    ``AGENT_RUN in DEFAULT_CLASSES`` осталось бы зелёным при классе,
    приписанном в конец, то есть при агенте, который не вытесняет сборку
    индекса.

    **Узел ПОКРАСНЕЛ на четвёртом классе (план 09-05), и правлен осознанно.**
    Кортеж вырос до четырёх (``stt`` в хвосте, ``CHAN-09``); ослабить сверку до
    префикса значило бы отдать ровно то свойство, ради которого узел написан.
    Поэтому правая часть названа целиком, а утверждение про МЕСТО хода агента
    вынесено отдельной строкой: оно и есть предмет этого узла — ``agent.run``
    стоит СЕРЕДИНОЙ, не первым и не последним, — и оно переживёт следующий
    класс, не переписываясь.
    """
    from corecrm_worker.admission import DEFAULT_CLASSES, STT

    assert DEFAULT_CLASSES == (ASK, AGENT_RUN, INDEX_BUILD, STT), DEFAULT_CLASSES
    assert AGENT_RUN == "agent.run"
    assert 0 < DEFAULT_CLASSES.index(AGENT_RUN) < len(DEFAULT_CLASSES) - 1, (
        "ход агента оказался крайним в кортеже: первым он вытеснял бы вопрос "
        "человека, последним — ждал бы и переиндексацию, и расшифровку звонка"
    )


def test_the_tuple_order_is_the_ONLY_declaration_of_the_priority() -> None:
    """Перестановка кортежа при построении ПЕРЕВОРАЧИВАЕТ исход — и это доказательство.

    Утверждение «второго объявления приоритета в модуле нет» проверяется
    поведением, а не чтением исходника: будь в ``admission.py`` вторая копия
    правила (список весов, сравнение с константой ``INDEX_BUILD``, особый случай
    для ``agent.run``), она пережила бы перестановку — и порядок выдачи остался
    бы прежним. Здесь он обязан стать обратным.
    """

    async def scenario() -> None:
        admission = Admission(classes=(ASK, INDEX_BUILD, AGENT_RUN))
        order: list[str] = []

        async with admission.slot(ASK):
            background = asyncio.create_task(_hold(admission, INDEX_BUILD, order))
            await asyncio.sleep(0)
            agent = asyncio.create_task(_hold(admission, AGENT_RUN, order))
            await asyncio.sleep(0)

        await asyncio.wait_for(asyncio.gather(background, agent), timeout=5)
        assert order == [INDEX_BUILD, AGENT_RUN], order

    asyncio.run(scenario())


def test_a_waiting_ask_evicts_the_agent_run_holder() -> None:
    """Вопрос человека вытесняет ход агента — тем же механизмом, что фон.

    Форма та же, что у узла вытеснения фона в ``test_admission.py``: слот
    ЗАНЯТ, оба претендента становятся в очередь при занятом слоте, и агент
    встаёт ПЕРВЫМ. Иначе зелёным был бы и порядок «агент просто успел
    закончиться».
    """

    async def scenario() -> None:
        admission = Admission()
        order: list[str] = []

        async with admission.slot(ASK):
            agent = asyncio.create_task(_hold(admission, AGENT_RUN, order))
            await asyncio.sleep(0)  # ход агента встал в очередь ПЕРВЫМ
            question = asyncio.create_task(_hold(admission, ASK, order))
            await asyncio.sleep(0)

            assert admission.waiting(AGENT_RUN) == 1
            assert admission.waiting(ASK) == 1

        await asyncio.wait_for(asyncio.gather(agent, question), timeout=5)
        assert order == [ASK, AGENT_RUN], order

    asyncio.run(scenario())


def test_a_waiting_agent_run_evicts_the_index_build_holder() -> None:
    """Ход агента вытесняет сборку индекса: между ними приоритет тоже есть.

    Это узел, который обязан ПОКРАСНЕТЬ от перестановки ``AGENT_RUN`` в конец
    кортежа: при порядке ``(ask, index.build, agent.run)`` сборка индекса
    получила бы слот первой, и «класс объявлен» перестало бы значить «класс
    имеет приоритет».
    """

    async def scenario() -> None:
        admission = Admission()
        order: list[str] = []

        async with admission.slot(ASK):
            background = asyncio.create_task(_hold(admission, INDEX_BUILD, order))
            await asyncio.sleep(0)  # сборка индекса встала в очередь ПЕРВОЙ
            agent = asyncio.create_task(_hold(admission, AGENT_RUN, order))
            await asyncio.sleep(0)

            assert admission.waiting(INDEX_BUILD) == 1
            assert admission.waiting(AGENT_RUN) == 1

        await asyncio.wait_for(asyncio.gather(background, agent), timeout=5)
        assert order == [AGENT_RUN, INDEX_BUILD], order

    asyncio.run(scenario())


def test_should_yield_answers_about_the_class_that_asks_it() -> None:
    """Держатель ``agent.run`` уступает вопросу и НЕ уступает сборке индекса.

    Умолчание ``cls = INDEX_BUILD`` писалось, когда классов было два, и
    сохраняется; проверяется, что ответ строится ПОЗИЦИЕЙ класса в кортеже, а
    не сравнением с константой ``INDEX_BUILD``: последнее дало бы держателю
    ``agent.run`` ответ про чужой класс — то есть ход агента отдавал бы слот
    фону.
    """

    async def scenario() -> None:
        admission = Admission()
        async with admission.slot(AGENT_RUN):
            assert admission.should_yield(AGENT_RUN) is False

            background = asyncio.create_task(_hold(admission, INDEX_BUILD, []))
            await asyncio.sleep(0)
            assert admission.should_yield(AGENT_RUN) is False, (
                "ход агента уступил слот сборке индекса — приоритет перевёрнут"
            )

            question = asyncio.create_task(_hold(admission, ASK, []))
            await asyncio.sleep(0)
            assert admission.should_yield(AGENT_RUN) is True

        await asyncio.wait_for(asyncio.gather(background, question), timeout=5)

    asyncio.run(scenario())


def test_the_agent_run_holder_gives_the_slot_back_to_a_question() -> None:
    """Ход агента отдаёт слот на границе шага — тем же ``yield_if_asked``.

    Бюджет хода считается в петле (план 05-07), а время ожидания слота входит в
    него; здесь проверяется механика: отдача случилась (``yields == 1``), вопрос
    прошёл ПОСРЕДИ хода, и ход доработал свои шаги.
    """

    async def scenario() -> None:
        admission = Admission()
        events: list[str] = []

        async def turn() -> None:
            async with admission.slot(AGENT_RUN) as slot:
                for step in range(3):
                    events.append(f"step-{step}")
                    await slot.yield_if_asked()
                assert slot.yields == 1, f"слот отдавался {slot.yields} раз, ожидался один"

        async def ask() -> None:
            await asyncio.sleep(0)
            async with admission.slot(ASK):
                events.append("ask")

        await asyncio.wait_for(asyncio.gather(turn(), ask()), timeout=5)

        assert "ask" in events
        position = events.index("ask")
        assert 0 < position < len(events) - 1, events

    asyncio.run(scenario())


def test_an_unknown_class_is_still_a_loud_refusal() -> None:
    """Класс, не названный при построении, слот не получает — и это громко.

    Расширение кортежа на третий класс не должно было превратить проверку в
    «пускаем всё, что похоже на класс»: молчаливая выдача слота неизвестному
    классу означала бы приоритет по умолчанию, то есть приоритет, о котором
    никто не решал.
    """
    admission = Admission()
    with pytest.raises(ValueError, match=re.escape("agent.turn")):
        admission.waiting("agent.turn")


# ---------------------------------------------------------------------------
# Task 2: ручка /internal/agent/decide под слотом agent.run
# ---------------------------------------------------------------------------

FIXTURE = Path(__file__).parent / "fixtures" / "tool_schemas.json"

#: Сентинели вместо правдоподобного промпта: узел residue ниже вычитает их из
#: всего, что увидел канал, и остаток обязан быть пустым. Правдоподобный текст
#: сделал бы узел зелёным и при втором тексте, дописанном воркером, — сентинель
#: не совпадает ни с чем случайно.
SYSTEM_SENTINEL = "СИСТЕМА-СЕНТИНЕЛЬ-alpha"
LEAD_SENTINEL = "ЛИД-СЕНТИНЕЛЬ-beta"
MESSAGE_SENTINEL = "ТЕКСТ-СЕНТИНЕЛЬ-gamma"


def _schemas() -> list[dict[str, Any]]:
    payload = json.loads(FIXTURE.read_text("utf-8"))
    assert isinstance(payload, list)
    return payload


class _Channel:
    """Фейк агентского канала — тот же шов, что объявляет движок.

    ``make_agent_fn(cfg, injected=...)`` возвращает переданное как есть, поэтому
    подстановка здесь проверяет ровно ту форму вызова, которая идёт в модель:
    ``(messages, tools, grammar, max_tokens) -> str``.
    """

    def __init__(self, *replies: str) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        grammar: str,
        max_tokens: int,
    ) -> str:
        self.calls.append(
            {
                "messages": [dict(message) for message in messages],
                "tools": tools,
                "grammar": grammar,
                "max_tokens": max_tokens,
            }
        )
        if not self._replies:
            raise AssertionError("канал позвали больше раз, чем у него ответов")
        return self._replies.pop(0)


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "stage": "action",
        "system": SYSTEM_SENTINEL,
        "lead": LEAD_SENTINEL,
        "messages": [{"role": "user", "content": MESSAGE_SENTINEL}],
        "tools": _schemas(),
    }
    body.update(overrides)
    return body


def _stage_a(name: str) -> str:
    """Ответ стадии A: НЕЗАКРЫТЫЙ префикс, ровно как его отдаёт грамматика."""
    return '{"name": "' + name + '"'


def _stage_b(name: str, arguments: dict[str, Any]) -> str:
    return json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False)


def _stage_c(refs: list[int]) -> str:
    return json.dumps(
        {
            "facts": [{"ref": ref, "claim": f"claim-{ref}"} for ref in refs],
            "inference": "вывод",
            "proposed_action": "предложение",
        },
        ensure_ascii=False,
    )


def _versions() -> dict[str, str]:
    """Чем отвечали — те же две величины, что кладёт в ответ ручка (``AUDIT-03``).

    Зовётся ПРОДУКТОВЫЙ сборщик, а не переписанные литералы: имя файла весов и
    версия движка — состояние машины, на которой идёт прогон, и захардкоженная
    пара краснела бы у каждого, кто держит веса не там, где автор узла.
    Утверждается при этом СОСТАВ ответа: два ключа обязаны в нём быть, и
    пропажа любого краснеет здесь.
    """
    from corecrm_worker.http import _agent_versions

    versions = _agent_versions()
    assert set(versions) == {"model_file", "engine_version"}
    return versions


def _app(channel: _Channel | None, *, admission: Admission | None = None) -> FastAPI:
    return build_app(
        is_ready=lambda: True,
        counters=CacheCounters(),
        admission=admission,
        agent_fn=channel,
    )


def test_the_action_stage_answers_with_the_two_stage_decision() -> None:
    """``stage="action"`` → решение порта фазы 4, а не второй канал к модели.

    Ответ — ``{name, arguments}``: ровно ``Decision``. Ручка ничего не решает
    сама и ничего не досочиняет; обе стадии констрейна остаются собственностью
    ``LlmDecisionPort``, у которого гейт SC1 уже зелен.
    """
    arguments = {"client_id": "22222222-2222-4222-8222-222222222222", "body": "заметка"}
    channel = _Channel(_stage_a("client.add_note"), _stage_b("client.add_note", arguments))
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body())

    assert response.status_code == 200, response.text
    assert response.json() == {
        "name": "client.add_note",
        "arguments": arguments,
        **_versions(),
    }
    assert len(channel.calls) == 2, "стадий обязано быть ровно две"


def test_the_action_stage_carries_no_action_through_without_inventing_arguments() -> None:
    """``no_action`` доезжает решением, а не пустым ответом: у него нет аргументов."""
    channel = _Channel(_stage_a(NO_ACTION))
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body())

    assert response.status_code == 200, response.text
    assert response.json() == {"name": NO_ACTION, "arguments": None, **_versions()}
    assert len(channel.calls) == 1, "на no_action стадия B не зовётся"


def test_the_explanation_stage_answers_with_facts_inference_and_action() -> None:
    """``stage="explanation"`` → факты со ссылками, вывод, предложение.

    Каждый ``ref`` — номер окна ЭТОГО хода. Номер вне окна сюда приехать не
    может: грамматика стадии C перечисляет фактические номера, и ссылка на
    несуществующий фрагмент непредставима, а не отклоняема.
    """
    channel = _Channel(_stage_c([1, 3]))
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body(stage="explanation", marker_count=3))

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload == {
        "facts": [{"ref": 1, "claim": "claim-1"}, {"ref": 3, "claim": "claim-3"}],
        "inference": "вывод",
        "proposed_action": "предложение",
        **_versions(),
    }
    assert all(1 <= fact["ref"] <= 3 for fact in payload["facts"])


def test_the_handler_holds_the_agent_run_slot_while_the_model_works() -> None:
    """Слот класса ``agent.run`` занят ВО ВРЕМЯ обращения к модели, не после.

    Занятость читается ИЗНУТРИ канала — то есть в тот момент, когда модель
    «работает». Проверка только по журналу оставила бы зелёным и порядок
    «позвали модель, потом взяли слот на миллисекунду»: закрытый отрезок в
    журнале выглядел бы одинаково.
    """
    ledger = SlotLedger()
    admission = Admission(ledger=ledger)
    busy: list[str | None] = []

    class _Watching(_Channel):
        def __call__(self, *args: Any, **kwargs: Any) -> str:
            busy.append(admission.busy_with)
            return super().__call__(*args, **kwargs)

    channel = _Watching(_stage_a(NO_ACTION))
    with TestClient(_app(channel, admission=admission)) as client:
        response = client.post(DECIDE_PATH, json=_body())
        grants = client.get(LEDGER_PATH).json()["grants"]

    assert response.status_code == 200, response.text
    assert busy == [AGENT_RUN], f"во время обращения к модели слотом владел {busy!r}"
    assert [grant["cls"] for grant in grants] == [AGENT_RUN], grants


def test_a_seam_defect_is_a_named_five_hundred_three_and_never_no_action() -> None:
    """Дефект канала → 503 с названной причиной. ``no_action`` в этом пути НЕТ.

    Свернуть поломку грамматики в «модель решила ничего не делать» значило бы
    проглотить дефект молча и показать человеку пустую ленту как штатный исход —
    ровно тот класс отказа, против которого строилась фаза 4 (``T-04-04-03``).
    """
    channel = _Channel(_stage_a("client.add_note"), "не-json")
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body())

    assert response.status_code == 503, response.text
    body = response.json()
    assert body["status"] == "seam-defect", body
    assert body["detail"], "причина не названа"
    assert NO_ACTION not in response.text, "дефект свернулся в no_action — тихая заглушка"


def test_an_unreachable_model_is_a_named_five_hundred_three_too() -> None:
    """Модель недоступна → 503 с названной причиной, а не пустое решение.

    Класс исключения канала называется в теле: вызывающий обязан отличить
    «модель не ответила» от «нечего делать», иначе лента получит тишину под
    видом штатного исхода.
    """

    class _Dead(_Channel):
        def __call__(self, *args: Any, **kwargs: Any) -> str:
            raise ConnectionError("сервер модели не отвечает")

    with TestClient(_app(_Dead())) as client:
        response = client.post(DECIDE_PATH, json=_body())

    assert response.status_code == 503, response.text
    body = response.json()
    assert body["status"] == "model-call-failed", body
    assert "ConnectionError" in body["detail"], body
    assert NO_ACTION not in response.text


def test_an_absent_model_is_a_declared_state_and_not_a_five_hundred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-55``. Канал не подставлен и ``CORECRM_LLM_URL`` пуст ⇒ 503 ``no-model``.

    Та же форма, что у потока ответа: «модели нет» — объявленное состояние, а не
    поломка воркера, и адрес сервера в ответе не называется.
    """
    monkeypatch.setenv("CORECRM_LLM_URL", "")
    get_settings.cache_clear()
    try:
        with TestClient(_app(None)) as client:
            response = client.post(DECIDE_PATH, json=_body())
    finally:
        get_settings.cache_clear()

    assert response.status_code == 503, response.text
    assert response.json()["status"] == "no-model", response.text
    assert "http://" not in response.text


def test_an_empty_window_is_a_four_twenty_two_with_the_named_reason() -> None:
    """``marker_count < 1`` на стадии обоснования → 422 с названной причиной.

    Грамматики, разрешающей пустой список фактов, не существует: обоснование без
    единой ссылки — это проза без опоры, и построить её означало бы выдать вывод
    модели за наблюдение.
    """
    channel = _Channel()
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body(stage="explanation", marker_count=0))

    assert response.status_code == 422, response.text
    assert "окно фактов пусто" in response.text, response.text
    assert channel.calls == [], "модель позвали на пустом окне"


def test_the_explanation_stage_without_a_window_refuses_instead_of_guessing() -> None:
    """``marker_count`` не прислали вовсе — тот же отказ, а не умолчание.

    Умолчание здесь было бы решением «сколько фактов в окне» за того, кто окно
    собрал, — то есть числом, взятым воркером из воздуха.
    """
    channel = _Channel()
    with TestClient(_app(channel)) as client:
        response = client.post(DECIDE_PATH, json=_body(stage="explanation"))

    assert response.status_code == 422, response.text
    assert "окно фактов пусто" in response.text, response.text
    assert channel.calls == []


def test_the_tool_block_is_required_on_every_stage_including_the_third() -> None:
    """Стадия обоснования БЕЗ tool-блока — отказ, а не молчаливый ре-prefill.

    Tool-блок рендерится chat-шаблоном GGUF РАНЬШЕ сообщений, поэтому его
    отсутствие на третьем обращении меняет префикс с самого начала и стоит
    полного prefill заново (~49 с, ``D-12``). Ход при этом выглядел бы
    работающим — просто втрое дороже, и никто бы не узнал.
    """
    channel = _Channel(_stage_c([1]))
    with TestClient(_app(channel)) as client:
        response = client.post(
            DECIDE_PATH, json=_body(stage="explanation", marker_count=1, tools=None)
        )

    assert response.status_code == 422, response.text
    assert "tool-блок" in response.text, response.text
    assert channel.calls == []


def test_the_tool_block_reaches_the_third_call_byte_for_byte() -> None:
    """Все три обращения хода видят ОДИН И ТОТ ЖЕ tool-блок в конверте OpenAI.

    Конверт строит :func:`openai_envelope` — единственное объявление формы на
    репозиторий; ручка его не переизобретает. Сверка по значению, а не по длине:
    перестановка схем оставила бы длину прежней и убила бы префикс.
    """
    arguments = {"client_id": "22222222-2222-4222-8222-222222222222", "body": "заметка"}
    action = _Channel(_stage_a("client.add_note"), _stage_b("client.add_note", arguments))
    with TestClient(_app(action)) as client:
        assert client.post(DECIDE_PATH, json=_body()).status_code == 200

    explanation = _Channel(_stage_c([1]))
    with TestClient(_app(explanation)) as client:
        third = client.post(DECIDE_PATH, json=_body(stage="explanation", marker_count=1))
        assert third.status_code == 200, third.text

    expected = openai_envelope(_schemas())
    seen = [call["tools"] for call in action.calls] + [call["tools"] for call in explanation.calls]
    assert len(seen) == 3, "ход обязан состоять ровно из трёх обращений к модели"
    for tools in seen:
        assert list(tools) == expected, "tool-блок разошёлся между стадиями — префикс KV мёртв"


def test_everything_the_model_sees_arrives_from_outside() -> None:
    """Весь текст промпта приезжает В ЗАПРОСЕ: у воркера своего текста нет.

    Проверка остатком, а не вхождением: «сентинель есть в промпте» осталось бы
    зелёным и при дописанном воркером абзаце. Здесь из всего, что увидел канал,
    вычитается ровно то, что прислали снаружи, и остаток обязан быть пустым —
    любая своя строка красит узел (``PLAT-05``: единственное дерево под сканером
    вокабуляра заказчика это ``backend/src/corecrm``).
    """
    channel = _Channel(_stage_a(NO_ACTION))
    with TestClient(_app(channel)) as client:
        assert client.post(DECIDE_PATH, json=_body()).status_code == 200

    seen = "".join(str(message["content"]) for message in channel.calls[0]["messages"])
    residue = seen.replace(SYSTEM_SENTINEL, "").replace(LEAD_SENTINEL, "")
    residue = residue.replace(MESSAGE_SENTINEL, "")
    assert residue.strip() == "", f"воркер добавил в промпт свой текст: {residue!r}"

    roles = [message["role"] for message in channel.calls[0]["messages"]]
    assert roles == ["system", "user"], roles


def test_the_agent_module_declares_no_prompt_text() -> None:
    """В ``agent.py`` нет объявленного текста: ни ``SYSTEM``, ни few-shot.

    Гейт по исходнику — канарейка к узлу выше: остаток проверяет пути, которые
    прогнаны, а этот красит саму ПОПЫТКУ поселить промпт в воркере. Разрешены
    короткие ASCII-константы протокола (имена стадий); текст на языке продукта
    или длинная строка на уровне модуля — это промпт, ушедший из-под сканера
    вокабуляра молча.
    """
    tree = ast.parse(inspect.getsource(corecrm_worker.agent))
    declared: list[tuple[str, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        value = node.value
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        name = ", ".join(ast.unparse(target) for target in targets)
        declared.append((name, value.value))

    offenders = [
        (name, text)
        for name, text in declared
        if len(text) > 40 or any("а" <= ch.lower() <= "я" or ch == "ё" for ch in text)
    ]
    assert offenders == [], f"в agent.py объявлен текст промпта: {offenders!r}"
