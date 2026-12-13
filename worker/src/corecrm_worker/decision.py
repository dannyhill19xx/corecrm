"""``LlmDecisionPort`` — двухстадийный контракт constrained decoding (D-12).

Агент фазы 5 получает порт ГОТОВЫМ: стадия A выбирает ИМЯ команды из enum
(включая ``no_action``), стадия B заполняет аргументы ВЫБРАННОЙ команды по её
грамматике. Здесь зафиксированы три несущих решения, и они действуют словами,
а не только кодом:

1. **Обе стадии шлют ОДИН И ТОТ ЖЕ промпт** — одинаковые ``messages`` и
   одинаковый ``tools``-блок. Tool-блок рендерится chat-шаблоном GGUF РАНЬШЕ
   сообщений, поэтому любая его смена (состав, порядок) инвалидирует KV-кеш с
   самого начала и стоит ~49 с повторного prefill. Различаются стадии ТОЛЬКО
   грамматикой: стадия B перевыпускает вывод стадии A литеральным префиксом за
   форс-токены на decode (~1–2 с) — на два порядка дешевле prefill.

2. **Слот очереди ``agent.run`` ниже ``ask`` — контракт фазы 5, здесь НЕ
   реализуется** (Pitfall 7). Порт не встаёт в очередь сам: он получает готовую
   ``agent_fn`` и не знает, из-под какого слота её позовут. Кто зовёт
   ``decide()`` в контуре, тот и берёт слот класса ``agent.run`` — приоритет
   ``ask > agent.run > index.build > stt`` живёт в admission-очереди воркера,
   а не во втором экземпляре здесь.

3. **Схема стадии B живёт в ГРАММАТИКЕ и стоит 0 токенов промпта.** Полные
   схемы всех команд модель видит в tool-блоке промпта на обеих стадиях
   (промпт неизменен — см. п. 1); грамматика стадии B добавляет к этому
   жёсткую форму аргументов ОДНОЙ выбранной команды, не тратя ни токена.

Движок — только через ``corecrm_worker.engine_contract`` (единственная точка
импорта); ни httpx, ни llama_cpp, ни прямого ``service.*`` здесь нет: вся
модельная и сетевая работа — собственность канала ``make_agent_fn`` движка.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from corecrm_worker.engine_contract import schema_to_grammar

#: Warning-лог порта идёт через stdlib ``logging``, а не print-баннеры воркера:
#: «имя вне enum» — событие, которое обязан видеть тест (caplog) и хендлер
#: контура, а баннеры ``__main__.py`` — текст старта процесса, не событий.
_LOG = logging.getLogger(__name__)

#: Явный член enum стадии A: дописанный ``<|function_call|>`` отнимает у модели
#: путь «просто ответить текстом», поэтому «ничего не делать» обязано быть
#: выразимо вызовом (Pattern 3), а не отсутствием вызова.
NO_ACTION: Final = "no_action"

#: Страховка стадии A (Pitfall 8): генерацию останавливает ПРИНЯТАЯ грамматика,
#: лимит — на случай незавершаемой грамматики, чтобы мусор не рос до потолка.
STAGE_A_MAX_TOKENS: Final = 32

#: Потолок длины аргументов стадии B — самая длинная команда фикстуры
#: (``email.send``: тема + тело письма) обязана помещаться с запасом.
STAGE_B_MAX_TOKENS: Final = 512

#: ИЗМЕРЕННЫЙ (план 04-05, бинарь test-gbnf-validator @ b9976) предел повторов
#: GBNF-парсера: ``{m,n}`` с n=1999 собирается, с n=2000 — «number of
#: repetitions exceeds sane defaults» и грамматика МЕРТВА ЦЕЛИКОМ (Failed to
#: initialize llama_grammar). Конвертер честно превращает maxLength в повтор,
#: парсер ТОЙ ЖЕ ревизии его отвергает — без этого предела стадия B команд с
#: длинными полями (client.add_note: 10000, email.send: 100000) падала бы в
#: рантайме, а не в CI.
GRAMMAR_MAX_REPETITIONS: Final = 1999


def _grammar_safe(value: object) -> object:
    """Копия схемы без ``maxLength``, непосильных GBNF-парсеру контура.

    Грамматика отвечает за ФОРМУ вызова (валидный JSON, закрытый объект,
    правильные ключи, посильные длины); ТОЧНУЮ длину полей держит
    pydantic-валидация выбранной команды — второй рубеж, стоящий и без
    грамматики (V5 threat model фазы). Убирается ТОЛЬКО непосильный
    ``maxLength`` (> :data:`GRAMMAR_MAX_REPETITIONS`): посильные повторы
    остаются в грамматике, форма схемы больше никак не меняется.
    """
    if isinstance(value, dict):
        return {
            key: _grammar_safe(item)
            for key, item in value.items()
            if not (key == "maxLength" and isinstance(item, int) and item > GRAMMAR_MAX_REPETITIONS)
        }
    if isinstance(value, list):
        return [_grammar_safe(item) for item in value]
    return value


#: Форма канала движка: ``make_agent_fn(cfg) -> fn(messages, tools, grammar,
#: max_tokens) -> str``. Порт принимает ГОТОВУЮ fn — канал он не строит.
AgentFn = Callable[[Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]], str, int], str]


def openai_envelope(schemas: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Схемы команд в конверте OpenAI ``{"type": "function", "function": <схема>}``.

    llama-server парсит ``tools`` ТОЛЬКО в этой форме и отвечает **500 «Failed to
    parse tools: Missing tool type»** на голую схему фикстурной формы ``{"name",
    "description", "parameters"}`` — измерено живым прогоном SC1 (план 04-06,
    первый заход настоящей цепочки). Конверт — работа ПОРТА: движок отдаёт
    ``tools`` серверу дословно, и его контракт эту форму уже фиксирует.

    Объявление РОВНО ОДНО на репозиторий, и это не вкус. Тот же tool-блок подаёт
    серверу харнесс SC1, когда МЕРЯЕТ агентский промпт: второй литерал разошёлся
    бы с первым молча, и замер мерил бы промпт, которого в контуре нет (ровно это
    и случилось между 04-06 и 04-08 — T-04-08-04).

    Чистая функция: схема доезжает внутрь конверта неизменной, порядок схем не
    трогается (источник — реестр → фикстура — уже сортирован по имени).
    """
    return [{"type": "function", "function": dict(schema)} for schema in schemas]


