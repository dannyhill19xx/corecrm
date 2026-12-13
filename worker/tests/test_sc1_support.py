"""Канарейки строгости помощников SC1 — в ДЕФОЛТНОЙ полосе воркера, без модели.

Гейт SC1 обязан проверять то, что написано в критерии фазы: «валидный вызов по
JSON-схеме **на целевом кванте Q4_K_M**». Обе половины этого утверждения раньше
держались словом (докстрока + текст skip-причины), а не проверкой. Помощники
:mod:`tests.sc1_support` делают их проверяемыми — а этот модуль доказывает, что
сами помощники СТРОГИ, и доказывает БЕЗ живого сервера: строгость гейта не может
зависеть от того, донесла ли машина 6 ГиБ весов.

Ни одного маркера (`sc1`/`slow`) здесь нет намеренно: канарейки исполняются на
каждом обычном прогоне воркера. Схемы берутся из ЖИВОЙ фикстуры по имени
команды — литеральная копия схемы проверяла бы копию контракта, а не контракт
(та же дисциплина, что в гейте паритета backend'а).
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.sc1_support import (
    KNOWN_KEYWORDS,
    MODEL_FILE,
    UnknownSchemaKeyword,
    model_identity,
    schema_keywords,
    schema_violations,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tool_schemas.json"

#: Сам проверяемый модуль — узел автономности грузит ЕГО, а не свою копию.
SUPPORT = Path(__file__).parent / "sc1_support.py"

SCHEMAS: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))


def _parameters(name: str) -> dict[str, Any]:
    """Схема команды из ЖИВОЙ фикстуры; чужое имя — громкий отказ, не пропуск."""
    for schema in SCHEMAS:
        if schema["name"] == name:
            parameters: dict[str, Any] = schema["parameters"]
            return parameters
    raise AssertionError(f"команды {name!r} нет в фикстуре: {[s['name'] for s in SCHEMAS]}")


#: Форма ответа `/props` одной из ревизий llama-server. Ключ намеренно вложенный:
#: узел ищет модель по ЗНАЧЕНИЮ, а не по угаданному имени ключа.
def _props(model_path: str) -> dict[str, Any]:
    return {
        "total_slots": 1,
        "default_generation_settings": {"n_ctx": 8192, "model": model_path},
    }


# ---------------------------------------------------------------------------
# Модель и квант: `/props` обязан назвать ИМЕННО наши веса
# ---------------------------------------------------------------------------


def test_the_target_weights_are_found_anywhere_in_the_props_answer() -> None:
    """Наши веса в ответе сервера — узел SC1 обязан их УВИДЕТЬ, где бы они ни лежали."""
    path = f"/models/{MODEL_FILE}"
    assert model_identity(_props(path)) == path


def test_a_foreign_model_is_not_our_model() -> None:
    """Полоса, направленная `CORECRM_SC1_LLM_URL` на чужую модель, обязана КРАСНЕТЬ.

    Это и есть T-04-08-01: адрес приходит из окружения, за ним может стоять что
    угодно. Раньше «Q4_K_M» жил только в докстроке — и такой прогон зеленел молча.
    """
    assert model_identity(_props("/models/Qwen2.5-3B-Instruct-q4_K_M.gguf")) is None


def test_the_same_weights_in_a_foreign_quant_are_not_our_model() -> None:
    """ТЕ ЖЕ веса другим квантом — тоже не наш прогон: критерий называет Q4_K_M."""
    assert model_identity(_props("/models/GigaChat3.1-10B-A1.8B-q8_0.gguf")) is None


def test_props_without_any_model_identify_nothing() -> None:
    """Пустой/незнакомый ответ — ``None``, то есть падение узла, а не «наверное, да»."""
    assert model_identity({}) is None


# ---------------------------------------------------------------------------
# Полная схема: типы, длины, формат, закрытость объекта, required
# ---------------------------------------------------------------------------


def test_required_only_arguments_of_a_real_command_are_valid() -> None:
    """Минимально достаточные аргументы настоящей команды — ПУСТОЙ список нарушений.

    Без этого узла остальные канарейки доказывали бы лишь то, что проверка умеет
    ругаться, но не то, что она умеет пропускать валидное.
    """
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "legal_name": 'ООО "Ромашка"',
        "short_name": "Ромашка",
    }
    assert schema_violations(arguments, _parameters("client.create")) == []


def test_null_is_not_a_string() -> None:
    """``null`` в строковом поле — нарушение с ИМЕНЕМ поля.

    После уплощения 04-07 ``null`` перестал быть выразимым значением контракта:
    опциональность живёт в ``required``. Проверка обязана это утверждать.
    """
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "legal_name": 'ООО "Ромашка"',
        "short_name": "Ромашка",
        "inn": None,
    }
    violations = schema_violations(arguments, _parameters("client.create"))
    assert violations, "null в строковом поле обязан быть нарушением"
    assert any("inn" in line for line in violations), violations


def test_a_number_is_not_a_string() -> None:
    """Число в строковом поле — нарушение: сверка множеств ключей его пропускала."""
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "legal_name": 'ООО "Ромашка"',
        "short_name": "Ромашка",
        "inn": 5,
    }
    violations = schema_violations(arguments, _parameters("client.create"))
    assert any("inn" in line for line in violations), violations


def test_a_string_that_is_not_a_uuid_fails_the_format() -> None:
    """``format: uuid`` — не украшение схемы: ссылка на несуществующего человека
    доедет до команды домена, если её не поймать здесь."""
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "legal_name": 'ООО "Ромашка"',
        "short_name": "Ромашка",
        "responsible_user_id": "не-uuid",
    }
    violations = schema_violations(arguments, _parameters("client.create"))
    assert any("uuid" in line for line in violations), violations


def test_a_string_longer_than_maxlength_is_named_with_its_limit() -> None:
    """Длина — ровно тот зазор, который оставил ``_grammar_safe`` (04-05).

    Грамматика длину полей больше не держит (непосильные повторы сняты), pydantic
    в фазе 4 не вызывается ни разу — значит по длине не проверяет НИКТО, кроме
    этой функции.
    """
    arguments = {
        "mail_message_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "client_id": "1c6f7b7f-7b3f-4a54-8b2c-4a3d2e1f0b88",
        "new_contact_full_name": "я" * 501,
    }
    violations = schema_violations(arguments, _parameters("triage.attach"))
    assert any("500" in line for line in violations), violations


def test_an_empty_string_fails_minlength() -> None:
    """``minLength: 1`` — пустая строка не пустое значение, а мусор в домене."""
    arguments = {
        "mail_message_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "client_id": "1c6f7b7f-7b3f-4a54-8b2c-4a3d2e1f0b88",
        "new_contact_full_name": "",
    }
    violations = schema_violations(arguments, _parameters("triage.attach"))
    assert any("new_contact_full_name" in line for line in violations), violations


def test_an_extra_key_is_rejected_by_the_closed_object() -> None:
    """``additionalProperties: false`` — дыра схема↔грамматика (Pitfall 4) обязана
    краснеть, а не проезжать молча."""
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "body": "Клиент просит счёт.",
        "priority": "high",
    }
    violations = schema_violations(arguments, _parameters("client.add_note"))
    assert any("additionalProperties" in line for line in violations), violations


def test_a_missing_required_field_is_named() -> None:
    """Недостающее обязательное поле называется ПОИМЁННО, а не числом."""
    arguments = {"client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77"}
    violations = schema_violations(arguments, _parameters("client.add_note"))
    assert any("body" in line for line in violations), violations


def test_true_is_not_a_number() -> None:
    """``bool`` — подкласс ``int`` в Python: наивная проверка пропустила бы ``true``
    в числовое поле тенанта. Схема рукотворная: числовых полей в фикстуре нет,
    они приезжают кастомными полями тенанта (``JSON_SCHEMA_BY_TYPE``)."""
    parameters = {
        "type": "object",
        "properties": {"budget": {"type": "number", "title": "Бюджет"}},
        "required": ["budget"],
        "additionalProperties": False,
    }
    assert schema_violations({"budget": 12.5}, parameters) == []
    assert any("budget" in line for line in schema_violations({"budget": True}, parameters))


def test_a_value_outside_the_enum_is_named() -> None:
    """``enum`` приезжает кастомным полем тенанта — в фикстуре его сегодня нет,
    но проверка обязана уметь его держать до того, как оно появится."""
    parameters = {
        "type": "object",
        "properties": {"stage": {"type": "string", "enum": ["новый", "в работе"]}},
        "required": ["stage"],
        "additionalProperties": False,
    }
    assert schema_violations({"stage": "в работе"}, parameters) == []
    assert any("stage" in line for line in schema_violations({"stage": "закрыт"}, parameters))


def test_a_value_against_the_pattern_is_named() -> None:
    """``pattern`` (``DATE_PATTERN``/``UUID_PATTERN`` кастомных полей) — якорный, без
    PCRE-шорткатов; проверка идёт тем же ``re``, что увидит грамматика."""
    parameters = {
        "type": "object",
        "properties": {"valid_to": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}},
        "required": ["valid_to"],
        "additionalProperties": False,
    }
    assert schema_violations({"valid_to": "2026-09-04"}, parameters) == []
    assert any("valid_to" in line for line in schema_violations({"valid_to": "вчера"}, parameters))


def test_nested_objects_are_checked_by_the_same_rules() -> None:
    """``client.update_fields.fields`` — вложенный закрытый объект: кастомные поля
    тенанта живут ИМЕННО там, и правило закрытости обязано действовать вглубь."""
    parameters = _parameters("client.update_fields")
    arguments = {
        "client_id": "0b5f6a6e-6a2e-4f43-9a1b-3f2c1d0e9a77",
        "fields": {"неизвестное_поле": 1},
    }
    violations = schema_violations(arguments, parameters)
    assert any("fields.неизвестное_поле" in line for line in violations), violations


# ---------------------------------------------------------------------------
# Замкнутость множества ключевых слов
# ---------------------------------------------------------------------------


def test_an_unknown_keyword_is_loud_never_silently_skipped() -> None:
    """Схема, отрастившая незнакомое ключевое слово, обязана дать ГРОМКИЙ отказ.

    Молчаливый пропуск ослабил бы проверку РОВНО там, где выросла схема, — тот же
    класс отказа, против которого стоит ``_value_for`` из 04-05.
    """
    parameters = {
        "type": "object",
        "properties": {"amount": {"type": "number", "multipleOf": 10}},
        "required": [],
        "additionalProperties": False,
    }
    with pytest.raises(UnknownSchemaKeyword, match="multipleOf"):
        schema_violations({"amount": 5}, parameters)


def test_every_keyword_of_the_live_fixture_is_known() -> None:
    """Гейт покрытия: все ТРИНАДЦАТЬ схем контракта выражены знакомыми словами.

    Гейт зовёт ТОТ ЖЕ обходчик, который делает отказ громким, — иначе он проверял
    бы копию правила, а не правило.

    **Число обязано меняться правкой, а не молча.** Девятой схема стала планом
    ``06-07`` (``email.draft``): блок tool-схем — стабильный префикс модели, и
    его рост оплачивается холодным prefill'ом, то есть является решением. Узел,
    сверяющий «схем не меньше восьми», пропустил бы это решение молча.

    **Узел ПРОСТОЯЛ КРАСНЫМ ОДИН ПЛАН, и это находка плана ``06-11``.** План
    ``06-09`` довёл фикстуру до десяти схем (``client.set_brief``), а это число
    оставил девяткой; красным узел стал в тот же день и никем не был увиден.
    Причина не в невнимательности: ``bin/corecrm-test`` собран с ``set -eu``, а в
    бэкенде с фазы 5 стоят ТРИ известных красных узла (``test_deploy`` и два
    ``test_migrations``) — значит полный прогон обрывается на бэкенде и до полосы
    воркера НЕ ДОХОДИТ вовсе. Гейт паритета фикстуры (``test_tool_schema_fixture``,
    бэкенд) при этом зелен: он сверяет фикстуру с реестром, а не с этим числом.

    Одиннадцатой схема стала планом ``06-11`` (``task.create``); ``task.close`` в
    блок не входит — она не agent-поверхностная.

    **Двенадцатой схема стала планом ``08-08`` (``document.set_field``)**, и рост
    блока здесь оплачен осознанно: ``08-UI-SPEC``/``06-21`` измерили, что цена
    прироста блока инструментов лежит В ТОКЕНАХ, а не в секундах (+476 токенов
    дали −0.2 с, что неотличимо от разброса между соседними прогонами), и запас
    ``n_ctx`` объявлен примерно в 26 команд при 159 токенах на команду.
    Двенадцатая из них — команда записи извлечённого поля, у которой ``span_id``
    стоит в ``required``: модель физически не может предложить факт без ссылки
    на источник.

    **Узел нашёл САМ СЕБЯ ровно так, как обещано.** Полосы задачи были зелены,
    красное принёс ПОЛНЫЙ прогон — пятый раз подряд в этой фазе.

    **Тринадцатой схема стала планом ``10-10`` (``deal.move_stage``, DEAL-05)** —
    второй в блоке, у которой ``span_id`` стоит в ``required``: перенос сделки
    без ссылки на наблюдённый факт не собирается. Цена — те же токены
    стабильного префикса; число правится рукой, и на этот раз красное нашла
    полоса самого плана (фикстура перегенерирована ``export_tool_schemas.py``
    по подсказке ``test_tool_schema_fixture``), а не полный прогон.

    **Четырнадцатой схема стала планом ``12.2-07`` — блок вырос на
    ``task.move_stage``** (критерий 4 § Phase 12.2) — третьей в блоке со ``span_id``
    в ``required``, и первой, у которой поле HTTP-контракта (``after_task_id``, место
    карточки) в схеме агента ОТСУТСТВУЕТ (``CommandMeta.agent_omitted``): место
    выбирает человек. Цена — те же токены стабильного префикса; предел слоя
    заказчика 13 → 12. Число правится рукой.
    """
    seen: set[str] = set()
    for schema in SCHEMAS:
        seen |= schema_keywords(schema["parameters"])
    assert seen <= KNOWN_KEYWORDS, (
        f"ключевые слова вне замкнутого множества: {sorted(seen - KNOWN_KEYWORDS)}"
    )
    assert len(SCHEMAS) == 14, f"схем в фикстуре {len(SCHEMAS)}, ожидалось 14"


def test_the_module_is_autonomous_and_loads_by_path() -> None:
    """Помощники обязаны грузиться ``importlib``-ом из ЧУЖОГО венва — это контракт.

    План 04-09 утверждает согласие этой проверки с настоящей pydantic-моделью
    команды гейтом НА СТОРОНЕ BACKEND'А, а backend не имеет ни пакета воркера, ни
    его тестового дерева в ``sys.path``. Свойство «только stdlib» держится не
    договорённостью, а этим узлом: он разбирает исходник и грузит файл по пути.
    """
    source = SUPPORT.read_text(encoding="utf-8")
    assert "corecrm_worker" not in source, "импорт пакета воркера убил бы загрузку из backend'а"
    assert "from tests" not in source, "импорт соседа по дереву тестов — то же самое"

    imported = {
        node.module.split(".")[0] if isinstance(node, ast.ImportFrom) and node.module else name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in (
            [alias.name.split(".")[0] for alias in node.names]
            if isinstance(node, ast.Import)
            else [""]
        )
    } - {""}
    outsiders = imported - sys.stdlib_module_names
    assert not outsiders, f"импорты вне stdlib: {sorted(outsiders)}"

    spec = importlib.util.spec_from_file_location("sc1_support_by_path", SUPPORT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.MODEL_FILE == MODEL_FILE
