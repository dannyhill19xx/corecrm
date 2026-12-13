"""Порт решений — без модели: грамматики стадий A/B и семантика ``LlmDecisionPort``.

Все узлы — quick-полоса воркера: ни модели, ни GGUF, ни сети. Канал подменяется
injected-фейком (тот же шов, что объявляет сам движок: ``make_agent_fn(cfg,
injected=...)``), а схемы команд берутся из ``fixtures/tool_schemas.json`` —
того же артефакта, что стоит под гейтом паритета backend'а (план 04-02).
Выдуманная схема проверяла бы генераторы против формы, которой в продукте нет.

Формы грамматик — дословно RESEARCH § Code Examples: стадия A — enum имён с
НЕЗАКРЫТЫМ JSON-префиксом (генерацию останавливает принятая грамматика, а не
``max_tokens`` — Pitfall 8); стадия B — выбранное имя вшито литералом, тело
аргументов — конвертер движка с ``root``, переименованным в ``args``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from corecrm_worker.decision import (
    NO_ACTION,
    Decision,
    DecisionSeamError,
    LlmDecisionPort,
    openai_envelope,
    stage_a_grammar,
    stage_b_grammar,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tool_schemas.json"

#: Root-правило стадии A — дословно из RESEARCH: литеральный JSON-префикс открыт
#: (``}`` нет), закрывающая кавычка имени — последний символ правила. Сверка
#: ЦЕЛОЙ строкой — это и есть проверка конечности: в root нет ни рекурсии, ни
#: продолжений после закрывающей кавычки.
STAGE_A_ROOT = 'root ::= "{\\"name\\": \\"" name "\\""'


def _schemas() -> list[dict[str, Any]]:
    payload = json.loads(FIXTURE.read_text("utf-8"))
    assert isinstance(payload, list)
    return payload


def _update_fields_parameters() -> dict[str, Any]:
    chosen = next(schema for schema in _schemas() if schema["name"] == "client.update_fields")
    parameters = chosen["parameters"]
    assert isinstance(parameters, dict)
    return parameters


# ---------------------------------------------------------------------------
# Task 1: генераторы грамматик
# ---------------------------------------------------------------------------


def test_stage_a_root_is_the_open_json_prefix_and_nothing_more() -> None:
    """Root стадии A конечен: префикс, имя, закрывающая кавычка — и всё.

    Грамматика обязана останавливать генерацию САМА (после принятия стека
    сэмплер оставляет только EOS): рекурсия в root или хвост после закрывающей
    кавычки означали бы, что стадию A останавливает ``max_tokens``, и стадия B
    получила бы неразбираемый префикс (Pitfall 8).
    """
    grammar = stage_a_grammar(["client.create", "access.grant"])
    lines = [line for line in grammar.splitlines() if line.strip()]
    assert lines[0] == STAGE_A_ROOT, f"root стадии A разошёлся с формой RESEARCH: {lines[0]!r}"
    assert len(lines) == 2, f"в грамматике стадии A ровно два правила, есть {len(lines)}"


def test_stage_a_alternatives_are_sorted_and_always_carry_no_action() -> None:
    """Альтернативы имени отсортированы, ``no_action`` есть всегда и ровно один раз.

    Сортировка — та же дисциплина, что стабильный префикс tool-блока (D-16):
    один и тот же набор имён обязан давать одну и ту же грамматику. ``no_action``
    домешивается, если не передан: дописанный ``<|function_call|>`` отнимает у
    модели путь «просто ответить текстом», поэтому «ничего не делать» обязано
    быть выразимо вызовом (Pattern 3).
    """
    grammar = stage_a_grammar(["client.create", "access.grant"])
    name_line = next(line for line in grammar.splitlines() if line.startswith("name ::="))
    assert name_line == 'name ::= "access.grant" | "client.create" | "no_action"'

    # Переданный явно no_action не дублируется: одинаковый по смыслу вход —
    # байт-в-байт одинаковый выход.
    assert stage_a_grammar(["client.create", NO_ACTION, "access.grant"]) == grammar


def test_stage_a_covers_every_fixture_name() -> None:
    """На реальном составе фикстуры каждое имя доезжает до enum'а литералом."""
    names = [schema["name"] for schema in _schemas()]
    grammar = stage_a_grammar(names)
    for name in [*names, NO_ACTION]:
        assert f'"{name}"' in grammar, f"имя {name!r} не доехало до грамматики стадии A"


