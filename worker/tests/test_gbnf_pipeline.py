"""CI-конвейер GBNF (SC3 фазы 4): каждая команда фикстуры → грамматика → валидатор.

Узлы гоняют ТЕ ЖЕ генераторы, что исполняются в порте решений
(``corecrm_worker.decision.stage_a_grammar``/``stage_b_grammar``) и в ходе
агента (``corecrm_worker.agent.stage_c_grammar``, план 05-02), против
бинаря ``test-gbnf-validator``, собранного из llama.cpp ТОЙ ЖЕ ревизии, что
сервер контура: образ строится хелпером ``docker build --target validator``
из ``deploy/Dockerfile.llama``, тег несёт первые 8 символов
``ARG LLAMA_CPP_COMMIT`` — единственного объявления версии (D-11, Pattern 4).

Оракул — ТОЧНЫЕ СТРОКИ stdout, никогда exit code: бинарь возвращает 0 и на
НЕвалидном входе (RESEARCH § Pitfall 3, исходник прочитан целиком). Две
канарейки доказывают чувствительность конвейера: гейт, не проверяющий себя,
неотличим от выключенного. Семантически мёртвые грамматики (PCRE-литералы,
anyOf-выброс) валидатор ПРОПУСКАЕТ — их ловит линт плоскости схем (план
04-02); ни один из двух гейтов не подменяет другой.

Маркер ``slow``: интеграция с docker — вне quick-полосы воркера по смыслу
существующего маркера. Без docker-демона узлы скипаются named-причиной,
зелёным по памяти ничего не объявляется.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from corecrm_worker.agent import (
    CLAIM_MAX_CHARS,
    INFERENCE_MAX_CHARS,
    PROPOSED_ACTION_MAX_CHARS,
    stage_c_grammar,
)
from corecrm_worker.decision import stage_a_grammar, stage_b_grammar
from tests.gbnf_validator import DOCKERFILE, ensure_image, read_pinned_sha8, validate

pytestmark = pytest.mark.slow

#: Тот же артефакт, что читает порт решений и гейт паритета backend'а (04-02).
FIXTURE = Path(__file__).parent / "fixtures" / "tool_schemas.json"

#: Точные строки-оракулы валидатора (RESEARCH § Pitfall 3). Подстрочной коллизии
#: нет: «...is valid...» НЕ подстрока «...is invalid...» (после «is » идут
#: разные буквы) — проверки ``in`` не путают исходы.
VALID_ORACLE = "Input string is valid according to the grammar."
INVALID_ORACLE = "Input string is invalid according to the grammar."
BROKEN_ORACLE = "Failed to initialize llama_grammar"

#: Фиксированные литералы генератора образцов: детерминизм важнее правдоподобия.
_UUID_SAMPLE = "00000000-0000-4000-8000-000000000000"
_DATETIME_SAMPLE = "2026-01-01T00:00:00Z"


def _schemas() -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return payload


def _value_for(command: str, key: str, prop: dict[str, Any]) -> Any:
    """Минимальное валидное значение свойства — по type/format/enum.

    Функция НАМЕРЕННО не универсальна: упавшая генерация образца для новой
    команды — красный узел с именем команды, а расширение генератора —
    осознанная правка, не молчание.
    """
    if "enum" in prop:
        return prop["enum"][0]
    match prop.get("type"):
        case "string":
            if prop.get("format") == "uuid":
                return _UUID_SAMPLE
            if prop.get("format") == "date-time":
                return _DATETIME_SAMPLE
            # minLength обязателен к соблюдению: конвертер @ e3546c794 умеет
            # min/max-повторы, и слишком короткая строка была бы отвергнута.
            return "x" * int(prop.get("minLength", 1))
        case "integer":
            return 1
        case "number":
            return 1.0
        case "boolean":
            return True
        case "array":
            return []
        case "object":
            return {}
    pytest.fail(
        f"{command}.{key}: генератор образца не знает форму {prop!r} — "
        "расширить _value_for осознанной правкой (см. докстроку)"
    )


def minimal_instance(command: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """Минимальный валидный instance: только required-поля, в порядке properties.

    Порядок ключей — порядок ``properties`` схемы: грамматика конвертера
    перечисляет required-свойства в этом порядке, и образец обязан совпасть.
    """
    required = set(parameters.get("required", []))
    properties: dict[str, Any] = parameters.get("properties", {})
    instance = {
        key: _value_for(command, key, prop) for key, prop in properties.items() if key in required
    }
    missing = sorted(required - instance.keys())
    if missing:
        pytest.fail(f"{command}: required-поля {missing} отсутствуют в properties — схема кривая")
    return instance


def _sample(command: str, arguments: dict[str, Any]) -> str:
    """Образец формы вызова: сепараторы json.dumps совпадают с литеральным
    префиксом root-правила stage_b_grammar байт-в-байт."""
    return json.dumps({"name": command, "arguments": arguments}, ensure_ascii=False)


@pytest.fixture(scope="session")
def image_tag() -> str:
    """Один прогон ensure_image() на сессию: без демона — named skip, не зелень."""
    tag = ensure_image()
    if tag is None:
        pytest.skip("docker-демон недоступен — конвейер GBNF не исполнялся")
    return tag


def test_pinned_sha8_is_read_from_the_single_arg_declaration() -> None:
    """Тег образа несёт sha8, ПРОЧИТАННЫЙ из ARG-строки Dockerfile.llama.

    Значение здесь не хардкодится — это было бы второе объявление ревизии;
    проверяется само правило чтения: строка ``ARG LLAMA_CPP_COMMIT=<sha8>…``
    существует и sha8 — её префикс.
    """
    sha8 = read_pinned_sha8()
    assert len(sha8) == 8
    assert all(ch in "0123456789abcdef" for ch in sha8)
    assert f"ARG LLAMA_CPP_COMMIT={sha8}" in DOCKERFILE.read_text(encoding="utf-8")


def test_oversized_maxlength_stays_out_of_grammar_but_sane_bounds_remain() -> None:
    """Rule 1 (04-05): maxLength сверх предела парсера НЕ попадает в грамматику.

    Конвейер поймал живой дефект: конвертер честно превращает maxLength в
    ``{m,n}``-повтор, а GBNF-парсер ТОЙ ЖЕ ревизии отвергает n >= 2000
    (измерено валидатором: 1999 — собирается, 2000 — «sane defaults») — и
    грамматика мертва ЦЕЛИКОМ. Точную длину держит pydantic (второй рубеж);
    посильные повторы остаются в грамматике.
    """
    schema = next(s for s in _schemas() if s["name"] == "email.send")
    grammar = stage_b_grammar("email.send", schema["parameters"])
    assert "100000" not in grammar, "непосильный maxLength тела письма просочился в грамматику"
    assert "{3,320}" in grammar, "посильный повтор to_addr обязан остаться в грамматике"


@pytest.mark.parametrize("schema", _schemas(), ids=lambda schema: str(schema["name"]))
def test_each_command_grammar_accepts_its_own_sample(
    image_tag: str, schema: dict[str, Any]
) -> None:
    """Стадия B каждой команды: грамматика собралась И приняла свой образец."""
    command = schema["name"]
    grammar = stage_b_grammar(command, schema["parameters"])
    out = validate(grammar, _sample(command, minimal_instance(command, schema["parameters"])))
    assert VALID_ORACLE in out, f"{command}: грамматика не приняла собственный образец\n{out}"


def test_canary_invalid_sample_is_rejected(image_tag: str) -> None:
    """Канарейка чувствительности: лишнее свойство при additionalProperties:false
    ОБЯЗАНО быть отвергнуто — узел зелен, когда валидатор ОТВЕРГ."""
    schema = next(s for s in _schemas() if s["name"] == "client.add_note")
    grammar = stage_b_grammar("client.add_note", schema["parameters"])
    poisoned = minimal_instance("client.add_note", schema["parameters"])
    poisoned["__smuggled__"] = 1
    out = validate(grammar, _sample("client.add_note", poisoned))
    assert INVALID_ORACLE in out, f"канарейка НЕ отвергнута — гейт слеп:\n{out}"
    assert VALID_ORACLE not in out


def test_canary_broken_grammar_is_detected(image_tag: str) -> None:
    """Канарейка несобравшейся грамматики: битая GBNF-строка распознаётся
    текстом «Failed to initialize llama_grammar», а не exit code'ом."""
    out = validate('root ::= "unclosed', "whatever")
    assert BROKEN_ORACLE in out, f"битая грамматика не распознана:\n{out}"
    assert VALID_ORACLE not in out


