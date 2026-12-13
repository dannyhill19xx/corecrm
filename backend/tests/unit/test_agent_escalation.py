"""AGENT-13: спектр эскалации — ТРЕТЬЯ ось хода, и выбирает её код, а не модель.

Три оси после этого плана независимы, и узлы файла держат именно независимость:

===============  ===========================================  ==================
ось              значения                                     кто назначает
===============  ===========================================  ==================
исход хода       ``proposed`` / ``escalated`` /                петля
                 ``nothing_to_do``
причина          ``AGENT_BLOCKERS``, тринадцать ключей         петля
форма            ``question`` / ``review`` / ``task`` /        ПЕТЛЯ, таблицей
                 ``alert``
===============  ===========================================  ==================

**Почему форму не выбирает модель — числами, а не вкусом.** Четыре инструмента
«пожаловаться человеку четырьмя способами» стоили бы ≈500–700 токенов
СТАБИЛЬНОГО префикса, а холодный prefill замерен спайком S3 в 118.5 с на 1982
токена и 140.8 с на 2889 — то есть +30…50 % к каждому холодному ходу на КАЖДОМ
процессе. Плюс это определение семантически близких дистракторов, а они стоят
−1…−8 п.п. точности роутинга (BFCL, STACK.md). Отсюда узел
:func:`test_the_form_is_chosen_by_code_and_the_module_asks_nobody`: он
утверждает свойство МОДУЛЯ, а не намерение — модулю, которому нечем позвать
порт решений, нечем и спросить модель.

**Число ключей словаря причин — тринадцать, а не двенадцать.** План ``06-10``
называет двенадцать (``<interfaces>`` и ``<behavior>`` задачи 1); замер
``len(AGENT_BLOCKERS)`` на дереве даёт 13, и решение плана ``06-06`` («девять
прежних плюс ``domain_rejected``, ``gated``, ``policy_denied``,
``not_confident``») говорит то же. Поэтому перебор идёт ПО СЛОВАРЮ, а не по
числу: узел, зашивший число, покраснел бы на верном дереве и был бы починен
правкой числа — то есть перестал бы стеречь.
"""

from __future__ import annotations

import ast
from itertools import product
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.agent.budget import AGENT_BLOCKERS
from corecrm.app.agent.escalation import (
    DUE_DATE_ARGUMENTS,
    ESCALATION_KINDS,
    escalation_for,
    names_a_due_date,
)
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of

#: Исходник таблицы соответствия. Читается разбором, а не текстом: гейт, ищущий
#: подстроку в ТЕКСТЕ файла, краснеет на собственной докстроке — случай был в
#: этой же фазе дважды (``06-05`` и ``06-07``), оба узла переписаны на разбор.
ESCALATION_SOURCE: Final[Path] = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "agent" / "escalation.py"
)

#: Что модулю таблицы импортировать МОЖНО. Всё остальное — обращение наружу:
#: порт решений (модель), база, шина. Список положительный, а не запретительный:
#: запретительный пропускает то, о чём сегодня неизвестно.
ALLOWED_IMPORT_ROOTS: Final[frozenset[str]] = frozenset({"__future__", "collections", "typing"})

#: Причины, форму которых таблица называет ПОИМЁННО. Кортеж объявлен здесь, а не
#: в продукте: узел обязан знать перечень независимо от того, как он записан в
#: модуле, иначе сверялся бы модуль сам с собой.
NAMED_REASONS: Final[tuple[str, ...]] = (
    "unverified_fact",
    "gated",
    "model_down",
    "policy_denied",
)


def test_the_table_answers_the_named_reasons_exactly_as_the_plan_locked_them() -> None:
    """Четыре НАЗВАННЫХ соответствия — те самые, что залочены планом."""
    assert escalation_for("unverified_fact", has_due_date=False) == "question"
    assert escalation_for("gated", has_due_date=False) == "review"
    assert escalation_for("model_down", has_due_date=False) == "alert"
    assert escalation_for("policy_denied", has_due_date=False) == "alert"


