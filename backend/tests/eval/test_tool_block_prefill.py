"""Сколько стоит РОСТ tool-блока в холодном prefill — прибором, а не оценкой.

**Что здесь меряется и почему это единственное число фазы.** Спайк S3 (план
``05-15``) снял холодный prefill на ДВУХ точках: 118.5 с на 1982 токена и
140.8 с на 2889. Обе точки сняты на ОДНОМ составе tool-блока — восьми схемах
фазы 5. Фаза 6 добавила три команды (``email.draft`` — ``06-07``,
``client.set_brief`` — ``06-09``, ``task.create`` — ``06-11``), и цена этой
добавки не измерена ни одним планом: она остаётся единственным пунктом
``LOW``-уверенности исследования (A9). Здесь она становится числом.

**Прирост — не дописывание в конец.** Блок сортируется по имени
(:func:`~corecrm.app.tool_registry.model_facing_commands`), поэтому
``client.set_brief`` встаёт МЕЖДУ ``client.create`` и ``client.update_fields``,
а ``email.draft`` — перед ``email.send``. Стабильный префикс перестраивается с
места первой вставки, и хвост за ней платится заново. Отсюда и вопрос: сколько
именно.

**Узел НИЧЕГО НЕ ГЕЙТИТ, и это решение, а не упущение.** Стоп-условия у
прироста prefill нет, потому что нет решения, которое от него сегодня зависит:
агент фоновый по физике при любом из этих чисел. Порог, поставленный здесь,
краснел бы от загруженной машины и зеленел бы от прогретого слота — то есть
охранял бы состояние железа, а не продукт, и был бы выключен первым же
исполнителем (тот же довод, что у ``test_agent_turn_time``). Узел существует,
чтобы фаза 7 добавляла свои команды С ЦЕНОЙ, а не на глаз. Читатель, который
захочет приписать ему порог, читает эту строку раньше кода.

**Что узел всё-таки УТВЕРЖДАЕТ** — ровно то, без чего напечатанные числа
означали бы другое:

======================================= =====================================
Утверждение                             Почему без него число ложно
======================================= =====================================
порядок замеров: сперва ПОЛНЫЙ состав,  восемь схем — префикс одиннадцати до
потом урезанный                         первой вставки; замер восьми ПОСЛЕ
                                        одиннадцати переиспользовал бы KV и
                                        показал бы прирост около нуля
prefill холодный: сервер обработал ВСЕ  ``timings.prompt_n`` меньше длины
токены промпта                          промпта означает, что часть приехала
                                        из кеша, и «холодный» — неправда
``truncated`` ложно                     молчаливое усечение промпта хуже
                                        отказа (Pitfall 6): мерялся бы не тот
                                        промпт
состав реестра до и после прогона тот   замер, правящий реестр ради замера,
же                                      меняет продукт (``T-06-21-02``)
======================================= =====================================

**Ни одного второго объявления.** Конверт OpenAI (``openai_envelope``) и
склейка системного хода (``agent_messages``) живут в воркере, а воркер
бэкендом не импортируется (``D-16``). Поэтому обе функции не переписаны сюда, а
ЗАГРУЖЕНЫ ПО ПУТИ из чужого дерева — той же техникой, которой
``tests/boundary/test_tool_schema_fixture.py`` грузит генератор фикстуры. Копия
конверта уже однажды разошлась с оригиналом и заставила замер мерить промпт,
которого в контуре нет (``T-04-08-04``); повторять это ради удобства импорта
здесь нельзя.

**Порт модели к контуру не опубликован.** Сервис ``llm`` контура слушает 8081
ВНУТРИ сети ``corecrm_default`` и наружу не выставлен, поэтому адрес приезжает
из окружения, а способ его получить назван в тексте пропуска целиком (``D-15``):
пропуск, назвавший диагноз без команды, стоит следующему читателю получаса.
"""

from __future__ import annotations

import ast
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import httpx
import pytest