def _with_optional(
    command: str, parameters: dict[str, Any], key: str, value: Any
) -> dict[str, Any]:
    """Минимальный образец ПЛЮС одно опциональное свойство, в порядке ``properties``.

    Второго генератора образцов здесь нет: значения required-полей по-прежнему
    даёт :func:`minimal_instance`, эта функция только вставляет одно
    необязательное свойство на его место В ПОРЯДКЕ схемы. Порядок обязателен:
    конвертер @ e3546c794 перечисляет свойства объекта в порядке ``properties``,
    и образец с переставленными ключами был бы отвергнут грамматикой по форме —
    канарейка ниже краснела бы по неверной причине и ничего не доказывала.
    """
    required = minimal_instance(command, parameters)
    properties: dict[str, Any] = parameters["properties"]
    assert key in properties, f"{command}.{key} исчезло из схемы — образец собирать не из чего"
    instance: dict[str, Any] = {}
    for name in properties:
        if name in required:
            instance[name] = required[name]
        elif name == key:
            instance[name] = value
    return instance


def test_flattened_optional_is_representable_as_a_string(image_tag: str) -> None:
    """``client.create.inn`` представим строкой: уплощение доехало до ГРАММАТИКИ.

    До плана 04-07 свойство приезжало союзом ``anyOf: [{"type": "string"},
    {"type": "null"}]`` — форма, на которой chat-шаблон GGUF отвечает 400
    ``Cannot perform operation on null values`` и роняет ВЕСЬ tool-блок
    (измерено живым сервером в 04-06: ровно 4 команды из 8 стали недостижимы).
    План уплостил союз в ``{"type": "string"}``; этот узел утверждает, что
    после уплощения опциональное поле по-прежнему МОЖНО заполнить — то есть
    контракт не потерял аргумент, а потерял только вторую запись его
    необязательности.
    """
    schema = next(s for s in _schemas() if s["name"] == "client.create")
    parameters = schema["parameters"]
    assert "inn" not in parameters.get("required", []), (
        "inn попало в required: уплощение обязано было СОХРАНИТЬ необязательность"
    )
    grammar = stage_b_grammar("client.create", parameters)
    out = validate(
        grammar, _sample("client.create", _with_optional("client.create", parameters, "inn", "x"))
    )
    assert VALID_ORACLE in out, f"грамматика отвергла заполненный опционал\n{out}"


