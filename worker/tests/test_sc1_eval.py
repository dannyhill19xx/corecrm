"""SC1-эвал (D-13, D-14, D-15): настоящая цепочка на живом llama-server.

Гоняется НЕ мок и не injected-фейк, а полная цепочка доставки фазы:
``LlmDecisionPort`` → ``make_agent_fn(cfg)`` движка → живой llama-server
(``-c 8192 -np 1 --jinja``) → GigaChat3.1-10B-A1.8B **Q4_K_M**. Узлы эвала
выстроены СТРОГО от дешёвого к дорогому, и порядок несущий: порядок узлов в
файле = порядок исполнения pytest, а машина этого класса умирает на первом
decode — дешёвые узлы обязаны отдать результат до того, как это случится.

1. **/tokenize (A1, сотни мс):** ``<|function_call|>`` обязан быть ОДНИМ
   спецтокеном — иначе промпт уходит off-distribution и все дорогие прогоны
   бессмысленны.
2. **/props (сотни мс):** сервер обязан обслуживать ИМЕННО
   :data:`~tests.sc1_support.MODEL_FILE`. Адрес приезжает из окружения
   (``CORECRM_SC1_LLM_URL``) и за ним может стоять любая модель и любой квант;
   без этого узла «на целевом кванте Q4_K_M» — объявление, а не проверка
   (T-04-08-01). Не найдено — ПАДЕНИЕ, не skip.
3. **/apply-template покомандно и все вместе (секунды):** шаблон GGUF обязан
   принять tool-блок каждой из восьми agent-команд. Ровно здесь стоял стопор 1
   плана 04-06 (``Cannot perform operation on null values``, HTTP 400 на
   четырёх командах из восьми); уплощение 04-07 обязано было его снять — узел
   превращает запись в ``deferred-items.md`` в исполняемый гейт.
4. **/apply-template + /tokenize + /completion (A2, минуты):** агентский промпт
   (шаблон + полный tool-блок + письмо) ИЗМЕРЯЕТСЯ числом и обязан помещаться в
   бюджет ``8192 − STAGE_B_MAX_TOKENS``; ``truncated: true`` нигде не
   допускается — канал движка сам поднимает RuntimeError на усечении (Pitfall 6).
5. **Гейт SC1 (десятки минут):** каждый кейс ``sc1_cases.json`` через
   ``port.decide`` — без ``DecisionSeamError``, имя из enum ∪ {no_action},
   аргументы валидны по ПОЛНОЙ схеме выбранной команды
   (:func:`~tests.sc1_support.schema_violations`: типы, ``format: uuid``,
   ``minLength``/``maxLength``, закрытость объекта, ``required``) — сверка одних
   лишь множеств ключей не поймала бы ни длину, ни формат, а грамматика длину
   больше не держит (``_grammar_safe``, план 04-05). Это ГЕЙТ — 100%
   валидность. ТОЧНОСТЬ выбора инструмента считается и печатается
   («accuracy N/M»), но НЕ ассертится: порог 90% роутинга — S4, фаза 5.

Полоса живёт ВНЕ дефолтного прогона (маркер ``sc1`` в addopts) и вне quick
(``slow``): двойная страховка. Без живого сервера — pytest.skip с named-причиной
(класс машины SwapFree=0), никогда не «зелено по памяти» (D-15).

Прогон строго ПОСЛЕДОВАТЕЛЬНЫЙ (Pitfall 7: ``-np 1``, сосед в слоте путает
тайминги — никакого xdist/параллели).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from corecrm_worker.decision import (
    NO_ACTION,
    STAGE_B_MAX_TOKENS,
    LlmDecisionPort,
    openai_envelope,
)
from corecrm_worker.engine_contract import EngineConfig, make_agent_fn
from tests.sc1_support import MODEL_FILE, model_identity, schema_violations

pytestmark = [pytest.mark.sc1, pytest.mark.slow]

_FIXTURES = Path(__file__).parent / "fixtures"

#: Кейсы читаются на сборке модуля: отсутствие фикстуры — дефект дерева,
#: он обязан быть громким, а не «0 collected».
CASES: list[dict[str, Any]] = json.loads((_FIXTURES / "sc1_cases.json").read_text(encoding="utf-8"))
SCHEMAS: list[dict[str, Any]] = json.loads(
    (_FIXTURES / "tool_schemas.json").read_text(encoding="utf-8")
)

#: Контекст эвал-сервера. Контурный сервис llm (`-c 2048`, ctx-ask) агентский
#: промпт ФИЗИЧЕСКИ не вмещает (Pitfall 6) — эвал поднимает СВОЙ сервер с
#: `-c 8192`; перевод контура на ctx-agent — вход фазы 5, не эта фаза.
EVAL_CTX = 8192

#: Адрес эвал-сервера. 18093 — стартовое значение (умолчания 15432/18090 на
#: этой машине заняты чужими процессами); занят — соседний свободный через env.
DEFAULT_URL = "http://127.0.0.1:18093"

#: Команда подъёма эвал-сервера — дословно в skip-причине: исход «не прогнано»
#: обязан нести инструкцию воспроизведения, а не только диагноз.
SERVER_CMD = (
    "MSYS_NO_PATHCONV=1 docker run -d --name corecrm-sc1-llm -p 18093:8080 "
    '-v "E:/RAM Crusher/models:/models:ro" corecrm-llm:local '
    f"-m /models/{MODEL_FILE} "
    f"-c {EVAL_CTX} -np 1 --jinja --host 0.0.0.0 --port 8080"
)

#: Токен-открыватель вызова из шаблона GGUF (тот же литерал, что в
#: service/agent.py движка) — узел A1 проверяет его токенизацию сервером.
FUNCTION_CALL = "<|function_call|>"

#: Короткий русский system: роль ассистента CRM и задача выбора инструмента.
SYSTEM = (
    "Ты — ассистент CRM. Прочитай входящее письмо и выбери ровно один "
    "инструмент, который нужно вызвать. Если письмо не требует никаких "
    "действий — выбери no_action."
)

#: Результаты гейта для итогового отчёта: пишутся ДО ассертов узла, чтобы
#: отчёт был полон и при красном кейсе.
RESULTS: list[dict[str, Any]] = []


def _messages(case: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": case["text"]},
    ]


def _channel_tools() -> list[dict[str, Any]]:
    """Tools в ТОЙ ЖЕ форме, в которой их отдаёт каналу порт.

    Узел A2 измеряет промпт НАСТОЯЩЕЙ цепочки — форма tools обязана совпадать с
    ``LlmDecisionPort.decide`` байт-в-байт, иначе замер меряет другой промпт.
    Совпадение держится не словом, а ОДНИМ объявлением конверта на оба пути;
    сверяет их узел ``test_the_harness_measures_the_very_tool_block_the_port_sends``
    в ``test_decision_port.py`` — без живого сервера, в дефолтной полосе.
    """
    return openai_envelope(SCHEMAS)


@pytest.fixture(scope="session")
def sc1_url() -> str:
    """Адрес живого эвал-сервера; недоступен — named skip, не зелень.

    Класс машины ИЗВЕСТЕН (03-14, 04-RESEARCH): llama-server при SwapFree=0 и
    живых чужих контурах умирает на decode — узлы честно пропускаются с
    инструкцией воспроизведения (D-15: «зелёным по памяти не объявляется»).
    """
    url = os.environ.get("CORECRM_SC1_LLM_URL", DEFAULT_URL).rstrip("/")
    try:
        response = httpx.get(f"{url}/health", timeout=2.0)
        alive = response.status_code == 200
    except (httpx.HTTPError, OSError):
        alive = False
    if not alive:
        pytest.skip(
            f"живой llama-server эвала не отвечает на {url}/health — известный "
            "класс машины (SwapFree=0, чужие контуры съедают RAM; llama-server "
            "умирает на decode). Поднять сервер:\n  "
            f"{SERVER_CMD}\nи прогнать: cd worker && uv run pytest -m sc1 -q -rs"
        )
    return url


@pytest.fixture(scope="session")
def port(sc1_url: str) -> LlmDecisionPort:
    """Настоящая цепочка: порт поверх make_agent_fn(cfg) БЕЗ injected."""
    agent_fn = make_agent_fn(EngineConfig(llm_url=sc1_url))
    return LlmDecisionPort(agent_fn, SCHEMAS)


def test_function_call_is_one_special_token(sc1_url: str) -> None:
    """Узел 1 (A1, дешёвый — ДО дорогих прогонов): /tokenize.

    ``<|function_call|>`` дописывается каналом в ПРОМПТ (Pattern 3); сервер
    обязан токенизировать его одним спецтокеном — иначе модель видит текст
    посимвольно и вся генерация вызова уходит off-distribution.
    """
    response = httpx.post(
        f"{sc1_url}/tokenize",
        json={"content": FUNCTION_CALL, "add_special": False},
        timeout=30.0,
    )
    response.raise_for_status()
    tokens = response.json()["tokens"]
    assert len(tokens) == 1, (
        f"<|function_call|> не спецтокен для сервера — промпт уйдёт off-distribution: {tokens!r}"
    )


def test_served_model_is_the_target_quant(sc1_url: str) -> None:
    """Узел 2 (дешёвый): /props обязан назвать НАШИ веса и НАШ квант.

    Вторая половина критерия фазы — «на целевом кванте Q4_K_M» — до этого узла
    держалась докстрокой и текстом skip-причины. Адрес сервера приходит
    переменной окружения, за ним может стоять любая модель (T-04-08-01): полоса,
    направленная на Qwen или на q8_0, позеленела бы МОЛЧА и объявила бы
    исполненным критерий, которого никто не проверял.

    Не найдено — ПАДЕНИЕ, а не skip: skip означает «не прогнано», а здесь
    прогнано, просто не то. Ответ ``/props`` печатается целиком — диагноз обязан
    быть в выводе узла, а не в чужой сессии.
    """
    response = httpx.get(f"{sc1_url}/props", timeout=30.0)
    response.raise_for_status()
    props = response.json()

    identity = model_identity(props)
    assert identity is not None, (
        f"сервер на {sc1_url} обслуживает НЕ {MODEL_FILE} — критерий фазы называет "
        f"именно эти веса и именно этот квант. Полный ответ /props: "
        f"{json.dumps(props, ensure_ascii=False, indent=2)[:4000]}"
    )

    RESULTS.append({"kind": "model", "path": identity})
    print(f"\nSC1 model: {identity}")


@pytest.mark.parametrize("schema", SCHEMAS, ids=[schema["name"] for schema in SCHEMAS])
def test_every_agent_command_is_accepted_by_the_chat_template(
    schema: dict[str, Any], sc1_url: str
) -> None:
    """Узел 3 (секунды), ПОКОМАНДНО: шаблон GGUF обязан принять tool-блок команды.

    Здесь стоял **стопор 1** плана 04-06: шаблон падал на nullable-союзе
    (``anyOf: [X, {"type": "null"}]`` без верхнеуровневого ``type``) с HTTP 400 и
    текстом ``Cannot perform operation on null values`` — расщепление ровно 4/4,
    то есть половина agent-команд домена была недостижима моделью. Уплощение
    04-07 обязано было это снять; запись в ``deferred-items.md`` становится
    исполняемым гейтом именно здесь.

    Покомандно, а не одним запросом: отказ обязан НАЗЫВАТЬ команду и печатать
    тело ответа сервера — иначе следующий заход будет диагностировать
    расщепление заново (04-06 потратил на это отдельный заход живого сервера).

    Узел дешёвый и стоит ДО замера промпта: на машине класса «SwapFree=0»
    дешёвые эндпоинты отвечают, а умирает первый decode (измерено 04-06).
    """
    response = httpx.post(
        f"{sc1_url}/apply-template",
        json={"messages": _messages(CASES[0]), "tools": openai_envelope([schema])},
        timeout=60.0,
    )
    assert response.status_code == 200, (
        f"шаблон GGUF не принял tool-блок команды {schema['name']!r}: "
        f"HTTP {response.status_code}, тело ответа: {response.text[:2000]}"
    )


def test_all_agent_commands_are_accepted_in_one_tool_block(sc1_url: str) -> None:
    """Узел 3b: те же восемь команд ОДНИМ блоком — форма, которая уедет в контур.

    Покомандная проба может быть зелена по одной команде и всё же упасть на
    блоке: порт отправляет ВСЕ схемы разом, и именно этот запрос делают узел A2 и
    обе стадии ``decide``. Отдельный узел — потому что причина отказа у него
    другая (объём и стык схем, а не форма одной из них).
    """
    response = httpx.post(
        f"{sc1_url}/apply-template",
        json={"messages": _messages(CASES[0]), "tools": _channel_tools()},
        timeout=60.0,
    )
    assert response.status_code == 200, (
        f"шаблон GGUF не принял полный tool-блок из {len(SCHEMAS)} команд: "
        f"HTTP {response.status_code}, тело ответа: {response.text[:2000]}"
    )


def test_agent_prompt_is_measured_and_fits_the_budget(sc1_url: str) -> None:
    """Узел 2 (A2): агентский промпт измеряется ЧИСЛОМ и влезает в бюджет.

    /apply-template рендерит промпт шаблоном ИЗ GGUF (messages одного кейса +
    ПОЛНЫЙ tool-блок фикстуры), /tokenize считает токены. Оценка RESEARCH
    (~2900) заменяется замером; бюджет — ``EVAL_CTX − STAGE_B_MAX_TOKENS``
    (аргументам стадии B нужно место). Заодно снимается грубый TTFT холодного
    prefill (n_predict=1, cache_prompt — прогрев кеша для гейта).
    """
    response = httpx.post(
        f"{sc1_url}/apply-template",
        json={"messages": _messages(CASES[0]), "tools": _channel_tools()},
        timeout=60.0,
    )
    response.raise_for_status()
    prompt = response.json()["prompt"]

    response = httpx.post(
        f"{sc1_url}/tokenize",
        json={"content": prompt, "add_special": False},
        timeout=60.0,
    )
    response.raise_for_status()
    n_tokens = len(response.json()["tokens"])

    started = time.perf_counter()
    response = httpx.post(
        f"{sc1_url}/completion",
        json={
            "prompt": prompt + FUNCTION_CALL,
            "n_predict": 1,
            "cache_prompt": True,
            "temperature": 0.2,
            "stream": False,
        },
        timeout=600.0,
    )
    ttft = time.perf_counter() - started
    response.raise_for_status()
    data = response.json()
    assert not data.get("truncated"), (
        "truncated: true — сервер молча выбросил часть промпта; молчаливое "
        "усечение хуже отказа (Pitfall 6)"
    )

    RESULTS.append({"kind": "prompt", "tokens": n_tokens, "ttft_cold_s": round(ttft, 1)})
    # Знак "~", а не "≈": отчёт печатается в консоль хоста, и под `-s`
    # (единственный режим, в котором числа ВИДНЫ на зелёном прогоне) pytest
    # не подменяет кодировку stdout. На cp1251-консоли этой машины U+2248
    # ронял узел UnicodeEncodeError — то есть узел, ради которого полоса
    # существует, падал ровно тогда, когда его просили показать замер.
    print(
        f"\nSC1 prompt: {n_tokens} токенов (бюджет {EVAL_CTX - STAGE_B_MAX_TOKENS}); "
        f"холодный prefill ~ {ttft:.1f} с"
    )
    assert n_tokens < EVAL_CTX - STAGE_B_MAX_TOKENS, (
        f"агентский промпт ({n_tokens} токенов) не оставляет "
        f"{STAGE_B_MAX_TOKENS} токенов аргументам стадии B при -c {EVAL_CTX}"
    )


def test_sc1_cases_fixture_sanity(sc1_url: str) -> None:
    """Санити фикстуры кейсов: ≥6 кейсов, ≥3 разных команды, один no_action.

    Зависимость от ``sc1_url`` намеренна: acceptance плана требует, чтобы без
    сервера ВСЕ узлы полосы были skip с named-причиной — третьего исхода
    («часть зелёная, часть пропущена») у полосы нет.
    """
    assert len(CASES) >= 6, f"кейсов {len(CASES)} < 6"
    known = {schema["name"] for schema in SCHEMAS}
    expected = [case["expected_tool"] for case in CASES]
    assert all(tool in known | {NO_ACTION} for tool in expected), (
        f"expected_tool вне фикстуры схем: {sorted(set(expected) - known - {NO_ACTION})}"
    )
    distinct_commands = {tool for tool in expected if tool != NO_ACTION}
    assert len(distinct_commands) >= 3, (
        f"разных команд {len(distinct_commands)} < 3: {sorted(distinct_commands)}"
    )
    assert expected.count(NO_ACTION) == 1, "ровно один no_action-кейс"
    assert len({case["id"] for case in CASES}) == len(CASES), "id кейсов не уникальны"


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_sc1_gate_call_is_valid_by_schema(
    case: dict[str, Any], port: LlmDecisionPort, sc1_url: str
) -> None:
    """Узел 3 — ГЕЙТ SC1: валидность вызова, 100% по всем кейсам.

    ``port.decide`` без ``DecisionSeamError``; имя ∈ enum ∪ {no_action}; для
    не-no_action аргументы — dict, валидный по ПОЛНОЙ схеме ВЫБРАННОЙ команды
    (:func:`~tests.sc1_support.schema_violations`): типы, ``format: uuid``,
    ``minLength``/``maxLength``, ``enum``, закрытость объекта
    (``additionalProperties: false`` — иначе дыра схема↔грамматика Pitfall 4
    прошла бы SC1 молча) и состав ``required``.

    Сверка одних лишь МНОЖЕСТВ КЛЮЧЕЙ, стоявшая здесь раньше, не поймала бы ни
    длину, ни формат — а грамматика длину полей больше не держит:
    ``_grammar_safe`` (план 04-05) снял непосильные ``maxLength``
    (``email.send.body`` 100000, ``client.add_note.body`` 10000), передав их
    «второму рубежу» pydantic, который в фазе 4 не вызывается ни разу. По длине
    не проверял НИКТО.

    Совпадение с ``expected_tool`` пишется в счётчик точности и НЕ ассертится
    (S4 — фаза 5).
    """
    started = time.perf_counter()
    decision = port.decide(_messages(case))
    elapsed = time.perf_counter() - started

    RESULTS.append(
        {
            "kind": "case",
            "id": case["id"],
            "expected": case["expected_tool"],
            "actual": decision.name,
            "hit": decision.name == case["expected_tool"],
            "seconds": round(elapsed, 1),
        }
    )

    names = {schema["name"] for schema in SCHEMAS}
    assert decision.name in names | {NO_ACTION}, f"имя вне enum: {decision.name!r}"
    if decision.name == NO_ACTION:
        assert decision.arguments is None
        return
    assert isinstance(decision.arguments, dict), f"аргументы не-объектом: {decision.arguments!r}"
    parameters = next(schema["parameters"] for schema in SCHEMAS if schema["name"] == decision.name)
    violations = schema_violations(decision.arguments, parameters)
    assert not violations, (
        f"{decision.name}: аргументы не валидны по ПОЛНОЙ схеме команды: "
        + "; ".join(violations)
        + f" | аргументы: {json.dumps(decision.arguments, ensure_ascii=False)}"
    )


def test_sc1_report_prints_measured_numbers(sc1_url: str) -> None:
    """Итог полосы в stdout: accuracy N/M, токены промпта, тайминги.

    Печать, не ассерты: точность — вход S4 фазы 5, гейтом здесь не является.
    Узел идёт ПОСЛЕДНИМ в файле — pytest исполняет модуль по порядку.
    """
    cases = [row for row in RESULTS if row["kind"] == "case"]
    prompt_rows = [row for row in RESULTS if row["kind"] == "prompt"]
    hits = sum(1 for row in cases if row["hit"])
    model_rows = [row for row in RESULTS if row["kind"] == "model"]
    # Знак "~", а не "≈": отчёт печатается в консоль хоста, и под `-s`
    # (единственный режим, в котором числа ВИДНЫ на зелёном прогоне) pytest
    # не подменяет кодировку stdout. На cp1251-консоли этой машины U+2248
    # ронял узел UnicodeEncodeError — то есть узел, ради которого полоса
    # существует, падал ровно тогда, когда его просили показать замер.
    print("\n=== SC1 report ===")
    if model_rows:
        print(f"model: {model_rows[0]['path']}")
    if prompt_rows:
        print(
            f"prompt tokens: {prompt_rows[0]['tokens']} "
            f"(cold prefill ~ {prompt_rows[0]['ttft_cold_s']} c)"
        )
    for row in cases:
        mark = "hit " if row["hit"] else "MISS"
        print(
            f"  [{mark}] {row['id']}: expected={row['expected']} "
            f"actual={row['actual']} ({row['seconds']} c)"
        )
    print(f"accuracy {hits}/{len(cases)}")
    print(f"gate cases recorded: {len(cases)}/{len(CASES)}")