def test_stage_b_root_carries_the_chosen_name_as_a_literal() -> None:
    """Root стадии B вшивает выбранное имя литералом, тело аргументов — ``args``.

    Литеральный префикс перевыпускает вывод стадии A за форс-токены (~1–2 с на
    decode) вместо повторного prefill (~49 с) — это и есть KV-контракт D-12.
    Схема аргументов живёт в ГРАММАТИКЕ и стоит 0 токенов промпта.
    """
    grammar = stage_b_grammar("client.update_fields", _update_fields_parameters())
    first = grammar.splitlines()[0]
    assert first == (
        'root ::= "{\\"name\\": \\"client.update_fields\\", \\"arguments\\": " args "}"'
    ), f"root стадии B разошёлся с формой RESEARCH: {first!r}"
    assert grammar.count("root ::=") == 1, "root движкового тела обязан быть переименован в args"
    assert "args ::=" in grammar, "тело конвертера не доехало или переименование не случилось"
    # Тело — вывод schema_to_grammar ЭТОЙ схемы, а не заглушка: правило
    # обязательного поля client_id присутствует.
    assert '"\\"client_id\\""' in grammar or "client_id" in grammar


def test_the_generators_are_pure_byte_for_byte() -> None:
    """Одинаковый вход → байт-в-байт одинаковый выход — у обоих генераторов.

    Стабильность грамматики — та же дисциплина, что стабильный префикс
    tool-блока: недетерминированная грамматика делала бы кеш и CI-валидацию
    (план 04-05) сверкой со случайной величиной.
    """
    names = ["client.create", "access.grant", "email.send"]
    assert stage_a_grammar(names) == stage_a_grammar(names)

    parameters = _update_fields_parameters()
    assert stage_b_grammar("client.update_fields", parameters) == stage_b_grammar(
        "client.update_fields", parameters
    )


# ---------------------------------------------------------------------------
# Task 2: LlmDecisionPort — decide, no_action, громкие дефекты seam'а
# ---------------------------------------------------------------------------


class _RecordingAgent:
    """Канал-фейк: записывает вызовы, отдаёт заготовленные ответы по порядку.

    Тот же шов, что объявляет движок (``make_agent_fn(cfg, injected=...)``):
    порт получает ГОТОВУЮ ``agent_fn`` и не строит канал сам — поэтому фейк
    подставляется без модели, без сети и без monkeypatch.
    """

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.calls: list[tuple[Any, Any, str, int]] = []

    def __call__(self, messages: Any, tools: Any, grammar: str, max_tokens: int) -> str:
        self.calls.append((messages, tools, grammar, max_tokens))
        return self.outputs[len(self.calls) - 1]


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "письмо: добавьте заметку по клиенту"}]


def test_decide_happy_path_returns_the_chosen_command_with_its_arguments() -> None:
    """Две стадии → ``Decision`` с именем стадии A и аргументами стадии B."""
    arguments = {
        "client_id": "0b6ae5a3-6f37-4b4f-9c86-6f2a5f6f0e01",
        "body": "созвон в четверг",
    }
    agent = _RecordingAgent(
        [
            '{"name": "client.add_note"',
            json.dumps({"name": "client.add_note", "arguments": arguments}, ensure_ascii=False),
        ]
    )
    port = LlmDecisionPort(agent, _schemas())
    decision = port.decide(_messages())
    assert decision == Decision("client.add_note", arguments)
    assert len(agent.calls) == 2