def test_a_due_date_turns_the_unnamed_rest_into_a_task() -> None:
    """Срок различает форму только там, где причина её не назвала."""
    for blocker in AGENT_BLOCKERS:
        if blocker in NAMED_REASONS:
            continue
        assert escalation_for(blocker, has_due_date=False) == "review", blocker
        assert escalation_for(blocker, has_due_date=True) == "task", blocker


def test_a_named_reason_outranks_the_due_date() -> None:
    """Порядок разрешения: сначала СТЕНА, потом намерение.

    Планом порядок не назван — названы четыре соответствия и умолчание. Выбран
    он так, и довод проверяем: названная причина говорит, обо что ход ВСТАЛ, и
    именно она определяет следующий ход ЧЕЛОВЕКА (ответить на вопрос, нажать в
    гейте, среагировать на алерт). Срок — свойство того, что ход СОБИРАЛСЯ
    сделать. Обратный порядок дал бы заголовок «Агент поставил задачу» у хода,
    которому политика запретила действовать, — то есть строку, которая лжёт о
    состоявшемся, а бессрочная лента лжи не прощает.
    """
    for blocker in NAMED_REASONS:
        assert escalation_for(blocker, has_due_date=True) == escalation_for(
            blocker, has_due_date=False
        ), blocker


def test_the_function_is_total_and_an_unknown_key_gives_review() -> None:
    """Урок ``05-25`` дословно: обработчик эскалации не умирает своим же поводом.

    ``escalation_for`` зовут из :func:`~corecrm.app.agent.loop._escalate` — из
    места, которое ход и СПАСАЕТ. ``KeyError`` здесь означал бы ход, погибший
    без исхода, ровно из-за механизма, введённого для того, чтобы ход не гиб.
    """
    assert escalation_for("ключа-такого-нет", has_due_date=False) == "review"
    assert escalation_for("", has_due_date=False) == "review"
    assert escalation_for(None, has_due_date=False) == "review"


def test_a_run_that_wrote_and_died_still_gets_a_form() -> None:
    """``None`` — ЗАКОННАЯ причина, и форму такой ход обязан получить.

    ``_resume`` закрывает ход, который тронул домен и умер до предложения, БЕЗ
    причины (``blocker is null``, правка фазы 6). Исход у него ``escalated``, а
    у ``escalated`` форма обязана быть непустой — значит ``escalation_for(None)``
    обязан вернуть вид, а не ``None``. Это и есть довод, по которому функция
    возвращает вид всегда, а не «вид или пусто».
    """
    assert escalation_for(None, has_due_date=False) in ESCALATION_KINDS
    assert escalation_for(None, has_due_date=True) in ESCALATION_KINDS


def test_every_one_of_the_four_forms_is_reachable_and_nothing_else_is() -> None:
    """Образ функции — РОВНО закрытый словарь форм: ни мёртвой ветки, ни лишней.

    Перебираются обе оси входа: тринадцать ключей словаря причин × наличие
    срока. Форма, недостижимая ни при одном входе, — это мёртвая ветка UI
    (заголовок, который человек не увидит никогда); значение вне словаря —
    ключ, который интерфейс не переведёт. Поэтому сверка на РАВЕНСТВО множеств,
    а не на включение.
    """
    image = {
        escalation_for(blocker, has_due_date=dated)
        for blocker, dated in product(AGENT_BLOCKERS, (False, True))
    }
    assert image == set(ESCALATION_KINDS), (
        f"образ функции и словарь форм разошлись: недостижимы "
        f"{sorted(set(ESCALATION_KINDS) - image)}, вне словаря "
        f"{sorted(image - set(ESCALATION_KINDS))}"
    )


def test_the_dictionary_is_closed_and_its_second_key_is_review() -> None:
    """Написание второго ключа — ВЫБОР плана ``06-10``, а не наследование.

    Источники расходятся: ``06-UI-SPEC.md:376`` объявляет ``review``,
    ``06-RESEARCH.md`` (Pattern 5) — ``review_flag``. Домов в коде не было ни
    одного, значит это была развилка. Узел фиксирует сделанный выбор, чтобы
    возврат к ``review_flag`` был решением с ценой (правка ВСЕХ домов разом), а
    не тихой правкой одного файла.
    """
    assert ESCALATION_KINDS == ("question", "review", "task", "alert")
    assert "review_flag" not in ESCALATION_KINDS