from corecrm.adapters.agent_worker import ACTION_STAGE
from corecrm.app.agent.prompt import render_prompt
from corecrm.app.commands.client_update_fields import CORE_FIELDS
from corecrm.app.ports import DecisionRequest
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of
from tests.eval.live_turn import OWN_QUOTE, live_channel
from tests.eval.test_agent_turn_time import ARCHIVE_QUOTE, CASE_BODY, CASE_SUBJECT

pytestmark = pytest.mark.eval

REPO: Final = Path(__file__).resolve().parents[3]

#: Модули воркера, из которых берутся ЧУЖИЕ объявления. Импортировать их нельзя
#: (``D-16``: воркер не объявлен зависимостью бэкенда, и ``decision.py`` тянет
#: движок), а переписать — значит завести второе объявление формы.
_WORKER_DECISION: Final = REPO / "worker" / "src" / "corecrm_worker" / "decision.py"
_WORKER_AGENT: Final = REPO / "worker" / "src" / "corecrm_worker" / "agent.py"

#: Состав tool-блока ФАЗЫ 5 — восемь имён. Это ИСТОРИЧЕСКАЯ константа, а не
#: снимок реестра: она описывает состояние, на котором сняты 118.5 с / 1982
#: токена и 140.8 с / 2889 спайка S3, и меняться вместе с реестром ей нельзя.
#: Реестр, отрастивший команду, обязан менять ПОЛНЫЙ состав, а не этот.
#:
#: Урезание — параметр сборки промпта, а не правка
#: :mod:`corecrm.app.tool_registry`: правка реестра ради замера изменила бы
#: продукт (``T-06-21-02``).
PHASE_5_COMPOSITION: Final[tuple[str, ...]] = (
    "client.add_note",
    "client.create",
    "client.update_fields",
    "email.send",
    "triage.attach",
    "triage.mark_noise",
    "triage.new_client",
    "triage.reopen",
)

#: Токен-открыватель вызова, который канал движка дописывает к промпту ПЕРЕД
#: обращением (``service/agent.py``: ``prompt += "<|function_call|>"``). Замер
#: без него мерил бы промпт на один специальный токен короче настоящего.
FUNCTION_CALL: Final = "<|function_call|>"

#: Где живёт модель. Порт контура наружу не опубликован — см. докстроку модуля.
LLM_ENV: Final = "CORECRM_LLM_URL"
DEFAULT_LLM_URL: Final = "http://127.0.0.1:18093"

#: Как открыть доступ к модели контура, не трогая сам контейнер. Перезапуск
#: ``corecrm-llm-1`` стоит 240 с повторной загрузки весов и теряет прогрев,
#: поэтому порт открывается ОТДЕЛЬНЫМ контейнером-краном на той же сети.
RAISE_LLM: Final = (
    "модель контура слушает 8081 внутри сети corecrm_default и наружу не "
    "опубликована; поднять кран, НЕ трогая corecrm-llm-1:\n"
    "  docker run -d --name corecrm-llm-tap --network corecrm_default "
    "-p 127.0.0.1:18093:18093 --entrypoint python corecrm-backend:local "
    "-c '<asyncio TCP-проброс 18093 -> llm:8081>'\n"
    "затем прогнать:\n"
    "  cd backend && uv run pytest tests/eval/test_tool_block_prefill.py -q -m eval -s"
)

#: Адрес, по которому канал агента НИКОГДА не позовут. Замер ходит к модели
#: напрямую; канал поднимается ради разбиения промпта, и настоящий адрес
#: воркера здесь дал бы ложное впечатление, что узел его опрашивает.
UNUSED_WORKER_URL: Final = "http://127.0.0.1:1"