def test_null_is_no_longer_representable_for_a_flattened_optional(image_tag: str) -> None:
    """Канарейка уплощения: ``"inn": null`` грамматикой ОТВЕРГНУТ.

    Единственное место фазы, где видно, что правка схемы изменила ГРАММАТИКУ, а
    не только JSON: до 04-07 ``{"type": "null"}`` был законной ветвью союза, и
    этот же образец грамматика принимала. Узел зелен, когда валидатор ОТВЕРГ —
    ровно как ``test_canary_invalid_sample_is_rejected`` выше.

    Что этим НЕ доказано: что chat-шаблон GGUF теперь рендерит tool-блок без
    400. Живой этаж закрывают планы 04-08 (узел пробы) и 04-10 (прогон) —
    здесь закрыто то, что проверяемо валидатором ТОЙ ЖЕ ревизии, что сервер.
    """
    schema = next(s for s in _schemas() if s["name"] == "client.create")
    parameters = schema["parameters"]
    grammar = stage_b_grammar("client.create", parameters)
    out = validate(
        grammar, _sample("client.create", _with_optional("client.create", parameters, "inn", None))
    )
    assert INVALID_ORACLE in out, (
        f"null всё ещё представим — уплощение не доехало до грамматики\n{out}"
    )
    assert VALID_ORACLE not in out