def stage_a_grammar(names: Sequence[str]) -> str:
    """Enum-грамматика выбора имени: незакрытый JSON-префикс + альтернативы.

    Форма — дословно RESEARCH § Code Examples::

        root ::= "{\\"name\\": \\"" name "\\""
        name ::= "access.grant" | ... | "no_action" | ...

    ``NO_ACTION`` домешивается, если не передан; альтернативы отсортированы —
    один и тот же набор имён даёт байт-в-байт одну и ту же грамматику (та же
    дисциплина, что стабильный префикс tool-блока). Грамматика КОНЕЧНА по
    построению: в root нет рекурсии, после закрывающей кавычки имени продолжений
    нет — генерацию останавливает принятая грамматика (сэмплеру остаётся только
    EOS), а не ``max_tokens`` (Pitfall 8).
    """
    alternatives = sorted({*names, NO_ACTION})
    joined = " | ".join(f'"{name}"' for name in alternatives)
    return f'root ::= "{{\\"name\\": \\"" name "\\""\nname ::= {joined}\n'


def stage_b_grammar(name: str, parameters: dict[str, object]) -> str:
    """Грамматика аргументов ВЫБРАННОЙ команды с именем, вшитым литералом.

    Собственный root перевыпускает вывод стадии A литеральным префиксом —
    ``{"name": "<выбранное>", "arguments": `` — при НЕИЗМЕННОМ промпте это
    форс-токены на decode, а не повторный prefill (KV-контракт D-12). Тело
    ``args`` — вывод ``schema_to_grammar`` движка (вендор конвертера llama.cpp
    @ e3546c794) с ``root``, переименованным в ``args`` ровно один раз, первой
    заменой: конвертер отдаёт единственное правило ``root ::=``.

    Чистая функция: одинаковый вход → байт-в-байт одинаковый выход.
    """
    # Аннотация не украшение: у движка нет типов (py.typed отсутствует —
    # объявленная граница в worker/pyproject.toml), и без неё mypy strict
    # видел бы Any на выходе чистой функции.
    body: str = schema_to_grammar(_grammar_safe(parameters))
    prefix = f'"{{\\"name\\": \\"{name}\\", \\"arguments\\": " args "}}"'
    return f"root ::= {prefix}\n" + body.replace("root ::=", "args ::=", 1)


@dataclass(frozen=True)
class Decision:
    """Решение порта: имя команды и её аргументы; ``no_action`` едет без них.

    Замороженный dataclass, а не словарь: решение — ЗНАЧЕНИЕ, его нельзя
    дописать по дороге к исполнителю, и сравнение в узлах — по равенству.
    """

    name: str
    arguments: dict[str, Any] | None