def test_both_stages_send_the_very_same_prompt_and_differ_only_in_grammar() -> None:
    """KV-контракт D-12: messages и tools обеих стадий ТОЖДЕСТВЕННЫ.

    Тождество (``is``), не равенство: равные копии — это уже второй объект, и
    вопрос «не перерендерился ли tool-блок между стадиями» перестал бы быть
    предметом узла. Различие стадий — ТОЛЬКО грамматика; ``max_tokens`` стадии
    A — страховочные 32 (Pitfall 8: останавливает грамматика, лимит — страховка),
    стадии B — потолок длины аргументов 512.
    """
    schemas = _schemas()
    messages = _messages()
    agent = _RecordingAgent(
        [
            '{"name": "triage.reopen"',
            '{"name": "triage.reopen", "arguments": '
            '{"mail_message_id": "3d1cf2aa-9c40-45e5-8a63-2b8e5f8a1c11"}}',
        ]
    )
    LlmDecisionPort(agent, schemas).decide(messages)

    (msgs_a, tools_a, grammar_a, max_a), (msgs_b, tools_b, grammar_b, max_b) = agent.calls
    assert msgs_a is messages and msgs_b is messages, "промпт обязан быть ОДНИМ объектом"
    assert tools_a is tools_b, "tool-блок обязан быть ОДНИМ объектом — смена = ~49 с prefill"
    assert grammar_a != grammar_b, "стадии различаются только грамматикой — а тут и ею нет"
    assert grammar_a == stage_a_grammar([schema["name"] for schema in schemas])
    assert grammar_b == stage_b_grammar(
        "triage.reopen",
        next(s for s in schemas if s["name"] == "triage.reopen")["parameters"],
    )
    assert max_a == 32
    assert max_b == 512


def test_tools_travel_in_the_openai_envelope_the_server_demands() -> None:
    """llama-server парсит ``tools`` ТОЛЬКО в конверте ``{type, function}``.

    Найдено живым прогоном SC1 (план 04-06, первый заход настоящей цепочки):
    фикстурная форма ``{name, description, parameters}``, отданная как есть,
    роняет ``/apply-template`` на **500 «Failed to parse tools: Missing tool
    type»** — то есть порт не сработал бы НИ РАЗУ в контуре. Узлы с
    injected-фейком этого поймать не могли: фейк принимает любой объект.

    Конверт строит ПОРТ, а не движок: канал ``make_agent_fn`` отдаёт ``tools``
    серверу дословно, и его собственный узел уже фиксирует форму OpenAI —
    адаптация фикстуры к этой форме принадлежит воркеру, а не движку.

    Схема каждой команды обязана доехать ВНУТРИ конверта неизменной: именно её
    видит модель в tool-блоке промпта.
    """
    schemas = _schemas()
    agent = _RecordingAgent(['{"name": "no_action"'])
    LlmDecisionPort(agent, schemas).decide(_messages())

    (_, tools, _, _) = agent.calls[0]
    assert [tool["type"] for tool in tools] == ["function"] * len(schemas), (
        "сервер требует поле type: 500 «Missing tool type» — измерено в SC1"
    )
    assert [tool["function"] for tool in tools] == schemas, (
        "схема команды обязана доехать внутри конверта неизменной"
    )