#: Реквизит, названный русским текстом письма. Значение НЕ ascii намеренно:
#: грамматика собирается конвертером llama.cpp, и «строка представима» на
#: латинице ничего не говорит про кириллицу, которой пишутся все реквизиты
#: продукта.
_CARD_ADDRESS = "190000, Санкт-Петербург, набережная реки Мойки, 12"


def test_the_card_core_key_is_representable_and_a_foreign_one_is_not(image_tag: str) -> None:
    """``client.update_fields.fields`` заполним ключом ЯДРА карточки — грамматикой.

    Узел закрывает положительную половину ``AGENT-19`` на том этаже, где она
    ломалась. До правки свойство ``fields`` собиралось одним
    ``extensions_schema(defs, for_agent=True)``, то есть только из кастомных
    полей тенанта; в фикстуре их нет по построению (``export_tool_schemas``
    экспортирует с пустыми ``defs``), и объект выходил ЗАКРЫТЫМ И ПУСТЫМ.
    Грамматика такого объекта допускает ровно одно значение — ``{}``, и живой
    ход спайка ``06-21`` прислал именно его, выбрав при этом верную команду.
    Прежний узел ``test_each_command_grammar_accepts_its_own_sample`` этого не
    видел и видеть не мог: минимальный образец подаёт ``fields: {}``, который
    валиден и на пустом объекте.

    **Обе половины, а не одна.** Приём тот же, что у канарейки уплощения:
    названный ключ ПРИНЯТ, ненаписанный (``phone`` — поля телефона в
    ``public.client`` нет вовсе) ОТВЕРГНУТ. Односторонний узел был бы зелен и
    на объекте, открытом ``additionalProperties: true``, то есть доказывал бы
    заполнимость ценой снятого рубежа.
    """
    schema = next(s for s in _schemas() if s["name"] == "client.update_fields")
    parameters = schema["parameters"]
    fields = parameters["properties"]["fields"]
    assert "legal_address" in fields["properties"], (
        "ключей ядра карточки нет в схеме инструмента — узел мерил бы не тот предмет"
    )
    assert fields["additionalProperties"] is False

    grammar = stage_b_grammar("client.update_fields", parameters)
    arguments = minimal_instance("client.update_fields", parameters)

    arguments["fields"] = {"legal_address": _CARD_ADDRESS}
    out = validate(grammar, _sample("client.update_fields", arguments))
    assert VALID_ORACLE in out, f"грамматика отвергла реквизит ядра карточки\n{out}"

    arguments["fields"] = {"phone": "+7 495 000-11-22"}
    out = validate(grammar, _sample("client.update_fields", arguments))
    assert INVALID_ORACLE in out, f"закрытый объект принял ключ, которого нет в карточке\n{out}"
    assert VALID_ORACLE not in out


def test_stage_a_accepts_valid_name_prefix(image_tag: str) -> None:
    """Грамматика стадии A принимает незакрытый префикс с именем из enum."""
    names = [s["name"] for s in _schemas()]
    out = validate(stage_a_grammar(names), '{"name": "client.update_fields"')
    assert VALID_ORACLE in out, f"валидный префикс стадии A отвергнут:\n{out}"