def test_names_a_due_date_reads_arguments_and_not_a_model() -> None:
    """Признак срока — чтение аргументов решения, и он тотален."""
    assert names_a_due_date(None) is False
    assert names_a_due_date({}) is False
    assert names_a_due_date({"body": "текст"}) is False
    for name in DUE_DATE_ARGUMENTS:
        assert names_a_due_date({name: "2026-10-01"}) is True
        assert names_a_due_date({name: None}) is False, "пустой срок сроком не является"
        assert names_a_due_date({name: "   "}) is False, "пробелы сроком не являются"


def test_the_named_due_date_argument_is_the_one_the_task_command_declares() -> None:
    """Имя аргумента названо, а не угадано: ``due_at`` (план ``06-11``, Экран 21)."""
    assert DUE_DATE_ARGUMENTS == frozenset({"due_at"})


def test_the_task_form_became_reachable_by_a_live_turn() -> None:
    """**Разрыв, названный планом ``06-10``, закрыт — и это ЗАМЕР, а не литерал.**

    До ``task.create`` ни одна команда agent-поверхности поля срока не
    объявляла: :func:`names_a_due_date` на живом решении была ложна ВСЕГДА, то
    есть форма ``task`` достигалась функцией и не достигалась ходом. Ветка
    выглядела работающей и была мёртвой.

    Узел спрашивает РЕЕСТР, а не список имён: он краснеет и в тот день, когда
    ``due_at`` переименуют в команде, забыв про :data:`DUE_DATE_ARGUMENTS`, — и
    в тот день, когда ``task.create`` уйдёт с agent-поверхности. Оба случая
    возвращают форму ``task`` в мёртвые, и оба обязаны быть решением, а не
    побочным эффектом.

    Замер 2026-09-07: ровно одна команда из одиннадцати — ``task.create``.
    """
    naming = {
        name
        for name, command in model_facing_commands()
        if set(tool_schema_of(command).get("parameters", {}).get("properties", {}))
        & DUE_DATE_ARGUMENTS
    }
    assert naming == {"task.create"}, (
        f"поле срока объявляют: {sorted(naming)}. Пусто — форма task снова мертва; "
        f"больше одной — второе имя срока обязано приезжать в DUE_DATE_ARGUMENTS, "
        f"а не заводить вторую ветку"
    )
    assert escalation_for(None, has_due_date=True) == "task"


def test_the_form_is_chosen_by_code_and_the_module_asks_nobody() -> None:
    """T-06-10-01 как СВОЙСТВО модуля: таблица не может спросить модель.

    Утверждение «форму выбирает код, а не модель» проверяется составом
    импортов, а не намерением автора: модуль, которому нечем позвать порт
    решений и нечем открыть транзакцию, не позовёт их и через год. Разбор —
    ``ast``, а не подстрока: гейт, ищущий текст, краснеет на собственной
    докстроке (случай был в этой фазе дважды).
    """
    tree = ast.parse(ESCALATION_SOURCE.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            roots.add(node.module.split(".")[0])
    assert roots, "импортов не прочитано вовсе — разбор промахнулся мимо файла"
    assert roots <= ALLOWED_IMPORT_ROOTS, (
        f"модуль таблицы соответствия импортирует {sorted(roots - ALLOWED_IMPORT_ROOTS)}: "
        f"форму эскалации выбирает КОД по причине остановки, и обращение наружу "
        f"(порт решений, база, шина) здесь означает, что ось перестала быть третьей"
    )


@pytest.mark.parametrize("dated", [False, True])
def test_the_table_returns_a_key_of_the_closed_dictionary_for_every_reason(dated: bool) -> None:
    """Ни один ключ словаря причин не выводит функцию за словарь форм."""
    for blocker in AGENT_BLOCKERS:
        assert escalation_for(blocker, has_due_date=dated) in ESCALATION_KINDS, blocker