def test_the_harness_measures_the_very_tool_block_the_port_sends() -> None:
    """Конверт OpenAI обязан иметь ОДНО объявление — на порт и на харнесс SC1.

    Узел A2 полосы SC1 меряет агентский промпт ``/apply-template``-ом и его
    докстрока утверждает, что форма ``tools`` совпадает с той, что отправляет
    ``LlmDecisionPort``, «байт-в-байт». После фикса 04-06 (порт заворачивает
    схемы в ``{"type": "function", "function": ...}``, иначе llama-server отвечает
    500 «Missing tool type») харнесс продолжал строить ГОЛЫЕ схемы — то есть
    утверждение стало ложным, а замер мерил бы НЕ ТОТ промпт (T-04-08-04).

    Второе объявление одной и той же формы расходится с первым молча; поэтому
    форму строит :func:`openai_envelope`, и этот узел сверяет то, что уехало в
    канал, с тем, что харнесс подаёт серверу. Живого сервера узел не требует —
    он стоит в ДЕФОЛТНОЙ полосе, а не в ``sc1``.
    """
    from tests.test_sc1_eval import SCHEMAS as HARNESS_SCHEMAS
    from tests.test_sc1_eval import _channel_tools

    schemas = _schemas()
    assert HARNESS_SCHEMAS == schemas, "харнесс и порт читают одну и ту же фикстуру"

    agent = _RecordingAgent(['{"name": "no_action"'])
    LlmDecisionPort(agent, schemas).decide(_messages())
    (_, sent_to_channel, _, _) = agent.calls[0]

    assert _channel_tools() == sent_to_channel, (
        "харнесс SC1 подаёт серверу НЕ ту форму tools, которую отправляет порт — "
        "узел A2 измерил бы другой промпт"
    )
    assert openai_envelope(schemas) == sent_to_channel, (
        "конверт обязан строиться одним объявлением, а не литералом в двух местах"
    )


def test_a_name_outside_the_enum_is_no_action_with_a_log_never_a_guess(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """D-02: значение вне enum → no_action + warning-лог. Никогда «догадаться».

    Путь возможен только на фолбэке (``extract_fields`` без грамматики — стоп-
    условие роадмапа): enum-грамматика делает чужое имя невыразимым by
    construction (T-04-04-01), но кодовая валидация — второй рубеж — обязана
    стоять и без неё.
    """
    agent = _RecordingAgent(['{"name": "client.explode"'])
    port = LlmDecisionPort(agent, _schemas())
    with caplog.at_level(logging.WARNING):
        decision = port.decide(_messages())
    assert decision == Decision(NO_ACTION, None)
    assert len(agent.calls) == 1, "стадия B на no_action не вызывается"
    assert any(
        "client.explode" in record.getMessage() and record.levelno == logging.WARNING
        for record in caplog.records
    ), "имя вне enum обязано быть названо в warning-логе"


def test_an_explicit_no_action_is_a_decision_not_an_error() -> None:
    """Модель выбрала ``no_action`` — это РЕШЕНИЕ: без стадии B и без исключения."""
    agent = _RecordingAgent(['{"name": "no_action"'])
    decision = LlmDecisionPort(agent, _schemas()).decide(_messages())
    assert decision == Decision(NO_ACTION, None)
    assert len(agent.calls) == 1, "стадия B на no_action не вызывается"


def test_unparseable_stage_b_json_is_a_loud_seam_defect_not_no_action() -> None:
    """Гейт SC1 дословно: грамматика ОБЯЗАНА гарантировать валидный JSON.

    Неразбираемый вывод стадии B — дефект seam'а (T-04-04-03), и он громкий:
    свернуть его в no_action значило бы проглотить поломку канала молча.
    """
    agent = _RecordingAgent(
        [
            '{"name": "triage.reopen"',
            '{"name": "triage.reopen", "arguments": {обрыв',
        ]
    )
    port = LlmDecisionPort(agent, _schemas())
    with pytest.raises(DecisionSeamError):
        port.decide(_messages())


def test_a_stage_b_name_that_differs_from_stage_a_is_a_seam_defect() -> None:
    """Литеральный префикс обязан был вшить имя — расхождение это дефект seam'а."""
    agent = _RecordingAgent(
        [
            '{"name": "triage.reopen"',
            '{"name": "triage.attach", "arguments": '
            '{"mail_message_id": "3d1cf2aa-9c40-45e5-8a63-2b8e5f8a1c11"}}',
        ]
    )
    port = LlmDecisionPort(agent, _schemas())
    with pytest.raises(DecisionSeamError):
        port.decide(_messages())