def test_stage_a_rejects_foreign_name(image_tag: str) -> None:
    """Грамматика стадии A отвергает имя вне enum — чужая команда невыразима."""
    names = [s["name"] for s in _schemas()]
    out = validate(stage_a_grammar(names), '{"name": "bogus.command"')
    assert INVALID_ORACLE in out, f"чужое имя НЕ отвергнуто стадией A:\n{out}"
    assert VALID_ORACLE not in out


# ---------------------------------------------------------------------------
# Стадия C (план 05-02): ref — перечисление номеров окна ЭТОГО хода
# ---------------------------------------------------------------------------

#: Размер окна фактов в узлах ниже. Три, а не один: при окне из одного
#: фрагмента «номер вне окна» и «второй факт» проверялись бы одной и той же
#: границей, и канарейка перестала бы различать два разных отказа.
_WINDOW = 3


def _explanation(**overrides: Any) -> str:
    """Образец обоснования. Сепараторы ``json.dumps`` совпадают с литералами
    грамматики стадии C байт-в-байт — та же дисциплина, что у ``_sample``."""
    payload: dict[str, Any] = {
        "facts": [{"ref": 2, "claim": "клиент просил счёт"}],
        "inference": "счёт не выставлен",
        "proposed_action": "выставить счёт",
    }
    payload.update(overrides)
    for key in [key for key, value in payload.items() if value is None]:
        del payload[key]
    return json.dumps(payload, ensure_ascii=False)


def test_stage_c_refuses_to_build_a_grammar_for_an_empty_window() -> None:
    """Пустое окно — ``ValueError``, а не грамматика с пустым списком фактов.

    Узел, а не комментарий: грамматика, разрешающая ``"facts": []``, дала бы
    обоснование без единой ссылки — прозу модели, выданную за наблюдение. Docker
    здесь не нужен: отказ случается ДО обращения к валидатору и до модели.
    """
    with pytest.raises(ValueError, match="окно фактов пусто"):
        stage_c_grammar(0)
    with pytest.raises(ValueError, match="окно фактов пусто"):
        stage_c_grammar(-1)


def test_stage_c_declares_its_bounds_and_carries_no_pcre_shortcuts() -> None:
    """Длины ограничены числами реестра; PCRE-шорткатов в теле грамматики нет.

    Шорткаты (``\\d``, ``\\w``, ``\\s``, ``\\b``) конвертер JSON Schema → GBNF
    llama.cpp не поддерживает и ПРОПУСКАЕТ МОЛЧА (issue #22314): грамматика
    собирается, а ограничение, ради которого её писали, не действует. Валидатор
    такую грамматику принимает — то есть поймать это может только проверка по
    строке, и она стоит здесь.
    """
    grammar = stage_c_grammar(_WINDOW)

    for shortcut in ("\\d", "\\w", "\\s", "\\b"):
        assert shortcut not in grammar, f"PCRE-шорткат {shortcut!r} в грамматике стадии C"

    assert f"char{{1,{CLAIM_MAX_CHARS}}}" in grammar
    assert f"char{{1,{INFERENCE_MAX_CHARS}}}" in grammar
    assert f"char{{1,{PROPOSED_ACTION_MAX_CHARS}}}" in grammar
    # Потолок повторов — тот же, что у стадии B, и объявлен один раз.
    assert max(CLAIM_MAX_CHARS, INFERENCE_MAX_CHARS, PROPOSED_ACTION_MAX_CHARS) <= 1999


def test_stage_c_enumerates_exactly_the_window_numbers() -> None:
    """``ref`` — перечисление литералов ``"1" … "<marker_count>"``, не «целое».

    Форма правила проверяется ЦЕЛОЙ строкой: ``"4"`` в альтернативах при окне
    из трёх фрагментов означал бы ссылку на несуществующий фрагмент,
    представимую на уровне декодирования, а слово ``integer`` — что грамматика
    собрана конвертером и замена по строке промахнулась (05-RESEARCH § A8).
    """
    grammar = stage_c_grammar(_WINDOW)
    ref_line = next(line for line in grammar.splitlines() if line.startswith("ref ::="))
    assert ref_line == 'ref ::= "1" | "2" | "3"', ref_line
    assert "integer" not in grammar