#: Карточка клиента для промпта. Имена реквизитов берутся у команды
#: (``CORE_FIELDS``), а не переписываются: второй перечень разошёлся бы с первым
#: молча и изменил бы длину промпта, не изменив ничего в продукте.
CARD_VALUES: Final[tuple[str, ...]] = (
    'Общество с ограниченной ответственностью "Организация отправителя"',
    "Организация отправителя",
    "7801234567",
    "780101001",
    "1127847123456",
    "190000, Санкт-Петербург, Почтамтская улица, дом 5",
)


def _worker_function(source: Path, name: str) -> Callable[..., Any]:
    """Чужая ЧИСТАЯ функция, загруженная по пути, — без второго объявления.

    Целиком модуль воркера бэкендом не грузится: ``decision.py`` импортирует
    ``corecrm_worker.engine_contract``, а тот — движок, которого в венве
    бэкенда нет и быть не должно. Поэтому из разобранного исходника берётся
    РОВНО одно определение функции и исполняется в своём пространстве имён.

    Разбор идёт ``ast``, а не поиском подстроки: гейт, ищущий текст в файле,
    краснеет на докстроке, объясняющей запрет, — этот класс дефекта фаза
    ловила дважды (``06-05``, ``06-07``).

    Обе загружаемые функции — чистые и без зависимостей сверх аннотаций;
    функция, отрастившая зависимость, здесь ГРОМКО упадёт ``NameError``, а не
    начнёт молча мерить что-то другое.
    """
    tree = ast.parse(source.read_text("utf-8"), filename=str(source))
    found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(found) == 1, f"{source}: определений {name} — {len(found)}, а нужно ровно одно"
    module = ast.fix_missing_locations(ast.Module(body=found, type_ignores=[]))
    namespace: dict[str, Any] = {"Sequence": Sequence, "Mapping": Mapping, "Any": Any}
    exec(compile(module, str(source), "exec"), namespace)
    return namespace[name]


openai_envelope = _worker_function(_WORKER_DECISION, "openai_envelope")
agent_messages = _worker_function(_WORKER_AGENT, "agent_messages")


@pytest.fixture(scope="session")
def llm_url() -> str:
    """Адрес живой модели; не отвечает — named skip с командой (``D-15``).

    Зелёным по памяти здесь не объявляется ничего: прирост prefill на непрогоне
    не существует, и числа прошлых планов результатом ЭТОГО замера не являются.
    """
    url = (os.environ.get(LLM_ENV) or DEFAULT_LLM_URL).strip().rstrip("/")
    try:
        alive = httpx.get(f"{url}/health", timeout=5.0).status_code == 200
    except (httpx.HTTPError, OSError):
        alive = False
    if not alive:
        pytest.skip(
            f"живая модель не отвечает на {url}/health — прирост prefill НЕ "
            f"измерен, числа этого прогона не существует. Воспроизвести:\n{RAISE_LLM}"
        )
    return url


def _schemas(names: Sequence[str]) -> list[dict[str, Any]]:
    """Схемы перечисленных команд в порядке реестра, без похода в базу.

    ``tool_schema_of`` чиста: кастомные поля тенанта передаются аргументом, и
    здесь их нет — состав блока меряется на КАНОНИЧЕСКОМ тенанте без
    расширений. Это названо вслух в отчёте: тенант с кастомными полями получит
    промпт длиннее, и линейно этот замер туда не переносится.
    """
    wanted = set(names)
    return [tool_schema_of(command) for name, command in model_facing_commands() if name in wanted]