class DecisionSeamError(RuntimeError):
    """Дефект seam'а — громко, не ``no_action`` (T-04-04-03, гейт SC1).

    Грамматика ОБЯЗАНА гарантировать разбираемый JSON с вшитым именем;
    нарушение — поломка канала (конвертер, грамматика, сервер), а не «модель
    решила ничего не делать». Свернуть его в no_action значило бы проглотить
    дефект молча — класс отказа, против которого фаза и строилась.
    """


def _stage_a_name(raw: str) -> str:
    """Имя из незакрытого JSON-префикса формы ``{"name": "X"`` — прямой разбор.

    Регулярка не нужна: срез после ПОСЛЕДНЕЙ двойной кавычки (закрывающая
    кавычка значения, если грамматика её выдала, срезается первой). На
    фолбэк-пути (``extract_fields`` без грамматики) сюда может приехать что
    угодно — тогда срез отдаёт строку, которой нет в enum, и ``decide``
    отвечает ``no_action`` + лог, никогда «догадаться» (D-02).
    """
    text = raw.strip()
    if text.endswith('"'):
        text = text[:-1]
    return text[text.rfind('"') + 1 :]


class LlmDecisionPort:
    """Двухстадийный выбор команды поверх агентского канала движка (D-12).

    Конструктор принимает ГОТОВУЮ ``agent_fn`` (вывод ``make_agent_fn`` — порт
    НЕ строит канал сам: так тесты подставляют injected-фейк, а фаза 5 —
    канал из-под слота очереди ``agent.run``) и список схем фикстурной формы
    ``{"name", "description", "parameters"}``. Порядок схем НЕ
    пересортировывается: источник (реестр → фикстура) уже сортирован по имени,
    второй сортировщик был бы вторым объявлением того же правила.

    Каналу схемы уезжают в конверте OpenAI — :func:`openai_envelope`, единственное
    объявление формы на репозиторий (почему она обязательна и чем оплачена её
    единственность — в докстроке самой функции).
    """

    def __init__(self, agent_fn: AgentFn, schemas: list[dict[str, Any]]) -> None:
        self._agent_fn = agent_fn
        self._schemas = schemas
        # Конверт строится ОДИН РАЗ на порт, а не на вызов, и это KV-контракт,
        # а не микрооптимизация: обе стадии обязаны получить ТОТ ЖЕ объект
        # (узел сверяет тождеством), иначе tool-блок «перерендерился» и ~49 с
        # prefill платятся заново. Форму строит :func:`openai_envelope` — она же
        # обслуживает харнесс SC1, и второго объявления формы не существует.
        self._tools: list[dict[str, Any]] = openai_envelope(schemas)

    def decide(self, messages: Sequence[Mapping[str, Any]]) -> Decision:
        """Стадия A: имя из enum; стадия B: аргументы выбранной команды.

        Обе стадии получают ТЕ ЖЕ ``messages`` и ТОТ ЖЕ ``tools``-объект —
        различаются только грамматики (KV-контракт, см. докстроку модуля).
        Имя вне enum → ``no_action`` + warning-лог; неразбираемый JSON стадии B
        или несовпадение имени → :class:`DecisionSeamError`.
        """
        names = [schema["name"] for schema in self._schemas]
        raw_choice = self._agent_fn(
            messages, self._tools, stage_a_grammar(names), STAGE_A_MAX_TOKENS
        )
        name = _stage_a_name(raw_choice)
        if name == NO_ACTION or name not in names:
            _LOG.warning(
                "decision: стадия A выбрала %r -> no_action (%s)",
                name,
                "явный выбор модели"
                if name == NO_ACTION
                else "имя вне enum — D-02: no_action + лог, никогда «догадаться»",
            )
            return Decision(NO_ACTION, None)

        chosen = next(schema for schema in self._schemas if schema["name"] == name)
        raw_call = self._agent_fn(
            messages,
            self._tools,
            stage_b_grammar(name, chosen["parameters"]),
            STAGE_B_MAX_TOKENS,
        )
        try:
            payload = json.loads(raw_call)
        except json.JSONDecodeError as defect:
            raise DecisionSeamError(
                "стадия B отдала неразбираемый JSON — грамматика обязана была "
                f"гарантировать (гейт SC1): {raw_call[:200]!r}"
            ) from defect
        if not isinstance(payload, dict) or payload.get("name") != name:
            raise DecisionSeamError(
                "стадия B отдала имя, отличное от выбранного стадией A, — "
                f"литеральный префикс обязан был вшить {name!r}: {raw_call[:200]!r}"
            )
        arguments = payload.get("arguments")
        if not isinstance(arguments, dict):
            raise DecisionSeamError(
                "стадия B отдала аргументы не-объектом — грамматика закрытого "
                f"объекта обязана была гарантировать: {raw_call[:200]!r}"
            )
        return Decision(name, arguments)