def test_stage_c_accepts_a_reference_inside_the_window(image_tag: str) -> None:
    """Валидатор ТОЙ ЖЕ ревизии принимает обоснование со ссылкой из окна."""
    out = validate(stage_c_grammar(_WINDOW), _explanation())
    assert VALID_ORACLE in out, f"грамматика стадии C не приняла свой образец\n{out}"


def test_stage_c_rejects_a_reference_past_the_window(image_tag: str) -> None:
    """Канарейка Pattern 8: ``ref`` = ``marker_count + 1`` ОТВЕРГНУТ.

    Узел зелен, когда валидатор отверг. Это и есть проверяемое свойство фазы:
    ссылка на несуществующий фрагмент НЕПРЕДСТАВИМА, а не отклоняема потом —
    отклонение целого хода из-за галлюцинации ссылки сделало бы фазу
    неработоспособной на Q4.
    """
    poisoned = _explanation(facts=[{"ref": _WINDOW + 1, "claim": "фрагмент из чужого окна"}])
    out = validate(stage_c_grammar(_WINDOW), poisoned)
    assert INVALID_ORACLE in out, f"номер вне окна НЕ отвергнут — гейт слеп:\n{out}"
    assert VALID_ORACLE not in out


def test_stage_c_rejects_the_zero_reference(image_tag: str) -> None:
    """``ref`` = 0 отвергнут: нумерация окна начинается с единицы.

    Отдельно от узла выше, потому что это ДРУГАЯ граница: ноль — естественный
    промах модели, привыкшей к индексам с нуля, и карта маркеров
    (``grounding_map``, нумерация с единицы) на нём отдала бы ``KeyError``.
    """
    out = validate(stage_c_grammar(_WINDOW), _explanation(facts=[{"ref": 0, "claim": "ноль"}]))
    assert INVALID_ORACLE in out, f"нулевой номер НЕ отвергнут:\n{out}"
    assert VALID_ORACLE not in out


def test_stage_c_rejects_a_smuggled_property(image_tag: str) -> None:
    """Объект закрыт: лишнее свойство отвергнуто, как и у стадии B команд."""
    out = validate(stage_c_grammar(_WINDOW), _explanation(__smuggled__=1))
    assert INVALID_ORACLE in out, f"лишнее свойство НЕ отвергнуто:\n{out}"
    assert VALID_ORACLE not in out


def test_stage_c_rejects_a_missing_inference(image_tag: str) -> None:
    """Отсутствующий ``inference`` отвергнут: три ключа обязательны все.

    Обоснование без вывода — это факты без связи между ними, то есть карточка
    хода, из которой человек не узнает, ПОЧЕМУ агент предлагает действие.
    """
    out = validate(stage_c_grammar(_WINDOW), _explanation(inference=None))
    assert INVALID_ORACLE in out, f"обоснование без вывода НЕ отвергнуто:\n{out}"
    assert VALID_ORACLE not in out


def test_stage_c_rejects_more_facts_than_the_window_holds(image_tag: str) -> None:
    """Фактов не больше, чем фрагментов в окне: ``maxItems`` доехал до грамматики.

    При окне из одного фрагмента второй факт невыразим — иначе модель могла бы
    сослаться на один и тот же фрагмент столько раз, сколько ей хватит токенов,
    и карточка хода превратилась бы в список повторов.
    """
    two = _explanation(
        facts=[{"ref": 1, "claim": "первый"}, {"ref": 1, "claim": "второй"}],
    )
    out = validate(stage_c_grammar(1), two)
    assert INVALID_ORACLE in out, f"лишний факт НЕ отвергнут:\n{out}"
    assert VALID_ORACLE not in out