async def _model_messages(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Сообщения хода — ТЕМ ЖЕ путём, каким они уезжают в контур.

    Промпт собирает владелец текста (:func:`render_prompt`), режет его на
    префикс и недоверенный ход пользователя ``AgentWorkerClient._decide_body`` —
    продуктовый канал, — а склеивает в системный ход ``agent_messages`` воркера.
    Своего разделителя и своей склейки здесь нет: второй способ резать или
    склеивать один текст разошёлся бы с первым молча, и замер мерил бы промпт,
    которого в контуре не бывает.

    **Канал поднимается ради РАЗБИЕНИЯ, а не ради сети.** Ни одного запроса
    через него не уходит: замер ходит к модели напрямую, потому что мерит
    prefill, а не ход. Адрес поэтому подставляется заведомо нерабочий —
    :data:`UNUSED_WORKER_URL`, — и подставляется ``live_channel``, единственным
    объявлением подъёма канала в полосе: свой ``setenv`` плюс
    ``get_settings.cache_clear`` был бы вторым способом сделать то же самое и
    протёк бы настройкой в соседний узел.

    Считается ОДИН раз на оба замера намеренно: разница двух чисел означает
    «цену tool-блока» ровно постольку, поскольку всё остальное в промпте
    совпадает байт-в-байт.
    """
    prompt = render_prompt(
        (ARCHIVE_QUOTE, OWN_QUOTE),
        f"{CASE_SUBJECT}\n{CASE_BODY}",
        tuple(zip(CORE_FIELDS, CARD_VALUES, strict=True)),
    )
    request = DecisionRequest(prompt=prompt, tools=(), marker_count=2)
    with live_channel(UNUSED_WORKER_URL, monkeypatch) as client:
        try:
            body = client._decide_body(request, ACTION_STAGE)
        finally:
            await client.aclose()
    return list(agent_messages(str(body["system"]), str(body["lead"]), body["messages"]))


def _erase_slots(url: str) -> str:
    """Сбросить KV слота. Возвращает то, чем ответил сервер, — для отчёта.

    Отдельно от ``cache_prompt: false`` намеренно: два независимых способа
    получить холодный слот дешевле одного замера, снятого не холодным. Если
    ручка слотов выключена, замер этим не отменяется — холод доказывается
    ``timings.prompt_n``, а не верой в успех сброса.
    """
    try:
        response = httpx.post(f"{url}/slots/0?action=erase", timeout=60.0)
    except (httpx.HTTPError, OSError) as failure:  # pragma: no cover - состояние сервера
        return f"недоступна ({type(failure).__name__})"
    return f"HTTP {response.status_code}"


def _measure(
    url: str, messages: Sequence[Mapping[str, Any]], *, label: str, names: Sequence[str]
) -> dict[str, Any]:
    """Один холодный замер: размер промпта в токенах и время prefill."""
    schemas = _schemas(names)
    tools = openai_envelope(schemas)

    rendered = httpx.post(
        f"{url}/apply-template",
        json={"messages": [dict(message) for message in messages], "tools": tools},
        timeout=120.0,
    )
    rendered.raise_for_status()
    prompt = str(rendered.json()["prompt"]) + FUNCTION_CALL

    counted = httpx.post(
        f"{url}/tokenize",
        json={"content": prompt, "add_special": False},
        timeout=120.0,
    )
    counted.raise_for_status()
    n_tokens = len(counted.json()["tokens"])

    erased = _erase_slots(url)
    started = time.monotonic()
    completed = httpx.post(
        f"{url}/completion",
        json={
            "prompt": prompt,
            "n_predict": 1,
            "cache_prompt": False,
            "temperature": 0.2,
            "stream": False,
        },
        timeout=1800.0,
    )
    wall = time.monotonic() - started
    completed.raise_for_status()
    payload = completed.json()
    timings = payload.get("timings") or {}
    return {
        "label": label,
        "schemas": len(schemas),
        "names": [schema["name"] for schema in schemas],
        "tokens": n_tokens,
        "prompt_n": timings.get("prompt_n"),
        "prompt_ms": timings.get("prompt_ms"),
        "prefill_s": round(float(timings.get("prompt_ms", 0.0)) / 1000.0, 1),
        "wall_s": round(wall, 1),
        "truncated": bool(payload.get("truncated")),
        "erase": erased,
    }


def report(rows: Sequence[Mapping[str, Any]]) -> str:
    """Таблица замера. Печатается ЦЕЛИКОМ и при красном, и при зелёном."""
    head = (
        f"{'№':>2} {'состав':>7} {'схем':>5} {'токенов':>8} {'обработано':>11} "
        f"{'prefill, с':>11} {'стена, с':>9}  слот"
    )
    lines = [head, "-" * len(head)]
    for number, row in enumerate(rows, start=1):
        lines.append(
            f"{number:>2} {row['label']:>7} {row['schemas']:>5} {row['tokens']:>8} "
            f"{row['prompt_n']!s:>11} {row['prefill_s']:>11} {row['wall_s']:>9}  "
            f"{row['erase']}"
        )
    return "\n".join(lines)


async def test_the_cost_of_growing_the_tool_block_in_cold_prefill(
    llm_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**Прибор, а не гейт: печатает цену роста блока и утверждает четыре вещи.**

    Порядок замеров несущий: ПОЛНЫЙ состав первым, урезанный вторым. Восемь схем
    — префикс одиннадцати до первой вставки (``client.set_brief`` встаёт третьей
    по алфавиту), поэтому замер восьми ПОСЛЕ одиннадцати переиспользовал бы KV и
    показал бы прирост около нуля. Обратный порядок — единственное место, где
    ошибка тихо испортила бы результат, поэтому он не только соблюдён, но и
    утверждён списком снятых замеров.
    """
    before = [name for name, _ in model_facing_commands()]
    missing = [name for name in PHASE_5_COMPOSITION if name not in before]
    assert missing == [], (
        "исторический состав фазы 5 больше не подмножество реестра: "
        f"{missing} — урезание мерило бы несуществующий блок"
    )

    print(
        f"\n[prefill] реестр сегодня отдаёт {len(before)} схем: {', '.join(before)}\n"
        f"[prefill] исторический состав фазы 5 — {len(PHASE_5_COMPOSITION)} схем; "
        f"добавка фазы 6: {', '.join(sorted(set(before) - set(PHASE_5_COMPOSITION)))}"
    )

    messages = await _model_messages(monkeypatch)
    rows = [
        _measure(llm_url, messages, label="полный", names=before),
        _measure(llm_url, messages, label="фаза 5", names=PHASE_5_COMPOSITION),
    ]
    full, phase5 = rows

    print("\n" + report(rows))
    growth = full["prefill_s"] - phase5["prefill_s"]
    share = growth / phase5["prefill_s"] * 100.0 if phase5["prefill_s"] else float("nan")
    print(
        f"\n[prefill] прирост {full['schemas'] - phase5['schemas']} схем: "
        f"+{full['tokens'] - phase5['tokens']} токенов, "
        f"{growth:+.1f} с ({share:+.1f} %)\n"
        "[prefill] порог узлом НЕ утверждается: стоп-условия у прироста prefill "
        "нет, вердикт выносит человек в SUMMARY по этим числам и условиям машины."
    )

    assert [row["label"] for row in rows] == ["полный", "фаза 5"], (
        "порядок замеров нарушен: урезанный состав, снятый первым, оставил бы "
        "свой префикс в KV и занизил бы прирост до нуля"
    )
    truncated = [row for row in rows if row["truncated"]]
    assert truncated == [], (
        "truncated: true — сервер молча выбросил часть промпта; мерялся не тот "
        f"промпт (Pitfall 6):\n{report(truncated)}"
    )
    warm = [
        row for row in rows if row["prompt_n"] is not None and int(row["prompt_n"]) < row["tokens"]
    ]
    assert warm == [], (
        "сервер обработал МЕНЬШЕ токенов, чем в промпте, — часть приехала из "
        f"кеша, и слово «холодный» о таком замере неправда:\n{report(warm)}"
    )
    assert [name for name, _ in model_facing_commands()] == before, (
        "состав реестра изменился ЗА ВРЕМЯ ЗАМЕРА — замер, правящий продукт "
        "ради замера, измеряет не продукт (T-06-21-02)"
    )
